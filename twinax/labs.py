"""twinax lab browser: folders and labs with what the home screen shows (running devices, who is in the lab, a
thumbnail of the topology), and file operations: rename, move, clone, trash, folders.

Delete moves a lab into /Trash; only "empty trash" deletes it for good, and the lab's node folders go with it. A lab with running devices is never renamed or moved; trashing it stops its devices first (master and members).
"""
import base64, contextlib, errno, json, logging, os, re, shutil, sys, threading, time, urllib.parse, uuid

import core, engine, labconvert, labpath, labstore, onewriter, unl
from core import Fail, EXTRA_ROUTES
import live, store


TRASH = "/Trash"
NAME_OK = re.compile(r"[A-Za-z0-9_ .+-]{1,60}")
_thumbs = {}                    # lab file -> ((mtime_ns, size), summary)


def abs_path(rel):
    p = os.path.normpath(core.LABS + "/" + str(rel or "/").lstrip("/"))
    if not (p == core.LABS or p.startswith(core.LABS + "/")):
        raise Fail(400, "bad path")
    return p


def rel(p):
    return p[len(core.LABS):] or "/"


def running_by_lab():
    """{lab id: devices running}, on every machine (the agents' reports, this server's own agent's included)."""
    ctl = getattr(sys.modules.get("cluster"), "CTL", None)
    try:
        return dict(ctl.running_counts()) if ctl else {}
    except Exception:
        return {}                                 # the reports could not be read: nothing is said to run


def build_summary(v, fallback_name, mtime):
    """The overview entry (name, node count, mtime, thumb) for an unl.view() result."""
    links, on = [], {}                             # on: {network: its ends}, in one pass (a file of thousands took minutes: Duet B-408)
    for nid, n in v["nodes"].items():
        for i, f in n.get("interfaces", {}).items():
            on.setdefault(f.get("network_id"), []).append((nid, i))
    for w in v["networks"].values():
        ends = on.get(w["id"], [])
        if int(w.get("visibility", 1)) == 0 and len(ends) == 2:
            links.append([ends[0][0], ends[1][0]])
        else:
            links += [[nid, f"w{w['id']}"] for nid, _ in ends]
    return {"id": v.get("id"), "name": v.get("name") or fallback_name, "nodes": len(v["nodes"]), "mtime": mtime,
            "thumb": {"nodes": [[n.get("left", 0), n.get("top", 0), n.get("icon", "")] for n in v["nodes"].values()],
                      "nets": {f"w{w['id']}": [w.get("left", 0), w.get("top", 0)] for w in v["networks"].values() if int(w.get("visibility", 1)) != 0},
                      "ids": [str(k) for k in v["nodes"]], "links": links}}


def preview(data):
    """Thumb, device count and image list of a lab given as a lab file's bytes (nothing is stored). Raises on a bad file."""
    v = labstore.parse(data).view()
    s = build_summary(v, "", 0)
    return {"thumb": s["thumb"], "nodes": s["nodes"],
            "images": sorted({n["image"] for n in v["nodes"].values() if n.get("image")})}


def summary(path):
    st = os.stat(path)
    key = (st.st_mtime_ns, st.st_size)
    hit = _thumbs.get(path)
    if hit and hit[0] == key:
        return hit[1]
    name = labpath.name(path)
    try:
        s = build_summary(labstore.read(path).view(), name, int(st.st_mtime))
    except Exception as e:                            # one lab nobody can read is listed by its name: never the whole list lost
        s = build_summary({"id": None, "name": name, "nodes": {}, "networks": {}}, name, int(st.st_mtime))
        s["unreadable"] = str(e).removeprefix(str(path) + ": ")[:200] or type(e).__name__
    _thumbs[path] = (key, s)
    return s


def own_like(path, model):
    """A file or folder twinax writes for a lab belongs to whoever owns `model` (the folder it is in): the web
    server's user where it made the tree, root on a fresh server. Never a fixed user name a distro may not have (www-data
    raised LookupError there and failed every lab write, full review 12-06, D2)."""
    if os.getuid() != 0:
        return
    with contextlib.suppress(OSError):
        st = os.stat(model)
        os.chown(path, st.st_uid, st.st_gid)


def convert_old():
    """Labs in the older format put in the labs folder since the last look become twinax's own (labconvert)."""
    return labconvert.sweep(core.LABS, os.path.join(core.DATA, "labs-unl"))


def overview(folder, deep=False):
    d = abs_path(folder)
    convert_old()
    if not os.path.isdir(d):
        if rel(d) == TRASH:                               # a fresh install has no Trash folder yet: an empty Trash, not an error
            return {"folder": TRASH, "folders": [], "labs": []}
        raise Fail(404, "no such folder")
    run = running_by_lab()
    with live.clients_lock:
        present = {p: sorted({c.user["username"] for c in cs if c.alive}) for p, cs in live.clients.items()}
    folders, labs, tree = [], [], []
    walk = os.walk(d) if deep else [(d, None, None)]
    in_trash = in_trash_path(rel(d))
    came = origins() if in_trash else {}
    for root, _, _ in walk:
        if deep and in_trash_path(rel(root)) and not in_trash:
            continue
        for name in sorted(os.listdir(root), key=str.lower):
            p = os.path.join(root, name)
            if os.path.isdir(p) and not name.startswith("."):
                if root == d:
                    folders.append({"name": name, "path": rel(p)})
                if deep and not in_trash_path(rel(p)) and "/." not in rel(p):
                    tree.append(rel(p))
            elif name.endswith(labpath.OLD) and labconvert.left(p):      # stays in the older format: named, with the reason
                labs.append({"id": None, "name": labpath.name(p), "nodes": 0, "mtime": int(os.path.getmtime(p)), "path": rel(p),
                             "file": name, "running": 0, "users": [], "thumb": {"nodes": [], "nets": {}, "ids": [], "links": []},
                             "unreadable": labconvert.left(p), **({"from": (came.get(rel(p)) or {}).get("path")} if in_trash else {})})
            elif labpath.is_lab(name) and os.path.isfile(p) and not labpath.foreign(p):
                s = summary(p)
                lab = {**s, "path": rel(p), "file": name, "running": run.get(s["id"], 0), "users": present.get(p, [])}
                if in_trash:                              # where Restore puts it back (None: trashed before this was kept)
                    lab["from"] = (came.get(rel(p)) or {}).get("path")
                labs.append(lab)
    out = {"folder": rel(d), "folders": folders, "labs": labs}
    if deep:                                              # one answer fills the whole Home page: every folder, and the Trash's size
        t = abs_path(TRASH)
        out["tree"] = tree
        out["trash"] = sum(1 for f in os.listdir(t) if labpath.is_lab(f)) if os.path.isdir(t) else 0
    return out


def in_trash_path(r):
    return r == TRASH or r.startswith(TRASH + "/")


# Where each trashed lab came from, by its path in the Trash: {"/Trash/lab-2.yaml": {"path": "/PFE/lab.yaml", "id": ...}}.
# Kept beside the service's data, not in the lab file, so the lab file never holds a field it does not know. Every read and
# change of it, and every choice of a file name for the Trash or a restore, happens under TRASH_LOCK: two tabs at once
# never lose an entry or pick the same name (audit 12-02).
TRASH_LOCK = threading.RLock()


def origins_file():
    return os.path.join(core.DATA, "trash-origins.json")


def origins():
    try:
        with open(origins_file(), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for k, v in d.items() if isinstance(d, dict) else ():
        if not os.path.lexists(abs_path(k)):                    # noted before labs were YAML; one that could not be carried over is
            k, v = labpath.address(k), {**v, "path": labpath.address(v.get("path"))} if isinstance(v, dict) else v     # still a .unl (Duet V-18)
        out[k] = v
    return out


def save_origins(d):
    f = origins_file()
    os.makedirs(os.path.dirname(f), exist_ok=True)
    tmp = f"{f}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as h:
            json.dump(d, h)
        os.replace(tmp, f)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def install_new(folder_abs, base, tree):
    """Write `tree` as a NEW lab file in folder_abs: base.yaml, or the next free name (base-2, base-3...). Never over an
    existing file: the content goes to a private temporary file and is hard-linked into place, which fails instead of
    replacing when the name was taken meanwhile. Returns the new file's path."""
    for i in range(1, 10000):
        name = base if i == 1 else f"{base}-{i}"
        dst = os.path.join(folder_abs, name + labpath.END)
        if os.path.lexists(dst):
            continue
        tree.getroot().set("name", name)
        try:
            write_lab(dst, tree, new=True)
        except FileExistsError:
            continue
        return dst
    raise Fail(409, "no free name for this lab in that folder")


def need_lab_file(rel_path):
    p = abs_path(labpath.address(rel_path))
    if not labpath.is_lab(p) or not os.path.isfile(p):
        raise Fail(404, "no such lab")
    return p


def known_id(p):
    """The id a lab file nobody can read had at the last look, or None."""
    return next((i for i, r in core.lab_paths().items() if r == rel(p)), None)


def need_stopped(p, lab_id=None):
    """Fail 409 unless every device of the lab is known stopped: reports missing or unreadable are never "stopped" (B1-14)."""
    import live
    lab_id = lab_id or summary(p)["id"]
    live.need_known(lab_id)
    ctl = getattr(sys.modules.get("cluster"), "CTL", None)
    try:
        n = dict(ctl.running_counts()).get(lab_id, 0) if ctl else 0
    except Exception as e:
        raise Fail(409, f"what runs could not be read ({e}): try again")
    if n:
        raise Fail(409, "stop every device of this lab first")


def stop_devices(p, lab_id=None):
    """Stop every device of the lab (on every machine) without touching a file or overlay. Used by the Trash and by the
    real delete. Through the desired state; a member that cannot be reached stops it when back. `lab_id`: of a lab whose
    file nobody can read."""
    unread, lab_id = bool(lab_id), lab_id or summary(p)["id"]
    import logging
    logging.getLogger("engine").info("every device of lab %s is stopped: the lab goes to the trash or is deleted", str(lab_id)[:8])
    if lab_id:
        live.end_starts(lab_id, None if unread else engine.get(p))
    cl = live._cluster()
    return cl.CTL.stop_lab(lab_id) if cl and lab_id else {"stopped": [], "failed": []}


def id_elsewhere(lab_id, path):
    """Another lab file (any folder, the Trash too) carries this id: two copies of one imported lab share it, and the
    devices, links and day-0 files kept under it are that one's too (Antigravity 11)."""
    if not lab_id:
        return False
    me = os.path.realpath(path)
    for root, _, files in os.walk(core.LABS):
        for f in files:
            p = os.path.join(root, f)
            if labpath.names_lab(f) and os.path.realpath(p) != me:
                try:
                    if summary(p)["id"] == lab_id:
                        return True
                except Exception:
                    continue
    return False


def forget_lab(lab_id):
    """After a real delete: its devices leave the members' desired state and the lab is off the list at once."""
    cl = live._cluster()
    if cl and lab_id:
        cl.CTL.lab_deleted(lab_id)
    try:                                                # nothing is wanted of a deleted lab any more: a reboot replays none of it
        import enginev1
        enginev1.WANTED.forget(lab_id)
        enginev1.SINCE.forget(lab_id)                   # and every device's kept state and reason (review 12-02)
    except Exception:
        pass
    try:                                                # and its links' values (data/engine/links/<lab>.json) go with it
        import links
        if lab_id:
            links.store().forget(lab_id)
    except Exception:
        pass
    try:                                                # its devices' day-0 files too (data/engine/day0/<lab>/, step 7)
        import day0files
        if lab_id:
            day0files.store().forget(lab_id)
    except Exception:
        pass
    core._labids["at"] = 0                              # the id list must not show the deleted file again
    try:                                                # and its settings file: device sign-ins, enable secrets, licence text
        if lab_id and re.fullmatch(r"[0-9a-fA-F-]{36}", str(lab_id)) and lab_id not in core.lab_paths():   # (audit M38)
            import checks, experiments
            for what, gone in (("settings", lambda: os.remove(os.path.join(core.DATA, "labs", f"{lab_id}.json"))),
                               ("checks", lambda: checks.forget(lab_id)), ("experiments", lambda: experiments.forget(lab_id)),
                               ("web pages'", lambda: os.remove(os.path.join(core.DATA, "web", f"{lab_id}.json"))),
                               *((d, lambda d=d, i=i: shutil.rmtree(os.path.join(core.DATA, d, i)))
                                 for d in ("topomaps", "snapshots", "configsets", "git") for i in sorted({lab_id, lab_id.lower()}))):
                try:                                    # each on its own: one that stays never keeps the next
                    gone()
                except FileNotFoundError:
                    pass
                except OSError:
                    logging.exception("%s file of deleted lab %s not removed", what, lab_id)
    except Exception:
        logging.exception("settings file of deleted lab %s not removed", lab_id)


def deleted_lab(method, path):
    """(lab file, lab id) when this request to the EVE-compatible API deletes a lab that exists, else None. twinax carries such
    requests for scripts (/eve/...): a delete it carried is told to the members like one of its own (forget_lab)."""
    import urllib.parse
    m = re.fullmatch(r"/api/labs(/.+\.(?:unl|yaml))", urllib.parse.unquote(str(path).split("?")[0])) if method == "DELETE" else None
    f = os.path.normpath(core.LABS + labpath.address(m.group(1))) if m else None
    if not f or not f.startswith(core.LABS.rstrip("/") + "/") or not os.path.isfile(f):
        return None
    try:
        lab_id = summary(f).get("id")
    except Exception:
        lab_id = None
    return (f, lab_id) if lab_id else None


def free_name(folder, base):
    name, i = base, 2
    while os.path.exists(os.path.join(folder, name + labpath.END)):
        name, i = f"{base}-{i}", i + 1
    return name


def write_lab(dst, tree, new=False):
    """new=True: under a name that must be free (FileExistsError and nothing changed when it is taken)."""
    body = labstore.text(tree)                            # made before the file: one nested too deep to write leaves none
    tmp = os.path.join(os.path.dirname(dst), f".{os.path.basename(dst)}.{uuid.uuid4().hex}.twinax.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(tmp, 0o644)
        own_like(tmp, os.path.dirname(dst))
        onewriter.publish(tmp, dst, new)
    finally:
        with contextlib.suppress(FileNotFoundError):      # a full disk
            os.remove(tmp)


def sweep_temps():
    """Half-written files a power cut left beside the labs: only the service's own start calls this, nothing writes yet."""
    for d, _, files in os.walk(core.LABS):
        for f in files:
            if labpath.TEMP.fullmatch(f):
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(d, f))


def move_to(p, folder, name):
    """Move/rename a lab file (stopped lab only), keeping its id; the lab's name attribute follows the file name."""
    need_stopped(p)
    d = abs_path(folder)
    if not os.path.isdir(d):
        raise Fail(404, "no such folder")
    dst = os.path.join(d, name + labpath.END)
    if os.path.exists(dst) and os.path.abspath(dst) != os.path.abspath(p):
        raise Fail(409, f"{rel(dst)} already exists")
    try:
        put_at(p, dst, name)                          # the name is taken in one step: a lab made there since the look
    except FileExistsError:                           # above is never replaced
        raise Fail(409, f"{rel(dst)} already exists")
    return rel(dst)


def put_at(p, dst, name):
    """The lab file `p` becomes `dst`, called `name`. FileExistsError, and nothing changed, when another lab is there."""
    with engine.moving(p):
        _take_name(p, dst, name)


def _take_name(p, dst, name):
    """put_at's work, inside engine.moving. The new name is written in the file where it is, then the file is renamed in one
    step: a cut between two files left the lab twice, under both names with one id (Duet B-409)."""
    tree = labstore.tree(p)
    root, other = tree.getroot(), os.path.abspath(dst) != os.path.abspath(p)
    if other and os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), dst)
    was = root.get("name")
    root.set("name", name)
    write_lab(p, tree)
    if not other:
        return
    try:
        try:
            onewriter.rename_new(p, dst)
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
            write_lab(dst, tree, new=True)                # a folder on another filesystem: nothing renames across the two
            os.remove(p)
    except OSError:
        if os.path.exists(p) and was is not None:         # it stays: under the name it had
            root.set("name", was)
            write_lab(p, tree)
        raise
    own_like(dst, os.path.dirname(dst))


def _free_name(p, folder_abs, base, first=lambda dst: None):
    """The lab file `p` into folder_abs as base.yaml or the next free name, inside engine.moving. `first(dst)` is called
    before each try. -> its new path."""
    for i in range(1, 10000):
        name = base if i == 1 else f"{base}-{i}"
        dst = os.path.join(folder_abs, name + labpath.END)
        if os.path.lexists(dst):
            continue
        first(dst)
        try:
            _take_name(p, dst, name)
        except FileExistsError:
            continue
        return dst
    raise Fail(409, "no free name for this lab in that folder")


def check_name(n):
    n = str(n or "").strip()
    if not NAME_OK.fullmatch(n) or n.startswith("."):       # ".x" is hidden from the list (the API's rule: labdoc.shown_name)
        raise Fail(400, "name: letters, digits, space, - _ . + only, and no . first")
    return n


# ------------------------------------------------------------------ routes
def r_overview(c):
    folder = rel(abs_path(c.q.get("folder") or "/"))    # checked as it will be read: "/alice/../bob" is /bob (round 2, item 3)
    try:
        import policy
        who, f = c.user.get("username", ""), c.user.get("folder") or "/"
        mine = lambda p: policy.folder_ok(who, f, p)
        shown = policy.listing_filter(who, f)
    except ImportError:
        mine, shown = (lambda p: (True, "")), None
    # a folder above a nested home ("/class" for "/class/alice") is listed, filtered, so the account can reach its own
    # labs (review ar20 item 3); it is never written: folder_ok still refuses every other route on it
    way = lambda p: bool(shown) and shown(p, False)
    ok, why = mine(folder)
    # the Trash is everyone's: a locked account sees in it the labs that came from its own folders (look list row 8)
    their_trash = not mine(TRASH)[0]
    if not ok and not way(folder) and not in_trash_path(folder):
        raise Fail(403, why)
    out = overview(folder, c.q.get("deep") == "1")
    if in_trash_path(folder) and their_trash:
        out["labs"] = [x for x in out["labs"] if x.get("from") and mine(x["from"])[0]]
        out["folders"], out["partly"] = [], True          # partly: not the whole Trash, so there is nothing to empty
        return out
    # a locked account sees its folder and Shared only, also in the root's deep listing
    out["labs"] = [x for x in out["labs"] if mine(x["path"])[0]]
    if "trash" in out and their_trash:
        out["trash"] = sum(1 for p, o in origins().items() if mine((o or {}).get("path") or "/")[0] and os.path.isfile(abs_path(p)))
    if shown:                                             # the folder the list opens in for this account (row 6)
        home = policy.home_of(policy.rule(who) or policy.no_entry() or {}, f)[0]
        if home != "/" and os.path.isdir(abs_path(home)):
            out["home"] = home
    out["folders"] = [x for x in out["folders"] if mine(x["path"])[0] or way(x["path"])]
    if "tree" in out:
        out["tree"] = [p for p in out["tree"] if mine(p)[0] or way(p)]
    return out


def r_rename(c):
    may_change(c.user)
    p = need_lab_file(c.body.get("path"))
    allowed(c.user, rel(p))                            # the folder lock on the lab-file routes (review of M-14)
    return {"path": move_to(p, rel(os.path.dirname(p)), check_name(c.body.get("name")))}


def r_move(c):
    may_change(c.user)
    p = need_lab_file(c.body.get("path"))
    dest = rel(abs_path(c.body.get("folder") or "/"))  # normalised before the check (round 2, item 3: "/alice/../bob")
    allowed(c.user, rel(p), dest.rstrip("/") + "/" + os.path.basename(p))
    return {"path": move_to(p, dest, labpath.name(p))}


def r_clone(c):
    may_change(c.user)
    p = need_lab_file(c.body.get("path"))
    allowed(c.user, rel(p))                            # the copy goes beside it: same folder
    engine.get(p).flush()
    folder = os.path.dirname(p)
    base = re.sub(r"[^A-Za-z0-9_ .+-]+", "_", labpath.name(p)).strip(" .")[:55] or "lab"      # a long or foreign name can be copied too
    name = free_name(folder, check_name(c.body.get("name") or base + "-copy"))
    tree = labstore.tree(p)
    root = tree.getroot()
    old_id = root.get("id")
    import labfile
    also = {k: v for k, v in labfile.beside(old_id, root).items() if k != "day0"}     # its cables' look and quality, its workbook, its config sets
    fresh(root, name)                                  # a copy must not share its id or QEMU uuids with the original
    dst = install_new(folder, name, tree)              # its name, or the next free one when it was taken meanwhile
    left = labfile.put(root.get("id"), root, also).get("left_out")
    return {"path": rel(dst), **_day0_follow(old_id, root.get("id")), **({"left_out": left} if left else {})}


def _day0_follow(old_id, new_id, nodes=None):
    """The devices' day-0 files go with a cloned or imported lab (data/engine/day0/<id>/, step 7, review 1 item 2).
    -> {"day0": {"copied": n}} or {"day0": {"error": sentence}} for the answer (review 2, item 4)."""
    try:
        import day0files
        return {"day0": {"copied": len(day0files.store().copy(old_id, new_id, nodes))}}
    except Exception as e:
        logging.exception("day-0 files of %s not copied to %s", old_id, new_id)
        return {"day0": {"error": f"the devices' day-0 texts were not copied: {e}"}}


def same_devices(old_id, tree):
    """The node numbers of an imported lab file that are still the same device in the lab that holds its old id here
    (same template and name): only their day-0 files are copied (review 2, item 5). [] when that lab is gone."""
    try:
        old = core.lab_paths([old_id]).get(old_id)
        now = labstore.read(core.LABS + old).view()["nodes"] if old else {}
    except Exception:
        return []
    out = []
    for n in tree.getroot().iter("node"):
        nid = int(n.get("id")) if unl._digits(n.get("id") or "") else None   # "²" passes isdigit(), not int()
        o = now.get(nid) if nid is not None else None
        if o and o.get("template") == n.get("template") and o.get("name") == n.get("name"):
            out.append(nid)
    return out


def may_change(user):
    """The role's rule (a "user" never changes labs). The open lab's own list is not asked: these routes act on the lab or
    folder their body names, which allowed() judges, rights per lab included."""
    live.can_edit(dict(user, lab_level=None))


def allowed(user, *paths):
    """The folder-lock rule (policy.decide) for the lab paths an operation writes: Restore, rename, move, clone, trash, the
    folder routes and import (the others closed by the review of audit M-14, 12-04)."""
    try:
        import policy
    except ImportError:
        return
    for p in paths:
        ok, why = policy.decide(user.get("username", ""), user.get("folder") or "/", str(user.get("tenant", "0")), "POST", "/api/labs" + p, None)
        if not ok:
            raise Fail(403, why)


def unreadable_file(path):
    """The lab file at this address when nobody can read it (damaged, or an older one that stays as it is), else None: it
    is moved and deleted as the file it is."""
    p = abs_path(str(path or ""))
    if p.endswith(labpath.OLD) and os.path.isfile(p) and labconvert.left(p):
        return p
    p = abs_path(labpath.address(str(path or "")))
    if not labpath.is_lab(p) or not os.path.isfile(p):
        return None
    try:
        labstore.tree(p)
        return None
    except Exception:
        return p


def move_file(p, folder, first=lambda dst: None):
    """The file as it is into `folder`, under its own name or the next free one: never over another. `first(dst)` is called
    before each try. -> its new path."""
    base, end = os.path.splitext(os.path.basename(p))
    for i in range(1, 10000):
        dst = os.path.join(folder, (base if i == 1 else f"{base}-{i}") + end)
        if os.path.lexists(dst):
            continue
        first(dst)
        with contextlib.suppress(FileExistsError):
            os.link(p, dst)
            os.remove(p)
            return dst
    raise Fail(409, "no free name there")


def r_trash(c):
    may_change(c.user)
    p = unreadable_file(c.body.get("path"))
    broken = p is not None
    p = p or need_lab_file(c.body.get("path"))
    allowed(c.user, rel(p))
    if in_trash_path(rel(os.path.dirname(p))):
        raise Fail(400, "already in the trash")
    if broken:                                        # its devices are those the last look knew; without one only the file goes
        lab_id = known_id(p)
        if lab_id and id_elsewhere(lab_id, p):
            lab_id = None
        if lab_id:
            stop_devices(p, lab_id)
        with TRASH_LOCK, engine.moving(p):
            if lab_id:
                need_stopped(p, lab_id)
            t = abs_path(TRASH)
            os.makedirs(t, exist_ok=True)
            own_like(t, os.path.dirname(t.rstrip("/")))
            came, d = rel(p), origins()
            def record(dst):                          # before it goes, as below
                d[rel(dst)] = {"path": came, "id": lab_id}
                save_origins(d)
            dst = move_file(p, t, record)
            if lab_id:                                # still a lab that exists: its disks are not swept
                core._labids["map"][lab_id] = rel(dst)
        return {"path": rel(dst)}
    shared = id_elsewhere(summary(p)["id"], p)        # trash stops the devices (here and on members), keeps every file;
    if not shared:                                    # never those of another copy of this lab, which runs them (agy 11)
        stop_devices(p)
    with TRASH_LOCK:
        if not shared:
            need_stopped(p)
        t = abs_path(TRASH)
        os.makedirs(t, exist_ok=True)
        own_like(t, os.path.dirname(t.rstrip("/")))
        with engine.moving(p):
            came, d, lab_id = rel(p), origins(), summary(p)["id"]
            def record(dst):                          # before the lab goes: one that fails leaves it where it was, never a
                d[rel(dst)] = {"path": came, "id": lab_id}     # trashed lab without its way back
                save_origins(d)
            dst = _free_name(p, t, labpath.name(p), record)
        return {"path": rel(dst)}


def r_restore(c):
    """Put a trashed lab back where it came from: its folder (made again if it was removed since) and its name, or the
    next free name there when that name is taken now. A lab trashed before origins were kept goes to the top folder.
    A Trash entry belongs to the folder it came from: whoever may write there may restore it (folder lock)."""
    may_change(c.user)
    broken = unreadable_file(c.body.get("path"))
    p = broken or abs_path(labpath.address(c.body.get("path")))
    if not in_trash_path(rel(os.path.dirname(p))) or not broken and not labpath.is_lab(p):
        raise Fail(400, "this lab is not in the trash")
    with TRASH_LOCK:
        d = origins()
        came = (d.get(rel(p)) or {}).get("path")
        folder, base = (os.path.dirname(came) or "/", labpath.name(came)) if came else ("/", labpath.name(p))
        if in_trash_path(folder):
            folder = "/"
        allowed(c.user, rel(p) if not came else came, (folder.rstrip("/") or "") + "/" + base + labpath.END)   # before anything is read or moved
        if not os.path.isfile(p):
            raise Fail(404, "no such lab")
        if not broken:
            need_stopped(p)
        dst_dir = abs_path(folder)
        if not os.path.isdir(dst_dir):
            os.makedirs(dst_dir, exist_ok=True)
            own_like(dst_dir, os.path.dirname(dst_dir.rstrip("/")))
        with engine.moving(p):
            if broken:
                lab_id = known_id(p)
                dst = move_file(p, dst_dir)
                if lab_id:
                    core._labids["map"][lab_id] = rel(dst)
            else:
                dst = _free_name(p, dst_dir, base)
        if d.pop(rel(p), None) is not None:
            save_origins(d)
        return {"path": rel(dst)}


def r_empty_trash(c):
    """Delete every lab in the Trash for good. Each file is handled under TRASH_LOCK, so a Restore in another tab either
    takes the lab out first (it is then skipped) or finds it gone; a lab is forgotten (members, wanted state, link
    values) only when this call's own delete of it succeeded (review round 2, 12-02)."""
    may_change(c.user)
    allowed(c.user, TRASH + "/x.yaml")                  # refused before a device is stopped, not at the first delete
    t = abs_path(TRASH)
    gone = []
    for f in (os.listdir(t) if os.path.isdir(t) else []):
        if labpath.names_lab(f) and unreadable_file(f"{TRASH}/{f}"):       # a lab nobody can read: only its file is left to go
            with TRASH_LOCK:
                d = origins()                                      # while its file is there: that keeps its own name in it
                engine.forget(os.path.join(t, f))
                with contextlib.suppress(FileNotFoundError):
                    os.remove(os.path.join(t, f))
                    gone.append(f)
                if d.pop(f"{TRASH}/{f}", None) is not None:
                    save_origins(d)
            continue
        if not labpath.is_lab(f):
            continue
        p = os.path.join(t, f)
        with TRASH_LOCK:
            if not os.path.isfile(p):                          # restored or deleted meanwhile: not ours to delete
                continue
            lab_id = summary(p)["id"]
            shared = id_elsewhere(lab_id, p)                   # another copy of this lab lives on: its devices and records too
            if not shared:
                stop_devices(p)                                # a device left running must not outlive its lab
            engine.forget(p)
            r = core.eve(f"/api/labs{TRASH}/{f}", c.cookie, "DELETE")       # also removes the node folders
            if r.get("status") != "success":
                if os.path.exists(p):
                    raise Fail(500, f"could not delete {f}: {r.get('message')}")
                continue                                       # gone, but not by this call: nothing to forget
            gone.append(f)
            if not shared:
                forget_lab(lab_id)
            d = origins()
            if d.pop(f"{TRASH}/{f}", None) is not None:
                save_origins(d)
    return {"deleted": gone}


def sub_folder(user, folder, sub):
    """The folder `sub` ("CCNP/week 1", from an archive) under `folder`, made where it is not there yet, each name as this
    server takes them (its other characters become _)."""
    d = folder
    for part in [p for p in sub.split("/") if p]:
        d = os.path.join(d, check_name(re.sub(r"[^A-Za-z0-9_ .+-]+", "_", part).strip(" .")[:60] or "folder"))
        allowed(user, rel(d))
        if not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
            own_like(d, os.path.dirname(d))
    return d


def r_folder(c):
    may_change(c.user)
    parent, name = os.path.split(str(c.body.get("path") or "").rstrip("/"))
    d = abs_path(os.path.join(parent, check_name(name)))
    allowed(c.user, rel(d))
    os.makedirs(d, exist_ok=True)
    own_like(d, os.path.dirname(d.rstrip("/")))
    return {"path": rel(d)}


def r_folder_delete(c):
    may_change(c.user)
    d = abs_path(c.body.get("path"))
    allowed(c.user, rel(d))
    if d == core.LABS or d == abs_path(TRASH):
        raise Fail(400, "this folder cannot be deleted")
    import labswap
    why = labswap.remove_folder(d)                   # a lab in either format (audit B01), also one made meanwhile (C23)
    if why:
        raise Fail(409, f"the folder stays: {why}")
    return {"deleted": rel(d)}


EXTRA_ROUTES[("GET", "/labs/overview")] = r_overview
EXTRA_ROUTES[("POST", "/labs/rename")] = r_rename
EXTRA_ROUTES[("POST", "/labs/move")] = r_move
EXTRA_ROUTES[("POST", "/labs/clone")] = r_clone
EXTRA_ROUTES[("POST", "/labs/trash")] = r_trash
EXTRA_ROUTES[("POST", "/labs/empty-trash")] = r_empty_trash
EXTRA_ROUTES[("POST", "/labs/restore")] = r_restore
EXTRA_ROUTES[("POST", "/labs/folder")] = r_folder
EXTRA_ROUTES[("POST", "/labs/folder/delete")] = r_folder_delete


# ------------------------------------------------------------------ import (a lab file, .yaml or .unl, or a zip / tar.gz holding some)
IMPORT_DIR = core.DATA + "/lab-import"
_ID = re.compile(r"[0-9a-f]{32}")


def fresh(root, name):
    """A lab about to become a new one here: its own id and name, and QEMU uuids it shares with no other."""
    root.set("id", str(uuid.uuid4()))
    root.set("name", name)
    for n in root.iter("node"):
        if n.get("uuid"):
            n.set("uuid", str(uuid.uuid4()))


def plain_notes(root):
    """Notes an older page saved percent-encoded under their base64 (the example labs, 12-20): undone when the whole note is, so the
    lab's file holds them as text. The app's lib/texts.js b64d shows the labs already here the same way."""
    for d in root.iterfind("objects/textobjects/textobject/data"):
        try:
            t = base64.b64decode(d.text or "", validate=True).decode()
            if re.match(r"\s*%3C", t, re.I):
                d.text = base64.b64encode(urllib.parse.unquote(t, errors="strict").encode()).decode()
        except ValueError:                            # not base64, or not text: kept as it came
            pass


def add_lab(folder, file_name, data, notes=None):
    """Check one lab file (either format), give it a fresh id and free name, and write it into `folder`. Returns its path;
    what of the file could not go in is added to `notes`, a sentence each."""
    try:
        lab = labstore.parse(data, file_name)
    except labstore.LabFormatError as e:
        raise Fail(400, f"{file_name} is not a valid lab file ({str(e).removeprefix(file_name + ': ')})")
    folder = folder() if callable(folder) else folder         # made only for a lab that can be read (Duet V-26)
    tree, root = lab.tree, lab.tree.getroot()
    base = re.sub(r"[^A-Za-z0-9_ .+-]+", "_", root.get("name") or labpath.name(file_name)).strip(" .")[:60] or "Imported lab"
    name = free_name(folder, base)
    old_id = root.get("id")
    fresh(root, name)
    plain_notes(root)
    same = same_devices(old_id, tree)                 # before the new file exists: the old lab's devices as they are now
    dst = install_new(folder, name, tree)             # never over a lab made under that name meanwhile
    if lab.beside:                                    # the file carries its own cable looks, cable quality, day-0 texts and workbook
        import labfile
        got = labfile.put(root.get("id"), root, lab.beside)
        if notes is not None:
            notes += [f"{name}: {x}" for x in got.get("left_out", [])]
            notes += [f"{name}: {r['file']} of {r['node']}: {r['why']}" for r in got.get("day0", {}).get("refused", [])]
    elif same:
        _day0_follow(old_id, root.get("id"), same)    # a lab of this server imported again keeps its devices' day-0 files
    return rel(dst)


def r_import(c):
    """Chunked upload: body {id: 32 hex, offset, data: base64 (<= 8 MiB raw), last, folder}. The last chunk imports."""
    may_change(c.user)
    b = c.body
    if not _ID.fullmatch(str(b.get("id"))):
        raise Fail(400, "id must be 32 hex characters")
    try:
        chunk, offset = base64.b64decode(b.get("data") or "", validate=True), int(b.get("offset", -1))
    except ValueError:
        raise Fail(400, "data must be base64 and offset a number")
    if len(chunk) > 8 << 20:
        raise Fail(413, "chunk larger than 8 MiB")
    folder = abs_path(b.get("folder") or "/")
    allowed(c.user, rel(folder).rstrip("/") + "/x.yaml")
    if not os.path.isdir(folder):
        raise Fail(404, "no such folder")
    os.makedirs(IMPORT_DIR, exist_ok=True)
    if offset == 0:                                  # what an import cut by a closed page left: nobody goes on with it
        for old in os.listdir(IMPORT_DIR):
            with contextlib.suppress(OSError):
                if old.endswith(".part") and time.time() - os.path.getmtime(os.path.join(IMPORT_DIR, old)) > 86400:
                    os.remove(os.path.join(IMPORT_DIR, old))
    part = os.path.join(IMPORT_DIR, b["id"] + ".part")
    size = os.path.getsize(part) if os.path.exists(part) else 0
    if offset != size:
        raise Fail(409, f"expected offset {size}")
    if size + len(chunk) > store.IMPORT_CAP:
        os.path.exists(part) and os.remove(part)
        raise Fail(413, "the file is larger than 200 MB")
    with open(part, "ab") as f:
        f.write(chunk)
    if not b.get("last"):
        return {"received": size + len(chunk)}
    try:
        data = open(part, "rb").read()
    finally:
        os.remove(part)
    notes, made, first = [], [], None
    for n, d in store.extract_labs(data, folders=True):
        sub, n = os.path.split(n)
        try:
            made.append(add_lab(lambda: sub_folder(c.user, folder, sub), n, d, notes))
        except Fail as e:                        # the others still come in (final audit B-13)
            first = first or e
            notes.append(e.msg)
    if not made:
        raise first
    return {"imported": made, **({"left_out": notes} if notes else {})}


EXTRA_ROUTES[("POST", "/labs/import")] = r_import

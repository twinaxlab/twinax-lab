"""Save a device as a new image, shrink an image, edit a disk's files offline (lane L6e, inventory row #90; spec F13).

Save as image: a stopped QEMU device's disks (its overlays over its image) become a NEW image of the same device type in
twinax's image folder (contract C5, `imagepaths.dir_of`): each overlay flattened into one standalone qcow2 (qemu-img
convert reads through the base), checked and compared with the device's disk; image files the device never wrote are
copied as they are. The original image and every other device that uses it are only read. The work runs on the machine
that holds the device's disk: here for this server's devices (this server's own agent), on the member
for a member's device (its agent flattens and checks there, agent/l6e_disks.py), and the result is brought into the image
store with its sha256 verified. The copy a member synced to this server is never the source (it can be older than the
member's disk). Optionally the device then uses the new image: its image is set and its own disk wiped (what it held is
in the new image, proven by the compare); internal snapshots in its disk are dropped only when asked.

Shrink: lossless by default (the guest sees the same bytes, so every device disk over the image stays valid); deep
(free space inside the guest dropped, virt-sparsify) only where libguestfs is installed and no lab uses the image.

Offline editing: list, read, write and remove files inside an image no lab uses (read-only when one does) or inside a
stopped device's own disk, wherever that disk is; libguestfs where installed, else qemu-nbd (agent/l6e_disks.py).

While a device's disk is being saved or edited, its start, reload and wipe wait with a sentence (`refuse_held`, called
by live.power). Never on a running device: refused before, and qemu-img's own lock refuses it during.
Routes under /api/twinax/l6e/ (EXTRA_ROUTES)."""
import glob, hashlib, json, logging, os, re, shutil, sys, threading, uuid

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
import l6e_disks as disks  # noqa: E402

import core  # noqa: E402
import imagepaths  # noqa: E402
import labpath, labstore  # noqa: E402
from core import EXTRA_ROUTES, Fail  # noqa: E402
from jobs import Busy, Jobs  # noqa: E402

log = logging.getLogger("l6e")
KIND = "qemu"
PART = ".l6e-part"                         # a new image's folder while it is being made: never listed, never served
MINE = ".l6e-staging"                       # the mark inside such a folder, taken out just before it becomes the image: only a
                                            # folder that holds it is ever swept. An image a user named "x.l6e-part" had its
                                            # disks deleted at every start of the service (Codex part 3, D18)


def _stage(path):
    os.makedirs(path)
    open(os.path.join(path, MINE), "w").close()


def _publish(tmp, final):
    os.remove(os.path.join(tmp, MINE))
    os.rename(tmp, final)
NAME_MAX = 120
JOBS = Jobs()
FLATTEN_READ_S = 120                       # the agent sends a progress line at least every 5 s while it flattens
FETCH_READ_S = 300
_held, _held_lock = {}, threading.Lock()
_own = threading.local()                   # the holder's own verb (the switch's wipe, on its thread) passes its hold


# ---------------------------------------------------------------- devices held while their disk is worked on
def held_why(lab_id, nid):
    with _held_lock:
        return _held.get((str(lab_id), int(nid)))


class hold:
    """(lab_id, node) is being worked on: its start, reload and wipe wait (refuse_held). Two works on one device: the
    second is refused."""

    def __init__(self, lab_id, nid, why):
        self.k, self.why = (str(lab_id), int(nid)), why

    def __enter__(self):
        with _held_lock:
            if self.k in _held:
                raise Fail(409, f"node {self.k[1]}: {_held[self.k]}")
            _held[self.k] = self.why
        return self

    def __exit__(self, *a):
        with _held_lock:
            _held.pop(self.k, None)


class passing:
    """The work that holds (lab_id, node) runs its own verb on it (the switch's wipe): on this thread only, the hold lets
    that verb through; everyone else still waits."""

    def __init__(self, lab_id, nid):
        self.k = (str(lab_id), int(nid))

    def __enter__(self):
        _own.keys = getattr(_own, "keys", frozenset()) | {self.k}
        return self

    def __exit__(self, *a):
        _own.keys = getattr(_own, "keys", frozenset()) - {self.k}


def refuse_held(lab, lab_id, nodes, action, by):
    """live.power's check before a start, reload or wipe: devices whose disk is being saved or edited are left out with
    their sentence (shown on the canvas); the rest goes on. Only held devices asked: 409 with the sentence."""
    own = getattr(_own, "keys", frozenset())
    held = {n: w for n in nodes for w in [held_why(lab_id, n)] if w and (str(lab_id), int(n)) not in own}
    if not held:
        return nodes
    import live
    for n, why in held.items():
        reason = f"not {'started' if action in ('start', 'reload') else 'wiped'}: {why}"
        live._result(lab_id, n, action, False, "failed", reason)
        live.emit_state(lab, {"op": "state", "node": n, "state": "failed", "action": action, "reason": reason, "unstarted": True}, by)
    rest = [n for n in nodes if n not in held]
    if not rest:
        raise Fail(409, next(iter(held.values())))
    return rest


# ---------------------------------------------------------------- names and the image store
def version_of(image, template):
    return image[len(template) + 1:] if template and image.startswith(template + "-") and len(image) > len(template) + 1 else image


def safe_part(text):
    return re.sub(r"-{2,}", "-", re.sub(r"[^A-Za-z0-9._+-]", "-", str(text or ""))).strip("-.") or "saved"


def family_of(node):
    """The image family a saved image of this device is named after: its device type, or for a device of several VMs
    (L6d bundles: vmxpair, vqfxpair, timosdist) its control part's family (vmxvcp-...), the folders a bundle's images
    are offered from and its partners (VFP, PFE, cards) are matched to."""
    t = str(node.get("template") or "")
    try:
        import l6d_multivm
    except ImportError:
        return t
    return l6d_multivm.config_family(t, node.get("image") or "") if l6d_multivm.is_bundle(t) else t


def default_version(node):
    """What the popup opens with: the image's version and the device's name (vios-15.6 + R1 -> 15.6-R1)."""
    return safe_part(f"{version_of(node.get('image') or '', family_of(node))}-{node.get('name') or 'device'}")[:60]


def partner_copies(node, name, root=None):
    """[(partner image to make, the installed one it copies)] for a bundle saved as `name`: each non-control part keeps
    the partner image it had (l6d_multivm.partner_image matches a partner by the control image's version, so the new
    version gets its own folder of the very partner the device ran with). [] for every other device, and when the
    partner the new name finds is already the same one."""
    image, names, out = str(node.get("image") or ""), _names(root), []
    for mv, ctl, p, was in _partners(node.get("template"), image, names):
        if mv.partner_image(p, ctl, name, names + [name]) != was:
            out.append((f"{p['family']}-{name[len(ctl) + 1:]}", was))
    return out


def _names(root=None):
    return sorted({n for r in imagepaths.roots(root, _legacy()) for n in _listdirs(os.path.join(r, KIND))})


def _partners(t, image, names):
    """[(l6d_multivm, control family, part, its image)]: the other images a device of several VMs runs on."""
    try:
        import l6d_multivm as mv
    except ImportError:
        return []
    t, image = str(t or ""), str(image or "")
    if not mv.is_bundle(t):
        return []
    ctl = mv.config_family(t, image)
    variant = next((v for v in mv.BUNDLES[t]["variants"] if v["control"] == ctl), None)
    out = [(mv, ctl, p, mv.partner_image(p, ctl, image, names)) for p in (variant or {}).get("parts", [])[1:]]
    return [x for x in out if x[3] and x[3] != image]     # none, or the control image itself (SR OS cards)


def _runs_on(image, template, own, names):
    """Does a device of this type and image have a disk on `image`? Its own, or a part's (final audit, Duet B-613: the
    forwarding part of a vMX counted as unused, and its files could be changed under a running lab)."""
    return own == image or any(x[3] == image for x in _partners(template, own, names))


def _listdirs(d):
    try:
        return [n for n in os.listdir(d) if os.path.isdir(os.path.join(d, n)) and not n.endswith(PART)]
    except OSError:
        return []


def _legacy(legacy=None):
    return imagepaths.LEGACY if legacy is None else legacy     # read at call time: an existing EVE-NG folder (move-in)


def image_exists(name, root=None, legacy=None):
    return any(os.path.exists(os.path.join(r, KIND, name)) for r in imagepaths.roots(root, _legacy(legacy))) or \
        os.path.exists(imagepaths.dir_of(KIND, name, root) + PART)


def new_name(template, version, root=None, legacy=None):
    """<template>-<version>: the device type's folder naming (the device list finds it under the same type)."""
    template, version = str(template or ""), str(version or "").strip()
    if not imagepaths.NAME_OK.match(template):
        raise Fail(409, "this device has no device type to name a new image after")
    name = f"{template}-{version}"
    if not version or not imagepaths.NAME_OK.match(version) or len(name) > NAME_MAX:
        raise Fail(400, "name: letters, digits and . _ + - only, starting with a letter or digit")
    if name.endswith((PART, ".part")):                         # the ending of a folder still being made (D18)
        raise Fail(400, f"a name cannot end in {PART} or .part: those mark images still being made")
    if image_exists(name, root, legacy):
        raise Fail(409, f"an image named {name} is already there: pick another name")
    return name


def image_dir(name, root=None, legacy=None):
    """(folder, in twinax's folder?) of an installed image; Fail 404 when no folder has it."""
    if not imagepaths.NAME_OK.match(str(name or "")):
        raise Fail(400, "bad image name")
    for i, r in enumerate(imagepaths.roots(root, _legacy(legacy))):
        d = os.path.join(r, KIND, name)
        if os.path.isdir(d):
            return d, i == 0
    raise Fail(404, f"no image {name}")


def disk_files(d):
    """The disk files of an image folder (what shrink and the editor work on): qcow2 or raw by their own header."""
    out = []
    for f in sorted(os.listdir(d)):
        p = os.path.join(d, f)
        if imagepaths.NAME_OK.match(f) and os.path.isfile(p) and not f.endswith((".part", ".sha256", ".iso", ".md5", ".txt", ".json", ".yml", ".yaml")):
            if disks.fmt_of(p) == "qcow2" or f.endswith((".img", ".raw")):
                out.append(f)
    return out


def sweep(root=None):
    """What a service that stopped mid-way left in twinax's image folder: a new image's folder (never finished, nothing
    else is in it) and a shrink's copy beside its image (the image itself was never touched). Shrink never writes a
    moved-in folder, so only twinax's is looked at."""
    base = os.path.join(root or imagepaths.IMAGES_ROOT, KIND)
    try:
        names = os.listdir(base)
    except OSError:
        return
    for n in names:
        if n.endswith(PART):
            if os.path.isfile(os.path.join(base, n, MINE)):
                shutil.rmtree(os.path.join(base, n), ignore_errors=True)
            else:                                            # not one of ours (or from before the mark): never deleted
                log.warning("image folder %s ends like an unfinished save of an image but is not one: left as it is", n)
            continue
        for f in glob.glob(os.path.join(glob.escape(os.path.join(base, n)), "*.shrink.part")):
            try:
                os.remove(f)
            except OSError:
                pass


# ---------------------------------------------------------------- which labs use an image
_lab_cache = {}


def labs_using(image, labs_root=None, unread=None):
    """[(lab file, node id)] of every QEMU device in every lab (the Trash too: a trashed lab may come back) whose image is
    `image`. Lab files are read again only when they changed. `unread` (a list) gets the lab files that could not be read:
    a change that would alter an image under its users asks for none, since such a lab may use it (Codex part 3, D20)."""
    out, seen, names = [], set(), _names()
    # a folder that cannot be read may hold labs that use it: said in `unread`, never dropped from both (12-09, C14)
    walk_err = (lambda e: unread.append(e.filename)) if unread is not None else None
    for d, _, files in os.walk(labs_root or core.LABS, onerror=walk_err):
        for f in files:
            p = os.path.join(d, f)
            if not labpath.names_lab(f) or labpath.foreign(p):
                continue
            seen.add(p)
            try:
                m = os.stat(p).st_mtime_ns
                hit = _lab_cache.get(p)
                if not hit or hit[0] != m:
                    hit = _lab_cache[p] = (m, _images_of(p))
            except (OSError, ValueError, SyntaxError, TypeError):      # one lab that cannot be read never stops the list
                if unread is not None:
                    unread.append(p)
                continue
            out += [(p, n) for n, img, t in hit[1] if _runs_on(image, t, img, names)]
    for p in set(_lab_cache) - seen:
        _lab_cache.pop(p, None)
    return out


def _images_of(path):
    # a node written without an id (a hand-made or damaged lab, one in the Trash) still uses its image: counted, as
    # node 0. Its missing id raised, and every image tool answered an error 500 for it (audit 12-08, M21)
    num = lambda v: int(v) if str(v or "").isdigit() else 0
    return [(num(n.get("id")), n.get("image"), n.get("template")) for n in labstore.tree(path).iter("node") if n.get("type") == KIND]


def running_users(image, strict=False):
    """Running devices (any machine, any builder) whose image is `image`: [(lab_id, node)]. strict: for a check before a
    change (a failed read of the members refuses, never "none")."""
    out, names = [], _names()
    for r in core.running_rows(strict=strict):
        lab = core.lab_paths([r["lab_id"]]).get(r["lab_id"])
        n = (core.lab_nodes(lab).get(str(r["node"])) or {}) if lab else {}
        if _runs_on(image, n.get("template"), n.get("image"), names):
            out.append((r["lab_id"], r["node"]))
    return out


# ---------------------------------------------------------------- a member's agent (agent/l6e_disks.py routes)
class Agent:
    """The routes of one member's agent, on the cluster's own connection (master certificate, the member's pinned one)."""

    def __init__(self, mid, cl=None, session=None):
        self.cl = cl or _cluster()
        self.m = self.cl.CTL.store.get(mid)
        if not self.m:
            raise Fail(409, "the machine that holds this device's disk is not in the cluster any more")
        self.name = getattr(self.m, "name", "") or mid
        self.session = session or self.cl.pairing.Session

    def _open(self, timeout=5):
        cert, key = self.cl.pki.server_files(self.cl.CTL.dir)
        try:
            s = self.session(self.m.dial or self.m.addr, int((self.m.caps or {}).get("agent_port") or self.cl.CTL.agent_port), timeout,
                             client=(cert, key))
        except Exception as e:
            raise Fail(503, f"{self.name} did not answer: {e}")
        if self.m.fp and s.fp != self.m.fp:
            s.close()
            raise Fail(503, f"{self.name} did not show its own certificate")
        return s

    def _said(self, code, d):
        why = (d or {}).get("error") or f"HTTP {code}"
        if code == 404 and why == "unknown":                  # agent/pairing.py's answer to a route it does not have
            return Fail(409, f"the agent on {self.name} is older than image saving: update that machine's agent")
        return Fail(code if 400 <= code < 600 else 502, f"{self.name}: {why}")

    def call(self, path, body, timeout=600):
        s = self._open(timeout)
        try:
            code, d = s.call(path, body)
        except Exception as e:
            raise Fail(503, f"{self.name} did not answer: {e}")
        finally:
            s.close()
        if code != 200:
            raise self._said(code, d)
        return d

    def flatten(self, lab_id, nid, files, job, progress=None):
        """-> [{"file", "size", "sha256"}] once the member flattened and checked every disk."""
        s = self._open()
        try:
            r = s.stream("/l6e/flatten", {"lab": lab_id, "node": int(nid), "files": files, "job": job}, read_timeout=FLATTEN_READ_S)
            if r.status != 200:
                try:
                    d = json.loads(r.read() or b"{}")
                except ValueError:
                    d = {}
                raise self._said(r.status, d)
            last = None
            while True:
                line = r.readline()
                if not line:
                    break
                try:
                    last = json.loads(line)
                except ValueError:
                    continue
                if "pct" in last and progress:
                    progress(last["pct"])
            if not last or "ok" not in last:
                raise Fail(503, f"{self.name} stopped answering before the disk was saved")
            if not last["ok"]:
                raise Fail(409, f"{self.name}: {last.get('error')}")
            return last["files"]
        except (OSError, ValueError) as e:
            raise Fail(503, f"{self.name} stopped answering: {e}")
        finally:
            s.close()

    def fetch(self, job, f, dst, want_sha, want_size):
        """The member's file into `dst`, its sha256 computed as it arrives and matched with the member's and the flatten's."""
        part = dst + ".part"
        s = self._open()
        try:
            r = s.stream("/l6e/fetch", {"job": job, "file": f}, read_timeout=FETCH_READ_S)
            if r.status != 200:
                try:
                    d = json.loads(r.read() or b"{}")
                except ValueError:
                    d = {}
                raise self._said(r.status, d)
            said = r.getheader("X-Sha256")
            h, n = hashlib.sha256(), 0
            with open(part, "wb") as out:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    h.update(chunk)
                    out.write(chunk)
                    n += len(chunk)
                out.flush()
                os.fsync(out.fileno())
            got = h.hexdigest()
            if n != want_size or got != want_sha or said != want_sha:
                raise Fail(502, f"{f} from {self.name} did not arrive whole (sha256 or size differ): nothing was kept")
            os.replace(part, dst)
            return got
        except OSError as e:
            raise Fail(503, f"{f} could not be brought from {self.name}: {e}")
        finally:
            s.close()
            try:
                os.remove(part)
            except OSError:
                pass

    def drop(self, job):
        try:
            self.call("/l6e/drop", {"job": job}, timeout=30)
        except Fail as e:
            log.warning("job %s not dropped on %s (it goes by itself after a day): %s", job, self.name, e)


def _cluster():
    import live
    cl = live._cluster()
    if not cl:
        raise Fail(409, "this server has no cluster: the device's disk cannot be on another machine")
    return cl


# ---------------------------------------------------------------- one device
def device(c):
    """(path, lab, lab_id, tenant, labname, nid, node) of the device a request names."""
    import snapshots
    path, lab, lab_id, tenant, labname = snapshots.lab_ctx(c)
    try:
        nid = int((c.body if c.body else c.q).get("node") or 0)
    except (TypeError, ValueError):
        raise Fail(400, "node: a number")
    node = snapshots.node_of(lab, nid)
    return path, lab, lab_id, tenant, labname, nid, node


def where(lab, lab_id, tenant, nid):
    """("here", device folder) or ("member", member id), after the device was found stopped. Fail otherwise."""
    import live, snapshots
    running = snapshots.running_here(lab, tenant)
    if nid in running or nid in live.remote_running(lab):
        raise Fail(409, f"node {nid} is running: stop it first")
    m = snapshots.on_member(lab_id, nid, tenant, running)
    if m and m.startswith("a member ("):
        raise Fail(409, f"node {nid}'s disk is on no machine now, only in the copy kept on this server: start it once, stop it, "
                        "then save it")
    cl = live._cluster()
    if cl and cl.CTL.owes_wipe(m or cl.CTL._own_agent_id(), lab_id, nid):     # (what is written there goes with it at the next start)
        raise Fail(409, f"node {nid}'s disk is an old one, about to be deleted: start the device once, stop it, then do this")
    if m:
        return "member", m
    return "here", snapshots.node_dir(tenant, lab_id, nid)


def base_files(node):
    image = node.get("image") or ""
    rows = imagepaths.files_of(KIND, image, legacy=_legacy())
    if not rows:
        raise Fail(409, f"its image {image or '(none)'} is not on this server")
    return image, [f for f, _ in rows]


def overlay_of(d, f):
    return os.path.join(d, os.path.splitext(f)[0] + ".qcow2")


def preflight(lab, lab_id, tenant, nid, node, agent=None):
    """What the popup opens with: names, where the disk is, which files are flattened or copied, snapshots that a switch
    would drop, and why it cannot be done (`why`), if so."""
    if node.get("type") != KIND:
        return {"node": nid, "why": "only QEMU devices are saved as images"}
    image, files = base_files(node)
    out = {"node": nid, "name": node.get("name"), "template": family_of(node), "image": image,     # template: the new
           "version": default_version(node), "files": files}                                            # name's fixed part
    kind, at = where(lab, lab_id, tenant, nid)
    if kind == "here":
        info = disks.disk_info(at, files, _qemu_img(lab_id, nid))
        out["where"] = "this server"
    else:
        ag = agent(at) if agent else Agent(at)
        got = ag.call("/l6e/info", {"lab": lab_id, "node": nid, "files": files})
        if got.get("busy"):
            raise Fail(409, f"node {nid} is starting or running on {ag.name}: stop it first")
        info, out["where"] = got.get("disks") or {}, ag.name
    out["disks"] = info
    out["snapshots"] = sorted({s for v in info.values() for s in v.get("snapshots") or []})
    out["size"] = sum(v.get("size") or 0 for v in info.values())
    if not any(v.get("overlay") for v in info.values()):
        out["why"] = f"{node.get('name')} has not changed its image yet (it never started): there is nothing to save"
    return out


def _qemu_img(lab_id, nid):
    try:
        import snapshots
        return snapshots.qemu_img(snapshots.agent_built(lab_id, nid))
    except Exception:
        return "qemu-img"


def save(lab, lab_id, tenant, nid, node, version, j=None, agent=None, root=None):
    """Build the new image `<template>-<version>`; -> its name. Nothing is in the image store until every file is there,
    checked and (from a member) its sha256 matched: then the folder is renamed into place in one step."""
    pre = preflight(lab, lab_id, tenant, nid, node, agent)
    if pre.get("why"):
        raise Fail(409, pre["why"])
    name = new_name(family_of(node), version, root)
    partners = partner_copies(node, name, root)
    for pname, _ in partners:
        if not imagepaths.NAME_OK.match(pname) or image_exists(pname, root):
            raise Fail(409, f"{pname} (the partner image this name needs) is already there: pick another name")
    final = imagepaths.dir_of(KIND, name, root)
    tmp = final + PART
    os.makedirs(os.path.dirname(final), exist_ok=True)
    try:
        _stage(tmp)
    except FileExistsError:
        raise Fail(409, f"an image named {name} is being made right now: pick another name")
    step = (lambda text: j.update(step=text)) if j is not None else (lambda text: None)
    ag, job, placed = None, uuid.uuid4().hex, []
    try:
        over = [f for f in pre["files"] if pre["disks"][f]["overlay"]]
        copies = [f for f in pre["files"] if f not in over]
        if pre["where"] == "this server":
            d, q = where(lab, lab_id, tenant, nid)[1], _qemu_img(lab_id, nid)
            for i, f in enumerate(over):
                disks.flatten(overlay_of(d, f), os.path.join(tmp, f), q,
                              lambda pct, i=i, f=f: step(f"saving {f}: {round((i + pct / 100) * 100 / len(over))} %"))
        else:
            mid = where(lab, lab_id, tenant, nid)[1]
            ag = agent(mid) if agent else Agent(mid)
            step(f"saving the disk on {ag.name}")
            got = ag.flatten(lab_id, nid, over, job, lambda pct: step(f"saving the disk on {ag.name}: {round(pct)} %"))
            if sorted(g["file"] for g in got) != sorted(over):
                raise Fail(502, f"{ag.name} did not save every disk: nothing was kept")
            for g in got:
                step(f"bringing {g['file']} from {ag.name}")
                disks.need_free(tmp, g["size"], "this server")
                ag.fetch(job, g["file"], os.path.join(tmp, g["file"]), g["sha256"], g["size"])
                disks.check(os.path.join(tmp, g["file"]))
        for f in copies:
            step(f"copying {f}")
            disks.copy_file(imagepaths.path_of(KIND, node.get("image"), f, legacy=_legacy()), os.path.join(tmp, f))
        for pname, was in partners:                   # in place before the bundle's image: it is offered only with them
            step(f"copying its partner image {was} as {pname}")
            pfinal = imagepaths.dir_of(KIND, pname, root)
            _stage(pfinal + PART)
            placed.append(pfinal + PART)
            for f, _ in imagepaths.files_of(KIND, was, root, _legacy()):
                disks.copy_file(imagepaths.path_of(KIND, was, f, root, _legacy()), os.path.join(pfinal + PART, f))
            if os.path.exists(pfinal):
                raise Fail(409, f"an image named {pname} appeared meanwhile: nothing was kept")
            _publish(pfinal + PART, pfinal)
            placed[-1] = pfinal
        if os.path.exists(final):
            raise Fail(409, f"an image named {name} appeared meanwhile: nothing was kept")
        _publish(tmp, final)
        placed = []
        return name
    except disks.Refused as e:
        raise Fail(e.code, str(e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        for p in placed:                              # partner folders of an image that was not made
            shutil.rmtree(p, ignore_errors=True)
        if ag is not None:
            ag.drop(job)


def switch(path, lab, lab_id, tenant, nid, name, user, cookie, drop_snapshots, old_image=None):
    """The device uses the new image: its image set, its own disk wiped (what it held is in the new image). Snapshots in
    its disk go only when asked (a wipe deletes them); their records go with them. Called while the device is held: its
    own wipe passes the hold, nobody else's start does. A wipe that fails sets the image back (its own disk was made over
    the old image and must never start over the new one); the new image stays in the store."""
    import live, snapshots
    live.do_op(path, {"op": "set_node", "id": nid, "attrs": {"image": name}}, user, cookie)
    if drop_snapshots:
        for m in snapshots.list_node(lab_id, nid):
            if m.get("kind") == "qemu":
                try:
                    snapshots.delete_node_snap(lab_id, tenant, nid, m["name"], lab)
                except Fail as e:
                    log.warning("snapshot record %s of node %s not removed: %s", m.get("name"), nid, e)
    try:
        with passing(lab_id, nid):
            got = live.verb_and_wait(lab, "wipe", [nid], user, cookie)
        ok = got.get(nid, (False, ""))[0]
    except Exception as e:
        log.warning("wipe of node %s after its save as %s failed: %s", nid, name, e)
        ok = False
    if ok:
        return f"; {node_label(lab, nid)} now uses it"
    if old_image:
        try:
            live.do_op(path, {"op": "set_node", "id": nid, "attrs": {"image": old_image}}, user, cookie)
            return f"; its own disk could not be wiped, so it keeps {old_image} and its disk (nothing is lost)"
        except Exception as e:
            log.error("node %s: image not set back to %s after a failed wipe: %s", nid, old_image, e)
            return (f"; its own disk could not be wiped and its image could not be set back to {old_image}: set it back "
                    "before starting it")
    return f"; it now uses {name}, but its own disk was not wiped"


def node_label(lab, nid):
    try:
        import unl
        return unl.view(lab.tree)["nodes"][nid].get("name") or f"node {nid}"
    except Exception:
        return f"node {nid}"


# ---------------------------------------------------------------- offline editing: what is edited, where
def edit_target(c, op):
    """("image", disk path) for an image's disk, ("here", disk path) for a device's disk on this server, ("member", Agent,
    body) for one on a member. Write ops on an image a lab uses are refused (its devices' disks are built over it)."""
    body = c.body or {}
    if body.get("image"):
        core.need_admin(c.user)
        d, own = image_dir(str(body["image"]))
        disk = str(body.get("disk") or "")
        if disk not in disk_files(d):
            raise Fail(404, f"the image has no disk {disk}")
        if op in ("write", "remove"):
            if not own:
                raise Fail(409, "this image is in the old image folder, which twinax only reads: its files can be looked at, not changed")
            unread = []
            users = labs_using(str(body["image"]), unread=unread)
            if unread and not users:
                raise Fail(409, f"{len(unread)} lab file(s) could not be read, so it is not known whether they use this image: "
                                f"{os.path.basename(unread[0])}. Make them readable (or remove them), then try again")
            if users:
                raise Fail(409, f"{len(users)} device(s) in labs use this image: changing it would change their disks under them. "
                                "Edit a device's own disk, or save a device as a new image and edit that")
        return "image", os.path.join(d, disk), None
    import live
    live.can_edit(c.user)
    path, lab, lab_id, tenant, labname, nid, node = device(c)
    if node.get("type") != KIND:
        raise Fail(409, "only QEMU devices have disks to edit here")
    image, files = base_files(node)
    disk = str(body.get("disk") or "")
    if disk not in files:
        raise Fail(404, f"the device has no disk {disk}")
    kind, at = where(lab, lab_id, tenant, nid)
    if kind == "here":
        p = overlay_of(at, disk)
        if not os.path.isfile(p):
            raise Fail(404, "the device has no disk of its own yet (it never started): edit its image, or start it once")
        return "here", p, (lab_id, nid)
    return "member", Agent(at), {"lab": lab_id, "node": nid, "disk": disk, "ids": (lab_id, nid)}


def do_edit(c, edit=None):
    op = str((c.body or {}).get("op") or "")
    kind, target, extra = edit_target(c, op)
    # a disk opened in the machine's own kernel (no libguestfs there) is an administrator's: its filesystem is whatever
    # the device's user wrote into it (second pass 12-08, P-26; the lead's answer to question 18)
    body = {**(c.body or {}), "kernel_ok": (c.user or {}).get("role") == "admin"}
    if kind == "image":
        return _edit_local(target, body, edit)
    lab_id, nid = extra if kind == "here" else extra.pop("ids")
    with hold(lab_id, nid, "its disk is being edited"):
        if kind == "here":
            out = _edit_local(target, body, edit)
        else:
            out = target.call("/l6e/edit", {**extra, **{k: body.get(k) for k in ("op", "fs", "path", "data", "new", "kernel_ok")}})
        if op in ("write", "remove"):
            # the disk changed where it is: the server's copy of it is no longer current, and a start on another machine
            # took it as current (second pass 12-08, P-25). Dropped, as a restore does: the next copy is a full one
            try:
                import snapshots
                snapshots.forget_copy(lab_id, nid)
            except Exception:
                log.exception("the copy of %s/%s kept on this server was not dropped after its edit", lab_id, nid)
        return out


def _edit_local(disk, body, edit=None):
    try:
        return disks.do_edit((edit or disks.Edit)(disk), body)
    except disks.Refused as e:
        raise Fail(e.code, str(e))


def image_view(name, root=None):
    """What the store's image row shows before Shrink and Edit files: disks, sizes, who uses it, what can be done."""
    d, own = image_dir(name, root)
    files = disk_files(d)
    unread = []
    users = labs_using(name, unread=unread)
    method = disks.edit_method()
    return {"name": name, "own_folder": own, "disks": [{"file": f, "size": disks.allocated(os.path.join(d, f))} for f in files],
            "used_by": len(users), "running": len(running_users(name)), "edit": method,
            "edit_writes": own and not users and not unread, "deep": bool(shutil.which("virt-sparsify")) and own and not users and not unread,
            "unread_labs": len(unread)}


def shrink_image(name, deep, j=None, root=None):
    import live
    d, own = image_dir(name, root)
    if not own:
        raise Fail(409, "this image is in the old image folder, which twinax only reads: it is shrunk once it is moved in")
    if running_users(name, strict=True):
        raise Fail(409, "a running device uses this image: stop it first")
    unread = []
    if deep and (labs_using(name, unread=unread) or unread):
        raise Fail(409, "devices in labs use this image (or a lab that could not be read may): only the lossless shrink keeps "
                        "their disks valid")
    step = (lambda text: j.update(step=text)) if j is not None else (lambda text: None)
    before = after = 0
    for f in disk_files(d):
        step(f"shrinking {f}")
        p, cl = os.path.join(d, f), live._cluster()
        was = cl.CTL.sync.file_id(p) if cl else None
        try:
            r = disks.shrink(p, deep, progress=lambda pct, f=f: step(f"shrinking {f}: {round(pct)} %"))
        except disks.Refused as e:
            raise Fail(e.code, str(e))
        if cl and not deep and not r["kept"]:
            try:
                cl.CTL.sync.image_renewed(was, cl.CTL.sync.file_id(p))
            except OSError:                                   # the image is done; such a copy is refused after a rename, never lost
                log.exception("the copies made over %s were not told of its shrink", name)
        before, after = before + r["before"], after + r["after"]
    return f"{name}: {round(before / 2**20)} MB -> {round(after / 2**20)} MB"


# ---------------------------------------------------------------- routes
def _start(key, label, fn):
    try:
        return JOBS.start(key, label, fn)
    except Busy as e:
        raise Fail(409, str(e))


def r_save_view(c):
    path, lab, lab_id, tenant, labname, nid, node = device(c)
    return preflight(lab, lab_id, tenant, nid, node)


def r_save(c):
    core.need_admin(c.user)
    path, lab, lab_id, tenant, labname, nid, node = device(c)
    b = c.body or {}
    version, sw, drop = str(b.get("version") or ""), bool(b.get("switch")), bool(b.get("drop_snapshots"))
    pre = preflight(lab, lab_id, tenant, nid, node)
    if pre.get("why"):
        raise Fail(409, pre["why"])
    name = new_name(family_of(node), version)
    if sw and pre["snapshots"] and not drop:
        raise Fail(409, f"its disk holds snapshots ({', '.join(pre['snapshots'])}): using the new image drops them; "
                        "confirm that, or save without switching")
    user, cookie = c.user, c.cookie
    h = hold(lab_id, nid, f"its disk is being saved as the image {name}")
    h.__enter__()

    def work(j):
        try:                                     # held until the switch is over too: no start between its set and wipe
            made = save(lab, lab_id, tenant, nid, node, version, j)
            said = f"saved as {made}"
            if sw:
                j.update(step="switching the device to the new image")
                said += switch(path, lab, lab_id, tenant, nid, made, user, cookie, drop, node.get("image"))
        finally:
            h.__exit__()
        log.info("node %s of lab %s saved as image %s by %s", nid, lab_id[:8], made, user.get("username"))
        return said
    try:
        return {**_start(f"node:{lab_id}:{nid}", f"save {node.get('name')} as {name}", work), "key": f"node:{lab_id}:{nid}", "image": name}
    except Exception:
        h.__exit__()
        raise


def r_jobs(c):
    core.need_admin(c.user)                     # only an admin starts these jobs; their text names other people's labs (B2-12)
    key = str(c.q.get("key") or "")
    if not re.fullmatch(r"(node:[A-Za-z0-9-]+:\d+|image:[A-Za-z0-9._+-]+)", key):
        raise Fail(400, "bad key")
    return JOBS.state(key)


def r_image(c):
    core.need_admin(c.user)
    return image_view(str(c.q.get("name") or ""))


def r_shrink(c):
    core.need_admin(c.user)
    name, deep = str((c.body or {}).get("name") or ""), bool((c.body or {}).get("deep"))
    image_dir(name)
    key = f"image:{name}"
    return {**_start(key, f"shrink {name}", lambda j: shrink_image(name, deep, j)), "key": key}


def r_edit(c):
    return do_edit(c)


def register():
    EXTRA_ROUTES[("GET", "/l6e/save")] = r_save_view
    EXTRA_ROUTES[("POST", "/l6e/save")] = r_save
    EXTRA_ROUTES[("GET", "/l6e/jobs")] = r_jobs
    EXTRA_ROUTES[("GET", "/l6e/image")] = r_image
    EXTRA_ROUTES[("POST", "/l6e/shrink")] = r_shrink
    EXTRA_ROUTES[("POST", "/l6e/edit")] = r_edit


register()
try:
    sweep()
except Exception as e:                       # never stops the service from starting
    log.warning("unfinished image folders not swept: %s", e)
try:
    _gone = disks.sweep_nbd()                # a disk edit's mount and nbd device left by a process that ended mid-way
    if _gone:
        log.warning("disk edits left by a stopped process let go: %s", ", ".join(_gone))
except Exception as e:
    log.warning("disk edits' leftovers not swept: %s", e)

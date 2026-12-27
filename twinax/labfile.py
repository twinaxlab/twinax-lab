"""A lab as one file to take away (A6): the lab's own YAML, whole (devices, cables, saved configs, texts, shapes and pictures),
plus, under `beside:`, what twinax keeps next to a lab's file: the look of its cables, the quality set on them, the devices'
own day-0 texts, its workbook (tasks, checks and experiments, never their past results) and its config sets (A35). An import puts them back. The lab kept in the labs folder never has that part: they live in stores of
their own, changed while the lab runs. Nothing secret is in it: device sign-ins, licences and the git address stay here.
"""
import base64, json, logging, os, sys, time

import core, durable, labpath, labstore, unl
from core import Fail, EXTRA_ROUTES

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
import linkend


def _side(lab_id):
    import auto
    return f"{auto.LABDIR}/{lab_id}.json"


def _numbers(root):
    return [(int(n.get("id")), n) for n in root.iter("node") if unl._digits(n.get("id") or "")]


def beside(lab_id, root):
    """What is kept next to the lab's file here, as its exported file says it ({} when nothing is)."""
    import auto, day0files, engineobj, links, linkstyle
    view, out = unl.view(_tree(root)), {}
    looks = linkstyle.migrate(auto.load(_side(lab_id)).get("link_styles") or {}, view)
    if looks:
        here = {"lab", *(c[0] for c in linkstyle._cables(view))}            # a deleted cable's look stays here
        out["cables"] = {k: {a: b for a, b in v.items() if b and a != "ends"} for k, v in looks.items() if isinstance(v, dict) and k in here}
    quality = {k: {"stopped": bool(v.get("stopped")), "disconnected": dict(v.get("disconnected") or {}),
                   "toward": {s: {f: str(x) if isinstance(x, float) else x for f, x in c.items()}     # the format has no 0.5: "0.5"
                              for s in ("a", "b") if (c := links.cond_of(v, s))}}
               for k, v in links.store().all(lab_id, engineobj.link_table(view)).items()}
    if quality:
        out["quality"] = quality
    day0 = {str(nid): t for nid, _ in _numbers(root) if (t := day0files.store().texts(lab_id, nid))}
    if day0:
        out["day0"] = day0
    book = _workbook(lab_id)
    if book:
        out["workbook"] = book
    sets = _sets(lab_id)
    if sets:
        out["config_sets"] = sets
    groups = auto.load(_side(lab_id)).get("groups") or {}
    if groups:
        out["groups"] = {str(k): [int(n) for n in v] for k, v in groups.items()}
    maps = _maps(lab_id)
    if maps:
        out["topology_maps"] = maps
    return out


def _maps(lab_id):
    """The lab's topology pictures with their areas and cables, by name; two of one name each carry their number."""
    import topomaps
    path, out = os.path.join(topomaps.ROOT, str(lab_id).lower()), {}
    try:
        with topomaps.lock:
            for m in topomaps.read_maps(path):
                with open(topomaps.image_path(path, m), "rb") as f:
                    data = base64.b64encode(f.read()).decode()
                name, n = str(m.get("name") or "map"), 2
                while name in out:
                    name, n = f"{str(m.get('name') or 'map')[:110]} {n}", n + 1
                # a position is a word in the file: the format has no 12.5, and no list in a list
                out[name] = {"image": data, "areas": [{k: str(v) if isinstance(v, float) else v for k, v in a.items()} for a in m.get("areas") or []],
                             "links": [{"net": x["net"], "points": [" ".join(str(p) for p in q) for q in x["points"]]} for x in m.get("links") or []]}
    except (OSError, Fail, KeyError, TypeError, AttributeError) as e:
        logging.warning("lab %s: a topology picture is not in its copy: %s", lab_id, getattr(e, "msg", None) or e)
    return out


def _put_maps(lab_id, maps, left):
    import topomaps
    path = os.path.join(topomaps.ROOT, str(lab_id).lower())
    for name, m in maps.items():
        try:
            areas = [{k: float(v) if k in ("x", "y", "w", "h") else str(v) if k == "label" else v for k, v in a.items()} for a in m.get("areas") or []]
            links = [{"net": x.get("net"), "points": [[float(p) for p in q.split()] for q in x["points"]]} for x in m.get("links") or []]
            topomaps.add(path, str(name), m.get("image"), areas, links)
        except (OSError, Fail, KeyError, TypeError, ValueError, AttributeError) as e:
            left.append(f"the topology picture {str(name)[:60]}: {getattr(e, 'msg', None) or getattr(e, 'strerror', None) or 'not right'}")


def _put_groups(lab_id, root, groups, left):
    import auto
    ids, good = {nid for nid, _ in _numbers(root)}, {}
    for name, nodes in groups.items():
        if not auto.NAME_OK.fullmatch(str(name)) or not isinstance(nodes, list) or not all(type(n) is int and n in ids for n in nodes):
            left.append(f"the group {str(name)[:60]}: not a group of this lab's devices")
        elif nodes:
            good[str(name)] = sorted(set(nodes))
    try:
        with auto.lock:
            d = auto.load(_side(lab_id))
            d["groups"] = {**good, **(d.get("groups") or {})}
            auto.save(_side(lab_id), d)
    except (OSError, Fail) as e:
        left.append(f"its groups: {getattr(e, 'msg', None) or e.strerror or e}")


def _set_node(n):
    """One device of a config set; `day0` only where the set has it: one from before leaves those files alone."""
    return {"name": str(n.get("name") or ""), **({"template": str(n["template"])} if n.get("template") else {}), "data": n.get("data") or "", **({"day0": n["day0"] or {}} if "day0" in n else {})}


def _sets(lab_id):
    """A lab's config sets by name ({} when it has none); a file a cut left half written is never one (as core.configs_list)."""
    d, out = f"{core.SETDIR}/{str(lab_id).lower()}", {}
    try:
        names = sorted(f for f in os.listdir(d) if f.endswith(".json"))
    except OSError:
        return out
    for f in names:
        try:
            with open(f"{d}/{f}") as fh:
                s = json.load(fh)
            out[str(s["name"])] = {**{k: s[k] for k in ("created", "by") if s.get(k) is not None},
                                   "nodes": {str(k): _set_node(n) for k, n in s["nodes"].items()}}
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            pass
    return out


def _put_sets(lab_id, root, sets, left):
    """An imported file's config sets, each checked as a save is: a name a save takes, a map of this lab's devices to texts.
    A device the lab no longer has is dropped (restoring the set skips it all the same)."""
    ids = {str(nid) for nid, _ in _numbers(root)}
    for name, s in sets.items():
        name = str(name)
        try:
            if not core.NAME_OK.fullmatch(name) or not isinstance(s, dict) or not isinstance(s.get("nodes"), dict) \
                    or not all(isinstance(n, dict) and isinstance(n.get("data") or "", str)
                               and isinstance(n.get("day0") or {}, dict) and all(isinstance(t, str) for t in (n.get("day0") or {}).values()) for n in s["nodes"].values()):
                raise ValueError("not a config set")
            created = s.get("created")
            rec = {"name": name, "created": created if type(created) is int else int(time.time()),
                   "by": s["by"] if isinstance(s.get("by"), str) else None, "twinax_configset": 1,
                   "nodes": {str(k): _set_node(n) for k, n in s["nodes"].items() if str(k) in ids}}
            d = f"{core.SETDIR}/{str(lab_id).lower()}"
            os.makedirs(d, exist_ok=True)
            durable.write(f"{d}/{name}.json", json.dumps(rec))
        except ValueError as e:
            left.append(f"the config set {name[:60]}: {e}")
        except OSError as e:                             # a full disk: the lab is made already, an error would make it twice
            left.append(f"the config set {name[:60]}: {e.strerror or e}")


CHECK_KEYS = ("name", "node", "command", "expect", "wait_s")     # what a task's check is run with (core.lab_check)


def _task_check(k):
    return {a: v if type(v) in (int, str) else str(v) for a in CHECK_KEYS if (v := k.get(a)) not in (None, "")}


TEXTS = ("id", "title", "text", "name", "command", "expect", "match", "target", "profile")


def _as_texts(x):
    """A workbook's words as words again: the file's 100 may be a VLAN someone expects, and the format reads it as a number."""
    if isinstance(x, dict):
        return {k: str(v) if k in TEXTS and type(v) is int else _as_texts(v) for k, v in x.items()}
    return [_as_texts(v) for v in x] if isinstance(x, list) else x


def _workbook(lab_id):
    """A lab's tasks, checks and experiments, the empty ones left out ({} when it has none)."""
    import auto, checks, experiments
    tasks = [{"id": t["id"], "title": str(t.get("title") or ""), "text": str(t.get("text") or ""),
              "checks": [_task_check(k) for k in t["checks"] if isinstance(k, dict)]} for t in auto.tasks_of(auto.load(_side(lab_id)))["tasks"]]
    book = {"tasks": tasks, "checks": checks.load(lab_id)["checks"], "experiments": experiments.load(lab_id)["experiments"]}
    return {k: v for k, v in book.items() if v}


def _put_workbook(lab_id, root, book, left):
    """An imported workbook kept for the new lab, each item checked as an edit of it is; what does not pass is named in `left`."""
    import auto, checks, experiments
    nodes = {n.get("id"): dict(n.attrib) for _, n in _numbers(root)}
    task = lambda t: auto.clean_tasks([{**t, "checks": [_task_check(k) for k in t.get("checks") or []]}])[0]

    def good(what, one, most, clean):
        items, out, seen = _as_texts(book.get(what)), [], set()
        items = items if isinstance(items, list) else []
        for i, x in enumerate(items):
            try:
                if i >= most:
                    raise Fail(400, f"a lab has at most {most}")
                got = clean({k: v for k, v in x.items() if k != "id" or str(v)[:40] not in seen})   # the app's lists are keyed by id
                seen.add(got["id"])
                out.append(got)
            except (Fail, AttributeError, TypeError, ValueError, OverflowError) as e:
                name = x.get("title") or x.get("name") if isinstance(x, dict) else None
                left.append(f"{one} {str(name or i + 1)[:60]}: {getattr(e, 'msg', None) or e}")
        return out

    def keep(what, items, store):
        try:
            if items:
                store()
        except OSError as e:                             # a full disk: the lab is made already, as in put()
            left.append(f"its {what}: {e.strerror or e}")

    tasks = good("tasks", "task", 100, task)
    def tasks_in():
        with auto.lock:
            d = auto.load(_side(lab_id))
            d["workbook"] = {"tasks": auto.clean_tasks(tasks)}       # together once more: each its own id
            auto.save(_side(lab_id), d)
    keep("tasks", tasks, tasks_in)
    listed = good("checks", "check", checks.MAX_CHECKS, lambda x: checks.clean_check(x, nodes))
    keep("checks", listed, lambda: checks.store(lab_id, {"checks": listed}))
    exps = good("experiments", "experiment", experiments.MAX_EXPERIMENTS, lambda x: experiments.clean_experiment(x, nodes))
    keep("experiments", exps, lambda: experiments.store(lab_id, {"experiments": exps}))


def _tree(root):
    import xml.etree.ElementTree as ET
    return ET.ElementTree(root)


def text(path, older=False):
    """The exported file of the lab at `path`; older=True: the `.unl` other platforms read, which has no place for `beside`."""
    import engine
    engine.get(path).flush()                             # an edit still in the write delay is in the file taken away
    lab = labstore.read(path)
    if older:
        return lab.to_unl()
    root = lab.tree.getroot()
    lab.beside = beside(root.get("id"), root)
    return lab.to_yaml()


def put(lab_id, root, what):
    """An imported file's `beside` kept for the new lab. Each part is checked as an edit of it is; one that does not pass
    is left out and named, the lab is made all the same. -> {"day0": {...}, "left_out": [sentences]} (absent when empty)."""
    import auto, day0files, devtypes, engineobj, enginetypes, links, linkstyle
    part = lambda k: what.get(k) if isinstance(what.get(k), dict) else {}
    left, out = [], {}
    looks = {}
    for k, v in part("cables").items():
        try:
            if not linkstyle.KEY.fullmatch(str(k)) or not isinstance(v, dict):
                raise linkstyle.StyleError("not a cable of this lab")
            look = linkstyle.clean(v)
            if k == "lab":
                look = {"shape": look["shape"]} if look.get("shape") else {}
            if look:
                looks[str(k)] = look
        except linkstyle.StyleError as e:
            left.append(f"the look of cable {str(k)[:40]}: {e}")
    if looks:
        try:
            with auto.lock:
                d = auto.load(_side(lab_id))
                d["link_styles"] = linkstyle.migrate({**looks, **(d.get("link_styles") or {})}, unl.view(_tree(root)))
                linkstyle._save(_side(lab_id), d)
        except OSError as e:                             # a full disk: the lab is made already, an error would make it twice
            left.append(f"the look of its cables: {e.strerror or e}")
    table = engineobj.link_table(unl.view(_tree(root)))
    for k, v in part("quality").items():
        try:
            if k not in table or not isinstance(v, dict):
                raise linkend.Invalid("not a cable of this lab")
            toward, off = v.get("toward") or {}, v.get("disconnected") or {}
            rec = {"stopped": v.get("stopped") is True, "disconnected": {s: off.get(s) is True for s in ("a", "b")},
                   "conditioning": {s: linkend.check(toward[s]) if s in toward else None for s in ("a", "b")}}
            links.store().set(lab_id, k, table[k], lambda r, rec=rec: {**r, **rec})
        except (linkend.Invalid, AttributeError, TypeError, OSError) as e:
            left.append(f"the quality of cable {str(k)[:40]}: {e}")
    texts = part("day0")
    if texts:
        done = {"restored": 0, "refused": []}
        for nid, n in _numbers(root):
            if str(nid) in texts:
                try:
                    ok, bad = day0files.store().restore(lab_id, nid, devtypes.type_of(enginetypes.STORE, dict(n.attrib)), texts[str(nid)])
                except OSError as e:
                    ok, bad = [], [("day-0", e.strerror or str(e))]
                done["restored"] += len(ok)
                done["refused"] += [{"node": n.get("name"), "file": f, "why": why} for f, why in bad]
        out["day0"] = done
    if part("workbook"):
        _put_workbook(lab_id, root, part("workbook"), left)
    if part("config_sets"):
        _put_sets(lab_id, root, part("config_sets"), left)
    if part("groups"):
        _put_groups(lab_id, root, part("groups"), left)
    if part("topology_maps"):
        _put_maps(lab_id, part("topology_maps"), left)
    if left:
        out["left_out"] = left
        logging.warning("imported lab %s: left out: %s", lab_id, "; ".join(left)[:2000])
    return out


def r_file(c):
    """GET /labs/file?lab=/folder/name.yaml[&as=unl] -> {"name", "text"}: the lab as one file."""
    lab, older = core.need_lab(c.user), c.q.get("as") == "unl"
    try:
        body = text(core.LABS + lab, older)
    except (OSError, ValueError) as e:
        raise Fail(409, f"the lab could not be exported ({e})")
    name = lab.rsplit("/", 1)[-1]
    return {"name": labpath.name(name) + (labpath.OLD if older else labpath.END), "text": body}


def read(body):
    """The lab of an uploaded or sent file's text, either format; a sentence (400) when it is not one."""
    try:
        return labstore.parse(body.encode() if isinstance(body, str) else bytes(body), "this file")
    except (ValueError, TypeError) as e:
        raise Fail(400, f"This is not a twinax lab file ({str(e).removeprefix('this file: ')}).")


def netlab(body):
    """Another tool's lab file as what core.topology_import makes a lab from, or None: it is none of them (a twinax lab file).
    netlab (movein/netlab.py); Cisco Modeling Labs YAML, VIRL .virl and Kathará lab.conf (movein/labtexts.py)."""
    import re
    import eveapi
    from labyaml.yamlsub import YamlError, loads
    from movein import labtexts, netlab as reader
    from movein.gns3lab import _ports, _template
    try:
        said = body if isinstance(body, str) else bytes(body).decode()
    except (UnicodeDecodeError, TypeError):
        return None
    tools = (("VIRL topology", labtexts.is_virl, labtexts.read_virl), ("Kathará lab.conf", labtexts.is_kathara, labtexts.read_kathara))
    for what, is_it, read_it in tools:                   # not YAML: told by their own text
        if is_it(said):
            try:
                return read_it(said, _template, eveapi.default().images, _ports)
            except (ValueError, TypeError, KeyError, IndexError, ArithmeticError, RecursionError) as e:   # a shape no reader expected: said, never a server fault
                raise Fail(400, f"This {what} cannot be used: {e}.")
    foreign = bool(re.search(r"^(nodes|lab):", said, re.M)) and not re.search(r"^(topology|kind|format|version):", said, re.M)
    try:
        y = loads(said)
    except (YamlError, RecursionError) as e:
        y = _other_yaml(said) if foreign else None       # YAML twinax's own files never use (CML's folded > blocks)
        if y is None:
            if foreign:
                what = "CML lab" if re.search(r"^lab:", said, re.M) else "netlab topology"
                raise Fail(400, f"This {what} cannot be read: {e}.")
            return None                                  # labfile.read says what is wrong with it
    for what, is_it, read_it in (("netlab topology", reader.is_netlab, reader.read), ("CML lab", labtexts.is_cml, labtexts.read_cml)):
        if is_it(y):
            try:
                return read_it(y, _template, eveapi.default().images, _ports)
            except (ValueError, TypeError, KeyError, IndexError, ArithmeticError, RecursionError) as e:   # a shape no reader expected: said, never a server fault
                raise Fail(400, f"This {what} cannot be used: {e}.")
    return None


def _other_yaml(text):
    """Another tool's YAML that a twinax lab file may not use (anchors; with PyYAML on the server, the rest too); else None."""
    from movein.common import load_yaml                  # aliases within a limit: a 1 KB file of them can fill the memory (E-06)
    y = load_yaml(text)                                  # None: not YAML, or too many aliases: the first reader's sentence stands
    return y if isinstance(y, dict) else None


def planned(lab, cookie, user, how):
    """The startup configs twinax's planner writes for a lab just made from a netlab topology; -> sentences on what got none."""
    import day0
    view = day0.lab_view(lab)
    got = day0.plan(view, addressing=True, pools=how["pools"], ospf=how["ospf"])
    day0.put(lab, cookie, user.get("username"), view.get("id"), {d["node"]: d["config"] for d in got["devices"]},
             {d["node"] for d in got["devices"] if d["family"] == "frr"})
    switches = {d["node"] for d in got["devices"] if d["family"] == "iosl2"}
    return [f"{s['name']}: its addresses were not written ({s['reason']})" for s in got["skipped"]] + got["notes"] + [
        f"{r['device']} {r['port']} ({r['peer']}): no address, as nothing twinax gives one to is at its other end"
        for r in got["rows"] if not r["ip"] and r["node"] not in switches]


EXTRA_ROUTES[("GET", "/labs/file")] = r_file

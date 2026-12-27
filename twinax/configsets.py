"""Named per-lab startup configuration sets, compatible with the existing config snapshots."""
import difflib, json, os, re, tempfile, threading, time, uuid

import core

ROOT = os.path.join(core.DATA, "configsets")
lock = threading.RLock()
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.\-]{0,59}")
summaries = {}


def directory(c):
    lab = core.need_lab(c.user)
    lab_id = core.lab_uuid(lab, c.cookie)
    try:
        if str(uuid.UUID(lab_id)) != lab_id.lower():
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise core.Fail(400, "invalid lab id")
    root = os.path.realpath(ROOT)
    path = os.path.join(root, lab_id.lower())
    if os.path.islink(path) or os.path.realpath(path) != path:
        raise core.Fail(400, "unsafe lab directory")
    return lab, path


def set_path(path, name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise core.Fail(400, "name: letters, digits, space, _ . - (max 60)")
    target = os.path.join(path, name + ".json")
    if os.path.islink(target) or os.path.realpath(target) != target:
        raise core.Fail(400, "unsafe config set file")
    return target


def editor(c):
    if c.user.get("role") not in ("admin", "editor"):
        raise core.Fail(403, "your role can run labs but not change them")
    if not isinstance(c.body, dict):
        raise core.Fail(400, "request body must be an object")


def read_set(path, name):
    try:
        with open(set_path(path, name), encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise core.Fail(404, "no such config set")
    nodes = data.get("nodes") if isinstance(data, dict) else None
    created = data.get("created") if isinstance(data, dict) else None
    if (not isinstance(nodes, dict) or data.get("name") != name
            or isinstance(created, bool) or not isinstance(created, (int, float)) or not -8640000000000 <= created <= 8640000000000
            or any(not re.fullmatch(r"[1-9][0-9]{0,9}", n) or int(n) > 2147483647
                   or not isinstance(v, dict) or not isinstance(v.get("data"), str) or not texts_ok(v.get("day0"))
                   for n, v in nodes.items())):
        raise core.Fail(400, "invalid config set")
    return data


def texts_ok(d):
    return d is None or isinstance(d, dict) and all(isinstance(t, str) for t in d.values())


def own_texts(lab_id, nid):
    """A device's own day-0 files (frr.conf, user-data): a set holds them beside the startup config (final audit, Duet B-305)."""
    import day0files
    return day0files.store().texts(lab_id, int(nid))


def put_texts(lab_id, nid, node, item):
    """They go back on the device -> what its type does not take now. A set from before they were kept changes none."""
    if "day0" not in item:
        return []
    import day0files, devtypes, enginetypes
    t = devtypes.type_of(enginetypes.STORE, node)
    return [f"{item.get('name') or nid}: {why}" for why in day0files.store().replace(lab_id, int(nid), t, item["day0"])]


def templates(lab, cookie):
    """{device number: its template}, kept with a set beside each device's name: who the config is for."""
    return {n: (v or {}).get("template") for n, v in (eve_data(f"/api/labs{lab}/nodes", cookie) or {}).items()}


def another(item, node):
    """Why a set's config is not for the device that has its number now, or None (Duet B-307: a deleted device's config went to
    the new one with its number). A set from before the template was kept cannot tell."""
    if not item.get("template") or item["template"] == node.get("template") or item.get("name") == node.get("name"):
        return None
    return f"{item.get('name')}: not applied, its number is now {node.get('name') or 'another device'}'s"


def without(nodes):
    """The names of the devices a set holds nothing for."""
    return [n.get("name") or nid for nid, n in nodes.items() if not (n["data"] or n.get("day0"))]


def whole(item):
    """One device of a set as one text, to compare."""
    return "" if item is None else item["data"] + "".join(f"--- {f}\n{t.rstrip(chr(10))}\n" for f, t in sorted((item.get("day0") or {}).items()))


def create_file(path, name, data):
    os.makedirs(path, exist_ok=True)
    target = set_path(path, name)
    fd, temp = tempfile.mkstemp(prefix=".configset-", dir=path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        try:
            os.link(temp, target)
        except FileExistsError:
            raise core.Fail(409, "config set already exists")
    finally:
        os.unlink(temp)


def eve_data(path, cookie, method="GET", body=None):
    result = core.eve(path, cookie, method, body)
    if result.get("status") != "success":
        raise core.Fail(400, "the startup config request was refused")
    return result.get("data")


def list_sets(c):
    _, path = directory(c)
    with lock:
        if not os.path.exists(path):
            return {"sets": [], "skipped": []}
        result, skipped, seen = [], [], set()
        for filename in sorted(os.listdir(path)):
            if not filename.endswith(".json"):
                continue
            name = filename[:-5]
            target = os.path.join(path, filename)
            seen.add(target)
            try:
                set_path(path, name)
                stat = os.stat(target)
                signature = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                cached = summaries.get(target)
                if cached is None or cached[0] != signature:
                    try:
                        data = read_set(path, name)
                        nodes = data["nodes"]
                        summary = {"name": name, "created": data["created"], "by": data.get("by"),
                                   "nodes": len(nodes), "bytes": sum(len(whole(n)) for n in nodes.values()),
                                   "older": data.get("twinax_configset") != 1}
                    except (core.Fail, OSError, ValueError, UnicodeError):
                        summary = None
                    if len(summaries) >= 2048 and target not in summaries:
                        summaries.pop(next(iter(summaries)))
                    summaries[target] = (signature, summary)
                else:
                    summary = cached[1]
                if summary is None:
                    skipped.append(name)
                else:
                    result.append(summary)
            except (core.Fail, OSError):
                summaries.pop(target, None)
                skipped.append(name)
        for target in list(summaries):
            if os.path.dirname(target) == path and target not in seen:
                del summaries[target]
        return {"sets": result, "skipped": skipped}


def download(c):
    _, path = directory(c)
    name = c.q.get("name")
    with lock:
        try:
            with open(set_path(path, name), "rb") as f:
                data = f.read()
        except FileNotFoundError:
            raise core.Fail(404, "no such config set")
    c.handler.reply(200, raw=data, extra={"Content-Disposition": f'attachment; filename="{name}.json"'})
    return core.SENT


def save(c):
    editor(c)
    lab, path = directory(c)
    name = c.body.get("name")
    if os.path.exists(set_path(path, name)):
        raise core.Fail(409, "config set already exists")
    # minutes for a big lab: never under the lock every lab's list waits for (final audit). One device that cannot be read
    # costs only itself: the set is saved, and the answer says which and why (Duet B-308)
    read = core.read_running(lab, c.user) if c.body.get("export") else None
    with lock:
        target = set_path(path, name)
        if os.path.exists(target):
            raise core.Fail(409, "config set already exists")
        configs = eve_data(f"/api/labs{lab}/configs", c.cookie)
        if not isinstance(configs, dict):
            raise core.Fail(502, "the node runtime sent an invalid startup config list")
        nodes, kinds = {}, templates(lab, c.cookie)
        for nid, item in configs.items():
            if not isinstance(nid, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", nid) or int(nid) > 2147483647 or not isinstance(item, dict):
                raise core.Fail(502, "invalid device in startup config list")
            value = eve_data(f"/api/labs{lab}/configs/{nid}", c.cookie)
            if not isinstance(value, dict) or "data" not in value or (value["data"] is not None and not isinstance(value["data"], str)):
                raise core.Fail(502, "the node runtime sent an invalid startup config")
            nodes[nid] = {"name": item.get("name"), **({"template": kinds[nid]} if kinds.get(nid) else {}), "data": value["data"] or "", "day0": own_texts(core.lab_uuid(lab, c.cookie), nid)}
        data = {"name": name, "lab": lab, "created": int(time.time()), "by": c.user["username"], "nodes": nodes,
                "twinax_configset": 1}
        create_file(path, name, data)
        none = without(nodes)
        return {"name": name, "nodes": len(nodes), "with_config": len(nodes) - len(none), "without": none, **({"read": read} if read else {})}


def apply(c):
    editor(c)
    lab, path = directory(c)
    with lock:
        data = read_set(path, c.body.get("name"))
        current = eve_data(f"/api/labs{lab}/nodes", c.cookie)
        if not isinstance(current, dict):
            raise core.Fail(502, "the node runtime sent an invalid device list")
        done, refused = [], []
        for nid, node in data["nodes"].items():
            if nid not in current:
                continue
            why = another(node, current[nid])
            if why:
                refused.append(why)
                continue
            try:
                eve_data(f"/api/labs{lab}/configs/{nid}", c.cookie, "PUT", {"data": node["data"]})
                eve_data(f"/api/labs{lab}/nodes/{nid}", c.cookie, "PUT", {"config": "1" if node["data"] else "0"})
                refused += put_texts(core.lab_uuid(lab, c.cookie), nid, current[nid], node)
            except (core.Fail, OSError):
                raise core.Fail(400, f"Could not apply device {nid}; {len(done)} device(s) already applied and this device may be partially updated")
            done.append(int(nid))
        return {"name": data["name"], "restored_nodes": done, "refused": refused}


def rename(c):
    editor(c)
    _, path = directory(c)
    with lock:
        old, new = c.body.get("name"), c.body.get("new_name")
        data = read_set(path, old)
        data["name"] = new
        create_file(path, new, data)
        os.unlink(set_path(path, old))
        return {"name": new}


def delete(c):
    editor(c)
    _, path = directory(c)
    with lock:
        name = c.body.get("name")
        read_set(path, name)
        os.unlink(set_path(path, name))
        return {"deleted": name}


def diff(c):
    _, path = directory(c)
    a, b = c.q.get("a"), c.q.get("b")
    with lock:
        left, right = read_set(path, a)["nodes"], read_set(path, b)["nodes"]
        nodes = []
        for nid in sorted(left.keys() | right.keys(), key=int):
            first, second = left.get(nid), right.get(nid)
            lines = difflib.unified_diff(
                whole(first).splitlines(keepends=True), whole(second).splitlines(keepends=True),
                fromfile=a, tofile=b)
            text = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)
            nodes.append({"node": int(nid), "name": (second or first).get("name"),
                          "in_a": first is not None, "in_b": second is not None, "diff": text})
        return {"a": a, "b": b, "nodes": nodes}


core.EXTRA_ROUTES.update({
    ("GET", "/configsets"): list_sets,
    ("GET", "/configsets/download"): download,
    ("POST", "/configsets/save"): save,
    ("POST", "/configsets/apply"): apply,
    ("POST", "/configsets/rename"): rename,
    ("POST", "/configsets/delete"): delete,
    ("GET", "/configsets/diff"): diff,
})

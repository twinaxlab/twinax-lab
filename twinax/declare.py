"""F30, a lab declared in a file (release order G step 2): POST /labs/apply {lab, file, dry} and `twinax apply` make the lab
at `lab` what a twinax lab file says, so a lab can live in a repository and be put in place again from it.

No lab there: the file is imported as a new lab. A lab there: it keeps its id, and what differs is changed by the same edits
the canvas sends (live.do_op), so open pages, the undo and the checks see each one. Devices, networks and cables are matched
by name; a device that is not changed keeps running; one whose change needs it stopped is stopped, changed and started
again; one that goes is stopped first. A part the file leaves out (no networks, no startup configs) is left as it is.
`dry`: the plan only, nothing changed."""
import core, labpath, labstore, unl
from core import Fail, EXTRA_ROUTES

META = ("author", "version", "description", "body", "scripttimeout")
SKIP = {"id", "interfaces", "template", "type", "uuid"}     # who it is, not a setting set_node changes (uuid: its own, never the file's)


def _named(items, what, where):
    out = {}
    for x in items:
        n = str(x.get("name") or "")
        if n in out:
            raise Fail(400, f"{where} has two {what} called {n}: give each its own name first")
        out[n] = x
    return out


def _wiring(v):
    """{(device, port id): ("net", name) | ("peer", (device, port id)) | ("serial", (device, port id))} of a lab's view. A
    hidden network (a cable drawn between two devices) with exactly two ends is a cable; any other is a network by name."""
    name = {i: n["name"] for i, n in v["nodes"].items()}
    on = {}
    for nid, n in v["nodes"].items():
        for iid, f in n["interfaces"].items():
            if f.get("network_id"):
                on.setdefault(f["network_id"], []).append((n["name"], iid))
    out = {}
    for nid, n in v["nodes"].items():
        for iid, f in n["interfaces"].items():
            end = (n["name"], iid)
            if f.get("type") == "serial" and "remote_id" in f:
                if f["remote_id"] in name:
                    out[end] = ("serial", (name[f["remote_id"]], f.get("remote_if")))
            elif f.get("network_id") in v["networks"]:
                net = v["networks"][f["network_id"]]
                ends = on[f["network_id"]]
                if str(net.get("visibility", 1)) == "0" and len(ends) == 2:
                    out[end] = ("peer", ends[1] if ends[0] == end else ends[0])
                else:
                    out[end] = ("net", net.get("name"))
    return out


def _by_name(v):
    """The networks _wiring() names: every one but a cable's own (hidden, two ends) and a hidden one with nothing on it. A
    bridge somebody hid was left out here, and its cables found no network (Duet B-111)."""
    named = {t[1] for t in _wiring(v).values() if t[0] == "net"}
    return [n for n in v["networks"].values() if str(n.get("visibility", 1)) != "0" or _ends(v, n["id"]) not in (0, 2) and n.get("name") in named]


def _ends(v, net_id):
    return sum(1 for n in v["nodes"].values() for f in n["interfaces"].values() if f.get("network_id") == net_id)


def plan(cur, want, running=frozenset()):
    """[(sentence, step)] that turn the lab `cur` (an element tree) into `want`. A step is ("op", op) with the names of
    devices and networks an earlier step makes in place of their ids (resolved when it runs), ("add", node attributes) or
    ("start", [device names])."""
    from l6f_labmeta import meta
    import live
    vc, vw = unl.view(cur), unl.view(want)
    root_w = want.getroot()
    has = lambda tag: root_w.find(f"topology/{tag}") is not None
    have = _named(vc["nodes"].values(), "devices", "this lab")
    wish = _named(vw["nodes"].values(), "devices", "the file") if has("nodes") else {}
    nets_have = _named(_by_name(vc), "networks", "this lab")
    nets_wish = _named(_by_name(vw), "networks", "the file")
    kind = lambda n: (n.get("template"), n.get("type"))
    leaving = {n for n in have if has("nodes") and (n not in wish or kind(have[n]) != kind(wish[n]))}   # removed, or made again
    remade = {n for n in nets_have if has("networks") and n in nets_wish and nets_have[n].get("type") != nets_wish[n].get("type")}
    steps, again = [], []

    for n in sorted(leaving):                                    # devices that go (or come back as another type): stopped first
        if have[n]["id"] in running:
            steps.append((f"stop {n}", ("op", {"op": "stop", "nodes": [have[n]["id"]]})))
            if n in wish:
                again.append(n)
        steps.append((f"remove {n}" + (f": it is now a {wish[n].get('template') or wish[n].get('type')}" if n in wish else ""),
                       ("op", {"op": "delete_node", "id": have[n]["id"]})))

    # Cables that change are taken away before any device change (a port count refuses while a cable sits on a port it
    # removes, an IOL's group change while it has any serial cable: review of step 2, item 2); new ones go in last.
    regroup = {n for n in have if n in wish and n not in leaving and have[n].get("type") == "iol"
               and any(k in wish[n] and str(wish[n][k]) != str(have[n].get(k, "")) for k in ("ethernet", "serial"))}   # a key left out: as it is
    moved = lambda end, t: t and t[0] == "serial" and (end[0] in regroup or t[1][0] in regroup)   # its serial ports are renumbered
    if has("nodes"):                                             # cables, by device and port
        wc, ww = _wiring(vc), _wiring(vw)
        dropped = lambda t: t and (t[0] == "net" and (t[1] in remade or has("networks") and t[1] not in nets_wish)
                                   or t[0] != "net" and t[1][0] in leaving)     # already gone with its network or far device
        undone = set()
        for end in sorted(set(wc), key=str):
            a = wc[end]
            if end[0] in leaving or a == ww.get(end) and not moved(end, a) or dropped(a) or frozenset((end, a[1])) in undone:
                continue
            h = have[end[0]]
            if a[0] == "net":
                steps.append((f"unplug {end[0]} {_port(vc, end)} from {a[1]}", ("op", {"op": "detach", "node": h["id"], "iface": end[1]})))
            else:
                undone.add(frozenset((end, a[1])))
                op = {"op": "unlink", "network": h["interfaces"][end[1]]["network_id"]} if a[0] == "peer" else \
                     {"op": "serial_unlink", "node": h["id"], "iface": end[1]}
                steps.append((f"take away the cable {end[0]} {_port(vc, end)} to {a[1][0]} {_port(vc, a[1])}", ("op", op)))
    if has("networks"):                                          # networks that go, then devices, then new networks
        for n in sorted((set(nets_have) - set(nets_wish)) | remade):
            steps.append((f"remove the network {n}", ("op", {"op": "delete_network", "id": nets_have[n]["id"]})))
    for n, w in wish.items():
        if n not in have or n in leaving:
            steps.append((f"add {n}", ("add", {k: v for k, v in w.items() if k != "interfaces"})))
            continue
        h = have[n]
        attrs = {k: w[k] for k in w if k not in SKIP and k in unl.NODE_KEYS and str(w[k]) != str(h.get(k, ""))}
        locked = live.LOCKED_WHILE_RUNNING & set(attrs)
        if locked and h["id"] in running:
            steps.append((f"stop {n} to change its " + ", ".join(sorted(locked)), ("op", {"op": "stop", "nodes": [h["id"]]})))
            again.append(n)
        if attrs:
            steps.append((f"change {n}: " + ", ".join(sorted(attrs)), ("op", {"op": "set_node", "id": h["id"], "attrs": attrs})))

    if has("networks"):
        for n, w in nets_wish.items():
            h = None if n in remade else nets_have.get(n)
            if not h:
                steps.append((f"add the network {n}", ("op", {"op": "add_network", "visibility": 1,
                                                               **{k: w[k] for k in ("type", "name", "left", "top", "icon") if k in w}})))
            elif (h.get("left"), h.get("top")) != (w.get("left"), w.get("top")):
                steps.append((f"move the network {n}", ("op", {"op": "move", "network": h["id"], "left": w.get("left", 0), "top": w.get("top", 0)})))

    if has("nodes"):
        made = set()
        for end in sorted(ww, key=str):
            b, a = ww[end], wc.get(end)
            if a == b and end[0] not in leaving and not dropped(a) and not moved(end, b) and (b[0] == "net" or b[1][0] not in leaving):
                continue
            here = {"node": end[0], "iface": end[1], "iface_name": _port(vw, end)}
            if b[0] == "net":
                steps.append((f"plug {end[0]} {here['iface_name']} into {b[1]}",
                              ("op", {"op": "attach", **here, "network": b[1], "type": _iface(vw, end).get("type") or "ethernet"})))
            elif frozenset((end, b[1])) not in made:
                made.add(frozenset((end, b[1])))
                far = {"node": b[1][0], "iface": b[1][1], "iface_name": _port(vw, b[1])}
                steps.append((f"cable {end[0]} {here['iface_name']} to {far['node']} {far['iface_name']}",
                               ("op", {"op": "serial_link" if b[0] == "serial" else "link", "a": here, "b": far})))

    if want.getroot().find("objects/configs") is not None:      # startup configs, when the file has the part for them
        for n, w in wish.items():
            text = unl.startup_config(want, w["id"])
            old = unl.startup_config(cur, have[n]["id"]) if n in have and n not in leaving else None
            if text != old:
                steps.append((f"{'set' if text else 'remove'} the startup config of {n}", ("op", {"op": "set_config", "node": n, "config": text or None})))
            boot = str(w.get("config", "0")) == "1"
            if text and n in have and n not in leaving and boot != (str(have[n].get("config", "0")) == "1"):
                steps.append((f"{n} boots from its startup config" if boot else f"{n} boots without its startup config",
                               ("op", {"op": "set_config", "node": n, "boot_from_saved": boot})))

    mw, mc = meta(want), meta(cur)
    attrs = {k: mw[k] for k in META if mw.get(k) is not None and mw.get(k) != mc.get(k)}
    if attrs:
        steps.append(("change the lab's details: " + ", ".join(sorted(attrs)), ("op", {"op": "set_meta", "attrs": attrs})))
    if again:
        steps.append(("start " + ", ".join(sorted(set(again))) + " again", ("start", sorted(set(again)))))
    return steps


def _iface(v, end):
    nid = next(i for i, x in v["nodes"].items() if x["name"] == end[0])
    return v["nodes"][nid]["interfaces"].get(end[1]) or {}


def _port(v, end):
    return _iface(v, end).get("name") or f"port {end[1]}"


def _resolve(op, lab):
    """Names left in an op by plan() (devices added and networks made by its earlier steps) as the ids they have now."""
    v = unl.view(lab.tree)
    node = {n["name"]: i for i, n in v["nodes"].items()}
    # a hidden one too, a visible one of the same name first: half-way through the steps its ends say nothing (_by_name)
    net = {n.get("name"): i for i, n in sorted(v["networks"].items(), key=lambda x: str(x[1].get("visibility", 1)) != "0")}

    def one(table, x, what):
        if not isinstance(x, str):
            return x
        if x not in table:
            raise Fail(409, f"there is no {what} {x} in the lab now")
        return table[x]
    op = dict(op)
    if "node" in op:
        op["node"] = one(node, op["node"], "device")
    if "network" in op:
        op["network"] = one(net, op["network"], "network")
    for k in ("a", "b"):
        if isinstance(op.get(k), dict):
            op[k] = {**op[k], "node": one(node, op[k].get("node"), "device")}
    return op


def _stop(lab, ids, user, cookie):
    """A stop the next step depends on (a removal, a change refused while running): waited for until the device's machine
    no longer reports it, since live.do_op only queues it (review of step 2, item 1)."""
    import live, time
    got = live.verb_and_wait(lab, "stop", ids, user, cookie)
    bad = [i for i in ids if not (got.get(int(i)) or (False,))[0]]
    if bad:
        raise Fail(409, "it did not stop: " + ", ".join(f"{live.node_name(lab, i)} ({(got.get(int(i)) or (0, 'no answer'))[1]})" for i in bad))
    end = time.monotonic() + 15
    while set(map(int, ids)) & set(map(int, live.remote_running(lab))) and time.monotonic() < end:
        time.sleep(0.2)


def run(lab, steps, user, cookie):
    """The steps, one after another, through the canvas's own edits. Stops at the first refused one: what was done is said,
    and the devices this run stopped (to change them) that are still there are started again."""
    import engine, live, uuid
    path = lab.path
    done, stopped = [], []
    for said, (kind, what) in steps:
        try:
            if kind == "add":
                if what.get("uuid"):                         # a device's QEMU uuid is never shared with another lab's (labs.fresh)
                    what = {**what, "uuid": str(uuid.uuid4())}
                with lab.lock:
                    lab.reload_if_changed()
                    v = unl.view(lab.tree)
                    from eveapi.labdoc import MAX_NODE
                    nid = int(what["id"]) if str(what.get("id", "")).isdigit() and 0 < int(what["id"]) <= MAX_NODE \
                        and int(what["id"]) not in v["nodes"] else next((i for i in range(1, MAX_NODE + 1) if i not in v["nodes"]), None)
                    if nid is None:
                        raise Fail(409, f"this lab holds {MAX_NODE} devices already")
                    ev, rel = live.add_built(lab, [{**what, "id": nid}], user)
                engine._observe(lab.path, rel)
            elif kind == "start":
                ids = {n["name"]: i for i, n in unl.view(lab.tree)["nodes"].items()}
                live.do_op(path, {"op": "start", "nodes": [ids[n] for n in what if n in ids]}, user, cookie)
                stopped = []
            elif what.get("op") == "stop":
                _stop(lab, what["nodes"], user, cookie)
                stopped += [live.node_name(lab, i) for i in what["nodes"]]
            else:
                live.do_op(path, _resolve(what, lab), user, cookie)
        except (Fail, ValueError, OSError, unl.OpError) as e:     # the first refusal (or a lab that cannot be saved) stops the rest
            code = getattr(e, "code", None)
            back = _start_again(lab, stopped, user, cookie)
            raise Fail(code if isinstance(code, int) else 409, f"Stopped at \"{said}\": {getattr(e, 'msg', None) or e}. "
                       + (f"Done before it: {'; '.join(done)}." if done else "Nothing was changed.") + back)
        done.append(said)
    return done


def _start_again(lab, names, user, cookie):
    """After a stopped run: the devices it stopped that are still in the lab are started again, as they were."""
    import live
    ids = {n["name"]: i for i, n in unl.view(lab.tree)["nodes"].items()}
    back = [n for n in dict.fromkeys(names) if n in ids]
    if not back:
        return ""
    try:
        live.do_op(lab.path, {"op": "start", "nodes": [ids[n] for n in back]}, user, cookie)
        return " Started again: " + ", ".join(back) + "."
    except (Fail, ValueError, OSError, unl.OpError) as e:
        return f" Not started again ({getattr(e, 'msg', None) or e}): " + ", ".join(back) + "."


def apply(c):
    """POST /labs/apply {lab: "/folder/name.yaml", file: the lab file's text, dry}."""
    b = c.body if isinstance(c.body, dict) else {}
    text, lab = b.get("file"), labpath.address(str(b.get("lab") or ""))
    if not isinstance(text, str) or not text.strip():
        raise Fail(400, "file: the text of a twinax lab file")
    import re
    if not re.fullmatch(r"(/[^/\\\0]+)+\.yaml", lab) or ".." in lab.split("/"):
        raise Fail(400, "lab must look like /folder/name.yaml")
    try:
        want = labstore.parse(text, "the file").tree
    except (labstore.LabFormatError, ValueError) as e:
        raise Fail(400, f"This is not a twinax lab file: {e}")
    folder, name = lab.rsplit("/", 1)
    name = name[: -len(labpath.END)]
    import os
    if not os.path.exists(core.LABS + lab):
        if b.get("dry"):
            return {"lab": lab, "made": False, "plan": [f"make the lab {name} from the file"]}
        got = core.topology_import(c.user, c.cookie, {"path": folder or "/", "name": name, "file": text})
        return {"lab": got.get("lab", lab), "made": True, "plan": [f"make the lab {name} from the file"], "done": True}
    try:                                                         # the lab's own list, the folder lock and the role, as an edit
        import policy
        ok, why = policy.decide(c.user.get("username", ""), c.user.get("folder") or "/", str(c.user.get("tenant", "0")), "POST", "/api/labs" + lab, None)
    except ImportError:
        ok = True
    if not ok:
        raise Fail(403, why)
    import engine, live, l6f_labmeta
    live.can_edit(dict(c.user, lab_level=None))
    lab_obj = engine.get(core.LABS + lab)
    running = live.remote_running(lab_obj)                      # asked outside the lab's lock, as do_op asks it
    with lab_obj.lock:
        lab_obj.reload_if_changed()
        why = l6f_labmeta.refusal(lab_obj.tree, {"op": "set_node"})
        steps = plan(lab_obj.tree, want, running)
    if why:
        raise Fail(409, why)
    said = [s for s, _ in steps]
    if b.get("dry") or not steps:
        return {"lab": lab, "made": False, "plan": said, "done": not steps}
    run(lab_obj, steps, dict(c.user, lab=lab), c.cookie)
    return {"lab": lab, "made": False, "plan": said, "done": True}


EXTRA_ROUTES[("POST", "/labs/apply")] = apply

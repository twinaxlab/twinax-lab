"""The engine API's objects, built from facts that were gathered once (engine spec, sections 6 and 7). Pure.

`facts` is one dict per lab read (enginev1.facts fills it from the live sources, each read once whatever the number of
nodes). Everything the app shows about a lab comes out of here, so the socket's snapshot, the single-object reads and
the whole-lab read can never disagree.
"""
import devtypes, enginestate, links, unl

MASTER = "master"


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def ends(view):
    """{network id: [(node, iface), ...]} in a stable order."""
    out = {}
    for nid in sorted(view.get("nodes") or {}):
        for iid in sorted(view["nodes"][nid].get("interfaces") or {}):
            net = view["nodes"][nid]["interfaces"][iid].get("network_id") or 0
            if net:
                out.setdefault(net, []).append((nid, iid))
    return out


def link_id(node, iface):
    return f"l{int(node)}-{int(iface)}"


def link_table(view):
    """{link id: {"a", "b", "network"}}. A cable between two interfaces is one link, named by its lower end. An interface
    on a network with other than exactly two attachments (or on a visible network) is a link of its own to that network."""
    nets, out = view.get("networks") or {}, {}
    for net, es in ends(view).items():
        p2p = len(es) == 2 and _int((nets.get(net) or {}).get("visibility"), 1) == 0
        if p2p:
            (an, ai), (bn, bi) = es
            out[link_id(an, ai)] = {"a": {"node": an, "iface": ai}, "b": {"node": bn, "iface": bi}, "network": net}
        else:
            for n, i in es:
                out[link_id(n, i)] = {"a": {"node": n, "iface": i}, "b": {"network": net}, "network": net}
    return out


def link_of(table):
    """{(node, iface): link id} for both ends of every link."""
    out = {}
    for lid, l in table.items():
        out[(l["a"]["node"], l["a"]["iface"])] = lid
        if "node" in l["b"]:
            out[(l["b"]["node"], l["b"]["iface"])] = lid
    return out


def node_object(f, nid, links_by_end=None):
    view = f["view"]
    n = view["nodes"][nid]
    k = str(nid)
    t = (f.get("types") or {}).get(nid) or {"id": n.get("template") or n.get("type"), "kind": "host"}
    member = (f.get("where") or {}).get(k) or MASTER
    machine = next((m for m in f.get("machines") or [] if m["id"] == member), {"id": member, "name": member})
    why = (f.get("unavailable") or {}).get(k)
    local, remote = (f.get("usage") or {}).get(k), (f.get("remote") or {}).get(k)
    running = bool(local or (remote and remote.get("state") in ("starting", "running", "stopping")))
    pending = (f.get("pending") or {}).get(k)
    pattern = bool(devtypes.readiness_pattern(t, devtypes.builder_for(t, member)))      # the line on the builder that runs it
    st = enginestate.node_state({"machine_ok": not why, "machine_why": why, "running": running, "ready": k in (f.get("ready") or {}),
                                 "has_pattern": pattern, "pending": pending, "has_disk": bool((f.get("has_disk") or {}).get(k)),
                                 "died": (f.get("died") or {}).get(k)})
    if st["name"] == "ready" and k not in (f.get("ready_late") or ()):
        st["ready_s"] = (f.get("ready") or {}).get(k)       # this boot's time to ready, when it is a true one (step 5c)
    since = (f.get("since") or {}).get(k) or {}
    wanted = (f.get("wanted") or {}).get(k)
    if wanted is None:                                   # nothing asked through twinax yet: what is observed is what is wanted
        wanted = "running" if running else "stopped"
    # how far its console record goes (bytes): the canvas's "console has news" compares it with what the viewer has seen
    nxt = (f.get("rec_bytes") or {}).get(k, (remote or {}).get("rec_bytes"))
    # a name is built per port: an interface id past any real one (a file made by hand) does not count (B1-03)
    eth = max(_int(n.get("ethernet"), 0), max([i for i in n.get("interfaces") or {} if i <= unl.MAX_IFACE] + [-1]) + 1)
    names = devtypes.iface_names(t, eth)
    lbe = links_by_end if links_by_end is not None else link_of(link_table(view))
    ifs = []
    for iid in sorted(n.get("interfaces") or {}):
        i = n["interfaces"][iid]
        if i.get("type") not in (None, "ethernet"):
            continue
        ifs.append({"id": iid, "name": names[iid] if 0 <= iid < len(names) else i.get("name"), "label": i.get("name"),
                    **({"network": i["network_id"]} if i.get("network_id") else {}),
                    **({"link": lbe[(nid, iid)]} if (nid, iid) in lbe else {}),
                    "addresses": (f.get("addresses") or {}).get((nid, iid)) or {}, "live": running and bool(i.get("network_id"))})
    out = {"id": nid, "name": n.get("name"), "type": t.get("id"), "kind": t.get("kind"), "node_type": n.get("type"), "image": n.get("image") or "",
           "cpu": _int(n.get("cpu")), "ram": _int(n.get("ram")), "icon": n.get("icon") or "", "left": n.get("left"), "top": n.get("top"), "ethernet": eth,
           "state": {**st, "since": since.get("since")}, "wanted": wanted,
           "machine": {"id": machine["id"], "name": machine.get("name"), "pinned": k in (f.get("pins") or {})},
           "console": {"kind": n.get("console") or "telnet", "recorded": k in (f.get("recorded") or ()),
                       **({"boot": f["boots"][k]} if k in (f.get("boots") or {}) else {}),
                       **({"next": nxt} if isinstance(nxt, int) else {})},
           "interfaces": ifs}
    u = local or remote
    if running and u:
        out["usage"] = {"cpu_pct": u.get("cpu_pct"), "mem_mb": u.get("mem_mb"), "up_s": u.get("uptime_s", u.get("up_s"))}
        wall = (f.get("mem_max") or {}).get(k) if local else (remote or {}).get("mem_max_mb")
        used = (f.get("wall_used") or {}).get(k) if local else (remote or {}).get("wall_used_mb")
        if isinstance(wall, int) and wall > 0:
            out["usage"]["limit_mb"] = wall               # its own memory wall (min of memory.high and memory.max)
            if isinstance(used, int):
                out["usage"]["wall_used_mb"] = used       # its working set against that wall (no page cache)
    if (f.get("moving") or {}).get(k):
        out["moving"] = f["moving"][k]
    if (f.get("frozen") or {}).get(k):
        out["frozen"] = True
    if t.get("web"):                                     # its type declares a web interface: the app offers "Open web page" (F22)
        out["web"] = t["web"]
    if (f.get("synced") or {}).get(k) is not None and member != MASTER:
        out["disk"] = {"synced_at": f["synced"][k]}
    return out


def link_objects(f, table=None):
    view = f["view"]
    table = table if table is not None else link_table(view)
    run = lambda nid: str(nid) in (f.get("usage") or {}) or ((f.get("remote") or {}).get(str(nid)) or {}).get("state") in ("starting", "running", "stopping")
    recs = f.get("links") or {}
    usage, remote = f.get("usage") or {}, f.get("remote") or {}

    def where(nid):
        if str(nid) in usage:
            return "here"
        return "remote" if (remote.get(str(nid)) or {}).get("state") in ("starting", "running") else None
    waiting = set(links.pending(table, recs, f.get("link_sigs") or {}, where))
    cnt, since = f.get("counters") or {}, f.get("counters_since") or {}

    def end_counters(end):
        key = (end.get("node"), end.get("iface"))
        if "node" not in end or key not in cnt:
            return None
        return {**cnt[key], "since": since.get(key)}
    def toward(w, l, side):
        """The conditioning toward one end: what the link holds, else what is on that end's interface (set before links
        were objects: on, as it acts), else off. None for the network side of an attachment."""
        end = l[side]
        if "node" not in end:
            return None
        got = links.cond_of(w, side)
        if got is None:
            wire = (f.get("quality") or {}).get((end["node"], end["iface"])) or {}
            got = {**links.OFF, **wire, "on": any(wire.get(x) for x in links.linkend.FIELDS)}
        return {**links.OFF, **got}
    out = []
    for lid in sorted(table, key=lambda x: tuple(int(p) for p in x[1:].split("-"))):
        l = table[lid]
        w = recs.get(lid) or {}
        cond = {s: toward(w, l, s) for s in ("a", "b")}
        live = run(l["a"]["node"]) and (run(l["b"]["node"]) if "node" in l["b"] else True)
        ca, cb = end_counters(l["a"]), end_counters(l["b"])
        o = {"id": lid, **l, "live": bool(live), "state": enginestate.link_state(w), "stopped": bool(w.get("stopped")),
             "disconnected": {"a": bool((w.get("disconnected") or {}).get("a")), "b": bool((w.get("disconnected") or {}).get("b"))},
             "conditioning": cond, "counters": {"a": ca, "b": cb} if (ca or cb) else None, "pending": lid in waiting}
        cap = (f.get("captures") or {}).get((l["a"]["node"], l["a"]["iface"])) or (
            (f.get("captures") or {}).get((l["b"]["node"], l["b"]["iface"])) if "node" in l["b"] else None)
        if cap:
            o["capture"] = cap
        out.append(o)
    return out


# What each object always has (the API description's response shapes; a unit test holds the builders to it). Keys that
# appear only sometimes (usage, disk, moving, frozen, capture, a state's reason) are named beside them.
SHAPES = {
    "lab": {"always": ("id", "name", "path", "version", "me", "settled", "ready", "nodes", "links", "networks", "texts", "machines"), "sometimes": ()},
    "node": {"always": ("id", "name", "type", "kind", "node_type", "image", "cpu", "ram", "icon", "left", "top", "ethernet", "state", "wanted",
                        "machine", "console", "interfaces"), "sometimes": ("usage", "disk", "moving", "frozen", "web")},
    "link": {"always": ("id", "a", "b", "network", "live", "state", "stopped", "disconnected", "conditioning", "counters", "pending"),
             "sometimes": ("capture", "message")},
    "counters": {"always": ("id", "a", "b"), "sometimes": ("detail",)},
    "capture": {"always": ("link",), "sometimes": ("id", "end", "running", "packets", "seconds", "filter", "started", "bytes", "file")},
    "links": {"always": ("links",), "sometimes": ()},
    "machines": {"always": ("machines",), "sometimes": ()},
    "measurements": {"always": ("measurements",), "sometimes": ()},
    "console": {"always": (), "sometimes": ("boot", "boots", "offset", "next", "text", "first_line", "info", "missing")},      # a record, or only why there is none
    "openapi": {"always": ("openapi", "info", "paths", "components"), "sometimes": ()},
    "accepted": {"always": ("version", "intent"), "sometimes": ()},
    "settled": {"always": ("settled", "pending"), "sometimes": ()},
    "waited": {"always": ("until", "ready", "settled", "pending", "timed_out", "waited_s", "waiting_on"), "sometimes": ()},
    # a verb a feature carries out (move, pin, snapshot, save point): the lab version, then that feature's own answer
    "taken": {"always": ("version",), "sometimes": ("node", "member", "kind", "est_s", "started", "fresh", "message", "running", "label",
                                                   "step", "last", "result")},
    "snapshots": {"always": ("snapshots",), "sometimes": ()},
    "savepoints": {"always": ("savepoints",), "sometimes": ()},
    "deleted": {"always": ("deleted",), "sometimes": ()},
    "day0": {"always": ("node", "type", "booted", "config_on", "files", "note"), "sometimes": ("kept",)},
    "palette": {"always": ("groups",), "sometimes": ()},
    "image": {"always": ("type", "state"), "sometimes": ("installed", "how", "step", "done", "total", "reason", "started", "guide")},
}


def describe(routes, prefix="/api/twinax"):
    """The API's description from the route table [(method, path, summary, shape name)]: a route cannot exist without
    appearing here, and a shape it names must be one of SHAPES."""
    paths = {}
    for method, path, summary, shape in routes:
        paths.setdefault(prefix + path, {})[method.lower()] = {"summary": summary, "responses": {"200": {"description": shape,
                                                               "content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{shape}"}}}}}}
    schemas = {name: {"type": "object", "required": list(SHAPES[name]["always"]),
                      "properties": {k: {} for k in SHAPES[name]["always"] + SHAPES[name]["sometimes"]}} for name in sorted({r[3] for r in routes})}
    return {"openapi": "3.0.3", "info": {"title": "twinax lab API", "version": "1"}, "paths": paths, "components": {"schemas": schemas}}


def lab_object(f):
    view = f["view"]
    table = link_table(view)
    lbe = link_of(table)
    nodes = [node_object(f, nid, lbe) for nid in sorted(view.get("nodes") or {})]
    links = link_objects(f, table)
    counts = {net: len(es) for net, es in ends(view).items()}
    nets = [{**{k: n.get(k) for k in ("id", "name", "type", "left", "top", "visibility")}, "count": counts.get(nid, 0)}
            for nid, n in sorted((view.get("networks") or {}).items())]
    pend = [{"node": _int(k), "verb": v} for k, v in sorted((f.get("pending") or {}).items())]
    settled = enginestate.settled(nodes, links, pend)
    return {"id": view.get("id"), "name": view.get("name"), "path": f.get("lab_path"), "version": f.get("version"), "me": f.get("me"),
            "settled": settled, "ready": enginestate.lab_ready(nodes, settled), "nodes": nodes, "links": links, "networks": nets,
            "texts": [view["texts"][k] for k in sorted(view.get("texts") or {})], "machines": f.get("machines") or []}

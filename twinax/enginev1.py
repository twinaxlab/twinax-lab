"""The engine API, /api/twinax/v1/... (engine spec, section 6). It starts with the one endpoint the console record needs,
placed under its final path so it never moves; step 4 adds the lab, node, interface and link objects here.

GET /v1/labs/{lab id}/nodes/{node}/console?boot=&offset=&limit=
    -> {boot, boots, offset, next, text, first_line, info}  or  {missing: "<why there is no record>"}
"""
import json, logging, os, re, socket, subprocess, sys, time

import conrecm, core, devtypes, engineobj, enginestate, enginetypes, links, placement, unl, wanted
from core import Fail, PATTERN_ROUTES

LAB = r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"   # either case (M5)
SNAP = r"[A-Za-z0-9_-]{1,40}"           # a snapshot's name (snapshots.check_name says the same)
POINT = r"\d{8}-\d{6}"                 # a save point's id
DAY0 = r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"   # a day-0 file's name (day0files.NAME_OK)
TYPE = r"[A-Za-z0-9][A-Za-z0-9._+-]{0,80}"  # a device type's id (devtypes.ID_OK)


def lab_of(c, lab_id):
    """The lab file of an id in the path. This only picks which lab a request means: it is not access control. A user's
    requests are about the lab they have open (or name with ?lab=), an admin's about any. twinax's users share running labs
    on purpose (one running copy per lab, the others join), and any user may name any lab, so an id that is not the named
    lab is a mix-up to point out, not a refusal of rights (per-lab permissions, CML F32, are new work if accounts grow)."""
    rel = core.lab_paths([lab_id]).get(lab_id)
    if not rel:
        raise Fail(404, "no such lab")
    if c.user.get("role") != "admin" and c.user.get("lab_refused") and not c.user.get("lab"):
        raise Fail(403, c.user["lab_refused"])                   # the folder lock (audit M-14)
    if c.user.get("role") != "admin" and c.user.get("lab") != rel:
        raise Fail(403, "that is not the lab this request names: open it first, or name it with ?lab=")
    return rel


def _int(v, default):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def r_console(c):
    lab_id, node = c.m.group(1), int(c.m.group(2))
    lab_of(c, lab_id)
    boot = _int(c.q.get("boot"), None)
    got = conrecm.read(lab_id, node, boot, max(0, _int(c.q.get("offset"), 0)), min(max(1, _int(c.q.get("limit"), 1 << 20)), 4 << 20))
    if "missing" in got:
        return {"missing": got["missing"]}
    return {"boot": got["boot"], "boots": got["boots"], "offset": got["offset"], "next": got["next"],
            "text": got["data"].decode("utf-8", "replace"), "first_line": got["first_line"], "info": got["info"]}


# ---------------------------------------------------------------- the lab's objects (read side)
SINCE = enginestate.Since(os.path.join(core.DATA, "engine", "state"))
WANTED = wanted.Store(os.path.join(core.DATA, "engine", "wanted"))      # what was asked of each device (the verbs write it)
LINKS = links._STORE[0] = links.Store(os.path.join(core.DATA, "engine", "links"))   # what each link is wanted to be (step 6)
INTERRUPTED = WANTED.interrupted()   # the verbs in flight when the service last stopped: the supervisor carries them out
WANTED.drop_pending()         # and until it does, none is pending for ever (it marks again what it carries out)
REPLAYED = [False, time.time()]   # [the replay after a reboot has run, when this service started]: until then (a minute at
                                  # most) a read does not make "wanted" follow what is seen: after a reboot nothing runs yet


UNJUDGED = {"labs": set(), "until": 0.0}   # labs the replay after a reboot could not read yet, and until when they wait (M-45)


def observing(lab_id=None):
    """A read may make "wanted" follow what it sees: after the replay (a minute at most), and never for a lab the replay
    could not judge yet: it would read "not running" and the retry would find nothing wanted (review 6 round 2, item 6)."""
    if lab_id is not None and lab_id in UNJUDGED["labs"] and time.time() < UNJUDGED["until"]:
        return False
    return REPLAYED[0] or time.time() - REPLAYED[1] > 60
log = logging.getLogger("engine")


def machines(ctl):
    """One entry per computer. The master's computer with its own agent is one machine with one RAM budget."""
    if ctl is None:
        return [{"id": "master", "name": socket.gethostname(), "state": "healthy", "health": [], "runtimes": [],
                 "can": placement.can_of({})}]
    pool = ctl.pool_members()
    host = placement.host_agent(ctl.store.all())
    out = []
    for p in pool:
        if host and p["id"] == host["id"]:
            continue                                         # shown as part of the master's machine
        caps = p.get("caps") or {}
        mine = p["id"] == "master"
        twinax = bool(host) if mine else True
        hc = (host or {}).get("caps") or {} if mine else caps
        # this server runs what its own agent says (review C12)
        out.append({"id": p["id"], "name": p["name"], "state": p["state"], "health": [] if p["state"] == "healthy" else [p["state"]],
                    "ram_mb": p.get("total_mb"), "free_mb": p.get("free_mb"), "cpus": caps.get("cpus"), "load": p.get("load"),
                    "disk_free_gb": caps.get("disk_gb"), "runtimes": ["twinax"] if twinax else [],
                    "can": placement.can_of(hc),
                    # how it carries a point-to-point cable, and which outside-network tags it offers (step 6)
                    "cable": hc.get("cable"), "outside": hc.get("outside") or []})
    return out


def quality_table(run=subprocess.run):
    """{host interface: {delay_ms, jitter_ms, loss_pct, rate_kbit}} for every interface of this machine with conditioning,
    from one `tc` call."""
    try:
        rows = json.loads(run(["tc", "-j", "qdisc", "show"], capture_output=True, text=True, timeout=10).stdout or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    out = {}
    for q in rows if isinstance(rows, list) else []:
        if not isinstance(q, dict) or q.get("kind") != "netem":
            continue
        o = q.get("options") or {}
        d = o.get("delay") or {}
        out[q.get("dev")] = {"delay_ms": round(float(d.get("delay") or 0) * 1000, 3), "jitter_ms": round(float(d.get("jitter") or 0) * 1000, 3),
                             "loss_pct": round(float(((o.get("loss-random") or {}).get("loss") or 0)) * 100, 3),
                             "rate_kbit": int(((o.get("rate") or {}).get("rate") or 0) * 8 // 1000)}
    return out


def wire_quality(lab_id, ports, table):
    """{(node, port): conditioning on its interface here}: what /link/quality set on a port before it had a cable (on its
    interface, where the link leaves it) is shown as on, as it acts, never OFF (Codex r2 N-04; the old facts read it)."""
    out = {}
    for k in ports:
        for dev in core.twinax_taps(lab_id, *k):
            if dev in table:
                out[k] = table[dev]
                break
    return out


def facts(lab, user, spans=None):
    """Everything the lab's objects need, each source read once. `spans` = a dict to fill with the ms each source took
    (the read's own cost breakdown, asked with ?timing=1)."""
    t_ = [time.perf_counter()]
    def span(name):
        if spans is not None:
            now = time.perf_counter()
            spans[name] = round(spans.get(name, 0) + (now - t_[0]) * 1000, 3)
            t_[0] = now
    import live
    view = live.dyn_view(lab, unl.view(lab.tree))       # with a router's slots: its ports are named by them
    span("view")
    lab_id, tenant = view.get("id"), user["tenant"]
    cl = sys.modules.get("cluster")
    ctl = getattr(cl, "CTL", None) if cl else None
    f = {"view": view, "lab_path": user.get("lab"), "version": lab.version, "me": user.get("username"), "tenant": tenant}
    f["types"] = {nid: devtypes.type_of(enginetypes.STORE, n) for nid, n in view["nodes"].items()}
    span("types")
    f["machines"] = machines(ctl)
    span("machines")
    host = placement.host_agent(ctl.store.all()) if ctl else None
    where, remote, recorded = {}, {}, set()
    if ctl:
        where = {str(n): placement.shown(m, host) for n, m in ctl.placement.lab(lab_id).items()}
        f["pins"] = {str(n): placement.shown(m, host) for n, m in ctl.placement.pins(lab_id).items()}
        for mid, r in ctl.reports.items():
            if ctl._unusable(ctl.store.get(mid), False):
                continue
            for e in r.get("running", []):
                if e["lab"] == lab_id:
                    remote[str(e["node"])] = {**e, "member": mid}
                    if e.get("rec"):
                        recorded.add(str(e["node"]))
        f["unavailable"] = {str(n): why for n, why in ctl.unavailable(lab_id).items()}
        f["synced"] = {str(n): at for n, at in ctl.sync_times(lab_id).items()}
        f["moving"] = {str(n): {k: j[k] for k in ("to", "kind", "phase", "pct", "state", "reason") if k in j}
                       for n, j in (ctl.mover.status(lab_id) or {}).items() if j.get("state") not in ("done", "failed")}
    f["where"], f["remote"] = where, remote
    f["frozen"] = {k: True for k, r in remote.items() if r.get("frozen")}     # the freeze verb: its agent's report says it
    span("placement and reports")
    try:
        r = conrecm.conrecd.call({"op": "list"})
        mine = [d for d in (r or {}).get("devices") or [] if d.get("lab") == lab_id]
        recorded |= {str(d["node"]) for d in mine}
        f["boots"] = {str(d["node"]): d["boot"] for d in mine if d.get("boot")}      # the boot being recorded, where this machine's recorder holds it
        f["rec_bytes"] = {str(d["node"]): d["bytes"] for d in mine if isinstance(d.get("bytes"), int)}   # how far each record goes
        f["ready"] = {str(d["node"]): d["ready"] for d in mine if isinstance(d.get("ready"), (int, float)) and not isinstance(d.get("ready"), bool)}
        f["ready_late"] = {str(d["node"]) for d in mine if d.get("ready_late")}
    except Exception:
        pass
    # ready = the device's own console said so in its current boot: here from this machine's recorder, for a device on a
    # member from its agent's report. Never by time, and only while the device runs.
    f["ready"] = {**(f.get("ready") or {}), **{k: r["ready"] for k, r in (f.get("remote") or {}).items() if isinstance(r, dict) and r.get("ready") is not None}}
    f["ready_late"] = set(f.get("ready_late") or ()) | {k for k, r in (f.get("remote") or {}).items() if isinstance(r, dict) and r.get("ready_late")}
    f["recorded"] = recorded
    span("recorder")
    ports = {(int(n), int(i)): None for n, nd in view["nodes"].items() for i in nd.get("interfaces") or {}}
    try:
        import addrs
        f["addresses"] = {(int(n), int(i)): a for n, ifs in addrs.LEARNER.view(lab_id).items() for i, a in ifs.items() if int(n) in view["nodes"]}
    except Exception:
        f["addresses"] = {}
    span("addresses")
    f["captures"] = core.capture_facts(lab_id, ports)      # an agent's capture by lab, node and port (core.capture_index)
    span("captures")
    f["quality"] = wire_quality(lab_id, ports, quality_table())   # this machine's own devices: where /link/quality acts
    span("link quality")
    link_facts(f, view, remote)
    span("links")
    # what is wanted of each device: a verb in flight, else what is seen (a device started or stopped behind twinax's back, or
    # one that stopped on its own, is wanted as it is: the engine never fights the user). A silent machine says nothing.
    away = set(f.get("unavailable") or {})
    with WANTED.batch():
        for nid in view["nodes"]:
            if str(nid) not in away and observing(lab_id):
                WANTED.observe(lab_id, nid, str(nid) in remote)
    w = WANTED.get(lab_id)
    f["pending"] = {str(n): v["verb"] for n, v in w.items() if v.get("verb") and n in view["nodes"]}
    f["wanted"] = {str(n): "running" if v["run"] else "stopped" for n, v in w.items()}
    for n in live.delayed(lab_id) & set(view["nodes"]):       # asked, and waiting for its boot delay
        f["pending"][str(n)], f["wanted"][str(n)] = "start", "running"
    f["start_failed"] = {n for n in view["nodes"] if str(n) not in remote and live.start_failed(lab_id, n)}
    span("wanted")
    # state bookkeeping: has a disk, why it stopped, since when
    now, since, disk, died, unbuilt = time.time(), {}, {}, {}, set()
    for nid in view["nodes"]:
        k = str(nid)
        on_member = where.get(k, "master") != "master"
        kept = SINCE.get(lab_id, nid)
        disk[k] = bool(remote.get(k)) or (kept.get("state") not in (None, "never_built") if on_member or kept else False)
        if enginestate.kept_failure(kept):
            died[k] = kept["reason"]
        if kept.get("unbuilt") and not remote.get(k):      # it never ran: "never built", or stopped with why its start failed
            unbuilt.add(k)
            disk[k] = k in died
    f["has_disk"], f["died"], f["unbuilt"] = disk, died, unbuilt
    f["since"] = since
    f["_now"], f["_lab_id"] = now, lab_id
    span("disk and since")
    return f


def link_facts(f, view, remote):
    """The link object's facts (step 6): the stored values of each link, the counters of each running end (from its
    agent's report), since when they count (the device's start: its interface was made then), and what a member has
    confirmed it applied."""
    lab_id = view.get("id")
    table = engineobj.link_table(view)
    f["link_table"] = table
    f["links"] = links.store().all(lab_id, table) if links.store().has(lab_id) else {}
    now, cnt, since, sigs = time.time(), {}, {}, {}
    for k, r in remote.items():
        for i, c in (r.get("counters") or {}).items():
            cnt[(int(k), int(i))] = c
            if isinstance(r.get("up_s"), (int, float)):
                since[(int(k), int(i))] = round(now - r["up_s"])
        if r.get("links"):
            sigs[int(k)] = r["links"]
    f["counters"], f["counters_since"], f["link_sigs"] = cnt, since, sigs


def stamp(f, nodes):
    """Write each node's state into the time-in-state store and put `since` on the objects (a state seen for the first time starts now)."""
    with SINCE.batch():
        for n in nodes:
            st = n["state"]
            n["state"]["since"] = SINCE.update(f["_lab_id"], n["id"], st["name"], st.get("reason"), f["_now"], merge=True)[0]
    return nodes


def lab_read(lab, user):
    f = facts(lab, user)
    obj = engineobj.lab_object(f)
    stamp(f, obj["nodes"])
    return obj


def _lab(c):
    import engine
    rel = lab_of(c, c.m.group(1))
    user = {**c.user, "lab": rel}
    return engine.get(core.LABS + rel), user


def r_lab(c):
    lab, user = _lab(c)
    if c.q.get("timing"):                              # where the read's time goes (for the gate and the language benches)
        spans, t0 = {}, time.perf_counter()
        f = facts(lab, user, spans)
        t1 = time.perf_counter()
        obj = engineobj.lab_object(f)
        t2 = time.perf_counter()
        stamp(f, obj["nodes"])
        t3 = time.perf_counter()
        body = json.dumps(obj)
        t4 = time.perf_counter()
        return {"ms": {**spans, "objects": round((t2 - t1) * 1000, 3), "stamp": round((t3 - t2) * 1000, 3), "json": round((t4 - t3) * 1000, 3),
                       "total": round((t4 - t0) * 1000, 3)}, "bytes": len(body), "nodes": len(obj["nodes"])}
    return lab_read(lab, user)


def r_node(c):
    lab, user = _lab(c)
    nid = int(c.m.group(2))
    f = facts(lab, user)
    if nid not in f["view"]["nodes"]:
        raise Fail(404, f"no node {nid} in that lab")
    return stamp(f, [engineobj.node_object(f, nid)])[0]


def r_links(c):
    lab, user = _lab(c)
    return {"links": engineobj.link_objects(facts(lab, user))}


def r_link(c):
    lab, user = _lab(c)
    for l in engineobj.link_objects(facts(lab, user)):
        if l["id"] == c.m.group(2):
            return l
    raise Fail(404, "no such link in that lab")


# ---------------------------------------------------------------- verbs (write side): record what is wanted, answer at once
VERBS = ("start", "stop", "reload", "wipe")


def _verb(c, verb, nodes=None):
    """One verb on some nodes of a lab (None = all). The answer does not wait for any device: progress is events on the
    socket and `settled`. Nothing is refused: what cannot be done comes back as an event with one sentence."""
    import live
    lab, user = _lab(c)
    have = unl.view(lab.tree)["nodes"]
    ids = sorted(have) if nodes is None else [int(n) for n in nodes]
    missing = [n for n in ids if n not in have]
    if missing:
        raise Fail(404, f"no node {missing[0]} in that lab")
    live.RUNTIME[verb](lab, {"op": verb, "nodes": ids}, user, c.cookie)
    w = WANTED.get(lab.tree.getroot().get("id"))
    return core.Accepted({"version": lab.version, "intent": {str(n): w[n]["intent"] for n in ids if n in w}})


def r_node_verb(c):
    return _verb(c, c.m.group(3), [int(c.m.group(2))])


def r_lab_verb(c):
    nodes = (c.body or {}).get("nodes") if isinstance(c.body, dict) else None
    if nodes is not None and (not isinstance(nodes, list) or not all(isinstance(n, int) or str(n).isdigit() for n in nodes)):
        raise Fail(400, "nodes is a list of node ids")
    return _verb(c, c.m.group(2), nodes)


def r_freeze(c):
    """freeze | unfreeze of one running device: answered at once; the event says what happened (with its sentence)."""
    import live
    lab, user = _lab(c)
    nid = int(c.m.group(2))
    if nid not in unl.view(lab.tree)["nodes"]:
        raise Fail(404, f"no node {nid} in that lab")
    why = live.freeze_node(lab, nid, c.m.group(3) == "freeze", user)
    return core.Accepted({"version": lab.version, "node": nid, **({"message": why} if why else {})})


def pending(lab_id, have):
    """[{node, verb, since}] of what was asked and is not done; a start that waits for its boot delay is one."""
    import live
    out = [p for p in WANTED.pending(lab_id) if p["node"] in have]
    return out + [{"node": n, "verb": "start", "since": None} for n in sorted(live.delayed(lab_id) & have - {p["node"] for p in out})]


def r_settled(c):
    lab, user = _lab(c)
    obj = lab_read(lab, user)
    have = {n["id"] for n in obj["nodes"]}
    return {"settled": obj["settled"], "pending": pending(obj["id"], have)}


WAIT_MAX_S = 55               # the longest a held wait is kept open: under Apache's own proxy time limit (60 s by default);
                              # a script that waits longer asks again
WAIT_CHECK_S = 10             # a held wait looks again after this long even with no event (a safety net only: events wake it)


def waiting_on(obj):
    """[{node, state, reason}] of what holds the lab back: a node that is not what is wanted of it, or one that runs and
    has not said it is ready. The reason is its state's own, else its last verb's sentence (a start that did not fit)."""
    import live
    out = []
    for n in obj.get("nodes") or []:
        st = n.get("state") or {}
        failed = "" if st.get("name") in enginestate.RUNNING else live.start_failed(obj["id"], n["id"])
        if enginestate.agrees(n) and st.get("readiness") != "pending" and not failed:
            continue
        why = st.get("reason") or failed or ("" if n["id"] not in live.delayed(obj["id"]) else "it waits for its boot delay")
        if not why:
            last = live.last_result(obj["id"], n["id"]) or {}
            why = last.get("reason") or ("its console has not said it is ready yet" if st.get("readiness") == "pending" else "")
        out.append({"node": n["id"], "state": st.get("name"), "reason": why})
    return out


def r_wait(c):
    """GET .../wait?until=ready|settled&timeout=s: held until the lab is ready (settled, and every running device has
    said so on its console) or settled, or until `timeout`. Woken by the lab's own events (the ones the socket sends),
    never by a poll from the caller: a script starts a lab, then makes this one request."""
    import engine, live
    lab, user = _lab(c)
    until = c.q.get("until") or "ready"
    if until not in ("ready", "settled"):
        raise Fail(400, "until is ready or settled")
    try:
        timeout = min(WAIT_MAX_S, max(0.0, float(c.q.get("timeout") or WAIT_MAX_S)))
    except ValueError:
        raise Fail(400, "timeout is a number of seconds")
    state = lambda n: n.get("state") or {}
    news, t0 = __import__("threading").Event(), time.monotonic()
    fn = lambda ev: news.set() if ((ev or {}).get("op") or {}).get("op") in ("state", "link_state") else None    # a canvas edit wakes nobody
    engine.subscribe(lab.path, fn)
    try:
        while True:
            news.clear()
            obj = lab_read(lab, user)
            # every verb is done and a start failed: "ready" will not come by waiting, the answer says which (Duet A-307)
            done = obj[until] or (obj["settled"] and any(live.start_failed(obj["id"], n["id"]) and state(n).get("name") not in enginestate.RUNNING
                                                         for n in obj["nodes"]))
            left = timeout - (time.monotonic() - t0)
            if done or left <= 0:
                have = {n["id"] for n in obj["nodes"]}
                return {"until": until, "ready": obj["ready"], "settled": obj["settled"], "timed_out": not done,
                        "pending": pending(obj["id"], have), "waited_s": round(time.monotonic() - t0, 3),
                        "waiting_on": waiting_on(obj),
                        # they run, and nothing on their console tells when they have booted (Duet A-313)
                        "not_known": [n["id"] for n in obj["nodes"] if state(n).get("name") == "started" and state(n).get("readiness") == "unknown"]}
            news.wait(min(left, WAIT_CHECK_S))
    finally:
        engine.unsubscribe(lab.path, fn)


# ---------------------------------------------------------------- verbs that features already carry out (spec section 6:
# "where what twinax already has sits"): moves, the pin, RAM snapshots and save points are verbs on a node or a lab here. Each
# hands the request to the feature's own handler, as the lab it names, so there is one implementation: its old route and
# its screen keep working, and nothing is built twice.
def _delegate(c, method, path, body=None, q=None, accepted=False):
    rel = lab_of(c, c.m.group(1))
    fn = core.EXTRA_ROUTES.get((method, path))
    if fn is None:
        raise Fail(503, "that part does not run on this server (no cluster here)" if path.startswith("/lab/placement")
                   else "that part does not run on this server")
    got = fn(core.Ctx({**c.user, "lab": rel}, c.cookie, {k: str(v) for k, v in (q or {}).items()}, body or {}, c.handler))
    if not accepted:
        return got
    import engine
    return core.Accepted({"version": engine.get(core.LABS + rel).version, **(got if isinstance(got, dict) else {"result": got})})


def _body(c):
    return c.body if isinstance(c.body, dict) else {}


def r_move(c):
    """The target is a machine; which runtime of it takes the device is the engine's choice (as for the pin)."""
    b = _body(c)
    if not b.get("machine"):
        raise Fail(400, "machine is the machine to move the device to")
    kind = b.get("kind")
    if kind is not None and kind not in ("live", "warm", "quick"):
        raise Fail(400, "kind is live, warm or quick")
    member = str(b["machine"])
    cl = sys.modules.get("cluster")
    ctl = getattr(cl, "CTL", None) if cl else None
    if ctl is not None and member == placement.MASTER:
        node = unl.view(_lab(c)[0].tree)["nodes"].get(int(c.m.group(2))) or {}
        member = placement.runtime_for(member, placement.host_agent(ctl.store.all()), node.get("type"))
    return _delegate(c, "POST", "/lab/placement/move", {"node": int(c.m.group(2)), "member": member, **({"kind": kind} if kind else {})}, accepted=True)


def r_machine(c):
    b = _body(c)
    if "machine" not in b:
        raise Fail(400, 'machine is a machine id, or "auto"')
    m = b.get("machine")
    return _delegate(c, "POST", "/lab/placement", {"node": int(c.m.group(2)), "member": "" if m in (None, "", placement.AUTO) else str(m)}, accepted=True)


def r_snapshots(c):
    return {"snapshots": _delegate(c, "GET", "/snap/node", q={"node": int(c.m.group(2))})}


def r_snapshot_take(c):
    return _delegate(c, "POST", "/snap/node/take", {"node": int(c.m.group(2)), "name": _body(c).get("name")}, accepted=True)


def r_snapshot_restore(c):
    return _delegate(c, "POST", "/snap/node/restore", {"node": int(c.m.group(2)), "name": c.m.group(3)}, accepted=True)


def r_snapshot_delete(c):
    return _delegate(c, "POST", "/snap/node/delete", {"node": int(c.m.group(2)), "name": c.m.group(3)})


def r_savepoints(c):
    return {"savepoints": _delegate(c, "GET", "/snap/points")}


def r_savepoint_take(c):
    return _delegate(c, "POST", "/snap/points/take", {"label": _body(c).get("label")}, accepted=True)


def r_savepoint_restore(c):
    return _delegate(c, "POST", "/snap/points/restore", {"id": c.m.group(2)}, accepted=True)


def r_savepoint_delete(c):
    return _delegate(c, "POST", "/snap/points/delete", {"id": c.m.group(2)})


def r_measurements(c):
    """What each device type really took on this cluster: time to ready and RAM per type, image, machine and builder, from
    the boots that happened (measure.py). A type nobody booted has no row: never a guess."""
    import measure
    return {"measurements": measure.Store(os.path.join(core.DATA, "engine", "measure.json")).all()}


def r_machines(c):
    cl = sys.modules.get("cluster")
    return {"machines": machines(getattr(cl, "CTL", None) if cl else None)}


# ---------------------------------------------------------------- day-0 files (step 7, spec section 11)
# A device's day-0 files, each with its altered mark (day0files): the user's text is never overwritten by a type update,
# a generator run or an upgrade; a file the user did not change follows them. They reach a device at its first boot.
def _day0_node(c):
    import day0files
    lab, user = _lab(c)
    nid = int(c.m.group(2))
    lab.reload_if_changed()
    node = unl.view(lab.tree)["nodes"].get(nid)
    if not node:
        raise Fail(404, f"no node {nid} in that lab")
    return lab, user, nid, node, devtypes.type_of(enginetypes.STORE, node), day0files.store()


def day0_answer(lab, user, nid, node, t, st, lab_id):
    f = facts(lab, user)
    booted = bool((f.get("has_disk") or {}).get(str(nid))) and str(nid) not in (f.get("unbuilt") or ())
    files = st.files(lab_id, nid, t, node.get("name"), unl.startup_config(lab.tree, nid))
    return {"node": nid, "type": t.get("id"), "booted": booted, "config_on": str(node.get("config")) == "1", "files": files,
            "note": ("it booted before with its own disk: a change reaches it at its next first boot (after a wipe)" if booted
                     else "given to the device at its first boot")}


def _lab_config_write(c, lab, nid, text):
    """The lab's own startup config of a node (the lab file keeps it; the builder starts from it)."""
    rel = lab_of(c, c.m.group(1))
    r = core.eve(f"/api/labs{rel}/configs/{nid}", c.cookie, "PUT", {"data": text, "boot": True})
    if (r or {}).get("status") != "success":
        raise Fail(502, "the startup config was not saved in the lab: " + str((r or {}).get("message") or "no answer"))
    lab.reload_if_changed()


def r_day0(c):
    lab, user, nid, node, t, st = _day0_node(c)
    return day0_answer(lab, user, nid, node, t, st, c.m.group(1))


def _can_edit(user):
    """live.can_edit's rule (the role "user" runs labs, never changes them), here without loading the live engine."""
    if user.get("role") == "user":
        raise Fail(403, "your role can run labs but not change them")
    if user.get("lab_level"):                        # rights per lab: the open lab's list lets it only look or run
        raise Fail(403, user["lab_say"])


def r_day0_put(c):
    import day0files
    _can_edit(c.user)                                 # the app greys it; the route refuses it too (review 12-02 item 6)
    lab, user, nid, node, t, st = _day0_node(c)
    name, lab_id = c.m.group(3), c.m.group(1)
    text = (c.body or {}).get("text") if isinstance(c.body, dict) else None
    f = next((x for x in day0files.declared(t) if x["name"] == name), None)
    if f is None:
        raise Fail(404, f"this device's type takes no day-0 file named {name}")
    try:
        if not f["editable"]:
            raise day0files.Refused(f"{name} is made from the device itself and cannot be edited")
        day0files.check(f, text)
        if f["lab_config"]:
            if isinstance(unl.startup_config(lab.tree, nid), bytes):    # bytes that are not text: never rewritten from here
                raise Fail(409, f"{name} holds bytes that are not text: it can be replaced, not edited here")
            _lab_config_write(c, lab, nid, text)          # the lab file keeps it (its only keeper): the builder starts from it
        st.put(lab_id, nid, t, name, text)
    except day0files.Refused as e:
        raise Fail(400, str(e))
    lab.emit({"op": "day0_files", "node": nid, "name": name, "altered": True}, user.get("username") or "engine")
    return day0_answer(lab, user, nid, node, t, st, lab_id)


def r_day0_reset(c):
    """Back to the type's: the user's text goes (kept first in day0/<lab>/deleted/); the file follows the type (and the
    generator) again. For the lab's own startup config only when the type has a text of its own: else nothing to give
    back to, and the saved config is never replaced by nothing (review 1, item 3)."""
    import day0files
    _can_edit(c.user)
    lab, user, nid, node, t, st = _day0_node(c)
    name, lab_id = c.m.group(3), c.m.group(1)
    row = next((x for x in st.files(lab_id, nid, t, node.get("name"), unl.startup_config(lab.tree, nid)) if x["name"] == name), None)
    if row is None:
        raise Fail(404, f"this device has no day-0 file named {name}")
    if not row.get("reset"):
        raise Fail(409, f"{name} has nothing to go back to: its type has no text of its own for it" if row["lab_config"]
                   else f"{name} is already its type's")
    import base64
    kept = st.keep_aside(lab_id, nid, name, base64.b64decode(row["b64"]) if row.get("b64") else row["text"])
    if row["lab_config"]:
        _lab_config_write(c, lab, nid, row["default"])     # the type's text, as the lab's own startup config
        st.generated(lab_id, nid, name, row["default"])
    else:
        st.reset(lab_id, nid, name)
    lab.emit({"op": "day0_files", "node": nid, "name": name, "altered": False}, user.get("username") or "engine")
    return {**day0_answer(lab, user, nid, node, t, st, lab_id), "kept": os.path.relpath(kept, core.DATA)}


# ---------------------------------------------------------------- the palette (step 7, spec section 12)
PALETTE_ORDER = os.path.join(core.DATA, "engine", "palette-order.json")


def palette_entries(listed, info, custom, store, measured, have):
    """Tiles: every installed template and every twinax type that names how its image is
    got (the shipped light types), installed or not. `measured(tid)` -> measure row; `have(t)` -> its image is here."""
    import palette
    out, seen = [], set()
    for key, label in listed.items():
        if str(label).endswith(".missing"):
            continue
        t = store.get(key) or {"id": key, "kind": "host"}
        i = info.get(key.lower(), {})
        if not t.get("kind") or t.get("kind") not in palette.KINDS:
            t = {**t, "kind": {"Routers": "router", "Switches": "switch", "Firewalls": "firewall"}.get(i.get("category"), "host")}
        out.append(palette.entry(key, t, True, label=str(label), icon=i.get("icon") or None, custom=key in custom, measured=measured(key),
                                 note=palette.note_of(key, info)))
        seen.add(key)
    for tid in store.ids():
        if tid in seen:
            continue
        t = store.get(tid) or {}
        if not t.get("get"):
            continue
        out.append(palette.entry(tid, t, have(t), measured=measured(tid), note=palette.note_of(tid, info)))
    return out


def r_palette(c):
    """The device types grouped by kind, each group ordered by measured time to ready on this cluster (palette.build)."""
    import getimage, measure, palette, store as imgstore
    r = core.eve("/api/list/templates/", c.cookie) or {}
    if r.get("status") != "success" or not isinstance(r.get("data"), dict):   # never a palette of the shipped types alone in
        raise Fail(502, "the list of device types could not be read: " + str(r.get("message") or "no answer"))   # place of all
    listed = r["data"]                                                        # (review 12-02 item 9; the app keeps what it shows)
    m = measure.store(os.path.join(core.DATA, "engine", "measure.json"))
    custom = {x["name"] for x in imgstore.custom_list()}
    entries = palette_entries(listed, imgstore.templates(), custom, enginetypes.STORE, lambda tid: m.get(tid), getimage.installed_fresh)
    old = palette.load_order(PALETTE_ORDER)
    out, order = palette.build(entries, old)
    palette.save_order(PALETTE_ORDER, order, old)
    return out


def _shipped(tid):
    t = enginetypes.STORE.get(tid) if devtypes.ID_OK.match(tid) else None
    if not t or not t.get("get"):
        raise Fail(404, f"twinax lab ships no type named {tid}")
    return t


def r_image_get(c):
    import getimage
    core.need_admin(c.user)
    tid = c.m.group(1)
    try:
        return {"type": tid, **getimage.start(tid, _shipped(tid))}
    except getimage.Already as e:                     # never got again: disks may already sit on it
        raise Fail(409, str(e))
    except ValueError as e:
        raise Fail(400, str(e))


def r_image_state(c):
    import getimage
    tid = c.m.group(1)
    t = _shipped(tid)
    g = t.get("get") or {}
    guide = {"guide": {"url": g.get("url"), "text": g.get("text")}} if g.get("how") == "guide" else {}   # the tile only reads
    return {"type": tid, "installed": getimage.installed(t), **getimage.state(tid), **guide}           # this GET (review 12-02)


# ---------------------------------------------------------------- the link object's verbs (step 6, spec section 10)
# A verb stores what the link is wanted to be (links.Store, on the master's disk) and refreshes the desired state of the
# agent that holds each end: the port's `link` changes, the agent's held request wakes it and it applies the values
# (agent/net.py, launcher._pull). A device that is not running gets them at its start. Answer: the link object;
# the lab's event `link_state` carries the values before (`prev`), so the app and scripts never poll.
def _placement(lab_id):
    cl = sys.modules.get("cluster")
    ctl = getattr(cl, "CTL", None) if cl else None
    return {str(k): v for k, v in ctl.placement.lab(lab_id).items()} if ctl else {}


def _refresh(lab, tenant):
    import live
    live.refresh_cluster(lab, tenant)


def _link(c):
    lab, user = _lab(c)
    view = unl.view(lab.tree)
    table = engineobj.link_table(view)
    lid = c.m.group(2)
    if lid not in table:
        raise Fail(404, "no such link in that lab")
    return lab, user, view, table, lid, table[lid]


def _ends(link):
    return [(side, link[side]) for side in ("a", "b") if "node" in link[side]]


def push_link(lab, user, view, link):
    """Make the link's stored values true where its ends run. -> [what happened per end] (for the event)."""
    lab_id, tenant = view.get("id"), user["tenant"]
    place, done = _placement(lab_id), []
    for side, end in _ends(link):
        member = place.get(str(int(end["node"])), placement.MASTER)
        if member != placement.MASTER:
            done.append({"end": side, "member": member})
    if done:
        _refresh(lab, tenant)              # the member's ports carry the values: its agent applies them at once
    return done


def _forget_stale(lab, user, view):
    gone = links.store().prune(view.get("id"), engineobj.link_table(view)) if links.store().has(view.get("id")) else {}
    if not gone:
        return
    if any(n for rec in gone.values() for _, n, _ in links.old_ends(rec) if _placement(view.get("id")).get(str(n), placement.MASTER) != placement.MASTER):
        _refresh(lab, user["tenant"])


def _summary(rec):
    rec = rec or links.DEFAULT
    return {"state": links.state(rec), "stopped": bool(rec.get("stopped")), "disconnected": dict(rec.get("disconnected") or links.DEFAULT["disconnected"]),
            "conditioning": {s: links.cond_of(rec, s) for s in ("a", "b")}}


def change_link(lab, user, view, lid, link, change):
    """Store, apply, emit. -> (new record, previous record or None). A record of an earlier cable on these ports is
    forgotten first and its values taken off the wire (review 1 of part 6, item 3)."""
    _forget_stale(lab, user, view)
    new, prev = links.store().set(view.get("id"), lid, link, change)
    applied = push_link(lab, user, view, link)
    try:
        lab.emit({"op": "link_state", "link": lid, "now": _summary(new), "ends": applied}, user.get("username"), _summary(prev))
    except Exception:
        log.exception("link event")
    return new, prev


def _link_answer(lab, user, lid, f=None):
    for l in engineobj.link_objects(f or facts(lab, user)):
        if l["id"] == lid:
            return l
    raise Fail(404, "no such link in that lab")


def r_link_run(c):
    """stop | start: traffic dropped in the cable, the devices still see their ports up (or back)."""
    lab, user, view, table, lid, link = _link(c)
    stop = c.m.group(3) == "stop"

    def ch(r):
        r["stopped"] = stop
        return r
    change_link(lab, user, view, lid, link, ch)
    return _link_answer(lab, user, lid)


def pull_problem(view, node, member):
    """One sentence when this end cannot show a pulled cable, else None: from its type (link.sees_pulled_cable) and how
    the builder that runs it can tell the device (linkend.pull_how)."""
    n = view["nodes"].get(int(node)) or {}
    t = devtypes.type_of(enginetypes.STORE, n)
    kind = n.get("type") or t.get("node_type") or ""
    if (t.get("link") or {}).get("sees_pulled_cable") is False:
        return linkend_mod().why_not_pulled(kind, "any")
    builder = devtypes.builder_for(t, member or placement.MASTER)
    if linkend_mod().pull_how(kind, builder) is None:
        return linkend_mod().why_not_pulled(kind, builder)
    return None


def linkend_mod():
    return links.linkend


def r_link_pull(c):
    """disconnect | connect (body end?: "a" | "b"; absent = every end that can): the device sees its cable pulled or
    back. An end that cannot show it is told in one sentence and nothing else happens to it."""
    lab, user, view, table, lid, link = _link(c)
    down = c.m.group(3) == "disconnect"
    end = _body(c).get("end")
    sides = [s for s, _ in _ends(link)]
    if end is not None:
        if end not in sides:
            raise Fail(400, f"end is {' or '.join(repr(s) for s in sides)} for this link")
        sides = [end]
    place = _placement(view.get("id"))
    why = {}
    for side in sides:
        e = link[side]
        member = place.get(str(int(e["node"])), placement.MASTER)
        p = pull_problem(view, e["node"], member) if down else None
        if p:
            why[side] = p
    can = [s for s in sides if s not in why]
    if not can:
        raise Fail(409, next(iter(why.values())))

    def ch(r):
        r["disconnected"] = {**(r.get("disconnected") or {}), **{s: down for s in can}}
        return r
    change_link(lab, user, view, lid, link, ch)
    out = _link_answer(lab, user, lid)
    if why:
        out = {**out, "message": "; ".join(f"end {s}: {w}" for s, w in why.items())}
    return out


def r_link_condition(c):
    """PUT conditioning (body: values, on?, end?): values per direction, each frame toward a device is delayed, lost or
    limited once. No `end` = both directions get the same values; `end` "a" or "b" = only the direction toward that end.
    Fields not sent keep theirs; `on` false keeps every value and takes the conditioning off the wire."""
    lab, user, view, table, lid, link = _link(c)
    body = dict(_body(c))
    end = body.pop("end", None)
    sides = [s for s, _ in _ends(link)]
    if end is not None and end not in sides:
        raise Fail(400, f"end is {' or '.join(repr(s) for s in sides)} for this link")
    def ch(r):                                     # inside the store's lock: two PUTs at once never lose one (review 1, item 13)
        return _set_cond(r, {side: links.linkend.check(body, links.cond_of(r, side)) for side in ([end] if end else sides)})
    try:
        change_link(lab, user, view, lid, link, ch)
    except links.linkend.Invalid as e:
        raise Fail(400, str(e))
    return _link_answer(lab, user, lid)


def _set_cond(r, want):
    cur = {s: links.cond_of(r, s) for s in ("a", "b")}
    r["conditioning"] = {**cur, **want}
    return r


def _port(lab, node, iface):
    """(the lab's view, link id, link, side) of one port; the last three None when it has no cable."""
    view = unl.view(lab.tree)
    table = engineobj.link_table(view)
    lid = engineobj.link_of(table).get((int(node), int(iface)))
    if not lid:
        return view, None, None, None
    l = table[lid]
    return view, lid, l, "a" if (l["a"]["node"], l["a"]["iface"]) == (int(node), int(iface)) else "b"


APPLY_S, APPLY_EVERY_S = 30.0, 0.5


def port_state(lab, user, node, iface):
    """{"stopped", "conditioning"} of the cable on this port, the conditioning toward the port (an experiment's "before")."""
    _, lid, _, side = _port(lab, node, iface)
    if not lid:
        raise Fail(409, core.NO_CABLE)
    o = _link_answer(lab, user, lid)
    return {"stopped": o["stopped"], "conditioning": o["conditioning"][side]}


def set_port(lab, user, node, iface, stopped=None, conditioning=None):
    """The cable on this port stopped or let go, or its conditioning toward the port replaced whole, on whichever machine
    holds its ends; back only once every agent that runs an end says it is done (an experiment measures right after)."""
    view, lid, l, side = _port(lab, node, iface)
    if not lid:
        raise Fail(409, core.NO_CABLE)

    def ch(r):
        if stopped is not None:
            r["stopped"] = bool(stopped)
        return r if conditioning is None else _set_cond(r, {side: dict(conditioning)})
    change_link(lab, user, view, lid, l, ch)
    # a machine that stopped answering says nothing of its ports: "nothing pending" there is not "done"
    ends = [str(int(node))] if stopped is None else [str(e["node"]) for e in (l["a"], l["b"]) if "node" in e]
    end = time.monotonic() + APPLY_S
    while True:
        f = facts(lab, user)
        away = next((why for n, why in (f.get("unavailable") or {}).items() if n in ends), None)
        if away:
            raise Fail(504, f"the change of cable {lid} is not confirmed: {away}; it is applied when that machine is back")
        if not _link_answer(lab, user, lid, f)["pending"]:
            return
        if time.monotonic() >= end:
            raise Fail(504, f"the change of cable {lid} was not confirmed in {APPLY_S:.0f} s by the machine that runs its device")
        time.sleep(APPLY_EVERY_S)


def port_stopped(lab, node, iface):
    view, lid, l, _ = _port(lab, node, iface)
    return bool(lid) and bool((links.store().get(view["id"], lid, l) or {}).get("stopped"))


def condition_port(lab, user, node, iface, quality, seen=None):
    """The old /link/quality and the impairment profiles: the full set of values a caller sends, on one port, through the
    verb. Before step 6 these calls put netem on that one port's interface: here they set the direction toward that port
    only, so the same netem lands on the same interface and an old profile keeps its round trip (a "whole network" call
    names every port, so a cable gets both directions, as before). -> the link id, or None when that port has no link."""
    view, lid, l, side = _port(lab, node, iface)
    if not lid:
        return None
    if seen is not None:
        if (lid, side) in seen:
            return lid
        seen.add((lid, side))
    vals = {k: quality.get(k) or 0 for k in links.linkend.FIELDS}          # the old routes send the whole set: absent = 0
    try:
        want = links.linkend.check({**vals, "on": any(vals.values())}, None)
    except links.linkend.Invalid as e:
        raise Fail(400, str(e))
    change_link(lab, user, view, lid, l, lambda r: _set_cond(r, {side: want}))
    return lid


def r_link_counters(c):
    """Bytes, packets and drops per end and direction (an end's tx = what its device sent), the kernel's own counters of
    each end's host interface since the device started, read by the agent that holds it."""
    lab, user, view, table, lid, link = _link(c)
    obj = _link_answer(lab, user, lid)
    out = {"id": lid, "a": (obj.get("counters") or {}).get("a"), "b": (obj.get("counters") or {}).get("b")}
    place = _placement(view.get("id"))
    ctl = getattr(sys.modules.get("cluster"), "CTL", None)
    for side, e in _ends(link):                       # an end on a member: its counters read there now, not its last report
        member = place.get(str(int(e["node"])), placement.MASTER)  # (up to STATS_EVERY_S old: p6 proofs 2026-11-29)
        if member != placement.MASTER and ctl is not None:
            fresh = (ctl.counters(member, view.get("id"), e["node"]) or {}).get(str(int(e["iface"])))
            if fresh:
                out[side] = {**fresh, "since": (out.get(side) or {}).get("since")}
    return out


def _capture_of(lid, lab_id, user=None):
    """The newest capture of this lab's link: a link id alone is the same in every lab (review 1 of part 6, item 5). With
    `user`: the newest one that user may take (their own, any for an admin): another's newer capture never hides it
    (review 6 r3, item 4)."""
    caps = [x for x in core.capture_list(user) if x.get("link") == lid and x.get("lab") == lab_id]
    return caps[0] if caps else None


def r_capture_start(c):
    """A capture on one end of the link (body end?, seconds?, packets?, filter?), on the machine that holds that end."""
    lab, user, view, table, lid, link = _link(c)
    b = _body(c)
    sides = [s for s, _ in _ends(link)]
    side = b.get("end") or sides[0]
    if side not in sides:
        raise Fail(400, f"end is {' or '.join(repr(s) for s in sides)} for this link")
    e = link[side]
    body = {**b, "label": b.get("label") or f"{lid} end {side}"}
    member = _placement(view.get("id")).get(str(int(e["node"])), placement.MASTER)
    if member == placement.MASTER:                  # held by no agent: it does not run
        raise Fail(409, core.NOT_RUNNING)
    got = core.capture_remote(member, view.get("id"), e["node"], e["iface"], user, body, link=lid)   # its agent captures there
    cap = _capture_of(lid, view.get("id"), user) or {}
    return {"link": lid, "end": side, **got, **{k: cap.get(k) for k in ("running", "seconds", "packets", "filter", "started") if k in cap}}


def r_capture_state(c):
    lab, user, view, table, lid, link = _link(c)
    cap = _capture_of(lid, view.get("id"), user)
    if not cap:
        return {"link": lid}
    return {"link": lid, **{k: cap.get(k) for k in ("id", "running", "packets", "seconds", "filter", "started", "bytes")}}


def r_capture_file(c):
    lab, user, view, table, lid, link = _link(c)
    cap = _capture_of(lid, view.get("id"), user)
    if cap:
        core._cap_mine(user, cap["id"])                 # its file: its owner's and the admins' only (CB-28), as /capture/download
    path = (core.captures.get(cap["id"]) or {}).get("file") if cap else None
    if not path or not os.path.exists(path):
        raise Fail(404, "this link has no capture")
    with open(path, "rb") as fh:
        c.handler.reply(200, raw=fh.read(), ctype="application/vnd.tcpdump.pcap",
                        extra={"Content-Disposition": f'attachment; filename="{cap["id"]}.pcap"'})
    return core.SENT


def r_capture_stop(c):
    lab, user, view, table, lid, link = _link(c)
    cap = _capture_of(lid, view.get("id"), user)
    if not cap:
        raise Fail(404, "this link has no capture")
    core._cap_mine(user, cap["id"])                     # stopped or deleted by its owner or an admin only (CB-28)
    core.capture_stop(cap["id"], delete=bool(c.q.get("delete")))
    return {"link": lid, "id": cap["id"]}


# (method, path pattern, handler, one line for the API description, name of the response shape)
ROUTES = [
    ("GET", rf"/v1/labs/{LAB}", r_lab, "The whole lab: nodes, interfaces, links, networks, machines, each with its runtime facts and state", "lab"),
    ("GET", rf"/v1/labs/{LAB}/nodes/(\d+)", r_node, "One node", "node"),
    ("GET", rf"/v1/labs/{LAB}/links", r_links, "The lab's links", "links"),
    ("GET", rf"/v1/labs/{LAB}/links/(l\d+-\d+)", r_link, "One link", "link"),
    ("GET", rf"/v1/labs/{LAB}/nodes/(\d+)/console", r_console, "One boot of a device's console record", "console"),
    ("GET", r"/v1/machines", r_machines, "Every machine that can run devices, one entry per computer", "machines"),
    ("POST", rf"/v1/labs/{LAB}/nodes/(\d+)/(start|stop|reload|wipe)", r_node_verb, "A verb on one device: recorded and answered at once (202)", "accepted"),
    ("POST", rf"/v1/labs/{LAB}/(start|stop)", r_lab_verb, "A verb on the lab's devices, or on those listed in `nodes` (202)", "accepted"),
    ("GET", rf"/v1/labs/{LAB}/settled", r_settled, "Whether everything asked has been done, and what is still pending", "settled"),
    ("GET", rf"/v1/labs/{LAB}/wait", r_wait, "Held until the lab is ready (?until=ready, the default) or settled (?until=settled), or ?timeout= seconds (55 at most)", "waited"),
    ("POST", rf"/v1/labs/{LAB}/nodes/(\d+)/(freeze|unfreeze)", r_freeze, "Freeze a running device where it is (RAM kept), or let it run on (202)", "taken"),
    ("POST", rf"/v1/labs/{LAB}/nodes/(\d+)/move", r_move, "Move a running device to a machine (body machine, kind?); the runtime there is the engine's choice (202)", "taken"),
    ("PUT", rf"/v1/labs/{LAB}/nodes/(\d+)/machine", r_machine, 'Pin a device to a machine, or "auto" (body machine); used at its next start (202)', "taken"),
    ("GET", rf"/v1/labs/{LAB}/nodes/(\d+)/snapshots", r_snapshots, "A device's snapshots", "snapshots"),
    ("POST", rf"/v1/labs/{LAB}/nodes/(\d+)/snapshots", r_snapshot_take, "Take a snapshot of a device (body name) (202)", "taken"),
    ("POST", rf"/v1/labs/{LAB}/nodes/(\d+)/snapshots/({SNAP})/restore", r_snapshot_restore, "Put a device back to one of its snapshots (202)", "taken"),
    ("DELETE", rf"/v1/labs/{LAB}/nodes/(\d+)/snapshots/({SNAP})", r_snapshot_delete, "Delete one of a device's snapshots", "deleted"),
    ("GET", rf"/v1/labs/{LAB}/savepoints", r_savepoints, "The lab's save points", "savepoints"),
    ("POST", rf"/v1/labs/{LAB}/savepoints", r_savepoint_take, "Take a save point of the whole lab (body label?) (202)", "taken"),
    ("POST", rf"/v1/labs/{LAB}/savepoints/({POINT})/restore", r_savepoint_restore, "Put the whole lab back to a save point (202)", "taken"),
    ("DELETE", rf"/v1/labs/{LAB}/savepoints/({POINT})", r_savepoint_delete, "Delete a save point", "deleted"),
    ("GET", rf"/v1/labs/{LAB}/nodes/(\d+)/day0", r_day0, "A device's day-0 files: each one's text, the way it reaches the device, and whether you changed it", "day0"),
    ("PUT", rf"/v1/labs/{LAB}/nodes/(\d+)/day0/({DAY0})", r_day0_put, "Your own text for one day-0 file (body text): marked as changed, never overwritten by a type update", "day0"),
    ("DELETE", rf"/v1/labs/{LAB}/nodes/(\d+)/day0/({DAY0})", r_day0_reset, "One day-0 file back to its type's (and the generator's) text", "day0"),
    ("GET", r"/v1/palette", r_palette, "The device types by kind, fastest to ready on this cluster first, with their time and RAM", "palette"),
    ("POST", rf"/v1/types/({TYPE})/image", r_image_get, "Get the image of a shipped type: a pull, a build of its recipe, or a download, on this server", "image"),
    ("GET", rf"/v1/types/({TYPE})/image", r_image_state, "Whether a shipped type's image is here, and how getting it goes", "image"),
    ("GET", r"/v1/measurements", r_measurements, "Measured time to ready and RAM per device type, image, machine and builder", "measurements"),
    ("POST", rf"/v1/labs/{LAB}/links/(l\d+-\d+)/(stop|start)", r_link_run, "Stop a link (its traffic is dropped, the ports stay up) or start it again", "link"),
    ("POST", rf"/v1/labs/{LAB}/links/(l\d+-\d+)/(disconnect|connect)", r_link_pull, "The device sees its cable pulled, or back (body end?: a or b)", "link"),
    ("PUT", rf"/v1/labs/{LAB}/links/(l\d+-\d+)/conditioning", r_link_condition, "Delay, jitter, loss, rate, duplicate, reorder, corrupt per direction; on keeps or takes them off the wire", "link"),
    ("GET", rf"/v1/labs/{LAB}/links/(l\d+-\d+)/counters", r_link_counters, "Bytes, packets and drops per end and direction", "counters"),
    ("POST", rf"/v1/labs/{LAB}/links/(l\d+-\d+)/capture", r_capture_start, "Capture one end of the link (body end?, seconds?, packets?, filter?)", "capture"),
    ("GET", rf"/v1/labs/{LAB}/links/(l\d+-\d+)/capture", r_capture_state, "The link's capture", "capture"),
    ("GET", rf"/v1/labs/{LAB}/links/(l\d+-\d+)/capture/file", r_capture_file, "The link's capture as a pcap file", "capture"),
    ("DELETE", rf"/v1/labs/{LAB}/links/(l\d+-\d+)/capture", r_capture_stop, "End the link's capture (?delete=1 also deletes its file)", "capture"),
]


def openapi():
    """The API's description, generated from the route table (so a route cannot exist without appearing here)."""
    return engineobj.describe([(method, pattern.replace(LAB, "{lab}").replace("(\\d+)", "{id}").replace("(l\\d+-\\d+)", "{link}")
                               .replace("(start|stop|reload|wipe)", "{verb}").replace("(start|stop)", "{verb}").replace("(stop|start)", "{stop_or_start}").replace("(disconnect|connect)", "{disconnect_or_connect}").replace("(freeze|unfreeze)", "{freeze_or_unfreeze}")
                               .replace(f"({SNAP})", "{name}").replace(f"({POINT})", "{point}").replace(f"({DAY0})", "{file}")
                               .replace(f"({TYPE})", "{type}"), summary, shape)
                               for method, pattern, fn, summary, shape in ROUTES])


def r_openapi(c):
    """The document itself, not in the usual envelope: a client generator reads it from here (final audit, Duet A-308)."""
    c.handler.reply(200, openapi())
    return core.SENT


ROUTES.append(("GET", r"/v1/openapi.json", r_openapi, "This description", "openapi"))
for _m, _p, _fn, _s, _shape in ROUTES:
    PATTERN_ROUTES.append((_m, re.compile(_p), _fn))

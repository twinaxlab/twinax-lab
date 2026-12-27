"""Measured experiments: named probes run before and after a fault, with the numbers side by side.

    GET  /experiments                 the lab's experiments and the state of the run job
    POST /experiments/save {experiments}   replace the list (editor/admin)
    POST /experiments/run {id}        background job: baseline, fault, run again, restore (always)
    POST /experiments/cancel          stop after the current probe; the fault is still restored
    GET  /experiments/results?id=     stored results (newest last) and the job state
    GET  /experiments/export?id=&format=csv|json

Probes: `ping` (A to an IP: latency min/avg/max, jitter, loss), `iperf` (throughput A to B, skipped with a reason when
either side is not a Linux device with iperf3), `checks` (the lab's validation checks, counted pass/fail).
Faults, all through the existing code paths and never a device config: `impairment` (a link profile on chosen links),
`stop_device`, `suspend_link`. The fault is undone in a `finally`, so a failing probe cannot leave it behind.
Storage: DATA/experiments/<lab-uuid>.json. Every run, fault and restore writes an `experiment.*` event.
"""
import csv, io, json, logging, os, re, threading, time, uuid

import core
import checks
from jobs import Jobs, Busy

JOBS = Jobs()
_lock = threading.Lock()
MAX_EXPERIMENTS, MAX_PROBES, KEEP_RESULTS = 50, 30, 10
MAX_PACKETS = 200               # of one ping: enough to see a routing protocol move at its default timers
PROBE_KINDS = ("ping", "iperf", "checks")
FAULT_KINDS = ("impairment", "stop_device", "suspend_link")
IPERF_HAS = 'command -v iperf3 >/dev/null && echo TWINAX_HAS""IPERF3 || echo TWINAX_NO""IPERF3'   # split so the typed line never matches
IPERF_MARK = re.compile(r"(?m)^TWINAX_(HAS|NO)IPERF3\s*$")
IPERF_RATE = re.compile(r"([\d.]+)\s+([KMG])bits/sec.*?\b(sender|receiver)\b")


# ------------------------------------------------------------------ ping statistics
def ping_stats(family, output, count):
    """Numbers from a finished ping: sent, received, loss_pct, min/avg/max/jitter in ms (None when the device does not say)."""
    replies, complete = checks.parse_ping(family, output)
    if not complete:
        raise core.Fail(409, "ping did not finish: no numbers")
    m = (re.search(r"(\d+)\s+packets transmitted", output) or re.search(r"Success rate is \d+ percent \(\d+/(\d+)\)", output))
    if m:
        sent = int(m.group(1))
    elif family == "vpcs":
        sent = len(set(re.findall(r"icmp_seq=(\d+)", output))) or count
    else:
        sent = 5 if family == "fortigate" else count
    sent = max(sent, replies, 1)
    samples = [float(x) for x in re.findall(r"time[=<]\s*([\d.]+)\s*ms", output)]
    s = re.search(r"min/avg/max(?:/\w+)?\s*=\s*([\d.]+)/([\d.]+)/([\d.]+)(?:/([\d.]+))?", output)
    lo = avg = hi = jit = None
    if samples:
        lo, avg, hi = min(samples), sum(samples) / len(samples), max(samples)
    if s:
        lo, avg, hi = float(s.group(1)), float(s.group(2)), float(s.group(3))
    if len(samples) >= 2:
        jit = sum(abs(b - a) for a, b in zip(samples, samples[1:])) / (len(samples) - 1)
    elif s and s.group(4):
        jit = float(s.group(4))
    r = lambda v: None if v is None else round(v, 3)
    return {"sent": sent, "received": replies, "loss_pct": round(max(0.0, 100.0 * (sent - replies) / sent), 1),
            "min_ms": r(lo), "avg_ms": r(avg), "max_ms": r(hi), "jitter_ms": r(jit)}


def iperf_rate(output):
    """Mbit/s from the end of an iperf3 client run (the receiver line when there is one)."""
    rows = {who: float(v) * {"K": 0.001, "M": 1, "G": 1000}[u] for v, u, who in IPERF_RATE.findall(output)}
    rate = rows.get("receiver", rows.get("sender"))
    if rate is None:
        raise core.Fail(409, "iperf3 printed no result: " + output.strip()[-160:])
    return round(rate, 2)


# ------------------------------------------------------------------ one probe
def run_probe(p, be):
    """{ts, ok, metrics | skipped+reason | error}. be is the backend (console, node info); it never raises through here."""
    res = {"ts": int(time.time())}
    try:
        if p["kind"] == "ping":
            res.update(ok=True, metrics=_ping(p, be))
        elif p["kind"] == "iperf":
            reason = _iperf_skip(p, be)
            if reason:
                res.update(ok=True, skipped=True, reason=reason)
            else:
                res.update(ok=True, metrics={"mbps": _iperf(p, be)})
        else:
            res.update(ok=True, metrics=_checks(be))
    except core.Fail as e:
        res.update(ok=False, error=e.msg)
    except Exception as e:
        res.update(ok=False, error=f"{type(e).__name__}: {e}")
    return res


def _ping(p, be):
    fam = checks.family_of(be.attrs(p["node"]))
    if not fam:
        raise core.Fail(400, "unknown device type: cannot choose command syntax")
    if not be.running(p["node"]):
        raise core.Fail(409, f"{be.name(p['node'])} is not running")
    cmd = checks.ping_command(fam, p["target"], p["count"])
    out = checks.strip_echo(be.exec(p["node"], cmd, p["count"] * 2 + 4), cmd)       # 2 s for each one lost
    return ping_stats(fam, out, p["count"])


def _iperf_skip(p, be):
    for key, who in (("node", "from"), ("to_node", "to")):
        n = p[key]
        if checks.family_of(be.attrs(n)) != "linux":
            return f"{be.name(n)} is not a Linux device"
        if not be.running(n):
            return f"{be.name(n)} is not running"
    for key in ("node", "to_node"):
        m = IPERF_MARK.search(be.exec(p[key], IPERF_HAS, 6))
        if not m or m.group(1) != "HAS":
            return f"iperf3 is not installed on {be.name(p[key])}"
    return None


def _iperf(p, be):
    secs = p["seconds"]
    be.exec(p["to_node"], "iperf3 -s -1 -D", 3)               # one test, then the server exits by itself
    try:
        out = be.exec(p["node"], f"iperf3 -c {checks.clean_ip(p['target'])} -t {secs} -f m", secs + 12)
        return iperf_rate(out)
    except Exception:
        try:
            be.exec(p["to_node"], "pkill iperf3", 3)
        except Exception:
            pass
        raise


def _checks(be):
    todo, fails = be.checks(), []
    for c in todo:
        r = checks.run_check(c, be.tenant, be.attrs(c["node"]), be.lab_id, lambda t, n, cmd, w: be.exec(n, cmd, w))
        if not r["pass"]:
            fails.append(c.get("name") or c["kind"])
    return {"total": len(todo), "passed": len(todo) - len(fails), "failed": len(fails), "failed_names": fails[:20]}


# ------------------------------------------------------------------ before / after
NUMERIC = {"ping": ("avg_ms", "min_ms", "max_ms", "jitter_ms", "loss_pct"), "iperf": ("mbps",), "checks": ("failed", "passed")}


def deltas(kind, before, after):
    """{metric: after - before} for the numbers both runs have, plus a short sentence."""
    out = {}
    if before.get("ok") and after.get("ok") and before.get("metrics") and after.get("metrics"):
        for k in NUMERIC[kind]:
            a, b = before["metrics"].get(k), after["metrics"].get(k)
            if isinstance(a, (int, float)) and isinstance(b, (int, float)):
                out[k] = round(b - a, 3)
    return {"values": out, "text": _sentence(kind, out, before, after)}


def _sentence(kind, d, before, after):
    sgn = lambda v, unit: f"{v:+g} {unit}"
    bits = []
    if kind == "ping":
        for k, word, unit in (("avg_ms", "latency", "ms"), ("jitter_ms", "jitter", "ms"), ("loss_pct", "loss", "%")):
            if d.get(k):
                bits.append(f"{word} {sgn(d[k], unit)}")
    elif kind == "iperf" and d.get("mbps"):
        bits.append(f"throughput {sgn(d['mbps'], 'Mbit/s')}")
    elif kind == "checks" and d.get("failed"):
        n = int(d["failed"])
        bits.append(f"{abs(n)} check{'' if abs(n) == 1 else 's'} {'failed' if n > 0 else 'fixed'}")
    if not bits and not d:
        for who, r in (("before", before), ("after", after)):
            if r.get("skipped"):
                return f"skipped {who}: {r.get('reason')}"
            if not r.get("ok"):
                return f"error {who}: {r.get('error')}"
        return ""
    return ", ".join(bits) or "no change"


def compare(probes, base, fault):
    per = {p["id"]: deltas(p["kind"], base.get(p["id"], {}), fault.get(p["id"], {})) for p in probes}
    text = "; ".join(t for t in (v["text"] for v in per.values()) if t and t != "no change")
    return {"probes": per, "summary": text or "no change"}


# ------------------------------------------------------------------ the experiment
def run_experiment(exp, be, job, save, event):
    """baseline -> fault -> run again -> restore (always). save(result) persists; event(kind, detail) logs."""
    probes, fault = exp["probes"], exp.get("fault")
    res = {"id": "r" + uuid.uuid4().hex[:8], "exp": exp["id"], "name": exp["name"], "ts": int(time.time()), "status": "running",
           "labels": {p["id"]: be.label(p) for p in probes}, "fault": fault, "baseline": None, "after": None,
           "restored": None, "restore_errors": [], "compare": None}
    job.update(done=0, total=len(probes) * (2 if fault else 1) + (2 if fault else 0), cancel=False)
    undo, res["undo"], res["by"] = [], [], {k: getattr(be, "user", {}).get(k) for k in ("username", "tenant")}

    def keep(step):                                        # on the disk before the change itself: a restart puts it back (B-30)
        res["undo"].append(step)
        save(res)

    def phase(name):
        out = {}
        for p in probes:
            if job.get("cancel"):
                raise _Cancelled()
            job["step"] = f"{name}: {res['labels'][p['id']]}"
            out[p["id"]] = run_probe(p, be)
            job["done"] += 1
        return {"ts": int(time.time()), "probes": out}

    event("experiment.run", {"experiment": exp["name"], "id": exp["id"], "run": res["id"], "probes": len(probes), "fault": (fault or {}).get("kind")})
    save(res)
    try:
        res["baseline"] = phase("Baseline")
        save(res)
        if fault:
            job["step"] = "Applying the fault"
            apply_fault(fault, be, undo, lambda d: event("experiment.fault", {"experiment": exp["name"], "run": res["id"], **d}), keep)
            job["done"] += 1
            res["after"] = phase("With the fault")
            res["compare"] = compare(probes, res["baseline"]["probes"], res["after"]["probes"])
        res["status"] = "done"
    except _Cancelled:
        res["status"] = "cancelled"
    except Exception as e:
        res["status"] = "failed"
        res["error"] = getattr(e, "msg", None) or f"{type(e).__name__}: {e}"
    finally:
        if undo:
            job["step"] = "Restoring"
            for fn in reversed(undo):
                try:
                    fn()
                except Exception as e:
                    res["restore_errors"].append(getattr(e, "msg", None) or f"{type(e).__name__}: {e}")
            res["restored"] = not res["restore_errors"]
            event("experiment.restore", {"experiment": exp["name"], "run": res["id"], "ok": res["restored"], "errors": res["restore_errors"]})
            job["done"] += 1
        res["finished"] = int(time.time())
        res.pop("undo"), res.pop("by")
        save(res)
        event("experiment.done", {"experiment": exp["name"], "run": res["id"], "status": res["status"]})
    if res["status"] == "failed":
        raise core.Fail(500, res["error"])
    return res


class _Cancelled(Exception):
    pass


def apply_fault(fault, be, undo, note, keep=lambda step: None):
    """Apply one fault through the existing routes' code. The undo step is registered BEFORE each change."""
    kind = fault["kind"]
    if kind == "impairment":
        q = be.profile(fault["profile"])
        for link in fault["links"]:
            prior = be.get_quality(link)
            undo.append(lambda link=link, prior=prior: be.set_quality(link, prior))
            keep({"do": "quality", "link": link, "to": prior})
            be.set_quality(link, q)
        note({"kind": kind, "profile": fault["profile"], "links": [f"{x['node']}:{x['iface']}" for x in fault["links"]], **q})
    elif kind == "suspend_link":
        for link in fault["links"]:
            prior = be.get_up(link)
            undo.append(lambda link=link, prior=prior: be.set_up(link, prior))
            keep({"do": "up", "link": link, "to": prior})
            be.set_up(link, False)
        note({"kind": kind, "links": [f"{x['node']}:{x['iface']}" for x in fault["links"]]})
    else:
        n = fault["node"]
        if not be.running(n):
            raise core.Fail(409, f"{be.name(n)} is already stopped")
        undo.append(lambda: None if be.running(n) else be.start_and_wait(n))
        keep({"do": "start", "node": n})
        be.stop_and_wait(n)
        note({"kind": kind, "node": n, "name": be.name(n)})


# ------------------------------------------------------------------ validation
def _int(v, lo, hi, default, what):
    try:
        n = int(v if v not in (None, "") else default)
    except (TypeError, ValueError):
        raise core.Fail(400, f"{what} must be a whole number")
    if not lo <= n <= hi:
        raise core.Fail(400, f"{what} must be between {lo} and {hi}")
    return n


def _node(v, nodes, what="device"):
    n = _int(v, 1, 10**6, None, what)
    if str(n) not in nodes:
        raise core.Fail(400, f"unknown {what}: {n}")
    return n


def _links(v, nodes):
    if not isinstance(v, list) or not 1 <= len(v) <= 50:
        raise core.Fail(400, "pick 1 to 50 links")
    out = []
    for x in v:
        if not isinstance(x, dict):
            raise core.Fail(400, "each link is {node, iface}")
        link = {"node": _node(x.get("node"), nodes), "iface": _int(x.get("iface"), 0, 1000, None, "interface")}
        if link not in out:
            out.append(link)
    return out


def clean_probe(p, nodes):
    if not isinstance(p, dict) or p.get("kind") not in PROBE_KINDS:
        raise core.Fail(400, f"probe kind must be one of {', '.join(PROBE_KINDS)}")
    out = {"id": str(p.get("id") or "p" + uuid.uuid4().hex[:6])[:40], "kind": p["kind"]}
    if p["kind"] in ("ping", "iperf"):
        out["node"], out["target"] = _node(p.get("node"), nodes), checks.clean_ip(p.get("target"))
    if p["kind"] == "ping":
        out["count"] = _int(p.get("count"), 1, MAX_PACKETS, 10, "packets")
    if p["kind"] == "iperf":
        out["to_node"], out["seconds"] = _node(p.get("to_node"), nodes, "server device"), _int(p.get("seconds"), 1, 30, 5, "seconds")
    return out


def clean_fault(f, nodes, find_profile):
    if f in (None, "", {}):
        return None
    if not isinstance(f, dict) or f.get("kind") not in FAULT_KINDS:
        raise core.Fail(400, f"fault kind must be one of {', '.join(FAULT_KINDS)}")
    out = {"kind": f["kind"]}
    if f["kind"] == "impairment":
        find_profile(f.get("profile"))
        out.update(profile=str(f["profile"]), links=_links(f.get("links"), nodes))
    elif f["kind"] == "suspend_link":
        out["links"] = _links(f.get("links"), nodes)
    else:
        out["node"] = _node(f.get("node"), nodes)
    return out


def clean_experiment(e, nodes, find_profile=None):
    if find_profile is None:
        import impairments
        find_profile = impairments.find
    if not isinstance(e, dict):
        raise core.Fail(400, "each experiment must be an object")
    name = str(e.get("name") or "").strip()[:100]
    if not name:
        raise core.Fail(400, "each experiment needs a name")
    probes = e.get("probes")
    if not isinstance(probes, list) or not 1 <= len(probes) <= MAX_PROBES:
        raise core.Fail(400, f"an experiment needs 1 to {MAX_PROBES} probes")
    return {"id": str(e.get("id") or "e" + uuid.uuid4().hex[:8])[:40], "name": name,
            "probes": [clean_probe(p, nodes) for p in probes], "fault": clean_fault(e.get("fault"), nodes, find_profile)}


# ------------------------------------------------------------------ storage
def _path(lab_id):
    return os.path.join(core.DATA, "experiments", f"{lab_id}.json")


def load(lab_id):
    try:
        with open(_path(lab_id)) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    return {"experiments": d.get("experiments") or [], "results": d.get("results") or {}}


def store(lab_id, d):
    os.makedirs(os.path.dirname(_path(lab_id)), exist_ok=True)
    checks.keep_damaged(_path(lab_id))
    tmp = _path(lab_id) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    os.replace(tmp, _path(lab_id))


def forget(lab_id):
    """Its lab is deleted. Under the lock, and a run still going then writes nothing more (it would make the file again)."""
    with _lock:
        if os.path.exists(_path(lab_id)):
            os.remove(_path(lab_id))


def save_result(lab_id, res):
    with _lock:
        if not os.path.exists(_path(lab_id)):          # its lab was deleted while it ran
            return
        d = load(lab_id)
        rows = [r for r in d["results"].get(res["exp"], []) if r["id"] != res["id"]] + [json.loads(json.dumps(res))]
        d["results"][res["exp"]] = rows[-KEEP_RESULTS:]
        store(lab_id, d)


# ------------------------------------------------------------------ export
def _safe(v):
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s       # a spreadsheet must not run text as a formula


def export(exp, results, fmt):
    """(content type, bytes) for every stored result of one experiment, oldest first."""
    if fmt == "json":
        return "application/json", json.dumps({"experiment": exp, "results": results}, indent=1, sort_keys=True).encode()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["experiment", "run", "run_started", "phase", "probe", "kind", "metric", "value", "measured_at", "note"])
    for r in results:
        kinds = {p["id"]: p["kind"] for p in exp["probes"]}
        for phase, label in (("baseline", "baseline"), ("after", "fault")):
            block = r.get(phase)
            for pid, pr in ((block or {}).get("probes") or {}).items():
                head = [_safe(exp["name"]), r["id"], r["ts"], label, _safe(r["labels"].get(pid, pid)), kinds.get(pid, "")]
                if pr.get("metrics"):
                    for k, v in pr["metrics"].items():
                        w.writerow(head + [k, _safe(v if not isinstance(v, list) else "; ".join(v)), pr["ts"], ""])
                else:
                    w.writerow(head + ["", "", pr["ts"], _safe(pr.get("reason") or pr.get("error") or "")])
        for pid, d in ((r.get("compare") or {}).get("probes") or {}).items():
            for k, v in d["values"].items():
                w.writerow([_safe(exp["name"]), r["id"], r["ts"], "delta", _safe(r["labels"].get(pid, pid)), kinds.get(pid, ""), k, v, r.get("finished") or "", ""])
    return "text/csv; charset=utf-8", out.getvalue().encode()


# ------------------------------------------------------------------ the real backend
class Live:
    """What the experiment touches: consoles, link devices, power. Everything goes through code the routes already use."""
    def __init__(self, user, cookie, lab, lab_id, nodes, stored_checks):
        self.user, self.cookie, self.lab, self.lab_id, self.nodes, self._checks = user, cookie, lab, lab_id, nodes, stored_checks
        self.tenant = user["tenant"]

    def attrs(self, node):
        return self.nodes.get(str(node), {})

    def name(self, node):
        return self.attrs(node).get("name") or f"device {node}"

    def label(self, p):
        if p["kind"] == "ping":
            return f"Ping {self.name(p['node'])} to {p['target']}"
        if p["kind"] == "iperf":
            return f"Throughput {self.name(p['node'])} to {self.name(p['to_node'])}"
        return "Validation checks"

    def running(self, node):
        return (self.lab_id, str(node)) in core.running_pairs(self.tenant)      # on whichever machine (P-4), in this lab (A2)

    def exec(self, node, cmd, wait):
        return core.check_io(self.tenant, node, self.lab_id, self.attrs(node).get("template"), cmd, wait)    # A28: at its privileged prompt

    def checks(self):
        return self._checks

    def profile(self, name):
        import impairments
        p = impairments.find(name)
        return {k: p.get(k, 0) for k, _ in impairments.FIELDS}     # (one saved before 12-26 has four of them)

    # a cable's fault goes through its own record, as the canvas's Quality and Stop traffic: the agent that runs each end applies it
    def _lab(self):
        import engine
        return engine.get(core.LABS + core.need_lab(self.user))

    def _before(self, link):
        import enginev1
        core.live_link(self.user, self.cookie, link)                          # its device runs, on whichever machine
        return enginev1.port_state(self._lab(), self.user, link["node"], link["iface"])

    def get_quality(self, link):
        return self._before(link)["conditioning"]

    def set_quality(self, link, q):
        """A profile's values, or what get_quality gave (every value and its switch)."""
        import enginev1, links
        vals = {k: q.get(k) or 0 for k in links.linkend.FIELDS}
        enginev1.set_port(self._lab(), self.user, link["node"], link["iface"], conditioning={**vals, "on": q["on"] if "on" in q else any(vals.values())})

    def get_up(self, link):
        return not self._before(link)["stopped"]

    def set_up(self, link, up):
        import enginev1
        enginev1.set_port(self._lab(), self.user, link["node"], link["iface"], stopped=not up)

    def _wait(self, node, want, secs):
        end = time.time() + secs
        while time.time() < end:
            if self.running(node) == want:
                return True
            time.sleep(1)
        return False

    def stop_and_wait(self, node):
        import live
        live.do_op(live.lab_file(self.user), {"op": "stop", "node": node}, self.user, self.cookie)
        if not self._wait(node, False, 90):
            raise core.Fail(504, f"{self.name(node)} did not stop in time")

    def start_and_wait(self, node):
        import live
        live.do_op(live.lab_file(self.user), {"op": "start", "node": node}, self.user, self.cookie)
        if not self._wait(node, True, 120):
            raise core.Fail(504, f"{self.name(node)} did not come back in time")
        end = time.time() + 180                                  # a restored device is back when its console answers
        while time.time() < end:
            try:
                if core.node_ready(self.user, self.cookie, {"node": node}).get("console_answering"):
                    return
            except core.Fail:
                pass
            time.sleep(3)


# ------------------------------------------------------------------ routes
def _lab(c):
    lab = core.need_lab(c.user)
    return lab, core.lab_uuid(lab, c.cookie)


def _find(d, exp_id):
    for e in d["experiments"]:
        if e["id"] == exp_id:
            return e
    raise core.Fail(404, "no such experiment")


def r_list(c):
    _, lab_id = _lab(c)
    exps = load(lab_id)["experiments"]
    return {"experiments": exps, "rev": core.version_of(exps), "job": JOBS.state(lab_id)}


def r_save(c):
    import live
    live.can_edit(c.user)
    lab, lab_id = _lab(c)
    items = c.body.get("experiments")
    if not isinstance(items, list) or len(items) > MAX_EXPERIMENTS:
        raise core.Fail(400, f"experiments must be a list (max {MAX_EXPERIMENTS})")
    nodes = core.lab_nodes(lab)
    clean = [clean_experiment(e, nodes) for e in items]
    with _lock:
        d = load(lab_id)
        core.same_version(c.body, d["experiments"])
        d["experiments"] = clean
        d["results"] = {k: v for k, v in d["results"].items() if k in {x["id"] for x in clean}}
        store(lab_id, d)
    return {"experiments": clean, "rev": core.version_of(clean)}


def r_run(c):
    import events, live
    live.can_edit(c.user)
    lab, lab_id = _lab(c)
    exp = _find(load(lab_id), str(c.body.get("id") or ""))
    nodes = core.lab_nodes(lab)
    be = Live(c.user, c.cookie, lab, lab_id, nodes, load_checks(lab_id))
    path, user = os.path.normpath(core.LABS + lab), c.user.get("username")
    event = lambda kind, detail: events.record(path, user, kind, None, None, detail)

    def work(job):
        r = run_experiment(exp, be, job, lambda res: save_result(lab_id, res), event)
        return {"done": "finished", "cancelled": "cancelled"}[r["status"]] + (f": {r['compare']['summary']}" if r["compare"] else "")
    try:
        return JOBS.start(lab_id, "experiment", work)
    except Busy as e:
        raise core.Fail(409, str(e))


def load_checks(lab_id):
    return checks.load(lab_id)["checks"]


def r_cancel(c):
    import live
    live.can_edit(c.user)
    _, lab_id = _lab(c)
    j = JOBS.state(lab_id)
    if not j.get("running"):
        raise core.Fail(409, "no experiment is running")
    j["cancel"] = True
    return {"cancelling": True}


def r_results(c):
    _, lab_id = _lab(c)
    d = load(lab_id)
    exp_id = str(c.q.get("id") or "")
    _find(d, exp_id)
    return {"results": d["results"].get(exp_id, []), "job": JOBS.state(lab_id)}


def r_export(c):
    _, lab_id = _lab(c)
    fmt = c.q.get("format", "csv")
    if fmt not in ("csv", "json"):
        raise core.Fail(400, "format must be csv or json")
    d = load(lab_id)
    exp = _find(d, str(c.q.get("id") or ""))
    ctype, data = export(exp, d["results"].get(exp["id"], []), fmt)
    c.handler.reply(200, raw=data, ctype=ctype, extra={"Content-Disposition": f'attachment; filename="experiment-{exp["id"]}.{fmt}"'})
    return core.SENT


def put_back(lab_id, backend, event=lambda *a: None):
    """The runs a restart of this service cut: what each had changed is put back, and the run says so."""
    for rows in load(lab_id)["results"].values():
        for res in rows:
            if res.get("status") != "running" or JOBS.state(lab_id).get("running"):
                continue
            errors = [] if "undo" in res else ["the version before kept no note of what it had changed: look at the lab's cables and devices"]
            for s in reversed(res.pop("undo", None) or []):
                try:
                    be = backend(res.get("by") or {})
                    if s["do"] == "quality":
                        be.set_quality(s["link"], s["to"])
                    elif s["do"] == "up":
                        be.set_up(s["link"], s["to"])
                    elif not be.running(s["node"]):
                        be.start_and_wait(s["node"])
                except Exception as e:
                    errors.append(getattr(e, "msg", None) or f"{type(e).__name__}: {e}")
            res.pop("by", None)
            res.update(status="failed", error="the server was restarted while it ran", restored=not errors, restore_errors=errors, finished=int(time.time()))
            save_result(lab_id, res)
            event("experiment.restore", {"experiment": res.get("name"), "run": res["id"], "ok": not errors, "errors": errors})


def put_back_all():
    """-> True while a run cut by the restart is left (its lab runs another experiment now)."""
    import events
    cut = lambda lab_id: any(r.get("status") == "running" and (r.get("ts") or 0) < _started["at"] for rows in load(lab_id)["results"].values() for r in rows)
    left = False
    try:
        ids = [f[:-5] for f in os.listdir(os.path.dirname(_path("x"))) if f.endswith(".json")]
    except OSError:
        return False
    for lab_id in ids:
        try:
            if not cut(lab_id):
                continue
            lab = core.lab_paths([lab_id]).get(lab_id)
            if not lab:
                continue
            be = lambda by: Live({"username": by.get("username") or "admin", "tenant": by.get("tenant") or 0, "role": "admin", "lab": lab}, "", lab, lab_id,
                                 core.lab_nodes(lab), [])
            put_back(lab_id, be, lambda kind, detail: events.record(os.path.normpath(core.LABS + lab), "twinax", kind, None, None, detail))
            left = left or cut(lab_id)
        except Exception:
            logging.exception("the experiment a restart cut was not put back in lab %s", lab_id)
    return left


def _put_back_until_done():
    while put_back_all():
        time.sleep(30)


PUT_BACK_AFTER_S = 45                  # the machines have reported what runs by then
_started = {"at": time.time(), "done": False}


def _tick():
    if not _started["done"] and time.time() - _started["at"] > PUT_BACK_AFTER_S:
        _started["done"] = True
        threading.Thread(target=_put_back_until_done, daemon=True, name="experiments-put-back").start()


if getattr(core, "TICKS", None) is not None:
    core.TICKS.append(_tick)
core.EXTRA_ROUTES[("GET", "/experiments")] = r_list
core.EXTRA_ROUTES[("POST", "/experiments/save")] = r_save
core.EXTRA_ROUTES[("POST", "/experiments/run")] = r_run
core.EXTRA_ROUTES[("POST", "/experiments/cancel")] = r_cancel
core.EXTRA_ROUTES[("GET", "/experiments/results")] = r_results
core.EXTRA_ROUTES[("GET", "/experiments/export")] = r_export

"""Validation checks: a list of read-only checks per lab (ping, command, port), run on demand with pass/fail evidence.

    GET  /checks                  the lab's checks and the state of the run job
    POST /checks/save {checks}    replace the list
    POST /checks/run {ids?}       run all (or the listed) checks as a background job, one device console at a time
    GET  /checks/results          latest result per check, the last 20 runs, and the job state (progress)

Storage: DATA/checks/<lab-uuid>.json. Every run also writes an `experiment.checks` event (pass/fail counts).
Safety: a `command` check must start with show, ping, traceroute, display, "get " (or "diagnose sys" on FortiGate);
anything else is refused when saved and again when run. Ping and port commands are built here from a checked IP and port.
"""
import ipaddress, json, logging, os, re, threading, time, uuid

import core, devdefs
from jobs import Jobs, Busy

KINDS = ("ping", "command", "port")
MAX_CHECKS, MAX_EXCERPT, KEEP_RUNS = 200, 2048, 20
JOBS = Jobs()
_lock = threading.Lock()

# ------------------------------------------------------------------ vendor table (one place)
# Device family from the node template; ping command per family ({ip}, {n} = packet count).
FAMILIES = (("vpcs", "vpcs"), ("linux", "linux"), ("alpine", "linux"), ("ubuntu", "linux"), ("kali", "linux"),
            ("veos", "eos"), ("ceos", "eos"), ("fortinet", "fortigate"), ("fortigate", "fortigate"),
            ("vios", "ios"), ("csr", "ios"), ("c8000v", "ios"), ("cat9kv", "ios"), ("iol", "ios"), ("c1710", "ios"), ("c3725", "ios"),
            ("c7200", "ios"), ("asa", "ios"))
BY_TYPE = {"iol": "ios", "dynamips": "ios", "docker": "linux", "vpcs": "vpcs"}
PING = {
    "vpcs": "ping {ip} -c {n}",
    "linux": "ping -c {n} -W 2 {ip}",
    "ios": "ping {ip} repeat {n} timeout 2",
    "eos": "ping {ip} repeat {n}",
    "fortigate": "execute ping {ip}",          # FortiGate's only ping; it sends a fixed 5 packets and changes nothing
}
SAFE = re.compile(r"(?i)(show|ping|traceroute|display)(\s|$)|get\s")
SAFE_DIAG = re.compile(r"(?i)diagnose\s+sys(\s|$)")
PORT_CMD = 'nc -z -w 3 {ip} {port} && echo TWINAX_OP""EN || echo TWINAX_CLO""SED'   # split so the typed line never matches the marker
PORT_MARK = re.compile(r"(?m)^TWINAX_(OPEN|CLOSED)\s*$")


def family_of(attrs):
    t = devdefs.based_on(attrs.get("template")).lower()
    if t == "frr":                                       # twinax's own router type; an admin's frr-something is what its node type says
        return "frr"
    for prefix, fam in FAMILIES:
        if t.startswith(prefix):
            return fam
    return BY_TYPE.get(str(attrs.get("type") or "").lower())


def command_allowed(cmd, family=None):
    cmd = str(cmd or "").strip()
    if not cmd or len(cmd) > 500 or re.search(r"[\x00-\x1f\x7f]", cmd):
        return False
    return bool(SAFE.match(cmd)) or (family == "fortigate" and bool(SAFE_DIAG.match(cmd)))


def clean_ip(ip):
    try:
        return str(ipaddress.ip_address(str(ip).strip()))
    except ValueError:
        raise core.Fail(400, f"not an IP address: {str(ip)[:60]}")


def ping_command(family, ip, count):
    if family not in PING:
        raise core.Fail(400, "an FRR router's ping has no count and never ends by itself: ping it from another device" if family == "frr"
                        else "ping is not known for this device type")
    return PING[family].format(ip=clean_ip(ip), n=int(count))


def parse_ping(family, output):
    """(replies, complete): complete is False when the ping had not finished, so zero replies prove nothing."""
    m = re.search(r"Success rate is \d+ percent \((\d+)/(\d+)\)", output)
    if m:
        return int(m.group(1)), True
    m = re.search(r"(\d+)\s+(?:packets\s+)?received", output)
    if m:
        return int(m.group(1)), True
    replies = len(re.findall(r"bytes from", output))
    if family == "vpcs":                                 # VPCS prints one line per probe, answered or timed out; one sentence instead when nobody answers its ARP
        return replies, bool(re.search(r"icmp_seq=\d+ (?:timeout|ttl=)|unreachable|not reachable|No gateway found", output)) or replies > 0
    return replies, False


def strip_echo(output, cmd):
    """Drop the lines that only repeat what we typed, so a pattern can't match our own command."""
    return "\n".join(l for l in output.split("\n") if cmd not in l).strip()


# ------------------------------------------------------------------ one check
def clean_check(c, nodes=None):
    if not isinstance(c, dict):
        raise core.Fail(400, "each check must be an object")
    kind = c.get("kind")
    if kind not in KINDS:
        raise core.Fail(400, f"kind must be one of {', '.join(KINDS)}")
    try:
        node = int(c.get("node"))
    except (TypeError, ValueError):
        raise core.Fail(400, "each check needs a device (node)")
    expect = c.get("expect") or "pass"
    expect = {"open": "pass", "closed": "fail"}.get(expect, expect)
    if expect not in ("pass", "fail"):
        raise core.Fail(400, "expect must be pass or fail")
    out = {"id": str(c.get("id") or "c" + uuid.uuid4().hex[:8])[:40], "kind": kind, "node": node, "expect": expect,
           "name": str(c.get("name") or "").strip()[:100]}
    if kind in ("ping", "port"):
        out["target"] = clean_ip(c.get("target"))
    if kind == "ping":
        out["count"] = min(max(int(c.get("count") or 4), 1), 20)
        out["min_replies"] = min(max(int(c.get("min_replies") or 1), 1), out["count"])
    if kind == "port":
        port = int(c.get("port") or 0)
        if not 1 <= port <= 65535:
            raise core.Fail(400, "port must be 1-65535")
        out["port"] = port
    if kind == "command":
        out["command"] = str(c.get("command") or "").strip()
        if not command_allowed(out["command"], family_of((nodes or {}).get(str(node), {}))):
            raise core.Fail(400, "only read-only commands are allowed (show, ping, traceroute, display, get, diagnose sys)")
        out["match"] = str(c.get("match") or "")
    return out


def run_check(check, tenant, attrs, lab_id, exec_fn=None):
    """Run one check; returns {pass, evidence, duration_s, error?, ts}. exec_fn(tenant, node, cmd, wait) -> output."""
    exec_fn = exec_fn or (lambda t, n, c, w: core.check_io(t, n, lab_id, attrs.get("template"), c, w))
    t0, res = time.time(), {"ts": int(time.time())}
    try:
        fam = family_of(attrs)
        kind = check["kind"]
        if not fam and kind != "command":        # a command is the user's own words: it needs no family (final audit B-07)
            raise core.Fail(400, "unknown device type: cannot choose command syntax")
        if kind == "ping":
            cmd, wait = ping_command(fam, check["target"], check["count"]), check["count"] * 2 + 4
        elif kind == "port":
            if fam != "linux":
                raise core.Fail(400, "port checks need a Linux device")
            cmd, wait = PORT_CMD.format(ip=clean_ip(check["target"]), port=int(check["port"])), 8
        else:
            cmd, wait = check["command"], 10
            if not command_allowed(cmd, fam):
                raise core.Fail(400, "refused: not a read-only command")
        raw = exec_fn(tenant, check["node"], cmd, min(wait, 60))
        out = strip_echo(raw, cmd)
        res["evidence"] = out[-MAX_EXCERPT:]
        want = check.get("expect") != "fail"
        if kind == "ping":
            replies, complete = parse_ping(fam, out)
            res["detail"] = f"{replies} repl{'y' if replies == 1 else 'ies'}"
            if want:
                res["pass"] = replies >= check.get("min_replies", 1)
            elif replies:
                res["pass"] = False
            elif complete:
                res["pass"] = True
            else:
                res["pass"], res["error"] = False, "ping did not finish: no proof either way"
        elif kind == "port":
            m = PORT_MARK.search(raw)
            if not m:
                res["pass"], res["error"] = False, "no answer from the port test (is nc installed?)"
            else:
                res["detail"] = m.group(1).lower()
                res["pass"] = (m.group(1) == "OPEN") == want
        else:
            hit = core.holds(check.get("match") or "", out)
            res["detail"] = "matched" if hit else "no match"
            res["pass"] = hit == want
    except core.Fail as e:
        res["pass"], res["error"] = False, e.msg
    except Exception as e:
        res["pass"], res["error"] = False, f"{type(e).__name__}: {e}"
    res["duration_s"] = round(time.time() - t0, 1)
    return res


# ------------------------------------------------------------------ storage
def _path(lab_id):
    return os.path.join(core.DATA, "checks", f"{lab_id}.json")


def load(lab_id):
    try:
        with open(_path(lab_id)) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    return {"checks": d.get("checks") or [], "results": d.get("results") or {}, "runs": d.get("runs") or []}


def keep_damaged(path):
    """A file that is there and holds nothing readable is put aside before a new one takes its place (final audit B-03)."""
    try:
        with open(path) as f:
            if isinstance(json.load(f), dict):
                return
    except FileNotFoundError:
        return
    except ValueError:
        pass
    os.replace(path, path + ".damaged")
    logging.error("%s could not be read: kept as %s.damaged, a new one is written", path, os.path.basename(path))


def store(lab_id, d):
    os.makedirs(os.path.dirname(_path(lab_id)), exist_ok=True)
    keep_damaged(_path(lab_id))
    tmp = _path(lab_id) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    os.replace(tmp, _path(lab_id))


def forget(lab_id):
    """Its lab is deleted. Under the lock, and a run still going then writes nothing more (it would make the file again)."""
    with _lock:
        if os.path.exists(_path(lab_id)):
            os.remove(_path(lab_id))


# ------------------------------------------------------------------ run (background job)
def run_all(lab_id, tenant, nodes, ids, record, exec_fn=None):
    """Run the selected checks one after the other. Returns a job function taking the job state dict."""
    def work(job):
        with _lock:
            todo = [c for c in load(lab_id)["checks"] if not ids or c["id"] in ids]
        job.update(done=0, total=len(todo))
        if not todo:                          # no checks: there may be no file either, and that is not a deleted lab
            return "0 of 0 checks pass"
        passed = 0
        for i, c in enumerate(todo):
            job["step"] = c.get("name") or c["kind"]
            r = run_check(c, tenant, nodes.get(str(c["node"]), {}), lab_id, exec_fn)
            passed += bool(r["pass"])
            with _lock:
                if not os.path.exists(_path(lab_id)):
                    return "stopped: the lab was deleted"
                d = load(lab_id)
                d["results"][c["id"]] = r
                store(lab_id, d)
            job["done"] = i + 1
        summary = {"passed": passed, "failed": len(todo) - passed, "total": len(todo), "ts": int(time.time())}
        with _lock:
            if not os.path.exists(_path(lab_id)):
                return "stopped: the lab was deleted"
            d = load(lab_id)
            d["runs"] = (d["runs"] + [summary])[-KEEP_RUNS:]
            store(lab_id, d)
        record(summary)
        return f"{passed} of {len(todo)} checks pass"
    return work


# ------------------------------------------------------------------ routes
def _lab(c):
    lab = core.need_lab(c.user)
    return lab, core.lab_uuid(lab, c.cookie)


def r_list(c):
    _, lab_id = _lab(c)
    checks = load(lab_id)["checks"]
    return {"checks": checks, "rev": core.version_of(checks), "job": JOBS.state(lab_id)}


def r_save(c):
    import live
    live.can_edit(c.user)
    lab, lab_id = _lab(c)
    checks = c.body.get("checks")
    if not isinstance(checks, list) or len(checks) > MAX_CHECKS:
        raise core.Fail(400, f"checks must be a list (max {MAX_CHECKS})")
    nodes = core.lab_nodes(lab)
    clean = [clean_check(k, nodes) for k in checks]
    with _lock:
        d = load(lab_id)
        core.same_version(c.body, d["checks"])
        d["checks"] = clean
        d["results"] = {k: v for k, v in d["results"].items() if k in {x["id"] for x in clean}}
        store(lab_id, d)
    return {"checks": clean, "rev": core.version_of(clean)}


def r_run(c):
    import events, live
    live.can_edit(c.user)
    lab, lab_id = _lab(c)
    tenant, nodes = c.user["tenant"], core.lab_nodes(lab)
    ids = c.body.get("ids")
    if ids is not None and not isinstance(ids, list):
        raise core.Fail(400, "ids must be a list")
    wanted = {str(i) for i in ids} if ids else None
    for k in load(lab_id)["checks"]:
        if (not wanted or k["id"] in wanted) and (lab_id, str(k["node"])) not in core.running_pairs(tenant):      # any machine (P-4), this lab (A2)
            raise core.Fail(409, f"device {nodes.get(str(k['node']), {}).get('name', k['node'])} is not running in this lab")
    path, user = os.path.normpath(core.LABS + lab), c.user.get("username")
    record = lambda s: events.record(path, user, "experiment.checks", None, None, s)
    try:
        return JOBS.start(lab_id, "checks", run_all(lab_id, tenant, nodes, wanted, record))
    except Busy as e:
        raise core.Fail(409, str(e))


def r_results(c):
    _, lab_id = _lab(c)
    d = load(lab_id)
    return {"results": d["results"], "runs": d["runs"], "job": JOBS.state(lab_id)}


core.EXTRA_ROUTES[("GET", "/checks")] = r_list
core.EXTRA_ROUTES[("POST", "/checks/save")] = r_save
core.EXTRA_ROUTES[("POST", "/checks/run")] = r_run
core.EXTRA_ROUTES[("GET", "/checks/results")] = r_results

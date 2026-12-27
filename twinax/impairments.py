"""Named link impairment profiles (delay, jitter, loss, bandwidth, duplicate, reorder, corrupt), global for all labs, applied to many links at once.

    GET  /impairments                      built-in presets (read-only) and saved profiles
    POST /impairments/save {name, description, and any of FIELDS}   editor/admin
    POST /impairments/delete {name}                                                         editor/admin
    POST /impairments/apply {profile, links: [{node, iface}], scope?}   goes through core.set_quality, one call per link
    POST /impairments/clear {links: [{node, iface}], scope?}

Every apply/clear writes one experiment.impairment_apply|clear event.
"""
import json, os, re, tempfile, threading

import core
import events

FILE = os.path.join(core.DATA, "impairments.json")
lock = threading.RLock()
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.()%\-]{0,39}")
FIELDS = (("delay_ms", 60000), ("jitter_ms", 60000), ("loss_pct", 100), ("rate_kbit", 10_000_000),
          ("duplicate_pct", 100), ("reorder_pct", 100), ("corrupt_pct", 100))
MAX_LINKS = 200


def _p(name, description, delay, jitter, loss, rate):
    return {"name": name, "description": description, "delay_ms": delay, "jitter_ms": jitter,
            "loss_pct": loss, "rate_kbit": rate, "duplicate_pct": 0, "reorder_pct": 0, "corrupt_pct": 0, "builtin": True}


PRESETS = (
    _p("Perfect", "No impairment", 0, 0, 0, 0),
    _p("Office LAN", "Switched office network", 1, 0, 0, 0),
    _p("Wi-Fi", "Busy wireless network", 5, 3, 0.5, 0),
    _p("4G", "Mobile link, 20 Mbit/s", 50, 15, 1, 20000),
    _p("Satellite", "Geostationary link, 10 Mbit/s", 600, 30, 1, 10000),
    _p("Lossy WAN (5%)", "Long-haul link dropping 5 % of packets", 40, 10, 5, 0),
    _p("Congested (1 Mbit)", "Saturated uplink", 100, 40, 1, 1000),
    _p("Flaky (20% loss)", "Unreliable link dropping 20 % of packets", 20, 5, 20, 0),
)


def need_editor(c):
    if c.user.get("role") not in ("admin", "editor"):
        raise core.Fail(403, "your role can run labs but not change them")


def body_of(c):
    if not isinstance(c.body, dict):
        raise core.Fail(400, "request body must be an object")
    return c.body


def values(body):
    """The validated quality numbers (the ranges of linkend.LIMITS)."""
    out = {k: core.num(body, k, 0, hi) for k, hi in FIELDS}
    if out["jitter_ms"] and not out["delay_ms"]:
        raise core.Fail(400, "jitter needs a delay")
    if out["reorder_pct"] and not out["delay_ms"]:
        raise core.Fail(400, "reorder needs a delay")
    return {k: int(v) if v == int(v) else v for k, v in out.items()}


def load():
    try:
        with open(FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def store(data):
    os.makedirs(os.path.dirname(FILE), exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".impairments-", dir=os.path.dirname(FILE))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(temp, FILE)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def profile_name(name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise core.Fail(400, "name: letters, digits, space, _ . ( ) % - (max 40)")
    return name


def is_preset(name):
    return any(p["name"].lower() == str(name).strip().lower() for p in PRESETS)


def find(name):
    for p in PRESETS:
        if p["name"] == name:
            return dict(p)
    with lock:
        p = load().get(name)
    if not isinstance(p, dict):
        raise core.Fail(404, "no such profile")
    return {"name": name, "builtin": False, **p}


def listing(c):
    with lock:
        saved = load()
    return {"presets": [dict(p) for p in PRESETS],
            "profiles": [{"name": n, "builtin": False, **p} for n, p in sorted(saved.items(), key=lambda kv: kv[0].lower())]}


def save(c):
    need_editor(c)
    body = body_of(c)
    name = profile_name(body.get("name"))
    if is_preset(name):
        raise core.Fail(409, "built-in presets cannot be changed")
    desc = body.get("description") or ""
    if not isinstance(desc, str) or len(desc) > 200:
        raise core.Fail(400, "description: text up to 200 characters")
    vals = values(body)
    with lock:
        data = load()
        data[name] = {"description": desc, **vals}
        store(data)
    return {"name": name, "description": desc, **vals}


def delete(c):
    need_editor(c)
    name = body_of(c).get("name")
    if is_preset(name):
        raise core.Fail(409, "built-in presets cannot be changed")
    with lock:
        data = load()
        if name not in data:
            raise core.Fail(404, "no such profile")
        del data[name]
        store(data)
    return {"deleted": name}


def link_list(body):
    links = body.get("links")
    if not isinstance(links, list) or not 1 <= len(links) <= MAX_LINKS:
        raise core.Fail(400, f"links: 1 to {MAX_LINKS} items of {{node, iface}}")
    out, seen = [], set()
    for item in links:
        if not isinstance(item, dict):
            raise core.Fail(400, "each link must be {node, iface}")
        try:
            node, iface = int(item["node"]), int(item["iface"])
        except (KeyError, TypeError, ValueError):
            raise core.Fail(400, "each link needs integer node and iface")
        if (node, iface) not in seen:
            seen.add((node, iface))
            out.append({"node": node, "iface": iface})
    return out


def run_links(c, links, quality, scope):
    """Push one quality dict to every link through core's /link/quality code; a bad link does not stop the rest."""
    applied, failed, done, seen = [], [], set(), set()
    for link in links:
        label = f"{link['node']}:{link['iface']}"
        try:
            node, _, dev = core.live_link(c.user, c.cookie, link)        # either builder (core.live_link)
            for d in core.quality_devs(dev, scope, c.user):
                if d not in done:
                    core.link_quality(c.user, [d], quality, seen)       # through the link verbs (step 6)
                    done.add(d)
            applied.append(label)
        except core.Fail as e:
            failed.append({"link": label, "error": e.msg})
    return applied, failed


def record(c, kind, detail):
    if c.user.get("lab"):
        events.record(os.path.normpath(core.LABS + c.user["lab"]), c.user.get("username"), kind, None, None, detail)


def scope_of(body):
    return "network" if body.get("scope") == "network" else "interface"


def apply(c):
    body = body_of(c)
    prof = find(body.get("profile"))
    links = link_list(body)
    quality = {k: prof.get(k, 0) for k, _ in FIELDS}       # (one saved before 12-26 has four of them)
    applied, failed = run_links(c, links, quality, scope_of(body))
    if applied:
        record(c, "experiment.impairment_apply", {"profile": prof["name"], "links": applied, **quality})
    return {"profile": prof["name"], "applied": applied, "failed": failed}


def clear(c):
    body = body_of(c)
    links = link_list(body)
    applied, failed = run_links(c, links, {k: 0 for k, _ in FIELDS}, scope_of(body))
    if applied:
        record(c, "experiment.impairment_clear", {"links": applied})
    return {"cleared": applied, "failed": failed}


core.EXTRA_ROUTES.update({
    ("GET", "/impairments"): listing,
    ("POST", "/impairments/save"): save,
    ("POST", "/impairments/delete"): delete,
    ("POST", "/impairments/apply"): apply,
    ("POST", "/impairments/clear"): clear,
})

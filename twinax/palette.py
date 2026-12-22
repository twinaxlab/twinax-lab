"""The palette: the device types a user can put in a lab, grouped by kind, ordered by how fast they are ready on this
cluster (engine spec, section 12; plan step 7, Task 3).

    build(entries, measured, order) -> ({"groups": [...]}, new order)

Inside a kind, the types measured on this cluster come first, fastest first (ties by name); every type not measured yet
follows in the order it had the last time the palette was opened, and a type never seen before joins at the end, by name.
So a tile never moves while the palette is open (the app reads it once per opening), a new measurement moves it only at
the next opening, and an unmeasured type keeps its place and is never pushed out of sight. Nothing is preselected.
A type with no readiness line has no time to show (its readiness is unknown, never a timer). Pure; stdlib only.
"""
import json, os, tempfile

KINDS = ("router", "switch", "host", "firewall", "service")
ICONS = {"router": "Router.png", "switch": "Switch.png", "host": "Server.png", "firewall": "Firewall.png", "service": "Server.png"}


def note_of(key, info):
    """A device's note for the pickers (vQFX: "Not yet supported: ..."): its definition's (`info` = store.templates()),
    else its multi-VM bundle's. The one place both device lists read it from."""
    import l6d_multivm
    return (info.get(str(key).lower()) or {}).get("note") or (l6d_multivm.BUNDLES.get(key) or {}).get("note", "")


def entry(tid, t, installed, label=None, icon=None, custom=False, measured=None, note=""):
    """One tile: what the app shows and nothing it would have to work out."""
    kind = t.get("kind") if t.get("kind") in KINDS else "host"
    has_line = bool(((t.get("readiness") or {}).get("pattern")))
    m = measured or {}
    ready = m.get("ready_s") if has_line and isinstance(m.get("ready_s"), (int, float)) else None
    ram = m.get("ram_mb") if isinstance(m.get("ram_mb"), (int, float)) else None
    out = {"id": tid, "label": str(label or t.get("label") or tid), "kind": kind, "icon": icon or t.get("icon") or ICONS[kind],
           "node_type": t.get("node_type") or "", "installed": bool(installed), "measured": ready is not None, "custom": bool(custom),
           "light": bool(t.get("light")), "has_ready_line": has_line}
    if note:
        out["note"] = str(note)
    if ready is not None:
        out["ready_s"] = round(float(ready), 1)
    if ram is not None:
        out["ram_mb"] = int(round(ram))
    get = t.get("get") or {}
    if not installed and get.get("how") in ("pull", "build", "download", "guide"):
        out["get"] = get["how"]
    return out


def build(entries, order):
    """entries: [tile]; order: {kind: [ids as last opened]} -> ({"groups": [{kind, types}]}, {kind: [ids]})."""
    by = {k: [] for k in KINDS}
    for e in entries:
        by[e["kind"]].append(e)
    groups, new = [], {}
    for kind in KINDS:
        items = by[kind]
        if not items:
            continue
        timed = sorted((e for e in items if e["measured"]), key=lambda e: (e["ready_s"], e["label"].lower(), e["id"]))
        rest = [e for e in items if not e["measured"]]
        was = {tid: i for i, tid in enumerate(order.get(kind) or [])}
        rest.sort(key=lambda e: (0, was[e["id"]], "") if e["id"] in was else (1, 0, e["label"].lower()))
        types = timed + rest
        groups.append({"kind": kind, "types": types})
        new[kind] = [e["id"] for e in types]
    return {"groups": groups}, new


def load_order(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return {k: [str(x) for x in v] for k, v in d.items() if k in KINDS and isinstance(v, list)} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_order(path, order, old):
    """Written only when the order changed (the read is the palette being opened)."""
    if order == old:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".palette-")
    with os.fdopen(fd, "w") as f:
        json.dump(order, f)
    os.replace(tmp, path)
    return True

"""The device-type store of this server (devtypes.py) and its admin routes. Nothing here is shown in the app.

GET  /manage/engine/types            every type: id, kind, builder, where it came from, altered fields
GET  /manage/engine/types?id=<id>    one type: effective + its three layers + altered fields
POST /manage/engine/types/regenerate rebuild the generated layer from the device templates (changed templates only)
POST /manage/engine/types/local      {id, path, value}  alter one field here; value null = back to the shipped value
GET  /manage/engine/images/gate?type=&image=   an image's builder gate runs and what `auto` follows from them
POST /manage/engine/images/gate      {type, image, builder, median, p99, worst, runs, noise?, machine?, date?}  one gate run (the bench; >= 7 runs count)
"""
import logging, os, sys, threading

import core, devtypes
from core import Fail, EXTRA_ROUTES

log = logging.getLogger("engine")              # the engine's own lines reach the service log (the root logger only passes warnings)
if not log.handlers:
    log.addHandler(logging.StreamHandler())
    log.setLevel(logging.INFO)
    log.propagate = False

STORE = devtypes.Store(os.path.join(core.DATA, "engine"))


def cpu_vendor(path="/proc/cpuinfo"):
    """This machine's CPU maker as its kernel names it ("GenuineIntel", "AuthenticAMD", ...; "" when it names none, as on
    ARM): what a device definition's maker variants are chosen by (devdefs.get), the same word an agent's caps carry."""
    try:
        with open(path) as f:
            for line in f.read(4096).splitlines():
                if line.startswith("vendor_id"):
                    return line.split(":", 1)[1].strip()
    except (OSError, IndexError):
        pass
    return ""


def regenerate():
    import devdefs                                 # twinax's own definitions (P-28), for this machine's CPU maker
    vendor = cpu_vendor()
    res = devtypes.generate_defs(STORE, devdefs.names(), lambda name: devdefs.get(name, vendor))
    if res["written"] or res["errors"]:
        log.info("device types: %d rebuilt, %d unchanged, %d unreadable", len(res["written"]), len(res["unchanged"]), len(res["errors"]))
    return res


def start():
    """At service start, off the main thread: a slow disk never delays the first request."""
    def work():
        try:
            regenerate()
        except Exception:
            logging.exception("device types: generation failed")
    threading.Thread(target=work, daemon=True, name="devtypes").start()


def r_types(c):
    core.need_admin(c.user)
    tid = c.q.get("id") or ""
    if tid:
        t = STORE.get(tid)
        if t is None:
            raise Fail(404, f"no device type {tid}")
        return {"type": t, "layers": STORE.layers(tid), "altered": STORE.altered(tid)}
    out = []
    for i in STORE.ids():
        t = STORE.get(i) or {}
        out.append({"id": i, "kind": t.get("kind"), "builder": t.get("builder") or "auto", "node_type": t.get("node_type"),
                    "template": (t.get("source") or {}).get("template"), "readiness": bool((t.get("readiness") or {}).get("pattern")),
                    "altered": STORE.altered(i)})
    return {"types": out}


def r_regenerate(c):
    core.need_admin(c.user)
    return regenerate()


def r_local(c):
    core.need_admin(c.user)
    tid, path = str(c.body.get("id") or ""), str(c.body.get("path") or "")
    if STORE.get(tid) is None:
        raise Fail(404, f"no device type {tid}")
    if not path or path.split(".")[0] in ("id", "source"):
        raise Fail(400, "that field cannot be altered")
    try:
        if c.body.get("value") is None:
            STORE.unset_local(tid, path)
        else:
            STORE.set_local(tid, path, c.body["value"])
    except ValueError as e:
        raise Fail(400, str(e))
    return {"type": STORE.get(tid), "altered": STORE.altered(tid)}


def r_gate_get(c):
    core.need_admin(c.user)
    tid, image = str(c.q.get("type") or ""), str(c.q.get("image") or "")
    rec = devtypes.read_image_record(STORE, tid, image) or {}
    return {"type": tid, "image": image, "gates": rec.get("gates") or [], "auto": devtypes.gate_verdict(rec)}


def r_gate_add(c):
    """The bench's builder gate writes each builder's run here; the next start of an `auto` type follows it (running devices
    are untouched: rollback is the type's `builder` set back, or a newer run)."""
    core.need_admin(c.user)
    b = c.body if isinstance(c.body, dict) else {}
    tid, image = str(b.get("type") or ""), str(b.get("image") or "")
    if STORE.get(tid) is None:
        raise Fail(404, f"no device type {tid}")
    t = STORE.get(tid) or {}
    try:
        live = sys.modules.get("live")                       # a record made here lists the image's files as a start would
        rec = devtypes.add_gate(STORE, tid, image, b, files_of=getattr(live, "_image_files", None) or (lambda kind, image: []),
                                kind=t.get("node_type") or "qemu")
    except ValueError as e:
        raise Fail(400, str(e))
    if rec is None:
        raise Fail(400, "not an image name")
    log.info("builder gate of %s/%s: %s median %.3f / p99 %.3f / worst %.3f s over %s runs recorded; auto now follows %s", tid, image,
             b.get("builder"), float(b["median"]), float(b["p99"]), float(b["worst"]), b.get("runs"),
             devtypes.gate_verdict(rec) or "none yet (no counting run of both builders)")
    return {"type": tid, "image": image, "gates": rec["gates"], "auto": devtypes.gate_verdict(rec)}


EXTRA_ROUTES[("GET", "/manage/engine/images/gate")] = r_gate_get
EXTRA_ROUTES[("POST", "/manage/engine/images/gate")] = r_gate_add
EXTRA_ROUTES[("GET", "/manage/engine/types")] = r_types
EXTRA_ROUTES[("POST", "/manage/engine/types/regenerate")] = r_regenerate
EXTRA_ROUTES[("POST", "/manage/engine/types/local")] = r_local

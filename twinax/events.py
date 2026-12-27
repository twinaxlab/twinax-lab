"""Durable event and audit history: what happened to which device or link, by whom, when (kept 90 days).

Sources, all non-blocking (a queue and one writer thread; a failing write is logged and dropped):
  * engine observer: every event the lab engine pushes (device and link edits, start/stop/wipe/reload results,
    crashes, save points); pure position moves and progress ("starting...") events are skipped;
  * route hook: link suspend/resume/quality/hot-rewire and config-set save/apply/restore, noticed after they succeed;
  * history sample hook: a device above 90 % of its CPU cap or RAM limit for 3 samples in a row (start and end).

    GET /events?minutes=&kind=&node=         open lab, newest first, at most 500 (kind: devices|links|experiments|alarms;
                                             a device's start, stop, failure and crash are devices since 2026-12-02)
    GET /events/export?format=csv|jsonl      the whole lab history
"""
import csv, io, json, logging, os, queue, sqlite3, threading, time
from contextlib import contextmanager

import core, engine, history, labpath, unl

DB = os.path.join(core.DATA, "events.sqlite")
RETENTION = 90 * 86400
LIMIT = 500
ALARM_AT, ALARM_SAMPLES = 0.9, 3
WALL_AT = 0.95               # of its memory wall: where the drawing's arc says "about to slow down or be stopped" (effects.js MEM_CRIT)
BOOT_S = 600                 # a device with no readiness said counts as booting this long at most
GROUPS = {"devices": "device.", "links": "link.", "experiments": "experiment.", "alarms": "alarm."}
COLUMNS = ("ts", "lab_id", "user", "kind", "node", "link", "detail")
log = logging.getLogger(__name__)
_queue = queue.Queue(maxsize=10000)


@contextmanager
def database(path):
    with history.opened(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            ts REAL NOT NULL, lab_id TEXT NOT NULL, user TEXT, kind TEXT NOT NULL, node INTEGER, link TEXT,
            detail_json TEXT NOT NULL DEFAULT '{}')""")
        db.execute("CREATE INDEX IF NOT EXISTS events_lab_ts ON events (lab_id, ts)")
        yield db


# ------------------------------------------------------------------ recording
def record(lab, user, kind, node=None, link=None, detail=None, ts=None):
    """Queue one event. lab is a lab id, or a lab file path (resolved by the writer). Never blocks, never raises."""
    try:
        _queue.put_nowait((time.time() if ts is None else ts, _lab_id(lab, False), user, kind, node, link, detail or {}))
    except Exception:
        pass


def _lab_id(lab, load=True):
    """The id of a lab given as a file path. A lab already in memory gives it at once, so a line queued just before the lab
    is deleted keeps its id (the writer comes later, to a file gone: audit 66); one not in memory is read by the writer."""
    if not labpath.is_lab(lab):
        return lab
    obj = engine._labs.get(os.path.abspath(lab))
    if obj is None and not load:
        return lab
    if obj is None:
        obj = engine.get(lab)
    return obj.tree.getroot().get("id") or lab


def write_batch(path, items):
    rows = []
    for ts, lab, user, kind, node, link, detail in items:
        try:
            rows.append((ts, _lab_id(lab), user, kind, None if node is None else int(node), link,
                         json.dumps(detail, sort_keys=True, default=str)))
        except FileNotFoundError:                          # its lab was deleted meanwhile: nobody can read that line any more
            log.info("activity line of a deleted lab dropped: %s", os.path.basename(str(lab)))
        except Exception:
            log.exception("Event dropped")
    if rows:
        with database(path) as db, db:
            db.executemany("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)", rows)


def prune(path, before):
    with database(path) as db, db:
        db.execute("DELETE FROM events WHERE ts < ?", (before,))


def _worker():
    next_prune = 0
    while True:
        items = [_queue.get()]
        while len(items) < 200:
            try:
                items.append(_queue.get_nowait())
            except queue.Empty:
                break
        try:
            write_batch(DB, items)
            if time.monotonic() >= next_prune:
                prune(DB, time.time() - RETENTION)
                next_prune = time.monotonic() + 3600
        except Exception:
            log.exception("Event write failed")
        for _ in items:
            _queue.task_done()


# ------------------------------------------------------------------ engine events
STATE_KINDS = {"running": "start", "stopped": "stop", "wiped": "wipe", "failed": "failed"}


def translate(ev):
    """One engine event -> [(kind, node, link, detail)]; empty for events that are not worth keeping."""
    op = ev.get("op")
    if ev.get("reload") or not isinstance(op, dict):
        return []
    name = op.get("op")
    if name == "add_node":
        return [("device.add", i, None, {}) for i in op.get("ids") or []]
    if name == "delete_node":
        return [("device.delete", op.get("id"), None, {})]
    if name == "set_node":
        attrs = op.get("attrs") or {}
        return [("device.rename", op.get("id"), None, {"name": attrs["name"]})] if "name" in attrs else []
    if name == "link":
        a, b = op.get("a") or {}, op.get("b") or {}
        return [("link.add", a.get("node"), f"{a.get('node')}:{a.get('iface')}-{b.get('node')}:{b.get('iface')}",
                 {"network": op.get("network")})]
    if name == "attach":
        return [("link.add", op.get("node"), f"{op.get('node')}:{op.get('iface')}", {"network": op.get("network")})]
    if name == "unlink":
        return [("link.delete", None, None, {"network": op.get("network")})]
    if name == "detach":
        return [("link.delete", op.get("node"), f"{op.get('node')}:{op.get('iface')}", {})]
    if name == "delete_network":
        return [("link.delete", None, None, {"network": op.get("id")})]
    if name == "state" and op.get("node") is not None:
        # a device's power events are device.* (F16); experiment.* is kept for experiments, save points and link tests.
        # Lines stored under the old names still read (app/src/lib/events.js knows both).
        why = {"reason": op["reason"]} if op.get("reason") else {}
        if op.get("action") == "crashed":
            return [("device.crashed", op["node"], None, why)]
        state = op.get("state")
        if op.get("kept"):                        # a verb refused before it touched the device: it runs on, the refusal is said
            return [("device.failed", op["node"], None, {"action": op.get("action"), "kept": True, **why})]
        if state == "failed":
            return [("device.failed", op["node"], None, {"action": op.get("action"), **why})]
        kind = op.get("action") if op.get("action") in ("start", "stop", "wipe", "reload") else STATE_KINDS.get(state)
        return [(f"device.{kind}", op["node"], None, {})] if kind and state in STATE_KINDS else []
    if name == "snapshot" and op.get("action") in ("taken", "restored"):
        return [(f"experiment.savepoint_{op['action']}", None, None, {"point": op.get("point"), "label": op.get("label")})]
    return []


_failed_at = {}             # (lab, node) -> when its last failed START was recorded
_starting = {}              # (lab, node) -> when a start or reload of it began (until its result)
_held = {}                  # (lab, node) -> a crash seen during that start: (ts, by, kind, link, detail)
ONE_FAILURE_S = 30
START_WINDOW_S = 600        # a start never longer than this: an entry left by a lost result expires


def first_word(path, kind, node, ts, state=None, action=None):
    """One failure, one line (F16), in either order (review 12-02): a start that fails is told by its "failed" result and
    the engine's "crashed" for the same device, which can come first (a member's report, the local pidfd notice).
    -> True: record it now. False: not at all (a crash just after a failed start). "hold": a crash while a start of that
    device is under way: kept until the start's result (on_engine_event): a failed result says it (the crash is dropped),
    any other result (it runs, superseded, unavailable) records it after the start line, never lost. A failed STOP never
    hides a later crash."""
    key = (path, node)
    if kind in ("device.start", "device.reload"):
        _failed_at.pop(key, None)                 # a new start: the failure before it is over
        if state in ("starting", "reloading"):
            _starting[key] = ts
        return True
    if kind == "device.failed":
        if action in ("start", "reload"):
            _failed_at[key] = ts
        return True
    if kind == "device.crashed":
        began = _starting.get(key)
        if began is not None and 0 <= ts - began <= START_WINDOW_S:
            return "hold"
        at = _failed_at.pop(key, None)
        return at is None or not 0 <= ts - at <= ONE_FAILURE_S
    if kind in ("device.stop", "device.wipe"):
        _failed_at.pop(key, None)
        _starting.pop(key, None)
        held = _held.pop(key, None)               # a crash held by a start whose result never came: said now, not later
        if held:
            ts0, by, k0, link, detail = held
            record(path, by, k0, node, link, detail, ts=ts0)
    return True


def _start_over(path, node, failed):
    """A start's result came (or its mark expired): a crash held during it is dropped when the start failed (its failed
    line says it), else recorded now."""
    key = (path, node)
    _starting.pop(key, None)
    held = _held.pop(key, None)
    if held and not failed:
        ts, by, kind, link, detail = held
        record(path, by, kind, node, link, detail, ts=ts)


_word_lock = threading.Lock()        # observers run in the emitter's thread: many starts at once (review round 3)


def on_engine_event(path, ev):
    with _word_lock:
        _on_engine_event(path, ev)


def _on_engine_event(path, ev):
    try:
        op = ev.get("op") if isinstance(ev.get("op"), dict) else {}
        ts = ev.get("at", time.time() * 1000) / 1000
        for key in [k for k, began in _starting.items() if k[0] == path and ts - began > START_WINDOW_S]:
            _start_over(path, key[1], False)      # a start whose result never came: what it held is said
        if op.get("op") == "state" and op.get("state") in ("starting", "reloading"):     # a start under way, per device
            for n in op.get("nodes") or ([op["node"]] if op.get("node") is not None else []):
                first_word(path, "device.start", n, ts, "starting")
        found = translate(ev)
        for kind, node, link, detail in found:
            said = first_word(path, kind, node, ts, op.get("state"), (detail or {}).get("action") or op.get("action"))
            if said == "hold":
                _held[(path, node)] = (ts, ev.get("by") or "twinax", kind, link, detail)
            elif said:
                record(path, ev.get("by") or "twinax", kind, node, link, detail, ts=ts)
        # every result of a start or reload ends its mark, whatever kind it was translated to (unavailable has none)
        if op.get("op") == "state" and op.get("node") is not None and op.get("action") in ("start", "reload") \
                and op.get("state") not in ("starting", "reloading") and (path, op["node"]) in _starting:
            _start_over(path, op["node"], op.get("state") == "failed")
    except Exception:
        log.exception("Engine event not recorded")


# ------------------------------------------------------------------ route hook
def _link_of(body):
    return f"{body.get('node')}:{body.get('iface')}"


def route_event(method, path, body, user, result):
    """The event for a successful route call, or None."""
    if method != "POST" or not isinstance(body, dict):
        return None
    if path == "/link/state":
        return ("experiment.link_up" if body.get("up") else "experiment.link_down", body.get("node"), _link_of(body), {})
    if path == "/link/quality":
        keys = ("delay_ms", "jitter_ms", "loss_pct", "rate_kbit", "scope")
        return ("experiment.link_quality", body.get("node"), _link_of(body), {k: body[k] for k in keys if k in body})
    if path == "/link/hot":
        return ("link.rewire", body.get("node"), _link_of(body), {"network": body.get("network")})
    if path == "/workbook/run":          # the result is read after the devices are off, an exam's (final audit F-04)
        return ("experiment.checks", None, None, {k: result.get(k) for k in ("passed", "total")})
    action = {"/configsets/save": "save", "/configsets/apply": "apply", "/configs/save": "save",
              "/configs/restore": "apply"}.get(path)
    if action:
        return (f"experiment.config_{action}", None, None, {"name": body.get("name")})
    return None


def install_route_hook(handler_class=None):
    """Wrap the HTTP handler's route(): link controls live in core.route(), outside EXTRA_ROUTES."""
    cls = handler_class or getattr(core, "H", None)
    if cls is None or getattr(cls.route, "_events", False):
        return
    original = cls.route

    def route(self, m, path, q, body, user, cookie):
        result = original(self, m, path, q, body, user, cookie)
        try:
            found = route_event(m, path, body, user, result)
            if found and user.get("lab"):
                kind, node, link, detail = found
                record(os.path.normpath(core.LABS + user["lab"]), user.get("username"), kind, node, link, detail)
        except Exception:
            log.exception("Route event not recorded")
        return result

    route._events = True
    cls.route = route


# ------------------------------------------------------------------ resource alarms
_streak, _active = {}, {}      # (lab_id, node) -> consecutive samples above the line / the alarm detail while raised


def lab_caps(lab_id, node):
    """The CPU cap in percent of a device in an open lab, None where the lab does not say."""
    for obj in list(engine._labs.values()):
        try:
            root = obj.tree.getroot()
            if root.get("id") != lab_id:
                continue
            n = unl.view(obj.tree)["nodes"].get(int(node)) or {}
            return int(n.get("cpu") or 0) * 100 or None
        except Exception:
            continue
    return None


def observe_samples(rows, caps=lab_caps):
    """rows are history samples (ts, tenant, lab_id, node, cpu_pct, mem_mb, rx, tx, the device's own row); raise one alarm
    when a device stays above 90 % of its CPU or at its memory wall for 3 samples in a row, and one end when it drops back
    or disappears. A device uses its whole CPU while it boots, and a VM keeps every page it touched: neither is an alarm
    (12-21: every switch image raised "cpu+ram" on a normal start)."""
    seen = set()
    for ts, _tenant, lab_id, node, cpu, _mem, _rx, _tx, own in rows:
        key = (lab_id, int(node))
        seen.add(key)
        cpu_cap = caps(lab_id, node)
        mem, wall, up = own.get("wall_used_mb"), own.get("mem_max_mb"), own.get("up_s")
        booting = own.get("ready") is None and up is not None and up < BOOT_S
        over = []
        if cpu is not None and cpu_cap and cpu > ALARM_AT * cpu_cap and not booting:
            over.append("cpu")
        if mem is not None and wall and mem >= WALL_AT * wall:
            over.append("ram")
        detail = {"resource": "+".join(over), "cpu_pct": cpu, "cpu_cap_pct": cpu_cap, "mem_mb": mem, "ram_limit_mb": wall}
        if over:
            _streak[key] = _streak.get(key, 0) + 1
            if _streak[key] >= ALARM_SAMPLES and key not in _active:
                _active[key] = detail
                record(lab_id, "system", "alarm.start", node, None, detail, ts=ts)
        else:
            _end(key, ts)
    for key in [k for k in list(_streak) if k not in seen]:          # the device stopped or crashed meanwhile
        _end(key, rows[0][0] if rows else time.time())


def _end(key, ts):
    _streak.pop(key, None)
    if _active.pop(key, None) is not None:
        record(key[0], "system", "alarm.end", key[1], None, {}, ts=ts)


# ------------------------------------------------------------------ reading
def _where(lab_id, since=None, kind=None, node=None):
    sql, args = "lab_id = ?", [lab_id]
    if since is not None:
        sql += " AND ts >= ?"
        args.append(since)
    if kind:
        prefix = GROUPS.get(kind, kind)
        sql += " AND (kind = ? OR kind LIKE ? ESCAPE '\\')"
        args += [kind, prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"]
    if node is not None:
        sql += " AND node = ?"
        args.append(node)
    return sql, args


def _row(r):
    return {"ts": r[0], "lab_id": r[1], "user": r[2], "kind": r[3], "node": r[4], "link": r[5], "detail": json.loads(r[6])}


def read_events(path, lab_id, since=None, kind=None, node=None, limit=LIMIT):
    sql, args = _where(lab_id, since, kind, node)
    with database(path) as db:
        rows = db.execute(f"SELECT ts, lab_id, user, kind, node, link, detail_json FROM events WHERE {sql} "
                          "ORDER BY ts DESC, rowid DESC LIMIT ?", args + [limit]).fetchall()
    return [_row(r) for r in rows]


def export(path, lab_id, fmt):
    """The whole lab history, oldest first, as (content type, bytes)."""
    with database(path) as db:
        rows = [_row(r) for r in db.execute("SELECT ts, lab_id, user, kind, node, link, detail_json FROM events "
                                            "WHERE lab_id = ? ORDER BY ts, rowid", (lab_id,))]
    if fmt == "jsonl":
        return "application/x-ndjson", "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(COLUMNS)
    for r in rows:
        writer.writerow([r["ts"], r["lab_id"], r["user"], r["kind"], r["node"], r["link"], json.dumps(r["detail"], sort_keys=True)])
    return "text/csv; charset=utf-8", out.getvalue().encode()


def r_events(c):
    lab = core.need_lab(c.user)
    try:
        minutes = int(c.q["minutes"]) if c.q.get("minutes") else None
        node = int(c.q["node"]) if c.q.get("node") else None
        if (minutes is not None and minutes < 1) or (node is not None and node < 1):
            raise ValueError
    except ValueError:
        raise core.Fail(400, "minutes and node must be positive integers")
    since = time.time() - min(minutes, RETENTION // 60) * 60 if minutes else None
    return {"events": read_events(DB, core.lab_uuid(lab, c.cookie), since, c.q.get("kind") or None, node)}


def r_export(c):
    lab = core.need_lab(c.user)
    fmt = c.q.get("format", "csv")
    if fmt not in ("csv", "jsonl"):
        raise core.Fail(400, "format must be csv or jsonl")
    ctype, data = export(DB, core.lab_uuid(lab, c.cookie), fmt)
    c.handler.reply(200, raw=data, ctype=ctype, extra={"Content-Disposition": f'attachment; filename="events.{fmt}"'})
    return core.SENT


engine.observers.append(on_engine_event)
history.SAMPLE_HOOKS.append(lambda rows: observe_samples(rows))
core.EXTRA_ROUTES[("GET", "/events")] = r_events
core.EXTRA_ROUTES[("GET", "/events/export")] = r_export
install_route_hook()
threading.Thread(target=_worker, name="events", daemon=True).start()

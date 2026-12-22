"""Device usage history, sampled locally and retained for seven days."""
import logging, os, sqlite3, threading, time
from contextlib import contextmanager

import core

DB = os.path.join(core.DATA, "history.sqlite")
NET = "/sys/class/net"
RETENTION = 7 * 86400
SAMPLE_HOOKS = []         # fn(rows) after each round (the event history raises resource alarms from it)
log = logging.getLogger(__name__)


@contextmanager
def database(path):
    db = sqlite3.connect(path, timeout=10)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS history (
            ts REAL NOT NULL, tenant TEXT NOT NULL, lab_id TEXT NOT NULL, node INTEGER NOT NULL,
            cpu_pct REAL, mem_mb REAL, rx_bytes INTEGER NOT NULL, tx_bytes INTEGER NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS history_lookup ON history (lab_id, node, ts)")
        yield db
    finally:
        db.close()


def twinax_rows(now, net_dir=NET):
    """History rows of the devices twinax's builder runs: CPU and RAM from
    their machine's report, traffic from their taps when they are on this machine (core.parse_twinax_tap: the name with the
    lab in it, or the older one while this lab's device runs here). Last in each: the device's own row, for the sample hooks."""
    rows, mine = [], {}
    try:
        listed = [r for r in core.running_rows() if r.get("builder") == "twinax"]
    except Exception:
        return []
    if not listed:
        return []
    for name in os.listdir(net_dir):
        p = core.parse_twinax_tap(name)
        if p:
            mine.setdefault(p[1], []).append((p[0], name))
    for r in listed:
        rx = tx = 0
        for lab8, name in mine.get(r["node"], []):
            if lab8 != str(r["lab_id"])[:8].lower() and not (lab8 is None and core.twinax_unit_here(r["lab_id"], r["node"])):
                continue
            try:                                     # both or neither: a tap that goes mid-read (EINVAL, ENODEV, seen live
                with open(os.path.join(net_dir, name, "statistics", "rx_bytes")) as f:     # 12-09) lost the whole round
                    tap_rx = int(f.read())
                with open(os.path.join(net_dir, name, "statistics", "tx_bytes")) as f:
                    tap_tx = int(f.read())
            except (OSError, ValueError):
                continue
            rx, tx = rx + tap_rx, tx + tap_tx
        rows.append((now, "" if r["tenant"] is None else str(r["tenant"]), r["lab_id"], int(r["node"]), r.get("cpu_pct"), r.get("mem_mb"), rx, tx, r))
    return rows


def sample_round(path=DB, net_dir=NET, now=None, prune_before=None):
    now = time.time() if now is None else now
    rows = twinax_rows(now, net_dir)
    with database(path) as db, db:
        db.executemany("INSERT INTO history VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [r[:8] for r in rows])
        if prune_before is not None:
            db.execute("DELETE FROM history WHERE ts < ?", (prune_before,))
    for hook in SAMPLE_HOOKS:
        try:
            hook(rows)
        except Exception:
            log.exception("History sample hook failed")


def read_points(path, lab_id, node, since):
    with database(path) as db:
        rows = db.execute("""SELECT ts, cpu_pct, mem_mb, rx_bytes, tx_bytes, tenant FROM history
                             WHERE lab_id = ? AND node = ? AND ts >= ? ORDER BY ts, rowid""",
                          (lab_id, node, since)).fetchall()
    points, previous = [], None
    for ts, cpu, mem, rx, tx, tenant in rows:
        rx_bps = tx_bps = 0
        if previous and tenant == previous[3] and ts > previous[0]:
            elapsed = ts - previous[0]
            rx_bps = max(0, rx - previous[1]) * 8 / elapsed
            tx_bps = max(0, tx - previous[2]) * 8 / elapsed
        points.append([ts, cpu, mem, rx_bps, tx_bps])
        previous = (ts, rx, tx, tenant)
    if len(points) > 240:
        points = [points[i * (len(points) - 1) // 239] for i in range(240)]
    return points


def r_history(c):
    lab = core.need_lab(c.user)
    try:
        node = int(c.q.get("node", ""))
        minutes = int(c.q.get("minutes", "60"))
        if not 0 < node <= 2147483647 or minutes < 1:
            raise ValueError
    except (TypeError, ValueError):
        raise core.Fail(400, "node and minutes must be positive integers")
    lab_id = core.lab_uuid(lab, c.cookie)
    return {"node": node, "points": read_points(DB, lab_id, node, time.time() - min(minutes, 10080) * 60)}


def _worker():
    next_prune = 0
    while True:
        started = time.monotonic()
        try:
            due = started >= next_prune
            sample_round(prune_before=time.time() - RETENTION if due else None)
            if due:
                next_prune = started + 3600
        except Exception:
            log.exception("History sampling failed")
        time.sleep(max(0, 15 - (time.monotonic() - started)))


core.EXTRA_ROUTES[("GET", "/history")] = r_history
threading.Thread(target=_worker, name="history", daemon=True).start()

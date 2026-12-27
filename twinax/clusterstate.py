"""Cluster members, their health and the pooled capacity: pure logic, no networking (see cluster.py for that).

Health follows heartbeats (every 2 s) with hysteresis so a flaky link does not flap: 3 bad heartbeats in a row
degrade a member, 5 good ones recover it. Silence moves a member to unreachable (30 s), then offline (90 s).
sleeping / rebooting / powered_off are announced by the member itself; draining is set by an admin and kept.
Design: the cluster spec of 2026-11-21, section 5.2."""
import contextlib, json, logging, os, shutil, sqlite3, tempfile, threading, time
from dataclasses import dataclass, field, asdict

STATES = ("healthy", "degraded", "unreachable", "offline", "sleeping", "rebooting", "powered_off", "draining")
COUNTED = ("healthy", "degraded")                 # the pool counts only what can take devices now
ANSWERS = COUNTED + ("draining",)                 # takes no new device, and still runs and reports what it has
BAD_RTT_MS, BAD_LOSS_PCT = 150, 2.0
DEGRADE_AFTER, RECOVER_AFTER = 3, 5
UNREACHABLE_S, OFFLINE_S = 30, 90
REBOOT_WAIT_S = 600                                  # a member that said "rebooting" is expected back within this
SKEW_FLAG_S = 2.0


@dataclass
class Member:
    id: str
    name: str
    addr: str
    state: str = "healthy"
    caps: dict = field(default_factory=dict)
    res: dict = field(default_factory=dict)
    last_seen: float = 0.0
    latency_ms: float = 0.0
    loss_pct: float = 0.0
    seq: int = 0
    skew_s: float = 0.0
    skew_flag: bool = False
    bad: int = 0
    good: int = 0
    joined: float = 0.0
    boot: str = ""                       # the agent process's random id: a new one restarts the seq count
    fp: str = ""                         # sha256 of the agent's own certificate, pinned when it was paired
    addrs: list = field(default_factory=list)   # the IPv4 addresses the agent says it has (never shown in the UI)
    dial: str = ""                       # the address this server reaches it on when the typed one does not answer ("" = the typed one)
    via: str = ""                        # this server's address as that member reaches it (the route's source)
    host_boot: str = ""                  # this server's own agent: the boot id of this machine when it was last heard
    drained: bool = False                # an admin's Drain: kept across silence, sleep and reboot until turned off (audit M-33)




def _member(row):
    """A stored row as a Member; fields this version does not know are dropped (audit M-54: after a rollback, a row written
    by a newer version raised on every read and every member stopped answering)."""
    known = {f for f in Member.__dataclass_fields__}
    m = Member(**{k: v for k, v in row.items() if k in known})
    if m.state == "draining":                # a row from before the flag: its drain is the flag now
        m.drained = True
    return m
def on_heartbeat(m, hb, now):
    """Apply one heartbeat; returns the (possibly new) state. Late or repeated heartbeats (seq not newer) change nothing."""
    seq = int(hb.get("seq") or 0)
    if hb.get("boot") and hb["boot"] != m.boot:              # agent restarted (or machine rebooted): its seq starts over
        m.boot, m.seq = str(hb["boot"]), 0
    if seq <= m.seq:
        return m.state
    m.seq, m.last_seen = seq, now
    m.latency_ms = float(hb.get("rtt_ms") or 0.0)
    m.loss_pct = float(hb.get("loss_pct") or 0.0)
    if hb.get("res"):
        m.res = dict(hb["res"])
    if hb.get("caps"):
        m.caps = dict(hb["caps"])
    if hb.get("ts") is not None:
        m.skew_s = round(float(hb["ts"]) - now, 3)
        m.skew_flag = abs(m.skew_s) > SKEW_FLAG_S
    bad = m.latency_ms > BAD_RTT_MS or m.loss_pct > BAD_LOSS_PCT
    if bad:
        m.bad, m.good = m.bad + 1, 0
    else:
        m.good, m.bad = m.good + 1, 0
    if m.state == "draining":
        return m.state
    if m.state not in ("healthy", "degraded"):          # back from silence, sleep, reboot or power-off
        m.state = "degraded" if bad else "healthy"
    elif m.state == "healthy" and m.bad >= DEGRADE_AFTER:
        m.state = "degraded"
    elif m.state == "degraded" and m.good >= RECOVER_AFTER:
        m.state = "healthy"
    if m.drained:                                       # a drained machine that answers again is still drained (decision D-10)
        m.state = "draining"
    return m.state


def tick(store, now):
    """Silence timeouts. Returns [(id, old, new)] for every member whose state changed."""
    out = []
    for m in store.all():
        quiet = now - m.last_seen
        if m.state == "rebooting":                      # it said it comes back: when it does not, it is simply off
            new = "offline" if quiet >= REBOOT_WAIT_S else m.state
        elif m.state not in ("healthy", "degraded", "draining", "unreachable"):
            continue
        else:
            new = "offline" if quiet >= OFFLINE_S else "unreachable" if quiet >= UNREACHABLE_S else m.state
        if new != m.state:
            out.append((m.id, m.state, new))
            m.state, m.bad, m.good = new, 0, 0
            store.upsert(m)
    return out


def pool(members):
    """One platform: the sum of every member that can take devices now; swap kept apart (never counted as RAM)."""
    p = {"ram_mb": 0, "ram_free_mb": 0, "vcpu": 0, "disk_gb": 0, "disk_free_gb": 0, "swap_mb": 0, "members": {"counted": 0, "excluded": 0}}
    for m in members:
        if (m.caps or {}).get("agent_port"):            # the agent beside the master: the master's host, already counted
            continue
        if m.state not in COUNTED:
            p["members"]["excluded"] += 1
            continue
        p["members"]["counted"] += 1
        c, r = m.caps or {}, m.res or {}
        p["ram_mb"] += int(c.get("ram_mb") or 0)
        p["ram_free_mb"] += int(r.get("ram_free_mb") or 0)
        p["vcpu"] += int(c.get("cpus") or 0)
        p["disk_gb"] += int(c.get("disk_gb") or 0)
        p["disk_free_gb"] += int(r.get("disk_free_gb") or 0)
        p["swap_mb"] += int(c.get("swap_mb") or 0)
    return p


class Store:
    """Members in SQLite, one JSON row each, so a master restart keeps identities and state. A plain journal, not WAL: WAL
    makes a file to READ too, so a full disk kept the whole service from starting (final audit, Duet A-101)."""

    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        self.known, self.unsaved = None, {}          # {id: json} as last read or written; rows a full disk did not take yet
        self.copy = path + ".copy"
        try:
            self._open()
        except sqlite3.OperationalError as e:        # the disk or its rights, not the file
            self.known = self._read_aside()
            if self.known is None:
                raise
            logging.getLogger("cluster").error("the member table cannot be opened where it is (%s): its rows are kept in memory, "
                                               "changes are written once the disk has room", e)
        except sqlite3.DatabaseError as e:           # cut or zeroed by a power loss: the service did not start any more (Duet A-104)
            aside = f"{path}.broken-{int(time.time())}"
            os.replace(path, aside)
            with contextlib.suppress(OSError):
                os.remove(path + "-journal")
            logging.getLogger("cluster").error("the member table could not be read (%s): kept as %s, its copy is used", e, aside)
            self._open()
        self._keep()

    def _open(self):
        """The table, made when there is none: with the rows of its copy, so a table deleted by hand or set aside loses no
        member (this server's own agent under a new id was refused every disk it had)."""
        new = not os.path.exists(self.path) or not os.path.getsize(self.path)
        with self._db() as db:
            with contextlib.suppress(sqlite3.OperationalError):       # a table of before, in use elsewhere: at the next start
                db.execute("PRAGMA journal_mode=DELETE")
            db.execute("CREATE TABLE IF NOT EXISTS members (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("SELECT id, data FROM members").fetchall()     # every page of it is read once: a damaged one says so here
            if new:
                with contextlib.suppress(OSError, ValueError, AttributeError):
                    with open(self.copy, encoding="utf-8") as f:
                        rows = [(k, v) for k, v in json.load(f).items() if isinstance(v, str) and _member(json.loads(v))]
                    db.executemany("INSERT INTO members (id, data) VALUES (?, ?)", rows)

    def _read_aside(self):
        """The rows read from a copy in memory, or None. A table of before 0.5.11 (WAL) needs room even to be read: on a full
        disk the service did not start after the update (Duet V-3)."""
        try:
            with tempfile.TemporaryDirectory(dir="/dev/shm") as d:            # 0700: the rows hold the members' keys
                for end in ("", "-wal", "-journal"):
                    if os.path.exists(self.path + end):
                        shutil.copyfile(self.path + end, os.path.join(d, "t" + end))
                with contextlib.closing(sqlite3.connect(os.path.join(d, "t"))) as db:
                    return dict(db.execute("SELECT id, data FROM members ORDER BY id").fetchall())
        except (OSError, sqlite3.Error):
            return None

    def _keep(self):
        """The copy beside the table: written when a member comes, goes or changes state, not at each heartbeat."""
        try:
            with open(self.copy + ".new", "w", encoding="utf-8") as f:
                json.dump(self._rows(), f)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(self.copy + ".new", 0o600)
            os.replace(self.copy + ".new", self.copy)
        except (OSError, sqlite3.Error) as e:
            logging.getLogger("cluster").warning("the copy of the member table was not written: %s", e)

    @contextlib.contextmanager
    def _db(self):
        """One connection per call, committed then CLOSED (a connection used as a context manager only commits and keeps the file open:
        3 to 4 descriptors per store were left until the garbage collector ran; under a 1024-file limit the unit suite ran
        out of them, 12-04)."""
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def _rows(self):
        """{id: json}, under the lock. SQLite makes files to read too, so a full disk refuses reads: then the rows as last
        known (final audit A-07: every heartbeat failed, and the members stopped their devices after 10 minutes)."""
        try:
            with self._db() as db:
                self.known = dict(db.execute("SELECT id, data FROM members ORDER BY id").fetchall())
        except sqlite3.OperationalError:
            if self.known is None:
                raise
        return {**self.known, **self.unsaved}

    def get(self, mid):
        with self.lock:
            row = self._rows().get(mid)
        return _member(json.loads(row)) if row else None

    def all(self):
        with self.lock:
            rows = self._rows()
        return [_member(json.loads(rows[k])) for k in sorted(rows)]

    def upsert(self, m, must=True):
        """`must` False (a heartbeat): a row the disk does not take is kept in memory and counts, until one is taken."""
        row = json.dumps(asdict(m))
        with self.lock:
            try:
                with self._db() as db:
                    db.execute("INSERT INTO members (id, data) VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET data = excluded.data", (m.id, row))
            except sqlite3.OperationalError as e:
                if must or self.known is None:
                    raise
                if m.id not in self.unsaved:
                    logging.getLogger("cluster").error("the state of %s is kept in memory only, the disk did not take it: %s", m.id, e)
                self.unsaved[m.id] = row
                return
            self.unsaved.pop(m.id, None)
            if self.known is not None:
                self.known[m.id] = row
            if must:
                self._keep()

    def remove(self, mid):
        with self.lock:
            with self._db() as db:
                db.execute("DELETE FROM members WHERE id = ?", (mid,))
            self.unsaved.pop(mid, None)
            (self.known or {}).pop(mid, None)
            self._keep()

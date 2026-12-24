"""The console port of every device, handed out by the master and kept while the device exists (A2; owner 12-20, 12-23).

Before: a port was 32768 + 128 x user + node, so one user's two labs with the same device number could not run together,
and node numbers stopped at 127. Now each (lab, node) gets a port of its own at its first start, kept in one small file:
the old number when nobody holds it (no address anyone saved changes), else the next free one above every user's block.
What must be unique on the machine a device runs on (its serial and multi-part loopback ends, its MACs) is made from this
port (twinaxnames.pair), so it is unique too. A running device already carries its port in its record, so agents need
nothing new; a running device's port is adopted here, so a start never takes a port in use.
"""
import logging, threading
import twinaxnames
import placement                      # save_json/load_json_state: a state file a power cut leaves whole

log = logging.getLogger("engine")
LOW = twinaxnames.console_port(0, 0)  # 32768
WEB_GAP = 10000                       # a device's web access is its console port + 10000 (web.py)
POOL = 2048                           # the ports above every user's block that machines keep away from outgoing connections
                                      # before any is handed out (core.console_span): live 12-23, a port handed out just above the
                                      # kept span was already a connection's, and the device could not start
PATH = "/var/lib/twinax/data/console-ports.json"
_lock = threading.Lock()              # the master is one process and the only writer: every read and hand-out under it
_table = None                         # {"<lab>/<node>": port}: read from the file once, then kept here (review: an mtime
                                      # cache could keep a table older than a write made in the same clock tick)


def _key(lab, node):
    return f"{lab}/{int(node)}"


def _load():
    m, broken = placement.load_json_state(PATH)
    if broken:                        # the running devices are adopted again below; a stopped one may get a new port
        log.error("console ports: %s; ports are handed out again, running devices keep theirs", broken)
    return {k: int(p) for k, p in (m.get("ports") or {}).items() if str(p).isdigit()}


def _get():
    """The table (call with _lock held): the file at the first use, after that what this process wrote."""
    global _table
    if _table is None:
        _table = _load()
    return _table


def of(lab, node):
    """The port kept for this device, or None (never started since ports were kept)."""
    with _lock:
        return _get().get(_key(lab, node))


def take(lab, node, tenant, top_tenant, busy=(), gone=lambda lab, node: False):
    """The port of device `node` of lab `lab` started by user `tenant`: its kept one, else the old number when free,
    else the first free port above every user's block (users 0..top_tenant), else any free one. `busy`: [(port, lab,
    node)] of every device a machine is asked to run now, or a callable giving it (read here, under the lock: a list read
    before another start handed a port out would be stale). Those are adopted and never handed to another, even when
    their lab is gone. `gone(lab, node)`: True when that device no longer exists (its port may be given again).
    -> port; ValueError when none is free."""
    global _table
    node = int(node)
    with _lock:
        m = dict(_get())
        changed = False
        running = list(busy() if callable(busy) else busy)
        held_now = {int(p) for p, _, _ in running}
        for port, blab, bnode in running:                     # a running device's port is its own, whatever the file says
            k = _key(blab, bnode)
            if m.get(k) != int(port) and int(port) >= LOW:
                for other in [o for o, p in m.items() if p == int(port) and o != k]:
                    del m[other]                              # a stopped device kept it: it gets another at its next start
                m[k], changed = int(port), True
        k = _key(lab, node)
        if k not in m:
            held = {p: o for o, p in m.items()}
            free = lambda p: p not in held_now and (p not in held or _drop(m, held, p, gone))
            want = twinaxnames.console_port(tenant, node) if tenant is not None and 0 <= node <= 127 and \
                0 <= int(tenant) <= twinaxnames.MAX_TENANT else None
            above = twinaxnames.console_port(int(top_tenant) + 1, 0)
            # above every user's block first, below LOW + WEB_GAP so its web port is free too; then the rest
            # shortcut: past 10000 devices with a port, a web port may meet a console port; a free-port pool per use then
            order = [want] if want else []
            order += [*range(above, LOW + WEB_GAP), *range(LOW, min(above, LOW + WEB_GAP)), *range(max(above, LOW + WEB_GAP), 65536)]
            port = next((p for p in order if free(p)), None)
            if port is None:
                raise ValueError("no console port is free on this server: delete labs nobody uses")
            m[k], changed = port, True
        if changed:
            try:
                placement.save_json(PATH, {"ports": m})
            except OSError as e:                              # never handed out unwritten: a restart would give it twice
                raise ValueError(f"the console ports could not be written ({e.strerror or e})")
            _table = m                                        # what the file now holds
        return m[k]


def _drop(m, held, port, gone):
    """A port kept for a device that no longer exists is free: its entry goes. -> True when it was dropped."""
    lab, _, node = held[port].rpartition("/")
    try:
        dead = bool(gone(lab, int(node)))
    except Exception:                                         # cannot be read now: it stays held
        dead = False
    if dead:
        del m[held.pop(port)]
    return dead


def highest():
    """The highest port kept, or None (console_span covers it: the members keep it away from outgoing connections)."""
    try:
        with _lock:
            return max(_get().values(), default=None)
    except Exception:
        return None

"""Cluster control on the master: adding a member by its IP, member heartbeats over mutual TLS, health timeouts, and the
/manage/cluster API for the Cluster page. Health rules and the pool live in clusterstate.py.

Adding: the admin types a satellite's IP; this server dials the agent there (agent/pairing.py), pins its certificate and
hands it a certificate of its own (CN = member id) plus the address to dial back: the source address `ip route get`
picks toward the satellite, so nobody chooses one. Every later call needs that client certificate; the member's address
is the one that was typed. Port 8491 on every address.
Design: the cluster spec of 2026-11-21, sections 5.1, 5.2, 5.12."""
import contextlib, errno, hashlib, http.client, ipaddress, json, logging, os, re, shutil, socket, ssl, subprocess, sys, threading, time, urllib.parse, uuid
import durable                  # its renames reach the disk whole, also run on its own (LF-12)
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
import clusterspec
import imagepaths
import iolicence
import clusterstate as cs
import mover as mover_mod
import outside
import pairing
import pki
import placement as placement_mod
import supervisor
import syncstore

PORT = 8491
SILENT = "check the address, that the machine is on, and that its firewall lets TCP 8491 in"
MAX_SKEW_S = 300
TICK_S = 2                                              # health check interval: silence is noticed at most this late
FIRST_BEAT_WAIT_S = 8                                 # after pairing: how long to wait for the satellite's first heartbeat
SRC_TTL_S, RECHECK_S = 30, 10
MASTER_NAME = "twinax-master"                            # CN of this server's own certificate
START_WAIT_S, STOP_WAIT_S, POLL_S = 120, 30, 0.05      # a start restarts its clock while an image copy moves forward
DISK_STEP, DISK_WAIT_S = "getting its disk ready", 1800     # ...and, bounded, while its machine says this (launcher._step): the
                                                        # first unpack of a container's image counts no bytes (A-N4)
WAIT_HOLD_S = 25                                        # how long a member's held request is kept before it is answered unchanged
HANDSHAKE_S = 10                                        # a client must finish its TLS handshake within this (in its own thread)
CLONE_QUIET_S = 6.0                                     # a second agent process of one member while the first beats this recently: a clone (M-35)
CLONE_FORGET_S = 60.0                                   # a clone not heard for this long is forgotten (its address served again)
CLONE_NOTE = "Two machines answer as this member: the second one is refused. Turn it off, or pair it as a member of its own."
REQ_IDLE_S = 60                                         # a member socket silent this long is dropped. Without it a dead MPTCP socket
                                                        # spins a core: it answers reads with ENOTCONN, OpenSSL retries that forever
BRIEF_S = 30                                            # ran there less than this: it ended as it started (_ended_as_started)
STOP_CAPS = ("every_disk_at_stop", "every_file_at_stop")   # what an agent sends at a stop: every disk / every device's files (F4)
LABS_EVERY_S, LAB_GRACE_S = 10, 600
TOLD_FRESH_S = 2.0                                       # a fetch this soon after a held answer with a new wish is that wish's                    # how often the lab list is re-read; how long a vanished lab stays in it
GOING = {"sleep": "sleeping", "reboot": "rebooting", "poweroff": "powered_off"}   # a member's own word (its sleep hook / shutdown unit)
HOLD_DIR = "/run/twinax-master"                           # this server's own sleep hook / shutdown unit leave a file here: sleeping | down
LOCAL_AGENT_PORT = 8492                                 # the twinax-agent beside this server (twinax-master package)
RELISTED_S = 60                                         # a list read this long after a delete is none from before it (core.lab_paths keeps one 30 s)
GONE_KEEP_S = 7 * 86400                                 # agent/launcher.py GONE_KEEP_S (a test keeps them equal)
REPORT_STATES = ("starting", "running", "stopping", "stopped", "failed")

_VERSIONED_PC = re.compile(r"pc(-q35|-i440fx)?-\d[\w.]*")


def saved_machine(options):
    """The versioned PC machine type a device's saved options ask for by name (`-machine type=pc-q35-2.4`, `-M pc-1.0`),
    or None: none named, or an alias (`pc`, `q35`) whose meaning is the QEMU's own to choose."""
    toks = str(options or "").split()
    for i, t in enumerate(toks[:-1]):
        if t in ("-machine", "-M"):
            first = toks[i + 1].split(",")[0]
            name = first[5:] if first.startswith("type=") else first if "=" not in first else \
                next((p[5:] for p in toks[i + 1].split(",") if p.startswith("type=")), "")
            return name if _VERSIONED_PC.fullmatch(name) else None
    return None

class MemberRemoved(LookupError):
    """This server removed that member itself: its 410 says so ({"removed": true}), and only that makes an agent clean up
    (review 6, item 9: a master older than this one answered 410 to any id it did not know)."""


RUNNING_STATES = ("starting", "running", "stopping")   # the device may hold RAM and its console port on the member
USABLE = ("healthy", "degraded")                       # members that can take a start
STOPPABLE = USABLE + ("draining",)                     # members that still answer a stop
ADDONS = imagepaths.LEGACY    # the older image folder, read while it is there (imagepaths keeps the one rule)
IMAGE_KINDS = ("qemu", "twinaxqemu", "iol", "ctr", "dynamips", "firmware", "agentpkg")   # iol: <addons>/iol/bin (images + the user's licence file) and <addons>/iol/lib;
# firmware: the Windows driver disk; agentpkg: the members' update (L6g)
TWINAX_QEMU_DIR = "/opt/twinax-qemu-build/dist"      # <dir>/enabled.json = {"version","file"} turns the cluster-wide QEMU on; <dir>/twinaxqemu/<version>/<file> is served
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
log = logging.getLogger("cluster")                        # the cluster's lines reach the service log, like the engine's: the root
if not log.handlers:                                      # logger only passes warnings, so "why a device was stopped" was written
    log.addHandler(logging.StreamHandler())               # at info and never seen (the missed start of 2026-11-25)
    log.setLevel(logging.INFO)
    log.propagate = False


def _qemu_img(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def route_src(ip, run=subprocess.run):
    """(source address this server uses toward `ip`, is `ip` one of this server's own). (None, False) = no route."""
    try:
        r = run(["ip", "-4", "-o", "route", "get", ip], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None, False
    if r.returncode != 0:
        return None, False
    f = r.stdout.split()
    return (f[f.index("src") + 1] if "src" in f else None), f[:1] == ["local"]


PROMPT = re.compile(r"(login:|[Pp]assword:|[>#$%\]] ?)\s*$")      # same test as core.node_ready on the master


def _tcp_open(host, port):
    try:
        socket.create_connection((host, port), timeout=3).close()
        return True
    except OSError:
        return False


def remote_console_io(host, port, wait=2.5, look=None):
    """Press Enter on a device's telnet console on a member and return what it printed (like core.console_io, remote).
    `look` ((lab, node): its recorder serves that port): what the screen shows is read first, and a question or a half-typed
    line there is returned as it is: Enter would answer it (a check of readiness confirmed someone's `reload`: D2-07)."""
    def read(seconds):
        buf, end = b"", time.time() + seconds
        while time.time() < end:
            try:
                chunk = s.recv(65535)
                if not chunk:
                    break
                buf += chunk
            except socket.timeout:
                pass
        text = re.sub(rb"\xff[\xfb-\xfe].", b"", buf).decode(errors="replace")
        return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07", "", text).replace("\r", "")
    s = socket.create_connection((host, port), timeout=3)
    try:
        if look:
            import cfgrunner, conrecm  # noqa: F401  (cfgrunner.screen takes it as loaded)
            asks = cfgrunner.unanswered(cfgrunner.screen((host, port), *look))
            if asks:
                return asks
        s.settimeout(0.5)
        s.sendall(b"\r")
        return read(wait)
    finally:
        s.close()


SAVE_AGAIN_S = 2               # how often a list the disk did not take is tried again


class Desired:
    """What every member should run: {member: {"v": n, "devices": [entry], "wipe": [{lab, node}]}}, on disk so a master
    restart keeps it. `v` grows on every change (never repeats, even if the file is lost); the agent compares it."""

    def __init__(self, path, now=time.time):
        self.path, self.now, self.lock = path, now, threading.Lock()
        self.unsaved = self.retry = None                        # the disk did not take the last change (full); the timer that tries again
        self.gen, self.changed = 0, threading.Condition()       # every commit: gen + 1 and whoever holds a member's /wait is woken
        # a torn file: its previous copy, never "nothing wanted" (M-06). Both unreadable: fail-stop (D-1, lead 12-04): no list
        # is served (`/desired` and `/wait` refuse, the heartbeat names no version, so members keep what they run), nothing
        # is written, and a start on this server is refused; a person repairs the file. Lab views still answer.
        self.data, self.broken = placement_mod.load_json_state(path)
        if self.broken:
            log.error("the list of what members run cannot be read (%s): members keep what they run, changes are refused "
                      "until a good copy is put in place and the service restarted", self.broken)

    def _ok(self):
        if self.broken:
            raise RuntimeError("the list of what cluster members run cannot be read (" + self.broken + "): nothing is "
                               "changed until a person repairs it")

    def _m(self, mid):
        self._ok()                                              # every change goes through here first (fail-stop, D-1)
        return self.data.setdefault(mid, {"v": 0, "devices": [], "wipe": []})

    def _save(self):
        """A full disk refuses no verb: the change counts in memory (the agents read it there) and is written once the disk
        takes it, as wanted.Store does. Stop and Wipe were carried out and said "failed" (Duet V-4)."""
        self._ok()                                              # never writes a near-empty list over an unreadable one
        try:
            placement_mod.save_json(self.path, self.data)
            self.unsaved = None
        except OSError as e:
            if self.unsaved is None:
                log.error("the list of what members run is kept in memory only, the disk did not take it: %s", e)
            self.unsaved = e
            if self.retry is None:
                self.retry = threading.Timer(SAVE_AGAIN_S, self.save_again)
                self.retry.daemon = True
                self.retry.start()

    def save_again(self):
        with self.lock:
            self.retry = None
            if self.unsaved is not None:
                self._save()

    def _commit(self, mid):
        self.data[mid]["v"] = max(self.data[mid]["v"] + 1, int(self.now()))
        self._save()
        with self.changed:                                      # (waiters look at `gen` only, never take `lock`: no lock order to get wrong)
            self.gen += 1
            self.changed.notify_all()

    def version(self, mid):
        if self.broken:
            return None                                         # the heartbeat names no version: members do not fetch
        with self.lock:
            return int((self.data.get(mid) or {}).get("v") or 0)

    def get(self, mid):
        with self.lock:
            m = json.loads(json.dumps(self.data.get(mid) or {"v": 0, "devices": [], "wipe": []}))
        out = {"v": m["v"], "devices": m["devices"], "wipe": m["wipe"]}
        if m.get("migrations"):
            out["migrations"] = m["migrations"]                 # only while a live move involves this member
        return out

    def migrations(self, mid):
        with self.lock:
            return json.loads(json.dumps((self.data.get(mid) or {}).get("migrations") or []))

    def set_migration(self, mid, entry):
        """A live move this member takes part in (agent/migrate.py): added or replaced by its id."""
        with self.lock:
            m = self._m(mid)
            m["migrations"] = [x for x in m.get("migrations") or [] if x["id"] != entry["id"]] + [entry]
            self._commit(mid)

    def clear_migration(self, mid, mig_id):
        with self.lock:
            m = self._m(mid)
            left = [x for x in m.get("migrations") or [] if x["id"] != mig_id]
            if len(left) != len(m.get("migrations") or []):
                if left:
                    m["migrations"] = left
                else:
                    m.pop("migrations", None)
                self._commit(mid)

    def put(self, mid, entry):
        """Add or replace one device. A wipe of it still pending there is never dropped by the start: it becomes the entry's
        `wipe_first` mark (the first version that carries it), the agent deletes the device's old folder before the start
        and confirms (`wiped`), and only then the mark goes. True when anything changed."""
        key = (entry["lab"], int(entry["node"]))
        with self.lock:
            m = self._m(mid)
            old = next((e for e in m["devices"] if (e["lab"], int(e["node"])) == key), None)
            entry = {k: v for k, v in entry.items() if k != "wipe_first"}
            mark = (old or {}).get("wipe_first") or (m["v"] + 1 if any((w["lab"], int(w["node"])) == key for w in m["wipe"]) else None)
            if mark:
                entry["wipe_first"] = mark
            devices = [e for e in m["devices"] if (e["lab"], int(e["node"])) != key] + [entry]
            devices.sort(key=lambda e: (e["lab"], int(e["node"])))
            wipe = [w for w in m["wipe"] if (w["lab"], int(w["node"])) != key]
            if devices == m["devices"] and wipe == m["wipe"]:
                return False
            m["devices"], m["wipe"] = devices, wipe
            if old is None:                                     # nothing has shown it there yet (unseen)
                m["unseen"] = [x for x in m.get("unseen") or [] if tuple(x) != key] + [list(key)]
                m["seen_at"] = [x for x in m.get("seen_at") or [] if (x[0], int(x[1])) != key]
            self._commit(mid)
            return True

    def unseen(self, mid, lab, node):
        """It was put on this member's list and no report has shown it there since: it never ran there under that start.
        Kept with the list, so a restart of this server does not turn such a machine into the holder of its newest disk."""
        with self.lock:
            return [lab, int(node)] in ((self.data.get(mid) or {}).get("unseen") or [])

    def seen_at(self, mid, lab, node):
        """When a report first showed this device running on `mid` under its present start; None when not known."""
        with self.lock:
            try:
                return next((float(x[2]) for x in (self.data.get(mid) or {}).get("seen_at") or []
                             if x[0] == lab and int(x[1]) == int(node)), None)
            except (TypeError, ValueError, IndexError, KeyError):    # a row this service never wrote: not known
                return None

    def seen(self, mid, keys):
        """The member's report shows these devices ([(lab, node)]). Written without a new version: nothing changed for it."""
        with self.lock:
            m = self.data.get(mid) or {}
            left = [x for x in m.get("unseen") or [] if tuple(x) not in keys]
            if len(left) != len(m.get("unseen") or []):
                first = {tuple(x) for x in m["unseen"]} - {tuple(x) for x in left}
                m["unseen"] = left
                # when this start first ran there: a stop elsewhere before it is older than what it holds (final list 44)
                m["seen_at"] = [x for x in m.get("seen_at") or [] if (x[0], int(x[1])) not in first] + [[l, int(n), self.now()] for l, n in sorted(first)]
                self._save()

    def change(self, mid, lab, node, fn):
        """Replace an existing device entry by fn(entry), under the lock; never adds one (a device a stop or a crash has
        just taken off the list must not come back by a late change). -> True when it was there."""
        key = (lab, int(node))
        with self.lock:
            m = self._m(mid)
            for i, e in enumerate(m["devices"]):
                if (e["lab"], int(e["node"])) == key:
                    new = fn(dict(e))
                    if new != e:
                        m["devices"][i] = new
                        self._commit(mid)
                    return True
            return False

    def has(self, mid, lab, node):
        with self.lock:
            return any(e["lab"] == lab and int(e["node"]) == int(node) for e in (self.data.get(mid) or {}).get("devices") or [])

    def remove(self, mid, lab, node, wipe=False, full=(), record=True):
        """Take a device off member `mid`'s list. `wipe`: its disk there goes too. A device that leaves with its disk kept
        is recorded as kept there (`kept`: a later wipe of it asks that member only); one whose `wipe_first` mark was never
        confirmed gets that wipe back on the list (a start that did not happen never drops a wipe). `full`: what its agent
        sends at a stop (STOP_CAPS it had then), kept with the stop: a copy older than the stop is stale only from such an agent.
        `record=False`: it ended there as it started, so that member holds nothing newer: the kept table stays as it was."""
        key = (lab, int(node))
        with self.lock:
            m = self._m(mid)
            gone = [e for e in m["devices"] if (e["lab"], int(e["node"])) == key]
            devices = [e for e in m["devices"] if (e["lab"], int(e["node"])) != key]
            w = list(m["wipe"])
            wipe = wipe or any(e.get("wipe_first") for e in gone)
            if wipe and key not in [(x["lab"], int(x["node"])) for x in w]:
                w.append({"lab": lab, "node": int(node)})
            kept = list(m.get("kept") or [])
            if wipe:
                kept = [x for x in kept if (x["lab"], int(x["node"])) != key]      # the wipe list takes over
            elif gone and record:                               # when it stopped: a copy older than this is not its newest state
                kept = [x for x in kept if (x["lab"], int(x["node"])) != key] + [{"lab": lab, "node": int(node), "at": self.now(),
                                                                                  "full": sorted(full), "name": gone[0].get("name"),
                                                                                  "type": gone[0].get("type")}]
            if devices == m["devices"] and w == m["wipe"]:
                return False
            m["devices"], m["wipe"] = devices, w
            if m.get("unseen"):
                m["unseen"] = [x for x in m["unseen"] if tuple(x) != key]
            if m.get("seen_at"):
                m["seen_at"] = [x for x in m["seen_at"] if (x[0], int(x[1])) != key]
            if kept or m.get("kept"):
                m["kept"] = kept
            self._commit(mid)
            return True

    def wiped(self, mid, pairs, v=None):
        """The member says these wipes are done ([(lab, node)]): they leave its list, which otherwise only ever grew (454
        entries on one member after a day of test labs, each looked at by its agent every 2 s). A device's `wipe_first`
        mark goes too, when the report (`v`, the version it answers) is from a version that carries that mark: an older
        report never confirms a newer mark. -> how many left."""
        done = {(str(l), int(n)) for l, n in pairs}
        with self.lock:
            m = self.data.get(mid)
            if not m:
                return 0
            left = [w for w in m["wipe"] if (w["lab"], int(w["node"])) not in done]
            n = len(m["wipe"]) - len(left)
            marks = 0
            for e in m["devices"]:
                if (e["lab"], int(e["node"])) in done and e.get("wipe_first") and isinstance(v, int) and v >= int(e["wipe_first"]):
                    del e["wipe_first"]
                    marks += 1
            kept = [x for x in m.get("kept") or [] if (x["lab"], int(x["node"])) not in done]
            if n or marks or len(kept) != len(m.get("kept") or []):
                m["wipe"] = left
                if "kept" in m:
                    m["kept"] = kept
                self._commit(mid)
            return n

    def keepers(self, lab, node):
        """The members that may keep this device's disk: it stopped there (`kept`), a wipe of it is pending there, or it is
        on their list."""
        key = (lab, int(node))
        with self.lock:
            return sorted(mid for mid, m in self.data.items()
                          if any((x["lab"], int(x["node"])) == key for x in (m.get("kept") or []) + m["wipe"] + m["devices"]))

    def kept_on(self, lab, node):
        """{member: when it stopped there (0 = recorded before that was noted)} for the members this device stopped on with
        its disk kept (not a pending wipe: that disk is going)."""
        key = (lab, int(node))
        with self.lock:
            return {mid: float(x.get("at") or 0) for mid, m in self.data.items() for x in m.get("kept") or []
                    if (x["lab"], int(x["node"])) == key}

    def kept_rows(self, mid):
        with self.lock:
            return [dict(x) for x in (self.data.get(mid) or {}).get("kept") or []]

    def forget_kept(self, mid, lab, node):
        """Member `mid` no longer counts as holding this device's newest disk: the user moved it away from that machine
        while it did not answer, told it starts from the server's copy (audit 12-13, A2-02). The disk there is kept (no
        wipe); it is stopped when that machine is back. -> True when a row went."""
        key = (lab, int(node))
        with self.lock:
            m = self.data.get(mid)
            if not m or not any((x["lab"], int(x["node"])) == key for x in m.get("kept") or []):
                return False
            m["kept"] = [x for x in m["kept"] if (x["lab"], int(x["node"])) != key]
            self._commit(mid)
            return True

    def kept_full(self, lab, node):
        """{member: the STOP_CAPS its agent had when this device stopped there} (none for a stop recorded before that)."""
        key = (lab, int(node))
        with self.lock:
            return {mid: set(x.get("full") or ()) for mid, m in self.data.items() for x in m.get("kept") or []
                    if (x["lab"], int(x["node"])) == key}

    def held_of(self, lab):
        """{(member, node)}: the members that keep a disk of this lab's stopped devices (kept, or a wipe pending)."""
        with self.lock:
            return {(mid, int(x["node"])) for mid, m in self.data.items() for x in (m.get("kept") or []) + m["wipe"] if x["lab"] == lab}

    def prune(self, labs):
        """Wipe and kept entries of these labs (gone for good) leave every member's list: its agent removes the lab's whole
        folder once the lab is no longer listed, so nothing is lost, and desired.json never grows without bound. -> count."""
        out = 0
        if self.broken:
            return out
        with self.lock:
            for mid, m in self.data.items():
                w = [x for x in m["wipe"] if x["lab"] not in labs]
                kept = [x for x in m.get("kept") or [] if x["lab"] not in labs]
                n = len(m["wipe"]) - len(w) + len(m.get("kept") or []) - len(kept)
                if n:
                    m["wipe"] = w
                    if "kept" in m:
                        m["kept"] = kept
                    self._commit(mid)
                    out += n
        return out

    def touch(self, mid):
        """Bump the version with no content change: the member must re-read its desired state (e.g. a peer's address changed)."""
        if self.broken:
            return                                              # the heartbeat path calls it: never raises there
        with self.lock:
            self._m(mid)
            self._commit(mid)

    def replace_addr(self, old, new):
        """A machine's address changed: rewrite it in every device's net_remotes. Returns the members whose entries changed."""
        changed = []
        if self.broken:
            return changed
        with self.lock:
            for mid, m in self.data.items():
                hit = False
                for e in m["devices"]:
                    for p in e.get("ports") or []:
                        if old in (p.get("net_remotes") or []):
                            p["net_remotes"] = sorted({new if r == old else r for r in p["net_remotes"]})
                            hit = True
                if hit:
                    self._commit(mid)
                    changed.append(mid)
        return changed

    def remap(self, mid, mapping):
        """Rewrite the tunnel ends of member `mid`'s devices: {address: new address}. True when anything changed."""
        hit = False
        with self.lock:
            for e in (self.data.get(mid) or {"devices": []})["devices"]:
                for p in e.get("ports") or []:
                    old = p.get("net_remotes") or []
                    new = sorted({mapping.get(r, r) for r in old})
                    if new != old:
                        p["net_remotes"], hit = new, True
            if hit:
                self._commit(mid)
        return hit

    def holders(self, lab, node):
        with self.lock:
            return [mid for mid, m in self.data.items() if any(e["lab"] == lab and int(e["node"]) == int(node) for e in m["devices"])]

    def drop(self, mid):
        self._ok()
        with self.lock:
            if self.data.pop(mid, None) is not None:
                self._save()


def _res(ok, state, reason=""):
    return {"ok": ok, "state": state, "reason": reason}


class OnlyThere(Exception):
    """A machine to be removed holds the only copy of a device's disk."""


class Controller:
    """Everything the listener and the API need, testable without sockets."""

    def __init__(self, d, now=time.time, sleep=time.sleep, addons=ADDONS, route=route_src, agent_port=pairing.PORT):
        os.makedirs(d, mode=0o700, exist_ok=True)
        self.dir, self.now, self.sleep, self.addons, self.route, self.agent_port = d, now, sleep, addons, route, agent_port
        self.clock = time.monotonic if now is time.time else now   # deadlines (audit M-52: a wall-clock step stretched or cut
                                                                    # every wait); tests give one clock for both
        self.iourc = os.path.join(addons, "iol", "bin", "iourc")     # the user's IOL licence file (iolicence.py)
        if addons == ADDONS:                                          # twinax's image folder first (contract C5)
            import imagepaths
            self.iourc = imagepaths.licence_path()
        try:
            os.remove(os.path.join(d, "settings.json"))     # the old stored master address: nothing is chosen any more
        except OSError:
            pass
        self.store = cs.Store(os.path.join(d, "members.db"))
        self.desired = Desired(os.path.join(d, "desired.json"), now)
        self.placement = placement_mod.Store(os.path.join(d, "placement.json"))
        clusterspec.use_vni_table(os.path.join(d, "vni.json"))      # tunnel ids, given here, never clash (audit M-31)
        self.sync = syncstore.SyncStore(os.path.join(d, "sync"), _qemu_img, now)    # copies of the disks of devices on members (plan 4)
        try:                                  # what a stop of this service cut half-way is never trusted (A13): dropped now,
            self.sync.sweep()                 # before any seed is served from it
        except OSError:
            log.exception("the disk copies' leftovers were not swept")
        self.mover = mover_mod.Mover(self, None, now=now)    # Move of a running device (plan 5); placement.py gives it the lab hooks
        for f in os.listdir(d):                             # an upload the last stop of this service cut: a whole disk (final audit A-05)
            if f.startswith("upload-") and f.endswith(".part"):
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(d, f))
        self.uploads = {}                                   # (lab, node, member) -> copies accepted from it (memory only)
        self._inflight, self._inflight_lock = 0, threading.Lock()    # bytes of /sync uploads still arriving (M-01 review)
        self.reports = {}                                   # member -> {at, v, running, images}; memory only: agents re-report
                                                            # (read by request threads while reports land: loops take a
                                                            # snapshot, list(...), one step under the GIL; a new member or a
                                                            # forget changed its size mid-loop, 12-02 night)
        self._orphans = set()                               # (member, lab, node) seen without a lab at the last look
        self._gone_labs = set()                             # labs of wipe/kept entries missing at the last look
        self.console_lock = threading.Lock()
        self.console_wants, self.console_got, self.console_n = {}, {}, 0      # member -> {request id: read request}; request id -> [Event, answer]
        self.console_imports = {}                           # member -> [pages of a moved device's earlier console text, oldest first]
        self.console_moving = []                            # [lab, node, deleted since, target] of each move still reading its source
        self.console_late = {}                              # request id -> (member, lab, node) of a clear whose wait ran out
        self.lock = threading.Lock()
        self.plan_lock = threading.Lock()                     # two starts at once must not both count the same free RAM
        self._freed_at = {}                                   # member -> when a device was last taken off it (_await_freed)
        self._refused = self._read_refusals()                 # {image: {machine: sentence}}: see note_refusal
        self.labs_source = None                             # () -> ids of the labs that exist (set in _start; tests give their own)
        self.console_span = None                            # () -> (lowest, highest) TCP port this server gives to consoles
        self.lab_path = None                                # lab id -> its file ("/class/ospf.yaml") or None, to name a lab in a sentence
        self.lab_gone = None                                # (lab id, node) -> True when that lab or that node of it no longer exists (read now)
        self.ctr_dir = None                                 # where container images are kept as files for the members (set in _start)
        self.on_ready = None                                # (lab, node, seconds, member, late, boot) -> None: a device on a member is ready (set in _start)
        self.on_links = None                                # (lab, node, member, {iface: sig}) -> None: link values now true there (step 6)
        self.on_day0 = None                                 # (lab, node, member, {result, reason, files, boot}) -> None (step 7)
        self.on_machine = None                              # (lab, node, member, asked, runs) -> None: its saved machine type is not the one it runs on
        self.on_disk_wait = None                            # the same, for a device its machine's full disk holds
        self.on_cloud_wait = None                           # (lab, node, member, sentence | "" | None) -> None: its cloud's relay waits
        self.nat = lambda: None                             # the NAT switch as members are told it (core.nat_word, set in _start); None = nothing said
        self.on_back = None                                 # (member) -> None: a member that could not take a start answers again (set in _start)
        self.on_stale_ends = None                           # (member, {lab: a node}) -> None: those labs' ports worked out again (LF-10)
        self._healed = {}                                   # member -> when its stale ends were last handed on (once a minute at most)
        self.died_why = {}                                  # (member, lab, node) -> the agent's reason, noted before a died device is unwanted
        self.ran = {}                                       # (member, lab, node) -> [first seen, running since, most up_s, last state]
        self._held_told = {}        # member -> when its held request was answered with a new wish: its fetch follows at once
        # (NOT self._told below: that one is member -> the address it was last told; the shared name broke get_desired, 2026-11-28)
        self._labs = {"at": 0.0, "seen": {}, "list": None, "missing": {}}   # lab id -> when it was last seen; the list sent to the members
        self.rows = threading.RLock()                       # a member row is read, changed and written under it (audit M-48)
        self._adopt_lock = threading.Lock()
        self._beats, self._clones, self._retired = {}, {}, {}   # member -> boot ids left behind by a restart (M-35)                  # member -> (agent boot id, when, from where); member -> the other one (M-35)
        self._labs_lock = threading.RLock()                 # member threads read and drop labs at once (audit M-47)
        self._labs_path = os.path.join(d, "labs-seen.json")
        try:                                                # the list survives a restart (audit M-36): a lab the first walk
            saved = placement_mod.load_json(self._labs_path)                      # after it misses is not "gone" to the
            kept = saved.get("ids") or []                   # members; each kept lab gets the whole grace from now
        except Exception:
            saved, kept = {}, []
        saved = {k: v for k, v in saved.items() if isinstance(v, dict)}     # a part the service never wrote so never stops its start
        when = lambda v: isinstance(v, (int, float)) and 0 <= v < 1e12      # (a number no clock gives stopped the service later)
        # lab -> when it was dropped because its file was gone, not deleted in twinax: back, it gets its set-aside folder again
        self._labs["gone"] = {str(k): v for k, v in (saved.get("gone") or {}).items() if when(v)}
        # lab -> when it was deleted in twinax, until it is listed again (imported under its id) or a device of it starts: never taken for "gone"
        self._labs["deleted"] = {str(k): v for k, v in (saved.get("deleted") or {}).items() if when(v)}
        # lab -> {(machine, device)} that still had a disk of it when it was deleted: wiped before the device is next put there, also
        # after a restart (final list 16: kept in memory only, the deleted lab's disk booted under the lab imported again)
        self._labs["fresh"] = {str(k): {(str(x[0]), int(x[1])) for x in v if isinstance(x, list) and len(x) == 2 and   # (an odd row
                                        re.fullmatch(r"[0-9]{1,9}", str(x[1]))}                                        # alone is left out)
                               for k, v in (saved.get("fresh") or {}).items() if isinstance(v, list)}
        if kept:
            self._labs["seen"] = {str(i): now() for i in kept}
            self._labs["list"] = sorted(self._labs["seen"])
        self._path, self._redial, self._redialing = {}, {}, set()   # (from, to) -> chosen address of `to`; redial timers
        self.hashed = 0                                      # bytes of images read for their checksum so far
        self._sha, self._src, self._rechecked = {}, {}, {}   # image hashes; satellite ip -> (our source address, at)
        self._told, self._tell_at = {}, {}                   # member id -> our address it was last told (and when we last tried)

    # ---- which of our addresses a satellite dials: whatever the routing table uses toward it
    def master_toward(self, ip, fresh=False):
        """The address of this server that `ip` can reach (the route's source), or None."""
        got = self._src.get(ip)
        if fresh or not got or self.now() - got[1] > SRC_TTL_S:
            got = (self.route(ip)[0], self.now())
            self._src[ip] = got
        return got[0]

    def _addr_changed(self, old, new, who):
        """Every member's desired state mentions peer addresses (tunnel ends, probe list): rewrite, bump, and they re-probe."""
        done = set(self.desired.replace_addr(old, new))
        for m in self.store.all():
            if m.id != who and m.id not in done:
                self.desired.touch(m.id)

    # ---- add a member: the admin types its IP
    def add_member(self, ip, session=pairing.Session, port=None, dial=None):
        """Dial the agent at `ip`, pin its certificate, pair. Raises ValueError with a sentence the admin can act on.
        Returns {"member": id, "name": name, "connected": bool} (connected = its first heartbeat arrived).
        `port` = the agent on this server's own host (adopt_local_agent): one of our own addresses is then expected
        (loopback when this machine has no other), and `dial` = where its pairing is dialled (loopback)."""
        ip = str(ip or "").strip()
        try:
            a = ipaddress.IPv4Address(ip)
            if (a.is_loopback and port is None) or a.is_unspecified or a.is_multicast or ip.count(".") != 3:
                raise ValueError
        except ValueError:
            raise ValueError("enter the IPv4 address of the machine, like 192.168.1.20")
        known = next((m for m in self.store.all() if ip in (m.addr, m.dial)), None)
        if known:                                           # also at the address it moved to: a paired agent refuses an unpaired
                                                            # dial, which read "not a twinax lab agent" (lane run, 12-07)
            raise ValueError(f"{known.name} is already in the cluster")
        src, local = (ip, True) if a.is_loopback else self.route(ip)     # loopback: this server's own agent, no other address
        if local and port is None:
            raise ValueError("that is this server")
        src = ip if local else src
        if not src:
            raise ValueError(f"this server has no route to {ip}")
        try:
            sess = session(dial or ip, port or self.agent_port, 5)
        except ConnectionRefusedError:
            raise ValueError(f"the agent is not running on {ip}, or no longer waits to be added: install the twinax-agent "
                             "package there, or run `sudo twinax-agent pair` on it")       # an agent before 0.10.5 closed its port
        except (socket.timeout, TimeoutError):
            raise ValueError(f"{ip} does not answer: {SILENT}")
        except (OSError, ssl.SSLError) as e:
            held = next((m for m in self.store.all() if ip in (m.addrs or [])), None)   # an address a member advertises (bridges
            if held:                                                                     # too): named only when the dial fails
                raise ValueError(f"{held.name} is already in the cluster (it has the address {ip})")
            if e.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH):     # a machine that is off on our own network answers so, not
                raise ValueError(f"{ip} does not answer: {SILENT}")     # by a timeout: it read "install the package" (12-26)
            raise ValueError(f"{ip} does not answer as a twinax lab agent: install the twinax-agent package there")
        try:
            try:
                st, hello = sess.call("/hello")
            except (OSError, ValueError, http.client.HTTPException):
                raise ValueError(f"{ip} does not answer as a twinax lab agent: install the twinax-agent package there")
            if st != 200 or "agent" not in hello:
                raise ValueError(f"{ip} does not answer as a twinax lab agent: install the twinax-agent package there")
            name = str(hello.get("name") or ip)[:40]
            if hello.get("paired"):
                mine = hello.get("id") and self.store.get(str(hello["id"]))
                raise ValueError(f"{name} is already in the cluster" if mine else
                                 f"{name} is paired with another master: run `sudo twinax-agent unpair` on it, then restart the agent")
            if not hello.get("open"):
                raise ValueError(f"{name} was removed from a cluster and waits for your word: run `sudo twinax-agent pair` on it, then add it again"
                                 if hello.get("removed") else
                                 f"{name} stopped accepting new pairings: restart the agent on it (sudo systemctl restart twinax-agent)")
            if hello.get("ts") is not None and abs(float(hello["ts"]) - self.now()) > MAX_SKEW_S:
                raise ValueError(f"the clock of {name} is more than 5 minutes off: fix its time (NTP) and add it again")
            arch = (hello.get("caps") or {}).get("arch")
            if arch and not pairing.arch_ok(arch):
                raise ValueError(f"{name} cannot be added: {pairing.ARCH_REFUSED}")
            mid = uuid.uuid4().hex[:12]
            cert, key = pki.issue(self.dir, mid)
            with open(pki.ensure_ca(self.dir)[0]) as f:
                ca = f.read()
            pki.server_files(self.dir)
            # "the agent on this server" is this server's word, never the member's (audit 12-13, E2-06)
            caps = {**{k: v for k, v in (hello.get("caps") or {}).items() if k != "agent_port"},
                    **({"agent_port": int(port)} if port else {})}
            m = cs.Member(id=mid, name=name, addr=ip, caps=caps, state="unreachable", last_seen=self.now(),
                          joined=self.now(), fp=sess.fp, via=src)
            self.store.upsert(m)                                  # known before the agent's first heartbeat can arrive
            try:
                st, out = sess.call("/pair", {"id": mid, "m": src, "p": PORT, "cert": cert, "key": key, "ca": ca})
            except (OSError, ValueError, http.client.HTTPException):
                st, out = 0, {}
            if st != 200:
                self.store.remove(mid)
                raise ValueError(f"{name} refused the pairing: {out.get('error') or 'it did not answer'}")
        finally:
            sess.close()
        self._bump_all()                                          # the others take its certificate from now on (E2-08)
        deadline = self.clock() + FIRST_BEAT_WAIT_S
        while self.clock() < deadline:
            got = self.store.get(mid)
            if got and got.seq > 0:
                return {"member": mid, "name": name, "connected": True}
            self.sleep(POLL_S)
        return {"member": mid, "name": name, "connected": False}

    def adopt_local_agent(self, port=None, session=pairing.Session, addrs=None):
        """The twinax-master package runs a twinax-agent on this server's own host (on LOCAL_AGENT_PORT: we hold PORT). Pair it
        as an ordinary member: it runs this host's devices with twinax QEMU and moves them exactly like any member's. Its
        address is the one members already reach us at (else our default route's). None = nothing to do."""
        port = port or LOCAL_AGENT_PORT
        with self._adopt_lock:                             # its start path and the adoption thread: one pairing at a time
            return self._adopt(port, session, addrs)

    def holds_here(self, lab, node, since=None):
        """This server's own agent holds files this device saved (its folder on this very machine), written after `since`."""
        d = os.path.join(os.environ.get("TWINAX_AGENT_DIR", AGENT_DIR), "labs", str(lab), str(int(node)))
        return clusterspec.holds_files(d) and (since is None or clusterspec.written_at(d) > since)

    def _own_agent_id(self):
        """The id this host's own agent is paired under, read from its folder on this very machine: "" = not paired, None
        = not known (no agent of ours here, its folder not readable): the stored list is then trusted as before."""
        d = os.environ.get("TWINAX_AGENT_DIR", AGENT_DIR)
        if not os.path.exists(MASTER_DROPIN) or not os.access(d, os.R_OK | os.X_OK):
            return None
        if not pairing.paired(d):
            return ""
        try:
            with open(os.path.join(d, "id")) as f:
                return f.read().strip()
        except OSError:
            return None

    def _adopt(self, port, session, addrs):
        # "this server's own agent" is the row of the agent paired on this machine, never only a stored mark: a backup of
        # another install brings that install's row (its address, its keys); it was taken for ours, ours was never paired,
        # and every start here said "the agent on this server is not running" (second pass 12-08, P-22, audit M116)
        own = self._own_agent_id()
        rows = [m for m in self.store.all() if int((m.caps or {}).get("agent_port") or 0) == port]
        if own is not None:
            for m in rows:
                if m.id != own:
                    self._forget_ghost(m)
            rows = [m for m in rows if m.id == own]
        if rows:
            self._readdress_own(rows[0], port, addrs)
            return None
        if own:                                            # paired under keys this server no longer holds (a restored
            d = os.environ.get("TWINAX_AGENT_DIR", AGENT_DIR)    # backup's): unpaired here, on its own machine, and restarted
            pairing.unpair(d)                              # to open its pairing again; paired on a later round
            log.warning("this server's agent was paired to keys this server no longer has (a restored backup): paired again")
            try:
                import core
                core.tool(["systemctl", "restart", "--no-block", "twinax-agent.service"], capture_output=True, text=True, timeout=10)
            except Exception as e:
                log.warning("this server's agent could not be restarted: %s", e)
            return None
        ip = self._own_address(addrs)
        # Its pairing is dialled on loopback, where the agent always answers one: an agent takes a pairing only from a
        # private or loopback address, so a server whose own address is a public one was refused by its own agent; and
        # a server with no default route and no member found no address at all and never dialled it. Either way no
        # device could start on that server (second pass 12-08, P-14). The address kept for it is this machine's own
        # (other machines reach it there), loopback only when it has no other.
        if not _tcp_open("127.0.0.1", port):
            return None
        return self.add_member(ip or "127.0.0.1", session, port=port, dial="127.0.0.1")

    def _own_address(self, addrs=None):
        """This machine's address for its own agent's row: the one members reach it by, the default route's, or one of
        its own; None when it has none of them."""
        mine = [m.via for m in self.store.all() if m.via] + [self.route("192.0.2.1")[0]] + list(addrs or [])
        return next((a for a in mine if a and not a.startswith("127.") and self.route(a)[1]), None)   # loopback: the caller's last resort

    def _readdress_own(self, m, port, addrs=None):
        """This server's address changed (DHCP, another network): its own agent still had the old one, could not reach us
        and was never dialled again, so no device could start here (test master 12-09, after a restart on new
        addresses). Its address is this machine's current one; it is told over loopback, where it always answers."""
        if not m.addr:
            return
        # the same choice as a first adoption: with no default route (an offline lab host) the old address stayed for
        # good and the agent could not reach us (final review 12-09, Opus 4 / C10); loopback when it has no other
        new = self._own_address(addrs)
        if self.route(m.addr)[1] and not (m.addr.startswith("127.") and new):
            return                                         # still one of ours; loopback only while it has no real one,
        new = new or "127.0.0.1"                           # else it stayed for good once the network came up (recheck F6)
        if not _tcp_open("127.0.0.1", port):
            return
        log.warning("this server's address changed (%s -> %s): its own agent is told the new one", m.addr, new)
        with self.rows:
            m = self.store.get(m.id)
            if not m:
                return
            m.addr, m.dial = new, "127.0.0.1"
            self.store.upsert(m)
        self._tell_own(m, new)

    def _tell_own(self, m, new):
        """Its own agent told our address over loopback, where it always answers. The members' tunnel ends follow a real
        change of this machine's address, never loopback: push_master dialled loopback, recorded it as the address the
        agent sees us at, and rewrote every member's tunnel end to 127.0.0.1 (Antigravity 13, on the Opus 4 fix)."""
        old = m.via
        if not self._push(m, "127.0.0.1", new):
            return False
        with self.rows:
            r = self.store.get(m.id)
            if r:
                r.via = new
                self.store.upsert(r)
        self._told[m.id] = new
        if old and old != new and not ipaddress.ip_address(new).is_loopback:
            self._addr_changed(old, new, None)
        self._bump_all()
        return True

    def _forget_ghost(self, m):
        """A row that says "this server's own agent" for an agent that is not the one on this machine (another install's,
        from a backup): dropped without remove_member's checks, which would wait for devices only that machine ran."""
        log.warning("member %s (%s) was another install's own agent (a restored backup): removed", m.name, m.addr)
        with self.rows:
            self.store.remove(m.id)
            self.placement.forget_member(m.id)
        self.desired.drop(m.id)
        self.reports.pop(m.id, None)
        self._bump_all()

    def recheck_routes(self):
        """A satellite that stopped answering may be because this server moved networks (look at the route toward it again
        every RECHECK_S and, when our address changed, tell the agent: it cannot reach us to learn it) or because the
        satellite moved (try the addresses it advertised before calling it lost)."""
        for m in self.store.all():
            moved = bool(m.addrs) and (m.dial or m.addr) not in m.addrs      # it answers, but no longer has the address we dial
            if m.state in ("healthy", "degraded") and m.via and (self._told.get(m.id) != m.via or moved) and m.id not in self._redialing \
                    and self.now() - self._tell_at.get(m.id, 0) >= RECHECK_S:
                self._tell_at[m.id] = self.now()            # an answering agent may still dial an address of ours from an outage
                threading.Thread(target=self.push_master, args=(m, m.via), daemon=True).start()   # (a fallback): tell it ours
            # a machine that said it was going (powered off, asleep, rebooting) may come back after this server moved: it
            # cannot reach us to say so, so it is looked for as a silent one is (test master 12-09)
            if m.state not in ("unreachable", "offline", *GOING.values()) or not m.seq or self.now() - self._rechecked.get(m.id, 0) < RECHECK_S:
                continue
            self._rechecked[m.id] = self.now()
            src = self.master_toward(m.addr, fresh=True)
            if src and src != m.via:
                with self.rows:                             # the row as it is now: a heartbeat may have written it since
                    m = self.store.get(m.id)
                    if not m:
                        continue
                    old, m.via = m.via, src
                    self.store.upsert(m)
                if old:
                    self._addr_changed(old, src, None)
                threading.Thread(target=self.push_master, args=(m, src), daemon=True).start()
            # retried also for an agent that advertised no address list (an older one): its typed and last-worked
            # addresses still reach it when it wakes; the first try above may have found it asleep (Antigravity 14)
            elif self.now() - self._redial.get(m.id, 0) >= 3 * RECHECK_S and m.id not in self._redialing:
                self._redial[m.id] = self.now()
                threading.Thread(target=self.push_master, args=(m, src), daemon=True).start()

    def _cands(self, m):
        """Addresses to probe and choose from for member m: an address another member also claims (a bridge every host has)
        tells nothing about m, so it is left out; the typed one always stays."""
        others = {x for o in self.store.all() if o.id != m.id for x in (o.addr, o.dial, *o.addrs)}
        return [x for x in self._dial_order(m) if x == m.addr or x not in others]

    def _dial_order(self, m):
        """The typed address first (the user's record), then the last one that worked, then what the agent advertised."""
        return list(dict.fromkeys(a for a in [m.addr, m.dial, *m.addrs] if a))

    def push_master(self, m, src):
        """Hand the agent our address over mutual TLS (our own certificate; the agent's certificate is pinned). The typed
        address is tried first; when it does not answer, the addresses the agent advertised, and the one that worked is kept
        as the dial address. An address another machine has too is not tried (_cands), unless this member's own agent
        answered there last: it is a bridge every host has, and this server called its own 192.168.122.1 every 30 s while a
        member was off."""
        self._redialing.add(m.id)
        try:
            cands = self._cands(m)
            for a in [a for a in self._dial_order(m) if a == m.dial or a in cands]:
                s = src if a == m.addr and src else self.master_toward(a, fresh=True)
                if s and self._push(m, a, s):
                    self._dialed(m.id, a, s)
                    self._told[m.id] = s
                    return True
            return False
        finally:
            self._redialing.discard(m.id)

    def _push(self, m, addr, src):
        try:
            cert, key = pki.server_files(self.dir)
            sess = pairing.Session(addr, int((m.caps or {}).get("agent_port") or self.agent_port), 4, client=(cert, key))
            try:
                if m.fp and sess.fp != m.fp:
                    return False
                return sess.call("/master", {"addr": src})[0] == 200
            finally:
                sess.close()
        except (OSError, ValueError, http.client.HTTPException):
            return False

    def counters(self, mid, lab, node, session=None):
        """{port: counters} of a device on member `mid`, read there now (agent POST /counters), or None when the member
        does not answer (the caller keeps what its last report said). Same connection rules as capture_stream."""
        m = self.store.get(mid)
        if not m:
            return None
        cert, key = pki.server_files(self.dir)
        session = session or pairing.Session
        try:
            sess = session(m.dial or m.addr, int((m.caps or {}).get("agent_port") or self.agent_port), 3, client=(cert, key))
        except (OSError, ValueError, http.client.HTTPException):
            return None
        try:
            if m.fp and sess.fp != m.fp:
                return None
            code, d = sess.call("/counters", {"lab": lab, "node": int(node)})
            return (d or {}).get("counters") if code == 200 else None
        except (OSError, ValueError, http.client.HTTPException):
            return None
        finally:
            sess.close()

    def capture_stream(self, mid, req, session=None):
        """A live capture of a port of a device on member `mid` (its agent runs tcpdump there, agent/capture.py): ->
        (session, response) with the pcap to read; capture.Refused with the agent's sentence when it says no. The
        connection is the cluster's own (master certificate, the member's pinned one)."""
        import capture as capmod
        m = self.store.get(mid)
        if not m:
            raise capmod.Refused("that machine is not in the cluster", 409)
        cert, key = pki.server_files(self.dir)
        session = session or pairing.Session
        try:
            sess = session(m.dial or m.addr, int((m.caps or {}).get("agent_port") or self.agent_port), 4, client=(cert, key))
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise capmod.Refused(f"the machine the device runs on did not answer: {e}", 503)
        if m.fp and sess.fp != m.fp:
            sess.close()
            raise capmod.Refused("the machine the device runs on did not show its own certificate", 503)
        try:
            resp = sess.stream("/capture", req, read_timeout=int(req.get("seconds") or capmod.MAX_S) + 30)
        except (OSError, http.client.HTTPException) as e:
            sess.close()
            raise capmod.Refused(f"the capture could not be asked of that machine: {e}", 503)
        if resp.status != 200:
            try:
                why = json.loads(resp.read() or b"{}").get("error") or f"HTTP {resp.status}"
            except ValueError:
                why = f"HTTP {resp.status}"
            sess.close()
            if resp.status == 404 and why == "unknown":    # the agent's answer to a route it does not have (agent/pairing.py)
                raise capmod.Refused(f"the agent on {getattr(m, 'name', '') or mid} is older than live captures: update that "
                                     "machine's agent", 409)
            raise capmod.Refused(why, resp.status if 400 <= resp.status < 500 else 503)
        return sess, resp

    def _dialed(self, mid, addr, src):
        with self.rows:
            m = self.store.get(mid)
            if not m:
                return
            dial = "" if addr == m.addr else addr
            if dial == m.dial and src == m.via:
                return
            old = m.via
            m.dial, m.via = dial, src
            self.store.upsert(m)
        if old and old != src:
            self._addr_changed(old, src, None)
        self._bump_all()

    def _bump_all(self):
        for m in self.store.all():
            self.desired.touch(m.id)

    # ---- member traffic (cn = the verified client certificate's common name)
    def heartbeat(self, cn, body, peer=""):
        if not cn or cn != body.get("id"):
            raise PermissionError("certificate does not match the member id")
        with self.rows:                                         # one member row, read and written whole (audit M-48, L-9)
            m = self.store.get(cn)
            if not m:
                raise self._unknown(cn)
            self._clone_check(m, body, peer)
            port = (m.caps or {}).get("agent_port")                  # learnt at pairing (the agent on this host): fresh caps keep it
            was = m.state
            cs.on_heartbeat(m, body, self.now())
            if (m.caps or {}).get("agent_port") and not port and cn != self._own_agent_id():
                # a member that reports the mark of this server's own agent is not it: it would be dialled as this
                # host's agent and get this host's devices (audit 12-13, E2-06)
                m.caps = {k: v for k, v in m.caps.items() if k != "agent_port"}
            if (m.caps or {}).get("agent_port"):
                m.host_boot = supervisor.boot_id()
            if body.get("going") in GOING:                         # it said so itself: sleeping / rebooting / powered off, never "unreachable"
                m.state = GOING[body["going"]]
            back = was not in USABLE and m.state in USABLE        # answers again: the starts that waited for it go now (after the save below)
            extra = {"agent": str(body["version"])[:20]} if body.get("version") else {}
            if port and not (m.caps or {}).get("agent_port"):
                extra["agent_port"] = port
            if isinstance(body.get("path_bps"), (int, float)) and not isinstance(body["path_bps"], bool) and body["path_bps"] > 0:
                extra["path_bps"] = int(body["path_bps"])          # what the member measured toward this server: the rate of a sync and a move
            if isinstance(body.get("peer_bps"), dict):             # member -> member rates {address: bytes/s}; the estimate of a move between two members
                extra["peer_bps"] = {str(k)[:45]: int(v) for k, v in list(body["peer_bps"].items())[:16]
                                     if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0}
            if extra:
                m.caps = {**(m.caps or {}), **extra}
            moved = False
            if isinstance(body.get("addrs"), list):                # the agent's own addresses (replaces the list; validated, capped)
                got = self._clean_addrs(body["addrs"])
                moved, m.addrs = got != m.addrs, got
            if isinstance(body.get("notes"), list):                # the agent's self-check findings, shown on the member card
                notes = [str(n)[:200] for n in body["notes"][:10]]
                if any(n.startswith(OLD_WALL_NOTE) for n in notes):  # an agent before 0.7.17 words its wall in MB and internals:
                    import reserve                                   # the card gets the plain sentence (owner 12-03)
                    plain = reserve.note((m.res or {}).get("wall") or (m.caps or {}).get("wall"))
                    notes = [x for x in ((plain if n.startswith(OLD_WALL_NOTE) else n) for n in notes) if x]
                m.res = {**m.res, "notes": notes}
            if self._clones.get(cn, {}).get("twice") and CLONE_NOTE not in (m.res.get("notes") or []):
                m.res = {**m.res, "notes": list(m.res.get("notes") or [])[:9] + [CLONE_NOTE]}
            src = self.master_toward(m.addr) if m.addr else None
            old = m.via
            if src:
                m.via = src
            self.store.upsert(m, must=False)        # a full disk here never makes a member "not heard": it would stop its devices (A-07)
        if old and src and src != old:
            self._addr_changed(old, src, cn)
        if moved:                                               # everyone's probe list mentions these addresses
            self._bump_all()
        if back and self.on_back:
            try:
                self.on_back(cn)
            except Exception:
                log.exception("the starts waiting for %s were not handed on", cn)
        h = None if self.desired.broken else self.known_labs()[1]   # no list to fetch: no hash that makes the member fetch it (D-1)
        nq = self.twinax_qemu()
        ag = self.agent_pkg(m)
        with self.console_lock:
            reads = [dict(r) for r in self.console_wants.get(cn, {}).values()]
            imports = self.console_imports.get(cn, [])[:1]          # one page per heartbeat; the next goes when this one is confirmed
        # this server's own agent copies its devices' disks to this server only when another machine could take them: on
        # a one-machine server it was a second copy of every disk on the same machine, and its last copy before each stop
        # (second pass 12-08, P-13; the lead's answer to the owner's question 16)
        lone = (m.caps or {}).get("agent_port") and not any(o.id != m.id and o.state in USABLE for o in self.store.all())
        nat = None if (m.caps or {}).get("agent_port") or cn == self._own_agent_id() else self.nat()     # its own agent: the file core wrote
        return {"ok": True, "now": self.now(), "state": m.state, "desired_v": self.desired.version(cn), **self.hold(),
                **({"nat": nat} if nat else {}),
                **({"copy": False} if lone else {}),
                "master": src or m.via or None, **({"labs_h": h} if h else {}), **({"nq": nq["version"]} if nq else {}),
                **({"ag": ag["version"]} if ag else {}),
                **({"console_reads": reads} if reads else {}), **({"console_imports": imports} if imports else {})}                # members follow an address change on their own

    @staticmethod
    def _clean_addrs(raw):
        out = []
        for a in raw[:64]:
            try:
                ip = ipaddress.IPv4Address(str(a))
            except ValueError:
                continue
            if not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local) and str(ip) not in out:
                out.append(str(ip))
        # 64, never 16: an address cut here is unknown to _cands' "another member also claims it", and a VM bridge every
        # host has (192.168.122.1, server-1's 18th) was chosen as another member's path (12-14)
        return sorted(out, key=lambda x: tuple(int(p) for p in x.split(".")))[:64]

    # ---- desired state, reports, images (member certificate required: cn)
    def _clone_check(self, m, body, peer):
        """Audit M-35: a cloned member (a copied VM keeps the agent's certificate) runs a second agent of the same id, and both
        were accepted, each running every device. A new agent process (boot id) is a restart when it comes from the address
        the followed one beat from, or after that one went quiet (CLONE_QUIET_S): followed at once, the old boot retired
        (review round 2, item 2: every `systemctl restart` was refused for seconds). It is refused when it comes from another
        address while the followed one still beats, and a retired boot heard again means two live processes. Both are a
        clone once confirmed: said at ERROR and on the card, its address refused for every member request (member_gate);
        forgotten after CLONE_FORGET_S without a word from it (item 5)."""
        boot, t = str(body.get("boot") or ""), time.monotonic()
        if not boot:
            return
        mid, last = m.id, self._beats.get(m.id)
        retired = {b: at for b, at in self._retired.get(mid, {}).items() if t - at < CLONE_FORGET_S}
        self._retired[mid] = retired
        c = self._clones.get(mid)
        if c and t - c["at"] >= CLONE_FORGET_S:
            self._clones.pop(mid, None)
            c = None
        alive = bool(last) and t - last[1] < CLONE_QUIET_S     # the followed process beat a moment ago
        known_other = boot in retired or bool(c and c["boot"] == boot)
        if last and boot == last[0]:
            if c and not c["twice"] and t - c["at"] < CLONE_QUIET_S:      # the followed one again, the other refused just now
                self._confirm_clone(m, c)
        elif not alive or (peer == last[2] and not known_other):
            if last:                                           # a restart (same address), or the followed one went quiet:
                retired[last[0]] = t                           # the old process is left behind, this one is followed
            if c and c["boot"] == boot:
                self._clones.pop(mid, None)
        else:
            c = c if c and c["boot"] == boot else {"boot": boot, "peer": peer, "twice": False}
            c.update(peer=peer, at=t)
            self._clones[mid] = c
            if boot in retired:                                # a process this server already left behind: still alive
                self._confirm_clone(m, c)
            raise PermissionError("another machine answers as this member: refused while the first one is running")
        self._beats[mid] = (boot, 0.0 if body.get("going") else t, peer)   # it said it goes away: its next process is no clone

    def _confirm_clone(self, m, c):
        if not c["twice"]:
            c["twice"] = True
            log.error("member %s: two machines answer with its certificate (the second from %s): it is refused",
                      m.name or m.id, c["peer"] or "?")

    def member_gate(self, cn, peer, boot=None):
        """Every member request but the heartbeat: a confirmed clone is refused, by the agent process it sends (agent 0.7.19:
        two machines behind one address told apart) or else by its address (audit M-35)."""
        c = self._clones.get(cn)
        if c and c["twice"] and boot and time.monotonic() - c["at"] < CLONE_FORGET_S:
            followed = (self._beats.get(cn) or ("",))[0]
            if boot == c["boot"] or (boot != followed and boot in self._retired.get(cn, {})):
                raise PermissionError("another machine answers as this member: this one is refused")
            return
        if c and c["twice"] and peer and peer == c["peer"] and peer != (self._beats.get(cn) or ("", 0, ""))[2] \
                and time.monotonic() - c["at"] < CLONE_FORGET_S:
            raise PermissionError("another machine answers as this member: this one is refused")

    def _unknown(self, cn):
        """A certificate this server has no member row for. "Removed" (410: the agent stops its devices, cleans up and
        pairs again) only for an id this server removed itself; any other (a backup restored from before its pairing,
        audit M-26) is a 403 the agent waits out with its devices and identity kept."""
        if cn and cn in self._removed():
            return MemberRemoved("unknown member: it was removed, join again")
        return PermissionError("this server does not know this member (restored from before its pairing?): pair it again "
                               "from Machines if it should belong here")

    def _removed(self):
        try:
            return set(placement_mod.load_json(os.path.join(self.dir, "removed.json")).get("ids") or [])
        except Exception:
            return set()

    def _member(self, cn):
        if not cn:
            raise PermissionError("a member certificate is required")
        if not self.store.get(cn):
            raise self._unknown(cn)

    def known_labs(self, reread=True):
        """(sorted lab ids that exist, short hash) or (None, None) when the master cannot tell. A lab is only dropped from the
        list after LAB_GRACE_S of not being seen, so one failed or half-written read never makes a member wipe a disk.
        `reread=False`: the list as last read, never read now (the held request's answer to a new wish: see wait_change)."""
        if not reread:                                       # the list as last read: one assignment replaces it, no lock needed
            return self._labs_answer()                       # (it never waits behind another thread's walk: review round 2, 3)
        with self._labs_lock:
            got = self._known_labs(reread)
            later = self._take_forgets()
        self._forget_copies(later)
        return got

    def _take_forgets(self):
        """Under the list's lock: the dropped labs whose copies this thread now removes; marked as under way until done."""
        later, self._labs["forget"] = self._labs.get("forget", []), []
        self._labs.setdefault("forgetting", set()).update(later)
        return later

    def _labs_answer(self):
        lst = self._labs["list"] if self.labs_source is not None else None
        return (None, None) if lst is None else (lst, hashlib.sha1(",".join(lst).encode()).hexdigest()[:12])

    def _forget_copies(self, labs):
        """The synced disk copies of dropped labs go outside the list's lock: forgetting one waits for any merge of its devices
        under way (review round 2, item 3: every member's heartbeat waited behind it)."""
        for lab in labs:
            try:
                self.sync.forget(lab)
            except syncstore.SyncError:
                pass
            except Exception:                           # never leaves the rest of the list marked as under way for good
                log.exception("synced copies of lab %s not removed", lab)
            finally:
                with self._labs_lock:
                    self._labs.setdefault("forgetting", set()).discard(lab)

    def _known_labs(self, reread, also=()):
        lab = self._labs
        if self.labs_source is None:
            return None, None
        # read too when the last look lies in the future: a clock set back kept the list as it was, and the agent took every
        # lab made since for a deleted one and set its disks aside (final audit, Duet A-106)
        if reread and not 0 <= self.now() - lab["at"] < LABS_EVERY_S:
            try:
                ids = set(self._read_labs(also) or ())
            except Exception:
                ids = None
            lab["at"] = self.now()
            if ids:                                          # an empty answer is "could not read", never "no labs"
                self._drop_vanished(ids)
                # Deleted, and its file is there again: from here on a lab like any other, also when nothing of it was started (its
                # file away later, its folders came back to no one). What the delete still owes stays in `fresh`
                again = {i for i, t in lab["deleted"].items() if i in ids and self.now() - t >= RELISTED_S}
                if again:
                    lab["deleted"] = {i: t for i, t in lab["deleted"].items() if i not in again}
                lab["seen"].update({i: self.now() for i in ids})
                lab["seen"] = {i: t for i, t in lab["seen"].items() if self.now() - t < LAB_GRACE_S}
                new = sorted(lab["seen"])
                if again or new != lab["list"] or lab.get("unwritten"):       # a write the disk refused is done as soon as it takes it
                    # Off the list without a delete in twinax (lab_deleted takes it off itself): noted whatever its devices do, as
                    # the agent here sets its folder aside either way. Written before any agent can see the shorter list; not
                    # written (disk full), it stays listed: a restart would forget it while its folder is already set aside
                    away = set(lab["list"] or ()) - set(new)
                    before, lab["gone"] = lab["gone"], {**lab["gone"], **{i: self.now() for i in away if i not in lab["deleted"]}}
                    if not self._save_labs(new) and away:
                        lab["gone"], new = before, sorted({*new, *away})
                    lab["list"] = new
                self._drop_long_gone()
        return self._labs_answer()

    def _drop_long_gone(self):
        """Under the list's lock: a lab whose file has been missing for GONE_KEEP_S is gone for good, here as on the machines:
        its disk copies, pins and records go. Its note goes last, once no copy is left. The note of a lab that is listed
        again stays: a machine that was off since still has its folder set aside."""
        lab = self._labs
        old = {i for i, t in lab["gone"].items() if self.now() - t >= GONE_KEEP_S} - set(lab["list"] or ()) - lab.get("forgetting", set())
        for i in sorted(old):
            try:
                self.drop_lab(i, why="its lab file has been missing for a week", sync_later=lab.setdefault("forget", []))
            except OSError:                                  # disk full: no machine's request fails for it, the next look goes on
                log.exception("what was kept of lab %s is not all dropped yet", i)
                old.discard(i)
        done = old - set(self.sync.labs()) if old else old
        if done:
            log.info("missing for a week, what was kept of them is gone: labs %s", ", ".join(sorted(done)))
            lab["gone"] = {i: t for i, t in lab["gone"].items() if i not in done}
            self._save_labs()

    def _save_labs(self, ids=None):
        """`ids` = the list to write (the one in use when not given). -> False when the disk refused it."""
        lab = self._labs
        if ids is None:                                          # no list read yet: the one kept from before the restart
            ids = lab["list"] if lab["list"] is not None else sorted(lab["seen"])
        try:
            lab["deleted"] = {i: t for i, t in lab["deleted"].items() if self.now() - t < GONE_KEEP_S}     # (`gone`: _drop_long_gone)
            # a device's wipe is owed until it is done; the lab's own note goes when no file of that id came back in a week
            lab["fresh"] = {i: s for i, s in lab.get("fresh", {}).items() if s and (i in lab["deleted"] or i in lab["gone"] or i in set(ids or ()))}
            placement_mod.save_json(self._labs_path, {"ids": ids or [], "gone": lab["gone"], "deleted": lab["deleted"],
                                                      "fresh": {i: sorted([m, n] for m, n in s) for i, s in lab["fresh"].items()}})
            lab["unwritten"] = False
            return True
        except OSError:
            if not lab.get("unwritten"):                         # said once, not at every try
                log.exception("the lab list was not kept on disk (tried again every %d s)", LABS_EVERY_S)
            lab["unwritten"] = True
            return False

    def _wanted_labs(self):
        return {e["lab"] for mid in list(self.desired.data) for e in self.desired.get(mid)["devices"]}

    def _read_labs(self, also=()):
        """The ids of the labs that exist, read now. The source is told which labs members run devices of (and `also`, the one
        about to start): a source that keeps a list for a while (core.lab_paths: 30 s) reads again when one is not in it."""
        import inspect
        try:
            takes = len(inspect.signature(self.labs_source).parameters) > 0
        except (TypeError, ValueError):
            takes = False
        return self.labs_source(self._wanted_labs() | set(also)) if takes else self.labs_source()

    def _drop_vanished(self, ids):
        """A lab a member still has devices of, but the master has not listed for LAB_GRACE_S (file removed by hand, a delete
        made outside twinax): drop its devices from every member's desired state, so the agent stops them and then sweeps the folder.
        Only ever of a lab this server HAD listed: a lab made a moment ago was missing from a list read before it existed
        (23 of 50 first starts on a member were stopped, 2026-11-25). Back within that time it is the same lab: nothing of it
        is touched (Duet's round 3, A3-01: a file away for 20 s and back wiped the only disks of running devices). Back later,
        within GONE_KEEP_S, it is still the same lab: its devices are only stopped, the machines set its folder aside, and
        the copies here, its pins and the record of where its newest disks are stay (readers 12-15, machine 2). A lab deleted
        in twinax and back under its id is a new one: see lab_deleted."""
        miss = self._labs["missing"]
        wanted = self._wanted_labs() | set(self.sync.labs())    # + stopped devices' disk copies
        listed = self._labs["seen"]                             # as of the read before this one
        for lab in list(miss):
            if lab not in wanted or lab in ids:
                del miss[lab]
        for lab in wanted - set(ids):
            if lab not in listed and lab not in miss:
                continue                                        # never listed: new, or not readable yet. Nothing is concluded
            if self.now() - miss.setdefault(lab, self.now()) >= LAB_GRACE_S:
                log.info("lab %s no longer exists: dropping its devices from the members", lab)
                self.drop_lab(lab, why=f"its lab has not been listed for {LAB_GRACE_S} s", keep=lab not in self._labs["deleted"],
                              sync_later=self._labs.setdefault("forget", []))
                miss.pop(lab, None)

    def _look_again(self, lab):
        """A lab that was missing is looked for now, not up to 10 s later: the machines must hear that it is back before they are
        asked anything of it (a wipe asked first found no folder, was called done, and the set-aside disks came back after it;
        a reload would start the device without them)."""
        with self._labs_lock:
            if lab in self._labs["missing"] or lab in self._labs["gone"]:
                self._labs["at"] = 0.0
                self._known_labs(True, (lab,))

    def _wipe_if_recreated(self, mid, lab, node):
        """Before a start on a member: when the lab was deleted in twinax and made again under its old id, the old disk there
        goes first (the wipe is applied and confirmed by the agent before the start is asked, so the start can never cancel it)."""
        with self._labs_lock:
            self._look_again(lab)
            if self._labs["deleted"].pop(lab, None) is not None:    # in use again: from here on a lab like any other
                self._labs["seen"][lab] = self.now()                # listed now, not at the next read: _save_labs drops the
                if self._labs["list"] is not None:                  # owed wipes of a lab that is neither listed nor deleted
                    self._labs["list"] = sorted({*self._labs["list"], lab})
                self._save_labs()
            pending = (mid, int(node)) in self._labs.get("fresh", {}).get(lab, ())
            racing = lab in self._labs.get("forgetting", set())  # another thread still removes the deleted lab's copies
            later = self._take_forgets()
        self._forget_copies(later)
        if pending:
            if racing:                                          # only then: that copy is the deleted lab's (behind any merge of
                try:                                            # it); a copy the re-created device synced since is its own and
                    self.sync.forget(lab, int(node))            # a Move's seed starts from it (review rounds 3 and 4)
                except syncstore.SyncError:
                    pass
            self._await(mid, lab, int(node), False, STOP_WAIT_S,
                        lambda: self.unwant(mid, lab, node, "its lab was deleted and made again under the same id: the old disk goes before the start", wipe=True))
            with self._labs_lock:                               # done, or on that machine's list until it is
                self._labs["fresh"].get(lab, set()).discard((mid, int(node)))
                self._save_labs()                               # a restart does not wipe it again

    def owes_wipe(self, mid, lab, node):
        """Is the disk `mid` holds of this device still to be deleted: a deleted lab's of the same id, or a wipe asked of it that
        it has not done? What is written into it now goes with it."""
        key = (lab, int(node))
        with self._labs_lock:
            if (mid, key[1]) in self._labs.get("fresh", {}).get(lab, ()):
                return True
        d = self.desired.get(mid)
        return any((e["lab"], int(e["node"])) == key for e in [*d["wipe"], *(x for x in d["devices"] if x.get("wipe_first"))])

    def wait_change(self, cn, v, h, hold_s=None):
        """The agent's held request (engine step 5a: a member hears a change at once, not at its next heartbeat): answers
        as soon as the member's desired version is not `v` or the lab list's hash is not `h`, else after `hold_s`.
        -> {"v", "labs_h"} as they are now. The 2 s heartbeat still carries both: it is the fallback, and health."""
        self._member(cn)
        end = time.monotonic() + (WAIT_HOLD_S if hold_s is None else hold_s)
        if self.desired.broken:                                 # no list to serve: hold, then answer the member's own version
            time.sleep(max(0.0, end - time.monotonic()))        # (never a quick loop of fetches, D-1)
            return {"v": v, "labs_h": h}
        while True:
            gen = self.desired.gen                              # read before the version: a commit in between is then seen below
            cur = self.desired.version(cn)
            # a new wish is answered at once with the lab list as last read: its re-read (every LABS_EVERY_S; a walk of every
            # lab file when a wanted lab is not known yet, i.e. the first start of every new lab) was in front of that answer
            cur_h = self.known_labs(reread=cur == v)[1]
            left = end - time.monotonic()
            if cur != v or cur_h != h or left <= 0:
                if cur != v:
                    self._held_told[cn] = time.monotonic()
                return {"v": cur, "labs_h": cur_h}
            with self.desired.changed:                          # the lab list changes without a commit: looked at again every 2 s
                self.desired.changed.wait_for(lambda: self.desired.gen != gen, timeout=min(2.0, left))

    def get_desired(self, cn):
        self._member(cn)
        self.desired._ok()                                      # no list is served while it cannot be read (D-1)
        # the fetch that follows a held answer is a start's own path: the lab list goes as last read (the heartbeat and
        # the held request re-read it on their own turn); any other fetch reads it as before
        told = self._held_told.pop(cn, None)
        labs, h = self.known_labs(reread=not (told is not None and time.monotonic() - told < TOLD_FRESH_S))
        # "knows": what this server passes on, so an agent newer than its server uses nothing its server would drop (the
        # explicit network-card ROM size: a server from before it never gave it to a live move's target, and the move
        # between two such agents was refused; audit 12-08, M55)
        out = {**self.desired.get(cn), "probe": self.probe_rows(cn), "knows": ["romsize"],
               "members": sorted(m.id for m in self.store.all())}     # the certificates a member still takes (E2-08)
        nq = self.twinax_qemu()
        if nq:
            out["twinax_qemu"] = nq
        ag = self.agent_pkg(self.store.get(cn))
        if ag:
            out["agent_pkg"] = ag
        span = self.console_span() if self.console_span else None
        if span:
            out["console_ports"] = [int(span[0]), int(span[1])]   # the member keeps them away from outgoing connections
        back = sorted(set(labs or ()) & set(self._labs["gone"]))
        if back:
            out["labs_back"] = back                              # away and listed again: their set-aside folders come back
        away = sorted(set(self._labs["gone"]) - set(labs or ())) if labs is not None else []
        if away:
            out["labs_away"] = away                              # not listed, never deleted in twinax: set aside, not deleted
        return {**out, "labs": labs, "labs_h": h} if labs is not None else out

    def twinax_qemu(self):
        """{"version", "file", "size"} of the QEMU every member should run, once the lead enabled it (boot-tested first); else None."""
        try:
            with open(os.path.join(TWINAX_QEMU_DIR, "enabled.json")) as f:
                e = json.load(f)
            path, size = self.image_file("twinaxqemu", str(e["version"]), str(e["file"]))
            return {"version": str(e["version"]), "file": str(e["file"]), "size": size}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def agent_pkg(self, m):
        """{"version", "file", "size", "sha256"} of the agent member `m` should run (the master's current release, through
        its in-app update), else None: one member first, the rest once it runs the new agent healthy (l6g_update). Never
        raises: no update is better than a heartbeat that fails."""
        try:
            import l6g_update
            own = lambda o: o.id == clusterspec.MASTER or bool((o.caps or {}).get("agent_port"))
            if not m or own(m):              # this server's own agent comes with the master's own update (install_commands):
                return None                  # never offered by heartbeat, nor counted as the first member (full review 12-06, C19)
            every = [{"id": o.id, "state": o.state, "caps": o.caps or {}} for o in self.store.all() if not own(o)]
            return l6g_update.agent_offer(m.id, m.caps or {}, members=every, installed=l6g_update.installed_version())
        except Exception:
            return None

    def probe_peers(self, mid):
        """The addresses this member should test: the master's, and every address of the other members that can take devices
        (the typed one, the dial one and the advertised ones), except the member's own."""
        me = self.store.get(mid)
        mine = {a for a in ([me.addr, me.dial, *me.addrs] if me else []) if a}
        peers = [me.via if me else None]
        for m in self.store.all():
            if m.id != mid and m.state in STOPPABLE:
                peers += self._cands(m)
        return sorted({p for p in peers if p and p not in mine})

    def probe_rows(self, mid):
        """The addresses of probe_peers, each with the port and certificate of the agent that must answer there."""
        whose = {a: m for m in self.store.all() if m.id != mid and m.fp and m.state in STOPPABLE for a in self._cands(m)}
        return [{"peer": p, **({"port": int((whose[p].caps or {}).get("agent_port") or self.agent_port), "fp": whose[p].fp} if p in whose else {})}
                for p in self.probe_peers(mid)]

    # ---- one path per pair of members: which address of b does a use (probes decide; no probe yet = the typed address)
    def _pick(self, a, b):
        """(address of b that a should use or None, known): None with known=True = a probed every address of b and none worked."""
        mb = self.store.get(b)
        if not mb:
            return None, False
        cands = self._cands(mb)
        probes = {p["peer"]: p for p in (self.reports.get(a) or {}).get("probes", [])}
        seen = [probes[x] for x in cands if x in probes]
        if not seen:
            return (mb.dial or mb.addr or None), False
        ok = [p for p in seen if p["ok"]]
        if not ok:
            return None, True
        # one where that machine's own agent answered; else one where nothing else did (an agent just restarting, a
        # firewall, an older agent that does not say); a stranger's only when there is no other
        ok = [p for p in ok if p.get("who")] or [p for p in ok if p.get("who") is None] or ok
        # one that carries full-size packets, when there is one: a stranger past the internet box answered small pings at a
        # peer's Docker address, faster than the peer on the LAN, and the tunnels ended there (12-25)
        ok = [p for p in ok if p["mtu"]] or ok
        rtt = lambda p: p["rtt_ms"] if p["rtt_ms"] is not None else 9999.0
        best = min(ok, key=lambda p: (rtt(p), p["mtu"] != 1600))
        cur = probes.get(self._path.get((a, b)))
        if cur in ok and cur is not best and not rtt(best) < rtt(cur) / 2:      # sticky: switch only when clearly better
            best = cur
        return best["peer"], True

    def path_addr(self, a, b):
        """The address of member b that member a dials (the one its devices' tunnels use); None = no working address."""
        addr, _ = self._pick(a, b)
        if addr:
            self._path[(a, b)] = addr
        return addr

    def reachable(self, a, b):
        """Can the two machines carry a cable between them? The master side is always taken as reachable (the members talk
        to it); between members, neither direction may be known dead (no probe yet counts as reachable)."""
        if a == b or clusterspec.MASTER in (a, b):
            return True
        return all(self._pick(x, y)[0] is not None for x, y in ((a, b), (b, a)))

    def cant_reach(self, mid):
        """Names of the usable members that member `mid` has no path to (for its tile)."""
        return sorted(m.name for m in self.store.all() if m.id != mid and m.state in USABLE and not self.reachable(mid, m.id))

    def _paths_changed(self, cn):
        """After member cn's probe report: the tunnel ends of its devices follow the chosen paths, in place (a pair with no
        working address keeps its old end: it cannot carry traffic anyway, and it is back when a path returns)."""
        mapping = {}
        for b in self.store.all():
            new = self.path_addr(cn, b.id) if b.id != cn and b.state in STOPPABLE else None
            if new:
                mapping.update({x: new for x in self._cands(b)})
        if mapping:
            self.desired.remap(cn, mapping)
        stale = self._stale_ends(cn)
        if stale and self.on_stale_ends and self.now() - self._healed.get(cn, -10**9) >= 60:
            self._healed[cn] = self.now()
            try:
                self.on_stale_ends(cn, stale)
            except Exception:
                log.exception("the stale tunnel ends of %s were not handed on", cn)

    def _stale_ends(self, cn):
        """{lab: one of its nodes} of member cn's devices with a tunnel end at one of cn's own addresses, or at an address no
        machine offers any more: the map above cannot fix those (the address alone does not say which machine the cable
        meant), the lab's ports are worked out again from the placement. 12-14, LF-10: server-1's ends stayed on a VM
        bridge both machines have after the address list that hid it was fixed."""
        me = self.store.get(cn)
        if not me:
            return {}
        others = [b for b in self.store.all() if b.id != cn]
        good = {b.via for b in self.store.all()} | {x for b in others for x in (*self._cands(b), b.dial, b.addr)}
        mine = {me.addr, me.dial, *me.addrs} - {me.via}     # the master's address as cn sees it: its same-host pair
        out = {}
        for e in self.desired.get(cn)["devices"]:
            if any(r in mine or r not in good for p in e.get("ports") or [] for r in p.get("net_remotes") or []):
                out.setdefault(e["lab"], int(e["node"]))
        return out

    # ---- console records of devices on members: asked in the heartbeat's answer, answered by the agent's own POST
    # (agents dial the master, never the reverse: no new port on a member, same certificate check as everything else)
    def console_op(self, mid, op, lab, node=0, on=True, wait=8.0):
        """Ask a member's recorder to switch a lab's recording ("record") or delete a device's record ("clear"), through the
        console channel its heartbeat carries (audit CB-26). -> True only when its recorder says it did that very thing: an
        agent before 0.7.19 reads every ask as a read and answers "ok" (review 6 round 2, item 4)."""
        if self._unusable(self.store.get(mid), False):
            return False
        ev = threading.Event()
        with self.console_lock:
            self.console_n += 1
            rid = f"c{self.console_n}"
            self.console_wants.setdefault(mid, {})[rid] = {"id": rid, "op": op, "lab": lab, "node": int(node), "on": bool(on)}
            self.console_got[rid] = [ev, None]
        try:
            ev.wait(wait)
        finally:
            with self.console_lock:
                self.console_wants.get(mid, {}).pop(rid, None)
                got = self.console_got.pop(rid, [None, None])[1]
                if op == "clear" and got is None:          # the member may still do it: its late "ok" forgets the moved text
                    self.console_late[rid] = (mid, lab, int(node))
                    while len(self.console_late) > 64:     # (one never answered is not kept for ever)
                        self.console_late.pop(next(iter(self.console_late)))
        return bool(got and got.get("ok") and got.get("op") == op)

    def console_read(self, mid, lab, node, boot=None, offset=0, limit=1 << 18, wait=8.0):
        """One boot of a member device's console record. -> {boot, boots, offset, next, data, first_line, info} or {"missing": why}."""
        bad = self._unusable(self.store.get(mid), False)
        if bad:
            return {"missing": bad}
        ev = threading.Event()
        with self.console_lock:
            self.console_n += 1
            rid = f"c{self.console_n}"
            self.console_wants.setdefault(mid, {})[rid] = {"id": rid, "lab": lab, "node": int(node), "boot": boot, "offset": int(offset or 0),
                                                           "limit": min(int(limit or 1), 1 << 18)}
            self.console_got[rid] = [ev, None]
        try:
            ev.wait(wait)
        finally:
            with self.console_lock:
                self.console_wants.get(mid, {}).pop(rid, None)
                got = self.console_got.pop(rid, [None, None])[1]
        if not got:
            return {"missing": "the machine this device runs on did not answer in time"}
        if not got.get("ok"):
            return {"missing": "no console record on the machine this device runs on (its recorder is not running)"}
        import base64
        try:
            data = base64.b64decode(got.get("data") or "")
        except ValueError:
            data = b""
        return {"boot": got.get("boot"), "boots": got.get("boots") or [], "offset": got.get("offset") or 0, "next": got.get("next") or 0,
                "data": data, "first_line": str(got.get("first_line") or ""), "info": got.get("info") or []}

    def config_read(self, mid, lab, node, wait=20.0):
        """A device's saved config, read from its own files by the machine that holds them (a Dynamips router's NVRAM,
        by agent/dynrun.export_config: running or stopped), asked through the channel its heartbeat carries, like a
        console read. -> {"config": text} or {"missing": why}. An agent that does not know the request reads it as a
        console read and never answers `op: config`: told apart by that, never taken for a config."""
        bad = self._unusable(self.store.get(mid), False)
        if bad:
            return {"missing": bad}
        ev = threading.Event()
        with self.console_lock:
            self.console_n += 1
            rid = f"c{self.console_n}"
            self.console_wants.setdefault(mid, {})[rid] = {"id": rid, "op": "config", "lab": lab, "node": int(node)}
            self.console_got[rid] = [ev, None]
        try:
            ev.wait(wait)
        finally:
            with self.console_lock:
                self.console_wants.get(mid, {}).pop(rid, None)
                got = self.console_got.pop(rid, [None, None])[1]
        if not got:
            return {"missing": "the machine that holds this device did not answer in time"}
        if got.get("op") != "config":
            return {"missing": "the agent on the machine that holds this device cannot read a saved config from its files: update that machine's agent"}
        if not got.get("ok"):
            return {"missing": str(got.get("why") or "its saved config could not be read on the machine that holds it")[:300]}
        import base64
        try:
            raw = base64.b64decode(got.get("data") or "", validate=True)
            if got.get("info") == "nvram":                  # an IOL device's NVRAM as it is: cfgrunner reads its config
                return {"nvram": raw}
            return {"config": raw.decode("utf-8", "replace")}
        except ValueError:
            return {"missing": "the machine that holds this device sent a saved config that cannot be read"}

    PAGE = 180 << 10                                        # bytes of console text per page (one page rides in one heartbeat answer)

    def console_all(self, mid, lab, node, cap=8 << 20):
        """The whole current boot of a device's record on `mid` (the master itself or a member), read page by page."""
        import conrecm
        read = (lambda b, o: conrecm.read_local(lab, node, b, o, self.PAGE)) if mid == clusterspec.MASTER else \
               (lambda b, o: self.console_read(mid, lab, node, b, o, self.PAGE))
        out, boot, off = bytearray(), None, 0
        while len(out) < cap:
            got = read(boot, off)
            if "missing" in got or not got.get("data"):
                break
            out += got["data"]
            boot, off = got["boot"], got["next"]
        return bytes(out)

    def console_move(self, lab, node, src, dst):
        """After a live move: what the device printed on `src` in this boot is put in front of its record on `dst`, so the
        boot reads as one from its first byte wherever the device is now. Runs in the background; never raises."""
        moving = None
        try:
            if dst in (None, clusterspec.MASTER) or src == dst:
                return 0                                   # a device that lands on the master restarts: that is a new boot
            moving = [lab, int(node), False, dst]
            with self.console_lock:                        # a delete while the source is read marks it (_forget_moved)
                self.console_moving.append(moving)
            with self._labs_lock:                          # deleted before (the source may not have removed it yet), and not
                gone = lab in self._labs["deleted"]        # made again and moved here since
            if gone and self.placement.member_of(lab, node) != dst:
                return 0
            data = self.console_all(src, lab, node)
            if not data:
                return 0
            with self.console_lock:
                if moving[2]:
                    return 0
                mid = f"m{uuid.uuid4().hex}"        # never one of before a restart of this service: a recorder takes each id once
                parts = [data[i:i + self.PAGE] for i in range(0, len(data), self.PAGE)]
                import base64
                self.console_imports.setdefault(dst, []).extend(
                    {"id": mid, "lab": lab, "node": int(node), "seq": i, "last": i == len(parts) - 1, "data": base64.b64encode(p).decode()}
                    for i, p in enumerate(parts))
            return len(data)
        except Exception:
            log.exception("console record of %s/%s did not follow its move", lab, node)
            return 0
        finally:
            with self.console_lock:                        # (by identity: two moves of one device are equal lists)
                self.console_moving[:] = [m for m in self.console_moving if m is not moving]

    def _forget_moved(self, lab, node=None, mid=None, wiped=False):
        """The records of a lab (or of one device on `mid`) are deleted: what still waits here of their moved text is not
        sent after them, or it would come back. `wiped`: with the disk on `mid`. With console_lock held."""
        for cn, q in self.console_imports.items():
            if mid in (None, cn):
                q[:] = [p for p in q if p["lab"] != lab or node not in (None, p["node"])]
        for m in self.console_moving:                       # on whichever machine: the source may be the one that deleted
            if m[0] == lab and node in (None, m[1]) and (not wiped or m[3] == mid):     # (a live move wipes its source: that text goes on)
                m[2] = True

    def console_answer(self, cn, body):
        """The agent's answers to console reads, and its confirmations of imported pages. Only the member that was asked can answer."""
        self._member(cn)
        n = 0
        for a in body.get("imported") or []:
            if isinstance(a, dict):
                with self.console_lock:
                    q = self.console_imports.get(cn) or []
                    if q and q[0]["id"] == a.get("id") and q[0]["seq"] == a.get("seq"):
                        q.pop(0)
                        n += 1
        for a in body.get("results") or []:
            if not isinstance(a, dict):
                continue
            with self.console_lock:
                rid = str(a.get("id"))
                if rid in self.console_wants.get(cn, {}) and rid in self.console_got:
                    w = self.console_wants[cn].pop(rid)
                    if w.get("op") == "clear" and a.get("ok") and a.get("op") == "clear":
                        self._forget_moved(w["lab"], w["node"], cn)
                    self.console_got[rid][1] = a
                    self.console_got[rid][0].set()
                    n += 1
                elif self.console_late.get(rid, (None,))[0] == cn:     # a clear answered after its wait ran out
                    _, lab, node = self.console_late.pop(rid)
                    if a.get("ok") and a.get("op") == "clear":
                        self._forget_moved(lab, node, cn)
                    n += 1
        return {"ok": True, "taken": n}

    def on_device_failed(self, lab, node, reason, oom=None):
        """A device on a member stopped by itself. The live engine tells every open editor (set here late: the cluster
        module loads without it in tests and on a master that has no lab engine yet). `oom`: the kernel ended it for
        memory (wall | own | host), and the editors are told that, not "stopped on its own"."""
        live = sys.modules.get("live")
        if live is not None and hasattr(live, "remote_gone"):
            live.remote_gone(lab, node, reason, **({"oom": oom} if oom else {}))

    def report(self, cn, body):
        """What the agent runs now and its image copies. Bad entries are dropped, not trusted."""
        if body.get("id") not in (None, cn):
            raise PermissionError("certificate does not match the member id")
        self._member(cn)
        me, running = self.store.get(cn), []
        host = ((me.caps or {}).get("hostname") or me.name) if me else None
        for e in body.get("running") or []:
            try:
                if isinstance(e, dict) and isinstance(e.get("lab"), str) and e.get("state") in REPORT_STATES:
                    row = {"lab": e["lab"], "node": int(e["node"]), "state": e["state"], "reason": iolicence.plain(str(e.get("reason") or ""), host)[:300]}
                    if isinstance(e.get("machine"), str):
                        row["machine"] = e["machine"][:60]             # the machine type it runs with (decides live or quick)
                    if isinstance(e.get("romsize"), int) and 0 <= e["romsize"] <= 1 << 26:
                        row["romsize"] = e["romsize"]                  # its cards' ROM size (a live move's target takes the same)
                    if e.get("rec") is True:
                        row["rec"] = True                              # its console goes through that machine's recorder
                        if e.get("ready_pattern") is True:
                            row["ready_pattern"] = True                # and that recorder looks for its readiness line
                    if isinstance(e.get("cpu_s"), (int, float)) and not isinstance(e.get("cpu_s"), bool) and e["cpu_s"] >= 0:
                        row["cpu_s"] = round(float(e["cpu_s"]), 3)     # its CPU time so far (the ordered start's own samples)
                    if e.get("frozen") is True:
                        row["frozen"] = True                           # the freeze verb holds it
                    if e.get("waits") is True:
                        row["waits"] = True                            # failed and waiting for the user (not parked for a return)
                    if e.get("oom") in ("wall", "own", "host"):
                        row["oom"] = e["oom"]                          # the kernel ended it for memory (reserve.py)
                    if isinstance(e.get("cloud_wait"), str) and e["cloud_wait"]:
                        row["cloud_wait"] = e["cloud_wait"][:300]      # its cloud's relay waits on its peer (outside.relay)
                    if isinstance(e.get("disk_wait"), str) and e["disk_wait"]:
                        row["disk_wait"] = e["disk_wait"][:300]        # QEMU holds it: that machine's disk is full (final audit A-01)
                    d0 = e.get("day0")
                    if isinstance(d0, dict) and d0.get("result") in ("applied", "failed", "skipped"):
                        row["day0"] = {"result": d0["result"], "reason": str(d0.get("reason") or "")[:300],
                                       "files": [str(x)[:64] for x in (d0.get("files") or [])[:32]] if isinstance(d0.get("files"), list) else [],
                                       "boot": d0.get("boot") if isinstance(d0.get("boot"), (int, float)) and not isinstance(d0.get("boot"), bool) else None}
                    if isinstance(e.get("cpu_mask"), list):
                        row["cpu_mask"] = [str(f)[:24] for f in e["cpu_mask"][:60]]     # CPU flags it was started without (cpumask.py)
                    if isinstance(e.get("ready"), (int, float)) and not isinstance(e.get("ready"), bool) and e["state"] == "running":
                        row["ready"] = round(float(e["ready"]), 3)       # its console said so, that many seconds into its boot (step 5c)
                        if isinstance(e.get("ready_late"), str) and e["ready_late"]:
                            row["ready_late"] = e["ready_late"][:20]     # ready, but that is not its time to ready: no measurement
                        if isinstance(e.get("ready_boot"), int) and not isinstance(e.get("ready_boot"), bool):
                            row["ready_boot"] = e["ready_boot"]          # the recorder's boot number of that readiness
                    links = {str(int(i)): str(s)[:8] for i, s in list((e.get("links") or {}).items())[:256]
                             if isinstance(s, str) and str(i).isdigit()} if isinstance(e.get("links"), dict) else {}
                    if links:
                        row["links"] = links                           # link values true on each port there (linkend.sig)
                    if isinstance(e.get("links_bad"), dict) and e["links_bad"]:      # {port: why its link values are not true}
                        row["links_bad"] = {str(int(i)): str(s)[:200] for i, s in list(e["links_bad"].items())[:256] if str(i).isdigit()}
                    if isinstance(e.get("counters"), dict):            # the kernel's counters of each cabled port there
                        cnt = {}
                        for i, c in list(e["counters"].items())[:256]:
                            try:                               # a bad figure costs that port's counters, never the device's row
                                if str(i).isdigit() and isinstance(c, dict):
                                    cnt[str(int(i))] = {d: {f: int((c.get(d) or {}).get(f) or 0) for f in ("bytes", "packets", "drops")}
                                                        for d in ("tx", "rx")}
                            except (TypeError, ValueError, AttributeError):
                                continue
                        if cnt:
                            row["counters"] = cnt
                    if isinstance(e.get("addrs"), dict):               # {port: the address the device said there} (agent/webgate.py)
                        row["addrs"] = {str(int(i)): str(a) for i, a in list(e["addrs"].items())[:256]
                                        if str(i).isdigit() and re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", str(a))}
                    for k in ("cpu_pct", "mem_mb", "mem_max_mb", "wall_used_mb", "up_s", "rec_bytes"):   # per-device figures
                        if isinstance(e.get(k), (int, float)) and not isinstance(e.get(k), bool):
                            row[k] = round(float(e[k]), 1) if k == "cpu_pct" else int(e[k])
                    running.append(row)
            except (TypeError, ValueError):
                continue
        images = {}
        for k, v in (body.get("images") or {}).items():
            if isinstance(v, dict):
                images[str(k)[:200]] = {"state": str(v.get("state") or "")[:20], "done": int(v.get("done") or 0),
                                        "total": int(v.get("total") or 0), "reason": str(v.get("reason") or "")[:300]}
        probes = []
        for p in body.get("probes") or []:
            if isinstance(p, dict) and isinstance(p.get("peer"), str):
                rtt, mtu = p.get("rtt_ms"), p.get("mtu")
                probes.append({"peer": p["peer"][:64], "ok": bool(p.get("ok")), "rtt_ms": float(rtt) if isinstance(rtt, (int, float)) else None,
                               "mtu": int(mtu) if isinstance(mtu, (int, float)) else None,
                               **({"who": p["who"]} if isinstance(p.get("who"), bool) else {})})
        migs = [{"id": str(x["id"])[:40], "role": str(x.get("role") or "")[:10], "state": str(x.get("state") or "")[:30], "pct": int(x.get("pct") or 0),
                 "reason": str(x.get("reason") or "")[:300], **({"declined": True} if x.get("declined") is True else {})}
                for x in (body.get("migrations") or []) if isinstance(x, dict) and x.get("id")][:20]
        v = body.get("v")
        try:
            done = [(str(w[0]), int(w[1])) for w in (body.get("wiped") or [])[:500] if isinstance(w, list) and len(w) == 2]
        except (TypeError, ValueError):
            done = []
        if done:
            self.desired.wiped(cn, done, v if isinstance(v, int) and not isinstance(v, bool) else None)
        if self.on_ready:                              # a device there whose console has just said it is ready (step 5c)
            for e in running:
                if e.get("ready") is not None:
                    try:
                        self.on_ready(e["lab"], e["node"], e["ready"], cn, e.get("ready_late"), e.get("ready_boot"))
                    except Exception:
                        log.exception("ready hook")
        if self.on_links:                              # what a member made true of a link changed: the link may be settled now
            had = {(e["lab"], e["node"]): e.get("links") for e in (self.reports.get(cn) or {}).get("running", [])}
            for e in running:
                if e.get("links") and e.get("links") != had.get((e["lab"], e["node"])):
                    try:
                        self.on_links(e["lab"], e["node"], cn, e["links"])
                    except Exception:
                        log.exception("links hook")
        if self.on_day0:                               # what became of a device's day-0 files at its start there (step 7)
            for e in running:
                if e.get("day0"):
                    try:
                        self.on_day0(e["lab"], e["node"], cn, e["day0"])
                    except Exception:
                        log.exception("day-0 hook")
        if self.on_machine:                            # a saved machine type its QEMU does not have: said, never silent (M66)
            asked = {(x["lab"], int(x["node"])): saved_machine(((x.get("qemu") or {}).get("options")) or "")
                     for x in (self.desired.get(cn) or {}).get("devices", []) if x.get("type") == "qemu"}
            for e in running:
                want = asked.get((e["lab"], e["node"]))
                if want and e.get("machine") and e["machine"] != want and e["state"] == "running":
                    try:
                        self.on_machine(e["lab"], e["node"], cn, want, e["machine"])
                    except Exception:
                        log.exception("machine type hook")
        for field, hook in (("cloud_wait", self.on_cloud_wait), ("disk_wait", self.on_disk_wait)):
            if not hook:
                continue
            # a TAP or UDP cloud whose peer is held or unreachable, a guest a full disk holds: said in the lab;
            for e in running:                          # a device not running is forgotten (None): its next start says it again
                try:
                    hook(e["lab"], e["node"], cn, str(e.get(field) or "") if e.get("state") in ("starting", "running") else None)
                except Exception:
                    log.exception("%s hook", field)
            now_here = {(e["lab"], e["node"]) for e in running}   # a device gone from this machine's report (moved, wiped):
            for e in (self.reports.get(cn) or {}).get("running", []):    # forgotten too, so a return there says it again
                if (e["lab"], e["node"]) not in now_here:
                    try:
                        hook(e["lab"], e["node"], cn, None)
                    except Exception:
                        log.exception("%s hook", field)
        self._note_runs(cn, running, first=self.reports.get(cn) is None)
        was = {(e["lab"], e["node"]): e["state"] for e in (self.reports.get(cn) or {}).get("running", [])}
        was_oom = {(e["lab"], e["node"]): e.get("oom") for e in (self.reports.get(cn) or {}).get("running", [])}
        first = self.reports.get(cn) is None                   # this server's first report from it since it (re)started
        died = [(e["lab"], e["node"], e.get("reason") or "", e.get("oom")) for e in running
                if e["state"] == "failed" and (was.get((e["lab"], e["node"])) in ("starting", "running")
                                               # level-triggered after a restart of this server (audit M-18): the edge was never
                                               # seen; only a device waiting for the user counts, never one parked for this
                                               # server's announced shutdown, which its agent starts again itself (N-5)
                                               or first and e.get("waits") and self.desired.has(cn, e["lab"], e["node"]))]
        # the agent says first that it ended, then (once it read the kernel's line) that it was ended for memory: the
        # editors are told again, with that reason
        later = [(e["lab"], e["node"], e.get("reason") or "", e["oom"]) for e in running
                 if e["state"] == "failed" and e.get("oom") and was.get((e["lab"], e["node"])) == "failed" and not was_oom.get((e["lab"], e["node"]))]
        stale = {}
        # all of them: past the 100th a device read as "its copy reached here" and started elsewhere from an older disk
        # (final review 12-09, C21). shortcut: no cut at all, a machine holds a few thousand device folders at most
        for x in (body.get("data_failed") or []):              # bad entries are dropped, the good ones kept
            try:
                if isinstance(x, list) and len(x) == 3:
                    stale[(str(x[0]), int(x[1]))] = str(x[2])[:200]
            except (TypeError, ValueError):
                continue
        late = {}
        for x in (body.get("data_late") or []):
            try:
                if isinstance(x, list) and len(x) == 3:
                    late[(str(x[0]), int(x[1]))] = max(0, min(99, int(x[2])))
            except (TypeError, ValueError):
                continue
        self.reports[cn] = {"at": self.now(), "v": int(v) if isinstance(v, (int, float)) else None, "running": running, "images": images,
                            "probes": probes[:80], "migrations": migs, "data_failed": stale, "data_late": late}
        me = self.store.get(cn)
        going = (bool(me) and me.state in GOING.values()) or bool(self.hold().get("park"))   # or this server shutting down: its
                                                       # members parked them; they are still wanted at its return (Fable 12-03)
        for lab, node, reason, oom in died:            # it ran on that member and stopped by itself: the lab's editors are told, as for a local device
            if going:                                  # the member said it reboots, sleeps or powers off: its devices end with it and its
                continue                               # boot starts them again; never "crashed" (review of 5a, item 2)
            self.died_why[(cn, lab, int(node))] = reason or "the device stopped on its own"     # a start's wait says it (review 3, item 1)
            # and it is no longer wanted there: a crashed device stays stopped (engine spec, Q7). Left on the list, the member
            # started it again at its agent's next restart or the machine's next boot, and a Start pressed meanwhile found it
            # "failed" on the list and failed with it
            try:
                self.unwant(cn, lab, node, f"it stopped by itself there: {reason or 'no reason given'}",
                            ran=not self._ended_as_started(cn, lab, node))
            except RuntimeError as e:                  # the list cannot be written (fail-stop, D-1): the crash is still told
                log.error("%s/%s: %s", lab, node, e)
            try:
                if oom:
                    self.on_device_failed(lab, node, reason, oom=oom)
                else:
                    self.on_device_failed(lab, node, reason)
            except Exception:
                log.exception("device failure of %s/%s not announced", lab, node)
        for lab, node, reason, oom in later:
            self.died_why[(cn, lab, int(node))] = reason
            try:
                self.on_device_failed(lab, node, reason, oom=oom)
            except Exception:
                log.exception("memory end of %s/%s not announced", lab, node)
        self._paths_changed(cn)
        return {"ok": True}

    def _note_runs(self, cn, running, first=False):
        """How long each device of this member's report has run there, for _ended_as_started. `first`: this server's
        first report from it since it (re)started: a device already past "starting" there was not started under this
        server's eyes and counts as having run (review 12-11: a VM ended for memory during a restart read as brief)."""
        now, here = self.now(), set()
        def ran(e):                                             # "starting" is also an image on its way there: that writes nothing
            try:                                                # of the device's own (readers 12-15, W3)
                return e["state"] == "running" or e["state"] in RUNNING_STATES and float(e.get("up_s") or 0) >= BRIEF_S
            except (TypeError, ValueError):
                return False
        self.desired.seen(cn, {(e["lab"], int(e["node"])) for e in running if ran(e)})
        for e in running:
            k = (cn, e["lab"], int(e["node"]))
            here.add(k)
            r = self.ran.get(k)
            if r is None or (r[3] in ("failed", "stopped") and e["state"] in ("starting", "running")):
                r = self.ran[k] = [now, now - BRIEF_S if first and e["state"] != "starting" else None, 0.0, None]   # a new run there
            if e["state"] == "running" and r[1] is None:
                r[1] = now
            try:
                r[2] = max(r[2], float(e.get("up_s") or 0))
            except (TypeError, ValueError):
                pass
            r[3] = e["state"]
        for k in [k for k in list(self.ran) if k[0] == cn and k not in here]:
            self.ran.pop(k, None)

    def _ended_as_started(self, mid, lab, node):
        """It ended on `mid` before it ran there for BRIEF_S (by this server's look and by its agent's up_s): nothing it
        holds there is newer than what it started from, so that machine must not become the only one allowed to start it
        (12-11: R1, an IOL with no licence line for the Mac's name, ended there in 2 s and could then start nowhere). A
        device this server never saw there (a restart since) counts as having run: its newest state may be there."""
        r = self.ran.get((mid, lab, int(node)))
        if r is None:
            return False
        return r[2] < BRIEF_S and (r[1] is None or self.now() - r[1] < BRIEF_S)

    def progress(self, mid):
        return (self.reports.get(mid) or {}).get("images", {})

    def is_running_remote(self, lab, node):
        return any(e["lab"] == lab and e["node"] == int(node) and e["state"] in RUNNING_STATES
                   for r in list(self.reports.values()) for e in r["running"])

    # ---- what the rest of twinax needs to know about devices on members
    def unknown(self, lab=None):
        """"" when what runs of `lab` (an id; None: every lab) is known on every machine; else why not, as one sentence. A
        machine whose wanted list holds a device of it must have reported since this service started (the reports are
        memory only) and answer, or have stopped them by itself by now (placement.stops_in). Read as "nothing runs" before,
        so a running device could be deleted, edited, its lab renamed or its snapshot restored under it (audit 12-13,
        A1-03, B1-14, T-04)."""
        for m in self.store.all():
            if not any(lab is None or e.get("lab") == lab for e in self.desired.get(m.id)["devices"]):
                continue
            if self._unusable(m, False):
                if placement_mod.stops_in(m, now=self.now) > 0:
                    return f"{m.name} does not answer and may still run devices of this lab: try again once it answers"
                continue
            if self.reports.get(m.id) is None:
                return f"what runs on {m.name} is not known yet (twinax lab started a moment ago): try again in a few seconds"
        return ""

    def running_remote(self, lab, wanted_only=False):
        """Node ids of this lab that run on a member that answers (their reports); `unavailable` has the others.
        `wanted_only`: only those still on that member's wanted list (a copy being stopped is not "already running" for a
        start: review 2 of part 5a, item 1)."""
        return {e["node"] for mid, r in list(self.reports.items()) if not self._unusable(self.store.get(mid), False)
                for e in r["running"] if e["lab"] == lab and e["state"] in RUNNING_STATES
                and (not wanted_only or self.desired.has(mid, lab, e["node"]))}

    def traffic_rows(self, lab):
        """{node: its report's entry + the report's time `at`} for this lab's devices running on a member that answers: the
        canvas's traffic (live.r_traffic) measures a member's counters against that time; a member that stopped answering
        gives none (review 12-02: its last rates were answered forever)."""
        return {str(e["node"]): {**e, "at": r.get("at")} for mid, r in list(self.reports.items())
                if not self._unusable(self.store.get(mid), False)
                for e in r["running"] if e["lab"] == lab and e["state"] in RUNNING_STATES}

    def running_entries(self, every=False):
        """Every device running on a member that answers (its report's entry: lab, node, mem_mb, ...). every: also what a
        member that does not answer now said last (a check that nothing runs: it may still run them; 12-09, C16)."""
        return [e for mid, r in list(self.reports.items()) if every or not self._unusable(self.store.get(mid), False)
                for e in r["running"] if e["state"] in RUNNING_STATES]

    def running_counts(self):
        """{lab id: devices running on members that answer} (their reports), for the lab list's counts."""
        out = {}
        for e in self.running_entries():
            out[e["lab"]] = out.get(e["lab"], 0) + 1
        return out

    def running_on_host(self, lab):
        """Node ids of this lab that the agent on this server's own machine reports running (its ports are here)."""
        here = {m.id for m in self.store.all() if (m.caps or {}).get("agent_port")}
        return {e["node"] for mid, r in list(self.reports.items()) if mid in here
                for e in r["running"] if e["lab"] == lab and e["state"] in RUNNING_STATES}

    def unavailable(self, lab):
        """{node: reason} for devices that are on a member that does not answer: shown like stopped, never waited on."""
        out = {}
        for mid in {m for m in self.placement.lab(lab).values() if m != clusterspec.MASTER}:
            bad = self._unusable(self.store.get(mid), False)
            if not bad:
                continue
            held = {e["node"] for e in self.desired.get(mid)["devices"] if e["lab"] == lab}
            held |= {e["node"] for e in (self.reports.get(mid) or {}).get("running", []) if e["lab"] == lab and e["state"] in RUNNING_STATES}
            out.update({int(n): bad for n in held})
        return out

    # ---- automatic placement (plan 3)
    @staticmethod
    def clear_down_mark(d=None):
        """At the service's start: a "down" mark a soft-reboot left (it keeps /run) parked every device on every member at
        each heartbeat, for good: no lab came back until a full reboot (audit 12-13, E1b-01; the old service's start did
        this). -> True when one was there."""
        try:
            os.remove(os.path.join(d or HOLD_DIR, "down"))
            return True
        except OSError:
            return False

    def hold(self, d=None):
        """This server is going to sleep (members freeze their devices until it wakes) or down (they stop them): its own
        hook left the word in HOLD_DIR; every heartbeat reply carries it, so each member hears within one beat."""
        d = d or HOLD_DIR
        if os.path.exists(os.path.join(d, "down")):
            return {"park": "the server was shut down: stopped here, the disk is kept"}
        return {"frozen": True} if os.path.exists(os.path.join(d, "sleeping")) else {}

    def _host_label(self, m):
        """The agent beside the master is the master's own machine, not one more: say so wherever members are listed."""
        return {"name": f"{socket.gethostname()} (this server)", "host_agent": True} if (m.caps or {}).get("agent_port") else {}

    def has_usable_satellite(self):
        """False on a single machine: then nothing is scored or admitted and the old start path runs unchanged."""
        return any(m.state in USABLE for m in self.store.all())

    def pool_members(self):
        """Every machine as the planner sees it (autoplace.plan)."""
        out, lic, covered = [], {}, iolicence.hosts(self.iourc)
        everyone = [self.local()] + self.store.all()
        for m in everyone if covered else ():             # {machine: its name in the licence file}, of those that can run IOL
            c = m.caps or {}
            if c.get("iol"):
                lic[m.id] = (socket.gethostname() if m.id == "master" or c.get("agent_port") else c.get("hostname") or m.name) in covered
        for m in everyone:
            c, r = m.caps or {}, m.res or {}
            out.append({"id": m.id, "name": m.name, "state": m.state, "free_mb": r.get("ram_free_mb"), "total_mb": c.get("ram_mb"),
                        "caps": c, "load": r.get("load1"), "refused": self.refused(m.id),
                        "no_iol_key": any(lic.values()) and lic.get(m.id) is False,      # with no key for any machine, each is tried
                        "wall": r.get("wall") if isinstance(r.get("wall"), dict) else None})      # live only: never 10 min old caps
        return out                                       # "the master" builds nothing itself: its own agent is one of the members

    def cpu_mask_of(self, mid):
        """The CPU flags a `-cpu host` device on machine `mid` must be started without: those it has and another same-maker machine
        of the cluster lacks (cpumask.py). [] when every same-maker machine has them all."""
        import cpumask
        pool = [p for p in self.pool_members() if p["state"] in ("healthy", "degraded")]
        me = next((p for p in pool if p["id"] == mid), None)
        if not me:
            return []
        c = me["caps"] or {}
        return cpumask.mask_for(c.get("cpu_vendor"), c.get("cpu_flags"), [p["caps"] or {} for p in pool if p["id"] != mid])

    def image_cached(self, mid, image):
        if mid == clusterspec.MASTER:
            return True
        return ((self.reports.get(mid) or {}).get("images", {}).get(f"qemu/{image}") or {}).get("state") == "ready"

    # ---- what a device itself refused on a machine (plan 5b: an IOL image where the user's licence does not cover that machine)
    def _refusals_file(self):
        return os.path.join(self.dir, "refusals.json")

    def _read_refusals(self):
        try:
            with open(self._refusals_file()) as f:
                d = json.load(f)
            return {str(i): {str(m): str(w) for m, w in v.items()} for i, v in d.items() if isinstance(v, dict)}
        except (OSError, ValueError, AttributeError):
            return {}

    def _write_refusals(self):
        tmp = self._refusals_file() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self._refused, f)
        os.replace(tmp, self._refusals_file())

    def learn(self, mid, image, pattern, res):
        """After a start of `image` on member `mid`. A start that worked forgets a refusal; one the device itself refused
        (its last words match the type's `refusal.pattern`) is remembered for that image on that machine: the automatic
        placement then leaves that machine out for that image, and only for it. A pin there is still the user's word
        (the licence may have been put right since): it is tried, and the device's own sentence comes back if it refuses."""
        if not image or not mid:
            return
        had = (self._refused.get(image) or {}).get(mid)
        if res.get("ok"):
            if had:
                self._refused[image].pop(mid, None)
                if not self._refused[image]:
                    del self._refused[image]
                self._write_refusals()
                log.info("image %s runs on %s again: its refusal there is forgotten", image, self._name(mid))
            return
        why = str(res.get("reason") or "")
        try:
            hit = bool(pattern) and re.search(pattern, why)
        except (re.error, OverflowError):
            hit = False
        if hit and had != why:
            self._refused.setdefault(image, {})[mid] = why[:300]
            self._write_refusals()
            log.info("image %s refused to run on %s (%s): not chosen there automatically until it runs there", image, self._name(mid), why[:120])

    def data_late(self, mid, lab, node):
        """Percent sent of the last copy of a stopped device that member `mid` is still sending, or None. This server's own no
        (507: its disk is full, 500) is not "on its way": the member asks again for half an hour, and a move stood still with
        its device down as long (Duet V-16)."""
        if re.search(r"(^|: )50[07] ", self.data_failed(mid, lab, node) or ""):
            return None
        return ((self.reports.get(mid) or {}).get("data_late") or {}).get((lab, int(node)))

    def data_failed(self, mid, lab, node):
        """Why what a stopped IOL device or container kept on member `mid` did not reach the master (its last copy failed
        or ran out of time), or None. A Move must then not start it elsewhere from older data."""
        return ((self.reports.get(mid) or {}).get("data_failed") or {}).get((lab, int(node)))

    def refused(self, mid):
        """{image: the device's own sentence} for what refused to run on member `mid`."""
        return {i: v[mid] for i, v in list(self._refused.items()) if mid in v}     # start threads note refusals meanwhile

    def plan_start(self, lab, devices, links, local_running=(), together=(), still=None):
        """Place the `devices` ([{node, name, type, ram, image}]) of one start. -> ({node: member id}, {node: reason}):
        what fits is placed (automatic entries stored for the unpinned ones), the rest is skipped with its reason and the
        others still start. A device still held by a machine that does not answer is skipped too: moving it needs the
        user's OK (Move popup). `together` = [(a, b)] devices joined by a serial link: both ends go to one machine (a
        serial link is the two devices talking on one host; it does not cross machines)."""
        got, skipped = self._plan_start(lab, devices, links, local_running, together)
        short = lambda w: str(w).startswith("needs ") or ": needs " in str(w)      # also behind a serial link's sentence
        if any(short(w) for w in skipped.values()) and self._await_freed():
            # the wait ran outside every lock: a device that was given another verb meanwhile (a second Start, a Stop) is
            # that verb's now. It is left out of the second plan and of both results, and its entry is not touched: `still`
            # is the caller's "is this start still the last verb asked of it" (review 6 of 12-07)
            if still is not None:
                devices = [d for d in devices if still(d["node"])]
            mine = {d["node"] for d in devices}
            self.placement.drop_auto(lab, [n for n in got if n in mine])    # the second plan starts clean for its own devices
            got, skipped = self._plan_start(lab, devices, links, local_running, together) if devices else ({}, {})
        return got, skipped

    FREED_SETTLE_S, FREED_WAIT_S = 3, 10

    def _await_freed(self):
        """A start refused for lack of RAM right after this server stopped a device: the machine's free RAM is its last
        report's, from before that device let go of its memory (a vQFX was refused 4 s after a vMX stopped on the same
        machine: "needs 5.0 GB; ... has 4.4 GB free", lane proof 12-07). Wait, bounded, for a report made after the stop
        had time to take effect. Never assumes the RAM is free: the plan is simply made again on what is reported.
        The stop is stamped when it is asked (unwant) and again when it is confirmed (_await): the wait is for EVERY
        machine a device was just taken off and that still answers (review 5 of 12-07: the first machine to report ended
        it, and a report between the ask and the confirmation counted). -> True when the plan is worth making again."""
        now = self.now()
        recent = {mid: t for mid, t in list(self._freed_at.items()) if 0 <= now - t < self.FREED_WAIT_S}
        if not recent:
            return False

        def owed():
            for mid, t in recent.items():
                m = self.store.get(mid)
                if m is not None and not self._unusable(m, False) and (m.last_seen or 0) < t + self.FREED_SETTLE_S:
                    return True
            return False
        end = self.clock() + self.FREED_WAIT_S
        while owed() and self.clock() < end:
            self.sleep(0.5)
        return True

    def _plan_start(self, lab, devices, links, local_running=(), together=()):
        import autoplace
        with self.plan_lock:
            pins = {int(n): m for n, m in self.placement.pins(lab).items()}
            held = {}
            for d in devices:
                if d["node"] in pins:
                    continue
                for mid in self.holders(lab, d["node"]):
                    why = self._unusable(self.store.get(mid), False)
                    if why:
                        held[d["node"]] = f"still on {self._name(mid)}, which does not answer ({why}): move it to start it elsewhere"
            placed = {int(n): m for n, m in self.placement.lab(lab).items()}
            placed.update({int(n): clusterspec.MASTER for n in local_running})
            todo, pool = [d for d in devices if d["node"] not in held], self.pool_members()
            homes = self._homes(lab, [d for d in todo if d["node"] not in pins], pool)
            tied = {**homes, **pins}
            plan = lambda fixed: autoplace.plan(todo, pool, {**tied, **fixed}, self.image_cached, links, placed, self.reachable)
            got, skipped = plan({})
            joined = self._together(together, {d["node"] for d in todo}, tied, placed, got, todo, pool, links) if together else {}
            if joined:                                       # once more, each serial link's free end where its other end is
                got, skipped = plan(joined)
                for n in skipped.keys() & joined.keys():
                    skipped[n] = (f"it has a serial link to a device on {self._name_of(joined[n])} and cannot join it there: "
                                  + skipped[n].replace("pinned to", "it would go to").replace(" (its pin)", "")
                                  .replace(": unpin it or pick another machine", "").replace(": unpin it or move it", ""))
            for n in skipped.keys() & homes.keys() - joined.keys():
                skipped[n] = (f"its disk is only on {self._name_of(homes[n])}: " + skipped[n].replace("pinned to", "it starts on")
                              .replace(" (its pin)", "").replace(": unpin it or pick another machine", "").replace(": unpin it or move it", ""))
            skipped.update(held)
            self.placement.set_auto(lab, [n for n in got if n not in pins], {n: m for n, m in got.items() if n not in pins})
            return got, skipped

    def _homes(self, lab, devices, pool):
        """{node: machine} for the devices whose newest disk is on one machine that answers and nowhere else: they start there.
        The planner did not know: a second machine with more free RAM was given every stopped device of the first, and each
        start was refused there (final audit, Duet A-107, A-609)."""
        up = [m["id"] for m in pool if m["state"] in ("healthy", "degraded") and m["id"] != clusterspec.MASTER]
        out = {}
        for d in devices if len(up) > 1 else ():
            if d["type"] in clusterspec.SAVES:
                can = [mid for mid in up if not self._disk_elsewhere(mid, lab, d["node"], d["type"])]
                if len(can) == 1:
                    out[d["node"]] = can[0]
        return out

    def _one_host(self, mid):
        """A machine as serial links see it: this server's own agent and "the master" are one host."""
        m = self.store.get(mid) if mid and mid != clusterspec.MASTER else None
        return clusterspec.MASTER if m is not None and (m.caps or {}).get("agent_port") else mid

    def _together(self, pairs, starting, pins, placed, got, devs=(), pool=(), links=None):
        """{node: machine} for the devices of this start that must follow a serial link: each group of devices joined by
        serial links goes where one of them already is (pinned by the user, running, or still placed), else to the machine
        that takes the most of the group (autoplace.group_host: what it runs, the RAM this plan leaves there, a path to
        each device's cabled neighbours). Empty when the plan already has every group on one machine. The devices of a
        group that cannot join its machine are skipped by the plan, each with its own reason; the rest start (place what
        fits: review of the C fixes, item 3). `links` = {node: cabled neighbours}, as autoplace.plan reads them."""
        import autoplace
        by_node = {d["node"]: d for d in devs}
        groups = []
        for a, b in pairs:
            hit = [g for g in groups if a in g or b in g]
            for g in hit:
                groups.remove(g)
            groups.append(set().union({int(a), int(b)}, *hit))
        links = links or {}
        host = lambda mid: self._one_host(mid)
        taken = {}                                           # RAM the plan (and groups placed before) already use, per host
        for n, mid in got.items():
            if n in by_node:
                taken[host(mid)] = taken.get(host(mid), 0) + autoplace.need_mb(by_node[n])
        fixed = {}
        for g in groups:
            new = sorted(n for n in g if n in starting and n not in pins)
            if not new:
                continue
            anchors = [pins[n] for n in sorted(g) if n in pins] + [placed[n] for n in sorted(g) if n in placed and n not in starting]
            at = anchors[0] if anchors else next((got[n] for n in new if n in got), None)
            if not anchors and pool and all(n in by_node for n in new):
                def left(m, new=new):                        # what the plan leaves there, this group's own devices given back
                    own = sum(autoplace.need_mb(by_node[n]) for n in new if n in got and host(got[n]) == host(m["id"]))
                    return autoplace.budget(m) - taken.get(host(m["id"]), 0) + own
                def reach(mid, d, g=g):                      # every cabled neighbour outside the group stays reachable
                    for nb in links.get(d["node"]) or ():
                        other = None if nb in g else (pins.get(nb) or got.get(nb) or placed.get(nb))
                        if other and host(other) != host(mid) and not self.reachable(mid, other):
                            return False
                    return True
                at = autoplace.group_host([by_node[n] for n in new], pool, at, left, reach)
                if at is None:
                    continue                                 # no machine runs any of it: each keeps the plan's own reason
                for n in new:
                    if n in got:
                        taken[host(got[n])] = taken.get(host(got[n]), 0) - autoplace.need_mb(by_node[n])
                    taken[host(at)] = taken.get(host(at), 0) + autoplace.need_mb(by_node[n])
            if at is None or all(self._one_host(got.get(n)) == self._one_host(at) for n in new):
                continue
            if at == clusterspec.MASTER:                     # "this server", for a device an agent builds, is its own agent
                at = next((m.id for m in self.store.all() if (m.caps or {}).get("agent_port")), at)
            fixed.update({n: at for n in new})
        return fixed

    def waits_for(self, lab, node):
        """The member a start of this device waits for, or None: the device is pinned to a member that does not answer, or
        still held by one. A start then stays asked and is carried out when that member is back (live.machine_back)."""
        pin = self.placement.pins(lab).get(str(int(node)))
        if pin and pin != clusterspec.MASTER:
            m = self.store.get(pin)
            return pin if m is not None and self._unusable(m, True) else None
        for mid in self.holders(lab, node):
            m = self.store.get(mid)
            if m is not None and self._unusable(m, False):
                return mid
        return None

    def pin_conflict(self, lab, node, member, neighbours, local=()):
        """Why pinning `node` to `member` would break a cable (a cabled device sits on a machine it has no path to), or None.
        `neighbours` = the nodes cabled to it (autoplace.neighbours); `local` = those sharing a network that exists on one
        machine only (outside.local_peers: NAT, private...), which must run on that same machine (audit 12-13, E2-03). One
        that has no machine yet (stopped, not pinned) goes where this one is: taken as on the master, two such devices
        kept each other from ever being pinned (Duet's round 3, A-N3)."""
        place = self.placement.lab(lab)
        host = (placement_mod.host_agent(self.store.all()) or {}).get("id") if local else None
        same = lambda a, b: a == b or (host is not None and {a, b} == {clusterspec.MASTER, host})
        caps = lambda mid: getattr(self.store.get(host if mid == clusterspec.MASTER else mid), "caps", None)
        for n in sorted(local or ()):
            other = place.get(str(n))
            if other and not same(member, other) and not (isinstance(local, dict) and outside.joined(local[n], caps(member), caps(other))):
                return (f"a device on the same network runs on {self._name_of(other)}, and that network (NAT or a private "
                        "one) exists on one machine only: move both, or choose that machine")
        for n in sorted(neighbours or ()):
            other = place.get(str(n), clusterspec.MASTER)
            if other != member and not self.reachable(member, other):
                return f"{self._name_of(member)} can't reach {self._name_of(other)}, where a cabled device is: choose another machine"
        return None

    def _name_of(self, mid):
        return "the master" if mid == clusterspec.MASTER else self._name(mid)

    def _name(self, mid):
        m = self.store.get(mid)
        return m.name if m else mid

    def where(self, lab):
        """{node: {id, name, pinned}} for devices that are not on the master (or are pinned there), for the canvas badges;
        None on a single machine."""
        if not self.store.all():
            return None
        pins = self.placement.pins(lab)
        host = placement_mod.host_agent(self.store.all())
        out = {}
        for n, mid in self.placement.lab(lab).items():
            mid = placement_mod.shown(mid, host)        # this server's own agent is this server, as the machine list and the
            out[n] = {"id": mid, "name": "master" if mid == clusterspec.MASTER else self._name(mid), "pinned": n in pins}
        return out                                      # engine's objects say it (second pass 12-08, P-34)

    def disk_synced(self, lab, node):
        """Is a copy of this device's disk on the master (a Move then starts from it instead of fresh)?"""
        return self._as_of(lab, node) is not None

    def _as_of(self, lab, node):
        """The synced copy's age; for a QEMU device over its disks only, never its data.tar (review 12-02 item 2)."""
        noted = self.sync.kind(lab, node)
        return self.sync.as_of(lab, node, disks_only=(noted or self._kind(lab, node)) == "qemu")

    def _kind(self, lab, node):
        """The device's type from the desired state of the machine it is placed on (None when unknown)."""
        try:
            mids = list(self.desired.holders(lab, node)) or [self.placement.member_of(lab, node)]
            for mid in mids:
                e = next((x for x in (self.desired.get(mid) or {}).get("devices", []) if x["lab"] == lab and int(x["node"]) == int(node)), None)
                if e:
                    return e.get("type")
        except Exception:
            log.exception("type of %s/%s not read", lab, node)
        return None

    SYNC_FREE_KEEP = 2 << 30          # an upload never takes the master's last 2 GB (audit M-01)

    def sync_allowed(self, cn, q, size):
        """Checked before one byte of a /sync body is written (audit M-01, 12-04: the body went to disk first, so any host that
        reached the port could fill the master's disk). PermissionError/LookupError as receive_sync; OSError when it can't fit."""
        self._member(cn)
        lab, node = q.get("lab", ""), int(q.get("node", -1))
        if not self._sends(cn, lab, node):
            raise PermissionError("this member does not run that device")
        with self._inflight_lock:                     # uploads still arriving count too: two 8 GB copies at once (M-01 review)
            free = shutil.disk_usage(self.dir).free - self.SYNC_FREE_KEEP - self._inflight
            if size > free:
                log.error("a %d MB disk copy from %s refused: %d MB free after the uploads in flight and the reserve",
                          size >> 20, cn, max(free, 0) >> 20)
                raise OSError(f"no room for a {size >> 20} MB copy on the master")
            self._inflight += size

    def sync_done(self, size):
        """The upload that sync_allowed counted ended (taken, refused after its body, or cut)."""
        with self._inflight_lock:
            self._inflight = max(0, self._inflight - size)

    def _sends(self, cn, lab, node):
        """May member `cn` send a copy of this device: it runs there, or it runs nowhere and stopped there last (a last copy
        that did not fit in the stop goes on after it: Duet A-504, A-509). A wiped one is on no such list."""
        held = self.holders(lab, node)
        kept = {} if held else self.desired.kept_on(lab, node)
        return cn in held or (cn in kept and kept[cn] == max(kept.values()))

    def receive_sync(self, cn, q, path):
        """One uploaded disk file (full or increment) from member `cn`; only the member that runs the device may send it."""
        self._member(cn)
        lab, node = q.get("lab", ""), int(q.get("node", -1))
        if not self._sends(cn, lab, node):
            raise PermissionError("this member does not run that device")
        try:
            self.sync.note_kind(lab, node, self._kind(lab, node))   # placed now: its type is known (read back after a Move)
        except OSError:
            log.exception("type of %s/%s not noted beside its copy", lab, node)
        # a disk waiting for a Move's start takes copies only from the machine the device is wanted or placed on: a returning
        # old member is refused, the new machine's stop-time copy is taken (review rounds 4 and 5)
        # and a member no longer wanted writes only while no other member is wanted (its last copy at a stop, a fence or a
        # quick move is taken; a machine that comes back after the device runs elsewhere is refused: review round 6, item 2)
        def may(seeded):
            held = self.desired.holders(lab, node)
            return cn in held or (not held and (not seeded or cn == self.placement.member_of(lab, node)))
        got = self.sync.receive(lab, node, q.get("disk", ""), q.get("gen", ""), int(q.get("seq", -1)), q.get("kind", ""), path,
                                self._base_of(cn, lab, node, q.get("disk", "")) or self._base_named(lab, node, q.get("disk", ""), path), may=may)
        if got.get("ok"):                                     # a warm move compares it: a write synced while the target booted
            try:
                self.sync.note_taken(lab, node, q.get("disk", ""), cn)   # whose copy it is: a start elsewhere starts from it (seed_elsewhere)
            except OSError:
                log.exception("source of %s/%s not noted beside its copy", lab, node)
            self.desired.seen(cn, {(lab, int(node))})         # it ran there: that machine holds what it sent, and what came since
            key = (lab, int(node), cn)                        # would otherwise pass as "untouched" (review round 6, item 1)
            self.uploads[key] = self.uploads.get(key, 0) + 1
        return got

    def _base_of(self, mid, lab, node, disk):
        """Where the device's image file is on this machine (the synced overlay is rebased onto it). Never taken from the member."""
        return self._base_in(next((x for x in self.desired.get(mid)["devices"] if x["lab"] == lab and int(x["node"]) == int(node)), None), disk)

    def _base_named(self, lab, node, disk, path):
        """The same for a copy whose device left the member's list already (stopped seconds after its first start): only the
        image's name is read from the copy, the file is this machine's own. None when that name is another image's by now."""
        was = (syncstore.qcow2.info(path) or {}).get("backing") or ""
        try:
            base = self.image_file("qemu", syncstore.qcow2.image_of(was), os.path.basename(was).removesuffix(".plain"))[0] if syncstore.qcow2.image_of(was) else None
            return None if base and self.sync.other_image(lab, node, disk, base) else base
        except (ValueError, OSError, syncstore.SyncError):
            return None

    def follow_image(self, lab, node, entry):
        """The copies here name the image as it is called now, before the machine of `entry` fetches them (syncstore.follow_image)."""
        for disk in self.sync.state(lab, node) if entry.get("type") == "qemu" else ():
            try:
                self.sync.follow_image(lab, node, disk, self._base_in(entry, disk))
            except (OSError, syncstore.SyncError) as e:
                log.warning("device %s/%s: its copy here still names its image as before: %s", str(lab)[:8], node, e)

    def _base_in(self, e, disk):
        # a disk of another part of a device of several VMs ("<part>-<file>", agent l6d_multirun.disk_name) lies over that
        # part's own image, not the device's (audit 12-08, M42)
        for p in (((e or {}).get("multivm") or {}).get("parts") or [])[1:]:
            if disk.startswith(f"{p.get('name')}-") and p.get("image"):
                e, disk = {"image": p["image"]}, disk[len(str(p["name"])) + 1:]
                break
        try:
            return self.image_file("qemu", e["image"], disk)[0] if e and e.get("image") else None
        except (ValueError, OSError):
            return None

    def seed_file(self, cn, q):
        """Path of the synced overlay a member may fetch to start a moved device from it (only the member the device is placed on)."""
        self._member(cn)
        lab, node, disk = q.get("lab", ""), int(q.get("node", -1)), q.get("disk", "")
        # or a disk this very machine's own entry names for the case it has none: it stays so until its start is done,
        # whatever of the device was sent here meanwhile (readers 12-15, K5)
        told = {d for e in self.desired.get(cn)["devices"] if e["lab"] == lab and int(e["node"]) == node and not e.get("seed_of")
                for d in e.get("seed") or []}
        if cn not in self.desired.holders(lab, node) or (disk not in self.sync.seed_disks(lab, node) and disk not in told):
            raise PermissionError("no synced disk for this member to start from")
        path = self.sync.overlay_path(lab, node, disk)
        if not path:
            raise FileNotFoundError(disk)
        return path

    def sync_times(self, lab):
        return self.sync.times(lab)

    def moves(self, lab):
        """{node: {from_id, from, synced}} for devices on a machine that does not answer: what the Move popup offers."""
        return {int(n): {"from_id": mid, "from": self._name(mid), "reason": why, "synced": self.disk_synced(lab, n), "as_of": self._as_of(lab, n)}
                for n, why in self.unavailable(lab).items() for mid in [self.placement.member_of(lab, n)]}

    def release(self, lab, node, left=None):
        """A device is leaving a machine that does not answer (the user said move it): drop its entry there (the agent stops
        it when it is back) and forget that machine's last report of it, so the start elsewhere is not fenced by a ghost.
        `left`: that machine, also when nothing lists the device there any more (its Start was given up, or Stop pressed,
        after a restart of this server): its record as holder of the newest disk goes too (readers 12-15, K1)."""
        node = int(node)
        src, at = self.sync.came_from(lab, node), self._as_of(lab, node)     # before it leaves the list that says its type
        mids = sorted({*self.holders(lab, node), *([left] if left else [])})
        first_ran = {mid: self.desired.seen_at(mid, lab, node) for mid in mids}  # before unwant takes it off with the entry
        for mid in mids:
            if self._unusable(self.store.get(mid), False):
                # the user was told it starts from the server's copy (placement.r_move): that machine is not made, nor left,
                # the one holder of its newest disk, which refused the start everywhere else (audit 12-13, A2-02)
                self.unwant(mid, lab, node, "the user moves it away from a machine that does not answer", ran=False)
                self.desired.forget_kept(mid, lab, node)
                # nor is a machine it stopped on before that copy was taken: it ran here since (re-audit 12-14). One it
                # stopped on after the copy stays the holder: its disk is newer than what the start would begin from
                # nor one it stopped on before it first ran on `mid` (final list 44: with no copy, a stop on a third machine long
                # before refused the start the Move had said starts fresh)
                ran = first_ran[mid]
                for k, t in self.desired.kept_on(lab, node).items():
                    if ran is not None and t <= ran or src == mid and at is not None and t <= at:
                        self.desired.forget_kept(k, lab, node)
                r = self.reports.get(mid)
                if r:
                    r["running"] = [e for e in r["running"] if not (e["lab"] == lab and e["node"] == node)]

    def console_target(self, lab, node, local_port):
        """None when the device runs on the master (connect to 127.0.0.1:local_port as always); else
        {"member", "name", "host", "port", "reason"}: the member's address and the device's console port there."""
        mid = self.placement.member_of(lab, node)
        if mid == clusterspec.MASTER:
            return None
        m = self.store.get(mid)
        e = next((x for x in self.desired.get(mid)["devices"] if x["lab"] == lab and int(x["node"]) == int(node)), None)
        port = int(e["console_port"]) if e else int(local_port)
        reason = self._unusable(m, False)
        if not reason and not (e or self.is_running_remote(lab, node)):
            reason = "start the device first"
        if not reason and not (m.addr or ""):
            reason = f"{m.name} has no address"
        return {"member": mid, "name": m.name if m else mid, "host": ((m.dial or m.addr) if m else "") or "", "port": port, "reason": reason}

    def ready_remote(self, lab, node, q, io=None, connect=None):
        """The /node/ready answer for a device on a member: running comes from its report, the console is asked over the
        network. `io(host, port)` -> text printed by the console; `connect(host, port)` -> bool (the tcp= probe)."""
        t = self.console_target(lab, node, 0)
        running = bool(t) and not t["reason"] and self.is_running_remote(lab, node)
        out = {"node": int(node), "running": running, "console_answering": False, "prompt": None, "tcp_open": None, "uptime_s": None,
               "member": t["name"] if t else None}
        if t and t["reason"] and t["reason"] != "start the device first":
            out["reason"] = t["reason"]
        if running:
            e = next((x for x in self.desired.get(t["member"])["devices"] if x["lab"] == lab and int(x["node"]) == int(node)), {})
            if e.get("type") == "vpcs":
                out.update(console_answering=True, prompt="VPCS> ")            # as on the master: its console is left alone
            else:
                try:
                    import cfgrunner
                    rec = any(x.get("rec") and x["lab"] == lab and x["node"] == int(node)
                              for x in (self.reports.get(t["member"]) or {}).get("running", []))
                    text = (io or remote_console_io)(t["host"], t["port"], **({"look": (lab, int(node))} if rec else {}))
                    last = cfgrunner._last_line(text)
                    out["prompt"] = last[-80:]
                    if cfgrunner.question(text):
                        out["reason"] = "its console is waiting for an answer: finish that on its console first"
                    else:                                                     # a line someone is typing stands at a prompt
                        out["console_answering"] = bool(PROMPT.search(last) or cfgrunner.unanswered(text))
                except (OSError, cfgrunner.ConfigError):
                    pass
        if q.get("tcp"):
            m = re.fullmatch(r"(\d{1,3}(?:\.\d{1,3}){3}):(\d{1,5})", q["tcp"])
            if m:
                out["tcp_open"] = bool((connect or _tcp_open)(m.group(1), int(m.group(2))))
        row = self.traffic_rows(lab).get(str(int(node))) or {} if running else {}
        ready = row.get("ready")                            # its time to ready and uptime, as its agent reported them (audit M27)
        out["boot_s"] = round(float(ready), 1) if isinstance(ready, (int, float)) and not isinstance(ready, bool) else None
        if isinstance(row.get("up_s"), (int, float)) and isinstance(row.get("at"), (int, float)):
            out["uptime_s"] = int(row["up_s"] + max(0.0, self.now() - row["at"]))
        out["ready"] = running and (out["tcp_open"] if q.get("tcp") else out["console_answering"])
        return out

    def only_there(self, mid):
        """The names of the stopped devices whose newest disk is on member `mid` and nowhere else: its files go when it is removed."""
        out = []
        for x in self.desired.kept_rows(mid):
            lab, node = x["lab"], int(x["node"])
            kind = self.sync.kind(lab, node) or x.get("type") or "qemu"
            if kind in clusterspec.SAVES and self._disk_elsewhere("", lab, node, kind) and not self._disk_elsewhere(mid, lab, node, kind):
                out.append(x.get("name") or f"device {node}")
        return sorted(set(out))

    def remove_member(self, mid, lose=False):
        """`lose`: the admin was told whose disks are only there, and goes on (final audit, Duet A-501)."""
        if mid == clusterspec.MASTER:
            raise ValueError("this is the server itself: it cannot be removed")
        with self.rows:                                    # a heartbeat that read the row never writes it back (audit L-9)
            m = self.store.get(mid)
            if not m:
                raise LookupError("no such member")
            self.desired._ok()                             # the list cannot be written: the member stays whole (fail-stop, D-1)
            # its devices are stopped or moved first (audit M-19, D-2): removed with them, they ran on unmanaged there
            # its last report counts while it answers, or while a silent one may still run them (it parks them by itself
            # after a while: placement.stops_in); a dead member's old rows never hold it for ever (review 6, item 5)
            alive = not self._unusable(m, False) or placement_mod.stops_in(m, now=self.now) > 0
            held = sorted({(e["lab"], int(e["node"]), e.get("name") or f"node {e['node']}") for e in self.desired.get(mid)["devices"]} |
                          {(r["lab"], int(r["node"]), r.get("name") or f"node {r['node']}")
                           for r in (self.reports.get(mid) or {}).get("running", []) if alive and r.get("state") in RUNNING_STATES})
            if held:
                names = ", ".join(n for _, _, n in held[:10]) + (f" and {len(held) - 10} more" if len(held) > 10 else "")
                raise ValueError(f"{m.name} still runs {len(held)} device(s): {names}. Stop them or move them to another "
                                 "machine first, then remove it")
            alone = [] if lose else self.only_there(mid)
            if alone:
                names = ", ".join(alone[:10]) + (f" and {len(alone) - 10} more" if len(alone) > 10 else "")
                raise OnlyThere(f"{m.name} has the only copy of what {names} saved. Removing it deletes that. Start and stop "
                                "each one once while the machine is connected to copy it to this server")
            try:                                           # kept: only an id removed here is told "removed" (audit M-26)
                ids = list(placement_mod.load_json(os.path.join(self.dir, "removed.json")).get("ids") or [])
            except Exception:
                ids = []
            placement_mod.save_json(os.path.join(self.dir, "removed.json"), {"ids": ([x for x in ids if x != mid] + [mid])[-1000:]})
            self.store.remove(mid)
            self.placement.forget_member(mid)              # its pins and automatic choices go with it (audit L-8)
        self.desired.drop(mid)
        self.reports.pop(mid, None)
        for k in [k for k in list(self.ran) if k[0] == mid]:     # only once it is really gone
            self.ran.pop(k, None)
        self._bump_all()                                   # the others' probe lists no longer carry its addresses

    def addr_of(self, mid, asker=None):
        """Address of a member as the asker dials it, or of the master as the asking member sees it (what it was given to
        dial); without an asker, the address this server dials (the master's: as the first usable member sees it).
        Between two members the pair's path decides (probes); until probed it is the typed address."""
        if mid == clusterspec.MASTER:
            a = self.store.get(asker) if asker else None
            if a and a.via:
                return a.via
            vias = [m.via for m in sorted(self.store.all(), key=lambda m: (m.state not in USABLE, m.id)) if m.via]
            return vias[0] if vias else None
        m = self.store.get(mid)
        if not m:
            return None
        if asker and asker not in (mid, clusterspec.MASTER) and self.store.get(asker):
            return self.path_addr(asker, mid)
        return m.dial or m.addr or None

    def image_file(self, kind, image, name):
        """(path, size) of one image file, confined to <addons>/<kind>/<image>/. ValueError = refused, OSError = absent."""
        if kind not in IMAGE_KINDS or not NAME_OK.match(image or "") or not NAME_OK.match(name or ""):
            raise ValueError("bad image request")
        if kind == "iol" and image not in ("bin", "lib"):      # IOL's two folders: the images with the licence file, and its library
            raise ValueError("bad image request")
        if kind == "dynamips":                                  # its images lie side by side in <addons>/dynamips: asked for as "bin"
            if image != "bin":
                raise ValueError("bad image request")
            image = ""
        if kind == "firmware":                                  # the Windows driver disk (l6g_fwstore): one file, its own place
            import l6g_fwstore
            return l6g_fwstore.path_of(image, name)
        if kind == "agentpkg":                                  # an agent package of a release this master keeps (l6g_update)
            import l6g_update
            return l6g_update.agent_file(image, name, installed=getattr(sys.modules.get("core"), "VERSION", None))
        if kind == "ctr":                                       # a container image as files (ctrimage.py): only its archive is served
            if name != "rootfs.tar" or not self.ctr_dir:
                raise ValueError("bad image request")
            path = os.path.join(self.ctr_dir, image, name)
            if not os.path.isfile(path):
                raise FileNotFoundError(name)
            return path, os.stat(path).st_size
        if kind != "twinaxqemu":                                  # twinax's image folder, then the legacy one while it exists (C5)
            import imagepaths
            path = imagepaths.path_of(kind, image, name, folders=None if self.addons == ADDONS else (self.addons,))
            return path, os.stat(path).st_size
        base = os.path.normpath(os.path.join(TWINAX_QEMU_DIR, kind, image))
        path = os.path.normpath(os.path.join(base, name))
        if os.path.dirname(path) != base:
            raise ValueError("bad image request")
        if not os.path.isfile(path):
            raise FileNotFoundError(name)
        return path, os.stat(path).st_size

    def image_sha(self, path):
        """sha256 of an image file, remembered by (path, file, size, mtime): the multi-GB hash is paid once. The file's
        own identity too: a copy put in its place with the same size and time (rsync -t, cp -p) is another file."""
        st = os.stat(path)
        key = f"{path}|{st.st_dev}:{st.st_ino}|{st.st_size}|{st.st_mtime_ns}"
        if key not in self._sha:
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
                    self.hashed += len(chunk)               # a start that waits for this image moves forward (_copied)
            self._sha[key] = h.hexdigest()
        return self._sha[key]

    # ---- power on a member (live.power calls these for devices placed there)
    def request(self, mid, lab, node, action, spec=None, why=None, cancelled=None):
        """start | stop | wipe | reload of one device on member `mid`. Returns {ok, state, reason}; state is running,
        stopped, failed or unavailable (the member cannot answer: the master never waits on it).
        `spec` = the desired entry (or a function building it), needed for start and reload.
        `cancelled()` = True once a later verb has taken this one's place: the wait ends there, and a start not yet put on
        the member's list is never put (the later verb does what it asks itself)."""
        cancelled = cancelled or (lambda: False)
        node = int(node)
        if action in ("wipe", "reload"):                     # (a start looks by itself: _wipe_if_recreated)
            self._look_again(lab)
        bad = self._unusable(self.store.get(mid), action == "start")
        if bad:
            if action != "start":
                self.unwant(mid, lab, node, f"{action} asked while {bad}: applied when it is back", wipe=action == "wipe",
                            ran=not self.desired.unseen(mid, lab, node))     # a first start stopped before it ran (W4)
                # this server's own agent is down: started now, so the queued stop is done in seconds, not whenever
                # systemd's restart or a person gets to it (audit 12-13, A1-06; a start already does it: host_agent_soon)
                if mid and mid == self._own_agent_id():
                    _start_own_agent()
            return _res(False, "unavailable", bad)
        if action == "reload" and callable(spec):            # what refuses its start (a newer check, a setting changed while it ran)
            try:                                              # refuses before it is stopped: never left down (full review 12-06, C3)
                spec()
            except clusterspec.SpecError as e:
                return {**_res(False, "failed", f"{e}. It was not stopped"), "kept": True}   # it still runs (review of C3, item 2)
        if action == "reload" and not self.desired.has(mid, lab, node):     # of a stopped device: a start (review of ar23, item 3)
            self._wipe_if_recreated(mid, lab, node)
        if action in ("stop", "wipe", "reload"):
            r = self._await(mid, lab, node, False, STOP_WAIT_S, lambda: self.unwant(
                mid, lab, node, why or f"{action} asked", wipe=action == "wipe", ran=not self.desired.unseen(mid, lab, node)), cancelled)
            if action != "reload" or not r["ok"]:
                return r
        marks = [("", time.monotonic())]                        # where the master's part of a start goes: said with "asked of"
        mark = lambda what: marks.append((what, time.monotonic()))
        if action == "start":
            self._wipe_if_recreated(mid, lab, node)
            mark("wipe")
        try:
            entry = spec() if callable(spec) else spec
        except clusterspec.SpecError as e:
            return _res(False, "failed", str(e))
        mark("spec")
        clash = self._free_port_of(mid, lab, node, entry) if isinstance(entry, dict) else None
        if clash:
            return _res(False, "failed", clash)
        mark("port")
        if isinstance(entry, dict) and entry.get("type") in clusterspec.SAVES:
            stale = self.seed_elsewhere(mid, lab, node, entry["type"])
            if stale:
                return _res(False, "failed", stale)
        saves = isinstance(entry, dict) and entry.get("type") in clusterspec.SAVES
        if saves:
            self.follow_image(lab, node, entry)
        seed, tags = self.sync.seed_with_tags(lab, node) if saves else ([], {})
        unsure = self.seed_unsure(mid, lab, node) if saves and \
            self.sync.as_of(lab, node, disks_only=entry["type"] == "qemu") is not None else []
        if seed:                                              # the user pressed Move (or it ran elsewhere: seed_elsewhere): that copy;
            entry = {**entry, "seed": seed, "seed_of": tags}  # which copy: the agent keeps a disk it took from this one (and what
                                                              # it wrote since) and sets an older copy of its own aside (round 3)
        elif unsure:                                          # which machine took it is not known: no `seed_of`. The agent keeps
            of = self.sync.tags(lab, node)                    # its own files when they are newer than the copy (an agent before
            entry = {**entry, "seed": unsure, "seed_if_older": {d: list(of[d]) for d in unsure if d in of}}   # 12-15: always) and
            log.info("device %s/%s starts on %s: its own files there unless they are older, else the copy here (which machine "
                     "took it is not known)", str(lab)[:8], node, self._name(mid))       # takes the copy where it has none
        elif saves and lab in self._labs["gone"] and self.sync.came_from(lab, node) == mid:
            # the lab's file was missing for a while: an agent from before 12-15 deleted the lab's folder then. The copy here is
            # given with no name and no date: the agent keeps whatever it has of its own, and takes the copy where it has
            # nothing (it started empty, and its first copy then replaced the good one)
            entry = {**entry, "seed": sorted(self.sync.state(lab, node))}
        mark("seed")
        gone = self._gone_first(mid, lab, node, cancelled)
        if gone:
            return gone
        mark("earlier copy")
        old = self._wipe_before_start(mid, lab, node, entry, cancelled)
        if old:
            return old
        if cancelled():
            return _res(False, "stopped", "a later verb took its place before it was asked of the machine")
        self.died_why.pop((mid, lab, node), None)            # an earlier death's reason is not this start's
        parts = ", ".join(f"{w} {round((t - marks[i][1]) * 1000)}" for i, (w, t) in enumerate(marks[1:]))
        log.info("start of %s/%s asked of %s (%s ms)", str(lab)[:8], node, mid, parts)     # with the agent's "launched in": where a start's time goes
        return self._await(mid, lab, node, True, START_WAIT_S, lambda: self.desired.put(mid, entry), cancelled)

    def note_origins(self):
        """Copies the old server took carry no note of the machine they came from (`from`) and that device no stop row:
        its next start on another machine was blank, and that blank device's first copy then replaced the good one (audit
        12-13, A2-04). At service start, before any start, such a copy is noted as coming from the member the device was
        last placed on, as a guess (a pin may have been changed since it ran): elsewhere it starts from the copy
        (seed_elsewhere), there from its own files or, when it has none, from the copy (seed_unsure). A stopped device with
        no pin is placed nowhere: nothing is noted, and seed_unsure holds on every machine. -> [(lab, node, member)] noted."""
        out = []
        for lab in self.sync.labs():
            for node in self.sync.times(lab):
                try:
                    if self.sync.came_from(lab, node) or self.desired.kept_on(lab, node):
                        continue
                    origin = self.placement.member_of(lab, node)
                    if origin != clusterspec.MASTER and self.store.get(origin):
                        self.sync.note_from(lab, node, origin, guess=True)
                        out.append((lab, node, origin))
                        log.info("copy of %s/%s: noted as %s's (it was placed there before this version)",
                                 str(lab)[:8], node, self._name(origin))
                except Exception:
                    log.exception("origin of the copy of %s/%s not noted", lab, node)
        return out

    def seed_unsure(self, mid, lab, node):
        """The disks of a copy no machine is known to have taken, or only guessed to have: whether `mid` holds the device's
        own files is not known here, so its agent is given the copy for the case it has none (it started blank, and its
        first copy then replaced the good one: re-audit 12-14, A2-04) or has older ones (readers 12-15, K3). A guess names
        another machine only to an agent that cannot compare: that one takes the copy, as a Move does. Known from its next
        copy on, disk by disk."""
        src = self.sync.came_from(lab, node)
        return self.sync.unsure(lab, node) if src is None or src == mid or (
            self.sync.guessed(lab, node) and self._dates_own_files(mid)) else []

    def _dates_own_files(self, mid):
        """Does that machine's agent compare the age of its own files with the copy's (`seed_if_older`)?"""
        m = self.store.get(mid)
        return bool(((m.caps if m else None) or {}).get("seed_if_older"))

    def seed_elsewhere(self, mid, lab, node, kind):
        """A device whose last copy came from another machine starts on `mid` from that copy, however it got there (a pin,
        a pin removed, the planner): never blank, never from `mid`'s own older files (review 12-07, item 1). A copy that
        machine could not finish is never started from in silence. -> None to go on, or the sentence that refuses the start."""
        stale = self._disk_elsewhere(mid, lab, node, kind)
        if stale:
            return stale
        src = self.sync.came_from(lab, node)
        if not src or src == mid or self.sync.seed_disks(lab, node) or self.seed_unsure(mid, lab, node):
            return None
        if self.sync.as_of(lab, node, disks_only=kind == "qemu") is None:
            return None
        self.sync.mark_seed(lab, node)
        log.info("device %s/%s starts on %s from the copy %s took", str(lab)[:8], node, self._name(mid), self._name(src))
        return None

    def _disk_elsewhere(self, mid, lab, node, kind):
        """The sentence that refuses a start on `mid` because the device's newest disk is on another machine and no copy of it
        is here, or None. Changes nothing (the planner asks it of every machine)."""
        src = self.sync.came_from(lab, node)
        # asked before "is there a copy", and of every other machine, not only the one a copy is noted from: a device
        # whose first and last copy both failed has no copy and no noted machine here, and started blank elsewhere; one
        # whose older copy came from a third machine started from that (audit 12-08, M98; review 2 of 12-07, item 2)
        for m in [src] + sorted(x for x in list(self.reports) if x != src):
            stale = self.data_failed(m, lab, node) if m and m != mid else None
            if stale and self.data_late(m, lab, node) is not None and not self._unusable(self.store.get(m), False):
                return f"What it had saved is still being copied from {self._name(m)}: start it again in a moment"
            if stale:
                return (f"What it had saved could not be copied from {self._name(m)} ({stale}): start it on {self._name(m)}, "
                        f"or wipe it to start it fresh")
        # the machine holding its newest disk (the latest stop with the disk kept) starts it, or a copy taken there since
        # that stop does: never another machine from an older or empty copy (final review 12-09, Opus 3: a stop with no
        # copy while alone, a copy dropped by a snapshot restore or by "Edit files", a disk the move-in step laid here)
        at = self.sync.as_of(lab, node, disks_only=kind == "qemu")
        kept = self.desired.kept_on(lab, node)
        if src and at is not None:
            # a stop elsewhere before the copy was taken: it ran on `src` since (readers 12-15, K2: asked at every start, not
            # only in the Move's own clean-up, which a crash or another route left undone)
            kept = {m: t for m, t in kept.items() if m == src or t > at}
        own = self._own_agent_id()
        # with a copy of no known machine here: only files written after it are its newest (files of an earlier run on this
        # server refused every other machine: readers 12-15, K3)
        moved_in = not kept and src is None and own and self.holds_here(lab, node, since=at)
        if moved_in:
            kept = {own: 0.0}                                 # moved in, never run since: its disk is only on this server
        if kept:
            k = max(kept, key=lambda x: (kept[x], x))
            # judged only when its agent, at that stop, sent everything of this kind (an untouched disk, unchanged files, no
            # files at all): an older agent sent nothing for those, so its copy predated the stop though current, and a
            # device that never saved anything had none (12-09: every vMX quick move refused; recheck F4: every other kind).
            # Such a stop is judged by "is there a copy from that machine" only: every agent sends a disk's first copy at
            # once, so for QEMU that part never needed the cap (recheck2 R1: an older agent, or a stop kept before this
            # master, started blank elsewhere). A disk the move-in step laid on this server is always judged in full.
            need = "every_disk_at_stop" if kind == "qemu" else "every_file_at_stop"
            judged = moved_in or need in self.desired.kept_full(lab, node).get(k, ())
            stale = (src != k or at is None or at < kept[k]) if judged else (kind == "qemu" and (src != k or at is None))
            if k != mid and stale:
                return f"Its newest disk is on {self._name(k)} and no copy of it is here: start it on {self._name(k)}"
        return None

    def _gone_first(self, mid, lab, node, cancelled):
        """Before a start is put on member `mid`'s list: a copy of it there that is no longer wanted but still reported (its
        stop under way) is waited for, bounded by STOP_WAIT_S. Put back on the list meanwhile, the agent kept the dying unit
        and then reported it "stopped on its own". -> None to go on, or the result that ends the start."""
        deadline = self.clock() + STOP_WAIT_S
        while not self.desired.has(mid, lab, node):
            r = self.reports.get(mid) or {"running": []}
            if not any(e["lab"] == lab and e["node"] == int(node) and e["state"] in RUNNING_STATES for e in r["running"]):
                return None
            if cancelled():
                return _res(False, "stopped", "a later verb took its place before it was asked of the machine")
            if self._unusable(self.store.get(mid), False):
                return None                                     # the usual path says what the member's state means
            if self.clock() >= deadline:
                return _res(False, "failed", f"its earlier copy on {self._name(mid)} did not stop in {STOP_WAIT_S} s")
            self.sleep(POLL_S)
        return None

    def _wipe_before_start(self, mid, lab, node, entry, cancelled):
        """A start on member `mid` while a wipe of the device is still pending there: an agent that knows the `wipe_first`
        mark (caps) deletes the old folder before the start (Desired.put). An older one would start it on its old disk:
        its pending wipe is waited for (bounded), and the start is refused when it is not done. -> None, or that result."""
        m = self.store.get(mid)
        if ((m.caps if m else None) or {}).get("wipe_first"):
            return None
        pending = lambda: any(w["lab"] == lab and int(w["node"]) == node for w in self.desired.get(mid)["wipe"]) or \
            any(e["lab"] == lab and int(e["node"]) == node and e.get("wipe_first") for e in self.desired.get(mid)["devices"])
        deadline = self.clock() + self.WIPE_WAIT_S
        while pending():
            if cancelled():
                return _res(False, "stopped", "a later verb took its place before it was asked of the machine")
            if self.clock() >= deadline or self._unusable(self.store.get(mid), False):
                name = (entry or {}).get("name") if isinstance(entry, dict) else None
                return _res(False, "failed", f"{name or 'this device'}'s old disk on {self._name(mid)} is still to be deleted (a wipe), "
                                             "and the agent there cannot delete it before a start: update that machine's agent")
            self.sleep(POLL_S)
        return None

    def _free_port_of(self, mid, lab, node, entry):
        """Before a start on a member: another device this member is asked to run with the same console port. A console
        port belongs to one user and one node number, so that is a device of another lab in the same place. If its lab or
        its node no longer exists (the lab was deleted or replaced while it ran), it goes now, and this start waits for the
        member to say so: left to the orphan sweep it held the port up to a minute, and the new lab's device was refused
        ("console port in use", 10 smoke and 13 UI tests of one regression, 2026-11-24, and again 2026-11-27). If its lab
        is still there, both cannot run: the sentence says which device holds the port. -> a refusal sentence, or None."""
        port = int(entry.get("console_port") or 0)
        for e in self.desired.get(mid)["devices"]:
            if not port or int(e.get("console_port") or 0) != port or (e["lab"], int(e["node"])) == (lab, int(node)):
                continue
            gone = self.lab_gone(e["lab"], int(e["node"])) if self.lab_gone else None
            if gone:                                         # one read decided it (audit M-50): stopped to free the port, never
                r = self._await(mid, e["lab"], int(e["node"]), False, STOP_WAIT_S,       # wiped here; a lab really gone has
                                lambda e=e: self.unwant(mid, e["lab"], int(e["node"]),  # its disks removed by the deleted-lab path
                                                        "its lab or its node no longer exists, and a device that starts needs its console port"))
                if r["ok"]:
                    continue
            rel = self.lab_path(e["lab"]) if self.lab_path else None
            return (f"console port {port} on {self._name(mid)} is held by {e.get('name') or 'node ' + str(e['node'])}, a running device of "
                    f"{'lab ' + rel[1:].removesuffix('.yaml') if rel else 'another lab'}: stop that device first")
        return None

    @staticmethod
    def _unusable(m, start):
        """Why a member cannot take this request, or "" when it can. A start needs healthy/degraded; a stop also works on draining."""
        if m is None:
            return "this member was removed"
        return "" if m.state in (USABLE if start else STOPPABLE) else f"{m.name} is {m.state.replace('_', ' ')}"

    def _copied(self, mid):
        """How far the image copies of `mid` are, the reading of the file here before its first byte too: a start whose image
        takes minutes to read was given up after 120 s (final audit, Duet A-102)."""
        busy = [i["done"] for i in self.progress(mid).values() if i["state"] == "copying"]
        return sum(busy) + self.hashed if busy else 0

    def applied(self, mid, wait_s=10.0):
        """Wait (bounded) until `mid`'s agent reports the desired list as it is now. -> True when it did."""
        t_set, v = self.now(), self.desired.version(mid)
        end = self.clock() + wait_s
        while self.clock() < end:
            r = self.reports.get(mid)
            if r and r["at"] >= t_set and (r.get("v") is None or v is None or r["v"] >= v):
                return True
            self.sleep(0.2)
        return False

    def _await(self, mid, lab, node, want_running, wait_s, change, cancelled=None):
        """Apply `change` to the desired state, then wait (bounded, member watched) until the agent's report shows the result.
        What the agent reports is read first; `cancelled()` (a later verb has taken this one's place) ends the wait after
        that, without touching the list: the later verb does what it asks itself (review 2 of part 5a, items 1 to 3)."""
        cancelled = cancelled or (lambda: False)
        v0 = self.desired.version(mid)
        was = want_running and self.desired.has(mid, lab, node)
        change()
        t_set, v = self.now(), self.desired.version(mid)                 # t_set: compared with the reports' own times
        # a stop that changed nothing (the device was already off the list: a stop then the lab's deletion, a lab stop of
        # stopped devices) wakes no report: the last one, made for this very list, answers it. Waiting for a newer one ran
        # into the agent's 25 s hold and said "did not confirm the stop" (lanes run 12-08, audit M41)
        same = not want_running and v is not None and v == v0
        deadline, copied = self.clock() + wait_s, self._copied(mid)
        began, disk_end = self.clock(), self.clock() + DISK_WAIT_S
        # a start given up before any report made since it showed the device there never ran there under this verb: that
        # machine is not recorded as holding its newest disk, which refused every other machine, the rollback of a quick
        # move included (audit 12-13, A2-03). A device seen there is judged by _ended_as_started, as before. One already on
        # its list before this verb ran there, unless an earlier start put it there and nothing showed it since: after a
        # restart of this server no report says so (re-audit 12-14, A-N1: it then started elsewhere from an older copy)
        seen = was and not self.desired.unseen(mid, lab, node)
        while True:
            # off the list by something other than a later lab verb (the cluster's device table, a lab deletion, the orphan
            # sweep, the master's own crash handling): looked at before the report, decided after it (review 3, item 1)
            off = want_running and not self.desired.has(mid, lab, node)
            r = self.reports.get(mid)
            fresh = bool(r) and (r["at"] >= t_set and (r["v"] is None or r["v"] >= v) or same and r["v"] is not None and r["v"] >= v)
            e = next((x for x in r["running"] if x["lab"] == lab and x["node"] == node), None) if fresh else None
            seen = seen or e is not None
            if want_running and e and e["state"] == "running":
                return _res(True, "running")
            if want_running and e and e["state"] == "failed":
                if self.hold().get("park"):            # this server is shutting down and its member parked the device: it
                    return _res(False, "failed", e["reason"] or "the server is shutting down")   # stays wanted (Fable 12-03)
                self.unwant(mid, lab, node, f"its start failed there: {e['reason'] or 'the device did not start'}",
                            ran=seen and not self._ended_as_started(mid, lab, node))
                return _res(False, "failed", e["reason"] or "the device did not start")
            if fresh and not want_running and (e is None or e["state"] in ("stopped", "failed")):
                self._freed_at[mid] = self.now()            # confirmed now: its RAM is in a report made after this (_await_freed)
                return _res(True, "stopped")
            if off:
                why = self.died_why.pop((mid, lab, node), None)
                return _res(False, "failed", why) if why else _res(False, "stopped", "taken off that machine's list while it started")
            if cancelled():
                return _res(False, "stopped" if not want_running else "starting", "a later verb took its place")
            bad = self._unusable(self.store.get(mid), False)                    # lost the member while waiting
            if bad:
                if want_running:
                    self.unwant(mid, lab, node, f"its start was given up: {bad}", ran=seen and not self._ended_as_started(mid, lab, node))
                return _res(False, "unavailable", bad)
            done = self._copied(mid)
            if done > copied:                                                    # image copy moving: not stuck
                copied, deadline, disk_end = done, self.clock() + wait_s, self.clock() + DISK_WAIT_S
            elif want_running and e and str(e.get("reason") or "").startswith(DISK_STEP) and \
                    self.clock() < disk_end and not any(i["state"] == "copying" for i in self.progress(mid).values()):
                deadline = self.clock() + wait_s                                 # (an image copy that stands still is stuck)
            if self.clock() >= deadline:
                if not want_running:
                    return _res(False, "failed", f"the agent did not confirm the stop in {wait_s} s")
                why = (e or {}).get("reason") or "still starting" if fresh else "the agent did not answer"
                self.unwant(mid, lab, node, f"its start was given up after {max(wait_s, int(self.clock() - began))} s: {why}",     # roll back: never starts late
                            ran=seen and not self._ended_as_started(mid, lab, node))
                return _res(False, "failed", f"{why} (gave up after {max(wait_s, int(self.clock() - began))} s)")
            self.sleep(POLL_S)

    def set_frozen(self, mid, lab, node, on):
        """The freeze verb for a device on member `mid`: a field of its entry in the wanted list (its agent applies it at
        once, through the held request). -> False when that member is not asked to run it."""
        def freeze(e):
            e = {k: v for k, v in e.items() if k != "frozen"}
            return {**e, "frozen": True} if on else e
        if not self.desired.change(mid, lab, node, freeze):
            return False
        log.info("device %s/%s on %s: %s", str(lab)[:8], int(node), self._name(mid), "frozen" if on else "runs on")
        return True

    def unwant(self, mid, lab, node, why, wipe=False, ran=True):
        """Take a device off member `mid`'s wanted list (its agent then stops it; `wipe` = and deletes its disk there).
        The one way a device leaves a member, so the one place that says why: every stop has its line in this log.
        `ran=False`: it ended there as it started (_ended_as_started): no newest-disk record is made for that machine.
        -> True when it was wanted there (or its wipe was not yet asked)."""
        was = any(e["lab"] == lab and int(e["node"]) == int(node) for e in self.desired.get(mid)["devices"])
        m = self.store.get(mid)
        changed = self.desired.remove(mid, lab, int(node), wipe=wipe,
                                      full=[c for c in STOP_CAPS if ((m.caps if m else None) or {}).get(c)], record=ran)
        # (also when the wipe was pending already, or a stop brought back one its start never did: Desired.remove)
        if wipe or any(w["lab"] == lab and int(w["node"]) == int(node) for w in self.desired.get(mid)["wipe"]):
            with self.console_lock:                           # its record there goes with the disk: no moved text after it
                self._forget_moved(lab, int(node), mid, wiped=True)
        if changed and was:
            self._freed_at[mid] = self.now()                  # its RAM comes back with that machine's next report (plan_start)
        if changed:
            log.info("device %s/%s on %s: %s%s (%s)", str(lab)[:8], int(node), self._name(mid),
                     "no longer wanted there, its agent stops it" if was else "was not wanted there",
                     ", disk wiped" if wipe else "" if ran else ", it ended as it started: nothing newer is held there", why)
        return changed

    WIPE_WAIT_S = 15                  # how long a machine that answers is given to say it has seen a wipe

    def wipe_everywhere(self, lab, node, only=None):
        """A wipe of a device that is placed nowhere (it is stopped, and a stopped device loses its automatic placement):
        the machines that kept its disk (Desired.keepers: recorded when it stopped there, or a wipe already pending there;
        every machine for a device with no record, one stopped before records were kept) are asked to delete it. One that
        is away does it when it is back. The ones that answer are waited for, briefly, also when the wipe was already asked
        (a first wipe that timed out is waited for again), so a start right after finds no old disk; only this server's own
        agent not answering at all, or any machine that answers and does not confirm, is a failure (audit 12-08, M99: a
        wipe was called done while an agent that answered had not deleted the disk). `only` = these machines and no others
        (a device placed on a machine: that one and whichever kept an older disk of it). -> None, or that sentence."""
        node, asked, why = int(node), [], None
        self._look_again(lab)
        keep = set(self.desired.keepers(lab, node)) if only is None else set(only)
        if only is not None and not keep:
            return None
        for m in sorted(self.store.all(), key=lambda m: not (m.caps or {}).get("agent_port")):     # this server's own agent first
            if keep and m.id not in keep:
                continue
            self.unwant(m.id, lab, node, "wipe asked: a disk of it kept there goes", wipe=True)
            bad = self._unusable(m, False)
            if not bad:
                asked.append((m, self.now(), self.desired.version(m.id)))
            elif (m.caps or {}).get("agent_port"):
                why = f"the agent on this server does not answer ({bad}): the device's disk here is deleted when it is back, not now"
        deadline = self.clock() + self.WIPE_WAIT_S
        for m, t_set, v in asked:
            while True:
                r = self.reports.get(m.id)
                listed = any(w["lab"] == lab and int(w["node"]) == node for w in self.desired.get(m.id)["wipe"])
                # done: the agent said so (the wipe left its list), or, for an agent from before wipes were confirmed (it
                # does not know `wipe_first` either), it reported after seeing this list: its pass deletes the disk of a
                # device that does not run, then reports
                old = not (m.caps or {}).get("wipe_first")
                if not listed or (old and r and r["at"] >= t_set and (r["v"] is None or r["v"] >= v)):
                    break
                if self._unusable(self.store.get(m.id), False):
                    if (m.caps or {}).get("agent_port"):
                        why = "the agent on this server stopped answering: the device's disk here is deleted when it is back, not now"
                    break
                if self.clock() >= deadline:
                    if (m.caps or {}).get("agent_port"):
                        why = f"the agent on this server did not confirm the wipe in {self.WIPE_WAIT_S} s: its disk here may still be there"
                    else:                                  # it answers and has not deleted it: not done (it stays asked, and
                        why = why or (f"{self._name(m.id)} did not confirm the wipe in {self.WIPE_WAIT_S} s: the device's "   # is
                                      "disk there may still be there (it is deleted before any start there)")   # done before a start)
                    break
                self.sleep(POLL_S)
        return why

    def sweep_orphans(self, existing, nodes):
        """A device never outlives its lab. `existing` = the ids of the labs that exist, `nodes` = {lab id: its node ids}
        for the labs that could be read. A device a member is asked to run whose lab is gone, or whose node is no longer in
        its lab, on two looks in a row is stopped and its disk wiped (2026-11-24: a test lab deleted while its device ran
        on an agent left that device running, holding the console port the next lab needed).
        An empty `existing` (the lab folder could not be read) concludes nothing. -> [(member, lab, node)] removed."""
        if not existing:
            self._orphans, self._gone_labs = set(), set()
            return []
        existing = set(existing) | set(self._labs["list"] or ())     # a file away for less than LAB_GRACE_S: _drop_vanished's
        seen = set()
        for mid in list(self.desired.data):
            for e in self.desired.get(mid)["devices"]:
                lab, node = e["lab"], int(e["node"])
                if lab in existing and (lab not in nodes or not nodes[lab] or node in nodes[lab]):
                    continue                            # its lab is there (or cannot be read right now): it stays
                seen.add((mid, lab, node))
        gone = sorted(seen & self._orphans)
        own = self._own_agent_id() if gone else None
        for mid, lab, node in gone:
            # a lab no longer listed, on this server's own agent: stopped, its disk kept (the only copy: none is synced to
            # the master; that agent sets the lab's folder aside). Nor anywhere else when its file is only missing (noted as
            # gone: this service restarted between that note and the stop of its devices). A node gone from a lab that exists
            # is wiped everywhere: a new node under its number must never boot on its disk (audit 12-13, A3-01)
            away = lab not in existing and lab in self._labs["gone"]
            only_copy = bool(own) and mid == own and lab not in existing
            self.unwant(mid, lab, node, "its lab or its node no longer exists (seen on two looks 30 s apart)", wipe=not (only_copy or away))
            if away:
                continue                                    # its copy here is kept with the rest of it (_drop_vanished)
            try:
                self.sync.forget(lab, node)
            except Exception:
                pass
        self._orphans = seen - set(gone)
        # wipe and kept entries of a lab gone on two looks in a row leave the lists (the agents sweep the lab's folder)
        with self.desired.lock:
            listed = {x["lab"] for m in self.desired.data.values() for x in (m.get("kept") or []) + (m.get("wipe") or [])}
        old = listed - set(existing)
        go = (old & self._gone_labs) - set(self._labs["gone"])   # not of a lab that may come back: its set-aside disks are the newest
        if go:
            self.desired.prune(go)
        self._gone_labs = old - self._gone_labs
        return gone

    def holders(self, lab, node):
        """Members that hold (or may still hold) this device: desired there, or reported running there."""
        found = set(self.desired.holders(lab, node))
        found.update(mid for mid, r in list(self.reports.items())
                     if any(e["lab"] == lab and e["node"] == int(node) and e["state"] in RUNNING_STATES for e in r["running"]))
        return sorted(found)

    def fence(self, lab, node, keep=None):
        """Before a device starts on the master (or on member `keep`): stop every copy another member may still hold.
        A stop that cannot be confirmed refuses the start (never two copies of one device)."""
        self.desired._ok()                                      # where the device runs is unknown: never a second copy here (D-1)
        for mid in self.holders(lab, node):
            if mid == keep:
                continue
            r = self.request(mid, lab, node, "stop", why=f"it starts on {self._name_of(keep or clusterspec.MASTER)}: a copy held here stops first")
            if not r["ok"]:
                return r
        return _res(True, "stopped")

    def stop_device(self, mid, lab, node):
        """Stop one device that runs on member `mid` (the Status table's Stop button): through the desired state, as the lab does."""
        if not self.store.get(mid):
            raise LookupError("no such member")
        try:
            node = int(node)
        except (TypeError, ValueError):
            raise ValueError("bad device number")
        if not any(e["lab"] == lab and e["node"] == node and e["state"] in RUNNING_STATES for e in (self.reports.get(mid) or {}).get("running", [])):
            raise LookupError("that device is not running on this machine")
        r = self.request(mid, lab, node, "stop", why="Stop pressed in the cluster's device table")
        if not r["ok"]:
            raise ValueError(r["reason"] or "the machine could not stop it")
        return {"stopped": [node], "state": r["state"]}

    def lab_members(self, lab):
        """{member: [nodes]} this lab has on members: wanted there, reported running there, or placed there."""
        out = {}
        for mid in list(self.desired.data):
            out.setdefault(mid, set()).update(int(e["node"]) for e in self.desired.get(mid)["devices"] if e["lab"] == lab)
        for mid, r in list(self.reports.items()):
            out.setdefault(mid, set()).update(e["node"] for e in r["running"] if e["lab"] == lab and e["state"] in RUNNING_STATES)
        return {m: sorted(n) for m, n in out.items() if n}

    def stop_lab(self, lab, why="its whole lab is stopped"):
        """Stop every device of this lab on every member (the same desired-state path as a stop); placement stays, so a
        restored lab is back stopped. {stopped: [(member, node)], failed: [(member, node, reason)]}."""
        stopped, failed = [], []
        for mid, nodes in self.lab_members(lab).items():
            for n in nodes:
                r = self.request(mid, lab, n, "stop", why=why)
                if r["ok"] or r["state"] == "unavailable":      # unavailable: it stops when the member is back
                    stopped.append((mid, n))
                else:
                    failed.append((mid, n, r["reason"]))
        return {"stopped": stopped, "failed": failed}

    def drop_lab(self, lab, wipe=False, why="its lab is gone", sync_later=None, keep=False):
        """The lab is gone for good: its devices leave every member's desired state (the agent stops them, then sweeps the
        folder once the lab is off the list) and its placement is forgotten. No waiting. `wipe` = also delete their disks
        now (also of stopped devices placed there): the lab is back under the same id and must not start from them.
        `keep`: it may come back (its file is missing): its devices stop, nothing else of it is forgotten.
        Returns the (member, node) pairs it touched."""
        touched = {(mid, n) for mid, nodes in self.lab_members(lab).items() for n in nodes}
        if wipe:
            touched |= {(m, int(n)) for n, m in self.placement.lab(lab).items() if m != clusterspec.MASTER}
        for mid, n in sorted(touched):
            self.unwant(mid, lab, n, why, wipe=wipe)
        if keep:
            return touched
        self.placement.forget_lab(lab)
        clusterspec.release_vnis(lab)
        if sync_later is not None:                         # the caller holds the lab list's lock: its copies go after it
            sync_later.append(lab)
        else:
            self._forget_copies([lab])
        return touched

    def lab_deleted(self, lab):
        """A twinax delete: stop and drop at once, and take the lab off the list now (no 10 min wait before the sweep). Imported
        again under the same id it is a new lab: a start never reuses a disk of the deleted one (_wipe_if_recreated)."""
        r = self.stop_lab(lab, why="its lab is deleted")
        held = self.desired.held_of(lab)
        held |= self.drop_lab(lab, why="its lab is deleted")
        held = self._set_aside_here(lab, held)
        with self._labs_lock:
            self._labs["gone"].pop(lab, None)
            self._labs["deleted"][lab] = self.now()
            self._labs["missing"].pop(lab, None)
            if held:
                self._labs.setdefault("fresh", {}).setdefault(lab, set()).update(held)     # beside what an earlier delete still owes
            self._labs["seen"].pop(lab, None)
            if self._labs["list"] is not None:                                          # (not from `seen`: a lab kept listed until its
                self._labs["list"] = sorted(set(self._labs["list"]) - {lab}) or None    # note is written is not in it)
            self._save_labs()
            self._labs["at"] = 0.0
        try:                                                    # what is owed is in the notes: no machine holds a disk of the lab of
            self.desired.prune({lab})                           # this id any more, and none is named to its next one as the holder
        except OSError as e:
            log.warning("deleted lab %s: the machines' lists were not written: %s", str(lab)[:8], e)
        with self.console_lock:
            self._forget_moved(lab)
        return r

    def _set_aside_here(self, lab, held):
        """A lab is deleted: its folder on this very server is set aside now, under the name its agent never brings back
        (launcher._bring_back). Whatever is put there under the lab's id from here on (the lab moved in again, a save point
        restored) is the new lab's, and no wipe of it is ever owed (second reader of the ar23 review).
        -> the (machine, device) pairs of `held` that still have a disk of it, this server's own only when that failed."""
        own = self._own_agent_id()
        if not own or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", str(lab)):
            return held
        root = os.environ.get("TWINAX_AGENT_DIR", AGENT_DIR)
        src, gone, at = os.path.join(root, "labs", lab), os.path.join(root, "labs-gone"), int(time.time())
        there = [src]
        try:
            if os.path.isdir(gone):                             # set aside while its file was away: deleted now, it never comes back
                there += [os.path.join(gone, n) for n in sorted(os.listdir(gone)) if re.fullmatch(re.escape(lab) + r"-\d{9,}", n)]
            there = [p for p in there if os.path.lexists(p)]
            if src in there:
                self._let_go_here(own, lab, src)
            for p in there:
                os.makedirs(gone, exist_ok=True)
                while os.path.lexists(os.path.join(gone, f"{lab}-left-{at}")):
                    at += 1
                with contextlib.suppress(FileNotFoundError):    # its agent was first
                    durable.moved(p, os.path.join(gone, f"{lab}-left-{at}"))
            if os.path.lexists(src):
                raise OSError("something of it is written there again")
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("deleted lab %s: its folder here is not set aside (%s): its disks are wiped before a device of that id starts",
                        str(lab)[:8], e)
            for p in there:                                     # also of a device nothing lists: put there, never started
                with contextlib.suppress(OSError):
                    held = held | {(own, int(n)) for n in os.listdir(p) if re.fullmatch(r"[0-9]{1,9}", n)}
            return held
        with self._labs_lock:                                   # nor owes what an earlier delete could not set aside (saved by lab_deleted)
            self._labs.get("fresh", {}).get(lab, set()).difference_update([x for x in self._labs["fresh"].get(lab, ()) if x[0] == own])
        return {x for x in held if x[0] != own}

    def _let_go_here(self, own, lab, src):
        """Nothing uses this deleted lab's folder on this server any more, by its agent's own word on the list as it is now (its
        last report may be older than a start, or than this service), or OSError. What its containers left mounted in it is let go."""
        points = sys.modules.get("snapshots")
        if points and points.JOBS.state(lab)["running"]:
            raise OSError("a save point of it is being made or restored")
        quiet = OSError("its agent has not said that every device of it is stopped")
        if self._unusable(self.store.get(own), False):
            raise quiet
        self.desired.touch(own)                                 # asked: with nothing new to say it reports every 30 s only
        if not self.applied(own, 5.0) or own in self.lab_members(lab):
            raise quiet
        def mounts():
            with open("/proc/self/mountinfo", errors="surrogateescape") as f:       # (any mount's name, in any bytes)
                return [m for m in (re.sub(r"\\([0-7]{3})", lambda x: chr(int(x[1], 8)), line.split()[4]) for line in f) if m.startswith(src + "/")]
        for m in sorted(mounts(), reverse=True):                # (its agent does it at its next pass, by the folder's old name)
            subprocess.run(["umount", "-l", m], capture_output=True, timeout=20)
        if mounts():
            raise OSError("a container's files are still mounted in it")

    # ---- admin
    def local(self):
        """The master itself, as a member: the pool is master + satellites."""
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
        import caps, outside
        taps = tuple(outside.host_taps())                   # a host tap made or gone: its TAP cloud at once, not in 10 minutes
        if not getattr(self, "_caps", None) or self.now() - self._caps_at > 600 or taps != getattr(self, "_taps", taps):
            self._caps, self._caps_at = caps.probe(), self.now()
        self._taps = taps
        res = caps.resources()
        try:                                                # its card says "host tight"
            if self.now() - getattr(self, "_wall_at", -1e9) >= 2.0:       # one look per heartbeat's time, not one per request
                import core, reserve
                w = core.wall_here() or res.get("wall")
                self._wall, self._wall_at = (w, reserve.note(w, reserve.largest([]))), self.now()
            if getattr(self, "_wall_hold", None) is None:
                import reserve
                self._wall_hold = reserve.Hold()
            res["wall"] = self._wall_hold(self._wall[0], self.now())      # not in place a moment ago: held a minute
            import deps
            res["notes"] = [n for n in (self._wall[1], deps.note()) if n]
        except Exception:
            pass
        return cs.Member(id="master", name=socket.gethostname() + " (master)", addr="", state="healthy",
                         caps=self._caps, res=res, last_seen=self.now())

    def view(self):
        members = [self.local()] + self.store.all()
        now = self.now()                                    # quiet_s on our clock: a skewed browser clock must not matter
        covered = iolicence.hosts(self.iourc)
        return {"members": [{**{k: v for k, v in vars(m).items() if k not in ("addrs", "dial")}, "caps": {k: v for k, v in (m.caps or {}).items() if k != "hostid"}, **self._host_label(m), "no_path": self.cant_reach(m.id) if m.state in USABLE else [], "quiet_s": max(0, round(now - m.last_seen)), "probes": (self.reports.get(m.id) or {}).get("probes", []),
                              "running": (self.reports.get(m.id) or {}).get("running", []), "copied": self.last_copy(m), "other_qemu": self.other_qemu(m, members), "iol_licence": self.iol_licence(m, covered),
                              "held": self.held_by(m.id) if m.state not in STOPPABLE else [], "may_run": m.state not in STOPPABLE and placement_mod.stops_in(m, now=self.now) > 0} for m in members], "pool": cs.pool(members),
                }

    def other_qemu(self, m, members):
        """Why a machine's QEMU is not the cluster's: {"has", "want"}, or None. A running device may
        not move to the older one without a restart (mover._not_live), and what was tested on one is not proven on another. With no cluster QEMU turned on, the machines that
        answer are compared with this server's own (12-22: a reinstall dropped it everywhere and nothing said so)."""
        own = next((x for x in members if (x.caps or {}).get("agent_port")), None)      # what starts this server's devices
        ver = lambda x: ((own if own and x.id == clusterspec.MASTER else x).caps or {}).get("qemu_version")
        nq = self.twinax_qemu()
        want = nq["version"] if nq else own and ver(own)
        return {"has": ver(m), "want": want} if want and m.state in USABLE and ver(m) and ver(m) != want else None

    def last_copy(self, m):
        """What is safe here of the virtual machines another machine runs (the one type copied while it runs): {"at": the oldest
        of their last copies (None: no copy at all), "missing": how many have none yet}. None where there is none, and for
        this server's own devices."""
        own = m.id == "master" or (m.caps or {}).get("agent_port")
        here = [] if own else [e for e in (self.reports.get(m.id) or {}).get("running", []) if e.get("lab") and e.get("node") is not None and e.get("state") == "running"
                              and (self.sync.kind(e["lab"], int(e["node"])) or self._kind(e["lab"], int(e["node"]))) == "qemu"]
        if not here:
            return None
        at = [self._as_of(e["lab"], int(e["node"])) for e in here]
        return {"at": min((t for t in at if t is not None), default=None), "missing": at.count(None)}

    def held_by(self, mid):
        """[{lab, node, name}] a machine is asked to run: what it held when it went away, while it does not answer."""
        return [{"lab": e["lab"], "node": int(e["node"]), "name": e.get("name") or f"device {e['node']}"} for e in self.desired.get(mid)["devices"]]

    def iol_licence(self, m, covered):
        """{host, covered} for every machine IOL can run on: an x86 one (or one whose processor is not reported),
        whatever its agent can run today: the licence belongs to the machine (workstation, agent 0.5.3, reports no iol and got
        no field, 2026-11-30). Not for the agent beside the master (the master's own machine: its line is the master's)."""
        c = m.caps or {}
        if m.id == "master":
            host = socket.gethostname()
        elif not c.get("agent_port") and (c.get("arch") or "x86_64") in ("x86_64", "amd64", "i686", "i386"):
            host = c.get("hostname") or m.name
        else:
            return None
        return {"host": host, "covered": host in covered}       # no host id shown (legal LG-08): the user's own licence line only

    def set_iol_licence(self, mid, key):
        """Write the admin's key for this machine into the master's licence file, under the machine's own name."""
        m = self.local() if mid == "master" else self.store.get(mid)
        if m is None:
            raise LookupError(f"no machine {mid}")
        lic = self.iol_licence(m, set())
        if lic is None:
            raise ValueError(f"{m.name} does not run IOL devices")
        iolicence.set_key(lic["host"], key, self.iourc)
        log.info("IOL licence line written for %s", lic["host"])          # never the key
        return {"host": lic["host"], "covered": True}

    def set_state(self, mid, state):
        if mid == clusterspec.MASTER:
            raise ValueError("this is the server itself: it takes devices always")
        with self.rows:
            m = self.store.get(mid)
            if not m:
                raise LookupError("no such member")
            m.state = state
            self.store.upsert(m)
        self._beats.pop(mid, None)                           # it left (sleep, reboot, power-off): its next agent process is no clone
        return vars(m)

    def set_drain(self, mid, on):
        """An admin's Drain (audit M-33, L-11): a flag kept across the machine's silence, sleep and reboot (decision D-10).
        Turning it off gives the machine its real state back (an offline one stays offline, never "healthy") and, when it
        can take devices again, hands it the starts that waited for it."""
        if mid == clusterspec.MASTER:
            raise ValueError("this is the server itself: it takes devices always")
        with self.rows:
            m = self.store.get(mid)
            if not m:
                raise LookupError("no such member")
            was, m.drained = m.state, bool(on)
            if m.drained and m.state in USABLE:
                m.state = "draining"
            elif not m.drained and m.state == "draining":
                m.state = "degraded" if m.bad >= cs.DEGRADE_AFTER else "healthy"
            self.store.upsert(m)
        if was not in USABLE and m.state in USABLE and self.on_back:
            try:
                self.on_back(mid)
            except Exception:
                log.exception("the starts waiting for %s were not handed on", mid)
        return vars(m)


class _Handler(BaseHTTPRequestHandler):
    def _fail500(self):
        """Inside an except: the exception to the journal under a short id, only the id in the reply (audit R-12)."""
        eid = os.urandom(4).hex()
        log.exception("cluster request failed (error %s)", eid)
        self._reply(500, {"error": f"the server failed on this request (error {eid}): its journal has the details"})

    ctl = None
    protocol_version = "HTTP/1.1"                              # keep-alive: one connection carries every heartbeat
    _nodelay_said = False
    timeout = REQ_IDLE_S                                       # bounds every read; heartbeats come every 2 s, held requests answer in 25 s

    def setup(self):
        # TCP_NODELAY: over TLS 1.3 the session tickets and the headers go out as small writes, and Nagle held each reply
        # until the member's delayed ACK, 40 ms (every IOL start's licence fetch paid it: 0.09 -> 0.15 s; A/B 41 -> 0.5 ms,
        # 2026-12-01). Not the stdlib switch: an MPTCP socket on a kernel without the option would fail every request.
        self.request.settimeout(HANDSHAKE_S)               # the TLS handshake, bounded, in this connection's thread (R1)
        self.request.do_handshake()
        super().setup()
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError as e:
            if not _Handler._nodelay_said:                  # said once: replies to members keep the 40 ms stall here
                _Handler._nodelay_said = True
                log.warning("member listener: TCP_NODELAY not available (%s): replies may wait for delayed ACKs", e)

    def log_message(self, *a):
        pass

    def _reply(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _peer(self):
        return (getattr(self, "client_address", None) or ("",))[0]

    def _cn(self):
        cert = self.connection.getpeercert() or {}
        return next((v for rdn in cert.get("subject", ()) for k, v in rdn if k == "commonName"), None)

    def do_GET(self):
        try:
            url = urllib.parse.urlsplit(self.path)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
            cn = self._cn()
            self.ctl.member_gate(cn, self._peer(), self.headers.get("X-Twinax-Boot"))
            if url.path == "/desired":
                return self._reply(200, self.ctl.get_desired(cn))
            if url.path == "/wait":
                v = int(q["v"]) if (q.get("v") or "").lstrip("-").isdigit() else None
                return self._reply(200, self.ctl.wait_change(cn, v, q.get("h") or None))
            if url.path == "/image":
                return self._image(cn, q)
            if url.path == "/seed":
                return self._seed(cn, q)
            return self._reply(404, {"error": "unknown"})
        except PermissionError as e:
            self._reply(403, {"error": str(e)})
        except LookupError as e:
            self._reply(410, {"error": str(e), **({"removed": True} if isinstance(e, MemberRemoved) else {})})
        except RuntimeError as e:                              # fail-stop (D-1): a quiet 503 while the list cannot be read
            if self.ctl.desired.broken:
                return self._reply(503, {"error": str(e)})
            self._fail500()
        except Exception as e:
            self._fail500()

    def _image(self, cn, q):
        """Stream one image file to a member: path confined to <addons>/<kind>/<image>/, sha256 in X-Sha256."""
        self.ctl._member(cn)
        try:
            path, size = self.ctl.image_file(q.get("kind"), q.get("image"), q.get("file"))
        except ValueError as e:
            return self._reply(400, {"error": str(e)})
        except OSError:
            return self._reply(404, {"error": "no such image file"})
        if q.get("ask"):                                        # only whether it is here (Agent.drop_images): no checksum, no bytes
            st = os.stat(path)
            return self._reply(200, {"size": size, "stamp": f"{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"})
        before = os.stat(path)
        sha = self.ctl.image_sha(path)
        after = os.stat(path)
        same = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        # the rest of a copy that was cut (A-508): only while the file is the one the member has the beginning of
        rest = re.fullmatch(r"bytes=(\d{1,18})-", self.headers.get("Range") or "")
        start = int(rest[1]) if rest and self.headers.get("If-Range") == f'"{sha}"' and int(rest[1]) <= size else 0
        self.send_response(206 if start else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size - start))
        if start:
            self.send_header("Content-Range", f"bytes {start}-{size - 1}/{size}")
        self.send_header("X-Sha256", sha)
        if ((self.ctl.store.get(cn).caps or {}).get("agent_port")):
            # this server's own agent: the file is on this machine, it links it instead of a second copy on the same disk
            # (audit 12-08, M11); an image is replaced by a new file, never written in place, so the link keeps its bytes
            self.send_header("X-Local-Path", urllib.parse.quote(os.path.abspath(path)))
            if same:                                           # which file the checksum is of: the agent links only that
                self.send_header("X-Local-Id", f"{after.st_dev}:{after.st_ino}:{after.st_size}:{after.st_mtime_ns}")   # (C9)
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start)
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    self.wfile.write(chunk)
        except (OSError, ssl.SSLError):                        # the member went away mid-copy: it asks for the rest
            self.close_connection = True

    def _seed(self, cn, q):
        """GET /seed?lab&node&disk: the synced overlay a moved device starts from (streamed, only to the member it is placed on)."""
        try:
            path = self.ctl.seed_file(cn, q)
        except (OSError, ValueError):
            return self._reply(404, {"error": "no synced disk"})
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(os.path.getsize(path)))
        self.end_headers()
        try:
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    self.wfile.write(chunk)
        except (OSError, ssl.SSLError):
            self.close_connection = True

    def _ratetest(self):
        """POST /ratetest: a member times this upload to learn the rate of its path to us; the body is read and thrown away."""
        self.ctl._member(self._cn())
        left = min(int(self.headers.get("Content-Length") or 0), 16 << 20)
        while left > 0:
            got = self.rfile.read(min(left, 1 << 18))
            if not got:
                break
            left -= len(got)
        self._reply(200, {"ok": True})

    def _sync(self):
        """POST /sync?lab&node&disk&gen&seq&kind[&base]: the body is one disk file, streamed to a .part and handed to the store."""
        url = urllib.parse.urlsplit(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        left, part = int(self.headers.get("Content-Length") or 0), os.path.join(self.ctl.dir, f"upload-{uuid.uuid4().hex}.part")
        try:                                                  # who and how much, before anything is written (audit M-01)
            self.ctl.member_gate(self._cn(), self._peer(), self.headers.get("X-Twinax-Boot"))
            self.ctl.sync_allowed(self._cn(), q, left)
        except (PermissionError, LookupError, ValueError) as e:
            self.close_connection = True                      # the body is never read
            return self._reply(403 if isinstance(e, PermissionError) else 410 if isinstance(e, LookupError) else 400,
                               {"error": str(e), **({"removed": True} if isinstance(e, MemberRemoved) else {})})
        except OSError as e:
            self.close_connection = True
            return self._reply(507, {"error": str(e)})
        landed = [0]                                          # bytes already on disk leave the count as they land (round 2, item 5)
        try:
            return self._sync_body(q, left, part, landed)
        finally:
            self.ctl.sync_done(left - landed[0])

    def _sync_body(self, q, left, part, landed):
        try:
            with open(part, "wb") as f:
                while left > 0:
                    chunk = self.rfile.read(min(left, 1 << 18))
                    if not chunk:
                        self.close_connection = True
                        return
                    f.write(chunk)
                    left -= len(chunk)
                    self.ctl.sync_done(len(chunk))
                    landed[0] += len(chunk)
            try:
                return self._reply(200, self.ctl.receive_sync(self._cn(), q, part))
            except syncstore.SyncError as e:
                return self._reply(400, {"error": str(e)})
        finally:
            try:
                os.remove(part)
            except OSError:
                pass

    def do_POST(self):
        try:
            if self.path == "/ratetest":
                return self._ratetest()
            if self.path.startswith("/sync?"):
                return self._sync()
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1 << 20:
                return self._reply(413, {"error": "too large"})
            body = json.loads(self.rfile.read(n) or b"{}")
            cert = self.connection.getpeercert() or {}
            cn = next((v for rdn in cert.get("subject", ()) for k, v in rdn if k == "commonName"), None)
            if self.path == "/hb":
                return self._reply(200, self.ctl.heartbeat(cn, body, self.client_address[0]))
            self.ctl.member_gate(cn, self._peer(), self.headers.get("X-Twinax-Boot"))
            if self.path == "/leave":
                if not cn or cn != body.get("id"):
                    raise PermissionError("certificate does not match the member id")
                return self._reply(200, self.ctl.set_state(cn, GOING.get(body.get("why"), "powered_off")))
            if self.path == "/report":
                return self._reply(200, self.ctl.report(cn, body))
            if self.path == "/console":
                return self._reply(200, self.ctl.console_answer(cn, body))
            return self._reply(404, {"error": "unknown"})
        except PermissionError as e:
            self._reply(403, {"error": str(e)})
        except LookupError as e:
            self._reply(410, {"error": str(e), **({"removed": True} if isinstance(e, MemberRemoved) else {})})
        except RuntimeError as e:                              # fail-stop (D-1): a quiet 503 while the list cannot be read
            if self.ctl.desired.broken:
                return self._reply(503, {"error": str(e)})
            self._fail500()
        except Exception as e:                                 # never kill the listener on one bad request
            self._fail500()


def make_server(ctl, addr, port=PORT):
    """The mutual-TLS listener (not started). Every route checks the client certificate's CN."""
    cert, key = pki.server_files(ctl.dir)
    ca = os.path.join(ctl.dir, "ca.pem")                    # trusting members needs the certificate only, never the key
    if not os.path.exists(ca):
        ca, _ = pki.ensure_ca(ctl.dir)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert, key)
    tls.load_verify_locations(ca)
    tls.verify_mode = ssl.CERT_OPTIONAL
    handler = type("H", (_Handler,), {"ctl": ctl})
    srv = ThreadingHTTPServer((addr, port), handler, bind_and_activate=False)
    try:                                                    # MPTCP when this kernel has it (plain TCP members are served the same):
        m = socket.socket(srv.address_family, socket.SOCK_STREAM, getattr(socket, "IPPROTO_MPTCP", 262))   # a member with two links keeps its connection
        try:                                                # older kernels (5.15) refuse TCP_NODELAY on MPTCP: plain TCP there,
            m.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # never a reply held 40 ms for a delayed ACK
        except OSError:
            m.close()
            raise
        srv.socket.close()
        srv.socket = m
    except OSError:
        pass
    srv.server_bind()
    srv.server_activate()
    srv.daemon_threads = True
    # the handshake runs in each connection's own thread (_Handler.setup), never in the one accept thread: a member that
    # went silent between TCP connect and its ClientHello blocked every new connection (review 2026-12-02, R1)
    srv.socket = tls.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    # a connection whose handshake fails or times out (a scan, a member gone mid-connect) is one line, not a traceback
    srv.handle_error = lambda request, addr: log.info("member listener: a connection from %s ended: %s", addr[0], sys.exc_info()[1])
    return srv


# ---------------------------------------------------------------- runtime on the master (skipped when imported by tests)
CTL = None


def ready_mark(mid, seconds, boot=None):
    """The mark of one boot's readiness on a member: its recorder's boot number when the agent sends it, the seconds only
    from an older agent (two boots ready at the same second were one, the second never said: audit 12-13, A1-09)."""
    return ("member", mid, seconds) if boot is None else ("member", mid, "boot", boot)


def _start():
    global CTL
    import core
    # before the listener answers any heartbeat: a soft-reboot kept /run, and its shutdown mark parked every member's
    # devices at each beat until it went (E1b-01; review of the fixes, item 5: it went only after every import)
    if Controller.clear_down_mark():
        log.warning("shutdown mark of a soft-reboot removed")
    CTL = Controller(os.path.join(core.DATA, "cluster"))
    try:
        CTL.note_origins()                                   # before any start (A2-04)
    except Exception:
        log.exception("copies' origins not looked at")
    def view(c):
        core.need_admin(c.user)
        out = CTL.view()
        for m in out["members"]:
            for e in m["held"]:                              # the lab by its file, as everywhere on screen
                e["path"] = core.lab_paths().get(e["lab"])
        return out
    core.EXTRA_ROUTES[("GET", "/manage/cluster")] = view
    core.EXTRA_ROUTES[("POST", "/manage/cluster/add")] = _route_add
    core.EXTRA_ROUTES[("POST", "/manage/cluster/iol-licence")] = lambda c: _admin(c, lambda: CTL.set_iol_licence(str(c.body.get("id")), str(c.body.get("key") or "")))
    core.EXTRA_ROUTES[("POST", "/manage/cluster/remove")] = _route_remove
    core.EXTRA_ROUTES[("POST", "/manage/cluster/stop")] = lambda c: _admin(c, lambda: CTL.stop_device(str(c.body.get("member")), str(c.body.get("lab_id")), c.body.get("node")))
    CTL.lab_path = lambda lab: core.lab_paths().get(lab)
    CTL.labs_source = lambda want=(): list(set(core.lab_paths(set(want) or None)) | core.set_aside_lab_ids())   # a restore's set-aside labs are kept (full review 12-06, D20)    # read again at once when a wanted lab is not in the kept list
    core.EXTRA_ROUTES[("POST", "/manage/cluster/drain")] = lambda c: _admin(c, lambda: CTL.set_drain(str(c.body.get("id")), bool(c.body.get("on", True))))
    CTL.console_span = core.console_span
    CTL.nat = core.nat_word
    CTL.ctr_dir = os.path.join(core.DATA, "engine", "ctr")

    def lab_gone(lab_id, node):
        rel = core.lab_paths({lab_id}).get(lab_id)          # read now when the id is not in the kept list
        if not rel:
            return True
        try:
            nodes = {int(n) for n in core.lab_nodes(rel)}
        except Exception:
            return False                                    # cannot be read right now: nothing is concluded
        return bool(nodes) and int(node) not in nodes
    CTL.lab_gone = lab_gone
    import live as _live
    CTL.on_ready = lambda lab, node, seconds, mid, late=None, boot=None: _live.ready_seen(
        lab, node, seconds, ready_mark(mid, seconds, boot), machine=mid, late=late)
    CTL.on_back = lambda mid: threading.Thread(target=_live.machine_back, args=(mid,), daemon=True, name="machine-back").start()
    CTL.on_stale_ends = lambda mid, labs: threading.Thread(target=_live.ends_stale, args=(mid, labs), daemon=True, name="stale-ends").start()
    def _recover_moves():                                  # a move a restart cut is resolved once both its machines have
        while True:                                        # reported since this start (audit M-17, L-7; review 6, item 3); one a
            time.sleep(30)                                 # full disk stopped at its switch, once there is room (Duet A-606)
            try:
                if CTL.mover.cut:
                    CTL.mover.recover()
            except Exception:
                log.exception("moves cut by a restart not resolved")
    threading.Thread(target=_recover_moves, daemon=True, name="recover-moves").start()

    def _relay_consoles():                                 # member devices' consoles at this server's address (own terminal
        import conrelay                                    # app's telnet:// link; a member answers this server only: CB-12)
        relay = conrelay.Relay()
        while True:
            try:
                relay.sync(conrelay.wanted(CTL))
            except Exception:
                log.exception("console relay")
            time.sleep(1)                                  # well inside the 5 s a start waits for its port (launcher._wait_free)
    threading.Thread(target=_relay_consoles, daemon=True, name="console-relay").start()
    CTL.on_links = _live.links_applied
    CTL.on_day0 = _live.day0_seen
    CTL.on_machine = _live.machine_seen
    CTL.on_cloud_wait = _live.cloud_wait_seen
    CTL.on_disk_wait = _live.disk_wait_seen
    try:
        import host
        span = core.console_span()
        did = host.reserve_ports(os.path.join(core.DATA, "restore.json"), *span)
        core._kept_away[0] = span[1]
        if did:
            log.info("console ports %s are kept away from outgoing connections on this server", did)
    except Exception:
        log.exception("console ports not reserved")
    wall_apply(say_off=True)                                # the master is a node: its labs get the same memory wall (reserve.py)
    threading.Thread(target=_wall_forever, daemon=True, name="lab-wall").start()
    placement_mod.register(core, lambda: CTL)
    import reapply
    reapply.register(core, lambda: CTL)
    _wrap_node_ready(core)
    threading.Thread(target=_serve_forever, daemon=True, name="cluster-listener").start()
    threading.Thread(target=_ticker, daemon=True, name="cluster-health").start()
    threading.Thread(target=_adopt_forever, daemon=True, name="cluster-local-agent").start()


def _host_agent_paired(port=None):
    port = port or LOCAL_AGENT_PORT
    return any(int((m.caps or {}).get("agent_port") or 0) == port for m in CTL.store.all())


def _adopt_forever():
    """Pair the agent of this host (twinax-master package) as soon as it listens: a cheap connect test every 2 s until it
    is paired, then every minute. Every minute only, on a fresh Fedora install every start asked in the first minute
    failed "the agent on this server is not running" while it was up and waiting to be paired (test master 12-06)."""
    while True:
        try:
            r = CTL.adopt_local_agent()
            if r:
                log.info("paired the agent on this host: %s", r)
        except ValueError as e:
            log.warning("agent on this host not paired: %s", e)
        except Exception:
            log.exception("agent on this host")
        time.sleep(ADOPT_SOON_S if not _host_agent_paired() else 60)


ADOPT_SOON_S = 2


AGENT_DIR = "/var/lib/twinax-agent"                      # this host's own agent's folder (agent/twinax_agent.py state_dir)
MASTER_DROPIN = os.environ.get("TWINAX_MASTER_DROPIN", "/etc/systemd/system/twinax-agent.service.d/twinax-master.conf")


def _agent_unit_up():
    """This host's agent service is this server's own (the master package's drop-in is there: an agent of another use,
    e.g. a workstation that is a member, is never waited for) and is running or on its way (an install restarts it twice
    in its first seconds)."""
    if not os.path.exists(MASTER_DROPIN):
        return False
    import core
    p = core.tool(["systemctl", "is-active", "twinax-agent.service"], capture_output=True, text=True, timeout=5)
    return p.stdout.strip() in ("active", "activating", "reloading")


def _start_own_agent():
    """This server's own agent service is asked to start (only where the master package's drop-in says it is ours).
    -> True when systemd took the request."""
    if not os.path.exists(MASTER_DROPIN):
        return False
    try:
        import core
        p = core.tool(["systemctl", "start", "--no-block", "twinax-agent.service"], capture_output=True, text=True, timeout=10)
        log.info("this server's agent was not running: asked systemd to start it (%s)", "taken" if p.returncode == 0 else (p.stderr or "").strip()[-120:])
        return p.returncode == 0
    except Exception as e:
        log.warning("this server's agent could not be started: %s", e)
        return False


def host_agent_soon(wait_s=30, now=time.monotonic, sleep=time.sleep, unit_up=None):
    """Before a start on this server is refused for want of its agent: when that agent's service is running or starting
    but the agent is not paired yet (the first seconds after an install), pair it as soon as it listens and wait for its
    first report, up to `wait_s`. True when it is paired and answering. An agent whose service is not running is
    started by this server itself, once per call (its own service, the master package's): before, the start was refused
    with a command for the user to type on the server (audit 12-08, M34)."""
    import placement
    unit_up = unit_up or _agent_unit_up
    end, asked = now() + wait_s, False
    while True:
        host = placement.host_agent(CTL.store.all())
        if host and host.get("state") in ("healthy", "degraded"):
            return True
        if host is not None and not unit_up():
            # paired, and its service is down (stopped, crashed): asked to start once, else said at once. Every start
            # waited the whole 30 s for it before saying so (second pass 12-08, P-2)
            if asked or not _start_own_agent():
                return False
            asked = True
        if host is None:
            try:
                if CTL.adopt_local_agent():
                    log.info("paired the agent on this host for a start")
                    continue                            # look at its row again at once
                if not _host_agent_paired() and not unit_up():
                    if asked or not _start_own_agent():
                        return False                    # not ours to start, or it did not start: nothing to wait for
                    asked = True
            except Exception as e:
                log.warning("agent on this host not paired for a start: %s", e)
                return False
        if now() >= end:
            return False
        sleep(1)


def _wrap_node_ready(core):
    """/node/ready for a device on a member answers from its report and its remote console; everything else is core's."""
    local = core.node_ready

    def node_ready(user, cookie, q):
        lab_id, node = core.lab_uuid(core.need_lab(user), cookie), int(q.get("node", 0))
        if member_of(lab_id, node) is None:
            return local(user, cookie, q)
        return CTL.ready_remote(lab_id, node, q)
    core.node_ready = node_ready


def console_target(lab, node, tenant):
    """(host, port, why) for a device's console. Local devices: ("127.0.0.1", the usual port, ""). A device on a member:
    that member's address and the device's port there; `why` is non-empty when it cannot be reached (offline, not started)."""
    import core
    port = core.console_port_of(lab, node, tenant)
    t = CTL.console_target(lab, node, port) if CTL else None
    return ("127.0.0.1", core.console_dial(tenant, node, lab), "") if t is None else (t["host"], t["port"], t["reason"])


def member_of(lab, node):
    """The member a device is placed on, or None for the master (also None when the cluster is not running)."""
    if CTL is None:
        return None
    m = CTL.placement.member_of(lab, node)
    return None if m == clusterspec.MASTER else m


def _route_remove(c):
    mid = str(c.body.get("id"))
    try:
        _admin(c, lambda: CTL.remove_member(mid, lose=c.body.get("lose") is True))
    except OnlyThere as e:                                  # not a refusal: the page asks once more, and sends `lose`
        return {"removed": None, "only_there": str(e)}
    return {"removed": c.body.get("id")}


def _admin(c, fn):
    """Admin only; a refusal in plain words (ValueError) or a missing member (LookupError) becomes a clean error."""
    import core
    core.need_admin(c.user)
    try:
        return fn()
    except ValueError as e:
        raise core.Fail(400, str(e))
    except LookupError as e:
        raise core.Fail(404, str(e))


def _route_add(c):
    """Add a satellite by its IP: the whole request."""
    return _admin(c, lambda: CTL.add_member(c.body.get("ip")))


def _serve_forever():
    """Listen on every address (mutual TLS guards all routes), so a change of this server's address never cuts members
    off: they learn the new one from the heartbeat reply (or from recheck_routes) and keep the old as fallback."""
    while True:
        try:
            make_server(CTL, "0.0.0.0").serve_forever()
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:   # RuntimeError: pki refused a CA it cannot make
                                                     # again (its key gone); SubprocessError: openssl failed (review 12-02, R2)
            log.warning("cluster listener on port %s: %s (retrying)", PORT, e)
        time.sleep(10)


_swept = [0.0]


def _sweep_orphans():
    """Every 30 s: devices on members whose lab or node no longer exists are stopped (CTL.sweep_orphans)."""
    if time.time() - _swept[0] < 30:
        return
    _swept[0] = time.time()
    import core
    wanted = {e["lab"] for mid in list(CTL.desired.data) for e in CTL.desired.get(mid)["devices"]}
    paths = core.lab_paths(wanted or None)              # read now when a wanted lab is not in the kept list: a new lab is never "gone"
    nodes = {}
    for lab in wanted & set(paths):
        try:                                            # a lab file copied by hand: both files have the id, and the devices of
            each = [{int(n) for n in core.lab_nodes(p)} for p in core._labids["all"].get(lab) or [paths[lab]]]      # either stay
            nodes[lab] = set().union(*each) if all(each) else set()              # (Duet A-103: the other's were wiped)
        except Exception:
            nodes[lab] = set()                          # cannot be read now: nothing is concluded for it
    CTL.sweep_orphans(set(paths) | core.set_aside_lab_ids(), nodes)   # labs a restore set aside are not orphans (D20)


OLD_WALL_NOTE = "no memory wall for labs:"   # the card line of agents before 0.7.17 (replaced on the master)
WALL_APPLY_S, WALL_TICK_S = 600.0, 2.0      # as the agent: the wall again every 10 min (a RAM change, an undo's off mark
                                            # respected), the runtime slow-down line every 2 s (off until the bench decides)


def wall_apply(say_off=False):
    """reserve.apply() on this server, its changes said in the log. Never raises. `say_off`: at service start, a wall
    turned off by hand is said once (the periodic apply stays quiet about it). -> the wall's state."""
    try:
        import reserve
        got = reserve.apply()
        if got is None:                                    # another apply or an undo holds the lock: this round is skipped
            log.info("memory wall for labs: busy (an undo or another apply runs), tried again next round")
            return None
        if got.get("off"):
            if say_off:
                log.warning("memory wall for labs: %s", (got["wall"] or {}).get("why"))
            return got["wall"]
        for line in got["did"]:
            log.info("%s", line)
        if not (got["wall"] or {}).get("ok") and (got["wall"] or {}).get("why"):
            log.warning("memory wall for labs: %s", got["wall"]["why"])
        return got["wall"]
    except Exception:
        log.exception("memory wall for labs not set")
        return None


def _wall_forever(sleep=time.sleep, rounds=None):
    import reserve
    n = 0
    while rounds is None or n < rounds:
        sleep(WALL_TICK_S)
        n += 1
        try:
            reserve.tick()
        except Exception:
            log.exception("lab wall: runtime line not set")
        if n % int(WALL_APPLY_S / WALL_TICK_S) == 0:
            wall_apply()


def _ticker():
    while True:
        try:
            with CTL.rows:                                  # silence timeouts write rows too (audit M-48)
                changed = cs.tick(CTL.store, time.time())
            for mid, old, new in changed:
                log.info("cluster member %s: %s -> %s", mid, old, new)
            CTL.recheck_routes()
            _sweep_orphans()
        except Exception:
            log.exception("cluster health tick failed")
        time.sleep(TICK_S)


if __name__ != "__main__" and os.environ.get("TWINAX_CLUSTER_TEST") != "1":
    try:
        _start()
    except ImportError:                                        # imported outside the twinax service
        pass

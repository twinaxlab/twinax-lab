#!/usr/bin/env python3
"""twinax-agent: the twinax lab agent. Lends this machine's RAM, CPU and disk to a twinax lab server.
(Its files and its service keep the internal name twinax-agent; `twinax-agent` runs the same commands.)

    twinax-agent run             service mode (systemd): waits to be paired by a server (it dials this machine's IP from
                                 twinax lab, Machines), then heartbeat every 2 s, self-check every 60 s
    twinax-agent unpair          forget the server (restart the agent afterwards to be paired again)
    twinax-agent status          what this agent knows (no secrets printed)
    twinax-agent leave           tell the server this machine is leaving (used by package removal)
    twinax-agent announce WHAT   sleep | wake | down: this machine sleeps, woke, or reboots/powers off (sleep hook, shutdown unit)
    twinax-agent cleanup         stop every device here and remove what the agent made (package removal)

Python 3.10+ stdlib only. State under /var/lib/twinax-agent (TWINAX_AGENT_DIR overrides it, for tests)."""
import collections, concurrent.futures, contextlib, http.client, json, logging, os, random, re, shutil, signal, socket, ssl, statistics, subprocess, sys, threading, time, urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import durable
durable.install()                               # every rename of the agent reaches the disk whole (LF-12)
import l6d_multirun, l6g_logread, l6g_selfupdate, l6g_sysinfo        # the master's log viewer and bug report; the agent's own update (L6g)
import caps, fec as fecmod, host, images, mptcp, reserve, twinaxqemu, launcher as launcher_mod, migrate as migrate_mod, net as netmod, pairing, sync as syncmod

VERSION = "1.0"                    # the server's number (core.py), always the same one (owner 12-27); before it had its own: 0.10.7; .4: opens the web pages of its devices; 0.10: every name on the machine is twinax's (A7), .1: a device's start is its oldest process's (A23), .2: a master's deps ask for python3-asyncssh, .3: config CDs carry Rock Ridge names (A9); 0.9: the package is twinax-agent (Part 8 step 4); .1: a lab file away loses no disk; .2: 32-bit zlib; .3: vIOS reads its config disk; .4: the recorder hears every stop; .5: the PC simulator names its build
ARCH_EXIT = 78                     # EX_CONFIG: not an x86-64 machine (twinax-agent.service: RestartPreventExitStatus)
HB_EVERY_S, HB_TIMEOUT_S, SELFCHECK_S = 2.0, 5.0, 60.0
LABS_FRESH_S = 60.0           # with the 40 s in which the server lists a new lab, still under launcher.NEW_LAB_S
BACKOFF_MAX_S = 30.0
FEC_EVERY_S, FEC_PINGS = 30.0, 25           # loss toward each tunnel peer: 25 pings every 30 s (two lossy samples = a minute: FEC on)
SILENT_STOP_S, FROZEN_STOP_S = 600.0, 1800.0   # master not heard: stop the devices after 10 min; asleep (devices frozen): after 30 min
SYNC_EVERY_S, REPORT_EVERY_S, PROBE_EVERY_S = 2.0, 30.0, 300.0
WAKE_EVERY_S = 20.0                  # how often a device held by a full disk is looked for
ADDRS_EVERY_S, PROBE_RETRY_S = 30.0, 60.0   # re-read our addresses; look again at an address that did not answer
ADDRS_MAX = 64                               # addresses sent to the master (it keeps as many: cluster._clean_addrs)
STATS_EVERY_S = 10.0               # while devices run, their cpu/ram/uptime go to the master this often
WAIT_TIMEOUT_S = 40.0              # a held request: the master answers within 25 s; longer than that means the link is dead
SYNC_RATE_BPS = 20 << 20           # the disk sync's cap until the path to the master has been measured
SYNC_SHARE = 0.6                   # then it is this share of the measured rate (the devices' own traffic keeps the rest)
RATE_MIN_BPS, RATE_MAX_BPS = 1 << 20, 200 << 20
PEER_MAX = 6
IMAGES_EVERY_S = 600.0          # what is cached of images removed on the server is looked for this often
RATE_EVERY_S, RATE_BYTES = 600.0, 4 << 20   # the path to the master is measured with a 4 MB upload, every 10 minutes
SYNC_CHUNK = 1 << 18
ANSWER_WAIT_S = 900.0              # the answer to a copy sent in full
PROBE_SIZES = (1600, 1472)        # DF ping payloads: 1600 carries a 1500-byte guest frame + VXLAN, 1472 is a plain 1500 link
VXLAN_NEEDS = 1550                 # host interface MTU that fits 1500 + VXLAN overhead
log = logging.getLogger("twinax-agent")


def state_dir():
    return os.environ.get("TWINAX_AGENT_DIR", "/var/lib/twinax-agent")


def stop_all(units, run=subprocess.run):
    """Stop these units in one call (side by side). systemd 260+ enqueues none of them when one name is no longer loaded
    (a device that ended between the listing and the stop; seen on 262): then each on its own."""
    if run(["systemctl", "stop", *units], capture_output=True).returncode and len(units) > 1:
        for u in units:
            run(["systemctl", "stop", u], capture_output=True)


def _write(path, data):
    """Written so a power cut leaves the old file or the new one, never an empty one (audit M-51: no fsync; a zero-length
    master.json then made the agent restart for ever, L-13): the new file synced, the old kept as .bak, the folder synced."""
    tmp = path + ".part"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        if os.path.getsize(path) > 0:
            shutil.copy2(path, path + ".bak")
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        dfd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


# ---------------------------------------------------------------- host settings we change (undone on leave/uninstall)
def _restore_path():
    return os.path.join(state_dir(), "restore.json")


def _restore_load():
    try:
        with open(_restore_path()) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def record_mtu(dev, old):
    """Remember a host interface's original MTU in restore.json (first time only: the original, not our own raise)."""
    if dev not in (_restore_load().get("mtu") or {}):
        os.makedirs(state_dir(), mode=0o700, exist_ok=True)
        host.note(_restore_path(), lambda d: d.setdefault("mtu", {}).setdefault(dev, int(old)))


def undo_mtu(net=None):
    """Put every raised host interface MTU back (twinax-agent leave / package removal). Returns what was restored."""
    net, d = net or netmod.Net(), _restore_load()
    done = {}
    for dev, old in list((d.get("mtu") or {}).items()):
        if net.set_mtu(dev, old) or dev not in net.links():       # a vanished interface needs no undo
            done[dev] = old

    def forget(d):
        d["mtu"] = {k: v for k, v in (d.get("mtu") or {}).items() if k not in done}
        if not d["mtu"]:
            del d["mtu"]
    if done:
        host.note(_restore_path(), forget)
    return done


def probe_peer(peer, sh):
    """{peer, ok, rtt_ms, mtu}: mtu = the largest DF ping payload that passes (1600 then 1472), None when only a small
    packet gets through. `sh(cmd) -> (rc, out)`."""
    def rtt(out):
        m = re.search(r"= [\d.]+/([\d.]+)/", out)
        return round(float(m.group(1)), 1) if m else None
    for size in PROBE_SIZES:
        rc, out = sh(["ping", "-c", "2", "-W", "2", "-n", "-M", "do", "-s", str(size), peer])
        if rc == 0:
            return {"peer": peer, "ok": True, "rtt_ms": rtt(out), "mtu": size}
    rc, out = sh(["ping", "-c", "2", "-W", "2", "-n", peer])
    return {"peer": peer, "ok": rc == 0, "rtt_ms": rtt(out) if rc == 0 else None, "mtu": None}


def peer_is(p, d):
    """True: the machine meant by this row of the probe list answers at its address (the certificate of its agent); False:
    another agent does; None: not known (nothing answers at that port now, as while an agent restarts, or a server that sent no
    certificate)."""
    if not p.get("fp") or not isinstance(p.get("port"), int):
        return None
    try:
        s = pairing.Session(p["peer"], p["port"], 3, client=(os.path.join(d, "cert.pem"), os.path.join(d, "key.pem")))
    except (OSError, ValueError, http.client.HTTPException):
        return None
    s.close()
    return s.fp == p["fp"]


# ---------------------------------------------------------------- service
REMOVED_CONFIRM_S = 60.0     # a "removed" answer is acted on only when the master keeps giving it this long (M-26)
NVRAM_MAX = 1 << 20                  # bytes of an IOL NVRAM read for its saved config (its size is set in KB, 1024 by default)


class Removed(RuntimeError):
    """The master does not know us any more (we were removed): the only way back is to be paired again."""


def clock_said(err):
    """The sentence for a link refused because this machine's clock and the server's disagree (its certificate "not yet
    valid" or "expired" by our clock), else None."""
    t = str(err or "")
    if "not yet valid" in t or "certificate has expired" in t:
        return ("the server's certificate is not valid by this machine's clock: set its time (NTP: timedatectl "
                "set-ntp true), the link comes back by itself")
    return None


def read_master(d):
    """The master's address as paired: master.json, else its previous copy (L-13: an empty file after a power cut made the
    agent restart for ever until it was paired again)."""
    p = os.path.join(d, "master.json")
    for f in (p, p + ".bak"):
        try:
            with open(f) as fh:
                m = json.load(fh)
            if isinstance(m, dict) and m.get("m") and m.get("p"):
                if f != p:
                    log.error("master.json is unreadable: its previous copy is used (%s)", m.get("m"))
                return m
        except (OSError, ValueError):
            continue
    raise ValueError("master.json and its previous copy are unreadable: pair this machine again")


class Link:
    """One keep-alive mutual-TLS connection to the master; reconnects on any error."""
    lock = threading.RLock()        # class default; __init__ gives each link its own (heartbeat and reconcile threads share one)
    boot = None                     # this agent process's id, sent with every request: a cloned machine behind the same address
                                    # is told apart from the real one (audit M-35, NAT case)

    def _boot_h(self):
        return {"X-Twinax-Boot": self.boot} if self.boot else {}

    def __init__(self, d, timeout=HB_TIMEOUT_S):
        self.d, self.conn, self.timeout = d, None, timeout
        self.lock = threading.RLock()                           # the heartbeat thread and the reconcile thread share the connection
        m = read_master(d)
        self.host, self.port, self.known = m["m"], m["p"], [m["m"]] + list(m.get("old") or [])
        self.bad = None                                         # an announced address that did not answer: not retried
        self.ctx = ssl.create_default_context(cafile=os.path.join(d, "ca.pem"))
        self.ctx.check_hostname = False                         # the master is pinned by our private CA instead
        self.ctx.load_cert_chain(os.path.join(d, "cert.pem"), os.path.join(d, "key.pem"))

    def post(self, path, body):
        with self.lock:
            return self._req("POST", path, body)

    def get(self, path):
        with self.lock:
            return self._req("GET", path, None)

    def _req(self, method, path, body):
        if self.conn is None:
            self.conn = pairing.MasterHTTPS(self.host, self.port, context=self.ctx, timeout=getattr(self, "timeout", HB_TIMEOUT_S))
            self.conn._create_connection = mptcp.create_connection     # MPTCP when the kernel has it: a second link keeps the connection alive
        try:
            if method == "POST":
                self.conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json", **self._boot_h()})
            else:
                self.conn.request("GET", path, headers=self._boot_h())
            r = self.conn.getresponse(); data = json.loads(r.read() or b"{}")
        except Exception:
            self.close()
            if self.host == getattr(self, "announced", None):
                self.bad = self.host
            if len(self.known) > 1:                             # try the master's other address next time
                self.host = self.known[(self.known.index(self.host) + 1) % len(self.known)]
            raise
        if r.status == 410 and data.get("removed") is True:     # said by a master that removed this machine itself; a 410
            raise Removed(data.get("error") or "removed by the master")     # without it (an older master) is not acted on
        if r.status != 200:
            raise RuntimeError(f"{r.status} {data.get('error')}")
        if self.host != self.known[0]:                          # this address works: make it the first one
            self.known.remove(self.host); self.known.insert(0, self.host); self._save()
        return data

    def _connect(self, timeout=30.0):
        """A second connection for the big transfers: the heartbeat's connection (and its lock) is never held by a copy."""
        return pairing.MasterHTTPS(self.host, self.port, context=self.ctx, timeout=timeout)     # the master's own (E2-14)

    def upload(self, path_q, fpath, rate=SYNC_RATE_BPS, gate=None, deadline=None, clock=time.monotonic, sleep=time.sleep):
        """POST one file in 256 KiB pieces at most `rate` bytes/s (`gate()` may pause it); the JSON reply, or an exception."""
        conn, size, sent, t0 = self._connect(), os.path.getsize(fpath), 0, clock()
        try:
            conn.putrequest("POST", path_q)
            for h, v in self._boot_h().items():
                conn.putheader(h, v)
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Content-Length", str(size))
            conn.endheaders()
            with open(fpath, "rb") as f:
                for chunk in iter(lambda: f.read(SYNC_CHUNK), b""):
                    if deadline is not None and clock() > deadline:
                        raise TimeoutError("out of time")
                    conn.send(chunk)
                    sent += len(chunk)
                    if gate:
                        gate()
                    wait = sent / rate - (clock() - t0)
                    if wait > 0:
                        sleep(min(wait, 2.0))
            # the server puts the copy in place before it answers: minutes for a large one (final audit, Duet A-504). At a
            # stop its time is the limit; the copy is then asked about again after it (sync.py, `late`)
            conn.sock.settimeout(ANSWER_WAIT_S if deadline is None else max(1.0, deadline - clock()))
            r = conn.getresponse()
            data = json.loads(r.read() or b"{}")
        finally:
            conn.close()
        if r.status != 200:
            raise RuntimeError(f"{r.status} {data.get('error')}")
        return data

    def rate_test(self, nbytes, clock=time.monotonic):
        """Bytes/s of one upload of `nbytes` zeros to the master (which throws them away)."""
        conn, t0 = self._connect(), clock()
        try:
            conn.putrequest("POST", "/ratetest")
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Content-Length", str(nbytes))
            conn.endheaders()
            block, left = bytes(1 << 16), nbytes
            while left > 0:
                conn.send(block[:min(left, len(block))])
                left -= len(block)
            r = conn.getresponse()
            r.read()
            if r.status != 200:
                raise RuntimeError(f"{r.status}")
        finally:
            conn.close()
        secs = clock() - t0
        return nbytes / secs if secs > 0 else None

    def rate_test_peer(self, addr, port, nbytes, clock=time.monotonic):
        """Bytes/s of one upload of `nbytes` zeros to another member's listener (the same mTLS one the master uses; it throws them
        away). The peer is not authenticated by us (only zeros are sent); it authenticates us by our certificate."""
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        ctx.load_cert_chain(os.path.join(self.d, "cert.pem"), os.path.join(self.d, "key.pem"))
        conn, t0 = http.client.HTTPSConnection(addr, port, context=ctx, timeout=15), clock()
        try:
            conn.putrequest("POST", "/ratetest")
            conn.putheader("Content-Length", str(nbytes))
            conn.endheaders()
            block, left = bytes(1 << 16), nbytes
            while left > 0:
                conn.send(block[:min(left, len(block))])
                left -= len(block)
            r = conn.getresponse()
            r.read()
            if r.status != 200:
                raise RuntimeError(str(r.status))
        finally:
            conn.close()
        secs = clock() - t0
        return nbytes / secs if secs > 0 else None

    def download(self, path_q, dest):
        """GET one file into `dest` (the caller makes it a .part and renames)."""
        conn = self._connect()
        try:
            conn.request("GET", path_q, headers=self._boot_h())
            r = conn.getresponse()
            if r.status != 200:
                raise RuntimeError(f"{r.status} {r.read()[:200].decode(errors='replace')}")
            want, got = int(r.getheader("Content-Length") or 0), 0
            with open(dest, "wb") as f:
                for chunk in iter(lambda: r.read(1 << 20), b""):
                    f.write(chunk)
                    got += len(chunk)
            if got != want:                                  # a connection closed in order ends the read without an error: a cut
                raise images.Cut(f"only {got} of {want} bytes came")     # disk was taken as whole (final audit, Duet A-507)
        finally:
            conn.close()

    def follow(self, addr):
        with self.lock:
            self._follow(addr)

    def _follow(self, addr):
        """The master announced its address: dial it from now on, keep the old ones as fallbacks."""
        if addr and addr not in self.known[:1] and addr != getattr(self, "bad", None):
            self.announced = addr
            self.known = [addr] + [a for a in self.known if a != addr][:3]
            self.host = addr
            self.close(); self._save()

    def _save(self):
        p = os.path.join(self.d, "master.json")
        m = read_master(self.d)
        _write(p, json.dumps({**m, "m": self.known[0], "old": self.known[1:4]}))

    def close(self):
        try:
            self.conn and self.conn.close()
        finally:
            self.conn = None


class Agent:
    def __init__(self, d, link=None, sleep=time.sleep, clock=time.monotonic, wall=time.time, run=subprocess.run,
                 probe=caps.probe, resources=caps.resources, launcher=None, sh=netmod._run, net=None):
        self.d, self.sleep, self.clock, self.wall, self.run, self.probe, self.resources = d, sleep, clock, wall, run, probe, resources
        self.launcher, self.sh, self.net = launcher, sh, net or netmod.Net(sh)
        self.gate = None                                         # the ways to its devices' web pages (webgate, made in forever)
        self.want_v, self.desired_v, self.desired = None, None, {"devices": [], "wipe": [], "probe": [], "labs": None}
        self.want_h, self.labs_h = None, None                    # hash of the master's known-labs list: wanted / applied
        self.probes, self.probed_at, self.reported_at, self.sent = {}, {}, -REPORT_EVERY_S, None
        self.proven = {}                                  # address -> the certificate its own agent answered with at the last look
        self.id = open(os.path.join(d, "id")).read().strip()
        self.link = link or Link(d)
        self.boot = os.urandom(6).hex()                          # new every start: tells the master our seq restarted
        if hasattr(self.link, "boot"):
            self.link.boot = self.boot
        self.seq, self.results = 0, collections.deque(maxlen=50)   # recent heartbeat outcomes, for the loss figure
        self.fec, self.fec_policy, self.fec_k, self.fec_at = None, fecmod.Policy(), {}, -FEC_EVERY_S     # relay (started with the launcher), K per peer
        try:
            with open(os.path.join(d, "fec.json")) as f:          # relay address -> machine, as the last run left it
                self.fec_peers = {str(k): str(v) for k, v in json.load(f).items()}
        except (OSError, ValueError, AttributeError):
            self.fec_peers = {}
        self._relays(self.fec_peers)
        self.last_ok, self.frozen, self.parked, self.skew, self.park_why, self.unpark_why = clock(), None, False, 0.0, None, None   # frozen None = not yet told: the first word is always applied
        self.labs_said = (None, 0.0)                                # (hash, wall time): the labs that exist, as the server last said
        self.rtt_ms, self.backoff, self.notes = 0.0, 0.0, []
        self.rtts = collections.deque(maxlen=30)                 # recent heartbeat round trips: the disk sync pauses when they jump
        self.syncer = self.filesync = None
        self.up_pct = {}                                          # (lab, node) -> percent sent of its copy under way
        self.copy_on = True                                       # the master says no copies while no other machine could use them
        if launcher is not None and hasattr(launcher, "before_stop"):
            self.syncer = syncmod.Syncer(self.sync_devices, self.sync_upload)
            syncmod.Syncer.sweep(d)
            launcher.before_stop = lambda *a, **k: self.syncer.final(*a, **k) if self.copy_on else None
            launcher.before_stops = lambda k8s: self.syncer.ask_down(k8s) if self.copy_on else None
            launcher.seeder = self.fetch_seed
            self.filesync = syncmod.FileSync(self.data_devices, self.sync_upload)
            if hasattr(launcher, "after_stop"):
                launcher.after_stop = lambda *a, **k: self.filesync.final(*a, **k) if self.copy_on else None
        self._failed_saved = self._failed_load()                 # last copies that did not reach the master, as the run before left them
        self.want_nq, self.nq_busy, self.nq_try, self.force_pull = None, False, -1e9, False
        self.want_ag, self.ag_busy, self.ag_try = None, False, -1e9    # the agent package the master names (L6g)
        self.ag_waits = None
        self.probe_lock = threading.Lock()                       # the pass that starts and reports, and the thread that measures, both write the probe table
        self.kick = threading.Event()                            # set = the reconcile pass runs now, not at its next 2 s turn
        if launcher is not None and hasattr(launcher, "states"):
            launcher.changed = self.kick.set                     # a start that has just launched its device: look (and report) at once
        self.peer_bps, self.peers_at = {}, -RATE_EVERY_S          # measured upload rate toward each peer member: {address: bytes/s}
        self.path_bps, self.rate_at = None, -RATE_EVERY_S         # measured upload rate toward the master (bytes/s)
        self.migrator = None
        if launcher is not None and hasattr(launcher, "skip_final"):
            self.migrator = migrate_mod.Migrator(launcher.workdir, d, self.master_ok, abort_target=launcher.abort_incoming)
        self.last_caps, self.last_check = 0.0, -SELFCHECK_S
        self.bridged_lock = threading.Lock()                     # one bridged-frame check at a time (selfcheck)
        self.caps_new, self.caps_busy = None, False
        self.my_addrs, self.addrs_at, self.addrs_sent = [], -ADDRS_EVERY_S, None

    def reserve_ports(self, span):
        """The master says which TCP ports it gives to consoles ([low, high]): the kernel is told never to hand one of them
        to an outgoing connection (recorded, put back on removal). Without it a console port can be taken by any program's
        connection and the device that owns it cannot start. Never raises."""
        try:
            if isinstance(span, list) and len(span) == 2 and span != getattr(self, "ports_span", None):
                self.ports_span = span
                did = host.reserve_ports(_restore_path(), int(span[0]), int(span[1]))
                if did:
                    log.info("console ports %s are kept away from outgoing connections on this machine", did)
                opened = host.firewall_open(_restore_path(), [(f"{int(span[0])}-{int(span[1])}", "tcp")])
                if opened:
                    log.info("opened in this machine's firewall: %s", ", ".join(r for _, r in opened))
        except Exception as e:
            log.warning("console ports not reserved: %s", e)

    def set_wall(self):
        """The memory wall for labs on this machine (reserve.apply): what changed is said in the journal. Never raises."""
        try:
            got = reserve.apply()
            if got is None:                                      # the lock is held (an undo, the master's apply): next round
                return {}
            if got.get("off"):
                return got["wall"] or {}                         # taken back by hand (reserve undo): left so
            for d in got["did"]:
                log.info("%s", d)
            w = got["wall"] or {}
            if not w.get("ok") and w.get("why"):
                log.warning("memory wall for labs: %s", w["why"])
            return w
        except Exception as e:
            log.warning("memory wall for labs not set: %s", e)
            return {}

    def wall_note(self, res):
        """The card's line about this machine's wall, with its largest devices when it is tight. None when all is well."""
        w = (res or {}).get("wall")
        if not isinstance(w, dict):
            return None
        largest = []
        if w.get("tight") and self.launcher is not None and hasattr(self.launcher, "usage"):
            names = {(str(e.get("lab", ""))[:8], int(e.get("node", 0))): e.get("name") or f"node {e.get('node')}" for e in self.desired.get("devices") or []}
            mem = sorted(((u.get("mem_mb") or 0, k) for k, u in dict(self.launcher.usage).items()), reverse=True)
            largest = [(names.get(k, f"node {k[1]}"), mb) for mb, k in mem[:3] if mb]
        return reserve.note(w, largest)

    def loss_pct(self):
        return round(100.0 * self.results.count(False) / len(self.results), 1) if self.results else 0.0

    def leave(self):
        """Removed from the cluster (audit M-19, decisions D-2 and D21): every device unit here stops (the master refuses a
        removal while it knows of one, this is the safety net), and the labs' disks, the image cache and the console
        records go: a member may be someone else's machine, cleaned when it leaves. Never raises."""
        lc = self.launcher
        if lc is None:
            return
        mine = []                                               # this agent's own devices, read BEFORE the sweep: the recorder may be
        try:                                                    # shared with a master on this machine, even in one lab (review 6,
            for lab in os.listdir(os.path.join(lc.root, "labs")):     # items 8 and r2-11): only these records go
                mine += [(lab, int(n)) for n in os.listdir(os.path.join(lc.root, "labs", lab)) if n.isdigit()]
        except OSError:
            pass
        aside = os.path.join(lc.root, "labs-gone")
        own = getattr(lc.cache, "local", False)                 # the server's own agent: what it set aside is the only copy, it stays
        if not own:
            try:
                for d in os.listdir(aside):                     # <lab>-<when it was set aside>, <lab>-left-<when>
                    mine += [(re.sub(r"(-left)?-\d+$", "", d), int(n)) for n in os.listdir(os.path.join(aside, d)) if n.isdigit()]
            except OSError:
                pass
        for _ in range(2):                                      # stop, then sweep what the stop left (an empty list of labs)
            try:
                lc.reconcile([], [], [], True)                  # True: a folder made a moment ago goes too (no list to wait for)
            except Exception:
                log.exception("devices not stopped at the removal")
        if not own:
            shutil.rmtree(aside, ignore_errors=True)
        try:
            shutil.rmtree(lc.cache.root, ignore_errors=True)
        except Exception:
            log.exception("image cache not removed at the removal")
        if getattr(lc, "recorder", None):
            try:
                for lab, node in mine:
                    lc.recorder({"op": "remove", "lab": lab, "node": node})
            except Exception:
                log.exception("console records not removed at the removal")

    def heartbeat(self):
        self.seq += 1
        if self.probe is caps.probe:
            try:
                reserve.tick()                                   # the runtime slow-down line (off until the bench decides)
            except Exception:
                pass
        res = self.resources()
        if isinstance(res, dict) and isinstance(res.get("wall"), dict):    # not in place a moment ago: held a minute
            if getattr(self, "wall_hold", None) is None:
                self.wall_hold = reserve.Hold()
            res["wall"] = self.wall_hold(res["wall"], self.clock())
        said = self.wall_note(res)                               # "host tight" / "no memory wall": with every beat, not once a minute
        body = {"id": self.id, "boot": self.boot, "seq": self.seq, "ts": self.wall(), "rtt_ms": self.rtt_ms, "loss_pct": self.loss_pct(),
                "res": res, "notes": self.notes + ([said] if said else []), "version": VERSION}
        taps = None
        if self.probe is caps.probe:
            # a host tap made or gone since the last look: its TAP cloud is offered (or refused) at once, not 10 minutes later
            # (12-11 live test: a start on a fresh tap was refused "not on the outside network" for up to 10 minutes).
            # Kept as seen when a look starts: one made while a look runs is looked at again
            # The default route's interface too: Cloud0 is the card it leaves by, and a route moved to a VLAN or a bond's
            # interface (no card under it) offered a Cloud0 the agent could no longer make (audit 12-14, E2:LIVE-08)
            import outside
            taps = tuple(outside.host_taps()) + (outside.default_iface(),)   # one listing of /sys/class/net, one read of /proc
            if taps != getattr(self, "taps_seen", taps):
                self.last_caps = -1e9
        if self.clock() - self.last_caps > 600 or self.seq == 1:   # capabilities every 10 min (and first)
            if self.seq > 1 and self.probe is caps.probe:
                # in a thread of its own: its probes (QEMU, Dynamips, OVS, the package manager) took seconds on a busy
                # machine, and the heartbeat waited, read "late" by the master (full review 12-06, B20). Sent with the
                # first heartbeat after it is done. Counted only when a probe starts: one asked while another still runs
                # (a QEMU just installed) is asked again next beat, not in 10 minutes (review of B20, item 16)
                if not self.caps_busy:
                    self.last_caps, self.taps_seen = self.clock(), taps
                    self.caps_busy = True
                    threading.Thread(target=self._caps_work, daemon=True, name="caps").start()
            else:
                self.last_caps, self.taps_seen = self.clock(), taps
                self.caps_new = self.probe()
        got, self.caps_new = self.caps_new, None
        if got is not None:
            body["caps"] = got
            body["caps"]["wipe_first"] = True                    # launcher.reconcile deletes a marked device's old folder before its start
            body["caps"]["every_disk_at_stop"] = True            # sync.final sends every disk, untouched ones too (cluster.seed_elsewhere)
            body["caps"]["every_file_at_stop"] = True            # FileSync.final confirms unchanged files, sends an empty copy for none
            body["caps"]["seed_if_older"] = True                 # launcher.own_older: the age of its own files is compared with the copy's
            if pairing.LISTEN != pairing.PORT:                   # the agent on the master host: the master dials it there
                body["caps"]["agent_port"] = pairing.LISTEN
        if self.clock() - self.addrs_at >= ADDRS_EVERY_S:         # our addresses: sent first, then only when the set changes
            self.addrs_at, self.my_addrs = self.clock(), self.net.addrs()
        if host.going():                                         # this machine said it sleeps or goes down: the master shows that, not "unreachable"
            body["going"] = host.going()
        if self.path_bps:
            body["path_bps"] = self.path_bps
        if self.peer_bps:
            body["peer_bps"] = dict(self.peer_bps)
        if self.my_addrs[:ADDRS_MAX] != self.addrs_sent and self.my_addrs:
            body["addrs"] = self.my_addrs[:ADDRS_MAX]           # my_addrs itself stays whole: never probe our own address
        t0 = self.clock()
        try:
            reply = self.link.post("/hb", body)
        except Removed as e:
            # acted on only when the master keeps saying it for REMOVED_CONFIRM_S (audit M-26: one answer from a master
            # restored from an older backup made a member drop its identity; now it also stops and cleans everything)
            first = self.removed_since = getattr(self, "removed_since", None) or self.clock()
            if self.clock() - first < REMOVED_CONFIRM_S:
                log.warning("the master says this machine was removed: acted on if it still says so in %d s", REMOVED_CONFIRM_S)
                self.results.append(False)
                self.backoff = min(BACKOFF_MAX_S, max(1.0, self.backoff * 2))
                return None, e
            log.warning("the master removed this machine: its devices stop, what the labs left here goes, then a new pairing")
            self.leave()
            pairing.unpair(self.d)
            pairing.close_window(self.d)                         # no window opens by itself after a removal (D-5)
            raise SystemExit(0)                                 # systemd restarts us: unpaired, window open again
        except Exception as e:
            self.results.append(False)
            self.backoff = min(BACKOFF_MAX_S, max(1.0, self.backoff * 2))
            if "caps" in body and self.caps_new is None:
                self.caps_new = body["caps"]                     # not heard: sent again with the next one
            return None, e
        self.removed_since = None                                # answered as a member: any earlier "removed" was not meant
        self.rtt_ms = round((self.clock() - t0) * 1000, 1)
        if "addrs" in body:
            self.addrs_sent = body["addrs"]
        self.rtts.append(self.rtt_ms)
        self.results.append(True); self.backoff = 0.0
        self.last_ok = self.clock()
        if not getattr(self, "hb_said", False):                  # one answered heartbeat of this start: what an agent update
            # waits for before it keeps the new agent (L6g); said again after the next one while it could not be written (M107)
            self.hb_said = l6g_selfupdate.heartbeat_ok(VERSION, self.d, self.wall) is not False
        if isinstance(reply, dict):
            if isinstance(reply.get("now"), (int, float)):
                self.skew = self.wall() - reply["now"]
                if self.launcher is not None:
                    self.launcher.skew = self.skew
            self.hold(reply)
            self.copy_on = reply.get("copy", True) is not False
            nat = reply.get("nat")
            if isinstance(nat, dict) and hasattr(self.launcher, "clouds"):      # before the starts this answer may bring
                try:
                    self.launcher.clouds().told(bool(nat.get("on")), nat.get("block_lan") is not False)
                except Exception:
                    log.exception("the server's NAT switch not taken")
        if isinstance(reply, dict) and reply.get("desired_v") is not None:
            self.want_v = reply["desired_v"]                      # differs from what we applied: sync() pulls /desired
        if isinstance(reply, dict) and reply.get("nq") and reply["nq"] != twinaxqemu.current() and not self.nq_busy \
                and str(reply["nq"]) != str((self.want_nq or {}).get("version")):
            # the master names a QEMU whose file is not known here yet: pull /desired once to learn it; not again while the
            # one known waits out a failed install (the B7 loop, review item 10: /desired every 2 s for ever)
            self.force_pull = True
        if isinstance(reply, dict) and reply.get("ag") and reply["ag"] != VERSION and not self.ag_busy \
                and str(reply["ag"]) != str((self.want_ag or {}).get("version")):
            # the master names an agent whose package is not known here yet: pull /desired once to learn it. Not while the
            # one known cannot be taken (went back once, its 10-minute wait, no systemd-run): that pulled the whole desired
            # state every 2 s for ever (full review 12-06, B7)
            self.force_pull = True
        if isinstance(reply, dict) and "labs_h" in reply:
            self.want_h = reply["labs_h"]                         # the set of labs that exist changed: sync() pulls /desired
            self.labs_said = (reply["labs_h"], self.wall())
        if isinstance(reply, dict) and (reply.get("console_reads") or reply.get("console_imports")):
            self.answer_console(reply.get("console_reads") or [], imports=reply.get("console_imports") or [])    # records kept here: read, or text that moved in
        return reply, None

    def answer_console(self, reads, call=None, imports=()):
        """Read what the master asked from this machine's recorder and post it back; give the recorder the pages of a moved
        device's earlier text and confirm each. Never raises; no recorder = "not ok" (a page is then offered again)."""
        if call is None:
            import conrecd
            call = conrecd.call
        out, took = [], []
        for p in list(imports)[:4]:
            if isinstance(p, dict) and isinstance(p.get("lab"), str):
                try:
                    r = call({"op": "import", "id": p.get("id"), "lab": p["lab"], "node": int(p.get("node") or 0), "seq": int(p.get("seq") or 0),
                              "last": bool(p.get("last")), "data": p.get("data") or ""})
                except Exception:
                    r = None
                if r and r.get("ok") and (r.get("done") or r.get("seq") == int(p.get("seq") or 0)):
                    took.append({"id": p.get("id"), "seq": int(p.get("seq") or 0)})
        for r in reads[:16]:
            if not isinstance(r, dict) or not isinstance(r.get("lab"), str):
                continue
            try:
                if r.get("op") == "config":                         # a device's saved config, from its own files here (no recorder in it)
                    got = self.read_config(r["lab"], int(r.get("node") or 0))
                elif r.get("op") in ("record", "remove", "clear"):  # the lab's recording switch, or a device's record deleted (CB-26)
                    got = call({"op": r["op"], "lab": r["lab"], "node": int(r.get("node") or 0), "on": bool(r.get("on", True))}) or {"ok": False}
                else:
                    got = call({"op": "read", "lab": r["lab"], "node": int(r.get("node") or 0), "boot": r.get("boot"),
                                "offset": int(r.get("offset") or 0), "limit": min(int(r.get("limit") or 1), 1 << 18)}) or {"ok": False}
            except Exception:
                got = {"ok": False}
            # "op": what the recorder says it did (an older one does not say it: the master then knows nothing was done)
            out.append({**{k: got.get(k) for k in ("ok", "op", "boot", "boots", "offset", "next", "data", "first_line", "info")}, "id": r.get("id"),
                        **({"why": got["why"]} if got.get("why") else {})})
        if out or took:
            try:
                self.link.post("/console", {"id": self.id, "results": out, "imported": took})
            except Exception as e:
                log.warning("cannot send console records: %s", e)

    def read_config(self, lab, node, export=None):
        """The saved config of a device this machine holds, read from the device's own files: a Dynamips router's, out of
        its NVRAM (dynrun.export_config; the router may be running or stopped). -> {"ok": True, "op": "config", "data":
        base64} or {"ok": False, "op": "config", "why": sentence}. Never raises. `op` is always said: the master tells an
        agent that knows this request from an older one by it."""
        import base64
        try:
            if not launcher_mod.UUID_OK.match(str(lab)) or self.launcher is None:
                return {"ok": False, "op": "config", "why": "not a lab this machine could hold"}
            wd = self.launcher.workdir(str(lab), int(node))
            import dynrun
            if not os.path.isdir(wd):
                return {"ok": False, "op": "config", "why": "this machine holds nothing of that device (it never started here, or was wiped)"}
            nv = sorted(n for n in os.listdir(wd) if n.startswith("nvram_"))
            if nv:                                            # an IOL device: its NVRAM as it is, read by the master (audit M23)
                with open(os.path.join(wd, nv[0]), "rb") as f:
                    raw = f.read(NVRAM_MAX).rstrip(b"\0")     # the config is at its start; the rest is zeros
                return {"ok": True, "op": "config", "info": "nvram", "data": base64.b64encode(raw).decode()}
            if not dynrun.kept_files(wd):
                return {"ok": False, "op": "config", "why": "the device has saved nothing in a file on this machine yet: start it once, and save its configuration on it"}
            got = (export or dynrun.export_config)(wd)
            return {"ok": True, "op": "config", "data": base64.b64encode(bytes(got["startup"])).decode()}
        except Exception as e:                                # DynError is the sentence itself; anything else is said too
            return {"ok": False, "op": "config", "why": str(e)[:300] or type(e).__name__}

    def master_ok(self):
        """The last heartbeats got through (a live move gives up when the master is gone)."""
        return not (len(self.results) >= 5 and not any(list(self.results)[-5:]))

    def sync_rate(self):
        """Bytes/s the disk sync may use: a share of the measured path to the master (never a fixed number once measured)."""
        if not self.path_bps:
            return SYNC_RATE_BPS
        return int(min(RATE_MAX_BPS, max(RATE_MIN_BPS, self.path_bps * SYNC_SHARE)))

    def measure_path(self):
        """Time a small upload to the master: the rate of the link a sync and a move have to share. Never raises."""
        if self.clock() - self.rate_at < RATE_EVERY_S:
            return
        self.rate_at = self.clock()
        try:
            bps = self.link.rate_test(RATE_BYTES)
        except Exception as e:
            log.info("path rate not measured: %s", e)
            return
        if bps:
            self.path_bps = int(bps if not self.path_bps else 0.5 * self.path_bps + 0.5 * bps)    # smoothed: one slow second is not the link

    def install_qemu(self):
        """The master names one QEMU for the whole cluster (desired `twinax_qemu`): fetch it like an image, unpack, make it current.
        In its own thread; a failure is logged and retried at most every 10 minutes; nothing else waits for it. Never raises."""
        w = self.want_nq
        if not w or self.nq_busy or twinaxqemu.current() == w.get("version") or self.clock() - self.nq_try < 600:
            return
        self.nq_busy, self.nq_try = True, self.clock()

        def work():
            try:
                f = self.launcher.cache.ensure("twinaxqemu", w["version"], [{"file": w["file"], "size": w.get("size")}])
                twinaxqemu.install(w["version"], f[w["file"]])
                log.info("twinax QEMU %s installed", w["version"])
                self.last_caps = -1e9                          # tell the master the new version and machine types soon
            except Exception as e:
                log.warning("twinax QEMU %s not installed: %s", w.get("version"), e)
            finally:
                self.nq_busy = False
        threading.Thread(target=work, daemon=True, name="twinax-qemu").start()

    def install_agent(self):
        """The master's release names another agent (desired `agent_pkg`): fetch the package like an image (checked against the
        master's sha256), then install it in a unit of its own; the package's upgrade restarts this agent, devices keep
        running. A failure is logged and retried at most every 10 minutes. Never raises."""
        w = self.want_ag
        if not w or self.ag_busy or str(w.get("version")) == VERSION or self.clock() - self.ag_try < 600 or self.launcher is None:
            return
        if str(w.get("version")) == l6g_selfupdate.failed_version(self.d):
            return                                                # it went back here once: never again by itself (review 12-05)
        if l6g_selfupdate.retry_wait(str(w.get("version")), self.d, self.wall):
            return                                                # its install failed: again after its wait (full review A3)
        why = self.busy_now()
        if why:                                                   # the update restarts this agent: never in the middle of work
            if why != self.ag_waits:                              # (full review 12-06, B2): asked again next pass, said once
                log.info("agent %s: its install waits: %s", w.get("version"), why)
                self.ag_waits = why
            return
        self.ag_waits = None
        self.ag_busy, self.ag_try = True, self.clock()

        def work():
            L = self.launcher
            try:
                f = L.cache.ensure("agentpkg", str(w["version"]), [{"file": w["file"], "size": w.get("size")}])
                l6g_selfupdate.check_sha256(f[w["file"]], w.get("sha256"))    # the release's own sum, not only the cache's
                # asked again now, not only before the download (which can take minutes): what began meanwhile is never cut;
                # and from here no new start begins until the install's unit is over (review of B2, item 9)
                with L.lock:
                    why = self.busy_now()
                    if not why:
                        L.starts_held = lambda: True
                if why:
                    log.info("agent %s: downloaded; its install waits: %s", w["version"], why)
                    self.ag_try = -1e9                          # asked again next round (the package is in the cache)
                    return
                try:
                    unit = l6g_selfupdate.install(f[w["file"]], l6g_selfupdate.packaging(), str(w["version"]), VERSION, state=self.d)
                except BaseException:
                    L.starts_held = None
                    raise
                if unit:
                    L.starts_held = lambda u=unit: L.run(["systemctl", "is-active", "--quiet", u])[0] == 0
                else:
                    L.starts_held = None
                log.info("agent %s: install started (%s)", w["version"], unit)
            except Exception as e:
                log.warning("agent %s not installed: %s", w.get("version"), e)
            finally:
                self.ag_busy = False
        threading.Thread(target=work, daemon=True, name="agent-update").start()

    def settle_update(self, limit=900, sleep=time.sleep):
        """An update cut in the package tool is mended (LF-13), by an install that restarts this agent: as install_agent, never
        in the middle of work, and no start begins until it is over; after `limit` seconds of work it goes on (E1-N9: after
        the boot it cut the starts of the lab's own devices). Never raises."""
        L, hold, done, mine = self.launcher, (lambda: True), None, False

        def ready():
            nonlocal mine
            if self.ag_busy:
                return False
            self.ag_busy = mine = True                           # install_agent stays out meanwhile
            end = self.clock() + limit
            while L is not None:
                with L.lock:
                    if not self.busy_now() or self.clock() >= end:
                        L.starts_held = hold
                        return True
                sleep(5)
            return True

        def start(*a, **kw):
            unit = l6g_selfupdate.install(*a, **kw)
            if L is not None:
                L.starts_held = lambda: L.run(["systemctl", "is-active", "--quiet", unit])[0] == 0
            return unit
        try:
            done = l6g_selfupdate.settle_cut(self.d, say=log.warning, ready=ready, start=start)
        except Exception as e:
            log.warning("a cut agent update not settled: %s", e)
        finally:
            if mine:
                self.ag_busy = False
            if L is not None and getattr(L, "starts_held", None) is hold:
                L.starts_held = None                             # nothing was installed
        return done

    def _caps_work(self):
        try:
            self.set_wall()                                      # RAM or CPUs changed (a member upgrade): the wall follows. Cheap
            self.caps_new = self.probe()                         # when nothing changed: files compared, nothing reloaded
        except Exception:
            log.exception("capabilities not read; read again in 10 minutes")
        finally:
            self.caps_busy = False

    def busy_now(self):
        """What this agent is in the middle of, that its restart would cut ("" when nothing): a device start, a live move,
        a disk edit or flatten, an image copy."""
        L = self.launcher
        try:
            if any(j is not None and j.is_alive() for j in list((getattr(L, "jobs", None) or {}).values())):
                return "a device is starting"
            if self.migrator is not None and any(r.get("state") not in ("failed", "done") for r in self.migrator.report()):
                return "a device is being moved"
            held = dict(getattr(L, "held", None) or {})
            if held:
                return f"a device's disk is being {sorted(held.values())[0]}"
            import l6e_disks
            if l6e_disks.sending():
                return "a flattened disk is being sent to the master"
            if self.nq_busy:
                return "the named QEMU is being installed"
            prog = L.cache.progress() if getattr(L, "cache", None) is not None and hasattr(L.cache, "progress") else {}
            if any((v or {}).get("state") not in ("ready", "failed", None) for v in prog.values()):
                return "an image is being copied"
        except Exception as e:                                    # unknown is never "idle"
            return f"its work could not be read ({e})"
        return ""

    def measure_peers(self):
        """Time a small upload to each peer member of the probe list (never more than PEER_MAX, every RATE_EVERY_S): the rate of the
        path a member-to-member move has to use. Never raises."""
        if self.clock() - self.peers_at < RATE_EVERY_S:
            return
        self.peers_at = self.clock()
        for p in [p["peer"] for p in self.desired.get("probe") or [] if isinstance(p, dict) and p.get("peer") and p["peer"] not in self.my_addrs
                  and (self.probes.get(p["peer"]) or {}).get("ok")][:PEER_MAX]:     # only an address that answered the probe: a host-only bridge of another machine never will
            try:
                bps = self.link.rate_test_peer(p, pairing.PORT, RATE_BYTES)
            except Exception as e:
                log.info("peer rate to %s not measured: %s", p, e)
                self.peer_bps.pop(p, None)
                continue
            if bps:
                self.peer_bps[p] = int(bps if not self.peer_bps.get(p) else 0.5 * self.peer_bps[p] + 0.5 * bps)

    # ---- cables over a lossy path (plan 7): measure, then send that peer's tunnels through the FEC relay
    def tunnels(self, unread=None):
        """{peer: {tunnel names}}: every twinax tunnel on this machine, by the machines it sends to (several since one tunnel
        serves a network, E2-N4). Read from the tunnels themselves, not from our device list. `unread`: a list given the
        names of those that could not be read, which is not "sends to nobody"."""
        out = {}
        for name in sorted(self.net.owned()["vxlan"]):
            peers = self.net.tunnel_peers(name)
            if peers is None and unread is not None:
                unread.append(name)
            for peer in peers or ():
                if not peer.startswith(fecmod.Relay.NET):        # a relay address that stands for no machine: the sweep's
                    out.setdefault(peer, set()).add(name)
        return out

    def _relays(self, peers):
        """Which relay address stands for which machine, told to everything that reads a tunnel's destinations."""
        for net in (self.net, getattr(self.launcher, "net", None)):
            if net is not None:
                net.relays = dict(peers)

    def loss_to(self, peer):
        rc, out = self.sh(["ping", "-c", str(FEC_PINGS), "-i", "0.2", "-W", "1", "-q", "-n", peer])
        m = re.search(r"([\d.]+)% packet loss", out or "")
        return float(m.group(1)) if m else None

    def fec_round(self, force=False):
        """One pass over the peers we have tunnels to. A peer's tunnels use FEC only while its path loses packets AND its
        relay answers; every other tunnel is (put back to) direct. Never raises."""
        if self.fec is None or (not force and self.clock() - self.fec_at < FEC_EVERY_S):
            return
        self.fec_at = self.clock()
        unread = []
        todo = self.tunnels(unread)
        with concurrent.futures.ThreadPoolExecutor(max(1, min(8, len(todo)))) as ex:   # side by side: the pass takes 5 s, not 5 s per peer
            loss = dict(zip(todo, ex.map(self.loss_to, todo)))
        lock = getattr(self.launcher, "lock", None) or threading.RLock()
        with lock:                                                # never while a pass is wiring or sweeping these same tunnels
            now = self.tunnels(unread)                            # those that still exist: a pass may have removed some meanwhile
            if unread:                                            # a relay dropped for a tunnel that was not read left that tunnel
                log.info("tunnels not read (%s): no error correction changed in this pass", ", ".join(sorted(set(unread))))
                return                                            # sending to it for good (readers 12-15, W5)
            self._fec_apply({p: n & now.get(p, set()) for p, n in todo.items()}, loss)

    def _fec_apply(self, todo, loss):
        for peer, names in sorted(todo.items()):
            k = self.fec_policy.sample(peer, loss[peer])
            if k and not self.fec.ping(peer):
                k = 0                                             # an older agent or a closed port there: its cables stay direct
            dst = self.fec.via(peer, k) if k else None
            if dst:
                self._relays({**self.net.relays, dst: peer})      # known before a tunnel sends there: a start wires beside this
            done = [self.net.set_tunnel_dst(name, peer, dst or peer) for name in sorted(names)]
            if not dst and False in done:
                continue                                          # one may still send through the relay: it stays until that is done
            if k != self.fec_k.get(peer, 0):
                log.info("cables to %s: %s", peer, f"error correction on (1 extra packet per {k})" if k else "direct again")
            self.fec_k[peer] = k if dst else 0
            if not k:
                self.fec.drop(peer)
        for peer in [p for p in self.fec_k if p not in todo]:
            self.fec_k.pop(peer); self.fec.drop(peer)
        peers = {t["addr"]: p for p, t in list(self.fec.tx.items())} if hasattr(self.fec, "tx") else {}
        self._relays(peers)
        if peers != self.fec_peers:                               # which relay address stands for which machine: kept on disk, so an
            self.fec_peers = peers                                # agent that died with FEC on finds its way back to direct at its next start
            try:
                _write(os.path.join(self.d, "fec.json"), json.dumps(peers))
            except OSError:
                pass

    def fec_off(self):
        """The agent stops: its relay goes with it, so every tunnel is put back to its peer first."""
        for peer, names in self.tunnels().items():
            for name in sorted(names):
                self.net.set_tunnel_dst(name, peer, peer)

    def mptcp_round(self):
        """Keep this machine's other addresses known to the kernel as extra paths of the control link (recorded: undone on
        removal). Runs with the address refresh; never raises."""
        d = _restore_load()
        ours = mptcp.endpoints(self.sh, self.link.host, d.get("mptcp") or [], tuple(netmod.OWNED.values()) + (re.compile(fecmod.Relay.TUN),))
        if ours != (d.get("mptcp") or []):
            host.note(_restore_path(), lambda d: d.update(mptcp=ours))
            log.info("extra paths for the control link: %s", ", ".join(ours) or "none")

    def hold(self, reply):
        """The master's word about itself: asleep = freeze the devices (they run on at its wake); shut down = stop them."""
        if self.launcher is None:
            return
        want = bool(reply.get("frozen"))
        if want != self.frozen:
            self.frozen = want
            self._bg(self.launcher.freeze, want)
        if reply.get("park") and not self.parked:
            self.parked = True
            self.park_why = str(reply["park"])[:200]             # parked because the server shut down: undone at its return
            self.unpark_why = None                               # a park arriving again cancels an unpark not yet done
            self._bg(self.launcher.park, self.park_why, True)
        elif not reply.get("park"):
            if self.parked and getattr(self, "park_why", None) and hasattr(self.launcher, "unpark"):
                self.unpark_why = self.park_why                  # 12-03 (Y6): the server is back: sync() unparks right after a
                self.force_pull = True                           # fresh /desired, in the reconcile's own thread, so only what
                self.kick.set()                                  # the server still wants starts (Fable 12-03, item 3)
            self.parked, self.park_why = False, None

    def silent(self):
        """The master is not heard: after 10 minutes the devices stop (30 when it said it sleeps: then they are frozen and only
        hold RAM). Their disks stay; the user starts them again."""
        if self.launcher is None or self.parked or self.clock() - self.last_ok < (FROZEN_STOP_S if self.frozen else SILENT_STOP_S):
            return False
        # this server's own agent (it listens beside the server, not on the cluster's port): its devices run on while the
        # service is down, as they did before the migration. The rule is for a member cut off from its server, which may
        # meanwhile start a device elsewhere; a server that is down starts nothing anywhere (second pass 12-08, P-12;
        # the lead's answer to the owner's question 15)
        if pairing.LISTEN != pairing.PORT:
            return False
        self.parked, self.park_why = True, None                  # silent: the devices wait for the user (never undone by itself)
        why = ("the server has been asleep for 30 minutes: stopped here to free memory" if self.frozen
               else "the server did not answer for 10 minutes: stopped here, the disk is kept")
        self.frozen = None                                        # the units are gone: the master's next word is applied afresh
        self._bg(self.launcher.park, why)
        return True

    def _bg(self, fn, *a):
        """Stopping many devices takes time: never inside the heartbeat loop (the watchdog counts on it)."""
        if getattr(self.launcher, "threaded", True):
            threading.Thread(target=fn, args=a, daemon=True, name="hold").start()
        else:
            fn(*a)

    def selfcheck(self):
        """Local health the master cannot see; notes go to the master with the next heartbeat."""
        notes = []
        # bridged frames of the lab where Docker's FORWARD drops (E2-10); a minute after a firewall reload at the latest. Off
        # the main loop and one at a time: an iptables that waits never holds back the heartbeats (review 12-14, item 2)
        lock = getattr(self, "bridged_lock", None)
        if lock is not None and lock.acquire(blocking=False):
            def accept():
                try:
                    netmod.outside.bridged_accept(self.sh)
                except Exception as e:
                    log.warning("bridged frames not accepted: %s", e)
                try:
                    back = self.launcher.clouds().rules_back() if hasattr(self.launcher, "clouds") else []
                    if back:
                        log.info("the host's firewall had dropped the rules of %s: put back", ", ".join(back))
                except Exception as e:
                    log.warning("the clouds' firewall rules not checked: %s", e)
                try:                                              # the host's network manager leaves our links (E2:LIVE-07)
                    if netmod.outside.managers_leave(self.sh):
                        log.info("network managers told to leave twinax's interfaces")
                except Exception as e:
                    log.warning("network managers not told: %s", e)
                finally:
                    lock.release()
            try:
                threading.Thread(target=accept, daemon=True, name="bridged").start()
            except Exception as e:                                # no thread to be had: next minute, never a lost heartbeat
                lock.release()
                log.warning("bridged frames not accepted: %s", e)
        if len(self.results) >= 10 and not any(self.results):
            notes.append("cannot reach the master")           # shown by `twinax-agent status` and sent once it is back
        free = caps._safe(caps.disk_gb)
        if free and free[1] is not None and free[1] < 2:
            notes.append(f"only {free[1]} GB disk left")
        for peer, k in sorted(self.fec_k.items()):
            if k:
                notes.append(f"error correction on toward {peer} ({round(self.fec_policy.loss.get(peer, 0))} % loss)")
        if abs(self.skew) > 60:
            notes.append(f"the clock is {abs(round(self.skew))} s off the server's")
        if getattr(self, "probe", None) is caps.probe:       # a real machine: what its first install could not fetch
            import deps
            lacks = deps.note()
            if lacks:
                notes.append(lacks)
                deps.again()
        bad = l6g_selfupdate.failed_version(self.d)
        if bad:
            notes.append(f"agent {bad} did not run here: back on {VERSION}")    # its master holds the others back (L6g)
        wait = l6g_selfupdate.retry_note(self.d, self.wall)
        if wait:
            notes.append(wait)                                    # an install that failed, and when it is tried again (A13)
        self.notes = notes
        return notes

    def loop_once(self):
        if self.clock() - self.last_check >= SELFCHECK_S:
            self.selfcheck(); self.last_check = self.clock()
        reply, err = self.heartbeat()
        host.notify("WATCHDOG=1")                                # systemd restarts an agent whose loop hangs
        self.silent()
        if err is None and hasattr(self.link, "follow"):
            self.link.follow((reply or {}).get("master"))
        if err is None:
            self.sleep(HB_EVERY_S)
        else:
            said = clock_said(err)                               # audit M-51: a clock behind the server's is named, once
            if said and said != getattr(self, "clock_note", None):
                log.error("%s", said)
            self.clock_note = said
            self.sleep(self.backoff * random.uniform(0.8, 1.2))   # jitter: many agents never retry in step
        return reply

    # ---- devices: desired state in, reconcile, report out (runs in its own thread: a slow image copy never stalls heartbeats)
    def sync(self):
        """One pass: pull /desired when its version changed, probe new peers, reconcile, report. Never raises."""
        if self.launcher is None:
            return
        if self.force_pull or (self.want_v is not None and self.want_v != self.desired_v) or (self.want_h is not None and self.want_h != self.labs_h):
            try:
                d = self.link.get("/desired")
            except Exception as e:
                log.warning("cannot fetch the desired state: %s", e)
                return                                              # the devices keep running; the next pass retries
            self.desired = {"devices": d.get("devices") or [], "wipe": d.get("wipe") or [], "probe": d.get("probe") or [],
                            "migrations": d.get("migrations") or [],
                            "members": {str(x) for x in d["members"] if isinstance(x, str)} if isinstance(d.get("members"), list) else None,
                            "labs": [x for x in d["labs"] if isinstance(x, str)] if isinstance(d.get("labs"), list) else None}
            if self.launcher is not None and hasattr(self.launcher, "master_knows"):
                self.launcher.master_knows = {str(x) for x in d.get("knows") or [] if isinstance(x, str)}   # none said: an older server (M55)
                self.launcher.labs_back = [x for x in d.get("labs_back") or [] if isinstance(x, str)]
                self.launcher.labs_away = [x for x in d.get("labs_away") or [] if isinstance(x, str)]
            self.force_pull = False
            self.reserve_ports(d.get("console_ports"))
            self.desired_v = self.want_v = d.get("v")
            self.want_nq = d.get("twinax_qemu") if isinstance(d.get("twinax_qemu"), dict) else None
            self.want_ag = d.get("agent_pkg") if isinstance(d.get("agent_pkg"), dict) else None
            self.labs_h = self.want_h = d.get("labs_h", self.want_h)
            if getattr(self, "unpark_why", None):                # the server is back and this is its fresh list: the devices its
                self.launcher.unpark(self.unpark_why)            # shutdown parked start again below if still wanted
                self.unpark_why = None
        if self.desired_v is None:
            return                  # never heard the master's wishes: running devices are left alone (no sweep, no stop)
        peers = self.peers()
        with self.probe_lock:
            self.probes = {k: v for k, v in self.probes.items() if k in peers}
        # An address a wanted device's cable ends on is known before that device is wired; every other probe (new addresses
        # nobody uses yet, the periodic look, addresses that never answer) belongs to measure(): one dead address costs up
        # to 12 s of pings, and in this pass that held back every start, stop and report (the master then showed a stopped
        # device for seconds more, and a start waited: 12 rows of 100 lingered, 2026-11-25).
        needed = {r for e in self.desired["devices"] for p in e.get("ports") or [] for r in p.get("net_remotes") or []}
        self.run_probes([p for p in peers if p not in self.probes and p in needed])
        if self.syncer is not None:
            asks = {(str(e["lab"])[:8], int(e["node"])): e["sync_now"] for e in self.desired["devices"] if e.get("sync_now")}
            for k, v in list(self.syncer.req.items()):
                if asks.get(k) != v[0]:
                    self.syncer.req.pop(k, None)                 # the move it answered is over: no live read for it any more
            for e in self.desired["devices"]:
                if e.get("sync_now"):
                    self.syncer.request(e["lab"], e["node"], e["sync_now"])
        try:
            # the list of labs decides which folders are deleted: only the very list the server confirmed a moment ago, by its
            # hash. An older one does not name a lab made since (recheck 10: its disks were deleted after two minutes). Wall
            # time, as the folder's age is: a machine that slept has an old list
            h, at = self.labs_said
            heard = h is not None and h == self.labs_h and abs(self.wall() - at) < LABS_FRESH_S
            self.launcher.reconcile(self.desired["devices"], self.desired["wipe"], self.desired["labs"] if heard else None)
        except Exception:
            log.exception("reconcile failed")
        if self.migrator is not None:
            self.migrator.apply(self.desired.get("migrations") or [], self.desired["devices"])
            for r in self.migrator.report():
                if r["role"] == "source" and r["state"] == "switched":      # the target owns the device now: no last disk sync of ours
                    j = self.migrator.jobs.get(r["id"])
                    # a withdrawn job's row is only kept to be read (M-25): added again after the source's stop took it, it
                    # would skip the last copy of the device's NEXT stop here (review 6, item 1)
                    if j and getattr(j, "withdrawn", None) is None:
                        self.launcher.skip_final.add((j.e["lab"][:8], int(j.e["node"])))
        self.send_report()

    # ---- disk sync (plan 4): its own thread and its own connection, never the heartbeat's
    def sync_devices(self):
        """Running qemu devices with a QMP socket: what the syncer copies (none while the master says no copies)."""
        if not self.copy_on:
            return []
        with self.launcher.lock:
            up = {k for k, st in self.launcher.states.items() if st["state"] == "running"}
        out = []
        for e in self.desired["devices"]:
            k = (e["lab"], int(e["node"]))
            if e.get("incoming") or (self.migrator is not None and self.migrator.busy(*k)):
                continue                                         # mid-move: the mirror owns the disk (an incoming one is inactive)
            if e.get("type") == "qemu" and k in up:
                wd = self.launcher.workdir(*k)
                out.append({"lab": k[0], "node": k[1], "sock": launcher_mod.qmp_socket(wd),
                            "disks": launcher_mod.sync_disks(e) + l6d_multirun.sync_disks(e, wd),   # every part's own disks (M42)
                            "graceful": bool((e.get("engine") or {}).get("graceful"))})
        return out

    def wake_full(self):
        """Every running QEMU device looked at for "stands still, the disk is full" (launcher.wake)."""
        with self.launcher.lock:
            up = {k for k, st in self.launcher.states.items() if st["state"] == "running" and not self.launcher.frozen.get(k)}
        for k in [k for k in list(self.launcher.disk_wait) if k not in up]:
            self.launcher.disk_wait.pop(k, None)
        for e in list(self.desired["devices"]):
            k = (e["lab"], int(e["node"]))
            if e.get("type") == "qemu" and k in up and not e.get("incoming") and not (self.migrator is not None and self.migrator.busy(*k)):
                wd = self.launcher.workdir(*k)
                self.launcher.wake(k, sorted({launcher_mod.qmp_socket(wd), *(d[2] for d in l6d_multirun.sync_disks(e, wd))}))

    def _wake_loop(self):
        while True:
            time.sleep(WAKE_EVERY_S)
            try:
                self.wake_full()
            except Exception:
                log.exception("looking for devices held by a full disk failed")

    def sync_gate(self):
        """Pause the copy while heartbeats are slow (3x their usual round trip): the cluster link matters more than a backup."""
        for _ in range(10):
            if len(self.rtts) < 8 or self.rtt_ms <= max(100.0, 3 * statistics.median(self.rtts)):
                return
            self.sleep(0.5)

    def sync_upload(self, q, path, deadline):
        k, size, sent = (q["lab"], int(q["node"])), max(1, os.path.getsize(path)), [0]

        def gate():
            sent[0] += SYNC_CHUNK
            self.up_pct[k] = min(99, sent[0] * 100 // size)
            self.sync_gate()
        try:
            return self.link.upload("/sync?" + urllib.parse.urlencode(q), path, rate=self.sync_rate(), gate=gate, deadline=deadline)
        finally:
            self.up_pct.pop(k, None)

    def fetch_seed(self, lab, node, disk, dest):
        path = "/seed?" + urllib.parse.urlencode({"lab": lab, "node": node, "disk": disk})
        images.patient(lambda: self.link.download(path, dest))       # the server's service may restart meanwhile (A-508)

    def data_devices(self):
        """IOL devices, containers and QEMU devices wanted here: what the file sync copies (their saved configuration, their
        own layer, a QEMU device's config disk of step 7; sync.data_plan)."""
        if not self.copy_on:
            return []
        out = []
        for e in self.desired["devices"]:
            if e.get("type") not in syncmod.DATA_TYPES:          # QEMU: its config disk only
                continue
            wd = self.launcher.workdir(e["lab"], int(e["node"]))
            tag = (e.get("seed_of") or {}).get("data.tar")
            if "data.tar" in (e.get("seed") or []) and tag and launcher_mod._seed_mark_of(os.path.join(wd, ".data")) != tag:
                continue                                  # a Move waits for the master's copy: the older files here are never
            if launcher_mod.waits_for_copy(e, wd, getattr(self, "skew", 0.0)):       # sent over it (round 4); nor are older ones over a copy of no
                continue                                  # known machine, which this start is about to take (12-15, K3)
            if syncmod.half_taken(wd):                    # half of a copy is nothing of its own (W1)
                continue
            out.append({"lab": e["lab"], "node": int(e["node"]), "type": e["type"], "dir": wd})
        return out

    def _disk_sync_loop(self):
        while True:
            try:                                          # a bug in one pass never ends the copies of every device (review 12-14)
                self.syncer.tick()
                if self.filesync is not None:
                    self.filesync.tick()
            except Exception:
                log.exception("sync pass")
            time.sleep(syncmod.POLL_S)

    def peers(self):
        """The addresses the master asks this machine to test (never our own)."""
        return [p["peer"] for p in self.desired["probe"] if isinstance(p, dict) and p.get("peer") and p["peer"] not in self.my_addrs]

    def run_probes(self, peers):
        """Probe these addresses (the pings run outside the lock) and store what was found. -> True when anything changed."""
        if not peers:
            return False
        needed = {r for e in self.desired["devices"] for p in e.get("ports") or [] for r in p.get("net_remotes") or []}
        if len(peers) > 1:                                         # several addresses per machine: dead ones must not queue up
            with concurrent.futures.ThreadPoolExecutor(min(8, len(peers))) as ex:
                got = list(ex.map(lambda p: probe_peer(p, self.sh), peers))
        else:
            got = [probe_peer(p, self.sh) for p in peers]
        rows = {p["peer"]: p for p in self.desired["probe"] if isinstance(p, dict) and p.get("peer")}
        for res in got:                                            # who answers there: a stranger can hold a private address
            row = rows.get(res["peer"], {})
            who = peer_is(row, self.d) if res["ok"] else None
            before = self.proven.pop(res["peer"], None)
            if who:
                self.proven[res["peer"]] = row["fp"]
            elif who is None and res["ok"] and before and before == row.get("fp"):
                who = True                                         # silent at one look only (its agent restarts): still its address
            if who is not None:
                res["who"] = who
        changed = False
        with self.probe_lock:
            for peer, res in zip(peers, got):
                changed = changed or self.probes.get(peer) != res
                self.probes[peer] = res
                self.probed_at[peer] = self.clock()
            self.launcher.mtu = {p: r["mtu"] for p, r in self.probes.items()}
        for peer, res in zip(peers, got):
            if res["mtu"] == 1600 and peer in needed:
                self.raise_mtu(peer)
        return changed

    def measure(self):
        """Everything that only measures: the probes of new and known addresses, the path rates, the cables' loss. Its own
        thread: none of it may ever sit between a wish of the master's and this machine doing it and saying so."""
        if self.launcher is None:
            return
        if self.desired_v is not None:
            with self.probe_lock:
                due = [p for p in self.peers() if p not in self.probes or
                       self.clock() - self.probed_at.get(p, 0) >= (PROBE_EVERY_S if self.probes[p]["ok"] else PROBE_RETRY_S)]
            if self.run_probes(due):
                self.kick.set()                                  # a path was found or lost: wire and report now
        self.measure_path()
        self.measure_peers()
        self.install_qemu()
        self.install_agent()
        self.fec_round()
        self.drop_images()

    def drop_images(self):
        """What is cached here of images removed on the server goes (images.Cache.drop). Never raises."""
        now = self.clock()
        if self.desired_v is None or now - self.__dict__.setdefault("images_at", now) < IMAGES_EVERY_S:
            return
        self.images_at = now
        lc = self.launcher
        try:
            names = set()
            for e in list(self.desired["devices"]):                      # its image, its files, its container's key
                part = e.get("ctr") or e.get("iol") or e.get("dyn") or {}
                names |= {e.get("image"), part.get("key")} | {f.get("file") if isinstance(f, dict) else f for f in part.get("files") or []}
            for p in lc.cache.drop(names, lc.folder_mounted, lc.bases_used):
                log.info("%s: deleted, its image was removed on the server", p)
        except Exception as e:
            log.warning("the images removed on the server could not be deleted here: %s", e)

    def raise_mtu(self, peer):
        """1600 got through: make sure the interface that carries the route to the peer fits 1500 + VXLAN (recorded for undo)."""
        _, dev = self.net.route_to(peer)
        cur = self.net.mtu_of(dev) if dev else None
        if cur and cur < VXLAN_NEEDS:
            record_mtu(dev, cur)
            self.net.set_mtu(dev, 1600)

    # ---- "its last copy did not reach the master" outlives this agent (audit 12-08, M98: it was in memory only, so an
    # agent restarted between the failed stop and a start elsewhere let the device start there blank)
    def _failed_file(self):
        return os.path.join(self.d, "copy-failed.json")

    def _failed_rows(self):
        return {name: sorted([l, int(n), str(w)[:200]] for (l, n), w in list((getattr(s, "failed", None) or {}).items()))
                for name, s in (("disk", self.syncer), ("files", self.filesync)) if s is not None}

    UNREAD_COPY = "the record of whether its last copy reached the server could not be read here"

    def _failed_load(self):
        try:
            with open(self._failed_file()) as f:
                rows = json.load(f)
            for name, s in (("disk", self.syncer), ("files", self.filesync)):
                if s is not None:
                    s.failed.update({(str(l), int(n)): str(w) for l, n, w in rows.get(name) or []})
        except FileNotFoundError:
            pass                                                  # none yet: nothing failed
        except (OSError, ValueError, TypeError, AttributeError) as e:
            # a record that cannot be read is "not known", never "nothing failed": every device this machine holds a
            # folder of is said not to have a sure copy, until its next copy decides (Codex part 3, A19). The broken
            # file is set aside
            log.warning("the record of copies that did not reach the server could not be read (%s): set aside", e)
            with contextlib.suppress(OSError):
                os.replace(self._failed_file(), self._failed_file() + ".unreadable")
            base = os.path.join(getattr(self.launcher, "root", "") or "", "labs")
            for lab in (os.listdir(base) if os.path.isdir(base) else []):
                if not os.path.isdir(os.path.join(base, lab)):   # a stray file there ended the agent's start
                    continue
                for node in os.listdir(os.path.join(base, lab)):
                    for s in (self.syncer, self.filesync):       # IOL, VPCS and container files too, not disks only
                        if node.isdigit() and s is not None:
                            s.failed.setdefault((lab, int(node)), self.UNREAD_COPY)
            return None                                           # rebuilt from a file set aside: the first report writes it,
        return self._failed_rows()                                # else a second restart read "nothing failed" (12-09, C20)

    def _failed_keep(self):
        """Before each report: a wiped device has nothing left to lose here; what changed is written down."""
        for s in (self.syncer, self.filesync):
            for l, n in getattr(self.launcher, "wiped", None) or []:
                if s is not None:
                    s.failed.pop((l, int(n)), None)
                    getattr(s, "late", {}).pop((l, int(n)), None)
        rows = self._failed_rows()
        if rows != self._failed_saved:
            try:
                _write(self._failed_file(), json.dumps(rows))
                self._failed_saved = rows
            except OSError as e:
                log.warning("the list of copies that did not reach the master was not written: %s", e)

    def send_report(self, force=False):
        if self.desired_v is None:
            return False        # nothing applied yet (just started): an empty report must never confirm a stop on the master
        rows = self.launcher.report()
        back = getattr(self, "unpark_why", None) or (self.parked and getattr(self, "park_why", None))   # parked for the server's
        for r in rows:                                          # announced shutdown: started again here at its return (N-5)
            if r.get("state") == "failed" and not (back and r.get("reason") == back):
                r["waits"] = True                               # failed: waits for the user (audit M-18: a restarted master sees it)
        body = {"id": self.id, "v": self.desired_v, "running": rows, "images": self.launcher.cache.progress(),
                "probes": [self.probes[k] for k in sorted(self.probes)]}
        self._failed_keep()
        failed = {**(self.filesync.failed if self.filesync is not None else {}),       # an IOL device's or a container's own data,
                  **(getattr(self.syncer, "failed", None) or {})}                      # or a VM's disk (audit M-04), that did not
        if failed:                                                                      # reach the master when it stopped
            body["data_failed"] = [[l, int(n), str(w)[:200]] for (l, n), w in list(failed.items())]   # all: a missing one reads as "no failure" (C21)
        late = {k for s in (self.syncer, self.filesync) for k in list(getattr(s, "late", None) or {}) if k in failed}
        if late:                                                 # still on its way after the stop: a Move waits for it (Duet A-509)
            body["data_late"] = [[l, int(n), int(self.up_pct.get((l, int(n)), 0))] for l, n in sorted(late)]
        if getattr(self.launcher, "wiped", None):                # wipes done here: the master takes them off its list
            body["wiped"] = [[l, int(n)] for l, n in self.launcher.wiped[:500]]
        if self.syncer is not None:                              # bytes written since the last disk copy began: the warm move's "disk untouched" check
            for r in body["running"]:
                rq = self.syncer.req.get((str(r["lab"])[:8], int(r["node"])))
                d = self.syncer.dirty_live(r["lab"], r["node"]) if rq else self.syncer.dirty_of(r["lab"], r["node"])
                if d is not None:                                # asked by a move: read from QEMU now, with the ask it answers
                    r["dirty"] = d                               # (audit M-07: the count of the last pass was up to 5 s old)
                    if rq:
                        r["dirty_for"] = rq[0]
        if self.gate is not None:                                # the addresses its devices said they have (their web pages)
            for r in rows:
                seen = self.gate.addrs(r["lab"], r["node"])
                if seen:
                    r["addrs"] = seen
        if self.migrator is not None and self.migrator.report():
            body["migrations"] = self.migrator.report()
        stat = ("cpu_pct", "mem_mb", "mem_max_mb", "wall_used_mb", "up_s", "dirty", "counters", "rec_bytes", "disk_mb", "addrs")
        key = json.dumps({k: ([{a: b for a, b in r.items() if a not in stat} for r in v] if k == "running" else v)
                          for k, v in body.items() if k != "images"}, sort_keys=True)     # figures that wiggle never count as a change
        progress = any(i.get("state") == "copying" for i in body["images"].values()) or bool(body.get("migrations"))
        every = STATS_EVERY_S if any(r["state"] in ("starting", "running") for r in body["running"]) else REPORT_EVERY_S
        if not (force or key != self.sent or progress or self.clock() - self.reported_at >= every):
            return False
        try:
            self.link.post("/report", body)
        except Exception as e:
            log.warning("cannot send the report: %s", e)
            return False
        self.sent, self.reported_at = key, self.clock()
        return True

    def _sync_loop(self):
        while True:
            try:
                self.sync()
            except Exception:
                log.exception("sync failed")
            self.kick.wait(SYNC_EVERY_S)                         # the held request or a finished start cuts the wait short
            self.kick.clear()

    def _measure_loop(self):
        while True:
            try:
                self.measure()
            except Exception:
                log.exception("measuring failed")
            time.sleep(SYNC_EVERY_S)

    def wait_once(self, link):
        """One held request (engine step 5a): the master answers the moment our desired state or its lab list changes, or
        after 25 s unchanged. -> seconds to wait before the next one (0 = at once). Never raises: without it the 2 s
        heartbeat carries the same two values, as before."""
        if self.desired_v is None or self.want_v != self.desired_v or self.want_h != self.labs_h:
            # not applied yet: asking again now would be answered at once, in a loop. The pass is woken instead: while a new
            # lab list (told by the heartbeat) waited for the pass's own 2 s turn, no request was held, and a stop asked in
            # that window reached this machine 2 s late (first container gate through the agent, 2026-11-27)
            if self.desired_v is not None:
                self.kick.set()
            return 0.2
        link.host = self.link.host                               # the address the heartbeat last reached
        try:
            r = link.get("/wait?" + urllib.parse.urlencode({"v": self.desired_v, "h": self.labs_h or ""}))
        except Removed:
            return 5.0                                           # the heartbeat handles a removal
        except Exception:
            return 2.0                                           # an older master (404), or the link is down: the heartbeat is the fallback
        if not isinstance(r, dict) or "v" not in r:
            return 30.0                                          # a master that does not know /wait
        if r["v"] != self.desired_v or (r.get("labs_h") or None) != (self.labs_h or None):
            self.want_v = r["v"]
            if "labs_h" in r:
                self.want_h = r["labs_h"]
            self.kick.set()
        return 0.0

    def _wait_loop(self):
        link = Link(self.d, timeout=WAIT_TIMEOUT_S)              # its own connection: a held request never sits in front of a heartbeat
        link.boot = self.boot                                    # and it names this process too (M-35, review 6 r2 item 11)
        while True:
            try:
                pause = self.wait_once(link)
            except Exception:
                log.exception("held request failed")
                pause = 2.0
            if pause:
                time.sleep(pause)

    def serve_master(self):
        """Let the master hand us a new address of itself (it moved networks while we could not reach it)."""
        extra = dict(self.gate.routes(pairing.MASTER_CN)) if self.gate is not None else {}
        if self.launcher is not None:                    # image saving and disk editing of devices whose disk is here (lane L6e)
            try:
                import l6e_disks
                extra.update(l6e_disks.routes(self.launcher, self.launcher.root))
            except Exception as e:
                log.warning("image saving routes not offered: %s", e)
        try:
            import display
            srv = pairing.master_server(self.d, self.link.follow, capture=self.capture_dev if self.launcher is not None else None,
                                        counters=self.port_counters if self.launcher is not None else None,
                                        screen=display.route(display.finder(self.launcher), text=display.text_door(self.launcher)) if self.launcher is not None else None,
                                        members=lambda: (self.desired or {}).get("members"),
                                        extra={**extra,
                                               ("POST", "/l6g/logs"): l6g_logread.route_for(pairing.MASTER_CN),
                                               ("POST", "/l6g/sysinfo"): l6g_sysinfo.route_for(pairing.MASTER_CN)})
        except OSError as e:
            log.warning("cannot listen for the master on port %s: %s", pairing.LISTEN, e)
            return
        threading.Thread(target=srv.serve_forever, daemon=True, name="master-listener").start()

    def port_counters(self, req):
        """The kernel's counters of each cabled port of a device running here, read now (the master's link counters)."""
        return self.launcher.counters_of(req["lab"], int(req["node"]))

    def capture_dev(self, req):
        """The host interface of a port of a device running here, for the master's capture request (capture.Refused)."""
        return self.launcher.capture_dev(req["lab"], req["node"], req["iface"])

    def forever(self):
        if self.launcher is not None and pairing.LISTEN == pairing.PORT:     # on the server's own machine web.py does this
            import webgate
            webgate.clean()
            self.gate = webgate.Gate(self.launcher)
            threading.Thread(target=self.gate.run_forever, daemon=True, name="web-gate").start()
        self.serve_master()
        if self.launcher is not None:
            relay = fecmod.Relay()
            self.fec = relay if relay.start() else None             # no TUN or the port is taken: cables simply stay direct
            signal.signal(signal.SIGTERM, lambda *_: (self.fec_off(), self.gate and self.gate.stop_watch(), sys.exit(0)))
            try:
                self.mptcp_round()
            except Exception:
                log.exception("extra paths not set")
            threading.Thread(target=self._sync_loop, daemon=True, name="sync").start()
            threading.Thread(target=self._wait_loop, daemon=True, name="wait").start()
            threading.Thread(target=self._measure_loop, daemon=True, name="measure").start()
            threading.Thread(target=self._wake_loop, daemon=True, name="wake").start()
        if self.syncer is not None:
            threading.Thread(target=self._disk_sync_loop, daemon=True, name="disk-sync").start()
        while True:
            self.loop_once()


def build_launcher(d):
    cache = images.Cache(os.path.join(d, "images"), images.Fetcher(d), local=pairing.LISTEN != pairing.PORT)
    cache.sweep()                                                 # a copy the last run died in is never trusted
    import conrecd
    try:
        import caps as caps_mod
        qv = caps_mod._qemu()
    except Exception:
        qv = None
    return launcher_mod.Launcher(d, cache, recorder=conrecd.call, qemu_version=qv)


def status():
    d = state_dir()
    if not os.path.exists(os.path.join(d, "id")):
        return {"joined": False}
    with open(os.path.join(d, "id")) as f:
        mid = f.read().strip()
    try:
        master = read_master(d)
    except ValueError:
        master = None                                     # said by the Link when it starts; status still answers
    return {"joined": True, "id": mid, "master": master, "version": VERSION}


def main(argv):
    if argv[:1] == ["run"]:
        if not pairing.arch_ok():                                 # before anything here is touched (owner, 12-05)
            print(pairing.ARCH_REFUSED, file=sys.stderr)
            return ARCH_EXIT
        d = state_dir()
        logging.basicConfig(level=logging.INFO, format="%(message)s")     # journald stamps the time; the disk sync logs one line per copy
        host.keep_notify_socket()
        host.notify("READY=1")


        did = host.tune(_restore_path())
        if did:
            log.info("memory savers turned on: %s", ", ".join(did))
        try:                                                      # a lab never saturates this machine (before any device starts)
            got = reserve.apply() or {"did": [], "busy": True}   # None: the lock is held; the heartbeat's apply follows
            for line in got["did"]:
                log.info("%s", line)
            if got.get("off"):                                    # said once, here: the periodic apply stays quiet about it
                log.warning("memory wall for labs: %s", (got["wall"] or {}).get("why"))
        except Exception as e:
            log.warning("memory wall for labs not set: %s", e)
        try:                                                      # live moves listen on 49200-49299: never handed to an outgoing
            did = host.reserve_ports(_restore_path(), 49200, 49299)  # connection (audit M-53), and open where a firewall is on (M-43)
            if did:
                log.info("live-move ports %s are kept away from outgoing connections on this machine", did)
            opened = host.firewall_open(_restore_path())
            if opened:
                log.info("opened in this machine's firewall: %s", ", ".join(r for _, r in opened))
        except Exception as e:
            log.warning("ports not prepared: %s", e)
        hid = host.pin_hostid(_restore_path())                    # before this agent adds any interface of its own
        if hid:
            log.info("this machine's host id (%s) is now fixed in /etc/hostid: licences tied to it stay valid", hid)
        try:                                                      # how open consoles outlive a stop of the recorder here
            mode = host.survival_mode(host.systemd_version(), launcher_mod.native_console())
            if host.console_survival(mode):
                log.info("consoles across a stop of the recorder: %s, set up now (the recorder is restarted: that closes nothing)", mode)
                subprocess.run(["systemctl", "try-restart", "twinax-console.service"], capture_output=True, timeout=60)
        except Exception as e:
            log.warning("could not set up how consoles outlive a stop of the recorder: %s", e)
        if not status()["joined"]:
            log.info("waiting for a master to pair with this machine on port %s", pairing.LISTEN)
            paired = threading.Event()                            # no heartbeat loop yet: keep the watchdog fed while waiting
            threading.Thread(target=lambda: [host.notify("WATCHDOG=1") for _ in iter(lambda: paired.wait(20), True)], daemon=True).start()
            pairing.wait_for_pairing(d, VERSION, caps.probe, log=log.info)
            paired.set()
        try:
            import selfwatch
            selfwatch.start("twinax-agent")                          # a core kept busy for minutes is said in the log, with the stacks
        except Exception as e:
            log.warning("self-watch not started: %s", e)
        host.set_going(None)                                      # a fresh agent: this machine is not going anywhere. A mark left by
        agent = Agent(d, launcher=build_launcher(d))              # a soft-reboot (it keeps /run) would make every dead device "shutdown"
        threading.Thread(target=agent.settle_update, name="update-settle", daemon=True).start()
        agent.forever()
    elif argv[:1] == ["deps"]:                                    # twinax-agent-deps.service: what this machine needs, its own names
        import deps
        r = deps.ensure()
        for line in ([f"installed: {', '.join(r['installed'])}"] if r["installed"] else []) + r["not_offered"] + r["failed"]:
            print(line)
        if r["installed"]:                                        # the caps say it now, not in 10 min (devices keep running)
            subprocess.run(["systemctl", "try-restart", "twinax-agent.service"], capture_output=True)
    elif argv[:1] == ["console-setup"]:                           # packages run it before they restart the recorder; `run` does too
        mode = host.survival_mode(host.systemd_version(), launcher_mod.native_console())
        changed = host.console_survival(mode)
        print(f"consoles across a stop of the recorder: {mode}{' (set up now)' if changed else ''}")
    elif argv[:1] == ["pair"]:                                    # an admin opens a pairing window on purpose (D-5)
        pairing.open_window(state_dir())
        subprocess.run(["systemctl", "restart", "twinax-agent"], capture_output=True, timeout=60)
        print(f"pairing window open for {pairing.PAIR_WINDOW_S // 60} minutes: add this machine by its IP on the server")
    elif argv[:1] == ["unpair"]:
        pairing.unpair(state_dir())
        print("forgot the master; restart twinax-agent (systemctl restart twinax-agent) to be paired again")
    elif argv[:1] == ["leave"]:                                   # package removal: tell the master, never block long
        undo_mtu()                                                # host settings first: they never depend on the master
        if status()["joined"]:
            try:
                Link(state_dir()).post("/leave", {"id": open(os.path.join(state_dir(), "id")).read().strip()})
            except Exception as e:
                print("master not reached, leaving anyway:", e, file=sys.stderr)
    elif argv[:1] == ["announce"]:                                # sleep hook / shutdown unit: sleep | wake | down (reboot or poweroff, found here)
        why = (argv[1:2] or [""])[0]
        why = host.down_kind() if why == "down" else why
        if why is None:
            return 0                                              # a plain stop or an upgrade: the machine is not going anywhere
        host.set_going(why)                                       # every heartbeat until the wake carries it
        if why in host.WHY and status()["joined"]:
            try:
                Link(state_dir()).post("/leave", {"id": open(os.path.join(state_dir(), "id")).read().strip(), "why": why})
            except Exception as e:
                print("master not reached:", e, file=sys.stderr)
    elif argv[:1] == ["cleanup"]:                                 # package removal: nothing we made stays behind
        names = subprocess.run(["systemctl", "list-units", "--no-legend", "--plain", "--all", "twinax-????????-*.service"],
                               capture_output=True, text=True).stdout.split("\n")
        units = [l.split()[0] for l in names if l.split()]
        import outside, l6f_ovsnet, webgate
        if pairing.LISTEN == pairing.PORT:                        # on the server's own machine they are web.py's
            webgate.clean()                                       # its ways to the devices' web pages
        try:                                                      # first: needs no device gone, and a cleanup cut by its time
            outside.bridged_accept(netmod._run, remove=True)      # limit or failing below never leaves them (E2-10)
        except Exception as e:
            print("bridged-frame accepts not removed:", e, file=sys.stderr)
        if units:
            print("stopping (the agent is being removed):", ", ".join(units))
            stop_all(units)
        host.console_survival("none")                             # our drop-in and the holder go with the package
        try:                                                      # the lab wall's files and kernel values; no off mark (a new
            reserve.undo()                                        # install sets it again). Its own devices were stopped above;
        except reserve.Busy as e:                                 # the master's scopes on its host are never stopped here:
            print("lab wall kept:", e)                            # the wall stays for them

        host.firewall_close(_restore_path())                      # the firewall rules it added (M-43)
        mptcp.remove(netmod._run, _restore_load().get("mptcp") or [])
        print("removed:", ", ".join(netmod.Net().sweep(set()) + host.untune(_restore_path())) or "nothing")
        # the clouds' bridges, rules, DHCP units, card settings and firewalld bindings, and the OVS bridges, with every
        # device gone (audit 12-13, E2-09: they outlived the package, dnsmasq kept answering, the host kept routing)
        try:
            clouds = outside.Clouds(netmod._run, path=launcher_mod.Launcher.OUTSIDE_FILE)
            gone = clouds.release_unused(everything=True) + clouds.forget_stale() + l6f_ovsnet.sweep(netmod._run, [])
            print("clouds removed:", ", ".join(gone) or "none")
        except Exception as e:                                    # what is left is said; the removal goes on
            print("clouds not all removed:", e, file=sys.stderr)
        try:                                                      # last: every link gone first, or a manager would take them
            outside.managers_leave(netmod._run, remove=True)      # back while devices stop (review 12-14); a cut before
        except Exception as e:                                    # this leaves only an inert block (E2:LIVE-07)
            print("network managers' files not cleaned:", e, file=sys.stderr)
    elif argv[:1] == ["reserve"]:                                 # the memory wall by hand: reserve [apply | undo [--stop-devices] | status]
        return reserve.cli(argv[1:])
    elif argv[:1] == ["status"]:
        print(json.dumps(status(), indent=2))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

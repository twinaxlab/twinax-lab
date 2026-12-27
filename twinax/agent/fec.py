"""Forward error correction for cables over a lossy path (cluster plan 7, spec 5.14).

Only when a path to another member loses packets: the VXLAN to that member sends through this relay instead of straight
to it (its all-zero FDB entry points at an address behind the relay's own interface), the relay adds one XOR parity packet per group of K frames, the
peer's relay rebuilds a lost frame of the group and hands every frame to the local VXLAN port. A clean path costs nothing:
its tunnels go direct. Nothing is agreed with the master and nothing depends on a version: a peer is used only after it
answered this relay's ping on the FEC port, so an older agent (or a closed port) simply stays direct.

K follows the measured loss (more loss = smaller groups = more redundancy; K = 1 sends every frame twice). One lost
frame per group is rebuilt; frames are delivered as they arrive (a rebuilt one late: Ethernet does not mind order).
Python 3.10+ stdlib only."""
import collections, fcntl, os, random, select, socket, struct, subprocess, threading, time

PORT = 4790                       # UDP, beside VXLAN's 4789
MAGIC = 0xFE
DATA, PARITY, PING, PONG = 0, 1, 2, 3
HDR = struct.Struct("!BBIBB")     # magic, type, group, index (data) / count (parity), K
FLUSH_S = 0.010                   # a group that does not fill in 10 ms is closed: parity never waits for traffic
GROUPS = 256                      # groups remembered per peer on the receiving side
ON_AFTER, OFF_AFTER = 2, 4        # lossy samples in a row to turn on; clean ones to turn off
PINGS = 3                         # tries of the "is your relay there" check


def k_for(loss_pct):
    """Frames per parity packet for a measured loss: the redundancy grows with the loss."""
    return 8 if loss_pct <= 2 else 4 if loss_pct <= 5 else 2 if loss_pct <= 12 else 1


def _blob(frame):
    return struct.pack("!H", len(frame)) + frame


def _xor(a, b):
    n = max(len(a), len(b))
    return (int.from_bytes(a.ljust(n, b"\0"), "big") ^ int.from_bytes(b.ljust(n, b"\0"), "big")).to_bytes(n, "big")


class Encoder:
    """Frames of one peer in, packets out. feed(frame) -> packets to send now; flush() closes an open group."""
    def __init__(self, k=4):
        # a random first group: the far end remembers the last ones, and took a new encoder's groups 0, 1, 2 for repeats (final audit A-01)
        self.k, self.group, self.n, self.par = max(1, int(k)), random.getrandbits(32), 0, b""

    def feed(self, frame):
        out = [HDR.pack(MAGIC, DATA, self.group, self.n, self.k) + frame]
        self.par = _xor(self.par, _blob(frame))
        self.n += 1
        return out + (self.flush() if self.n >= self.k else [])

    def flush(self):
        if not self.n:
            return []
        out = [HDR.pack(MAGIC, PARITY, self.group, self.n, self.k) + self.par]
        self.group, self.n, self.par = (self.group + 1) & 0xFFFFFFFF, 0, b""
        return out


class Decoder:
    """Packets of one peer in, frames out (each exactly once)."""
    def __init__(self):
        self.groups = collections.OrderedDict()             # group -> {"got": {index: blob}, "par": (count, blob) | None, "done": bool}
        self.rebuilt = 0

    def feed(self, pkt):
        if len(pkt) < HDR.size:
            return []
        magic, typ, group, idx, _k = HDR.unpack_from(pkt)
        body = pkt[HDR.size:]
        if magic != MAGIC or typ not in (DATA, PARITY):
            return []
        g = self.groups.get(group)
        if g is None:
            g = self.groups[group] = {"got": {}, "par": None, "done": False}
            while len(self.groups) > GROUPS:
                self.groups.popitem(last=False)
        out = []
        if typ == DATA:
            if idx in g["got"]:
                return []
            g["got"][idx] = _blob(body)
            out.append(body)
        elif g["par"] is None:
            g["par"] = (idx, body)
        if g["par"] and not g["done"]:
            count, par = g["par"]
            missing = [i for i in range(count) if i not in g["got"]]
            if not missing:
                g["done"] = True
            elif len(missing) == 1:                           # one frame of the group was lost: the parity gives it back
                blob = par
                for b in g["got"].values():
                    blob = _xor(blob, b)
                n = struct.unpack_from("!H", blob)[0] if len(blob) >= 2 else 0
                if 0 < n <= len(blob) - 2:
                    g["got"][missing[0]] = blob[:2 + n]
                    out.append(blob[2:2 + n])
                    self.rebuilt += 1
                g["done"] = True
        return out


class Relay:
    """The relay of this machine: one UDP socket on the FEC port (packets of every peer in, pings answered) and one TUN
    interface the VXLANs of FEC peers send into: each such peer gets an address behind it, the kernel routes the tunnel's
    packets there and the relay reads them. (A local UDP port cannot be used: the kernel never emits a VXLAN packet whose
    destination is one of this machine's own addresses.) Runs in its own thread; start() is False when it cannot run."""
    TUN, NET = "nfec0", "169.254.177."                       # link-local: never a real destination; .1 is this end

    def __init__(self, vxlan_port=4789, port=PORT, clock=time.monotonic, run=None):
        self.vxlan, self.port, self.clock = ("127.0.0.1", vxlan_port), port, clock
        self.run = run or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True).returncode)
        self.lock = threading.Lock()
        self.tx = {}                                        # peer -> {"addr", "enc", "at"}
        self.by_addr = {}                                   # 169.254.177.x -> peer
        self.rx = {}                                        # peer -> Decoder
        self.pongs = {}                                     # peer -> when its last pong came
        self.wan = self.out = self.tun = None
        self.stats = collections.Counter()

    def start(self):
        try:
            self.wan = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.wan.bind(("0.0.0.0", self.port))
            self.out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)       # rebuilt and received frames -> the local VXLAN port
            self.tun = os.open("/dev/net/tun", os.O_RDWR)
            fcntl.ioctl(self.tun, 0x400454CA, struct.pack("16sH", self.TUN.encode(), 0x0001 | 0x1000))   # TUNSETIFF, IFF_TUN | IFF_NO_PI
            if self.run(["ip", "addr", "replace", self.NET + "1/24", "dev", self.TUN]) or self.run(["ip", "link", "set", "dev", self.TUN, "mtu", "9000", "up"]):
                raise OSError("the relay interface could not be set up")
        except OSError:
            for f in (self.wan, self.out):
                if f:
                    f.close()
            if self.tun is not None:
                os.close(self.tun)
            self.wan = self.out = self.tun = None
            return False
        threading.Thread(target=self._loop, daemon=True, name="fec").start()
        return True

    # ---- per peer
    def via(self, peer, k):
        """The address the VXLANs to `peer` must send to (given on first use, kept); K is updated on the fly."""
        with self.lock:
            t = self.tx.get(peer)
            if t is None:
                used = {x["addr"] for x in self.tx.values()}
                addr = next((self.NET + str(i) for i in range(2, 255) if self.NET + str(i) not in used), None)
                if addr is None:
                    return None
                t = self.tx[peer] = {"addr": addr, "enc": Encoder(k), "at": 0.0}
                self.by_addr[addr] = peer
            t["enc"].k = max(1, int(k))
            return t["addr"]

    def drop(self, peer):
        with self.lock:
            t = self.tx.pop(peer, None)
            if t:
                self.by_addr.pop(t["addr"], None)

    def ping(self, peer, wait=1.0):
        """True when the peer's relay answers on the FEC port: only then may its tunnels go through FEC."""
        if self.wan is None:
            return False
        t0 = self.clock()
        end = time.monotonic() + wait
        for _ in range(PINGS):                                # the path is lossy by definition: one lost ping must not mean "no relay there"
            try:
                self.wan.sendto(HDR.pack(MAGIC, PING, 0, 0, 0), (peer, self.port))
            except OSError:
                return False
            step = time.monotonic() + wait / PINGS
            while time.monotonic() < min(step, end):
                if self.pongs.get(peer, -1.0) >= t0:
                    return True
                time.sleep(0.02)
        return self.pongs.get(peer, -1.0) >= t0

    # ---- the loop
    def _loop(self):
        while True:
            try:
                ready, _, _ = select.select([self.wan, self.tun], [], [], FLUSH_S)
            except (OSError, ValueError):
                return
            for s in ready:
                try:
                    if s is self.wan:
                        self._from_peer(*self.wan.recvfrom(65535))
                    else:
                        self._from_tunnel(os.read(self.tun, 65535))
                except OSError:
                    continue
            now = self.clock()
            with self.lock:
                late = [(p, t) for p, t in self.tx.items() if t["enc"].n and now - t["at"] >= FLUSH_S]
            for p, t in late:
                self._send(p, t["enc"].flush())

    def _from_tunnel(self, ip):
        """One IP packet the kernel routed into the relay interface: a VXLAN packet for a FEC peer. Its UDP payload goes on."""
        if len(ip) < 28 or ip[0] >> 4 != 4 or ip[9] != 17:
            return
        ihl = (ip[0] & 0x0F) * 4
        with self.lock:
            peer = self.by_addr.get(socket.inet_ntoa(ip[16:20]))
            t = self.tx.get(peer) if peer else None
        if not t or len(ip) < ihl + 8:
            return
        t["at"] = self.clock()
        self.stats["tx"] += 1
        self._send(peer, t["enc"].feed(ip[ihl + 8:]))

    def _send(self, peer, pkts):
        for p in pkts:
            try:
                self.wan.sendto(p, (peer, self.port))
            except OSError:
                pass

    def _from_peer(self, pkt, addr):
        if len(pkt) < HDR.size or pkt[0] != MAGIC:
            return
        typ = pkt[1]
        if typ == PING:
            try:
                self.wan.sendto(HDR.pack(MAGIC, PONG, 0, 0, 0), addr)
            except OSError:
                pass
            return
        if typ == PONG:
            self.pongs[addr[0]] = self.clock()
            return
        d = self.rx.get(addr[0])
        if d is None:
            d = self.rx[addr[0]] = Decoder()
        for frame in d.feed(pkt):
            self.stats["rx"] += 1
            try:
                self.out.sendto(frame, self.vxlan)
            except OSError:
                pass
        self.stats["rebuilt"] = sum(x.rebuilt for x in self.rx.values())


class Policy:
    """When a peer's tunnels use FEC: on after ON_AFTER lossy samples in a row, off after OFF_AFTER clean ones (so one
    burst never flaps it and a path that is clean again stops paying for redundancy)."""
    def __init__(self):
        self.bad, self.good, self.on, self.loss = {}, {}, {}, {}

    def sample(self, peer, loss_pct):
        """Feed one loss measurement (None = not measured: no change). -> K to use, or 0 for direct."""
        if loss_pct is not None:
            lossy = loss_pct > 1.0
            self.bad[peer] = self.bad.get(peer, 0) + 1 if lossy else 0
            self.good[peer] = self.good.get(peer, 0) + 1 if not lossy else 0
            if lossy:
                self.loss[peer] = max(loss_pct, 0.7 * self.loss.get(peer, 0.0))      # the redundancy follows the worst recent loss
            if not self.on.get(peer) and self.bad[peer] >= ON_AFTER:
                self.on[peer] = True
            elif self.on.get(peer) and self.good[peer] >= OFF_AFTER:
                self.on[peer] = False
                self.loss.pop(peer, None)
        return k_for(self.loss.get(peer, 0.0)) if self.on.get(peer) else 0

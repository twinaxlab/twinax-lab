"""Device addresses learned passively from the frames each device sends. Nothing is ever sent to a device.

One daemon thread reads ARP/IPv4/IPv6 frames from a raw AF_PACKET socket (kernel BPF filter, so other traffic never
reaches Python) and keeps, per tap of a device this machine's agent runs (core.parse_twinax_tap), the device MAC and the
addresses it uses.

Direction: a frame the device sends arrives on the tap as an ordinary received packet (PACKET_HOST, BROADCAST,
MULTICAST or OTHERHOST). Frames the host or bridge pushes towards the device show up as PACKET_OUTGOING and are dropped.
The device MAC is the first source MAC seen leaving it; later frames from another source MAC (a switch or router
forwarding someone else's frames) are ignored.

Which addresses count as the device's own:
- ARP sender IP (0.0.0.0 probes ignored).
- IPv4 source only when the packet cannot have been routed: broadcast or 224.0.0.0/24 destinations (DHCP, OSPF, RIP...).
  A router's forwarded unicast keeps the original sender's IP, so unicast sources would be wrong there.
- IPv6 link-local (fe80::/10) sources from any packet (never forwarded); global/ULA sources only from NDP messages
  with hop limit 255 (never forwarded either).
"""
import ctypes, logging, os, socket, struct, threading, time
SO_ATTACH_FILTER = getattr(socket, "SO_ATTACH_FILTER", 26)   # Linux value; Python 3.10 (server-1) lacks the name

import core

NET = "/sys/class/net"
MAX_ADDRS = 8              # per family per tap
TTL = 600                  # seconds without a frame from the device before its entry is forgotten
SWEEP_EVERY = 30
ETH_P_ALL, SOL_PACKET = 3, 263
PACKET_OUTGOING = 4
SNAPLEN = 128
log = logging.getLogger(__name__)

# ldh [12]; ethertype is ARP, IPv4 or IPv6 -> accept, otherwise drop
BPF = [(0x28, 0, 0, 12), (0x15, 3, 0, 0x0806), (0x15, 2, 0, 0x0800), (0x15, 1, 0, 0x86DD), (0x06, 0, 0, 0), (0x06, 0, 0, 262144)]


def _mac(b):
    return ":".join(f"{x:02x}" for x in b)


class Learner:
    def __init__(self):
        self.taps = {}                  # tap name -> {"mac", "ipv4": {ip: ts}, "ipv6": {ip: ts}, "seen"}
        self.lock = threading.Lock()

    def feed(self, name, pkttype, data, now):
        """Handle one frame received on interface `name`."""
        if pkttype == PACKET_OUTGOING or len(data) < 34 or not core.parse_twinax_tap(name):
            return
        src = bytes(data[6:12])
        if src[0] & 1:
            return
        ethertype = data[12] << 8 | data[13]
        found4, found6 = None, None
        if ethertype == 0x0806:
            # htype=1, ptype=0x0800, hlen=6, plen=4; sender MAC must be the frame source (not a proxy)
            if len(data) < 42 or data[14:20] != b"\x00\x01\x08\x00\x06\x04" or bytes(data[22:28]) != src:
                return
            found4 = bytes(data[28:32])
        elif ethertype == 0x0800:
            if data[14] >> 4 != 4 or len(data) < 34:
                return
            dst = bytes(data[30:34])
            if dst == b"\xff\xff\xff\xff" or dst[:3] == b"\xe0\x00\x00":
                found4 = bytes(data[26:30])
        elif ethertype == 0x86DD:
            if len(data) < 54 or data[14] >> 4 != 6:
                return
            ip = bytes(data[22:38])
            if ip[0] == 0xFE and ip[1] & 0xC0 == 0x80:
                found6 = ip
            elif len(data) > 54 and data[20] == 58 and data[21] == 255 and 133 <= data[54] <= 136:
                found6 = ip
        else:
            return
        if found4 is not None and (found4 == b"\0\0\0\0" or found4[0] >= 224):
            found4 = None
        if found6 is not None and (found6 == b"\0" * 16 or found6[0] == 0xFF or found6 == b"\0" * 15 + b"\1"):
            found6 = None
        if found4 is None and found6 is None:
            return
        with self.lock:
            t = self.taps.get(name)
            if t is None or now - t["seen"] > TTL:
                t = self.taps[name] = {"mac": _mac(src), "ipv4": {}, "ipv6": {}, "seen": now}
            elif t["mac"] != _mac(src):
                return
            t["seen"] = now
            for fam, raw, kind in (("ipv4", found4, socket.AF_INET), ("ipv6", found6, socket.AF_INET6)):
                if raw is None:
                    continue
                addrs = t[fam]
                addrs[socket.inet_ntop(kind, raw)] = now
                if len(addrs) > MAX_ADDRS:
                    del addrs[min(addrs, key=addrs.get)]

    def sweep(self, now, existing):
        """Forget taps that disappeared or whose device went quiet."""
        with self.lock:
            for name in [n for n, t in self.taps.items() if n not in existing or now - t["seen"] > TTL]:
                del self.taps[name]

    def view(self, lab_id):
        """{node: {iface: {mac, ipv4, ipv6, at, last_seen}}} for one lab's devices; newest address first. `at`: when each
        address itself was last seen (a port given a new address keeps the old one here: final audit)."""
        out = {}
        with self.lock:
            for name, t in self.taps.items():
                p = core.parse_twinax_tap(name)
                if not p or name not in core.twinax_taps(lab_id, p[1], p[2]):     # another lab's device
                    continue
                order = lambda d: [a for a, _ in sorted(d.items(), key=lambda kv: -kv[1])]
                out.setdefault(str(p[1]), {})[str(p[2])] = {"mac": t["mac"], "ipv4": order(t["ipv4"]), "ipv6": order(t["ipv6"]),
                                                               "at": {**t["ipv4"], **t["ipv6"]}, "last_seen": t["seen"]}
        return out


LEARNER = Learner()


def open_socket():
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
    prog = b"".join(struct.pack("HBBI", *i) for i in BPF)
    arr = ctypes.create_string_buffer(prog, len(prog))      # struct sock_fprog: u16 length, pointer to the filter
    fprog = struct.pack("HL", len(BPF), ctypes.addressof(arr))
    s.setsockopt(socket.SOL_SOCKET, SO_ATTACH_FILTER, fprog)
    s.settimeout(5)
    return s


def pump(sock, learner=LEARNER, clock=time.time):
    """Read one frame (or time out) and feed it. Returns False when the socket is exhausted."""
    try:
        data, info = sock.recvfrom(SNAPLEN)
    except socket.timeout:
        return True
    except EOFError:
        return False
    learner.feed(info[0], info[2], data, clock())
    return True


def _worker():
    try:
        sock = open_socket()
    except (OSError, AttributeError) as e:
        log.warning("Address learning disabled: %s", e)
        return
    next_sweep = 0
    while True:
        try:
            pump(sock)
            now = time.time()
            if now >= next_sweep:
                next_sweep = now + SWEEP_EVERY
                LEARNER.sweep(now, set(os.listdir(NET)))
        except Exception:
            log.exception("Address learning failed")
            time.sleep(1)


def r_addrs(c):
    return LEARNER.view(core.lab_uuid(core.need_lab(c.user), c.cookie))


core.EXTRA_ROUTES[("GET", "/lab/addrs")] = r_addrs
threading.Thread(target=_worker, name="addrs", daemon=True).start()

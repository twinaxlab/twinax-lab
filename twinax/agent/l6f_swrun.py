#!/usr/bin/env python3
"""l6f_swrun: the process in the unit of a built-in switching node (brief L6f).

    l6f_swrun.py <settings file> <listen address> <listen port>

Ethernet switch and hub: the kernel switches their frames (l6f_swnet.py); this process is the device's console and holds
its unit. FR and ATM switch: this process IS the switch: one UDP socket per serial cable (bound to this end's loopback
address, connected to the other end's, one frame or cell per datagram, as an IOL or Dynamips serial port sends them),
and l6f_fratm decides where each frame or cell goes. Nothing is kept between two frames but the LMI sequence numbers.

The console is a small read-only command line served over telnet (the recorder dials it as it dials a VPCS): `show`
commands read the switch as it is now (VLANs and the learnt addresses from the kernel, PVCs and counters from this
process). Settings are changed in twinax (the device's Ports section), never here. When idle, the process sleeps in one
select call: no timer, no polling. Python 3.10+ stdlib only."""
import hashlib, json, os, selectors, signal, socket, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import l6f_fratm as fratm

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240
NEGOTIATE = bytes([IAC, WILL, 1, IAC, WILL, 3, IAC, DONT, 34])      # we echo, no go-ahead, no linemode
KIND_WORDS = {"ethswitch": "Ethernet switch", "ethhub": "Ethernet hub", "frswitch": "Frame Relay switch", "atmswitch": "ATM switch"}
MAX_CLIENTS = 16
MAX_LINE = 512


def _run(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as err:
        return 1, str(err)
    return p.returncode, p.stdout + p.stderr


class Switch:
    def __init__(self, conf, run=_run):
        self.conf, self.run = conf, run
        self.kind, self.name, self.ns = conf["kind"], conf.get("name") or conf["kind"], conf.get("ns")
        self.socks = {}                      # port -> UDP socket of its cable (FR, ATM)
        self.engine = None
        if self.kind == "frswitch":
            self.engine = fratm.FrSwitch([tuple(x) for x in conf.get("map") or []],
                                         trunks=[l["iface"] for l in conf.get("links") or [] if l.get("switch")])
        elif self.kind == "atmswitch":
            self.engine = fratm.AtmSwitch([(tuple(a), tuple(b)) for a, b in conf.get("map") or []])

    # ---------------------------------------------------------------- serial cables
    def open_links(self):
        for l in self.conf.get("links") or []:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)      # an earlier run of this switch let go of it a moment ago
            s.bind((l["local"][0], int(l["local"][1])))
            s.connect((l["remote"][0], int(l["remote"][1])))
            s.setblocking(False)
            self.socks[int(l["iface"])] = s

    def frames_in(self, port, sock):
        """Everything waiting on one cable, switched (a burst is read in one wake)."""
        for _ in range(64):
            try:
                data = sock.recv(65535)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:                   # the other end is not there now (ICMP refused): as a line with its far side off
                return
            out = self.engine.frame_in(port, data) if self.kind == "frswitch" else self.engine.cell_in(port, data)
            for to, frame in out:
                s = self.socks.get(to)
                if s is not None:
                    try:
                        s.send(frame)
                    except OSError:
                        pass

    # ---------------------------------------------------------------- console
    def banner(self):
        return f"\r\n{self.name}: twinax built-in {KIND_WORDS[self.kind]} is ready. Type help for its commands.\r\n"

    def prompt(self):
        return f"{self.name}> "

    def answer(self, line):
        words = line.strip().lower().split()
        if not words:
            return ""
        if words[0] in ("help", "?"):
            return self.help()
        if words[0] in ("exit", "quit", "logout"):
            return None
        if words[0] in ("sh", "show") and len(words) > 1:
            topic = " ".join(words[1:])
            for keys, fn in self.topics():
                if any(topic.startswith(k) for k in keys):
                    return fn()
        return "% Unknown command. Type help for the commands of this switch.\r\n"

    def topics(self):
        if self.kind == "ethswitch":
            return [(("vlan",), self.show_vlan), (("mac", "address"), self.show_mac), (("int", "port"), self.show_ports)]
        if self.kind == "ethhub":
            return [(("int", "port"), self.show_ports), (("mac", "address"), lambda: "A hub keeps no address table: it repeats every frame on every other port.\r\n")]
        if self.kind == "frswitch":
            return [(("frame", "pvc", "route", "dlci"), self.show_pvcs), (("lmi",), self.show_lmi), (("int", "port"), self.show_cables)]
        return [(("atm", "vc", "conn"), self.show_vcs), (("int", "port"), self.show_cables)]

    def help(self):
        words = {"ethswitch": ["show vlan", "show mac address-table", "show interfaces"],
                 "ethhub": ["show interfaces"],
                 "frswitch": ["show frame-relay pvc", "show lmi", "show interfaces"],
                 "atmswitch": ["show atm vc", "show interfaces"]}[self.kind]
        return "Commands (read only; change the settings in twinax, in the device's Ports section):\r\n" + \
            "".join(f"  {w}\r\n" for w in words + ["exit"])

    def _ports_state(self):
        rc, out = self.run(["ip", "-n", self.ns, "-j", "link", "show"])
        try:
            rows = json.loads(out) if rc == 0 else []
        except ValueError:
            rows = []
        return {r.get("ifname"): r for r in rows if str(r.get("ifname", "")).startswith("eth")}

    def _vlans(self):
        import l6f_swnet
        rc, out = self.run(["bridge", "-n", self.ns, "-c", "-j", "vlan", "show"])
        return l6f_swnet.read_vlans(out) if rc == 0 else {}

    def show_ports(self):
        state, vlans = self._ports_state(), self._vlans() if self.kind == "ethswitch" else {}
        lines = [f"{'Port':<6}{'State':<8}{'Mode':<9}VLANs"]
        for i in range(int(self.conf.get("ports") or 0)):
            r = state.get(f"eth{i}") or {}
            up = "up" if "LOWER_UP" in (r.get("flags") or []) else "down"
            mode, vl = "", ""
            if self.kind == "ethswitch":
                v = vlans.get(f"eth{i}") or []
                untagged = [lo for lo, hi, pu, _ in v if pu]
                tagged = [(lo, hi) for lo, hi, pu, _ in v if not pu]
                mode = "trunk" if tagged else "access"
                vl = (f"native {untagged[0]}, " if untagged and tagged else (str(untagged[0]) if untagged else "")) + \
                    ",".join(str(a) if a == b else f"{a}-{b}" for a, b in _merge(tagged))
            lines.append(f"e{i:<5}{up:<8}{mode:<9}{vl}")
        return "\r\n".join(lines) + "\r\n"

    def show_vlan(self):
        by = {}
        for port, ranges in self._vlans().items():
            if not port.startswith("eth"):
                continue
            for lo, hi, pu, _ in ranges:
                for v in range(lo, hi + 1):
                    by.setdefault(v, []).append(("e" + port[3:]) + ("" if pu else "(t)"))
        if not by:
            return "No VLAN has a port yet.\r\n"
        lines = [f"{'VLAN':<6}Ports  ((t) = tagged on a trunk)"]
        shown = 0
        for v in sorted(by):
            if all(p.endswith("(t)") for p in by[v]) and len(by) > 64:
                continue                      # a trunk of every VLAN: only the VLANs some port uses untagged, beyond 64 lines
            lines.append(f"{v:<6}{', '.join(sorted(by[v], key=lambda x: int(x[1:].split('(')[0])))}")
            shown += 1
        if shown < len(by):
            lines.append(f"(and {len(by) - shown} more VLANs carried only by trunks)")
        return "\r\n".join(lines) + "\r\n"

    def show_mac(self):
        rc, out = self.run(["bridge", "-n", self.ns, "-j", "fdb", "show", "br", "br0"])
        try:
            rows = json.loads(out) if rc == 0 else []
        except ValueError:
            rows = []
        rows = [r for r in rows if r.get("mac") and "permanent" not in (r.get("state") or "") and "self" not in (r.get("flags") or [])
                and str(r.get("ifname", "")).startswith("eth")]
        if not rows:
            return "No address learnt yet.\r\n"
        lines = [f"{'VLAN':<6}{'MAC address':<19}Port"]
        for r in sorted(rows, key=lambda r: (r.get("vlan") or 0, r.get("mac") or "")):
            lines.append(f"{r.get('vlan') or '':<6}{r.get('mac') or '':<19}e{str(r.get('ifname'))[3:]}")
        return "\r\n".join(lines) + "\r\n"

    def show_cables(self):
        lines = [f"{'Port':<6}Cable"]
        links = {int(l["iface"]): l for l in self.conf.get("links") or []}
        p = "s" if self.kind == "frswitch" else "a"
        for i in range(int(self.conf.get("ports") or 0)):
            lines.append(f"{p}{i:<5}{'connected' if i in links else 'no cable'}")
        return "\r\n".join(lines) + "\r\n"

    def show_pvcs(self):
        e = self.engine
        if not e.route:
            return "No PVC is set. Add them in twinax, in the device's Ports section.\r\n"
        lines = [f"{'In':<12}{'Out':<12}{'Status':<10}Frames"]
        for (p, d), (q, f) in sorted(e.route.items()):
            lines.append(f"{f's{p} {d}':<12}{f's{q} {f}':<12}{'active' if e.active(p, d) else 'inactive':<10}{e.per_pvc.get((p, d), 0)}")
        c = e.counts
        lines.append(f"frames in {c['in']}, switched {c['out']}, LMI answered {c['lmi']}, dropped {c['dropped']}")
        return "\r\n".join(lines) + "\r\n"

    def show_lmi(self):
        e = self.engine
        lines = [f"{'Port':<6}{'LMI':<8}Last heard"]
        now = time.monotonic()
        for i in range(int(self.conf.get("ports") or 0)):
            at = e.heard.get(i)
            lines.append(f"s{i:<5}{e.kind.get(i, '-'):<8}{f'{int(now - at)} s ago' if at is not None else 'never'}")
        return "\r\n".join(lines) + "\r\n"

    def show_vcs(self):
        e = self.engine
        if not e.vc and not e.vp:
            return "No connection is set. Add them in twinax, in the device's Ports section.\r\n"
        lines = [f"{'In':<16}Out"]
        for (p, v, c), (q, w, d) in sorted(e.vc.items()):
            lines.append(f"{f'a{p} {v}/{c}':<16}a{q} {w}/{d}")
        for (p, v), (q, w) in sorted(e.vp.items()):
            lines.append(f"{f'a{p} {v}/*':<16}a{q} {w}/*")
        c = e.counts
        lines.append(f"cells in {c['in']}, switched {c['out']}, dropped {c['dropped']}, bad HEC {c['bad_hec']}")
        return "\r\n".join(lines) + "\r\n"


def _merge(ranges):
    out = []
    for lo, hi in sorted(ranges):
        if out and lo <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return out


class Client:
    """One console connection: telnet commands taken out, a line edited with backspace, echoed back."""

    def __init__(self, sock):
        self.sock, self.buf, self.iac, self.cr, self.out = sock, b"", b"", False, b""

    def feed(self, data):
        """Bytes in -> (echo bytes, [complete lines])."""
        echo, lines = b"", []
        data = self.iac + data
        self.iac = b""
        i = 0
        while i < len(data):
            b = data[i]
            if b == IAC:
                if i + 1 >= len(data):
                    self.iac = data[i:]
                    break
                cmd = data[i + 1]
                if cmd in (DO, DONT, WILL, WONT):
                    if i + 2 >= len(data):
                        self.iac = data[i:]
                        break
                    i += 3
                    continue
                if cmd == SB:
                    end = data.find(bytes([IAC, SE]), i)
                    if end < 0:
                        self.iac = data[i:]
                        break
                    i = end + 2
                    continue
                i += 2
                continue
            if b in (0, 10) and self.cr:                       # the LF or NUL a telnet client sends after a CR
                self.cr = False
                i += 1
                continue
            self.cr = b == 13
            if b in (13, 10):
                lines.append(self.buf.decode("utf-8", "replace"))
                self.buf = b""
                echo += b"\r\n"
            elif b in (8, 127):
                if self.buf:
                    self.buf = self.buf[:-1]
                    echo += b"\b \b"
            elif b == 3:                                        # Ctrl+C: the line is dropped
                self.buf = b""
                echo += b"^C\r\n"
                lines.append("")
            elif b >= 32 and len(self.buf) < MAX_LINE:
                self.buf += bytes([b])
                echo += bytes([b])
            i += 1
        return echo, lines


READY = "l6f-switch.ready"        # beside the settings file: {pid, sha of the settings this runner runs by} (l6f_swnet.tell)


def _ready(conf_path, data):
    """Says which settings this runner runs by, once it can take a reload: the agent sends SIGHUP only then, and only when
    the file differs (review of the full review's fixes, item 4b: a HUP before the handler ended a starting switch)."""
    path = os.path.join(os.path.dirname(conf_path), READY)
    try:
        with open(path + ".tmp", "w") as f:
            json.dump({"pid": os.getpid(), "sha": hashlib.sha1(data).hexdigest()}, f)
        os.replace(path + ".tmp", path)
    except OSError as err:
        print(f"l6f_swrun: its ready mark cannot be written: {err}", file=sys.stderr, flush=True)


def _carry(old, new):
    """What a reload keeps of the running engine: the ports heard from, LMI sequences and DLCIs already told, the LMI kind
    and the counters. A new engine with them empty reported every PVC inactive until the far end was heard again, and
    the routers' adjacencies dropped (review of the fixes, item 4a)."""
    for name in ("heard", "seq", "told", "kind"):
        if isinstance(getattr(old, name, None), dict) and isinstance(getattr(new, name, None), dict):
            getattr(new, name).update(getattr(old, name))
    if isinstance(getattr(old, "counts", None), dict) and isinstance(getattr(new, "counts", None), dict):
        for c, v in old.counts.items():
            if c in new.counts:
                new.counts[c] = v
    if isinstance(getattr(old, "per_pvc", None), dict) and isinstance(getattr(new, "per_pvc", None), dict):
        route = getattr(new, "route", {})
        new.per_pvc.update({k: v for k, v in old.per_pvc.items() if k in route})


OUT_MAX = 64 * 1024                  # what one console client may have waiting to be sent; past it, it is dropped


def _reload(sw, conf_path, sel):
    """SIGHUP (l6f_swnet.reload): the settings file was rewritten (a PVC or a cable changed while it runs). The new map
    and cables are taken now; on a file that cannot be read the switch keeps what it had (full review 12-06, B11)."""
    try:
        with open(conf_path, "rb") as f:
            data = f.read()
        conf = json.loads(data)
        new = Switch(conf, run=sw.run)
        if new.kind != sw.kind:
            raise ValueError(f"its kind changed ({sw.kind} -> {new.kind}): a restart takes it")
        new.open_links()
    except (OSError, ValueError, KeyError, TypeError) as err:
        print(f"l6f_swrun: its new settings were not taken: {err}", file=sys.stderr, flush=True)
        return sw
    if sw.engine is not None and new.engine is not None:
        _carry(sw.engine, new.engine)
    for p, s in sw.socks.items():
        try:
            sel.unregister(s)
        except (KeyError, ValueError):
            pass
        s.close()
    for p, s in new.socks.items():
        sel.register(s, selectors.EVENT_READ, ("link", p))
    _ready(conf_path, data)
    return new


def serve(sw, host, port, stop, conf_path=None, wake=None):
    """One select loop: cables, the console's listener and its clients. A console client never blocks the switching: its
    socket is non-blocking, what it cannot take yet waits in its own buffer (sent when it can write), and a client that
    lets more than OUT_MAX wait is dropped (full review 12-06, B17: a slow telnet held every FR frame up to 2 s)."""
    sel = selectors.DefaultSelector()
    lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    lsock.bind((host, port))
    lsock.listen(MAX_CLIENTS)
    lsock.setblocking(False)
    sel.register(lsock, selectors.EVENT_READ, ("listen", None))
    if wake is not None:
        sel.register(wake, selectors.EVENT_READ, ("wake", None))
    for p, s in sw.socks.items():
        sel.register(s, selectors.EVENT_READ, ("link", p))
    clients = {}

    def drop(c):
        try:
            sel.unregister(c.sock)
        except (KeyError, ValueError):
            pass
        clients.pop(c.sock, None)
        c.sock.close()

    def send(c, data):
        """Queue and send what it can now. -> False when the client was dropped."""
        c.out += data
        if len(c.out) > OUT_MAX:
            drop(c)
            return False
        try:
            n = c.sock.send(c.out) if c.out else 0
        except (BlockingIOError, InterruptedError):
            n = 0
        except OSError:
            drop(c)
            return False
        c.out = c.out[n:]
        sel.modify(c.sock, selectors.EVENT_READ | (selectors.EVENT_WRITE if c.out else 0), ("client", c))
        return True

    while not stop:
        for key, ev in sel.select(timeout=None):
            what, arg = key.data
            if what == "link":
                sw.frames_in(arg, key.fileobj)
            elif what == "wake":
                try:
                    while os.read(wake, 512):
                        pass
                except (BlockingIOError, InterruptedError, OSError):
                    pass
                if conf_path and RELOAD:
                    RELOAD.clear()
                    sw = _reload(sw, conf_path, sel)
            elif what == "listen":
                try:
                    conn, _ = lsock.accept()
                except OSError:
                    continue
                if len(clients) >= MAX_CLIENTS:
                    conn.close()
                    continue
                conn.setblocking(False)
                c = Client(conn)
                clients[conn] = c
                sel.register(conn, selectors.EVENT_READ, ("client", c))
                send(c, NEGOTIATE + (sw.banner() + sw.prompt()).encode())
            else:
                c = arg
                if c.sock not in clients:
                    continue
                if ev & selectors.EVENT_WRITE and not send(c, b""):
                    continue
                if not ev & selectors.EVENT_READ:
                    continue
                try:
                    data = c.sock.recv(4096)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError:
                    data = b""
                if not data:
                    drop(c)
                    continue
                echo, lines = c.feed(data)
                out = echo
                bye = False
                for line in lines:
                    try:
                        ans = sw.answer(line)
                    except Exception as err:            # a show that could not read the switch: said, never a crash
                        ans = f"% Could not read the switch: {err}\r\n"
                    if ans is None:
                        bye = True
                        break
                    out += ans.encode() + sw.prompt().encode()
                if out and not send(c, out):
                    continue
                if bye:
                    drop(c)


RELOAD = []


def main(argv):
    if len(argv) != 3:
        sys.exit("usage: l6f_swrun.py <settings file> <listen address> <listen port>")
    try:
        with open(argv[0], "rb") as f:
            data = f.read()
        conf = json.loads(data)
        if conf.get("kind") not in KIND_WORDS:
            raise ValueError(f"unknown kind {conf.get('kind')!r}")
        sw = Switch(conf)
        sw.open_links()
    except (OSError, ValueError, KeyError, TypeError) as err:
        sys.exit(f"l6f_swrun: the switch cannot start: {err}")
    stop = []
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    r, w = os.pipe()                                     # a SIGHUP wakes the select (it is retried after a handler)
    os.set_blocking(r, False)
    os.set_blocking(w, False)
    signal.set_wakeup_fd(w)
    signal.signal(signal.SIGHUP, lambda *a: RELOAD.append(1))
    _ready(argv[0], data)                                # only now may the agent send SIGHUP (item 4b)
    try:
        serve(sw, argv[1], int(argv[2]), stop, conf_path=argv[0], wake=r)
    except OSError as err:
        sys.exit(f"l6f_swrun: its console port {argv[2]} cannot be opened: {err}")


if __name__ == "__main__":
    main(sys.argv[1:])

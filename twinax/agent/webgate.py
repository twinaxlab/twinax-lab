"""The way to a device's web page, on the machine that runs the device. The server's own part of it (web.py) uses the first
half for the devices that run beside it; the second half (Gate) does the same on another machine of the cluster, asked by
the server over the paired listener (server certificate only):

    POST /web       {lab, node, tries, address?, iface?, host_ips?, outside_ips?}  -> {"way": {...}} or why there is none
    POST /web/dial  {lab, node, way}                                 -> the connection becomes the page's byte stream

A page is reached from a network namespace of its own, joined to the device's network (evpgw-...) or to its first port that
is connected to nothing (evpmg-..., with an address by DHCP): lab routes never enter the machine's own table, and nothing is
changed on the device. Python 3.10+ stdlib only.
"""
import contextlib, ctypes, ipaddress, logging, os, re, shutil, signal, socket, ssl, struct, subprocess, threading, time, zlib

import display, linkend, tlspipe, twinaxnames
import net as netmod

log = logging.getLogger("twinax-agent")
CLONE_NEWNET = 0x40000000
libc = ctypes.CDLL("libc.so.6", use_errno=True)
IDLE_S = 600                  # a way nothing uses is taken down after this long
SPARE = (254, 253, 250, 249, 248)          # the last number of the address the namespace takes on the device's network


# ---------------------------------------------------------------- the pieces, for the server's own devices too
def in_ns(ns, fn):
    """Run fn() in a short-lived thread that has entered network namespace ns. Sockets it creates stay there."""
    box = {}
    def work():
        try:
            fd = os.open(ns if ns.startswith("/") else f"/run/netns/{ns}", os.O_RDONLY)
            try:
                if libc.setns(fd, CLONE_NEWNET) != 0:
                    raise OSError(ctypes.get_errno(), "setns failed")
            finally:
                os.close(fd)
            box["v"] = fn()
        except Exception as e:
            box["e"] = e
    t = threading.Thread(target=work); t.start(); t.join()
    if "e" in box:
        raise box["e"]
    return box.get("v")


def arp_free(ns, dev, ip):
    """True if nobody on the network answers an ARP probe for ip (sent with sender 0.0.0.0, so it claims nothing)."""
    def probe_():
        s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806))
        try:
            s.bind((dev, 0))
            mac = s.getsockname()[4]
            frame = b"\xff" * 6 + mac + b"\x08\x06" + struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1) + mac + bytes(4) + bytes(6) + socket.inet_aton(ip)
            s.send(frame)
            end = time.time() + 0.7
            while time.time() < end:
                s.settimeout(0.2)
                try:
                    f = s.recv(128)
                except TimeoutError:
                    continue
                if f[12:14] == b"\x08\x06" and f[20:22] == b"\x00\x02" and f[28:32] == socket.inet_aton(ip):
                    return False
            return True
        finally:
            s.close()
    return in_ns(ns, probe_)


def device_tls():
    """TLS toward a device: its certificate is its own (self-signed, never checked), and an old device's old TLS works."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    try:
        ctx.minimum_version = ssl.TLSVersion.TLSv1
        ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
    except (ValueError, ssl.SSLError):
        pass
    return ctx


def probe(ns, addr, tries):
    """First (port, scheme) on which addr gives a working web connection, seen from namespace ns."""
    def answers(p, sch):
        s = socket.create_connection((addr, p), timeout=2)
        try:
            if sch == "https":                   # an open port that cannot finish a TLS handshake is no use to a browser
                device_tls().wrap_socket(s, server_hostname=None).close()
        finally:
            s.close()
    for p, sch in tries:
        try:
            in_ns(ns, lambda: answers(p, sch))
            return (addr, p), sch
        except (OSError, ssl.SSLError):
            continue
    return None, None


def silence(ns, addr, run):
    """Why nothing answered: "nobody" (no device at that address), "pings" (it is there, without a web page) or "drops"."""
    there = "lladdr" in run("ip", "netns", "exec", ns, "ip", "neigh", "show", addr, check=False)
    pings = subprocess.run(["ip", "netns", "exec", ns, "ping", "-c", "1", "-W", "1", addr], capture_output=True).returncode == 0
    return "nobody" if not there else "pings" if pings else "drops"


def gateway_names(bridge):
    return "evpgw-" + bridge, "eg" + format(zlib.crc32(bridge.encode()) & 0xFFFFFF, "06x")


def gateway_join(bridge, run):
    """A namespace with one card (gw0) on this bridge -> {"ns", "host", "addrs"}. A failure leaves nothing."""
    ns, host = gateway_names(bridge)
    undo = lambda: [run(*c, check=False) for c in (("ip", "netns", "del", ns), ("ip", "link", "del", host))]
    undo()
    try:
        run("ip", "netns", "add", ns)
        run("ip", "link", "add", host, "type", "veth", "peer", "name", "gw0", "netns", ns)
        run("ip", "link", "set", host, "master", bridge)
        run("ip", "link", "set", host, "up")
        run("ip", "netns", "exec", ns, "ip", "link", "set", "lo", "up")
        run("ip", "netns", "exec", ns, "ip", "link", "set", "gw0", "up")
    except Exception:
        undo()
        raise
    return {"ns": ns, "host": host, "addrs": set()}


def gateway_address(g, node_ip, override, known, run):
    """The namespace has an address that can talk to node_ip: the one the user set for the network, else a spare one of its
    /24 (never one of `known`). False when none is free."""
    ns, prefix = g["ns"], node_ip.rsplit(".", 1)[0]
    if override:
        if override.split("/")[0] not in g["addrs"]:
            run("ip", "netns", "exec", ns, "ip", "addr", "replace", override, "dev", "gw0")
            g["addrs"].add(override.split("/")[0])
        return True
    if any(a.rsplit(".", 1)[0] == prefix for a in g["addrs"]):
        return True
    for last in SPARE:
        cand = f"{prefix}.{last}"
        if cand == node_ip or cand in known or not arp_free(ns, "gw0", cand):
            continue
        run("ip", "netns", "exec", ns, "ip", "addr", "add", cand + "/24", "dev", "gw0")
        g["addrs"].add(cand)
        return True
    return False


def mgmt_names(dev):
    h = format(zlib.crc32(dev.encode()) & 0xFFFFFF, "06x")
    return {"ns": "evpmg-" + h, "br": "evm" + h, "host": "evh" + h, "ip": None}


def mgmt_make(dev, leases, pid, run):
    """Join `dev` (the tap of a port connected to nothing) on a private bridge that hands out one address by DHCP, with no
    gateway and no DNS -> mgmt_names + the two files. A failure leaves nothing."""
    m = {**mgmt_names(dev), "leases": leases, "pid": pid}
    net, ns, br, host = f"100.127.{(zlib.crc32(dev.encode()) >> 8) % 250 + 1}", m["ns"], m["br"], m["host"]
    undo = lambda: [run(*c, check=False) for c in (("ip", "link", "del", host), ("ip", "link", "del", br), ("ip", "netns", "del", ns))]
    undo()                                           # a link half made by an earlier try (review ar16, item 2)
    try:
        for cmd in (("ip", "link", "add", br, "type", "bridge"), ("ip", "link", "set", br, "up"), ("ip", "link", "set", dev, "master", br),
                    ("ip", "netns", "add", ns), ("ip", "link", "add", host, "type", "veth", "peer", "name", "gw0", "netns", ns),
                    ("ip", "link", "set", host, "master", br), ("ip", "link", "set", host, "up"),
                    ("ip", "netns", "exec", ns, "ip", "link", "set", "lo", "up"),
                    ("ip", "netns", "exec", ns, "ip", "addr", "add", net + ".1/24", "dev", "gw0"),
                    ("ip", "netns", "exec", ns, "ip", "link", "set", "gw0", "up")):
            run(*cmd)
            if cmd[:3] == ("ip", "link", "add"):         # the host's IPv6 off on this bridge and veth end, before they are up
                linkend.no_ipv6(cmd[3])
        # an earlier lease file is kept: after a service restart dnsmasq takes the lease back (review ar16, item 3)
        run("ip", "netns", "exec", ns, "dnsmasq", "--conf-file=/dev/null", "--port=0", "--interface=gw0", "--bind-interfaces",
            f"--dhcp-range={net}.10,{net}.20,255.255.255.0,1h", "--dhcp-option=3", "--dhcp-option=6",
            f"--dhcp-leasefile={leases}", f"--pid-file={pid}")
    except Exception:
        undo()
        raise
    return m


def mgmt_lease(m, wait_s):
    """The address the device took on its management link, within wait_s; None when it took none."""
    end = time.time() + wait_s
    while time.time() < end:
        try:
            rows = [r.split() for r in open(m["leases"]).read().splitlines()]
        except OSError:
            rows = []
        ip = next((r[2] for r in rows if len(r) >= 3 and r[0].isdigit() and (r[0] == "0" or int(r[0]) > time.time())), None)
        if ip:                                    # a lease still valid (one kept from before a restart may have run out)
            return ip
        time.sleep(1)
    return None


# A24 (12-21): a switch forwards its neighbours' ARP out of its other ports, and each copy was taken for the switch's own
# address. The sender's own port hears it first; the same sender heard on another interface within FORWARD_S is a copy.
ARP_WATCH = ["tcpdump", "-l", "-n", "-t", "-i", "any", "-Q", "in", "arp"]
ANY_ARP = re.compile(r"^(\S+)\s+\S+\s+ARP, (?:Request who-has .* tell (\d+\.\d+\.\d+\.\d+)|Reply (\d+\.\d+\.\d+\.\d+) is-at)")
TAP = re.compile(r"nt\d+_\d+|nt[0-9a-f]{12}")
FORWARD_S = 1.0


def arp_said(line, heard, t):
    """(tap, address) when this line of the ARP watch is a device speaking on its own port, else None. `heard` is the
    watch's memory: {sender: (the interface it was first heard on, when)}."""
    m = ANY_ARP.match(line)                      # every interface: a sender from outside (a cloud's own NIC) is heard there first
    if not m:
        return None
    ip, dev = m.group(2) or m.group(3), m.group(1)
    was = heard.get(ip)
    if was and was[0] != dev and t - was[1] < FORWARD_S:
        return None                                                      # a forwarded copy: never this port's own address
    heard[ip] = (dev, t)
    if not TAP.fullmatch(dev) or ip.startswith(("0.", "169.254.", "127.", "100.127.")):      # 100.127/16: management links
        return None
    return dev, ip


# ---------------------------------------------------------------- on another machine of the cluster
class Refused(ValueError):
    def __init__(self, msg, code=409):
        super().__init__(msg)
        self.code = code


def _run(*cmd, check=True, timeout=30):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        if check:
            raise Refused(f"{cmd[0]} could not be run on that machine: {e}", 503)
        return ""
    if check and p.returncode != 0:
        raise Refused(f"{' '.join(cmd)}: {p.stderr.strip() or p.stdout.strip()}", 503)
    return p.stdout


def _ipv4(v):
    a = ipaddress.IPv4Address(str(v))
    if a.is_loopback or a.is_multicast or a.is_unspecified or a.is_reserved:
        raise ValueError(f"{v} is not a device's address")
    return str(a)


def request(body):
    """{lab, node, tries, address, iface, host_ips, outside_ips} of an ask, checked; Refused otherwise."""
    try:
        r = display.request({"lab": body.get("lab"), "node": body.get("node")})
        tries = [(int(p), str(s)) for p, s in body.get("tries") or []][:8]
        if not all(0 < p < 65536 and s in ("http", "https") for p, s in tries):
            raise ValueError("bad port")
        ips = {int(v): str(ipaddress.IPv4Interface(str(a))) for v, a in (body.get("host_ips") or {}).items()}
        out = {str(v): str(ipaddress.IPv4Interface(str(a))) for v, a in (body.get("outside_ips") or {}).items()}
        return {"lab": r["lab"], "node": r["node"], "tries": tries, "address": _ipv4(body["address"]) if body.get("address") else None,
                "iface": int(body["iface"]) if body.get("iface") is not None else None, "host_ips": ips, "outside_ips": out}
    except (ValueError, TypeError, KeyError, AttributeError) as e:
        raise Refused(f"bad request: {e}", 400)


class Gate:
    """The ways this machine keeps open, and the addresses its devices said they have. One lock: two asks at once make one
    way, and none is taken down while another is being made."""
    WAIT_S = 25

    def __init__(self, launcher, run=_run, lease_dir="/var/lib/misc", run_dir="/run", clock=time.monotonic):
        self.launcher, self.run, self.lease_dir, self.run_dir, self.clock = launcher, run, lease_dir, run_dir, clock
        self.lock = threading.RLock()
        self.gateways, self.mgmts, self.heard, self.seen = {}, {}, {}, {}     # seen: tap -> address
        self.proc = None

    # ---- the device here
    def ports(self, lab, node):
        """[(iface, tap, the bridge it is on or "", what it is connected to: a network's number, a cloud's tag, None)] of a
        device this machine runs."""
        k = (str(lab), int(node))
        with self.launcher.lock:
            st, e = self.launcher.states.get(k), (getattr(self.launcher, "want", None) or {}).get(k)
        if not e or not st or st.get("state") not in ("starting", "running"):
            raise Refused("that device is not running on this machine")
        e, net = self.launcher.entry(k, e), self.launcher.net
        have = net.links()
        return e, [(int(p["iface"]), t, net.master_of(t), p.get("net_vni") or p.get("outside")) for p in e.get("ports") or []
                   for t in [netmod.port_tap(e, p["iface"])] if t in have]

    def addrs(self, lab, node):
        """{iface: address} the device said on its own cabled ports (for the report)."""
        try:
            return {str(i): self.seen[t] for i, t, _, to in self.ports(lab, node)[1] if to and t in self.seen}
        except Refused:
            return {}

    # ---- the ways
    def _gateway(self, bridge, node_ip, override):
        with self.lock:
            g = self.gateways.get(bridge)
            if not g or not os.path.exists(f"/run/netns/{g['ns']}"):
                g = self.gateways[bridge] = {**gateway_join(bridge, self.run), "busy": 0}
            g["last"] = self.clock()
            if not gateway_address(g, node_ip, override, set(self.seen.values()), self.run):
                raise Refused("no spare address found on that network; set one for it in Device web access")
            return g

    def _mgmt(self, tap, wait_s):
        with self.lock:
            m = self.mgmts.get(tap)
            if m and not self._held(tap, m):
                self._drop_mgmt(tap)
                m = None
            if not m:
                h = mgmt_names(tap)["br"]
                m = self.mgmts[tap] = {**mgmt_make(tap, os.path.join(self.lease_dir, f"dnsmasq.twinax-{h}.leases"),
                                                   os.path.join(self.run_dir, f"dnsmasq.twinax-{h}.pid"), self.run), "busy": 0}
            m["last"] = self.clock()
        m["ip"] = m["ip"] or mgmt_lease(m, wait_s)
        return m

    def _held(self, tap, m):
        """True while the port is on its management link. A rewire takes every port with no cable off its bridge: put back
        while the lab still has it connected to nothing."""
        net = self.launcher.net
        if tap not in net.links():
            return False
        if not net.master_of(tap) and not self._cabled(tap):
            self.run("ip", "link", "set", "dev", tap, "master", m["br"], check=False)
        return net.master_of(tap) == m["br"]

    def _cabled(self, tap):
        with self.launcher.lock:
            want = list((getattr(self.launcher, "want", None) or {}).items())
        return any((p.get("net_vni") or p.get("outside")) and netmod.port_tap(self.launcher.entry(k, e), p["iface"]) == tap for k, e in want for p in e.get("ports") or [])

    def _drop_mgmt(self, tap):
        m = self.mgmts.pop(tap, None)
        if m:
            _mgmt_end(m, self.run)
            if tap not in self.launcher.net.links():     # its device stopped: its lease goes too
                with contextlib.suppress(OSError):
                    os.remove(m["leases"])

    def find(self, req):
        """The answer to an ask: the first page that answers, on the device's networks first, then on its first free port."""
        e, ports = self.ports(req["lab"], req["node"])
        cabled = [p for p in ports if p[3] and p[2]]
        ifs = [p for p in cabled if p[1] in self.seen]
        if req["address"]:
            pick = [p for p in cabled if p[0] == req["iface"]] if req["iface"] is not None else \
                [p for p in ifs if self.seen[p[1]] == req["address"]] or ifs or cabled
            cands = [(req["address"], p) for p in pick[:1]]
        else:
            cands = [(self.seen[p[1]], p) for p in sorted(ifs, key=lambda p: (p[0] != req["iface"], p[0]))]
        fail = refused = None
        for addr, (iface, _, bridge, to) in cands:
            ip = req["host_ips"].get(to) or req["outside_ips"].get(to)      # set by the user, per network of the lab or cloud
            try:
                g = self._gateway(bridge, addr, ip)
            except Refused as why:                            # this network cannot be joined: its other ones are tried
                refused = refused or why
                continue
            target, scheme = probe(g["ns"], addr, req["tries"])
            if target:
                return {"way": {"iface": iface, "address": addr, "port": target[1], "scheme": scheme, "mgmt": False, "host_ip": ip}}
            fail = fail or (g["ns"], addr, iface, False)
        free = [p for p in ports if not p[3]]
        if not req["address"] and e.get("type") == "qemu" and free:       # the others never ask for DHCP on their own
            iface, tap = free[0][:2]
            m = self._mgmt(tap, self.WAIT_S)
            if m["ip"]:
                target, scheme = probe(m["ns"], m["ip"], req["tries"])
                if target:
                    return {"way": {"iface": iface, "address": m["ip"], "port": target[1], "scheme": scheme, "mgmt": True, "host_ip": None}}
                fail = fail or (m["ns"], m["ip"], iface, True)
        if refused and not fail:
            raise refused
        if fail:
            return {"address": fail[1], "iface": fail[2], "mgmt": fail[3], "silence": silence(fail[0], fail[1], self.run)}
        return {"address": None}

    def dial(self, req, way):
        """A connection to the page by the way an ask gave: made again here if it was taken down meanwhile. -> (socket, the
        way's record, busy until `done` is called with it)."""
        try:
            addr, port, iface, tls = _ipv4(way["address"]), int(way["port"]), int(way["iface"]), way["scheme"] == "https"
            host_ip = str(ipaddress.IPv4Interface(way["host_ip"])) if way.get("host_ip") else None
            if not 0 < port < 65536:
                raise ValueError("bad port")
        except (KeyError, TypeError, ValueError) as e:
            raise Refused(f"bad request: {e}", 400)
        p = next((p for p in self.ports(req["lab"], req["node"])[1] if p[0] == iface), None)
        if p is None or bool(way.get("mgmt")) == bool(p[3]) or not (way.get("mgmt") or p[2]):
            raise Refused("that port of the device is no longer connected as it was: open its page again")
        with self.lock:
            g = self._mgmt(p[1], 0) if way.get("mgmt") else self._gateway(p[2], addr, host_ip)
            g["busy"] += 1
        s = None
        try:
            s = in_ns(g["ns"], lambda: socket.create_connection((addr, port), timeout=8))
            if tls:
                s = device_tls().wrap_socket(s, server_hostname=None)
            return s, g
        except (OSError, ValueError) as e:
            if s is not None:
                s.close()
            self.done(g)
            raise Refused(f"the device's page does not answer: {e}", 503)

    def done(self, g):
        with self.lock:
            g["busy"], g["last"] = g["busy"] - 1, self.clock()

    # ---- keeping it tidy
    def tick(self):
        """Every few seconds: the ARP watch lives while a device runs here; what is no longer used or connected goes."""
        with self.launcher.lock:
            on = any(s.get("state") in ("starting", "running") for s in self.launcher.states.values())
        if on and (self.proc is None or self.proc.poll() is not None) and shutil.which("tcpdump"):
            self.proc = subprocess.Popen(ARP_WATCH, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            threading.Thread(target=self._listen, args=(self.proc,), daemon=True, name="arp-watch").start()
        elif not on:
            self.stop_watch()
        now, links = time.time(), self.launcher.net.links()
        for ip, (_, t) in list(self.heard.items()):
            if now - t > FORWARD_S:
                self.heard.pop(ip, None)
        for tap in [t for t in list(self.seen) if t not in links]:
            self.seen.pop(tap, None)
        with self.lock:
            old = lambda w: not w["busy"] and self.clock() - w["last"] > IDLE_S
            for br in [b for b, g in self.gateways.items() if b not in links or old(g)]:
                g = self.gateways.pop(br)
                self.run("ip", "link", "del", g["host"], check=False)
                self.run("ip", "netns", "del", g["ns"], check=False)
            for tap in [t for t, m in self.mgmts.items() if old(m) or not self._held(t, m)]:
                self._drop_mgmt(tap)

    def _listen(self, proc):
        for line in proc.stdout:
            said = arp_said(line, self.heard, time.time())
            if said:
                self.seen[said[0]] = said[1]
        proc.wait()

    def stop_watch(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()

    def run_forever(self, every=5.0):
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("the ways to the devices' web pages were not looked after")
            time.sleep(every)

    # ---- the listener's routes
    def routes(self, master_cn):
        def ask(body, cn):
            if cn != master_cn:
                return 403, {"error": "only the master may do this"}
            try:
                return 200, self.find(request(body))
            except Refused as e:
                return e.code, {"error": str(e)}

        def dial(body, cn, h):
            if cn != master_cn:
                return h._reply(403, {"error": "only the master may do this"})
            try:
                far, g = self.dial(request(body), body.get("way") or {})
            except Refused as e:
                return h._reply(e.code, {"error": str(e)})
            try:
                h.send_response(200)
                h.send_header("Content-Type", "application/octet-stream")
                h.send_header("Connection", "close")
                h.end_headers()
                h.wfile.flush()
                h.close_connection = True
                for s in (h.connection, far):
                    with contextlib.suppress(OSError):
                        s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                tlspipe.pump(h.connection, far)              # the server ends an idle one (its own RELAY_IDLE_S)
            except (OSError, ValueError):
                pass
            finally:
                for end in (lambda: h.connection.shutdown(socket.SHUT_RDWR), far.close):
                    with contextlib.suppress(OSError):
                        end()
                self.done(g)
        dial.stream = True
        return {("POST", "/web"): ask, ("POST", "/web/dial"): dial}


def _mgmt_end(m, run):
    with contextlib.suppress(OSError, ValueError):
        os.kill(int(open(m["pid"]).read()), signal.SIGTERM)
    for cmd in (("ip", "link", "del", m["host"]), ("ip", "link", "del", m["br"]), ("ip", "netns", "del", m["ns"])):
        run(*cmd, check=False)


def clean(run=_run, run_dir="/run"):
    """What an earlier run of this agent left (it was killed, or the package goes): its ways, never a device's own."""
    for d in os.listdir("/sys/class/net"):
        if re.fullmatch(r"ev[mh][0-9a-f]{6}|eg[0-9a-f]{6}", d):
            run("ip", "link", "del", d, check=False)
    for ns in run("ip", "netns", "list", check=False).split():
        if ns.startswith("evpmg-"):
            _mgmt_end({"ns": ns, "br": "evm" + ns[6:], "host": "evh" + ns[6:], "pid": os.path.join(run_dir, f"dnsmasq.twinax-evm{ns[6:]}.pid")}, run)
        elif ns.startswith("evpgw-"):
            run("ip", "netns", "del", ns, check=False)

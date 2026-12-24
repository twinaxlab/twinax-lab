"""Node web endpoints: address discovery, gateway namespace, relays, browser container.

Every node gets a stable web endpoint on the server, console port + 10000, the way a node has a console port.
The server learns each node's address by listening for its ARP on the lab bridge, joins that network from a
separate network namespace (so lab routes never enter the server's own routing table), and relays the port.
"""
import contextlib, ctypes, ipaddress, json, os, re, select, shutil, signal, socket, ssl, struct, subprocess, sys, threading, time, zlib

import core, durable, labstore, twinaxnames, linkend, tlspipe
from core import Fail, EXTRA_ROUTES, TICKS, run, eve, need_lab, lab_uuid, lab_nodes, lab_paths, console_port_of, exists

WEBDIR = core.DATA + "/web"
os.makedirs(WEBDIR, exist_ok=True)
CLONE_NEWNET = 0x40000000
libc = ctypes.CDLL("libc.so.6", use_errno=True)

found = {}        # tap name -> {"ip": str, "seen": float}        addresses learned from ARP
relays = {}       # port -> dict(sock, ns, target, scheme, tenant, node, lab_id, last)
gateways = {}     # bridge name -> {"ns": str, "addrs": set of "a.b.c.d"}
lock = threading.Lock()


# ---------------------------------------------------------------- which devices run, and their taps
def running_devices(tenant, lab_id):
    """{node id (str): where it runs} of this lab's devices that run now: "twinax" = this server's own agent (its taps are
    here: nt<lab8><node><n>, or the older nt<node>_<n>), "member" = another machine's agent. Every device runs through an
    agent."""
    out = {}
    ctl = getattr(sys.modules.get("cluster"), "CTL", None)
    try:
        here = set(ctl.running_on_host(lab_id)) if ctl else set()
        for n in (ctl.running_remote(lab_id) if ctl else ()):
            out.setdefault(str(int(n)), "twinax" if int(n) in here else "member")
    except Exception:
        pass                                     # the members' reports could not be read: what runs here still counts
    return out


def lab_bridges(lab_id, nid):
    """{port: the bridge twinax's builder puts that port on here} (twinaxnames.bridge of the network's VNI), from the lab file."""
    import clusterspec, engine, unl
    try:
        rel = lab_paths([lab_id]).get(lab_id)
        view = unl.view(engine.get(core.LABS + rel).tree)
        ifs = (view["nodes"].get(int(nid)) or {}).get("interfaces") or {}
        return {int(i): twinaxnames.bridge(clusterspec.vni(lab_id, v["network_id"])) for i, v in ifs.items() if (v or {}).get("network_id")}
    except Exception:
        return {}


def tap_of(builder, tenant, lab_id, node, iface):
    """The interface of a port of a device this server's agent runs (core.twinax_taps: the name with the lab in it, else
    the older one); None for a member's device: its taps are not here."""
    if builder != "twinax":
        return None
    names = core.twinax_taps(lab_id, node, iface)
    return next((d for d in names if exists(d)), names[-1])


def port_of(builder, tenant, lab_id, node, name, bridges=None):
    """The port number when `name` is one of this device's interfaces, else None. Only for a device this machine's own
    agent runs ("twinax" in running_devices: never one on a member, whose number another lab's device here may share), and
    only on that lab's own bridge (`bridges` = lab_bridges): the older name nt<node>_<port> carries no lab. A port on no
    bridge (connected to nothing) counts with the name that has the lab."""
    if builder != "twinax":
        return None
    p = core.parse_twinax_tap(name)
    if not p or p[1] != int(node) or p[0] not in (None, str(lab_id)[:8].lower()):
        return None
    mine = (bridges if bridges is not None else lab_bridges(lab_id, node)).get(p[2])
    master = core.master_of(name)
    if master and not master.startswith("evm"):     # evm: its own management link (mgmt_link): still connected to nothing
        return p[2] if master == mine else None
    return p[2] if p[0] and not mine else None


# ---------------------------------------------------------------- what else joins a network
AGENT_HELD = {}    # an agent's bridge this server holds -> (lab uuid, network id, lab path, tenant)


def agent_net_bridge(lab_id, net_id):
    import clusterspec
    return twinaxnames.bridge(clusterspec.vni(lab_id, int(net_id)))


def node_nets(lab, nid):
    """The lab's network ids this device's ports are on."""
    import engine, unl
    try:
        view = unl.view(engine.get(core.LABS + lab).tree)
        return sorted({(i or {}).get("network_id") for i in ((view["nodes"].get(int(nid)) or {}).get("interfaces") or {}).values()} - {None, 0})
    except Exception:
        return []


def hold_agent_nets(lab, tenant, lab_id, nets, why):
    """The agent's way of uncable: these networks of the lab are sent without their two-port mark while `why` uses them,
    so this server's agent keeps both ports on the network's bridge instead of tap to tap, where a gateway or the lab
    browser joined in the bridge saw nothing (second pass 12-08, P-19). Waits until the agent applied it. -> the bridges
    held. Never raises."""
    import clusterspec
    held = []
    try:
        for n in sorted({int(n) for n in nets if n}):
            clusterspec.hold_net(lab_id, n, why)
            br = agent_net_bridge(lab_id, n)
            AGENT_HELD[br] = (str(lab_id), n, lab, tenant)
            held.append(br)
        if held:
            _refresh_agents(lab, tenant)
    except Exception:
        import logging
        logging.exception("the networks of lab %s were not held on their bridges for %s", lab_id, why)
    return held


def _refresh_agents(lab, tenant):
    import engine, live, placement
    live.refresh_cluster(engine.get(core.LABS + lab), tenant)
    cl = live._cluster()
    host = placement.host_agent(cl.CTL.store.all()) if cl else None
    if host:
        cl.CTL.applied(host["id"])


def unhold(lab, tenant, bridges, why):
    """`why` lets go of these bridges; each that nothing else holds becomes a cable again (if its network still is one):
    its lab's agents get the network back with its two-port mark."""
    import clusterspec
    again = set()
    for b in bridges:
        a = AGENT_HELD.get(b)
        if a:
            clusterspec.release_net(a[0], a[1], why)
            if (a[0], a[1]) not in clusterspec.HELD:
                AGENT_HELD.pop(b, None)
                again.add((a[2], a[3]))
    for lab_, tenant_ in again:                     # its network may be a cable again, in place
        try:
            import engine, live
            live.refresh_cluster(engine.get(core.LABS + lab_), tenant_)
        except Exception:
            pass


# ---------------------------------------------------------------- namespaces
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
    def probe():
        s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806))
        try:
            s.bind((dev, 0))
            mac = s.getsockname()[4]
            frame = b"\xff" * 6 + mac + b"\x08\x06" + struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1) + mac + bytes(4) + bytes(6) + socket.inet_aton(ip)
            s.send(frame)
            end = time.time() + 0.7
            while time.time() < end:
                r, _, _ = select.select([s], [], [], 0.2)
                if r:
                    f = s.recv(128)
                    if f[12:14] == b"\x08\x06" and f[20:22] == b"\x00\x02" and f[28:32] == socket.inet_aton(ip):
                        return False
            return True
        finally:
            s.close()
    return in_ns(ns, probe)


def gateway(bridge, node_ip, override=None, lab=None, tenant=None):
    """Make sure the gateway namespace for this bridge has an address that can talk to node_ip. Returns the namespace.
    `lab`, `tenant`: whose network it joins (kept with the gateway: its drop lets the bridge become a cable again)."""
    ns = "evpgw-" + bridge
    with lock:
        g = gateways.get(bridge)
        if not g or not os.path.exists(f"/run/netns/{ns}"):
            run("ip", "netns", "del", ns, check=False)
            host = "eg" + format(zlib.crc32(bridge.encode()) & 0xFFFFFF, "06x")
            run("ip", "link", "del", host, check=False)
            run("ip", "netns", "add", ns)
            run("ip", "link", "add", host, "type", "veth", "peer", "name", "gw0", "netns", ns)
            run("ip", "link", "set", host, "master", bridge)
            run("ip", "link", "set", host, "up")
            run("ip", "netns", "exec", ns, "ip", "link", "set", "lo", "up")
            run("ip", "netns", "exec", ns, "ip", "link", "set", "gw0", "up")
            g = gateways[bridge] = {"ns": ns, "host": host, "addrs": set(), "lab": (lab, tenant)}
        g["last"] = time.time()
        prefix = node_ip.rsplit(".", 1)[0]
        if override:
            if override.split("/")[0] not in g["addrs"]:
                run("ip", "netns", "exec", ns, "ip", "addr", "replace", override, "dev", "gw0")
                g["addrs"].add(override.split("/")[0])
            return ns
        if any(a.rsplit(".", 1)[0] == prefix for a in g["addrs"]):
            return ns
        known = {v["ip"] for v in found.values()}
        for last in (254, 253, 250, 249, 248):
            cand = f"{prefix}.{last}"
            if cand == node_ip or cand in known or not arp_free(ns, "gw0", cand):
                continue
            run("ip", "netns", "exec", ns, "ip", "addr", "add", cand + "/24", "dev", "gw0")
            g["addrs"].add(cand)
            return ns
        raise Fail(409, "no spare address found on that network; set one for it in Device web access")


GATEWAY_IDLE_S = 600          # a gateway no relay uses is taken down after this long: its network can be a cable again


def gateway_drop(bridge):
    g = gateways.pop(bridge, None)
    if g:
        run("ip", "link", "del", g["host"], check=False)
        run("ip", "netns", "del", g["ns"], check=False)
        unhold(*(g.get("lab") or (None, None)), [bridge], "web gateway")


# ---------------------------------------------------------------- discovery
# One capture for the whole server: ARP arriving on any device interface. "Arriving" on a device's tap means the device
# sent it, so the sender address in it is that device's own (the interface name is the only reliable way to tell which
# device spoke).
ARP_LINE = re.compile(r"^(nt\d+_\d+|nt[0-9a-f]{12})\s+\S+\s+ARP, (?:Request who-has .* tell (\d+\.\d+\.\d+\.\d+)|Reply (\d+\.\d+\.\d+\.\d+) is-at)")
sniffer = {"proc": None}
FOUND_FILE = WEBDIR + "/found.json"
saved = {"dirty": False}
try:                                   # addresses learned before a restart; kept only for interfaces that still exist
    found.update({d: v for d, v in json.load(open(FOUND_FILE)).items() if exists(d)})
except (OSError, ValueError):
    pass


# A24 (12-21): a switch forwards its neighbours' ARP out of its other ports, and each copy was taken for the switch's own
# address. The sender's own port hears it first; the same sender heard on another interface within FORWARD_S is a copy.
ANY_ARP = re.compile(r"^(\S+)\s+\S+\s+ARP, (?:Request who-has .* tell (\d+\.\d+\.\d+\.\d+)|Reply (\d+\.\d+\.\d+\.\d+) is-at)")
FORWARD_S = 1.0
heard = {}                    # sender address -> (the interface it was first heard on, when)


def sniff(proc):
    for line in proc.stdout:
        m = ANY_ARP.match(line)                  # every interface: a sender from outside (a cloud's own NIC) is heard there first
        if not m:
            continue
        ip, dev, t = m.group(2) or m.group(3), m.group(1), time.time()
        was = heard.get(ip)
        if was and was[0] != dev and t - was[1] < FORWARD_S:
            continue                                                     # a forwarded copy: never this port's own address
        heard[ip] = (dev, t)
        if ARP_LINE.match(line) and not ip.startswith(("0.", "169.254.", "127.", "100.127.")):   # 100.127/16: twinax management links
            if (found.get(dev) or {}).get("ip") != ip:
                saved["dirty"] = True
            found[dev] = {"ip": ip, "seen": t}


def stop_watch():
    """At the service's stop (twinax.py's SIGTERM handler): the ARP watch ends with it, and tick starts no new one (LF-11)."""
    sniffer["stopping"] = True
    p = sniffer.get("proc")
    if p is not None and p.poll() is None:
        p.terminate()
        p.wait(2)


def tick():
    """Every 5 s: keep the capture alive and tidy up after stopped nodes and removed networks."""
    if (sniffer["proc"] is None or sniffer["proc"].poll() is not None) and shutil.which("tcpdump") \
            and not sniffer.get("stopping"):         # absent: no address learning, no crash every 5 s; never one started during a stop
        p = subprocess.Popen(["tcpdump", "-l", "-n", "-t", "-i", "any", "-Q", "in", "arp"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        sniffer["proc"] = p
        threading.Thread(target=sniff, args=(p,), daemon=True).start()
    used = {r["ns"] for r in relays.values()}
    for br in [b for b, g in gateways.items() if not exists(b) or (g["ns"] not in used and time.time() - g.get("last", 0) > GATEWAY_IDLE_S)]:
        gateway_drop(br)
    with mgmt_lock:
        for dev, m in list(mgmts.items()):      # node stopped, or the user connected that interface in the lab
            if not mgmt_held(dev, m):
                mgmt_drop(dev)
    if saved["dirty"]:
        saved["dirty"] = False
        with open(FOUND_FILE + ".tmp", "w") as f:
            json.dump(found, f)
        os.replace(FOUND_FILE + ".tmp", FOUND_FILE)
    for ip, (_, t) in list(heard.items()):     # only the last second matters
        if time.time() - t > FORWARD_S:
            heard.pop(ip, None)
    for dev in list(found):        # forget addresses of interfaces that are gone (a tap goes with its device: its agent removes it)
        if not exists(dev):
            found.pop(dev, None)
            saved["dirty"] = True
    browser_tick()
    up = {}                                       # one look per lab and tick, however many relays it has
    for port, r in list(relays.items()):
        if r.get("browser"):
            continue
        k = (str(r["tenant"]), r["lab_id"])
        if k not in up:
            up[k] = running_devices(*k)
        if str(r["node"]) not in up[k] or time.time() - r["last"] > 12 * 3600:
            relay_close(port)


for stale in [d for d in os.listdir("/sys/class/net") if re.fullmatch(r"ev[mh][0-9a-f]{6}", d)]:   # a link half made (review ar16)
    run("ip", "link", "del", stale, check=False)
for stale in run("ip", "netns", "list", check=False).split():        # left over from a previous run of the service
    if stale.startswith("evpmg-"):
        h = stale[6:]
        for cmd in (("ip", "link", "del", "evh" + h), ("ip", "link", "del", "evm" + h), ("ip", "netns", "del", stale)):
            run(*cmd, check=False)
        try:
            os.kill(int(open(f"{WEBDIR}/{stale}.pid").read()), signal.SIGTERM)
        except (OSError, ValueError):
            pass
    if stale.startswith("evpgw-"):
        run("ip", "link", "del", "eg" + format(zlib.crc32(stale[6:].encode()) & 0xFFFFFF, "06x"), check=False)
        run("ip", "netns", "del", stale, check=False)
TICKS.append(tick)


# ---------------------------------------------------------------- per-node settings
def settings_path(lab, cookie):
    return f"{WEBDIR}/{lab_uuid(lab, cookie)}.json"


def load(path):
    try:
        return json.load(open(path))
    except (OSError, ValueError):
        return {"nodes": {}, "nets": {}}


def node_target(user, cookie, node, cfg, builder, lab_id=None):
    """(address, iface, source, bridge) for a node: manual setting first, then what discovery saw. `builder`: which
    builder runs it (running_devices), which names its taps."""
    tenant, o = user["tenant"], cfg["nodes"].get(str(node), {})
    lab_id = lab_id or (lab_uuid(need_lab(user), cookie) if builder == "twinax" else None)
    brs = lab_bridges(lab_id, node) if builder == "twinax" else {}
    port = lambda d: None if (core.master_of(d) or "").startswith("evm") else port_of(builder, tenant, lab_id, node, d, brs)   # not its management link
    ifs = sorted(p for p in map(port, list(found)) if p is not None)
    iface = int(o["iface"]) if str(o.get("iface", "")).isdigit() else (ifs[0] if ifs else None)
    if o.get("address"):
        if iface is None:
            live = sorted(p for d in os.listdir("/sys/class/net") if core.master_of(d) for p in [port(d)] if p is not None)
            iface = live[0] if live else None
        dev = tap_of(builder, tenant, lab_id, node, iface) if iface is not None else None
        return o["address"], iface, "manual", core.master_of(dev) if dev else None
    if iface is None:
        return None, None, None, None
    dev = next((d for d in found if port(d) == iface), None)
    if dev is None:
        return None, None, None, None
    return found[dev]["ip"], iface, "discovered", core.master_of(dev)


def addresses(user, cookie, lab):
    """{node id: address} for every node of the lab that has one: set by hand, or seen on the wire."""
    cfg, out = load(settings_path(lab, cookie)), {}
    mine = lab_uuid(lab, cookie)
    up = running_devices(user["tenant"], mine)
    for nid in lab_nodes(lab):
        manual = cfg["nodes"].get(nid, {}).get("address")
        addr = manual
        if not addr and nid in up:
            addr = node_target(user, cookie, nid, cfg, up[nid], mine)[0]
        if addr:
            out[nid] = addr
    return out


def web_nodes(c):
    lab, tenant = need_lab(c.user), c.user["tenant"]
    mine, cfg = lab_uuid(lab, c.cookie), load(settings_path(lab, c.cookie))
    up = running_devices(tenant, mine)
    host = (c.handler.headers.get("X-Forwarded-Host") or c.handler.headers.get("Host") or "").split(":")[0]
    out = []
    for nid, a in sorted(lab_nodes(lab).items(), key=lambda kv: int(kv[0])):
        running = nid in up
        o = cfg["nodes"].get(nid, {})
        addr, iface, source, _ = node_target(c.user, c.cookie, nid, cfg, up[nid], mine) if running else (o.get("address"), None, "manual" if o.get("address") else None, None)
        port = console_port_of(mine, nid, tenant) + 10000
        r = relays.get(port)
        scheme = (r or {}).get("scheme") or o.get("scheme") or "https"
        out.append({"node": int(nid), "name": a.get("name"), "template": a.get("template"), "running": running, "port": port,
                    "url": f"{scheme}://{host}:{port}/", "address": addr, "iface": iface, "source": source,
                    "target_port": int(o["port"]) if str(o.get("port", "")).isdigit() else ((r or {}).get("target") or (None, None))[1],
                    "scheme": scheme, "open": bool(r), "set_scheme": o.get("scheme") or "",
                    "web": declared_web(lab, nid) is not None,                      # its type has a web page
                    "state": "stopped" if not running else "ready" if r else "unreachable" if (str(tenant), nid) in problems else "no-address" if not addr else "closed",
                    "problem": problems.get((str(tenant), nid)) if running and not r else None})
    return out


def _reachable(v):
    """An address a device can have on a network: not "this device itself" (127.0.0.1), not 0.0.0.0, a group or a broadcast
    (look list row 92: 127.0.0.1 was kept, and the page never opened)."""
    try:
        a = ipaddress.ip_address(v)
    except ValueError:
        return False
    return a.version == 4 and not (a.is_loopback or a.is_multicast or a.is_unspecified or a.is_reserved)


def web_node_set(c):
    lab, b = need_lab(c.user), c.body
    nid = str(int(b.get("node", 0)))
    if nid not in lab_nodes(lab):
        raise Fail(404, "no such node")
    path = settings_path(lab, c.cookie)
    cfg = load(path)
    o = cfg["nodes"].setdefault(nid, {})
    for k, check in (("address", r"\d{1,3}(\.\d{1,3}){3}"), ("iface", r"\d{1,2}"), ("port", r"\d{1,5}"), ("scheme", r"https?")):
        if k in b:
            v = str(b[k]).strip()
            if v == "":
                o.pop(k, None)
            elif k == "address" and not _reachable(v):
                raise Fail(400, f"{v} is not an address this device can have on a lab network: write the one it answers on")
            elif re.fullmatch(check, v):
                o[k] = v
            else:
                raise Fail(400, f"{k} is not valid")
    if "host_ip" in b and b.get("network"):
        v = str(b["host_ip"]).strip()
        if v and not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}/\d{1,2}", v):
            raise Fail(400, "host_ip must look like 10.0.0.250/24")
        cfg["nets"][str(int(b["network"]))] = v
    durable.write(path, json.dumps(cfg))
    port = console_port_of(lab_uuid(lab, c.cookie), nid, c.user["tenant"]) + 10000
    if port in relays:
        relay_close(port)                     # settings changed: reopen on next click with the new target
    return o


# ---------------------------------------------------------------- relay
def relay_close(port):
    r = relays.pop(port, None)
    if r:
        for step in (lambda: r["sock"].shutdown(socket.SHUT_RDWR), r["sock"].close):   # shutdown wakes the accept() that holds the port
            try:
                step()
            except OSError:
                pass


# A device's page is reached on another port of this same host, and a browser sends a host's cookies to every port of
# it: twinax's own session cookie reached the device (a device image's page could read it and act as the user). The
# relay reads the requests it carries and takes those cookies out (audit 12-13, B2-09); for an https page it ends the
# browser's TLS itself (this server's certificate, which the browser questions as it did the device's own) and opens
# TLS to the device, as the probe that found the page did.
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


_relay_tls = []


def relay_tls():
    """The browser side of an https page: this server's own certificate for it, made once (its own CA, in WEBDIR)."""
    if not _relay_tls:
        import pki
        d = os.path.join(WEBDIR, "relay-tls")
        pki.ensure_ca(d)
        cert, key = pki.server_files(d, "twinax device page")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        _relay_tls.append(ctx)
    return _relay_tls[0]


def _session_names():
    import accounts
    return {n.lower() for n in accounts.COOKIE_NAMES}


def strip_cookies(head, names):
    """One request's header block with the cookies in `names` taken out of its Cookie lines (a line left empty goes)."""
    lines, out = head.split(b"\r\n"), []
    for i, line in enumerate(lines):
        name, sep, val = line.partition(b":")
        if i and sep and name.strip().lower() == b"cookie":
            keep = [p.strip() for p in val.split(b";") if p.strip() and p.split(b"=", 1)[0].strip().decode("latin-1").lower() not in names]
            if not keep:
                continue
            line = name + b": " + b"; ".join(keep)
        out.append(line)
    return b"\r\n".join(out)


class Requests:
    """What the browser sends a device, request by request: each header block without twinax's session cookies, a body
    (by its length, or its chunks) as it is, and after an upgrade (a WebSocket) every byte as it is."""
    HEAD_MAX = 65536

    def __init__(self, names):
        self.names, self.buf, self.mode, self.left, self.after = names, b"", "head", 0, "head"

    def feed(self, data):
        self.buf += data
        out = []
        while self.buf:
            if self.mode == "raw":
                out.append(self.buf); self.buf = b""
            elif self.mode == "body":
                take = self.buf[:self.left]
                out.append(take); self.buf = self.buf[len(take):]; self.left -= len(take)
                if not self.left:
                    self.mode = self.after
            elif self.mode == "head":
                i = self.buf.find(b"\r\n\r\n")
                if i < 0:
                    if len(self.buf) > self.HEAD_MAX:
                        raise ValueError("a request header larger than any browser sends")
                    break
                head, self.buf = self.buf[:i + 4], self.buf[i + 4:]
                h = {}
                for line in head.split(b"\r\n")[1:]:
                    k, sep, v = line.partition(b":")
                    if sep:
                        h[k.strip().lower()] = v.strip().lower()
                out.append(strip_cookies(head, self.names))
                if b"upgrade" in h.get(b"connection", b"") and h.get(b"upgrade"):
                    self.mode = "raw"                    # shortcut: an upgrade the device refuses leaves that one connection unread
                elif b"chunked" in h.get(b"transfer-encoding", b""):
                    self.mode = "chunk"
                elif int(h.get(b"content-length") or 0) > 0:
                    self.mode, self.left, self.after = "body", int(h[b"content-length"]), "head"
            else:                                        # "chunk" or "trailer": one line at a time
                i = self.buf.find(b"\r\n")
                if i < 0:
                    if len(self.buf) > 4096:
                        raise ValueError("a chunk line larger than any browser sends")
                    break
                line, self.buf = self.buf[:i + 2], self.buf[i + 2:]
                out.append(line)
                if self.mode == "trailer":
                    if i == 0:
                        self.mode = "head"
                else:
                    size = int(line.split(b";")[0].strip() or b"0", 16)
                    self.mode, self.left, self.after = ("trailer", 0, "head") if size == 0 else ("body", size + 2, "chunk")
        return b"".join(out)


RELAY_IDLE_S = 600      # a page's connection ends once NEITHER way moved a byte for this long


def relay_loop(port):
    r = relays[port]
    def serve(cl):
        dev = None
        try:
            cl.settimeout(RELAY_IDLE_S)
            if r.get("scheme") == "https":
                cl = relay_tls().wrap_socket(cl, server_side=True)
            dev = in_ns(r["ns"], lambda: socket.create_connection(r["target"], timeout=8))
            if r.get("scheme") == "https":
                dev = device_tls().wrap_socket(dev, server_hostname=None)
            dev.settimeout(RELAY_IDLE_S)
        except (OSError, ssl.SSLError, ValueError):
            for s in (cl, dev):
                if s is not None:
                    with contextlib.suppress(Exception):
                        s.close()
            return
        r["last"] = time.time()
        try:
            tlspipe.pump(cl, dev, Requests(_session_names()).feed, RELAY_IDLE_S, lambda: r.update(last=time.time()))
        except (OSError, ValueError):
            pass
        finally:
            for s in (cl, dev):
                with contextlib.suppress(OSError):
                    s.close()
    while relays.get(port) is r:
        try:
            cl, addr = r["sock"].accept()
        except OSError:
            break
        if time.time() - core.SEEN.get(addr[0], 0) > 12 * 3600:     # only computers with a recent session
            cl.close()
            continue
        threading.Thread(target=serve, args=(cl,), daemon=True).start()


problems = {}      # (tenant, node) -> why its web page could not be opened, shown on its card until it works


def iface_name(lab, node, iface):
    try:
        for n in labstore.tree(core.LABS + lab).iter("node"):
            if n.get("id") == str(node):
                for i in n.iter("interface"):
                    if i.get("id") == str(iface):
                        return i.get("name")
    except (OSError, ValueError):
        pass
    return f"interface {iface}"


def diagnose(ns, addr, lab, node, iface, tries):
    """Say why a node's web page is not reachable, in terms of the device, and whether twinax can fix it."""
    a = lab_nodes(lab).get(str(node)) or {}
    name, tpl, ifn = a.get("name") or f"node {node}", a.get("template") or "", iface_name(lab, node, iface)
    ports = " or ".join(str(p) for p, _ in tries)
    l2 = "lladdr" in run("ip", "netns", "exec", ns, "ip", "neigh", "show", addr, check=False)
    ping = subprocess.run(["ip", "netns", "exec", ns, "ping", "-c", "1", "-W", "1", addr], capture_output=True).returncode == 0
    if not l2:
        return {"message": f"{name} does not answer at {addr} on {ifn}. Check the address on the device and that {ifn} is up.", "fixable": False}
    if tpl == "fortinet" and not ns.startswith("evpmg-"):     # not on the management link: that is the port1 it advises
        return {"message": f"The server reaches {name} on {ifn}, but the FortiGate refuses web access there (admin access is off on {ifn}). "
                           f"twinax lab does not change device settings. Leave port1 unconnected and open again: twinax lab then uses port1, "
                           f"where a FortiGate allows web access by default.", "fixable": False}
    if ping:
        return {"message": f"{name} answers ping at {addr} but runs no web server on {ports} on {ifn}. Set the port in Settings if it uses another one.", "fixable": False}
    return {"message": f"The server reaches {name} on {ifn} ({addr}), but the device discards the traffic. Enable management access on {ifn} on the device.", "fixable": False}


mgmts = {}          # tap -> management link: a private bridge between twinax and one unconnected node interface
mgmt_lock = threading.Lock()


def mgmt_drop(dev):
    m = mgmts.pop(dev, None)
    if not m:
        return
    try:
        os.kill(int(open(m["pid"]).read()), signal.SIGTERM)
    except (OSError, ValueError):
        pass
    for cmd in (("ip", "link", "del", m["host"]), ("ip", "link", "del", m["br"]), ("ip", "netns", "del", m["ns"])):
        run(*cmd, check=False)
    if not exists(dev):              # its device stopped: its lease goes too (kept across a service restart while it runs)
        try:
            os.remove(m["leases"])
        except OSError:
            pass


def mgmt_held(dev, m):
    """True while dev is on its management bridge. A rewire by the agent takes every port with no cable off its bridge
    (a hold of the device's other network does one): the port is put back while the lab still has it connected to
    nothing (review ar16, item 1)."""
    if not exists(dev):
        return False
    if core.master_of(dev) is None and m.get("lab_id") and lab_bridges(m["lab_id"], m["node"]).get(m["port"]) is None:
        run("ip", "link", "set", "dev", dev, "master", m["br"], check=False)
    return core.master_of(dev) == m["br"]


def mgmt_link(dev, wait_s=25, lab_id=None, node=None, port=None):
    """Join an interface (`dev`, the device's tap) that is connected to nothing, hand it a DHCP address (no gateway, no
    DNS, so the device's routing is untouched) and return (namespace, device address). The device's own settings are
    never changed."""
    with mgmt_lock:                       # two opens of one device at once: one makes the link, the other finds it (review ar17)
        m = mgmts.get(dev)
        if m and not mgmt_held(dev, m):
            mgmt_drop(dev)
            m = None
        if m and m.get("ip"):
            return m["ns"], m["ip"]
        if not m:
            m = _mgmt_make(dev, lab_id, node, port)
    end = time.time() + wait_s
    while time.time() < end:
        try:
            rows = [r.split() for r in open(m["leases"]).read().splitlines()]
        except OSError:
            rows = []
        ip = next((r[2] for r in rows if len(r) >= 3 and r[0].isdigit() and (r[0] == "0" or int(r[0]) > time.time())), None)
        if ip:                                    # a lease still valid (one kept from before a restart may have run out)
            m["ip"] = ip
            return m["ns"], m["ip"]
        time.sleep(1)
    return None


def _mgmt_make(dev, lab_id, node, port):
    h = format(zlib.crc32(dev.encode()) & 0xFFFFFF, "06x")
    net = f"100.127.{(zlib.crc32(dev.encode()) >> 8) % 250 + 1}"
    ns, br, host = "evpmg-" + h, "evm" + h, "evh" + h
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
        m = {"ns": ns, "br": br, "host": host, "ip": None, "leases": f"{WEBDIR}/{ns}.leases", "pid": f"{WEBDIR}/{ns}.pid",
             "lab_id": lab_id, "node": node, "port": port}
        open(m["leases"], "a").close()        # kept: after a service restart dnsmasq takes the lease back (review ar16, item 3)
        run("ip", "netns", "exec", ns, "dnsmasq", "--conf-file=/dev/null", "--port=0", "--interface=gw0", "--bind-interfaces",
            f"--dhcp-range={net}.10,{net}.20,255.255.255.0,1h", "--dhcp-option=3", "--dhcp-option=6",
            f"--dhcp-leasefile={m['leases']}", f"--pid-file={m['pid']}")
    except Exception:
        undo()
        raise
    mgmts[dev] = m
    return m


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


def open_relay(c, port, ns, target, scheme, tenant, nid, mine):
    old = relays.get(port)
    if not old or old["target"] != target or old["ns"] != ns:
        relay_close(port)
        srv = socket.socket()
        try:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("0.0.0.0", port)); srv.listen(64)
        except OSError:
            srv.close()                                   # never left open for the garbage collector (12-04)
            raise
        relays[port] = {"sock": srv, "ns": ns, "target": target, "scheme": scheme, "tenant": tenant, "node": nid, "lab_id": mine, "last": time.time()}
        threading.Thread(target=relay_loop, args=(port,), daemon=True).start()
    problems.pop((str(tenant), nid), None)
    host = (c.handler.headers.get("X-Forwarded-Host") or c.handler.headers.get("Host") or "").split(":")[0]
    return {"state": "ready", "url": f"{relays[port]['scheme']}://{host}:{port}/", "address": target[0], "target_port": target[1]}


def web_node_open(c):
    """Find a way to the node's web page: its known addresses on connected networks first, then a management link on
    its first unconnected interface. Nothing is ever changed on the device."""
    lab, tenant = need_lab(c.user), c.user["tenant"]
    nid = str(int(c.body.get("node", 0)))
    mine = lab_uuid(lab, c.cookie)
    builder = running_devices(tenant, mine).get(nid)
    if not builder:
        return {"state": "stopped", "message": "start the device first"}
    held = hold_agent_nets(lab, tenant, mine, node_nets(lab, nid), "web gateway") if builder == "twinax" else []   # on their bridges first
    try:
        return _open(c, lab, tenant, nid, mine, builder, held)
    finally:
        unhold(lab, tenant, [b for b in held if b not in gateways], "web gateway")      # a gateway there holds it until it goes


def declared_web(lab, nid):
    """The web page the device's type declares ({"scheme", "port"}; devtypes/*.json), or None. Type data, never a list of
    today's devices: the same code for every type (B8)."""
    try:
        import devtypes, enginetypes
        t = devtypes.type_of(enginetypes.STORE, lab_nodes(lab).get(nid) or {})
        w = t.get("web") or {}
        ok = lambda e: isinstance(e, dict) and str(e.get("port", "")).isdigit() and 0 < int(e["port"]) < 65536 and e.get("scheme") in ("http", "https")
        if not ok(w):
            return None
        also = [{"port": int(e["port"]), "scheme": e["scheme"]} for e in (w.get("also") or []) if ok(e)]   # documented alternates (a one-NIC BIG-IP: 8443)
        return {"port": int(w["port"]), "scheme": w["scheme"], "also": also}
    except Exception:
        return None


def web_tries(o, declared=None):
    """The (port, scheme) pairs to try, in order: what the user set for this device wins; then the port its type declares;
    then 443 and 80."""
    if o.get("port"):
        return [(int(o["port"]), o.get("scheme") or ("http" if o["port"] in ("80", "8080") else "https"))]
    tries = [(443, "https"), (80, "http")]
    if declared:
        first = [(declared["port"], declared["scheme"])] + [(e["port"], e["scheme"]) for e in declared.get("also") or []]
        tries = list(dict.fromkeys(first)) + [x for x in tries if x not in first]
    if o.get("scheme"):
        tries = [x for x in tries if x[1] == o["scheme"]]
    return tries


def _open(c, lab, tenant, nid, mine, builder, held):
    cfg = load(settings_path(lab, c.cookie))
    o = cfg["nodes"].get(nid, {})
    tries = web_tries(o, declared_web(lab, nid))
    port = console_port_of(mine, nid, tenant) + 10000
    brs = lab_bridges(mine, nid) if builder == "twinax" else {}
    ifno = lambda d: port_of(builder, tenant, mine, nid, d, brs)     # a tap's interface number (not the relay's port)
    addr, iface, source, bridge = node_target(c.user, c.cookie, nid, cfg, builder, mine)
    cands = [(addr, iface, bridge)] if addr and bridge else []
    if source != "manual":
        for d, v in sorted(found.items()):
            br = core.master_of(d)
            if ifno(d) is not None and br and not br.startswith("evm") and (v["ip"], br) != (addr, bridge):
                cands.append((v["ip"], ifno(d), br))
    first_fail = None
    by_bridge = {agent_net_bridge(mine, n): str(n) for n in node_nets(lab, nid)} if builder == "twinax" else {}
    for a, i, br in cands:
        # the address set for a network (Device web access) is keyed by the lab's network id: the agent's bridge of that
        # network (second pass P-19); the network is held on its bridge (web_node_open: hold_agent_nets)
        net_id = by_bridge.get(br)
        ns = gateway(br, a, cfg["nets"].get(net_id) or None, lab=lab, tenant=tenant)
        target, scheme = probe(ns, a, tries)
        if target:
            return open_relay(c, port, ns, target, scheme, tenant, nid, mine)
        first_fail = first_fail or (ns, a, i)
    if not o.get("address") and (lab_nodes(lab).get(nid) or {}).get("type") == "qemu":      # VPCS, IOL and Dynamips never ask for DHCP on their own
        free = sorted((ifno(d), d) for d in os.listdir("/sys/class/net")       # off every bridge (its networks are held on
                      if ifno(d) is not None and (not core.master_of(d) or core.master_of(d).startswith("evm")))  # them: no cable)
        if free:
            m = mgmt_link(free[0][1], lab_id=mine, node=nid, port=free[0][0])
            if m:
                target, scheme = probe(m[0], m[1], tries)
                if target:
                    return open_relay(c, port, m[0], target, scheme, tenant, nid, mine)
                first_fail = first_fail or (m[0], m[1], free[0][0])   # it took an address: say why its page does not answer (12-14)
    if first_fail:
        problem = diagnose(first_fail[0], first_fail[1], lab, nid, first_fail[2], tries)
        problems[(str(tenant), nid)] = problem
        return {"state": "unreachable", "address": first_fail[1], **problem}
    if o.get("address"):
        return {"state": "no-address", "message": f"{o['address']}, the address you set, is on no network this device is cabled to."}
    return {"state": "no-address", "message": "This device has shown no address yet, and its first free port did not take one by DHCP. "
                                              "Set the address, or let the device send some traffic."}


# ---------------------------------------------------------------- browser inside the lab ("open from here")
# Run by labbrowser.py: its image from twinax's own store, the OCI runtime, a unit of its own; no engine (audit 12-08, M64)
B_PORT, B_VETH = 41999, "evpbrowser0"
browser = {"network": None, "bridge": None, "idle_s": 1800, "pull": None, "address": None}


def _b_paths():
    import ctrimage
    ctr_root = os.path.join(core.DATA, "engine", "ctr")
    return ctrimage.own_store(ctr_root), ctr_root, os.path.join(core.DATA, "engine", "browser")


def _b_run(argv):
    p = core.tool(list(argv), capture_output=True, text=True, timeout=120)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def browser_state():
    import labbrowser
    on = labbrowser.running(_b_run)
    return {"running": on, "memory_limit": 768 * 1024 * 1024 if on else None}


def browser_close(c=None, keep=None):
    import labbrowser
    relay_close(B_PORT)
    labbrowser.stop(_b_paths()[2], _b_run)
    run("ip", "link", "del", B_VETH, check=False)
    if browser.get("bridge") and browser["bridge"] != keep:
        unhold(*(browser.get("lab") or (None, None)), [browser["bridge"]], "lab browser")
    browser.update(network=None, bridge=None, address=None, lab=None)
    return {"running": False}


def browser_view(c):
    import labbrowser
    s = browser_state()
    host = (c.handler.headers.get("X-Forwarded-Host") or c.handler.headers.get("Host") or "").split(":")[0]
    r = relays.get(B_PORT)
    pulling = browser["pull"]
    return {"running": s["running"], "memory_limit": s["memory_limit"], "network": browser["network"], "address": browser["address"],
            "url": f"http://{host}:{B_PORT}/" if s["running"] else None, "idle_s": int(time.time() - r["last"]) if r else None,
            "image_present": labbrowser.present(_b_paths()[0]), "pulling": bool(pulling and pulling.is_alive())}


def browser_open(c):
    """A Chromium container attached to one lab network, viewed through its own web viewer. One at a time."""
    lab, tenant = need_lab(c.user), c.user["tenant"]
    net_id = int(c.body.get("network", 0))
    if not eve(f"/api/labs{lab}/networks/{net_id}", c.cookie).get("data"):
        raise Fail(404, "network not found")
    # the network's bridge here: the agent's (nb<vni>; second pass 12-08, P-20)
    lab_id = lab_uuid(lab, c.cookie)
    bridge = agent_net_bridge(lab_id, net_id)
    if not exists(bridge):
        raise Fail(409, "that network is not live yet (start a node connected to it)")
    hold_agent_nets(lab, tenant, lab_id, [net_id], "lab browser")     # its link joins the bridge: never a cable meanwhile
    try:
        return _browser_open(c, lab, tenant, net_id, bridge)
    finally:
        if browser.get("bridge") != bridge:      # not opened there (still pulling the image, refused): the hold goes
            unhold(lab, tenant, [bridge], "lab browser")


def _browser_open(c, lab, tenant, net_id, bridge):
    import labbrowser
    store, ctr_root, base = _b_paths()
    if not labbrowser.present(store):
        t = browser["pull"]
        if t is not None and not t.is_alive() and t.error:
            browser["pull"] = None
            import logging
            logging.getLogger("web").warning("in-lab browser image not got: %s", t.error)
            raise Fail(502, "The browser's image could not be downloaded. The server log has the reason; try again.")
        if t is None or not t.is_alive():
            browser["pull"] = labbrowser.pull(store)
        return {"state": "pulling", "message": "downloading the browser image (first time only)"}
    known = [found[d]["ip"] for d in os.listdir(f"/sys/class/net/{bridge}/brif") if d in found]
    if not known and not c.body.get("address"):
        raise Fail(409, "no device address is known on that network yet, so the browser cannot pick one for itself")
    browser_close(keep=bridge)
    try:
        nspath = labbrowser.start(store, ctr_root, base, _b_run)
    except labbrowser.BrowserError as e:
        # the runtime's own output stays in the service log, never in the browser (F25)
        import logging
        logging.getLogger("web").warning("in-lab browser did not start: %s", e)
        raise Fail(500, "The browser inside the lab could not be started. The server log has the reason.")
    ns = labbrowser.NAME
    run("ip", "link", "add", B_VETH, "type", "veth", "peer", "name", "eth0", "netns", ns)
    run("ip", "link", "set", B_VETH, "master", bridge)
    run("ip", "link", "set", B_VETH, "up")
    run("ip", "-n", ns, "link", "set", "eth0", "up")
    addr = c.body.get("address")
    if not addr:
        prefix = known[0].rsplit(".", 1)[0]
        taken = {v["ip"] for v in found.values()} | {a for g in gateways.values() for a in g["addrs"]}
        addr = next((f"{prefix}.{n}" for n in (247, 246, 245, 244) if f"{prefix}.{n}" not in taken and arp_free(nspath, "eth0", f"{prefix}.{n}")), None)
        if not addr:
            browser_close()
            raise Fail(409, "no spare address found on that network for the browser")
    elif not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", addr):
        browser_close()
        raise Fail(400, "address must be an IPv4 address")
    run("ip", "-n", ns, "addr", "add", addr + "/24", "dev", "eth0")
    srv = socket.socket()
    try:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", B_PORT)); srv.listen(64)
    except OSError:
        srv.close()
        raise
    relays[B_PORT] = {"sock": srv, "ns": nspath, "target": ("127.0.0.1", 3000), "scheme": "http", "browser": True, "last": time.time()}
    threading.Thread(target=relay_loop, args=(B_PORT,), daemon=True).start()
    browser.update(network=net_id, bridge=bridge, address=addr, lab=(lab, tenant), idle_s=int(core.num(c.body, "idle_s", 0, 86400) or 1800))
    host = (c.handler.headers.get("X-Forwarded-Host") or c.handler.headers.get("Host") or "").split(":")[0]
    return {"state": "ready", "url": f"http://{host}:{B_PORT}/", "address": addr}


def browser_tick():
    """Stop the browser when nobody has used it for a while, or when its lab network is gone."""
    r = relays.get(B_PORT)
    if r and (time.time() - r["last"] > browser["idle_s"] or not exists(browser["bridge"] or "")):
        browser_close()


EXTRA_ROUTES[("GET", "/web/browser")] = browser_view
EXTRA_ROUTES[("POST", "/web/browser/open")] = browser_open
EXTRA_ROUTES[("POST", "/web/browser/close")] = browser_close
EXTRA_ROUTES[("GET", "/web/nodes")] = web_nodes
EXTRA_ROUTES[("POST", "/web/node")] = web_node_set
EXTRA_ROUTES[("POST", "/web/node/open")] = web_node_open

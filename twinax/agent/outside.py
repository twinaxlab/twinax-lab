"""Outside networks by tag (engine step 6, plan Task 6): a cable to the real world is named by a tag in the lab, never by a
host interface, and each machine says which of its bridges carries which tag. A lab then moves between servers and its
outside cables follow. Shared by the master and the agents; Python 3.10+ stdlib only.

On a machine: `outside.json` = {"<tag>": "<bridge>"} (the master: data/engine/outside.json; a member: /etc/twinax/outside.json).
A tag the file names is that bridge, as before. A master may have pnet<N> bridges of its own; while they exist
they carry tag `default` (pnet0) and `pnet<N>`.

In a lab: cloud networks of type pnet<N> are its outside networks; pnet0 is `default`, pnet<N> is `pnet<N>` unless the
lab's table (data/engine/outside/<lab>.json, {"pnet1": "<tag>"}) names it otherwise. A network may also carry a cloud id
itself (type or `cloud`: card:<if>, nat, private:<n>, tap:<name>, udp:<lport>:<host>:<rport>).

Automatic clouds (contract C6; nothing for the user to set up). Everything else a tag can name is made
by the machine that runs the device, when a device is cabled to it, from what the machine reports (`cards`):
    card:<if>     one per real network card. Wired: the devices are machines of their own on the card's LAN, with their own
                  MACs, through twinax's bridge and the kernel's tc actions on the card (method `direct`). The card keeps
                  its address and settings (only promiscuous mode, put back after); the server stays reachable from the
                  lab (frames to the card's own MAC go to the host, broadcasts to both). Wi-Fi: access points take frames
                  from the card's own MAC only, so the devices share it (method `shared-mac`: their own network, DHCP,
                  routed and masqueraded out of that card). A card already in a host bridge (pnet0): that bridge.
    default       the card the default route leaves by (its bridge, when it is in one).
    lan:<net>     the card of this machine on that IPv4 network (lan:192.168.1.0-24): the same LAN on every machine, so a
                  device keeps its physical network when it moves to another host (audit 12-08, M80).
    pnet<N>       old labs' Cloud<N>: the host's pnet<N> bridge while it exists; else the meaning the master fixed for it once
                  (hostnets.legacy_table: the network the editor showed, as lan:<net>, given to the lab's table); else
                  Cloud0 the default route's card, Cloud9 the NAT cloud, any other private network N. Never a card by its
                  number: the order of cards changes with a new card or a new default route (`map_legacy`).
    nat           internet through this machine: 172.29.129.0/24, DHCP, masquerade, the LAN and the host refused.
    private:<n>   a network between the lab and this machine only (an address of the host on it, no routing).
    tap:<name>    an existing host TAP (GNS3's TAP cloud port); udp:<lport>:<host>:<rport> a UDP tunnel endpoint (GNS3's
                  UDP cloud port: one Ethernet frame per datagram).
Firewall rules go through what the machine runs: firewalld, else iptables (ufw, iptables-nft, legacy), else nftables.
A cloud no device uses any more is taken down (`Clouds.release_unused`); the NAT cloud stays once made while the master's
NAT switch is on (switched off: its rules, DHCP and address go, the bridge stays while devices are on it).
Every bridge twinax owns forwards the link-local frames a stock kernel's bridge refuses (LACP, pause) by tc (`flood_cmds`).
"""
import contextlib, errno, fcntl, json, os, re, shutil, struct, subprocess, sys, threading, time, zlib
import durable, host

DEFAULT = "default"
TAG_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:\[\]-]{0,62}")     # cloud ids have ':' (card:eth0, udp:<l>:<host>:<r>)
PNET = re.compile(r"pnet(\d+)")


def read(path):
    """{tag: bridge} from a machine's file; {} when there is none or it is not one."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {str(t): str(b) for t, b in (data.items() if isinstance(data, dict) else ()) if TAG_OK.fullmatch(str(t)) and str(b)}


def default_route_dev(run):
    rc, out = run(["ip", "-4", "-o", "route", "show", "default"])
    m = re.search(r"\bdev\s+(\S+)", out) if rc == 0 else None
    return m.group(1) if m else None


def is_bridge(dev, sysfs="/sys/class/net"):
    return os.path.isdir(f"{sysfs}/{dev}/bridge")


def report(path, run, sysfs="/sys/class/net", eve_pnets=False):
    """What this machine offers: [{tag, iface, usable, why?}]. `eve_pnets` = the master's pnet<N> bridges count too."""
    tags = read(path)
    if eve_pnets:
        for name in sorted(os.listdir(sysfs)) if os.path.isdir(sysfs) else ():
            m = PNET.fullmatch(name)
            if m and is_bridge(name, sysfs):
                tags.setdefault(DEFAULT if m.group(1) == "0" else name, name)
    if DEFAULT not in tags:
        dev = default_route_dev(run)
        if dev:
            tags[DEFAULT] = dev
    out = []
    for tag, dev in sorted(tags.items()):
        row = {"tag": tag, "iface": dev, "usable": is_bridge(dev, sysfs)}
        if not row["usable"]:
            row["why"] = (f"{dev} is not a bridge: this machine's own interface is never put into one; name a bridge for "
                          f"the tag {tag} in {path}")
        out.append(row)
    return out


def bridge_for(tag, offered):
    """The bridge a machine's report gives a tag, or None."""
    for row in offered or ():
        if row.get("tag") == tag and row.get("usable"):
            return row.get("iface")
    return None


def tag_of(net, table=None):
    """The tag of a lab network, or None for a network inside the lab. `table` = the lab's own {pnet<N>: tag}."""
    for key in ("cloud", "type"):                       # a cloud id on the network itself (lane L8)
        v = str((net or {}).get(key) or "")
        if is_cloud_id(v):
            return v
    m = PNET.fullmatch(str((net or {}).get("type") or ""))
    if not m:
        return None
    name = f"pnet{m.group(1)}"
    got = (table or {}).get(name)
    if got and TAG_OK.fullmatch(str(got)):
        return str(got)
    return DEFAULT if m.group(1) == "0" else name


def tags_of_node(view, nid, table=None):
    """The outside tags a node is cabled to."""
    node = (view.get("nodes") or {}).get(int(nid)) or {}
    nets = view.get("networks") or {}
    out = set()
    for f in (node.get("interfaces") or {}).values():
        t = tag_of(nets.get((f or {}).get("network_id")), table)
        if t:
            out.add(t)
    return sorted(out)


def made_here(tag):
    """Is this cloud a network each machine makes on its own (NAT, a private network, a host TAP, a UDP tunnel, a legacy
    pnet<N> no card fixed)? Two devices on it share it only on one machine: they never carry it between machines."""
    p = parse(tag)
    return (p[0] in ("nat", "private", "tap", "udp")) if p else (tag != DEFAULT and bool(PNET.fullmatch(str(tag or ""))))


def local_peers(view, nid, table=None):
    """{node: [tags]}: the nodes that share a made-here cloud with node `nid`, and which (audit 12-13, E2-03: they were
    placed on different machines, each on its own copy of that network, with no message)."""
    nets = view.get("networks") or {}
    mine = {(f or {}).get("network_id") for f in (((view.get("nodes") or {}).get(int(nid)) or {}).get("interfaces") or {}).values()}
    local = {k: tag_of(nets.get(k), table) for k in mine if k and made_here(tag_of(nets.get(k), table))}
    out = {}
    for n, nd in sorted((view.get("nodes") or {}).items(), key=lambda x: int(x[0])):
        tags = {local[k] for k in {(f or {}).get("network_id") for f in (nd.get("interfaces") or {}).values()} if k in local}
        if tags and int(n) != int(nid):
            out[int(n)] = sorted(tags)
    return out


def joined(tags, caps, other):
    """Do two machines carry these clouds between them all the same? A pnet<N> that both have a real bridge for is the
    admins' network, not one each makes on its own (Duet's round 3, E2-N1)."""
    real = lambda t, c: any(isinstance(r, dict) and r.get("tag") == t and r.get("usable") and r.get("iface") != DEFAULT and not parse(r.get("iface"))
                            for r in (c or {}).get("outside") or ())
    return bool(tags) and all(PNET.fullmatch(t) and real(t, caps) and real(t, other) for t in tags)


def annotate(ports, view, nid, table=None, started=None):
    """The launch spec's ports of a node: a port on an outside network carries `outside: <tag>` and no tunnel or
    network bridge of its own (the machine's bridge for the tag is its network). `started` = the ports a running device
    was started with: a port started without a tag keeps its wiring until the device starts again (review 1, item 10)."""
    node = (view.get("nodes") or {}).get(int(nid)) or {}
    nets = view.get("networks") or {}
    before = {int(p["iface"]): p for p in started} if started is not None else None
    out = []
    for p in ports:
        if before is not None and int(p["iface"]) in before and "outside" not in before[int(p["iface"])]:
            out.append(p)
            continue
        net = ((node.get("interfaces") or {}).get(int(p["iface"])) or {}).get("network_id")
        tag = tag_of(nets.get(net), table) if net else None
        out.append({**p, "outside": tag, "net_vni": None, "net_remotes": []} if tag else p)
    return out


def can(tag, rows):
    """Does a machine's report offer `tag`? An exact usable row, or a usable `<prefix>*` row (private:*, udp:*: made on
    any machine on use)."""
    for r in rows or ():
        if not isinstance(r, dict) or not r.get("usable"):
            continue
        t = str(r.get("tag") or "")
        if t == tag or (t.endswith("*") and str(tag).startswith(t[:-1])):
            return True
    return False


def offers(caps, tags):
    """The tags of `tags` this machine's caps offer as usable; a machine that reports nothing offers nothing."""
    rows = (caps or {}).get("outside") or ()
    return [t for t in tags if can(t, rows)]


def offered(path, run, sysfs="/sys/class/net", eve_pnets=False):
    """`report` plus every cloud this machine makes by itself on use (lane L8): one row per real card (`card:<if>`, with
    its kind and method), `default` when the default route leaves by a plain card, the ten legacy pnet<N>, `nat`, each
    existing host TAP, and `private:*` / `udp:*` (any number, made on use). What the caps carry to the master."""
    rows = report(path, run, sysfs, eve_pnets)
    have = cards(sysfs, run)
    by = {r["tag"]: r for r in rows}
    for c in have:
        t = CARD + c["iface"]
        if t not in by:
            by[t] = {"tag": t, "iface": c["bridge"] or c["iface"], "usable": True, "kind": c["kind"], "method": method_of(c),
                     "index": c["index"]}
        for net in c.get("nets") or ():
            by.setdefault(lan_tag(net), {**by[t], "tag": lan_tag(net)})
    d = next((c for c in have if c["default"]), None)
    if d and not (by.get(DEFAULT) or {}).get("usable"):
        by[DEFAULT] = {"tag": DEFAULT, "iface": d["bridge"] or d["iface"], "usable": True, "kind": d["kind"], "method": method_of(d)}
    for n in range(10):
        by.setdefault(f"pnet{n}", {"tag": f"pnet{n}", "iface": map_legacy(n, have), "usable": True})
    by.setdefault(NAT, {"tag": NAT, "iface": NAT, "usable": True})
    for t in host_taps(sysfs):
        by.setdefault(TAP + t, {"tag": TAP + t, "iface": t, "usable": True})
    for t in (PRIVATE + "*", UDP + "*"):
        by.setdefault(t, {"tag": t, "iface": t[:-2], "usable": True})
    return sorted(by.values(), key=lambda r: r["tag"])


# ======================================================================== automatic clouds
SYSFS = "/sys/class/net"
CARD, PRIVATE, TAP, UDP, NAT, ONLAN = "card:", "private:", "tap:", "udp:", "nat", "lan:"
IFNAME = re.compile(r"[A-Za-z0-9_.-]{1,15}")
NAT_NET, NAT_GW, NAT_RANGE = "172.29.129.0/24", "172.29.129.254", ("172.29.129.10", "172.29.129.200")
NAT_LEGACY = 9                       # Cloud9 is twinax's NAT cloud in old labs (core.NAT_IF)
POOL = range(130, 255)               # private and Wi-Fi networks: 172.29.<n>.0/24, the first one no route of the host uses;
POOLS = ("172.29", "10.213", "192.168", "198.18")    # then the next ranges, where a VPN or docker holds all of 172.29 (Duet A-702)
LAN = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
MARK = 0x6e636c64                    # skb mark of a frame the lab sends through a card: never mirrored back into the lab
CARD_PREF = 49101                    # tc preferences on a card: 49101 the mark's pass, 49102 the mirror into the cloud
FLOOD_PREF = 48900                   # + 16 x batch + group bit: after a link stop (pref 1), before a cable (49152) and a card
FLOOD_BATCH = 30                     # mirror actions per filter (the kernel takes 32 actions in one filter)
CLOUD_RE = re.compile(r"nc[0-9a-f]{8}")
STATE_DIR = "/run/twinax-cloud"        # what each cloud changed on the host, to put back (gone with a reboot, as the clouds)
LEASE_DIR = "/var/lib/misc"          # dnsmasq's own lease folder: its AppArmor profile and SELinux labels allow dnsmasq.*
RUN_DIR = "/run"                     # dnsmasq.*.pid: allowed there by the same profiles
NO_DHCP = "dnsmasq, which gives the devices their addresses, is not installed on this machine"
SETTINGS = "/etc/twinax/nat.json"      # {"block_lan": false}: NAT devices may reach the LAN and the host (default: refused);
                                     # {"enabled": false}: the master's NAT switch is off (no device start turns it back on);
                                     # {"member": true}: told by the server (E2-01): on = made on use and let go after it
TUNSETIFF, IFF_TAP, IFF_NO_PI = 0x400454CA, 0x0002, 0x1000


def _log():
    import logging
    return logging.getLogger("twinax-agent")


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def parse(tag):
    """A cloud id -> (kind, arg): ("card", iface), ("nat", None), ("private", n), ("tap", iface), ("udp", (lport, host,
    rport)); None for anything else (legacy tags, a lab's own networks)."""
    t = str(tag or "")
    if not TAG_OK.fullmatch(t):
        return None
    if t == NAT:
        return ("nat", None)
    if t.startswith(CARD) and IFNAME.fullmatch(t[len(CARD):]):
        return ("card", t[len(CARD):])
    if t.startswith(PRIVATE) and t[len(PRIVATE):].isdigit() and int(t[len(PRIVATE):]) < 1000:
        return ("private", int(t[len(PRIVATE):]))
    if t.startswith(TAP) and IFNAME.fullmatch(t[len(TAP):]):
        return ("tap", t[len(TAP):])
    if t.startswith(ONLAN):
        import ipaddress
        try:
            net = ipaddress.IPv4Network(t[len(ONLAN):].replace("-", "/"))
        except ValueError:
            return None
        return ("lan", str(net)) if lan_tag(str(net)) == t else None
    if t.startswith(UDP):
        try:
            lport, rest = t[len(UDP):].split(":", 1)
            host, rport = rest.rsplit(":", 1)
        except ValueError:
            return None
        host = host[1:-1] if host.startswith("[") and host.endswith("]") else host
        if lport.isdigit() and rport.isdigit() and 1024 <= int(lport) < 65536 and 0 < int(rport) < 65536 and host and \
                "[" not in host and _udp_peer_ok(host):
            return ("udp", (int(lport), host, int(rport)))
    return None


def _udp_peer_ok(host):
    """A UDP tunnel's far end is another machine's port: never this machine's own services (loopback, any address), a
    link-local, multicast or broadcast address (audit 12-13, E2-04: the relay runs as root, and a lab's network type
    is text any editor sets). Its own port is 1024 or above (above). A name is let through: it is looked up when used."""
    import ipaddress
    try:
        a = ipaddress.ip_address(host)
        a = getattr(a, "ipv4_mapped", None) or a         # ::ffff:127.0.0.1 is loopback (Python before 3.13 says it is not)
    except ValueError:
        return host.lower() not in ("localhost", "localhost.localdomain") and not host.lower().endswith(".localhost")
    return not (a.is_loopback or a.is_unspecified or a.is_link_local or a.is_multicast or
                (a.version == 4 and a == ipaddress.IPv4Address("255.255.255.255")))


def is_cloud_id(v):
    return parse(v) is not None


def lan_tag(net):
    """The cloud id of an IPv4 network ("192.168.1.0/24" -> "lan:192.168.1.0-24": a tag holds no '/')."""
    return ONLAN + str(net).replace("/", "-")


def card_nets(run, ifaces):
    """{iface: [IPv4 networks]} of the given cards (an address on the card or on the host bridge it is in), from `ip -j -4
    addr`; {} when it says nothing."""
    import ipaddress
    rc, out = run(["ip", "-j", "-4", "addr", "show"]) if run else (1, "")
    try:
        rows = json.loads(out or "[]") if rc == 0 else []
    except ValueError:
        rows = []
    by = {}
    for r in rows if isinstance(rows, list) else ():
        for a in (r.get("addr_info") or []) if isinstance(r, dict) else ():
            try:
                by.setdefault(r.get("ifname"), []).append(str(ipaddress.IPv4Interface(f"{a['local']}/{a['prefixlen']}").network))
            except (KeyError, TypeError, ValueError):
                continue
    return {i: sorted(set(by.get(i, []) + by.get(b, []))) for i, b in ifaces}


def cards(sysfs=SYSFS, run=None):
    """The real network cards of this machine, by what the kernel reports: an Ethernet-type interface backed by a device
    (or a bond of them), never a bridge, a bond's member, a tap, a tunnel or a container's end. Ordered: the card the
    default route leaves by first, then wired before Wi-Fi, then by the device's place on its bus (stable across boots).
    -> [{"iface", "kind": wired|wifi, "mac", "bridge": the host bridge it is in or None, "default", "index", "nets": its IPv4
    networks}]"""
    dflt = default_route_dev(run) if run else None
    try:
        names = sorted(os.listdir(sysfs))
    except OSError:
        return []
    out = []
    for name in names:
        p = os.path.join(sysfs, name)
        if not IFNAME.fullmatch(name) or _read(f"{p}/type") != "1" or os.path.isdir(f"{p}/bridge"):
            continue
        if not (os.path.exists(f"{p}/device") or os.path.isdir(f"{p}/bonding")):
            continue
        master = os.path.basename(os.path.realpath(f"{p}/master")) if os.path.lexists(f"{p}/master") else None
        if master and os.path.isdir(os.path.join(sysfs, master, "bonding")):
            continue                                       # a bond's member: the bond is the card
        br = master if master and os.path.isdir(os.path.join(sysfs, master, "bridge")) else None
        wifi = os.path.isdir(f"{p}/wireless") or os.path.lexists(f"{p}/phy80211")
        out.append({"iface": name, "kind": "wifi" if wifi else "wired", "mac": _read(f"{p}/address").lower(), "bridge": br,
                    "default": bool(dflt) and dflt in (name, br),
                    "_bus": os.path.realpath(f"{p}/device") if os.path.exists(f"{p}/device") else ""})
    out.sort(key=lambda c: (not c["default"], c["kind"] == "wifi", c["_bus"], c["iface"]))
    nets = card_nets(run, [(c["iface"], c["bridge"]) for c in out]) if out else {}
    for i, c in enumerate(out):
        c["index"] = i
        c["nets"] = nets.get(c["iface"], [])
        del c["_bus"]
    return out


def method_of(card):
    """How devices reach a card's network: `bridge` (it is in a host bridge already), `direct` (wired: devices are machines
    of their own on the LAN), `shared-mac` (Wi-Fi: access points take the card's own MAC only)."""
    return "bridge" if card.get("bridge") else ("shared-mac" if card.get("kind") == "wifi" else "direct")


def map_legacy(n, have):
    """An old lab's Cloud<n> (pnet<n>) on this machine when nothing fixed its meaning: Cloud9 the NAT cloud, Cloud0 the
    card the default route leaves by, any other private network n (`have` = cards()). Never a card by its number: the
    order of cards changes, and a device would land on another physical network (audit 12-08, M80)."""
    n = int(n)
    if n == NAT_LEGACY:
        return NAT
    d = next((c for c in have or () if c.get("default")), None) if n == 0 else None
    return CARD + d["iface"] if d else f"{PRIVATE}{n}"


def default_iface(path="/proc/net/route"):
    """The interface the IPv4 default route leaves by (lowest metric), from the kernel's table: read every heartbeat, so no
    process is started for it. None when there is none."""
    best = None
    try:
        with open(path) as f:
            for line in f.read().splitlines()[1:]:
                c = line.split()
                if len(c) >= 8 and c[1] == "00000000" and c[7] == "00000000" and int(c[3], 16) & 1:
                    if best is None or int(c[6]) < best[0]:
                        best = (int(c[6]), c[0])
    except (OSError, ValueError):
        return None
    return best[1] if best else None


def host_taps(sysfs=SYSFS):
    """TAP interfaces of the host that are not twinax's own (a GNS3-style TAP cloud port names one of these)."""
    out = []
    try:
        names = sorted(os.listdir(sysfs))
    except OSError:
        return out
    for n in names:
        # the name first: listed every heartbeat now, and twinax's own taps (one per device port) need no stat
        if IFNAME.fullmatch(n) and not n.startswith(("nt", "nc", "vunl")) and os.path.exists(os.path.join(sysfs, n, "tun_flags")) and \
                int(_read(os.path.join(sysfs, n, "tun_flags")) or "0", 16) & IFF_TAP:
            out.append(n)
    return out


def names(cid):
    """The host interfaces of one cloud (15 characters at most): bridge nc<crc>, its uplink pair <bridge>u (in the bridge)
    and <bridge>p (the card's side), the relay's own tap <bridge>r."""
    b = f"nc{zlib.crc32(str(cid).encode()):08x}"
    return {"bridge": b, "up": b + "u", "peer": b + "p", "relay": b + "r"}


# ---------------------------------------------------------------- firewall: through what the machine runs
def firewall(run):
    """firewalld (running), iptables (works: ufw, iptables-nft and legacy alike), nftables, or None."""
    if host.firewalld_on(run):
        return "firewalld"
    if run(["iptables", "-w", "-S", "FORWARD"])[0] == 0:
        return "iptables"
    if run(["nft", "list", "tables"])[0] == 0:
        return "nftables"
    return None


# Where br_netfilter is on (Docker loads it and sets FORWARD's policy to DROP), a frame that only crosses a bridge passes
# iptables FORWARD: lab networks and clouds lost the traffic between their own devices. A bridge's own nf_call_iptables
# cannot turn that off (the namespace's switch is ORed in), so frames bridged inside a twinax bridge (nb* lab networks,
# nc* clouds) are accepted in FORWARD itself; routed traffic is not bridged, and every cloud rule still applies to it
# (audit 12-13, E2-10). A cloud's own rejects sit above these: each cloud's rule set accepts its own bridged frames first.
# evm<hash>: the bridge the master's device web access joins a device's free port to its DHCP namespace by (web.py mgmt_link)
BRIDGED = [["FORWARD", "-i", f"{p}+", "-m", "physdev", "--physdev-is-bridged", "-j", "ACCEPT"] for p in ("nb", "nc", "evm")]


def bridged_accept(run, proc="/proc/sys", remove=False):
    """Puts BRIDGED in iptables / ip6tables where the kernel sends bridged frames there (the agent's self-check, every
    minute: a firewall reload or Docker's start may come later); `remove`: takes them out (the package's removal).
    -> the number of rules added or removed. Never raises: no iptables is nothing to do."""
    n = 0
    for tool, key in (("iptables", "bridge-nf-call-iptables"), ("ip6tables", "bridge-nf-call-ip6tables")):
        if not remove and _read(os.path.join(proc, "net", "bridge", key)) != "1":
            continue
        for r in BRIDGED:
            if remove:
                for _ in range(16):
                    if run([tool, "-w", "2", "-D", *r])[0] != 0:
                        break
                    n += 1
            # -w 2: a held xtables lock (kube-proxy restoring a large set) is tried again next minute, never waited out
            elif run([tool, "-w", "2", "-C", *r])[0] != 0 and run([tool, "-w", "2", "-I", *r])[0] == 0:
                n += 1
    # firewalld's own forward chain (inet table) ends in a reject and sees the same bridged frames: lab bridges and the web
    # access bridge belong to no zone, so two lab devices could not reach each other (Fedora VM, 12-14). Trusting them opens
    # no way to the host: it has no address there (the web access gateway is inside its namespace), no IPv6 and no ARP
    # answer (linkend). Runtime and permanent, as the clouds' bindings: a firewalld reload keeps them; removal takes both
    filtered = any(_read(os.path.join(proc, "net", "bridge", k)) == "1" for k in ("bridge-nf-call-iptables", "bridge-nf-call-ip6tables"))
    if (remove or filtered) and host.firewalld_on(run):    # no firewall-cmd start a minute where it is moot
        for p in ("nb+", "evm+"):
            for perm in ([], ["--permanent"]):
                if remove:
                    n += run(["firewall-cmd", *perm, "--zone=trusted", f"--remove-interface={p}"])[0] == 0
                elif run(["firewall-cmd", *perm, "--zone=trusted", f"--query-interface={p}"])[0] != 0 \
                        and run(["firewall-cmd", *perm, "--zone=trusted", f"--add-interface={p}"])[0] == 0:
                    n += 1
        if n:
            durable.sync_folder(durable.FIREWALLD_ZONES)     # firewalld writes the zone in place, unsynced (LF-12)
    return n


# A host's own network manager leaves twinax's interfaces alone (audit 12-14, E2:LIVE-07: dhcpcd in master mode took a cloud's
# veth ends, leased a LAN address on them and added a default route; systemd-networkd with a catch-all .network started
# DHCP on every lab tap and cloud bridge). NetworkManager needs nothing: it leaves links made outside it as they are.
NETWORKD = "/run/systemd/network/00-twinax.network"       # /run: written by the agent, gone with it and at every boot;
DHCPCD = "/etc/dhcpcd.conf"                                # 00-: before any other file (netplan's 10-, a catch-all's 99-)
_DHCPCD_MARK = ("# twinax lab: its own interfaces (the agent adds this and removes it with the package)", "# end twinax lab")


def managers_leave(run, root="/", remove=False):
    """Tells systemd-networkd (when the host runs systemd) and dhcpcd (when its file exists) to leave twinaxnames.HOST_GLOBS
    alone, and reloads the one that runs; `remove`: takes both out. Never raises. -> what changed (names, for the log)."""
    import twinaxnames
    if root == "/" and os.geteuid() != 0:                      # only the agent (root) changes the host's files, never a test
        return []
    done, globs = [], " ".join(twinaxnames.HOST_GLOBS)
    nd = os.path.join(root, NETWORKD.lstrip("/"))
    want = ("# twinax lab: systemd-networkd never configures its interfaces (written by its agent)\n"
            f"[Match]\nName={globs}\n\n[Link]\nUnmanaged=yes\n")
    try:
        if remove:
            with contextlib.suppress(OSError):
                os.unlink(nd + ".tmp")
            if os.path.exists(nd):
                os.unlink(nd)
                done.append("networkd")
        elif os.path.isdir(os.path.join(root, "run/systemd/system")) and _read(nd) != want.strip():
            os.makedirs(os.path.dirname(nd), exist_ok=True)
            with open(nd + ".tmp", "w") as f:
                f.write(want)
            os.replace(nd + ".tmp", nd)
            done.append("networkd")
    except OSError as e:
        sys.stderr.write(f"systemd-networkd not told: {e}\n")
    if "networkd" in done and run(["systemctl", "is-active", "-q", "systemd-networkd"])[0] == 0:
        run(["networkctl", "reload"])
    dc = os.path.realpath(os.path.join(root, DHCPCD.lstrip("/")))    # a link to the real file stays a link
    if remove:
        with contextlib.suppress(OSError):                     # a write cut by a signal
            os.unlink(dc + ".twinax.tmp")
    try:
        with open(dc) as f:
            text = f.read()
    except (OSError, ValueError):                              # no dhcpcd here, or a file that is not text: left as it is
        return done
    lines, keep, inside, found = text.split("\n"), [], False, None
    for l in lines:                                            # our block out (also a half-written one), the rest untouched
        if l == _DHCPCD_MARK[0]:
            inside, found = True, len(keep)
        elif inside and (l == _DHCPCD_MARK[1] or l.startswith("denyinterfaces ")):
            inside = l != _DHCPCD_MARK[1]
        else:
            inside = False
            keep.append(l)
    new = "\n".join(keep)
    if found is not None and not any(keep[found:]):            # it was at the end: the blank line we put before it goes with it
        new = new.rstrip("\n") + "\n"
    if not remove:
        ours, rows = [_DHCPCD_MARK[0], f"denyinterfaces {globs}", _DHCPCD_MARK[1]], new.split("\n")
        # before the first line that opens a section: dhcpcd ignores a deny list inside one (if-options.c, case 'Z'; E2-N5)
        at = next((i for i, l in enumerate(rows) if re.match(r"\s*(interface|ssid|profile)(\s|$)", l)
                   and not (i and rows[i - 1].endswith("\\"))), None)
        new = new.rstrip("\n") + "\n\n" + "\n".join(ours) + "\n" if at is None else "\n".join(rows[:at] + ours + rows[at:])
    if new != text:
        try:
            st = os.stat(dc)
            with open(dc + ".twinax.tmp", "w") as f:
                f.write(new)
            os.chmod(dc + ".twinax.tmp", st.st_mode & 0o7777)
            os.replace(dc + ".twinax.tmp", dc)
            done.append("dhcpcd")
            if any(os.path.exists(os.path.join(root, s)) for s in ("run/dhcpcd/sock", "var/run/dhcpcd/sock", "run/dhcpcd.sock")):
                run(["dhcpcd", "-n"])                          # master mode only (its socket): reads its file again; a per-
                                                               # interface dhcpcd never touches twinax's links
        except OSError as e:
            sys.stderr.write(f"dhcpcd not told: {e}\n")
    return done


def lan_dns(dns):
    """The name servers handed to a NAT cloud's devices that sit inside the LAN ranges its rules keep them off."""
    import ipaddress
    nets = [ipaddress.ip_network(n) for n in LAN]
    out = []
    for a in dns or ():
        try:
            if any(ipaddress.ip_address(a) in n for n in nets):
                out.append(a)
        except ValueError:
            pass
    return out


def ipt_rules(kind, bridge, net, out_if=None, block_lan=True, dns=()):
    """[(table, rule)] of one cloud, in insertion order (each is inserted on top, so the last listed is checked first).
    `dns`: the name servers its DHCP hands out; one inside the LAN stays reachable on port 53 (audit 12-13, E2-02: the
    host's resolver is the home router, and the LAN block left NAT devices without names)."""
    est = ["-m", "conntrack", "--ctstate", "RELATED,ESTABLISHED", "-j", "ACCEPT"]
    rules = _ipt_rules(kind, bridge, net, out_if, block_lan, dns, est)
    # last, so checked first: the cloud's own devices reach each other where bridged frames pass FORWARD (E2-10, BRIDGED)
    return rules + [("filter", ["FORWARD", "-i", bridge, "-o", bridge, "-j", "ACCEPT"])] if rules else rules


def _forward_accepts(kind, bridge, net, out_if=None):
    """The accepts a cloud needs in iptables FORWARD beside its own nft table, which keeps its LAN block and its rejects."""
    return [r for t, r in ipt_rules(kind, bridge, net, out_if, False) if r[0] == "FORWARD" and r[-1] == "ACCEPT"] \
        if kind in ("nat", "shared-mac") else []


def _ipt_rules(kind, bridge, net, out_if, block_lan, dns, est):
    if kind == "nat":
        rules = [("nat", ["POSTROUTING", "-s", net, "!", "-d", net, "-j", "MASQUERADE"]),
                 ("filter", ["FORWARD", "-o", bridge, *est]),
                 ("filter", ["FORWARD", "-i", bridge, "-j", "ACCEPT"])]
        if block_lan:                       # the internet, but not the user's LAN, nor the host apart from DHCP and ping
            rules += [("filter", ["FORWARD", "-i", bridge, "-d", n, "-j", "REJECT"]) for n in LAN]
            rules += [("filter", ["INPUT", "-i", bridge, "-j", "REJECT"]),
                      ("filter", ["INPUT", "-i", bridge, "-p", "icmp", "-j", "ACCEPT"]),
                      ("filter", ["INPUT", "-i", bridge, "-p", "udp", "--dport", "67", "-j", "ACCEPT"]),
                      ("filter", ["INPUT", "-i", bridge, *est])]
            rules += [("filter", [chain, "-i", bridge, "-d", a, "-p", p, "--dport", "53", "-j", "ACCEPT"])
                      for a in lan_dns(dns) for chain in ("FORWARD", "INPUT") for p in ("udp", "tcp")]
        else:
            rules += [("filter", ["INPUT", "-i", bridge, "-p", "udp", "--dport", "67", "-j", "ACCEPT"])]
        return rules
    if kind == "shared-mac":                # out of its card only; the host stays reachable from the lab
        return [("nat", ["POSTROUTING", "-s", net, "-o", out_if, "-j", "MASQUERADE"]),
                ("filter", ["FORWARD", "-i", bridge, "-j", "REJECT"]),
                ("filter", ["FORWARD", "-i", bridge, "-o", out_if, "-j", "ACCEPT"]),
                ("filter", ["FORWARD", "-i", out_if, "-o", bridge, *est]),
                ("filter", ["INPUT", "-i", bridge, "-j", "ACCEPT"])]
    if kind == "private":                   # nothing routed in or out; of the host, its DHCP, names and ping only: the bridge is
        return [("filter", ["FORWARD", "-i", bridge, "-j", "REJECT"]),     # the machine's, shared by every lab using
                ("filter", ["FORWARD", "-o", bridge, "-j", "REJECT"]),     # it, and accepted all (audit 12-13, E2-05)
                ("filter", ["INPUT", "-i", bridge, "-j", "REJECT"]),
                ("filter", ["INPUT", "-i", bridge, "-p", "icmp", "-j", "ACCEPT"]),
                ("filter", ["INPUT", "-i", bridge, "-p", "udp", "--dport", "67", "-j", "ACCEPT"]),
                ("filter", ["INPUT", "-i", bridge, "-p", "udp", "--dport", "53", "-j", "ACCEPT"]),
                ("filter", ["INPUT", "-i", bridge, "-p", "tcp", "--dport", "53", "-j", "ACCEPT"]),
                ("filter", ["INPUT", "-i", bridge, "-m", "conntrack", "--ctstate", "RELATED,ESTABLISHED", "-j", "ACCEPT"])]
    return []


def nft_rules(kind, bridge, net, out_if=None, block_lan=True, dns=()):
    """The same rules as one nftables table of the cloud's own (`ip <bridge>`), deleted whole when the cloud goes. Other
    tables' drops still apply (a drop anywhere is final); the rejects here are final too."""
    lan = ", ".join(LAN)
    own = f'iifname "{bridge}" oifname "{bridge}" accept; '      # its own bridged frames first (E2-10, BRIDGED)
    chains = []
    if kind == "nat":
        chains.append(f"chain postrouting {{ type nat hook postrouting priority 100; ip saddr {net} ip daddr != {net} masquerade; }}")
        if block_lan:
            ns = ", ".join(lan_dns(dns))
            names = f'iifname "{bridge}" ip daddr {{ {ns} }} meta l4proto {{ udp, tcp }} th dport 53 accept; ' if ns else ""
            chains.append(f'chain forward {{ type filter hook forward priority 0; {own}{names}iifname "{bridge}" ip daddr {{ {lan} }} reject; }}')
            chains.append(f'chain input {{ type filter hook input priority 0; iifname "{bridge}" ct state established,related accept; '
                          f'iifname "{bridge}" ip protocol icmp accept; iifname "{bridge}" udp dport 67 accept; {names}'
                          f'iifname "{bridge}" reject; }}')
        else:                               # DHCP from the lab, as iptables' rule set says (audit 12-08, M36)
            chains.append(f'chain input {{ type filter hook input priority 0; iifname "{bridge}" udp dport 67 accept; }}')
    elif kind == "shared-mac":
        chains.append(f'chain postrouting {{ type nat hook postrouting priority 100; ip saddr {net} oifname "{out_if}" masquerade; }}')
        chains.append(f'chain forward {{ type filter hook forward priority 0; {own}iifname "{bridge}" oifname != "{out_if}" reject; }}')
    elif kind == "private":
        chains.append(f'chain forward {{ type filter hook forward priority 0; {own}iifname "{bridge}" reject; oifname "{bridge}" reject; }}')
        chains.append(f'chain input {{ type filter hook input priority 0; iifname "{bridge}" ct state established,related accept; '
                      f'iifname "{bridge}" ip protocol icmp accept; iifname "{bridge}" udp dport 67 accept; '
                      f'iifname "{bridge}" meta l4proto {{ udp, tcp }} th dport 53 accept; iifname "{bridge}" reject; }}')
    return f"table ip {bridge} {{\n" + "\n".join("  " + c for c in chains) + "\n}\n" if chains else ""


# ---------------------------------------------------------------- the clouds of this machine
DIRECT_MADE = 2       # the filter set a wired card's cloud is made with; one made with an older set is made again (E2-16)


class Clouds:
    """Makes and takes down this machine's clouds. Every command goes through `run(cmd) -> (rc, output)`; `cards_of()`
    and `spawn(unit, argv)` / `stop(unit)` can be given (tests: network namespaces without systemd)."""

    def __init__(self, run, sysfs=SYSFS, path=None, state_dir=STATE_DIR, proc="/proc/sys", cards_of=None, spawn=None,
                 stop=None, lease_dir=LEASE_DIR, run_dir=RUN_DIR, settings=SETTINGS):
        self.run, self.sysfs, self.path, self.state_dir, self.proc = run, sysfs, path, state_dir, proc
        self.cards_of = cards_of or (lambda: cards(self.sysfs, self.run))
        self.spawn = spawn or self._systemd_run
        self.pid_wait_s = 1.0 if spawn is None else 0.0    # a real unit: its dnsmasq writes its pid file a moment after
        self.stop_unit = stop or (lambda unit: self.run(["systemctl", "stop", unit]))
        self.lease_dir, self.run_dir, self.settings = lease_dir, run_dir, settings
        self.fw = None
        self.dhcp_extra = ()
        self.lock = threading.RLock()       # two starts wiring at once make one cloud, never two halves of it

    # ---- state: what each cloud changed, so it can be put back exactly
    def _state(self):
        try:
            with open(os.path.join(self.state_dir, "clouds.json")) as f:
                st = json.load(f)
            return st if isinstance(st, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, st):
        os.makedirs(self.state_dir, exist_ok=True)
        tmp = os.path.join(self.state_dir, f"clouds.json.{os.getpid()}.tmp")
        with open(tmp, "w") as f:
            json.dump(st, f)
        os.replace(tmp, os.path.join(self.state_dir, "clouds.json"))

    @contextlib.contextmanager
    def _state_locked(self):
        """The record read, changed and written under one flock: the agent and the master's NAT switch (core, another
        process) both write it, and a change made in between is never lost. Never nested (a second flock would wait)."""
        os.makedirs(self.state_dir, exist_ok=True)
        with open(os.path.join(self.state_dir, "clouds.lock"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            st = self._state()
            yield st
            self._save(st)

    def _remember(self, bridge, **info):
        with self._state_locked() as st:
            st[bridge] = {**st.get(bridge, {}), **info}

    def _forget(self, bridge):
        with self._state_locked() as st:
            st.pop(bridge, None)

    # ---- small host helpers
    def _ok(self, cmd):
        return self.run(cmd)[0] == 0

    def _exists(self, dev):
        return os.path.exists(os.path.join(self.sysfs, dev))

    def _sys(self, rel, val):
        try:
            with open(os.path.join(self.proc, rel), "w") as f:
                f.write(val)
            return True
        except OSError:
            return False

    def _ports(self, bridge):
        try:
            return set(os.listdir(os.path.join(self.sysfs, bridge, "brif")))
        except OSError:
            return set()

    def _bridge(self, b, mtu=None):
        """A cloud's bridge with the lab bridges' settings (every L2 control frame the kernel lets through, no snooping)."""
        if not self._exists(b):
            if not self._ok(["ip", "link", "add", "name", b, *(["mtu", str(mtu)] if mtu else []), "type", "bridge"]) \
                    and not self._exists(b):                       # made meanwhile by the master's own NAT switch: fine
                return False
        self._sys(f"net/ipv6/conf/{b}/disable_ipv6", "1")
        for key, vals in (("group_fwd_mask", ("65535", "65528")), ("multicast_snooping", ("0",))):
            for val in vals:
                try:
                    with open(os.path.join(self.sysfs, b, "bridge", key), "w") as f:
                        f.write(val)
                    break
                except OSError:
                    continue
        return self._ok(["ip", "link", "set", "dev", b, "up"])

    def _addr(self, b, cidr):
        rc, out = self.run(["ip", "-4", "-o", "addr", "show", "dev", b])
        if f" {cidr} " not in f" {out} ".replace("\n", " "):
            self.run(["ip", "addr", "add", cidr, "dev", b])
        rc, out = self.run(["ip", "-4", "-o", "addr", "show", "dev", b])
        return cidr.split("/")[0] in out

    def _routes(self, mine=None):
        """IPv4 networks the host uses (its routes, its addresses), other than the cloud's own bridge."""
        import ipaddress
        nets = []
        for cmd in (["ip", "-4", "-o", "route", "show", "table", "all"], ["ip", "-4", "-o", "addr", "show"]):
            rc, out = self.run(cmd)
            for line in out.splitlines() if rc == 0 else ():
                if mine and re.search(rf"\b(dev\s+)?{re.escape(mine)}\b", line):
                    continue
                for tok in re.findall(r"\b\d+\.\d+\.\d+\.\d+(?:/\d+)?\b", line):
                    try:
                        n = ipaddress.ip_network(tok, strict=False)
                    except ValueError:
                        continue
                    if n.prefixlen >= 8 and not n.is_loopback:      # wider: a default route in halves (a VPN's 0.0.0.0/1)
                        nets.append(n)
        return nets

    def _subnet(self, cid, prefer, bridge):
        """172.29.<n>.0/24 for a private or Wi-Fi cloud: the preferred one, else the next no route or address of the host
        overlaps, in the ranges of POOLS one after another. The same answer every time on the same host (no counter kept anywhere)."""
        import ipaddress
        used = self._routes(mine=bridge)
        span = list(POOL)
        start = span.index(prefer) if prefer in span else zlib.crc32(cid.encode()) % len(span)
        for pool in POOLS:
            for i in range(len(span)):
                n = ipaddress.ip_network(f"{pool}.{span[(start + i) % len(span)]}.0/24")
                if not any(n.overlaps(u) for u in used):
                    return n
        return None

    def _firewall(self):
        if self.fw is None:
            self.fw = firewall(self.run) or ""
        return self.fw

    def _zone(self, action, bridge):
        """A bridge into firewalld's trusted zone, or out of it; permanent too: a firewalld reload keeps it. Off by now: its
        tool can do neither, and waits; what it kept goes at an agent's start (forget_stale). -> was it asked?"""
        if not host.firewalld_on(self.run):
            return False
        for perm in ([], ["--permanent"]):
            self.run(["firewall-cmd", *perm, "--zone=trusted", f"--{'add' if action == 'add' else 'remove'}-interface={bridge}"])
        durable.sync_folder(durable.FIREWALLD_ZONES)         # firewalld writes the zone in place, unsynced (LF-12)
        return True

    def _trust_bridged(self, b):
        """A cloud that only bridges (a card, a host TAP, a UDP tunnel) has no address here and no rules of its own, but where
        the kernel gives bridged frames to the firewall, firewalld's forward chain rejects those of a bridge in no zone."""
        if self._firewall() == "firewalld" and not (self._state().get(b) or {}).get("trusted") and self._zone("add", b):
            self._remember(b, trusted=True)

    def _fw(self, action, kind, bridge, net, out_if=None, block_lan=True, dns=()):
        """Add or remove one cloud's rules through the machine's own firewall. -> True when they are in place / gone."""
        fw = self._firewall()
        ok = True
        if fw == "firewalld":                                 # the cloud's bridge is trusted there (forwarding, DHCP)
            self._zone(action, bridge)
        if fw in ("firewalld", "nftables") and self._ok(["nft", "--version"]):
            text = nft_rules(kind, bridge, net, out_if, block_lan, dns)
            if action == "add" and text:
                # one transaction: the old table goes and the new one comes together (`table` first, so the delete
                # never fails on a first add). Deleted, then loaded, the cloud ran a moment with no rules, and with
                # none at all when the load failed (audit 12-13, E2-15)
                os.makedirs(self.state_dir, exist_ok=True)
                f = os.path.join(self.state_dir, f"{bridge}.nft")
                with open(f, "w") as fh:
                    fh.write(f"table ip {bridge} {{}}\ndelete table ip {bridge}\n" + text)
                ok = self._ok(["nft", "-f", f])
                if self._forward_drops():
                    for r in _forward_accepts(kind, bridge, net, out_if):
                        if not self._ok(["iptables", "-w", "-C", *r]):
                            ok = self._ok(["iptables", "-w", "-I", *r]) and ok
            else:
                self.run(["nft", "delete", "table", "ip", bridge])
                for r in _forward_accepts(kind, bridge, net, out_if):
                    for _ in range(16):
                        if not self._ok(["iptables", "-w", "-D", *r]):
                            break
            return ok
        if fw in ("iptables", "firewalld"):
            rules = ipt_rules(kind, bridge, net, out_if, block_lan, dns)
            if action == "del" and kind == "private":     # a private cloud made before E2-05 accepted the whole host
                rules = rules + [("filter", ["INPUT", "-i", bridge, "-j", "ACCEPT"])]
            for table, r in rules:
                present = self._ok(["iptables", "-w", "-t", table, "-C", *r])
                if action == "add" and not present:
                    ok = self._ok(["iptables", "-w", "-t", table, "-I", *r]) and ok
                if action == "del":
                    for _ in range(16):
                        if not self._ok(["iptables", "-w", "-t", table, "-D", *r]):
                            break
            return ok
        return action == "del" or kind == "private"         # no firewall tool: nothing to add (a private one then has the
                                                            # host as open as the machine's other interfaces)

    def _forward_drops(self):
        """Docker beside firewalld: it sets iptables' FORWARD policy to DROP, and a drop in one table is final whatever our
        own table and the trusted zone accept (final audit, Duet A-704)."""
        rc, out = self.run(["iptables", "-w", "-S", "FORWARD"])
        return rc == 0 and "-P FORWARD DROP" in out

    def _fw_holds(self, kind, bridge, net, out_if, block_lan, dns):
        """Are one cloud's rules still there? A reload of the host's firewall flushes them all: the first and the last tell."""
        if self._firewall() in ("firewalld", "nftables") and self._ok(["nft", "--version"]):
            return self._ok(["nft", "list", "table", "ip", bridge]) and (not self._forward_drops() or all(
                self._ok(["iptables", "-w", "-C", *r]) for r in _forward_accepts(kind, bridge, net, out_if)))
        rules = ipt_rules(kind, bridge, net, out_if, block_lan, dns) if self._firewall() else []
        return all(self._ok(["iptables", "-w", "-t", t, "-C", *r]) for t, r in (rules[0], rules[-1])) if rules else True

    def _ruled(self):
        """{bridge: what is kept of it}: the clouds that are there and have firewall rules of their own."""
        return {b: i for b, i in self._state().items() if i.get("made") is True and i.get("net")
                and i.get("kind") in ("nat", "shared-mac", "private") and self._exists(b)}

    def _loose(self):
        """The clouds that only bridge and that firewalld was not told of."""
        return [b for b, i in sorted(self._state().items()) if i.get("kind") in ("direct", "relay") and i.get("made")
                and not i.get("trusted") and self._exists(b)]

    def rules_back(self):
        """Every minute: the rules of each cloud that a firewall reload took away are put back, and follow the firewall the
        host runs now. The labs lost the internet, and the LAN block with it, until a device started (Duet A-705).
        -> the bridges whose rules were put again."""
        if not self._ruled() and not self._loose():
            return []
        now = firewall(self.run) or ""              # asked, and the rules looked at, without the lock: a start needs it
        args = lambda b, i: (i["kind"], b, i["net"], i.get("out"), bool(i.get("block_lan", True)), i.get("dns") or [])
        if now == self.fw and all(self._fw_holds(*args(b, i)) for b, i in self._ruled().items()) \
                and not (now == "firewalld" and self._loose()):
            return []
        with self.lock:
            was, done = self.fw, []
            for b, i in sorted(self._ruled().items()):
                a = args(b, i)
                if was and now and was != now:                      # another firewall runs: what we gave the first one goes
                    self.fw = was
                    self._fw("del", *a)
                self.fw = now or was
                if self._fw_holds(*a):
                    continue
                self._fw("del", *a)                                 # a rest of them would leave the order wrong
                self._fw("add", *a)
                if (self._state().get(b) or {}).get("made") is not True:
                    self._fw("del", *a)                             # the server's NAT switch took it down meanwhile
                done.append(b)
            self.fw = now or was
            for b in self._loose():
                self._trust_bridged(b)                              # firewalld was switched on after the cloud was made
            return done

    def _dns(self):
        for f in ("/run/systemd/resolve/resolv.conf", "/etc/resolv.conf"):
            got = [l.split()[1] for l in _read(f).splitlines() if l.startswith("nameserver") and len(l.split()) > 1
                   and not l.split()[1].startswith("127.") and ":" not in l.split()[1]]
            if got:
                return got[:2]
        return []

    def _pidfile(self, b):
        return os.path.join(self.run_dir, f"dnsmasq.twinax-{b}.pid")

    def leases(self, b):
        return os.path.join(self.lease_dir, f"dnsmasq.twinax-{b}.leases")

    def _dhcp_pid(self, b):
        try:
            pid = int(_read(self._pidfile(b)))
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                return pid if f"--interface={b}".encode() in f.read() else None
        except (OSError, ValueError):
            return None

    def _dhcp(self, b, lo, hi, gw, dns=None):
        """The cloud's DHCP server: a unit of its own (twinaxcloud-dhcp-<bridge>, restarted when it fails), never a daemon
        on its own: a dnsmasq that died left the cloud without addresses until the cloud was made again (full review
        12-06, B9)."""
        unit, names_by = f"twinaxcloud-dhcp-{b}", "--dhcp-option=6," + ",".join(dns or self._dns() or ["1.1.1.1"])
        pid = self._dhcp_pid(b)
        if pid:
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    if names_by.encode() in f.read().split(b"\0"):
                        return True
            except OSError:
                pass                               # ended this moment: started again below
            self._dhcp_stop(b, unit)               # it hands out name servers this machine no longer uses (re-audit 12-14,
            self._remember(b, dhcp=None)           # E2-N3); the addresses it gave stay in its lease file
        if (self._state().get(b) or {}).get("dhcp") == unit and self._ok(["systemctl", "is-active", "--quiet", unit]):
            return True                            # started a moment ago, its pid file not written yet: never a second start that
                                                   # fails on the name, then a stop and start of the first (review of B9, item 13)
        os.makedirs(self.lease_dir, exist_ok=True)
        os.makedirs(self.run_dir, exist_ok=True)
        argv = ["dnsmasq", "--keep-in-foreground", "--conf-file=/dev/null", "--port=0", f"--interface={b}", "--bind-interfaces",
                "--except-interface=lo", f"--dhcp-range={lo},{hi},255.255.255.0,12h", f"--dhcp-option=3,{gw}",
                names_by, f"--pid-file={self._pidfile(b)}",
                f"--dhcp-leasefile={self.leases(b)}", *self.dhcp_extra]
        self._remember(b, dhcp=unit)
        ok = self.spawn(unit, argv)
        if not ok:
            self._stop_quiet(unit)                 # a unit of that name left failed or half there: once more, cleanly
            ok = self.spawn(unit, argv)
        if not ok:
            self.why = NO_DHCP if not shutil.which("dnsmasq") else "its address service (dnsmasq) did not start"
        if ok:
            import time
            end = time.monotonic() + self.pid_wait_s
            while not self._dhcp_pid(b) and time.monotonic() < end:
                time.sleep(0.05)                   # its pid file: what the NAT view and the next device's start read
        return ok

    def _stop_quiet(self, unit):
        try:
            self.stop_unit(unit)
        except Exception:
            pass

    def _dhcp_stop(self, b, unit=None):
        import signal
        import time
        # its unit by its fixed name, record or not: a lost record left twinaxcloud-dhcp-<b> running on a deleted bridge (item 13)
        self._stop_quiet(unit or f"twinaxcloud-dhcp-{b}")
        pid = self._dhcp_pid(b)                    # one an older agent started as a daemon of its own
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                return
            for _ in range(40):                    # gone before the bridge is: never a dnsmasq left on a deleted interface
                if not os.path.exists(f"/proc/{pid}"):
                    break
                time.sleep(0.05)

    def _systemd_run(self, unit, argv):
        return self._ok(["systemd-run", f"--unit={unit}", "--quiet", "--collect", "-p", "Restart=on-failure",
                         "-p", "RestartSec=1", *argv])

    # ---- what a tag is on this machine
    def _nat_bridge(self):
        """An existing bridge that holds the NAT gateway's address (core's NAT cloud on pnet9): that one, never a
        second NAT network of the same addresses."""
        rc, out = self.run(["ip", "-4", "-o", "addr", "show"])
        for line in out.splitlines() if rc == 0 else ():
            m = re.match(r"\d+:\s+(\S+)\s+inet\s+" + re.escape(NAT_GW) + r"/", line)
            if m and m.group(1) != names(NAT)["bridge"] and os.path.isdir(os.path.join(self.sysfs, m.group(1), "bridge")):
                return m.group(1)
        return None

    def resolve(self, tag):
        """("bridge", name) for a host bridge used as it is, ("cloud", id, detail) for one twinax makes, None when this
        machine has nothing for the tag."""
        tag = str(tag or "")
        table = read(self.path) if self.path else {}
        if tag in table:
            return ("bridge", table[tag]) if is_bridge(table[tag], self.sysfs) else None
        have = None
        if tag == DEFAULT:
            dev = default_route_dev(self.run)
            if dev and is_bridge(dev, self.sysfs):
                return ("bridge", dev)
            have = self.cards_of()
            d = next((c for c in have if c.get("default")), None)
            if not d:
                return None
            tag = CARD + d["iface"]
        m = PNET.fullmatch(tag)
        if m:
            if is_bridge(tag, self.sysfs):                    # the host's own pnet bridge, while it is there
                return ("bridge", tag)
            have = have if have is not None else self.cards_of()
            tag = map_legacy(int(m.group(1)), have)
        p = parse(tag)
        if p is None:
            return None
        if p[0] in ("card", "lan"):                       # lan: this machine's card on that network, made as that card
            have = have if have is not None else self.cards_of()
            c = next((c for c in have if (c["iface"] == p[1] if p[0] == "card" else p[1] in (c.get("nets") or ()))), None)
            if c is None:
                return None
            return ("bridge", c["bridge"]) if c.get("bridge") else ("cloud", CARD + c["iface"], c)
        if p[0] == "nat":
            old = self._nat_bridge()
            if old:
                return ("bridge", old)
        if p[0] == "tap" and not self._exists(p[1]):
            return None
        return ("cloud", tag, p)

    def ensure(self, tag):
        """The bridge a device's port joins for `tag`, the cloud made first when it is not there yet; None when this
        machine has nothing for it or it could not be made (logged, never raised: the port then stays unplugged)."""
        try:
            with self.lock:
                return self._ensure(tag)
        except Exception:
            _log().exception("cloud %s: could not be made on this machine", tag)
        return None

    def _ensure(self, tag):
        r = self.resolve(tag)
        if r is None:
            return None
        if r[0] == "bridge":
            return r[1]
        _, cid, detail = r
        n = names(cid)
        kind = parse(cid)[0]
        if kind == "card":
            ok = self._direct(cid, n, detail) if method_of(detail) == "direct" else self._routed(cid, n, "shared-mac", detail)
        elif kind in ("nat", "private"):
            ok = self._routed(cid, n, kind, None)
        else:
            ok = self._relay(cid, n, detail)
        if ok:
            return n["bridge"]
        _log().warning("cloud %s: could not be made on this machine%s", cid, f": {self.why}" if kind in ("nat", "private", "card") and self.why else "")
        if not self._ports(n["bridge"]) - {n["up"], n["relay"]}:       # half made and nobody on it: nothing left behind
            self._teardown(n["bridge"], self._state().get(n["bridge"]) or {})
        return None

    # ---- wired card: devices are machines of their own on the card's LAN
    def _direct(self, cid, n, card):
        """bridge <- <b>u == <b>p -> card, by tc actions on <b>p and the card (no eBPF object, no qdisc on the card's way
        out: a clsact is added once and never deleted, as the cables do):
          card ingress   every frame is also mirrored into the cloud (the bridge keeps what is for a device)
          card egress    every frame the host sends is also mirrored in (the host reaches the devices)
          <b>p ingress   to the card's own MAC: into the host only (marked as the host's: <b>p's own MAC is another);
                         a pause frame (01:80:c2:00:00:01): dropped;
                         other group addresses: into the host and out; the rest: out
        A frame the lab sends carries MARK, and the card's filters pass marked frames untouched: nothing comes back."""
        b, up, peer, card_if = n["bridge"], n["up"], n["peer"], card["iface"]
        st = self._state().get(b) or {}
        self._trust_bridged(b)
        if st.get("made") == DIRECT_MADE and self._exists(b) and self._exists(peer) and self._mirrors(card_if, peer):
            return True                     # else rebuilt: a USB card probed again, a driver reloaded, a resume took the card's filters
        mac = (card.get("mac") or _read(os.path.join(self.sysfs, card_if, "address"))).lower()
        mtu = _read(os.path.join(self.sysfs, card_if, "mtu")) or "1500"
        self._remember(b, id=cid, kind="direct", card=card_if)
        if not self._bridge(b, mtu):
            return False
        if not self._exists(up):
            if not self._ok(["ip", "link", "add", "name", up, "mtu", mtu, "type", "veth", "peer", "name", peer, "mtu", mtu]) \
                    and not self._exists(peer):
                return False
        for d in (up, peer):
            self._sys(f"net/ipv6/conf/{d}/disable_ipv6", "1")
        self.run(["ip", "link", "set", "dev", up, "master", b])
        self.run(["tc", "qdisc", "add", "dev", peer, "clsact"])
        mark = ["action", "skbedit", "mark", str(MARK), "pipe"]
        cmds = [["tc", "filter", "replace", "dev", peer, "ingress", "pref", "1", "handle", "1", "flower", "dst_mac", mac,
                 *mark, "action", "skbedit", "ptype", "host", "pipe", "action", "mirred", "ingress", "redirect", "dev", card_if],
                # a lab device's pause frames never reach the real LAN, whether the bridge's mask or the flood mirror
                # (flood_cmds) brought them here: the real switch stopped sending to this server (audit 12-13, E2-16).
                # LACP, LLDP and STP still pass: a lab device bundles with or sees a real switch through its cloud
                ["tc", "filter", "replace", "dev", peer, "ingress", "pref", "2", "handle", "1", "flower",
                 "dst_mac", "01:80:c2:00:00:01", "action", "drop"],
                ["tc", "filter", "replace", "dev", peer, "ingress", "pref", "3", "handle", "1", "flower",
                 "dst_mac", "01:00:00:00:00:00/01:00:00:00:00:00", *mark,
                 "action", "mirred", "ingress", "mirror", "dev", card_if, "pipe", "action", "mirred", "egress", "redirect", "dev", card_if],
                ["tc", "filter", "replace", "dev", peer, "ingress", "pref", "4", "handle", "1", "matchall", *mark,
                 "action", "mirred", "egress", "redirect", "dev", card_if]]
        self.run(["tc", "qdisc", "add", "dev", card_if, "clsact"])          # fails harmlessly when the card has one
        self.run(["tc", "filter", "del", "dev", peer, "ingress"])          # a rebuild or a half-made one: a matchall filter
        for hook in ("ingress", "egress"):                                  # is never replaced by itself ("File exists")
            for pref in (CARD_PREF, CARD_PREF + 1):
                self.run(["tc", "filter", "del", "dev", card_if, hook, "pref", str(pref)])
        for hook in ("ingress", "egress"):
            cmds += [["tc", "filter", "replace", "dev", card_if, hook, "pref", str(CARD_PREF), "handle", str(MARK), "fw", "action", "ok"],
                     ["tc", "filter", "replace", "dev", card_if, hook, "pref", str(CARD_PREF + 1), "handle", "1", "matchall",
                      "action", "mirred", "egress", "mirror", "dev", peer]]
        for c in cmds[:4]:
            if not self._ok(c):
                return False
        for d in (peer, up):
            self.run(["ip", "link", "set", "dev", d, "up"])
        before = self._promiscuity(card_if)  # always on: a capture's own promiscuity ends with the capture, devices' unicast not
        self.run(["ip", "link", "set", "dev", card_if, "promisc", "on"])
        after = self._promiscuity(card_if)
        raised = before is not None and after is not None and after > before
        self._remember(b, promisc_raised=bool(st.get("promisc_raised")) or raised)    # put back only what our command raised
        for c in cmds[4:]:                                                  # the card last: everything behind it is ready
            if not self._ok(c):
                self._undo_direct(b, self._state().get(b) or {})
                return False
        self._remember(b, made=DIRECT_MADE)
        return True

    def _mirrors(self, card_if, peer):
        """The card's filter that mirrors into this cloud is there (a card probed again or reloaded has none)."""
        rc, out = self.run(["tc", "filter", "show", "dev", card_if, "ingress", "pref", str(CARD_PREF + 1)])
        return rc == 0 and re.search(rf"\b{re.escape(peer)}\b", out) is not None

    def _promiscuity(self, dev):
        """The kernel's promiscuity count of `dev` (a capture holds one, `ip link set promisc on` one more); without the
        count, 1 when promiscuous mode was set by a command (what `ip link` shows), else 0; None when it cannot be read."""
        rc, out = self.run(["ip", "-d", "-o", "link", "show", "dev", dev])
        if rc != 0:
            return None
        m = re.search(r"\bpromiscuity (\d+)", out)
        if m:
            return int(m.group(1))
        m = re.search(r"<([^>]*)>", out)
        return None if m is None else int("PROMISC" in m.group(1).split(","))

    def _undo_direct(self, b, st):
        card_if = st.get("card")
        if card_if:
            for hook in ("ingress", "egress"):
                for pref in (CARD_PREF, CARD_PREF + 1):
                    self.run(["tc", "filter", "del", "dev", card_if, hook, "pref", str(pref)])
            if st.get("promisc_raised"):
                self.run(["ip", "link", "set", "dev", card_if, "promisc", "off"])
        self.run(["ip", "link", "del", "dev", b + "u"])

    # ---- NAT, private networks, Wi-Fi: a network of the cloud's own, routed by this machine
    def _setting(self, key):
        try:
            with open(self.settings) as f:
                return bool(json.load(f).get(key, True))
        except (OSError, ValueError, AttributeError):
            return True

    def _block_lan(self):
        return self._setting("block_lan")

    def _nat_on(self):
        """The master's NAT switch (on unless it was switched off; a member that was never told keeps NAT made on use)."""
        return self._setting("enabled")

    def _switch(self):
        try:
            with open(self.settings) as f:
                got = json.load(f)
            return got if isinstance(got, dict) else {}
        except (OSError, ValueError):
            return {}

    def _nat_kept(self):
        """Is the NAT cloud kept while no device uses it? Only when the master's settings file says `"enabled": true` in so
        many words: a file of other settings ({"block_lan": false}, documented above) is not the switch being on, and
        neither is a missing file (review of B10, item 11: such a member left the bridge, rules and DHCP behind), nor what
        a member was told (it makes NAT on use and lets it go)."""
        sw = self._switch()
        return sw.get("enabled") is True and not sw.get("member")

    def told(self, on, block_lan=True):
        """A member hears the server's NAT switch, at every heartbeat: written for its device starts when it is new. What
        already runs follows at the next pass (_follow): a heartbeat never waits for a firewall."""
        want = {"block_lan": bool(block_lan), "enabled": bool(on), "member": True}
        return self._switch() == want or self._tell(want)

    FOLLOW_EVERY_S = 30.0               # a NAT that could not be changed is tried again this often, not every 2 s pass

    def _follow(self):
        """A member's running NAT made what the server's switch says. Compared with what runs, not with what was told, so
        a change that was cut or failed is finished by a later pass."""
        sw, b = self._switch(), names(NAT)["bridge"]
        st = self._state().get(b) or {}
        if not sw.get("member") or st.get("kind") != "nat" or not self._exists(b):
            return
        on, block = self._nat_on(), self._block_lan()
        done = st.get("made") is True and bool(st.get("block_lan", True)) == block if on else not st.get("made")
        if done or \
                time.monotonic() - getattr(self, "_followed", -1e9) < self.FOLLOW_EVERY_S:
            return
        self._followed = time.monotonic()
        _log().info("the server's NAT switch is %s: the NAT network here follows", "on" if on else "off")
        if self._apply_nat(on):
            self._followed = -1e9

    why = ""                                  # the reason the last cloud could not be made, "" when it is not known

    def _routed(self, cid, n, kind, card):
        self.why = ""
        b = n["bridge"]
        st = self._state().get(b) or {}
        if kind == "nat":
            net, gw, lo, hi = NAT_NET, NAT_GW, *NAT_RANGE
        else:
            got = None
            if st.get("net") and self._exists(b):
                got = st["net"]
            else:
                num = parse(cid)[1] if kind == "private" else None
                prefer = 130 + num if num is not None and num < 125 else None
                sub = self._subnet(cid, prefer, b)
                got = str(sub) if sub else None
            if not got:
                return False
            net = got
            base = net.rsplit(".", 1)[0]
            gw, lo, hi = f"{base}.1", f"{base}.10", f"{base}.200"
        out_if = card["iface"] if card else None
        block = self._block_lan() if kind == "nat" else True
        # one list for the DHCP answer, the rules that let it through and their removal (E2-02). A resolver changed while the
        # cloud stays: the new one is handed out, and the old one stays let through, for the leases that name it, until the
        # cloud goes (E2-N3). None to be read at this moment (a link coming up): the ones given before
        was = st.get("dns") or []
        dns = (self._dns() or was[:2] or ["1.1.1.1"]) if kind in ("nat", "shared-mac") else []
        through = [*dns, *(a for a in was if a not in dns)]
        if kind == "nat" and (st.get("made") or "block_lan" in st) and bool(st.get("block_lan", True)) != block:
            # made, or begun and cut before it was whole (W7), with the other word, which a device start meets before the next pass (_follow): its rules go before that
            # word is written over, or nothing would ever remove them (readers 12-15, T1)
            self._remember(b, made="changing")
            self._teardown(b, st, keep_bridge=True)
        self._remember(b, id=cid, kind=kind, net=net, out=out_if, block_lan=block, dns=through)   # every accept added goes with it
        if kind == "nat" and not self._nat_on():          # switched off: a bridge for the devices, never the NAT itself
            return self._bridge(b)
        if not self._bridge(b) or not self._addr(b, f"{gw}/24"):
            return False
        if kind in ("nat", "shared-mac"):
            why = self._forward_on()
            if why:                                       # not wired: the cloud's setup is tried again, and said
                self.why = why
                _log().warning("cloud %s: %s", cid, why)
                return False
        if not self._fw("add", "shared-mac" if kind == "shared-mac" else kind, b, net, out_if, block, through):
            return False
        if kind in ("nat", "shared-mac") and not self._dhcp(b, lo, hi, gw, dns):
            return False
        self._remember(b, made=True)
        return True

    def nat(self, enable, block_lan=True):
        """The NAT cloud switched on or off from the master's settings (core's NAT switch)."""
        with self.lock:
            return self._nat(enable, block_lan)

    def tell(self, enable, block_lan=True):
        """Write the master's NAT switch for this machine's device starts, and change nothing that runs (the master's
        service start, when its switch was never written here: a missing file reads as on; audit 12-13, E2-01)."""
        return self._tell({"block_lan": bool(block_lan), "enabled": bool(enable)})

    def _tell(self, word):
        try:
            os.makedirs(os.path.dirname(self.settings), exist_ok=True)
            tmp = f"{self.settings}.{os.getpid()}.part"          # whole or not at all: a half file would read as "on"
            with open(tmp, "w") as f:
                json.dump(word, f)
            os.replace(tmp, self.settings)
            return True
        except OSError:
            return False

    def _nat(self, enable, block_lan):
        if not self.tell(enable, block_lan):         # the device starts read that file: NAT made beside another word is none
            self.why = f"its switch could not be written to {self.settings}"
            return False
        return self._apply_nat(enable)

    def _apply_nat(self, enable):
        n, b = names(NAT), names(NAT)["bridge"]
        if b in self._state():
            self._remember(b, made="changing")           # until its end: cut before that, it is done again (_follow)
        if enable:
            self._teardown(b, self._state().get(b) or {}, keep_bridge=True)
            return self._routed(NAT, n, "nat", None)
        held = bool(self._ports(b))                      # devices on it keep their cables: rules, DHCP
        self._teardown(b, self._state().get(b) or {"kind": "nat", "net": NAT_NET}, keep_bridge=held)   # and address go
        if held:
            self.run(["ip", "addr", "del", f"{NAT_GW}/24", "dev", b])
            self._remember(b, made=False)
        return True

    # ---- IP forwarding: what it was before the first routed cloud, put back when the last one goes (full review 12-06,
    # B10: a member that ran one NAT lab routed between all its networks for ever after)
    def _forward_file(self):
        return os.path.join(self.state_dir, "forward.json")

    def _forward_on(self):
        """Forwarding on for a routed cloud, its value before written down first. A record that cannot be written stops
        here, before forwarding changes: turned on without it, nothing could ever give the machine its own value back
        (Codex part 3, A20). -> "" or the sentence of why it was not turned on."""
        now = _read(os.path.join(self.proc, "net/ipv4/ip_forward"))
        if now != "1" and not os.path.exists(self._forward_file()):
            try:
                os.makedirs(self.state_dir, exist_ok=True)
                tmp = self._forward_file() + ".part"
                with open(tmp, "w") as f:
                    json.dump({"was": now or "0"}, f)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self._forward_file())
            except OSError as e:
                return f"this machine's IP forwarding was not turned on: its present value could not be written down ({e})"
        if now != "1":
            self._sys("net/ipv4/ip_forward", "1") or self.run(["sysctl", "-qw", "net.ipv4.ip_forward=1"])
        return ""

    def _forward_back(self):
        """After a routed cloud went: no other one left, forwarding goes back to what this machine had (only when the
        record says twinax turned it on), and only when nothing else on the machine routes now: a masquerade or source NAT
        rule of anyone else (the master's NAT switch, Docker, libvirt, a VPN) means forwarding is theirs too, so it stays
        on and the record goes (review of B10, item 8: the master's NAT devices lost their route)."""
        if any(v.get("kind") in ("nat", "shared-mac") for v in self._state().values() if isinstance(v, dict)):
            return
        try:
            with open(self._forward_file()) as f:
                was = str(json.load(f).get("was") or "0")
        except (OSError, ValueError, AttributeError):
            return
        other = self._others_route()
        if other:
            _log().info("IP forwarding stays on: %s routes through this machine too", other)
        elif was == "1" or not (self._sys("net/ipv4/ip_forward", was) or self._ok(["sysctl", "-qw", f"net.ipv4.ip_forward={was}"])):
            return
        try:
            os.remove(self._forward_file())
        except OSError:
            pass

    def _others_route(self):
        """Who else needs forwarding, once twinax's own cloud rules are gone: "" when nobody, else a short name. Read from
        the kernel's tables (nftables, then iptables), never from a product name; a table that cannot be read counts as
        someone (forwarding is never taken from under an unknown user)."""
        rc, out = self.run(["nft", "list", "ruleset"]) if shutil.which("nft") else (1, "")
        if rc == 0:
            for line in out.splitlines():
                if re.search(r"\b(masquerade|snat)\b", line):
                    return "a NAT rule (nftables)"
            return ""
        rc, out = self.run(["iptables", "-w", "-t", "nat", "-S"]) if shutil.which("iptables") else (1, "")
        if rc == 0:
            return "a NAT rule (iptables)" if re.search(r"-j (MASQUERADE|SNAT)\b", out) else ""
        return "" if not shutil.which("nft") and not shutil.which("iptables") else "a NAT table that could not be read"

    # ---- TAP and UDP cloud ports: a relay between the cloud's bridge and the host TAP or the UDP peer
    def _relay(self, cid, n, p):
        b, mine = n["bridge"], n["relay"]
        unit = f"twinaxcloud-{b}"
        self._remember(b, id=cid, kind="relay", unit=unit)
        self._trust_bridged(b)
        if not self._bridge(b):
            return False
        if (self._state().get(b) or {}).get("made") and self._exists(mine):
            return True
        argv = [sys.executable, os.path.abspath(__file__), "relay", b, mine,
                *(["tap", p[1]] if p[0] == "tap" else ["udp", str(p[1][0]), p[1][1], str(p[1][2])])]
        if not self.spawn(unit, argv):
            return False
        self._remember(b, made=True)
        return True

    # ---- taking down what no device uses
    def _teardown(self, b, st, keep_bridge=False):
        kind = st.get("kind")
        if kind is None and self._exists(b + "p"):          # no record (it was lost): find the card that mirrors into it
            for c in self.cards_of():
                if self._mirrors(c["iface"], b + "p"):          # "mirred (Egress Mirror to device <b>p)"
                    st, kind = {"card": c["iface"]}, "direct"   # promisc: left as it is (who raised it is unknown)
                    break
        if kind == "direct" or self._exists(b + "u"):
            self._undo_direct(b, st)
        elif kind in ("nat", "private", "shared-mac"):
            self._fw("del", kind, b, st.get("net") or NAT_NET, st.get("out"), st.get("block_lan", True), st.get("dns") or ())
            self._dhcp_stop(b, st.get("dhcp"))
            if st.get("dhcp"):
                self._remember(b, dhcp=None)
        elif kind == "relay" and st.get("unit"):
            self.stop_unit(st["unit"])
            _set_wait(b, None, self.state_dir)                  # a relay stopped while it waited: its word goes with it
        elif kind is None:                                  # its record was lost: its units go by their fixed names (item 13)
            self._dhcp_stop(b)
            self._stop_quiet(f"twinaxcloud-{b}")
            _set_wait(b, None, self.state_dir)                  # and a relay's word, if it was waiting
        if st.get("trusted"):
            self._zone("del", b)
        if keep_bridge:
            return True
        self.run(["ip", "link", "del", "dev", b])
        if self._exists(b):                                 # not gone: its record stays, the next pass tries again
            return False
        self._forget(b)
        if kind in ("nat", "shared-mac"):
            self._forward_back()
        return True

    def release_unused(self, everything=False):
        """Every cloud whose bridge holds no device port any more is taken down (its card put back as it was, its rules and
        DHCP gone); the NAT cloud stays while the NAT switch is on, unless `everything` (the package's removal). Called on
        every agent pass with no start wiring: a device that crashed took its port with it, a release that failed is tried
        again. -> the bridges removed."""
        with self.lock:
            if not everything:
                self._follow()
            return self._release_unused(everything)

    def forget_stale(self):
        """At the agent's start: firewalld keeps a permanent binding of a cloud's bridge for ever, and a machine that lost
        power with a cloud made left one behind. Every nc* binding whose bridge is not there goes. -> those removed."""
        with self.lock:
            if self._firewall() != "firewalld":
                return []
            gone = []
            for perm in (["--permanent"], []):
                rc, out = self.run(["firewall-cmd", *perm, "--zone=trusted", "--list-interfaces"])
                for i in out.split() if rc == 0 else ():
                    if CLOUD_RE.fullmatch(i) and not self._exists(i) and \
                            self._ok(["firewall-cmd", *perm, "--zone=trusted", f"--remove-interface={i}"]):
                        gone.append(i)
            if gone:
                durable.sync_folder(durable.FIREWALLD_ZONES)  # firewalld writes the zone in place, unsynced (LF-12)
            return sorted(set(gone))

    def _release_unused(self, everything=False):
        gone = []
        st = self._state()
        try:
            present = {d for d in os.listdir(self.sysfs) if CLOUD_RE.fullmatch(d) and os.path.isdir(os.path.join(self.sysfs, d, "bridge"))}
        except OSError:
            present = set()
        nat_on = None
        for b in sorted(present | set(st)):
            info = st.get(b) or {}
            if b in present and self._ports(b) - {b + "u", b + "r"}:
                continue
            if info.get("kind") == "nat":
                # kept while the master's switch says on (its settings file, on the master); a member was
                # never told, made it on use, and lets it go like any cloud (full review 12-06, B10)
                nat_on = self._nat_kept() if nat_on is None else nat_on
                if nat_on and not everything:
                    continue
            if self._teardown(b, info):
                gone.append(b)
        return gone


# ---------------------------------------------------------------- link-local frames a stock kernel's bridge refuses
def refused_groups(bridge, sysfs=SYSFS):
    """The group addresses 01:80:c2:00:00:0X (X 1-15) a bridge does not forward, from its own settings: pause always on a
    stock kernel, LACP while the kernel refuses its bit (a patched kernel takes 65535), the rest when the mask lacks
    them. A bridge that runs STP itself floods nothing (its BPDUs are its own)."""
    base = os.path.join(sysfs, bridge, "bridge")
    if not os.path.isdir(base) or _read(os.path.join(base, "stp_state")) not in ("", "0"):
        return []
    try:
        mask = int(_read(os.path.join(base, "group_fwd_mask")) or "0", 0)
    except ValueError:
        mask = 0
    return [g for g in range(1, 16) if not mask & (1 << g)]


def flood_cmds(bridge, run, sysfs=SYSFS):
    """tc commands that make `bridge` carry every link-local frame (multi-ended networks and clouds on stock kernels):
    on each port's ingress, a frame to a refused group address is mirrored to every other port and dropped there (the
    bridge would drop it anyway). Batches of FLOOD_BATCH targets per filter (`continue` to the next); filters of ours no
    longer needed are deleted; a port's clsact is added if it has none (an existing one is never touched)."""
    groups = refused_groups(bridge, sysfs)
    try:
        ports = sorted(os.listdir(os.path.join(sysfs, bridge, "brif")))
    except OSError:
        ports = []
    cmds = []
    # a tunnel to another machine is an isolated port (split horizon): a frame that came in on one goes to the local
    # ports only, never to another tunnel: across three machines a mirror between tunnels looped every LACPDU for ever
    # (a tc mirror does not pass through the bridge, so the isolation alone did not apply; full review 12-06, B1)
    iso = {p for p in ports if _read(os.path.join(sysfs, bridge, "brif", p, "isolated")) == "1"}
    for p in ports:
        others = [q for q in ports if q != p and not (p in iso and q in iso)]
        want = {}
        if others and len(ports) > 1:
            batches = [others[i:i + FLOOD_BATCH] for i in range(0, len(others), FLOOD_BATCH)]
            for g in groups:
                for k, batch in enumerate(batches):
                    acts = []
                    for q in batch:
                        acts += ["action", "mirred", "egress", "mirror", "dev", q, "pipe"]
                    acts += ["action", "continue"] if k < len(batches) - 1 else ["action", "drop"]
                    want[FLOOD_PREF + 16 * k + g] = ["tc", "filter", "replace", "dev", p, "ingress", "pref", str(FLOOD_PREF + 16 * k + g),
                                                     "handle", "1", "flower", "dst_mac", f"01:80:c2:00:00:{g:02x}", *acts]
        rc, txt = run(["tc", "-j", "filter", "show", "dev", p, "ingress"])
        try:
            have = {int(f["pref"]) for f in json.loads(txt or "[]") if isinstance(f, dict) and "pref" in f} if rc == 0 else set()
        except (ValueError, TypeError):
            have = set()
        ours = {x for x in have if FLOOD_PREF <= x < CARD_PREF}
        if want and "clsact" not in run(["tc", "qdisc", "show", "dev", p])[1]:
            cmds.append(["tc", "qdisc", "add", "dev", p, "clsact"])
        # a filter in place that this agent put there with these very words, on these very devices, is left as it is: every
        # wiring of a device replaced every filter of every port of its bridge (16 groups x ports: hundreds of tc starts;
        # full review 12-06, B23). The devices count by their kernel index, not their names: a port deleted and made again
        # under its name (a container restarted, a cloud's uplink rebuilt) left the mirror with no device, and the same
        # words kept it so (review of B23, item 3)
        cmds += [want[x] for x in sorted(want) if not (x in have and _FLOOD_SET.get((p, x)) == _flood_key(want[x], sysfs))]
        cmds += [["tc", "filter", "del", "dev", p, "ingress", "pref", str(x)] for x in sorted(ours - set(want))]
    return cmds


_FLOOD_LOCKS, _FLOOD_GUARD = {}, threading.Lock()
_FLOOD_SET = {}           # (port, pref) -> _flood_key of the filter put there (an agent restart puts each once)


def _flood_key(cmd, sysfs=SYSFS):
    """A filter's words and the kernel index of each device it names (its port and every mirror target): a device made
    again under the same name has a new index, so its filters are put again."""
    names = [cmd[4]] + [cmd[i + 1] for i, w in enumerate(cmd[:-1]) if w == "dev" and i > 5]
    return (tuple(cmd), tuple(_read(os.path.join(sysfs, n, "ifindex")) for n in names))


def flood(bridge, run, sysfs=None):
    """Apply flood_cmds, its list and its apply under one lock per bridge: two devices wired onto one bridge at once, the
    one that listed the ports first never overwrites the filters of the other with a list that lacks its port.
    -> the commands that failed (logged by the caller)."""
    with _FLOOD_GUARD:
        lock = _FLOOD_LOCKS.setdefault(bridge, threading.Lock())
    with lock:
        failed = []
        for c in flood_cmds(bridge, run, sysfs or SYSFS):
            ok = run(c)[0] == 0
            if c[1:3] == ["filter", "replace"]:
                key = (c[4], int(c[7]))
                if ok:
                    _FLOOD_SET[key] = _flood_key(c, sysfs or SYSFS)
                else:
                    _FLOOD_SET.pop(key, None)
            elif c[1:3] == ["filter", "del"]:
                _FLOOD_SET.pop((c[4], int(c[7])), None)
            if not ok and c[1:3] != ["qdisc", "add"]:
                failed.append(c)
        return failed


# ---------------------------------------------------------------- the relay process (TAP and UDP cloud ports)
def _open_tap(name):
    import fcntl
    fd = os.open("/dev/net/tun", os.O_RDWR)
    try:
        fcntl.ioctl(fd, TUNSETIFF, struct.pack("16sH", name.encode(), IFF_TAP | IFF_NO_PI))
    except BaseException:                          # asked again every RELAY_RETRY_S: each one left open ended in "too many open files"
        os.close(fd)
        raise
    return fd


RELAY_RETRY_S = 2.0


def _until_ok(fn, stop, what, waiting=None):
    """fn() again every RELAY_RETRY_S while it fails with OSError (a tap another process still holds, a name that does not
    resolve for a moment): the relay waits it out instead of exiting, which ended it for good once systemd's start limit
    was reached (audit 12-08, M36). Said once on stderr (the unit's journal), and to `waiting(error)` (the lab hears it)."""
    said = False
    while True:
        try:
            return fn()
        except OSError as e:
            if stop and stop():
                raise
            if not said:
                print(f"relay: {what} not ready ({e}); trying again every {RELAY_RETRY_S:g} s", file=sys.stderr, flush=True)
                if waiting:
                    waiting(e)
                said = True
            _sleep(RELAY_RETRY_S)


def wait_file(bridge, state_dir=None):
    """While a cloud's relay waits on its peer, this file holds the sentence its devices' report carries to the lab."""
    return os.path.join(state_dir or STATE_DIR, f"{bridge}.wait")


def _set_wait(bridge, said, state_dir=None):
    p = wait_file(bridge, state_dir)
    try:
        if said is None:
            os.remove(p)
        else:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p + ".tmp", "w") as f:
                f.write(said[:300])
            os.replace(p + ".tmp", p)
    except OSError:
        pass                                          # only the lab's word is lost: the journal still has it


def waits(state_dir=None):
    """{bridge: sentence} of the clouds whose relay waits on its peer now."""
    d = state_dir or STATE_DIR
    out = {}
    for n in os.listdir(d) if os.path.isdir(d) else ():
        if n.endswith(".wait") and CLOUD_RE.fullmatch(n[:-5]):
            try:
                with open(os.path.join(d, n)) as f:
                    out[n[:-5]] = f.read(300)
            except OSError:
                pass
    return out


_sleep = time.sleep


TAP_GONE = (errno.EBADFD, errno.EBADF, errno.EIO, errno.ENODEV, errno.ENXIO)      # the device behind the descriptor is no more


def relay(bridge, mine, peer, run=None, stop=None, state_dir=None):
    """Frames between the cloud's own tap `mine` (put into `bridge`) and `peer`: ("tap", host TAP name) or ("udp", lport,
    host, rport), one Ethernet frame per datagram (GNS3's UDP tunnel). Runs until `stop()` says so (forever as a unit).
    While it waits on its peer, wait_file(bridge) says why (the devices on the cloud carry it to the lab)."""
    import selectors, socket
    run = run or (lambda cmd: (subprocess.run(cmd, capture_output=True).returncode, ""))
    a = _until_ok(lambda: _open_tap(mine), stop, f"its tap {mine}")
    run(["ip", "link", "set", "dev", mine, "master", bridge])
    run(["ip", "link", "set", "dev", mine, "up"])
    if peer[0] == "tap":
        held = lambda e: _set_wait(bridge, f"its cloud waits: the host tap {peer[1]} was removed; the device reaches nothing through "
                                           "that cloud until it is there again" if e.errno == errno.ENODEV else
                                           f"its cloud waits: another program holds the host tap {peer[1]} ({e.strerror or e}); "
                                           "the device reaches nothing through that cloud until the tap is let go", state_dir)

        def host_tap(again=False):
            def one():         # never made here once its program removed it: that program then found its own tap's name taken
                if again:
                    try:
                        socket.if_nametoindex(peer[1])
                    except OSError as e:                     # Python before 3.15 gives no number with it
                        raise OSError(errno.ENODEV, "no such device") from e
                return _open_tap(peer[1])
            try:
                fd = _until_ok(one, stop, f"the host tap {peer[1]}", held)
            finally:
                _set_wait(bridge, None, state_dir)
            run(["ip", "link", "set", "dev", peer[1], "up"])
            return fd
        bfd = host_tap()
        send_b, read_b, sock = (lambda data: os.write(bfd, data)), (lambda: os.read(bfd, 65536)), None
    else:
        _, lport, host, rport = peer

        def udp():
            fam = socket.AF_INET6 if ":" in host else socket.AF_INET
            s = socket.socket(fam, socket.SOCK_DGRAM)
            try:
                s.bind(("::" if fam == socket.AF_INET6 else "0.0.0.0", int(lport)))
                s.connect((host, int(rport)))
                far = s.getpeername()[0].split("%")[0]           # a name, or this machine's own address on its network: the
                if not _udp_peer_ok(far) or s.getsockname()[0].split("%")[0] == far:      # kernel sends from that same one (E2-04)
                    raise OSError(13, "that peer is this machine's own address or a local-only one")
            except OSError:
                s.close()
                raise
            return s
        try:
            sock = _until_ok(udp, stop, f"the UDP peer {host}:{rport}",
                             lambda e: _set_wait(bridge, f"its cloud waits: the UDP tunnel to {host}:{rport} cannot open ({e.strerror or e})",
                                                 state_dir))
        finally:
            _set_wait(bridge, None, state_dir)
        bfd = sock.fileno()
        send_b, read_b = sock.send, (lambda: sock.recv(65536))
    sel = selectors.DefaultSelector()
    sel.register(a, selectors.EVENT_READ, "a")
    sel.register(bfd, selectors.EVENT_READ, "b")
    try:
        while not (stop and stop()):
            for key, _ in sel.select(0.5):
                try:
                    data = os.read(a, 65536) if key.data == "a" else read_b()
                except OSError as e:
                    if e.errno not in TAP_GONE:
                        continue           # a peer not listening yet: that frame is lost, never the relay
                    if key.data == "a":
                        return             # the cloud's own tap went: the unit ends, the next look makes the cloud again
                    sel.unregister(bfd)    # the host's tap was removed, or made again by its program: opened again when it is
                    os.close(bfd)          # there (the loop took a whole core and the cloud stayed dead: final audit A-03)
                    bfd = -1
                    try:
                        bfd = host_tap(again=True)
                    except OSError:        # told to stop while it waited
                        return
                    sel.register(bfd, selectors.EVENT_READ, "b")
                    break
                try:
                    send_b(data) if key.data == "a" else os.write(a, data)
                except OSError:            # a full queue, no listener: that frame is lost
                    pass
    finally:
        sel.close()
        os.close(a)
        if sock:
            sock.close()
        elif peer[0] == "tap" and bfd >= 0:
            os.close(bfd)


if __name__ == "__main__" and len(sys.argv) >= 5 and sys.argv[1] == "relay":
    _b, _mine, _kind = sys.argv[2], sys.argv[3], sys.argv[4]
    relay(_b, _mine, ("tap", sys.argv[5]) if _kind == "tap" else ("udp", int(sys.argv[5]), sys.argv[6], int(sys.argv[7])))

"""Day-0 configs: generate startup configs (hostname, interface descriptions, optional addressing) for devices that have none.

    POST /day0/plan  {nodes?, addressing?, pools?{p2p,lan}, p2p?(30|31), ospf?}  -> {devices, rows, skipped, csv}; writes nothing
                     ospf: with the addresses, every router of the lab speaks OSPF (area 0) on them
    POST /day0/apply {configs: [{node, data}]}                           -> writes startup configs; refuses (409) when any
                                                                            of the nodes already has one, before writing any

Safety: only STARTUP configs of devices with no startup config yet; never a running config. Nothing here (or in an edited
preview) may add passwords, users or remote-access settings: the generator emits none and apply refuses text that does.
"""
import csv, io, ipaddress, os, re

import core
import checks, devdefs

HOSTS = ("vpcs", "linux")
ROUTERS = ("ios", "eos", "fortigate", "asa", "frr")
RENDERED = HOSTS + ROUTERS + ("iosl2",)
DEFAULT_POOLS = {"p2p": "10.255.0.0/16", "lan": "10.10.0.0/16"}
MAX_CONFIG = 64 * 1024

# Management/secret/remote-access settings are never written, even when typed into the preview.
FORBIDDEN = re.compile(
    r"(?im)^\s*(?:set\s+)?(?:enable\s+(?:secret|password)|username|password|passwd|secret|allowaccess|aaa\s|snmp-server|snmp\s|"
    r"crypto\s+key|line\s+(?:vty|con|aux)|transport\s+input|ip\s+(?:http|ssh|telnet)|ssh\s|telnet\s|"
    r"management-access|http\s+server|set\s+admin)")


# ------------------------------------------------------------------ names
def family(attrs):
    t, image = devdefs.based_on(attrs.get("template")).lower(), str(attrs.get("image") or "").lower()
    if t.startswith("asav"):
        return "asa"
    if t.startswith("asa"):                      # the 8.4 ASA: what it calls its ports was never seen on one, and a guess is a config on no port
        return None
    if t == "linux-host":                        # set up by cloud-init's own files, never by a script of commands
        return None
    if t.startswith("ceos"):                     # a container, but its startup config is EOS's own
        return "eos"
    fam = checks.family_of(attrs)
    if fam == "ios" and (t.startswith(("viosl2", "cat9kv")) or "l2" in image or "l2" in t):
        return "iosl2"
    return fam


def clean_text(s, limit=60):
    """One printable line: anything else (newlines, quotes) becomes '_', so a device name cannot inject config lines."""
    return re.sub(r"[^A-Za-z0-9 ._/:()\-]", "_", str(s or "")).strip()[:limit]


def hostname(attrs, nid):
    return re.sub(r"[^A-Za-z0-9_-]", "-", str(attrs.get("name") or "")).strip("-")[:63] or f"node{nid}"


PORT_RE = {
    "ios": r"(?i)(?:gi|gigabitethernet|fa|fastethernet|e|ethernet|et)\d+(?:/\d+)+", "iosl2": None,
    "eos": r"Ethernet\d+(?:/\d+)*", "fortigate": r"port\d+|mgmt", "asa": r"(?:GigabitEthernet|Management)\d+/\d+",
    "linux": r"(?:eth|ens|enp)\w*", "vpcs": r"eth\d+",
}
PORT_RE["iosl2"], PORT_RE["frr"] = PORT_RE["ios"], PORT_RE["linux"]


def port_name(fam, attrs, iface_id, unl_name):
    """The device's own port name: the lab's name when it is one the device knows, else derived from the interface id."""
    pattern = PORT_RE.get(fam)
    if fam == "linux" and attrs.get("type") == "qemu" and not re.fullmatch(r"en[sp]\w+", str(unl_name or "")):
        return f"network card {int(iface_id) + 1}"           # a virtual machine's own system names it (ens3, enp0s3): never eth0 (Duet D-105)
    if pattern and re.fullmatch(pattern, str(unl_name or "")):
        return str(unl_name)
    i, t = int(iface_id), devdefs.based_on(attrs.get("template")).lower()
    if t == "c1710":                             # no slot numbers on it; by number: labs saved before 1.0 have the two names swapped
        return "Ethernet0" if i == 1 else "FastEthernet0"
    if fam == "eos":                             # the lab says Mgmt1 and Eth1 (vEOS) or eth0 and eth1 (cEOS), a vEOS's first card is Management1
        ceos = t.startswith("ceos")
        if m := re.fullmatch(r"(?i)(?:mgmt|ma|management)(\d+)", str(unl_name or "")):
            return f"Management{m[1]}"
        m = re.fullmatch(r"(?i)eth?(\d+(?:/\d+)*)", str(unl_name or ""))
        n = m[1] if m else str(i)
        return ("Management0" if ceos else "Management1") if n == "0" else f"Ethernet{n}"
    if fam in ("ios", "iosl2"):
        if t.startswith("iol") or "i86bi" in str(attrs.get("image") or "").lower():
            return f"Ethernet{i // 4}/{i % 4}"
        if t.startswith("cat9kv"):               # its management port, then its front ports from 1
            return f"GigabitEthernet1/0/{i}" if i else "GigabitEthernet0/0"
        if t.startswith(("csr", "c8000v")):
            return f"GigabitEthernet{i + 1}"
        return f"GigabitEthernet{i // 4}/{i % 4}" if t.startswith("vios") else f"FastEthernet0/{i}"
    if fam == "fortigate":
        return f"port{i + 1}"
    if fam == "asa":
        return "Management0/0" if i == 0 else f"GigabitEthernet0/{i - 1}"
    return f"eth{i}"


# ------------------------------------------------------------------ pure planner
def clean_pools(pools, p2p_prefix):
    pools = pools or {}
    out = {}
    for key, need in (("p2p", p2p_prefix), ("lan", 24)):
        raw = str(pools.get(key) or DEFAULT_POOLS[key]).strip()
        try:
            net = ipaddress.ip_network(raw, strict=True)
        except ValueError:
            raise core.Fail(400, f"{key} pool is not an IPv4 network such as {DEFAULT_POOLS[key]}")
        if net.version != 4 or net.prefixlen > need:
            raise core.Fail(400, f"{key} pool {raw} is too small (needs at least a /{need})")
        out[key] = net
    if out["p2p"].overlaps(out["lan"]):
        raise core.Fail(400, "the cable pool and the LAN pool overlap")
    return out


class Pool:
    def __init__(self, label, net, prefix):
        self.label, self.it = label, net.subnets(new_prefix=prefix)

    def take(self):
        try:
            return next(self.it)
        except StopIteration:
            raise core.Fail(400, f"the {self.label} address pool is full; give it a larger range")


def endpoints(view):
    """{network_id: [(node_id, iface_id)]} for ethernet interfaces plugged into a network."""
    out = {}
    for nid, node in view["nodes"].items():
        for iid, iface in node["interfaces"].items():
            if iface.get("network_id") and (iface.get("type") or "ethernet") == "ethernet":
                out.setdefault(iface["network_id"], []).append((nid, iid))
    return out


def _switch_ports(nodes, fams):
    """{node: a function (iface, tag) -> what a frame with that VLAN tag (None: untagged) is inside the node, or None} for
    the nodes that join their ports, and the tags worth asking about: the built-in switch and hub were taken for no
    switch at all, so nothing behind one got an address (Duet D-101)."""
    import l6f_switches as sw
    tables, out = {}, {}
    for nid, n in nodes.items():
        if n.get("type") == "ethswitch":
            try:
                tables[nid] = sw.parse_switchports(n.get("switchports"), sw.port_count(n))
            except sw.Bad:
                tables[nid] = {}
    tags = {None} | {t.get("vlan") or t.get("native") for table in tables.values() for t in table.values()}
    for nid, n in nodes.items():
        if fams.get(nid) == "iosl2":
            out[nid] = lambda i, tag: 0 if tag is None else None           # planned as one LAN, its own VLANs unknown here
        elif n.get("type") == "ethhub":
            out[nid] = lambda i, tag: tag or 0
        elif nid in tables:
            def inside(i, tag, table=tables[nid]):
                p = table.get(i, {"mode": "access", "vlan": 1})
                if p["mode"] != "trunk":
                    return p["vlan"] if tag is None else None
                if tag == p["native"]:
                    return None
                vlan = p["native"] if tag is None else tag
                return vlan if tag is None or any(a <= vlan <= b for a, b in p["allowed"]) else None
            out[nid] = inside
    return out, tags


def domains(view, fams):
    """Layer-2 domains: [{members: [(node, iface)] of L3 devices, l2: bool}] joined through switches and visible networks."""
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    joins, tags = _switch_ports(view["nodes"], fams)

    def key(ep, tag=None):
        node, iface = ep
        if node not in joins:
            return ("i", node, iface) if tag is None else None      # a device's port hears the untagged frames
        vlan = joins[node](iface, tag)
        return None if vlan is None else ("n", node, vlan)

    for net_id, eps in endpoints(view).items():
        if net_id not in view["networks"]:
            continue
        net = view["networks"][net_id]
        hidden = net.get("visibility") == 0
        if hidden and len(eps) != 2:
            continue
        for tag in tags:
            for k in filter(None, (key(ep, tag) for ep in eps)):
                parent[find(k)] = find(("net", net_id, tag))
    groups = {}
    for node, n in view["nodes"].items():
        for iid in n["interfaces"]:
            k = key((node, iid))
            if k in parent and node not in joins and fams.get(node) is not None:
                groups.setdefault(find(k), []).append((node, iid))
    return sorted(({"members": sorted(m)} for m in groups.values()), key=lambda d: d["members"][0])


def peers(view):
    """{(node, iface): 'to <peer> <port>'} from cables; 'to <network>' for a visible network."""
    out = {}
    for net_id, eps in endpoints(view).items():
        net = view["networks"].get(net_id)
        if not net:
            continue
        if net.get("visibility") == 0:
            if len(eps) != 2:
                continue
            for a, b in (eps, eps[::-1]):
                out[a] = (b, None)
        else:
            for ep in eps:
                out[ep] = (None, clean_text(net.get("name") or f"network {net_id}"))
    return out


def plan(view, selected=None, startup=None, addressing=False, pools=None, p2p=30, ospf=False):
    """Pure planner. selected: node ids (None = every device without a startup config); startup: {node: bool}.
    Returns {devices: [...], rows: [...], skipped: [...], notes: [...]}; addresses are planned across the whole lab so a partial
    selection still lines up with its neighbours."""
    startup = startup or {}
    p2p = 31 if int(p2p) == 31 else 30
    nodes = view["nodes"]
    fams = {nid: family(a) for nid, a in nodes.items()}
    chosen = {int(n) for n in selected} if selected is not None else None
    skipped, targets = [], []
    for nid in sorted(nodes):
        attrs = nodes[nid]
        if chosen is not None and nid not in chosen:
            continue
        reason = None
        if startup.get(nid):
            reason = "already has a startup config"
        elif fams[nid] not in RENDERED:
            reason = f"no day-0 template for {attrs.get('template') or attrs.get('type') or 'this device'}"
        if reason:
            if chosen is not None or reason != "already has a startup config":
                skipped.append({"node": nid, "name": attrs.get("name"), "reason": reason})
        else:
            targets.append(nid)

    link = peers(view)
    ips = {}                                   # (node, iface) -> (ip, prefix)
    gateways = {}                              # (node, iface) -> gateway ip
    quiet = set()                              # (node, iface) of a router with no other router on it: OSPF says it there to nobody
    if addressing:
        pool = clean_pools(pools, p2p)
        cables, lans = Pool("cable", pool["p2p"], p2p), Pool("LAN", pool["lan"], 24)
        for dom in domains(view, fams):
            members = dom["members"]
            if len(members) < 2:
                continue
            routers = [m for m in members if fams[m[0]] in ROUTERS]
            if len({m[0] for m in routers}) == 1:
                quiet.update(routers)
            direct = len(members) == 2 and len(routers) == 2 and all(
                link.get(m, (None, None))[0] in members for m in members)
            if direct:
                net = cables.take()
                first, second = (list(net)[0], list(net)[1]) if p2p == 31 else (net[1], net[2])
                ips[members[0]], ips[members[1]] = (str(first), p2p), (str(second), p2p)
                continue
            net = lans.take()
            hosts = [m for m in members if m not in routers]
            # one address per router and subnet: IOS refuses a second one ("overlaps with"), Duet D-108
            ordered = [m for i, m in enumerate(routers) if m[0] not in {r[0] for r in routers[:i]}] + hosts
            if len(ordered) > net.num_addresses - 2:
                raise core.Fail(400, "too many devices on one LAN for a /24")
            for i, m in enumerate(ordered, 1):
                ips[m] = (str(net[i]), 24)
            if routers:
                for m in hosts:
                    gateways[m] = str(net[1])

    devices, rows = [], []
    for nid in targets:
        attrs, fam = nodes[nid], fams[nid]
        ports = []
        for iid, iface in sorted(nodes[nid]["interfaces"].items()):
            ep = (nid, iid)
            if (iface.get("type") or "ethernet") != "ethernet" or ep not in link:
                continue
            peer, label = link[ep]
            if peer:
                pn = nodes[peer[0]]
                pport = port_name(fams[peer[0]], pn, peer[1], pn["interfaces"][peer[1]].get("name"))
                desc = f"to {clean_text(pn.get('name')) or 'node ' + str(peer[0])} {pport}"
            else:
                desc = f"to {label}"
            ip, prefix = ips.get(ep, (None, None))
            ports.append({"iface": iid, "name": port_name(fam, attrs, iid, iface.get("name")), "desc": desc[:80],
                          "ip": ip, "prefix": prefix, "gw": gateways.get(ep), "quiet": ep in quiet,
                          "switched": iid >= 16 and (attrs.get("slots") or {}).get(iid // 16) == "NM-16ESW"})
        dev = {"node": nid, "name": attrs.get("name"), "family": fam, "host": hostname(attrs, nid), "ports": ports,
               "ospf": bool(ospf and fam in ROUTERS and any(p["ip"] for p in ports))}
        dev["config"] = RENDER[fam](dev)
        devices.append(dev)
        for p in ports:
            rows.append({"node": nid, "device": attrs.get("name"), "port": p["name"],
                         "ip": f"{p['ip']}/{p['prefix']}" if p["ip"] else "", "gateway": p["gw"] or "", "peer": p["desc"]})
    return {"devices": devices, "rows": rows, "skipped": skipped, "notes": by_hand(nodes, {d["node"] for d in devices}) + (unrouted(nodes, targets, fams, startup) if ospf and addressing else [])}


def by_hand(nodes, written):
    """The devices a written config does not reach at their start by itself (12-20: a FortiGate and an ASA waited for theirs in silence):
    one sentence per way, so forty switches do not bury the one firewall."""
    import cfgrunner
    paste, typed, way = [], [], {}
    for nid in sorted(written):
        tpl = nodes[nid].get("template")
        if tpl not in way:
            how, a = cfgrunner.ways(tpl)["apply"], cfgrunner.methods(tpl)[0]
            way[tpl] = (paste if not how or how.startswith("not given")
                        else typed if a.get("kind") == "console" and a.get("access") == "node_settings" else None)
        if way[tpl] is not None:
            way[tpl].append(str(nodes[nid].get("name")))
    return ([f"{', '.join(paste)}: no config is given at the start of this type: paste it on the console"] if paste else []) + \
           ([f"{', '.join(typed)}: the config is typed in after the start; where the console asks for a sign-in or an enable secret, "
             "put it in Details (Console login) first"] if typed else [])


def unrouted(nodes, targets, fams, startup):
    """What "route the whole lab" does not do, device by device."""
    out = [f"{nodes[nid].get('name')}: it keeps its own startup config: no address and no OSPF from this plan" for nid in sorted(nodes)
           if startup.get(nid) and fams[nid] in ROUTERS]
    for nid in targets:
        name = nodes[nid].get("name")
        if fams[nid] == "fortigate":
            out.append(f"{name}: it learns the routes, but lets traffic through only where a firewall policy of yours allows it")
        elif fams[nid] == "linux" and "frr" in str(nodes[nid].get("image")).lower():
            out.append(f"{name}: an FRR image in a plain container gets addresses, no routing: the device FRR router (container) gets both")
    return out


# ------------------------------------------------------------------ renderers (golden-tested)
def mask(prefix):
    return str(ipaddress.ip_interface(f"0.0.0.0/{prefix}").netmask)


def ospf_nets(d):
    """[(port, its network)] of a router's addressed ports."""
    return [(p, ipaddress.ip_interface(f"{p['ip']}/{p['prefix']}").network) for p in d["ports"] if p["ip"]] if d.get("ospf") else []


def router_id(d):
    n = int(d["node"])
    return f"0.0.{n >> 8}.{n & 255}"             # its own number in the lab: never two alike, no address taken for it


def r_vpcs(d):
    lines = [f"set pcname {d['host']}"]
    for p in d["ports"]:
        if p["ip"]:
            lines.append(f"ip {p['ip']}/{p['prefix']}" + (f" {p['gw']}" if p["gw"] else ""))
            break
    return "\n".join(lines) + "\n"


def r_linux(d):
    lines = ["#!/bin/sh", f"hostname {d['host']}"]
    if any(p["name"].startswith("network card ") for p in d["ports"]):
        lines.append('card() { for c in /sys/class/net/*/device; do c=${c%/device}; echo "$(cat $c/ifindex) ${c##*/}"; done | sort -n | sed -n "$1s/.* //p"; }')
    for p in d["ports"]:
        lines.append(f"# {p['name']}: {p['desc']}")
        if m := re.fullmatch(r"network card (\d+)", p["name"]):
            p = {**p, "name": f'"$(card {m[1]})"'}
        if p["ip"]:
            lines += [f"ip addr add {p['ip']}/{p['prefix']} dev {p['name']}", f"ip link set {p['name']} up"]
            if p["gw"]:
                lines.append(f"ip route add default via {p['gw']}")
    return "\n".join(lines) + "\n"


def r_ios(d):
    lines = [f"hostname {d['host']}", "!"]
    for p in d["ports"]:
        lines += [f"interface {p['name']}", f" description {p['desc']}"]
        if p["ip"]:
            lines += [*([" no switchport"] if p["switched"] else []), f" ip address {p['ip']} {mask(p['prefix'])}", " no shutdown"]
        lines.append("!")
    if nets := ospf_nets(d):
        lines += ["router ospf 1", f" router-id {router_id(d)}", *(f" passive-interface {p['name']}" for p, _ in nets if p["quiet"]),
                  *(f" network {n.network_address} {n.hostmask} area 0" for _, n in nets), "!"]
    return "\n".join(lines + ["end"]) + "\n"


def r_iosl2(d):
    lines = [f"hostname {d['host']}", "!"]
    for p in d["ports"]:
        lines += [f"interface {p['name']}", f" description {p['desc']}", "!"]
    return "\n".join(lines + ["end"]) + "\n"


def r_eos(d):
    lines = [f"hostname {d['host']}", "!"]
    for p in d["ports"]:
        lines += [f"interface {p['name']}", f"   description {p['desc']}"]
        if p["ip"]:
            lines += [*(["   no switchport"] if p["name"].startswith("Ethernet") else []), f"   ip address {p['ip']}/{p['prefix']}"]
        lines.append("!")
    if nets := ospf_nets(d):
        lines += ["ip routing", "!", "router ospf 1", f"   router-id {router_id(d)}", *(f"   passive-interface {p['name']}" for p, _ in nets if p["quiet"]),
                  *(f"   network {n} area 0.0.0.0" for _, n in nets), "!"]
    return "\n".join(lines + ["end"]) + "\n"


def r_frr(d):
    lines = ["frr defaults traditional", f"hostname {d['host']}", "service integrated-vtysh-config", "ip forwarding", "!"]
    for p in d["ports"]:
        lines += [f"interface {p['name']}", f" description {p['desc']}"]
        if p["ip"]:
            lines += [f" ip address {p['ip']}/{p['prefix']}", " no shutdown"]
        lines += ["exit", "!"]
    if nets := ospf_nets(d):
        lines += ["router ospf", f" ospf router-id {router_id(d)}", *(f" passive-interface {p['name']}" for p, _ in nets if p["quiet"]),
                  *(f" network {n} area 0" for _, n in nets), "exit", "!"]
    return "\n".join(lines + ["end"]) + "\n"


def r_fortigate(d):
    lines = ["config system global", f"    set hostname {d['host']}", "end", "config system interface"]
    for p in d["ports"]:
        lines += [f'    edit "{p["name"]}"', f'        set description "{p["desc"]}"']
        if p["ip"]:
            lines += ["        set mode static", f"        set ip {p['ip']} {mask(p['prefix'])}"]
        lines.append("    next")
    if nets := ospf_nets(d):
        quiet = " ".join(f'"{p["name"]}"' for p, _ in nets if p["quiet"])
        lines += ["end", "config router ospf", f"    set router-id {router_id(d)}", *([f"    set passive-interface {quiet}"] if quiet else []),
                  "    config area", "        edit 0.0.0.0", "        next", "    end", "    config network"]
        for i, (_, n) in enumerate(nets, 1):
            lines += [f"        edit {i}", f"            set prefix {n.network_address} {n.netmask}", "            set area 0.0.0.0", "        next"]
        lines.append("    end")
    return "\n".join(lines + ["end"]) + "\n"


def asa_name(p):
    return re.sub(r"[^a-z0-9]", "", p["name"].lower())[:48]


def r_asa(d):
    lines = [f"hostname {d['host']}", "!"]
    for p in d["ports"]:
        lines += [f"interface {p['name']}", f" description {p['desc']}"]
        if p["ip"]:
            lines += [f" nameif {asa_name(p)}", " security-level 0", f" ip address {p['ip']} {mask(p['prefix'])}", " no shutdown"]
        lines.append("!")
    if nets := ospf_nets(d):                     # its ports are all of one level: without the first line nothing passes between them
        # no passive-interface: an ASA's OSPF has none (it dropped the line, live 12-20)
        lines += ["same-security-traffic permit inter-interface", "router ospf 1", f" router-id {router_id(d)}",
                  *(f" network {n.network_address} {n.netmask} area 0" for _, n in nets), "!"]
    return "\n".join(lines + ["end"]) + "\n"


RENDER = {"vpcs": r_vpcs, "linux": r_linux, "ios": r_ios, "iosl2": r_iosl2, "eos": r_eos, "fortigate": r_fortigate, "asa": r_asa, "frr": r_frr}


def to_csv(rows):
    """The plan as CSV; a cell starting with = + - @ is prefixed with ' so a spreadsheet does not run it."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["device", "port", "ip", "gateway", "peer"])
    for r in rows:
        w.writerow([("'" + v if v[:1] in ("=", "+", "-", "@") else v) for v in (str(r["device"] or ""), r["port"], r["ip"], r["gateway"], r["peer"])])
    return out.getvalue()


# ------------------------------------------------------------------ routes
def lab_view(lab):
    import engine, live, unl
    obj = engine.get(os.path.normpath(core.LABS + lab))
    obj.reload_if_changed()
    return live.dyn_view(obj, unl.view(obj.tree))


GEN_FILE = "startup-config"     # the day-0 file the generator writes: the lab's own startup config of a node (day0files)
FRR_FILE = "frr.conf"           # an FRR router's is a day-0 file of its type's: the plan is kept there, the user's own text wins


def _lab_id(lab):
    try:
        return lab_view(lab).get("id")
    except Exception:
        return None


def startup_state(lab, cookie, nodes, lab_id=None):
    """{node_id: True} for every node that already has a startup config of the user's (text saved, or the config flag
    set). A config twinax's generator wrote and nobody changed since (day0files keeps its hash) is not the user's: a new
    plan replaces it, as every unaltered day-0 file follows the generator (step 7)."""
    st = None
    if lab_id:
        import day0files
        st = day0files.store()
    state = {}
    for nid in nodes:
        res = core.eve(f"/api/labs{lab}/configs/{nid}", cookie)
        data = (res.get("data") or {}).get("data") if isinstance(res, dict) else None
        ours = st is not None and bool((data or "").strip()) and st.is_generated(lab_id, int(nid), GEN_FILE, data)
        state[int(nid)] = not ours and (bool((data or "").strip()) or str(nodes[nid].get("config")) == "1")
        if st is not None and nodes[nid].get("template") == "frr" and st.altered(lab_id, int(nid), FRR_FILE):
            state[int(nid)] = True
    return state


def check_text(data):
    if not isinstance(data, str) or len(data) > MAX_CONFIG or "\x00" in data:
        raise core.Fail(400, f"a config must be text of at most {MAX_CONFIG // 1024} KB")
    m = FORBIDDEN.search(data)
    if m:
        raise core.Fail(400, f"day-0 configs never set passwords, users or remote access: remove '{m.group(0).strip()[:40]}'")


def r_plan(c):
    import live
    live.can_edit(c.user)
    if not isinstance(c.body, dict):
        raise core.Fail(400, "request body must be an object")
    lab = core.need_lab(c.user)
    nodes = c.body.get("nodes")
    if nodes is not None and (not isinstance(nodes, list) or not all(isinstance(n, int) and not isinstance(n, bool) for n in nodes)):
        raise core.Fail(400, "nodes must be a list of device ids")
    p2p = c.body.get("p2p", 30)
    if p2p not in (30, 31):
        raise core.Fail(400, "p2p must be 30 or 31")
    if c.body.get("pools") is not None and not isinstance(c.body["pools"], dict):
        raise core.Fail(400, "pools must be an object")
    view = lab_view(lab)
    result = plan(view, nodes, startup_state(lab, c.cookie, core.lab_nodes(lab), view.get("id")), bool(c.body.get("addressing")),
                  c.body.get("pools"), p2p, bool(c.body.get("ospf")))
    result["csv"] = to_csv(result["rows"])
    return result


def r_apply(c):
    import live
    live.can_edit(c.user)
    if not isinstance(c.body, dict) or not isinstance(c.body.get("configs"), list) or not c.body["configs"]:
        raise core.Fail(400, "configs must be a non-empty list of {node, data}")
    lab = core.need_lab(c.user)
    known = core.lab_nodes(lab)
    items = {}
    for it in c.body["configs"]:
        node = it.get("node") if isinstance(it, dict) else None
        if isinstance(node, bool) or not isinstance(node, int) or str(node) not in known or node in items:
            raise core.Fail(400, "each config needs the id of a different device in this lab")
        check_text(it.get("data"))
        items[node] = it["data"]
    lab_id = _lab_id(lab)
    have = startup_state(lab, c.cookie, {str(n): known[str(n)] for n in items}, lab_id)
    taken = [known[str(n)].get("name") or str(n) for n in items if have[n]]
    if taken:
        raise core.Fail(409, "already has a startup config, nothing was written: " + ", ".join(taken))
    return {"written": put(lab, c.cookie, c.user.get("username"), lab_id, items, {n for n in items if known[str(n)].get("template") == "frr"})}


def put(lab, cookie, by, lab_id, items, frr=()):
    """{node: text} written as the devices' startup configs (`frr`: the nodes whose text is their frr.conf); -> the nodes written."""
    import events
    done = []
    for node, data in items.items():
        if node in frr:
            import day0files
            if not lab_id:
                raise core.Fail(400, f"Could not write device {node}; {len(done)} device(s) already written")
            try:
                day0files.store().plan(lab_id, {node: {FRR_FILE: data}})
            except OSError as e:
                raise core.Fail(400, f"Could not write device {node} ({e.strerror}); {len(done)} device(s) already written")
            done.append(node)
            continue
        try:
            for method, path, body in (("PUT", f"/api/labs{lab}/configs/{node}", {"data": data}),
                                       ("PUT", f"/api/labs{lab}/nodes/{node}", {"config": "1"})):
                if core.eve(path, cookie, method, body).get("status") != "success":
                    raise core.Fail(400, "the startup config was refused")
        except core.Fail:
            raise core.Fail(400, f"Could not write device {node}; {len(done)} device(s) already written")
        done.append(node)
        if lab_id:
            import day0files
            try:
                day0files.store().generated(lab_id, node, GEN_FILE, data)   # follows the generator until someone changes it
            except (OSError, day0files.Refused) as e:
                print(f"day0: device {node}'s config is written, but not marked as the planner's ({e})", flush=True)
    events.record(os.path.normpath(core.LABS + lab), by, "experiment.day0_apply", None, None, {"nodes": done})
    return done


core.EXTRA_ROUTES[("POST", "/day0/plan")] = r_plan
core.EXTRA_ROUTES[("POST", "/day0/apply")] = r_apply

"""twinax's built-in switching nodes (brief L6f), the master's side: an Ethernet switch with access, trunk and dot1q-tunnel
ports, a hub, a Frame Relay switch and an ATM switch. They need no image and no licence: the node is the switch.

Where each one runs (agent/l6f_swnet.py, agent/l6f_swrun.py): the Ethernet switch and the hub are a Linux bridge in a
network namespace of their own (VLAN filtering for the switch, no learning for the hub), so frames are switched in the
kernel at the speed of any lab network; the FR and ATM switches are one small process that relabels each frame or cell
between the serial cables of their ports. Every node runs on any machine whose agent says `swnodes` (caps).

Their settings are plain node attributes in the lab file, readable by hand and kept whole by every lab format:
  switchports  Ethernet switch, one entry per port that is not "access 1":
               "1=access 10; 2=trunk 10,20,30-40 native 1; 3=qinq 100"     (trunk with no list = every VLAN, native 1)
  dlcis        Frame Relay switch, one PVC per entry, both ways:  "0:102=1:201; 0:103=2:301"     (port:DLCI)
  vcs          ATM switch, one connection per entry, both ways:   "0:1:100=1:2:200; 0:5=2:6"  (port:VPI:VCI, or port:VPI
               for a VP connection)
  ethernet     ports of the Ethernet switch / hub;   serial   ports of the FR / ATM switch (each a serial cable end)
"""
import re

TYPES = ("ethswitch", "ethhub", "frswitch", "atmswitch")
ETHERNET = ("ethswitch", "ethhub")
SERIAL = ("frswitch", "atmswitch")            # ports are serial cable ends (remote_id / remote_if), no Ethernet at all
SETTINGS = {"ethswitch": "switchports", "frswitch": "dlcis", "atmswitch": "vcs"}
# what set_switch may change (name through set_node). `ethernet`: the Ethernet switch's and hub's port count, with their
# port table in the same op: one change and one undo step (audit 12-13, C2-19: two ops, two undo steps)
ATTRS = ("switchports", "dlcis", "vcs", "serial", "ethernet")
MAX_PORTS = 64
RAM_MB = 64                                   # what one needs on its machine (a bridge and a small process), for placement
SERIAL_PEERS = ("iol", "dynamips", "frswitch", "atmswitch")
PEERS = {"frswitch": ("iol", "dynamips", "frswitch"), "atmswitch": ("dynamips", "atmswitch")}   # what the far end of a cable may be

INFO = {
    "ethswitch": {"stem": "SW", "name": "Ethernet switch", "description": "Ethernet switch (built in, VLANs and trunks)",
                  "icon": "twinax-affinity-square-blue-switch.svg", "ports": 8, "prefix": "e"},
    "ethhub": {"stem": "HUB", "name": "Ethernet hub", "description": "Ethernet hub (built in)", "icon": "twinax-affinity-square-blue-hub.svg",
               "ports": 8, "prefix": "e"},
    "frswitch": {"stem": "FRSW", "name": "Frame Relay switch", "description": "Frame Relay switch (built in)",
                 "icon": "twinax-affinity-square-blue-atm.svg", "ports": 4, "prefix": "s"},
    "atmswitch": {"stem": "ATMSW", "name": "ATM switch", "description": "ATM switch (built in)", "icon": "twinax-affinity-square-blue-atm.svg",
                  "ports": 4, "prefix": "a"},
}


class Bad(ValueError):
    """A setting that cannot be used; the message is the sentence shown to the user."""


def is_builtin(node):
    return str((node or {}).get("type") or "") in TYPES


def _int(v, default=0):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


def port_count(node):
    """How many ports the node has: `ethernet` for the Ethernet switch and hub, `serial` for the FR and ATM switches."""
    typ = str(node.get("type") or "")
    n = _int(node.get("serial" if typ in SERIAL else "ethernet"), 0)
    return n if 0 < n <= MAX_PORTS else INFO.get(typ, {}).get("ports", 0)


def iface_names(node):
    """{interface id: name}: e0.. for the Ethernet switch and hub, s0.. for Frame Relay, a0.. for ATM."""
    typ = str(node.get("type") or "")
    if typ not in INFO:
        return {}
    return {i: f"{INFO[typ]['prefix']}{i}" for i in range(port_count(node))}


# ---------------------------------------------------------------- definitions (the template shape the builders read)
def template(t):
    """A built-in type's definition, in the shape devdefs.get gives (the keys a template has, plus `options`)."""
    info = INFO.get(str(t))
    if not info:
        return None
    serial = t in SERIAL
    fields = {"type": t, "name": info["name"], "description": info["description"], "icon": info["icon"], "image": "",
              "ethernet": 0 if serial else info["ports"], "serial": info["ports"] if serial else 0, "ram": RAM_MB, "cpu": 0,
              "console": "telnet", "delay": 0, "config": "0", "eth_format": f"{info['prefix']}{{0}}"}
    return {**fields, "options": {k: {"value": v} for k, v in fields.items()}}


def definitions():
    return {t: template(t) for t in TYPES}


def device_rows():
    """The device list's rows for the built-in types (live.r_devices): always available, nothing to download."""
    return [{"template": t, "name": INFO[t]["name"], "type": t, "icon": INFO[t]["icon"], "category": "Switches", "custom": False}
            for t in TYPES]


def new_node_attrs(typ, body):
    """The attributes a new node of a built-in type gets beyond id/name/type/template (live.build_nodes)."""
    serial = typ in SERIAL
    want = _int(body.get("serial" if serial else "ethernet"), 0)
    n = want if 0 < want <= MAX_PORTS else INFO[typ]["ports"]
    return {"image": "", "ethernet": 0 if serial else n, **({"serial": n} if serial else {}), "ram": RAM_MB, "cpu": 0,
            "console": "telnet"}


# ---------------------------------------------------------------- settings: Ethernet switch ports
VLAN_MIN, VLAN_MAX = 1, 4094


def _vlan(text, where):
    v = _int(text, -1)
    if not VLAN_MIN <= v <= VLAN_MAX or not str(text).strip().isdigit():
        raise Bad(f"{where}: a VLAN is a number from 1 to 4094 ({text!r} is not)")
    return v


def _ranges(text, where):
    """'10,20,30-40' or 'all' -> [[10, 10], [20, 20], [30, 40]] (sorted, merged)."""
    t = str(text).strip().lower()
    if t in ("all", "1-4094"):
        return [[VLAN_MIN, VLAN_MAX]]
    out = []
    for part in [p for p in t.split(",") if p.strip()]:
        a, sep, b = part.strip().partition("-")
        lo, hi = _vlan(a, where), _vlan(b, where) if sep else None
        hi = lo if hi is None else hi
        if hi < lo:
            raise Bad(f"{where}: the VLAN range {part.strip()} runs backwards")
        out.append([lo, hi])
    if not out:
        raise Bad(f"{where}: a trunk needs its VLANs (a list such as 10,20,30-40, or all)")
    out.sort()
    merged = [out[0]]
    for lo, hi in out[1:]:
        if lo <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    return merged


def _ranges_text(rs):
    if rs == [[VLAN_MIN, VLAN_MAX]]:
        return "all"
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in rs)


def parse_switchports(text, count):
    """'1=access 10; 2=trunk 10,20 native 1; 3=qinq 100' -> {port: {"mode", "vlan" | "allowed" + "native"}} for every port
    0..count-1 (a port not named is access VLAN 1). Raises Bad with the sentence."""
    table = {p: {"mode": "access", "vlan": 1} for p in range(int(count))}
    seen = set()
    for raw in [x for x in str(text or "").replace("\n", ";").split(";") if x.strip()]:
        port, eq, rest = raw.partition("=")
        p = _int(port, -1)
        if not eq or not port.strip().isdigit():
            raise Bad(f"switch port setting {raw.strip()!r}: write it as <port>=<access|trunk|qinq> ...")
        where = f"port e{p}"
        if not 0 <= p < int(count):
            raise Bad(f"{where}: this switch has ports e0 to e{int(count) - 1}")
        if p in seen:
            raise Bad(f"{where} is set twice")
        seen.add(p)
        words = rest.split()
        mode = words[0].lower() if words else ""
        if mode == "access" and len(words) == 2:
            table[p] = {"mode": "access", "vlan": _vlan(words[1], where)}
        elif mode in ("qinq", "dot1q-tunnel") and len(words) == 2:
            table[p] = {"mode": "qinq", "vlan": _vlan(words[1], where)}
        elif mode in ("trunk", "dot1q"):
            args, allowed, native = words[1:], None, 1
            if args and args[0].lower() != "native":
                allowed, args = args[0], args[1:]
            if args:
                if len(args) != 2 or args[0].lower() != "native":
                    raise Bad(f"{where}: a trunk is written trunk <VLANs> native <VLAN>")
                native = _vlan(args[1], where)
            table[p] = {"mode": "trunk", "allowed": _ranges(allowed if allowed is not None else "all", where), "native": native}
        else:
            raise Bad(f"{where}: {rest.strip()!r} is not access <VLAN>, trunk <VLANs> native <VLAN> or qinq <VLAN>")
    return table


def format_switchports(table):
    """The canonical text of a port table: only ports that are not access VLAN 1, in port order."""
    out = []
    for p in sorted(table):
        t = table[p]
        if t["mode"] == "access" and t["vlan"] == 1:
            continue
        if t["mode"] == "access":
            out.append(f"{p}=access {t['vlan']}")
        elif t["mode"] == "qinq":
            out.append(f"{p}=qinq {t['vlan']}")
        else:
            out.append(f"{p}=trunk {_ranges_text(t['allowed'])} native {t['native']}")
    return "; ".join(out)


# ---------------------------------------------------------------- settings: Frame Relay PVCs and ATM connections
DLCI_MIN, DLCI_MAX = 16, 1007                 # the user DLCIs every LMI allows (0 and 1023 carry LMI itself)


def _end(text, count, sizes, form, where):
    parts = str(text).strip().split(":")
    if len(parts) not in sizes or not all(x.strip().isdigit() for x in parts):
        raise Bad(f"{where}: {text.strip()!r} is not {form}")
    vals = [int(x) for x in parts]
    if not 0 <= vals[0] < int(count):
        raise Bad(f"{where}: this switch has ports 0 to {int(count) - 1}")
    return vals


def parse_dlcis(text, count):
    """'0:102=1:201; 0:103=2:301' -> [(port a, dlci a, port b, dlci b)]. Raises Bad with the sentence."""
    out, used = [], set()
    for raw in [x for x in str(text or "").replace("\n", ";").split(";") if x.strip()]:
        a, eq, b = raw.partition("=")
        where = f"PVC {raw.strip()}"
        if not eq:
            raise Bad(f"{where}: write a PVC as <port>:<DLCI>=<port>:<DLCI>")
        ends = [_end(x, count, (2,), "port:DLCI", where) for x in (a, b)]
        for p, d in ends:
            if not DLCI_MIN <= d <= DLCI_MAX:
                raise Bad(f"{where}: a DLCI is a number from {DLCI_MIN} to {DLCI_MAX}")
            if (p, d) in used:
                raise Bad(f"{where}: port {p} DLCI {d} is already in another PVC")
            used.add((p, d))
        if ends[0][0] == ends[1][0] and ends[0][1] == ends[1][1]:
            raise Bad(f"{where}: both ends are the same")
        out.append((ends[0][0], ends[0][1], ends[1][0], ends[1][1]))
    return out


def format_dlcis(pvcs):
    return "; ".join(f"{a}:{da}={b}:{db}" for a, da, b, db in pvcs)


def parse_vcs(text, count):
    """'0:1:100=1:2:200; 0:5=2:6' -> [((port, vpi, vci|None), (port, vpi, vci|None))]: VC or VP connections, both ways."""
    out, vcs, vps = [], set(), set()
    for raw in [x for x in str(text or "").replace("\n", ";").split(";") if x.strip()]:
        a, eq, b = raw.partition("=")
        where = f"connection {raw.strip()}"
        if not eq:
            raise Bad(f"{where}: write it as <port>:<VPI>:<VCI>=<port>:<VPI>:<VCI> (or <port>:<VPI>=<port>:<VPI> for a whole VP)")
        ends = [_end(x, count, (2, 3), "port:VPI:VCI or port:VPI", where) for x in (a, b)]
        if len(ends[0]) != len(ends[1]):
            raise Bad(f"{where}: both ends are VCs (port:VPI:VCI) or both are VPs (port:VPI)")
        conn = []
        for e in ends:
            if not 0 <= e[1] <= 255:
                raise Bad(f"{where}: a VPI is a number from 0 to 255")
            if len(e) == 3:
                if not 32 <= e[2] <= 65535:
                    raise Bad(f"{where}: a VCI is a number from 32 to 65535 (0 to 31 are kept for signalling and OAM)")
                if tuple(e) in vcs:
                    raise Bad(f"{where}: port {e[0]} VPI {e[1]} VCI {e[2]} is already in another connection")
                vcs.add(tuple(e))
                conn.append((e[0], e[1], e[2]))
            else:
                if tuple(e) in vps:
                    raise Bad(f"{where}: port {e[0]} VPI {e[1]} is already in another VP connection")
                vps.add(tuple(e))
                conn.append((e[0], e[1], None))
        if conn[0] == conn[1]:
            raise Bad(f"{where}: both ends are the same")
        out.append(tuple(conn))
    return out


def format_vcs(vcs):
    def one(e):
        return f"{e[0]}:{e[1]}" if e[2] is None else f"{e[0]}:{e[1]}:{e[2]}"
    return "; ".join(f"{one(a)}={one(b)}" for a, b in vcs)


def check_attrs(node, attrs):
    """The attributes of a set_switch op, checked and written in their canonical form -> {attr: text}. Raises Bad."""
    typ = str(node.get("type") or "")
    if typ not in TYPES:
        raise Bad(f"{node.get('name') or 'this device'} is not a built-in switch")
    bad = set(attrs) - set(ATTRS)
    if bad:
        raise Bad("cannot change " + ", ".join(sorted(bad)))
    out = {}
    count = port_count(node)
    if "serial" in attrs:
        if typ not in SERIAL:
            raise Bad("only the Frame Relay and ATM switches have serial ports")
        n = _int(attrs["serial"], -1)
        if not 1 <= n <= MAX_PORTS:
            raise Bad(f"a switch has 1 to {MAX_PORTS} ports")
        used = [int(i) for i, f in (node.get("interfaces") or {}).items() if (f or {}).get("remote_id") and int(i) >= n]
        if used:
            raise Bad(f"port {used[0]} has a cable: unplug it before taking the port away")
        out["serial"], count = str(n), n
    if "ethernet" in attrs:
        if typ in SERIAL:
            raise Bad("the Frame Relay and ATM switches have serial ports only")
        # empty: the count it had before one was stored (an undo of the first change), the type's default
        n = _int(attrs["ethernet"], -1) if str(attrs["ethernet"] or "").strip() else INFO[typ]["ports"]
        if not 1 <= n <= MAX_PORTS:
            raise Bad(f"a switch has 1 to {MAX_PORTS} ports")
        used = sorted(int(i) for i, f in (node.get("interfaces") or {}).items()
                      if str((f or {}).get("network_id") or "0") not in ("", "0") and int(i) >= n)
        if used:
            raise Bad(f"port e{used[0]} has a cable: unplug it before taking the port away")
        out["ethernet"], count = str(n), n
    for key, parse, fmt, kind in (("switchports", parse_switchports, format_switchports, "ethswitch"),
                                  ("dlcis", parse_dlcis, format_dlcis, "frswitch"), ("vcs", parse_vcs, format_vcs, "atmswitch")):
        if key in attrs:
            if typ != kind:
                raise Bad(f"{key} belongs to the {INFO[kind]['name']}")
            out[key] = fmt(parse(attrs[key], count))
    if typ in SERIAL and "serial" in out and SETTINGS[typ] not in out:   # fewer ports: the table must still fit
        (parse_dlcis if typ == "frswitch" else parse_vcs)(node.get(SETTINGS[typ]) or "", count)
    if typ == "ethswitch" and "ethernet" in out and "switchports" not in out:
        parse_switchports(node.get("switchports") or "", count)
    return out


# ---------------------------------------------------------------- the launch spec (clusterspec.build hands built-in types here)
def annotate_ports(node, ports):
    """clusterspec.ports_of's ports for a built-in node: the FR and ATM switches have no Ethernet port at all ([]); each
    port of the Ethernet switch carries its VLAN setting (so a change reaches a running switch with the next port refresh,
    as a cable change does). Any other node: unchanged."""
    typ = str((node or {}).get("type") or "")
    if typ in SERIAL:
        return []
    if typ != "ethswitch":
        return ports
    try:
        table = parse_switchports(node.get("switchports") or "", port_count(node))
    except Bad:
        table = {}                                 # never a crash in a refresh: the start says why (spec below)
    return [{**p, "vlan": table.get(int(p["iface"]), {"mode": "access", "vlan": 1})} for p in ports]


def serial_links(view, nid, tenant, placement, running=None):
    """The serial cables of a FR or ATM switch: [{iface, local, remote, peer, peer_iface}] (the same shape and the same
    addresses as an IOL device's, clusterspec.serial_end), refused in a sentence when the other end cannot carry it."""
    import clusterspec
    node = (view.get("nodes") or {}).get(int(nid)) or {}
    typ, me = str(node.get("type") or ""), placement.get(str(int(nid)), clusterspec.MASTER)
    count, out = port_count(node), []
    for i, f in sorted((node.get("interfaces") or {}).items()):
        peer = _int((f or {}).get("remote_id"), 0)
        if not peer or (f or {}).get("type") != "serial":
            continue
        i, pif = int(i), _int(f.get("remote_if"), 0)
        if not 0 <= i < count:
            raise clusterspec.SpecError(f"a cable is on port {i}, and this switch has ports 0 to {count - 1}: give it more ports")
        other = (view.get("nodes") or {}).get(peer)
        if not other or other.get("type") not in SERIAL_PEERS:
            raise clusterspec.SpecError(f"the cable on port {i} goes to a device that has no serial port")
        if other.get("type") not in PEERS[typ]:
            raise clusterspec.SpecError(f"port {i} is {'an ATM' if typ == 'atmswitch' else 'a Frame Relay'} port and "
                                        f"{other.get('name') or 'node ' + str(peer)} has no such port at its end")
        there = placement.get(str(peer), clusterspec.MASTER)
        if running is not None and peer in running and there != me:
            raise clusterspec.SpecError(f"its cable to {other.get('name') or 'node ' + str(peer)} cannot be made: that device runs "
                                        "on another machine. Both ends of a serial cable run on one machine: stop both and "
                                        "start them together")
        out.append({"iface": i, "local": clusterspec.serial_end(*clusterspec.pair_of(tenant, nid), i),
                    "remote": clusterspec.serial_end(*clusterspec.pair_of(tenant, peer), pif),
                    "peer": peer, "peer_iface": pif, **({"switch": True} if other.get("type") in SERIAL else {})})
    return out


def build(lab_uuid, view, nid, tenant, console_port, placement, addr_of, running=None, also=None):
    """The launch spec of a built-in switching node (clusterspec.build's entry shape plus `sw`)."""
    import clusterspec
    node = (view.get("nodes") or {}).get(int(nid)) or {}
    typ = str(node.get("type") or "")
    count = port_count(node)
    sw = {"kind": typ, "ports": count}
    try:
        if typ == "ethswitch":
            table = parse_switchports(node.get("switchports") or "", count)
            sw["qinq"] = any(t["mode"] == "qinq" for t in table.values())
        elif typ == "frswitch":
            sw["map"] = [list(x) for x in parse_dlcis(node.get("dlcis") or "", count)]
        elif typ == "atmswitch":
            sw["map"] = [[list(a), list(b)] for a, b in parse_vcs(node.get("vcs") or "", count)]
    except Bad as err:
        raise clusterspec.SpecError(f"its settings cannot be used: {err}")
    if typ in SERIAL:
        sw["links"] = serial_links(view, nid, tenant, placement, running)
        ports = []
    else:
        counted = {**view, "nodes": {**view["nodes"], int(nid): {**node, "ethernet": str(count)}}}
        ports = clusterspec.ports_of(lab_uuid, counted, nid, tenant, placement, addr_of, running, also)
    return {"lab": lab_uuid, "node": int(nid), "name": str(node.get("name") or f"node{nid}"), "type": typ, "image": "",
            "cpu": 0, "ram": RAM_MB, "ethernet": 0 if typ in SERIAL else count, "console": "telnet",
            "console_port": int(console_port), "qemu": None, "ports": ports, "uuid": clusterspec.node_uuid(lab_uuid, nid, node),
            "sw": sw}

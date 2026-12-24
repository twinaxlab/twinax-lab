"""Open vSwitch networks (brief L6f, inventory #35), the master's side. A lab network of type `ovs` is an OVS bridge on
each machine that has a device on it (agent/l6f_ovsnet.py), for labs that need OpenFlow (an SDN controller, flow
tables). It is offered only where it can run: a machine whose agent reports OVS in its caps (installed and its database
answering); a device on such a network is placed only on such a machine, and a pin elsewhere is refused in a sentence.

The network's own settings are attributes of the network in the lab file, all optional:
  ovs_controller   OpenFlow controllers, e.g. "tcp:192.0.2.10:6653" (several: space separated); none = the bridge
                   switches by itself (fail mode standalone) until one is set
  ovs_protocols    OpenFlow versions, e.g. "OpenFlow13" or "OpenFlow10,OpenFlow13" (none: the OVS default)
  ovs_fail_mode    standalone (default: learns like a switch when no controller answers) or secure (drops instead)
  ovs_stp          1 to run 802.1D spanning tree on the bridge
"""
import re

TYPE = "ovs"
SETTINGS = ("ovs_controller", "ovs_protocols", "ovs_fail_mode", "ovs_stp")
NETWORK_KEYS = ("name", "name_at") + SETTINGS          # what set_network may change on an OVS network (name and its place on any)
PROTOCOLS = ("OpenFlow10", "OpenFlow11", "OpenFlow12", "OpenFlow13", "OpenFlow14", "OpenFlow15")
TARGET = re.compile(r"^(tcp|ssl):([A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\]):(\d{1,5})$|^(ptcp|pssl):(\d{1,5})(:[0-9A-Fa-f.:\[\]]+)?$", re.ASCII)
NO_OVS = "Open vSwitch is not installed on {machine}: an Open vSwitch network runs only on a machine that has it"


class Bad(ValueError):
    pass


def is_target(token):
    """A controller address OVS takes, port 1 to 65535 (agent/l6f_ovsnet.is_target checks the same again)."""
    m = TARGET.fullmatch(token) if isinstance(token, str) else None
    # a listening port (ptcp:/pssl:) opens on this machine's loopback only: root's ovs-vswitchd on every address let anyone
    # who reaches the host reprogram the lab's flows (E2-12); a bare one is opened on 127.0.0.1 by the agent
    return bool(m) and 0 < int(m.group(3) or m.group(5)) < 65536 and m.group(6) in (None, ":127.0.0.1", ":[::1]")


def local(token):
    """A bare listening target (ptcp:6653) bound to 127.0.0.1 (agent/l6f_ovsnet.local does the same again)."""
    m = TARGET.fullmatch(token)
    return f"{token}:127.0.0.1" if m and m.group(4) and not m.group(6) else token


def is_ovs(net):
    return str((net or {}).get("type") or "") == TYPE


def check_attrs(net, attrs):
    """set_network's attrs, checked and in their stored form ("" removes a setting). Raises Bad with the sentence."""
    if not isinstance(attrs, dict) or not attrs:
        raise Bad("nothing to change")
    bad = set(attrs) - set(NETWORK_KEYS)
    if bad:
        raise Bad("cannot change " + ", ".join(sorted(bad)))
    out = {}
    for k, v in attrs.items():
        v = "" if v is None else str(v).strip()
        if k == "name":
            if not v or len(v) > 64 or any(ord(c) < 32 for c in v):
                raise Bad("a network's name is 1 to 64 characters on one line")
        elif k == "name_at":                              # where its name stands, put there by hand (any network, 12-24)
            if v and not re.fullmatch(r"-?\d{1,4},-?\d{1,4}", v):
                raise Bad("a name's place is two whole numbers, such as 0,40")
        elif not is_ovs(net):
            raise Bad("only an Open vSwitch network has these settings")
        elif k == "ovs_controller" and v:
            for t in v.split():
                m = TARGET.fullmatch(t)
                if m and m.group(4) and not is_target(t) and 0 < int(m.group(5)) < 65536:
                    raise Bad(f"{t}: a listening controller opens on this machine only: {m.group(4)}:<port> or "
                              f"{m.group(4)}:<port>:127.0.0.1")
                if not is_target(t):
                    raise Bad(f"{t} is not a controller address (tcp:<address>:<port>, ssl:..., ptcp:<port>)")
            v = " ".join(v.split())
        elif k == "ovs_protocols" and v:
            got = [p.strip() for p in v.split(",") if p.strip()]
            by = {p.lower(): p for p in PROTOCOLS}
            if not got or any(p.lower() not in by for p in got):
                raise Bad("OpenFlow versions are OpenFlow10 to OpenFlow15, comma separated")
            v = ",".join(sorted({by[p.lower()] for p in got}, key=PROTOCOLS.index))
        elif k == "ovs_fail_mode" and v:
            if v not in ("standalone", "secure"):
                raise Bad("the fail mode is standalone or secure")
        elif k == "ovs_stp" and v:
            if v not in ("0", "1"):
                raise Bad("spanning tree is 0 or 1")
        out[k] = v
    return out


def settings_of(net):
    """What the agent applies to the bridge: {controller: [..], protocols: [..], fail_mode, stp}. Read from the lab file,
    which is hostile input (an import, a lab moved in, an API write of the attributes unchecked): a value that is not one
    check_attrs would store is dropped here, never sent to the agent's root ovs-vsctl."""
    n = net or {}
    fail = str(n.get("ovs_fail_mode") or "standalone")
    # a bare listening target is sent bound to 127.0.0.1: an agent older than E2-12 would open it on every address
    return {"controller": [local(t) for t in str(n.get("ovs_controller") or "").split() if is_target(t)],
            "protocols": [p for p in str(n.get("ovs_protocols") or "").split(",") if p in PROTOCOLS],
            "fail_mode": fail if fail in ("standalone", "secure") else "standalone", "stp": str(n.get("ovs_stp") or "0") == "1"}


def port_fields(view, net_id):
    """Extra fields of a port on network `net_id` (clusterspec.ports_of): {"net_ovs": settings} on an OVS network."""
    net = ((view or {}).get("networks") or {}).get(net_id) if net_id else None
    return {"net_ovs": settings_of(net)} if is_ovs(net) else {}


def node_on_ovs(view, nid):
    """Is any port of node `nid` on an OVS network (its placement then needs a machine with OVS)?"""
    node = ((view or {}).get("nodes") or {}).get(int(nid)) or {}
    nets = (view or {}).get("networks") or {}
    return any(is_ovs(nets.get((f or {}).get("network_id"))) for f in (node.get("interfaces") or {}).values())


def has_ovs(member):
    return bool(((member or {}).get("caps") or {}).get("ovs"))


def check(spec, mid, cl):
    """A device whose ports are on an OVS network goes only to a machine with OVS. -> None, or SpecError."""
    if not any(p.get("net_ovs") is not None for p in spec.get("ports") or []):
        return
    import clusterspec
    try:
        m = next((p for p in cl.CTL.pool_members() if p["id"] == mid), None)
    except Exception:
        m = None
    if not has_ovs(m):
        raise clusterspec.SpecError(NO_OVS.format(machine=(m or {}).get("name") or mid or "this machine"))


def offered(members):
    """Is an Open vSwitch network offered at all? When at least one machine that runs devices has OVS."""
    return any(has_ovs(m) for m in members or [] if m.get("state") not in ("removed",))

"""A netlab topology (netlab.tools: nodes, links and the modules to configure) as a lab of twinax, from its public docs. netlab
names devices and links and leaves addresses and configs to its own run: here twinax's own planner does them (day0.plan), from
the topology's address pools, with OSPF on every router when the topology asks for it.

`read` gives what core.topology_import makes a lab from, with `plan` (what the planner is told) and `notes` (what is not brought).
"""
import ipaddress, math, re

from .common import INTERNAL, as_dict, as_list, free_name, natural_key, scalar

# netlab's device names -> (twinax's device type, a word its image must carry: IOL is one type with two kinds of image)
DEVICES = {"iosv": ("vios", ""), "iosvl2": ("viosl2", ""), "iol": ("iol", "L3"), "ioll2": ("iol", "L2"), "csr": ("csr1000vng", ""), "cat8000v": ("c8000v", ""),
           "eos": ("veos", ""), "nxos": ("nxosv9k", ""), "asav": ("asav", ""), "fortios": ("fortinet", ""), "arubacx": ("arubacx", ""),
           "cumulus": ("cumulus", ""), "dellos10": ("dellos10", ""), "exos": ("extremexos", ""), "vyos": ("vyos", ""), "routeros7": ("mikrotik", ""),
           "vsrx": ("vsrxng", ""), "vjunos-router": ("vjunosrouter", ""), "vjunos-switch": ("vjunosswitch", "")}
FRR = "quay.io/frrouting/frr:10.2.1"                               # the image of twinax's FRR router (devtypes/frr.json)
POOLS = {"p2p": "10.1.0.0/16", "lan": "172.16.0.0/16"}             # netlab's own defaults
TOP = {"name", "nodes", "links", "groups", "defaults", "module", "addressing"}
NODE = {"device", "image", "name", "module"}
MANAGEMENT = re.compile(r"(?i)^ma\d|mgm|mgnt|management|fxp0|^srvc-p$")
MAX_PORTS = 64
SHORT = {"gigabitethernet": "gi", "g": "gi", "gige": "gi", "gig": "gi", "ethernet": "e", "eth": "e", "et": "e", "fastethernet": "fa", "management": "ma", "mgmt": "ma"}


def data_ports(names):
    """The ids of {port id: name} a link may take: no management port, none the device keeps for itself."""
    own = "eth0" if any(re.match(r"swp\d", w) for w in names.values()) else None              # Cumulus's management port
    return [p for p, w in names.items() if w != own and not MANAGEMENT.search(w) and not INTERNAL.search(w)]


def port_key(name):
    """Ethernet0/1, eth0/1 and e0/1 are one port."""
    m = re.fullmatch(r"([a-z-]*)\s*(.*)", str(name).strip().lower())
    return (SHORT.get(m[1], m[1]), m[2]) if m else ("", str(name).lower())


def range_of(v):
    """(the IPv4 range of one of netlab's address pools, its parts that are not read)."""
    if isinstance(v, (dict, list)):
        v = as_dict(v)
        return scalar(v.get("ipv4")), sorted(str(k) for k in v if k != "ipv4")
    return scalar(v), []


def members(groups, name):
    """The nodes of a group, those of the groups in it too. Each group is looked at once: groups that hold each other kept
    the server busy for ever (final audit, Duet E-109)."""
    out, seen, todo = set(), {name}, [name]
    while todo:
        for m in map(str, as_list(groups[todo.pop()].get("members"))):
            if m not in groups:
                out.add(m)
            elif m not in seen:
                seen.add(m)
                todo.append(m)
    return out


def unfold(v):
    """netlab reads a dotted key as the nested one (`defaults.device: iosv`, `addressing.lan.ipv4: ...`), and its tutorials
    write their first line so: read as named only, the lab came with no device (final audit, Duet E-103)."""
    if not isinstance(v, dict):
        return v
    out = {}
    def put(into, k, x):
        if into.get(k) is None:                          # an empty `defaults:` line says nothing
            into[k] = x
        elif isinstance(into[k], dict) and isinstance(x, dict):
            into[k] = merge(into[k], x)
        elif x is not None:
            raise ValueError(f"it says {k} twice")
    def merge(a, b):
        a = dict(a)
        for k, x in b.items():
            put(a, k, x)
        return a
    for k, x in v.items():
        first, *rest = k.split(".") if isinstance(k, str) and all(k.split(".")) else [k]
        for part in reversed(rest):
            x = {part: x}
        put(out, first, x)
    return out


def is_netlab(y):
    return isinstance(y, dict) and isinstance(y.get("nodes"), (dict, list)) and "topology" not in y and "kind" not in y and "lab" not in y


def named(v, what):
    """{name: attributes} of netlab's nodes or groups: a list of names, a list of objects with a name, or an object."""
    if isinstance(v, dict):
        return {str(k): unfold(as_dict(x)) for k, x in v.items()}
    out = {}
    for x in as_list(v):
        name = str(scalar(x.get("name") if isinstance(x, dict) else x) or "")
        if not name:
            raise ValueError(f"one of its {what} has no name")
        out[name] = unfold(as_dict(x))
    return out


def flat_links(v):
    """netlab's links, a list or (grouped under a name) an object of lists."""
    return [x for part in v.values() for x in flat_links(part)] if isinstance(v, dict) else as_list(v)


def ends_of(link, nodes):
    """([(node, its attributes)], the link's other attributes) of one link, in any of netlab's forms."""
    if isinstance(link, str):
        parts = [link] if link in nodes else link.split("-")
        if not all(p in nodes for p in parts) and link.count("-") > 1:        # names with a "-" of their own
            cut = [(link[:i], link[i + 1:]) for i, c in enumerate(link) if c == "-"]
            parts = next((list(c) for c in cut if all(p in nodes for p in c)), parts)
        return [(p, {}) for p in parts], {}
    if isinstance(link, list):
        return [(str(scalar(x)), {}) for x in link], {}
    link = as_dict(link)
    link = {**unfold({k: v for k, v in link.items() if k not in nodes}), **{k: v for k, v in link.items() if k in nodes}}
    if "interfaces" in link:
        ends = [(str(scalar(x.get("node"))), as_dict(x)) if isinstance(x, dict) else (str(scalar(x)), {}) for x in as_list(link["interfaces"])]
        return ends, {k: v for k, v in link.items() if k != "interfaces"}
    return [(k, as_dict(v)) for k, v in link.items() if k in nodes], {k: v for k, v in link.items() if k not in nodes}


def read(y, definition, images, ports):
    """`definition(type)` = a device type's fields; `images(kind, type)` = the images of it here, oldest first; `ports(attributes)` =
    {number: name} of a device's interfaces. ValueError: a sentence on what is wrong."""
    from eveapi.labdoc import MAX_NODE as MAX_NODES
    y = {k: unfold(v) if k in ("defaults", "addressing") else v for k, v in unfold(y).items()}
    notes, nodes, defaults = [], named(y["nodes"], "nodes"), as_dict(y.get("defaults"))
    if len(nodes) > MAX_NODES:
        raise ValueError(f"it has {len(nodes)} devices; a lab here takes {MAX_NODES}")
    for k in sorted(set(map(str, y)) - TOP):
        notes.append(f"its {k} was not brought")
    for k in sorted(set(map(str, defaults)) - {"device"}):
        notes.append(f"its defaults for {k} were not brought")
    groups = named(y.get("groups") or {}, "groups")
    for g, v in groups.items():
        for k in sorted(set(map(str, v)) - {"members", "device", "module"}):
            notes.append(f"group {g}: its {k} was not brought")
    of_group = {g: members(groups, g) for g in groups}
    modules = {str(scalar(m)) for part in (y, *nodes.values(), *groups.values()) for m in (as_list(part.get("module")) or [part.get("module")]) if scalar(m)}
    for m in sorted(modules - {"ospf"}):
        notes.append(f"its {m} configuration was not brought: twinax writes addresses and OSPF")
    if "ospf" in modules and any("ospf" in map(str, as_list(n.get("module")) + [n.get("module")]) for n in (*nodes.values(), *groups.values())):
        notes.append("OSPF is on every router of the lab, in area 0")
    made, taken, routers, cols = {}, {}, 0, max(1, math.ceil(math.sqrt(len(nodes) or 1)))
    for i, (name, n) in enumerate(nodes.items()):
        ours = next((v for g, v in groups.items() if name in of_group[g] and v.get("device")), {})
        device = str(scalar(n.get("device")) or scalar(ours.get("device")) or scalar(defaults.get("device")) or "")
        for k in sorted(set(map(str, n)) - NODE):
            notes.append(f"{name}: its {k} was not brought")
        image = str(scalar(n.get("image")) or "")
        word = ""
        if device in ("linux", "frr"):
            tpl = "frr" if device == "frr" else "docker" if image else "vpcs"
            image = image or (FRR if device == "frr" else "")
            if tpl == "vpcs":
                notes.append(f"{name}: a Linux host is a PC here (address, gateway and ping)")
        elif device in DEVICES:
            (tpl, word), image = DEVICES[device], ""
        else:
            notes.append(f"{name} was not brought: " + (f"twinax has no device for netlab's {device}" if device else "it names no device"))
            continue
        routers += device not in ("linux", "ioll2", "iosvl2")
        made[name] = make_device(name, tpl, word, image, definition, images, notes, taken, 120 + 200 * (i % cols), 120 + 160 * (i // cols), i)
    links = []
    for i, link in enumerate(flat_links(y.get("links") or []), 1):
        ends, rest = ends_of(link, nodes)
        if rest:
            notes.append(f"link {i}: its {', '.join(sorted(map(str, rest)))} was not brought")
        unknown = [n for n, _ in ends if n not in nodes]
        if unknown or not ends:
            raise ValueError(f"its link {i} names {unknown[0] or 'a device'!r}, which is not one of its nodes" if unknown else f"its link {i} names no device")
        if len({n for n, _ in ends}) < len(ends):
            notes.append(f"link {i}: it names a device twice: only one of the two ends was brought")
        links.append([(n, a) for k, (n, a) in enumerate(ends) if n in made and n not in [x for x, _ in ends[:k]]])
    wired = {}                                               # node -> [(network, the port name asked)]
    networks = []
    for i, ends in enumerate(links, 1):
        if not ends:
            continue
        net = f"link-{i}"
        direct = len(ends) == 2
        xy = [(made[n]["left"], made[n]["top"]) for n, _ in ends]
        networks.append({"name": net, "type": "bridge", "visibility": 0 if direct else 1, "left": sum(a for a, _ in xy) // len(xy) + 10, "top": sum(b for _, b in xy) // len(xy) + (60 if len(xy) < 2 else 0)})
        for n, a in ends:
            wired.setdefault(n, []).append((net, str(scalar(a.get("ifname")) or "")))
            extra = sorted(set(map(str, a)) - {"ifname", "node"})
            if extra:
                notes.append(f"link {i}, {n}: its {', '.join(extra)} was not brought")
    wire(made, wired, ports, notes)
    pools, asked = {}, as_dict(y.get("addressing"))
    for k in sorted(set(map(str, asked)) - set(POOLS)):
        notes.append(f"its {k} addresses were not brought")
    for key, default in POOLS.items():
        v, more = range_of(asked.get(key))
        if more:
            notes.append(f"its {key} addresses: {', '.join(more)} was not brought")
        try:
            pools[key] = str(ipaddress.IPv4Network(str(v))) if v else default
        except ValueError:
            notes.append(f"its {key} addresses {v!r} are not an IPv4 range: {default} is used")
            pools[key] = default
    if routers:
        notes.append("netlab's loopback addresses were not made" + (": a router's number in the lab is its OSPF router id" if "ospf" in modules else ""))
    name = re.sub(r"[^A-Za-z0-9_ .+-]+", "-", str(scalar(y.get("name")) or "netlab"))[:60].strip() or "netlab"
    return {"name": name, "networks": networks, "nodes": [{k: v for k, v in d.items() if k != "_names"} for d in made.values()],
            "plan": {"ospf": "ospf" in modules, "pools": pools}, "notes": notes}


def wire(made, wired, ports, notes):
    """Each device's links on its ports: a port a link names when the device has it (more cards put in for it), else the next
    free one that is not a management port; a device gets ports enough for its links. `wired`: node -> [(network, port name)]."""
    for n, want in wired.items():
        d, used, placed = made[n], {}, set()
        said = d.get("name") or n                            # n is the file's own number of it ("n1"), which nobody knows
        if len(want) > MAX_PORTS:
            raise ValueError(f"{said} has {len(want)} links; a device here has at most {MAX_PORTS} ports")
        for key in {port_key(i) for _, i in want if i}:      # a port it names that comes with more cards: they are put in
            count = next((c for c in range(d["ethernet"], MAX_PORTS + 1) if key in map(port_key, ports({**d, "ethernet": c}).values())), None)
            d["ethernet"] = count or d["ethernet"]
        while True:                                          # enough ports for its links: a management port is never one of them
            names = ports(d)
            data = sorted(data_ports(names), key=lambda p: order(d, p))
            if len(data) >= len(want) or d["type"] == "vpcs" or d["ethernet"] >= MAX_PORTS:
                break
            d["ethernet"] += 1
        byname = {port_key(name): p for p, name in names.items()}
        for i, (net, ifname) in enumerate(want):
            p = byname.get(port_key(ifname)) if ifname else None
            if p is None and ifname and MANAGEMENT.search(ifname):          # "Management0/0", "MgmtEth0/RP0/CPU0/0": by its role
                p = next((q for q in names if q not in data and not INTERNAL.search(names[q])), None)
            if p is not None and p not in used:
                used[p] = net
                placed.add(i)
            elif ifname:
                notes.append(f"{said}: its port {ifname} is " + ("not one it has here" if p is None else "taken by another link") + ": the next free one is used")
        for i, (net, _) in enumerate(want):
            if i in placed:                                  # by link, not by network: two may go to one
                continue
            free = next((p for p in data if p not in used), None)
            if free is None:
                notes.append(f"{said}: " + (f"link {net[5:]}" if net.startswith("link-") else f"its link to {net}") + " was not brought: it has no port left")
                continue
            used[free] = net
        d["interfaces"] = {str(p): net for p, net in sorted(used.items())}


def make_device(name, tpl, word, image, definition, images, notes, taken, left, top, i):
    """One device of an imported lab: its type's fields, the newest image of it here (a word the image must carry: L2 or L3 for
    IOL), a name this server takes and that no other device of the lab has (`taken`). A missing image is said in `notes`."""
    d = {**(definition("docker") or {}), "type": "docker", "ram": 256, "icon": "Router.png"} if tpl == "frr" else definition(tpl) or {}
    kind = d.get("type") or "qemu"
    here = images(kind, tpl)
    if kind in ("qemu", "iol"):
        fits = sorted((x for x in here if not word or ("L2" in x.upper()) == (word == "L2")), key=natural_key)   # the newest last (review 12-22)
        image = fits[-1] if fits else f"{word}-not-here.bin" if kind == "iol" else f"{tpl}-not-here"      # named: an empty one takes any image of the type
        if not fits:
            notes.append(f"{name}: no image for it is on this server: add one in Images, then choose it in the device's settings")
    elif kind == "docker" and image not in here:
        notes.append(f"{name}: its image {image} is not on this server: add it in Images")
    plain = re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-")[:60] or f"Node{i + 1}"
    return {"name": free_name(plain, taken), "type": kind, "template": tpl, "image": image, "left": left, "top": top,
            **{k: d[k] for k in ("icon", "cpu", "ram", "console", "nvram", "qemu_options", "qemu_version", "qemu_arch", "qemu_nic") if d.get(k) not in (None, "")},
            "ethernet": int(d.get("ethernet") or 1), "interfaces": {}, "_names": {}}


def order(d, port):
    """A device's ports as its front shows them: an IOL's are numbered 0, 16, 32, 48, 1, ..."""
    return (port % 16, port // 16) if d["type"] == "iol" else (port, 0)

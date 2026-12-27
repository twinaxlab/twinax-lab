"""Three more lab files as labs of twinax (release order G step 2), read from their public docs and open sample files, never
from the other products' code: a Cisco Modeling Labs lab (its YAML, every schema 0.x), a VIRL 1.x topology (`.virl`, XML) and
a Kathará lab (`lab.conf`). Each gives what core.topology_import makes a lab from, as movein/netlab.py does: `nodes`, `networks`,
`configs` (startup configs by device name) and `notes` (every part that is not brought, in words: nothing is dropped silently).

The shapes are those of the files people share: a device type with no twinax match is not brought (said), a device whose image
is not on this server is made and said, a plain switch of the file is a network here, its outside connector is NAT.
"""
import math, re
import xml.etree.ElementTree as ET

from .common import as_dict, as_list, free_name, scalar
from .netlab import make_device, wire

# CML's node definitions -> (twinax's device type, a word its image must carry); None: a network here, not a device
CML = {"iosv": ("vios", ""), "iosvl2": ("viosl2", ""), "iol-xe": ("iol", "L3"), "iol": ("iol", "L3"), "ioll2-xe": ("iol", "L2"),
       "ioll2": ("iol", "L2"), "iol-xe-serial-4eth": ("iol", "L3"), "csr1000v": ("csr1000vng", ""), "cat8000v": ("c8000v", ""),
       "cat9000v-q200": ("cat9kvq200", ""), "cat9000v-uadp": ("cat9kvuadp", ""), "cat9000v": ("cat9kv", ""), "cat9800": ("c9800cl", ""),
       "nxosv9000": ("nxosv9k", ""), "nxosv": ("titanium", ""), "iosxrv9000": ("xrv9k", ""), "iosxrv": ("xrv", ""), "asav": ("asav", ""),
       "ftdv": ("ftd7", ""), "fmcv": ("fmc7", ""), "vwlc": ("vwlc", ""),
       "alpine": ("vpcs", ""), "desktop": ("vpcs", ""), "server": ("vpcs", ""), "ubuntu": ("vpcs", ""), "trex": ("vpcs", ""),
       "wan_emulator": ("vpcs", ""), "external_connector": None, "unmanaged_switch": None}
# VIRL's subtypes -> the same
VIRL = {"iosv": ("vios", ""), "iosvl2": ("viosl2", ""), "iol": ("iol", "L3"), "iol-l2": ("iol", "L2"), "csr1000v": ("csr1000vng", ""),
        "asav": ("asav", ""), "nx-osv": ("titanium", ""), "nx-osv 9000": ("nxosv9k", ""), "ios xrv": ("xrv", ""), "ios xrv 9000": ("xrv9k", ""),
        "server": ("vpcs", ""), "lxc": ("vpcs", ""), "unmanaged switch": None, "flat": None, "snat": None, "ext-router": None}
HOST_SAID = "a Linux host is a PC here (address, gateway and ping)"
CONFIG_NAMES = re.compile(r"(?i)(config\.txt|\.cfg|ios_config|iosxe_config|nxos_config|startup)")
MAX_NODES_HINT = 2000                                    # a file with more parts than this is not read further (a hostile file)


def is_cml(y):
    return isinstance(y, dict) and isinstance(y.get("lab"), dict) and isinstance(y.get("nodes"), list) and not {"topology", "format", "version"} & set(y)


def is_virl(text):
    head = str(text)[:4096]
    return bool(re.search(r"<topology\b", head)) and "cisco.com/VIRL" in head


def is_kathara(text):
    t = str(text)
    if re.search(r"^(version|format|topology|lab|nodes|kind|name):", t, re.M):    # a YAML lab (a startup script inside one may
        return False                                     # hold a line like IPS[0]=..., review of step 2, item 6)
    return not t.lstrip().startswith(("<", "{")) and bool(re.search(r'^\s*[A-Za-z0-9_.-]+\[[0-9]+\]\s*=\s*"?[A-Za-z0-9_./-]+"?\s*(#.*)?$', t, re.M))


def assemble(name, devices, links, definition, images, ports, notes):
    """devices: [{"key", "name", "tpl", "word", "image", "x", "y", "config", "net"}] (`net`: "bridge" or "nat" makes it a network,
    `tpl` None: not brought, already said); links: [[(device key, port name), ...]]. -> what core.topology_import takes."""
    from eveapi.labdoc import MAX_NODE
    real = [d for d in devices if d.get("tpl") and not d.get("net")]
    if len(real) > MAX_NODE:
        raise ValueError(f"it has {len(real)} devices; a lab here takes {MAX_NODE}")
    fin = lambda v: v is not None and math.isfinite(float(v))
    for d in devices:                                    # a place that is no finite number (1e999): set in the grid instead
        if not (fin(d.get("x")) and fin(d.get("y"))):
            d["x"] = d["y"] = None
    xs = [float(d["x"]) for d in devices if d.get("x") is not None] or [0.0]
    ys = [float(d["y"]) for d in devices if d.get("y") is not None] or [0.0]
    cols = max(1, math.ceil(math.sqrt(len(devices) or 1)))
    def where(d, i):                                     # the file's own places, moved so the leftmost and topmost sit at 120
        if d.get("x") is None or d.get("y") is None:
            return 120 + 200 * (i % cols), 120 + 160 * (i // cols)
        return int(float(d["x"]) - min(xs)) + 120, int(float(d["y"]) - min(ys)) + 120
    made, taken, configs, by_key, nets, net_of, net_names = {}, {}, {}, {}, [], {}, {}
    parent = {}                                          # switches joined by a cable are one network (union-find)
    def top(k):
        while parent.get(k, k) != k:
            k = parent[k]
        return k
    for i, d in enumerate(devices):
        if d.get("net"):
            parent[d["key"]] = d["key"]
    for ends in links:
        sw = [k for k, _ in ends if k in parent]
        if len(sw) >= 2:
            for k in sw[1:]:
                parent[top(k)] = top(sw[0])
    for i, d in enumerate(devices):
        left, top_ = where(d, i)
        if d.get("net"):
            root = top(d["key"])
            if root not in net_of:
                plain = re.sub(r"[^A-Za-z0-9_ .+-]+", "-", d["name"]).strip("-")[:60] or f"net{i + 1}"
                plain = free_name(plain, net_names)
                net_of[root] = plain
                nets.append({"name": plain, "type": "nat" if d["net"] == "nat" else "bridge", "visibility": 1, "left": left, "top": top_})
            continue
        if not d.get("tpl"):
            continue
        made[d["key"]] = make_device(d["name"], d["tpl"], d.get("word", ""), d.get("image", ""), definition, images, notes, taken, left, top_, i)
        if made[d["key"]]["type"] in ("qemu", "iol"):     # a PC or a container keeps its type's own
            made[d["key"]].update({k: d[k] for k in ("ram", "cpu") if d.get(k)})
        by_key[d["key"]] = d
        text = d.get("config")
        if text and made[d["key"]]["type"] in ("qemu", "iol", "dynamips"):
            configs[made[d["key"]]["name"]] = text
        elif text:
            notes.append(f"{d['name']}: its startup script was not brought (a PC here)")
    wired, called = {}, {d["key"]: d["name"] for d in devices}
    for i, ends in enumerate(links, 1):
        here = [(k, p) for k, p in ends if k in made]
        switch = next((top(k) for k, _ in ends if k in parent), None)
        lost = [k for k, _ in ends if k not in made and k not in parent]
        if lost:
            notes.append(f"link {i}: its end on {called.get(lost[0], lost[0])} was not brought, as that device was not")
            if len(here) < 2 and switch is None:          # a cable with one end left goes nowhere: not made
                continue
        if switch is not None:
            for k, p in here:
                wired.setdefault(k, []).append((net_of[switch], p))
            continue
        if not here:
            continue
        net = free_name(f"link-{i}", net_names)          # a switch of the file may carry that name: two networks, never one
        # one end alone (a machine on a domain of its own): a network all the same
        xy = [(made[k]["left"], made[k]["top"]) for k, _ in here]
        nets.append({"name": net, "type": "bridge", "visibility": 0 if len(here) == 2 else 1,
                     "left": sum(a for a, _ in xy) // len(xy) + 10, "top": sum(b for _, b in xy) // len(xy)})
        for k, p in here:
            wired.setdefault(k, []).append((net, p))
    wire(made, wired, ports, notes)
    nodes = [{k: v for k, v in d.items() if k != "_names"} for d in made.values()]
    clean = re.sub(r"[^A-Za-z0-9_ .+-]+", "-", str(name or "lab"))[:60].strip() or "lab"
    return {"name": clean, "networks": nets, "nodes": nodes, "configs": configs, "notes": notes}


# ------------------------------------------------------------------ Cisco Modeling Labs (YAML, schema 0.x)
def cml_config(n, name, notes):
    """The startup config of a CML node: a text, or the main file of a list of files (the others said)."""
    c = n.get("configuration")
    if isinstance(c, str):
        return c
    files = [as_dict(f) for f in as_list(c) if isinstance(f, dict)]
    if not files:
        return ""
    main = next((f for f in files if CONFIG_NAMES.search(str(scalar(f.get("name")) or ""))), files[0])
    for f in files:
        if f is not main:
            notes.append(f"{name}: its file {scalar(f.get('name'))} was not brought (only its startup config)")
    return str(scalar(main.get("content")) or "")


def read_cml(y, definition, images, ports):
    notes, devices, links = [], [], []
    lab = as_dict(y.get("lab"))
    for k in sorted(set(map(str, y)) - {"lab", "nodes", "links", "annotations", "smart_annotations"}):
        notes.append(f"its {k} was not brought")
    if y.get("annotations") or y.get("smart_annotations"):
        notes.append("its drawings (texts, boxes, lines) were not brought")
    if str(scalar(lab.get("notes")) or "").strip():
        notes.append("its notes were not brought: they are in the file")
    nodes = [as_dict(n) for n in as_list(y.get("nodes"))][:MAX_NODES_HINT]
    ifname = {}
    for i, n in enumerate(nodes):
        key, label = str(scalar(n.get("id")) if n.get("id") not in (None, "") else f"n{i}"), str(scalar(n.get("label")) or f"node{i + 1}")
        kind = str(scalar(n.get("node_definition")) or "")
        for f in as_list(n.get("interfaces")):
            f = as_dict(f)
            ifname[(key, str(scalar(f.get("id"))))] = "" if str(scalar(f.get("type"))) == "loopback" else str(scalar(f.get("label")) or "")
        d = {"key": key, "name": label, "x": scalar(n.get("x")), "y": scalar(n.get("y"))}
        if kind == "external_connector":
            d["net"] = "nat"
            notes.append(f"{label}: an outside connector is NAT here")
        elif kind == "unmanaged_switch":
            d["net"] = "bridge"
        elif kind in CML:
            d["tpl"], d["word"] = CML[kind]
            if d["tpl"] == "vpcs":
                notes.append(f"{label}: {HOST_SAID}")
            d["config"] = cml_config(n, label, notes)
            for k, ours in (("ram", "ram"), ("cpus", "cpu")):     # its own memory (MB) and processors, when the file sets them
                v = str(scalar(n.get(k)) or "")
                if v.isdecimal() and 0 < int(v) <= (1 << 20):
                    d[ours] = int(v)
            for k in ("boot_disk_size", "data_volume"):
                if scalar(n.get(k)) not in (None, "", 0):
                    notes.append(f"{label}: its {k} was not brought: the device type's own is used")
        else:
            notes.append(f"{label} was not brought: " + (f"twinax has no device for CML's {kind}" if kind else "it names no device type"))
        devices.append(d)
    for i, l in enumerate(as_list(y.get("links"))[:MAX_NODES_HINT * 4], 1):
        l = as_dict(l)
        ends = [(str(scalar(l.get(f"n{s}"))), ifname.get((str(scalar(l.get(f"n{s}"))), str(scalar(l.get(f"i{s}")))), "")) for s in (1, 2)]
        if any(not k or k == "None" for k, _ in ends):
            raise ValueError(f"its link {i} does not name both of its ends")
        if any(v not in (None, "", {}) for k, v in as_dict(l.get("conditioning")).items() if k != "enabled"):
            notes.append(f"link {i}: its delay and loss were not brought: set them on the cable here")
        links.append(ends)
    keys = {d["key"] for d in devices}
    for i, ends in enumerate(links, 1):
        unknown = [k for k, _ in ends if k not in keys]
        if unknown:
            raise ValueError(f"its link {i} names {unknown[0]!r}, which is not one of its nodes")
    return assemble(scalar(lab.get("title")) or "CML lab", devices, links, definition, images, ports, notes)


# ------------------------------------------------------------------ VIRL 1.x (.virl, XML)
def read_virl(text, definition, images, ports):
    if re.search(r"<!(?!--|\[CDATA\[)", text):                                     # no entity or doctype is ever expanded
        raise ValueError("it carries a DOCTYPE or an entity, which is not read")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise ValueError(f"its XML cannot be read ({e})")
    tag = lambda e: e.tag.rsplit("}", 1)[-1]
    notes, devices, links, names = [], [], [], {}
    nodes = [e for e in root if tag(e) == "node"][:MAX_NODES_HINT]
    for i, n in enumerate(nodes, 1):
        label = n.get("name") or f"node{i}"
        sub = (n.get("subtype") or "").strip()
        x, _, y = (n.get("location") or "").partition(",")
        d = {"key": str(i), "name": label, "x": x or None, "y": y or None}
        names[str(i)] = [e.get("name") or "" for e in n if tag(e) == "interface"]
        entries = {e.get("key"): (e.text or "") for x_ in n if tag(x_) == "extensions" for e in x_ if tag(e) == "entry"}
        low = sub.lower()
        if low in ("flat", "snat", "ext-router") or n.get("type") == "ASSET":
            d["net"] = "nat"
            notes.append(f"{label}: an outside network is NAT here")
        elif low == "unmanaged switch":
            d["net"] = "bridge"
        elif low in VIRL or low.startswith(("lxc", "docker")):
            d["tpl"], d["word"] = VIRL.get(low) or ("vpcs", "")
            if d["tpl"] == "vpcs":
                notes.append(f"{label}: {HOST_SAID}")
            d["config"] = entries.get("config", "")
        else:
            notes.append(f"{label} was not brought: twinax has no device for VIRL's {sub or 'unnamed type'}")
        devices.append(d)
    for i, c in enumerate((e for e in root if tag(e) == "connection"), 1):
        ends = []
        for side in ("src", "dst"):
            m = re.search(r"node\[(\d+)\].*interface\[(\d+)\]", c.get(side) or "")
            if not m or not (0 < int(m[1]) <= len(nodes)):
                raise ValueError(f"its connection {i} does not name a node of the file")
            k = str(int(m[1]))                           # node[01] is node[1]
            port = names[k][int(m[2]) - 1] if 0 < int(m[2]) <= len(names[k]) else ""
            ends.append((k, port))
        links.append(ends)
    if any(tag(e) == "annotations" for e in root):
        notes.append("its drawings were not brought")
    return assemble(root.get("name") or "VIRL lab", devices, links, definition, images, ports, notes)


# ------------------------------------------------------------------ Kathará (lab.conf)
KATHARA_IMAGE = "kathara/base"
KATHARA_VALUE = r"""(?P<q>["\']?)(?P<v>.*?)(?P=q)"""             # both kinds of quotes, and the other kind inside ("Bob's lab")


def read_kathara(text, definition, images, ports):
    """lab.conf: `node[N]=domain` cables (one network per collision domain), `node[image]=...`; LAB_NAME / LAB_DESCRIPTION."""
    notes, order, attrs, cables, meta = [], [], {}, {}, {}
    for no, raw in enumerate(str(text).splitlines()[:20000], 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.fullmatch(r'([A-Za-z0-9_.-]+)\[([A-Za-z0-9_]+)\]\s*=\s*' + KATHARA_VALUE, line)
        if m:
            node, key, val = m[1], m[2], m["v"].strip()
            if node not in attrs:
                order.append(node)
                attrs[node] = {}
            if key.isdecimal():
                domain, _, mac = val.partition("/")
                cables.setdefault(node, []).append((int(key), domain))
                if mac:
                    notes.append(f"{node}: the MAC address of its eth{int(key)} was not brought: {mac[:40]}")
            else:
                attrs[node][key] = val
            continue
        m = re.fullmatch(r'([A-Z_]+)\s*=\s*' + KATHARA_VALUE, line)
        if m:
            meta[m[1]] = m["v"]
            continue
        raise ValueError(f"its line {no} is not a lab.conf line: {raw.strip()[:60]!r}")
    devices = []
    for node in order:
        image = attrs[node].pop("image", KATHARA_IMAGE)
        for k in sorted(attrs[node]):
            notes.append(f"{node}: its {k} was not brought")
        devices.append({"key": node, "name": node, "tpl": "docker", "image": image})
    notes.append("the machines' .startup files and folders were not brought: they sit beside lab.conf")
    domains = {}
    for node in order:
        for port, dom in sorted(cables.get(node, [])):
            domains.setdefault(dom, []).append((node, f"eth{port}"))
    for dom, ends in domains.items():
        if len(ends) > 2:
            devices.append({"key": f"domain {dom}", "name": dom, "net": "bridge"})
            ends = ends + [(f"domain {dom}", "")]
        domains[dom] = ends
    return assemble(meta.get("LAB_NAME") or "Kathara lab", devices, list(domains.values()), definition, images, ports, notes)

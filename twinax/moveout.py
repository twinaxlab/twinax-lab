"""A lab taken to another tool (A3): a GNS3 portable project, a containerlab topology, a netlab topology. Written from their
public file formats only, the same ones `movein/` reads, so a lab that goes out comes back (tests/unit/test_moveout.py).

Each writer gives (file name, bytes, notes). What the other tool has no place for is named in the notes, never dropped
silently. Images stay here: the notes say which ones the other tool needs, and under which name.
"""
import base64, io, ipaddress, json, re, uuid, zipfile

import core, labpath, unl
from core import Fail, EXTRA_ROUTES
from movein import netlab as netlab_in
from movein.common import CLAB, INTERNAL          # the kind table, shared with the import (which must not load core)

SWITCHES = ("ethswitch", "ethhub", "frswitch", "atmswitch")
DISK = re.compile(r"(hd|virtio|scsi|sata)([a-d])\.(qcow2|img)")
GNS3_BUS = {"hd": "ide", "virtio": "virtio", "scsi": "scsi", "sata": "sata"}
# twinax's device types -> netlab's device names: the import's own table the other way round
NETLAB = {**{ours: theirs for theirs, (ours, _) in netlab_in.DEVICES.items()}, "iol": "iol", "ceos": "eos", "csr1000v": "csr", "frr": "frr",
          "linux": "linux", "vpcs": "linux"}


STAYS = "What the devices saved on their own disks, their day-0 files and the delay, loss and speed set on cables stay here."


def num(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


class Lab:
    """What every writer reads: the devices, what each cable joins, the networks with a place on the drawing."""

    def __init__(self, tree, files=None):
        self.view, self.tree, self.notes = unl.view(tree), tree, [STAYS]
        self.nodes, self.files = self.view["nodes"], files or image_files
        for n in tree.getroot().iter("node"):         # a Dynamips router's modules: attributes of old files, else elements
            if num(n.get("id")) in self.nodes:
                self.nodes[num(n.get("id"))].update({"slot" + s.get("id"): s.get("module") for s in n.findall("slot") if (s.get("id") or "").isdigit() and s.get("module")})
        self.cables, self.shared = [], {}             # [((node, iface), (node, iface))], {network id: (network, [(node, iface)])}
        plugged, seen = {}, set()
        for nid, n in sorted(self.nodes.items()):
            for iid, i in sorted(n["interfaces"].items()):
                far = (num(i.get("remote_id")), num(i.get("remote_if")))
                if i.get("type") == "serial":
                    if far[0] in self.nodes and (far, (nid, iid)) not in seen:
                        seen.add(((nid, iid), far))
                        self.cables.append(((nid, iid), far))
                elif num(i.get("network_id")) in self.view["networks"]:
                    plugged.setdefault(num(i["network_id"]), []).append((nid, iid))
        for wid, w in sorted(self.view["networks"].items()):
            ends = plugged.get(wid, [])
            if len(ends) == 2 and num(w.get("visibility"), 1) == 0 and w.get("type", "bridge") == "bridge":
                self.cables.append(tuple(ends))
            elif ends:
                self.shared[wid] = (w, ends)
        if self.view["texts"]:
            self.notes.append("The texts, shapes and pictures of the drawing stay here.")

    def serial(self, end):
        return self.nodes[end[0]]["interfaces"][end[1]].get("type") == "serial"

    def config(self, nid):
        """The startup config the lab keeps for the device, as text; None: it has none."""
        if str(self.nodes[nid].get("config") or "0") == "0":
            return None
        c = unl.startup_config(self.tree, nid)
        return c.decode("utf-8", "replace") if isinstance(c, bytes) else c

    def label(self, end):
        n = self.nodes[end[0]]
        return f"{n.get('name')} {n['interfaces'].get(end[1], {}).get('name') or end[1]}"


def image_files(image):
    """The disks of a QEMU image here, under any name; [] when the image is not on this machine."""
    import os
    import imagepaths
    folder = os.path.join(imagepaths.IMAGES_ROOT, "qemu", image)
    try:
        return sorted(f for f in os.listdir(folder) if f.endswith((".qcow2", ".img", ".iso")))
    except OSError:
        return []


def plain(names, short=()):
    """{key: name}: letters, digits, - and _ only, each its own (the other tools make host names and folders of them). Those in
    `short` are names of a Linux interface: at most 15 letters."""
    out, taken = {}, set()
    for k, name in names.items():
        most = 15 if k in short else 50
        base = re.sub(r"[^A-Za-z0-9_-]+", "-", str(name or "")).strip("-_")[:most].strip("-_") or (f"net{k[1]}" if isinstance(k, tuple) else f"node{k}")
        new, i = base, 2
        while new.lower() in taken:
            new, i = f"{base[:most - len(str(i)) - 1]}-{i}", i + 1
        taken.add(new.lower())
        out[k] = new
    return out


# ------------------------------------------------------------------ GNS3
def gns3_port(typ, iface):
    """GNS3's (adapter, port) of an interface: what movein/gns3lab.port_of reads back."""
    if typ in SWITCHES:
        return 0, iface
    if typ == "iol":
        return iface % 16, iface // 16
    if typ == "dynamips":
        slot, port = divmod(iface, 16)
        return (0, 16 * (slot - 7) + port) if slot >= 8 else (slot, port)        # a WIC bay: ports 16, 32, 48 of adapter 0
    return iface, 0


def gns3_switch(n):
    typ, count = n["type"], max(num(n.get("ethernet")), num(n.get("serial")), 1)
    if typ == "ethhub":
        return "ethernet_hub", {"ports_mapping": [{"name": f"Ethernet{i}", "port_number": i} for i in range(count)]}
    return "ethernet_switch", {"ports_mapping": [{"name": f"Ethernet{i}", "port_number": i, "type": "access", "vlan": 1} for i in range(count)]}


def gns3(tree, title, files=None):
    lab = Lab(tree, files)
    uid = lambda what: str(uuid.uuid5(uuid.NAMESPACE_URL, f"{lab.view['id']}/{what}"))        # the same lab, the same project
    nodes, links, inside, need, gone = [], [], {}, {}, set()
    name = plain({k: n.get("name") for k, n in lab.nodes.items()})
    spot = lambda a: {"x": round((num(a.get("left")) + 48) / 1.5 - 30), "y": round((num(a.get("top")) + 32) / 1.5 - 30), "z": 1}

    def add(key, label, typ, props, at, console="telnet", symbol=None):
        nodes.append({"compute_id": "local", "node_id": uid(key), "name": label, "node_type": typ, "properties": props, "console_type": console,
                      "symbol": symbol or ":/symbols/computer.svg", **spot(at)})

    for nid, n in sorted(lab.nodes.items()):
        typ, image, config, kept = n.get("type"), str(n.get("image") or ""), lab.config(nid), None
        folder = "project-files/{}/" + uid(nid) + "/"
        if typ == "qemu":
            props = {"platform": n.get("qemu_arch") or "x86_64", "ram": num(n.get("ram"), 1024), "cpus": num(n.get("cpu"), 1), "linked_clone": True,
                     "adapters": num(n.get("ethernet"), 1), "adapter_type": n.get("qemu_nic") or "e1000"}
            if n.get("firstmac"):
                props["mac_address"] = n["firstmac"]
            here, free = lab.files(image), list("abcd")
            for f in sorted(here or ["hda.qcow2"], key=lambda f: (DISK.sub(r"\2", f), f)):
                as_, m = f"{image}-{f}", DISK.fullmatch(f)
                if f != "cdrom.iso" and not (m and free):
                    lab.notes.append(f"{n.get('name')}: the file {f} of its image has no place in GNS3.")
                    continue
                need[as_] = f"qemu/{image}/{f}" if here else None
                if not m:
                    props["cdrom_image"] = as_
                    continue
                letter = m[2] if m[2] in free else free[0]       # hda and virtioa in one image: the second takes the next place
                free.remove(letter)
                props[f"hd{letter}_disk_image"], props[f"hd{letter}_disk_interface"] = as_, GNS3_BUS[m[1]]
            screen = n.get("console") if n.get("console") in ("vnc", "spice") else "telnet"
            if screen == "telnet":
                props["options"] = "-nographic"
            add(nid, name[nid], "qemu", props, n, screen, ":/symbols/router.svg" if "Router" in str(n.get("icon")) else None)
        elif typ == "iol":
            need[image] = f"iol/bin/{image}"
            add(nid, name[nid], "iou", {"application_id": nid if 0 < nid <= 512 else 1, "path": image, "ethernet_adapters": num(n.get("ethernet"), 1),
                                        "serial_adapters": num(n.get("serial")), "ram": num(n.get("ram"), 1024), "nvram": num(n.get("nvram"), 1024),
                                        "use_default_iou_values": False}, n, symbol=":/symbols/router.svg")
            kept = folder.format("iou") + "startup-config.cfg"
        elif typ == "dynamips":
            need[image] = f"dynamips/{image}"
            chassis = {"c1710": ("c1700", "1710")}.get(n.get("template"), (str(n.get("template")), ""))
            slots = {("wic%d" % (int(k[4:]) - 8) if int(k[4:]) >= 8 else k): v for k, v in n.items() if re.fullmatch(r"slot\d+", k) and v}
            add(nid, name[nid], "dynamips", {"platform": chassis[0], **({"chassis": chassis[1]} if chassis[1] else {}), "image": image, "dynamips_id": nid,
                                             "ram": num(n.get("ram"), 256), "nvram": num(n.get("nvram"), 128), **slots,
                                             **({"idlepc": n["idlepc"]} if n.get("idlepc") else {})}, n, symbol=":/symbols/router.svg")
            kept = folder.format("dynamips") + f"configs/i{nid}_startup-config.cfg"
        elif typ == "docker":
            add(nid, name[nid], "docker", {"image": image, "adapters": num(n.get("ethernet"), 1)}, n, "vnc" if n.get("console") == "vnc" else "telnet")
        elif typ == "vpcs":
            add(nid, name[nid], "vpcs", {}, n, symbol=":/symbols/vpcs_guest.svg")
            kept = folder.format("vpcs") + "startup.vpc"
        elif typ in ("ethswitch", "ethhub"):
            kind, props = gns3_switch(n)
            add(nid, name[nid], kind, props, n, "none", ":/symbols/ethernet_switch.svg")
            if n.get("switchports"):
                lab.notes.append(f"{n.get('name')}: its VLANs stay here: every port is in VLAN 1 there.")
        else:
            gone.add(nid)
            lab.notes.append(f"{n.get('name')} stays here: a {typ} device has no place in this export.")
            continue
        if config and kept:
            inside[kept] = config
        elif config:
            inside[f"startup-configs/{name[nid]}.cfg"] = config
            lab.notes.append(f"{n.get('name')}: GNS3 gives no startup config to a device of this kind: it is in the file, under startup-configs.")

    def link(a, b, said, serial=False):
        links.append({"link_id": uid("link " + said), "link_type": "serial" if serial else "ethernet", "nodes": [
            {"node_id": x[0], "adapter_number": x[1], "port_number": x[2]} for x in (a, b)]})
    end = lambda e: (uid(e[0]), *gns3_port(lab.nodes[e[0]].get("type"), e[1]))
    for a, b in lab.cables:
        if a[0] not in gone and b[0] not in gone:
            link(end(a), end(b), f"{a} {b}", lab.serial(a))
    for wid, (w, ends) in lab.shared.items():
        typ, key, ends = str(w.get("type") or "bridge"), f"net {wid}", [e for e in ends if e[0] not in gone]
        label = plain({wid: w.get("name") or f"Net-{wid}"})[wid]
        if typ == "nat" or typ.startswith("pnet"):
            if typ == "nat":
                props = {}
            else:
                props = {"ports_mapping": [{"interface": "eth0", "name": "eth0", "port_number": 0, "type": "ethernet"}]}
                lab.notes.append(f"{w.get('name')}: it is a cloud on the card eth0 there: choose the card of that machine.")
            if len(ends) > 1:                         # a port of theirs takes one cable: a switch between
                add(key + " switch", label + "-switch", "ethernet_switch", gns3_switch({"type": "ethswitch", "ethernet": len(ends) + 1})[1], w, "none", ":/symbols/ethernet_switch.svg")
                for i, e in enumerate(ends, 1):
                    link(end(e), (uid(key + " switch"), 0, i), f"{e} {key}")
                link((uid(key), 0, 0), (uid(key + " switch"), 0, 0), key)
            elif ends:
                link(end(ends[0]), (uid(key), 0, 0), key)
            if ends:
                add(key, label, "nat" if typ == "nat" else "cloud", props, {**w, "top": num(w.get("top")) - (90 if len(ends) > 1 else 0)}, "none", ":/symbols/cloud.svg")
            continue
        if typ not in ("bridge", "ovs"):
            lab.notes.append(f"{w.get('name')}: it is a network inside the lab there.")
        add(key, label, "ethernet_switch", gns3_switch({"type": "ethswitch", "ethernet": max(len(ends), 8)})[1], w, "none", ":/symbols/ethernet_switch.svg")
        for i, e in enumerate(ends):
            link(end(e), (uid(key), 0, i), f"{e} {key}")
    if any(n.get("type") == "qemu" for n in lab.nodes.values()):
        lab.notes.append("The QEMU options and the firmware of the virtual machines stay here: GNS3 starts them its own way.")
    if any(n.get("type") == "docker" for n in lab.nodes.values()):
        lab.notes.append("The memory and CPU limits of the containers stay here.")
    for as_, here in sorted(need.items()):
        lab.notes.append(f"GNS3 needs the image {as_}" + (f": here it is {here}." if here else ": it is not on this server either."))
    project = {"name": title, "project_id": uid("project"), "revision": 9, "version": "2.2.0", "type": "topology", "auto_close": True, "auto_open": False,
               "auto_start": False, "scene_width": 2000, "scene_height": 1000, "topology": {"computes": [], "drawings": [], "links": links, "nodes": nodes}}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("project.gns3", json.dumps(project, indent=2))
        for path, text in sorted(inside.items()):
            z.writestr(path, text)
    return title + ".gns3project", out.getvalue(), lab.notes


# ------------------------------------------------------------------ containerlab
def inner(n):
    """The ports a VM keeps for itself ("Internal use" of an XRv 9000): containerlab has no name for them (Duet V-9)."""
    if n.get("type") != "qemu":
        return set()
    from movein.gns3lab import _ports
    return {i for i, w in _ports({**n, "ethernet": max(num(n.get("ethernet")), 8)}).items() if INTERNAL.search(w)}


def linear(n, iface):
    """The device's ports counted 0, 1, 2 as containerlab's ethN does (an IOL's are 0, 16, 32, 48, 1, ...)."""
    return 4 * (iface % 16) + iface // 16 if n.get("type") == "iol" else iface - sum(1 for i in inner(n) if i < iface)


def vpcs_lines(config, port):
    """A VPCS's `ip <address> [mask] [gateway]` as the commands of a Linux container. The mask is /24, 24 or 255.255.255.0,
    before or after the gateway, as VPCS takes it. -> (commands, the `ip` lines that are not carried: dhcp, IPv6, ...)."""
    out, left = [], []
    for line in (config or "").splitlines():
        words = line.split()
        if not words or words[0] != "ip":
            continue
        try:
            addr, _, size = words[1].partition("/")
            addr, gw = ipaddress.IPv4Address(addr), None
            for w in words[2:]:
                if w.isdigit() and int(w) <= 32:
                    size = w
                elif w.startswith("255."):
                    size = ipaddress.IPv4Network(f"0.0.0.0/{w}").prefixlen
                else:
                    gw = ipaddress.IPv4Address(w)
            size = ipaddress.IPv4Network(f"0.0.0.0/{size or 24}").prefixlen
        except (IndexError, ValueError):
            left.append(" ".join(words))
            continue
        out = [f"ip addr add {addr}/{size} dev {port}", *([f"ip route replace default via {gw}"] if gw else [])]    # the last one counts
    return out, left


def clab(tree, title, files=None):
    from labyaml.yamlsub import dumps
    lab = Lab(tree, files)
    bridges = [k for k, n in lab.nodes.items() if n.get("type") in ("ethswitch", "ethhub")] + [("net", w) for w in lab.shared]
    name = plain({k: n.get("name") for k, n in lab.nodes.items()} | {("net", w): v[0].get("name") or f"net{w}" for w, v in lab.shared.items()}, bridges)
    plug = {k: f"tx{i}" for i, k in enumerate(bridges, 1)}        # a bridge's ports are interfaces of that machine itself: no two alike
    nat = {e for w, ends in lab.shared.values() if w.get("type") == "nat" for e in ends}
    nodes, links, shift, need = {}, [], {}, set()
    own = {(nid, i) for nid, n in lab.nodes.items() for i in inner(n)}
    lost = {e for pair in lab.cables for e in pair if e in own} | {e for _, ends in lab.shared.values() for e in ends if e in own}
    lab.notes += [f"The cable at {lab.label(e)} stays here: containerlab has no name for a port the device keeps for itself." for e in sorted(lost)]
    lab.cables = [p for p in lab.cables if not lost & set(p)]
    lab.shared = {k: (w, [e for e in ends if e not in lost]) for k, (w, ends) in lab.shared.items()}
    for nid, n in sorted(lab.nodes.items()):
        typ, tpl, config = n.get("type"), str(n.get("template") or ""), lab.config(nid)
        kind = "linux" if typ == "vpcs" else "bridge" if typ in ("ethswitch", "ethhub") else CLAB.get(tpl) or ("linux" if typ == "docker" else None)
        if not kind:
            lab.notes.append(f"{n.get('name')} stays here: containerlab has no device of this type ({tpl or typ}).")
            continue
        used = {linear(n, i) for i, f in n["interfaces"].items() if f.get("type", "ethernet") == "ethernet" and (nid, i) not in nat}
        shift[nid] = 1 if kind != "bridge" and 0 in used else 0       # its port 0 is containerlab's own management network
        if shift[nid] and typ != "vpcs":
            lab.notes.append(f"{n.get('name')}: containerlab keeps the first port of a device for itself, so each port is one further there"
                             + (": change the names in its startup config." if config else "."))
        d = nodes[name[nid]] = {"kind": kind}
        if kind == "bridge":
            if n.get("switchports"):
                lab.notes.append(f"{n.get('name')}: its VLANs stay here: the bridge there has none.")
            lab.notes.append(f"{n.get('name')}: make the bridge {name[nid]} on that machine first (ip link add {name[nid]} type bridge; ip link set {name[nid]} up).")
        elif typ == "vpcs":
            d["image"] = "alpine:latest"
            lines, left = vpcs_lines(config, "eth1")
            if left:
                lab.notes.append(f"{n.get('name')}: not carried from its startup config: {'; '.join(left)}.")
            if lines:
                if (nid, 0) in nat:
                    lab.notes.append(f"{n.get('name')}: its address stays here: containerlab gives it one, with its way outside.")
                else:
                    d["exec"] = lines
        else:
            image = str(n.get("image") or "")
            d["image"] = image if typ == "docker" else f"vrnetlab/{kind}:" + (re.sub(r"^.*?-(?=\d)", "", image) or "latest")
            if typ != "docker":
                need.add(d["image"])
            if kind == "cisco_iol" and "L2" in image.upper():
                d["type"] = "L2"
            if config and kind != "linux":
                d["startup-config"] = config if config.endswith("\n") else config + "\n"
            elif config:
                lab.notes.append(f"{n.get('name')}: its startup config stays here: containerlab gives none to a container.")
        d["labels"] = {"graph-posX": str(num(n.get("left"))), "graph-posY": str(num(n.get("top")))}
    end = lambda e: f"{name[e[0]]}:{plug[e[0]]}-{e[1]}" if e[0] in plug else f"{name[e[0]]}:eth{linear(lab.nodes[e[0]], e[1]) + shift[e[0]]}"
    for a, b in lab.cables:
        if a[0] not in shift or b[0] not in shift:
            continue
        if lab.serial(a):
            lab.notes.append(f"The serial cable {lab.label(a)} - {lab.label(b)} stays here: containerlab has none.")
        else:
            links.append({"endpoints": [end(a), end(b)]})
    for wid, (w, ends) in lab.shared.items():
        ends, typ = [e for e in ends if e[0] in shift], str(w.get("type") or "bridge")
        if typ == "nat":                              # containerlab's management network reaches the outside already, on port 0
            for e in ends:
                if e[0] in plug:
                    lab.notes.append(f"{lab.label(e)}: its cable to {w.get('name')} stays here: a bridge there has no way outside of its own.")
                elif linear(lab.nodes[e[0]], e[1]) != 0:
                    links.append({"type": "mgmt-net", "endpoint": {"node": name[e[0]], "interface": end(e).split(":")[1]}, "host-interface": f"tx{wid}-{e[0]}-{e[1]}"[:15]})
            continue
        if not ends:
            continue
        b = name[("net", wid)]
        nodes[b] = {"kind": "bridge", "labels": {"graph-posX": str(num(w.get("left"))), "graph-posY": str(num(w.get("top")))}}
        lab.notes.append(f"{w.get('name')}: make the bridge {b} on that machine first (ip link add {b} type bridge; ip link set {b} up)"
                         + ("." if typ in ("bridge", "ovs") else ", with the card of that machine it goes out by in it."))
        links += [{"endpoints": [end(e), f"{b}:{plug[('net', wid)]}-{i}"]} for i, e in enumerate(ends, 1)]
    for image in sorted(need):
        lab.notes.append(f"containerlab needs the image {image}: make it with vrnetlab from your own disk, and correct its name in the file if it differs.")
    text = dumps({"name": plain({0: title})[0], "topology": {"nodes": nodes, **({"links": links} if links else {})}})
    return title + ".clab.yml", text.encode(), lab.notes


# ------------------------------------------------------------------ netlab
def netlab(tree, title, files=None):
    from labyaml.yamlsub import dumps
    lab = Lab(tree, files)
    name = plain({k: n.get("name") for k, n in lab.nodes.items()})
    nodes, links, configs = {}, [], 0
    for nid, n in sorted(lab.nodes.items()):
        tpl = str(n.get("template") or "")
        device = "ioll2" if tpl == "iol" and "L2" in str(n.get("image")).upper() else NETLAB.get(tpl) or ("linux" if n.get("type") == "docker" else None)
        if n.get("type") in ("ethswitch", "ethhub"):
            device = "linux"
            lab.notes.append(f"{n.get('name')}: it is a Linux device there, without the switch's own ports.")
        if not device:
            lab.notes.append(f"{n.get('name')} stays here: netlab has no device of this type ({tpl}).")
            continue
        nodes[name[nid]] = {"device": device, **({"image": n["image"]} if n.get("type") == "docker" and n.get("image") else {})}
        configs += bool(lab.config(nid))
    at = lambda e: {name[e[0]]: {"ifname": str(lab.nodes[e[0]]["interfaces"][e[1]].get("name") or f"eth{e[1]}")}}
    for a, b in lab.cables:
        if name[a[0]] in nodes and name[b[0]] in nodes:
            if a[0] == b[0] or lab.serial(a):
                lab.notes.append(f"The cable {lab.label(a)} - {lab.label(b)} stays here: netlab has no such link.")
            else:
                links.append({**at(a), **at(b)})
    for w, ends in lab.shared.values():
        ends = [e for e in ends if name[e[0]] in nodes]
        if w.get("type", "bridge") not in ("bridge", "ovs"):
            lab.notes.append(f"{w.get('name')}: it is a link between its devices there, without the way outside.")
        if len({e[0] for e in ends}) < len(ends):
            lab.notes.append(f"{w.get('name')}: a device is on it twice: only one of its cables is in the file.")
        if ends:
            links.append({k: v for e in ends for k, v in at(e).items()})
    for long in sorted(k for k in nodes if len(k) > 16):
        lab.notes.append(f"{long}: netlab takes names of at most 16 letters: shorten it in the file.")
    if configs:
        lab.notes.append("The startup configs stay here: netlab writes its own, with its own addresses.")
    clab_only = any(n.get("type") in ("iol", "docker") for n in lab.nodes.values())       # netlab's own default is virtual machines, which have neither
    return title + ".netlab.yml", dumps({"name": plain({0: title})[0][:12], **({"provider": "clab"} if clab_only else {}), "nodes": nodes, **({"links": links} if links else {})}).encode(), lab.notes


TO = {"gns3": gns3, "containerlab": clab, "netlab": netlab}


def r_out(c):
    """GET /labs/to?lab=/folder/name.yaml&as=gns3|containerlab|netlab -> {"name", "data" (base64), "notes"}."""
    import engine, labstore
    lab, make = core.need_lab(c.user), TO.get(c.q.get("as"))
    if not make:
        raise Fail(400, "as must be " + ", ".join(TO))
    try:
        engine.get(core.LABS + lab).flush()           # an edit still in the write delay goes too
        tree = labstore.read(core.LABS + lab).tree
    except (OSError, ValueError) as e:
        raise Fail(409, f"the lab could not be exported ({e})")
    name, data, notes = make(tree, labpath.name(lab.rsplit("/", 1)[-1]))
    return {"name": name, "data": base64.b64encode(data).decode(), "notes": notes}


EXTRA_ROUTES[("GET", "/labs/to")] = r_out

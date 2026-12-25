"""Devices made of several VMs (brief L6d), the master's side: one node in the lab, several VMs on one machine.

Three bundles, each twinax's own definition over the part families of lane L3 (`twinax/devices/`):
  vmxpair    Juniper vMX: the control plane (VCP, vmxvcp) and the forwarding plane (VFP, vmxvfp)
  vqfxpair   Juniper vQFX: the routing engine (RE, vqfxre) and the packet forwarding engine (PFE, vqfxpfe)
  timosdist  Nokia SR OS distributed vSIM: a control card (CPM, timoscpm[-ng]) and one line card (IOM, timosiom[-ng])
             per eight ports the node has
The first part is the control part: its console is the node's console, its disks are the node's disks (synced, carried
by a move, snapshotted as today). The other parts keep no configuration of their own (the vendors' forwarding planes and
line cards take theirs from the control part at every boot); their disks live beside the node's and go with a wipe.
Wiring inside the device never shows in the lab: two parts are joined by a UDP tunnel on a loopback address of the
device's own (127.128-191.<a>.<b>, made from its console port: pair_of; the same idea as the serial links' 127.64-127), several parts by a hub inside the
control part's QEMU (its own `hubport`), so no frame between parts passes through code of ours.

Labs that model vMX or vQFX as two separate nodes are left exactly as they are: those are two plain QEMU
devices. Every Nokia node, alone or a part, boots with its card line in SMBIOS (Nokia's vSIM rule); the licence there is
only ever the node's own setting `timos_license`, never one from a definition.

Pure: no I/O except `folders()` (image folder names) and `part_sockets()` (the agent's plan file on this server).
"""
import json, math, os, re, uuid as uuidmod

BUNDLES = {
    "vmxpair": {
        "name": "vMX", "description": "Juniper vMX router, control plane and forwarding plane as one device",
        "icon": "Juniper-2D-RE-S.svg", "kind": "router", "eth_name": ["em0 / fxp0"], "eth_format": "ge-0/0/{0}",
        # Juniper's KVM guide: VCP em0 = fxp0 (management), em1 = the internal link to the VFP; VFP eth0 = its own
        # management, eth1 = the internal link, eth2 and on = ge-0/0/0 and on
        "variants": [{"control": "vmxvcp", "parts": [
            {"name": "vcp", "family": "vmxvcp", "nics": ["lab:0", "link:int"]},
            {"name": "vfp", "family": "vmxvfp", "nics": ["none", "link:int", "lab:1+"], "partner": True, "release": True}]}],
    },
    "vqfxpair": {
        "name": "vQFX", "description": "Juniper vQFX switch, routing engine and forwarding engine as one device",
        "note": "Not yet supported: its ports pass no traffic",    # parked 12-09 (owner): FPC Online, ARP answered, IP never reaches the PFE
        "icon": "Juniper-2D-RE-S.svg", "kind": "switch", "eth_name": ["em0 / fxp0"], "eth_format": "xe-0/0/{0}",
        # vQFX: RE em0 = fxp0, em1 = the internal link to the PFE, em2 unused, em3 and on = xe-0/0/0 and on; PFE em0 = its
        # management, em1 = the internal link
        "variants": [{"control": "vqfxre", "parts": [
            {"name": "re", "family": "vqfxre", "nics": ["lab:0", "link:int", "none", "lab:1+"]},
            {"name": "pfe", "family": "vqfxpfe", "nics": ["none", "link:int"], "partner": True}]}],
    },
    "timosdist": {
        "name": "SR OS", "description": "Nokia SR OS router, control card and line cards as one device (distributed vSIM)",
        "icon": "Router-2D-Nokia-SROS-S.svg", "kind": "router", "eth_name": ["A/1"], "eth_format": "{1}/1/{1-8}",
        # Nokia's vSIM guide: on every VM the first vNIC is management (A/1 on the CPM, unused on a line card), the second
        # the switch fabric, the others the line card's MDA ports; one image for every card, the card from SMBIOS
        "per_card": 8,
        "variants": [{"control": "timoscpm-ng", "parts": [
                          {"name": "cpm", "family": "timoscpm-ng", "nics": ["lab:0", "link:sf"]},
                          {"name": "iom", "family": "timosiom-ng", "nics": ["none", "link:sf", "lab:card"], "card": True, "same_image": True}]},
                     {"control": "timoscpm", "parts": [
                          {"name": "cpm", "family": "timoscpm", "nics": ["lab:0", "link:sf"]},
                          {"name": "iom", "family": "timosiom", "nics": ["none", "link:sf", "lab:card"], "card": True, "same_image": True}]}],
    },
}
NOKIA = ("vsr", "cpm", "iom")         # `nokia_type` of the Nokia families (integrated, control card, line card)
MAX_CARDS = 10                        # line card slots of the largest vSIM chassis (SR-12)
MAX_PART_NICS = 24                    # network cards one part may have (its PCI slots, after disks and display)
LINK_BASE = 31000                     # UDP port of part 0's first wiring end; below every console port (32768 and up)
LINK_STRIDE = 64                      # ports per part: 0-31 its NICs, 32 and on the hub's ends toward the other parts


class Refused(Exception):
    """The device cannot be built this way; the message is shown to the user (clusterspec turns it into a SpecError)."""


def is_bundle(t):
    return str(t or "") in BUNDLES


def _int(v, default=0):
    m = re.match(r"\s*[+-]?\d+", str(v if v is not None else ""))
    return int(m.group()) if m else default


# ---------------------------------------------------------------- definitions (contract C2's shape)
def _variant_defs(b, vendor, get):
    out = []
    for v in b["variants"]:
        parts = []
        for p in v["parts"]:
            d = get(p["family"], vendor)
            if not d:
                break
            parts.append({**p, "def": {k: x for k, x in d.items() if k != "options"}})
        else:
            out.append({"control": v["control"], "parts": parts})
    return out


def definition(t, vendor="", get=None):
    """The bundle's definition in the shape `devdefs.get` gives (flat keys + `options`), with `multivm`: its variants and
    each part's own family definition for this CPU maker. None for anything that is not a bundle."""
    b = BUNDLES.get(str(t or ""))
    if not b:
        return None
    if get is None:
        import devdefs
        get = devdefs.get
    variants = _variant_defs(b, vendor, get)
    if not variants:
        return None
    first = variants[-1]["parts"]                      # the classic image line is the default shape (one card)
    ctl = first[0]["def"]
    flat = {"type": "qemu", "name": b["name"], "description": b["description"], "icon": b["icon"], "console": "telnet",
            "cpu": sum(_int(p["def"].get("cpu"), 1) for p in first), "cpulimit": 1,
            "ram": sum(_int(p["def"].get("ram"), 1024) for p in first),
            "ethernet": default_ports(t, first), "eth_name": list(b["eth_name"]), "eth_format": b["eth_format"],
            "qemu_arch": ctl.get("qemu_arch") or "x86_64", "qemu_nic": ctl.get("qemu_nic") or "e1000",
            "qemu_options": ctl.get("qemu_options") or ""}
    for k in ("management_address", "timos_line", "nokia_type"):         # what the node settings show for a Nokia bundle
        if ctl.get(k) not in (None, ""):
            flat[k] = ctl[k]
    return {**flat, "options": {k: {"value": v} for k, v in flat.items()}, "multivm": {"bundle": str(t), "variants": variants}}


def default_ports(t, parts):
    """The node's port count when it is added: what the part families have (one line card for SR OS)."""
    n = 0
    for p in parts:
        eth = _int(p["def"].get("ethernet"), 0)
        for spec in p["nics"]:
            if spec == "lab:0":
                n += 1
            elif spec in ("lab:1+", "lab:card"):
                n += max(0, eth - p["nics"].index(spec))
    return n


def config_family(t, image=""):
    """The family whose config methods (apply at boot, export) a node of template `t` uses: a bundle's control family
    for its image, else `t` itself (lane L6c's `cfgrunner.methods` asks this)."""
    b = BUNDLES.get(str(t or ""))
    if not b:
        return str(t or "")
    return _pick_variant(b["variants"], image)["control"]


def _pick_variant(variants, image):
    """The variant whose control family names the image's folder (`timoscpm-ng-23.10` -> timoscpm-ng); the longest name
    wins, so `timoscpm-` never takes an -ng image. No match: the last (the classic line)."""
    hits = [v for v in variants if str(image or "").startswith(v["control"] + "-")]
    return max(hits, key=lambda v: len(v["control"])) if hits else variants[-1]


# ---------------------------------------------------------------- images
def folders(kind="qemu"):
    """Image folder names of `kind` on this server: twinax's own folder, then the legacy one while it exists (imagepaths, C5)."""
    import imagepaths
    roots = imagepaths.roots()
    out = set()
    for r in roots:
        d = os.path.join(r, kind)
        try:
            out.update(n for n in os.listdir(d) if os.path.isdir(os.path.join(d, n)))
        except OSError:
            continue
    return sorted(out)


def _version_key(name):
    return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.split(r"(\d+)", name) if x]


_ROLE_TAG = re.compile(r"-(VCP|VFP|RE|PFE|CPM|IOM)$", re.I)        # a part's role at the end of a folder name


def _of_family(family, names):
    """Folders of exactly `family` (`timoscpm-1.0` is timoscpm's, `timoscpm-ng-1.0` is not)."""
    rx = re.compile(rf"^{re.escape(family)}-(?!ng-).+$") if not family.endswith("-ng") else re.compile(rf"^{re.escape(family)}-.+$")
    return sorted((n for n in names if rx.match(n)), key=_version_key)


def partner_image(part, control_family, control_image, names):
    """The image of a non-control part: the same version of its family as the control image; else that family's newest;
    else, for a family that runs the same image as the control part (SR OS cards), the control image itself. None = none."""
    version = str(control_image)[len(control_family) + 1:]
    same = f"{part['family']}-{version}"
    if same in names:
        return same
    have = _of_family(part["family"], names)
    # the same release under its own role tag (vmxvcp-17.1R1.8-domestic-VCP with vmxvfp-17.1R1.8-domestic-VFP): without
    # this the newest VFP of another release was taken (lane proof 12-06)
    base = _ROLE_TAG.sub("", version)
    tagged = [n for n in have if _ROLE_TAG.sub("", n[len(part["family"]) + 1:]) == base]
    if tagged:
        return tagged[-1]
    if part.get("release"):
        # a part that must be of the control image's release (a vMX's forwarding plane): another name of the same
        # release is taken, another release never. Before, the newest image of the family was, without a word: the
        # picker offered a control image whose own forwarding image was missing and two releases ran as one device
        # (audit 12-08, M74)
        rel = _release(version)
        same = [n for n in have if rel and _release(n[len(part["family"]) + 1:]) == rel]
        return same[-1] if same else None
    if have:
        return have[-1]                        # a part with versions of its own (a vQFX's PFE): its family's newest
    return control_image if part.get("same_image") else None


def _release(version):
    """The release a folder's version names: 18.2R1 of 18.2R1.9-domestic, 17.1 of 17.1-R1; "" when it names none."""
    m = re.search(r"\d+\.\d+[A-Za-z]+\d+|\d+(?:\.\d+)+", str(version))
    return m.group(0).lower() if m else ""


def images(t, names, vendor="", get=None):
    """The images a bundle node can be given: its control family's folders that have every partner image."""
    d = definition(t, vendor, get)
    if not d:
        return []
    out = []
    for v in d["multivm"]["variants"]:
        for img in _of_family(v["control"], names):
            if all(partner_image(p, v["control"], img, names) for p in v["parts"][1:]):
                out.append(img)
    return sorted(set(out), key=_version_key)


def template_data(t, vendor="", names=None, get=None):
    """A bundle's template in the shape /api/list/templates/<t> answers (`options` with the image list), for
    live.add_node while that route is still asked (it does not know the bundles). None for anything else."""
    d = definition(t, vendor, get)
    if not d:
        return None
    imgs = images(t, folders() if names is None else names, vendor, get)
    opts = {k: dict(v) for k, v in d["options"].items()}
    opts["image"] = {"value": imgs[-1] if imgs else "", "list": {i: i for i in imgs}}
    return {"type": "qemu", "description": d["description"], "options": opts, "multivm": d["multivm"]}


# ---------------------------------------------------------------- Nokia SMBIOS
def nokia_type(node, tpl):
    v = node.get("nokia_type") or (tpl or {}).get("nokia_type") or (((tpl or {}).get("options") or {}).get("nokia_type") or {}).get("value")
    return str(v) if v in NOKIA else None


def _tpl_value(tpl, key):
    v = (tpl or {}).get(key)
    if v in (None, ""):
        v = (((tpl or {}).get("options") or {}).get(key) or {}).get("value")
    return v


def product(role, line, address="", licence=""):
    """SR OS's SMBIOS product string (Nokia vSIM guide): the management address and the licence for a control card or an
    integrated router, then the card line. `licence` is the node's own setting only."""
    words = []
    if role in ("vsr", "cpm") and str(address or "").strip():
        words.append(f"address={str(address).strip()}@active")
    if role in ("vsr", "cpm") and str(licence or "").strip():
        words.append(f"license-file={str(licence).strip()}")
    if str(line or "").strip():
        words.append(" ".join(str(line).split()))
    return "TIMOS:" + " ".join(words)


def smbios_of(node, tpl):
    """{"smbios": product string} for a Nokia node (a lone timos/timoscpm/timosiom), {} for any other."""
    role = nokia_type(node, tpl)
    if not role:
        return {}
    line = node.get("timos_line") or _tpl_value(tpl, "timos_line")
    address = node.get("management_address") or _tpl_value(tpl, "management_address")
    return {"smbios": product(role, line, address, node.get("timos_license"))}


def card_line(cpm_line, iom_line, slot):
    """A line card's line in slot `slot`, in the control card's chassis (one chassis per device)."""
    chassis = re.search(r"(?i)\bchassis=(\S+)", str(cpm_line or ""))
    out = re.sub(r"(?i)\bslot=\S+", f"slot={int(slot)}", str(iom_line or ""), count=1)
    if "slot=" not in out.lower():
        out = f"slot={int(slot)} " + out
    if chassis:
        out = re.sub(r"(?i)\bchassis=\S+", f"chassis={chassis.group(1)}", out) if re.search(r"(?i)\bchassis=", out) else f"{out} chassis={chassis.group(1)}"
    return " ".join(out.split())


def node_attrs(t, body, op):
    """What a new node of a Nokia family or bundle keeps of its own: its management address and
    card line from the definition, and a licence only when the user gave one."""
    out = {}
    if (body or {}).get("nokia_type") in NOKIA:
        for k in ("management_address", "timos_line"):
            if (body or {}).get(k) not in (None, ""):
                out[k] = str(body[k])
    if (op or {}).get("timos_license") not in (None, ""):
        out["timos_license"] = str(op["timos_license"])
    return out


# ---------------------------------------------------------------- the launch spec's parts
def end_of(tenant, nid, part, slot):
    """One wiring end of a part: a loopback address of the device's own and the port of (part, slot)."""
    return [f"127.{128 + int(nid) // 256 % 64}.{int(tenant) % 256}.{int(nid) % 256}", LINK_BASE + LINK_STRIDE * int(part) + int(slot)]


def private_mac(tenant, nid, part, nic):
    """A part's NIC that is not a lab port: the lab MAC shape with the part in the fifth byte (lab ports have 00 there)."""
    return f"50:{int(tenant) % 256:02x}:{int(nid) // 512 % 256:02x}:{int(nid) % 512 % 256:02x}:{0x10 + int(part):02x}:{int(nic) % 256:02x}"


def _sizes(parts, ram, cpu, name):
    """Each part's RAM and vCPUs from the node's totals. Every part gets at least its family's RAM (the vendor's figure);
    more RAM on the node is shared in proportion. Less than the sum is refused in a sentence, never started short."""
    floors = [_int(p["def"].get("ram"), 1024) for p in parts]
    need = sum(floors)
    if ram < need:
        each = ", ".join(f"{p['name'].upper()} {f} MB" for p, f in zip(parts, floors))
        raise Refused(f"{name} needs {need} MB of RAM in all for its {len(parts)} parts ({each}): give it {need} MB or more")
    extra, rams = ram - need, []
    for f in floors:
        rams.append(f + extra * f // need)
    rams[0] += ram - sum(rams)                       # what rounding left goes to the control part
    want = [max(1, _int(p["def"].get("cpu"), 1)) for p in parts]
    total = sum(want)
    cpus = [max(1, round(cpu * w / total)) for w in want] if cpu > 0 else want
    return rams, cpus


def expand(node, tpl, tenant, nid):
    """The node's parts: [{name, family, role, def, nics: [(kind, value)], line?}] and the card count. `nics` kinds: lab
    (logical port), link (internal link name), none (a card left unplugged)."""
    mv = (tpl or {}).get("multivm") or {}
    b = BUNDLES.get(str(mv.get("bundle") or node.get("template") or ""))
    if not b or not mv.get("variants"):
        raise Refused(f"{node.get('template')!r} is not a device made of several VMs")
    v = _pick_variant(mv["variants"], node.get("image"))
    eth = max(1, _int(node.get("ethernet"), 1))
    per = int(b.get("per_card") or 0)
    cards = min(MAX_CARDS, max(1, math.ceil((eth - 1) / per))) if per else 1
    if per and eth - 1 > per * MAX_CARDS:
        raise Refused(f"{node.get('name') or 'this device'} can have at most {1 + per * MAX_CARDS} ports ({MAX_CARDS} line cards of {per})")
    parts, port = [], 1
    for p in v["parts"]:
        for c in range(cards if p.get("card") else 1):
            nics = []
            for spec in p["nics"]:
                if spec == "lab:0":
                    nics.append(("lab", 0))
                elif spec == "lab:1+":
                    while port < eth:
                        nics.append(("lab", port)); port += 1
                elif spec == "lab:card":
                    for _ in range(per):
                        if port < eth:
                            nics.append(("lab", port)); port += 1
                elif spec.startswith("link:"):
                    nics.append(("link", spec[5:]))
                else:
                    nics.append(("none", None))
            name = f"{p['name']}{c + 1}" if p.get("card") else p["name"]
            if len(nics) > MAX_PART_NICS:
                raise Refused(f"its {name.upper()} would need {len(nics)} network cards; {MAX_PART_NICS} is the most one part can have: "
                              "give the device fewer ports")
            parts.append({**p, "name": name, "nics": nics, "slot": c + 1 if p.get("card") else None})
    if port < eth:
        raise Refused(f"{node.get('name') or 'this device'} has {eth} ports; its parts carry {port}")
    parts[0]["role"] = "control"
    return v, parts, cards


def extend(spec, view, nid, tenant, tpl, files_of, names=None):
    """clusterspec.build's spec of a bundle node -> the same spec with `multivm` (every part after the control one, with
    its image, size, QEMU options and NIC plan), `qemu` = the control part's, `ram`/`cpu` = the node's totals."""
    node = (view.get("nodes") or {}).get(int(nid)) or {}
    label = node.get("name") or f"node {nid}"
    import clusterspec
    me = clusterspec.pair_of(tenant, nid)                  # its wiring's loopback and MACs: one per device (A2)
    try:
        v, parts, cards = expand(node, tpl, tenant, nid)
        rams, cpus = _sizes(parts, _int(node.get("ram"), 0), _int(node.get("cpu"), 0), label)
    except Refused as e:
        raise _spec_error(str(e))
    image = str(node.get("image") or "")
    names = folders() if names is None else names
    ports = {int(p["iface"]): p for p in spec.get("ports") or []}
    hub = {}                                                    # link -> parts on it (a link on 3+ parts is a hub in part 0)
    for i, p in enumerate(parts):
        for kind, val in p["nics"]:
            if kind == "link":
                hub.setdefault(val, []).append(i)
    out_parts, ctl_line = [], node.get("timos_line") or _tpl_value(tpl, "timos_line")
    for i, p in enumerate(parts):
        d = p["def"]
        if i == 0:
            img, q = image, dict(spec.get("qemu") or {})
            # the node's own QEMU options and card model when the user changed them from its type's (audit 12-08, M92: the
            # control VM ignored them); else the part's own, as before
            own = lambda k: node.get(k) if node.get(k) and str(node.get(k)) != str(_tpl_value(tpl, k) or "") else None
            import l6g_firmware                          # the part's firmware stays when the node's own string names none (D1-01)
            q.update(arch=d.get("qemu_arch") or q.get("arch") or "x86_64",
                     options=(l6g_firmware.keep_firmware(own("qemu_options"), d.get("qemu_options")) if own("qemu_options")
                              else d.get("qemu_options") or ""),
                     nic=own("qemu_nic") or d.get("qemu_nic") or "e1000")
        else:
            img = partner_image(p, v["control"], image, names)
            if not img:
                raise _spec_error(f"{label} needs a {p['family']} image beside its {image}: add one (same version) to the images")
            import clusterspec
            ds = clusterspec.disks("qemu", img, files_of, d.get("qemu_options") or "")
            if not ds:
                raise _spec_error(f"image {img} (the {p['name'].upper()} of {label}) has no disk files on the master")
            q = {"arch": d.get("qemu_arch") or "x86_64", "options": d.get("qemu_options") or "", "nic": d.get("qemu_nic") or "e1000", "disks": ds}
        role = d.get("nokia_type") if d.get("nokia_type") in NOKIA else None
        if role:
            line = ctl_line if i == 0 else card_line(ctl_line, d.get("timos_line"), p["slot"] or 1)
            address = node.get("management_address") or _tpl_value(tpl, "management_address")
            q["smbios"] = product(role, line, address, node.get("timos_license"))
        else:
            q.pop("smbios", None)
        nics = []
        for n, (kind, val) in enumerate(p["nics"]):
            if kind == "lab":
                if val not in ports:
                    raise _spec_error(f"port {val} of {label} has no place on its parts")
                nics.append({"nic": n, "lab": int(val)})
                continue
            row = {"nic": n, "mac": private_mac(*me, i, n)}
            members = hub.get(val, []) if kind == "link" else []
            if kind == "none" or len(members) < 2:
                row["none"] = True
            elif len(members) == 2:
                other = members[1] if members[0] == i else members[0]
                peer_nic = next(m for m, (k2, v2) in enumerate(parts[other]["nics"]) if k2 == "link" and v2 == val)
                row["udp"] = {"local": end_of(*me, i, n), "remote": end_of(*me, other, peer_nic)}
            elif i == members[0]:
                row["hub"] = val                          # the hub's own NIC; its ends toward the others are in `hubs`
            else:
                row["udp"] = {"local": end_of(*me, i, n), "remote": end_of(*me, members[0], 32 + members.index(i))}
            nics.append(row)
        part = {"name": p["name"], "family": p["family"], "role": "control" if i == 0 else "part", "image": img,
                "ram": rams[i], "cpu": cpus[i], "uuid": _part_uuid(spec, node, i, p["name"]), "qemu": q, "nics": nics}
        hubs = []
        for link, members in sorted(hub.items()):
            if len(members) > 2 and i == members[0]:
                for j in members[1:]:
                    peer_nic = next(m for m, (k2, v2) in enumerate(parts[j]["nics"]) if k2 == "link" and v2 == link)
                    hubs.append({"link": link, "local": end_of(*me, i, 32 + members.index(j)), "remote": end_of(*me, j, peer_nic)})
        if hubs:
            part["hubs"] = hubs
        out_parts.append(part)
    ctl = out_parts[0]
    return {**spec, "qemu": ctl["qemu"], "ram": sum(rams), "cpu": sum(cpus),
            "multivm": {"bundle": (tpl.get("multivm") or {}).get("bundle"), "cards": cards, "parts": out_parts}}


def finish(spec, view, nid, tenant, tpl, files_of):
    """devtypes.resolve's last step for a launch spec (clusterspec.build's): a Nokia node's SMBIOS card line, and a bundle
    node's parts (extend). Any other spec comes back as it was."""
    if not (spec or {}).get("qemu"):
        return spec
    node = (view.get("nodes") or {}).get(int(nid)) or {}
    if (tpl or {}).get("multivm"):
        return extend(spec, view, nid, tenant, tpl, files_of)
    smb = smbios_of(node, tpl)
    return {**spec, "qemu": {**spec["qemu"], **smb}} if smb else spec


def _part_uuid(spec, node, i, name):
    if i == 0:
        return spec.get("uuid")
    return str(uuidmod.uuid5(uuidmod.NAMESPACE_URL, f"twinax:{spec.get('uuid') or node.get('uuid')}:{name}"))


def _spec_error(msg):
    import clusterspec
    return clusterspec.SpecError(msg)


def is_multi(tpl):
    return bool((tpl or {}).get("multivm"))


# ---------------------------------------------------------------- engine types and names
def eth_names(t, count):
    """The names of a bundle node's first `count` ports (what the lab and the EVE-compatible API show)."""
    b = BUNDLES[str(t)]
    try:
        from eveapi import ifnames
        return ifnames.from_definition(b["eth_name"], b["eth_format"], count)
    except ImportError:
        return [b["eth_name"][0]] + [f"e{i}" for i in range(1, count)]


def max_ports(t):
    b = BUNDLES[str(t)]
    return 1 + int(b["per_card"]) * MAX_CARDS if b.get("per_card") else MAX_PART_NICS - 2


def devtype(t):
    """The engine type file of a bundle (twinax/devtypes/<t>.json): its kind, every port's name, built by twinax's
    builder only (there is no other)."""
    b = BUNDLES[str(t)]
    return {"kind": b["kind"], "builder": "twinax", "label": b["description"],
            "interfaces": {"names": eth_names(t, max_ports(t)), "mgmt": b["eth_name"][0]},
            "console": {"kind": "serial", "lines": 1}, "start": {"priority": 50}}


# ---------------------------------------------------------------- snapshots of a running device (snapshots.monitor_of)
PLAN = "multivm.json"                 # written by the agent in the device's folder (agent/l6d_multirun.py)
SNAP_VERBS = ("savevm", "loadvm", "delvm")


class PartsUnknown(Exception):
    """A device of several VMs whose parts cannot be told from its plan."""


def part_sockets(workdir):
    """The QMP sockets of a running device's other parts, from the plan its agent wrote. [] = one VM. A device that has
    parts (its parts/ folder) and no readable plan, or a plan without a socket for every part, raises PartsUnknown: read
    as one VM, a save or restore went to its control part alone and was called done while the others stayed as they
    were (Codex part 3, A17)."""
    has_parts = os.path.isdir(os.path.join(workdir, "parts"))
    try:
        with open(os.path.join(workdir, PLAN)) as f:
            plan = json.load(f)
        parts = (plan.get("parts") or [])[1:]
    except (OSError, ValueError, AttributeError) as e:
        if has_parts:
            raise PartsUnknown(f"the plan of its parts cannot be read ({e})")
        return []
    socks = [p.get("qmp") for p in parts if isinstance(p, dict)]
    if len(socks) != len(parts) or not all(socks):
        raise PartsUnknown("its plan does not name every part's socket")
    return socks


def monitor_all(control, parts, ask_one, fail):
    """ask(cmd, timeout) over the whole device: a snapshot verb goes to every part (one name, one device), anything else
    to the control part. `ask_one(path, cmd, timeout)`; `fail(code, msg)` builds the error raised."""
    def drop(cmd, name, timeout):
        """delvm on every VM, the ones after a failure too: a VM whose QEMU says no and lists no such snapshot had none; the
        first that still holds it, or does not say, is raised (`unsent`: the command never reached it, so it is not asked again)."""
        out, bad = "", None
        for p in [control, *parts]:
            try:
                out = ask_one(p, cmd, timeout) or out
            except Exception as e:
                try:
                    held = getattr(e, "unsent", False) or re.search(rf"\s{re.escape(name)}\s", " " + ask_one(p, "info snapshots", 30) + " ")
                except Exception:
                    held = True
                bad = bad or (e if held else None)
        if bad:
            raise bad
        return out

    def ask(cmd, timeout=600):
        verb = cmd.split()[0] if cmd.split() else ""
        if verb == "delvm":
            return drop(cmd, cmd.split(None, 1)[1].strip(), timeout)
        if verb not in SNAP_VERBS or not parts:
            return ask_one(control, cmd, timeout)
        name = cmd.split(None, 1)[1].strip() if len(cmd.split(None, 1)) > 1 else ""
        if verb == "loadvm":                              # every part must have it, or nothing is loaded
            for p in parts:
                if not re.search(rf"\s{re.escape(name)}\s", " " + ask_one(p, "info snapshots", 30) + " "):
                    raise fail(409, f"a part of this device has no snapshot {name} (it was moved or wiped since): stop the device "
                                    "and restore it then (its disks come back; what ran in memory does not)")
        out = ask_one(control, cmd, timeout)
        for p in parts:
            ask_one(p, cmd, timeout)
        return out
    return ask

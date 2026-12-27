"""The launch spec of one device placed on a cluster member: pure, no I/O except the injected `files_of`.

Built from the lab node (unl.view), the template data (options -> value, may be {}), and the image's disk files.
The agent turns it into a QEMU/VPCS command (Task 4); the master only stores and serves it as part of the member's
desired state. Entry shape (plan 2, Global Constraints):
  {lab, node, name, type, image, cpu, ram, ethernet, console, console_port,
   qemu: {arch, options, nic, disks:[{file, if, index, cdrom, size}]} | None (vpcs, iol),
   iol: {app_id, nvram, ethernet (groups of 4), serial (groups of 4), files:[{file, size}], libs:[{file, size}],
         links?: [{iface, local: [ip, port], remote: [ip, port], peer, peer_iface}]}   (iol only; links = its serial links),
   dyn: {family, options, nvram, idlepc, slots: {"<slot>": module}, files:[{file, size}], links?: [as iol's]}
         (dynamips only: what agent/dynrun.py starts Dynamips with; `options` = its family's `dynamips_options`),
   ctr: {key, files:[{file, size}], cmd:[...], env:[...], cwd}   (docker only: the image as files, and what it runs),
   ports: [{iface, mac, net_vni, net_remotes:[ip, ...], net_ends?: 2, link?}]}   one port per guest NIC; net_vni None = not cabled
An IOL port's `iface` is its interface id in the lab: group + 16 * unit (e0/0 = 0, e0/1 = 16, e1/0 = 1), the byte IOL itself
uses for the port.
A Dynamips port's `iface` is 16 * slot + port (what the lab file keeps): the board's own ports are slot 0, a module's
ports its slot's (agent/dynrun.py holds the families, their slots and modules).
A serial link (two IOL or Dynamips devices, port to port) is carried by the two devices' runners on one machine: each
end is a UDP socket on a loopback address of the device's own (serial_end), one frame per datagram.
"""
import logging, re, threading, uuid as uuidmod, zlib

import imagepaths, l6f_ovs, l6f_switches, twinaxnames



def _console(name):
    """A text console under any of its saved names is "telnet" (agent/display.canon; kept here too: this file is read
    where the agent's modules are not on the path)."""
    c = str(name or "").strip().lower()
    return "telnet" if c in ("", "telnet", "html5_telnet") else str(name)

def day0_why(spec, caps):
    """Why an agent with these caps cannot give this device its day-0 files, or "" (none, or it can): the start's check
    (live.day0_check) and a move's offer (mover.cannot_run) ask the same rule (fourth review 12-06, item 2). A device
    family's config disk, start file or network lines (cfgrunner.delivery marks them `config`): only an agent that says
    it knows them; one that does also runs a container's network lines (`netns`)."""
    d0 = spec.get("day0")
    if not d0:
        return ""
    have = (caps or {}).get("day0")
    need = sorted({f.get("how") for f in d0.get("files") or []})
    knows = isinstance(have, dict) and int(have.get("config") or 0) >= int(d0.get("config") or 0)
    if not isinstance(have, dict) or not knows or any(w not in (have.get("ways") or []) and w != "netns" for w in need):
        return "no day0"
    table = (d0.get("disk") or {}).get("table")
    if table and table not in (have.get("table") or []):
        return "no day0"                                   # an agent before 12-07 writes the disk without its partition table:
                                                           # the device would never read it (review 12-07, item 7)
    names = (d0.get("disk") or {}).get("names")
    if names and names not in (have.get("names") or []):
        return "no day0"                                   # an agent before 12-23 writes its CD's names in Joliet only: an ASAv
    return ""                                              # reads it without, and never finds its file (A9)

MASTER = "master"
# What a Dynamips router keeps, as Dynamips names its files (<platform>_i<id>_<device>, its sources: dev_nvram/dev_rom
# "nvram"/"rom", dev_bootflash_init "bootflash" and, on a 2600, "flash0"/"flash1", dev_pcmcia_disk_init "slot0/1" and
# "disk0/1"). The one list on this side (full review 12-06, C17: a 2600's flash0/flash1 were missed); agent/dynrun.py
# FILE_RE is its counterpart on the agent.
DYN_FLASH = r"c\d+_i\d+_(bootflash|flash\d|disk\d|slot\d)"
DYN_FILE = r"c\d+_i\d+_(nvram|rom|bootflash|flash\d|disk\d|slot\d)"
# the types whose copy goes with them between machines: a VM's disks, or what the others saved (agent/sync.py data_plan:
# keep both in step); a VPCS's saved startup.vpc was left behind (audit 12-08, M100)
SAVES = ("qemu", "iol", "docker", "dynamips", "vpcs")
SUPPORTED = ("qemu", "vpcs", "iol", "docker", "dynamips", "ethswitch", "ethhub", "frswitch", "atmswitch")   # the last four are twinax's
                                                   # built-in switches (l6f_switches)
SERIAL_TYPES = ("iol", "dynamips")                 # the types with serial ports; a serial link joins two devices of these
IOL_GROUP = 4                                      # ports per IOL interface group
IOL_BRIDGE = 1023                                  # the number twinax's side of every IOL port carries; a device's own is 1..1022
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
# An image's disk file name says what the disk is attached to (the naming the images already carry). "virtio" and "ide"
# are QEMU's own `-drive if=`; the other three are controllers the agent adds once and hangs the disks on
# (launcher.CONTROLLERS): QEMU has no `if=sata`, and no `if=scsi` on a PC without a controller, so a Nexus 9000v
# (sataa), a vWLC (megasasa), a Firepower (scsia) and the families named virtide*/lsi* started on no machine (second
# pass 12-08, P-10).
DISK_RE = re.compile(r"^(virtio|virtide|hd|scsi|lsi|sata|megasas|mptsas)([a-z])\.(qcow2|img|vmdk|raw)$")   # = imagepaths.DISK_NAME
BUS = {"virtio": "virtio", "hd": "ide", "virtide": "ide", "scsi": "lsi", "lsi": "lsi", "sata": "sata", "megasas": "megasas", "mptsas": "mptsas"}
DEFAULT_NIC = "e1000"


class SpecError(Exception):
    """The device cannot be described for a member; the message is shown to the user."""


def _int(v, default=0):
    m = re.match(r"\s*[+-]?\d+", str(v if v is not None else ""))
    return int(m.group()) if m else default


VNI_SPACE = 16_000_000
_vni_lock = threading.Lock()
_vni = {"path": None, "ids": {}, "keys": {}}      # "lab:net" -> id, id -> "lab:net"


def use_vni_table(path):
    """The master keeps every network's tunnel id in `path` (DATA/cluster/vni.json), so two networks never share one
    (audit M-31: a bare crc32 clashed at about 4 000 networks and joined two labs' traffic). Members only use the id the
    spec gives them. An unreadable table (and its .bak) starts empty, said at ERROR: ids are given again by the same rule,
    so only a former clash can change."""
    import placement
    d, broken = placement.load_json_state(path)
    if broken:
        logging.getLogger("twinax.cluster").error("tunnel id table %s: %s; ids are given again from the first choice", path, broken)
    ids = {k: int(v) for k, v in (d.get("ids") or {}).items() if isinstance(v, int) and 0 < v <= VNI_SPACE}
    with _vni_lock:
        _vni.update(path=path, ids=ids, keys={v: k for k, v in ids.items()})


def vni(lab_uuid, net_id):
    """The network's tunnel id: the one in the master's table, else the first free from 1 + crc32(lab:net) mod 16 000 000
    (the old rule: tunnels made before the table keep their id), written to the table before it is used."""
    key = f"{lab_uuid}:{net_id}"
    with _vni_lock:
        got = _vni["ids"].get(key)
        if got:
            return got
        n = 1 + zlib.crc32(key.encode()) % VNI_SPACE
        while n in _vni["keys"]:
            n = n % VNI_SPACE + 1
        _vni["ids"][key], _vni["keys"][n] = n, key
        if _vni["path"]:
            import placement
            try:
                placement.save_json(_vni["path"], {"ids": _vni["ids"]})
            except OSError as e:                      # kept in memory (taken for the whole run); written with the next one
                logging.getLogger("twinax.cluster").error("tunnel id table %s not written: %s", _vni["path"], e)
        return n


def release_vnis(lab_uuid):
    """The lab is gone for good: its networks' ids are free again."""
    pre = f"{lab_uuid}:"
    with _vni_lock:
        gone = [k for k in _vni["ids"] if k.startswith(pre)]
        for k in gone:
            _vni["keys"].pop(_vni["ids"].pop(k), None)
        if gone and _vni["path"]:
            import placement
            placement.save_json(_vni["path"], {"ids": _vni["ids"]})


# Most QEMU devices get 50:<tenant>:<id/512>:<id%512>:00:<iface>; only a custom first MAC or these
# templates count up from a first MAC. vIOS-L2 builds its SVI MAC from the first 4 bytes, so the node id must sit there.
FIRSTMAC_TEMPLATES = {"bigip", "firepower6", "firepower", "linux"}


def pair_of(who, nid):
    """The (user, node) a device's MACs and loopback ends are made from. `who`: nid -> that device's console port (one
    per device, kept by the master: consoleports.py, A2), so two devices never share them; or, as before A2, the user's
    number (tests and the old numbering: a device on its old port gets exactly what it had)."""
    return twinaxnames.pair(who(int(nid))) if callable(who) else (int(who), int(nid))


def eve_mac(tenant, nid, iface):
    return f"50:{int(tenant) % 256:02x}:{int(nid) // 512 % 256:02x}:{int(nid) % 512 % 256:02x}:00:{int(iface) % 256:02x}"


def mac_for(first, iface):
    """The node's first MAC, plus the interface number in the last bytes."""
    n = (int(first.replace(":", ""), 16) + int(iface)) % (1 << 48)
    return ":".join(f"{n:012x}"[i:i + 2] for i in range(0, 12, 2))


OWN_FILE = re.compile(r"^[A-Za-z0-9]+\.qcow2$")    # a file of the image a family's own options open by name (macOS's ESP.qcow2)


def opened_by(options, name):
    """Does a `file=` in the options name this file of the image (quoted or not)?"""
    return re.search(r'(?:^|[\s,])file="?' + re.escape(name) + r'"?(?=[\s,]|$)', options or "") is not None


def disks(kind, image, files_of, options=""):
    """Disk entries for the image's files, in name order. Unknown files (notes, configs) are not disks. kernel.img is the device's kernel (`if` "kernel", read-only), and a plain NAME.qcow2 the options open by name gets
    its own overlay, which the options are pointed at (`if` "options"; M112/M118: the macOS families' ESP.qcow2)."""
    out, seen = [], {}
    for name, size in sorted(files_of(kind, image)):
        if name == "kernel.img":
            out.append({"file": name, "if": "kernel", "index": 0, "cdrom": True, "size": size})
            continue
        # a bus-named disk the options open themselves too (old saved options: -drive file=mptsasa.qcow2) is theirs only:
        # attached by its bus as well, QEMU opened one overlay twice (audit 12-13, D1-04)
        if OWN_FILE.match(name) and opened_by(options, name):
            out.append({"file": name, "if": "options", "index": 0, "cdrom": False, "size": size})
            continue
        if name == "cdrom.iso":
            idx = seen.get("cdrom", 0)
            seen["cdrom"] = idx + 1
            out.append({"file": name, "if": "ide", "index": idx, "cdrom": True, "size": size})
            continue
        m = DISK_RE.match(name)
        if m:
            out.append({"file": name, "if": BUS[m.group(1)], "index": ord(m.group(2)) - ord("a"), "cdrom": False, "size": size})
    return out


def _driver_disk(options):
    """{"file", "size"} of the Windows driver disk when the device's options ask for one and the master has it, else None
    (the device then starts without it, and says so). Never raises."""
    try:
        import l6g_firmware, l6g_fwstore
        if not l6g_firmware.wants(str(options or ""))["drivers"]:
            return None
        off = l6g_fwstore.offer()
        return {"file": off["file"], "size": off["size"]} if off else None
    except Exception:
        return None


def _opt(node, tpl, key, default=""):
    v = node.get(key)
    if v in (None, ""):
        v = ((tpl or {}).get("options") or {}).get(key, {}).get("value")
    return str(v) if v not in (None, "") else default


def iol_ifaces(groups):
    """Interface ids of an IOL device with `groups` Ethernet groups, in id order: group + 16 * unit."""
    return sorted(g + 16 * u for g in range(max(0, int(groups))) for u in range(IOL_GROUP))


def _dyn():
    """agent/dynrun.py: what a Dynamips router is made of (one place for the master and the agent)."""
    try:
        import dynrun
    except ImportError:
        import os, sys
        sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
        import dynrun
    return dynrun


def dyn_slots(node):
    """{slot: module} of a Dynamips node. The view carries them as `slots` (live.dyn_view reads them from the lab file,
    where they are elements of the node): a view without them is refused, never taken for a router with empty slots (its
    module ports would be dropped from a running device)."""
    if not isinstance(node.get("slots"), dict):
        raise SpecError(f"the slots of {node.get('name') or 'this router'} were not read from the lab")
    dyn = _dyn()
    try:
        return dyn.slots_of(node.get("template"), {f"slot{int(s)}": m for s, m in node["slots"].items()})
    except (dyn.DynError, TypeError, ValueError) as err:
        raise SpecError(str(err))


def dyn_ifaces(node, kind="eth"):
    """Interface ids of a Dynamips router's Ethernet (or "serial") ports, in id order: 16 * slot + port."""
    return _dyn().ifaces(node.get("template"), dyn_slots(node), kind)


def serial_ports(node):
    """Interface ids of a device's serial ports: an IOL device's serial groups, a Dynamips router's serial, ATM and POS ports."""
    if node.get("type") == "iol":
        eth, ser = _int(node.get("ethernet"), 1), _int(node.get("serial"), 0)
        return [g + 16 * u for g in range(eth, min(eth + ser, 16)) for u in range(IOL_GROUP)]
    if node.get("type") == "dynamips":
        return dyn_ifaces(node, "serial")
    return []


def line_kind(node, iface):
    """"serial", "atm" or "pos" of a device's point-to-point port (an IOL serial port is "serial"); None when unknown."""
    if node.get("type") == "dynamips":
        kind = _dyn().port_kind(node.get("template"), dyn_slots(node), iface)
        return kind if kind != "eth" else None
    # a switch's port is of its kind: a Frame Relay switch's is serial, an ATM switch's ATM (a router's ATM port on a Frame
    # Relay switch carried cells as noise)
    return {"iol": "serial", "frswitch": "serial", "atmswitch": "atm"}.get(node.get("type"))


SERIAL_PORT = 30000                                # the UDP port of serial interface 0; interface i is SERIAL_PORT + i


def serial_end(tenant, nid, iface):
    """Where one end of a serial link listens on the machine its device runs on: a loopback address of the device's own
    (the pair its console port is made from, pair_of: no two devices share it) and the interface's port.
    Every 127.x.y.z address is the machine itself on Linux: nothing to configure, nothing leaves the machine."""
    return [f"127.{64 + int(nid) // 256 % 64}.{int(tenant) % 256}.{int(nid) % 256}", SERIAL_PORT + int(iface) % 256]


def serial_links(view, nid, tenant, placement, running=None):
    """The serial links of IOL or Dynamips node `nid`: [{iface, local, remote, peer, peer_iface}]. The lab keeps a serial
    link on the interface itself (`remote_id`, `remote_if`: the other device and its interface). Both ends run on one
    machine: refused, in a sentence, while the other end runs on another one."""
    node = (view.get("nodes") or {}).get(int(nid)) or {}
    me, mine = placement.get(str(int(nid)), MASTER), None
    out = []
    for i, f in sorted((node.get("interfaces") or {}).items()):
        peer = _int((f or {}).get("remote_id"), 0)
        if not peer or (f or {}).get("type") != "serial":
            continue
        i, pif = int(i), _int(f.get("remote_if"), 0)
        mine = serial_ports(node) if mine is None else mine
        if i not in mine:
            raise SpecError(f"its serial link is on a port this device does not have (interface {i}): "
                            + ("give it more serial port groups" if node.get("type") == "iol" else "put a serial module in that slot"))
        other = (view.get("nodes") or {}).get(peer)
        if not other or other.get("type") not in SERIAL_TYPES + ("frswitch",) + (("atmswitch",) if node.get("type") == "dynamips" else ()):
            raise SpecError(f"its serial link on interface {i} goes to a device that is not in this lab, or is not an IOL device "
                            "or a Dynamips router (or a Frame Relay or ATM switch)")
        kinds = [line_kind(n, x) for n, x in ((node, i), (other, pif))]
        if None not in kinds and kinds[0] != kinds[1]:                 # ATM cells on a serial line would only be noise
            said = {"serial": "a serial", "atm": "an ATM", "pos": "a POS"}
            raise SpecError(f"its link on interface {i} joins {said[kinds[0]]} port to {said[kinds[1]]} port of "
                            f"{other.get('name') or 'node ' + str(peer)}: a link joins two ports of one kind (serial, ATM or POS)")
        there = placement.get(str(peer), MASTER)
        if running is not None and peer in running and there != me:
            raise SpecError(f"its serial link to {other.get('name') or 'node ' + str(peer)} cannot be made: that device runs on another "
                            "machine. Both ends of a serial link run on one machine: stop both and start them together")
        out.append({"iface": i, "local": serial_end(*pair_of(tenant, nid), i), "remote": serial_end(*pair_of(tenant, peer), pif),
                    "peer": peer, "peer_iface": pif})
    return out


# (lab uuid, network id) -> {why}: a network something on this server joins (a web gateway, the lab browser) stays on its
# bridge while it is held: never carried tap to tap, whose frames the bridge never sees (second pass 12-08, P-19)
HELD = {}


def hold_net(lab_uuid, net, why):
    HELD.setdefault((str(lab_uuid), int(net)), set()).add(why)


def release_net(lab_uuid, net, why):
    whys = HELD.get((str(lab_uuid), int(net)))
    if whys is not None:
        whys.discard(why)
        if not whys:
            HELD.pop((str(lab_uuid), int(net)), None)


def ports_of(lab_uuid, view, nid, tenant, placement, addr_of, running=None, also=None):
    """One port per guest NIC of node `nid`: MAC, network VNI (None = not cabled) and the other machines to tunnel to.
    `addr_of(member)`; for the master also `addr_of(MASTER, asking_member)`. Also used on its own to refresh a running device's ports when another device on its network starts or stops.
    `also` = {node: member}: a device that is ALSO on that member (the pre-wired target of a live move): tunnelled to both."""
    node = (view.get("nodes") or {}).get(int(nid)) or {}
    me = placement.get(str(int(nid)), MASTER)
    eth = _int(node.get("ethernet"), 1)
    first = re.sub(r"[:.\-\s]", "", str(node.get("firstmac") or ""))      # typed without its colons, it was thrown away unsaid (Duet C-206)
    first = ":".join(re.findall("..", first)) if re.fullmatch(r"[0-9a-fA-F]{12}", first) else ""
    mt, mn = pair_of(tenant, nid)
    if not first:
        first = None if node.get("template") not in FIRSTMAC_TEMPLATES else \
            f"00:50:{int(mt):02x}:{int(mn) // 512:02x}:{int(mn) % 512 % 256:02x}:00"
    extra = {int(k): v for k, v in (also or {}).items() if int(k) != int(nid)}    # a device never tunnels to its own other copy
    ends = {}                                                          # network -> how many ports the lab puts on it
    for other in view["nodes"].values():
        for f in (other.get("interfaces") or {}).values():
            if (f or {}).get("network_id"):
                ends[f["network_id"]] = ends.get(f["network_id"], 0) + 1
    ports = []
    for i in (iol_ifaces(eth) if node.get("type") == "iol" else dyn_ifaces(node) if node.get("type") == "dynamips" else range(eth)):
        net = ((node.get("interfaces") or {}).get(i) or {}).get("network_id") or 0
        remotes = []
        if net:
            for oid, other in view["nodes"].items():                 # other machines with a device on this network
                if (running is None or int(oid) in running) and any((f or {}).get("network_id") == net for f in (other.get("interfaces") or {}).values()):
                    for m in (placement.get(str(int(oid)), MASTER), extra.get(int(oid))):
                        ip = addr_of(m, me) if m and m != me else None   # differs per asking member: the master's via, a pair's path
                        if ip and ip not in remotes:
                            remotes.append(ip)
        ports.append({"iface": i, "mac": mac_for(first.lower(), i) if first else eve_mac(mt, mn, i), "net_vni": vni(lab_uuid, net) if net else None,
                      "net_remotes": sorted(remotes),
                      # a plain network of exactly two ports: the agent may carry it tap to tap when both are on it (agent/cable.py)
                      **({"net_ends": 2} if net and ends.get(net) == 2 and ((view.get("networks") or {}).get(net) or {}).get("type", "bridge") == "bridge"
                         and (str(lab_uuid), int(net)) not in HELD else {}),
                      **l6f_ovs.port_fields(view, net)})        # an Open vSwitch network: its bridge's settings (brief L6f)
    return l6f_switches.annotate_ports(node, ports)          # a built-in switch's VLANs per port; none for FR/ATM switches


def build(lab_uuid, view, nid, tenant, tpl, console_port, placement, addr_of, files_of, running=None, also=None):
    """`placement` = {"<node>": member} for this lab (missing = master); `addr_of(member)` = its cluster address or None.
    `running` = node ids running anywhere (a tunnel to another machine exists only while a device there is up); None = count all.
    `also` = see ports_of."""
    node = (view.get("nodes") or {}).get(int(nid))
    if not node:
        raise SpecError(f"no node {nid} in this lab")
    typ = node.get("type")
    if typ in l6f_switches.TYPES:                  # twinax's built-in switches: no image, their own spec (brief L6f)
        return l6f_switches.build(lab_uuid, view, nid, tenant, console_port, placement, addr_of, running, also)
    if typ not in SUPPORTED:
        raise SpecError(f"{typ} devices run on the master only for now")
    me = placement.get(str(int(nid)), MASTER)
    image = str(node.get("image") or "")
    qemu = None
    if typ == "qemu":
        if not NAME_OK.match(image):
            raise SpecError(f"bad image name: {image!r}: {imagepaths.RENAME}")
        import l6g_firmware
        options = l6g_firmware.keep_firmware(_opt(node, tpl, "qemu_options"), _opt({}, tpl, "qemu_options"))
        ds = disks("qemu", image, files_of, options)
        if not ds:
            raise SpecError(f"image {image} has no disk files on the master")
        qemu = {"arch": _opt(node, tpl, "qemu_arch", "x86_64"), "options": options,
                "nic": _opt(node, tpl, "qemu_nic", DEFAULT_NIC), "disks": ds}
        drivers = _driver_disk(qemu["options"])
        if drivers:
            qemu["drivers"] = drivers                         # the Windows driver CD, fetched by the agent like an image (L6g)
    eth = _int(node.get("ethernet"), 1)
    iol = None
    if typ == "iol":
        if not NAME_OK.match(image):
            raise SpecError(f"bad image name: {image!r}: {imagepaths.RENAME}")
        if not 1 <= int(nid) < IOL_BRIDGE:
            raise SpecError(f"an IOL device needs a node number from 1 to {IOL_BRIDGE - 1} (this one is {nid})")
        have = dict(files_of("iol", "bin"))                       # the image, and the user's own licence file beside it
        if image not in have:
            raise SpecError(f"image {image} is not on the master")
        if "iourc" not in have:
            raise SpecError("there is no IOL licence file (iourc) beside the IOL images on the master")
        serial = _int(node.get("serial"), 0)
        used = [i for i, f in (node.get("interfaces") or {}).items() if (f or {}).get("network_id") and int(i) not in iol_ifaces(eth)]
        if used:
            raise SpecError("this IOL device has a serial port on an Ethernet network: a serial port links to another IOL device's serial port only")
        links = serial_links(view, nid, tenant, placement, running)
        iol = {"app_id": int(nid), "nvram": _int(node.get("nvram"), 1024), "ethernet": eth, "serial": serial,
               "files": [{"file": f, "size": have[f]} for f in (image, "iourc")],
               "libs": [{"file": f, "size": s} for f, s in sorted(files_of("iol", "lib")) if NAME_OK.match(f)],
               **({"links": links} if links else {})}
    dyn = None
    if typ == "dynamips":
        if not NAME_OK.match(image):
            raise SpecError(f"bad image name: {image!r}: {imagepaths.RENAME}")
        if not 1 <= int(nid) <= 65535:
            raise SpecError(f"a Dynamips router needs a node number from 1 to 65535 (this one is {nid})")
        have = dict(files_of("dynamips", ""))                     # the images, side by side in one folder
        if image not in have:
            raise SpecError(f"image {image} is not on the master")
        options = _opt(node, tpl, "dynamips_options")
        d = _dyn()
        try:
            d.tokens(options)                                     # refused here, by name, before any machine is asked
        except d.DynError as err:
            raise SpecError(str(err))
        if d.FAMILIES.get(str(node.get("template") or ""), {}).get("platform") != d.platform_of(options):
            raise SpecError(f"{node.get('template') or 'this family'} is not a Dynamips router twinax lab builds (c1710, c3725, c7200)")
        idle = _opt(node, tpl, "idlepc")
        if idle and not d.IDLEPC_OK.match(idle):
            raise SpecError(f"bad idle-PC value: {idle}")
        if any((f or {}).get("network_id") and int(i) not in dyn_ifaces(node) for i, f in (node.get("interfaces") or {}).items()):
            raise SpecError("this router has a cable on a port it does not have: put the module with that port in its slot, "
                            "or take the cable off")
        links = serial_links(view, nid, tenant, placement, running)
        dyn = {"family": str(node.get("template")), "options": options, "nvram": _int(_opt(node, tpl, "nvram"), 128), "idlepc": idle,
               "slots": {str(s): m for s, m in sorted(dyn_slots(node).items())}, "files": [{"file": image, "size": have[image]}],
               **({"links": links} if links else {})}
    ctr = None
    if typ == "docker":
        if not image:
            raise SpecError("this container has no image")
        try:
            ctr = files_of("ctr", image)                         # the image as files a member runs without a container engine
        except Exception as err:
            raise SpecError(str(err))
        if not isinstance(ctr, dict) or not ctr.get("files"):
            raise SpecError(f"image {image} is not on the master")
    ports = ports_of(lab_uuid, view, nid, tenant, placement, addr_of, running, also)
    if ctr:
        return {"lab": lab_uuid, "node": int(nid), "name": str(node.get("name") or f"node{nid}"), "type": typ, "image": image,
                "cpu": _int(node.get("cpu"), 1), "ram": _int(node.get("ram"), 256), "ethernet": eth,
                "console": _console(node.get("console")), "console_port": int(console_port), "qemu": None, "ports": ports,
                "uuid": node_uuid(lab_uuid, nid, node), "ctr": ctr}
    if dyn:
        return {"lab": lab_uuid, "node": int(nid), "name": str(node.get("name") or f"node{nid}"), "type": typ, "image": image,
                "cpu": 1, "ram": _int(_opt(node, tpl, "ram"), 256), "ethernet": len(ports),
                "console": _console(node.get("console")), "console_port": int(console_port), "qemu": None, "ports": ports,
                "uuid": node_uuid(lab_uuid, nid, node), "dyn": dyn}
    return {"lab": lab_uuid, "node": int(nid), "name": str(node.get("name") or f"node{nid}"), "type": typ, "image": image if typ in ("qemu", "iol") else "",
            "cpu": _int(node.get("cpu"), 1 if typ in ("qemu", "iol") else 0), "ram": _int(node.get("ram"), 0), "ethernet": eth,
            "console": _console(node.get("console")), "console_port": int(console_port), "qemu": qemu, "ports": ports,
            "uuid": node_uuid(lab_uuid, nid, node), **({"iol": iol} if iol else {})}


def node_uuid(lab_uuid, nid, node):
    """The node's own UUID from the lab (what QEMU gets on the master), so a device keeps its identity on every
    machine: vIOS and others derive their MAC from it, and two devices without one would share a MAC."""
    try:
        return str(uuidmod.UUID(str(node.get("uuid") or "")))
    except ValueError:
        return str(uuidmod.uuid5(uuidmod.NAMESPACE_URL, f"{twinaxnames.id_seed()}:{lab_uuid}:{int(nid)}"))


def _saved(f):
    # a VPCS device's saved config and day-0's done mark are its state too (Antigravity 10: a new device given the number
    # booted with them, as configured and without its day-0)
    return f.endswith(".qcow2") or f.startswith(("nvram_", "vlan.dat")) or f in ("startup.vpc", ".day0-done") \
        or bool(re.fullmatch(DYN_FILE, f))


def written_at(d):
    """When what the device saved in its folder `d` (what holds_files looks for) was last written; 0 when nothing is there."""
    import os
    out = 0.0
    try:
        paths = [os.path.join(d, f) for f in os.listdir(d) if _saved(f)]
    except OSError:
        return out
    for top, dirs, files in os.walk(os.path.join(d, "upper")):
        paths += [top, *(os.path.join(top, f) for f in files)]
    for p in paths:
        try:
            out = max(out, os.lstat(p).st_mtime)
        except OSError:
            pass
    return out


def holds_files(d):
    """Does an agent's device folder `d` hold something the device saved (a disk, an IOL device's NVRAM or VLAN file, a
    Dynamips router's NVRAM and flash, a container's layer)? One rule for the service and the cluster's start guard."""
    import os
    try:
        names = os.listdir(d)
    except OSError:
        return False
    if any(_saved(f) for f in names):
        return True
    try:
        return bool(os.listdir(os.path.join(d, "upper")))
    except OSError:
        return False

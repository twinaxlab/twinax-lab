"""VirtualBox and VMware machines as twinax QEMU images: their disks (vdi, vmdk, vhd/vhdx, or a whole .ova appliance)
converted to qcow2 when uploaded or moved in (the 12-05 additions: nothing a GNS3 user ran is lost).

- An .ova is read in place: each disk inside the archive is handed to qemu-img at its offset (a `json:` raw-offset
  source), so the appliance is never unpacked first and needs no second copy's room. The OVF inside says the disk order
  and what the machine had (processors, memory, network cards), which the upload's log repeats.
- A VirtualBox differencing disk (a snapshot, or GNS3's "linked clone") is flattened onto its parent chain here
  (qemu-img reads plain VDI only), into a sparse raw file, then converted: the machine's current state, nothing dropped.
- A VMware delta disk names its parent itself; qemu-img follows that chain.
- From GNS3 (move-in): a VirtualBox node's `.vbox` and a VMware node's `.vmx` name their disks in attach order.

From public format documentation only (DMTF OVF 1.x/2.x, VMware's VMDK and .vmx keys, VirtualBox's VDI header and
.vbox schema as published in its SDK).
"""
import json, os, posixpath, re, struct, subprocess, tarfile
import xml.etree.ElementTree as ET

VM_EXT = (".vdi", ".vhd", ".vhdx", ".ova")              # new upload types besides the .img/.vmdk/.raw store.py converts
DISK_NAME = re.compile(r"^([a-z]+?)([a-z])\.qcow2$")


class Bad(Exception):
    """A sentence for the user."""


# ------------------------------------------------------------------ names
def disk_names(first, n):
    """The first n disk names from `first`: hda.qcow2 -> hda, hdb, hdc; virtioa.qcow2 -> virtioa, virtiob."""
    m = DISK_NAME.match(first or "")
    if not m:
        raise Bad("disk name must look like hda.qcow2, hdb.qcow2 or virtioa.qcow2")
    start = ord(m.group(2))
    if start + n - 1 > ord("z"):
        raise Bad(f"{n} disks do not fit after {first}")
    return [f"{m.group(1)}{chr(start + i)}.qcow2" for i in range(n)]


# ------------------------------------------------------------------ OVF / OVA
def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _attr(el, name):
    for k, v in el.attrib.items():
        if _local(k) == name:
            return v
    return None


def ovf_info(data):
    """{"name", "disks": [file names in the machine's order], "cpus", "ram_mb", "nics", "os"} from an OVF descriptor."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise Bad(f"the appliance's description (OVF) cannot be read: {e}")
    files, disks, order = {}, {}, []
    for el in root.iter():
        t = _local(el.tag)
        if t == "File":
            files[_attr(el, "id")] = _attr(el, "href")
        elif t == "Disk":
            disks[_attr(el, "diskId")] = files.get(_attr(el, "fileRef"))
    info = {"name": None, "cpus": None, "ram_mb": None, "nics": 0, "os": None}
    for el in root.iter():
        t = _local(el.tag)
        if t == "VirtualSystem" and info["name"] is None:
            info["name"] = _attr(el, "id")
        elif t == "OperatingSystemSection":
            d = next((c.text for c in el if _local(c.tag) == "Description"), None)
            info["os"] = d or _attr(el, "osType")
        elif t == "Item":
            kv = {_local(c.tag): (c.text or "").strip() for c in el}
            rtype, qty = kv.get("ResourceType"), kv.get("VirtualQuantity")
            if rtype == "3" and qty and qty.isdigit():
                info["cpus"] = int(qty)
            elif rtype == "4" and qty and qty.isdigit():
                units = (kv.get("AllocationUnits") or "byte * 2^20").replace(" ", "").lower()
                mult = {"byte*2^20": 1, "megabytes": 1, "mb": 1, "byte*2^30": 1024, "gigabytes": 1024, "gb": 1024}.get(units, 1)
                info["ram_mb"] = int(qty) * mult
            elif rtype == "10":
                info["nics"] += 1
            elif rtype == "17":
                ref = kv.get("HostResource") or ""
                m = re.search(r"(?:ovf:)?/disk/([^/]+)$", ref)
                f = disks.get(m.group(1)) if m else files.get(ref.rsplit("/", 1)[-1])
                if f and f not in order:
                    order.append(f)
    for f in disks.values():                                # disks no hardware item names: after, in file order
        if f and f not in order:
            order.append(f)
    info["disks"] = order
    return info


def ova_members(path):
    """(ovf info, {member path: (offset, size)}) of an .ova (a tar archive). Only regular files, flat or one folder deep.
    A disk is found by its path from the OVF description's own folder: by its last name alone, two disks of one name in
    two folders (os/disk.vmdk, data/disk.vmdk) were both read from the last of them (Codex part 3, D15)."""
    try:
        tf = tarfile.open(path, "r:")
    except (tarfile.TarError, OSError) as e:
        raise Bad(f"the file is not an OVA appliance (a tar archive): {e}")
    with tf:
        where, ovf, home, seen = {}, None, "", {}
        for m in tf.getmembers():
            if not m.isfile():
                continue
            name = posixpath.normpath(m.name.lstrip("./") or m.name)
            if name in where:
                raise Bad(f"the appliance holds {name} twice: which one is meant cannot be told")
            where[name] = (m.offset_data, m.size)
            if name.lower().endswith(".ovf") and ovf is None:
                ovf, home = tf.extractfile(m).read(16 << 20), posixpath.dirname(name)
    if ovf is None:
        raise Bad("the appliance has no OVF description inside")
    info = ovf_info(ovf)
    info["disks"] = [posixpath.normpath(posixpath.join(home, d)) for d in info["disks"]]
    if any(d.startswith("../") or d.startswith("/") for d in info["disks"]):
        raise Bad("the appliance names a disk outside itself")
    missing = [d for d in info["disks"] if d not in where]
    if missing:
        raise Bad(f"the appliance names disks it does not contain: {', '.join(missing)}")
    if not info["disks"]:
        raise Bad("the appliance has no disk")
    return info, where


def offset_source(path, offset, size, fmt):
    """A qemu-img source for a disk stored inside a bigger file (an .ova) at `offset`."""
    spec = {"driver": fmt, "file": {"driver": "raw", "offset": int(offset), "size": int(size),
                                    "file": {"driver": "file", "filename": os.path.abspath(path)}}}
    return "json:" + json.dumps(spec, separators=(",", ":"))


def _magic_format(head):
    if head[:4] == b"KDMV" or head[:21] == b"# Disk DescriptorFile":
        return "vmdk"
    if head[64:68] == struct.pack("<I", 0xBEDA107F):
        return "vdi"
    if head[:8] == b"vhdxfile":
        return "vhdx"
    if head[:8] == b"conectix":
        return "vpc"
    if head[:4] == b"QFI\xfb":
        return "qcow2"
    return "raw"


def convert_command(src, out, fmt=None):
    """qemu-img's command: a `json:` source carries its own driver, so it gets no -f."""
    cmd = ["qemu-img", "convert", "-p"]
    if fmt and not src.startswith("json:"):
        cmd += ["-f", fmt]
    return cmd + ["-O", "qcow2", src, out]


def ova_plan(path, first_dest):
    """[(source, None, dest name)] for each disk of an .ova, plus the machine's info for the log."""
    info, where = ova_members(path)
    names = disk_names(first_dest, len(info["disks"]))
    out = []
    with open(path, "rb") as f:
        for d, dest in zip(info["disks"], names):
            off, size = where[d]
            f.seek(off)
            fmt = _magic_format(f.read(512))
            out.append((offset_source(path, off, size, fmt), None, dest))
    return out, info


def describe(info):
    parts = [f"{info['cpus']} processor{'s' if info['cpus'] != 1 else ''}" if info.get("cpus") else None,
             f"{info['ram_mb']} MB of memory" if info.get("ram_mb") else None,
             f"{info['nics']} network card{'s' if info['nics'] != 1 else ''}" if info.get("nics") else None]
    parts = [p for p in parts if p]
    return (f"the machine {info.get('name') or ''} had " + ", ".join(parts)).replace("  ", " ") if parts else ""


# ------------------------------------------------------------------ VirtualBox VDI (with differencing chains)
VDI_SIG, VDI_FREE, VDI_ZERO = 0xBEDA107F, 0xFFFFFFFF, 0xFFFFFFFE
VDI_DIFF = 4


def vdi_header(f):
    """The fields of a VDI header (format 1.1) that a reader needs."""
    f.seek(0)
    h = f.read(512)
    if len(h) < 456 or struct.unpack_from("<I", h, 64)[0] != VDI_SIG:
        raise Bad("not a VirtualBox disk (VDI)")
    major = struct.unpack_from("<I", h, 68)[0] >> 16
    if major != 1:
        raise Bad(f"VirtualBox disk format {major} is not one twinax reads")
    typ, = struct.unpack_from("<I", h, 76)
    off_blocks, off_data = struct.unpack_from("<II", h, 340)
    size, = struct.unpack_from("<Q", h, 368)
    cb_block, cb_extra, n_blocks = struct.unpack_from("<III", h, 376)
    uuid = lambda o: h[o:o + 16].hex()
    return {"type": typ, "off_blocks": off_blocks, "off_data": off_data, "size": size, "block": cb_block,
            "extra": cb_extra, "blocks": n_blocks, "uuid": uuid(392), "parent": uuid(424)}


def flatten_vdi(chain, out_path):
    """Write the disk a VirtualBox chain shows (chain = [top differencing image, ..., base]) as a sparse raw file. A block
    a layer has comes from the highest layer that has it; a zero block reads as zeros; free in every layer: zeros."""
    files = [open(p, "rb") for p in chain]
    try:
        hs = [vdi_header(f) for f in files]
        size, block = hs[0]["size"], hs[0]["block"]
        if any(h["block"] != block or h["blocks"] != hs[0]["blocks"] for h in hs):
            raise Bad("the VirtualBox snapshot chain has disks of different layouts")
        for upper, lower in zip(hs, hs[1:]):
            if upper["type"] != VDI_DIFF or upper["parent"] != lower["uuid"]:
                raise Bad("the VirtualBox snapshot chain is broken (a disk does not name the one below it)")
        maps = []
        for f, h in zip(files, hs):
            f.seek(h["off_blocks"])
            raw = f.read(4 * h["blocks"])
            if len(raw) != 4 * h["blocks"]:
                raise Bad("a VirtualBox disk is cut short")
            maps.append(struct.unpack(f"<{h['blocks']}I", raw))
        with open(out_path, "wb") as out:
            out.truncate(size)
            for i in range(min(hs[0]["blocks"], -(-size // block))):         # a block past the disk's end holds nothing of it
                for f, h, m in zip(files, hs, maps):
                    e = m[i]
                    if e == VDI_FREE:
                        continue
                    if e == VDI_ZERO:
                        break                               # zeros: the sparse file has them already
                    f.seek(h["off_data"] + e * (h["block"] + h["extra"]) + h["extra"])
                    data = f.read(min(block, size - i * block))
                    if len(data) < min(block, size - i * block):
                        raise Bad("a VirtualBox disk is cut short")
                    if data.strip(b"\0"):
                        out.seek(i * block)
                        out.write(data)
                    break
    finally:
        for f in files:
            f.close()


# ------------------------------------------------------------------ VMware .vmx and VirtualBox .vbox (move-in)
def vmx_disks(text):
    """Disk file names of a VMware machine, in bus order (ide, sata, scsi, nvme; then controller and unit). CD-ROMs and
    devices marked not present are left out."""
    kv = {}
    for line in text.splitlines():
        m = re.match(r'\s*([A-Za-z0-9_.:]+)\s*=\s*"(.*)"\s*$', line)
        if m:
            kv[m.group(1).lower()] = m.group(2)
    order = {"ide": 0, "sata": 1, "scsi": 2, "nvme": 3}
    found = []
    for k, v in kv.items():
        m = re.match(r"(ide|sata|scsi|nvme)(\d+):(\d+)\.filename$", k)
        if not m:
            continue
        dev = f"{m.group(1)}{m.group(2)}:{m.group(3)}"
        if kv.get(dev + ".present", "true").lower() == "false" or "cdrom" in kv.get(dev + ".devicetype", "").lower():
            continue
        if not v.lower().endswith(".vmdk"):
            continue
        found.append(((order[m.group(1)], int(m.group(2)), int(m.group(3))), v))
    return [v for _, v in sorted(found)]


def vmx_info(text):
    kv = {m.group(1).lower(): m.group(2) for m in re.finditer(r'(?m)^\s*([A-Za-z0-9_.:]+)\s*=\s*"(.*)"\s*$', text)}
    nics = {k.split(".")[0] for k in kv if re.match(r"ethernet\d+\.present$", k) and kv[k].lower() == "true"}
    num = lambda k: int(kv[k]) if kv.get(k, "").isdigit() else None
    return {"name": kv.get("displayname"), "cpus": num("numvcpus"), "ram_mb": num("memsize"), "nics": len(nics),
            "os": kv.get("guestos"), "firmware": kv.get("firmware")}


def vbox_disks(data):
    """[(location, [locations of its parent chain, base last])] of the hard disks attached to a VirtualBox machine, in
    controller/port/device order. Locations are as the .vbox writes them (relative to its folder or absolute)."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise Bad(f"the VirtualBox machine file cannot be read: {e}")
    where, parent = {}, {}

    def walk(el, up):
        for hd in el:
            if _local(hd.tag) != "HardDisk":
                continue
            u = (hd.get("uuid") or "").strip("{}").lower()
            if u in where:                                      # a disk that is its own parent never ended (final audit E-21)
                raise Bad("the VirtualBox machine lists one disk twice")
            where[u], parent[u] = hd.get("location"), up
            walk(hd, u)
    for reg in root.iter():
        if _local(reg.tag) == "HardDisks":
            walk(reg, None)
    found = []
    for ci, ctl in enumerate(el for el in root.iter() if _local(el.tag) == "StorageController"):
        for dev in ctl:
            if _local(dev.tag) != "AttachedDevice" or dev.get("type") != "HardDisk":
                continue
            img = next((c for c in dev if _local(c.tag) == "Image"), None)
            u = ((img.get("uuid") if img is not None else "") or "").strip("{}").lower()
            if u not in where:
                raise Bad("the VirtualBox machine attaches a disk its file does not list")
            chain, p = [], u
            while p:
                if not where[p]:
                    raise Bad("the VirtualBox machine does not say where one of its disks is")
                chain.append(where[p])
                p = parent.get(p)
            found.append(((ci, int(dev.get("port") or 0), int(dev.get("device") or 0)), chain))
    return [(c[0], c) for _, c in sorted(found)]


def vbox_info(data):
    root = ET.fromstring(data)
    out = {"name": None, "cpus": None, "ram_mb": None, "nics": 0, "os": None, "firmware": None}
    for el in root.iter():
        t = _local(el.tag)
        if t == "Machine":
            out["name"], out["os"] = el.get("name"), el.get("OSType")
        elif t == "CPU" and (el.get("count") or "").isdigit():
            out["cpus"] = int(el.get("count"))
        elif t == "Memory" and (el.get("RAMSize") or "").isdigit():
            out["ram_mb"] = int(el.get("RAMSize"))
        elif t == "Adapter" and el.get("enabled") == "true":
            out["nics"] += 1
        elif t == "Firmware":
            out["firmware"] = el.get("type")
    out["cpus"] = out["cpus"] or 1
    return out


def convert_disk(chain, out, work=None, run=subprocess.run):
    """One machine disk (its chain, top first) to qcow2 at `out`. A VirtualBox chain of more than one layer is flattened
    to a sparse raw file in `work` (beside `out` by default) first; every other chain is qemu-img's to follow."""
    top = chain[0]
    with open(top, "rb") as f:
        fmt = _magic_format(f.read(512))
    src, tmp = top, None
    if fmt == "vdi" and len(chain) > 1:
        tmp = os.path.join(work or os.path.dirname(out), "." + os.path.basename(out) + ".flat")
    try:
        if tmp:
            flatten_vdi(chain, tmp)
            src, fmt = tmp, "raw"
        p = run(convert_command(src, out + ".part", fmt), capture_output=True, text=True)
        if p.returncode:
            raise Bad("the disk could not be converted: " + ((p.stderr or "").strip()[-300:] or "qemu-img failed"))
        os.replace(out + ".part", out)
    finally:
        for f in (tmp, out + ".part"):
            if f and os.path.exists(f):
                os.unlink(f)
    return out

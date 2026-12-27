"""A GNS3 project as a twinax lab: its devices with their own disks, cables, clouds and drawings. The project and GNS3's
images are only read.

    python3 -m movein.gns3lab <project folder | file.gns3project> [--images DIR] [--as router.qcow2=vios ...] [--name NAME] [--do]
    python3 -m movein.gns3lab --server http://HOST:3080 [--user NAME] [--project NAME|ID] [same options]

Without --do: the list of what would be made and what cannot be brought. `--images` is GNS3's QEMU image folder (default:
../../images/QEMU beside the project; IOU and IOS beside it). GNS3 knows a device only by its image file; `--as FILE=TEMPLATE`
names twinax's own device for one (its port names, its startup configs). Else the file's own name says it (pfsense.qcow2),
else it is a Generic.

Any GNS3 setup: a project folder on this disk; a project exported from GNS3 (File > Export portable project, "include base
images"); or a GNS3 server's address (2.2 or 3.x: the desktop app's own server, the web UI's, a GNS3 VM, a remote one), which is
asked for that same export, with every image and every remote server's files in it. Without --project the server's projects
are listed. A password is read from GNS3_PASSWORD or asked, never given on the command line.

- A device keeps its RAM, CPUs, network cards (model, number, MAC addresses), machine id and console; each of its disks is
  copied and pointed at its image's copy in twinax's image folder. IOU becomes IOL, Dynamips c1700/c3725/c7200 routers
  twinax's c1710/c3725/c7200, Docker a container (its image fetched into twinax's own store), with their saved NVRAM,
  VLANs, flash, startup configs and volumes; Frame Relay and ATM switches become twinax's own.
- A cloud's port is the same card, TAP or NAT here when this machine has it; else a network inside the lab, named in the notes.
- Every device, setting and file of the project that does not come is named, never dropped in silence.
- The images are held to the checksums GNS3 kept of them, and each disk brought is compared with its original, as the guest
  reads it, before the lab appears. A run that fails or is stopped leaves nothing behind."""
import base64, contextlib, fcntl, fnmatch, getpass, glob, hashlib, html, http.client, json, lzma, math, os, re, shlex, shutil, signal, socket, stat, subprocess
import durable                  # its renames reach the disk whole, also run on its own (LF-12)
import sys, time, uuid, urllib.error, urllib.parse, urllib.request, zipfile, zlib
import xml.etree.ElementTree as ET

import labpath, labstore
from .common import Source, as_dict, as_list, qcow2_info, scalar
from .copystep import _sha, _write
from .gns3 import builtin_switch, dynamips_iface, dynamips_slots, nodes_of


def _md5(f):
    """The md5 of an open binary file, read in 1 MiB pieces (hashlib.file_digest is Python 3.11+; 3.10 is supported)."""
    h = hashlib.md5()
    for piece in iter(lambda: f.read(1 << 20), b""):
        h.update(piece)
    return h


MAX_CARDS = 128
SCALE = 1.5                       # GNS3's symbols are 60 px wide, twinax's devices 96: the same drawing, spread to fit
BUS = {"ide": "hd", "virtio": "virtio", "scsi": "scsi", "sata": "sata"}         # GNS3's disk interface -> the disk's file name
SLOTS = ("hda", "hdb", "hdc", "hdd")
SCREEN = "-machine type=pc,accel=kvm -vga std -usbdevice tablet -boot order=c"
SERIAL = "-machine type=pc,accel=kvm -nographic -serial mon:stdio -boot order=c"
ICONS = (("multilayer", "Switch-2D-L3-Generic-S.svg"), ("switch", "Switch-2D-L3-Generic-S.svg"), ("router", "Router-2D-Gen-White-S.svg"),
         ("firewall", "Firewall-2D-Generic-S.svg"), ("server", "Server-2D-Linux-S.svg"), ("client", "PC-2D-Desktop-Generic-S.svg"),
         ("laptop", "PC-2D-Desktop-Generic-S.svg"), ("computer", "PC-2D-Desktop-Generic-S.svg"))
MAC = re.compile(r"([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}")
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
SWITCHES = ("ethswitch", "ethhub", "frswitch", "atmswitch")      # a cable names their port, never an adapter
KIND_DIR = {"iou": "IOU", "dynamips": "IOS"}                      # GNS3's image folder of each kind, beside QEMU
OWN_DIR = {"iou": "iol/bin", "dynamips": "dynamips"}              # twinax's
# GNS3's Dynamips platform (and 1700 chassis) -> twinax's router; the others have no twinax counterpart (named)
DYN_FAMILY = {("c7200", ""): "c7200", ("c3725", ""): "c3725", ("c1700", "1710"): "c1710"}
ARCHIVE_DIRS = {"qemu": "QEMU", "iou": "IOU", "dynamips": "IOS", "ios": "IOS"}   # a remote server's images come in lower case
CANNOT_KIND = {
    "virtualbox": "it is a VirtualBox machine: convert its disk (qemu-img convert -O qcow2) and add it as a QEMU device",
    "vmware": "it is a VMware machine: convert its disk (qemu-img convert -O qcow2) and add it as a QEMU device",
    "traceng": "TraceNG is a Windows-only program with no twinax counterpart",
}
MAX_MEMBERS = 200000
FILE_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,200}")
IMAGE_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._+()\[\]@,=~&'#-]{0,200}")      # an image as people name it: "vEOS (1).qcow2" (Duet E-110)
QCOW_KNOWN = 0b11011               # dirty, corrupt, compression type, extended L2; never bit 2 (an external data file) or one unknown
IOU_OWN = (256, 16)                # an IOL image's own RAM (MB) and NVRAM (KB) when not told (its -h: "default 256MB", "default 16KB")
C7200 = {"npe": ("npe-100", "npe-150", "npe-175", "npe-200", "npe-225", "npe-300", "npe-400", "npe-g1", "npe-g2"), "midplane": ("std", "vxr")}
CISCO_MAC = re.compile(r"([0-9a-fA-F]{4})\.([0-9a-fA-F]{4})\.([0-9a-fA-F]{4})")
DAMAGED = (zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, ValueError, http.client.HTTPException)   # what a cut or bad file raises


class Refused(Exception):
    pass


def foreign(info):
    """Does a qcow2 header ask for something an import must not hand a device: its data in another file (a host disk, say), or a
    feature this code does not know?"""
    return bool(as_int((info or {}).get("incompatible")) & ~QCOW_KNOWN)


def _f(v, default=0.0):
    try:
        n = float(v)
        return n if math.isfinite(n) else default
    except (TypeError, ValueError, OverflowError):        # an integer of 400 digits (E3-14)
        return default


def as_int(v, default=0):
    return int(_f(v, default))


def _name(text, taken, fallback):
    base = re.sub(r"[^A-Za-z0-9_-]+", "_", str(text or "")).strip("_") or fallback
    name, i = base, 2
    while name in taken:
        name, i = f"{base}-{i}", i + 1
    taken.add(name)
    return name


def card_kind(name):
    """The cloud this machine's interface is ("card:eth0", "tap:tap0"), "other" for one no cloud can use (a bridge, a VPN),
    None when there is no such interface."""
    import outside
    if name in {c["iface"] for c in outside.cards()}:
        return "card:" + name
    if name in outside.host_taps():
        return "tap:" + name
    return "other" if os.path.exists(os.path.join(outside.SYSFS, os.path.basename(name))) else None


def tool(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=6 * 3600)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


# what an emulator writes beside a device while it runs, never a person (A33): Dynamips' ilt_* JIT tables, *.ghost image copies,
# *_rom, *_lock, its and QEMU's or IOL's logs and output captures
WORK_FILES = ("ilt_*", "*.ghost", "*_rom", "*_lock", "*_log.txt", "*_stdout.txt", "*.log")


def _work_file(path):
    return "/project-files/" in path and any(fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], w) for w in WORK_FILES)


class Project:
    def __init__(self, folder, images=None, names=None, template=None, ports=None, card=card_kind, run=tool, serials=None, store=None):
        self.src = Source(folder)
        files = [f for f in self.src.listdir("/") if f.endswith(".gns3")]
        if len(files) != 1:
            raise Refused(f"{folder} is not one GNS3 project folder ({len(files)} project files in it)")
        self.topo = self.src.read_json("/" + files[0])
        if not isinstance(self.topo, dict) or self.topo.get("type") != "topology":
            raise Refused(f"{files[0]} is not a readable GNS3 project")
        images = images or os.path.join(folder, "..", "..", "images", "QEMU")
        self.images = Source(images) if os.path.isdir(images) else None
        beside = os.path.dirname(os.path.normpath(images))
        self.kinds = {k: Source(os.path.join(beside, d)) for k, d in KIND_DIR.items() if os.path.isdir(os.path.join(beside, d))}
        self.named, self.card, self.run = dict(names or {}), card, run
        self.template, self.ports, self.serials = template or _template, ports or _ports, serials or _serials
        self.notes, self.sets, self.files = [], {}, []
        self.kind_md5, self.pulls, self.configs, self.store = {}, set(), {}, store
        self.config_paths = set()                            # the startup configs read into the lab: they do not "stay behind"
        self.formats, self.md5, self.project_file = {}, {}, "/" + files[0]
        self.title = str(scalar(self.topo.get("name")) or files[0][:-5])

    # ---------------------------------------------------------------- devices
    def family(self, image):
        """twinax's device for an image file: the user's word, else the file's own name, else Generic."""
        if image in self.named:
            if not self.template(self.named[image]):
                raise Refused(f"--as {image}={self.named[image]}: twinax has no device of that name")
            return self.named[image]
        stem = os.path.splitext(image)[0].lower()
        parts = stem.split("-")
        for n in range(len(parts), 0, -1):
            key = "-".join(parts[:n])
            if re.fullmatch(r"[a-z0-9][a-z0-9-]*", key) and (self.template(key) or {}).get("type") == "qemu":
                return key
        return "generic"

    def qemu(self, n, label):
        """-> the node's attributes, or None (named in the notes)."""
        p, disks = as_dict(n.get("properties")), []
        for i, slot in enumerate(SLOTS):
            image = str(scalar(p.get(f"{slot}_disk_image")) or "")
            if not image:
                continue
            bus = BUS.get(str(scalar(p.get(f"{slot}_disk_interface")) or "ide"))
            if not bus:
                return self.leave(label, f"its disk {slot} is on a bus twinax does not have ({p.get(slot + '_disk_interface')})")
            path = self.image(image)
            if not path:
                return self.leave(label, f"its image {image} is not in GNS3's image folder")
            info = qcow2_info(self.images, path) or {}
            if foreign(info):
                return self.leave(label, f"its image {image} keeps its data in another file, or uses a qcow2 feature twinax does not read")
            if info.get("backing"):
                return self.leave(label, f"its image {image} is itself a layer on another file: flatten it first (qemu-img convert)")
            fmt = self.format(path)
            if fmt not in ("qcow2", "raw"):
                return self.leave(label, f"its image {image} is a {fmt or 'file of an unknown'} format: make it qcow2 first (qemu-img convert)")
            disks.append((slot, path, f"{bus}{'abcd'[i]}." + ("qcow2" if fmt == "qcow2" else "img")))
            md5 = str(scalar(p.get(f"{slot}_disk_image_md5sum")) or "").lower()
            if re.fullmatch(r"[0-9a-f]{32}", md5) and self.md5.setdefault(path, md5) != md5:
                raise Refused(f"{label}: the project gives {image} two different checksums: nothing was brought")
        if not disks:
            return self.leave(label, "it has no disk")
        fam = self.family(os.path.basename(disks[0][1]))
        own = {}
        if p.get("linked_clone", True) is not False:   # else the device wrote into the image itself
            for slot, path, _ in disks:
                own[slot] = self.own_disk(n, label, slot, path)
            if None in own.values() and str(scalar(n.get("compute_id")) or "local") != "local":
                return self.leave(label, "it ran on another GNS3 server and its disk is not in this folder")
            if None in own.values():
                self.notes.append(f"{label}: it has no disk of its own in the project (never started in GNS3): it starts from its image")
        tpl = as_dict(self.template(fam))
        ct = str(scalar(n.get("console_type")))
        console = "spice" if ct in ("spice", "spice+agent") else "vnc" if ct == "vnc" else "telnet"   # spice kept (12-14, LF-7)
        if fam != "generic" and (str(tpl.get("console")) == console or {str(tpl.get("console")), console} == {"vnc", "spice"}):   # both screens
            options = str(tpl.get("qemu_options") or "")
        else:
            options = SERIAL if console == "telnet" else SCREEN
        extra = str(scalar(p.get("options")) or "").split()
        if extra[:2] and "-cpu" in extra and "-cpu" not in options.split():
            options += " -cpu " + (extra[extra.index("-cpu") + 1:] or ["host"])[0]
        rest = [w for i, w in enumerate(extra) if w not in ("-nographic", "-cpu") and not (i and extra[i - 1] == "-cpu")]
        if rest:
            self.notes.append(f"{label}: its own QEMU options were not brought: {' '.join(rest)}")
        for k, what in (("cdrom_image", "a CD"), ("bios_image", "its own BIOS"), ("kernel_image", "its own kernel"), ("uefi", "UEFI"), ("create_config_disk", "its config disk"),
                        ("tpm", "a TPM")):
            v = n.get(k) or p.get(k)
            if v:
                self.notes.append(f"{label}: {what} was not brought ({k})")
        mac = str(scalar(p.get("mac_address")) or "")
        count, nic = max(0, as_int(p.get("adapters"), 1)), str(scalar(p.get("adapter_type")) or "e1000")
        if count > MAX_CARDS:
            return self.leave(label, f"it has {count} network cards")
        each = {as_int(c.get("adapter_number"), -1): c for c in map(as_dict, as_list(n.get("custom_adapters") or p.get("custom_adapters")))}
        cards = [str(scalar(as_dict(each.get(i)).get("adapter_type")) or nic) for i in range(count)]
        if len(set(cards)) > 1:                        # a device here has one model of card
            self.notes.append(f"{label}: its network cards are of several models ({', '.join(cards)}): all are {cards[0]} here")
        if any(c.get("mac_address") for c in each.values()):
            self.notes.append(f"{label}: a MAC address set on one network card was not brought: they count up from {mac or 'one of twinax'}")
        uid = str(scalar(n.get("node_id")) or "")
        key = tuple((path, name) for _, path, name in disks)
        self.sets.setdefault(key, fam)
        arch = str(scalar(p.get("platform")) or "x86_64")
        return {"type": "qemu", "template": fam, "image": key, "console": console, "cpu": max(1, as_int(p.get("cpus"), 1)),
                "cpulimit": as_int(tpl.get("cpulimit")), "ram": max(1, as_int(p.get("ram"), 256)),
                "ethernet": count, "uuid": uid if re.fullmatch(r"[0-9a-fA-F-]{36}", uid) else str(uuid.uuid4()),
                "firstmac": mac if MAC.fullmatch(mac) else "", "qemu_options": options,
                **({"qemu_version": str(tpl["qemu_version"])} if tpl.get("qemu_version") else {}),
                "qemu_arch": arch, "qemu_nic": (cards or [nic])[0],
                "_disks": [(own[slot], name) for slot, _, name in disks if own.get(slot)]}

    def image(self, name):
        """The image's path in GNS3's image folder, by the project's own path for it (never by its last part), or None."""
        if not self.images:
            return None
        path = os.path.normpath(os.path.relpath(name, self.images.host("/")) if os.path.isabs(name) else name)
        return "/" + path if path.split("/")[0] != ".." and self.images.isfile("/" + path) else None

    def format(self, path):
        if path not in self.formats:
            rc, out = self.run(["qemu-img", "info", "-U", "--output=json", self.images.host(path)])
            try:
                self.formats[path] = json.loads(out).get("format") if rc == 0 else None
            except (ValueError, AttributeError):
                self.formats[path] = None
        return self.formats[path]

    def own_disk(self, n, label, slot, image):
        """The device's own layer over `image` (a path in the project), None when it has none. Only the pointer to the image is
        changed later and nothing checks it then, so here: it must lie on this very image."""
        disk = f"/project-files/qemu/{scalar(n.get('node_id'))}/{slot}_disk.qcow2"
        if not self.src.isfile(disk):
            if self.src.islink(disk) or self.src.exists(disk):
                raise Refused(f"{label}: its disk {disk} leads outside the project: nothing was brought")
            return None
        hdr = qcow2_info(self.src, disk) or {}
        if foreign(hdr):
            raise Refused(f"{label}: its disk {slot} keeps its data in another file, or uses a qcow2 feature twinax does not read: nothing was brought")
        was, want = str(hdr.get("backing") or ""), self.images.host(image)
        here = os.path.isabs(was) and os.path.exists(was) and os.path.samefile(was, want)
        base = re.split(r"[/\\]", was)[-1]
        if not here and was and not os.path.exists(was) and base == os.path.basename(image):
            # the folder came from another computer: the same image by its name, and by its sum where GNS3 kept both (Duet E-107)
            said = str(scalar(as_dict(n.get("properties")).get(f"{slot}_disk_image_md5sum")) or "").lower()
            beside = (self.images.read_text(image + ".md5sum", limit=4096) or "").strip().lower() if self.images.isfile(image + ".md5sum") else ""
            here = not said or not beside or said == beside
            if here and not said:                    # with a sum, bring() checks the image itself
                self.notes.append(f"{label}: the project comes from another computer and holds no checksum of {os.path.basename(image)}: "
                                  "the image of that name here was taken. If it is not the same file, this device's disk is damaged: "
                                  "use GNS3's File, Export portable project, instead")
        if not here and was and not os.path.exists(was):
            raise Refused(f"{label}: its disk {slot} lies on {was}, which is not the image {os.path.basename(image)} here: nothing was brought. "
                          "In GNS3 use File, Export portable project, with the base images, and bring that file")
        if not here or hdr.get("backing_format") not in (None, "", self.format(image)):
            raise Refused(f"{label}: its disk {slot} lies on {was or 'no image'}, not on {want} as the project says: nothing was brought")
        return disk

    def leave(self, label, why):
        self.notes.append(f"{label}: not brought: {why}")
        return None

    def unbrought(self, n):
        """What any kind of device may carry that has no place here, with its text: the import promises to name it (Duet E-113)."""
        p = as_dict(n.get("properties"))
        for k, what in (("usage", "its usage text"), ("kernel_command_line", "its kernel command line"),
                        ("port_name_format", "its own port names"), ("first_port_name", "its own first port name")):
            v = " ".join(str(scalar(p.get(k)) or scalar(n.get(k)) or "").split())
            if v and (k, v) != ("port_name_format", "Ethernet{0}"):
                yield f"{what} not brought: {v[:500]}".replace(" not brought", " were not brought" if what.endswith("s") else " was not brought", 1)

    def device(self, n):
        typ, label = str(scalar(n.get("node_type"))), str(scalar(n.get("name")))
        if typ == "qemu":
            return self.qemu(n, label)
        if typ == "vpcs":
            return {"type": "vpcs", "template": "vpcs", "image": "", "ethernet": 1}
        if typ == "ethernet_switch":
            sw, why = builtin_switch(n)
            if not sw:
                return self.leave(label, why)
            return {"type": "ethswitch", "template": "ethswitch", "image": "", "ethernet": sw["ethernet"], "ram": 64, "cpu": 0,
                    "console": "telnet", **({"switchports": sw["switchports"]} if sw.get("switchports") else {})}
        if typ == "ethernet_hub":
            import l6f_switches
            count = max([as_int(as_dict(m).get("port_number")) for m in as_list(as_dict(n.get("properties")).get("ports_mapping"))] or [7]) + 1
            if not 0 < count <= l6f_switches.MAX_PORTS:
                return self.leave(label, f"it has {count} ports; a twinax hub has at most {l6f_switches.MAX_PORTS}")
            return {"type": "ethhub", "template": "ethhub", "image": "", "ethernet": count, "ram": 64, "cpu": 0, "console": "telnet"}
        if typ in ("frame_relay_switch", "atm_switch"):
            sw, why = builtin_switch(n)
            if not sw:
                return self.leave(label, why)
            key = "dlcis" if sw["type"] == "frswitch" else "vcs"
            return {"type": sw["type"], "template": sw["type"], "image": "", "ethernet": 0, "serial": sw["serial"], "ram": 64, "cpu": 0,
                    "console": "telnet", **({key: sw[key]} if sw.get(key) else {})}
        if typ == "iou":
            return self.iou(n, label)
        if typ == "dynamips":
            return self.dynamips(n, label)
        if typ == "docker":
            return self.docker(n, label)
        if typ in CANNOT_KIND:
            return self.leave(label, CANNOT_KIND[typ])
        return self.leave(label, f"GNS3's {typ} devices are not brought by this import yet")

    def kind_image(self, kind, label, name, md5=None):
        """(kind, path) of an IOU or Dynamips image in GNS3's folder of that kind, by its file name; None (named) when not there."""
        src, base = self.kinds.get(kind), os.path.basename(str(name or ""))
        if not base or not IMAGE_OK.fullmatch(base) or not src or not src.isfile("/" + base):
            return self.leave(label, f"its image {base or '(none)'} is not in GNS3's {KIND_DIR[kind]} image folder")
        md5 = str(md5 or "").lower()
        if re.fullmatch(r"[0-9a-f]{32}", md5) and self.kind_md5.setdefault((kind, "/" + base), md5) != md5:
            raise Refused(f"{label}: the project gives {base} two different checksums: nothing was brought")
        return kind, "/" + base

    def own_files(self, n, kind, rename=lambda f: f):
        """[(path in the project, name in the device's folder)] of a node's saved files, through `rename` (None: not taken)."""
        top, out = f"/project-files/{kind}/{scalar(n.get('node_id'))}", []
        for p in self.src.walk(top) if self.src.isdir(top) else []:
            rel = p[len(top) + 1:]
            new = rename(rel)
            if new:
                out.append((p, new))
        return out

    def iou(self, n, label):
        p = as_dict(n.get("properties"))
        eth, ser = as_int(p.get("ethernet_adapters"), 2), as_int(p.get("serial_adapters"), 2)
        if eth < 0 or ser < 0 or not 0 < eth + ser <= 16:
            return self.leave(label, f"it has {eth} Ethernet and {ser} serial groups; an IOL device has 1 to 16 in all")
        img = self.kind_image("iou", label, p.get("path"), p.get("md5sum"))
        if not img:
            return None
        app = as_int(p.get("application_id"))
        # named by its number: they take the device's number here (an IOL device's number is its node id)
        own = {f"nvram_{app:05d}": "nvram_{nid5}", f"vlan.dat-{app:05d}": "vlan.dat-{nid5}"} if 0 < app < 100000 else {}
        files = self.own_files(n, "iou", lambda f: own.get(f))
        if not any(w.startswith("nvram_") for _, w in files):
            self.config(n, "iou", label, ("startup-config.cfg",))
        if as_dict(p).get("l1_keepalives"):
            self.notes.append(f"{label}: its layer 1 keepalives were not brought")
        ram, nvram = max(1, as_int(p.get("ram"), 256)), max(1, as_int(p.get("nvram"), 128))
        if p.get("use_default_iou_values", True) is not False:     # GNS3's own default: then it gave the image no sizes at all
            ram, nvram = IOU_OWN
            saved = [path for path, w in files if w.startswith("nvram_")]
            if saved and self.src.size(saved[0]) >= 1024:
                nvram = self.src.size(saved[0]) // 1024   # the NVRAM file is as big as the NVRAM the image used
            self.notes.append(f"{label}: it ran on its image's own memory sizes in GNS3; here it gets {ram} MB RAM (IOL's usual own "
                              f"size) and {nvram} KB NVRAM" + (" (the size of its saved NVRAM)" if saved else "") + ": check them in its settings")
        return {"type": "iol", "template": "iol", "image": img, "ethernet": eth, "serial": ser, "ram": ram, "nvram": nvram,
                "console": "telnet", "_own": files}

    def dynamips(self, n, label):
        p = as_dict(n.get("properties"))
        platform, chassis = str(scalar(p.get("platform")) or ""), str(scalar(p.get("chassis")) or "")
        fam = DYN_FAMILY.get((platform, "")) or DYN_FAMILY.get((platform, chassis))
        if not fam:
            return self.leave(label, f"it is a Dynamips {chassis or platform}; twinax runs the c1710, c3725 and c7200")
        img = self.kind_image("dynamips", label, p.get("image"), p.get("image_md5sum"))
        if not img:
            return None
        did = as_int(p.get("dynamips_id"))
        old = re.compile(rf"(c\d+)_i{did}_(nvram|rom|bootflash|flash\d|disk\d|slot\d)")

        def renamed(f):                               # its files are named by its number: they take the device's number here
            m = did > 0 and old.fullmatch(f)
            return m and f"{m.group(1)}_i{{nid}}_{m.group(2)}"
        files = self.own_files(n, "dynamips", renamed)
        if not any(w.endswith(("_nvram", "_rom")) for _, w in files) and did > 0:
            self.config(n, "dynamips", label, (f"configs/i{did}_startup-config.cfg",))
        import dynrun
        bays, slots = dynrun.family_of(fam)["bays"], {}
        for s, m in sorted(dynamips_slots(p).items(), key=lambda kv: int(kv[0])):
            s = int(s)
            if s == 0 and 0 not in bays:
                continue                              # the board's own ports (GNS3 writes them as a module): built into twinax's family
            if m in bays.get(s, ()):
                slots[f"slot{s}"] = m
            else:
                self.notes.append(f"{label}: its module {m} in {dynrun.bay_name(s)} was not brought: twinax's {fam} does not take it there")
        idle = str(scalar(p.get("idlepc")) or "")
        more = {}
        if fam == "c7200":
            more = self.c7200(p, label)
        mac = CISCO_MAC.fullmatch(str(scalar(p.get("mac_addr")) or ""))
        if mac:                                       # Dynamips' base address (c201.1a2b.0000): its first port's, as here
            more["firstmac"] = ":".join(h[i:i + 2] for h in mac.groups() for i in (0, 2)).lower()
        for k in ("disk0", "disk1"):
            if as_int(p.get(k)) > 0:
                self.notes.append(f"{label}: the size of its {k} ({as_int(p.get(k))} MB) was not brought; its files were")
        return {"type": "dynamips", "template": fam, "image": img, "ram": max(1, as_int(p.get("ram"), 256)),
                "nvram": max(1, as_int(p.get("nvram"), 128)), "console": "telnet", "ethernet": 0,
                **({"idlepc": idle} if re.fullmatch(r"0x[0-9a-fA-F]{1,16}", idle) else {}), **slots, **more, "_own": files}

    def c7200(self, p, label):
        """A c7200's NPE and midplane: the family's own Dynamips options with GNS3's two words in them."""
        npe, mid = str(scalar(p.get("npe")) or "npe-400"), str(scalar(p.get("midplane")) or "vxr")
        if (npe, mid) == ("npe-400", "vxr"):          # twinax's c7200 (devices/c7200.yaml) and Dynamips' own midplane
            return {}
        words = shlex.split(str(as_dict(self.template("c7200")).get("dynamips_options") or ""))
        if npe not in C7200["npe"] or mid not in C7200["midplane"] or "-t" not in words[:-1]:
            self.notes.append(f"{label}: its {npe} NPE and {mid} midplane were not brought: it runs on twinax's c7200 (npe-400, vxr)")
            return {}
        words[words.index("-t") + 1] = npe
        if "-M" in words[:-1]:
            del words[words.index("-M"):words.index("-M") + 2]
        return {"dynamips_options": shlex.join(words + (["-M", mid] if mid != "vxr" else []))}

    def docker(self, n, label):
        import registry
        p = as_dict(n.get("properties"))
        image = str(scalar(p.get("image")) or "")
        try:
            registry.parse(image)
        except Exception as e:
            return self.leave(label, f"its image name {image!r} cannot be read ({e})")
        count = as_int(p.get("adapters"), 1)
        if not 0 <= count <= MAX_CARDS:
            return self.leave(label, f"it has {count} network cards")
        self.pulls.add(image)
        for k, what in (("environment", "its environment variables were"), ("start_command", "its start command was"), ("extra_hosts", "its extra host names were")):
            if str(scalar(p.get(k)) or "").strip():
                said = " ".join(str(scalar(p.get(k))).split())
                self.notes.append(f"{label}: {what} not brought (a container here runs its image's own command with its image's environment): {said[:500]}")
        console = "vnc" if str(scalar(n.get("console_type"))) == "vnc" else "telnet"
        if str(scalar(n.get("console_type"))) in ("http", "https"):
            self.notes.append(f"{label}: its web console became a text console")
        # its volumes (/etc/network and the extra ones) are folders of the project: what the device wrote there is its own layer
        files = self.own_files(n, "docker", lambda f: None if os.path.basename(f) == ".gns3_perms" else "upper/" + f)
        tpl = as_dict(self.template("docker"))
        return {"type": "docker", "template": "docker", "image": image, "ethernet": count, "console": console,
                "ram": as_int(p.get("memory")) or as_int(tpl.get("ram"), 1024) or 1024,      # 0 in GNS3 is no limit
                "cpu": max(1, as_int(p.get("cpus"), 1) or 1), "_own": files}

    def config(self, n, kind, label, names):
        """A startup config the device keeps beside it (no saved NVRAM yet): the lab's own startup config of the device."""
        top = f"/project-files/{kind}/{scalar(n.get('node_id'))}/"
        for name in names:
            if self.src.isfile(top + name) and 0 < self.src.size(top + name) <= 1 << 20:
                try:                                  # read capped: a file that grew after the size check is still refused
                    data = self.src.read_bytes(top + name, (1 << 20) + 1)
                except OSError as e:                  # one unreadable file is named, never the whole project refused
                    self.notes.append(f"{label}: its startup config {name} could not be read ({e.strerror or e}): not brought")
                    return
                if len(data) > 1 << 20:
                    self.notes.append(f"{label}: its startup config {name} grew over 1 MB while read: not brought")
                    return
                self.configs[scalar(n.get("node_id"))] = data
                self.config_paths.add(top + name)
                return

    def outside(self, n, port, label):
        """The network type one port of a Cloud or NAT stands for on this machine."""
        if str(scalar(n.get("node_type"))) == "nat":
            return "nat"
        m = next((as_dict(x) for x in as_list(as_dict(n.get("properties")).get("ports_mapping"))
                  if as_int(as_dict(x).get("port_number"), -1) == port), {})
        kind, iface = str(scalar(m.get("type")) or ""), str(scalar(m.get("interface")) or "")
        if kind in ("ethernet", "tap") and re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", iface):
            here = self.card(iface)
            if here not in (None, "other"):
                return here
            why = "which this machine does not have" if here is None else "which a cloud cannot use (a bridge or a VPN)"
            self.notes.append(f"{label}: it used {iface}, {why}: it is a network inside the lab; choose another in its settings")
        else:
            self.notes.append(f"{label}: its port {port} ({kind or 'unknown'}) was not brought: it is a network inside the lab")
        return "bridge"

    # ---------------------------------------------------------------- the lab
    def build(self):
        """-> the lab's XML root (no image names yet: `place` knows them)."""
        t = as_dict(self.topo.get("topology"))
        root = ET.Element("lab", name=self.title, id=str(uuid.uuid4()), version="1", scripttimeout="600", lock="0")
        top = ET.SubElement(root, "topology")
        nodes_el, nets_el = ET.SubElement(top, "nodes"), ET.SubElement(top, "networks")
        taken, self.nodes, clouds, spots = set(), {}, {}, []
        ids = [scalar(n.get("node_id")) for n in nodes_of(self.topo)]
        if len(set(ids)) != len(ids) or not all(re.fullmatch(r"[0-9A-Za-z-]{1,64}", str(i)) for i in ids):
            raise Refused("the project's devices do not each have an id of their own: it is damaged")
        self.names = {scalar(n.get("node_id")): scalar(n.get("name")) for n in nodes_of(self.topo)}     # of the left out ones too
        for v in as_list(self.topo.get("variables")):
            v = as_dict(v)
            if scalar(v.get("name")):
                self.notes.append(f"the project's variable {scalar(v['name'])} was not brought: {str(scalar(v.get('value')) or 'no value')[:200]}")
        if any(set(as_dict(as_dict(k).get("link_style")).values()) - {None, ""} for k in as_list(t.get("links"))):
            self.notes.append("the cables' own colours and lines were not brought")
        for n in nodes_of(self.topo):
            x, y = _f(n.get("x")), _f(n.get("y"))
            if str(scalar(n.get("node_type"))) in ("cloud", "nat"):
                clouds[scalar(n.get("node_id"))] = (n, x, y)
                continue
            a = self.device(n)
            if not a:
                continue
            for text in self.unbrought(n):
                self.notes.append(f"{scalar(n.get('name'))}: {text}")
            nid = len(self.nodes) + 1
            symbol = os.path.basename(str(scalar(n.get("symbol")) or "")).lower()
            icon = next((i for w, i in ICONS if w in symbol), None) or as_dict(self.template(a["template"])).get("icon") or "Server.png"
            a = {"id": nid, "name": _name(scalar(n.get("name")), taken, f"Node{nid}"), **a, "delay": 0, "icon": icon, "config": 0}
            if scalar(n.get("node_id")) in self.configs:
                a["config"] = 1                       # it starts from the startup config the lab keeps for it
            el = ET.SubElement(nodes_el, "node")
            names = self.ports(a)
            names = names if isinstance(names, dict) else dict(enumerate(names))
            self.nodes[scalar(n.get("node_id"))] = (a, el, names, n)
            spots.append((el, SCALE * (x + 30) - 48, SCALE * (y + 30) - 32))
        made = {}
        for link in as_list(t.get("links")):
            ends = [as_dict(e) for e in as_list(as_dict(link).get("nodes"))]
            self.link(as_dict(link), ends, nets_el, clouds, made, spots)
        for cid, (n, x, y) in clouds.items():
            if not any(k[0] == cid for k in made):
                self.notes.append(f"{scalar(n.get('name'))}: nothing is cabled to it: not brought")
        texts = []
        for d in as_list(t.get("drawings")):
            got = drawing(as_dict(d))
            if got:
                texts.append(got)
            else:
                self.notes.append("a drawing that shows nothing, or is not a text, box, ellipse or line, was not brought")
        dx = 60 - min([s[1] for s in spots] + [b["left"] for b in texts] or [60])
        dy = 60 - min([s[2] for s in spots] + [b["top"] for b in texts] or [60])
        for el, left, top_ in spots:
            el.set("left", str(round(left + dx)))
            el.set("top", str(round(top_ + dy)))
        kept = [(self.nodes[uid][0]["id"], data) for uid, data in self.configs.items() if uid in self.nodes]
        objects = ET.SubElement(root, "objects") if texts or kept else None
        if texts:
            box = ET.SubElement(objects, "textobjects")
            for i, b in enumerate(texts, 1):
                e = ET.SubElement(box, "textobject", id=str(i), name=f"{b['type']} {i}", type=b["type"])
                ET.SubElement(e, "data").text = base64.b64encode(stored(i, b, dx, dy).encode()).decode()
        if kept:
            box = ET.SubElement(objects, "configs")
            for nid, data in sorted(kept):
                ET.SubElement(box, "config", id=str(nid)).text = base64.b64encode(data).decode()
        self.root = root
        return root

    def link(self, link, ends, nets_el, clouds, made, spots):
        said = " - ".join(str(self.names.get(scalar(e.get("node_id"))) or "a device not in the project") for e in ends)
        plugs, cloud = [], None
        for e in ends:
            nid, adapter, port = scalar(e.get("node_id")), as_int(e.get("adapter_number")), as_int(e.get("port_number"))
            if nid in clouds:
                cloud = (nid, port)
            elif nid in self.nodes:
                a = self.nodes[nid][0]
                iface = port_of(a["type"], adapter, port)
                if iface not in self.nodes[nid][2]:
                    return self.notes.append(f"the cable {said} was not brought: {a['name']} has no port {adapter}/{port}")
                plugs.append((nid, iface))
        if len(ends) != 2 or len(plugs) + (cloud is not None) != 2:
            return self.notes.append(f"the cable {said} was not brought: one of its ends was not")
        for k, what in (("filters", "its packet filters (loss, delay)"), ("suspend", "that it was suspended")):
            if link.get(k):
                self.notes.append(f"the cable {said}: {what} was not brought")
        serial = [iface in self.serials(self.nodes[nid][0]) for nid, iface in plugs]
        if any(serial):
            if cloud or not all(serial):
                return self.notes.append(f"the cable {said} was not brought: it joins a serial port to something that is not one")
            (na, ia), (nb, ib) = plugs
            why = self.serial_why(self.nodes[na][0], ia, self.nodes[nb][0], ib)
            if why:
                return self.notes.append(f"the cable {said} was not brought: {why}")
            for (nid, iface), (far, fif) in (((na, ia), (nb, ib)), ((nb, ib), (na, ia))):
                a, el, names, _ = self.nodes[nid]
                ET.SubElement(el, "interface", id=str(iface), name=names[iface], type="serial",
                              remote_id=str(self.nodes[far][0]["id"]), remote_if=str(fif))
            return None
        if cloud and cloud in made:
            net = made[cloud]
        else:
            net = str(len(nets_el) + 1)
            el = ET.SubElement(nets_el, "network", id=net, type="bridge", name=f"Net-{net}", left="0", top="0", visibility="0", icon="lan.png")
            if cloud:
                n, x, y = clouds[cloud[0]]
                many = sum(k[0] == cloud[0] for k in made)
                label = str(scalar(n.get("name")))
                el.set("type", self.outside(n, cloud[1], label))
                el.set("name", re.sub(r"[^A-Za-z0-9_ .-]+", "_", label) + (f" {many + 1}" if many else ""))
                el.set("visibility", "1")
                el.set("icon", "cloud.png")
                spots.append((el, SCALE * (x + 30) - 28 + 70 * many, SCALE * (y + 30) - 28))
                made[cloud] = net
        for nid, iface in plugs:
            a, el, names, _ = self.nodes[nid]
            ET.SubElement(el, "interface", id=str(iface), name=names[iface], type="ethernet", network_id=net)

    @staticmethod
    def serial_why(a, ia, b, ib):
        """Why the start path would refuse this serial cable (clusterspec.serial_links, l6f_switches.serial_links), or None."""
        import clusterspec, l6f_switches
        for x, y in ((a, b), (b, a)):
            t = x["type"]
            ok = l6f_switches.PEERS.get(t) or clusterspec.SERIAL_TYPES + ("frswitch",) + (("atmswitch",) if t == "dynamips" else ())
            if y["type"] not in ok:
                return f"{x['name']}'s port cannot be cabled to {y['name']} ({y['type']})"
        view = lambda x: {**x, "slots": {k[4:]: v for k, v in x.items() if re.fullmatch(r"slot\d+", k)}}
        kinds = [clusterspec.line_kind(view(x), i) for x, i in ((a, ia), (b, ib))]
        if None not in kinds and kinds[0] != kinds[1]:
            said = {"serial": "a serial", "atm": "an ATM", "pos": "a POS"}
            return f"it joins {said[kinds[0]]} port to {said[kinds[1]]} port: a cable joins two ports of one kind (serial, ATM or POS)"
        return None

    # ---------------------------------------------------------------- files
    def plan(self, images, labs):
        """Which file goes where: self.files = [(source, path in it, destination, the image it lies on or None)]."""
        # beside the labs until the lab file is there: the host agent deletes the folder of a lab the server does not list
        lab_dir = os.path.join(labs, ".import-" + self.root.get("id"))
        folder, made = {}, set()
        for key, fam in self.sets.items():
            stem = re.sub(r"[^A-Za-z0-9._+-]+", "_", os.path.splitext(os.path.basename(key[0][0]))[0])
            base = stem if stem.lower().startswith(fam + "-") else f"{fam}-{stem}"
            name, i = base, 2
            while name in made or os.path.isdir(os.path.join(images, "qemu", name)) and not self.same(os.path.join(images, "qemu", name), key):
                name, i = f"{base}-{i}", i + 1
            made.add(name)
            folder[key] = name
            here = os.path.isdir(os.path.join(images, "qemu", name))
            for src, dst in key:
                if not here:
                    self.files.append((self.images, src, os.path.join(images, "qemu", name, dst), None))
        kind_name, taken = {}, set()
        for kind, path in sorted({a["image"] for a, _, _, _ in self.nodes.values() if isinstance(a["image"], tuple) and a["type"] in ("iol", "dynamips")}):
            src, where = self.kinds[kind], os.path.join(images, OWN_DIR[kind])
            name, i = re.sub(r"[^A-Za-z0-9._+/-]+", "_", path[1:]), 2       # as twinax's own upload names them
            stem, ext = os.path.splitext(name)
            while (where, name) in taken or os.path.exists(os.path.join(where, name)) and not same_file(os.path.join(where, name), src, path):
                name, i = f"{stem}-{i}{ext}", i + 1
            taken.add((where, name))
            kind_name[kind, path] = name
            if not os.path.exists(os.path.join(where, name)):
                self.files.append((src, path, os.path.join(where, name), None))
        if any(k == "iou" for k, _ in kind_name) and not os.path.isfile(os.path.join(images, OWN_DIR["iou"], "iourc")):
            self.notes.append("the IOL devices need your IOL licence file: add it in Images (iourc) before starting them")
        for uid, (a, el, _, n) in self.nodes.items():
            node_dir = os.path.join(lab_dir, str(a["id"]))
            own = f"/project-files/{scalar(n.get('node_type'))}/{uid}"
            if a["type"] == "vpcs" and self.src.isfile(own + "/startup.vpc"):
                self.files.append((self.src, own + "/startup.vpc", os.path.join(node_dir, "startup.vpc"), None))
            brought = isinstance(a["image"], tuple)              # else the name of an image of this server (containerlab's VMs)
            if brought and a["type"] == "qemu":
                key, a["image"] = a["image"], folder[a["image"]]
                for disk, name in a.pop("_disks"):
                    self.files.append((self.src, disk, os.path.join(node_dir, os.path.splitext(name)[0] + ".qcow2"),
                                       os.path.join(images, "qemu", a["image"], name)))
            if brought and a["type"] in ("iol", "dynamips"):
                a["image"] = kind_name[a["image"]]
            for path, name in a.pop("_own", []):
                if a["type"] != "docker":
                    name = name.replace("{nid5}", f"{a['id']:05d}").replace("{nid}", str(a["id"]))
                dest = os.path.join(node_dir, name)
                if "\0" in dest or not os.path.realpath(dest).startswith(os.path.realpath(node_dir) + os.sep):
                    raise Refused(f"{a['name']}: its file {name!r} would land outside its folder")   # never written: a hostile project
                self.files.append((self.src, path, dest, None))
            for k, v in a.items():
                el.set(k, str(v))
        return self.files

    def left(self):
        """Every file of the project that does not come, with its size: the user may delete the project afterwards. Files the
        emulators wrote for themselves while running (logs, locks, Dynamips' JIT tables and ghost copies) are not named (A33)."""
        taken = {p for s, p, _, _ in self.files if s is self.src} | {self.project_file} | self.config_paths
        out = [f"{p[1:]} ({self.src.size(p)} bytes)" for p in self.src.walk("/") if p not in taken and self.src.size(p) and not _work_file(p)]
        return out + [f"{p[1:]} (a linked folder)" for p in sorted(self.src.folder_links)] + [f"{p[1:]} (not a file)" for p in sorted(self.src.special)] \
            + [f"{p[1:]} (could not be read: {why})" for p, why in sorted(self.src.unread.items())]

    def same(self, folder, key):
        """Is this image folder already exactly these files (an earlier import's)?"""
        return sorted(os.listdir(folder)) == sorted(d for _, d in key) and all(
            os.path.getsize(os.path.join(folder, d)) == self.images.size(s) and _sha(os.path.join(folder, d)) == self.images.sha256(s)
            for s, d in key)

    def original(self, s, p, base):
        """The project's own disk as qemu-img is to read it: a folder from another computer names its image where that one had
        it, so the image's checked copy here (`base`) is given in its place; the disk itself is never written (Duet E-107)."""
        was = str((qcow2_info(s, p) or {}).get("backing") or "")
        if os.path.exists(os.path.join(os.path.dirname(s.host(p)), was)):
            return s.host(p)
        file = lambda x: {"driver": "file", "filename": x}
        return "json:" + json.dumps({"driver": "qcow2", "file": file(s.host(p)),
                                     "backing": {"driver": "qcow2" if base.endswith(".qcow2") else "raw", "file": file(base)}})

    def bring(self, images, labs, lab_files, name=None, say=print, held=None, failing=lambda: None):
        """-> the lab file. One run at a time (main holds the lock)."""
        import imagepaths, onewriter
        held, lab_id = held or imagepaths.held_open, self.root.get("id")
        # everything is made under a name of this run's own and takes its final one, which must be free, when it is whole
        part, ready, pics = (os.path.join(labs, ".import-" + lab_id), os.path.join(labs, lab_id), os.path.join(images, ".import-" + lab_id))
        qemu = os.path.join(images, "qemu")
        for d in (qemu, labs):
            os.makedirs(d, exist_ok=True)
        unimport(images, labs)                        # an earlier run cut by a power failure: never a lab's
        need = sum(s.size(p) for s, p, _, _ in self.files)
        for where in (images, labs):
            if shutil.disk_usage(where).free < need + (10 << 30):
                raise Refused(f"{need >> 30} GB to copy and not enough free space at {where} (10 GB stay free)")
        sources = sorted({s.host(p) for s, p, _, _ in self.files} | {self.images.host(p) for key in self.sets for p, _ in key})
        marks = lambda: [(st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns) for st in map(os.stat, sources)]

        def idle():
            busy = held(sources)
            if busy:
                raise Refused(f"{next(iter(busy))} is in use: stop the project's devices in GNS3 first")
        made, tmp = [], None
        try:
            idle()
            before = marks()
            for path in sorted({p for key in self.sets for p, _ in key} & set(self.md5)):
                say(f"check {self.images.host(path)}")
                with self.images.open(path) as f:
                    if _md5(f).hexdigest() != self.md5[path]:
                        raise Refused(f"{self.images.host(path)} is not the image the project was made with (its checksum differs)")
            for (kind, path), md5 in sorted(self.kind_md5.items()):
                say(f"check {self.kinds[kind].host(path)}")
                with self.kinds[kind].open(path) as f:
                    if _md5(f).hexdigest() != md5:
                        raise Refused(f"{self.kinds[kind].host(path)} is not the image the project was made with (its checksum differs)")
            for d in (part, pics):
                os.mkdir(d)
            for s, p, dest, base in self.files:
                say(f"copy {s.host(p)}")
                at = os.path.join(pics, os.path.relpath(dest, images)) if s is self.images or s in self.kinds.values() else dest
                if _write(s, p, at) != _sha(at):          # read back: an image no device disk lies on is compared nowhere else
                    raise Refused(f"the copy of {s.host(p)} does not read back the same")
                if base:
                    rc, out = self.run(["qemu-img", "rebase", "-u", "-f", "qcow2", "-b", base, "-F", "qcow2" if base.endswith(".qcow2") else "raw", at])
                    if rc != 0:
                        raise Refused(f"{at} could not be pointed at {base}: {(out or '').strip()[-200:]}")
            for rel in staged(pics):                   # an image folder (QEMU) or file (IOL, Dynamips): each takes its name whole
                os.makedirs(os.path.dirname(os.path.join(images, rel)), exist_ok=True)
                onewriter.rename_new(os.path.join(pics, rel), os.path.join(images, rel))
                made.append(os.path.join(images, rel))
            for s, p, dest, base in self.files:
                if base:
                    say(f"compare {s.host(p)}")
                    rc, out = self.run(["qemu-img", "compare", "-q", self.original(s, p, base), dest])
                    if rc != 0:
                        raise Refused(f"the copy of {s.host(p)} is not proven the same disk: {(out or '').strip()[-200:]}")
            idle()
            if marks() != before:
                raise Refused("a disk or image changed while it was copied: stop the project's devices in GNS3 and run it again")
            for d in sorted((os.path.join(pics, x) for x in ("qemu", "iol/bin", "iol", "dynamips")), reverse=True):
                with contextlib.suppress(FileNotFoundError):
                    os.rmdir(d)
            os.rmdir(pics)
            os.utime(part)                            # a fresh folder: the host agent leaves it until the server has listed the lab
            onewriter.rename_new(part, ready)
            made.append(ready)
            title = re.sub(r"\.\.+", ".", re.sub(r"[^A-Za-z0-9_ .+-]+", "_", name or self.title)).strip(" .")[:60] or "GNS3 project"
            for i in range(1, 1000):
                self.root.set("name", title if i == 1 else f"{title}-{i}")
                dst = os.path.join(lab_files, self.root.get("name") + labpath.END)
                tmp = os.path.join(lab_files, f".gns3-{uuid.uuid4().hex}.tmp")
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(labstore.text(ET.ElementTree(self.root)))
                    f.flush()
                    os.fsync(f.fileno())
                os.chmod(tmp, 0o644)
                with contextlib.suppress(FileExistsError):
                    onewriter.publish(tmp, dst, True)     # last: from here the lab is there, with its disks
                    return dst
            raise Refused("no free name for the lab")
        except BaseException:
            failing()
            if tmp:
                with contextlib.suppress(OSError):
                    os.remove(tmp)
                if _lab_id(dst) == lab_id:                # stopped right after it was published: it is there, whole
                    return dst
            for d in [part, pics, *made]:                 # only names this run made
                if os.path.isdir(d) and not os.path.islink(d):
                    shutil.rmtree(d, ignore_errors=True)
                else:
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(d)
            raise

    def fetch_images(self, say):
        """The containers' images into twinax's own store, by name (registry.py), once the lab is there: a fetch that fails or
        is stopped leaves the lab whole, and the image is named. A stop (Refused) goes on up."""
        if not self.pulls:
            return
        import registry
        failed = (registry.RegistryError, OSError, ValueError)   # a registry that is down, a name it does not have, a bad table
        try:
            store = self.store or registry.Store()
            have = set()
            for x in store.images():
                with contextlib.suppress(*failed):
                    have.add(registry.parse(x)["name"])
        except failed as e:
            self.notes.append(f"twinax's image store could not be read ({str(e)[:160]}): add {', '.join(sorted(self.pulls))} in Images")
            return
        for image in sorted(self.pulls):
            if registry.parse(image)["name"] in have:
                continue
            say(f"fetch {image}")
            try:
                store.pull(image, say)
            except Refused:
                raise
            except Exception as e:                    # anything a registry or a cut download raises: the lab is there already
                self.notes.append(f"the image {image} could not be fetched ({str(e)[:160]}): add it in Images before starting its devices")


# -------------------------------------------------------------------- a portable project, a GNS3 server
# GNS3's own devices: always "started" while their project is open, and they keep nothing that an export could catch mid-write
BUILTIN = ("ethernet_switch", "ethernet_hub", "frame_relay_switch", "atm_switch", "cloud", "nat")
ZIP_KINDS = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA}
STAGE = ".gns3-in-"


def unpack(archive, into, run=tool, say=print):
    """A GNS3 portable project (.gns3project, .gns3p: a zip GNS3 makes) as `into`/project, its images in `into`/images/QEMU,
    IOU and IOS (a remote server's come in lower case). -> (project folder, QEMU image folder). Hostile input: no member
    leaves `into`, none is a link or a special file, none is written twice, and what it says it holds must fit with 10 GB
    to spare before a byte is written. Each device's own layer is pointed at its unpacked image (GNS3 leaves the path the
    image had on its own machine; only the name is kept)."""
    try:
        z = zipfile.ZipFile(archive)
    except (OSError, NotImplementedError, *DAMAGED) as e:
        raise Refused(f"{os.path.basename(archive)} is not a GNS3 portable project ({e})")
    with z:
        infos = z.infolist()
        if len(infos) > MAX_MEMBERS:
            raise Refused(f"{os.path.basename(archive)} holds {len(infos)} files: not a GNS3 project")
        todo, seen, total = [], set(), 0
        for i in infos:
            parts = i.filename.replace("\\", "/").split("/")
            if i.filename.startswith(("/", "\\")) or ".." in parts or ":" in parts[0]:
                raise Refused(f"{os.path.basename(archive)} names a file outside itself ({i.filename[:120]!r}): nothing was brought")
            parts = [x for x in parts if x not in ("", ".")]
            mode = i.external_attr >> 16
            if i.is_dir() or not parts:
                continue
            if stat.S_IFMT(mode) not in (0, stat.S_IFREG):
                raise Refused(f"{os.path.basename(archive)} holds a link or a special file ({i.filename[:120]}): nothing was brought")
            if i.flag_bits & 0x1:
                raise Refused(f"{os.path.basename(archive)} is encrypted")
            if i.compress_type not in ZIP_KINDS:
                raise Refused(f"{os.path.basename(archive)} is compressed in a way this machine cannot read (method {i.compress_type}): "
                              "export it again from GNS3 with compression \"none\" or \"zip\"")
            if parts[0] == "images":
                kind = ARCHIVE_DIRS.get(parts[1].lower()) if len(parts) == 3 else None
                if not kind or not IMAGE_OK.fullmatch(parts[2]):
                    raise Refused(f"{os.path.basename(archive)} holds an image GNS3 does not make ({i.filename[:120]}): nothing was brought")
                dest = os.path.join(into, "images", kind, parts[2])
            else:
                dest = os.path.join(into, "project", *parts)
            if dest in seen:
                raise Refused(f"{os.path.basename(archive)} holds {i.filename[:120]} twice: nothing was brought")
            seen.add(dest)
            todo.append((i, dest))
            total += i.file_size
        if not any(d == os.path.join(into, "project", "project.gns3") for _, d in todo):
            raise Refused(f"{os.path.basename(archive)} has no project.gns3: not a GNS3 portable project")
        if shutil.disk_usage(into).free < total + (10 << 30):
            raise Refused(f"{os.path.basename(archive)} unpacks to {total >> 30} GB: not enough free space beside twinax's images (10 GB stay free)")
        for i, dest in todo:
            say(f"unpack {i.filename}")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            try:
                with z.open(i) as r, open(dest, "xb") as w:     # zipfile stops at the size it said and checks the CRC
                    for b in iter(lambda: r.read(1 << 20), b""):
                        if b.count(0) == len(b):
                            w.seek(len(b), 1)         # holes stay holes: an empty disk is mostly zeros
                        else:
                            w.write(b)
                    w.truncate()
            except DAMAGED as e:
                raise Refused(f"{os.path.basename(archive)} is damaged at {i.filename[:120]} ({e}): export it again")
            os.chmod(dest, ((i.external_attr >> 16) & 0o755) or 0o644)  # its own mode: a volume's script stays runnable; never set-id
    for d in ("QEMU", "IOU", "IOS"):
        os.makedirs(os.path.join(into, "images", d), exist_ok=True)
    project, pics = os.path.join(into, "project"), os.path.join(into, "images", "QEMU")
    src = Source(project)
    for disk in (p for p in src.walk("/project-files/qemu") if re.fullmatch(r"/project-files/qemu/[^/]+/hd[a-d]_disk\.qcow2", p)) \
            if src.isdir("/project-files/qemu") else []:
        info = qcow2_info(src, disk) or {}
        if foreign(info):                             # never opened by qemu-img below: its data file could be any file here
            raise Refused(f"{disk[1:]} keeps its data in another file, or uses a qcow2 feature twinax does not read: nothing was brought")
        was = str(info.get("backing") or "")
        base = os.path.join(pics, os.path.basename(was.replace("\\", "/")))
        if was and IMAGE_OK.fullmatch(os.path.basename(base)) and os.path.isfile(base):
            head = qcow2_info(Source(pics), "/" + os.path.basename(base))      # by its header: qemu-img never opens a hostile one
            if foreign(head):
                raise Refused(f"images/QEMU/{os.path.basename(base)} keeps its data in another file, or uses a qcow2 feature twinax "
                              "does not read: nothing was brought")
            fmt = "qcow2" if head else "raw"
            rc, out = run(["qemu-img", "rebase", "-u", "-f", "qcow2", "-b", base, "-F", fmt, src.host(disk)])
            if rc != 0:
                raise Refused(f"{disk} could not be pointed at its image: {(out or '').strip()[-200:]}")
    return project, pics


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):              # a sign-in is never carried to another address: a redirect is an answer
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class Server:
    """A GNS3 server (2.2: /v2, HTTP basic sign-in when it has one; 3.x: /v3, a token from a user name and password), only
    read: its projects, and a project's portable export with every image (GNS3 itself gathers the files of the remote
    servers the project uses). The password is never printed."""

    def __init__(self, url, user=None, password=None, opener=None):
        try:
            u = urllib.parse.urlsplit(str(url))
        except ValueError:                            # a bad [address]: the address itself is not repeated (it may hold a password)
            raise Refused("a GNS3 server's address is http://HOST:PORT (3080 by default)")
        if "@" in u.netloc:                          # said before anything shows the address: a password in it never is
            raise Refused("Give the user name and the password in their own fields, not in the address (from a terminal: --user).")
        try:
            port = u.port
        except ValueError:
            port = -1
        if u.scheme not in ("http", "https") or not u.hostname or port == -1:
            raise Refused(f"{url}: a GNS3 server's address is http://HOST:PORT (3080 by default)")
        host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
        self.base, self.headers = f"{u.scheme}://{host}" + (f":{port}" if port else ""), {}
        self.where = f"{host}:{port or (443 if u.scheme == 'https' else 80)}"
        self.open = opener or (lambda req, timeout: _OPENER.open(req, timeout=timeout))
        v3 = self.call("GET", "/v3/version", quiet=True, timeout=10)
        if isinstance(v3, dict) and v3.get("version"):
            self.api, self.version = "v3", str(v3["version"])
            if user:
                tok = self.call("POST", "/v3/access/users/authenticate", {"username": user, "password": password or ""})
                self.headers["Authorization"] = "Bearer " + str(as_dict(tok).get("access_token") or "")
        else:
            if user:
                self.headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{password or ''}".encode()).decode()
            v2 = self.call("GET", "/v2/version", timeout=10)
            if not isinstance(v2, dict) or not v2.get("version"):
                raise Refused(f"{self.base} is not a GNS3 server")
            if re.match(r"[01]\.|2\.[01]\.", str(v2["version"])):
                raise Refused(f"This GNS3 server is too old ({v2['version']}): 2.2 or newer is needed.")
            self.api, self.version = "v2", str(v2["version"])

    def call(self, method, path, body=None, quiet=False, timeout=30):
        req = urllib.request.Request(self.base + path, method=method, headers={**self.headers, "Content-Type": "application/json"},
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.open(req, timeout) as r:
                return json.loads(r.read(1 << 24) or b"null")
        except urllib.error.HTTPError as e:
            if quiet:
                return None
            if e.code in (401, 403):
                raise Refused("The GNS3 server refused the user name or password.")
            raise Refused(f"{self.base}{path}: the GNS3 server answered {e.code} {self._said(e)}")
        except (OSError, ValueError, http.client.HTTPException) as e:
            if quiet and not isinstance(e, OSError):    # a server that says nothing at all is not asked a second time
                return None
            raise Refused(self._silent(e, timeout))

    def _silent(self, e, timeout):
        """Why nobody answered, as one sentence a person can act on (look list 22: it said "urlopen error [Errno 111]")."""
        why = getattr(e, "reason", e)
        if isinstance(why, ConnectionRefusedError):
            return f"Nothing answers at {self.where}. Check that the GNS3 server is running and listens on that port."
        if isinstance(why, socket.gaierror):
            return f"No machine is called {self.where.rsplit(':', 1)[0]}."
        if isinstance(why, TimeoutError):
            return f"{self.where} did not answer in {timeout} s. Check the address."
        return f"No GNS3 server answered at {self.where}. Check the address."

    @staticmethod
    def _said(e):
        try:
            return str(as_dict(json.loads(e.read(4096))).get("message") or "")[:200]
        except (OSError, ValueError):
            return ""

    def projects(self):
        return [{"name": str(scalar(p.get("name"))), "id": str(scalar(p.get("project_id"))), "status": str(scalar(p.get("status")) or "")}
                for p in map(as_dict, as_list(self.call("GET", f"/{self.api}/projects")))]

    def pick(self, word):
        got = [p for p in self.projects() if word in (p["id"], p["name"])]
        if len(got) != 1:
            raise Refused(f"{self.base} has {len(got) or 'no'} project{'s' if len(got) != 1 else ''} named {word!r}"
                          + (": give its id" if got else ""))
        p = got[0]
        if self.api == "v2" and p["status"] == "opened":    # 3.x refuses a running project's export itself
            nodes = as_list(self.call("GET", f"/v2/projects/{p['id']}/nodes"))
            on = [str(scalar(as_dict(n).get("name"))) for n in nodes if str(scalar(as_dict(n).get("status"))) in ("started", "suspended")
                  and str(scalar(as_dict(n).get("node_type"))) not in BUILTIN]
            if on:
                raise Refused(f"{', '.join(on[:5])} {'is' if len(on) == 1 else 'are'} running in GNS3: stop the project's devices first")
        return p

    def export(self, pid, dest, say=print, room=shutil.disk_usage, closed=False):
        yes = "true" if self.api == "v3" else "yes"
        q = urllib.parse.urlencode({"include_images": yes, "include_snapshots": "false" if yes == "true" else "no",
                                    "reset_mac_addresses": "false" if yes == "true" else "no", "compression": "none"})
        req = urllib.request.Request(f"{self.base}/{self.api}/projects/{urllib.parse.quote(pid)}/export?{q}", headers=self.headers)
        got, shown, checked = 0, 0, -1

        def full():                                   # its size is not said beforehand (chunked): looked at as it comes
            if room(os.path.dirname(dest)).free < 10 << 30:
                raise Refused(f"the export reached {got >> 20} MB and less than 10 GB stay free beside twinax's images: nothing was brought")
        try:
            with self.open(req, 6 * 3600) as r, open(dest, "xb") as w:
                for b in iter(lambda: r.read(1 << 20), b""):
                    if got - checked >= 256 << 20 or checked < 0:
                        full()
                        checked = got
                    w.write(b)
                    got += len(b)
                    if got - shown >= 1 << 30:
                        say(f"fetched {got >> 30} GB")
                        shown = got
        except urllib.error.HTTPError as e:
            # GNS3 2.2 fails (500) on the images of a closed project's devices on another GNS3 server (export_project.py
            # _export_remote_images reads the closed project's computes as objects); an open project is exported whole
            hint = ": open the project in GNS3 (its devices may stay stopped) and run this again; GNS3 2.2 cannot export the images " \
                   "of a closed project that uses another GNS3 server" if self.api == "v2" and closed and e.code >= 500 else ""
            raise Refused(f"the GNS3 server did not export the project: {e.code} {self._said(e)[:120]}{hint}")
        except (OSError, http.client.HTTPException) as e:
            raise Refused(f"the export from the GNS3 server was cut ({e}): run it again")
        say(f"fetched {got >> 20} MB")
        return dest


def staged(pics):
    """The names, under the staging folder, of what an import made there: each QEMU image's folder, each IOL or Dynamips file."""
    out = [os.path.join("qemu", d) for d in sorted(os.listdir(os.path.join(pics, "qemu")))] if os.path.isdir(os.path.join(pics, "qemu")) else []
    for d in OWN_DIR.values():
        if os.path.isdir(os.path.join(pics, d)):
            out += [os.path.join(d, f) for f in sorted(os.listdir(os.path.join(pics, d)))]
    return out


def same_file(dest, src, path):
    """Is the file at `dest` byte for byte the source's (an earlier import's copy of the same image)?"""
    return os.path.getsize(dest) == src.size(path) and _sha(dest) == src.sha256(path)


def _lab_id(path):
    try:
        return labstore.id_of(path)
    except OSError:
        return None


def _listed():
    """The labs the server told its machines of (cluster.Controller._save_labs)."""
    import core
    try:
        with open(os.path.join(core.DATA, "cluster", "labs-seen.json")) as f:
            return as_list(as_dict(json.load(f)).get("ids"))
    except (OSError, ValueError):
        return []


def settle(folder, listed, sleep=time.sleep, tries=120):
    """The host agent deletes the folder of a lab the server does not list for two minutes: the folder is kept fresh until the
    running server has had the lab in its list for 30 s. -> True, or False when that did not come."""
    up = 0
    for _ in range(tries):
        try:
            os.utime(folder)
        except FileNotFoundError:
            return False                              # its disks are gone: never said to be imported, whatever the server lists
        up = up + 1 if listed() else 0
        if up > 6:
            return True
        sleep(5)
    return False


# -------------------------------------------------------------------- drawings
def drawing(d):
    """A GNS3 drawing (one SVG element) as the box, text or line the lab stores; None when it shows nothing."""
    raw = str(scalar(d.get("svg")) or "")
    if "<!" in raw:                                    # no entity or doctype is ever expanded
        return None
    try:
        svg = ET.fromstring(raw)
    except ET.ParseError:
        return None
    el = next((e for e in svg if e.tag.split("}")[-1] in ("text", "rect", "ellipse", "line")), None)
    if el is None:
        return None
    tag, g = el.tag.split("}")[-1], el.get
    w, h = _f(svg.get("width"), 100.0), _f(svg.get("height"), 100.0)
    rot = _f(d.get("rotation"))
    out = {"z": 1000 + max(-900, min(900, int(_f(d.get("z"))))), "rotation": rot}
    color = lambda v: v if COLOR.fullmatch(str(v or "")) else ""
    if tag == "text":
        text = "".join(el.itertext())
        if not text.strip():
            return None
        size = max(8, round(min(_f(g("font-size"), 10.0), 1000.0) * 4 / 3))   # 1e308 * 4/3 is no size (E3-14)
        lines = text.split("\n")
        w, h = max(len(x) for x in lines) * size * 0.68 + 8, len(lines) * size * 1.4
        out.update(type="text", text=text, size=size, color=color(g("fill")), bold="bold" in str(g("font-weight")),
                   italic="italic" in str(g("font-style")))
    else:
        w, h = w * SCALE, h * SCALE
        stroke, sw = color(g("stroke")), _f(g("stroke-width"), 0.0)
        fill, op = color(g("fill")), _f(g("fill-opacity"), 1.0)
        dash = f' stroke-dasharray="{g("stroke-dasharray")}"' if re.fullmatch(r"[0-9., ]{1,40}", str(g("stroke-dasharray") or "")) else ""
        line = f'stroke="{stroke}" stroke-width="{sw:g}"{dash}' if stroke and sw else 'stroke="none"'
        if not (stroke and sw) and (tag == "line" or not fill or not op):
            return None
        paint = f'fill="{fill}" fill-opacity="{op:g}"' if fill and op else 'fill="none"'
        if tag == "line":
            x1, y1, x2, y2 = (_f(g(k)) * SCALE for k in ("x1", "y1", "x2", "y2"))
            body = f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" {line} stroke-linecap="round"></line>'
        elif tag == "rect":
            body = f'<rect x="{sw / 2:g}" y="{sw / 2:g}" width="{max(1, w - sw):.1f}" height="{max(1, h - sw):.1f}" rx="{_f(g("rx")):g}" {line} {paint}></rect>'
        else:
            body = f'<ellipse cx="{w / 2:.1f}" cy="{h / 2:.1f}" rx="{max(1, (w - sw) / 2):.1f}" ry="{max(1, (h - sw) / 2):.1f}" {line} {paint}></ellipse>'
        out.update(type="circle" if tag == "ellipse" else "square", body=body)
    # GNS3 turns a drawing about its corner, the lab about its middle
    r = math.radians(rot)
    cx = _f(d.get("x")) * SCALE + w / 2 * math.cos(r) - h / 2 * math.sin(r)
    cy = _f(d.get("y")) * SCALE + w / 2 * math.sin(r) + h / 2 * math.cos(r)
    return {**out, "left": cx - w / 2, "top": cy - h / 2, "width": w, "height": h}


def stored(i, b, dx, dy):
    """The HTML the app reads back (app/src/lib/texts.js, writeItem)."""
    style = (f"position:absolute;top:{round(b['top'] + dy)}px;left:{round(b['left'] + dx)}px;width:{round(b['width'])}px;"
             f"height:{round(b['height'])}px;z-index:{b['z']}" + (f";transform:rotate({b['rotation']:g}deg)" if b["rotation"] else ""))
    if b["type"] == "text":
        css = ";".join(x for x in (f"color:{b['color']}" if b["color"] else "", f"font-size:{b['size']}px", "font-weight:700" if b["bold"] else "",
                                   "font-style:italic" if b["italic"] else "", "text-align:left", "margin:0") if x)
        body = html.escape(b["text"], quote=False).replace("\n", "<br>")
        return (f'<div id="customText{i}" class="customShape customText context-menu" data-path="{i}" style="{style}">'
                f'<p align="left" style="{css}">{body}</p></div>')
    return (f'<div id="customShape{i}" class="customShape context-menu" data-path="{i}" style="{style}">'
            f'<svg width="{round(b["width"])}" height="{round(b["height"])}">{b["body"]}</svg></div>')


# -------------------------------------------------------------------- twinax's own devices
def _template(name):
    import devdefs
    try:
        with open("/proc/cpuinfo") as f:
            vendor = (re.search(r"vendor_id\s*:\s*(\S+)", f.read()) or [None, ""])[1]
        return devdefs.get(name, vendor)
    except (OSError, ValueError):
        return None


def _ports(a):
    """{interface id: name} of a device as the lab will have it."""
    import l6f_switches
    from eveapi import ifnames
    if a["type"] in l6f_switches.TYPES:
        return l6f_switches.iface_names(a)
    if a["type"] in ("iol", "dynamips", "docker"):
        return {**ifnames.ethernets(a), **ifnames.serials(a)}
    import eveapi                                      # the QEMU devices' names are by their definition, as the canvas shows them
    return ifnames.ethernets(a, eveapi.default().definition(str(a.get("template") or "")))


def _serials(a):
    """The interface ids of a device's serial (and ATM, POS) ports: a cable between two of them is a serial cable."""
    from eveapi import ifnames
    return set(ifnames.serials(a)) if a["type"] in ("iol", "dynamips", "frswitch", "atmswitch") else set()


def port_of(typ, adapter, port):
    """twinax's interface id of GNS3's (adapter, port) on a device of this type."""
    if typ in SWITCHES:
        return port
    if typ == "iol":                                   # a group of four is an adapter (eveapi/ifnames: e<group>/<port>)
        return adapter + 16 * port if 0 <= port < 4 and 0 <= adapter < 16 else -1
    if typ == "dynamips":
        return dynamips_iface(adapter, port) if adapter >= 0 and port >= 0 else -1
    return adapter


def password(env=os.environ, stdin=sys.stdin):
    """A GNS3 server's password: GNS3_PASSWORD, else asked on the terminal, else the first line of stdin (never argv)."""
    if env.get("GNS3_PASSWORD") is not None:
        return env["GNS3_PASSWORD"]
    if stdin.isatty():
        return getpass.getpass("GNS3 password: ")
    return stdin.readline().rstrip("\n")


def unimport(images, labs):
    """A cut bring's half-made folders (.import-*). Only with the import lock held: a bring holds it while it makes them."""
    for old in glob.glob(os.path.join(glob.escape(images), ".import-*")) + glob.glob(os.path.join(glob.escape(labs), ".import-*")):
        shutil.rmtree(old)


def leftovers(images, labs):
    """What a run killed outright (a service restart, SIGKILL) left: its staging, and its half-made folders when no import
    runs now. A running import keeps all of its own (its locks are held)."""
    unstage(images)
    if os.path.isdir(labs):
        with open(os.path.join(labs, ".import.lock"), "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            unimport(images, labs)


def stage(images, now=time.time):
    """-> (a folder of this run's own beside twinax's images (same disk: the copy into place is local), its lock: held while
    the file is open). Ones a cut run left go first (unstage). backup.staging and offsite.STAGING leave them out."""
    unstage(images, now)
    d = os.path.join(images, STAGE + uuid.uuid4().hex)
    os.mkdir(d, 0o700)
    lock = open(os.path.join(d, ".lock"), "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    return d, lock


def unstage(images, now=time.time):
    """Staging folders a cut run left: those whose lock nobody holds, and one with no lock yet only when it is six hours
    old (a run between its mkdir and its lock)."""
    os.makedirs(images, exist_ok=True)
    for old in glob.glob(os.path.join(glob.escape(images), STAGE + "*")):
        with contextlib.suppress(OSError):        # BlockingIOError: a run still holds it
            try:
                fd = os.open(os.path.join(old, ".lock"), os.O_RDONLY)
            except FileNotFoundError:
                if now() - os.stat(old).st_mtime > 6 * 3600:
                    shutil.rmtree(old)
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if now() - os.stat(old).st_mtime < 60:    # its run may be between creating the lock and taking it
                    continue
                shutil.rmtree(old)
            finally:
                os.close(fd)


def main(argv):
    import imagepaths
    opts, names, rest, i = {}, {}, [], 0
    while i < len(argv):
        if argv[i] in ("--images", "--name", "--as", "--server", "--user", "--project") and i + 1 < len(argv):
            if argv[i] == "--as":
                f, _, t = argv[i + 1].partition("=")
                names[f] = t
            else:
                opts[argv[i]] = argv[i + 1]
            i += 1
        elif argv[i] == "--do":
            opts["--do"] = True
        else:
            rest.append(argv[i])
        i += 1
    if len(rest) != (0 if "--server" in opts else 1) or rest[:1] and rest[0].startswith("-"):
        sys.exit("usage: python3 -m movein.gns3lab <project folder | file.gns3project | topology.clab.yml> [--images DIR] [--as FILE=TEMPLATE ...] [--name NAME] [--do]\n"
                 "       python3 -m movein.gns3lab --server http://HOST:3080 [--user NAME] [--project NAME|ID] [same options]")
    say = lambda t: print(t, file=sys.stderr, flush=True)
    def on_stop(do):
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(sig, do)

    def stopped(*_):                                  # an ssh that drops, a kill: what was made is taken away, undisturbed
        on_stop(signal.SIG_IGN)
        raise Refused("it was stopped")
    on_stop(stopped)
    active = lambda: tool(["systemctl", "is-active", "--quiet", "twinax"])[0] == 0
    made, labs = None, imagepaths.AGENT_LABS
    try:
        with contextlib.ExitStack() as held:
            if opts.get("--do"):
                if not active():
                    raise Refused("the twinax service is not running: start it first")
                os.makedirs(labs, exist_ok=True)
                lock = held.enter_context(open(os.path.join(labs, ".import.lock"), "w"))
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise Refused("another import is running")
            folder, images = (rest or [None])[0], opts.get("--images")
            if "--server" in opts:
                srv = Server(opts["--server"], opts.get("--user"), password() if opts.get("--user") else None)
                if "--project" not in opts:
                    print(json.dumps({"server": f"GNS3 {srv.version}", "projects": srv.projects(),
                                      "next": "add --project NAME to list one project's devices, then --do to bring it"}, indent=1))
                    return 0
                chosen = srv.pick(opts["--project"])
                where, lock = stage(imagepaths.IMAGES_ROOT)
                held.enter_context(lock)
                held.callback(shutil.rmtree, where, True)
                # shortcut: a list without --do fetches the whole export and drops it; the app keeps it between list and bring
                folder = srv.export(chosen["id"], os.path.join(where, "export.zip"), say, closed=chosen["status"] != "opened")
            elif os.path.isfile(folder) and zipfile.is_zipfile(folder):
                where, lock = stage(imagepaths.IMAGES_ROOT)
                held.enter_context(lock)
                held.callback(shutil.rmtree, where, True)
            else:
                where = None
            if where:
                archive = folder
                folder, images = unpack(archive, where, say=say)
                if archive.startswith(where):
                    os.remove(archive)                # its room is needed for the copy into place
            from .clab import Topology, topology_file
            p = (Topology if not where and topology_file(folder) else Project)(folder, images, names)   # a containerlab topology
            p.build()
            files = p.plan(imagepaths.IMAGES_ROOT, labs)
            stays = p.left()                          # read while an unpacked archive is still there
            gigabytes = round(sum(s.size(f) for s, f, _, _ in files) / (1 << 30), 1)
            if opts.get("--do"):
                made = p.bring(imagepaths.IMAGES_ROOT, labs, "/var/lib/twinax/labs", opts.get("--name"), say=say,   # core.LABS
                               failing=lambda: on_stop(signal.SIG_IGN))
    except (Refused, OSError) as e:
        sys.exit(f"not imported: {e}")
    except (ValueError, RecursionError, OverflowError) as e:   # a damaged project file: said, never a traceback (E3-14)
        sys.exit(f"not imported: the project file is damaged ({type(e).__name__}: {str(e)[:120]})")
    on_stop(signal.SIG_IGN if made else signal.SIG_DFL)
    folder = os.path.join(labs, p.root.get("id"))
    settled = not made or settle(folder, lambda: active() and p.root.get("id") in _listed())
    if not settled:
        p.notes.insert(0, "THE TWINAX SERVICE DOES NOT LIST THE LAB: restart it now, and do not delete the project before the lab's devices have started"
                       if os.path.isdir(folder) else "THE LAB'S DISKS ARE GONE: do not delete the project; delete the lab and import it again")
    elif made and p.pulls:                            # the lab is there and listed: a fetch that fails or is stopped never undoes it
        try:
            on_stop(stopped)
            p.fetch_images(say)
            on_stop(signal.SIG_IGN)
        except Refused:
            on_stop(signal.SIG_IGN)
            p.notes.append(f"the fetch of {', '.join(sorted(p.pulls))} was stopped: add them in Images before starting their devices")
    print(json.dumps({"lab": made or f"{p.title} (listed only: add --do to import)", "id": p.root.get("id"),
                      "devices": [f"{a['name']}: {a['template']} {a['image']}".strip() for a, _, _, _ in p.nodes.values()],
                      "networks": [f"{e.get('name')}: {e.get('type')}" for e in p.root.iter("network") if e.get("visibility") == "1"],
                      "cables": sum(1 for e in p.root.iter("network") if e.get("visibility") == "0")
                      + sum(1 for e in p.root.iter("interface") if e.get("type") == "serial") // 2,
                      "drawings": sum(1 for _ in p.root.iter("textobject")), "images_to_fetch": sorted(p.pulls),
                      "gigabytes": gigabytes, "notes": p.notes,
                      "stays_in_the_project": stays}, indent=1))
    return 0 if settled else 1


if __name__ == "__main__":
    sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agent")]
    # the module by its name, never this __main__ copy: movein.clab subclasses its Project, and one Refused must be raised
    # and caught everywhere (a stop raised as __main__.Refused was read as a failed fetch, not a stop)
    from movein import gns3lab
    sys.exit(gns3lab.main(sys.argv[1:]))

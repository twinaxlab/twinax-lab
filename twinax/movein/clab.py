"""Move to twinax from containerlab (2026-12-11): a topology file (`*.clab.yml`, containerlab.dev/manual/topo-def-file, read
from its public docs) becomes a lab through the GNS3 importer's own path (copy, checks, publish, image fetch: gns3lab.Project).

- A node takes its properties from defaults, then its kind, then its group, then its own (containerlab's order).
- `linux` nodes are twinax containers (the image fetched into twinax's store by name, as a GNS3 Docker node's). `ceos` nodes
  are twinax's cEOS type (devtypes/ceos.json: containerlab's own start command and environment); their startup-config is the
  lab's startup config of the device; their image is Arista's, never fetched. A VM kind (vrnetlab: cisco_iol, cisco_vios,
  arista_veos, ...) is twinax's device of that type (the export's table, common.CLAB, the other way round), with the image of
  that type here whose name ends in the topology's tag, else the newest one, else none and said; its startup-config comes.
  Kinds twinax has no device for (SR Linux, ...) are left out and named: never brought half-working.
- `bridge` / `ovs-bridge` nodes are networks of the lab. `macvlan:<card>` is a cloud on that card when this machine has it.
  Every container's eth0 is on one NAT network (containerlab's management network: reaches the outside, and each other).
- Interface ethN is twinax's port N, the ports a device keeps for itself not counted (XRv 9000, FTDv, vJunosEvolved); any other name takes the next free port, named in the notes.
- Bind mounts of files beside the topology are the container's own layer at their place inside it; others are named.
  A topology file that is not named *.clab.yml (one sent alone, from the browser) brings no file of its folder.
"""
import base64, json, math, os, re, uuid
import xml.etree.ElementTree as ET

from .common import CLAB, INTERNAL, Source, as_dict, as_list, load_yaml, natural_key, scalar
from .netlab import port_key
from .gns3lab import MAX_CARDS, Project, Refused, _f, _name, _ports, _serials, _template, card_kind, tool

NAMED = re.compile(r".+\.clab\.ya?ml$")
BRIDGES = ("bridge", "ovs-bridge")
CONTAINERS = ("linux", "ceos")
CEOS_ICON = "Switch-2D-L2-Arista-S.svg"
SPECIAL = ("host", "mgmt-net", "macvlan")
ETH = re.compile(r"eth(\d{1,3})")
# brought as they are, or said elsewhere: every other key a node has is named in the notes
TAKEN = {"kind", "image", "group", "binds", "memory", "cpu", "labels", "network-mode", "startup-config"}
# containerlab's first names of its VM kinds, which it still takes beside the new ones (Duet E-116)
KIND_NAMES = {"vr-csr": "cisco_csr1000v", "vr-c8000v": "cisco_c8000v", "vr-cat9kv": "cisco_cat9kv", "vr-n9kv": "cisco_n9kv",
              "vr-xrv": "cisco_xrv", "vr-xrv9k": "cisco_xrv9k", "vr-ftdv": "cisco_ftdv", "vr-veos": "arista_veos",
              "vr-vsrx": "juniper_vsrx", "vr-vjunosswitch": "juniper_vjunosswitch", "vr-ros": "mikrotik_ros",
              "vr-pan": "paloalto_panos", "vr-aoscx": "aruba_aoscx"}
VM_TAKEN = {"kind", "image", "group", "labels", "startup-config", "type"}       # a VM's: its `type` says an IOL is the L2 one
UPLOADED = ".twinax-upload-movein-"    # movein_routes.UPLOAD: the folder a topology sent from the browser waits in
MAX_CPU = 64                         # a container's CPU quota; a topology asking more gets this, said
LINK_KEYS = {"type", "endpoints", "endpoint", "host-interface"}
TOP_KEYS = {"nodes", "links", "kinds", "defaults", "groups"}
UNITS = {"": 1 / (1 << 20), "b": 1 / (1 << 20), "k": 1 / 1024, "kb": 1 / 1024, "m": 1, "mb": 1, "g": 1024, "gb": 1024}


ENV = re.compile(r"\$\{([A-Za-z_]\w*)(?::?[-=]([^{}]*))?\}")


def env_defaults(text):
    """-> (the text with each ${NAME:=value} as its value, the names that have none). containerlab fills these from the
    shell it is started in; here only the file's own defaults are known (Duet E-106)."""
    unset = set()

    def value(m):
        if m[2] is None:
            unset.add(m[1])
            return m[0]
        return m[2]
    lines = []
    for line in text.split("\n"):
        while not line.lstrip().startswith("#"):              # a default may hold another variable
            new = ENV.sub(value, line)
            if new == line:
                break
            line = new
        lines.append(line)
    return "\n".join(lines), sorted(unset)


def topology_file(path):
    """The containerlab topology `path` is (a file) or holds (a folder with one *.clab.yml and no GNS3 project), else None."""
    if os.path.isdir(path):
        names = os.listdir(path)
        found = [n for n in names if NAMED.fullmatch(n)]
        return os.path.join(path, found[0]) if len(found) == 1 and not any(n.endswith(".gns3") for n in names) else None
    if not os.path.isfile(path):
        return None
    if NAMED.fullmatch(os.path.basename(path)):
        return path
    try:                                                # one sent alone keeps no name: its first megabyte says what it is
        with open(path, "rb") as f:
            head = f.read(1 << 20)
    except OSError:
        return None
    return path if not head.startswith(b"PK") and re.search(rb"^topology:[ \t]*(#.*)?\r?$", head, re.M) else None


def memory_mb(text):
    """containerlab's memory ("1Gb", "512MB", "2GiB") in MiB, or None."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kmgKMG]?)i?([bB]?)\s*", str(text or ""))
    if not m:
        return None
    return max(1, round(float(m[1]) * UNITS[(m[2] + m[3]).lower()])) if (m[2] + m[3]).lower() in UNITS else None


def vm_types(kind):
    """twinax's device types of containerlab's VM kind, in the export's order ([] when twinax has none)."""
    return [t for t, k in CLAB.items() if k == kind and t != "docker"]


def iface_id(typ, port):
    """twinax's interface id of a device's port counted 0, 1, 2 as containerlab's ethN (moveout.linear the other way round)."""
    return port // 4 + 16 * (port % 4) if typ == "iol" else port


def shown(v):
    """A value of the file as one short line of a note."""
    return (str(scalar(v)) if not isinstance(v, (dict, list)) else json.dumps(v, default=str, ensure_ascii=False))[:500]


class Topology(Project):
    def __init__(self, path, images=None, names=None, template=None, ports=None, card=card_kind, run=tool, serials=None, store=None):
        from labyaml.yamlsub import YamlError, loads
        file = topology_file(path)
        self.installed = None                          # (kind, type) -> the images of that type here, oldest first (on first use)
        if not file:
            raise Refused(f"{path} is not one containerlab topology file")
        # one sent from the browser has no folder of its own: none of its binds can come
        self.alone = os.path.basename(os.path.dirname(os.path.abspath(file))).startswith(UPLOADED)
        self.src = Source(os.path.dirname(os.path.abspath(file)))
        self.project_file = "/" + os.path.basename(file)
        text = self.src.read_text(self.project_file, limit=1 << 20)
        if text is None:
            raise Refused(f"{os.path.basename(file)} cannot be read (or is over 1 MB)")
        text, unset = env_defaults(text)
        try:
            self.topo = loads(text, anchors=True)
        except (YamlError, RecursionError) as e:                # RecursionError: a nesting deeper than Python's stack
            self.topo = load_yaml(text)                         # YAML twinax's own files never use (Duet E-104)
            if self.topo is None:
                raise Refused(f"{os.path.basename(file)} cannot be read: {e}")
        if not isinstance(self.topo, dict) or not isinstance(self.topo.get("topology"), dict):
            raise Refused(f"{os.path.basename(file)} is not a containerlab topology (it has no topology)")
        self.images, self.kinds = None, {}
        self.named, self.card, self.run = dict(names or {}), card, run
        self.template, self.ports, self.serials = template or _template, ports or _ports, serials or _serials
        self.notes, self.sets, self.files = [], {}, []
        self.kind_md5, self.pulls, self.configs, self.store = {}, set(), {}, store
        self.formats, self.md5 = {}, {}
        self.notes += [f"the variable {v} has no value here: write its value into the file, then import it again" for v in unset]
        self.title = str(scalar(self.topo.get("name")) or os.path.basename(file).split(".")[0])
        for k in sorted(set(self.topo) - {"name", "topology"}):
            self.notes.append(f"the topology's {k} was not brought: twinax sets its own (the management network is the lab's NAT)")
        beside = os.path.basename(file) + ".annotations.json"
        if not self.alone and self.src.isfile("/" + beside):
            self.notes.append(f"the drawing in {beside} (the editor's places, texts and groups) was not brought")
        for k in sorted(set(self.topo["topology"]) - TOP_KEYS):
            self.notes.append(f"the topology's {k} was not brought")

    def props(self, n):
        """A node's properties after defaults, its kind and its group (binds of every level, the nearer one winning a place)."""
        t = as_dict(self.topo.get("topology"))
        defaults, group = as_dict(t.get("defaults")), as_dict(as_dict(t.get("groups")).get(str(scalar(n.get("group")) or "")))
        kind = scalar(n.get("kind")) or scalar(group.get("kind")) or scalar(defaults.get("kind"))
        levels = [defaults, as_dict(as_dict(t.get("kinds")).get(str(kind or ""))), group, n]
        out, binds, joined, runs = {}, {}, {"env": {}, "labels": {}}, []
        for level in levels:
            out.update(level)
            for k, all_ in joined.items():                 # containerlab joins these of every level (Duet E-113)
                all_.update(as_dict(level.get(k)))
            runs += [x for x in as_list(level.get("exec")) or [level.get("exec")] if scalar(x)]
            for b in as_list(level.get("binds")):
                parts = str(scalar(b)).split(":")
                binds[parts[1] if len(parts) > 1 else parts[0]] = str(scalar(b))
        out.update({k: v for k, v in (*joined.items(), ("exec", runs)) if v})
        kind = KIND_NAMES.get(str(kind or ""), kind)                  # its second name there
        out["kind"], out["binds"] = "ceos" if kind == "arista_ceos" else kind, list(binds.values())
        return out

    def ends(self, link, label):
        """[(node, interface)] of a link, with ("macvlan" | "host" | "mgmt-net", host interface) for a special end; None: named."""
        link = as_dict(link)
        for k in sorted(set(link) - LINK_KEYS):
            self.notes.append(f"the link {label}: its {k} was not brought: set it in the lab")
        for e in as_list(link.get("endpoints")) + [link.get("endpoint")]:
            for k in sorted(set(as_dict(e)) - {"node", "interface"}):
                self.notes.append(f"the link {label}: its end's {k} was not brought: set it in the lab")
        typ = str(scalar(link.get("type")) or "veth")
        if typ in SPECIAL:
            e = as_dict(link.get("endpoint"))
            return [(str(scalar(e.get("node"))), str(scalar(e.get("interface")))), (typ, str(scalar(link.get("host-interface")) or ""))]
        if typ != "veth":
            self.notes.append(f"the {typ} link {label} was not brought: twinax has no {typ} link; cable it in the lab")
            return None
        out = []
        for e in as_list(link.get("endpoints")):
            if isinstance(e, dict):
                out.append((str(scalar(e.get("node"))), str(scalar(e.get("interface")))))
            else:
                node, _, iface = str(scalar(e)).partition(":")
                out.append((node, iface))
        return out

    def container(self, name, p, used):
        import registry
        image = str(scalar(p.get("image")) or "")
        try:
            registry.parse(image)
        except Exception as e:
            return self.leave(name, f"its image name {image!r} cannot be read ({e})")
        for k in sorted(set(p) - TAKEN - {"env", "exec"}):
            self.notes.append(f"{name}: its {k} was not brought (a container here has no such setting): {shown(p[k])}")
        # a container here runs its image's own command with its image's environment: no value of the file is lost unsaid
        env = as_dict(p.get("env"))
        if env:
            said = " ".join(f"{k}={scalar(v)}" for k, v in env.items())
            self.notes.append(f"{name}: its env was not brought (a container here has its image's environment): {said[:500]}")
        run = [str(scalar(x)) for x in as_list(p.get("exec"))] or ([str(scalar(p.get("exec")))] if scalar(p.get("exec")) else [])
        if run:
            said = "; ".join(run)
            self.notes.append(f"{name}: its exec was not brought (nothing runs after a container starts here): type on its console: {said[:500]}")
        ceos = p["kind"] == "ceos"
        if p.get("startup-config") and ceos:
            self.startup(name, str(scalar(p.get("startup-config"))))
        elif p.get("startup-config"):
            self.notes.append(f"{name}: its startup-config was not brought: containerlab does not use one for a linux node either")
        if p.get("network-mode"):
            self.notes.append(f"{name}: its network-mode {scalar(p.get('network-mode'))} was not brought: its eth0 is on the lab's NAT network")
        ram = memory_mb(scalar(p.get("memory")))
        if p.get("memory") and ram is None:
            self.notes.append(f"{name}: its memory {scalar(p.get('memory'))!r} cannot be read: it has 1024 MB")
        cpu = _f(scalar(p.get("cpu")) or 1, None)                   # None: not a number, or not a finite one
        if cpu is None:
            cpu = 1
            self.notes.append(f"{name}: its cpu {scalar(p.get('cpu'))!r} cannot be read: it has 1")
        elif cpu > MAX_CPU:
            self.notes.append(f"{name}: its cpu {scalar(p.get('cpu'))} is more than a container gets here: it has {MAX_CPU}")
        cpu = max(1, min(MAX_CPU, math.ceil(cpu)))
        extra = sorted(set(as_dict(p.get("labels"))) - {"graph-posX", "graph-posY"})
        if extra:
            self.notes.append(f"{name}: its labels {', '.join(map(str, extra))} were not brought")
        if max(used, default=0) + 1 > MAX_CARDS:
            return self.leave(name, f"it has {max(used) + 1} network cards")
        if ceos:                                      # Arista's image: no registry gives it by name
            self.notes.append(f"{name}: its image {image} is Arista's cEOS-lab: twinax does not fetch it; add it in Images "
                              f"before starting the device (docker import cEOS-lab-<version>.tar {image}, then "
                              f"docker save {image} -o ceos.tar, and add ceos.tar in Images)")
        else:
            self.pulls.add(image)
        return {"type": "docker", "template": "ceos" if ceos else "docker", "image": image, "ethernet": max(used, default=0) + 1,
                "console": "telnet", "ram": ram or (2048 if ceos else 1024), "cpu": cpu, "_own": self.binds(name, p["binds"])}

    def vm(self, name, p, ports):
        """A VM kind's node as twinax's device of that type; `ports` ({interface: ethN, or None for another name}) become that
        type's interface ids."""
        image = str(scalar(p.get("image")) or "")
        l2 = str(scalar(p.get("type")) or "").upper() == "L2" or bool(re.search(r"(?i)l2", image.rpartition("/")[2]))
        types = vm_types(p["kind"])
        same = [t for t in types if ("l2" in t) == l2] or types           # cisco_vios: vios, or viosl2 for an L2 image
        here = lambda t: self.images_here(self.template(t) or {}, t, l2)
        tpl = next((t for t in reversed(same) if here(t)), same[-1])      # one with an image here, else the newest
        d = self.template(tpl) or {}
        typ = d.get("type") or "qemu"
        for k in sorted(set(p) - VM_TAKEN - {"binds"}):
            self.notes.append(f"{name}: its {k} was not brought: {shown(p[k])}")
        if p.get("binds"):
            self.notes.append(f"{name}: its binds were not brought: a VM has no files of the host")
        if p.get("startup-config"):
            self.startup(name, str(scalar(p.get("startup-config"))))
        fits, tag = here(tpl), image.rpartition(":")[2] if ":" in image.rpartition("/")[2] else ""
        named = [x for x in fits if tag and (x == tag or re.search(rf"[-_.]{re.escape(tag)}(\.bin|\.image)?$", x))]
        if named or fits:
            chosen = (named or fits)[-1]
            if image and not named:
                self.notes.append(f"{name}: its image {image} is not on this server: it has {chosen}, the newest {tpl} here")
        else:
            chosen = ("L2" if l2 else "L3") + "-not-here.bin" if typ == "iol" else f"{tpl}-not-here"   # named: an empty one takes any image
            self.notes.append(f"{name}: no {tpl} image is on this server: add one in Images, then choose it in the device's settings")
        # a port by its own name (Ethernet0/3) is that port, or its config is on another one than its cable (Duet E-105)
        most = 64 if typ == "iol" else MAX_CARDS                          # IOL's slots are 0 to 15, of four ports
        own = {**d, "type": typ, "template": tpl, "ethernet": most // 4 if typ == "iol" else most}
        names = self.ports(own)
        inner = {i for i, w in (names if isinstance(names, dict) else dict(enumerate(names))).items() if INTERNAL.search(w)}
        data = [i for i in range(most) if i not in inner]                 # ethN counts these alone: eth1 was on "Internal use" (V-9)
        for k, v in ports.items():
            if v is not None:
                ports[k] = data[v] if v < len(data) else v + len(inner)
        number = {iface_id(typ, i): i for i in range(most)}
        named = {port_key(w): number[i] for i, w in (names if isinstance(names, dict) else dict(enumerate(names))).items() if i in number}
        for k in [k for k, v in ports.items() if v is None]:
            at = named.get(port_key(k))
            if at is None or at in ports.values():
                at = next((i for i in range(1, most + 2) if i not in ports.values() and i not in inner), most + 1)
                self.notes.append(f"{name}: it has no free port {k} here: that cable is on its port number {at + 1}")
            ports[k] = at
        top = max(ports.values(), default=0)
        if top + 1 > most:
            return self.leave(name, f"it has {top + 1} network cards")
        need = (top // 4 + 1) if typ == "iol" else top + 1
        for k, v in ports.items():
            ports[k] = iface_id(typ, v)
        return {"type": typ, "template": tpl, "image": chosen,
                **{k: d[k] for k in ("cpu", "ram", "console", "nvram", "qemu_options", "qemu_version", "qemu_arch", "qemu_nic") if d.get(k) not in (None, "")},
                "ethernet": max(int(d.get("ethernet") or 1), need), "_own": []}

    def images_here(self, d, tpl, l2):
        """The images of a type here, oldest first; an IOL's of its kind only (one type, two kinds of image)."""
        if self.installed is None:
            import eveapi
            self.installed = eveapi.default().images
        try:
            got = sorted(self.installed(d.get("type") or "qemu", tpl) or [], key=natural_key)   # 15.10 after 15.9 (review)
        except (OSError, ValueError):
            return []
        return [x for x in got if ("L2" in x.upper()) == l2] if (d.get("type") or "qemu") == "iol" else got

    def magic(self, name, text):
        """containerlab's own words in a path: the node's name, and the folders it makes for the lab and the node."""
        lab = f"clab-{self.title}"
        return text.replace("__clabNodeName__", name).replace("__clabNodeDir__", f"{lab}/{name}").replace("__clabDir__", lab)

    def startup(self, name, path):
        """A cEOS node's startup-config, a file beside the topology: the lab's startup config of the device (its day-0 file
        /mnt/flash/startup-config). containerlab's `.partial` is the same text here: twinax adds no config of its own. A text
        of several lines is the config itself, as containerlab reads it."""
        if "\n" in path:
            if len(path.encode()) > 1 << 20:
                self.notes.append(f"{name}: its startup-config was not brought (over 1 MB)")
            else:
                self.configs[name] = path.encode()
            return
        path = self.magic(name, path)
        rel = os.path.normpath(path) if not os.path.isabs(path) else os.path.relpath(path, self.src.host("/"))
        top = "/" + rel
        if self.alone or "\0" in path or rel == ".." or rel.startswith("../") or not self.src.isfile(top):
            why = "the topology came alone, from the browser" if self.alone else "it is not a file beside the topology"
            self.notes.append(f"{name}: its startup-config {path} was not brought ({why})")
        elif not 0 < self.src.size(top) <= 1 << 20:
            self.notes.append(f"{name}: its startup-config {path} was not brought (empty, or over 1 MB)")
        else:
            try:                                      # read capped: a file that grew after the size check is still refused
                data = self.src.read_bytes(top, (1 << 20) + 1)
            except OSError as e:                      # one unreadable file is named, never the whole topology refused
                self.notes.append(f"{name}: its startup-config {path} was not brought (it could not be read: {e.strerror or e})")
                return
            if len(data) > 1 << 20:
                self.notes.append(f"{name}: its startup-config {path} was not brought (it grew over 1 MB while read)")
                return
            self.configs[name] = data

    def binds(self, name, binds):
        """[(path beside the topology, upper/<place in the container>)] of its bind mounts; the others are named."""
        out = []
        for b in (self.magic(name, b) for b in binds):
            parts = b.split(":")
            src, dst = parts[0], parts[1] if len(parts) > 1 else ""
            rel = os.path.normpath(src) if not os.path.isabs(src) else os.path.relpath(src, self.src.host("/"))
            # the place inside the container lands under the node's folder: no "..", no NUL, never out of upper/
            bad_dst = not dst.startswith("/") or "\0" in dst or ".." in dst.split("/") or not dst.strip("/.")    # "/" is no file's place
            if self.alone or bad_dst or "\0" in src or rel == ".." or rel.startswith("../") or not self.src.exists("/" + rel):
                why = ("the topology came alone, from the browser" if self.alone else "it names no place in the container" if bad_dst
                       else "it is not a file beside the topology")
                self.notes.append(f"{name}: its bind {b} was not brought ({why})")
                continue
            if len(parts) > 2:
                self.notes.append(f"{name}: its bind {b} is a writable file of the container here ({':'.join(parts[2:])} not kept)")
            top = "/" + rel
            found = [top] if self.src.isfile(top) else self.src.walk(top)
            files = [p for p in found if self.src.isfile(p)]
            inside = lambda p: p == top or p.startswith(top.rstrip("/") + "/")
            dropped = sorted({p for p in found if p not in files} | {p for p in (*self.src.folder_links, *self.src.special, *self.src.unread) if inside(p)})
            if dropped:
                self.notes.append(f"{name}: of its bind {b}, {len(dropped)} entries were not brought (links, special or unreadable files): "
                                  + ", ".join(dropped[:5]) + (" ..." if len(dropped) > 5 else ""))
            for f in files:
                out.append((f, "upper/" + (dst.rstrip("/") + f[len(top):]).lstrip("/")))
        return out

    def build(self):
        t = as_dict(self.topo.get("topology"))
        root = ET.Element("lab", name=self.title, id=str(uuid.uuid4()), version="1", scripttimeout="600", lock="0")
        top = ET.SubElement(root, "topology")
        nodes_el, nets_el = ET.SubElement(top, "nodes"), ET.SubElement(top, "networks")
        raw = {str(k): as_dict(v) for k, v in as_dict(t.get("nodes")).items()}
        props = {k: self.props(v) for k, v in raw.items()}
        links = []
        for i, link in enumerate(as_list(t.get("links")), 1):
            ends = self.ends(link, f"#{i}")
            if ends is None:
                continue
            said = " - ".join(f"{a}:{b}" for a, b in ends)
            if len(ends) != 2 or any(n not in props and n not in SPECIAL for n, _ in ends):
                self.notes.append(f"the link {said} was not brought: it does not join two of the topology's nodes")
            else:
                links.append((said, ends))
        # ports: ethN is N; a VM's other names are its own ports' (vm() looks them up), a container's the next free one, in
        # the order the links name them
        ports = {n: {} for n in props}
        for _, ends in links:
            for n, iface in ends:
                m = ETH.fullmatch(iface)
                if n in ports and not m and props[n]["kind"] == "ceos":
                    m = re.fullmatch(r"(?i)et(?:hernet)?(\d{1,3})", iface)       # its own word for the same port (Duet E-105)
                if n in ports and m:
                    ports[n][iface] = int(m[1])
        for _, ends in links:
            for n, iface in ends:
                if n in ports and iface not in ports[n] and props[n]["kind"] not in CONTAINERS and vm_types(props[n]["kind"]):
                    ports[n][iface] = None
                elif n in ports and iface not in ports[n] and props[n]["kind"] in CONTAINERS:
                    # none free: past MAX_CARDS, so the node is left out with its card count said
                    ports[n][iface] = next((i for i in range(1, MAX_CARDS + 2) if i not in ports[n].values()), MAX_CARDS + 1)
                    self.notes.append(f"{n}: its interface {iface} is eth{ports[n][iface]} here")
        taken, self.nodes, spots, nets = set(), {}, [], {}
        cols = max(1, math.ceil(math.sqrt(len(props) or 1)))

        def place(el, name, i, w=48, h=32):
            labels = as_dict(raw[name].get("labels")) if name in raw else {}
            x, y = _f(scalar(labels.get("graph-posX")), None), _f(scalar(labels.get("graph-posY")), None)
            if x is None or y is None:
                x, y = 200 * (i % cols), 160 * (i // cols)
            x, y = max(-1e5, min(1e5, x)), max(-1e5, min(1e5, y))
            spots.append((el, x - w, y - h))

        def network(key, name, typ, icon, i=None):
            if key not in nets:
                nid = str(len(nets_el) + 1)
                el = ET.SubElement(nets_el, "network", id=nid, type=typ, name=re.sub(r"[^A-Za-z0-9_ .-]+", "_", name)[:60] or f"Net-{nid}",
                                   left="0", top="0", visibility="1", icon=icon)
                if i is not None:
                    place(el, key, i, 28, 28)
                else:
                    spots.append((el, -200, 160 * (len(nets) % 4)))
                nets[key] = nid
            return nets[key]

        for i, (name, p) in enumerate(props.items()):
            kind = str(p["kind"] or "")
            if kind in BRIDGES:
                network(name, name, "bridge", "lan.png", i)
                self.notes.append(f"{name}: containerlab's {kind} on the host is a network inside the lab here: add a cloud to it to reach outside")
                continue
            if kind not in CONTAINERS and not vm_types(kind):
                self.leave(name, f"its kind {kind or '(none)'} needs containerlab's own set-up; add it as a device of twinax")
                continue
            a = self.container(name, p, list(ports[name].values())) if kind in CONTAINERS else self.vm(name, p, ports[name])
            if not a:
                continue
            nid = len(self.nodes) + 1
            icon = CEOS_ICON if a["template"] == "ceos" else as_dict(self.template(a["template"])).get("icon") or \
                ("Server.png" if a["type"] == "docker" else "Router.png")
            a = {"id": nid, "name": _name(name, taken, f"Node{nid}"), **a, "delay": 0, "icon": icon,
                 "config": 1 if name in self.configs else 0}      # 1: it starts from the startup config the lab keeps for it
            el = ET.SubElement(nodes_el, "node")
            names = self.ports(a)
            self.nodes[name] = (a, el, names if isinstance(names, dict) else dict(enumerate(names)), raw[name])
            place(el, name, i)
        cabled = set()
        for said, ends in links:
            plugs = [(n, ports[n][iface]) for n, iface in ends if n in self.nodes]
            if len(plugs) + sum(n in SPECIAL or n in nets for n, _ in ends) != 2:
                self.notes.append(f"the link {said} was not brought: one of its ends is a node that did not come")
                continue
            if not plugs:
                self.notes.append(f"the link {said} was not brought: it joins no device")
                continue
            twice = [f"{n} eth{port}" for n, port in plugs if (n, port) in cabled]
            if twice or len(set(plugs)) < len(plugs):
                self.notes.append(f"the link {said} was not brought: {', '.join(twice) or plugs[0][0]} is already cabled")
                continue
            cabled.update(plugs)
            special = next(((n, iface) for n, iface in ends if n in SPECIAL), None)
            bridge = next((n for n, _ in ends if n in nets and n not in self.nodes), None)
            if special and special[0] == "mgmt-net":
                net = network(" mgmt", "mgmt", "nat", "cloud.png")
            elif special:
                here = self.card(special[1]) if special[0] == "macvlan" and re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", special[1]) else None
                if here in (None, "other"):
                    self.notes.append(f"the link {said} is a network inside the lab: this machine has no card {special[1]} a cloud can use")
                    net = network(said, special[1] or special[0], "bridge", "lan.png")
                else:
                    net = network(said, special[1], here, "cloud.png")
            elif bridge:
                net = nets[bridge]
            else:
                net = str(len(nets_el) + 1)
                ET.SubElement(nets_el, "network", id=net, type="bridge", name=f"Net-{net}", left="0", top="0", visibility="0", icon="lan.png")
            for n, port in plugs:
                a, el, names, _ = self.nodes[n]
                ET.SubElement(el, "interface", id=str(port), name=names[port], type="ethernet", network_id=net)
        for n, (a, el, names, _) in self.nodes.items():           # eth0: containerlab's management network
            if not any(i.get("id") == "0" for i in el.iter("interface")):
                ET.SubElement(el, "interface", id="0", name=names[0], type="ethernet", network_id=network(" mgmt", "mgmt", "nat", "cloud.png"))
        dx = 60 - min([s[1] for s in spots] or [60])
        dy = 60 - min([s[2] for s in spots] or [60])
        for el, left, top_ in spots:
            el.set("left", str(round(left + dx)))
            el.set("top", str(round(top_ + dy)))
        kept = sorted((self.nodes[n][0]["id"], data) for n, data in self.configs.items() if n in self.nodes)
        if kept:                                                  # as the GNS3 importer keeps them (gns3lab.Project.build)
            box = ET.SubElement(ET.SubElement(root, "objects"), "configs")
            for nid, data in kept:
                ET.SubElement(box, "config", id=str(nid)).text = base64.b64encode(data).decode()
        self.root = root
        return root

    def left(self):
        """The topology's folder is the user's (a home folder, containerlab's run folder): what did not come is in the notes."""
        return []

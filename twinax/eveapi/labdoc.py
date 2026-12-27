"""One lab as the EVE-compatible API shows and edits it.

The lab is held as its `.unl` document (an ElementTree, as `unl.py` holds it): that document is what the old API was a
view of, so every answer here is defined on it, whatever file format the lab is stored in (the store converts: see
backend.Store). Edits change only what the call names; everything else in the document, known to this module or not,
stays as it was (the old API rewrote the whole file from its own model and dropped what it did not know).

Return values follow the old API: 0 = done, a number = the message to answer with (messages.py), False = "not changed".
"""
import base64, binascii, re, struct, uuid
import xml.etree.ElementTree as ET

import l6f_switches, twinaxnames
from . import ifnames
from .php import entities, isset, natural_key, number, shell_safe, special, text


LAB_NAME = re.compile(r"[A-Za-z0-9_ .+-]{1,60}")      # labs.NAME_OK: one rule for a lab's name everywhere (audit 12-13, C1-01)


def shown_name(x):
    """A lab or folder name a person can see and type: the rule above, no space at an end, no hidden "." name. The one
    rule of create, clone, rename and import (Duet's round 3, B1-10, B1-N6: a rename took a line break, and no dot)."""
    return bool(LAB_NAME.fullmatch(x)) and x == x.strip() and not x.startswith(".")


def fits(key, value):
    """A port count above ifnames.MAX_PORTS is not taken, as any other value out of range (audit 12-13, B1-03: 2,000,000
    ports were saved, then every listing of the lab took 25 s and 800 MB of the one service process)."""
    return key not in ("ethernet", "serial") or number(value) <= ifnames.MAX_PORTS

# The one list of a device's consoles: text, and the screens agent/display.py KINDS builds (a copy per caller lost spice
# for every device, 12-14 LF-7; test_eveapi_labdoc checks it against display.KINDS); older labs' html5_* names read as well.
PLAIN_CONSOLES = ("telnet", "vnc", "spice", "rdp")
CONSOLES = PLAIN_CONSOLES + tuple("html5_" + c for c in PLAIN_CONSOLES)
OWN_MAC = ("bigip", "firepower6", "firepower", "linux")      # families that always carry a first MAC
# either case: an id with capital letters is an id. Read as "no id", such a lab was given a new one just by being opened,
# which cut it from its snapshots, day-0 files, pins and history (audit 12-08, M5; owner: kept, never rewritten on open)
UUID = re.compile(r"[a-fA-F0-9]{8}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{12}")
MAC = re.compile(r"([a-fA-F0-9]{2}[:]?){6}")
MAX_NODE = 255                                  # twinaxnames.MAX_NODE: a port of its own per device since A2
IMAGE_NAME = re.compile(r"(?!.*\.\.)[A-Za-z0-9][A-Za-z0-9._:@/+-]{0,199}")   # a folder, file or container name; no "..", no shell


def new_uuid():
    return str(uuid.uuid4())


def _pos(v, full):
    """A position: a whole number, or "NN%" of the old canvas (1024 x 768); None for anything else."""
    s = text(v)
    if re.fullmatch(r"[0-9]+", s):
        return int(s)
    if re.fullmatch(r"[0-9]+%", s) and 0 <= int(s[:-1]) <= 100:
        return int(full * int(s[:-1]) / 100)
    return None


def image_size(data):
    """(width, height) of a PNG, JPEG or GIF, or None."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", data[16:24])
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return struct.unpack("<HH", data[6:10])
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker, size = data[i + 1], struct.unpack(">H", data[i + 2:i + 4])[0]
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return w, h
                i += 2 + size
    except (struct.error, IndexError):
        pass
    return None


def image_type(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:2] == b"\xff\xd8":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return "application/octet-stream"


def slots_of(el):
    """{slot: module} of a node: slot<N> attributes, then <slot> elements over them bay by bay (the engine's rule, M195)."""
    return {**{k[4:]: text(v) for k, v in el.attrib.items() if re.fullmatch(r"slot[0-9]+", k)},
            **{text(s.get("id")): text(s.get("module")) for s in el.findall("slot") if s.get("id") is not None}}


class Doc:
    def __init__(self, tree, filename, be, tenant=0, host=""):
        self.tree, self.root, self.filename = tree, tree.getroot(), filename
        self.be, self.tenant, self.host = be, int(tenant), host
        self.fresh_id = False
        if not UUID.fullmatch(self.root.get("id") or ""):       # a lab always has an id: one without gets it now
            self.root.set("id", new_uuid())
            self.fresh_id = True

    # ------------------------------------------------------------ the document's parts
    def _child(self, parent, tag, make):
        c = parent.find(tag)
        if c is None and make:
            c = ET.SubElement(parent, tag)
        return c

    def _topology(self, tag, make=False):
        t = self._child(self.root, "topology", make)
        return self._child(t, tag, make) if t is not None else None

    def _objects(self, tag, make=False):
        o = self._child(self.root, "objects", make)
        return self._child(o, tag, make) if o is not None else None

    def _all(self, parent, tag):
        return list(parent.findall(tag)) if parent is not None else []

    def _node_el(self, nid):
        return next((e for e in self._all(self._topology("nodes"), "node") if text(e.get("id")) == text(nid)), None)

    def port_parts(self, nid):
        """What gives a device its ports: its two counts and its modules, however the file spells them (None: no such device)."""
        e = self._node_el(nid)
        if e is None:
            return None
        return number(e.get("ethernet")), number(e.get("serial")), {k: v for k, v in slots_of(e).items() if v}

    def _net_el(self, nid):
        return next((e for e in self._all(self._topology("networks"), "network") if text(e.get("id")) == text(nid)), None)

    def _free(self, parent, tag):
        taken = {text(e.get("id")) for e in self._all(parent, tag)}
        return next(i for i in range(1, len(taken) + 2) if str(i) not in taken)

    # ------------------------------------------------------------ the lab itself
    @property
    def id(self):
        return self.root.get("id")

    def meta(self):
        r = self.root
        version, timeout, lock = r.get("version"), r.get("scripttimeout"), r.get("lock")
        return {"author": special(r.get("author")) if r.get("author") else "",
                "description": special(r.findtext("description")) if r.findtext("description") else "",
                "body": special(r.findtext("body")) if r.findtext("body") else "",
                "filename": self.filename, "id": self.id, "name": self.filename[:-4] if self.filename.endswith(".unl") else self.filename,
                "version": version if version not in (None, "") and number(version) >= 0 else 0,
                "scripttimeout": (number(timeout) if number(timeout) >= 300 else 300) if timeout not in (None, "") else 0,
                "lock": (number(lock) if number(lock) < 2 else 1) if lock not in (None, "") else 0}

    def edit(self, p):
        """Name, author, body, description, version, scripttimeout. -> 0, or 20030 when the call named none of them."""
        r, changed = self.root, False
        if isset(p, "name") and shown_name(text(p["name"])):
            r.set("name", text(p["name"]))
            changed = True
        if isset(p, "author"):
            r.attrib.pop("author", None) if p["author"] == "" else r.set("author", text(p["author"]))
            changed = True
        for tag in ("body", "description"):
            if isset(p, tag):
                old = r.find(tag)
                if p[tag] == "":
                    if old is not None:
                        r.remove(old)
                else:
                    (old if old is not None else self._insert_head(tag)).text = text(p[tag])
                changed = True
        if isset(p, "version"):
            if p["version"] == "":
                r.attrib.pop("version", None)
                changed = True
            elif number(p["version"]) >= 0:
                r.set("version", str(number(p["version"])))
                changed = True
        if isset(p, "scripttimeout"):
            r.set("scripttimeout", str(number(p["scripttimeout"])))
            changed = True
        return 0 if changed else 20030

    def _insert_head(self, tag):
        """<description> and <body> sit before the topology, as the old files have them."""
        e = ET.Element(tag)
        at = 1 if tag == "body" and self.root.find("description") is not None else 0
        self.root.insert(at, e)
        return e

    def lock(self, on):
        self.root.set("lock", "1" if on else "0")
        return 0

    # ------------------------------------------------------------ nodes
    def config_data(self, nid):
        for c in self._all(self._objects("configs"), "config"):
            if text(c.get("id")) == text(nid):
                raw = "".join((c.text or "").split())
                if not raw:
                    return ""
                try:
                    return base64.b64decode(raw, validate=True).decode("utf-8", "replace")
                except (binascii.Error, ValueError):
                    return c.text or ""        # an old file that kept the text as it is
        return ""

    @staticmethod
    def _image(kind, want, images):
        """The image a device has: the one it names, also when it is not installed here, else the newest installed one."""
        return want if want in images or (want and kind != "vpcs" and IMAGE_NAME.fullmatch(want)) else (max(images, key=natural_key) if images else "")     # 15.10 after 15.9

    def _model(self, el):
        a = el.attrib
        nid, kind, tpl = number(a.get("id")), a.get("type") or "", a.get("template") or ""
        d = self.be.definition(tpl) or {}
        m = {"id": nid, "type": kind, "template": tpl, "def": d, "el": el}
        data = self.config_data(nid)
        cfg = {"Exported": "1", "None": "0"}.get(a.get("config"), a.get("config"))
        m["config_data"], m["config"] = data, 0 if data == "" else (cfg if cfg in ("0", "1") else "0")
        con = a.get("console")
        if kind in ("iol", "dynamips"):
            m["console"] = con if con is not None else ""
        else:
            m["console"] = con if con is not None and (kind != "qemu" or con in CONSOLES) else "telnet"
        m["delay"] = number(a["delay"]) if "delay" in a and number(a["delay"]) >= 0 else 0
        m["icon"] = a["icon"] if "icon" in a and self.be.icon_ok(a["icon"]) else "Router.png"
        images = self.be.images(kind, tpl)
        # the image the lab names, installed or not, as add_node keeps it: shown as the newest one here, a client that sent
        # back what it read wrote that one in the lab (BD3-N7)
        m["image"] = self._image(kind, a.get("image") or "", images)
        left, top = _pos(a.get("left"), 1024), _pos(a.get("top"), 768)
        m["left"], m["top"] = (left if left is not None else 0), (top if top is not None else 0)
        m["name"] = a["name"] if re.fullmatch(r"[A-Za-z0-9\-_]+", a.get("name") or "") else f"Node{nid}"
        pos = lambda k, default: number(a[k]) if k in a and number(a[k]) > 0 else default
        m["ram"] = pos("ram", 1024) if kind in ("iol", "dynamips", "qemu", "docker") else 1024
        m["ethernet"] = None
        if kind == "iol":
            m["nvram"] = pos("nvram", 1024)
            m["ethernet"] = (number(a["ethernet"]) if number(a["ethernet"]) >= 0 else 2) if "ethernet" in a else None
            m["serial"] = (number(a["serial"]) if number(a["serial"]) >= 0 else 2) if "serial" in a else 0
        elif kind == "dynamips":
            m["nvram"] = pos("nvram", 1024)
            m["idlepc"] = (a.get("idlepc") or "").lower() if re.fullmatch(r"0x[0-9a-fA-F]+", a.get("idlepc") or "") else "0x0"
            m["slots"] = slots_of(el)
        elif kind == "qemu":
            m["cpu"] = pos("cpu", 1)
            m["cpulimit"] = number(a["cpulimit"]) if "cpulimit" in a else 1
            m["ethernet"] = (number(a["ethernet"]) if number(a["ethernet"]) > 0 else 4) if "ethernet" in a else None
            # what the device runs with when the lab names none (clusterspec.node_uuid, eve_mac): never a new random id at
            # each read, nor a MAC it does not have (audit 12-08, M33)
            m["uuid"] = a["uuid"] if UUID.fullmatch(a.get("uuid") or "") else str(uuid.uuid5(uuid.NAMESPACE_URL, f"{twinaxnames.id_seed()}:{self.id}:{int(nid)}"))
            if tpl in OWN_MAC:
                t, n = twinaxnames.pair(self.port(nid))          # made from its console port, as it runs (A2)
                m["firstmac"] = a["firstmac"] if "firstmac" in a else \
                    f"50:{int(t) % 256:02x}:{int(n) // 512 % 256:02x}:{int(n) % 512 % 256:02x}:00:00"
            else:
                m["firstmac"] = a["firstmac"] if a.get("firstmac") and MAC.search(a["firstmac"]) else None
            for k, default in (("qemu_options", ""), ("qemu_arch", ""), ("qemu_version", "2.4.0"), ("qemu_nic", "")):
                m[k] = a[k] if a.get(k) else (d.get(k) if d.get(k) is not None else default)
            base = tpl.split("-")[0]
            if base in ("timos", "timoscpm", "timosiom"):
                m["timos_line"] = a.get("timos_line") or {"timos": "TIMOS:slot=A chassis=SR-12 card=cpm5"}.get(
                    base, "TIMOS:slot=1 chassis=SR-12 card=iom3-xp-b mda/1=m10-1gb-sfp-b mda/2=isa-bb")
                if base != "timosiom":
                    m["management_address"] = a.get("management_address", "1.1.1.1/24" if base == "timos" else "")
                    m["timos_license"] = a.get("timos_license", "")
        elif kind in ("docker", "vpcs"):
            m["ethernet"] = ((number(a["ethernet"]) if number(a["ethernet"]) > 0 else 1) if kind == "docker" else 1) if "ethernet" in a else None
        shape = {"type": kind, "template": tpl, "ethernet": m["ethernet"] or 0, "serial": m.get("serial") or 0}
        if kind in l6f_switches.TYPES:               # its ports, so that a cable on one is kept and made (B1-N2)
            shape["serial" if kind in l6f_switches.SERIAL else "ethernet"] = l6f_switches.port_count(a)
        shape.update({f"slot{k}": v for k, v in (m.get("slots") or {}).items()})
        m["eth"] = {i: {"name": entities(n), "network_id": 0} for i, n in ifnames.ethernets(shape, d).items()}
        m["ser"] = {i: {"name": n, "remote_id": 0, "remote_if": 0} for i, n in ifnames.serials(shape).items()}
        for i in el.findall("interface"):
            iid = number(i.get("id"))
            if iid in m["eth"]:
                if number(i.get("network_id")) > 0:
                    m["eth"][iid]["network_id"] = number(i.get("network_id"))
            elif iid in m["ser"] and number(i.get("remote_id")) > 0:
                m["ser"][iid].update(remote_id=number(i.get("remote_id")), remote_if=max(0, number(i.get("remote_if"))))
        return m

    def nodes(self):
        return {m["id"]: m for m in (self._model(e) for e in self._all(self._topology("nodes"), "node"))}

    def port(self, nid):
        import consoleports                         # the one kept for the device (A2), else its old number
        got = consoleports.of(self.id, nid)
        return got if got is not None else 32768 + 128 * self.tenant + int(nid)

    def url(self, m):
        # a container's terminal is at its console port like every device's (the recorder serves it): the old platform's
        # docker://host:4243/... names a Docker daemon that is not there, and a client that followed it opened nothing
        # (audit 12-08, M61)
        con = str(m["console"] or "").removeprefix("html5_")       # older labs' html5_* names the same consoles
        if con == "rdp":
            return f"/rdp/?target={self.host}&port={self.port(m['id'])}"
        return f"{con if con in ('vnc', 'spice') else 'telnet'}://{self.host}:{self.port(m['id'])}"

    def _typed(self, m, out, detail):
        kind = m["type"]
        if kind == "iol":
            out.update(ethernet=m["ethernet"], nvram=m["nvram"], ram=m["ram"], serial=len(m["ser"]) // 4)
        elif kind == "dynamips":
            out.update(idlepc=m["idlepc"], nvram=m["nvram"], ram=m["ram"])
            out.update({f"slot{k}": v for k, v in m["slots"].items()})
        elif kind == "qemu":
            if detail:
                out["cpulimit"] = m["cpulimit"]
            out.update(cpu=m["cpu"], ethernet=m["ethernet"], ram=m["ram"], uuid=m["uuid"], firstmac=m["firstmac"])
            if detail:
                for k in ("management_address", "timos_line", "timos_license"):
                    if k in m:
                        out[k] = m[k]
                out.update({k: m[k] for k in ("qemu_options", "qemu_version", "qemu_arch", "qemu_nic")})
        elif kind == "docker":
            out.update(ethernet=m["ethernet"], ram=m["ram"])
        elif kind == "vpcs":
            out["ethernet"] = m["ethernet"]
        return out

    def node_listed(self, m, status):
        return self._typed(m, {"console": m["console"], "delay": m["delay"], "id": m["id"], "left": m["left"], "icon": m["icon"],
                               "image": shell_safe(m["image"]), "name": m["name"], "ram": m["ram"], "status": status,
                               "template": m["template"], "type": m["type"], "top": m["top"], "url": self.url(m),
                               "config_list": {}, "config": m["config"]}, False)

    def node_detail(self, m, status):
        return self._typed(m, {"console": m["console"], "config": m["config"], "delay": m["delay"], "left": m["left"], "icon": m["icon"],
                               "image": shell_safe(m["image"]), "name": m["name"], "status": status, "template": m["template"],
                               "type": m["type"], "top": m["top"], "url": self.url(m)}, True)

    def interfaces(self, m):
        nodes = None
        serial = {}
        for i, s in m["ser"].items():
            name = ""
            if s["remote_id"]:
                nodes = nodes or self.nodes()
                name = ((nodes.get(s["remote_id"]) or {}).get("ser") or {}).get(s["remote_if"], {}).get("name", "")
            serial[i] = {"name": s["name"], "remote_id": s["remote_id"], "remote_if": s["remote_if"], "remote_if_name": name}
        return {"id": m["id"], "sort": m["type"], "ethernet": {i: dict(e) for i, e in m["eth"].items()}, "serial": serial}

    def add_node(self, p):
        """One node from the call's values -> (0, id) or (message number, None)."""
        if not isset(p, "type") or not isset(p, "template") or p["type"] not in ("iol", "dynamips", "docker", "qemu", "vpcs") + l6f_switches.TYPES \
                or not self.be.has_template(text(p["template"])):
            return 20022, None
        nodes = self._topology("nodes", True)
        nid = self._free(nodes, "node")
        if nid > MAX_NODE:
            return 20046, None
        if hasattr(self.be, "number_given") and self.be.number_given(self.id, nid):   # the canvas's rule (helper item 13)
            return 20022, None
        kind, tpl = p["type"], text(p["template"])
        e = ET.SubElement(nodes, "node")
        images = self.be.images(kind, tpl)
        # a named image is kept even when it is not installed here (an imported lab, a script): the device then shows in
        # "Missing images" and its start says so; it was silently swapped for the newest installed one (LF-19, 12-14)
        want = text(p["image"]) if isset(p, "image") else ""
        image = self._image(kind, want, images)
        for k, v in (("id", nid), ("name", text(p["name"]) if re.fullmatch(r"[A-Za-z0-9\-_]+", text(p.get("name"))) else f"Node{nid}"),
                     ("type", kind), ("template", tpl), ("image", image)):
            e.set(k, str(v))
        fam = self.be.definition(tpl) or (self.be.own_type(tpl) if hasattr(self.be, "own_type") else None) or {}

        def num(k, default, low=1):
            # the call's value, else the family's own (what the page sends: a call naming no RAM gave an ASAv 1024 MB
            # and one CPU, and it hung at boot, 12-13), else the old API's number
            for v in (p.get(k), fam.get(k)):
                if v is not None and number(v) >= low and fits(k, v):
                    return number(v)
            return default
        if kind == "iol":
            e.set("ethernet", str(num("ethernet", 2, 0) if isset(p, "ethernet") else 0))
            e.set("nvram", str(num("nvram", 1024)))
            e.set("ram", str(num("ram", 1024)))
            e.set("serial", str(num("serial", 2, 0) if isset(p, "serial") else 0))
            e.set("console", text(p.get("console")))
        elif kind == "dynamips":
            idle = text(p.get("idlepc")).lower() or str(fam.get("idlepc") or "").lower()     # its type's own when none is given
            e.set("idlepc", idle if re.fullmatch(r"0x[0-9a-f]+", idle) else "0x0")
            e.set("nvram", str(num("nvram", 1024)))
            e.set("ram", str(num("ram", 1024)))
            e.set("console", text(p.get("console")))
            for k in sorted((k for k in p if re.fullmatch(r"slot[0-9]+", str(k))), key=lambda k: int(k[4:])):
                if text(p[k]) in ifnames.MODULES:
                    ET.SubElement(e, "slot", {"id": k[4:], "module": text(p[k])})
        elif kind == "vpcs":
            e.set("ethernet", "1")
        elif kind in l6f_switches.TYPES:             # a built-in switch, as the canvas makes it: an import had none (B1-N2)
            for k, v in l6f_switches.new_node_attrs(kind, p).items():
                e.set(k, str(v))
        elif kind == "docker":
            e.set("ethernet", str(num("ethernet", 1)))
            e.set("ram", str(num("ram", 1024)))
        else:
            e.set("console", next((c for c in (text(p.get("console")), text(fam.get("console"))) if c in CONSOLES), "telnet"))
            e.set("cpu", str(num("cpu", 1)))
            e.set("cpulimit", str(number(p["cpulimit"]) if isset(p, "cpulimit") else 1))
            e.set("ram", str(num("ram", 1024)))
            e.set("ethernet", str(num("ethernet", 4)))
            e.set("uuid", text(p["uuid"]) if UUID.fullmatch(text(p.get("uuid"))) else new_uuid())
            if isset(p, "firstmac") and MAC.search(text(p["firstmac"])):
                e.set("firstmac", text(p["firstmac"]))
            elif tpl in OWN_MAC:
                e.set("firstmac", f"00:50:{self.tenant:02x}:{nid // 512:02x}:{nid % 512:02x}:00")
            if isset(p, "qemu_options") and (not isset(p, "ro_qemu_options") or p["qemu_options"] != p["ro_qemu_options"]) and text(p["qemu_options"]):
                e.set("qemu_options", text(p["qemu_options"]))
            for k in ("qemu_version", "qemu_arch", "qemu_nic", "timos_line", "timos_license", "management_address"):
                if isset(p, k) and text(p[k]) != "":
                    e.set(k, text(p[k]))
        e.set("delay", str(num("delay", 0, 0)))
        e.set("icon", text(p["icon"]) if isset(p, "icon") and self.be.icon_ok(text(p["icon"])) else "Router.png")
        e.set("config", text(p["config"]) if text(p.get("config")) in ("0", "1") else "0")
        left, top = _pos(p.get("left"), 1024), _pos(p.get("top"), 768)
        e.set("left", str(left if left is not None else 0))
        e.set("top", str(top if top is not None else 0))
        return 0, nid

    def edit_node(self, p):
        e = self._node_el(p.get("id"))
        if e is None:
            return 20024
        kind, changed = e.get("type"), False

        def put(k, v):
            nonlocal changed
            e.attrib.pop(k, None) if v is None else e.set(k, str(v))
            changed = True
        if isset(p, "config") and (p["config"] == "" or text(p["config"]) in ("0", "1")):
            put("config", None if p["config"] == "" else text(p["config"]))
        if isset(p, "delay") and (p["delay"] == "" or number(p["delay"]) >= 0):
            put("delay", None if p["delay"] == "" else number(p["delay"]))
        if isset(p, "icon") and (p["icon"] == "" or self.be.icon_ok(text(p["icon"]))):
            put("icon", None if p["icon"] == "" else text(p["icon"]))
        # the node's own type and template when the request does not send them again: a change of the image alone was
        # checked against the images of no type at all, and refused (audit 12-08, M8)
        if isset(p, "image") and p["image"] != "" and text(p["image"]) in [e.get("image"), *self.be.images(
                text(p.get("type")) or e.get("type") or "", text(p.get("template")) or e.get("template") or "")]:
            put("image", text(p["image"]))
        for k in ("left", "top"):
            if isset(p, k) and (p[k] == "" or re.fullmatch(r"[0-9]+", text(p[k]))):
                put(k, None if p[k] == "" else number(p[k]))
        if isset(p, "name") and (p["name"] == "" or re.fullmatch(r"[A-Za-z0-9\-_]+", text(p["name"]))):
            put("name", None if p["name"] == "" else text(p["name"]))
        if isset(p, "console"):
            put("console", None if p["console"] == "" else entities(p["console"]))
        size = lambda k, low: isset(p, k) and p[k] != "" and number(p[k]) >= low and fits(k, p[k])
        if kind == "iol":
            for k, low in (("ethernet", 0), ("nvram", 1), ("ram", 1), ("serial", 0)):
                if size(k, low) and (k in ("nvram", "ram") or number(e.get(k)) != number(p[k])):
                    put(k, number(p[k]))
        elif kind == "dynamips":
            if isset(p, "idlepc") and re.fullmatch(r"0x[0-9a-f]+", text(p["idlepc"]).lower()):
                put("idlepc", text(p["idlepc"]).lower())
            for k in ("nvram", "ram"):
                if size(k, 1):
                    put(k, number(p[k]))
            for k in [k for k in p if re.fullmatch(r"slot[0-9]+", str(k))]:
                old = next((s for s in e.findall("slot") if text(s.get("id")) == k[4:]), None)
                if k in e.attrib and (text(p[k]) == "" or text(p[k]) in ifnames.MODULES):
                    del e.attrib[k]         # the older spelling of this bay goes with the edit, never outlives it (M195)
                    changed = True
                if text(p[k]) == "":
                    if old is not None:
                        e.remove(old)
                        changed = True
                elif text(p[k]) in ifnames.MODULES and (old is None or old.get("module") != text(p[k])):
                    (old if old is not None else ET.SubElement(e, "slot", {"id": k[4:]})).set("module", text(p[k]))
                    changed = True
        elif kind == "qemu":
            if size("cpu", 1):
                put("cpu", number(p["cpu"]))
            if isset(p, "cpulimit") and 0 <= number(p["cpulimit"]) <= 1:
                put("cpulimit", number(p["cpulimit"]))
            if size("ram", 1):
                put("ram", number(p["ram"]))
            if size("ethernet", 1) and number(e.get("ethernet")) != number(p["ethernet"]):
                put("ethernet", number(p["ethernet"]))
            if isset(p, "uuid") and (p["uuid"] == "" or UUID.fullmatch(text(p["uuid"]))):
                put("uuid", None if p["uuid"] == "" else text(p["uuid"]))
            if isset(p, "firstmac"):
                nid = number(e.get("id"))
                put("firstmac", text(p["firstmac"]) if MAC.search(text(p["firstmac"]))
                    else f"00:50:{self.tenant:02x}:{nid // 512:02x}:{nid % 512:02x}:00")
            if isset(p, "qemu_options") and isset(p, "ro_qemu_options") and p["qemu_options"] != p["ro_qemu_options"]:
                put("qemu_options", text(p["qemu_options"]) or None)
            for k in ("qemu_version", "qemu_arch", "qemu_nic"):
                if isset(p, k):
                    put(k, text(p[k]) or None)
            for k in ("timos_line", "timos_license"):
                if isset(p, k) and p[k] != "":
                    put(k, text(p[k]))
            if isset(p, "management_address"):
                put("management_address", text(p["management_address"]) or None)
        elif kind == "docker":
            if size("ram", 1):
                put("ram", number(p["ram"]))
            if size("ethernet", 1) and number(e.get("ethernet")) != number(p["ethernet"]):
                put("ethernet", number(p["ethernet"]))
        return 0 if changed else 20026

    def delete_node(self, nid):
        e = self._node_el(nid)
        if e is not None:
            self._topology("nodes").remove(e)
        return 0

    def connect(self, nid, p):
        """{interface id: network id | "node:interface" (serial) | "" (unplug)} for one node."""
        nodes = self.nodes()
        m = nodes.get(number(nid))
        if m is None:
            return 20032
        nets = {text(e.get("id")) for e in self._all(self._topology("networks"), "network")}
        for iid, link in p.items():
            iid = number(iid)
            if link != "" and link is not None:
                if ":" not in text(link):
                    if text(link) not in nets:
                        return 20033
                    if iid not in m["eth"] or number(link) <= 0:
                        return 20034
                    self._iface(m["el"], iid, name=m["eth"][iid]["name"], type="ethernet", network_id=number(link))
                else:
                    rid, rif = (number(x) for x in text(link).split(":", 1))
                    other = nodes.get(rid)
                    if iid not in m["ser"] or other is None or rif not in other["ser"]:
                        return 20034
                    self._unserial(nodes, m, iid)
                    self._unserial(nodes, other, rif)
                    self._iface(m["el"], iid, type="serial", name=m["ser"][iid]["name"], remote_id=rid, remote_if=rif)
                    self._iface(other["el"], rif, type="serial", name=other["ser"][rif]["name"], remote_id=m["id"], remote_if=iid)
            else:
                if iid in m["ser"]:
                    self._unserial(nodes, m, iid)
                elif iid not in m["eth"]:
                    return 20035
                self._iface(m["el"], iid, drop=True)
        return 0

    def _unserial(self, nodes, m, iid):
        """The far end of a serial cable lets go when this end is moved or unplugged."""
        s = m["ser"].get(iid) or {}
        far = nodes.get(s.get("remote_id"))
        if far is not None:
            self._iface(far["el"], s["remote_if"], drop=True)
        self._iface(m["el"], iid, drop=True)

    def _iface(self, node_el, iid, drop=False, **attrs):
        old = next((i for i in node_el.findall("interface") if number(i.get("id")) == iid), None)
        if old is not None:
            node_el.remove(old)
        if not drop:
            ET.SubElement(node_el, "interface", {"id": str(iid), **{k: str(v) for k, v in attrs.items()}})

    def set_config(self, nid, data, boot=False):
        """`boot`: the device also starts with it (the editor's save; without it the text was kept and never given)."""
        if self._node_el(nid) is None:
            return 20024
        cfgs = self._objects("configs", True)
        for c in [c for c in cfgs.findall("config") if text(c.get("id")) == text(nid)]:
            cfgs.remove(c)
        if text(data) != "":
            ET.SubElement(cfgs, "config", {"id": text(nid)}).text = base64.b64encode(text(data).encode()).decode()
            if boot:
                self._node_el(nid).set("config", "1")
        else:
            self._node_el(nid).set("config", "0")
        return 0

    # ------------------------------------------------------------ networks
    def networks(self):
        """{id: network}; `count` is how many node interfaces sit on it."""
        counts = {}
        for m in self.nodes().values():
            for e in m["eth"].values():
                counts[e["network_id"]] = counts.get(e["network_id"], 0) + 1
        out = {}
        for e in self._all(self._topology("networks"), "network"):
            a = e.attrib
            if not a.get("type") or "id" not in a:
                continue
            nid = number(a["id"])
            count = counts.get(nid, 0)
            vis = a.get("visibility")
            vis = 0 if vis is None else (1 if number(vis) != 0 else vis)
            if a["type"].startswith("pnet") or count > 2:
                vis = 1
            left, top = _pos(a.get("left"), 1024), _pos(a.get("top"), 768)
            out[nid] = {"id": nid, "count": count, "left": left if left is not None else 0, "name": entities(a["name"]) if a.get("name") else f"Network {nid}",
                        "top": top if top is not None else 0, "type": a["type"], "visibility": vis,
                        "icon": a["icon"] if a.get("icon") and self.be.net_icon_ok(a["icon"]) else ("lan.png" if a["type"] == "bridge" else "cloud.png")}
        return out

    def _net_type_ok(self, t):
        """A listed type or a cloud id (nat, card:eth0): twinax's own export and a Cisco Modeling Labs file name those (Duet V-46)."""
        if t in self.be.network_types():
            return True
        import outside
        return outside.is_cloud_id(t)

    def add_network(self, p, postfix=False):
        if not isset(p, "type") or not self._net_type_ok(text(p["type"])):
            return 20021, None
        nets = self._topology("networks", True)
        nid = self._free(nets, "network")
        name = text(p.get("name"))
        if postfix and isset(p, "name"):
            name += str(nid)
        e = ET.SubElement(nets, "network", {"id": str(nid), "type": text(p["type"])})
        e.set("name", name if name != "" else f"Network {nid}")          # as given: the answers escape it (networks())
        left, top = _pos(p.get("left"), 1024), _pos(p.get("top"), 768)
        e.set("left", str(left if left is not None else 0))
        e.set("top", str(top if top is not None else 0))
        e.set("visibility", "1" if (isset(p, "visibility") and number(p["visibility"]) != 0) or text(p["type"]).startswith("pnet") else "0")
        e.set("icon", text(p["icon"]) if isset(p, "icon") and self.be.net_icon_ok(text(p["icon"])) else ("lan.png" if p["type"] == "bridge" else "cloud.png"))
        return 0, nid

    def edit_network(self, p):
        e = self._net_el(p.get("id"))
        if e is None:
            return 20023
        changed = False
        for k in ("left", "top"):
            if isset(p, k) and (p[k] == "" or re.fullmatch(r"[0-9]+", text(p[k]))):
                e.attrib.pop(k, None) if p[k] == "" else e.set(k, text(p[k]))
                changed = True
        if isset(p, "name"):
            e.attrib.pop("name", None) if p["name"] == "" else e.set("name", text(p["name"]))
            changed = True
        if isset(p, "visibility"):
            e.set("visibility", text(p["visibility"]))
            changed = True
        if isset(p, "type") and self._net_type_ok(text(p["type"])):
            e.set("type", text(p["type"]))
            changed = True
        if isset(p, "icon") and (p["icon"] == "" or self.be.net_icon_ok(text(p["icon"]))):
            was = e.get("icon") or ""
            e.attrib.pop("icon", None) if p["icon"] == "" else e.set("icon", text(p["icon"]))
            # a change of the icon alone is a change: only clearing it counted, so setting one answered a failure and
            # nothing was saved (audit 12-08, M84)
            changed = changed or was != text(p["icon"])
        return 0 if changed else False

    def delete_network(self, nid):
        e = self._net_el(nid)
        if e is None:
            return 20023
        for n in self._all(self._topology("nodes"), "node"):
            for i in [i for i in n.findall("interface") if text(i.get("network_id")) == text(nid)]:
                n.remove(i)
        self._topology("networks").remove(e)
        return 0

    def links(self):
        nodes = self.nodes()
        return {"ethernet": {i: n["name"] for i, n in self.networks().items()},
                "serial": {m["id"]: {i: f"{m['name']} {s['name']}" for i, s in m["ser"].items()} for m in nodes.values() if m["ser"]}}

    def topology(self):
        nodes, nets, out = self.nodes(), self.networks(), []
        for nid, m in nodes.items():
            for e in m["eth"].values():
                net = nets.get(e["network_id"])
                if not e["network_id"] or net is None or net["count"] == 0:
                    continue
                line = {"type": "ethernet", "source": f"node{nid}", "source_type": "node", "source_label": e["name"],
                        "destination": f"network{e['network_id']}", "destination_type": "network", "destination_label": ""}
                if net["count"] != 2 or net["type"].startswith("pnet") or number(net["visibility"]) == 1:
                    out.append(line)
                    continue
                for rid, r in nodes.items():                 # a hidden network with two ends: one cable, node to node
                    far = next((x for x in r["eth"].values() if x["network_id"] == e["network_id"]), None)
                    if far is not None:
                        if nid > rid:
                            out.append({**line, "destination": f"node{rid}", "destination_type": "node",
                                        "destination_label": far["name"], "network_id": e["network_id"]})
                        break
            for s in m["ser"].values():
                if s["remote_id"] and nid > s["remote_id"] and s["remote_id"] in nodes:
                    out.append({"type": "serial", "source": f"node{nid}", "source_type": "node", "source_label": s["name"],
                                "destination": f"node{s['remote_id']}", "destination_type": "node",
                                "destination_label": nodes[s["remote_id"]]["ser"].get(s["remote_if"], {}).get("name", ""), "network_id": 0})
        return out

    # ------------------------------------------------------------ text objects and pictures
    def texts(self):
        out = {}
        for e in self._all(self._objects("textobjects"), "textobject"):
            data = e.findtext("data") or ""
            if data == "" or "id" not in e.attrib or not re.fullmatch(r"[a-z0-9]+", e.get("type") or ""):
                continue
            out[number(e.get("id"))] = {"name": e.get("name") or "", "type": e.get("type"), "data": data}
        return out

    def add_text(self, p):
        if not isset(p, "data") or not isset(p, "type") or not re.fullmatch(r"[a-z0-9]+", text(p["type"])):
            return 20042, None
        t = self._objects("textobjects", True)
        tid = self._free(t, "textobject")
        e = ET.SubElement(t, "textobject", {"id": str(tid), "name": entities(p.get("name")), "type": text(p["type"])})
        ET.SubElement(e, "data").text = text(p["data"])
        return 0, tid

    def edit_text(self, p):
        e = next((e for e in self._all(self._objects("textobjects"), "textobject") if text(e.get("id")) == text(p.get("id"))), None)
        if e is None:
            return 20043
        changed = False
        if isset(p, "data") and p["data"] != "":
            (e.find("data") if e.find("data") is not None else ET.SubElement(e, "data")).text = text(p["data"])
            changed = True
        if isset(p, "name"):
            e.set("name", entities(p["name"]))
            changed = True
        return 0 if changed else False

    def delete_text(self, tid):
        t = self._objects("textobjects")
        for e in [e for e in self._all(t, "textobject") if text(e.get("id")) == text(tid)]:
            t.remove(e)
        return 0

    def pictures(self):
        out = {}
        for e in self._all(self._objects("pictures"), "picture"):
            try:
                data = base64.b64decode("".join((e.findtext("data") or "").split()))
            except (binascii.Error, ValueError):
                continue
            size = image_size(data)
            if not data or size is None or e.get("type") not in ("image/png", "image/jpeg") or "id" not in e.attrib:
                continue
            out[number(e.get("id"))] = {"name": e.get("name") or "", "type": e.get("type"), "width": size[0], "height": size[1],
                                        "map": e.findtext("map") or "", "data": data}
        return out

    def add_picture(self, p):
        data = p.get("data")
        if not isinstance(data, (bytes, bytearray)) or not data or image_size(data) is None or p.get("type") not in ("image/png", "image/jpeg"):
            return 20017
        pics = self._objects("pictures", True)
        pid = self._free(pics, "picture")
        w, h = image_size(data)
        e = ET.SubElement(pics, "picture", {"id": str(pid), "name": entities(p.get("name")), "type": p["type"], "width": str(w), "height": str(h)})
        ET.SubElement(e, "data").text = base64.b64encode(bytes(data)).decode()
        ET.SubElement(e, "map").text = text(p.get("map"))
        return 0

    def edit_picture(self, p):
        e = next((e for e in self._all(self._objects("pictures"), "picture") if text(e.get("id")) == text(p.get("id"))), None)
        if e is None:
            return 20018
        changed = False
        if isset(p, "map"):
            (e.find("map") if e.find("map") is not None else ET.SubElement(e, "map")).text = text(p["map"])
            changed = True
        if isset(p, "name"):
            e.set("name", entities(p["name"]))
            changed = True
        return 0 if changed else False

    def delete_picture(self, pid):
        pics = self._objects("pictures")
        for e in [e for e in self._all(pics, "picture") if text(e.get("id")) == text(pid)]:
            pics.remove(e)
        return 0

    def mapped(self, pic):
        """A picture's map with each link to {{NODE<n>}} turned into that node's console address, in place: the rest of
        the map (other areas, outside links, text) stays as stored, and a link to a node that is gone stays as written
        (the old platform kept only the node links: audit 12-08, M196)."""
        nodes = self.nodes()
        def one(mt):
            m = nodes.get(number(mt.group(3)))
            return f"{mt.group(1)}{mt.group(2)}{self.url(m)}{mt.group(2)}" if m is not None else mt.group(0)
        return re.sub(r"""(href=)(['"])[^'"]*?\{\{NODE\$?([0-9]+)\}\}[^'"]*\2""", one, pic["map"])

    # ------------------------------------------------------------ before a save
    def tidy(self):
        """What a save of the old API always did: a hidden network nothing is plugged into goes, an interface whose
        network or far end is gone goes, a start config of a node that is gone goes."""
        node_ids = {text(e.get("id")) for e in self._all(self._topology("nodes"), "node")}
        net_ids = {text(e.get("id")) for e in self._all(self._topology("networks"), "network")}
        for n in self._all(self._topology("nodes"), "node"):
            for i in list(n.findall("interface")):
                if (i.get("network_id") is not None and text(i.get("network_id")) not in net_ids) or \
                        (i.get("remote_id") is not None and text(i.get("remote_id")) not in node_ids):
                    n.remove(i)
        nets = self._topology("networks")
        used = {text(i.get("network_id")) for n in self._all(self._topology("nodes"), "node") for i in n.findall("interface")}
        for e in self._all(nets, "network"):
            if text(e.get("id")) not in used and number(e.get("visibility")) == 0 and not (e.get("type") or "").startswith("pnet"):
                nets.remove(e)
        cfgs = self._objects("configs")
        for c in [c for c in self._all(cfgs, "config") if text(c.get("id")) not in node_ids]:
            cfgs.remove(c)

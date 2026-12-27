"""EVE-NG lab files (.unl) held as an ElementTree: read, view as JSON-ready dicts, edit, write back.

The tree is the source of truth, so everything twinax does not model (configs, pictures, qemu options, attributes
added by other tools) survives a load/edit/save round-trip untouched.
"""
import re
import xml.etree.ElementTree as ET

# what XML 1.0 cannot hold (control characters, U+FFFE/U+FFFF, lone surrogates); ElementTree writes them as they are
NOT_XML = re.compile("[^\t\n\r\x20-퟿-�\U00010000-\U0010ffff]")
HEADER = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
NODE_KEYS = {"name", "icon", "left", "top", "ram", "cpu", "ethernet", "image", "console", "delay", "firstmac", "locked", "z",
             "management_address", "timos_line", "timos_license",      # a Nokia node's settings (brief L6d)
             "uuid",         # its machine UUID: a Nokia licence names the one of the VM it runs on (owner 12-25, Nokia's vSIM guide)
             "serial", "nvram", "idlepc", "qemu_arch", "qemu_nic", "qemu_options",   # the rest of EVE's device form
             "name_at"}      # where its name stands, put there by hand: "x,y" from under the device; "" = placed for it (12-24)
INT_KEYS = {"left", "top", "ram", "cpu", "ethernet", "delay", "z", "serial", "nvram"}
# what the device form offers; QEMU options are filtered again where the device starts (agent/launcher.py REFUSED_OPTS)
QEMU_ARCHS = {"", "i386", "x86_64"}
QEMU_NICS = {"", "virtio-net-pci", "e1000", "i82559er", "rtl8139", "e1000-82545em", "vmxnet3"}
# a node's port count (Ethernet, IOL serial groups): every listing builds a name per port in the one service process, and
# 2,000,000 took 25 s and 800 MB at each read of the lab (audit 12-13, B1-03); the app's own field stops at 128
MAX_PORTS = 128
MAX_IFACE = 255              # the highest interface id a device has (IOL: group + 16 * unit, Dynamips: 16 * slot + port)
# a count as the loosest of its readers takes it (int() takes "+5", " 5 " and "5_0", clusterspec._int "5x"); none is negative
_COUNT = re.compile(r"\s*\+?([\d_]+)")


class OpError(ValueError):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


def load(text):
    """A lab file's tree. A node that says more ports than MAX_PORTS (a file imported or edited by hand) is read with
    MAX_PORTS: every reader (engine, API, imports, the cluster's specs) builds one entry per port (B1-03)."""
    tree = ET.ElementTree(ET.fromstring(text.encode() if isinstance(text, str) else text))
    cap_ports(tree.getroot())
    return tree


def cap_ports(root):
    """No node of a lab read from a file has more than MAX_PORTS ports, whichever format the file is in (labstore.to_tree too)."""
    for n in root.iterfind("./topology/nodes/node"):
        for k in ("ethernet", "serial"):
            m = _COUNT.match(n.get(k) or "")
            said = m.group(1).replace("_", "").lstrip("0") if m else ""
            if len(said) > 9 or (said and int(said) > MAX_PORTS):      # (int() refuses a text of thousands of digits)
                n.set(k, str(MAX_PORTS))


def dump(tree):
    """The lab file's text; always one that load() reads back: a character XML cannot hold (an escape pasted from a
    terminal into a name) is written as U+FFFD, never as a file no reader opens (audit 12-13, B1-01 and B1-02: one such
    character through the API or the canvas left the lab unopenable)."""
    ET.indent(tree, "  ")
    return NOT_XML.sub("�", HEADER + ET.tostring(tree.getroot(), encoding="unicode") + "\n")


# ------------------------------------------------------------------ helpers
def _num(v, what):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError, OverflowError):      # OverflowError: "inf" (JSON's Infinity)
        raise OpError(400, f"{what} must be a number")


def _pos(v):
    """A position read from the file: a foreign or hand-edited value that is not a number counts as 0, as a missing one."""
    try:
        return _num(v or 0, "")
    except OpError:
        return 0


def _int(v, what):
    if isinstance(v, bool) or v is None:
        raise OpError(400, f"{what} must be a whole number")
    try:
        return int(v)
    except (TypeError, ValueError, OverflowError):      # OverflowError: JSON's Infinity
        raise OpError(400, f"{what} must be a whole number")


def _digits(v):
    """v (text read from the file) is ASCII digits: "²" passes isdigit(), not int()."""
    return bool(v) and v.isascii() and v.isdigit() and len(v) <= 18       # (int() refuses one of over 4,300)


def _whole(v):
    """v is written as a whole number: ASCII digits, at most one leading '-' ("²" and "--5" pass isdigit(), not int(); nor
    does int() take one of over 4,300 digits: no number of a lab has 18)."""
    t = (v or "").removeprefix("-")
    return t.isascii() and t.isdigit() and len(t) <= 18


def _drawn(v):
    """A network's visibility as a number: 0 hides it, as the canvas reads the text: nothing, or any way to write zero."""
    try:
        return 0 if float(v.strip() or 0) == 0 else 1
    except ValueError:
        return 1


def _by_id(container, tag, i):
    """The item whose id is i, or None. Not an XPath predicate: an id read from the file may hold a quote."""
    return next((e for e in container.findall(tag) if e.get("id") == str(i)), None)


def _child(parent, tag):
    c = parent.find(tag)
    if c is None:
        c = ET.SubElement(parent, tag)
    return c


def _box(root, top, tag, make):
    """The container top/tag. Looking up never adds it (an empty stand-in when the file has none), so a refused edit
    leaves the file byte-identical; make=True, only where an edit is about to add an item, creates it."""
    if make:
        return _child(_child(root, top), tag)
    e = root.find(f"{top}/{tag}")
    return e if e is not None else ET.Element(tag)


def _nodes(root, make=False):
    return _box(root, "topology", "nodes", make)


def _networks(root, make=False):
    return _box(root, "topology", "networks", make)


def _texts(root, make=False):
    return _box(root, "objects", "textobjects", make)


def _get(container, tag, i, what):
    e = container.find(f"{tag}[@id='{_int(i, what)}']")
    if e is None:
        raise OpError(400, f"no {what} {i}")
    return e


def _next_id(container, tag):
    return max([int(e.get("id")) for e in container.findall(tag) if _digits(e.get("id"))] or [0]) + 1


def _given_id(container, tag, op):
    """The id an undo asks for (the one the item had before it was deleted), when it is free; the next id otherwise. An id
    asked for that is taken is refused: the restore would put the item, and its cables, under another item's id."""
    if op.get("id") is None:
        return _next_id(container, tag)
    i = _int(op.get("id"), "id")
    if i < 1 or any(e.get("id") == str(i) for e in container.findall(tag)):
        raise OpError(409, "it cannot come back: its place was taken in the meantime")
    return i


def _unplug(node_el, iface_el):
    """Remove an interface. The node's last one gone, the old indent inside it goes too: ET.indent leaves it, the file
    would keep `<node ...>\\n  </node>` while the YAML lab writes `<node .../>` (labcorpus counts that text as a fact)."""
    node_el.remove(iface_el)
    if not len(node_el) and not (node_el.text or "").strip():
        node_el.text = None


def _members(root, net_id):
    """(node element, interface element) pairs attached to network net_id."""
    out = []
    for n in _nodes(root).findall("node"):
        for i in n.findall("interface"):
            if i.get("network_id") == str(net_id):
                out.append((n, i))
    return out


def _drop_network(root, net_id):
    for n, i in _members(root, net_id):
        _unplug(n, i)
    nets = _networks(root)
    e = _by_id(nets, "network", net_id)
    if e is not None:
        nets.remove(e)


def _tidy_hidden(root, net_id):
    """A hidden point-to-point bridge with fewer than two ends is a dead link: remove it."""
    e = _by_id(_networks(root), "network", net_id)
    if e is not None and e.get("visibility") == "0" and len(_members(root, net_id)) < 2:
        _drop_network(root, net_id)


def _peer(i):
    """(remote_id, remote_if) of a serial cable end, or None when the interface holds no serial cable."""
    rid, rif = i.get("remote_id") or "", i.get("remote_if") or "0"      # a missing remote_if reads as 0, as clusterspec does
    if i.get("type") != "serial" or not (_digits(rid) and _digits(rif) and int(rid)):
        return None
    return int(rid), int(rif)


def _pointing(root, node_id, iface_id=None):
    """(node element, interface element, (remote_id, remote_if)) of every serial half that points at node_id (at its
    iface_id only, when given)."""
    return [(n, i, _peer(i)) for n in _nodes(root).findall("node") for i in n.findall("interface")
            if _peer(i) and _peer(i)[0] == int(node_id) and (iface_id is None or _peer(i)[1] == int(iface_id))]


def _drop_far(root, node_id, iface_id=None):
    """Remove every serial half that points at node_id (at its iface_id only, when given): the far end of a cable whose
    near end is going away would otherwise point at nothing. -> the cables dropped, as serial_link's a/b, for an undo."""
    gone = []
    for n, i, p in _pointing(root, node_id, iface_id):
        _unplug(n, i)
        gone.append({"a": {"node": int(node_id), "iface": p[1]},
                     "b": {"node": _was(n.get("id")), "iface": _was(i.get("id")), "iface_name": i.get("name")}})
    return gone


def _detach(root, node_el, iface_id):
    """Free one port: its network end (a hidden bridge left with one end goes too), or both halves of its serial cable."""
    i = node_el.find(f"interface[@id='{iface_id}']")
    gone = _drop_far(root, node_el.get("id"), iface_id) if _digits(node_el.get("id")) else []
    if i is None:
        return gone
    for g in gone:
        g["a"]["iface_name"] = i.get("name")
    if not any(c is i for c in node_el):              # a hand-made half pointing at itself went with the far halves
        return gone
    net = i.get("network_id")
    _unplug(node_el, i)
    if net and net != "0":
        _tidy_hidden(root, net)
    return gone


def _attach(root, node_el, iface_id, iface_name, net_id, itype="ethernet"):
    _detach(root, node_el, iface_id)
    i = ET.SubElement(node_el, "interface")
    i.set("id", str(iface_id))
    i.set("name", str(iface_name or iface_id))
    i.set("type", itype)
    i.set("network_id", str(net_id))


# ------------------------------------------------------------------ view
def _iface_view(i):
    """An interface as the view shows it. A serial cable (IOL/Dynamips) has no network: the file keeps the other end on
    the interface itself (`remote_id`, `remote_if`), shown as ints only when the file has them as whole numbers. A
    network_id that is not one names no network the view has: 0, as a missing one."""
    net = i.get("network_id")
    f = {"name": i.get("name"), "type": i.get("type"), "network_id": int(net) if _whole(net) else 0}
    for k in ("remote_id", "remote_if"):
        if _whole(i.get(k)):
            f[k] = int(i.get(k))
    return f


def view(tree):
    """A node, network, interface or text whose id is not a whole number from 0 is left out (no op can name it, and callers
    sort and int() the keys); the file keeps it as it is."""
    root = tree.getroot()
    nodes, nets, texts = {}, {}, {}
    for n in _nodes(root).findall("node"):
        if not _digits(n.get("id")):
            continue
        d = dict(n.attrib)
        d["id"] = int(d["id"])
        for k in ("left", "top"):
            if _whole(d.get(k)):
                d[k] = int(d[k])
        d["interfaces"] = {int(i.get("id")): _iface_view(i) for i in n.findall("interface") if _whole(i.get("id"))}
        nodes[d["id"]] = d
    for e in _networks(root).findall("network"):
        if not _digits(e.get("id")):
            continue
        d = dict(e.attrib)
        d["id"] = int(d["id"])
        for k in ("left", "top", "visibility"):
            if _whole(d.get(k)):
                d[k] = int(d[k])
            elif k == "visibility" and k in d:
                d[k] = _drawn(d[k])
        nets[d["id"]] = d
    obj = root.find("objects")
    for e in (obj.find("textobjects").findall("textobject") if obj is not None and obj.find("textobjects") is not None else []):
        if not _digits(e.get("id")):
            continue
        d = dict(e.attrib)
        d["id"] = int(d["id"])
        data = e.find("data")
        d["data"] = (data.text or "") if data is not None else ""
        texts[d["id"]] = d
    return {"name": root.get("name"), "id": root.get("id"), "nodes": nodes, "networks": nets, "texts": texts}


def startup_config(tree, nid):
    """The startup config the lab file keeps for node `nid` (EVE-NG's <objects><configs><config id=N>, base64), as
    text, or None when it has none; bytes that are not UTF-8 come back as bytes, never with replacement characters
    (review 1, minor). Only read: the lab file is never rewritten for it (step 7, day0files)."""
    import base64, binascii
    obj = tree.getroot().find("objects")
    cfgs = obj.find("configs") if obj is not None else None
    if cfgs is None:
        return None
    for c in cfgs.findall("config"):
        if c.get("id") == str(int(nid)):
            raw = (c.text or "").strip()
            if not raw:
                return None
            try:
                data = base64.b64decode("".join(raw.split()), validate=True)
            except (binascii.Error, ValueError):
                return raw                                    # an old file with the text as it is: kept as it is
            try:
                return data.decode("utf-8")
            except UnicodeDecodeError:
                return data
    return None


# ------------------------------------------------------------------ edits
def _was(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return v


def apply(tree, op, prev=None):
    """`prev`: a dict the caller gives to learn the values an attribute edit replaced (the event's `prev`); left empty by
    edits that add or remove things."""
    root = tree.getroot()
    kind = op.get("op")
    out = dict(op)
    if kind == "move":
        if "node" in op:
            e = _get(_nodes(root), "node", op["node"], "node")
        elif "network" in op:
            e = _get(_networks(root), "network", op["network"], "network")
        else:
            raise OpError(400, "move needs node or network")
        left, top = str(_num(op.get("left"), "left")), str(_num(op.get("top"), "top"))
        if prev is not None:
            prev.update(left=_was(e.get("left")), top=_was(e.get("top")))
        e.set("left", left)
        e.set("top", top)
    elif kind == "move_many":
        was, items = [], op.get("items") or []
        for it in items:      # every item checked first, in move's order: a bad one leaves the lab as it was
            if it.get("kind") not in ("node", "network"):
                raise OpError(400, "move_many items are nodes or networks")
            _get(_nodes(root) if it["kind"] == "node" else _networks(root), it["kind"], it.get("id"), it["kind"])
            _num(it.get("left"), "left")
            _num(it.get("top"), "top")
        for it in items:
            sub = {"op": "move", it["kind"]: it.get("id"), "left": it.get("left"), "top": it.get("top")}
            p = {}
            apply(tree, sub, p)
            was.append({"kind": it.get("kind"), "id": it.get("id"), **p})
        if prev is not None and was:
            prev["items"] = was
    elif kind == "set_node":
        e = _get(_nodes(root), "node", op.get("id"), "node")
        attrs = op.get("attrs") or {}
        bad = set(attrs) - NODE_KEYS
        if bad:
            raise OpError(400, "cannot change " + ", ".join(sorted(bad)))
        new = {k: str(_num(v, k)) if k in INT_KEYS else str(v) for k, v in attrs.items()}
        if "ethernet" in new and not 0 <= int(new["ethernet"]) <= MAX_PORTS:
            raise OpError(400, f"ports must be between 0 and {MAX_PORTS}")
        if "serial" in new and not 0 <= int(new["serial"]) <= 16:
            raise OpError(400, "serial port groups must be between 0 and 16")
        if "nvram" in new and not 1 <= int(new["nvram"]) <= 65536:
            raise OpError(400, "NVRAM must be between 1 and 65536 KB")
        if "delay" in new and not 0 <= int(new["delay"]) <= 3600:
            raise OpError(400, "the boot delay must be between 0 and 3600 seconds")
        if new.get("name_at") and not re.fullmatch(r"-?\d{1,4},-?\d{1,4}", new["name_at"]):
            raise OpError(400, "a name's place is two whole numbers, such as 0,40")
        if "uuid" in new and not re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", new["uuid"]):
            raise OpError(400, "a machine UUID is 32 hexadecimal digits in groups of 8, 4, 4, 4 and 12, such as "
                               "a8812f3e-a90d-4de3-8a5e-6e44001e35f6")
        if "uuid" in new:
            new["uuid"] = new["uuid"].lower()
        if new.get("idlepc") and not re.fullmatch(r"0x[0-9a-fA-F]{1,16}", new["idlepc"]):
            raise OpError(400, "the idle-PC value is a hexadecimal number such as 0x60a4f5c4")
        if new.get("qemu_arch", "") not in QEMU_ARCHS or new.get("qemu_nic", "") not in QEMU_NICS:
            raise OpError(400, "unknown QEMU architecture or network card")
        # longer than any shipped definition's (macos_simple_kvm: ~520); the agent's REFUSED_OPTS is the real filter
        if len(new.get("qemu_options", "")) > 4096 or any(c in new.get("qemu_options", "") for c in "\r\n\0"):
            raise OpError(400, "QEMU options are one line of at most 4096 characters")
        if prev is not None and new:
            prev["attrs"] = {k: _was(e.get(k)) if k in INT_KEYS else e.get(k) for k in new}
        for k, v in new.items():
            e.set(k, v)
    elif kind == "add_node":
        # whole nodes built by live.py (EVE-NG's attribute set); ids are chosen there, a taken id is refused
        nodes, items = _nodes(root), op.get("nodes") or []
        taken = {e.get("id") for e in nodes.findall("node")}
        if not items or any(str(it.get("id")) in taken for it in items):
            raise OpError(400, "node id already in use")
        if len({str(it.get("id")) for it in items}) < len(items):     # two new nodes under one id: one would be lost
            raise OpError(400, "node id given twice")
        ids = [_int(it.get("id"), "node id") for it in items]       # before any is added: none or all
        if any("ethernet" in it and not 0 <= _num(it["ethernet"], "ports") <= MAX_PORTS for it in items):
            raise OpError(400, f"ports must be between 0 and {MAX_PORTS}")
        nodes = _nodes(root, make=True)
        for it in items:
            e = ET.SubElement(nodes, "node")
            for k, v in it.items():
                e.set(k, str(v))
        out["ids"] = ids
    elif kind == "delete_node":
        nid = _int(op.get("id"), "node")
        e = _get(_nodes(root), "node", nid, "node")
        nets = [i.get("network_id") for i in e.findall("interface")]
        names = {_was(i.get("id")): i.get("name") for i in e.findall("interface")}
        own = [{"a": {"node": nid, "iface": _was(i.get("id")), "iface_name": i.get("name")},
                "b": {"node": nid, "iface": _peer(i)[1], "iface_name": names.get(_peer(i)[1])}}
               for i in e.findall("interface")
               if _peer(i) and _peer(i)[0] == nid and _digits(i.get("id")) and int(i.get("id")) < _peer(i)[1]]
        _nodes(root).remove(e)
        for net in nets:
            if net and net != "0":
                _tidy_hidden(root, net)
        far = _drop_far(root, nid)                    # the other halves of its serial cables would point at nothing
        for g in far:
            g["a"]["iface_name"] = names.get(g["a"]["iface"])
        if far or own:
            out["serial"] = own + far
        obj = root.find("objects")
        cfgs = obj.find("configs") if obj is not None else None
        if cfgs is not None:
            for c in cfgs.findall(f"config[@id='{nid}']"):
                cfgs.remove(c)
    elif kind == "add_network":
        # every value is checked before the lab is touched: a refused add leaves nothing behind (not even <networks>)
        nid = _given_id(_networks(root), "network", op)
        left, top = _num(op.get("left", 0), "left"), _num(op.get("top", 0), "top")
        vis = _int(op.get("visibility", 1), "visibility")
        e = ET.SubElement(_networks(root, make=True), "network")
        for k, v in (("id", nid), ("type", op.get("type") or "bridge"), ("name", op.get("name") or f"Net-{nid}"),
                     ("left", left), ("top", top), ("visibility", vis), ("icon", op.get("icon") or "lan.png")):
            e.set(k, str(v))
        out["id"] = nid
    elif kind == "delete_network":
        nid = _int(op.get("id"), "network")
        _get(_networks(root), "network", nid, "network")
        _drop_network(root, nid)
    elif kind == "attach":
        if op.get("type") == "serial":               # a serial port on a network is the malformed shape `link` refuses too
            raise OpError(400, "a serial cable has no network: make it with serial_link")
        e = _get(_nodes(root), "node", op.get("node"), "node")
        net = _int(op.get("network"), "network")
        _get(_networks(root), "network", net, "network")
        _attach(root, e, _int(op.get("iface"), "iface"), op.get("iface_name"), net, op.get("type") or "ethernet")
    elif kind == "detach":
        e = _get(_nodes(root), "node", op.get("node"), "node")
        gone = _detach(root, e, _int(op.get("iface"), "iface"))
        if gone:
            out["serial"] = gone                     # the serial cable it ended, both halves: serial_link brings it back
    elif kind == "link":
        a, b = op.get("a") or {}, op.get("b") or {}
        if "serial" in (a.get("type"), b.get("type")):
            raise OpError(400, "a serial cable has no network: make it with serial_link")
        na, nb = _get(_nodes(root), "node", a.get("node"), "node"), _get(_nodes(root), "node", b.get("node"), "node")
        ia, ib = _int(a.get("iface"), "iface"), _int(b.get("iface"), "iface")
        if na is nb and ia == ib:
            raise OpError(400, "cannot link an interface to itself")
        # id and position worked out before anything is added: a bad position in the file counts as 0, never a half-done link
        nid = _next_id(_networks(root), "network")
        left = (_pos(na.get("left")) + _pos(nb.get("left"))) // 2
        top = (_pos(na.get("top")) + _pos(nb.get("top"))) // 2
        e = ET.SubElement(_networks(root, make=True), "network")
        for k, v in (("id", nid), ("type", "bridge"), ("name", f"Net-{na.get('name')}iface_{ia}"),
                     ("left", left), ("top", top), ("visibility", 0), ("icon", "lan.png")):
            e.set(k, str(v))
        _attach(root, na, ia, a.get("iface_name"), nid, a.get("type") or "ethernet")
        _attach(root, nb, ib, b.get("iface_name"), nid, b.get("type") or "ethernet")
        out["network"] = nid
    elif kind == "serial_link":
        # EVE keeps a serial cable (IOL, Dynamips) as two halves, each on its own port: type="serial", remote_id and
        # remote_if name the other end, no network. Every check runs before the first write.
        ends = []
        for end in (op.get("a") or {}, op.get("b") or {}):
            n = _get(_nodes(root), "node", end.get("node"), "node")
            iid = _int(end.get("iface"), "iface")
            if (end.get("type") or "serial") != "serial":
                raise OpError(400, "both ends of a serial cable are serial ports")
            i = n.find(f"interface[@id='{iid}']")
            if i is not None and i.get("type") != "serial":
                raise OpError(400, f"interface {iid} of {n.get('name') or 'node ' + n.get('id')} is not a serial port")
            # free: no half of its own (a free port EVE wrote as remote_id="0" counts as none), and no half points at it
            if (i is not None and (_peer(i) or (i.get("network_id") or "0") != "0")) or _pointing(root, n.get("id"), iid):
                raise OpError(409, f"interface {iid} of {n.get('name') or 'node ' + n.get('id')} already has a cable: unplug it first")
            ends.append((n, iid, end.get("iface_name") or (i.get("name") if i is not None else None) or iid, i))
        (na, ia, _, _), (nb, ib, _, _) = ends
        if na is nb and ia == ib:
            raise OpError(400, "cannot link an interface to itself")
        for (n, iid, name, old), (far, fif, _, _) in (ends, ends[::-1]):
            if old is not None:
                n.remove(old)
            ET.SubElement(n, "interface", {"id": str(iid), "name": str(name), "type": "serial",
                                           "remote_id": far.get("id"), "remote_if": str(fif)})
    elif kind == "serial_unlink":
        e = _get(_nodes(root), "node", op.get("node"), "node")
        iid = _int(op.get("iface"), "iface")
        i = e.find(f"interface[@id='{iid}']")
        if i is None or i.get("type") != "serial" or not _peer(i):
            raise OpError(400, f"interface {iid} of {e.get('name') or 'node ' + e.get('id')} has no serial cable")
        out["a"], out["b"] = ({"node": int(e.get("id")), "iface": iid, "iface_name": i.get("name")},
                              {"node": _peer(i)[0], "iface": _peer(i)[1]})
        far = _nodes(root).find(f"node[@id='{_peer(i)[0]}']")
        fi = far.find(f"interface[@id='{_peer(i)[1]}']") if far is not None else None
        if fi is not None:
            out["b"]["iface_name"] = fi.get("name")
        _detach(root, e, iid)
    elif kind == "unlink":
        nid = _int(op.get("network"), "network")
        _get(_networks(root), "network", nid, "network")
        _drop_network(root, nid)
    elif kind == "add_text":
        tid = _given_id(_texts(root), "textobject", op)
        e = ET.SubElement(_texts(root, make=True), "textobject")
        e.set("id", str(tid))
        e.set("name", str(op.get("name") or f"txt {tid}"))
        e.set("type", str(op.get("type") or "text"))
        ET.SubElement(e, "data").text = str(op.get("data") or "")
        out["id"] = tid
    elif kind == "set_text":
        e = _get(_texts(root), "textobject", op.get("id"), "text")
        if prev is not None:
            prev.update({k: e.get(k) for k in ("name", "type") if k in op})
            if "data" in op:
                prev["data"] = _child(e, "data").text or ""
        for k in ("name", "type"):
            if k in op:
                e.set(k, str(op[k]))
        if "data" in op:
            _child(e, "data").text = str(op["data"])
    elif kind == "delete_text":
        t = _texts(root)
        t.remove(_get(t, "textobject", op.get("id"), "text"))
    elif kind == "set_config":
        # a device's saved config and whether it boots from it (cfgrunner.py owns the rule): {"items": [{"id", "data"?, "boot"?}]}
        import cfgrunner
        try:
            out = cfgrunner.set_config(tree, op, prev)
        except ValueError as e:
            raise OpError(400, str(e))
    else:
        raise OpError(400, f"unknown op {kind!r}")
    return out

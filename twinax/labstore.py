"""twinax's lab store: one readable YAML file per lab (schema: labyaml/SCHEMA.md, `version: 1`); `.unl` is import/export.

A Lab holds the same element tree `unl.py` has always held, so `view()`, `apply()` and `startup_config()` give exactly
what `unl` gives (the code that produces those shapes is `unl`'s own), and nothing in a lab can be lost between the two
formats: the YAML file is a lossless rendering of that tree. What has a place in the schema is written readably (nodes,
interfaces, networks, start configs as plain text, text objects as their HTML, pictures with their maps, metadata);
anything else (an element or attribute twinax does not know) is kept under `extra:` with its position, never dropped.
"""
import base64
import binascii
import copy
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter

import onewriter
import unl
from labyaml.yamlsub import Flow, YamlError, dumps, loads

SCHEMA = 1
HEADER = "# twinax lab file, schema version 1 (twinax/labyaml/SCHEMA.md)"
OpError = unl.OpError
META_KEYS = ("author", "description", "version", "body", "scripttimeout", "lock")


class LabFormatError(ValueError):
    pass


# ------------------------------------------------------------------ small helpers
def _own_text(e):
    """An element's own text when it carries something. Whitespace between child elements is layout (what unl.dump's
    indenting writes); inside an element with no children it is kept, whatever the element: ET.indent leaves it, so a
    .unl keeps it (other tools leave `<textobjects>\\n      </textobjects>` when the last object goes) and labcorpus counts it."""
    t = e.text
    if not t or (not t.strip() and len(e)):
        return None
    return t


def _tailed(e):
    """Text after the element (mixed content). Only _gen keeps it, so such an element is always kept whole."""
    return bool(e.tail and e.tail.strip())


def _leaf(e):
    """No children and no text, not even whitespace: an element that is only its attributes (interface, network)."""
    return len(e) == 0 and not e.text and not _tailed(e)


def _simple(e):
    """No attributes and no children: an element that is only its text (description, data, map, ...)."""
    return len(e) == 0 and not e.attrib and not _tailed(e)


def _b64_text(t):
    """The UTF-8 text a base64 string holds, when writing that text back as base64 gives the very same string."""
    if not t:
        return None
    try:
        b = base64.b64decode(t, validate=True)
        s = b.decode("utf-8")
    except (binascii.Error, ValueError):
        return None
    return s if base64.b64encode(b).decode("ascii") == t else None


def _b64(s):
    return base64.b64encode(s.encode("utf-8")).decode("ascii")


def _s(v, where):
    """A YAML value as the attribute text it stands for (YAML may read `1024` as a number; the lab keeps text)."""
    if isinstance(v, str):
        return v
    if v is True or v is False:
        return "1" if v else "0"
    if isinstance(v, int):
        return str(v)
    if v is None:
        return ""
    raise LabFormatError(f"{where}: expected a value, got a {type(v).__name__}")


def _map(v, where):
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise LabFormatError(f"{where}: expected a mapping")
    return v


def _seq(v, where):
    if v is None:
        return []
    if not isinstance(v, list):
        raise LabFormatError(f"{where}: expected a list")
    return v


def _keys(d, allowed, where):
    bad = [k for k in d if k not in allowed]
    if bad:
        raise LabFormatError(f"{where}: unknown key {bad[0]!r} (allowed: {', '.join(sorted(allowed))})")


# ------------------------------------------------------------------ tree -> YAML document
def _gen(e, at=None):
    """Any element, kept whole (used for what the schema has no place for)."""
    g = {} if at is None else {"at": at}
    g["tag"] = e.tag
    if e.attrib:
        g["attrs"] = Flow(e.attrib)
    t = e.text
    if t is not None and (len(e) == 0 or t.strip()):
        g["text"] = t
    if len(e):
        g["children"] = [_gen(c) for c in e]
    if e.tail and e.tail.strip():                             # mixed content: text after the element is kept too
        g["tail"] = e.tail
    return g


def _attrs(e, reserved, d, ex):
    for k, v in e.attrib.items():
        if k in reserved:                                     # a name the schema uses for itself: kept aside
            ex.setdefault("attrs", Flow())[k] = v
        else:
            d[k] = v


def _close(e, d, ex, els):
    t = _own_text(e)
    if t is not None:
        ex["text"] = t
    if els:
        ex["elements"] = els
    if ex:
        d["extra"] = ex
    return d


def _node_doc(e, cabled=()):
    d, ex, ifs, els = {}, {}, [], []
    _attrs(e, ("interfaces", "extra"), d, ex)
    for i, c in enumerate(e):
        if c.tag == "interface" and _leaf(c):
            # an end of a `links:` cable: its network_id is said by the link (one source of truth)
            ifs.append(Flow({k: v for k, v in c.attrib.items() if k != "network_id"}) if c in cabled else Flow(c.attrib))
        else:
            els.append(_gen(c, i))
    if ifs:
        d["interfaces"] = ifs
    return _close(e, d, ex, els)


def _network_doc(e):
    return Flow(e.attrib) if _leaf(e) else None


def _text_doc(e):
    d, ex, els, got = {}, {}, [], False
    _attrs(e, ("data", "html", "extra"), d, ex)
    for i, c in enumerate(e):
        if c.tag == "data" and not got and _simple(c):
            got = True
            t = c.text or ""
            h = _b64_text(t)
            if h is None:
                d["data"] = t
            else:
                d["html"] = h                                 # the .unl keeps the HTML as base64: shown as itself
        else:
            els.append(_gen(c, i))
    return _close(e, d, ex, els)


def _picture_doc(e):
    d, ex, els, seen = {}, {}, [], []
    _attrs(e, ("data", "base64", "map", "extra"), d, ex)
    for i, c in enumerate(e):
        if c.tag in ("data", "map") and c.tag not in seen and _simple(c):
            seen.append(c.tag)
            t = c.text or ""
            if c.tag == "map":
                d["map"] = t
            elif len(t) > 76 and not any(ch.isspace() for ch in t):
                d["base64"] = "\n".join(t[j:j + 76] for j in range(0, len(t), 76)) + "\n"
            else:
                d["data"] = t
        else:
            els.append(_gen(c, i))
    if seen == ["map", "data"]:
        ex["order"] = seen
    return _close(e, d, ex, els)


def _config_doc(e):
    if len(e):
        return None
    d, ex = {}, {}
    _attrs(e, ("text", "crlf", "raw", "extra"), d, ex)
    raw = e.text or ""
    s = _b64_text(raw)
    if s is None:
        d["raw"] = raw                                        # not canonical base64 (an old file, other bytes): as is
    else:
        lf = s.replace("\r\n", "\n")
        if lf != s and "\r" not in lf and lf.replace("\n", "\r\n") == s:
            d["text"], d["crlf"] = lf, True                   # every line ends CRLF: kept by the marker
        else:
            d["text"] = s
    if ex:
        d["extra"] = ex
    return d


def _list_doc(c, tag, item, skip=()):
    items, ex, els = [], {}, []
    for i, e in enumerate(c):
        if e in skip:                                         # written elsewhere (links); still counted by `at`
            continue
        v = item(e) if e.tag == tag and not _tailed(e) else None
        if v is None:
            els.append(_gen(e, i))
        else:
            items.append(v)
    if c.attrib:
        ex["attrs"] = Flow(c.attrib)
    t = _own_text(c)
    if t is not None:
        ex["text"] = t
    if els:
        ex["elements"] = els
    return {"items": items, "extra": ex} if ex else items


def _box_doc(e, parts, skip=()):
    """A container of named parts (topology, objects): each part once, in the order found; the rest kept whole."""
    d, ex, els, seen = {}, {}, [], []
    for i, c in enumerate(e):
        if c.tag in parts and c.tag not in seen and not _tailed(c):
            seen.append(c.tag)
            d[c.tag] = _list_doc(c, *parts[c.tag], skip=skip)
        else:
            els.append(_gen(c, i))
    if seen != [t for t in parts if t in seen]:
        ex["order"] = seen
    if e.attrib:
        ex["attrs"] = Flow(e.attrib)
    return _close(e, d, ex, els)


def _digits(i):
    return bool(i) and i.isascii() and i.isdigit()


def _cables(root, topo):
    """The point-to-point cables `links:` shows: {network element: [("node:iface", interface element)] * 2}. A network
    is one when it is hidden (visibility 0), its id is used once, exactly two interfaces anywhere in the lab name it,
    and each end can be named back exactly: a node name used once (no ':'), an interface name used once on that node,
    `network_id` its last attribute (so it comes back last). Anything else stays under `networks:` as it is."""
    nodes, nets = topo.find("nodes"), topo.find("networks")
    if nodes is None or nets is None or _tailed(nodes) or _tailed(nets):    # (then they are not the parts written)
        return {}
    refs = Counter(i.get("network_id") for i in root.iter("interface"))
    ids = Counter(n.get("id") for n in root.iter("network"))
    want = {n.get("id"): n for n in nets if n.tag == "network" and _leaf(n) and n.get("visibility") == "0"
            and _digits(n.get("id")) and ids[n.get("id")] == 1 and refs[n.get("id")] == 2 and "endpoints" not in n.attrib}
    if not want:
        return {}
    names = Counter(n.get("name") for n in nodes if n.tag == "node")
    ends = {}
    for n in nodes:
        if n.tag != "node" or _tailed(n):                     # a node kept whole keeps its network_ids itself
            continue
        name, inames = n.get("name"), None
        for c in n:
            net = c.get("network_id") if c.tag == "interface" else None
            if net not in want:
                continue
            inames = inames or Counter(x.get("name") for x in n if x.tag == "interface")
            ok = (_leaf(c) and name and ":" not in name and names[name] == 1 and c.get("name") is not None
                  and inames[c.get("name")] == 1 and list(c.attrib)[-1] == "network_id")
            ends.setdefault(net, []).append((f"{name}:{c.get('name')}", c) if ok else None)
    return {want[i]: e for i, e in ends.items() if len(e) == 2 and None not in e}


def _nid(e):
    i = e.get("id")
    return int(i) if _digits(i) else -1


def _merge(nets, links):
    """Where links go back among networks when the file does not say: by id (each list keeps its own order)."""
    out, j = [], 0
    for n in nets:
        while j < len(links) and _nid(links[j]) < _nid(n):
            out.append(links[j])
            j += 1
        out.append(n)
    return out + links[j:]


def _topology_doc(root, e):
    cab = _cables(root, e)
    if not cab:
        return _box_doc(e, TOPOLOGY)
    cabled = {c for ends in cab.values() for _, c in ends}
    d = _box_doc(e, {"nodes": ("node", lambda n: _node_doc(n, cabled)), "networks": TOPOLOGY["networks"]}, skip=cab)
    items = [n for n in e.find("networks") if n.tag == "network" and _leaf(n)]    # what _list_doc took as items
    lk = [n for n in items if n in cab]
    links = [{"endpoints": [s for s, _ in cab[n]], **n.attrib} for n in lk]
    if _merge([n for n in items if n not in cab], lk) != items:
        links = {"items": links, "extra": {"at": [k for k, n in enumerate(items) if n in cab]}}
    out = {}
    for k, v in d.items():
        if k == "networks":
            if v != []:                                       # only cables: no empty `networks: []` beside them
                out[k] = v
            out["links"] = links
        elif k != "extra":
            out[k] = v
    if "extra" in d:
        out["extra"] = d["extra"]
    return out


TOPOLOGY = {"nodes": ("node", _node_doc), "networks": ("network", _network_doc)}
OBJECTS = {"textobjects": ("textobject", _text_doc), "pictures": ("picture", _picture_doc),
           "configs": ("config", _config_doc)}
ROOT_PARTS = ("description", "body", "topology", "objects")


def to_doc(root):
    if root.tag != "lab":
        raise LabFormatError(f"not a lab file (root element <{root.tag}>)")
    doc, meta, ex, els, seen, parts = {"version": SCHEMA}, {}, {}, [], [], {}
    a = dict(root.attrib)
    if "id" in a:
        doc["id"] = a.pop("id")
    if "name" in a:
        doc["name"] = a.pop("name")
    for k, v in a.items():
        if k in ("description", "body"):
            ex.setdefault("attrs", Flow())[k] = v
        else:
            meta[k] = v
    for i, c in enumerate(root):
        if c.tag in seen or c.tag not in ROOT_PARTS or _tailed(c):
            els.append(_gen(c, i))
        elif c.tag in ("description", "body"):
            if not _simple(c):
                els.append(_gen(c, i))
                continue
            seen.append(c.tag)
            meta[c.tag] = c.text or ""
        else:
            seen.append(c.tag)
            parts[c.tag] = _topology_doc(root, c) if c.tag == "topology" else _box_doc(c, OBJECTS)
    if seen != [t for t in ROOT_PARTS if t in seen]:
        ex["order"] = seen
    if meta:
        doc["meta"] = meta
    doc.update(parts)
    return _close(root, doc, ex, els)


# ------------------------------------------------------------------ YAML document -> tree
def _ungen(g, where):
    g = _map(g, where)
    _keys(g, {"at", "tag", "attrs", "text", "children", "tail"}, where)
    if not isinstance(g.get("tag"), str) or not g["tag"]:
        raise LabFormatError(f"{where}: an element needs a tag")
    e = ET.Element(g["tag"])
    for k, v in _map(g.get("attrs"), where + ".attrs").items():
        e.set(str(k), _s(v, f"{where}.attrs.{k}"))
    if "text" in g:
        e.text = _s(g["text"], where + ".text")
    for j, c in enumerate(_seq(g.get("children"), where + ".children")):
        e.append(_ungen(c, f"{where}.children[{j}]"))
    if "tail" in g:
        e.tail = _s(g["tail"], where + ".tail")
    return e


def _extra(d, where, allowed=("attrs", "text", "elements")):
    ex = _map(d.get("extra"), where + ".extra")
    _keys(ex, set(allowed), where + ".extra")
    return ex


def _order(ex, present, where):
    order = ex.get("order", present)
    if not (type(order) is list and all(type(t) is str for t in order)) or sorted(order) != sorted(present):
        raise LabFormatError(f"{where}.extra.order must list exactly: {', '.join(present)}")
    return order


def _finish(e, kids, ex, where):
    """Put the kept-whole elements back at the places they had, then the element's own text and set-aside attributes."""
    for j, g in enumerate(_seq(ex.get("elements"), where + ".extra.elements")):
        at = _map(g, where).get("at")
        if not isinstance(at, int) or isinstance(at, bool) or not 0 <= at <= len(kids):
            raise LabFormatError(f"{where}.extra.elements[{j}]: `at` must be a place from 0 to {len(kids)}")
        kids.insert(at, _ungen(g, f"{where}.extra.elements[{j}]"))
    for k, v in _map(ex.get("attrs"), where + ".extra.attrs").items():
        e.set(str(k), _s(v, f"{where}.extra.attrs.{k}"))
    if "text" in ex:
        e.text = _s(ex["text"], where + ".extra.text")
    e.extend(kids)
    return e


def _adict(d, reserved, where):
    """The attributes a YAML mapping gives (its reserved keys left out), as text. `where` is a callable: the place is
    only spelled out for an error (reading a big lab calls this for every node and interface)."""
    if type(d) is not dict:
        if d is None:
            return {}
        raise LabFormatError(f"{where()}: expected a mapping")
    try:
        return {k: v if type(v) is str else _s(v, k) for k, v in d.items() if k not in reserved}
    except LabFormatError as e:
        raise LabFormatError(f"{where()}.{e}") from None


def _set_attrs(e, d, reserved, where):
    e.attrib.update(_adict(d, reserved, lambda: where))


def _node_tree(d, where):
    d = _map(d, where)
    e = ET.Element("node", _adict(d, ("interfaces", "extra"), lambda: where))
    kids = [ET.Element("interface", _adict(i, (), lambda: f"{where}.interfaces[{j}]"))
            for j, i in enumerate(_seq(d.get("interfaces"), where))]
    return _finish(e, kids, _extra(d, where), where) if "extra" in d else (e.extend(kids) or e)


def _network_tree(d, where):
    return ET.Element("network", _adict(d, (), lambda: where))


def _text_tree(d, where):
    d = _map(d, where)
    e = ET.Element("textobject")
    _set_attrs(e, d, ("data", "html", "extra"), where)
    if "data" in d and "html" in d:
        raise LabFormatError(f"{where}: give `data` or `html`, not both")
    kids = []
    if "html" in d:
        kids.append(ET.Element("data"))
        kids[0].text = _b64(_s(d["html"], where + ".html"))
    elif "data" in d:
        kids.append(ET.Element("data"))
        kids[0].text = _s(d["data"], where + ".data")
    return _finish(e, kids, _extra(d, where), where)


def _picture_tree(d, where):
    d = _map(d, where)
    e = ET.Element("picture")
    _set_attrs(e, d, ("data", "base64", "map", "extra"), where)
    if "data" in d and "base64" in d:
        raise LabFormatError(f"{where}: give `data` or `base64`, not both")
    ex = _extra(d, where, ("attrs", "text", "elements", "order"))
    if ex.get("order", ["data", "map"]) not in (["data", "map"], ["map", "data"]):
        raise LabFormatError(f"{where}.extra.order: [map, data] or [data, map]")
    data = mp = None
    if "base64" in d:
        data = ET.Element("data")
        data.text = "".join(_s(d["base64"], where + ".base64").split())
    elif "data" in d:
        data = ET.Element("data")
        data.text = _s(d["data"], where + ".data")
    if "map" in d:
        mp = ET.Element("map")
        mp.text = _s(d["map"], where + ".map")
    kids = [mp, data] if ex.get("order") == ["map", "data"] else [data, mp]
    return _finish(e, [k for k in kids if k is not None], ex, where)


def _config_tree(d, where):
    d = _map(d, where)
    e = ET.Element("config")
    _set_attrs(e, d, ("text", "crlf", "raw", "extra"), where)
    if ("text" in d) == ("raw" in d):
        raise LabFormatError(f"{where}: a config needs `text` or `raw` (one of them)")
    if "raw" in d:
        e.text = _s(d["raw"], where + ".raw")
    else:
        s = _s(d["text"], where + ".text")
        if d.get("crlf"):
            s = s.replace("\n", "\r\n")
        e.text = _b64(s)
    return _finish(e, [], _extra(d, where, ("attrs",)), where)


def _list_tree(tag, v, item_tag, item, where, place=None):
    e = ET.Element(tag)
    if isinstance(v, dict):
        _keys(v, {"items", "extra"}, where)
        items, ex = _seq(v.get("items"), where + ".items"), _extra(v, where)
    else:
        items, ex = _seq(v, where), {}
    kids = [item(x, f"{where}[{j}]") for j, x in enumerate(items)]
    if place:
        kids = place(kids)                                    # the links go back among the networks first
    return _finish(e, kids, ex, where)


def _place(nets, links, at):
    if at is None:
        return _merge(nets, links)
    total = len(nets) + len(links)
    if not (isinstance(at, list) and len(at) == len(links) and all(type(k) is int and 0 <= k < total for k in at)
            and at == sorted(set(at))):
        raise LabFormatError(f"topology.links.extra.at: {len(links)} places from 0 to {total - 1}, in order")
    a, b, s = iter(nets), iter(links), set(at)
    return [next(b) if k in s else next(a) for k in range(total)]


def _topology_tree(d):
    """`links:` are networks too: each goes back among the networks (by id, or at `extra.at`), and its two ends get
    its id as their network_id."""
    d = _map(d, "topology")
    if "links" not in d:
        return _box_tree("topology", d, T_TOPOLOGY, "topology")
    v, d = d["links"], {k: x for k, x in d.items() if k != "links"}
    at = None
    if isinstance(v, dict):
        _keys(v, {"items", "extra"}, "topology.links")
        ex = _map(v.get("extra"), "topology.links.extra")
        _keys(ex, {"at"}, "topology.links.extra")
        v, at = v.get("items"), ex.get("at")
    links, ends = [], []
    for j, x in enumerate(_seq(v, "topology.links")):
        w = f"topology.links[{j}]"
        x = _map(x, w)
        ep = x.get("endpoints")
        if not (isinstance(ep, list) and len(ep) == 2 and all(isinstance(s, str) and ":" in s for s in ep)):
            raise LabFormatError(f"{w}.endpoints: two `node:interface` names")
        e = ET.Element("network", _adict(x, ("endpoints",), lambda: w))
        if not _digits(e.get("id")):
            raise LabFormatError(f"{w}: a link needs its network id (a whole number)")
        links.append(e)
        ends.append((w, e.get("id"), ep))
    d.setdefault("networks", [])
    topo = _box_tree("topology", d, T_TOPOLOGY, "topology", {"networks": lambda kids: _place(kids, links, at)})
    ids = Counter(n.get("id") for n in topo.find("networks") if n.tag == "network")
    nodes = topo.find("nodes")
    byname, ports = {}, {}                                    # ports: a node's interfaces by name, gathered once (Duet B-408)
    for n in nodes if nodes is not None else []:
        if n.tag == "node":
            byname.setdefault(n.get("name"), []).append(n)
    for w, i, ep in ends:
        if ids[i] != 1:
            raise LabFormatError(f"{w}: network id {i} is used more than once")
        for s in ep:
            node, _, iface = s.partition(":")
            ns = byname.get(node, [])
            if len(ns) != 1:
                raise LabFormatError(f"{w}: {'no' if not ns else 'more than one'} node named {node!r}")
            if node not in ports:
                ports[node] = {}
                for c in ns[0]:
                    if c.tag == "interface":
                        ports[node].setdefault(c.get("name"), []).append(c)
            fs = ports[node].get(iface, [])
            if len(fs) != 1:
                raise LabFormatError(f"{w}: node {node!r} has {'no' if not fs else 'more than one'} interface {iface!r}")
            if fs[0].get("network_id") is not None:
                raise LabFormatError(f"{w}: {s} is already on network {fs[0].get('network_id')}")
            fs[0].set("network_id", i)
    return topo


def _box_tree(tag, d, parts, where, place=None):
    d = _map(d, where)
    _keys(d, set(parts) | {"extra"}, where)
    ex = _extra(d, where, ("attrs", "text", "elements", "order"))
    present = [t for t in parts if t in d]
    order = _order(ex, present, where)
    e = ET.Element(tag)
    kids = [_list_tree(t, d[t], parts[t][0], parts[t][1], f"{where}.{t}", (place or {}).get(t)) for t in order]
    return _finish(e, kids, ex, where)


T_TOPOLOGY = {"nodes": ("node", _node_tree), "networks": ("network", _network_tree)}
T_OBJECTS = {"textobjects": ("textobject", _text_tree), "pictures": ("picture", _picture_tree),
             "configs": ("config", _config_tree)}


def to_tree(doc):
    if not isinstance(doc, dict):
        raise LabFormatError("not a twinax lab file")
    v = doc.get("version")
    if v != SCHEMA:
        if isinstance(v, int) and not isinstance(v, bool) and v > SCHEMA:
            raise LabFormatError(f"lab file version {v} is newer than this twinax reads ({SCHEMA}): update twinax")
        raise LabFormatError(f"not a twinax lab file (version {v!r}, expected {SCHEMA})")
    _keys(doc, {"version", "id", "name", "meta", "topology", "objects", "extra", "beside"}, "lab")
    root = ET.Element("lab")
    for k in ("name", "id"):
        if k in doc:
            root.set(k, _s(doc[k], k))
    meta = _map(doc.get("meta"), "meta")
    _set_attrs(root, meta, ("description", "body"), "meta")
    ex = _extra(doc, "lab", ("attrs", "text", "elements", "order"))
    # (a <lab> attribute named topology or objects is in meta too: only description and body come from there)
    present = [t for t in ROOT_PARTS if (t in meta if t in ("description", "body") else t in doc)]
    order = _order(ex, present, "lab")
    kids = []
    for t in order:
        if t in ("description", "body"):
            c = ET.Element(t)
            c.text = _s(meta[t], "meta." + t)
        else:
            c = _topology_tree(doc[t]) if t == "topology" else _box_tree(t, doc[t], T_OBJECTS, t)
        kids.append(c)
    root = _finish(root, kids, ex, "lab")
    unl.cap_ports(root)                                       # as a .unl: 100 million ports said took the server's memory (Duet B-407)
    return root


# ------------------------------------------------------------------ the Lab
def _insert_part(parent, tag, order):
    """The child `tag`, made at its usual place among `order` when missing (so the file keeps its usual layout)."""
    c = parent.find(tag)
    if c is not None:
        return c
    c = ET.Element(tag)
    after = order[:order.index(tag)]
    at = 0
    for i, k in enumerate(parent):
        if k.tag in after:
            at = i + 1
    parent.insert(at, c)
    return c


def _pictures_el(root, make=False):
    if make:
        return _insert_part(_insert_part(root, "objects", list(ROOT_PARTS)), "pictures", list(OBJECTS))
    obj = root.find("objects")
    return obj.find("pictures") if obj is not None else None


def _intval(v, what, lo=None):
    i = unl._int(v, what)
    if lo is not None and i < lo:
        raise OpError(400, f"{what} must be {lo} or more")
    return i


def _check_b64(v):
    if not isinstance(v, str) or not v:
        raise OpError(400, "picture data must be base64 text")
    try:
        base64.b64decode("".join(v.split()), validate=True)
    except (binascii.Error, ValueError):
        raise OpError(400, "picture data must be base64 text")
    return v


class Lab:
    def __init__(self, tree):
        if isinstance(tree, ET.Element):
            tree = ET.ElementTree(tree)
        if tree.getroot().tag != "lab":
            raise LabFormatError(f"not a lab file (root element <{tree.getroot().tag}>)")
        self.tree = tree
        self.beside = {}                                      # an exported file's `beside:` (labfile.py); never in a lab kept here

    # -- the shapes every caller already uses (unl's own code makes them)
    def view(self):
        return unl.view(self.tree)

    def startup_config(self, nid):
        return unl.startup_config(self.tree, nid)

    # -- what unl.view does not show
    def meta(self):
        r = self.tree.getroot()
        out = {}
        for k in META_KEYS:
            if k in ("description", "body"):
                c = r.find(k)
                out[k] = None if c is None else (c.text or "")
            else:
                out[k] = r.get(k)
        return out

    def pictures(self):
        out = {}
        pics = _pictures_el(self.tree.getroot())
        for e in pics.findall("picture") if pics is not None else []:
            if not unl._whole(e.get("id")):                   # left out, as unl.view leaves out such a node or text
                continue
            d = dict(e.attrib)
            for k in ("id", "width", "height"):
                if unl._whole(d.get(k)):
                    d[k] = int(d[k])
            for k in ("data", "map"):
                c = e.find(k)
                d[k] = (c.text or "") if c is not None else ""
            out[d.get("id")] = d
        return out

    # -- edits
    def apply(self, op, prev=None):
        kind = op.get("op")
        if kind == "set_meta":
            return self._set_meta(op, prev)
        if kind in ("add_picture", "set_picture", "delete_picture"):
            return self._picture(kind, op, prev)
        # A refused edit leaves the lab exactly as it was. unl can refuse halfway: every op may first make the empty
        # <topology>/<nodes>/<objects>... it looks in, and add_network (a bad visibility leaves an empty <network/>
        # that breaks view()), add_node and move_many can stop after changing part of the lab.
        root = self.tree.getroot()
        topo, obj = root.find("topology"), root.find("objects")
        boxes = [b for b in (root, topo, obj) if b is not None]
        deep = kind in ("move_many", "add_network", "add_node", "link") and topo is not None
        if deep:
            boxes += [b for b in (topo.find("nodes"), topo.find("networks")) if b is not None]
        keep = [(e, list(e), dict(e.attrib)) for b in boxes
                for e in ([b] + (list(b) if deep and b.tag in ("nodes", "networks") else []))]
        try:
            return unl.apply(self.tree, op, prev)
        except Exception:
            for e, kids, attrs in keep:
                e[:] = kids
                e.attrib.clear()
                e.attrib.update(attrs)
            if prev is not None:
                prev.clear()
            raise

    def _set_meta(self, op, prev):
        root = self.tree.getroot()
        attrs = op.get("attrs") or {}
        bad = set(attrs) - set(META_KEYS)
        if bad:
            raise OpError(400, "cannot change " + ", ".join(sorted(bad)))
        new = {}
        for k, v in attrs.items():
            if v is None:                                     # None removes it (an undo of a first set)
                new[k] = None
            elif k == "scripttimeout":
                new[k] = str(_intval(v, k, 0))
            elif k == "lock":
                if str(v) not in ("0", "1", "True", "False"):
                    raise OpError(400, "lock must be 0 or 1")
                new[k] = "1" if str(v) in ("1", "True") else "0"
            else:
                new[k] = str(v)
        if prev is not None and new:
            was = self.meta()
            prev["attrs"] = {k: was[k] for k in new}
        for k, v in new.items():
            if k in ("description", "body"):
                c = root.find(k)
                if v is None:
                    if c is not None:
                        root.remove(c)
                else:
                    _insert_part(root, k, list(ROOT_PARTS)).text = v
            elif v is None:
                root.attrib.pop(k, None)
            else:
                root.set(k, v)
        return dict(op)

    def _picture(self, kind, op, prev):
        root = self.tree.getroot()
        out = dict(op)
        if kind == "add_picture":
            # everything checked first: a refused add leaves no <objects><pictures/> or half-made <picture> behind
            data = _check_b64(op.get("data"))
            size = {k: str(_intval(op[k], k, 0)) for k in ("width", "height") if op.get(k) is not None}
            pics = _pictures_el(root)
            pid = unl._given_id(ET.Element("pictures") if pics is None else pics, "picture", op)
            pics = _pictures_el(root, make=True)
            e = ET.SubElement(pics, "picture")
            e.set("id", str(pid))
            e.set("name", str(op.get("name") or f"picture {pid}"))
            e.set("type", str(op.get("type") or "image/png"))
            e.attrib.update(size)
            ET.SubElement(e, "data").text = data
            if op.get("map") is not None:
                ET.SubElement(e, "map").text = str(op["map"])
            out["id"] = pid
            return out
        pics = _pictures_el(root)
        if pics is None:
            raise OpError(400, f"no picture {op.get('id')}")
        e = unl._get(pics, "picture", op.get("id"), "picture")
        if kind == "delete_picture":
            if prev is not None:                              # pictures are not in view(): the undo needs them here
                prev.update({k: v for k, v in e.attrib.items() if k != "id"})
                for k in ("data", "map"):
                    c = e.find(k)
                    if c is not None:
                        prev[k] = c.text or ""
            pics.remove(e)
            return out
        new = {}
        for k in ("name", "type"):
            if k in op:
                new[k] = str(op[k])
        for k in ("width", "height"):
            if k in op:
                new[k] = str(_intval(op[k], k, 0))
        if "data" in op:
            new["data"] = _check_b64(op["data"])
        if "map" in op:
            new["map"] = str(op["map"])
        if prev is not None:
            for k in new:
                if k in ("data", "map"):
                    c = e.find(k)
                    prev[k] = None if c is None else (c.text or "")
                else:
                    prev[k] = e.get(k)
        for k, v in new.items():
            if k in ("data", "map"):
                c = e.find(k)
                if c is None:
                    c = ET.SubElement(e, k)
                c.text = v
            else:
                e.set(k, v)
        return out

    # -- text forms
    def to_yaml(self):
        doc = to_doc(self.tree.getroot())
        return dumps({**doc, "beside": self.beside} if self.beside else doc, HEADER)

    def to_unl(self):
        return unl.dump(copy.deepcopy(self.tree))             # unl.dump re-indents: never on the live tree


def from_yaml(text):
    try:
        doc = loads(text)
        lab = Lab(to_tree(doc))
        lab.beside = _map(doc.get("beside"), "beside")
        return lab
    except LabFormatError:
        raise
    except YamlError as e:
        raise LabFormatError(str(e)) from None
    except (ValueError, TypeError, KeyError, RecursionError) as e:  # a hand-made file no check above foresaw
        raise LabFormatError(f"cannot read this lab file ({type(e).__name__}: {e})") from None


def _is_xml(raw):
    """Does the file begin as XML (the `.unl` format)? A UTF-8 byte-order mark in front is still XML: such a file was
    refused as "not a .unl lab file" and sent to the other format's reader (audit 12-08, M85)."""
    return raw.removeprefix(b"\xef\xbb\xbf").lstrip()[:1] == b"<"


def _parse(raw, path):
    if _is_xml(raw):
        try:
            return Lab(unl.load(raw))
        except ET.ParseError as e:
            raise LabFormatError(f"{path}: {e}") from None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise LabFormatError(f"{path}: not UTF-8 ({e})") from None
    try:
        return from_yaml(text)
    except LabFormatError as e:
        raise LabFormatError(f"{path}: {e}") from None


def read(path):
    """A lab from its YAML file, or from a `.unl` (import)."""
    with open(path, "rb") as f:
        return _parse(f.read(), path)


def parse(data, name="the file"):
    """A lab from the bytes of a lab file in either format. LabFormatError (a ValueError) says what is wrong with it."""
    return _parse(data.encode() if isinstance(data, str) else data, name)


def tree(path):
    """The element tree of the lab file at `path`, as unl.py's functions take it."""
    return read(path).tree


def text(t):
    """The lab file's text for an element tree."""
    try:
        return Lab(t).to_yaml()
    except RecursionError:                                  # a hostile file nested thousands deep: refused, nothing written
        raise LabFormatError("the lab is nested too deep to save") from None


_HEAD_ID = re.compile(r"""^id:[ \t]*["']?([0-9a-fA-F-]{36})["']?(?:[ \t]+#.*|[ \t]*)\r?$""", re.M)
_HEAD_XML = re.compile(r'<lab\s[^>]*\bid="([0-9a-fA-F-]{36})"')


def id_of(path):
    """The lab's id without reading the whole file: it stands at the file's head (a top-level `id:`, which nothing inside
    the file can look like: everything else is indented); one moved further down by hand is still found. Or None."""
    with open(path, encoding="utf-8", errors="ignore") as f:
        head = f.read(4096)
        if head.lstrip("\ufeff \t\r\n")[:1] == "<":         # a lab still in the older format under the new name
            while "<lab" in head and ">" not in head[head.index("<lab"):] and len(head) < 1 << 20 and (more := f.read(65536)):
                head += more
            m = _HEAD_XML.search(head)
        else:
            m = _HEAD_ID.search(head, 0, head.rfind("\n") + 1) or _HEAD_ID.search(head + f.read())
    return m.group(1) if m else None


def _atomic(path, text, new=False):
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".lab-", suffix=".twinax.tmp", dir=d)       # (labpath.TEMP)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        except FileNotFoundError:
            os.chmod(tmp, 0o644)
        onewriter.publish(tmp, path, new)             # new: the name is taken in one step, never over a file that is there
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def write(lab, path, new=False):
    """The lab as its YAML file (atomic: a reader sees the old file or the new one, never half of one). new=True: only
    under a name that is free (FileExistsError, nothing changed, when it is taken)."""
    if str(path).lower().endswith(".unl"):
        raise ValueError("labstore.write writes YAML lab files; a .unl is made only by export_unl")
    _atomic(path, text(lab.tree), new)


def export_unl(lab, path):
    try:
        text = lab.to_unl()
    except RecursionError:
        raise LabFormatError("the lab is nested too deep to save")
    _atomic(path, text)


# ------------------------------------------------------------------ one-time conversion
def _diff(a, b, where, out):
    if a.tag != b.tag:
        out.append(f"{where}: element <{a.tag}> became <{b.tag}>")
        return
    for k in sorted(set(a.attrib) | set(b.attrib)):
        if a.get(k) != b.get(k):
            out.append(f"{where}@{k}")
    if _own_text(a) != _own_text(b):
        out.append(f"{where} text")
    if (a.tail or "").strip() and a.tail != b.tail or (b.tail or "").strip() and a.tail != b.tail:
        out.append(f"{where} text after it")
    if len(a) != len(b):
        out.append(f"{where}: {len(a)} child elements became {len(b)}")
        return
    seen = {}
    for x, y in zip(a, b):
        seen[x.tag] = seen.get(x.tag, 0) + 1
        _diff(x, y, f"{where}/{x.tag}[{seen[x.tag]}]", out)


def lost_between(tree_a, tree_b):
    """What differs between two lab trees (tag, attribute, text, child order); [] when they hold the same lab."""
    out = []
    _diff(tree_a.getroot(), tree_b.getroot(), "/lab", out)
    return out


def convert_unl(src, dst):
    """Write the `.unl` at src as the YAML lab file dst (src is left as it is). Returns what could not be carried:
    [] when dst reads back to the very same lab. An existing dst is never overwritten."""
    with open(src, "rb") as f:
        raw = f.read()
    if not _is_xml(raw):
        raise LabFormatError(f"{src}: not a .unl lab file")
    lab = _parse(raw, src)
    write(lab, dst, new=True)                         # two conversions that pick one name: the second is refused
    try:
        back = read(dst)
        lost = lost_between(lab.tree, back.tree)
        for what, a, b in (("view", lab.view(), back.view()), ("meta", lab.meta(), back.meta()),
                           ("pictures", lab.pictures(), back.pictures())):
            if a != b:
                lost.append(what)
        for nid in lab.view()["nodes"]:
            if isinstance(nid, int) and lab.startup_config(nid) != back.startup_config(nid):
                lost.append(f"startup config of node {nid}")
    except BaseException:
        os.unlink(dst)                                        # not a converted lab: a retry must not meet it
        raise
    return lost

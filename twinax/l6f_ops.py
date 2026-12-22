"""The lab ops of brief L6f, in the one place every lab edit goes through (engine.Lab.apply calls `apply`).

  set_meta            the lab's details (l6f_labmeta checks them; labstore writes them)
  add_picture,        a picture and its clickable map (l6f_picmaps checks the image and writes the map in its safe form;
  set_picture,        labstore stores them in the lab file)
  delete_picture
  set_switch          a built-in switch's settings: {id, attrs: {switchports | dlcis | vcs | serial | ethernet}} (l6f_switches)
  set_network         a network's name and, on an Open vSwitch network, its settings: {id, attrs} (l6f_ovs)

The details and pictures are written by labstore.Lab.apply (imported only for them); every other op goes to unl.apply
exactly as the engine called it before. A refused op raises unl.OpError (code, sentence). `prev` gets the values an
edit replaced (the event's `prev`, which Undo uses).

A picture's bytes (up to 8 MiB) never ride in an event: the engine delivers and keeps `shown(op)`, the op without its
`data` (pages fetch GET /lab/picture?id=), and only its replay list holds the whole op until the next save. The bytes a
delete_picture or a set_picture replaced are kept here, by lab and digest, and its `prev` names them (`kept`): an undo
sends add_picture / set_picture with that `kept` in place of `data`."""
import collections, hashlib, threading

import l6f_labmeta
import l6f_ovs
import l6f_picmaps
import l6f_switches
import unl

OWN = ("set_switch", "set_network")
PICTURES = ("add_picture", "set_picture", "delete_picture")
OPS = OWN + ("set_meta",) + PICTURES
BAD = (l6f_labmeta.Bad, l6f_picmaps.Bad, l6f_switches.Bad, l6f_ovs.Bad)
KEEP_BYTES = 64 << 20                    # replaced pictures kept for an undo, oldest dropped first past this much
GONE = "this picture's earlier bytes are no longer kept: add it again from its file"
_kept = collections.OrderedDict()        # (lab id, sha256 hex) -> base64 text
_kept_lock = threading.Lock()


def shown(op):
    """The op as an event carries it (delivered to every page and kept in the lab's history): a picture op without its
    bytes, a config edit without its text. Every other op as it is."""
    if isinstance(op, dict) and op.get("op") in PICTURES and "data" in op:
        return {k: v for k, v in op.items() if k != "data"}
    return without_config(op)


def without_config(d):
    """A config edit (or the values it replaced) without the config's text, with its size instead: the whole old and
    new text went into every event, 500 of them kept per lab and each sent to every open page: memory grew with large
    configs, and the passwords inside configs reached the activity stream (audit 12-08, M71). The text is read through
    the config route, by who may read it."""
    if isinstance(d, dict) and isinstance(d.get("config"), str):
        return {**{k: v for k, v in d.items() if k != "config"}, "config_size": len(d["config"])}
    return d


def _keep(lab_id, data):
    key = hashlib.sha256(data.encode("ascii", "replace")).hexdigest()
    with _kept_lock:
        _kept[(lab_id, key)] = data
        _kept.move_to_end((lab_id, key))
        total = sum(len(v) for v in _kept.values())
        while total > KEEP_BYTES and len(_kept) > 1:
            total -= len(_kept.popitem(last=False)[1])
    return key


def _kept_data(lab_id, key):
    with _kept_lock:
        return _kept.get((lab_id, str(key)))


def _node_dict(e):
    d = dict(e.attrib)
    d["interfaces"] = {int(i.get("id")): dict(i.attrib) for i in e.findall("interface") if unl._digits(i.get("id") or "")}   # "²" passes isdigit(), not int()
    return d


def _set(e, new, prev, keep_empty=()):
    if prev is not None and new:
        prev["attrs"] = {k: e.get(k) for k in new}
    for k, v in new.items():
        if v in (None, "") and k not in keep_empty:
            e.attrib.pop(k, None)
        else:
            e.set(k, str(v))


def apply(tree, op, prev=None):
    if not isinstance(op, dict):
        raise unl.OpError(400, "op missing")
    kind = op.get("op")
    root = tree.getroot() if hasattr(tree, "getroot") else tree
    try:
        if kind == "set_switch":
            e = unl._get(unl._nodes(root), "node", op.get("id"), "node")
            new = l6f_switches.check_attrs(_node_dict(e), op.get("attrs") or {})
            _set(e, new, prev)
            return {**op, "attrs": new}
        if kind == "set_network":
            e = unl._get(unl._networks(root), "network", op.get("id"), "network")
            new = l6f_ovs.check_attrs(dict(e.attrib), op.get("attrs") or {})
            _set(e, new, prev)
            return {**op, "attrs": new}
        if kind == "set_meta":
            op = {**op, "attrs": l6f_labmeta.check_meta(op.get("attrs"))}
        elif kind in ("add_picture", "set_picture"):
            if op.get("kept") is not None and op.get("data") is None:      # an undo: the bytes this server kept
                data = _kept_data(root.get("id") or "", op["kept"])
                if data is None:
                    raise unl.OpError(409, GONE)
                op = {**op, "data": data}
            op = l6f_picmaps.check_op({k: v for k, v in op.items() if k != "kept"})
    except BAD as err:
        raise unl.OpError(400, str(err))
    if kind in ("set_meta",) + PICTURES:
        import labstore
        out = labstore.Lab(tree).apply(op, prev)
        if prev is not None and kind in PICTURES and isinstance(prev.get("data"), str) and prev["data"]:
            prev["kept"] = _keep(root.get("id") or "", prev.pop("data"))   # the event's prev names the bytes, never holds them
        if prev is not None and kind == "set_meta" and (prev.get("attrs") or {}).get("body"):
            prev["attrs"]["body"] = l6f_labmeta.sanitize_body(prev["attrs"]["body"])   # a body stored unchecked never reaches a page
        return out
    return unl.apply(tree, op, prev)

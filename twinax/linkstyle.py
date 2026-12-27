"""A cable's look (F10): what a link style may hold, checked in one place. The style is drawn by the canvas only; it never
touches the lab file the start path reads, so a style change can never stop a lab from starting.

    color  "#rrggbb" or "" (the theme's cable colour)      width  0 (default) to 8
    dash   "" (solid), "dashed", "dotted", "dashdot"        shape  "" (the lab's default), "straight", "curved", "orthogonal"
    bend   -300..300 px, how far a curved cable bows (0 = automatic: the canvas lays it out, curved-links-PLAN.md)
The key "lab" holds only the lab's default shape for cables with none of their own. Unset (owner 12-20): a cable alone
between its two ends is straight, several between the same two are curved.
    label  up to 64 characters, shown at the cable's middle
"""
import re

DASHES = ("", "dashed", "dotted", "dashdot")
SHAPES = ("", "straight", "curved", "orthogonal")
LABEL_MAX = 64


class StyleError(ValueError):
    pass


def clean(body):
    """The request body -> the style to store ({} = back to the default look). Raises StyleError with a sentence."""
    color = str(body.get("color") or "")
    if color and not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise StyleError("colour must look like #e11d48")
    try:
        width, bend = int(body.get("width") or 0), int(round(float(body.get("bend") or 0)))
    except (TypeError, ValueError):
        raise StyleError("width and bend are whole numbers")
    dash, shape = str(body.get("dash") or ""), str(body.get("shape") or "")
    if not 0 <= width <= 8:
        raise StyleError("width is 1 to 8")
    if dash not in DASHES:
        raise StyleError("line is solid, dashed, dotted or dash-dot")
    if shape not in SHAPES:
        raise StyleError("a cable is straight, curved or at right angles")
    if not -300 <= bend <= 300:
        raise StyleError("bend is -300 to 300")
    label = re.sub(r"[\x00-\x1f\x7f]", " ", str(body.get("label") or "")).strip()
    if len(label) > LABEL_MAX:
        raise StyleError(f"a label is at most {LABEL_MAX} characters")
    out = {"color": color, "width": width, "dash": dash, "shape": shape, "bend": bend if shape in ("", "curved") else 0, "label": label}
    return out if any(out.values()) else {}


# ---------------------------------------------------------------- a style is a lab operation (review 2026-12-02)
# Keyed by the cable's own identity, never by its two devices (two parallel cables between the same devices shared
# "node1|node2", so styling one styled both):
#   network<id>                    a cable (the hidden bridge of exactly two ports)
#   node<n>:<iface>|network<id>    one port's line to a visible network
# Styles saved under the old keys ("node1|node2", "node1|network3", either order) are moved on the next write to every
# cable they were drawn on, so nothing is dropped; an old key that matches no cable is kept as it is.
import json, os, re as _re, tempfile

KEY = _re.compile(r"lab|network\d+|node\d+:\d+\|network\d+")


def _cables(view):
    """[(key, [old keys that drew it], a cable's two ends or None)] for every cable and port-to-network line of the lab view."""
    by = {}
    for nid, n in (view.get("nodes") or {}).items():
        for i, f in (n.get("interfaces") or {}).items():
            if f.get("network_id"):
                by.setdefault(int(f["network_id"]), []).append((int(nid), int(i)))
    out = []
    for wid, w in (view.get("networks") or {}).items():
        m = by.get(int(wid), [])
        if int(w.get("visibility") or 0) == 0 and len(m) == 2:
            (a, i), (b, j) = sorted(m)
            out.append((f"network{wid}", [f"node{a}|node{b}", f"node{b}|node{a}"], f"{a}:{i}|{b}:{j}"))
        else:
            for n, i in m:
                out.append((f"node{n}:{i}|network{wid}", [f"node{n}|network{wid}", f"network{wid}|node{n}"], None))
    return out


def migrate(styles, view):
    """The styles with every old pair key moved to the cables it was drawn on (a cable's own style wins). A cable's style
    names its two ends (`ends`; lib/linkstyles.js reads it too): the number of a deleted cable is given again, and the new
    one took the old one's colour and label (Duet B-326). A deleted cable's own style stays: an undo brings that cable back."""
    out, used = dict(styles or {}), set()
    for key, olds, ends in _cables(view):
        if ends and isinstance(out.get(key), dict) and out[key].get("ends", ends) != ends:
            del out[key]
        for old in olds:
            if old in (styles or {}):
                used.add(old)
                out.setdefault(key, styles[old])
                break
        if ends and isinstance(out.get(key), dict) and out[key]:
            out[key] = {**out[key], "ends": ends}
    for old in used:
        out.pop(old, None)
    return out


def side_path(lab, user, cookie):
    """The lab's twinax data file (auto.lab_file's path): <data>/labs/<lab uuid>.json."""
    import core
    return f"{core.DATA}/labs/{core.lab_uuid(core.need_lab(user), cookie)}.json"


def _store():
    """The one lock and reader of the lab's data file, shared with every other writer of it (auto.py: groups, schedules,
    git settings): a second lock let two writers lose each other's update (Fable, round 2)."""
    import auto
    return auto.lock, auto.load


def _save(path, d):
    """Written whole under a unique temp name in the same folder, then put in place: never a half-written file, and never
    the temp name another writer uses. Not over a file that could not be read (Duet V-28)."""
    import auto
    auto.refuse_unread(path, d)
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".linkstyle-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(d, f)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def op_link_style(lab, op, user, cookie, path_of=None):
    """The "link_style" lab operation: {key, style}. Saved with the lab's data, versioned and pushed to every viewer as an
    event ({key, style, styles}; prev = the style it replaced), so Ctrl+Z and the other viewers follow like any edit."""
    import unl
    from core import Fail
    key = str(op.get("key") or "")
    if not KEY.fullmatch(key):
        raise Fail(400, "that is not a cable of this lab")
    try:
        style = clean(op.get("style") or {})
    except StyleError as e:
        raise Fail(400, str(e))
    if key == "lab":                                 # the lab's default shape only: nothing else is a lab-wide look
        style = {"shape": style["shape"]} if style.get("shape") else {}
    path = (path_of or side_path)(lab, user, cookie)
    with lab.lock:                                   # the cables as they are now; the lab's lock is not held for the file
        view = unl.view(lab.tree)
    lock, load = _store()
    with lock:                                       # the data file's own lock, the one auto.py's writers hold
        d = load(path)
        styles = migrate(d.get("link_styles") or {}, view)
        prev = {k: v for k, v in (styles.get(key) or {}).items() if k != "ends"}
        if style:
            styles[key] = style
        else:
            styles.pop(key, None)
        styles = migrate(styles, view)
        d["link_styles"] = styles
        _save(path, d)
    return lab.emit({"op": "link_style", "key": key, "style": style, "styles": styles}, user["username"], prev={"style": prev})


def register(live):
    """Called by twinax.py once live is loaded: the op goes through live.do_op (edit rights checked there)."""
    rt = getattr(live, "RUNTIME", None)
    if isinstance(rt, dict):                         # a stand-in live (the launcher's tests) has no op table
        rt["link_style"] = op_link_style

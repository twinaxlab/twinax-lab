"""Icon packs (user 2026-12-01): a user brings a set of device icons, one file or many, under a pack name. Each pack is a
folder in the uploaded-icons folder, served as /images/icons/uploaded/<pack>/<file>. Names are cleaned on the way in, so a pack
never becomes a mess even when the files' own names are: lowercase letters, digits and single dashes."""
import os, re

PACK = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
MAX_FILES = 300
EXTS = (".svg", ".png")
# the device kinds the canvas draws, and the words a pack's file names are matched on (first match wins)
KIND_WORDS = [("router", ("router", "rtr")), ("switch_multilayer", ("multilayer", "l3-switch", "layer3")), ("switch", ("switch", "sw")),
              ("firewall", ("firewall", "fw", "asa", "forti", "palo")), ("server", ("server", "srv")), ("cloud", ("cloud", "internet")),
              ("lan", ("lan", "bridge", "segment", "hub")), ("docker", ("docker", "container")), ("wifi", ("wifi", "wireless", "access-point", "ap")),
              ("laptop", ("laptop", "notebook")), ("client", ("client", "pc", "desktop", "host", "workstation"))]


def clean_pack(name):
    s = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")[:40].strip("-")
    if not PACK.fullmatch(s):
        raise ValueError("pack name: letters and digits")
    return s


def clean_file(name):
    """'Cisco Router (Core)_v2.SVG' -> 'cisco-router-core-v2.svg'. None when the extension is not .svg or .png."""
    base, ext = os.path.splitext(os.path.basename(str(name or "")))
    ext = ext.lower()
    if ext not in EXTS:
        return None
    s = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")[:60].strip("-")
    return (s or "icon") + ext


def plan(files, existing=()):
    """[(raw name, data)] -> ([(clean name, data)], [(raw name, why)]). Clean names never collide: within the upload or
    with the pack's files, a second one gets -2, -3..."""
    taken, out, skipped = set(existing), [], []
    for raw, data in files:
        name = clean_file(raw)
        if not name:
            skipped.append((raw, "only .svg and .png files"))
            continue
        base, ext = os.path.splitext(name)
        k = 2
        while name in taken:                                   # the suffix fits the 61-character limit of an icon name
            name, k = f"{base[:56]}-{k}{ext}", k + 1
        taken.add(name)
        out.append((name, data))
    return out, skipped


def match(kind, names):
    """The pack file for a device kind, by the words in its name, or None (the canvas then uses the default icon)."""
    words = dict(KIND_WORDS).get(kind, (kind,))
    parts = {n: os.path.splitext(n)[0].split("-") for n in sorted(names)}
    for w in words:
        for n, p in parts.items():
            if w in p or "-".join(p).startswith(w + "-") or os.path.splitext(n)[0] == w:
                return n
    return None

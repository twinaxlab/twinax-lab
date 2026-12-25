"""Where device images live (contract C5): twinax's own folder, one per kind.

    IMAGES_ROOT/<kind>/<image>/<file>     qemu/<template>-<version>/hda.qcow2, iol/bin/<image>.bin + iourc, iol/lib/...
    IMAGES_ROOT/dynamips/<file>           Dynamips images side by side: asked for as image "" or "bin"
                                          (default root /var/lib/twinax/images; TWINAX_IMAGES overrides)

An existing EVE-NG image folder (`/opt/unetlab/addons`, move-in) is read after twinax's folder for as long as it exists: an image moved in wins file
by file, an image not moved yet is still found, nothing has to be moved by hand before a start works. New files are only
ever written under IMAGES_ROOT (`dir_of`).

A base image that moves leaves every overlay that names it by its old absolute path pointing nowhere (inventory trap 2).
`rebase_overlays` rewrites the name in each overlay's header (`qemu-img rebase -u`): a dry run first that says what would
change, nothing half done (a missing new base refuses the whole run), never a copy of an overlay, an overlay a running
device holds is refused (a process holds it open, or qemu-img's own lock) and reported. Python 3.10+ stdlib only.

Named imagepaths, not images: the agent's image cache is `agent/images.py` and both folders are on the import path.
"""
import json, os, re, subprocess, sys

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
import qcow2  # noqa: E402  (the agent's header reader: one reader of the format for both sides)

IMAGES_ROOT = os.environ.get("TWINAX_IMAGES") or "/var/lib/twinax/images"
LEGACY = "/opt/unetlab/addons"                 # an EVE-NG image folder (move-in): read while it exists, never written
AGENT_LABS = "/var/lib/twinax-agent/labs"        # the host agent's device disks
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
# what a start and the Images page say of a name that rule refuses (Duet's round 3, BD3-03: the picker left it out, unsaid)
RENAME = "twinax lab takes letters, digits and . _ + - in an image's name, a letter or a digit first: rename it on the server"
# A QEMU image's disk file, by name (the one rule: clusterspec reads its bus from the same names): what makes a folder an
# image. A folder that holds only a notes file is not one (Codex part 3, D14: it took the image over and hid its disks)
DISK_NAME = re.compile(r"^(?:(virtio|virtide|hd|scsi|lsi|sata|megasas|mptsas)([a-z])\.(qcow2|img|vmdk|raw)|cdrom\.iso)$")
FLAT = {"dynamips": ("", "bin")}              # kinds whose images lie side by side in <root>/<kind>/, and the names asked


def holds_disks(d):
    """A QEMU image folder: it holds a disk file by DISK_NAME. An empty folder (a download that failed: G5, 12-24) or one of
    notes only is not an image."""
    try:
        return any(DISK_NAME.match(f) and os.path.isfile(os.path.join(d, f)) for f in os.listdir(d))
    except OSError:
        return False


def taken(p):
    """Something is at p. An empty folder (a download that failed left it: G5, 12-24) is not: it goes, and whatever comes
    takes its place; a folder with anything in it, a file or a link still counts (nothing is deleted)."""
    if os.path.isdir(p) and not os.path.islink(p):
        try:
            os.rmdir(p)
            return False
        except OSError:
            pass
    return os.path.lexists(p)


def roots(root=None, legacy=LEGACY):
    """The folders read, in order: twinax's, then an existing EVE-NG folder (move-in)."""
    out = [root or IMAGES_ROOT]
    if legacy and os.path.isdir(legacy) and os.path.normpath(legacy) != os.path.normpath(out[0]):
        out.append(legacy)
    return out


def oci_root():
    """The container image store (registry.py's root): an image folder for backups and off-server copies, packed only
    when images are asked for, even though it lies under the data folder (full review 12-06, D7)."""
    import registry
    return os.path.realpath(registry.DEFAULT_ROOT)


def inside(path, root):
    """`path` is `root` or under it (both resolved)."""
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip("/") + "/")


def _check(kind, image, name=None):
    flat = FLAT.get(str(kind or ""))
    if not NAME_OK.match(str(kind or "")) or (image not in flat if flat else not NAME_OK.match(str(image or ""))) or \
            (name is not None and not NAME_OK.match(str(name))):
        raise ValueError("bad image name")


def _folder(r, kind, image):
    """<r>/<kind>/<image>, or <r>/<kind> for a kind whose images lie side by side (Dynamips)."""
    return os.path.join(r, kind) if kind in FLAT else os.path.join(r, kind, image)


def dir_of(kind, image, root=None):
    """Where a new or uploaded image of `kind` is written: always twinax's own folder."""
    _check(kind, image)
    return _folder(root or IMAGES_ROOT, kind, image)


def _owners(kind, image, folders):
    """The folders an image's files are taken from. One image is one folder's: the first that holds any file of it, whole
    (an image uploaded under the name of one in the old folder got the old one's extra disks mixed in, and a device
    started with disks of two versions; audit 12-08, M72). That is a QEMU image, the one kind whose image is a folder
    of disks; every other kind keeps its images side by side as single files (Dynamips, IOL's bin and lib), each file an
    image of its own: every folder is looked at, file by file, as before."""
    if kind != "qemu":
        return list(folders)
    for r in folders:
        if holds_disks(_folder(r, kind, image)):
            return [r]
    return []


def files_of(kind, image, root=None, legacy=LEGACY):
    """[(file, size)] of one image: the regular files of <root>/<kind>/<image>/ (<root>/dynamips/ for Dynamips), from
    twinax's folder when it holds the image, else from the moved-in EVE-NG folder (_owners). A name that could leave the folder is never listed or followed. [] when absent."""
    try:
        _check(kind, image)
    except ValueError:
        return []
    seen = {}
    for r in _owners(kind, image, roots(root, legacy)):
        d = _folder(r, kind, image)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for f in names:
            p = os.path.join(d, f)
            if f in seen or not NAME_OK.match(f) or not os.path.isfile(p):
                continue
            try:
                seen[f] = os.stat(p).st_size
            except OSError:
                continue
    return sorted(seen.items())


def path_of(kind, image, name, root=None, legacy=LEGACY, folders=None):
    """The path of one image file, confined to <folder>/<kind>/<image>/ of the first folder that has it. ValueError = a
    refused name, FileNotFoundError = no folder has it. `folders` replaces the default list (tests, a given folder)."""
    _check(kind, image, name)
    for r in _owners(kind, image, folders or roots(root, legacy)):
        base = os.path.normpath(_folder(r, kind, image))
        path = os.path.normpath(os.path.join(base, name))
        if os.path.dirname(path) != base:
            raise ValueError("bad image name")
        if os.path.isfile(path):
            return path
    raise FileNotFoundError(name)


# ---------------------------------------------------------------- overlays naming a moved base
def _under(path, root):
    root = os.path.normpath(root)
    p = os.path.normpath(path)
    return p == root or p.startswith(root.rstrip("/") + "/")


def _format_of(path):
    """qcow2 or raw: what qemu-img is told the new base is (the overlay's own record of it wins when it has one)."""
    try:
        with open(path, "rb") as f:
            return "qcow2" if f.read(4) == qcow2.MAGIC else "raw"
    except OSError:
        return None


def _header(path, run):
    """The overlay's backing name and format: the header reader first, qemu-img for a qcow2 it does not read (an extended
    feature): a qcow2 is never skipped because one reader could not read it."""
    hdr = qcow2.info(path)
    if hdr is not None:
        return hdr
    try:
        with open(path, "rb") as f:
            if f.read(4) != qcow2.MAGIC:
                return None
    except OSError:
        return None
    rc, out = run(["qemu-img", "info", "-U", "--output=json", path])
    try:
        got = json.loads(out) if rc == 0 else {}
    except ValueError:
        got = {}
    return {"backing": got.get("backing-filename"), "backing_format": got.get("backing-filename-format")}


def overlays(old_root, where, run=None):
    """Every qcow2 file under the folders `where` whose header names a backing file under `old_root` by an absolute path:
    [{"overlay", "old", "format"}]. A relative backing name (one overlay of a device on another of its own) is not one.
    Nothing inside `old_root` itself is ever listed: the folder an image moves away from is read, never written."""
    found = []
    for top in where:
        for d, dirs, files in os.walk(top):
            dirs.sort()
            if _under(d, old_root):
                dirs[:] = []
                continue
            for f in sorted(files):
                p = os.path.join(d, f)
                if os.path.islink(p) or not os.path.isfile(p):
                    continue
                hdr = _header(p, run or _qemu_img)
                b = (hdr or {}).get("backing")
                if b and os.path.isabs(b) and _under(b, old_root):
                    found.append({"overlay": p, "old": b, "format": hdr.get("backing_format")})
    return found


def _qemu_img(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def held_open(paths, proc="/proc"):
    """{path: pid} of the files of `paths` a process holds open (/proc/<pid>/fd): a device on a QEMU without image locking
    (older ones) takes no lock qemu-img would see. Processes this user may not read are not seen: the real run is
    root's."""
    want = {os.path.realpath(p): p for p in paths}
    out = {}
    try:
        pids = [d for d in os.listdir(proc) if d.isdigit()] if want else []
    except OSError:
        pids = []
    for pid in pids:
        fds = os.path.join(proc, pid, "fd")
        try:
            names = os.listdir(fds)
        except OSError:
            continue
        for fd in names:
            try:
                p = want.get(os.readlink(os.path.join(fds, fd)))
            except OSError:
                continue
            if p and p not in out:
                out[p] = int(pid)
    return out


def _busy(row, pid):
    row.update(state="busy", why=f"process {pid} holds it open (a running device): stop it, then run this again")


def rebase_overlays(old_root, new_root, where=None, dry_run=True, run=_qemu_img, proc="/proc"):
    """Point every overlay that names a base under `old_root` at the same file under `new_root`.

    -> [{"overlay", "old", "new", "format", "state", "why"?}], state one of: would (dry run), done, refused (the real run
    found a new base missing: nothing was changed at all), missing (that row's new base is not there), busy (a process
    holds the overlay open: a running device, never rebased under it), failed (qemu-img said no, a running device's lock
    included; that overlay is left as it was). Only the header changes (-u): the
    overlay's data and snapshots stay, nothing is copied. `where` = the folders holding overlays (default: the host
    agent's device disks and twinax's image folder, since an image can itself be an overlay)."""
    where = [w for w in (where or (AGENT_LABS, new_root)) if w and os.path.isdir(w)]
    rows = []
    for o in overlays(old_root, where, run):
        rel = os.path.relpath(os.path.normpath(o["old"]), os.path.normpath(old_root))
        new = os.path.join(new_root, rel)
        fmt = o["format"] or _format_of(new)
        row = {"overlay": o["overlay"], "old": o["old"], "new": new, "format": fmt, "state": "would"}
        if not os.path.isfile(new):
            row.update(state="missing", why=f"{new} is not there")
        rows.append(row)
    for p, pid in held_open([r["overlay"] for r in rows if r["state"] == "would"], proc).items():
        _busy(next(r for r in rows if r["overlay"] == p), pid)
    if dry_run:
        return rows
    if any(r["state"] == "missing" for r in rows):            # nothing half done: the whole run waits for every base
        for r in rows:
            if r["state"] == "would":
                r.update(state="refused", why="another overlay's new base is missing; nothing was changed")
        return rows
    for r in rows:
        if r["state"] != "would":
            continue
        pid = held_open([r["overlay"]], proc).get(r["overlay"])     # again right before it: a device started meanwhile
        if pid:
            _busy(r, pid)
            continue
        rc, out = run(["qemu-img", "rebase", "-u", "-f", "qcow2", "-b", r["new"], "-F", r["format"] or "raw", r["overlay"]])
        got = (qcow2.info(r["overlay"]) or {}).get("backing")
        if rc == 0 and got == r["new"]:
            r["state"] = "done"
        else:
            r.update(state="failed", why=(out or "").strip().splitlines()[-1] if (out or "").strip() else
                     f"the header names {got!r} after the rebase")
    return rows


def licence_path(root=None, legacy=LEGACY):
    """The user's IOL licence file (iourc, beside the IOL images): twinax's when it has one, an existing EVE-NG one
    while only it exists (move-in; its lines are never lost to an empty new file), else twinax's (written
    there)."""
    new = os.path.join(root or IMAGES_ROOT, "iol", "bin", "iourc")
    old = os.path.join(legacy, "iol", "bin", "iourc") if legacy else None
    if os.path.isfile(new) or not (old and os.path.isfile(old)):
        return new
    return old

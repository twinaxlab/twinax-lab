"""Move to twinax: what a reader finds on another lab platform's server, backup or project folder (a Plan).

Readers only: nothing in this package writes. A Source opens every file read-only and refuses a writable handle, so the
setup the user leaves stays exactly as it was (owner, 12-05: "if you like it good, otherwise no harm done"). The Plan
lists everything the platform depends on, each item with its size and a verification hash; what twinax cannot carry is
named with the reason, and every file the reader does not recognise is listed, never dropped.

Paths in a Plan are source paths ("/opt/unetlab/labs/a.unl"): the path the file had on the platform's own machine, read
under the Source's root (a mounted disk, an extracted backup or a project folder).
"""
import configparser, contextlib, errno, hashlib, io, json, os, re, stat, struct, sys, threading
from dataclasses import dataclass, field

BUCKETS = ("labs", "device_disks", "images", "configs", "accounts", "pods", "containers", "captures", "settings",
           "owner_files", "hostnet", "definitions", "licences", "remote_computes", "console_records")
WRITE_MODES = set("wax+")
CHUNK = 1 << 20
NOATIME = getattr(os, "O_NOATIME", 0)
# a pipe must not block the open, a terminal must not become ours, a link swapped in after the path was resolved is refused
OPEN_FLAGS = (os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOCTTY", 0) | getattr(os, "O_CLOEXEC", 0) |
              getattr(os, "O_NOFOLLOW", 0))
MAX_TEXT = 64 << 20            # a settings or metadata file bigger than this is not one (read as missing, still listed)


class Source:
    """A read-only view of a folder tree. Absolute symlinks inside a mounted disk point into that disk, never at this
    machine's own files, so links are followed by hand under the root."""

    def __init__(self, root):
        self.root = os.path.realpath(root)
        self.folder_links, self.special = set(), set()     # met while walking: named in the Plan by scan()
        self.unread = {}                # folder (source path) -> why it could not be listed: named in the Plan by scan()

    # ---- paths
    def _host(self, path, follow_last=True, hops=40):
        parts = [p for p in str(path).split("/") if p not in ("", ".")]
        out = []
        while parts:
            p = parts.pop(0)
            if p == "..":
                if out:
                    out.pop()
                continue
            cand = os.path.join(self.root, *out, p)
            if (parts or follow_last) and os.path.islink(cand):
                hops -= 1
                if hops < 0:
                    raise OSError(40, "too many links", path)
                target = os.readlink(cand)
                if target.startswith("/"):
                    out = []
                parts = [t for t in target.split("/") if t not in ("", ".")] + parts
                continue
            out.append(p)
        return os.path.join(self.root, *out)

    def host(self, path):
        """The real path of a source path on this machine (never outside the root)."""
        return self._host(path)

    @staticmethod
    def join(*parts):
        return "/" + "/".join(p.strip("/") for p in parts if p and p.strip("/"))

    # ---- questions
    def _ask(self, test, path, follow_last=True):
        try:
            return test(self._host(path, follow_last))
        except (OSError, ValueError):                        # a link loop, an unreadable link, a NUL in a name
            return False

    def exists(self, path):
        return self._ask(os.path.exists, path)

    def isdir(self, path):
        return self._ask(os.path.isdir, path)

    def top(self, path):
        """isdir() for a folder the reader starts from: when it is not there because it, or a folder above it, is a link to
        a disk that is not mounted, the link is named, as walk() names the ones inside (Duet's round 3, E3-N6). So is one
        that leads to an empty folder: that disk's mount point."""
        at = ""
        for seg in () if self.isdir(path) and self.listdir(path) else path.strip("/").split("/"):
            at += "/" + seg
            if self.islink(at) and self.hides(at):
                self.folder_links.add(at)
                break
        return self.isdir(path)

    def empty_mounts(self, tops):
        """A folder the old machine mounted a disk on (its /etc/fstab), empty here, that holds one of `tops` or is inside
        one (or what it links to): that disk is not mounted under this source, and what it holds is not in the list. Named
        as unread. A file system in memory is empty on any disk."""
        tops = {*tops, *("/" + os.path.relpath(self.host(t), self.root) for t in tops if self.exists(t))}
        for at in self._not_mounted():
            if any((t + "/").startswith(at + "/") or at.startswith(t + "/") for t in tops):
                self.unread.setdefault(at, "a disk was mounted here on the old machine, and is not now")

    def _not_mounted(self):
        """The folders the old machine mounted a disk on (its /etc/fstab) that are empty here."""
        for line in (self.read_text("/etc/fstab") or "").splitlines():
            f = line.split()
            at = f[1].replace("\\040", " ").rstrip("/") if len(f) > 2 and f[0][0] != "#" and f[2] not in ("tmpfs", "ramfs") else ""
            if at.startswith("/") and self.isdir(at) and not self.listdir(at):
                yield at

    def hidden_by(self, path):
        """The link, or the mount point of a disk, at `path` or above it, that leads to nothing here; None when there is none."""
        segs = path.strip("/").split("/")
        for at in ("/" + "/".join(segs[:i]) for i in range(1, len(segs) + 1)):
            if self.islink(at) and self.hides(at):
                return at
        return next((at for at in self._not_mounted() if (path + "/").startswith(at + "/")), None)

    def hides(self, path):
        """A link met on this source that leads to nothing, or to an empty folder (a disk's mount point): what it stands
        for was not read. One that leads to a folder with something in it was read through, where a reader starts from it."""
        return not self.exists(path) or (self.isdir(path) and not self.listdir(path))

    def isfile(self, path):
        return self._ask(os.path.isfile, path)

    def islink(self, path):
        return self._ask(os.path.islink, path, follow_last=False)

    def listdir(self, path):
        try:
            return sorted(os.listdir(self._host(path)))
        except (FileNotFoundError, NotADirectoryError):
            return []                                       # not there: nothing to list
        except OSError as e:                                # there, and not readable: never the same as empty (M81)
            self.unread[str(path)] = e.strerror or str(e)
            return []

    def stat(self, path):
        return os.stat(self._host(path))

    def size(self, path):
        try:
            return self.stat(path).st_size
        except OSError:
            return 0

    def walk(self, path):
        """Every regular file under `path` (source paths, sorted); folder links are not entered (no loops) and, with
        pipes, sockets and devices, are kept aside for the Plan to name."""
        out = []
        try:
            top = self._host(path)
        except (OSError, ValueError):
            return out
        def unreadable(e):                                  # os.walk drops these in silence without it (audit 12-08, M81:
            if isinstance(e, (FileNotFoundError, NotADirectoryError)):     # the labs under such a folder were in no list
                return                                      # at all). Not there: nothing to list, nothing to say
            rel = os.path.relpath(e.filename or top, top)
            self.unread[path.rstrip("/") if rel == "." else self.join(path, rel)] = e.strerror or str(e)
        for here, dirs, files in os.walk(top, onerror=unreadable):
            dirs.sort()
            rel = os.path.relpath(here, top)
            base = path.rstrip("/") if rel == "." else self.join(path, rel)
            for f in sorted(files + [d for d in dirs if os.path.islink(os.path.join(here, d))]):
                full, sp = os.path.join(here, f), self.join(base, f)
                if os.path.islink(full):                   # judged by where it points inside the source, not here
                    # a link to nothing on this source (a second disk not mounted) is not read either: named (E3-05)
                    (self.folder_links.add if self.isdir(sp) or not self.exists(sp) else out.append)(sp)
                elif os.path.isfile(full):
                    out.append(sp)
                else:
                    self.special.add(sp)
        return out

    # ---- reading
    def open(self, path, mode="rb"):
        if WRITE_MODES & set(mode):
            raise PermissionError(f"read-only source: {path} cannot be opened with mode {mode!r}")
        try:
            host = self._host(path)
        except ValueError as e:                               # a NUL in a name the source gave
            raise OSError(errno.EINVAL, str(e), path) from None
        try:
            fd = os.open(host, OPEN_FLAGS | NOATIME)
        except PermissionError:
            fd = os.open(host, OPEN_FLAGS)                # O_NOATIME needs the file's owner; a plain read is still read-only
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):   # a pipe would block, a device never ends: neither is a file
                raise OSError(errno.EINVAL, "not a regular file (a pipe, socket or device)", path)
            raw = io.FileIO(fd, "rb")                     # owns the fd from here on
        except BaseException:
            os.close(fd)
            raise
        try:
            f = io.BufferedReader(raw)
            return f if "b" in mode else io.TextIOWrapper(f, encoding="utf-8", errors="replace")
        except BaseException:
            raw.close()
            raise

    def read_bytes(self, path, n=-1, offset=0):
        with self.open(path) as f:
            if offset:
                f.seek(offset)
            return f.read(n)

    def read_text(self, path, default=None, limit=MAX_TEXT):
        """The file's text, or `default` when it cannot be read or is bigger than `limit`."""
        try:
            with self.open(path, "r") as f:
                t = f.read(limit + 1)
        except OSError:
            return default
        return default if len(t) > limit else t

    def read_json(self, path, default=None):
        t = self.read_text(path)
        try:
            return json.loads(t) if t is not None else default
        except (ValueError, RecursionError):              # nested beyond reading: damaged, as any bad JSON (E3-14)
            return default

    def sha256(self, path):
        h = hashlib.sha256()
        with self.open(path) as f:
            for b in iter(lambda: f.read(CHUNK), b""):
                h.update(b)
        return h.hexdigest()


def hash_of(obj):
    """A verification hash for something that is not a file (an account row, a setting): its canonical JSON. Give it
    public facts only: a hash over a secret would let anyone holding the Plan test a guess of that secret."""
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def split_secret(d, keys):
    """(public, secret) halves of a mapping: the keys named are secret, the rest is public."""
    d = d if isinstance(d, dict) else {}
    return ({k: v for k, v in d.items() if k not in keys},
            {k: v for k, v in d.items() if k in keys and v not in (None, "")})


def as_dict(v):
    return v if isinstance(v, dict) else {}


def as_list(v):
    return v if isinstance(v, list) else []


# twinax's device types (moveout's export and clab's import, the other way round) -> containerlab's kinds; those that are not here it has none for
CLAB = {"docker": "linux", "ceos": "arista_ceos", "iol": "cisco_iol", "vios": "cisco_vios", "viosl2": "cisco_vios", "veos": "arista_veos",
        "csr1000v": "cisco_csr1000v", "csr1000vng": "cisco_csr1000v", "c8000v": "cisco_c8000v", "cat9kv": "cisco_cat9kv",
        "nxosv9k": "cisco_n9kv", "xrv": "cisco_xrv", "xrv9k": "cisco_xrv9k", "ftd7": "cisco_ftdv", "fortinet": "fortinet_fortigate",
        "paloalto": "paloalto_panos", "mikrotik": "mikrotik_ros", "vyos": "vyosnetworks_vyos", "vsrxng": "juniper_vsrx",
        "vjunosrouter": "juniper_vjunosrouter", "vjunosswitch": "juniper_vjunosswitch", "vjunosevo": "juniper_vjunosevolved",
        "arubacx": "aruba_aoscx", "cumulus": "nvidia_cumulusvx", "freebsd": "freebsd"}


INTERNAL = re.compile(r"(?i)internal use|not in use|not used|^n/a$|/ int$|^(pfe|rpio)\d+$")      # a port the device keeps for itself


def free_name(base, taken):
    """`base`, or the first free of base-2, base-3, ... `taken` {name: its last number} remembers where it was: a file with
    thousands of one name kept the server busy for ever (final audit, Duet E-109)."""
    name, i = base, taken.get(base, 1)
    while name in taken:
        i += 1
        name = f"{base}-{i}"
    taken[base] = i
    taken.setdefault(name, 1)
    return name


def natural_key(s):
    """Names in the order a person reads them: vios-15.9 before vios-15.10 (as eveapi.php's; that package is not loaded here)."""
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p) for p in re.findall(r"\d+|\D+", str(s).lower())]   # isdigit: "²" too, int() refuses it


def scalar(v):
    """A value fit for a dict key, a set or a sort: what a hostile JSON gives in its place becomes its text."""
    return v if v is None or isinstance(v, (str, int, float, bool)) else json.dumps(v, sort_keys=True, default=str)


def as_int(v):
    """A number the platform wrote, or the text itself when it is not one (a hostile or damaged file)."""
    try:
        return int(str(v).strip()) if v is not None else None
    except ValueError:
        return scalar(v)


def platform_role(role):
    """The role an account of another platform has here: what it was there. No role told: an administrator, as every
    account of that platform was; a role this server has not: "user"."""
    r = str("" if role is None else role).strip().casefold()
    return "admin" if r in ("", "admin", "administrator") else "editor" if r == "editor" else "user"


def guarded(ctx, section, fn, *args):
    """Run one part of a reader; a damaged or hostile file that breaks it is named in a warning and the scan goes on.
    The error's own text is left out: it may quote the file, and a file may hold a secret."""
    try:
        return fn(*args)
    except Exception as e:                                  # anything a hostile file can raise, MemoryError included
        what = f" ({e.filename}: {e.strerror})" if isinstance(e, OSError) and e.filename else ""
        ctx.plan.warn(f"reading the {section} stopped at a damaged or unexpected file ({type(e).__name__}{what}): "
                      f"everything found before it is listed, the rest of that part is not")


@dataclass
class Item:
    kind: str
    name: str
    path: str = None
    size: int = 0
    sha256: str = None
    info: dict = field(default_factory=dict)
    secret: dict = field(default_factory=dict)       # password hashes, cookies, licence keys: never shown, only carried

    def to_dict(self, secrets=False):
        d = {"kind": self.kind, "name": self.name, "path": self.path, "size": self.size, "sha256": self.sha256,
             "info": self.info}
        if self.secret:
            d["secret"] = self.secret if secrets else sorted(self.secret)
        return d


class Plan:
    """Everything to bring, per bucket, plus what cannot be carried (by name, with the reason), files nobody
    recognised, runtime litter left behind on purpose (each with its reason) and warnings for the user."""

    def __init__(self, platform, root):
        self.platform, self.root = platform, root
        self.buckets = {b: [] for b in BUCKETS}
        self.cannot_carry, self.unknown, self.skipped, self.warnings = [], [], [], []
        self.engine, self.lab_images = None, set()         # Docker's containerd store (containerd.Engine); the labs' container images
        self.accounts_unread = []           # "<folder>: why": a database the copy step's server could not read (a failed run)

    def __getattr__(self, name):
        b = self.__dict__.get("buckets")
        if b is not None and name in b:
            return b[name]
        raise AttributeError(name)

    def add(self, bucket, item):
        self.buckets[bucket].append(item)
        return item

    def cannot(self, name, reason, path=None):
        self.cannot_carry.append({"name": name, "reason": reason, "path": path})

    def warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)

    def find(self, bucket, **match):
        return [i for i in self.buckets[bucket] if all(getattr(i, k, i.info.get(k)) == v for k, v in match.items())]

    def totals(self):
        return {b: {"count": len(v), "size": sum(i.size or 0 for i in v)} for b, v in self.buckets.items()}

    def to_dict(self, secrets=False):
        return {"platform": self.platform, "root": self.root,
                "items": {b: [i.to_dict(secrets) for i in v] for b, v in self.buckets.items()},
                "totals": self.totals(), "cannot_carry": self.cannot_carry, "unknown": self.unknown,
                "skipped": self.skipped, "warnings": self.warnings}


class Ctx:
    """One scan: the source, the plan, and which files a rule has claimed, so the files left over are reported."""

    def __init__(self, src, plan, hashes=True, raw_db=None):
        self.src, self.plan, self.hashes = src, plan, hashes
        self.raw_db = raw_db            # (data folder, database) -> its dump's text: given by the copy step only (rawdb.py)
        self.claimed, self.claimed_trees = set(), []

    def claim(self, path):
        self.claimed.add(path)

    def claim_tree(self, path):
        self.claimed_trees.append(path.rstrip("/") + "/")

    def is_claimed(self, path):
        return path in self.claimed or any(path.startswith(t) for t in self.claimed_trees)

    def file(self, bucket, kind, path, name=None, info=None, secret=None, secret_file=False):
        """An item for one file: its size and (unless a quick scan) its sha256. A file that holds a secret (a key, a
        licence, a password) keeps its sha256 with its secrets, never in the public view."""
        self.claim(path)
        try:
            size = self.src.size(path)
            digest = self.src.sha256(path) if self.hashes else None
        except OSError as e:
            self.plan.warn(f"{path} could not be read ({e.strerror or e}); it is listed but not verified")
            size, digest = 0, None
        secret = dict(secret or {})
        if secret_file and digest:
            secret["sha256"], digest = digest, None
        return self.plan.add(bucket, Item(kind, name or os.path.basename(path), path, size, digest, dict(info or {}),
                                          secret))

    def tree(self, bucket, kind, path, name=None, info=None, secret=None, secret_file=False):
        """An item for a whole folder: total size, and a hash over every file's path, size and hash."""
        self.claim_tree(path)
        h, total, n = hashlib.sha256(), 0, 0
        for f in self.src.walk(path):
            try:
                size = self.src.size(f)
                digest = self.src.sha256(f) if self.hashes else ""
            except OSError:
                size, digest = 0, "unreadable"
                self.plan.warn(f"{f} could not be read; it is listed but not verified")
            total, n = total + size, n + 1
            h.update(f"{f[len(path):]}\0{size}\0{digest}\n".encode("utf-8", "surrogateescape"))   # a name in another encoding
        inf = dict(info or {})
        inf.setdefault("files", n)
        digest, secret = h.hexdigest() if self.hashes else None, dict(secret or {})
        if secret_file and digest:
            secret["sha256"], digest = digest, None
        return self.plan.add(bucket, Item(kind, name or os.path.basename(path.rstrip("/")) or path, path, total,
                                          digest, inf, secret))

    def skip(self, path, reason, tree=False):
        (self.claim_tree if tree else self.claim)(path)
        self.plan.skipped.append({"path": path, "reason": reason})

    def report_unclaimed(self, top, reason="not recognised"):
        """Every file under `top` that no rule claimed: listed by path and size, never dropped silently."""
        if not self.src.isdir(top):
            return
        for f in self.src.walk(top):
            if not self.is_claimed(f):
                self.claim(f)
                self.plan.unknown.append({"path": f, "size": self.src.size(f), "reason": reason})


# ------------------------------------------------------------------ disk images
QCOW_MAGIC = b"QFI\xfb"
EXT_BACKING_FMT = 0xE2792ACA


def qcow2_info(src, path):
    """The facts of a qcow2 file from its header (QEMU's published format, docs/interop/qcow2.txt): virtual size, the
    base image it names (an absolute path on the platform's machine), the base's format and the snapshots inside it.
    None when the file is not qcow2. The header is hostile input: every offset is checked against the file's size
    (never a seek past it, so never past 2^63), every length is skipped by seeking, and only small fields are read."""
    try:
        with src.open(path) as f:
            size = os.fstat(f.fileno()).st_size
            head = f.read(104)
            if len(head) < 72 or head[:4] != QCOW_MAGIC:
                return None
            version, b_off, b_len = struct.unpack(">IQI", head[4:20])
            vsize = struct.unpack(">Q", head[24:32])[0]
            nb_snap, snap_off = struct.unpack(">IQ", head[60:72])
            hdr_len = struct.unpack(">I", head[100:104])[0] if version >= 3 and len(head) >= 104 else 72

            def skip(n):                                   # move on n bytes; False when that leaves the file
                if f.tell() + n > size:
                    return False
                f.seek(n, 1)
                return True
            backing, fmt = None, None
            if b_off and 0 < b_len < 4096 and b_off + b_len <= size:
                f.seek(b_off)
                backing = f.read(b_len).decode("utf-8", "replace")
            if hdr_len < size:
                f.seek(hdr_len)
                for _ in range(64):                            # header extensions: type, length, data padded to 8
                    ext = f.read(8)
                    if len(ext) < 8:
                        break
                    etype, elen = struct.unpack(">II", ext)
                    if etype == 0:
                        break
                    if etype == EXT_BACKING_FMT and elen <= 64:
                        data = f.read((elen + 7) & ~7)
                        fmt = data[:elen].decode("ascii", "replace")
                    elif not skip((elen + 7) & ~7):
                        break
            snaps = []
            if nb_snap and snap_off and snap_off < size:
                f.seek(snap_off)
                for _ in range(min(nb_snap, 4096)):
                    fixed = f.read(40)
                    if len(fixed) < 40:
                        break
                    id_len, name_len = struct.unpack(">HH", fixed[12:16])
                    vm_state = struct.unpack(">I", fixed[32:36])[0]
                    extra = struct.unpack(">I", fixed[36:40])[0]
                    if not skip(extra):
                        break
                    sid = f.read(id_len).decode("utf-8", "replace")        # 16-bit lengths: 64 KiB at most
                    sname = f.read(name_len).decode("utf-8", "replace")
                    used = 40 + extra + id_len + name_len
                    snaps.append({"id": sid, "name": sname, "with_memory": vm_state > 0})
                    if not skip((8 - used % 8) % 8):
                        break
            # the count the disk declares is kept beside what could be read: a list cut short (past the 4096 read, or a
            # header that ends early) is said, never shown as complete (Codex part 3, E26)
            # incompatible feature bits (v3, offset 72): bit 2 = the data lives in another file the header names
            incompat = struct.unpack(">Q", head[72:80])[0] if version >= 3 and len(head) >= 80 else 0
            return {"format": "qcow2", "version": version, "virtual_size": vsize, "backing": backing, "incompatible": incompat,
                    "backing_format": fmt, "snapshots": snaps, "snapshots_declared": int(nb_snap or 0)}
    except (OSError, ValueError, OverflowError, struct.error):
        return None


def overlay(ctx, path, bucket="device_disks", kind="overlay", name=None, info=None, image_roots=()):
    """A device disk: a qcow2 overlay with the base image it names (for the rebase after the move), or a plain disk."""
    q = qcow2_info(ctx.src, path)
    inf = dict(info or {})
    if q:
        inf.update(virtual_size=q["virtual_size"], snapshots=q["snapshots"])
        if q.get("snapshots_declared", 0) != len(q["snapshots"]):
            inf["snapshots_declared"] = q["snapshots_declared"]
            ctx.plan.warn(f"{path} declares {q['snapshots_declared']} saved snapshots and {len(q['snapshots'])} could be read: "
                          "its list of snapshots is not complete")
        if q["backing"]:
            inf.update(backing=q["backing"], backing_format=q["backing_format"])
            base = resolve_backing(ctx.src, path, q["backing"], image_roots)
            inf["base_image"] = base
            if base is None:
                ctx.plan.warn(f"{path} is built on {q['backing']}, which is not in this source: that device's disk "
                              f"cannot start without its base image")
    else:
        kind = "disk" if kind == "overlay" else kind
    return ctx.file(bucket, kind, path, name, inf)


def resolve_backing(src, path, backing, image_roots=()):
    """The source path of an overlay's base image: absolute paths are the platform machine's (read under the root);
    relative ones are next to the overlay; a base that is not there is looked for by its trailing path under the image
    folders (a disk mounted elsewhere, or images kept in another folder)."""
    first = backing if backing.startswith("/") else Source.join(os.path.dirname(path), backing)
    if src.isfile(first):
        return os.path.normpath(first)
    name = os.path.basename(backing)
    for root in image_roots:
        for f in src.walk(root) if src.isdir(root) else []:
            if os.path.basename(f) == name and backing.endswith(f[len(root):]):
                return f
    return None


# ------------------------------------------------------------------ SQL dumps (mysqldump text)
# Both patterns run in linear time on hostile text: no lazy body up to a far terminator, no two adjacent optional runs.
_CREATE = re.compile(r"CREATE TABLE\s+`?(\w+)`?\s*\(", re.I)
_INSERT = re.compile(r"INSERT\s+INTO\s+`?(\w+)`?\s*(?:\(([`\w\s,$-]*)\)\s*)?VALUES\s*", re.I)   # names only in ()
_ESC = {"n": "\n", "r": "\r", "t": "\t", "0": "\0", "Z": "\x1a"}


def _values(text, i):
    """Parse `(..),(..);` from position i: the whole rows, where the statement ended, and whether the text ended
    inside a row (a truncated dump: that last row is left out, never half-read)."""
    rows, n = [], len(text)
    while i < n:
        c = text[i]
        if c == ";":
            return rows, i + 1, False
        if c != "(":
            i += 1
            continue
        row, i, done = [], i + 1, False
        while i < n:
            while i < n and text[i] in " \t\r\n":
                i += 1
            if i >= n:
                break
            if text[i] == "'":
                i, buf = i + 1, []
                closed = False
                while i < n:
                    c = text[i]
                    if c == "\\" and i + 1 < n:
                        buf.append(_ESC.get(text[i + 1], text[i + 1]))
                        i += 2
                    elif c == "'" and text[i + 1:i + 2] == "'":
                        buf.append("'")
                        i += 2
                    elif c == "'":
                        i, closed = i + 1, True
                        break
                    else:
                        buf.append(c)
                        i += 1
                if not closed:
                    break
                row.append("".join(buf))
            else:
                j = i
                while j < n and text[j] not in ",)":
                    j += 1
                if j >= n:
                    break
                tok = text[i:j].strip()
                if tok.upper() == "NULL":
                    row.append(None)
                else:
                    try:
                        row.append(int(tok))
                    except ValueError:
                        try:
                            row.append(float(tok))
                        except ValueError:
                            row.append(tok)
                i = j
            while i < n and text[i] in " \t\r\n":
                i += 1
            if i >= n:
                break
            if text[i] == ")":
                i, done = i + 1, True
                break
            if text[i] == ",":
                i += 1
        if not done:
            return rows, n, True
        rows.append(row)
    return rows, i, False


MAX_DUMP = 256 << 20          # an accounts dump is small; a bigger .sql is a whole-database dump read by the copy step


def sql_dump(src, path):
    """The tables of a mysqldump file, or None when it is too big to read here (said in the Plan by the caller)."""
    if src.size(path) > MAX_DUMP:
        return None
    return sql_tables(src.read_text(path, "", limit=MAX_DUMP) or "")


def sql_tables(text):
    """{table: {"columns": [...], "rows": [{col: value}], "truncated": bool}} from a mysqldump file (CREATE TABLE +
    INSERT INTO); `truncated` says the text ended inside a row of that table."""
    tables = {}
    for m in _CREATE.finditer(text):
        end = text.find("\n)", m.end())
        if end < 0:
            break                                          # no later CREATE can close either
        cols = [c.group(1) for c in re.finditer(r"^\s*`(\w+)`", text[m.end():end], re.M)]
        tables[m.group(1)] = {"columns": cols, "rows": [], "truncated": False}
    pos = 0
    while True:
        m = _INSERT.search(text, pos)
        if not m:
            break
        t = tables.setdefault(m.group(1), {"columns": [], "rows": [], "truncated": False})
        cols = [c.strip().strip("`") for c in m.group(2).split(",")] if m.group(2) else t["columns"]
        rows, pos, cut = _values(text, m.end())
        t["truncated"] = t["truncated"] or cut
        for r in rows:
            t["rows"].append(dict(zip(cols, r)) if cols else {str(k): v for k, v in enumerate(r)})
    return tables


def hash_kind(h):
    """What kind of password hash a stored value is (the new account store checks it once, then re-hashes)."""
    if h in (None, ""):
        return "none"
    h = str(h)                                             # a damaged dump may hold a number there
    if re.fullmatch(r"[0-9a-fA-F]{64}", h):
        return "sha256-unsalted"
    if re.fullmatch(r"[0-9a-fA-F]{32}", h):
        return "md5-unsalted"
    if h.startswith(("$2a$", "$2b$", "$2y$")):
        return "bcrypt"
    if h.startswith("$argon2"):
        return "argon2"
    if h.startswith(("$5$", "$6$")):
        return "crypt-sha"
    if h.startswith("pbkdf2"):
        return "pbkdf2"
    return "unknown"


# ------------------------------------------------------------------ the host the platform runs on
def ifupdown(text):
    """{iface: {"method", "options": {key: value}, "auto"}} from /etc/network/interfaces (Debian ifupdown)."""
    out, cur, autos = {}, None, set()
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        words = line.split()
        if words[0] in ("auto", "allow-hotplug"):
            autos.update(words[1:])
            cur = None
        elif words[0] == "iface" and len(words) >= 2:
            cur = out.setdefault(words[1], {"method": words[3] if len(words) > 3 else "", "options": {}})
        elif words[0] in ("source", "source-directory", "mapping"):
            cur = None
        elif cur is not None:
            cur["options"][words[0]] = " ".join(words[1:])
    for name, v in out.items():
        v["auto"] = name in autos
    return out


def host_network(ctx, bridge_prefixes=()):
    """The host networking the platform set up and relies on: bridges and which card each sits on, the management
    address, NAT networks, firewall rules. One hostnet item each; the cloud mapping (contract C6) reads them."""
    src, plan = ctx.src, ctx.plan
    files = ["/etc/network/interfaces"] + [Source.join("/etc/network/interfaces.d", f)
                                           for f in src.listdir("/etc/network/interfaces.d")]
    for path in files:
        if not src.isfile(path):
            continue
        ctx.file("settings", "network-config", path, info={"format": "ifupdown"})
        for name, v in ifupdown(src.read_text(path, "")).items():
            o = v["options"]
            ports = (o.get("bridge_ports") or o.get("bridge-ports") or "").split()
            if not ports and not (bridge_prefixes and name.startswith(bridge_prefixes)):
                continue
            addr = o.get("address")
            info = {"bridge": name, "cards": [p for p in ports if p != "none"], "method": v["method"],
                    "address": addr, "netmask": o.get("netmask"), "gateway": o.get("gateway"),
                    "management": bool(addr and o.get("gateway")) or v["method"] == "dhcp", "from": path,
                    "used_by": []}
            plan.add("hostnet", Item("bridge", name, path, 0, hash_of(info), info))
    for f in src.listdir("/etc/netplan"):
        path = Source.join("/etc/netplan", f)
        ctx.file("settings", "network-config", path, info={"format": "netplan"}, secret_file=True)    # Wi-Fi keys
        doc = load_yaml(src.read_text(path, ""))
        if not isinstance(doc, dict):                         # a broken file is still carried as a file above
            continue
        net = as_dict(doc.get("network"))
        for name, b in as_dict(net.get("bridges")).items():
            b = as_dict(b)
            info = {"bridge": str(name), "cards": [str(c) for c in as_list(b.get("interfaces"))],
                    "method": "dhcp" if yes(b.get("dhcp4")) else "static",
                    "address": ",".join(str(a) for a in as_list(b.get("addresses"))) or None,
                    "gateway": scalar(b.get("gateway4")),
                    "management": bool(yes(b.get("dhcp4")) or b.get("gateway4") or b.get("routes")), "from": path, "used_by": []}
            plan.add("hostnet", Item("bridge", str(name), path, 0, hash_of(info), info))
        for name in as_dict(net.get("wifis")):               # the Wi-Fi keys stay in the file, carried as a secret
            info = {"card": str(name), "kind": "wifi", "from": path}
            plan.add("hostnet", Item("card", str(name), path, 0, hash_of(info), info))
        for name, e in as_dict(net.get("ethernets")).items():
            e = as_dict(e)
            info = {"card": str(name), "kind": "wired", "dhcp": yes(e.get("dhcp4")),
                    "addresses": [str(a) for a in as_list(e.get("addresses"))], "from": path}
            plan.add("hostnet", Item("card", str(name), path, 0, hash_of(info), info))
    nm = "/etc/NetworkManager/system-connections"
    for f in src.listdir(nm):
        path = Source.join(nm, f)
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            cp.read_string(src.read_text(path, ""))
        except configparser.Error:
            cp = None
        info = {"connection": cp.get("connection", "id", fallback=f) if cp else f,
                "type": cp.get("connection", "type", fallback="") if cp else "",
                "card": cp.get("connection", "interface-name", fallback=None) if cp else None}
        ctx.file("hostnet", "nm-connection", path, str(info["connection"]), info,
                 secret_file=True)                                          # it may hold a Wi-Fi key: carried, never shown
    lv = "/etc/libvirt/qemu/networks"
    for f in src.listdir(lv):
        if not f.endswith(".xml"):
            continue
        path = Source.join(lv, f)
        info = libvirt_network(src.read_text(path, ""))
        ctx.file("hostnet", "nat-network" if info.get("forward") == "nat" else "libvirt-network", path,
                 info.get("name") or f, info)
    for path in ("/etc/iptables/rules.v4", "/etc/iptables/rules.v6", "/etc/sysconfig/iptables", "/etc/nftables.conf"):
        if src.isfile(path):
            ctx.file("hostnet", "firewall-rules", path)


def yes(v):
    """A YAML 1.1 switch: `no` and `off` are words to a YAML 1.2 reader, and a word is true."""
    return str(v).lower() in ("true", "yes", "on", "1")


class _OtherYaml:
    """`import yaml` finds the package of another python of this machine, through the import system's own locks."""
    def __init__(self, top):
        self.at = os.path.join(top, "yaml", "__init__.py")

    def find_spec(self, name, path=None, target=None):
        import importlib.util
        return importlib.util.spec_from_file_location(name, self.at, submodule_search_locations=[os.path.dirname(self.at)]) if name == "yaml" else None


_yaml_lock = threading.Lock()


def _yaml():
    """PyYAML, or None. On RHEL 9 the package belongs to the system's python 3.9 and twinax runs on a newer one beside it: it is
    plain Python (its C part is optional), so that copy is read (Duet E-104)."""
    import glob, importlib
    with _yaml_lock:
        with contextlib.suppress(ImportError):
            return importlib.import_module("yaml")
        for top in sorted(glob.glob("/usr/lib*/python3*/site-packages") + glob.glob("/usr/lib/python3/dist-packages"), reverse=True):
            if top in sys.path or not os.path.isfile(os.path.join(top, "yaml", "__init__.py")):
                continue
            finder = _OtherYaml(top)
            sys.meta_path.append(finder)
            try:
                return importlib.import_module("yaml")
            except Exception:                                 # one this python cannot run: the next, or twinax's own reader
                sys.meta_path.remove(finder)
                for n in [n for n in sys.modules if n == "yaml" or n.startswith("yaml.")]:       # nothing of it under the next
                    del sys.modules[n]
    return None


def load_yaml(text):
    """A YAML document, or None when it is broken or its aliases stand for too much (a few can stand for billions of values)."""
    from labyaml.yamlsub import expand, loads
    yaml = _yaml()
    if yaml is None:                                          # no package brings it: twinax's own reader (final audit E-24)
        try:
            return loads(text or "", anchors=True)
        except Exception:
            return None
    used = []

    class Aliases(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                used.append(1)
            return super().compose_node(parent, index)

        def flatten_mapping(self, node):                      # `<<`: merged by expand(), within its room (here it copied
            pass                                              # every merged key, and a chain of merges doubled each time)
    Aliases.add_constructor("tag:yaml.org,2002:merge", lambda loader, node: "<<")
    try:
        doc = yaml.load(text or "", Loader=Aliases)
        return expand(doc) if used or "<<" in (text or "") else doc
    except Exception:
        return None


def libvirt_network(text):
    import xml.etree.ElementTree as ET
    try:
        r = ET.fromstring(text)
    except ET.ParseError:
        return {}
    ip = r.find("ip")
    rng = r.find("ip/dhcp/range")
    return {"name": r.findtext("name"), "forward": (r.find("forward").get("mode") if r.find("forward") is not None else None),
            "bridge": r.find("bridge").get("name") if r.find("bridge") is not None else None,
            "address": ip.get("address") if ip is not None else None, "netmask": ip.get("netmask") if ip is not None else None,
            "dhcp": [rng.get("start"), rng.get("end")] if rng is not None else None}


HOST_SETTINGS = (
    ("/etc/hostname", "hostname"), ("/etc/hosts", "hosts"), ("/etc/timezone", "timezone"),
    ("/etc/default/grub", "boot-options"), ("/etc/ksmtuned.conf", "ksm"), ("/etc/default/qemu-kvm", "ksm"),
    ("/etc/environment", "environment-proxy"), ("/etc/systemd/timesyncd.conf", "time-sync"),
    ("/etc/docker/daemon.json", "docker-settings"), ("/etc/ssh/sshd_config", "ssh-server"),
)


def host_setup(ctx):
    """Host settings that change device behaviour or how the user reaches the machine (with their file, so the move
    can apply them with an undo): hostname, boot options, KSM, proxy, docker, SSH, time, VPN identity, CPU limits."""
    src = ctx.src
    for path, kind in HOST_SETTINGS:
        if src.isfile(path):
            info = {}
            if kind == "hostname":
                info["hostname"] = (src.read_text(path, "") or "").strip()
            elif kind == "boot-options":
                found = re.findall(r'^GRUB_CMDLINE_LINUX(?:_DEFAULT)?="([^"]*)"', src.read_text(path, "") or "", re.M)
                info["cmdline"] = " ".join(v for v in found if v)
            ctx.file("settings", kind, path, info=info, secret_file=kind == "environment-proxy")   # user:password@proxy
    for d, kind in (("/etc/systemd/system/docker.service.d", "docker-settings"),
                    ("/etc/sysctl.d", "kernel-settings"), ("/etc/apt/apt.conf.d", None)):
        for f in src.listdir(d):
            path = Source.join(d, f)
            if kind is None:                                 # apt: only the proxy lines matter for a move
                if "proxy" in f.lower() or "proxy" in (src.read_text(path, "") or "").lower():
                    ctx.file("settings", "apt-proxy", path, secret_file=True)
                continue
            ctx.file("settings", kind, path)
    for f in src.listdir("/etc/ssh"):
        if f.startswith("ssh_host_") and not f.endswith(".pub"):
            ctx.file("settings", "ssh-host-key", Source.join("/etc/ssh", f), info={"why": "clients keep trusting the host"},
                     secret_file=True)
    for path, kind in (("/var/lib/tailscale/tailscaled.state", "vpn-identity"),):
        if src.isfile(path):
            ctx.file("settings", kind, path, secret_file=True)
    for f in src.listdir("/etc/wireguard"):
        ctx.file("settings", "vpn-identity", Source.join("/etc/wireguard", f), secret_file=True)
    wants = "/etc/systemd/system/multi-user.target.wants"
    for unit in src.listdir(wants):
        if unit.startswith(("cpulimit", "ksmtuned", "uksm")):
            info = {"unit": unit, "enabled": True}
            ctx.plan.add("settings", Item("service", unit, Source.join(wants, unit), 0, hash_of(info), info))


# ------------------------------------------------------------------ Docker (a daemon's own on-disk layout)
def _chain_ids(diff_ids):
    out, prev = [], None
    for d in diff_ids:
        prev = d if prev is None else "sha256:" + hashlib.sha256(f"{prev} {d}".encode()).hexdigest()
        out.append(prev)
    return out


def docker_state(ctx, root="/var/lib/docker", name_rule=None):
    """`name_rule(name, id)` -> what the platform says about a container (its lab and node). Images by name and tag
    (size from their layers, the image id as the verification hash), containers with their
    settings and their writable layer (the state users made inside them), and the daemon's settings."""
    src, plan = ctx.src, ctx.plan
    if not src.isdir(root):
        return
    from . import containerd
    engine = None                                          # Docker's newer store (cutover 12-10): images and layers there
    if src.isfile(Source.join(containerd.ROOT, containerd.META)):
        try:
            engine = containerd.Engine(src)
        except (OSError, ValueError) as e:
            plan.warn(f"Docker's image store ({containerd.ROOT}) could not be read ({e}): its images are not in this list")
    if engine:
        plan.engine = engine
        for ref, digest in sorted(engine.images.items()):
            plan.add("containers", Item("image", ref, None, 0, digest.split(":")[-1], {"image_id": digest, "store": "containerd"}))
    repos = as_dict(src.read_json(Source.join(root, "image/overlay2/repositories.json"), {}))
    for _, tags in sorted(as_dict(repos.get("Repositories")).items()):
        for ref, img in sorted(as_dict(tags).items()):
            if not isinstance(img, str) or "@sha256:" in ref:
                continue                                   # the digest alias of a tag listed already
            cfg = as_dict(src.read_json(Source.join(root, "image/overlay2/imagedb/content/sha256", img.split(":")[-1])))
            size = 0
            for chain in _chain_ids([str(d) for d in as_list(as_dict(cfg.get("rootfs")).get("diff_ids"))]):
                t = (src.read_text(Source.join(root, "image/overlay2/layerdb/sha256", chain.split(":")[-1], "size"),
                                   "0") or "0").strip()
                size += int(t) if t.isascii() and t.isdigit() else 0
            plan.add("containers", Item("image", ref, None, size, img.split(":")[-1],
                                        {"image_id": img, "arch": scalar(cfg.get("architecture")),
                                         "os": scalar(cfg.get("os"))}))
    for cid in src.listdir(Source.join(root, "containers")):
        c = src.read_json(Source.join(root, "containers", cid, "config.v2.json"))
        if not c or not isinstance(c, dict):
            continue
        hc = as_dict(src.read_json(Source.join(root, "containers", cid, "hostconfig.json"), {}))
        cfg = as_dict(c.get("Config"))
        name = str(c.get("Name") or cid[:12]).lstrip("/")
        info = {"id": cid, "image": scalar(cfg.get("Image")), "image_id": scalar(c.get("Image")),
                "running": bool(as_dict(c.get("State")).get("Running")), "cap_add": hc.get("CapAdd"),
                "network_mode": scalar(hc.get("NetworkMode")), "binds": hc.get("Binds")}
        secret = {k: cfg.get(c_k) for k, c_k in (("env", "Env"), ("cmd", "Cmd")) if cfg.get(c_k)}  # tokens, passwords
        if name_rule:
            info.update(name_rule(name, cid) or {})
        mount = (src.read_text(Source.join(root, "image/overlay2/layerdb/mounts", cid, "mount-id"), "") or "").strip()
        diff = Source.join(root, "overlay2", mount, "diff") if mount else engine.layers.get(cid) if engine else None
        if diff and src.isdir(diff):
            it = ctx.tree("containers", "container", diff, name, info, secret)
            it.info["writable_layer"] = diff
        else:
            plan.add("containers", Item("container", name, None, 0, hash_of(info), info, secret))
    for f in ("/etc/docker/daemon.json",):
        if src.isfile(f) and not ctx.is_claimed(f):
            ctx.file("settings", "docker-settings", f)


# ------------------------------------------------------------------ the user's own files
LINK_REASON = "a link: not followed (it may loop or point outside this disk); bring what it points to by its own path"
SPECIAL_REASON = "not a regular file (a pipe, socket or device): nothing to carry"


def owner_files(ctx, extra_tops=()):
    """Home folders and anything the user made outside the platform's folders: one item per top-level entry."""
    src = ctx.src
    for top in [Source.join("/home", u) for u in src.listdir("/home")] + ["/root"] + list(extra_tops):
        if src.isdir(top) and not ctx.is_claimed(top):
            _owner_entries(ctx, top, top)


def _owner_entries(ctx, folder, owner):
    src = ctx.src
    for e in src.listdir(folder):
        path = Source.join(folder, e)
        if ctx.is_claimed(path):
            continue
        if src.islink(path):
            ctx.claim(path)
            ctx.plan.unknown.append({"path": path, "size": 0, "reason": LINK_REASON})
        elif src.isdir(path):
            inner = path + "/"
            if any(t.startswith(inner) for t in ctx.claimed_trees) or any(c.startswith(inner) for c in ctx.claimed):
                _owner_entries(ctx, path, owner)          # it holds a platform folder (~/.config/GNS3): the rest is the user's
            else:
                ctx.tree("owner_files", "folder", path, info={"owner": owner})
        elif src.isfile(path):
            ctx.file("owner_files", "file", path, info={"owner": owner})
        else:
            ctx.skip(path, SPECIAL_REASON)


# ------------------------------------------------------------------ which platform, and the one entry point
def detect(src):
    """"eve", "pnetlab" or "gns3" from what the source holds (a disk, an extracted backup or a project folder)."""
    from . import eve, gns3, pnetlab
    for name, mod in (("pnetlab", pnetlab), ("eve", eve), ("gns3", gns3)):
        try:
            if mod.looks_like(src):
                return name
        except Exception:                                  # a hostile marker file is no proof of either platform
            continue
    return None


def scan(source, platform=None, hashes=True, raw_db=None):
    """Read a platform's server disk, backup or project folder and return the Plan of everything to bring. Writes
    nothing anywhere. `hashes=False` lists quickly (sizes only); the copy step then hashes as it copies."""
    from . import eve, gns3, pnetlab
    src = source if isinstance(source, Source) else Source(source)
    platform = platform or detect(src)
    readers = {"eve": eve.read, "pnetlab": pnetlab.read, "gns3": gns3.read}
    if platform not in readers:
        raise ValueError(f"{src.root}: no EVE-NG, PNETLab or GNS3 setup found here")
    plan = Plan(platform, src.root)
    ctx = Ctx(src, plan, hashes, raw_db)
    guarded(ctx, f"{platform} setup", readers[platform], ctx)
    for path in sorted(src.folder_links - {u["path"] for u in plan.unknown}):    # no rule enters a folder link
        plan.unknown.append({"path": path, "size": 0, "reason": LINK_REASON})
    for path, why in sorted(src.unread.items()):         # a folder that could not be listed is said, never read as empty
        plan.unknown.append({"path": path, "size": 0, "reason": f"this folder could not be read ({why}): what is under it is not in this list"})
        plan.warn(f"{path} could not be read ({why}): the list is not complete; read the source as root, with all its disks mounted, then scan again")
    for path in sorted(src.special - {s["path"] for s in plan.skipped}):
        plan.skipped.append({"path": path, "reason": SPECIAL_REASON})
    try:
        writable = not os.statvfs(src.root).f_flag & os.ST_RDONLY
    except (OSError, AttributeError):
        writable = False
    if writable:
        plan.warn("the source is not mounted read-only: nothing is written to it, but reading can still update the "
                  "access times of files twinax does not own; mount it read-only (mount -o ro; a disk image: "
                  "guestmount --ro -o ro, as --ro alone still shows the mount writable) to keep those too")
    return plan

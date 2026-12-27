"""Backup manager: one file with every lab and all of twinax's data (its accounts too); images optional.

Backups are .tar.gz files in /var/lib/twinax/backups (copy one there with scp to restore it on a new server).
A restore needs every node stopped, replaces the labs folder, the user and pod tables and twinax's data, and always
takes a "before-restore" backup first so it can be undone.
"""
import contextlib, fcntl, filecmp, glob, gzip, hashlib, io, json, logging, os, re, shutil, sqlite3, subprocess, tarfile, tempfile, threading, time, zlib
import urllib.parse

import core, durable, imagepaths, labpath, labswap, onewriter, pki, twinaxnames
from core import Fail, EXTRA_ROUTES, TICKS


def _text(path):
    with open(path) as f:                             # closed at once, never left to the garbage collector (12-04)
        return f.read()

DIR = "/var/lib/twinax/backups"
try:                                                   # backups hold the cluster's keys and the accounts (audit CB-31):
    os.makedirs(DIR, mode=0o700, exist_ok=True)        # (offsite imports this module for never_packed: a run without root
    os.chmod(DIR, 0o700)                               # reads it too) root only, and so are the ones made before
    for _f in os.listdir(DIR):
        os.chmod(os.path.join(DIR, _f), 0o600)
except OSError:
    pass

SCHED = core.DATA + "/backup_schedule.json"
# digits after the time too: create's own "-2" of two backups in one second was never listed (BD3-08)
NAME_OK = re.compile(r"(twinax|eve)-backup-[0-9]{8}-[0-9]{6}(-[a-z0-9-]+)?\.tar\.gz")   # eve-: made before the rename (D16)
PREFIX = "twinax-backup-"
_STAMP = re.compile(r"-backup-([0-9]{8}-[0-9]{6})")
state = {"job": None, "message": "", "ok": None}
lock = threading.Lock()
LAST = DIR + "/.last-restore.json"   # a restore's result across the restart it ends with (outside the restored tree)


RESTORED = "restored-backups.json"   # in the data folder (movein/copystep.py reads it)


def _mark_restored(name, tmp):
    """The names of the backups restored here: the move-in no longer asks for an old server's data once its backup is in
    (Duet's round 3, E3-N7: it judged by file names every install has). And what the backup says of itself (its
    backup.json: when, on which machine): one unpacked by hand is in a folder of any name. The list is the state's own: it
    is in the data folder, and goes on from the one the backup holds, so undoing a restore takes its mark back too, and
    doing it again brings it again (readers 12-15, R6)."""
    with contextlib.suppress(OSError, ValueError, TypeError):
        try:
            with open(os.path.join(tmp, "twinax-data", RESTORED)) as f:
                names = json.load(f)
        except (OSError, ValueError):                      # none, or damaged
            names = []
        os.makedirs(core.DATA, exist_ok=True)
        durable.write(os.path.join(core.DATA, RESTORED), json.dumps(sorted({*(n for n in (names if isinstance(names, list) else []) if isinstance(n, str)), name, *_own_mark(tmp)})))


def _own_mark(tmp):
    try:
        with open(tmp + "/backup.json", "rb") as f:
            return ["sha256:" + hashlib.sha256(f.read()).hexdigest()]
    except OSError:                                        # an early backup has none: known by its name alone
        return []


def _load_last(path=None):
    """The result the restore before this start wrote: what b_list shows after the restart. Read once, then gone."""
    path = path or LAST
    try:
        with open(path) as f:
            r = json.load(f)
        os.remove(path)
        state.update(ok=bool(r.get("ok")), message=str(r.get("message") or ""))
    except (OSError, ValueError, AttributeError):
        pass



_meta = {}      # path -> ((mtime, size), backup.json): reading it means unpacking the archive, so once per file version
_meta_lock = threading.Lock()


def listing():
    with _meta_lock:                # one reader at a time: a second page asked while the first was still reading (final audit)
        return _listing()


def _listing():
    out = []
    found = [p for p in glob.glob(DIR + "/*-backup-*.tar.gz") if NAME_OK.fullmatch(os.path.basename(p))]
    for p in sorted(found, key=lambda p: _STAMP.search(p).group(1), reverse=True):     # newest first, either name
        st = os.stat(p)
        stamp = (st.st_mtime, st.st_size)
        if _meta.get(p, (None,))[0] != stamp:
            meta = {}
            try:
                with tarfile.open(p) as t:
                    m = t.next()             # written first: asked for by name, tarfile unpacks the whole archive
                    meta = json.load(t.extractfile(m if m is not None and m.name == "backup.json" else "backup.json"))
            except (OSError, KeyError, ValueError, AttributeError, TypeError, EOFError, zlib.error, tarfile.TarError):
                meta = {}                    # cut short or damaged: listed, so it can be deleted, and never in the way (Duet B-106)
            _meta[p] = (stamp, meta)
        meta = _meta[p][1] if isinstance(_meta[p][1], dict) else {}
        out.append({"name": os.path.basename(p), "bytes": st.st_size, "created": _taken(p, meta, st), "labs": meta.get("labs"),
                    "images": meta.get("images", False), "reason": meta.get("reason", "")})
    return out


def _taken(path, meta, st):
    """When a backup was made: what it says, else its name; its file's own time is the day it was copied here (Duet B-112)."""
    if type(meta.get("created")) is int:
        return meta["created"]
    try:
        return int(time.mktime(time.strptime(_STAMP.search(path).group(1), "%Y%m%d-%H%M%S")))
    except (ValueError, OverflowError):
        return int(st.st_mtime)


def _temp(name):
    """A file being written somewhere else right now: a temp copy that is renamed or removed in a moment (the last form is
    durable.write's, <name>.part<process>-<thread>: BD3-N5). offsite.TEMPS says the same to rsync."""
    return name.startswith((".tmp", ".#")) or name.endswith((".tmp", ".part", ".swp")) or \
        re.search(r"\.part[0-9]+-[0-9]{9,}$", name) is not None


def _lockfile(name):
    """A lock file (flock) of twinax's data folder another process may hold now: never packed, never put, never removed
    by a restore. Swapped for a new file (a new inode) under its holder, a second writer got in at once (review 12-11
    rounds 9 and 10, item 2). The data folder only: a user's own *.lock in a lab is the user's file and travels."""
    return name.endswith(".lock")


def _sqlite(path):
    """A SQLite database file (its header), by its name first: the cluster's members, events, history."""
    if not path.endswith((".db", ".sqlite")) or os.path.islink(path):
        return False
    try:
        with open(path, "rb") as f:
            return f.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def _opens(path):
    """SQLite reads it, asked without touching it or its log (immutable): a read-write open of a damaged database deletes
    its -wal, so a damaged one is packed as the files it is (audit 12-13, BD3-02: it ended every backup)."""
    try:
        with contextlib.closing(sqlite3.connect("file:" + urllib.parse.quote(path) + "?immutable=1", uri=True)) as c:
            c.execute("PRAGMA schema_version").fetchone()
        return True
    except sqlite3.Error:
        return False


def _sqlite_copy(src, dst):
    """src's rows into dst through SQLite itself: its live write-ahead log is part of what is read, and a database open in
    another thread sees the new rows whole. A file copy missed the log (backup) or paired the copied file with the live
    log (restore: the live rows came back over the backup's, Antigravity 6)."""
    a = sqlite3.connect(src, timeout=30)          # read-write: a read-only open of a database with a log needs its -shm
    try:
        b = sqlite3.connect(dst, timeout=30)
        try:
            a.backup(b)
        finally:
            b.close()
    finally:
        a.close()


def add_tree(t, src, arcname, skip=lambda p: False):
    """Add a folder to the archive while the service keeps writing in it (2026-12-02: a stop rewrote a device's state file
    through a temp copy while the before-restore backup packed the data folder; the vanished temp file failed the backup
    and so the restore). Temp files are never packed; a file that goes away between the listing and its read is left out."""
    for root, dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        dirs[:] = sorted(d for d in dirs if not skip(os.path.join(root, d)))
        here = arcname if rel == "." else f"{arcname}/{rel}"
        try:
            # the top as a folder also when it is a link to another disk: packed as a link, a restore refused all that was
            # "written through" it (final audit, Duet B-102)
            t.add(os.path.realpath(root) if rel == "." else root, here, recursive=False)
        except FileNotFoundError:
            continue
        for d in dirs:                            # a folder that is a link (a lab folder kept on another disk): the link is
            if os.path.islink(os.path.join(root, d)):             # packed as one, so the restore brings it back or says it
                with contextlib.suppress(FileNotFoundError):      # was left out (BD3-11); its files are the other disk's
                    t.add(os.path.join(root, d), f"{here}/{d}", recursive=False)
        dbs = {f for f in files if _sqlite(os.path.join(root, f)) and _opens(os.path.join(root, f))}
        for f in sorted(files):
            full = os.path.join(root, f)
            if _temp(f) or skip(full) or any(f == d + x for d in dbs for x in ("-wal", "-shm", "-journal")):
                continue
            try:
                if f in dbs:                      # a database is packed as SQLite reads it, its log included (agy 6)
                    with tempfile.TemporaryDirectory() as td:
                        _sqlite_copy(full, td + "/db")
                        t.add(td + "/db", f"{here}/{f}", recursive=False)
                else:
                    t.add(full, f"{here}/{f}", recursive=False)
            except FileNotFoundError:             # gone since the listing: it was not there to keep
                pass
            except sqlite3.Error:                 # damaged since _opens asked: packed as the file it is, never the end of
                t.add(full, f"{here}/{f}", recursive=False)      # every backup (BD3-02)


def never_packed():
    """The data folder's paths a backup never carries, so a restore never removes or replaces them either (review D3: the
    captures and the off-server key were left out of the backup, then deleted by every restore): packet captures, the
    off-server copy's SSH key, live sign-ins (CB-11) and the container image store (packed apart, with the images: D7)."""
    d = core.DATA
    # ... and the server's copies of the devices' disks (cluster/sync): a restore keeps the live ones (RUN_STATE) and never
    # uses a backup's, so every backup, the nightly one and the safety one before a restore, carried tens of GB of disks to
    # be thrown away (second pass 12-08, P-21)
    # ... and the container images' exports (rootfs.tar per image version, the lab browser's unpacked image): remade from
    # the image store at the next start, they were 4 of a backup's 6 GB on a test master (12-09)
    return {os.path.join(d, "captures"), os.path.join(d, "offsite", "id_ed25519"), os.path.join(d, "offsite", "id_ed25519.pub"),
            os.path.join(d, "sessions.json"), os.path.join(d, "cluster", "sync"), imagepaths.oci_root(),
            os.path.join(d, "engine", "ctr"), os.path.join(d, "engine", "browser", "image"),
            os.path.join(d, "movein", "db-server"),           # the move-in's database server image (movein.rawdb): got again by name
            os.path.join(d, "movein", "twinax-movein-db")}      # and its run's copy of an old database (hashes), left by a cut run


def staging(p):
    """A file store.py stages beside an image while an upload or a conversion runs: never a finished image (D8, review
    D13; offsite.STAGING says the same to rsync)."""
    b = os.path.basename(p)
    return "/.twinax-upload" in p or b.startswith(".twinax-upload") or ".twinax-backup-" in b or b.endswith(".twinax-copy") \
        or "/.gns3-in-" in p or "/.import-" in p or b.startswith((".gns3-in-", ".import-"))   # a move-in still staging (movein.gns3lab)


ROOM = 1.2                                    # free space asked for, times what a backup or a restore writes (BD3-15)


def _bytes(src, skip=lambda p: False):
    """What add_tree would read of `src`: the blocks each file uses (a sparse disk image packs as what it holds)."""
    n = 0
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if not skip(os.path.join(root, d))]
        for f in files:
            p = os.path.join(root, f)
            if not _temp(f) and not skip(p):
                with contextlib.suppress(OSError):
                    st = os.lstat(p)
                    n += min(st.st_size, st.st_blocks * 512)
    return n


def _room(where, need, what):
    """Fail(507) before anything is written when `where` has less than ROOM times `need` free: a disk filled half-way
    left a half-written backup, or a restore cut in its middle (audit 12-13, BD3-15)."""
    free = shutil.disk_usage(where).free
    if free < need * ROOM:
        raise Fail(507, f"not enough free disk space for {what}: it needs about {need * ROOM / 2**30:.1f} GB and "
                        f"{free / 2**30:.1f} GB is free in {where}; free some space (old backups, images) and try again")


PACKED = 0.2                                  # an archive's size next to what it packs, while no earlier one says better
KEEP_FREE = 256 << 20                         # a backup being written stops before the disk has less than this


def _archive_size(raw, images):
    """What a backup of `raw` bytes is expected to take: as the newest one made the same way did. The archive is
    compressed: asking the whole raw size refused backups that had room, and every restore with them (BD3-N3). An
    expectation only: _Archive stops the write when it was wrong."""
    for b in listing():
        if bool(b["images"]) == bool(images) and b["bytes"]:
            return min(raw, b["bytes"])
    return raw * PACKED


class _Archive(io.BufferedWriter):
    """The archive's file: asks for the free space every 64 MB written, and stops before the disk is full."""
    seen = 0

    def write(self, data):
        self.seen += len(data)
        if self.seen >= 64 << 20:
            self.seen = 0
            free = shutil.disk_usage(DIR).free
            if free < KEEP_FREE:
                raise Fail(507, f"not enough free disk space for this backup: {free / 2**30:.1f} GB was left in {DIR} before "
                                "it was whole, so it was removed; free some space (old backups, images) and try again")
        return super().write(data)


def _copy_in(src, dst):
    """src copied to dst through dst.restore.part, renamed whole; a copy cut (a full disk) leaves no .part behind."""
    part = dst + ".restore.part"
    try:
        if os.path.lexists(part):
            os.remove(part)
        shutil.copy2(src, part, follow_symlinks=False)
        os.replace(part, dst)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(part)
        raise


def create(images=False, reason="manual"):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    tail = ("" if reason == "manual" else "-" + re.sub(r"[^a-z]+", "-", reason)) + ".tar.gz"
    name = f"{PREFIX}{stamp}{tail}"
    for n in range(2, 100):                   # a name is one backup's: two that end in the same second (or after the
        if not os.path.lexists(DIR + "/" + name) and not os.path.lexists(DIR + "/." + name):   # clock went back) got
            break                             # the same name, and the second replaced the first (audit 12-08, M101)
        name = f"{PREFIX}{stamp}-{n}{tail}"
    tmp = tempfile.mkdtemp()
    try:
        # the accounts travel in twinax-data (accounts.json, the one store since the switch): the old platform's database is
        # never dumped (a stale dump re-added accounts deleted since, full review 12-06, D5/D6)
        labs = sum(len([f for f in fs if labpath.names_lab(f)]) for _, _, fs in os.walk(core.LABS))
        with open(tmp + "/backup.json", "w") as f:
            json.dump({"created": int(time.time()), "labs": labs, "images": bool(images), "reason": reason, "host": os.uname().nodename}, f)
        never, store = never_packed(), imagepaths.oci_root()
        data_skip = lambda p: _lockfile(os.path.basename(p)) or any(imagepaths.inside(p, n) for n in never)
        # twinax's image folders, and the old server's while it is there; and the container images' exports: one made
        # from an engine that is gone (an image built there) is the only copy of that image (recheck F5)
        folders = [(arc, folder) for arc, folder in (("images", imagepaths.IMAGES_ROOT), ("oci", store),
                   ("addons", imagepaths.LEGACY), ("ctr", os.path.join(core.DATA, "engine", "ctr")))
                   if images and os.path.isdir(folder)]
        _room(DIR, _archive_size(_bytes(core.LABS) + _bytes(core.DATA, data_skip) + sum(_bytes(f, staging) for _, f in folders),
                                 images), "this backup")
        part = DIR + "/." + name
        os.close(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))   # root-only from its first byte (M-10 test)
        with _Archive(open(part, "wb", buffering=0)) as out, tarfile.open(fileobj=out, mode="w:gz", compresslevel=6) as t:
            t.add(tmp + "/backup.json", "backup.json")
            add_tree(t, core.LABS, "labs")
            add_tree(t, core.DATA, "twinax-data", skip=data_skip)
            if images:
                for arc, folder in folders:              # an upload or a conversion still being staged is not an image yet
                    add_tree(t, folder, arc, skip=staging)
            elif os.path.isfile(os.path.join(store, "images.json")):
                # the container images' names (which image each name points at), without the images themselves: a
                # restore moves names to the backup's images and never removes an image, so this small table is all
                # that going back needs. Without it, undoing a restore left a name on the restored image, and a device
                # started from the wrong one (audit 12-08, M106)
                t.add(os.path.join(store, "images.json"), "oci/images.json")
        os.chmod(part, 0o600)
        onewriter.publish(part, DIR + "/" + name, new=True)   # never over a backup that is there (the name's check and
        return name                                           # its taking are one step: FileExistsError otherwise)
    except BaseException:
        try:                                      # a backup that did not finish leaves nothing behind (12-02)
            os.remove(part)
        except (OSError, UnboundLocalError):
            pass
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        for p in glob.glob(DIR + "/.*-backup-*"):
            if time.time() - os.path.getmtime(p) > 3600:
                os.remove(p)


def run_job(fn, label):
    def work():
        try:
            r = fn()
            state.update(ok=True, message=f"{label}: {r}")
        except Exception as e:
            state.update(ok=False, message=f"{label} failed: {getattr(e, 'msg', e)}")
        finally:
            state["job"] = None
    with lock:
        if state["job"]:
            raise Fail(409, "a backup or restore is already running")
        state.update(job=label, message="", ok=None)
    threading.Thread(target=work, daemon=True).start()
    return {"started": label}


def old_rows(sql_file):
    """The accounts of an older backup's EVE-NG dump (tables users and pods, scrubbed) as rows for
    accounts.import_users: how such a backup's accounts come back on a server without that database."""
    from movein.common import sql_tables
    tables = sql_tables(_text(sql_file))
    if not tables.get("users", {}).get("rows"):          # no account table, or an empty one: a damaged dump, never "no
        raise ValueError("no account can be read from its database dump")      # accounts" (audit 12-08, M57)
    cut = [t for t in ("users", "pods") if tables.get(t, {}).get("truncated")]
    if cut:                                               # the rows before the cut only: the rest would go in silence (C5)
        raise ValueError(f"its database dump ends inside the {' and '.join(cut)} table")
    pods = {}
    for p in tables.get("pods", {}).get("rows", []):
        pods.setdefault(p.get("username"), p)
    out = []
    for u in tables.get("users", {}).get("rows", []):
        p = pods.get(u.get("username")) or {}
        row = {k: u.get(k) for k in ("username", "password", "email", "name", "expiration", "folder", "html5", "cookie", "session", "ip", "role")}
        out.append({**row, "pod": p.get("id"), "pexpiration": p.get("expiration"), "lab": p.get("lab_id")})
    return out


# twinax's account files: a backup that has none of them (one made by the old platform) leaves the live ones as they are,
# and its accounts are added from its database dump; live sign-ins are never replaced by a backup's
ACCOUNT_FILES = ("accounts.json", "shared_pods.json")
LIVE_ONLY = ("sessions.json",)


def _members_safe(t):
    """-> (the members to extract, the names of links left out). Refused whole: a member named absolute or with `..`, a
    device file, a member written through another link of the archive (D20; review D9: `l2 -> .` then `l1 -> l2/l2/../..`
    passed a name-only check, and `l1/x` was then written outside). Left out, said in the restore's note: a link that points
    outside the extraction folder (an admin's disk linked from another disk, review D5: before, one such link made every
    backup holding it impossible to restore, labs and accounts with it)."""
    members = t.getmembers()
    tops = {m.name.partition("/")[0] for m in members if "/" in m.name}
    for m in members:                                 # a backup made before 0.5.11 of a labs, data or images folder that is a
        if m.issym() and m.name in tops:              # link: its files are in the archive, so it is a folder again (Duet B-102)
            m.type, m.linkname, m.mode = tarfile.DIRTYPE, "", 0o755
    links = {m.name.rstrip("/") for m in members if m.issym()}

    def through(path):                                # the path passes through a link member of the archive
        parts = path.split("/")
        return any("/".join(parts[:i]) in links for i in range(1, len(parts)))
    keep, left = [], []
    for m in members:
        name = m.name.rstrip("/")
        if m.name.startswith("/") or ".." in name.split("/"):
            raise Fail(400, "unsafe path in backup: " + m.name)
        if m.isdev() or m.isfifo():
            raise Fail(400, "unsafe file in backup: " + m.name)
        if through(name):
            raise Fail(400, "unsafe path in backup (written through a link): " + m.name)
        if m.issym() or m.islnk():
            # a symbolic link is read from its own folder, a hard link names another member of the archive
            raw = os.path.join(os.path.dirname(name), m.linkname) if m.issym() else m.linkname
            target = os.path.normpath(raw)
            if m.linkname.startswith("/") or target == ".." or target.startswith("../") or through(raw) or \
                    (m.islnk() and target in left):
                left.append(m.name)
                continue
        keep.append(m)
    return keep, left


def _aside_of(name):
    """Where a restore puts the backup's copy of an image file that differs here: one folder per backup, beside the image
    folder, so the same backup restored again (or a cut restore finished) makes no second copy (BD3-N2)."""
    return os.path.join(os.path.dirname(imagepaths.IMAGES_ROOT.rstrip("/")), "images-from-backup",
                        os.path.basename(name or "backup").removesuffix(".tar.gz"))


def _copied_again(members, name):
    """{folder: bytes} of what _data_phase copies out of the staged files: the data and images that are not here yet or
    differ. Uncounted, the disk filled after the labs and the accounts were swapped (BD3-15)."""
    data, oci, img = os.path.realpath(core.DATA), imagepaths.oci_root(), imagepaths.IMAGES_ROOT
    roots = {"twinax-data": data, "images": img, "addons": img, "oci": oci, "ctr": os.path.join(data, "engine", "ctr")}
    never = [os.path.join(data, r) for r in RUN_STATE] + [os.path.realpath(p) for p in never_packed() if p != oci]
    out, seen = {}, set()
    for m in members:
        top, _, rel = m.name.partition("/")
        dst = os.path.join(roots.get(top, ""), rel)
        if top not in roots or not rel or not m.isfile() or dst in seen or \
                top == "twinax-data" and any(dst == n or dst.startswith(n + "/") for n in never):
            continue
        seen.add(dst)
        where = roots[top]
        with contextlib.suppress(OSError):
            st = os.lstat(dst)
            if (st.st_size, int(st.st_mtime)) == (m.size, int(m.mtime)) or top in ("addons", "ctr"):     # never replaced
                continue
            where = _aside_of(name) if top == "images" else where
        out[where] = out.get(where, 0) + m.size
    return out


def _room_for(dest, members, name):
    """Fail(507) unless each disk a restore writes to can take all of it: the staged files in `dest`, then their copies.
    Two folders on one disk are told by its size and free space (a btrfs subvolume has a device number of its own)."""
    disks = {}
    for where, n in [(dest, sum(m.size for m in members if m.isfile())), *_copied_again(members, name).items()]:
        where = os.path.abspath(where)
        while not os.path.isdir(where):
            where = os.path.dirname(where)
        du = shutil.disk_usage(where)
        disks.setdefault((du.total, du.free >> 24), [where, 0])[1] += n
    for where, n in disks.values():
        _room(where, n, "this restore")


def _extract(t, dest, name=""):
    """-> the names of links left out. Directory modes come back from the archive (tarfile's "data" filter drops them, so a
    root-only folder came back open: review D8), never writable by group or others."""
    members, left = _members_safe(t)
    _room_for(dest, members, name)                    # before its first byte is written (BD3-15)
    if hasattr(tarfile, "data_filter"):
        def data_or_left(m, path):
            try:
                return tarfile.data_filter(m, path)
            except (tarfile.AbsoluteLinkError, tarfile.LinkOutsideDestinationError):
                left.append(m.name)
                return None
        try:
            t.extractall(dest, members=members, filter=data_or_left)
        except tarfile.FilterError as e:
            raise Fail(400, f"unsafe member in backup: {e}")
    else:                                             # a Python before the extraction filters: checked above
        t.extractall(dest, members=members)
    for m in members:
        if m.isdir():
            with contextlib.suppress(OSError):
                os.chmod(os.path.join(dest, m.name), m.mode & 0o755)
    return left


def _own_tree(root, model):
    """Every file of a staged tree belongs to whoever owns `model` (the live labs folder): the data filter drops the owners,
    and an older Python restores the archive's (review D8; the D2 rule of labs.own_like, never a fixed account name)."""
    if os.getuid() != 0:
        return
    try:
        st = os.stat(model)
    except OSError:
        return
    for r, dirs, files in os.walk(root):
        for n in [r] + [os.path.join(r, x) for x in dirs + files]:
            with contextlib.suppress(OSError):
                os.lchown(n, st.st_uid, st.st_gid)


def _tokens_of(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return d.get("tokens") if isinstance(d, dict) and isinstance(d.get("tokens"), dict) else {}
    except (OSError, ValueError):
        return {}


def _live_tokens_kept(state_file, tokens=None):
    """An older backup's state.json brings back timers and settings; its API tokens never come back through it (they are
    imported for the accounts the restore added only, D9): the tokens kept there stay the live ones. Under core.lock:
    core.save_state writes the same temp file (review D11). `tokens`: the live ones as the restore's note kept them, for
    a restore finished at the next start, where memory holds none yet (resume)."""
    with core.lock:
        try:
            with open(state_file) as f:
                d = json.load(f)
        except (OSError, ValueError):
            return
        if not isinstance(d, dict):
            return
        d["tokens"] = dict(tokens if tokens is not None else (getattr(core, "tokens", {}) or {}))
        with open(state_file + ".tmp", "w") as f:
            json.dump(d, f)
        os.replace(state_file + ".tmp", state_file)


def _rights_ok(path):
    """A rights file that can be used: a JSON object. A damaged one in place of the live one made every account an
    administrator at the next start."""
    try:
        with open(path) as f:
            d = json.load(f)
        return isinstance(d, dict) and isinstance(d.get("users", {}), dict)
    except (OSError, ValueError, RecursionError):
        return False


def _data_phase(tmp, j):
    """Everything of a restore after the lab tree's swap: twinax's own data, the account store, the images. Each step
    copies or merges from the staged folder and can be done again from its start, so a restore cut inside it is finished
    by doing it again (resume). -> the note for the result's sentence. OSError = it failed half-way."""
    note = ""
    store = imagepaths.oci_root()
    import accounts, policy
    has_sql, has_accounts = bool(j["has_sql"]), bool(j["has_accounts"])
    older = has_sql and not has_accounts
    if os.path.isdir(tmp + "/twinax-data"):
        note += _cluster_pki(tmp + "/twinax-data/cluster", os.path.join(core.DATA, "cluster"))
        live_policy = j.get("live_policy") if older else None   # read before the backup's replaced it (review D7)
        rights = os.path.join(core.DATA, "policy.json")
        keep = {os.path.join(core.DATA, r) for r in RUN_STATE + LIVE_ONLY + ACCOUNT_FILES} | never_packed() | {rights}
        del DB_KEPT[:]
        with pki.LOCK:               # no cluster thread makes or reads certificates while they are replaced
            for item in os.listdir(tmp + "/twinax-data"):
                if os.path.join(core.DATA, item) in keep or _lockfile(item) or _temp(item):
                    continue
                _put(os.path.join(tmp + "/twinax-data", item), os.path.join(core.DATA, item), keep)
        twinaxnames._seed.clear()    # the device ids now come from the restored server's seed (read again at the next use)
        staged_rights = tmp + "/twinax-data/policy.json"
        if os.path.lexists(staged_rights) and not _rights_ok(staged_rights):
            note += ("; the backup's rights file (policy.json) is damaged: this server's own stays, and an account the backup "
                     "adds is a user until an administrator changes it")
        elif os.path.lexists(staged_rights):
            with policy.writing():   # the rights under their own lock: a writer in another process (the move-in copy
                # step) never saves its older copy over it (round 9, 2). The live entries kept are those of now, read in
                # the same hold: a move-in's admins given since the restore began stay (round 10, item 4); the snapshot
                # only when the file cannot be read or is already the backup's (a resumed restore)
                mine = accounts.taken_names() if live_policy is not None else None     # this server's own accounts
                if live_policy is not None and not (os.path.exists(rights) and filecmp.cmp(staged_rights, rights, shallow=False)):
                    live_policy = policy.read_file() or live_policy
                elif live_policy is not None and isinstance(j.get("live_accounts"), list):
                    mine = set(j["live_accounts"])      # resumed: the backup's accounts may be in the store already
                _put(staged_rights, rights)
                if live_policy is not None:
                    back = policy.keep_live_entries(live_policy, mine)    # accounts made after the backup keep their role
                    if back:
                        note += f"; {len(back)} accounts made after the backup keep the role they had ({', '.join(back[:5])})"
                    live_policy = None
        if DB_KEPT:
            note += (f"; {len(DB_KEPT)} databases could not be read in now and were kept as they are ({', '.join(DB_KEPT)}): "
                     "restore again when the server is quiet")
        if has_accounts:             # the account store alone under its own lock, only for its two files: no change of
            with accounts.replaced():    # it is lost in between, and no request waits for the whole copy (D18, review D12)
                for item in ACCOUNT_FILES:
                    staged = os.path.join(tmp, "twinax-data", item)
                    if os.path.lexists(staged):
                        _put(staged, os.path.join(core.DATA, item))
                    else:                    # the backup's accounts had no share pins: the live ones named other accounts
                        with contextlib.suppress(FileNotFoundError):     # (agy 7)
                            os.remove(os.path.join(core.DATA, item))
        # no policy.json in the backup: the live one was never touched, its entries are the live ones; putting the
        # restore's start snapshot back would only undo the changes made since (review 12-11 round 11, item 2)
    if older:                                # an older backup: its accounts from its dump, never a database load
        accounts.forget()                    # what was just put in place is read again
        rows = old_rows(tmp + "/eve_ng_db.sql")
        if "adding" not in j:                # who this restore adds, in the journal BEFORE the store is written: a restore
            ok = getattr(accounts, "USER_OK", None)     # a name the store refuses is never "added" (helper, part 3)
            fold = lambda n: str(n).rstrip(" ").casefold()
            # the made-up account is not "here": the backup's of its name takes its place and is one this restore adds. Left
            # out, a restore cut now and finished later left it the made-up one's administrator entry (readers 12-15, M3)
            have, adding = accounts.taken_names(), {}
            for n in sorted(str(r["username"] or "") for r in rows if not ok or ok.fullmatch(str(r["username"] or ""))):
                if fold(n) not in have:                # the store finds an account without case (accounts._find): `Bob`
                    adding.setdefault(fold(n), n)      # in the backup is `bob` here, kept, never "added" (recheck F1)
            j["adding"] = sorted(adding.values())       # resumed after a cut there
            _journal_write(core.LABS, j)     # found them "kept" and gave them no role, token or shared pod (12-09, C2)
        got_rows = accounts.import_users(rows)
        # "replaced" ones are in it too: they took a made-up account's place
        added = sorted(set(got_rows["added"]) | set(j["adding"]))
        kept = [k for k in got_rows.get("kept") or [] if k not in j["adding"]]    # this restore's own, before a cut
        if got_rows.get("refused"):          # a name twinax cannot manage or delete (M15): said, with what to do
            note += (f"; {len(got_rows['refused'])} accounts of the backup have a name twinax does not take (letters, digits, "
                     f"_ . @ - only) and were not brought over: {', '.join(sorted(got_rows['refused'])[:10])}: rename them "
                     "on the old server, or make them again here")
        if kept:                             # said, with the names: before, the restore said "restored" and an account
            note += (f"; {len(kept)} accounts of the backup are here already and were kept as they are now (their saved "   # whose
                     f"password, expiry and folder were not brought back): {', '.join(sorted(kept)[:10])}"                # password was
                     + (" ..." if len(kept) > 10 else ""))                                                               # lost stayed out (M58)
        if added:
            note += (f"; {len(added)} accounts of the backup were added "
                     "(accounts already here are kept as they are)")
            # the role each had there (D10): admin, unless the backup's own rights file had given every account its entry
            # (entries_written): one without an entry was a "user" on that server (audit 12-13, B2-03)
            from movein.common import platform_role
            theirs = tmp + "/twinax-data/policy.json"
            usable = _rights_ok(theirs)
            if usable:
                with open(theirs) as f:
                    was = "user" if json.load(f).get("entries_written") else "admin"
            else:                                # there and says nothing: never an administrator on a guess
                was = "user" if os.path.lexists(theirs) else "admin"
            lesser = {r["username"]: {"role": platform_role(r.get("role"))} for r in rows if platform_role(r.get("role")) != "admin"}
            # the backup's own rights file is in place by now: its entries stand. Without it, an entry under the name of an
            # account that was not here is a deleted or made-up account's, never this one's
            made = policy.add_entries(added, role=was, rights=lesser if was == "admin" else None,
                                      over=not usable)
            less = [n for n in made if was == "admin" and n in lesser]
            if len(made) > len(less):
                note += f"; each was given the {was} role it had ({', '.join(n for n in made if n not in less)})"
            if less:
                note += f"; not administrators there, nor here: {', '.join(less)}"
            n = accounts.import_tokens(_tokens_of(tmp + "/twinax-data/state.json"), only=set(added))
            if n:
                note += f"; {n} API tokens of those accounts came back"
            n = _shares_back(tmp + "/twinax-data/shared_pods.json", set(added))
            if n:
                note += f"; {n} of them work in the shared pod they had"
        _live_tokens_kept(os.path.join(core.DATA, "state.json"), j.get("tokens"))   # nobody else's token comes back (D9)
    # images (an older backup's image folder too) come back into twinax's own image folder only: the old one is never
    # written. A file here that differs from the backup's stays (review D21: the devices' disks, on the agents and never
    # restored, are written over the base they have now; another base under them corrupts them): the backup's copy is put
    # beside the image folder, named in the note, for an admin to take (BD3-09: a damaged image had no way back).
    # twinax's own copy goes first, and an old copy of the same file only fills what is missing, so twinax's wins
    replaced, kept = [], []
    aside = _aside_of(j.get("name"))
    for d in ("images", "addons"):
        if os.path.isdir(f"{tmp}/{d}"):
            os.makedirs(imagepaths.IMAGES_ROOT, exist_ok=True)
            r, k = _merge_files(f"{tmp}/{d}", imagepaths.IMAGES_ROOT, aside=aside if d == "images" else None)
            replaced, kept = replaced + r, kept + k
    if replaced:
        note += (f"; {len(replaced)} image files here differ from the backup's and were kept (devices' disks are made "
                 f"over them); the backup's copies are in {aside}, to put in place by hand once no device uses them, or "
                 "to delete (twinax lab never uses that folder): "
                 + ", ".join(replaced[:5]) + (" ..." if len(replaced) > 5 else ""))
    if kept:
        note += (f"; {len(kept)} image files already here differ from the backup's older copy or are a folder, and were kept: "
                 + ", ".join(kept[:5]) + (" ..." if len(kept) > 5 else ""))
    if os.path.isdir(tmp + "/oci"):            # the container images: merged, never one removed (review D4)
        _, stay = _merge_oci(tmp + "/oci", store)
        if stay:
            note += (f"; {len(stay)} container image names stay on the image they point at now (the backup's image of that "
                     f"name is no longer on this server, or is damaged in the backup): {', '.join(sorted(stay)[:5])}" + (" ..." if len(stay) > 5 else ""))
    if os.path.isdir(tmp + "/ctr"):            # exported container images: the missing ones join, none is replaced (F5)
        _merge_files(tmp + "/ctr", os.path.join(core.DATA, "engine", "ctr"))
    if has_sql:                      # said, never left for the user to find at the first start (audit 12-08, M2)
        note += ("; a backup made on the old platform holds no device disks and nothing containers saved: until the move-in copy "
                 "brings them from the old server's disk, those devices start from their images")
    if (has_accounts or has_sql) and not policy.managers():     # (readers 12-15, M1: nothing said it, and nobody could then manage it)
        note += f"; no account that can sign in here is an administrator: give one the role, as root, with `{policy.MAKE_ADMIN}`"
    return note


def _shares_back(staged, users):
    """An older backup (accounts from its database dump) carried its shared-pod settings in its own shared_pods.json; the
    restore brought back the accounts and skipped the file (audit 12-08, M32). The entries of the accounts it added come
    back; an account already here keeps the setting it has. -> how many came back."""
    import accounts
    try:
        with open(staged) as f:
            old = json.load(f)
    except (OSError, ValueError):
        return 0
    if not isinstance(old, dict):
        return 0
    share = os.path.join(core.DATA, "shared_pods.json")
    with accounts.replaced():
        try:
            with open(share) as f:
                now = json.load(f)
        except (OSError, ValueError):
            now = {}
        now = now if isinstance(now, dict) else {}
        back = {u: v for u, v in old.items() if u in users and u not in now}
        if back:
            with open(share + ".tmp", "w") as f:
                json.dump({**now, **back}, f)
            os.chmod(share + ".tmp", 0o644)
            os.replace(share + ".tmp", share)
    return len(back)


def _journal(labs):
    return labswap.journal_of(labs)              # one rule: the labs move refuses while it is there


def _journal_write(labs, j):
    p = _journal(labs)
    with os.fdopen(os.open(p + ".part", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:   # it holds the live API tokens
        json.dump(j, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(p + ".part", p)


def _journal_drop(labs):
    with contextlib.suppress(OSError):
        os.remove(_journal(labs))


_using = set()          # the staged folders of the restore running now: never taken for a stale one


def _drop_stale(labs):
    """The staged folders a restore left when it was killed while it unpacked (it holds as much as the backup: left, it
    refused every restore and backup for room). Never one a running restore uses. -> the folders removed. Never raises."""
    gone = []
    for p in glob.glob(os.path.join(os.path.dirname(labs), ".twinax-restore-*")):
        if p not in _using:
            shutil.rmtree(p, ignore_errors=True)
            gone.append(p)
    return gone


def resume():
    """What a restore cut by a kill left is dealt with (`_resume`); then any staged folder that no note names, which a
    restore cut while it unpacked leaves (no note is written before that ends): one sentence in the log."""
    try:
        return _resume()
    finally:
        gone = _drop_stale(os.path.realpath(core.LABS))
        if gone:
            logging.warning("restore: removed %s, left by a restore that was cut while it unpacked (nothing of it was in use)",
                            ", ".join(gone))


def _resume():
    """At the service's start, before anything is read or served: a restore the service was cut in (a kill, a power
    cut) is brought to one of its two ends. Cut before the backup's labs were in place: the labs are back as they were
    (core.put_back_labs, just before) and nothing else was touched. Cut after: the rest (data, accounts, images) is done
    again from the staged folder. Before this, the second case left the backup's labs with the accounts from before the
    restore and no word of it (audit 12-08, M102). Never raises. -> the sentence said, or None when no restore was cut."""
    labs = os.path.realpath(core.LABS)
    try:
        with open(_journal(labs)) as f:
            j = json.load(f)
        tmp, name, safety = str(j["tmp"]), str(j["name"]), str(j["safety"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as e:
        logging.error("restore: the note of a cut restore could not be read (%s): look at the labs and the accounts", e)
        _journal_drop(labs)
        return None
    ok = True
    if os.path.dirname(tmp) != os.path.dirname(labs) or not os.path.basename(tmp).startswith(".twinax-restore-"):
        ok, said = False, f"the restore of {name} was cut half-way and its note names no staged folder of ours"
    elif os.path.isdir(tmp + "/labs"):                # the backup's tree never took the live one's place
        ok, said = False, f"the restore of {name} was cut before the labs were replaced: everything is as it was before it; restore it again"
    else:
        try:
            note = _data_phase(tmp, j)
            _mark_restored(name, tmp)
            said = f"restored {name} (finished at this start: the service was cut during the restore); the state before was saved as {safety}" + note
        except Exception as e:
            ok = False
            said = (f"the restore of {name} was cut half-way and could not be finished ({e}): the labs are the backup's, the "
                    f"accounts and settings may be from before. Restore {name} again, or {safety} to go back")
    (logging.warning if ok else logging.error)("restore: %s", said)
    with contextlib.suppress(OSError):
        durable.write(LAST, json.dumps({"ok": ok, "message": "restore: " + said, "at": int(time.time())}))
    _load_last()                                         # read at import, before this: the page showed no result (agy 5)
    _journal_drop(labs)
    shutil.rmtree(tmp, ignore_errors=True)
    return said


def _whole(src, tmp, name):
    """The archive unpacked and read to its end, where gzip's checksum of all of it is compared: the tar format checks its
    headers only, and labs with wrong text came back as "restored" (final audit, Duet B-107). -> the links left out."""
    try:
        with tarfile.open(src) as t:
            left = _extract(t, tmp, name)                     # never written outside the extraction folder (D20)
            while t.fileobj.read(1 << 20):
                pass
            return left
    except (tarfile.ReadError, gzip.BadGzipFile, EOFError, zlib.error) as e:
        raise Fail(400, f"this backup file is damaged ({e}): nothing was changed. Copy it here again, or use another one")


def _mounted(path, table="/proc/self/mountinfo"):
    """Is something mounted right at `path`? (os.path.ismount also says so of a btrfs subvolume, which can be renamed.)"""
    try:
        with open(table) as f:
            return path in {re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), l.split(" ")[4]) for l in f}
    except (OSError, IndexError):
        return False


def restoring():
    """A restore runs, or has ended and the service is about to start again on its data: no device starts now."""
    return state["job"] == "restore" or bool(getattr(core, "FROZEN", [False])[0])


def restore(name):
    """Staged (audit M-10, 12-04): extracted and checked beside the lab tree (same filesystem) before anything live is
    touched; then the lab tree by two renames (undone if the second fails; a mark beside the tree says a swap is under way,
    so a start after a cut puts the tree back: core.put_back_labs); then twinax's data (the account store alone under its
    own lock). The tree it replaced stays as `<labs>.restore-old` until the next restore's swap succeeded. The accounts
    come from the backup's accounts.json, or (an older backup) from its database dump through import_users: a database is
    never loaded (D6). Nothing live is removed that the backup does not carry: captures, the off-server key, sign-ins, the
    container images and device images are kept or merged (review D3, D4, D21). A server with no lab tree restores into
    an empty one (D1)."""
    if core.running_rows(strict=True):               # every builder and machine (fixes2 review, item 11)
        raise Fail(409, "Stop all devices before restoring a backup.")
    src = DIR + "/" + name
    labs = os.path.realpath(core.LABS)               # a link to another disk stays: its folder there is what is swapped
    if _mounted(labs):                        # a mount point cannot be renamed: said before the work, not after (Duet B-113)
        raise Fail(409, f"the labs folder {labs} is a disk of its own, which cannot be exchanged: mount that disk at "
                        f"{os.path.dirname(labs)} instead, with the labs in its folder {os.path.basename(labs)}")
    os.makedirs(os.path.dirname(labs), exist_ok=True)        # a server that never had a lab tree (D1)
    labswap.put_back(labs, say=logging.error)        # a cut restore's tree back BEFORE the safety backup (item 4a, review D1)
    _drop_stale(labs)                                # before the safety backup: it asks the room the cut one's folder holds
    safety = create(False, "before-restore")
    old, mark = labswap.old_of(labs), labswap.mark_of(labs)
    shutil.rmtree(old + ".gone", ignore_errors=True)  # a half-removed one would make the swap fail after the database load
    if os.path.lexists(old + ".gone"):
        raise Fail(500, f"{old}.gone could not be removed: remove it, then restore again; nothing was changed")
    tmp = tempfile.mkdtemp(dir=os.path.dirname(labs), prefix=".twinax-restore-")      # beside the tree: the rename is atomic
    _using.add(tmp)
    try:
        left = _whole(src, tmp, name)
        has_sql = os.path.exists(tmp + "/eve_ng_db.sql")
        has_accounts = os.path.isfile(tmp + "/twinax-data/accounts.json")
        if not os.path.isdir(tmp + "/labs") or not (has_sql or has_accounts):
            raise Fail(400, "this file is not a backup made by this platform")
        _own_tree(tmp + "/labs", labs if os.path.isdir(labs) else os.path.dirname(labs))    # the live tree's owner (D8)
        store, data = imagepaths.oci_root(), os.path.realpath(core.DATA)
        sub = store[len(data) + 1:] if imagepaths.inside(store, data) and store != data else None
        staged_oci = os.path.join(tmp, "twinax-data", sub) if sub else None
        if staged_oci and os.path.isdir(staged_oci) and not os.path.isdir(tmp + "/oci"):
            os.rename(staged_oci, tmp + "/oci")           # an older backup packed the image store inside its data (D7)
        if has_accounts:                              # read as the store reads it, BEFORE the labs are touched: a torn file
            try:                                      # passed on being there, and the store then came back from its
                import accounts                       # previous copy, the live accounts (12-09, C3)
                accounts._read(tmp + "/twinax-data/accounts.json", "users")
            except Exception as e:
                raise Fail(400, f"this backup's accounts cannot be read ({e}): nothing was changed")
        if has_sql and not has_accounts:              # an older backup: its accounts must be readable BEFORE the labs are
            try:                                      # touched (M57: a damaged dump was found after the swap, and whatever
                old_rows(tmp + "/eve_ng_db.sql")      # could be read of it, possibly nothing, became the accounts)
            except Exception as e:
                raise Fail(400, f"this backup's accounts cannot be read ({e}): nothing was changed")
        # written before the first rename, dropped when this call ends in any way of its own: only a cut (a kill, a power
        # cut) leaves it, and the next start then finishes the restore or finds nothing changed (resume; audit M102)
        import accounts, policy
        older = has_sql and not has_accounts
        journal = {"name": name, "tmp": tmp, "safety": safety, "has_sql": has_sql, "has_accounts": has_accounts,
                   "live_policy": policy.read_file() if older else None, "at": int(time.time()),
                   "live_accounts": sorted(accounts.taken_names()) if older else None,
                   "tokens": dict(getattr(core, "tokens", {}) or {})}
        try:                                              # the restored labs on the disk before the swap: synced inside it,
            durable._sync_tree(tmp + "/labs")             # file by file, there were no labs for as long as that took (E1-N8)
        except OSError as e:
            raise Fail(500, f"the restored labs could not be written to the disk ({e}): nothing was changed")
        if core.running_rows(strict=True):                # one whose start was under way when this began (Duet B-105)
            raise Fail(409, "A device was started meanwhile: stop all devices, then restore again. Nothing was changed.")
        _journal_write(labs, journal)
        import engine                                     # the edits still in the write delay go to the tree being set
        engine.flush_all()                                # aside; after the swap the old tree's labs leave memory, so no
        had = os.path.lexists(labs)                       # save replays them onto a restored lab of that path (agy 7)
                                                          # (a server with no lab tree yet: nothing to set aside, D1)
        with open(mark, "w") as f:                        # a swap is under way: a start after a cut puts the tree back;
            f.write(tmp + "/labs")                        # it names the staged tree: gone = the swap finished (C7)
            f.flush()
            os.fsync(f.fileno())
        if had:
            if os.path.lexists(old):                      # the previous restore's tree goes only once this swap worked
                durable.moved(old, old + ".gone")
            try:
                durable.moved(labs, old)
            except OSError as e:
                if os.path.lexists(old + ".gone"):
                    durable.moved(old + ".gone", old)
                os.remove(mark)
                raise Fail(500, f"the labs could not be swapped ({e}); the labs are as they were")
        try:
            durable.moved(tmp + "/labs", labs)
        except OSError as e:
            if had:
                try:
                    durable.moved(old, labs)              # the live tree back as it was
                except OSError:                           # the mark stays: the next start puts it back
                    raise Fail(500, f"the labs could not be swapped ({e}) nor put back: they are in {old} (the service puts "
                                    f"them back at its next start)")
                if os.path.lexists(old + ".gone"):
                    durable.moved(old + ".gone", old)
            os.remove(mark)
            raise Fail(500, f"the labs could not be swapped ({e}); the labs are as they were")
        os.remove(mark)
        engine.forget_all()
        shutil.rmtree(old + ".gone", ignore_errors=True)
        note = ""
        if left:                                          # links to other disks: said, never a refused restore (review D5)
            note += (f"; {len(left)} links to files outside the backup were left out: " + ", ".join(left[:5])
                     + (" ..." if len(left) > 5 else ""))
        frozen = getattr(core, "FROZEN", [False])
        frozen[0] = True                           # the restored state.json is never overwritten by this process's
        try:                                              # timers, settings and tokens until its restart (agy 7)
            note += _data_phase(tmp, journal)
        except BaseException as e:                       # any failure, not only a disk's: left frozen, the service kept no
            frozen[0] = False                            # setting or token until a restart nobody asked for (recheck, agy 7)
            if not isinstance(e, OSError):
                raise
            raise Fail(500, f"labs restored, but the platform's own data or the images failed half-way ({e}): restore "
                            f"{safety} to go back to the state before")
        said = f"restored {name}; the state before was saved as {safety}" + note
        if note:
            logging.warning("restore: %s", note[2:])     # the service log keeps it too
        _journal_drop(labs)                              # the whole restore is in place
        _mark_restored(name, tmp)
        shutil.rmtree(tmp, ignore_errors=True)           # before the restart is armed: a stop does not run `finally` (item 4)
        # twinax reloads its restored data on restart (tokens, timers, NAT cloud); systemd restarts it 2 s from now (without
        # the accuracy a timer may fire up to a minute late, and the sign-in popup reloads into the restart)
        r = subprocess.run(["systemd-run", "--on-active=2", "--timer-property=AccuracySec=100ms", "systemctl", "restart", "twinax"], capture_output=True, text=True)
        if r.returncode != 0:                             # said, never silent (audit M-10)
            said += f"; the service could not be restarted by itself ({(r.stderr or '').strip()[-120:]}): restart it to load the restored data"
        try:                                  # the in-memory message ends with this process
            durable.write(LAST, json.dumps({"ok": True, "message": "restore: " + said, "at": int(time.time())}))
        except OSError:
            pass
        return said
    finally:
        _journal_drop(labs)                              # an error of its own was said to the caller: nothing to finish later
        shutil.rmtree(tmp, ignore_errors=True)
        _using.discard(tmp)


# run state a restore never brings back (audit M-27, D-4 by the lead 12-04): what runs, is wanted, or was synced from
# members stays as it is now; a week-old backup must not start every device that ran a week ago
RUN_STATE = ("engine/boot.json", "engine/wanted", "cluster/desired.json", "cluster/desired.json.bak",
             "cluster/placement-auto.json", "cluster/placement-auto.json.bak", "cluster/sync",
             "cluster/labs-seen.json", "cluster/labs-seen.json.bak")       # which old disks are still to be wiped: one done since is not


DB_KEPT = []                                      # databases a restore could not read in through SQLite: kept, said in its note


def _remove_but(p, keep):
    """Removes `p`, except the paths of `keep` inside it: a live folder the backup lacks went whole, with what a restore
    never touches in it (recheck F5: the lab browser's image under a running browser)."""
    if not (os.path.isdir(p) and not os.path.islink(p)):
        if not _lockfile(os.path.basename(p)):
            os.remove(p)
    elif not any(k.startswith(p + os.sep) for k in keep) and not any(_lockfile(f) for _, _, fs in os.walk(p) for f in fs):
        shutil.rmtree(p)
    else:                                         # a lock file inside stays where its holder has it
        for n in os.listdir(p):
            if os.path.join(p, n) not in keep:
                _remove_but(os.path.join(p, n), keep)


def _put(src, dst, keep=()):
    """Copy src over dst with no moment where a file of dst is missing: threads keep reading data/ during a restore (one
    found ca.pem gone and made a new CA, 2026-11-29). Each file is swapped in whole; files of dst not in src go after. A
    folder that is there keeps its own mode (review D8: a root-only folder was opened)."""
    if os.path.isdir(src) and not os.path.islink(src):
        if os.path.lexists(dst) and (os.path.islink(dst) or not os.path.isdir(dst)):
            os.remove(dst)
        new = not os.path.isdir(dst)
        os.makedirs(dst, exist_ok=True)
        if new:
            shutil.copystat(src, dst)
        # an older backup's lock file is never put over a live one; its half-written files are nobody's (BD3-N5)
        names = {n for n in os.listdir(src) if not _lockfile(n) and not _temp(n)}
        for n in names:
            if os.path.join(dst, n) in keep:
                continue
            if any(n == d + x and _sqlite(os.path.join(src, d)) for d in names for x in ("-wal", "-shm", "-journal")):
                continue                          # an older backup's log: read with its database by SQLite, never copied
            _put(os.path.join(src, n), os.path.join(dst, n), keep)
        for n in set(os.listdir(dst)) - names:
            p = os.path.join(dst, n)
            if p in keep or _lockfile(n) or any(n == d + x and _sqlite(os.path.join(dst, d)) for d in names for x in ("-wal", "-shm")):
                continue                          # a database's live log stays its own: the rows came in through SQLite
            _remove_but(p, keep)
        return
    if os.path.isdir(dst) and not os.path.islink(dst):
        shutil.rmtree(dst)
    if _sqlite(src) and _sqlite(dst):             # a database open in the service's threads: its rows replaced through
        try:                                      # SQLite, never its file under its live log (agy 6)
            _sqlite_copy(src, dst)
            return
        except Exception as e:                    # sqlite3.Error: the live one stays as it is, said in the note. Swapped as a
            logging.warning("restore: %s kept as it is (%s)", dst, e)   # file with its log removed under the service's open
            DB_KEPT.append(os.path.basename(dst))                       # connections, it could be corrupted (recheck, agy 6)
            return
    _copy_in(src, dst)


def _merge_files(src, dst, aside=None):
    """src's files join dst; a file (or link, or folder in the way) dst already has is never replaced. With `aside`, the
    backup's copy of a file with another size or time goes there, under its own path (images: BD3-09 and review D21).
    -> (the names set aside, the names kept that differ), for the note."""
    replaced, kept = [], []
    for r, dirs, files in os.walk(src):
        rel = os.path.relpath(r, src)
        here = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(here, exist_ok=True)
        for n in files + [d for d in dirs if os.path.islink(os.path.join(r, d))]:   # a linked folder is a link, kept as one
            s, t = os.path.join(r, n), os.path.join(here, n)
            if os.path.lexists(t):
                a, b = os.lstat(s), os.lstat(t)
                if (a.st_size, int(a.st_mtime)) == (b.st_size, int(b.st_mtime)):
                    continue
                if aside and not (os.path.isdir(t) and not os.path.islink(t)):
                    replaced.append(os.path.normpath(os.path.join(rel, n)))
                    t = os.path.join(aside, rel, n)
                    os.makedirs(os.path.dirname(t), exist_ok=True)
                    with contextlib.suppress(OSError):          # there since an earlier restore of this backup (BD3-N2)
                        b = os.lstat(t)
                        if (a.st_size, int(a.st_mtime)) == (b.st_size, int(b.st_mtime)):
                            continue
                else:
                    kept.append(os.path.normpath(os.path.join(rel, n)))
                    continue
            _copy_in(s, t)
    return replaced, kept


def _sound(blob):
    """A container image's file holds what its name says (the sha256 of its content)."""
    h = hashlib.sha256()
    try:
        with open(blob, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
    except OSError:
        return False
    return h.hexdigest() == os.path.basename(blob)


def _merge_blobs(src, dst):
    """The backup's blobs join the store's: one missing or damaged here comes from the backup when the backup's is sound. A
    damaged one in the backup never replaced a sound one here, nor counts as the image's (BD3-N4): its name stays put."""
    os.makedirs(dst, exist_ok=True)
    for n in os.listdir(src):
        s, t = os.path.join(src, n), os.path.join(dst, n)
        if os.path.lexists(t):
            if _sound(t):                # read whole: one damaged in place keeps its size and date (final audit B-008)
                continue
        if os.path.isfile(s) and not os.path.islink(s) and _sound(s):
            _copy_in(s, t)


def _merge_oci(src, dst):
    """The backup's container images join the live store (review D4: replacing it whole deleted every image pulled or
    loaded since, and the before-restore backup does not carry them): blobs are named by their content, so the missing ones
    are copied and none is removed; the backup's names win, the names only here stay. A name moves only onto an image
    whose files are all in the store after the merge: a backup made without images carries the names alone (M106), and
    a name moved onto an image removed since was listed as installed and could not start (audit 12-08, P-41).
    -> (the names added or changed, the names left where they point now)."""
    import registry
    if os.path.isdir(os.path.join(src, "blobs", "sha256")):
        _merge_blobs(os.path.join(src, "blobs", "sha256"), os.path.join(dst, "blobs", "sha256"))
    try:
        with open(os.path.join(src, "images.json")) as f:
            theirs = json.load(f)
    except (OSError, ValueError):
        theirs = {}
    changed, left = [], []
    if isinstance(theirs, dict) and theirs:
        st = registry.Store(dst)

        def whole(v):
            try:
                digests = [v.get("config")] + [l.get("digest") for l in v.get("layers") or []]    # (no manifest file is kept)
                if not v.get("layers") or not all(digests):   # {} or a record without its digests is not a whole image:
                    return False                          # it replaced a working tag (final review 12-09, C19)
                return all(os.path.isfile(st._blob(d)) for d in digests)
            except (AttributeError, TypeError, ValueError):
                return False

        def fold(table):
            for k, v in theirs.items():
                if table.get(k) != v:
                    if whole(v):
                        table[k] = v
                        changed.append(k)
                    else:
                        left.append(k)
        st._change(fold)
    return changed, left


def _cluster_pki(staged, live):
    """The cluster's certificates come back only as one matching set (CA key + certificate, listener key + certificate):
    any other mix cuts every member off, so the staged copy takes the live files instead. Returns a sentence or ''."""
    if not os.path.isdir(staged):
        return ""
    if pki.matching_set(staged):
        same = all(_same(os.path.join(staged, f), os.path.join(live, f)) for f in pki.PKI_FILES)
        return "" if same else "; the cluster certificates came from the backup: members added after it must be added again"
    for f in pki.PKI_FILES:
        s, l = os.path.join(staged, f), os.path.join(live, f)
        if os.path.lexists(s):
            os.remove(s)
        if os.path.isfile(l):
            shutil.copy2(l, s)
    return "; the backup's cluster certificates did not belong together, so the live ones were kept"


def _same(a, b):
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


def schedule():
    try:
        with open(SCHED) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"daily_at": "", "keep": 7, "images": False, "last": 0}


_retry = {"at": 0, "wait": 0, "tries": 0, "due": 0}
TRIES_A_DAY = 6                  # a daily backup that keeps failing (a full disk) is tried this often, then waits for tomorrow


def tick():
    s = schedule()
    if not s.get("daily_at") or state["job"]:
        return
    hh, mm = map(int, s["daily_at"].split(":"))
    lt = time.localtime()
    due = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
    if _retry["due"] != due:
        _retry.update(at=0, wait=0, tries=0, due=due)
    if time.time() >= due and s.get("last", 0) < due and time.time() >= _retry["at"] and _retry["tries"] < TRIES_A_DAY:
        def daily():
            try:
                _retry["tries"] += 1
                n = create(s.get("images", False), "daily")
            except Exception:                    # tried again later today, from 5 min doubling to 1 h (audit M-24); a few times
                _retry["wait"] = min(3600, _retry["wait"] * 2) if _retry["wait"] else 300     # only: each try may fill the disk
                _retry["at"] = time.time() + _retry["wait"]                                   # before it gives up (review)
                if _retry["tries"] >= TRIES_A_DAY:
                    logging.error("daily backup failed %d times today: tried again tomorrow", _retry["tries"])
                raise
            _retry.update(at=0, wait=0)
            now = schedule()                     # as it is now: a schedule changed during the backup is kept (review)
            now["last"] = int(time.time())       # the day is done only once its backup is written (audit M-24)
            durable.write(SCHED, json.dumps(now))
            for old in [b["name"] for b in listing() if b["reason"] == "daily"][int(now.get("keep", 7)):]:
                os.remove(DIR + "/" + old)
            return n
        try:
            run_job(daily, "daily backup")
        except Fail:
            pass                                 # another backup or restore runs: the next tick tries again


TICKS.append(tick)
_load_last()


def check_name(name):
    if not NAME_OK.fullmatch(name or "") or not os.path.exists(DIR + "/" + name):
        raise Fail(404, "no such backup")
    return name


_aside_seen = {"at": 0, "bytes": 0}


def _aside():
    return [os.path.join(core.DATA, "movein", t) for t in ("kept", "other-pods")]


def aside_bytes():
    """What the move from an old server set aside: in every backup and every copy to another machine until it is deleted
    (Duet's round 3, E3-08). Counted once a minute at most: the page asks every 3 s."""
    if not 0 <= time.time() - _aside_seen["at"] < 60:
        _aside_seen.update(bytes=sum(_bytes(p) for p in _aside()), at=time.time())
    return _aside_seen["bytes"]


def _drop_aside():
    n = sum(_bytes(p) for p in _aside())
    there = [p for p in _aside() if os.path.lexists(p)]
    if there:
        with open(os.path.join(core.DATA, "movein", ".lock"), "a") as lk:      # the copy's own lock (movein.copystep.copy)
            try:
                fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Fail(409, "a copy of the old server is running: wait for it to end") from None
            try:
                for p in there:
                    shutil.rmtree(p)
            finally:
                _aside_seen["at"] = 0
    return f"{n / 2**20:.1f} MB removed"


def b_list(c):
    core.need_admin(c.user)
    du = shutil.disk_usage(DIR)
    return {"backups": listing(), "job": state["job"], "message": state["message"], "ok": state["ok"], "schedule": schedule(),
            "free_gb": du.free >> 30, "folder": DIR, "aside_bytes": aside_bytes()}


def b_aside_delete(c):
    core.need_admin(c.user)
    return run_job(_drop_aside, "deleting what the move set aside")      # never beside a backup or a restore


def b_create(c):
    core.need_admin(c.user)
    images = bool(c.body.get("images"))
    return run_job(lambda: create(images), "backup")


def b_restore(c):
    core.need_admin(c.user)
    name = check_name(c.body.get("name"))
    if core.running_rows(strict=True):               # every builder and machine (fixes2 review, item 11)
        raise Fail(409, "Stop all devices before restoring a backup.")
    return run_job(lambda: restore(name), "restore")


def b_delete(c):
    core.need_admin(c.user)
    os.remove(DIR + "/" + check_name(c.body.get("name")))
    return {"deleted": c.body["name"]}


def b_download(c):
    core.need_admin(c.user)
    name = check_name(c.q.get("name"))
    p = DIR + "/" + name
    h = c.handler
    h.send_response(200)
    h.send_header("Content-Type", "application/gzip")
    h.send_header("Content-Length", str(os.path.getsize(p)))
    h.send_header("Content-Disposition", f'attachment; filename="{name}"')
    h.end_headers()
    with open(p, "rb") as f:
        shutil.copyfileobj(f, h.wfile, 1 << 20)
    return core.SENT


def b_schedule(c):
    core.need_admin(c.user)
    s = schedule()
    at = str(c.body.get("daily_at") or "")
    if at and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        raise Fail(400, "time must look like 03:00")
    s.update(daily_at=at, keep=max(1, min(60, int(c.body.get("keep") or 7))), images=bool(c.body.get("images")))
    durable.write(SCHED, json.dumps(s))
    return s


EXTRA_ROUTES[("GET", "/admin/backups")] = b_list
EXTRA_ROUTES[("POST", "/admin/backups/create")] = b_create
EXTRA_ROUTES[("POST", "/admin/backups/restore")] = b_restore
EXTRA_ROUTES[("POST", "/admin/backups/delete")] = b_delete
EXTRA_ROUTES[("POST", "/admin/backups/delete-aside")] = b_aside_delete
EXTRA_ROUTES[("GET", "/admin/backups/download")] = b_download
EXTRA_ROUTES[("POST", "/admin/backups/schedule")] = b_schedule

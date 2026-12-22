"""An old server's database read from its own files, when the user left no dump (move-in plan, raw database item).

EVE-NG keeps its accounts and pods in MySQL (eve_ng_db), PNETLab its accounts and lab sessions (pnetlab_db). Without a
mysqldump, those files are read by a private database server of the files' own version, the way the lab browser runs
(labbrowser.py): the image from twinax's own image store, run by the OCI runtime as a unit of its own with a memory wall,
in an empty network namespace, never with the source: the data folder is COPIED first (its replication logs left out)
and the copy is what the server opens, upgrades and writes. It starts without its grant tables and without networking,
mysqldump writes the one database, and everything is removed: unit, runtime record, mounted root, the copy.

    dump(datadir, db, work, ctr_root, store=None, run=_run, say=print) -> the dump's text. Raises RawDbError."""
import fcntl, json, os, re, shutil, stat, subprocess

NAME = UNIT = "twinax-movein-db"
MEMORY = "1G"
LIMIT_S = 1800                                 # a stuck server is stopped by its unit, never waited on for ever
SPARE = 512 << 20                              # room kept free beyond the copy and its dump
# shortcut: a flat allowance for a server image not here yet (its layers, its export and its unpacked tree are three
# copies of it); the manifest's layer sizes are the upgrade if a disk with less room is refused for it
IMAGE_ROOM = 3 << 30
LOCK = "/run/twinax-movein-db.lock"              # the unit and container names are the machine's: one server at a time on it
MAX_OUT = 256 << 20                            # an accounts database's dump is small; more is refused, never read whole


def _read_out(path, limit=MAX_OUT):
    """A file the container wrote, read by root on the host: never through a link, only a plain file, at most `limit`
    bytes (review 12-11 round 2, item 2: the container runs as root on files from an untrusted disk)."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"{os.path.basename(path)} is not a plain file")
        if st.st_size > limit:
            raise RawDbError(f"its dump is larger than {limit >> 20} MB: not read")
        chunks, left = [], limit
        while left > 0:
            b = os.read(fd, min(left, 1 << 20))
            if not b:
                break
            chunks.append(b)
            left -= len(b)
        return b"".join(chunks).decode("utf-8", "replace")
    finally:
        os.close(fd)

# runs as the container's only process: the server on the copy, its socket awaited, the dump, a clean stop.
# --no-defaults first: the image's my.cnf sets user=mysql, which cannot open the root-owned copy (live proof 12-11)
SCRIPT = r"""
D=mysqld; command -v mariadbd >/dev/null 2>&1 && D=mariadbd
P=mysqldump; command -v mariadb-dump >/dev/null 2>&1 && P=mariadb-dump
S=/run/movein-db.sock
$D --no-defaults --user=root --datadir=/var/lib/mysql --skip-grant-tables --skip-networking $2 --socket=$S \
   --pid-file=/run/movein-db.pid --log-error=/out/server.log >>/out/server.log 2>&1 &
pid=$!
i=0
while [ ! -S $S ]; do
  kill -0 $pid 2>/dev/null || exit 3
  i=$((i+1)); [ $i -gt 1200 ] && { kill $pid; exit 4; }
  sleep 0.5
done
$P --socket=$S -uroot --complete-insert --databases "$1" > /out/dump.part 2>/out/dump.err && mv /out/dump.part /out/dump.sql
rc=$?
kill $pid; wait $pid
exit $rc
"""


class RawDbError(RuntimeError):
    """The files could not be read: the message is a sentence for the move-in's list."""


def _run(argv):
    p = subprocess.run(argv, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def version_of(datadir):
    """("mysql" | "mariadb", "x.y.z") of the server that wrote `datadir`, from its mysql_upgrade_info (written by every
    MySQL 5.7/8.0 and MariaDB at install and upgrade). Raises RawDbError when it is not there or not a version.
    A link or anything but a plain file is not read (review 12-11 item 5: a hostile disk's link to a file of this
    machine was quoted into the report), and what it says is never quoted."""
    try:
        fd = os.open(os.path.join(datadir, "mysql_upgrade_info"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise RawDbError("its version is not written in it (no mysql_upgrade_info), so no server of that version can be chosen")
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RawDbError("its mysql_upgrade_info is not a plain file: its version cannot be read")
        text = os.read(fd, 200).decode("ascii", "replace").strip("\0 \n")
    finally:
        os.close(fd)
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", text)
    if not m:
        raise RawDbError("its version cannot be read (mysql_upgrade_info holds no version number)")
    return ("mariadb" if "mariadb" in text.lower() else "mysql"), ".".join(m.groups())


def images_for(kind, version):
    """The images to try, the exact version first (a server never opens files of a newer one), then its series."""
    return [f"{kind}:{version}", f"{kind}:{version.rsplit('.', 1)[0]}"]


def _skip(name):
    # MySQL 8 keeps replication logs on by default: hundreds of MB the accounts never need (the copy starts without them)
    return re.fullmatch(r"(binlog|mysql-bin)\.(\d+|index)", name) is not None


def _left_out(top, names):
    """Replication logs, and anything but a file, a folder or a link (a server's socket, a pipe: copying one failed
    the whole read, review 12-11 item 5)."""
    out = []
    for n in names:
        try:
            m = os.lstat(os.path.join(top, n)).st_mode
        except OSError:
            out.append(n)
            continue
        if _skip(n) or not (stat.S_ISREG(m) or stat.S_ISDIR(m) or stat.S_ISLNK(m)):
            out.append(n)
    return out


def copy_datadir(datadir, dest):
    """The data folder into `dest`, its replication logs left out -> bytes copied. Links are copied as links: they
    are followed only inside the server's own container."""
    total = 0

    def one(s, d):
        nonlocal total
        shutil.copy2(s, d, follow_symlinks=False)
        total += os.lstat(d).st_size
    shutil.copytree(datadir, dest, symlinks=True, copy_function=one, ignore=_left_out)
    return total


def size_of(datadir):
    n = 0
    for top, dirs, files in os.walk(datadir):
        for f in files:
            if not _skip(f):
                try:
                    n += os.lstat(os.path.join(top, f)).st_size
                except OSError:
                    pass
    return n


def spec(info, datadir, out, db, extra=""):
    """The runtime's configuration: a device's (ctr.config), as a one-shot job without a terminal, in a network
    namespace of its own that holds nothing, the copy at /var/lib/mysql and the output folder at /out. SCRIPT's $1 is
    the database, $2 one more server option."""
    import ctr
    s = ctr.config({"lab": "movein", "node": 0, "name": NAME,
                    "ctr": {**info, "cmd": ["/bin/sh", "-c", SCRIPT, "sh", db, extra]}}, hostname=NAME)
    s["process"]["terminal"] = False
    s["linux"]["namespaces"] = [n for n in s["linux"]["namespaces"] if n["type"] != "network"] + [{"type": "network"}]
    s["mounts"] += [{"destination": "/var/lib/mysql", "type": "bind", "source": datadir, "options": ["rbind", "rw"]},
                    {"destination": "/out", "type": "bind", "source": out, "options": ["rbind", "rw"]}]
    return s


def _stop(wd, run):
    import ctr
    run(["systemctl", "stop", UNIT])
    run(["systemctl", "reset-failed", UNIT])
    rt = ctr.runtime()[1]
    if rt:
        run([rt, f"--root={ctr.STATE_ROOT}", "delete", "--force", NAME])
    if ctr.mounted(os.path.join(wd, "rootfs")):
        run(["umount", "-l", os.path.join(wd, "rootfs")])
    shutil.rmtree(wd, ignore_errors=True)


def clean(work, run=_run):
    """What a cut run left under `work` (its server, its mounted root, its copy of the old database: password hashes),
    removed. The copy step calls it at the start of every --do."""
    wd = os.path.join(os.path.realpath(work), NAME)
    if not os.path.lexists(wd):
        return
    with open(LOCK, "a") as lk:
        try:                                   # the unit and container are the machine's: another folder's dump may hold
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)      # them (review 12-11 round 3, item 1)
        except BlockingIOError:
            import ctr                         # only this folder's own paths; dump() stops the server under the lock first
            if ctr.mounted(os.path.join(wd, "rootfs")):
                run(["umount", "-l", os.path.join(wd, "rootfs")])
            shutil.rmtree(wd, ignore_errors=True)
            return
        _stop(wd, run)


def _room(work, need, more=0):
    """Raises when `work`'s disk cannot take the copy, a dump at most its size, `more`, and room to spare."""
    st = os.statvfs(work)
    want = 2 * need + more + SPARE
    if st.f_bavail * st.f_frsize < want:
        raise RawDbError(f"{work} has not the room to copy it ({want >> 20} MB needed)")


def dump(datadir, db, work, ctr_root, store=None, run=_run, say=print):
    """The mysqldump text of database `db` in the data folder `datadir` (a read-only source: never written)."""
    import ctr, ctrimage
    rt = ctr.runtime()[1]
    if not rt:
        raise RawDbError("this server has no container runtime (crun) to run a database server in")
    kind, version = version_of(datadir)
    store = store or ctrimage.own_store(ctr_root)
    need = size_of(datadir)
    os.makedirs(work, exist_ok=True)
    work = os.path.realpath(work)              # mountinfo names real paths: a linked data folder hid the mounted root
    _room(work, need)
    info, why = None, None
    for image in images_for(kind, version):
        try:
            if store.inspect(image) is None:
                _room(work, need, IMAGE_ROOM)  # its image lands on the same disk (review 12-11 item 3)
                say(f"getting {image} to read the old database")
                store.pull(image)
            info = ctrimage.ensure(image, ctr_root, store=store)
            break
        except RawDbError:
            raise
        except Exception as e:                                 # the next tag, then said
            why = f"{image}: {e}"
    if info is None:
        raise RawDbError(f"no {kind} {version} server could be had ({why})")
    wd = os.path.join(work, NAME)
    lk = open(LOCK, "a")
    try:                                       # another data folder's copy would be stopped by _stop (round 2, item 3)
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lk.close()
        raise RawDbError("another move-in is reading an old database on this machine: run the copy again after it") from None
    _stop(wd, run)
    try:
        os.makedirs(wd, mode=0o700)            # the copy holds password hashes: root's alone
        lower, data, out = (os.path.join(wd, d) for d in ("image", "data", "out"))
        for d in ("upper", "work", "rootfs", "out"):
            os.makedirs(os.path.join(wd, d), mode=0o700, exist_ok=True)
        why = ctr.unpack(os.path.join(ctr_root, info["key"], "rootfs.tar"), lower, run)
        if why:
            raise RawDbError(f"the database server's image could not be unpacked: {why}")
        _room(work, need)                      # again, with the image in place
        say(f"copying the old database's files ({need >> 20} MB) to read them with {kind} {version}")
        copy_datadir(datadir, data)
        rc, o = run(["mount", "-t", "overlay", "overlay", "-o", f"lowerdir={lower},upperdir={wd}/upper,workdir={wd}/work", f"{wd}/rootfs"])
        if rc != 0:
            raise RawDbError(f"the database server's disk layer could not be mounted: {o.strip()[-160:]}")
        # MySQL 8 writes replication logs unless told not to: the copy has none
        extra = "--skip-log-bin" if kind == "mysql" and version.startswith("8.") else ""
        with open(os.path.join(wd, "config.json"), "w") as f:
            json.dump(spec(info, data, out, db, extra), f)
        run(["systemd-run", f"--unit={UNIT}", "--collect", "--wait", "-p", f"MemoryMax={MEMORY}", "-p", "MemorySwapMax=0",
             "-p", f"RuntimeMaxSec={LIMIT_S}", rt, f"--root={ctr.STATE_ROOT}", "--cgroup-manager=disabled", "run",
             "--bundle", wd, NAME])
        try:
            return _read_out(os.path.join(out, "dump.sql"))
        except OSError:
            tail = ""
            for name in ("dump.err", "server.log"):
                try:
                    tail = tail or " ".join(l.strip() for l in _read_out(os.path.join(out, name), 1 << 20).splitlines()[-3:] if l.strip())
                except (OSError, RawDbError):
                    pass
            raise RawDbError(f"the {kind} {version} server gave no dump of it" + (f": {tail[-300:]}" if tail else ""))
    finally:
        _stop(wd, run)
        lk.close()

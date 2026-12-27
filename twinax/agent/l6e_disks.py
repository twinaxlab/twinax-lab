"""Disk work behind "save this device as an image", "shrink image" and offline disk editing (lane L6e, inventory row #90).

One module for both sides: the master runs it on the disks it holds (its own agent's folder, the image
store), every agent runs it on the disks of devices it holds, through the master-only routes of its paired listener
(`routes`). Nothing here ever writes into a base image a device's disk depends on, and nothing runs on a disk a running
device holds: qemu-img's own image lock refuses it (the same lock a running QEMU holds), and the agent also asks its
launcher.

    flatten(src, dst)            a device's disk (overlay + its base chain) -> one standalone qcow2, checked, compared
    shrink(path, deep=False)     lossless: rewritten without unused clusters, guest content proven identical;
                                 deep: free space inside the guest's filesystems dropped too (virt-sparsify, by caps)
    edit_method()                "guestfs" (libguestfs), "nbd" (qemu-nbd + the kernel's nbd), or None
    Edit(disk).filesystems() / ls(fs, path) / read(fs, path) / write(fs, path, data) / remove(fs, path)

Python 3.10+ stdlib only."""
import errno, glob, hashlib, json, logging, os, re, secrets, shutil, stat, subprocess, tempfile, threading, time

NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
JOB_OK = re.compile(r"^[0-9a-f]{8,40}$")
FS_OK = re.compile(r"^/dev/[A-Za-z0-9_.+-][A-Za-z0-9_./+-]*$")
EDIT_MAX = 512 << 10                  # a file read or written through the editor: configs, keys, scripts (not whole programs)
FREE_MARGIN = 1 << 30                 # 1 GB stays free after a new image
JOBS_DIR = "l6e"                      # <agent root>/l6e/<job>/: the flattened disks waiting for the master to fetch them
JOB_MAX_AGE_S = 24 * 3600             # a job the master never fetched nor dropped (it restarted mid-way) goes after a day
QCOW2_MAGIC = b"QFI\xfb"
GUESTFS_ENV = {"LIBGUESTFS_BACKEND": "direct"}   # no libvirt daemon needed, the same on every distribution
BEAT_S = 5                            # a progress line at least this often while a flatten runs (the master's read waits 120 s)
RUN_DIR = "/run/twinax-l6e"           # one note per nbd device an edit attached: who attached it, so a crash's leftover is found
UDEV_RULE = "/run/udev/rules.d/65-twinax-l6e-nbd.rules"   # runtime only (gone at reboot); after blkid (60), before LVM (69)
UDEV_TEXT = ("# twinax (disk files): a guest's LVM volumes on an nbd device are never activated by this machine's LVM\n"
             'SUBSYSTEM=="block", KERNEL=="nbd*", ENV{ID_FS_TYPE}=="LVM2_member", ENV{DM_UDEV_DISABLE_OTHER_RULES_FLAG}="1"\n')
NOT_FS = ("swap", "LVM2_member", "linux_raid_member")   # containers of filesystems, never mounted themselves


class Refused(Exception):
    """The work is not done, and the sentence says why (shown to the user). `code`: the HTTP status for it."""

    def __init__(self, msg, code=409):
        super().__init__(msg)
        self.code = code


def run_cmd(cmd, timeout=3600, env=None):
    """(rc, stdout+stderr) of one command; 127 when it cannot run at all."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env={**os.environ, **env} if env else None)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def qemu_img():
    try:
        import twinaxqemu
        return twinaxqemu.bin("qemu-img")
    except Exception:
        return "qemu-img"


def _last(out):
    lines = [l.strip() for l in (out or "").strip().splitlines() if l.strip()]
    return re.sub(r"^(qemu-img|libguestfs|virt-sparsify|guestfish):\s*(error:\s*)?", "", lines[-1]) if lines else "no message"


def _locked(out):
    return bool(re.search(r"Failed to get .*lock|is another process using the image", out or "", re.I))


def _say(out, what):
    """qemu-img's own refusal turned into the user's sentence."""
    if _locked(out):
        return Refused(f"{what}: the disk is in use (a running device holds it): stop the device first")
    return Refused(f"{what}: {_last(out)}", 500)


def fmt_of(path):
    try:
        with open(path, "rb") as f:
            return "qcow2" if f.read(4) == QCOW2_MAGIC else "raw"
    except OSError:
        return None


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def allocated(path):
    try:
        return os.stat(path).st_blocks * 512
    except OSError:
        return 0


def chain(path, qimg="qemu-img", run=run_cmd):
    """[file, its backing file, ...]: every file the disk reads. Asked with -U: only reading the headers, never the data."""
    rc, out = run([qimg, "info", "-U", "--backing-chain", "--output=json", path], timeout=60)
    try:
        rows = json.loads(out) if rc == 0 else None
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        raise Refused(f"{os.path.basename(path)} cannot be read as a disk: {_last(out)}", 500)
    return [r.get("filename") for r in rows if r.get("filename")]


def snapshots_of(path, qimg="qemu-img", run=run_cmd):
    """Names of the internal snapshots a qcow2 disk holds ([] for none or for a raw disk)."""
    if fmt_of(path) != "qcow2":
        return []
    rc, out = run([qimg, "snapshot", "-U", "-l", path], timeout=60)
    if rc != 0:
        raise _say(out, f"the snapshots of {os.path.basename(path)} cannot be read")
    names = []
    for line in out.splitlines():
        m = re.match(r"^\s*(\d+)\s+(\S+)\s+", line)
        if m and line.strip()[0].isdigit():
            names.append(m.group(2))
    return names


def need_free(where, nbytes, what="this machine"):
    free = shutil.disk_usage(where).free
    if free < nbytes + FREE_MARGIN:
        raise Refused(f"not enough free disk on {what}: {round(nbytes / 2**30, 1)} GB needed plus 1 GB kept free, "
                      f"{round(free / 2**30, 1)} GB free", 507)


def _measured(path, qimg, run):
    """What a plain qcow2 of `path` takes on disk, or None when qemu-img cannot say. A compressed image unpacks to several
    times its file: counting the file filled the disk to the last byte (final audit, Duet A-610)."""
    rc, out = run([qimg, "measure", "--output=json", "-O", "qcow2", path])
    try:
        return int(json.loads(out)["required"]) if rc == 0 else None
    except (ValueError, KeyError, TypeError):
        return None


def _compressed(path, qimg, run):
    rc, out = run([qimg, "check", "--output=json", "-f", "qcow2", path])
    try:
        return int(json.loads(out).get("compressed-clusters") or 0) > 0
    except (ValueError, TypeError, AttributeError):
        return False


def _convert(cmd, progress=None, poll_s=0.5):
    """Run a qemu-img convert -p; progress(pct) as it goes (and at least every BEAT_S). -> (rc, output).
    Its output goes to a file, never a pipe: the agent's unit leaves its children when the agent ends (KillMode=process),
    and with a pipe qemu-img died of SIGPIPE at its next progress line, leaving a half-written copy (review of the fixes
    12-06, item 7). A copy whose agent ended is taken away at the agent's next start (sweep_parts)."""
    import tempfile
    try:
        log = tempfile.TemporaryFile()
        p = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as e:
        return 127, str(e)
    out, buf, off, last, beat, pct = [], b"", 0, 0.0, time.monotonic(), 0.0

    def take():
        nonlocal buf, off, last, pct
        while True:
            chunk = os.pread(log.fileno(), 65536, off)
            if not chunk:
                return
            off += len(chunk)
            buf += chunk
            parts = re.split(rb"[\r\n]", buf)
            buf = parts.pop()
            for part in parts:
                s = part.decode(errors="replace").strip()
                m = re.match(r"^\((\d+(?:\.\d+)?)/100%\)$", s)
                if m:
                    pct = float(m.group(1))
                    if progress and time.monotonic() - last > 1:
                        last = time.monotonic()
                        progress(pct)
                elif s:
                    out.append(s)
    try:
        while p.poll() is None:
            time.sleep(poll_s)
            take()
            if progress and time.monotonic() - max(last, beat) >= BEAT_S:
                beat = time.monotonic()
                progress(pct)
        take()
        if buf.strip():
            out.append(buf.decode(errors="replace").strip())
        rc = p.wait()
    finally:
        if p.poll() is None:                     # the master went away while the agent runs: the copy is not wanted
            p.kill()
            p.wait()
        log.close()
    return rc, "\n".join(out)


def _writers(path, proc="/proc"):
    """Pids whose command line names `path` (a qemu-img left by an agent that ended while it copied)."""
    pids = []
    for n in os.listdir(proc):
        if not n.isdigit() or int(n) == os.getpid():
            continue
        try:
            with open(os.path.join(proc, n, "cmdline"), "rb") as f:
                if path.encode() in f.read().split(b"\0"):
                    pids.append(int(n))
        except OSError:
            pass
    return pids


def sweep_parts(root, proc="/proc", kill=os.kill):
    """At the agent's start: a flatten's half-made copy (<job>/<disk>.part) left by an agent that ended while it copied.
    Its result can never reach the master (that stream ended with the agent), and the qemu-img still writing it holds
    the device's disk (a start of the device would fail on its lock): it is stopped and the part removed, said in the log
    (review of the fixes 12-06, item 7). -> [removed paths]."""
    import signal
    gone = []
    base = os.path.join(root, JOBS_DIR)
    try:
        jobs = os.listdir(base)
    except OSError:
        return gone
    for j in jobs:
        d = os.path.join(base, j)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            if not n.endswith(".part"):
                continue
            p = os.path.join(d, n)
            for pid in _writers(p, proc):
                try:
                    kill(pid, signal.SIGTERM)
                except OSError:
                    pass
            _remove(p)
            gone.append(p)
    return gone


def check(path, qimg="qemu-img", run=run_cmd):
    """qemu-img check on a new qcow2: 0 = clean (leaked clusters, rc 3, cost space only: also accepted)."""
    rc, out = run([qimg, "check", "-q", "-f", "qcow2", path], timeout=3600)
    if rc not in (0, 3):
        raise Refused(f"the new disk {os.path.basename(path)} did not pass its check: {_last(out)}", 500)


def same(a, b, qimg="qemu-img", run=run_cmd):
    """Proof that two disks show the guest the same bytes (qemu-img compare: 0 identical, 1 different)."""
    rc, out = run([qimg, "compare", "-q", a, b], timeout=6 * 3600)
    if rc == 0:
        return
    if rc == 1:
        raise Refused(f"the new disk {os.path.basename(b)} differs from {os.path.basename(a)}: nothing was kept", 500)
    raise _say(out, "the new disk could not be compared")


def _remove(*paths):
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass


def flatten(src, dst, qimg="qemu-img", progress=None, run=run_cmd):
    """One standalone qcow2 `dst` holding what the guest sees through `src` (a device's overlay over its base chain).
    Read only: the overlay, its base and every other disk stay as they are. The source is opened with its lock (a running
    device's disk is refused), the copy is checked and compared with the source before it is named `dst`.
    -> {"file", "size", "sha256"}."""
    if os.path.exists(dst):
        raise Refused(f"{dst} is already there")
    part = dst + ".part"
    _remove(part)
    files = sum(allocated(f) for f in chain(src, qimg, run))
    need_free(os.path.dirname(dst) or ".", max(files, _measured(src, qimg, run) or 0))
    rc, out = _convert([qimg, "convert", "-p", "-O", "qcow2", src, part], progress)
    try:
        if rc != 0:
            raise _say(out, f"{os.path.basename(src)} could not be copied")
        check(part, qimg, run)
        same(src, part, qimg, run)
        digest = sha256_of(part)
        os.replace(part, dst)
    finally:
        _remove(part)
    return {"file": os.path.basename(dst), "size": os.path.getsize(dst), "sha256": digest}


def copy_file(src, dst):
    """A base file no overlay covers (an install CD, a second disk the device never wrote): copied as it is (a reflink
    where the filesystem has them), with its sha256."""
    if os.path.exists(dst):
        raise Refused(f"{dst} is already there")
    part = dst + ".part"
    _remove(part)
    need_free(os.path.dirname(dst) or ".", allocated(src))
    rc, out = run_cmd(["cp", "--reflink=auto", "--sparse=always", src, part])
    if rc != 0:
        _remove(part)
        raise Refused(f"{os.path.basename(src)} could not be copied: {_last(out)}", 500)
    digest = sha256_of(part)
    os.replace(part, dst)
    return {"file": os.path.basename(dst), "size": os.path.getsize(dst), "sha256": digest}


def _keep_owner(old, new):
    try:
        st = os.stat(old)
        os.chmod(new, st.st_mode & 0o7777)
        if os.geteuid() == 0:
            os.chown(new, st.st_uid, st.st_gid)
    except OSError:
        pass


def shrink(path, deep=False, qimg="qemu-img", progress=None, run=run_cmd, which=shutil.which):
    """Rewrite one image file smaller. Lossless (default): qemu-img convert drops clusters nothing uses; the guest sees the
    very same bytes (compared), so every device disk over this image stays valid. Deep: virt-sparsify also drops the free
    space inside the guest's filesystems (guest bytes change: the caller allows it only for an image no device uses).
    The file is replaced only by a smaller, checked copy; a raw file stays raw. -> {"file", "before", "after", "kept"}."""
    fmt = fmt_of(path)
    if fmt is None:
        raise Refused(f"{os.path.basename(path)} is not there", 404)
    if fmt == "qcow2" and snapshots_of(path, qimg, run):
        # a conversion keeps the image's present state only: its saved checkpoints were dropped for good, and the byte
        # comparison of the present state passed (Codex part 3, D19)
        raise Refused(f"{os.path.basename(path)} holds saved snapshots, which a shrink would drop: delete them first, "
                      "or keep the image as it is", 409)
    part = path + ".shrink.part"
    _remove(part)
    before = allocated(path)
    # a compressed image stays compressed: written out plain it is several times larger, never smaller (Duet A-610)
    packed = fmt == "qcow2" and _compressed(path, qimg, run)
    need_free(os.path.dirname(path) or ".", before * 5 // 4 if packed else before)
    try:
        if deep:
            if not which("virt-sparsify"):
                raise Refused("this machine has no virt-sparsify (libguestfs): only the lossless shrink is possible here")
            rc, out = run(["virt-sparsify", "--quiet", "--format", fmt, "--convert", fmt, *(["--compress"] if packed else []), path, part], timeout=6 * 3600, env=GUESTFS_ENV)
            if rc != 0:
                raise _say(out, f"{os.path.basename(path)} could not be shrunk")
        else:
            rc, out = _convert([qimg, "convert", "-p", "-f", fmt, "-O", fmt, *(["-S", "4k"] if fmt == "raw" else []),
                                *(["-c"] if packed else []), path, part], progress)
            if rc != 0:
                raise _say(out, f"{os.path.basename(path)} could not be shrunk")
        if fmt == "qcow2":
            check(part, qimg, run)
        if not deep:
            same(path, part, qimg, run)
        after = allocated(part)
        if after >= before:
            return {"file": os.path.basename(path), "before": before, "after": before, "kept": True}
        _keep_owner(path, part)
        os.replace(part, path)
        return {"file": os.path.basename(path), "before": before, "after": after, "kept": False}
    finally:
        _remove(part)


# ---------------------------------------------------------------- offline disk editing
def nbd_ready(exists=os.path.exists):
    return exists("/sys/module/nbd") or any(exists(f"/lib/modules/{os.uname().release}/{d}") for d in
                                            ("kernel/drivers/block/nbd.ko", "kernel/drivers/block/nbd.ko.xz",
                                             "kernel/drivers/block/nbd.ko.zst", "kernel/drivers/block/nbd.ko.gz"))


def edit_method(which=shutil.which, nbd=nbd_ready, euid=os.geteuid):
    """How this machine opens a disk's files: libguestfs when installed (the guest's filesystem is read by its own small
    VM, never by this machine's kernel), else qemu-nbd over the kernel's nbd driver (root only), else None."""
    if which("guestfish"):
        return "guestfs"
    if which("qemu-nbd") and euid() == 0 and nbd():
        return "nbd"
    return None


def clean_path(path):
    """An absolute path inside the guest: no '..', no control characters, no quotes (guestfish's own syntax)."""
    p = str(path or "")
    if not p.startswith("/") or re.search(r"[\x00-\x1f\"\\]", p) or ".." in p.split("/") or len(p) > 1024:
        raise Refused("a path inside the disk starts with / and names a file there", 400)
    return os.path.normpath(p) if p != "/" else "/"


LL = re.compile(r"^([-dlbcps])\S*\s+\d+\s+\S+\s+\S+\s+(?:(\d+)|\d+,\s*\d+)\s+\S+\s+\d+\s+\S+\s+(.+)$")
KIND = {"-": "file", "d": "dir", "l": "link"}


def parse_ll(out):
    rows = []
    for line in out.splitlines():
        m = LL.match(line.rstrip())
        if not m:
            continue
        kind, size, name = KIND.get(m.group(1), "other"), int(m.group(2) or 0), m.group(3)
        target = None
        if kind == "link" and " -> " in name:
            name, target = name.split(" -> ", 1)
        if name in (".", ".."):
            continue
        rows.append({"name": name, "kind": kind, "size": size, **({"target": target} if target else {})})
    return sorted(rows, key=lambda r: (r["kind"] != "dir", r["name"]))


DISK_SAYS = {errno.ENOSPC: 507, errno.EDQUOT: 507, errno.EROFS: 409, errno.ENOTDIR: 400, errno.ENAMETOOLONG: 400, errno.ELOOP: 400,
             errno.ENOENT: 400, errno.EISDIR: 400}


class Edit:
    """Files inside one stopped disk (`disk`, its format read from its header). Every call opens the disk, does one thing
    and closes it: nothing stays mounted, and the disk's lock is held only during the call."""

    def __init__(self, disk, method=None, run=run_cmd):
        self.disk, self.run = disk, run
        self.fmt = fmt_of(disk)
        if self.fmt is None:
            raise Refused(f"{os.path.basename(disk)} is not there", 404)
        self.method = method or edit_method()
        if self.method is None:
            raise Refused("this machine has no tool to open a disk's files: install libguestfs (guestfish), or run twinax as "
                          "root with qemu-nbd and the kernel's nbd driver")

    # ---- libguestfs
    def _gf(self, rw, *cmds, timeout=600):
        argv = ["guestfish", "--rw" if rw else "--ro", f"--format={self.fmt}", "-a", self.disk, "run"]
        for c in cmds:
            argv += [":", *c]
        rc, out = self.run(argv, timeout=timeout, env=GUESTFS_ENV)
        if rc != 0:
            if _locked(out):
                raise Refused("the disk is in use (a running device holds it): stop the device first")
            raise Refused(_last(out), 400 if re.search(r"No such file|not a directory|Not a directory|Is a directory|mount", out) else 500)
        return out

    def _fs(self, fs):
        if not FS_OK.match(str(fs or "")) or ".." in str(fs):
            raise Refused("pick one of the disk's filesystems", 400)
        return str(fs)

    def filesystems(self):
        if self.method == "nbd":
            return self._nbd(True, None, None, list_only=True)
        out = self._gf(False, ["list-filesystems"])
        rows = []
        for line in out.splitlines():
            m = re.match(r"^(/dev/\S+):\s*(\S+)\s*$", line.strip())
            if m and m.group(2) not in ("unknown", "swap"):
                rows.append({"fs": m.group(1), "type": m.group(2)})
        return rows

    def ls(self, fs, path):
        path = clean_path(path)
        if self.method == "nbd":
            return self._nbd(True, fs, lambda root: dir_ls(root, path))
        return parse_ll(self._gf(False, ["mount-ro", self._fs(fs), "/"], ["ll", path]))

    def read(self, fs, path):
        path = clean_path(path)
        if self.method == "nbd":
            return self._nbd(True, fs, lambda root: dir_read(root, path))
        with tempfile.TemporaryDirectory(prefix="l6e-") as t:
            local = os.path.join(t, "file")
            self._gf(False, ["mount-ro", self._fs(fs), "/"], ["download-offset", path, local, "0", str(EDIT_MAX + 1)])
            with open(local, "rb") as f:
                data = f.read()
        if len(data) > EDIT_MAX:
            raise Refused(f"{path} is larger than {EDIT_MAX >> 10} KiB: too big to edit here", 413)
        return data

    def write(self, fs, path, data):
        path = clean_path(path)
        if len(data) > EDIT_MAX:
            raise Refused(f"a file written here is at most {EDIT_MAX >> 10} KiB", 413)
        if self.method == "nbd":
            return self._nbd(False, fs, lambda root: dir_write(root, path, data))
        with tempfile.TemporaryDirectory(prefix="l6e-") as t:
            local = os.path.join(t, "file")
            with open(local, "wb") as f:
                f.write(data)
            self._gf(True, ["mount", self._fs(fs), "/"], ["upload", local, path])
        return {"written": path, "size": len(data)}

    def remove(self, fs, path):
        path = clean_path(path)
        if path == "/":
            raise Refused("the disk's root folder cannot be removed", 400)
        if self.method == "nbd":
            return self._nbd(False, fs, lambda root: dir_remove(root, path))
        self._gf(True, ["mount", self._fs(fs), "/"], ["rm", path])
        return {"removed": path}

    # ---- qemu-nbd (no libguestfs on this machine; root only)
    def _nbd(self, ro, fs, work, list_only=False):
        dev = nbd_connect(self.disk, self.fmt, ro, self.run)
        mnt = None
        try:
            parts = nbd_settled(dev, fs, self.run)
            if list_only:
                return [{"fs": p["fs"], "type": p["type"]} for p in parts]
            hit = next((p for p in parts if p["fs"] == fs), None)
            if not hit:
                raise Refused("pick one of the disk's filesystems", 400)
            mnt = tempfile.mkdtemp(prefix=f"l6e-mnt-{_me()}-")    # who mounted it: a crash's leftover is found at start
            rc, out = self.run(["mount", "-o", ("ro," if ro else "rw,") + "nosuid,nodev,noexec", hit["dev"], mnt], timeout=60)
            if rc != 0:
                raise Refused(f"{fs} could not be opened: {_last(out)}", 500)
            try:
                return work(mnt)
            except OSError as e:                                  # the disk's own answer, as guestfish's is (final audit, agy A-16)
                raise Refused(f"the disk's filesystem refused it: {e.strerror or e}", DISK_SAYS.get(e.errno, 500))
            finally:
                _umount(mnt, self.run)
        finally:
            if mnt:
                try:
                    os.rmdir(mnt)
                except OSError:
                    pass
            nbd_disconnect(dev, self.run)


def _me(pid=None):
    """"<pid>-<start time>" of a process (this one by default): a pid the kernel gave again to another process never
    passes for the one that attached or mounted something. None when the process is gone."""
    pid = os.getpid() if pid is None else int(pid)
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f"{pid}-{f.read().rsplit(')', 1)[1].split()[19]}"
    except (OSError, IndexError, ValueError):
        return None


def quiet_host(run=run_cmd, path=None):
    """The runtime udev rule that keeps this machine's LVM off a guest's volumes on an nbd device (an activated volume
    would hold the device, so it could never be let go, and a guest VG named like one of the host's would show beside
    it). Written once per boot; the rule's own reload is udev's."""
    path = path or UDEV_RULE
    try:
        with open(path) as f:
            if f.read() == UDEV_TEXT:
                return
    except OSError:
        pass
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w") as f:
            f.write(UDEV_TEXT)
        os.replace(path + ".tmp", path)
    except OSError:
        return
    run(["udevadm", "control", "--reload"], timeout=30)


def holders(dev, sysfs="/sys/block"):
    """Kernel block devices stacked on `dev` or its partitions (a guest's LVM volumes or RAID this machine assembled
    anyway), the top ones first: the order they are let go in."""
    name, out = os.path.basename(dev), []

    def walk(d):
        try:
            names = sorted(os.listdir(os.path.join(d, "holders")))
        except OSError:
            return
        for h in names:
            walk(os.path.join(sysfs, h))
            if h not in out:
                out.append(h)
    walk(os.path.join(sysfs, name))
    for part in sorted(glob.glob(os.path.join(sysfs, name, name + "p*"))):
        walk(part)
    return out


def release(dev, run=run_cmd, sysfs="/sys/block"):
    """Lets go of what this machine stacked on an attached guest disk (only what sits on that one device: never a volume
    group by name, which could be the host's own). -> the names let go."""
    done = []
    for h in holders(dev, sysfs):
        if h.startswith("dm-"):
            try:
                with open(os.path.join(sysfs, h, "dm", "name")) as f:
                    dm = f.read().strip()
            except OSError:
                continue
            if dm and run(["dmsetup", "remove", "--retry", dm], timeout=60)[0] == 0:
                done.append(dm)
        elif h.startswith("md") and run(["mdadm", "--stop", f"/dev/{h}"], timeout=60)[0] == 0:
            done.append(h)
    return done


def _note(dev, owner, nbd_pid, run_dir=None):
    try:
        os.makedirs(run_dir or RUN_DIR, mode=0o700, exist_ok=True)
        with open(os.path.join(run_dir or RUN_DIR, os.path.basename(dev)), "w") as f:
            f.write(f"{owner} {nbd_pid}\n")
    except OSError:
        pass


def nbd_disconnect(dev, run=run_cmd, run_dir=None):
    release(dev, run)
    run(["qemu-nbd", "--disconnect", dev], timeout=60)
    try:
        os.remove(os.path.join(run_dir or RUN_DIR, os.path.basename(dev)))
    except OSError:
        pass


def _umount(mnt, run=run_cmd):
    if run(["umount", mnt], timeout=120)[0] != 0:
        run(["umount", "-l", mnt], timeout=60)     # busy: detached now, freed as soon as nothing uses it


def nbd_connect(disk, fmt, ro, run=run_cmd, devs=None):
    """Attach `disk` to the first free /dev/nbdN (the kernel says free: size 0, no pid). -> "/dev/nbdN".
    A read attaches with --snapshot, never --read-only: a guest killed at stop leaves its ext4/XFS journal dirty, those
    refuse a read-only mount on a read-only device, and with --snapshot the replay lands in a throwaway overlay (the disk
    itself is opened read only, with the same lock, so a running device's disk is still refused)."""
    if devs is None:
        if not os.path.isdir("/sys/module/nbd"):
            run(["modprobe", "nbd", "max_part=16"], timeout=30)
        quiet_host(run)
    for d in devs if devs is not None else sorted(glob.glob("/sys/block/nbd*"), key=lambda s: int(re.sub(r"\D", "", s) or 0)):
        try:
            with open(os.path.join(d, "size")) as f:
                size = int(f.read().strip() or 0)
            if size != 0 or os.path.exists(os.path.join(d, "pid")):
                continue
        except (OSError, ValueError):
            if devs is None:
                continue
        dev = "/dev/" + os.path.basename(d)
        rc, out = run(["qemu-nbd", f"--connect={dev}", "-f", fmt, *(["--snapshot"] if ro else []), disk], timeout=60)
        if rc == 0:
            run(["udevadm", "settle", "--timeout=10"], timeout=20)
            try:
                with open(os.path.join(d, "pid")) as f:
                    pid = f.read().strip()
            except OSError:
                pid = ""
            _note(dev, _me(), pid)
            if devs is None:
                release(dev, run)                  # anything stacked on it before the rule could say no
            return dev
        if _locked(out):
            raise Refused("the disk is in use (a running device holds it): stop the device first")
    raise Refused("no free nbd device on this machine", 503)


def nbd_settled(dev, fs=None, run=run_cmd, tries=20, sleep=time.sleep):
    """nbd_parts once the kernel has read the disk's partition table: it does that after `qemu-nbd --connect` returns, and
    a look before then found no filesystem ("pick one of the disk's filesystems" on a read that had just worked, lane proof
    12-06). Waits (at most ~5 s) for the filesystem asked for, or for any when none is named; then gives what there is."""
    parts = nbd_parts(dev, run)
    for _ in range(tries):
        if parts and (fs is None or any(p["fs"] == fs for p in parts)):
            break
        sleep(0.25)
        run(["udevadm", "settle", "--timeout=5"], timeout=10)
        parts = nbd_parts(dev, run)
    return parts


def nbd_parts(dev, run=run_cmd):
    """The filesystems on an attached nbd device, named as libguestfs names them (/dev/sda, /dev/sda1, ...)."""
    rc, out = run(["lsblk", "-J", "-n", "-p", "-o", "NAME,FSTYPE", dev], timeout=30)
    try:
        tree = (json.loads(out).get("blockdevices") or []) if rc == 0 else []
    except (ValueError, AttributeError):
        tree = []
    rows = []

    def walk(items):
        for it in items:
            name, fstype = it.get("name") or "", it.get("fstype")
            if fstype and fstype not in NOT_FS:
                m = re.match(r"^/dev/nbd\d+(?:p(\d+))?$", name)
                if m:
                    rows.append({"fs": "/dev/sda" + (m.group(1) or ""), "type": fstype, "dev": name})
            walk(it.get("children") or [])
    walk(tree)
    return rows


def _inside(root, path):
    """The host path of a guest path under the mount `root`; a symlink that leaves the mount is refused."""
    full = os.path.realpath(os.path.join(root, path.lstrip("/")))
    r = os.path.realpath(root)
    if full != r and not full.startswith(r + os.sep):
        raise Refused(f"{path} points outside the disk's filesystem", 400)
    return full


def dir_ls(root, path):
    d = _inside(root, path)
    if not os.path.isdir(d):
        raise Refused(f"{path}: No such file or directory", 400)
    rows = []
    for name in os.listdir(d):
        p = os.path.join(d, name)
        st = os.lstat(p)
        kind = "link" if os.path.islink(p) else "dir" if os.path.isdir(p) else "file" if os.path.isfile(p) else "other"
        rows.append({"name": name, "kind": kind, "size": st.st_size if kind == "file" else 0,
                     **({"target": os.readlink(p)} if kind == "link" else {})})
    return sorted(rows, key=lambda r: (r["kind"] != "dir", r["name"]))


def dir_read(root, path):
    p = _inside(root, path)
    try:
        if not stat.S_ISREG(os.lstat(p).st_mode):
            raise OSError
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)   # never a device node, a pipe or a link
    except OSError:
        raise Refused(f"{path}: not a file", 400)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise Refused(f"{path}: not a file", 400)
        data = f.read(EDIT_MAX + 1)
    if len(data) > EDIT_MAX:
        raise Refused(f"{path} is larger than {EDIT_MAX >> 10} KiB: too big to edit here", 413)
    return data


def _copy_attrs(name, dfd, to):
    """The old file's extended attributes on the new one: without its SELinux label the guest's own services may not read
    it (final audit, Duet A-612). File capabilities go, as with any write."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    try:
        for a in os.listxattr(fd):
            if a not in ("security.capability", "security.ima", "security.evm"):
                try:
                    os.setxattr(to, a, os.getxattr(fd, a))
                except OSError as e:
                    logging.getLogger("twinax-agent").warning("the attribute %s of an edited file was not kept: %s", a, e)
    except OSError:                                                    # a filesystem without them
        pass
    finally:
        os.close(fd)


def _all(f, data):
    f.seek(0)
    left = memoryview(data)
    while left:
        left = left[f.write(left):]


def dir_write(root, path, data):
    """The guest owns every name in its filesystem (this runs as root on the host): the new content goes to a fresh file
    made in the target's folder through that folder's fd (O_CREAT|O_EXCL|O_NOFOLLOW, a random name: no planted name or
    link is ever followed), its owner and mode set through the file's fd, then renamed over the target in that same
    folder (a rename replaces a name, never what a link points to)."""
    p = _inside(root, path)
    d, name = os.path.split(p)
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        st = None
    if st is not None and not stat.S_ISREG(st.st_mode):
        raise Refused(f"{path}: Is a directory" if stat.S_ISDIR(st.st_mode) else f"{path}: not a regular file", 400)
    try:
        dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise Refused(f"{os.path.dirname(path)}: No such file or directory", 400)
    try:
        if st is not None and st.st_nlink > 1:                         # one file under several names: it stays one
            with os.fdopen(os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd), "r+b", buffering=0) as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    raise Refused(f"{path}: not a regular file", 400)
                was, size = f.read(len(data)), os.fstat(f.fileno()).st_size
                try:
                    _all(f, data)
                    os.fsync(f.fileno())
                except OSError:                                        # a full disk: its old text back, over its own blocks
                    _all(f, was)
                    f.truncate(size)
                    raise
                f.truncate(len(data))
                os.fsync(f.fileno())
            return {"written": path, "size": len(data)}
        tmp = fd = None
        for _ in range(8):
            tmp = f".{name[:200]}.l6e-{secrets.token_hex(6)}"
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
                break
            except FileExistsError:
                continue
        if fd is None:
            raise Refused(f"{path} could not be written", 500)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                if st is not None and os.geteuid() == 0:
                    os.fchown(f.fileno(), st.st_uid, st.st_gid)       # before the mode: a chown clears setuid bits
                if st is not None:
                    _copy_attrs(name, dfd, f.fileno())
                os.fchmod(f.fileno(), st.st_mode & 0o7777 if st is not None else 0o644)
                os.fsync(f.fileno())
            os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
            raise
        os.fsync(dfd)
    finally:
        os.close(dfd)
    return {"written": path, "size": len(data)}


def dir_remove(root, path):
    p = os.path.join(_inside(root, os.path.dirname(path)), os.path.basename(path))
    if os.path.isdir(p) and not os.path.islink(p):
        raise Refused(f"{path}: Is a directory (only files are removed here)", 400)
    try:
        os.remove(p)
    except FileNotFoundError:
        raise Refused(f"{path}: No such file or directory", 400)
    return {"removed": path}


# ---------------------------------------------------------------- the agent's side: master-only routes on its listener
MASTER_CN = "twinax-master"


def sweep(root, now=time.time):
    """Job folders the master never fetched nor dropped (it restarted mid-way): removed after a day."""
    base = os.path.join(root, JOBS_DIR)
    try:
        names = os.listdir(base)
    except OSError:
        return
    for n in names:
        p = os.path.join(base, n)
        try:
            if now() - os.stat(p).st_mtime > JOB_MAX_AGE_S:
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass


MNT_OF = re.compile(r"^l6e-mnt-(\d+-\d+)-")


def _mountpoints(mounts="/proc/self/mounts"):
    try:
        with open(mounts) as f:
            rows = [l.split() for l in f]
    except OSError:
        return []
    return [re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), r[1]) for r in rows if len(r) > 1]


def sweep_nbd(run=run_cmd, euid=os.geteuid, mounts="/proc/self/mounts", run_dir=None, sysfs="/sys/block", alive=_me):
    """At start: what a disk edit left when its process ended mid-way (killed, a crash): its mount is let go and its folder
    removed, its nbd device released and detached. Only a process that is gone left it (the owner is noted by pid and
    start time): an edit another live process (the master's service or this machine's agent) is doing is never touched.
    -> [what was let go]."""
    if euid() != 0:
        return []
    done = []
    for mnt in _mountpoints(mounts):
        m = MNT_OF.match(os.path.basename(mnt))
        if m and alive(m.group(1).split("-")[0]) != m.group(1):
            _umount(mnt, run)
            try:
                os.rmdir(mnt)
            except OSError:
                pass
            done.append(mnt)
    for d in glob.glob(os.path.join(tempfile.gettempdir(), "l6e-mnt-*")):
        m = MNT_OF.match(os.path.basename(d))
        if m and alive(m.group(1).split("-")[0]) != m.group(1):
            try:
                os.rmdir(d)                           # empty only: a folder still mounted is never emptied by this
            except OSError:
                pass
    rd = run_dir or RUN_DIR
    try:
        names = [n for n in os.listdir(rd) if re.fullmatch(r"nbd\d+", n)]
    except OSError:
        names = []
    for n in names:
        try:
            with open(os.path.join(rd, n)) as f:
                owner, pid = (f.read().split() + ["", ""])[:2]
        except OSError:
            continue
        if owner and alive(owner.split("-")[0]) == owner:
            continue
        try:
            with open(os.path.join(sysfs, n, "pid")) as f:
                now = f.read().strip()
        except OSError:
            now = ""
        if pid and now == pid:                        # still the qemu-nbd that edit started: let it go
            release(f"/dev/{n}", run, sysfs)
            run(["qemu-nbd", "--disconnect", f"/dev/{n}"], timeout=60)
            done.append(f"/dev/{n}")
        try:
            os.remove(os.path.join(rd, n))
        except OSError:
            pass
    return done


class _Hold:
    """The device's disk is in use here (an edit, a flatten): a start waits for it to end (Launcher._hold_wait; its QEMU
    would fail on the disk's lock). Taken only when the device is not busy, in one step under the launcher's lock: a
    start and an edit never both go ahead, and never both fail (full review 12-06, B19; its review, item 7). An agent
    update waits while any is held (twinax_agent busy_now)."""
    def __init__(self, launcher, lab, node, what, busy=None):
        # `busy` is called with the launcher's lock held (_busy_locked): never one that takes that lock again
        self.l, self.k, self.what, self.busy = launcher, (str(lab), int(node)), what, busy

    def __enter__(self):
        held = getattr(self.l, "held", None)
        with self.l.lock:
            if held is not None and self.k in held:
                raise Refused(f"its disk is already being {held[self.k]}")
            if self.busy is not None and self.busy():
                if getattr(self.l, "want", None) is None:
                    raise Refused("this machine's agent started a moment ago and does not know yet what runs: try again "
                                  "in a few seconds", 409)
                raise Refused("the device runs on this machine: stop it first")
            if held is not None:
                held[self.k] = self.what
        return self

    def __exit__(self, *a):
        held = getattr(self.l, "held", None)
        if held is not None:
            with self.l.lock:
                held.pop(self.k, None)


_SENDING, _SENDING_LOCK = [0], threading.Lock()     # /l6e/fetch streams in progress


def sending():
    """How many flattened disks are being sent to the master now (an agent restart would cut them)."""
    with _SENDING_LOCK:
        return _SENDING[0]


NBD_READY = threading.Event()               # cleared while the leftover sweep after a restart runs (in its own thread)
NBD_READY.set()
NBD_WAIT_S = 300


def device_busy(launcher, lab, node):
    """Is the device running, starting, stopping or wanted running on this machine (its launcher's own record)?"""
    with launcher.lock:
        return _busy_locked(launcher, lab, node)


def _busy_locked(launcher, lab, node):
    """device_busy for a caller that holds the launcher's lock already (_Hold: the lock need not be re-entrant)."""
    k = (str(lab), int(node))
    if getattr(launcher, "want", None) is None:          # before its first reconcile (it needs the server's list) a running
        return True                                      # device's unit is not in its record yet: never "not busy" (A3-06)
    st = (launcher.states.get(k) or {}).get("state")
    return st in ("starting", "running", "stopping") or k in launcher.want


def disk_info(wd, names, qimg="qemu-img", run=run_cmd):
    """{name: {"overlay": bool, "size", "snapshots"}} for the disks named (base file names) of one device folder."""
    out = {}
    for n in names:
        if not NAME_OK.match(n):
            raise Refused("bad disk name", 400)
        p = os.path.join(wd, os.path.splitext(n)[0] + ".qcow2")
        if os.path.isfile(p):
            out[n] = {"overlay": True, "size": allocated(p), "snapshots": snapshots_of(p, qimg, run)}
        else:
            out[n] = {"overlay": False, "size": 0, "snapshots": []}
    return out


def routes(launcher, root, qimg=None):
    """The master-only routes of this agent's paired listener (agent/pairing.py master_server `extra`):

    POST /l6e/info    {lab, node, files}         -> {"busy", "disks": disk_info}
    POST /l6e/flatten {lab, node, files, job}    -> a stream of JSON lines {"pct"} ..., then {"ok", "files"|"error"}
    POST /l6e/fetch   {job, file}                -> the file's bytes (Content-Length, X-Sha256)
    POST /l6e/drop    {job}                      -> {"ok"}
    POST /l6e/edit    {lab, node, disk, op, fs?, path?, data?}   (op: filesystems|ls|read|write|remove; data base64)"""
    import base64
    q = qimg or qemu_img()
    sweep(root)
    for p in sweep_parts(root):                         # a flatten cut by the agent's own end (review of the fixes, A7)
        print(f"l6e: removed {p}: its flatten ended with the agent that ran it", flush=True)

    def nbd_sweep():
        try:
            sweep_nbd()
        except Exception:                               # a leftover is never a reason for the listener not to serve
            pass
        finally:
            NBD_READY.set()
    # its timeouts add up past the agent's watchdog (WatchdogSec=180): never before the first heartbeat, in a thread of its
    # own; an edit or a flatten waits for it (full review 12-06, B18)
    NBD_READY.clear()
    threading.Thread(target=nbd_sweep, daemon=True, name="nbd-sweep").start()

    def nbd_ready():
        if not NBD_READY.wait(NBD_WAIT_S):
            raise Refused("this machine is still clearing disks left mounted before its agent restarted: try again in a minute", 503)

    def wd_of(body):
        lab, node = str(body.get("lab") or ""), int(body.get("node"))
        if not NAME_OK.match(lab):
            raise Refused("bad lab", 400)
        return lab, node, launcher.workdir(lab, node)

    def job_dir(body):
        job = str(body.get("job") or "")
        if not JOB_OK.match(job):
            raise Refused("bad job", 400)
        return os.path.join(root, JOBS_DIR, job)

    def guarded(fn):
        def route(body, cn):
            if cn != MASTER_CN:
                return 403, {"error": "only the master may do this"}
            sweep(root)                                     # every call: a job the master forgot never waits for a restart
            try:
                return 200, fn(body)
            except Refused as e:
                return e.code, {"error": str(e)}
            except (KeyError, ValueError, TypeError) as e:
                return 400, {"error": f"bad request: {e}"}
        return route

    def info(body):
        lab, node, wd = wd_of(body)
        return {"busy": device_busy(launcher, lab, node), "disks": disk_info(wd, [str(f) for f in body.get("files") or []], q)}

    def drop(body):
        shutil.rmtree(job_dir(body), ignore_errors=True)
        return {"ok": True}

    def edit(body):
        lab, node, wd = wd_of(body)
        disk = str(body.get("disk") or "")
        if not NAME_OK.match(disk):
            raise Refused("bad disk name", 400)
        nbd_ready()
        with _Hold(launcher, lab, node, "edited", busy=lambda: _busy_locked(launcher, lab, node)):
            p = os.path.join(wd, os.path.splitext(disk)[0] + ".qcow2")
            if not os.path.isfile(p):
                raise Refused("the device has no disk of its own yet (it never started): edit its image, or start it once", 404)
            return do_edit(Edit(p), body, base64)

    def flatten_route(body, cn, h):
        if cn != MASTER_CN:
            return h._reply(403, {"error": "only the master may do this"})
        sweep(root)
        try:
            lab, node, wd = wd_of(body)
            d = job_dir(body)
            files = [str(f) for f in body.get("files") or []]
            if not files or not all(NAME_OK.match(f) for f in files):
                raise Refused("bad disk names", 400)
            nbd_ready()
            hold = _Hold(launcher, lab, node, "flattened", busy=lambda: _busy_locked(launcher, lab, node)).__enter__()
            try:
                missing = [f for f in files if not os.path.isfile(os.path.join(wd, os.path.splitext(f)[0] + ".qcow2"))]
                if missing:
                    raise Refused(f"the device has no disk {missing[0]} on this machine", 404)
            except BaseException:
                hold.__exit__(None, None, None)
                raise
        except Refused as e:
            return h._reply(e.code, {"error": str(e)})
        except (KeyError, ValueError, TypeError) as e:
            return h._reply(400, {"error": f"bad request: {e}"})
        lock = threading.Lock()

        def line(obj):
            with lock:
                h.wfile.write(json.dumps(obj).encode() + b"\n")
                h.wfile.flush()
        try:                                     # from the headers on: a connection reset on them never leaves the hold
            h.send_response(200)                 # taken for good (the device could never start here again; review, item 6)
            h.send_header("Content-Type", "application/x-ndjson")
            h.send_header("Connection", "close")
            h.end_headers()
            h.close_connection = True
            h.connection.settimeout(None)
            os.makedirs(d, exist_ok=True)
            done = []
            for i, f in enumerate(files):
                src = os.path.join(wd, os.path.splitext(f)[0] + ".qcow2")
                got = flatten(src, os.path.join(d, f), q, lambda pct, i=i: line({"pct": round((i + pct / 100) * 100 / len(files), 1), "file": f}))
                done.append(got)
            line({"ok": True, "files": done})
        except Refused as e:
            shutil.rmtree(d, ignore_errors=True)
            line({"ok": False, "error": str(e)})
        except Exception as e:
            shutil.rmtree(d, ignore_errors=True)
            line({"ok": False, "error": f"{type(e).__name__}: {e}"})
        finally:
            hold.__exit__(None, None, None)
    flatten_route.stream = True

    def fetch_route(body, cn, h):
        if cn != MASTER_CN:
            return h._reply(403, {"error": "only the master may do this"})
        sweep(root)
        try:
            d, f = job_dir(body), str(body.get("file") or "")
            if not NAME_OK.match(f) or not os.path.isfile(os.path.join(d, f)):
                raise Refused("no such file in that job", 404)
        except Refused as e:
            return h._reply(e.code, {"error": str(e)})
        p = os.path.join(d, f)
        with _SENDING_LOCK:
            _SENDING[0] += 1                     # an agent update waits while a flattened disk is on its way (review, item 9)
        try:
            size = os.path.getsize(p)
            h.send_response(200)
            h.send_header("Content-Type", "application/octet-stream")
            h.send_header("Content-Length", str(size))
            h.send_header("X-Sha256", sha256_of(p))
            h.send_header("Connection", "close")
            h.end_headers()
            h.close_connection = True
            h.connection.settimeout(300)
            with open(p, "rb") as src:
                shutil.copyfileobj(src, h.wfile, 1 << 20)
            h.wfile.flush()
        finally:
            with _SENDING_LOCK:
                _SENDING[0] -= 1
    fetch_route.stream = True

    return {("POST", "/l6e/info"): guarded(info), ("POST", "/l6e/drop"): guarded(drop), ("POST", "/l6e/edit"): guarded(edit),
            ("POST", "/l6e/flatten"): flatten_route, ("POST", "/l6e/fetch"): fetch_route}


def do_edit(ed, body, base64=None):
    """One editor call from a request body: {op, fs, path, data (base64)}; read answers its data in base64."""
    if base64 is None:
        import base64
    op = str(body.get("op") or "")
    if getattr(ed, "method", None) == "nbd" and not body.get("kernel_ok"):
        raise Refused("this machine has no libguestfs, so a disk's files would be opened in its own kernel: only an "
                      "administrator may do that here (or install libguestfs on it)", 403)
    if op == "filesystems":
        return {"method": ed.method, "filesystems": ed.filesystems()}
    fs, path = body.get("fs"), body.get("path") or "/"
    if op == "ls":
        return {"path": clean_path(path), "entries": ed.ls(fs, path)}
    if op == "read":
        data = ed.read(fs, path)
        return {"path": clean_path(path), "size": len(data), "data": base64.b64encode(data).decode()}
    if op == "write":
        try:
            data = base64.b64decode(str(body.get("data") or ""), validate=True)
        except ValueError:
            raise Refused("the file's content is not base64", 400)
        if body.get("new"):                     # a new file never takes the place of one that is there: "New file" named
            folder, name = os.path.split(clean_path(path))      # after a guest's config emptied it (Codex part 3, C10)
            # compared without case: on a FAT EFI partition or NTFS, STARTUP.NSH is startup.nsh (helper, part 3)
            if any(str(e.get("name")).casefold() == name.casefold() for e in ed.ls(fs, folder or "/")):
                raise Refused(f"{clean_path(path)} is there already: open it to change it, or pick another name", 409)
        return ed.write(fs, path, data)
    if op == "remove":
        return ed.remove(fs, path)
    raise Refused("op: filesystems, ls, read, write or remove", 400)

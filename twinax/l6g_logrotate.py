"""Rotation of twinax's own log files. The journal is
journald's own business; this covers the files twinax writes itself: one log per job (image pulls, uploads, updates),
which were kept forever. Done by the service itself once a day, so it works the same on a host without logrotate.

Rules (never a log of a job that still runs):
  - a job log untouched for a day and larger than 64 KB is compressed in place (<name>.gz);
  - of the job logs (plain or compressed) older than KEEP_DAYS, all but the newest KEEP_N are removed;
  - a log still being written that grows past MAX_BYTES keeps its newest half (copy-truncate would lose the writer's
    position; the job's own end is what matters, its start is in the kept half's first lines).
"""
import gzip, logging, os, shutil, threading, time

log = logging.getLogger("twinax.l6g")
KEEP_DAYS, KEEP_N = 30, 50
COMPRESS_AFTER_S, COMPRESS_MIN = 86400, 64 << 10
MAX_BYTES = 32 << 20
EVERY_S = 86400


def _logs(dirs):
    out = []
    for d in dirs:
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            p = os.path.join(d, n)
            if (n.endswith(".log") or n.endswith(".log.gz")) and os.path.isfile(p) and not os.path.islink(p):
                out.append(p)
    return out


def _gzip(p):
    gz = p + ".gz"
    try:
        with open(p, "rb") as src, gzip.open(gz + ".part", "wb", compresslevel=6) as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        st = os.stat(p)
        os.utime(gz + ".part", (st.st_atime, st.st_mtime))      # its age stays the job's
        os.replace(gz + ".part", gz)
    except OSError:                                             # a full disk: the half file goes, the log stays
        if os.path.exists(gz + ".part"):
            os.unlink(gz + ".part")
        raise
    os.unlink(p)
    return gz


def _punch(fd, length):
    """Free the disk blocks of the first `length` bytes of a file in place (fallocate PUNCH_HOLE | KEEP_SIZE). Nothing
    moves: what its writer appends meanwhile is never touched. -> False where the kernel or the filesystem cannot."""
    import ctypes, ctypes.util
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
        libc.fallocate.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_longlong, ctypes.c_longlong]
        return libc.fallocate(fd, 0x02 | 0x01, 0, length) == 0
    except (OSError, AttributeError):
        return False


def used(st):
    """The bytes a log really holds on the disk (a punched start holds none)."""
    return min(st.st_size, getattr(st, "st_blocks", 0) * 512) if getattr(st, "st_blocks", None) else st.st_size


def _shrink(p, keep):
    """Keep the newest `keep` bytes of a log that is still written. Its start's disk blocks are freed in place, so a line
    its writer adds at that moment is never lost; the copy-and-cut below lost what came between its read and its cut,
    a job's last error included (Codex part 3, E22). Where the filesystem cannot free blocks in place: kept from a line
    start, in place (same inode), for a writer that opened it for append (O_APPEND, "a"; twinax's job logs all are)."""
    with open(p, "r+b") as f:
        size = f.seek(0, 2)
        if size > keep and _punch(f.fileno(), (size - keep) // 4096 * 4096):
            return
    with open(p, "r+b") as f:
        size = f.seek(0, 2)
        f.seek(size - keep)
        tail = f.read()
        cut = tail.find(b"\n")
        tail = b"[older lines removed by twinax's log rotation]\n" + (tail[cut + 1:] if cut >= 0 else tail)
        f.seek(0)
        f.write(tail)
        f.truncate()


def rotate(dirs, running=(), now=None):
    """One pass over `dirs`. `running` = paths of logs of jobs still running (never touched but for MAX_BYTES).
    -> list of what was done (one line each)."""
    now = now if now is not None else time.time()
    running = {os.path.abspath(p) for p in running}
    did = []
    for p in _logs(dirs):
        try:
            st = os.stat(p)
            busy = os.path.abspath(p) in running
            if busy:
                if used(st) > MAX_BYTES:
                    _shrink(p, MAX_BYTES // 2)
                    did.append(f"shortened {os.path.basename(p)}")
                continue
            if p.endswith(".log") and now - st.st_mtime > COMPRESS_AFTER_S and st.st_size > COMPRESS_MIN:
                _gzip(p)
                did.append(f"compressed {os.path.basename(p)}")
        except OSError as e:
            did.append(f"left {os.path.basename(p)}: {e.strerror or e}")
    old = []
    for p in _logs(dirs):
        if os.path.abspath(p).removesuffix(".gz") in running:
            continue
        try:
            m = os.stat(p).st_mtime
        except OSError:
            continue
        old.append((m, p))
    old.sort(reverse=True)
    for m, p in old[KEEP_N:]:
        if now - m > KEEP_DAYS * 86400:
            try:
                os.unlink(p)
                did.append(f"removed {os.path.basename(p)}")
            except OSError:
                pass
    return did


def start(dirs_of, running_of, sleep=time.sleep):
    """The service's thread: a pass a minute after start, then daily. `dirs_of()`/`running_of()` are read each time."""
    def loop():
        sleep(60)
        while True:
            try:
                did = rotate(dirs_of(), running_of())
                if did:
                    log.info("log rotation: %s", "; ".join(did[:20]) + (f"; and {len(did) - 20} more" if len(did) > 20 else ""))
            except Exception as e:
                log.warning("log rotation: %s", e)
            sleep(EVERY_S)
    threading.Thread(target=loop, daemon=True, name="l6g-logrotate").start()

"""Writes a power cut cannot empty (LF-12, 12-14: a cut seconds after a change lost it; on XFS a rename that reached the
disk before its data leaves an EMPTY file). Importing this module makes every os.replace and os.rename of the process
durable (the new file's data on disk before the rename, the folder after it), so one `import durable` at each program's
entry covers its modules' renames, present and future. `write()` is for a file that was written in place. The same file
ships in the agent (twinax/agent/durable.py); test_durable checks they are equal and that every writer is classified."""
import errno, logging, os, stat, threading

_rename = getattr(os.replace, "real", os.replace)     # the real one, even when a second copy of this module is imported
_QUIET = (errno.EINVAL, errno.EROFS, errno.ENOTSUP, errno.EBADF)   # a filesystem that has nothing to sync


def _sync(path, folder=False):
    """fsync a regular file or a folder; anything else (a socket, a FIFO, a device) is not opened: opening one can block."""
    try:
        if not folder and not stat.S_ISREG(os.lstat(path).st_mode):
            return
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | (os.O_DIRECTORY if folder else 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError as e:
        if e.errno not in _QUIET:
            raise
    finally:
        os.close(fd)


def replace(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
    """os.replace, durable: src synced first (a failed sync raises before the rename: the old file stays whole), the
    rename, then dst's folder."""
    if src_dir_fd is None:
        _sync_tree(src) if os.path.isdir(src) and not os.path.islink(src) else _sync(src)
    _rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
    if dst_dir_fd is None:
        _named(dst)


def _named(*paths):
    """The folders of names that are in place already, synced. A disk error here is said, never raised: the caller would take
    a rename that happened for one that did not, and answer "nothing was changed" over labs that were moved away (E1-N6)."""
    for d in {os.path.dirname(os.path.abspath(p)) for p in paths}:
        try:
            _sync(d, folder=True)
        except OSError as e:
            logging.getLogger("durable").warning("%s: its new names may not outlive a power cut (%s)", d, e)


def moved(src, dst):
    """A folder that was in use under its old name, set aside or put back: what it holds is as it was, so only its new name
    is synced. replace() reads a folder through file by file first: for a new one (E1-N8)."""
    _rename(src, dst)
    _named(src, dst)


def _sync_tree(top):
    """A folder about to get its name (an unpacked container, a QEMU build, a restored lab tree): every file and folder in
    it on the disk first, or a mark written after the rename can outlive empty files (review ar19, item 1)."""
    for d, _, files in os.walk(top, followlinks=False):
        for n in files:
            _sync(os.path.join(d, n))
        _sync(d, folder=True)


replace.real = _rename
_link = getattr(os.link, "real", os.link)


def link(src, dst, *, src_dir_fd=None, dst_dir_fd=None, follow_symlinks=True):
    """os.link, durable: a new name made by a hard link (a lab created under a name that must be free) is a rename too."""
    if src_dir_fd is None:
        _sync(src)
    _link(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd, follow_symlinks=follow_symlinks)
    if dst_dir_fd is None:
        _named(dst)


link.real = _link


def renamed(src, dst):
    """After a rename made another way (renameat2 through ctypes), the file synced first: both folders synced."""
    _named(src, dst)


def sync_folder(folder):
    """Every file of a folder another program rewrote in place, and the folder, on the disk (firewalld 2.5 writes its zone
    files with open("wt") and no fsync: a cut after `firewall-cmd --permanent` can leave the zone empty)."""
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for n in names:
        _sync(os.path.join(folder, n))
    _sync(folder, folder=True)


FIREWALLD_ZONES = "/etc/firewalld/zones"


def write(path, data, mode=None):
    """The whole file replaced at once and durably: the old one or the new one after a cut, never empty or half.
    Keeps the old file's mode unless `mode` is given."""
    tmp = f"{path}.part{os.getpid()}-{threading.get_ident()}"     # two threads saving one file never share a temp file
    try:
        with open(tmp, "wb" if isinstance(data, (bytes, bytearray)) else "w") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        elif os.path.exists(path):
            os.chmod(tmp, stat.S_IMODE(os.stat(path).st_mode))
        replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def install():
    os.replace = os.rename = replace
    os.link = link


install()

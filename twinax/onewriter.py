"""One writer per name: the operating-systems rule that the check ("is the name free?") and the write are ONE critical
section. The kernel gives that for a file name: a hard link fails when the name is taken, in one step, for every thread
and every process. Everything that makes a lab file under a NEW name goes through here (audit 12-08: the check ran
before the lock, so two requests for one free name both wrote, and the second replaced the first)."""
import contextlib
import ctypes
import errno
import os

import durable

_AT_FDCWD, _RENAME_NOREPLACE = -100, 1
try:
    _renameat2 = ctypes.CDLL(None, use_errno=True).renameat2    # glibc 2.28+
except (OSError, AttributeError):
    _renameat2 = None


def publish(tmp, dst, new=False):
    """The finished temporary file takes its final name. new=True: never in place of a file that is there
    (FileExistsError, and nothing is changed). The temporary file is gone either way."""
    try:
        os.link(tmp, dst) if new else os.replace(tmp, dst)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def rename_new(src, dst):
    """Rename that never replaces: FileExistsError when dst is there (src stays as it is). One step in the kernel
    (renameat2 RENAME_NOREPLACE): link then unlink left the lab under both names after a cut between them (helper,
    part 3); kept only where the call is refused (a filesystem or a libc without it)."""
    if _renameat2 is not None:
        durable._sync(src)                                       # a rename the durable os.replace does not see (LF-12)
        if _renameat2(_AT_FDCWD, os.fsencode(src), _AT_FDCWD, os.fsencode(dst), _RENAME_NOREPLACE) == 0:
            durable.renamed(src, dst)
            return
        e = ctypes.get_errno()
        if e == errno.EEXIST:
            raise FileExistsError(e, os.strerror(e), dst)
        if e not in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
            raise OSError(e, os.strerror(e), src)
    os.link(src, dst)
    os.unlink(src)

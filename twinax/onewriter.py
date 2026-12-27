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


class Elsewhere(ValueError):
    """A piece that does not go on where the file ends; `have` = its size now."""
    def __init__(self, have):
        super().__init__(f"the file ends at {have}")
        self.have = have


def put_piece(path, offset, data):
    """One piece of a file that comes in pieces, at its place; -> the file's size after it. It starts where the file ends, or
    it is the last piece once more (its answer was lost, or a full disk cut it): what is there of it must be the same bytes.
    One writer at a time is the caller's lock."""
    with open(path, "a+b") as made:
        have = made.seek(0, 2)
        if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= have or offset + len(data) < have:
            raise Elsewhere(have)
        made.seek(offset)
        if made.read(have - offset) != data[:have - offset]:
            raise Elsewhere(have)
        made.write(data[have - offset:])
    return offset + len(data)

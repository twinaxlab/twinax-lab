"""Two folders change places in ONE step (install.sh, audit 9): the code folder and the folder the new code was built in. The
kernel does it (renameat2 with RENAME_EXCHANGE), so a kill or a power cut at any instant leaves the old code whole or the new
code whole, never half of each.

    python3 codeswap.py --can <folder>     exit 0 when <folder> can be exchanged with a sibling; else 1 and the reason
    python3 codeswap.py <new> <folder>     the two change places (the old code is then at <new>)
"""
import ctypes, errno, os, re, shutil, sys, tempfile

_AT_FDCWD, _RENAME_EXCHANGE = -100, 2
MOUNTINFO = "/proc/self/mountinfo"


def _mounts_in(folder):
    """The mount points at the folder or inside it, from the kernel's list: os.path.ismount compares devices, so a bind
    mount of a folder of the same disk is not one to it, and the exchange of a mount point fails (EBUSY) at every install."""
    top = os.fsencode(os.path.realpath(folder))
    with open(MOUNTINFO, "rb") as f:
        points = [re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m.group(1), 8)]), l.split(b" ")[4]) for l in f if l.strip()]
    return [p for p in points if p == top or p.startswith(top + b"/")]


def exchange(a, b):
    try:
        f = ctypes.CDLL(None, use_errno=True).renameat2            # glibc 2.28+
    except (OSError, AttributeError):
        raise OSError(errno.ENOSYS, "this libc has no renameat2", a)
    if f(_AT_FDCWD, os.fsencode(a), _AT_FDCWD, os.fsencode(b), _RENAME_EXCHANGE) != 0:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e), a)
    fd = os.open(os.path.dirname(os.path.abspath(b)), os.O_RDONLY)  # the new names on the disk before the update goes on
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def why_not(folder):
    """"" when the folder can be exchanged with a sibling (tried on two empty folders beside it), else the reason."""
    folder = os.path.abspath(folder)
    if os.path.islink(folder) or not os.path.isdir(folder):
        return f"{folder} is not a plain folder (a link, or missing)"
    if os.path.ismount(folder):
        return f"{folder} is a mount point of its own"
    try:
        inside = _mounts_in(folder)
    except (OSError, IndexError, ValueError) as e:
        return f"the mount points could not be read ({MOUNTINFO}: {e})"
    if inside:          # the folder itself (a bind mount), or a disk in it that would move with the old tree, then rm -rf
        return f"{os.fsdecode(inside[0])} is a mount point"
    parent = os.path.dirname(folder)
    a = b = None
    try:
        a, b = tempfile.mkdtemp(prefix=".swap-", dir=parent), tempfile.mkdtemp(prefix=".swap-", dir=parent)
        exchange(a, b)
        return ""
    except OSError as e:
        return f"{parent} does not take an exchange of two folders ({e.strerror})"
    finally:
        for d in (a, b):
            if d:
                shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--can"] and len(sys.argv) == 3:
        r = why_not(sys.argv[2])
        if r:
            print(f"the code folder is changed in place: {r}", file=sys.stderr)
        sys.exit(1 if r else 0)
    if len(sys.argv) == 3:
        try:
            exchange(sys.argv[1], sys.argv[2])
        except OSError as e:
            sys.exit(f"{sys.argv[2]} was not exchanged with {sys.argv[1]}: {e}")
    else:
        sys.exit("usage: codeswap.py --can <folder> | codeswap.py <new folder> <folder>")

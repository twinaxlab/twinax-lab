"""A pinned tc program on an interface's ingress by tcx (kernel 6.6+), for the agents' cables (agent/cable.py). tcx needs no qdisc. tc's clsact does, and adding one to an up device is a qdisc graft:
dev_deactivate() parks every TX queue of the device on noop_qdisc (frames sent to it are dropped) for an RCU grace
period; deleting one is a graft too. An attach or detach by tcx is an RCU swap of the device's program list, and its
queues are never touched (deploy1-fixes10: the PCs' 2.21 s reach). The syscall goes through ctypes: a bpftool that knows
tcx is not on every machine (server-1's 5.15 does not). Python 3.10+ stdlib only.
"""
import ctypes, errno, os, struct

_SYS_BPF = {"x86_64": 321, "aarch64": 280, "arm64": 280, "riscv64": 280, "loongarch64": 280, "ppc64le": 361, "ppc64": 361,
            "s390x": 351, "i386": 357, "i686": 357, "armv7l": 386, "armv6l": 386}
OBJ_GET, PROG_ATTACH, PROG_DETACH, PROG_GET_FD_BY_ID, OBJ_GET_INFO_BY_FD, PROG_QUERY, TCX_INGRESS = 7, 8, 9, 13, 15, 16, 46
                                                          # uapi linux/bpf.h
MISSING = (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP)   # what a kernel without tcx (before 6.6) or bpf(2) answers
_libc = []


def bpf(cmd, fields):
    """bpf(2) with a zeroed attr holding `fields` [(offset, struct format, value)] -> (result, errno, attr)."""
    nr = _SYS_BPF.get(os.uname().machine)
    if nr is None:
        return -1, errno.ENOSYS, None
    attr = ctypes.create_string_buffer(168)                  # sizeof(union bpf_attr); an older kernel reads its own share
    for off, fmt, val in fields:
        struct.pack_into(fmt, attr, off, val)
    if not _libc:
        _libc.append(ctypes.CDLL(None, use_errno=True))
    r = _libc[0].syscall(ctypes.c_long(nr), ctypes.c_int(cmd), attr, ctypes.c_uint(len(attr)))
    return r, (ctypes.get_errno() if r < 0 else 0), attr


def query(ifindex):
    """-> (programs on the interface's tcx ingress, errno)."""
    r, err, attr = bpf(PROG_QUERY, [(0, "=I", ifindex), (4, "=I", TCX_INGRESS)])
    return (struct.unpack_from("=I", attr, 24)[0], 0) if r == 0 else (0, err)


def prog(op, ifindex, pin):
    """The program pinned at `pin` on (op "attach") or off ("detach") the interface's tcx ingress; "query" counts the
    programs there, "ours" says whether the pinned one is among them (ours()). -> (0 or the count, errno); attach of a
    program already there answers EEXIST, a detach of one that is not there ENOENT."""
    if op == "query":
        return query(ifindex)
    if op == "ours":
        return ours(ifindex, pin)
    path = ctypes.create_string_buffer(pin.encode())
    fd, err, _ = bpf(OBJ_GET, [(0, "=Q", ctypes.addressof(path))])
    if fd < 0:
        return -1, err
    try:
        r, err, _ = bpf(PROG_ATTACH if op == "attach" else PROG_DETACH,
                        [(0, "=I", ifindex), (4, "=I", fd), (8, "=I", TCX_INGRESS)])
        return (0, 0) if r == 0 else (-1, err)
    finally:
        os.close(fd)


def _ids(ifindex, most=64):
    """-> ([program ids on the interface's tcx ingress], errno)."""
    ids = (ctypes.c_uint32 * most)()
    r, err, attr = bpf(PROG_QUERY, [(0, "=I", ifindex), (4, "=I", TCX_INGRESS), (16, "=Q", ctypes.addressof(ids)), (24, "=I", most)])
    if r != 0:
        return [], err
    return list(ids[:min(most, struct.unpack_from("=I", attr, 24)[0])]), 0


def _pin_id(pin):
    """The id of the program pinned at `pin` (struct bpf_prog_info: type, then id), or None when it cannot be read."""
    path = ctypes.create_string_buffer(pin.encode())
    fd, _, _ = bpf(OBJ_GET, [(0, "=Q", ctypes.addressof(path))])
    if fd < 0:
        return None
    try:
        info = ctypes.create_string_buffer(8)
        r, _, _ = bpf(OBJ_GET_INFO_BY_FD, [(0, "=I", fd), (4, "=I", len(info)), (8, "=Q", ctypes.addressof(info))])
        return struct.unpack_from("=I", info.raw, 4)[0] if r == 0 else None
    finally:
        os.close(fd)


def ours(ifindex, pin):
    """Is the program pinned at `pin` on the interface's tcx ingress? -> (1 or 0, errno). Found by the pinned program's
    id, so another program on the same tap never hides it or stands in for it; when that id cannot be read, one program
    or more there counts. A query that failed answers (0, its errno): not known, which a caller never reads as gone
    (fixes10b review, item 5: the count == 1 check re-made a cable at every pass on a tap with a second program)."""
    ids, err = _ids(ifindex)
    if err:
        return 0, err
    want = _pin_id(pin)
    return int(bool(ids) if want is None else want in ids), 0


def _name(fd):
    info = ctypes.create_string_buffer(88)                   # struct bpf_prog_info up to its name (offset 64, 16 bytes)
    r, _, _ = bpf(OBJ_GET_INFO_BY_FD, [(0, "=I", fd), (4, "=I", len(info)), (8, "=Q", ctypes.addressof(info))])
    return info.raw[64:80].split(b"\0")[0].decode(errors="replace") if r == 0 else None


def detach_all(ifindex, name):
    """Every program called `name` off the interface's tcx ingress, found by id: a cable an earlier run attached comes off
    even when its pin is gone (an undo, a removed folder) and its program is no longer the one pinned now. A program of
    another name is never touched. -> (how many came off, errno of the query)."""
    ids, err = _ids(ifindex)
    done = 0
    for i in ids:
        fd, _, _ = bpf(PROG_GET_FD_BY_ID, [(0, "=I", i)])
        if fd < 0:
            continue
        try:
            if _name(fd) == name:
                r, _, _ = bpf(PROG_DETACH, [(0, "=I", ifindex), (4, "=I", fd), (8, "=I", TCX_INGRESS)])
                done += r == 0
        finally:
            os.close(fd)
    return done, err

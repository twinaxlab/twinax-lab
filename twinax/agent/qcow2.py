"""A device's copy-on-write disk, made and read here instead of by a `qemu-img` process at every start (engine rows,
2026-11-28: `qemu-img info` on every start of a device and `qemu-img create` on its first were 6 to 24 ms of the 70 ms
a start took on its machine). Written from QEMU's published qcow2 format description (docs/interop/qcow2.rst):
version 3, 64 KiB clusters, 16-bit refcounts, the same layout `qemu-img create -f qcow2 -b BASE -F FMT` writes:

    cluster 0  header (112 bytes), backing format extension, end of extensions, the backing file's name
    cluster 1  refcount table (one entry: cluster 2)
    cluster 2  refcount block (clusters 0 to 3 used once)
    cluster 3  L1 table (all empty: every read falls through to the backing file)

Anything this module does not know (another format, an encrypted or an external-data image, a header it cannot read)
answers None: the caller then asks qemu-img, as before. Python 3.10+ stdlib only."""
import os, struct

MAGIC = b"QFI\xfb"
CLUSTER_BITS = 16
CLUSTER = 1 << CLUSTER_BITS
BACKING_FORMAT_EXT = 0xE2792ACA
HEADER_LEN = 112


def info(path):
    """{"format", "size", "backing", "backing_format"} of a qcow2 file read from its header, {"format": "raw"-less None}
    when it is not qcow2 (or not readable as one here) -> None."""
    try:
        with open(path, "rb") as f:
            h = f.read(HEADER_LEN)
            if len(h) < 72 or h[:4] != MAGIC:
                return None
            version, boff, bsize, cbits, size, crypt = struct.unpack_from(">IQIIQI", h, 4)
            if version not in (2, 3) or crypt or not 9 <= cbits <= 21 or bsize > 1023:
                return None
            hlen = 72
            fmt = None
            if version == 3:
                if len(h) < 104:
                    return None
                incompat = struct.unpack_from(">Q", h, 72)[0]
                if incompat & ~0x1f or incompat & (1 << 2):   # unknown features, or an external data file: not ours to read
                    return None
                hlen = struct.unpack_from(">I", h, 100)[0]
                f.seek(hlen)
                ext = f.read(min(CLUSTER, max(0, boff - hlen)) if boff else 4096)
                pos = 0
                while pos + 8 <= len(ext):
                    kind, n = struct.unpack_from(">II", ext, pos)
                    if kind == 0:
                        break
                    if kind == BACKING_FORMAT_EXT:
                        if pos + 8 + n > len(ext):
                            return None
                        fmt = ext[pos + 8:pos + 8 + n].decode(errors="replace")
                    pos += 8 + n + (-n % 8)
            backing = None
            if boff and bsize:
                f.seek(boff)
                name = f.read(bsize)
                if len(name) < bsize:                    # cut: an empty or half a name read as a disk that is whole
                    return None
                backing = name.decode(errors="surrogateescape")
            return {"format": "qcow2", "size": size, "backing": backing, "backing_format": fmt}
    except (OSError, struct.error, UnicodeError):
        return None


def image_of(path):
    """The image folder's name in ".../qemu/<image>/<file>", on any machine; None for another path."""
    p = str(path or "").split("/")
    return p[-2] if len(p) > 3 and p[-3] == "qemu" else None


def external_data(path):
    """Does this qcow2's header keep its data in another file (QEMU would open whatever it names)? Not a qcow2: False."""
    try:
        with open(path, "rb") as f:
            h = f.read(80)
    except OSError:
        return False
    return len(h) == 80 and h[:4] == MAGIC and struct.unpack_from(">I", h, 4)[0] >= 3 and bool(struct.unpack_from(">Q", h, 72)[0] & (1 << 2))


def create_overlay(path, base, base_format, size):
    """Write `path` as an empty qcow2 over `base` (format `base_format`, `size` bytes): what qemu-img create writes. The file
    is made beside its name and renamed into place, so a half-written disk never exists under the device's name."""
    name, fmt = os.fsencode(base), base_format.encode()
    if not size or size < 0 or len(name) > 1023 or not fmt or len(fmt) > 16:
        raise ValueError("cannot make this overlay here")
    l2_entries = CLUSTER // 8
    l1_size = -(-size // (CLUSTER * l2_entries))
    if l1_size * 8 > CLUSTER:                    # more than 32 TiB: not this module's case
        raise ValueError("disk too large for one L1 cluster")
    ext = struct.pack(">II", BACKING_FORMAT_EXT, len(fmt)) + fmt + b"\0" * (-len(fmt) % 8) + struct.pack(">II", 0, 0)
    boff = HEADER_LEN + len(ext)
    header = MAGIC + struct.pack(">IQIIQIIQQIIQQQQII", 3, boff, len(name), CLUSTER_BITS, size, 0, l1_size, 3 * CLUSTER,
                                 1 * CLUSTER, 1, 0, 0, 0, 0, 0, 4, HEADER_LEN) + b"\0" * 8          # compression type zlib, padding
    assert len(header) == HEADER_LEN
    c0 = header + ext + name
    rt = struct.pack(">Q", 2 * CLUSTER)
    rb = struct.pack(">HHHH", 1, 1, 1, 1)
    tmp = path + ".new"
    try:
        with open(tmp, "wb") as f:
            f.write(c0 + b"\0" * (CLUSTER - len(c0)))
            f.write(rt + b"\0" * (CLUSTER - len(rt)))
            f.write(rb + b"\0" * (CLUSTER - len(rb)))
            f.write(b"\0" * (l1_size * 8))
            f.flush()
            os.fsync(f.fileno())                 # on the disk before it has the device's name: a crash never leaves a short one
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return path


def size_of(base, base_format):
    """The virtual size of a base image of a format read here (qcow2 header, raw file length), or None."""
    if base_format == "qcow2":
        got = info(base)
        return got["size"] if got else None
    if base_format == "raw":
        try:
            n = os.stat(base).st_size
        except OSError:
            return None
        return n if n and n % 512 == 0 else None      # qemu-img rounds such a size: it is asked instead
    return None


def blank(path):
    """Does this overlay hold nothing at all: no cluster of its own and no snapshot, in a file as small as a new one (a damaged
    table names no cluster either)? False when that cannot be read."""
    try:
        with open(path, "rb") as f:
            h = f.read(HEADER_LEN)
        extended = struct.unpack_from(">I", h, 4)[0] >= 3 and struct.unpack_from(">Q", h, 72)[0] & (1 << 4)
        size, l1_end = os.path.getsize(path), struct.unpack_from(">Q", h, 40)[0] + 8 * struct.unpack_from(">I", h, 36)[0]
        return l1_end <= size <= 4 * CLUSTER and struct.unpack_from(">I", h, 60)[0] == 0 and not extended and allocated(path) == 0
    except (OSError, struct.error):
        return False


def allocated(path):
    """Bytes of guest data this qcow2 holds itself, unpacked (its compressed clusters counted whole); None: not read here."""
    try:
        with open(path, "rb") as f:
            h = f.read(HEADER_LEN)
            if len(h) < 72 or h[:4] != MAGIC:
                return None
            version, cbits, l1_n, l1_at = (struct.unpack_from(x, h, at)[0] for x, at in ((">I", 4), (">I", 20), (">I", 36), (">Q", 40)))
            if version not in (2, 3) or not 9 <= cbits <= 21 or l1_n > 1 << 22:
                return None
            step = 2 if version == 3 and len(h) >= 80 and struct.unpack_from(">Q", h, 72)[0] & (1 << 4) else 1     # extended L2 entries
            f.seek(l1_at)
            l1, n = f.read(l1_n * 8), 0
            for (e,) in struct.iter_unpack(">Q", l1[:len(l1) // 8 * 8]):
                at = e & 0x00fffffffffffe00
                if at:
                    f.seek(at)
                    l2 = f.read(1 << cbits)
                    n += sum(1 for x in struct.unpack(f">{len(l2) // 8}Q", l2[:len(l2) // 8 * 8])[::step] if x)
            return n << cbits
    except (OSError, struct.error):
        return None

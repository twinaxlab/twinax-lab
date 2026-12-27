"""A device's config disk: its day-0 files on a small disk image the guest reads at its first boot (engine step 7).

    build({"user-data": b"...", "meta-data": b"..."}, "cidata", "vfat", "/path/day0.img") -> path

vfat: a FAT12 image written here with the standard library alone (long file names included, so "user-data" is
"user-data" in the guest), the same bytes for the same files every time. iso: an ISO 9660 image with Rock Ridge and
Joliet names through genisoimage, xorriso or mkisofs when the machine has one, else the FAT image (cloud-init and the
other readers of a labelled config disk take either). Written whole or not at all (temp + rename). Python 3 stdlib only.

iso9660: an ISO 9660 image written here with the standard library alone (iso_image), for the device families whose
first boot reads a CD-ROM and nothing else (IOS XE, NX-OS, IOS XR, ASAv, Junos, PAN-OS, pfSense, FortiOS): never a FAT
stand-in, no tool needed on the machine, folders and empty folders included, the same bytes for the same files. Its names
are in Rock Ridge as well as Joliet: an ASAv reads its CD without Joliet and found no `day0-config` (G step 3, 12-23).
"""
import hashlib, os, shutil, struct, subprocess, tempfile

SECTOR = 512
TOTAL = 2880                   # 1.44 MB: FAT12 with one sector per cluster (a guest needs no driver beyond the oldest)
RESERVED, FATS, ROOT_ENTRIES, FAT_SECTORS = 1, 2, 224, 9
ROOT_SECTORS = ROOT_ENTRIES * 32 // SECTOR
DATA0 = RESERVED + FATS * FAT_SECTORS + ROOT_SECTORS
CLUSTERS = TOTAL - DATA0
STAMP_DATE = ((2026 - 1980) << 9) | (1 << 5) | 1     # every file dated 2026-01-01 00:00: same bytes for the same input
SHORT_OK = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!#$%&'()-@^_`{}~")


class DiskError(Exception):
    """The files do not fit, or a name cannot be written; the message says which."""


def _label(label, exact=False):
    """`exact`: the label's letters as they are given (vJunos looks for a disk labelled `vmm-data`, in small letters)."""
    s = "".join(c for c in (str(label or "") if exact else str(label or "").upper()) if c.upper() in SHORT_OK)[:11] or "CIDATA"
    return s.ljust(11).encode("ascii")


def _short(name, taken):
    """An 8.3 name for a long one (USER-D~1), never one already used on this disk."""
    stem, _, ext = name.rpartition(".") if "." in name else (name, "", "")
    clean = lambda s: "".join(c for c in s.upper() if c in SHORT_OK)
    st, ex = clean(stem) or "FILE", clean(ext)[:3]
    if st == stem and ex == ext and len(st) <= 8 and len(ext) <= 3:
        cand = st.ljust(8).encode() + ex.ljust(3).encode()
        if cand not in taken:
            return cand, False
    for n in range(1, 1000):
        tail = f"~{n}"
        cand = (st[:8 - len(tail)] + tail).ljust(8).encode() + ex.ljust(3).encode()
        if cand not in taken:
            return cand, True
    raise DiskError("too many files with the same start of their name")


def _lfn_sum(short):
    s = 0
    for b in short:
        s = (((s & 1) << 7) + (s >> 1) + b) & 0xFF
    return s


def _lfn_entries(name, short):
    """The long-name entries of one file, last part first (as they sit before its 8.3 entry)."""
    units = list(name.encode("utf-16-le"))
    chars = [units[i] | units[i + 1] << 8 for i in range(0, len(units), 2)]
    if len(chars) > 255:
        raise DiskError(f"file name too long: {name}")
    parts = [chars[i:i + 13] for i in range(0, len(chars), 13)]
    out, ck = [], _lfn_sum(short)
    for i, part in enumerate(parts):
        p = part + ([0x0000] if len(part) < 13 else [])
        p += [0xFFFF] * (13 - len(p))
        seq = (i + 1) | (0x40 if i == len(parts) - 1 else 0)
        e = struct.pack("<B10sBBB12sH4s", seq, struct.pack("<5H", *p[0:5]), 0x0F, 0, ck, struct.pack("<6H", *p[5:11]), 0,
                        struct.pack("<2H", *p[11:13]))
        out.append(e)
    return list(reversed(out))


HEADS, TRACK = 16, 63          # table "mbr": IOS takes the disk's shape from where its partition ends, and looks for the volume
PART_LBA = TRACK               # one whole track in, whatever start the table says: at sector 8 it found "no media" (12-20, vIOS 15.9)


DISK = -(-(PART_LBA + TOTAL) // (HEADS * TRACK)) * HEADS * TRACK              # whole cylinders


def fat_image(files, label, exact_label=False, table=None):
    """The FAT12 image's bytes for {name: bytes} (names in sorted order: the same bytes for the same files).
    table "mbr": the volume inside one partition of an MBR disk. IOS (vIOS, vIOS-L2) mounts a disk only by its partitions:
    a bare volume was never seen, so ios_config.txt was never read (lane proof 12-07)."""
    names = sorted(files)
    need = sum(max(1, -(-len(files[n]) // SECTOR)) for n in names)
    if need > CLUSTERS:
        raise DiskError(f"the day-0 files need {need * SECTOR} bytes; a config disk holds {CLUSTERS * SECTOR}")
    lab = _label(label, exact_label)
    vol_id = int.from_bytes(hashlib.sha256(b"".join(n.encode() + b"\0" + files[n] for n in names) + lab).digest()[:4], "little")
    boot = bytearray(SECTOR)
    boot[0:3] = b"\xEB\x3C\x90"
    boot[3:11] = b"TWINAX  "
    media, hidden = (0xF8, PART_LBA) if table == "mbr" else (0xF0, 0)        # a fixed disk's media byte inside a partition
    track, heads = (TRACK, HEADS) if hidden else (18, 2)
    struct.pack_into("<HBHBHHBHHHII", boot, 11, SECTOR, 1, RESERVED, FATS, ROOT_ENTRIES, TOTAL, media, FAT_SECTORS, track, heads, hidden, 0)
    struct.pack_into("<BBBI11s8s", boot, 36, 0, 0, 0x29, vol_id, lab, b"FAT12   ")
    boot[0x3E:0x40] = b"\xCD\x18"               # where the jump lands: int 18h, "not bootable, try the next device"
    boot[510:512] = b"\x55\xAA"
    fat = [0xF00 | media, 0xFFF] + [0] * CLUSTERS
    entries = [lab + struct.pack("<BBBHHHHHHHI", 0x08, 0, 0, 0, STAMP_DATE, STAMP_DATE, 0, 0, STAMP_DATE, 0, 0)]
    data, taken, nxt = bytearray(), set(), 2
    for n in names:
        if not n or "/" in n or "\\" in n:
            raise DiskError(f"bad file name for a config disk: {n!r}")
        body = files[n]
        short, lfn = _short(n, taken)
        taken.add(short)
        count = max(1, -(-len(body) // SECTOR)) if body else 0
        first = nxt if count else 0
        for i in range(count):
            fat[nxt + i] = nxt + i + 1 if i < count - 1 else 0xFFF
        nxt += count
        data += body + b"\0" * (count * SECTOR - len(body))
        if lfn or short.decode().rstrip() != n:
            entries += _lfn_entries(n, short)
        entries.append(short + struct.pack("<BBBHHHHHHHI", 0x20, 0, 0, 0, STAMP_DATE, STAMP_DATE, 0, 0, STAMP_DATE, first, len(body)))
    if len(entries) > ROOT_ENTRIES:
        raise DiskError("too many day-0 files for one config disk")
    fatb = bytearray(FAT_SECTORS * SECTOR)
    for i in range(0, len(fat), 2):                         # two 12-bit entries in three bytes
        a, b = fat[i], fat[i + 1] if i + 1 < len(fat) else 0
        off = i * 3 // 2
        fatb[off:off + 3] = bytes([a & 0xFF, ((a >> 8) & 0x0F) | ((b & 0x0F) << 4), (b >> 4) & 0xFF])
    root = b"".join(entries).ljust(ROOT_SECTORS * SECTOR, b"\0")
    img = (bytes(boot) + bytes(fatb) * FATS + root + bytes(data)).ljust(TOTAL * SECTOR, b"\0")
    return (_mbr(vol_id) + img).ljust(DISK * SECTOR, b"\0") if table == "mbr" else img


def _chs(lba, heads=HEADS, spt=TRACK):
    c, rest = divmod(lba, heads * spt)
    h, s = divmod(rest, spt)
    c = min(c, 1023)
    return bytes([h, ((c >> 2) & 0xC0) | (s + 1), c & 0xFF])


def _mbr(vol_id):
    """An MBR with one active FAT12 partition (type 0x01) holding the volume and ending with a cylinder, then the gap to it."""
    m = bytearray(PART_LBA * SECTOR)
    struct.pack_into("<I", m, 440, vol_id)                  # the disk's own id: the volume's, so the same files give the same bytes
    m[446:462] = bytes([0x80]) + _chs(PART_LBA) + bytes([0x01]) + _chs(DISK - 1) + struct.pack("<II", PART_LBA, DISK - PART_LBA)
    m[510:512] = b"\x55\xAA"
    return bytes(m)


def _iso_tool(which=shutil.which):
    for name in ("genisoimage", "xorrisofs", "mkisofs", "xorriso"):
        p = which(name)
        if p:
            return name, p
    return None, None


def build(files, label, fmt, dest, run=subprocess.run, which=shutil.which, dirs=(), exact_label=False, table=None):
    """Write the config disk to `dest` -> (path, "vfat"|"iso"). `files` = {name: bytes or str}.
    fmt "iso9660": this module's own ISO 9660 writer (iso_image; names may hold folders, `dirs` = empty folders to
    make), answered as "iso". `exact_label`: a FAT label kept in the letters given. `table` "mbr": a FAT volume inside a
    partition (fat_image)."""
    files = {str(k): (v.encode("utf-8") if isinstance(v, str) else bytes(v)) for k, v in files.items()}
    d = os.path.dirname(dest) or "."
    os.makedirs(d, exist_ok=True)
    if fmt == "iso9660":
        _write_whole(dest, d, iso_image(files, label, dirs))
        return dest, "iso"
    if fmt == "iso":
        name, tool = _iso_tool(which)
        if tool:
            src = tempfile.mkdtemp(dir=d, prefix=".day0-")
            try:
                for n, body in files.items():
                    if not n or "/" in n:
                        raise DiskError(f"bad file name for a config disk: {n!r}")
                    p = os.path.join(src, n)
                    with open(p, "wb") as f:
                        f.write(body)
                    os.utime(p, (1767225600, 1767225600))
                tmp = dest + ".part"
                argv = ([tool, "-as", "mkisofs"] if name == "xorriso" else [tool]) + \
                       ["-quiet", "-o", tmp, "-V", str(label or "cidata")[:32], "-J", "-r", "-input-charset", "utf-8", src]
                try:
                    r = run(argv, capture_output=True, text=True, timeout=60, env={**os.environ, "SOURCE_DATE_EPOCH": "1767225600"})
                    if r.returncode == 0 and os.path.exists(tmp):
                        os.replace(tmp, dest)
                        return dest, "iso"
                except subprocess.SubprocessError:           # it hangs: the FAT volume below, as when it fails
                    pass
                finally:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
            finally:
                shutil.rmtree(src, ignore_errors=True)
    _write_whole(dest, d, fat_image(files, label, exact_label, table if table == "mbr" else None))
    return dest, "vfat"


def _write_whole(dest, d, img):
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".day0-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(img)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- ISO 9660, written here (ECMA-119, and Joliet for the names as given)
# Two folder trees over the same file contents: the plain one (capital letters, digits and _, a name of up to 30
# letters: what `mkisofs -l -iso-level 2` writes, and what the old readers take) and the Joliet one (every name exactly
# as given: `day0-config`, `init-cfg.txt`). Linux and FreeBSD guests read the Joliet names; a guest that only knows the
# plain tree finds the same file under its plain name, which those systems show in small letters.
BLOCK = 2048
ISO_DATE = bytes([2026 - 1900, 1, 1, 0, 0, 0, 0])            # every entry dated 2026-01-01 00:00 UTC
ISO_LONG_DATE = b"2026010100000000\0"
ISO_NO_DATE = b"0" * 16 + b"\0"
D_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def _both16(n):
    return struct.pack("<H", n) + struct.pack(">H", n)


def _both32(n):
    return struct.pack("<I", n) + struct.pack(">I", n)


def _plain_name(name, is_dir, taken):
    """A name of the plain tree: capitals, digits and _ (anything else becomes _), one dot, `;1` after a file's."""
    clean = lambda s: "".join(c if c in D_CHARS else "_" for c in s.upper())
    if is_dir:
        base, ext = clean(name)[:31] or "_", ""
    else:
        stem, dot, ext = name.rpartition(".")
        if not dot:
            stem, ext = name, ""
        ext = clean(ext)[:8]
        base = clean(stem)[:30 - len(ext) - (1 if ext else 0)] or "_"
    for n in range(0, 1000):
        tail = f"_{n}" if n else ""
        stem = base[:len(base) - len(tail)] + tail if n else base
        cand = stem if is_dir else f"{stem}.{ext};1"
        if cand not in taken:
            taken.add(cand)
            return cand.encode("ascii")
    raise DiskError("too many files with the same start of their name")


def _tree(files, dirs):
    """{folder path: {"dirs": [names], "files": [(name, body)]}} from names with `/` in them; "" is the top folder."""
    tree = {"": {"dirs": [], "files": []}}

    def folder(path):
        if path not in tree:
            parent, _, name = path.rpartition("/")
            folder(parent)
            if any(n == name for n, _ in tree[parent]["files"]):
                raise DiskError(f"{path} is both a file and a folder on this config disk")
            tree[path] = {"dirs": [], "files": []}
            tree[parent]["dirs"].append(name)
        return tree[path]

    def parts(name):
        ps = [p for p in str(name).replace("\\", "/").split("/") if p != ""]
        if not ps or any(p in (".", "..") or len(p) > 64 or "\0" in p for p in ps):
            raise DiskError(f"bad file name for a config disk: {name!r}")
        return ps

    for name in sorted(files):
        ps = parts(name)
        d = folder("/".join(ps[:-1]))
        if ps[-1] in d["dirs"] or any(n == ps[-1] for n, _ in d["files"]):
            raise DiskError(f"{name} is given twice on this config disk")
        d["files"].append((ps[-1], files[name]))
    for name in sorted(dirs or ()):
        folder("/".join(parts(name)))
    return tree


def _dir_record(lba, size, is_dir, ident, su=b""):
    """One folder record; `su`: its system use area (Rock Ridge), after the name and its pad byte."""
    n = 33 + len(ident)
    n += n % 2
    su += b"\0" * (len(su) % 2)
    if n + len(su) > 255:                                     # a record's length is one byte (review of G step 3, item 4)
        raise DiskError("a name on this config disk is too long to be written: shorten it")
    return (bytes([n + len(su), 0]) + _both32(lba) + _both32(size) + ISO_DATE + bytes([2 if is_dir else 0, 0, 0]) + _both16(1)
            + bytes([len(ident)]) + ident).ljust(n, b"\0") + su


def _rock(is_dir, name=None, root=False):
    """The Rock Ridge entries of a record of the plain tree (RRIP 1.10, as `mkisofs -r` writes them): SP and ER on the top
    folder's own record, the mode (PX: files 0444, folders 0555, as -r gives), and the real name (NM) of a file or folder."""
    out = b"SP\x07\x01\xbe\xef\x00" if root else b""
    out += b"PX\x24\x01" + _both32(0o40555 if is_dir else 0o100444) + _both32(2 if is_dir else 1) + _both32(0) + _both32(0)
    if name is not None:
        raw = name.encode("utf-8")[:249]                      # NM's own length byte; the record's total is checked in _dir_record
        out += b"NM" + bytes([5 + len(raw), 1, 0]) + raw
    if root:
        out += b"ER\x12\x01\x0a\x00\x00\x01RRIP_1991A"
    return out


def _ident(record):
    return record[33:33 + record[32]]


def _fill(records):
    """Folder records packed into blocks: a record never crosses the end of a block."""
    out = bytearray()
    for r in records:
        if BLOCK - len(out) % BLOCK < len(r):
            out += b"\0" * (BLOCK - len(out) % BLOCK)
        out += r
    return bytes(out) + b"\0" * (-len(out) % BLOCK)


def iso_image(files, label, dirs=()):
    """The ISO 9660 image's bytes for {name: bytes} (a name may hold folders: conf/vswitch.xml) and the empty folders
    `dirs`. The same bytes for the same files; DiskError for a name that cannot be written."""
    files = {str(k): (v.encode("utf-8") if isinstance(v, str) else bytes(v)) for k, v in files.items()}
    tree = _tree(files, dirs)
    parent = lambda p: p.rpartition("/")[0]
    names = {}                                                                    # (tree kind, folder path) -> {name: identifier}
    for p in sorted(tree):
        taken = set()
        names["plain", p] = {n: _plain_name(n, True, taken) for n in sorted(tree[p]["dirs"])}
        names["plain", p].update({n: _plain_name(n, False, taken) for n, _ in tree[p]["files"]})
        names["joliet", p] = {n: n.encode("utf-16-be") for n in tree[p]["dirs"]}
        names["joliet", p].update({n: (n + ";1").encode("utf-16-be") for n, _ in tree[p]["files"]})

    def in_order(kind):
        """The path table's order (ECMA-119 6.9.1): level by level, by the parent's number, then by the name in this tree."""
        out, level = [""], [""]
        while level:
            level = [(p + "/" + n) if p else n for p in level for n in sorted(tree[p]["dirs"], key=names[kind, p].get)]
            out += level
        return out
    order = {k: in_order(k) for k in ("plain", "joliet")}                         # the top folder first
    number = {k: {p: i + 1 for i, p in enumerate(order[k])} for k in order}

    rr = lambda kind, *a, **k: _rock(*a, **k) if kind == "plain" else b""     # Rock Ridge in the plain tree only

    def records(kind, p, at, size_of):
        """The folder's records: itself, its parent, then its folders and files by name. `at`/`size_of`: where each is."""
        up = parent(p) if p else ""
        sub = lambda n: (p + "/" + n) if p else n
        rest = [_dir_record(at(kind, sub(n)), size_of(kind, sub(n)), True, names[kind, p][n], rr(kind, True, n)) for n in tree[p]["dirs"]]
        rest += [_dir_record(file_at.get((p, n), 0), len(body), False, names[kind, p][n], rr(kind, False, n)) for n, body in tree[p]["files"]]
        return [_dir_record(at(kind, p), size_of(kind, p), True, b"\0", rr(kind, True, root=not p)),
                _dir_record(at(kind, up), size_of(kind, up), True, b"\1", rr(kind, True))] + sorted(rest, key=_ident)

    file_at = {}

    def folder_size(kind, p):                                                     # known before any address is: sizes only
        return len(_fill(records(kind, p, lambda *a: 0, lambda *a: 0)))

    def table(kind, big, where):
        out = bytearray()
        for p in order[kind]:
            ident = b"\0" if p == "" else names[kind, parent(p)][p.rpartition("/")[2]]
            fmt = ">" if big else "<"
            out += bytes([len(ident), 0]) + struct.pack(fmt + "I", where[kind, p]) + struct.pack(fmt + "H", number[kind][parent(p)] if p else 1)
            out += ident + (b"\0" if len(ident) % 2 else b"")
        return bytes(out)

    # the layout: 16 empty blocks, the three volume descriptors, four path tables, both trees' folders, then the files
    table_len = {k: len(table(k, False, {(k, p): 0 for p in order[k]})) for k in ("plain", "joliet")}
    table_blocks = {k: -(-table_len[k] // BLOCK) for k in table_len}
    lba, where, table_at = 19, {}, {}
    for kind in ("plain", "joliet"):
        for big in (False, True):
            table_at[kind, big] = lba
            lba += table_blocks[kind]
    size = {}
    for kind in ("plain", "joliet"):
        for p in order[kind]:
            where[kind, p], size[kind, p] = lba, folder_size(kind, p)
            lba += size[kind, p] // BLOCK
    for p in order["plain"]:
        for n, body in tree[p]["files"]:
            file_at[p, n] = lba
            lba += max(1, -(-len(body) // BLOCK))
    total = lba

    def folder(kind, p):
        return _fill(records(kind, p, lambda k, q: where[k, q], lambda k, q: size[k, q]))

    def descriptor(kind):
        joliet = kind == "joliet"
        if joliet:                                               # text fields in UCS-2, filled with UCS-2 blanks
            text = lambda s, n: (s.encode("utf-16-be")[:n - n % 2] + b"\0 " * (n // 2))[:n - n % 2].ljust(n, b"\0")
        else:
            text = lambda s, n: s.encode("ascii", "replace")[:n].ljust(n, b" ")
        vol = str(label or "config")
        vol = vol[:16] if joliet else "".join(c if c in D_CHARS else "_" for c in vol.upper())[:32]
        d = bytearray(BLOCK)
        d[0:7] = bytes([2 if joliet else 1]) + b"CD001" + bytes([1])
        d[8:40] = text("", 32)                                   # system
        d[40:72] = text(vol, 32)
        d[80:88] = _both32(total)
        if joliet:
            d[88:91] = b"%/E"                                    # the names are UCS-2, level 3
        d[120:124], d[124:128], d[128:132] = _both16(1), _both16(1), _both16(BLOCK)
        d[132:140] = _both32(table_len[kind])
        d[140:144] = struct.pack("<I", table_at[kind, False])
        d[148:152] = struct.pack(">I", table_at[kind, True])
        d[156:190] = _dir_record(where[kind, ""], size[kind, ""], True, b"\0")
        d[190:318], d[318:446], d[446:574], d[574:702] = text("", 128), text("", 128), text("", 128), text("TWINAX LAB", 128)
        d[702:739], d[739:776], d[776:813] = text("", 37), text("", 37), text("", 37)
        d[813:830], d[830:847], d[847:864], d[864:881] = ISO_LONG_DATE, ISO_LONG_DATE, ISO_NO_DATE, ISO_NO_DATE
        d[881] = 1
        return bytes(d)

    img = bytearray(16 * BLOCK)
    img += descriptor("plain") + descriptor("joliet") + (b"\xffCD001\x01").ljust(BLOCK, b"\0")
    for kind in ("plain", "joliet"):
        for big in (False, True):
            img += table(kind, big, where).ljust(table_blocks[kind] * BLOCK, b"\0")
    for kind in ("plain", "joliet"):
        for p in order[kind]:
            img += folder(kind, p)
    for p in order["plain"]:
        for n, body in tree[p]["files"]:
            img += body + b"\0" * (max(1, -(-len(body) // BLOCK)) * BLOCK - len(body))
    if len(img) != total * BLOCK:
        raise DiskError("the config disk's layout does not add up")           # never a disk a guest would misread
    return bytes(img)

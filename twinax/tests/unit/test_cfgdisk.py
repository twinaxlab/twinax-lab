"""agent/cfgdisk.py: a config disk holds exactly the day-0 files, under their own long names and the disk's label, the
same bytes for the same files; read back here by a parser of the FAT layout (no tool needed), and by the machine's own
FAT checker when it has one."""
import os, shutil, struct, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import cfgdisk

FILES = {"user-data": b"#cloud-config\nhostname: web-1\n", "meta-data": b"instance-id: twinax-9858adcd-3\n", "big.txt": b"x" * 5000}


def parse(img):
    """{name: bytes} and the label of a FAT12 image, from its boot sector, FAT and root folder."""
    bps, spc, rsv, nfat, nroot = struct.unpack_from("<HBHBH", img, 11)
    fsz = struct.unpack_from("<H", img, 22)[0]
    label_bs = img[43:54]
    fat0 = rsv * bps
    root0 = fat0 + nfat * fsz * bps
    data0 = root0 + nroot * 32

    def nxt(c):
        off = fat0 + c * 3 // 2
        v = struct.unpack_from("<H", img, off)[0]
        return (v >> 4) if c & 1 else (v & 0xFFF)
    out, label, lfn = {}, None, []
    for i in range(nroot):
        e = img[root0 + 32 * i: root0 + 32 * (i + 1)]
        if e[0] == 0:
            break
        attr = e[11]
        if attr == 0x0F:
            chars = e[1:11] + e[14:26] + e[28:32]
            lfn.insert(0, chars.decode("utf-16-le").split("\x00")[0].replace("￿", ""))
            continue
        if attr & 0x08:
            label = e[0:11].decode().rstrip()
            continue
        name = "".join(lfn) if lfn else e[0:8].decode().rstrip() + ("." + e[8:11].decode().rstrip() if e[8:11].strip() else "")
        lfn = []
        first, size = struct.unpack_from("<H", e, 26)[0], struct.unpack_from("<I", e, 28)[0]
        body, c = b"", first
        while c and c < 0xFF8:
            body += img[data0 + (c - 2) * bps * spc: data0 + (c - 1) * bps * spc]
            c = nxt(c)
        out[name] = body[:size]
    return out, label, label_bs.decode().rstrip()


class Fat(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_the_image_holds_exactly_the_files_under_their_long_names_and_its_label(self):
        path, fmt = cfgdisk.build(FILES, "cidata", "vfat", os.path.join(self.d, "day0.img"))
        self.assertEqual(fmt, "vfat")
        img = open(path, "rb").read()
        self.assertEqual(len(img), cfgdisk.TOTAL * cfgdisk.SECTOR)
        files, label, label_bs = parse(img)
        self.assertEqual(files, FILES)
        self.assertEqual((label, label_bs), ("CIDATA", "CIDATA"))

    def test_the_same_files_give_the_same_bytes(self):
        a = cfgdisk.fat_image(FILES, "cidata")
        b = cfgdisk.fat_image(dict(reversed(list(FILES.items()))), "cidata")
        self.assertEqual(a, b)
        self.assertNotEqual(a, cfgdisk.fat_image({**FILES, "meta-data": b"other"}, "cidata"))

    def test_an_mbr_disk_holds_the_same_volume_in_one_fat12_partition(self):
        """table "mbr" (IOSv): partition 1, type 0x01, active, at PART_LBA; the volume inside says a fixed disk and its offset."""
        path, _ = cfgdisk.build(FILES, "config", "vfat", os.path.join(self.d, "day0.img"), table="mbr")
        img = open(path, "rb").read()
        self.assertEqual(img[510:512], b"\x55\xAA")
        boot, ptype, (lba, count) = img[446], img[450], struct.unpack_from("<II", img, 454)
        self.assertEqual((boot, ptype, lba), (0x80, 0x01, cfgdisk.PART_LBA))
        self.assertEqual(len(img), (lba + count) * cfgdisk.SECTOR)
        self.assertGreaterEqual(count, cfgdisk.TOTAL)
        vol = img[lba * cfgdisk.SECTOR:]
        self.assertEqual((vol[21], struct.unpack_from("<I", vol, 28)[0]), (0xF8, cfgdisk.PART_LBA))
        self.assertEqual(parse(vol)[0], FILES)
        self.assertEqual(img, cfgdisk._mbr(struct.unpack_from("<I", vol, 39)[0]) + vol)        # deterministic: the id is the volume's
        # as IOS finds the volume (vIOS 15.9, read back from a disk it formatted itself, 12-20): a track is as long as the last
        # sector of the partition's end says, and the volume starts one track in, whatever the table's start says
        self.assertEqual(img[(img[452] & 63) * cfgdisk.SECTOR:][:11], b"\xEB\x3C\x90TWINAX  ")
        self.assertEqual(cfgdisk.fat_image(FILES, "config")[21], 0xF0)                       # without a table: the floppy as before

    @unittest.skipUnless(shutil.which("mdir"), "no mtools on this machine")
    def test_mtools_reads_the_partitioned_disk(self):
        path, _ = cfgdisk.build(FILES, "config", "vfat", os.path.join(self.d, "day0.img"), table="mbr")
        r = subprocess.run(["mdir", "-i", f"{path}@@{cfgdisk.PART_LBA}S", "::"], capture_output=True, text=True,
                           env={**os.environ, "MTOOLS_SKIP_CHECK": "1"})
        for n in FILES:
            self.assertIn(n, r.stdout, r.stderr)

    def test_too_much_for_a_config_disk_is_refused(self):
        with self.assertRaises(cfgdisk.DiskError):
            cfgdisk.fat_image({"a": b"x" * (cfgdisk.CLUSTERS * cfgdisk.SECTOR + 1)}, "cidata")
        with self.assertRaises(cfgdisk.DiskError):
            cfgdisk.fat_image({"../a": b"x"}, "cidata")

    def test_short_names_never_collide(self):
        files = {f"startup-config-{i}": str(i).encode() for i in range(12)}
        self.assertEqual(parse(cfgdisk.fat_image(files, "cfg"))[0], files)

    @unittest.skipUnless(shutil.which("fsck.fat"), "no FAT checker on this machine")
    def test_the_machines_own_fat_checker_finds_nothing_wrong(self):
        path, _ = cfgdisk.build(FILES, "cidata", "vfat", os.path.join(self.d, "day0.img"))
        r = subprocess.run(["fsck.fat", "-n", path], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    @unittest.skipUnless(shutil.which("mdir"), "no mtools on this machine")
    def test_mtools_reads_the_long_names(self):
        path, _ = cfgdisk.build(FILES, "cidata", "vfat", os.path.join(self.d, "day0.img"))
        r = subprocess.run(["mdir", "-i", path, "::"], capture_output=True, text=True, env={**os.environ, "MTOOLS_SKIP_CHECK": "1"})
        for n in FILES:
            self.assertIn(n, r.stdout)
        self.assertIn("CIDATA", r.stdout)


class Iso(unittest.TestCase):
    def test_iso_through_the_machines_tool_else_fat(self):
        d = tempfile.mkdtemp()
        try:
            seen = []

            def run(argv, **kw):
                seen.append(argv)
                open(argv[argv.index("-o") + 1], "wb").write(b"ISO")
                return type("R", (), {"returncode": 0})()
            path, fmt = cfgdisk.build(FILES, "cidata", "iso", os.path.join(d, "a.iso"), run=run, which=lambda n: "/usr/bin/genisoimage" if n == "genisoimage" else None)
            self.assertEqual(fmt, "iso")
            self.assertIn("-V", seen[0]); self.assertIn("-J", seen[0]); self.assertIn("-r", seen[0])
            path, fmt = cfgdisk.build(FILES, "cidata", "iso", os.path.join(d, "b.iso"), which=lambda n: None)
            self.assertEqual(fmt, "vfat")                                   # no tool: the FAT image, which every reader takes
            self.assertEqual(parse(open(path, "rb").read())[0], FILES)
            self.assertEqual(sorted(os.listdir(d)), ["a.iso", "b.iso"])     # no temporary file left
        finally:
            shutil.rmtree(d, ignore_errors=True)

    @unittest.skipUnless(shutil.which("genisoimage") or shutil.which("xorriso"), "no ISO tool on this machine")
    def test_a_real_iso_has_the_label(self):
        d = tempfile.mkdtemp()
        try:
            path, fmt = cfgdisk.build(FILES, "cidata", "iso", os.path.join(d, "a.iso"))
            self.assertEqual(fmt, "iso")
            img = open(path, "rb").read()
            self.assertEqual(img[0x8001:0x8006], b"CD001")
            self.assertEqual(img[0x8028:0x8028 + 6], b"cidata")
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

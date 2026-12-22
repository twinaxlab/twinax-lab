"""agent/qcow2.py: a device's copy-on-write disk made and read without a qemu-img process (6 to 24 ms of every start).
Checked against qemu-img itself where it is installed: same layout, a clean `qemu-img check`, reads fall through to the
backing file and writes stay in the overlay."""
import json, os, shutil, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # as test_launcher: never the real twinax QEMU installed on this machine
import qcow2      # noqa: E402
import launcher   # noqa: E402

QI = shutil.which("qemu-img")


def sh(*c):
    return subprocess.run(list(c), capture_output=True, text=True)


@unittest.skipUnless(QI and shutil.which("qemu-io"), "qemu-img and qemu-io are not installed here")
class AgainstQemuImg(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.base = os.path.join(self.d, "base.qcow2")
        sh(QI, "create", "-q", "-f", "qcow2", self.base, "3G")

    def test_the_overlay_is_what_qemu_img_makes(self):
        mine, theirs = os.path.join(self.d, "mine.qcow2"), os.path.join(self.d, "theirs.qcow2")
        qcow2.create_overlay(mine, self.base, "qcow2", qcow2.size_of(self.base, "qcow2"))
        sh(QI, "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", self.base, theirs)
        self.assertEqual(sh(QI, "check", mine).returncode, 0)
        a, b = json.loads(sh(QI, "info", "--output=json", mine).stdout), json.loads(sh(QI, "info", "--output=json", theirs).stdout)
        for k in ("format", "virtual-size", "cluster-size", "backing-filename", "backing-filename-format"):
            self.assertEqual(a.get(k), b.get(k), k)
        with open(mine, "rb") as f, open(theirs, "rb") as g:      # refcounts and L1 byte for byte (cluster 0 only differs by
            self.assertEqual(f.read()[qcow2.CLUSTER:], g.read()[qcow2.CLUSTER:])   # qemu-img's optional feature-name table)

    def test_reads_fall_through_and_writes_stay(self):
        sh("qemu-io", "-f", "qcow2", "-c", "write -P 0x5a 0 64k", self.base)
        mine = os.path.join(self.d, "mine.qcow2")
        qcow2.create_overlay(mine, self.base, "qcow2", qcow2.size_of(self.base, "qcow2"))
        self.assertEqual(sh("qemu-io", "-c", "write -P 0xab 1M 128k", mine).returncode, 0)
        r = sh("qemu-io", "-c", "read -P 0x5a 0 64k", "-c", "read -P 0xab 1M 128k", "-c", "read -P 0 2G 64k", mine)
        self.assertNotIn("Pattern verification failed", r.stdout + r.stderr)
        self.assertEqual(sh(QI, "check", mine).returncode, 0)
        self.assertEqual(sh("qemu-io", "-f", "qcow2", "-c", "read -P 0 1M 128k", self.base).stdout.count("Pattern verification failed"), 0)

    def test_the_header_is_read_as_qemu_img_reads_it(self):
        ov = os.path.join(self.d, "ov.qcow2")
        sh(QI, "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", self.base, ov)
        self.assertEqual(qcow2.info(ov), {"format": "qcow2", "size": 3 << 30, "backing": self.base, "backing_format": "qcow2"})
        self.assertEqual(qcow2.info(self.base)["backing"], None)


class Header(unittest.TestCase):
    def test_a_write_that_fails_leaves_nothing_under_either_name(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "virtioa.qcow2")
        real = os.fsync
        def boom(fd):
            raise OSError(28, "No space left on device")
        os.fsync = boom
        try:
            with self.assertRaises(OSError):
                qcow2.create_overlay(path, "/base.qcow2", "qcow2", 1 << 30)
        finally:
            os.fsync = real
        self.assertEqual(os.listdir(d), [])

    def test_the_overlay_is_on_the_disk_before_it_has_its_name(self):
        d, order = tempfile.mkdtemp(), []
        real_sync, real_replace = os.fsync, os.replace
        os.fsync = lambda fd: (order.append("fsync"), real_sync(fd))[1]
        os.replace = lambda a, b: (order.append("rename"), real_replace(a, b))[1]
        try:
            qcow2.create_overlay(os.path.join(d, "o.qcow2"), "/base.qcow2", "qcow2", 1 << 30)
        finally:
            os.fsync, os.replace = real_sync, real_replace
        self.assertEqual(order[:2], ["fsync", "rename"])                       # (the durable rename syncs again after)

    def test_a_raw_base_of_an_odd_size_is_left_to_qemu_img(self):
        d = tempfile.mkdtemp()
        odd = os.path.join(d, "odd.img")
        open(odd, "wb").write(b"\0" * 1000)
        self.assertIsNone(qcow2.size_of(odd, "raw"))

    def launcher_here(self, d):
        cmds = []
        L = launcher.Launcher(d, None, run=lambda c: (cmds.append(list(c)), (1, "qemu-img: Could not open"))[1], port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        L.native_disk = True
        return L, cmds

    def test_an_unreadable_disk_that_may_hold_guest_data_fails_the_start_and_is_left_alone(self):
        d = tempfile.mkdtemp()
        base = os.path.join(d, "base.qcow2")
        qcow2.create_overlay(base, "/nonexistent-base", "raw", 1 << 30)
        wd = os.path.join(d, "wd"); os.makedirs(wd)
        disk = os.path.join(wd, "virtioa.qcow2")
        data = os.urandom(1 << 20)                                   # 1 MiB that is no qcow2 (a damaged header over guest data)
        open(disk, "wb").write(data)
        L, cmds = self.launcher_here(d)
        with self.assertRaises(launcher.LaunchError) as e:
            L._overlay(wd, "virtioa.qcow2", base)
        self.assertIn("cannot be read as a qcow2 disk: left as it is", str(e.exception))
        self.assertEqual(open(disk, "rb").read(), data)              # untouched: never replaced by an empty disk to be synced
        self.assertEqual(sorted(os.listdir(wd)), ["virtioa.qcow2"])  # no .unreadable-*, no new overlay

    def test_a_qcow2_without_a_backing_file_is_used_as_it_is(self):
        d = tempfile.mkdtemp()
        base = os.path.join(d, "base.qcow2")
        qcow2.create_overlay(base, "/nonexistent-base", "raw", 1 << 30)
        wd = os.path.join(d, "wd"); os.makedirs(wd)
        disk = os.path.join(wd, "virtioa.qcow2")
        shutil.copy(base, disk)
        with open(disk, "r+b") as f:                                 # backing offset and size 0: a qcow2 of its own
            f.seek(8); f.write(b"\0" * 12)
        before = open(disk, "rb").read()
        self.assertIsNone(qcow2.info(disk)["backing"])
        L, cmds = self.launcher_here(d)
        self.assertEqual(L._overlay(wd, "virtioa.qcow2", base), disk)
        self.assertEqual(open(disk, "rb").read(), before)
        self.assertEqual(sorted(os.listdir(wd)), ["virtioa.qcow2"])

    def test_a_disk_that_is_no_overlay_of_its_image_is_made_again_and_kept_aside(self):
        d = tempfile.mkdtemp()
        base = os.path.join(d, "base.qcow2")
        qcow2.create_overlay(base, "/nonexistent-base", "raw", 1 << 30)
        wd = os.path.join(d, "wd"); os.makedirs(wd)
        open(os.path.join(wd, "virtioa.qcow2"), "wb").write(b"QFI")        # a write cut short: 3 bytes, no room for guest data
        cmds = []
        L = launcher.Launcher(d, None, run=lambda c: (cmds.append(list(c)), (1, "qemu-img: Could not open"))[1], port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        L.native_disk = True
        path = L._overlay(wd, "virtioa.qcow2", base)
        self.assertEqual(qcow2.info(path)["backing"], base)
        self.assertEqual(len([f for f in os.listdir(wd) if ".unreadable-" in f]), 1)       # never deleted

    def test_what_is_not_qcow2_is_not_read_here(self):
        d = tempfile.mkdtemp()
        raw = os.path.join(d, "disk.img")
        open(raw, "wb").write(b"\0" * 4096)
        self.assertIsNone(qcow2.info(raw))
        self.assertIsNone(qcow2.info(os.path.join(d, "missing")))
        self.assertEqual(qcow2.size_of(raw, "raw"), 4096)
        self.assertIsNone(qcow2.size_of(raw, "vmdk"))

    def test_the_launcher_makes_and_reads_disks_without_qemu_img(self):
        d = tempfile.mkdtemp()
        base = os.path.join(d, "base.qcow2")
        qcow2.create_overlay(base, "/nonexistent-base", "raw", 1 << 30)       # any qcow2 will do as a base here
        cmds = []
        L = launcher.Launcher(d, None, run=lambda c: (cmds.append(list(c)), (0, "{}"))[1], port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        L.native_disk = True
        wd = os.path.join(d, "wd"); os.makedirs(wd)
        path = L._overlay(wd, "virtioa.qcow2", base)                           # first start: made here
        self.assertEqual(qcow2.info(path)["backing"], base)
        L._overlay(wd, "virtioa.qcow2", base)                                  # every later start: its header read here
        self.assertEqual([c for c in cmds if "qemu-img" in c[0]], [])

    def test_a_disk_whose_header_names_a_host_file_is_never_opened(self):
        """Duet's round 3, D-N1: a guest that could write its overlay's header named /etc/shadow as its backing file, and
        the next start gave it to the guest. An image's file, here or of an older install, and a file of its own still go."""
        d = os.path.realpath(tempfile.mkdtemp())
        base = os.path.join(d, "images", "qemu", "vios-1", "virtioa.qcow2")
        old = os.path.join(d, "addons", "qemu", "vios-1", "virtioa.qcow2")
        for f in (base, old):
            os.makedirs(os.path.dirname(f))
            qcow2.create_overlay(f, "/nonexistent-base", "raw", 1 << 30)
        os.symlink("/etc/passwd", os.path.join(os.path.dirname(old), "link.qcow2"))
        wd = os.path.join(d, "wd"); os.makedirs(wd)
        disk, (L, _) = os.path.join(wd, "virtioa.qcow2"), self.launcher_here(d)
        for backing in (base, old, "own.qcow2"):
            qcow2.create_overlay(disk, backing, "qcow2", 1 << 30)
            self.assertEqual(L._overlay(wd, "virtioa.qcow2", base), disk)
        for backing in ("/etc/shadow", "../../../../../../etc/shadow", "nbd:10.0.0.1:10809", 'json:{"driver":"raw"}', os.path.join(os.path.dirname(old), "link.qcow2")):
            qcow2.create_overlay(disk, backing, "raw", 1 << 30)
            with self.assertRaises(launcher.LaunchError, msg=backing):
                L._overlay(wd, "virtioa.qcow2", base)
        qcow2.create_overlay(disk, base, "qcow2", 1 << 30)
        with open(disk, "r+b") as f:                                          # the external data file bit (incompatible features)
            f.seek(79); f.write(b"\x04")
        with self.assertRaises(launcher.LaunchError):
            L._overlay(wd, "virtioa.qcow2", base)


if __name__ == "__main__":
    unittest.main()

"""Move to twinax, the shared reader parts (L7, 2026-12-05): a Source never writes (a writable handle is refused and a
scan leaves every file's bytes and mtime as they were), qcow2 headers give the base image and the snapshots, a
mysqldump gives its rows, and links inside a mounted disk stay inside that disk."""
import hashlib, os, shutil, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from movein import common
from movein.common import Source

FIX = os.path.join(os.path.dirname(__file__), "..", "movein-fixtures")


def fingerprint(root):
    """Every path under root with its mtime and content hash (folders: their mtime and entries)."""
    out = {}
    for here, dirs, files in os.walk(root):
        st = os.lstat(here)
        out[here] = ("dir", st.st_mtime_ns, tuple(sorted(dirs + files)))
        for f in files:
            p = os.path.join(here, f)
            st = os.lstat(p)
            with open(p, "rb") as fh:
                out[p] = ("file", st.st_mtime_ns, st.st_mode, hashlib.sha256(fh.read()).hexdigest())
    return out


class ReadOnly(unittest.TestCase):
    def test_writable_handles_are_refused(self):
        src = Source(os.path.join(FIX, "eve"))
        for mode in ("w", "wb", "a", "r+", "rb+", "x"):
            with self.assertRaises(PermissionError, msg=mode):
                src.open("/etc/hostname", mode)
        with src.open("/etc/hostname", "r") as f:
            self.assertEqual(f.read().strip(), "eve-ng")

    def test_every_scan_leaves_the_source_unchanged(self):
        for name in ("eve", "pnetlab", "gns3"):
            root = os.path.join(FIX, name)
            before = fingerprint(root)
            plan = common.scan(root)
            self.assertEqual(plan.platform, name)
            self.assertEqual(fingerprint(root), before, name)

    def test_absolute_links_resolve_inside_the_disk(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        os.makedirs(os.path.join(d, "opt/qemu-2.12/bin"))
        with open(os.path.join(d, "opt/qemu-2.12/bin/q"), "w") as f:
            f.write("inside")
        os.symlink("/opt/qemu-2.12", os.path.join(d, "opt/qemu"))       # absolute: the disk's own /opt, never this host's
        os.symlink("/etc/passwd", os.path.join(d, "escape"))
        src = Source(d)
        self.assertEqual(src.read_text("/opt/qemu/bin/q"), "inside")
        self.assertFalse(src.exists("/escape"))                           # /etc/passwd of the disk, which it does not have
        self.assertTrue(src.host("/../../etc/passwd").startswith(os.path.realpath(d)))


class Formats(unittest.TestCase):
    def test_qcow2_overlay_names_its_base_and_snapshots(self):
        src = Source(os.path.join(FIX, "eve"))
        q = common.qcow2_info(src, "/opt/unetlab/tmp/0/8f2c1d4e-1111-4a5b-9c0d-0123456789ab/1/virtioa.qcow2")
        self.assertEqual(q["backing"], "/opt/unetlab/addons/qemu/vios-15.6/virtioa.qcow2")
        self.assertEqual(q["backing_format"], "qcow2")
        self.assertEqual([s["name"] for s in q["snapshots"]], ["before-ospf"])
        self.assertEqual(q["virtual_size"], 1 << 20)
        base = common.qcow2_info(src, "/opt/unetlab/addons/qemu/vios-15.6/virtioa.qcow2")
        self.assertIsNone(base["backing"])
        self.assertIsNone(common.qcow2_info(src, "/etc/hostname"))
        self.assertEqual(q["snapshots_declared"], 1)                       # all it declares could be read
        import shutil, struct, tempfile                                       # Codex part 3, E26: one that declares more
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        cut = os.path.join(d, "cut.qcow2")
        shutil.copy(os.path.join(FIX, "eve", "opt/unetlab/tmp/0/8f2c1d4e-1111-4a5b-9c0d-0123456789ab/1/virtioa.qcow2"), cut)
        with open(cut, "r+b") as f:
            f.seek(60)
            f.write(struct.pack(">I", 3))                                     # nb_snapshots: 3, one written
        q2 = common.qcow2_info(Source(d), "/cut.qcow2")
        self.assertEqual((q2["snapshots_declared"], len(q2["snapshots"])), (3, 1))

    def test_mysqldump_rows_with_quotes_and_nulls(self):
        t = common.sql_tables(Source(os.path.join(FIX, "eve")).read_text("/root/eve_ng_db.sql"))
        users = {r["username"]: r for r in t["users"]["rows"]}
        self.assertEqual(users["bob"]["email"], "b'o@example.com")
        self.assertEqual(users["bob"]["name"], "Bob O'Neil")
        self.assertIsNone(users["bob"]["cookie"])
        self.assertEqual(users["bob"]["expiration"], 1767225600)
        self.assertEqual([r["id"] for r in t["pods"]["rows"]], [0, 1])

    def test_mysqldump_with_column_names_in_insert(self):
        t = common.sql_tables("INSERT INTO `pods` (`id`,`username`) VALUES (3,'x'),(4,'y;z');\n")
        self.assertEqual(t["pods"]["rows"], [{"id": 3, "username": "x"}, {"id": 4, "username": "y;z"}])

    def test_hash_kinds(self):
        self.assertEqual(common.hash_kind("a" * 64), "sha256-unsalted")
        self.assertEqual(common.hash_kind("$2b$12$x"), "bcrypt")
        self.assertEqual(common.hash_kind(""), "none")

    def test_ifupdown_bridges(self):
        nets = common.ifupdown(Source(os.path.join(FIX, "eve")).read_text("/etc/network/interfaces"))
        self.assertEqual(nets["pnet0"]["options"]["bridge_ports"], "eth0")
        self.assertEqual(nets["pnet0"]["options"]["address"], "192.168.10.222")
        self.assertTrue(nets["pnet1"]["auto"])

    def test_unknown_source_is_an_error_not_an_empty_plan(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with self.assertRaises(ValueError):
            common.scan(d)

    def test_quick_scan_lists_sizes_without_hashes(self):
        plan = common.scan(os.path.join(FIX, "eve"), hashes=False)
        lab = [i for i in plan.labs if i.kind == "lab"][0]
        self.assertIsNone(lab.sha256)
        self.assertGreater(lab.size, 0)

    def test_secrets_are_not_in_the_plain_view(self):
        d = common.scan(os.path.join(FIX, "eve")).to_dict()
        text = repr(d)
        self.assertNotIn("cookie-a", text)
        self.assertNotIn(hashlib.sha256(b"eve").hexdigest(), text)
        full = repr(common.scan(os.path.join(FIX, "eve")).to_dict(secrets=True))
        self.assertIn(hashlib.sha256(b"eve").hexdigest(), full)


class WithoutPyYaml(unittest.TestCase):
    def test_netplan_is_read_by_twinax_s_own_reader(self):
        """Final audit E-24: no package brings PyYAML; the bridges of the old server were left out without a word."""
        from unittest.mock import patch
        with patch.dict(sys.modules, {"yaml": None}):
            d = common.load_yaml("network:\n  bridges:\n    pnet0:\n      interfaces: [eth0]\n      dhcp4: no\n")
            self.assertIsNone(common.load_yaml("a: [1"))
        b = d["network"]["bridges"]["pnet0"]
        self.assertEqual((b["interfaces"], common.yes(b["dhcp4"]), common.yes(True), common.yes(None)), (["eth0"], False, True, False))


if __name__ == "__main__":
    unittest.main()


class UnreadableFolders(unittest.TestCase):
    def test_a_folder_that_cannot_be_listed_is_named_never_read_as_empty(self):
        """Audit 12-08, M81: a folder the scan could not read counted as empty: the labs under it were missing from the
        list and from the list of exceptions."""
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "labs", "ok"))
            os.makedirs(os.path.join(d, "labs", "closed"))
            src = common.Source(d)
            real = os.scandir

            def scandir(p):
                if str(p).endswith("closed"):
                    raise PermissionError(13, "Permission denied", str(p))
                return real(p)
            from unittest import mock
            with mock.patch.object(os, "scandir", scandir):
                self.assertEqual(src.walk("/labs"), [])
            self.assertEqual(src.unread, {"/labs/closed": "Permission denied"})
            with mock.patch.object(os, "listdir", mock.Mock(side_effect=PermissionError(13, "Permission denied"))):
                self.assertEqual(src.listdir("/labs/ok"), [])
            self.assertIn("/labs/ok", src.unread)
            self.assertEqual(src.listdir("/labs/not-there"), [])               # not there: nothing to say
            self.assertNotIn("/labs/not-there", src.unread)


class Order(unittest.TestCase):
    def test_names_in_release_order_and_never_an_error(self):
        """The importers' newest image (review 12-22, second reader 12-23): 15.10 after 15.9; a "²" never raises."""
        got = sorted(["vios-15.10", "x-1²", "vios-15.9", "L2-ADVENTERPRISEK9-M-15.6-20190611.bin", ""], key=common.natural_key)
        self.assertEqual(got.index("vios-15.9") + 1, got.index("vios-15.10"))

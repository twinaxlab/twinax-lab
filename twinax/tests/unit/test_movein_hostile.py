"""Move to twinax, hostile sources (L7b review fixes, 2026-12-05): a damaged or hostile file never aborts or hangs a scan,
a pipe or a device is never read, no secret (nor a hash of one) shows in the public Plan, and folder links and a writable
source are named. The source is hostile input: anything that could block or spin runs in its own interpreter with a
timeout, so a failing test never leaves a reader behind."""
import hashlib, json, os, re, shutil, sqlite3, struct, subprocess, sys, tempfile, tracemalloc, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from movein import common, eve, gns3
from movein.common import Source

TWINAX = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
FIX = os.path.join(TWINAX, "tests", "movein-fixtures")
LAB1 = "/home/alice/GNS3/projects/lab1"


def copy(test, name):
    d = tempfile.mkdtemp(prefix="movein-l7b-")
    test.addCleanup(shutil.rmtree, d, True)
    root = os.path.join(d, name)
    shutil.copytree(os.path.join(FIX, name), root, symlinks=True)
    return root


def put(root, path, data):
    full = os.path.join(root, path.lstrip("/"))
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb" if isinstance(data, bytes) else "w") as f:
        f.write(data)
    return full


def swap(root, path, old, new):
    """Replace a value by another of the same length (sizes in the Plan stay the same)."""
    full = os.path.join(root, path.lstrip("/"))
    with open(full) as f:
        text = f.read()
    assert old in text and len(old) == len(new), (path, old)
    with open(full, "w") as f:
        f.write(text.replace(old, new))


def isolated(test, code, *args, timeout=20):
    """Run `code` in its own interpreter (memory capped): a hang is killed at the timeout, so no reader stays blocked on
    a pipe or spinning on a device after the test."""
    pre = ("import sys, resource; sys.path.insert(0, sys.argv[1]); "
           "resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30)); ")
    try:
        r = subprocess.run([sys.executable, "-I", "-c", pre + code, TWINAX, *args], capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        test.fail(f"hung for {timeout} s")
    test.assertEqual(r.returncode, 0, r.stderr[-3000:])
    return r.stdout


# ------------------------------------------------------------------ 1. damaged files never abort or hang
class Dumps(unittest.TestCase):
    def test_a_truncated_dump_never_raises_and_keeps_whole_rows(self):
        stmt = "INSERT INTO `users` VALUES ('a','x\\'y',1,NULL),('b','z''q',2,3);\n"
        for k in range(len(stmt) + 1):
            rows = (common.sql_tables(stmt[:k]).get("users") or {}).get("rows", [])
            self.assertTrue(all(len(r) == 4 for r in rows), (k, rows))
        self.assertEqual(len(common.sql_tables(stmt)["users"]["rows"]), 2)
        self.assertTrue(common.sql_tables(stmt[:-12])["users"]["truncated"])

    def test_pathological_dumps_are_read_in_linear_time(self):
        out = isolated(self, "import time; from movein import common\n"
                             "for text in ('INSERT INTO a' + ' ' * 60000 + 'x', 'INSERT INTO a (' * 20000,"
                             " 'INSERT INTO a (' + 'x ' * 200000, 'CREATE TABLE a (\\n' * 20000,"
                             " 'INSERT INTO a VALUES (' + '(' * 20000):\n"
                             "    t = time.monotonic(); common.sql_tables(text); print(round(time.monotonic() - t, 3))")
        self.assertTrue(all(float(x) < 1.0 for x in out.split()), out)          # each takes milliseconds

    def test_a_password_column_that_is_a_number(self):
        self.assertEqual(common.hash_kind(12345), "unknown")


def qcow(path, b_off=0, b_len=0, nb_snap=0, snap_off=0, tail=b""):
    """A qcow2 v3 header (QEMU's published layout) with chosen offsets and lengths, then `tail` at byte 104."""
    head = (common.QCOW_MAGIC + struct.pack(">IQI", 3, b_off, b_len) + struct.pack(">IQ", 9, 1 << 20) +
            struct.pack(">IIQQI", 0, 0, 0, 0, 0) + struct.pack(">IQ", nb_snap, snap_off) +
            struct.pack(">QQQII", 0, 0, 0, 4, 104))
    assert len(head) == 104
    with open(path, "wb") as f:
        f.write(head + tail)


class Qcow2(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="movein-l7b-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.src = Source(self.d)

    def test_offsets_beyond_the_file_or_2_63_are_ignored(self):
        qcow(os.path.join(self.d, "a.qcow2"), b_off=(1 << 64) - 1, b_len=10, nb_snap=1, snap_off=(1 << 64) - 8)
        q = common.qcow2_info(self.src, "/a.qcow2")
        self.assertEqual((q["backing"], q["snapshots"]), (None, []))

    def test_huge_lengths_are_skipped_never_allocated(self):
        ext = struct.pack(">II", 0x12345678, 0xFFFFFFF0) + b"x" * 64
        qcow(os.path.join(self.d, "b.qcow2"), tail=ext)
        snap = struct.pack(">QIHHIIQII", 0, 0, 2, 2, 0, 0, 0, 0, 0xFFFFFFF0)
        qcow(os.path.join(self.d, "c.qcow2"), nb_snap=1, snap_off=104, tail=snap + b"x" * 64)
        tracemalloc.start()
        try:
            for name in ("/b.qcow2", "/c.qcow2"):
                self.assertEqual(common.qcow2_info(self.src, name)["format"], "qcow2")
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 4 << 20)

    def test_a_skipped_extension_still_finds_the_base_format(self):
        ext = struct.pack(">II", 0x12345678, 5) + b"abcde\0\0\0" + struct.pack(">II", common.EXT_BACKING_FMT, 5) + \
            b"qcow2\0\0\0" + b"\0" * 8
        qcow(os.path.join(self.d, "d.qcow2"), tail=ext)
        self.assertEqual(common.qcow2_info(self.src, "/d.qcow2")["backing_format"], "qcow2")


class Ids(unittest.TestCase):
    def test_a_lab_with_ids_that_are_not_numbers_is_read(self):
        root = copy(self, "eve")
        put(root, "/opt/unetlab/labs/odd.unl",
            '<?xml version="1.0"?><lab name="odd" id="9f000000-0000-4000-8000-000000000001" version="1"><topology>'
            '<nodes><node id="x1" name="R" type="qemu" image="vios-15.6" console="telnet"/></nodes><networks>'
            '<network id="n" type="pnet3" name="c"/></networks></topology><objects><configs>'
            '<config id="zz">aGk=</config></configs></objects></lab>')
        plan = common.scan(root)
        lab = [i for i in plan.labs if i.path == "/opt/unetlab/labs/odd.unl"][0]
        self.assertEqual((lab.kind, lab.info["nodes"], lab.info["configs"]), ("lab", 1, 1))
        self.assertTrue(any(c.info.get("lab") == lab.path for c in plan.configs))

    def test_a_run_folder_named_with_other_digits(self):
        root = copy(self, "eve")
        put(root, "/opt/unetlab/tmp/²/x/³/nvram_00001", b"nv")         # "²".isdigit() is True, int("²") fails
        plan = common.scan(root)
        self.assertTrue(plan.labs)
        self.assertIn("/opt/unetlab/tmp/²/x/³/nvram_00001", {u["path"] for u in plan.unknown})


class Gns3Shapes(unittest.TestCase):
    def test_controller_settings_of_the_wrong_shape(self):
        root = copy(self, "gns3")
        conf = "/home/alice/.config/GNS3/2.2/gns3_controller.conf"
        put(root, conf, "[1, 2]")
        self.assertEqual(common.scan(root).platform, "gns3")
        put(root, conf, json.dumps({"computes": [1, "x", {"name": "ok", "password": "p"}], "templates": ["t", 2],
                                    "gns3vm": "on", "iou_license": "x"}))
        plan = common.scan(root)
        self.assertIn("ok", {i.name for i in plan.remote_computes})

    def test_desktop_settings_of_the_wrong_shape(self):
        root = copy(self, "gns3")
        put(root, "/home/alice/.config/GNS3/2.2/gns3_gui.conf", json.dumps({"Servers": {"remote_servers": [1, "x"]},
                                                                             "Qemu": {"vms": "nope"}}))
        self.assertTrue(common.scan(root).labs)
        put(root, "/home/alice/.config/GNS3/2.2/gns3_gui.conf", "[]")
        self.assertTrue(common.scan(root).labs)

    def test_a_project_of_the_wrong_shape(self):
        root = copy(self, "gns3")
        put(root, f"{LAB1}/lab1.gns3", json.dumps({
            "type": "topology", "name": ["x"], "variables": "v", "topology": {
                "nodes": [1, "x", None, {"node_id": ["l"], "node_type": ["q"], "properties": [1], "console_type": {},
                                         "name": {"a": 1}},
                          {"node_id": "n2", "node_type": "cloud", "properties": {"ports_mapping": [1, {"name": 2}]}},
                          {"node_id": "n3", "node_type": "ethernet_switch", "properties": {"ports_mapping": "no"}}],
                "links": 5, "drawings": None}}))
        plan = common.scan(root)
        self.assertIn(f"{LAB1}/lab1.gns3", {i.path for i in plan.labs if i.kind == "project"})
        put(root, f"{LAB1}/lab1.gns3", json.dumps({"type": "topology", "topology": [1, 2]}))
        self.assertIn(f"{LAB1}/lab1.gns3", {i.path for i in common.scan(root).labs})

    def test_devices_with_and_without_a_compute(self):
        root = copy(self, "gns3")
        put(root, f"{LAB1}/lab1.gns3", json.dumps({"type": "topology", "name": "lab1", "topology": {"nodes": [
            {"node_id": "a", "node_type": "vpcs", "compute_id": "local"}, {"node_id": "b", "node_type": "vpcs"}]}}))
        p = [i for i in common.scan(root).labs if i.kind == "project"][0]
        self.assertEqual(len(p.info["computes"]), 2)


class Paths(unittest.TestCase):
    def test_link_loops_answer_false(self):
        d = tempfile.mkdtemp(prefix="movein-l7b-")
        self.addCleanup(shutil.rmtree, d, True)
        os.symlink("b", os.path.join(d, "a"))
        os.symlink("a", os.path.join(d, "b"))
        src = Source(d)
        for q in (src.exists, src.isdir, src.isfile, src.islink):
            self.assertFalse(q("/a/x"), q.__name__)
        self.assertFalse(src.exists("/a"))
        self.assertEqual(src.walk("/a"), [])


class Guards(unittest.TestCase):
    def test_a_section_that_breaks_is_named_and_the_rest_runs(self):
        with mock.patch.object(eve.EveReader, "images", side_effect=RuntimeError("hunter2-in-the-message")):
            plan = common.scan(os.path.join(FIX, "eve"))
        self.assertTrue(any("images" in w for w in plan.warnings), plan.warnings)
        self.assertFalse(any("hunter2" in w for w in plan.warnings))       # an error's text may quote the file
        self.assertTrue(plan.accounts and plan.definitions and plan.hostnet and plan.owner_files)

    def test_a_gns3_section_that_breaks(self):
        with mock.patch.object(gns3.Gns3Reader, "images", side_effect=KeyError("x")):
            plan = common.scan(os.path.join(FIX, "gns3"))
        self.assertTrue(any("images" in w for w in plan.warnings))
        self.assertTrue(plan.labs and plan.accounts)

    def test_one_lab_that_breaks_is_carried_and_named(self):
        real = eve.EveReader.lab

        def lab(self, f, folder, root):
            if f.endswith("router-lab.unl"):
                raise TypeError("bad")
            return real(self, f, folder, root)
        with mock.patch.object(eve.EveReader, "lab", lab):
            plan = common.scan(os.path.join(FIX, "eve"))
        bad = [i for i in plan.labs if i.path == "/opt/unetlab/labs/Owner/router-lab.unl"]
        self.assertEqual([i.kind for i in bad], ["unreadable-lab"])
        self.assertIn("router-lab.unl", " ".join(c["name"] for c in plan.cannot_carry))
        self.assertIn("/opt/unetlab/labs/second.unl", {i.path for i in plan.labs if i.kind == "lab"})


# ------------------------------------------------------------------ 2. pipes and devices are never read
class Special(unittest.TestCase):
    def test_open_refuses_a_pipe_without_blocking(self):
        d = tempfile.mkdtemp(prefix="movein-l7b-")
        self.addCleanup(shutil.rmtree, d, True)
        os.mkfifo(os.path.join(d, "p"))
        out = isolated(self, "from movein.common import Source\n"
                             "src = Source(sys.argv[2])\n"
                             "try:\n    src.open('/p'); print('opened')\nexcept OSError:\n    print('refused')\n"
                             "print(src.read_text('/p', 'default'))", d, timeout=10)
        self.assertEqual(out.split(), ["refused", "default"])

    def test_no_descriptor_is_left_open_when_a_refusal_or_a_wrapper_fails(self):
        d = tempfile.mkdtemp(prefix="movein-l7b-")
        self.addCleanup(shutil.rmtree, d, True)
        os.mkdir(os.path.join(d, "sub"))                  # opens, then is refused: a folder is not a file
        put(d, "/f", "x")
        src = Source(d)
        before = len(os.listdir("/proc/self/fd"))
        with self.assertRaises(OSError):
            src.open("/sub")
        for name in ("FileIO", "BufferedReader"):
            with mock.patch.object(common.io, name, side_effect=MemoryError):
                with self.assertRaises(MemoryError):
                    src.open("/f")
        with mock.patch.object(common.io, "TextIOWrapper", side_effect=MemoryError):
            with self.assertRaises(MemoryError):
                src.open("/f", "r")
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)

    def test_a_link_to_dev_zero_is_never_read(self):
        d = tempfile.mkdtemp(prefix="movein-l7b-")
        self.addCleanup(shutil.rmtree, d, True)
        os.symlink("/dev/zero", os.path.join(d, "zero"))
        out = isolated(self, "from movein.common import Source, Ctx, Plan\n"
                             "src = Source('/'); plan = Plan('eve', '/')\n"         # the running machine is the source
                             "it = Ctx(src, plan).file('settings', 'x', sys.argv[2] + '/zero')\n"
                             "print(it.sha256, len(plan.warnings))", d, timeout=10)
        self.assertEqual(out.split(), ["None", "1"])

    def test_pipes_in_the_source_never_block_a_scan(self):
        root = copy(self, "eve")
        for p in ("/root/z.sql", "/etc/netplan/50-cloud-init.yaml", "/opt/unetlab/labs/pipe.unl",
                  "/etc/NetworkManager/system-connections/wifi"):
            os.makedirs(os.path.dirname(os.path.join(root, p.lstrip("/"))), exist_ok=True)
            os.mkfifo(os.path.join(root, p.lstrip("/")))
        os.symlink("/root/z.sql", os.path.join(root, "opt/unetlab/labs/linked.unl"))
        out = isolated(self, "import json; from movein import common\n"
                             "p = common.scan(sys.argv[2]).to_dict()\n"
                             "print(json.dumps({k: p[k] for k in ('skipped', 'warnings', 'cannot_carry')}))",
                       root, timeout=30)
        p = json.loads(out)
        self.assertIn("/opt/unetlab/labs/pipe.unl", {s["path"] for s in p["skipped"]})
        self.assertIn("/root/z.sql", {s["path"] for s in p["skipped"]})
        self.assertIn("linked.unl", " ".join(c["name"] for c in p["cannot_carry"]))
        self.assertTrue(any("/etc/netplan/50-cloud-init.yaml" in w for w in p["warnings"]))


# ------------------------------------------------------------------ 3. secrets
def secret_values(d):
    out = []

    def leaves(v):
        if isinstance(v, dict):
            for x in v.values():
                leaves(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                leaves(x)
        elif v not in (None, ""):
            out.append(v)
    for items in d["items"].values():
        for i in items:
            leaves(i.get("secret") or {})
    return out


class Secrets(unittest.TestCase):
    def test_container_env_and_cmd_are_secret(self):
        ctr = [i for i in common.scan(os.path.join(FIX, "eve")).containers if i.kind == "container"][0]
        self.assertNotIn("env", ctr.info)
        self.assertNotIn("cmd", ctr.info)
        self.assertEqual((ctr.secret["env"], ctr.secret["cmd"]), (["PATH=/usr/bin"], ["/bin/sh"]))

    def test_project_variables_are_secret(self):
        root = copy(self, "gns3")
        for f in ("lab1.gns3", "lab1.gns3.backup"):
            with open(os.path.join(root, LAB1.lstrip("/"), f)) as fh:
                doc = json.load(fh)
            doc["variables"] = [{"name": "LAB", "value": "s3cr3t-variable-value"}]
            put(root, f"{LAB1}/{f}", json.dumps(doc))
        plan = common.scan(root)
        p = [i for i in plan.labs if i.kind == "project"][0]
        self.assertEqual(p.info["variables"], ["LAB"])
        self.assertEqual(p.secret["variables"], {"LAB": "s3cr3t-variable-value"})
        self.assertNotIn("s3cr3t-variable-value", repr(plan.to_dict()))

    def test_no_secret_or_a_hash_of_one_in_the_public_plan(self):
        for name in ("eve", "pnetlab", "gns3"):
            plan = common.scan(os.path.join(FIX, name))
            public = json.dumps(plan.to_dict(), default=str)
            for v in secret_values(plan.to_dict(secrets=True)):
                s = v if isinstance(v, str) else json.dumps(v)
                for h in (hashlib.sha256(s.encode()).hexdigest(), common.hash_of(v)):
                    self.assertNotIn(h, public, (name, s[:20]))
                if len(s) >= 6:
                    self.assertNotIn(s, public, name)

    def test_the_public_plan_does_not_change_when_secrets_do(self):
        """Every hash in the public Plan covers public facts only: change every secret, the public Plan is the same."""
        root = copy(self, "eve")
        before = common.scan(root).to_dict()
        swap(root, "/root/eve_ng_db.sql", hashlib.sha256(b"eve").hexdigest(), hashlib.sha256(b"new").hexdigest())
        swap(root, "/root/eve_ng_db.sql", "cookie-a", "cookie-z")
        swap(root, "/root/eve_ng_db.sql", "10.0.0.2", "10.0.0.9")
        swap(root, "/opt/unetlab/addons/iol/bin/iourc", "0123456789abcdef", "fedcba9876543210")
        swap(root, "/etc/ssh/ssh_host_ed25519_key", "FAKE KEY", "FAKE KEZ")
        cfg = "/var/lib/docker/containers/" + "c0ffee" + "0" * 58 + "/config.v2.json"
        swap(root, cfg, "PATH=/usr/bin", "PATH=/usr/xyz")
        swap(root, cfg, '"/bin/sh"', '"/bin/zz"')
        self.assertEqual(common.scan(root).to_dict(), before)

        root = copy(self, "gns3")
        before = common.scan(root).to_dict()
        swap(root, "/home/alice/.config/GNS3/2.2/gns3_server.conf", "not-a-real-password", "not-a-real-passworx")
        swap(root, "/home/alice/.config/GNS3/2.2/gns3_controller.conf", "made-up", "made-uq")
        swap(root, "/home/alice/.config/GNS3/2.2/gns3_controller.conf", "0123456789abcdef", "fedcba9876543210")
        swap(root, "/home/alice/.iourc", "0123456789abcdef", "fedcba9876543210")
        for f in ("lab1.gns3", "lab1.gns3.backup"):
            full = os.path.join(root, LAB1.lstrip("/"), f)
            with open(full) as fh:
                text = fh.read()
            new = re.sub(r'("name": "LAB",\s*"value": ")1"', r'\g<1>2"', text)
            self.assertNotEqual(new, text)
            put(root, f"{LAB1}/{f}", new)
        con = sqlite3.connect(os.path.join(root, "home/bob/.config/GNS3/3.0/gns3_controller.db"))
        con.execute("UPDATE users SET hashed_password = replace(hashed_password, 'MadeUp', 'MadeUq')")
        con.execute("UPDATE computes SET password = 'made-uq'")
        con.commit()
        con.close()
        self.assertEqual(common.scan(root).to_dict(), before)


# ------------------------------------------------------------------ 4. links and a writable source
class Named(unittest.TestCase):
    def test_a_linked_folder_under_a_walked_tree_is_named(self):
        root = copy(self, "eve")
        os.symlink("/opt/unetlab/addons", os.path.join(root, "opt/unetlab/labs/Shortcut"))
        os.symlink(".", os.path.join(root, "opt/unetlab/labs/Loop"))
        plan = common.scan(root)
        named = {u["path"] for u in plan.unknown}
        self.assertIn("/opt/unetlab/labs/Shortcut", named)
        self.assertIn("/opt/unetlab/labs/Loop", named)

    def test_a_link_in_a_home_is_named(self):
        root = copy(self, "eve")
        os.symlink("/opt", os.path.join(root, "root/everything"))
        self.assertIn("/root/everything", {u["path"] for u in common.scan(root).unknown})

    def test_a_source_not_mounted_read_only_is_warned(self):
        root = copy(self, "eve")
        self.assertTrue(any("read-only" in w for w in common.scan(root).warnings))
        ro = os.statvfs(root)
        fake = os.statvfs_result(tuple(ro)[:8] + (ro.f_flag | os.ST_RDONLY, ro.f_namemax))
        with mock.patch.object(common.os, "statvfs", return_value=fake):
            self.assertFalse(any("read-only" in w for w in common.scan(root).warnings))


if __name__ == "__main__":
    unittest.main()

import json, os, shutil, subprocess, sys, tarfile, tempfile, types, unittest, unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.EXTRA_ROUTES = {}
fake_core.ADDONS = "/opt/unetlab/addons"
fake_core.DATA = "/unused-data"


class FakeFail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


fake_core.Fail = FakeFail
_previous_core = sys.modules.pop("core", None)
sys.modules["core"] = fake_core
import store  # noqa: E402
sys.modules.pop("core", None)
if _previous_core is not None:
    sys.modules["core"] = _previous_core


class Upload(unittest.TestCase):
    def setUp(self):                                             # on store.core: another test file may have loaded store first
        p = unittest.mock.patch.object(store.core, "image_free", lambda name: None, create=True)
        p.start()
        self.addCleanup(p.stop)

    def test_an_empty_folder_in_the_uploads_place_gives_way(self):
        """G5 12-24: a download that failed left an empty folder; an upload of that name was refused as "already exists",
        though the Images list showed no such image. A folder with anything in it, or a file, still counts."""
        with tempfile.TemporaryDirectory() as t:
            empty, kept, disk = f"{t}/vsrxng-24.4R1.9", f"{t}/notes-1", f"{t}/i86.bin"
            os.makedirs(empty); os.makedirs(kept)
            open(f"{kept}/readme.txt", "w").close(); open(disk, "w").close()
            self.assertFalse(store._taken(empty))
            self.assertFalse(os.path.exists(empty))
            self.assertTrue(store._taken(kept))
            self.assertTrue(os.path.isfile(f"{kept}/readme.txt"))        # nothing of anyone's is deleted
            self.assertTrue(store._taken(disk))
            self.assertFalse(store._taken(f"{t}/none"))

    def test_an_upload_over_a_failed_downloads_empty_folder_goes_on(self):
        from unittest.mock import patch
        past = store.Fail(418, "past the check")
        with tempfile.TemporaryDirectory() as t, patch.object(store, "_upload_meta", lambda u: ("", f"{t}/meta", {"kind": "qemu", "files": []})), \
                patch.object(store, "_verify_upload", lambda *a: None), patch.object(store, "_upload_target", lambda data: f"{t}/vsrxng-24.4R1.9"), \
                patch.object(store.core, "image_free", lambda name: (_ for _ in ()).throw(past)), \
                patch.object(store.core, "need_admin", lambda user: None, create=True):
            os.makedirs(f"{t}/vsrxng-24.4R1.9")
            with self.assertRaises(store.Fail) as e:
                store.finish_upload(types.SimpleNamespace(user={"role": "admin", "username": "a"}, body={"id": "x", "replace": False}))
            self.assertEqual(e.exception.msg, "past the check")             # not "image already exists"

    def test_name_validation_rejects_paths_and_traversal(self):
        for name in ("", "../image", "a..b", "a/b", ".hidden"):
            with self.subTest(name=name), self.assertRaises(store.Fail):
                store.validate_upload_name(name)
        self.assertEqual(store.validate_upload_name("router-1.2"), "router-1.2")

    def test_chunk_offsets_must_be_sequential(self):
        with tempfile.TemporaryDirectory() as root:
            old_root = store.UPLOAD_ROOT
            store.UPLOAD_ROOT = root
            try:
                started = store.create_upload({"kind": "iol", "name": "test-image", "size": 6})
                upload_id = started["id"]
                self.assertEqual(store.write_upload_chunk(upload_id, 0, b"abc"), {"received": 3})
                with self.assertRaises(store.Fail):
                    store.write_upload_chunk(upload_id, 2, b"def")
                self.assertEqual(store.write_upload_chunk(upload_id, 3, b"def"), {"received": 6})
                self.assertEqual(store.upload_status(upload_id)["received"], 6)
            finally:
                store.UPLOAD_ROOT = old_root

    def test_move_mapping_uses_eve_image_layout(self):
        """EVE's layout, in twinax's own image folder (imagepaths, C5): an upload is never written into EVE's."""
        import imagepaths
        twx = imagepaths.IMAGES_ROOT
        from unittest.mock import patch                       # the disk name the definition gives (its QEMU options)
        with patch.object(store, "_definition", lambda t: {"qemu_options": "-drive file=hda.qcow2,if=ide,index=0"}):
            self.assertEqual(store.upload_destination("qemu", "linux", "alpine", "disk.qcow2"),
                             f"{twx}/qemu/linux-alpine/hda.qcow2")
        self.assertEqual(store.upload_destination("iol", None, "router", "router.bin"),
                         f"{twx}/iol/bin/router.bin")
        self.assertEqual(store.upload_destination("dynamips", None, "c7200", "c7200.image"),
                         f"{twx}/dynamips/c7200.image")

    def test_disk_names_follow_eve_naming(self):
        for ok in ("hda.qcow2", "hdb.qcow2", "virtioa.qcow2"):
            self.assertEqual(store.qemu_dest_name("disk.qcow2", ok), ok)
        for bad in ("a.qcow2", "HDA.qcow2", "hda1.qcow2", "../hda.qcow2", "hda.img", "hda"):
            with self.subTest(bad=bad), self.assertRaises(store.Fail):
                store.qemu_dest_name("disk.qcow2", bad)
        self.assertEqual(store.qemu_dest_name("install.ISO"), "cdrom.iso")
        with self.assertRaises(store.Fail):
            store.qemu_dest_name("install.iso", "hdb.qcow2")
        with self.assertRaises(store.Fail):
            store.qemu_dest_name("disk.zip", "hda.qcow2")

    def _with_root(self, fn):
        with tempfile.TemporaryDirectory() as root:
            old = store.UPLOAD_ROOT, store.templates
            store.UPLOAD_ROOT, store.templates = root, lambda: {"linux": {}}
            try:
                with unittest.mock.patch.object(store, "damaged", lambda *a: ""):      # its files are a few letters, no disks
                    fn(root)
            finally:
                store.UPLOAD_ROOT, store.templates = old

    def test_multi_file_upload_needs_explicit_names_and_tracks_each_file(self):
        def run(root):
            body = {"kind": "qemu", "name": "multi", "template": "linux",
                    "files": [{"filename": "a.qcow2", "size": 3, "dest": "hda.qcow2"}, {"filename": "b.qcow2", "size": 2, "dest": "hdb.qcow2"}]}
            uid = store.create_upload(body)["id"]
            self.assertEqual(store.write_upload_chunk(uid, 0, b"abc", 0), {"received": 3})
            self.assertEqual(store.write_upload_chunk(uid, 0, b"xy", 1), {"received": 2})
            with self.assertRaises(store.Fail):
                store.write_upload_chunk(uid, 0, b"x", 2)
            st = store.upload_status(uid)
            self.assertEqual((st["received"], st["size"], len(st["files"])), (5, 5, 2))
            def named(*files):             # Duet C-405: by place alone they were hda and hdb
                with unittest.mock.patch.object(store, "qemu_disk_name", lambda t: "virtioa.qcow2"):
                    n = store.create_upload({**body, "files": [{"filename": f, "size": 1} for f in files]})["id"]
                got = [os.path.basename(f["destination"]) for f in store._upload_meta(n)[2]["files"]]
                store.cancel_upload(n)
                return got
            self.assertEqual(named("virtioa.qcow2", "virtiob.qcow2"), ["virtioa.qcow2", "virtiob.qcow2"])
            self.assertEqual(named("cdrom.iso", "virtioa.qcow2"), ["cdrom.iso", "virtioa.qcow2"])
            self.assertEqual(named("hdb.qcow2", "hda.qcow2"), ["hdb.qcow2", "hda.qcow2"])
            self.assertEqual(named("win.iso", "one.qcow2", "two.vmdk"), ["cdrom.iso", "virtioa.qcow2", "virtiob.qcow2"])
            with self.assertRaises(store.Fail):      # same destination twice
                store.create_upload({**body, "files": [{"filename": "a.qcow2", "size": 1, "dest": "hda.qcow2"}, {"filename": "b.qcow2", "size": 1, "dest": "hda.qcow2"}]})
            store.cancel_upload(uid)
            self.assertEqual(os.listdir(root), [])
        self._with_root(run)

    def test_bundle_installs_all_or_nothing(self):
        def run(root):
            addons = os.path.join(root, "addons")                    # twinax's image folder of this test
            old = store.imagepaths.IMAGES_ROOT, store.subprocess.run
            store.imagepaths.IMAGES_ROOT = addons
            store.subprocess.run = lambda *a, **k: types.SimpleNamespace(returncode=0, stdout='{"format": "raw", "virtual-size": 512}', stderr="")
            try:
                body = {"kind": "qemu", "name": "multi", "template": "linux",
                        "files": [{"filename": "a.qcow2", "size": 3, "dest": "hda.qcow2"}, {"filename": "b.qcow2", "size": 2, "dest": "hdb.qcow2"}]}
                uid = store.create_upload(body)["id"]
                store.write_upload_chunk(uid, 0, b"abc", 0)
                store.write_upload_chunk(uid, 0, b"xy", 1)
                store.finish_upload_worker(uid, False)
                folder = os.path.join(addons, "qemu", "linux-multi")
                self.assertEqual(sorted(os.listdir(folder)), ["hda.qcow2", "hdb.qcow2"])
                self.assertEqual(open(os.path.join(folder, "hdb.qcow2"), "rb").read(), b"xy")
                self.assertEqual([f for f in os.listdir(root) if f != "addons"], [])
                with self.assertRaises(store.Fail) as e:             # said before a byte is sent, never after the last (Duet B-605)
                    store.create_upload(body)
                self.assertEqual(e.exception.code, 409)
                body["replace"] = True
                uid = store.create_upload(body)["id"]                # a device disk came to lie on it while this one was converted
                store.write_upload_chunk(uid, 0, b"ABC", 0)
                store.write_upload_chunk(uid, 0, b"XY", 1)
                with unittest.mock.patch.object(store.core, "image_free", side_effect=store.Fail(409, "1 device disk needs that image")), \
                        self.assertRaisesRegex(RuntimeError, "needs that image"):
                    store.finish_upload_worker(uid, True)
                self.assertEqual(open(os.path.join(folder, "hda.qcow2"), "rb").read(), b"abc")
                self.assertEqual(sorted(os.listdir(os.path.join(addons, "qemu"))), ["linux-multi"])
            finally:
                store.imagepaths.IMAGES_ROOT, store.subprocess.run = old
        self._with_root(run)

    def test_an_upload_stays_and_runs_no_outside_program(self):
        """Integration review 12-06, item 5: the old platform's repair raised and the placed image was deleted; no program
        runs after the copy now (Part 8)."""
        def run(root):
            addons = os.path.join(root, "addons")
            old = store.imagepaths.IMAGES_ROOT, store.subprocess.run
            store.imagepaths.IMAGES_ROOT = addons
            def no_program(cmd, *a, **k):                            # what running a missing program does
                raise FileNotFoundError(2, "No such file or directory", cmd[0])
            store.subprocess.run = no_program
            try:
                body = {"kind": "qemu", "name": "solo", "template": "linux", "files": [{"filename": "a.qcow2", "size": 3, "dest": "hda.qcow2"}]}
                uid = store.create_upload(body)["id"]
                store.write_upload_chunk(uid, 0, b"abc", 0)
                store.finish_upload_worker(uid, False)
                with open(os.path.join(addons, "qemu", "linux-solo", "hda.qcow2"), "rb") as f:
                    self.assertEqual(f.read(), b"abc")
            finally:
                store.imagepaths.IMAGES_ROOT, store.subprocess.run = old
        self._with_root(run)

    def test_sha256_is_checked_per_file(self):
        def run(root):
            import hashlib
            good = hashlib.sha256(b"abc").hexdigest()
            uid = store.create_upload({"kind": "iol", "name": "r", "size": 3, "sha256": good.upper()})["id"]
            store.write_upload_chunk(uid, 0, b"abc")
            store._verify_upload(uid, store._upload_meta(uid)[2])
            uid = store.create_upload({"kind": "iol", "name": "r2", "size": 3, "sha256": "0" * 64})["id"]
            store.write_upload_chunk(uid, 0, b"abc")
            with self.assertRaises(store.Fail):
                store._verify_upload(uid, store._upload_meta(uid)[2])
            with self.assertRaises(store.Fail):
                store.create_upload({"kind": "iol", "name": "r3", "size": 3, "sha256": "zz"})
        self._with_root(run)

    def test_convert_command_progress_and_space_check(self):
        self.assertEqual(store.convert_command("/s.vmdk", "/o/hda.qcow2", "vmdk"),
                         ["qemu-img", "convert", "-p", "-f", "vmdk", "-O", "qcow2", "/s.vmdk", "/o/hda.qcow2"])
        calls = []

        def run(cmd, **k):
            calls.append(cmd)
            return types.SimpleNamespace(returncode=0, stderr="", stdout='{"format": "vmdk", "virtual-size": 5000000000}')
        old = store.shutil.disk_usage
        try:
            store.shutil.disk_usage = lambda p: types.SimpleNamespace(free=4000000000)
            with self.assertRaisesRegex(RuntimeError, "disk full"):
                store.plan_conversions(["/s.vmdk"], "/tmp", run)
            store.shutil.disk_usage = lambda p: types.SimpleNamespace(free=6000000000)
            self.assertEqual(store.plan_conversions(["/s.vmdk"], "/tmp", run), [{"format": "vmdk", "virtual_size": 5000000000}])
        finally:
            store.shutil.disk_usage = old
        self.assertEqual(calls[0], ["qemu-img", "info", "--output=json", "/s.vmdk"])

        class Proc:
            def __init__(self, cmd, **k):
                import io
                self.stdout, self.rc = io.BytesIO(b"    (0.00/100%)\r    (50.00/100%)\r    (100.00/100%)\r"), 0

            def wait(self):
                return self.rc
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            store.convert_image("/s", "/o", "raw", Proc)
        self.assertEqual(out.getvalue().split(), ["converting", "0%", "converting", "50%", "converting", "100%"])

        class Bad(Proc):
            def __init__(self, cmd, **k):
                import io
                self.stdout, self.rc = io.BytesIO(b"qemu-img: error writing: No space left on device"), 1
        with self.assertRaisesRegex(RuntimeError, "disk full"):
            store.convert_image("/s", "/o", "raw", Bad)

    def test_only_disk_names_a_device_is_built_from(self):
        """Audit 12-13, BD3-17: "disk.qcow2" was taken, then the device had no disk. The shipped definitions' names pass
        (macos_simple_kvm's ESP.qcow2 was refused by the old rule as well: it has no upload)."""
        for bad in ("disk.qcow2", "boot.qcow2", "virtioa.img"):
            with self.subTest(bad=bad), self.assertRaises(store.Fail):
                store.qemu_dest_name("x.qcow2", bad)
        for ok in ("sataa.qcow2", "scsib.qcow2", "virtidea.qcow2"):
            self.assertEqual(store.qemu_dest_name("x.qcow2", ok), ok)
        names = {t: store.qemu_disk_name(t) for t, d in store.templates().items() if d.get("type") == "qemu"}
        self.assertEqual({t: n for t, n in names.items() if not store.imagepaths.DISK_NAME.match(n)}, {"macos_simple_kvm": "ESP.qcow2"})

    def test_abandoned_uploads_are_swept_after_a_day_unless_a_job_runs(self):
        """Audit 12-13, BD3-16: cancelled or cut uploads kept their parts for good."""
        def run(root):
            old_id = store.create_upload({"kind": "iol", "name": "old", "size": 6})["id"]
            busy_id = store.create_upload({"kind": "iol", "name": "busy", "size": 6})["id"]
            for uid in (old_id, busy_id):
                with open(os.path.join(root, uid + ".log"), "w") as f:
                    f.write("x")
                for n in os.listdir(root):
                    os.utime(os.path.join(root, n), (1, 1))
            proc = types.SimpleNamespace(poll=lambda: None)
            with unittest.mock.patch.object(store.core, "jobs", {"j": {"type": "upload", "image_id": busy_id, "proc": proc}}, create=True):
                new_id = store.create_upload({"kind": "iol", "name": "new", "size": 6})["id"]   # sweeps on the way
            left = sorted(os.listdir(root))
            self.assertFalse([n for n in left if n.startswith(old_id)], left)
            self.assertIn(busy_id + ".part", left)
            self.assertIn(new_id + ".json", left)
        self._with_root(run)

    def test_the_sweep_keeps_the_log_a_listed_job_reads(self):
        """BD3-N6: two days after a failed conversion the Images page still listed the job, with no reason: its log was swept."""
        def run(root):
            uid, log = "a" * 32, os.path.join(root, "a" * 32 + ".log")
            for n in (uid + ".part", uid + ".log", "b" * 32 + ".log"):
                with open(os.path.join(root, n), "w") as f:
                    f.write("Failed: the disk is full")
                os.utime(os.path.join(root, n), (1, 1))
            job = {"type": "upload", "image_id": uid, "proc": types.SimpleNamespace(poll=lambda: 1), "log": log}
            with unittest.mock.patch.object(store.core, "jobs", {"j": job}, create=True):
                self.assertEqual(sorted(store.sweep_uploads()), [uid, "b" * 32])
                self.assertEqual(os.listdir(root), [uid + ".log"])
                self.assertEqual(store.sweep_uploads(), [])
            store.sweep_uploads()                                        # the row is gone (a restart): its log goes
            self.assertEqual(os.listdir(root), [])
        self._with_root(run)

    def test_a_job_never_sweeps_what_another_job_works_on(self):
        """The review before 0.5.11: a job is a process of its own and knows no other: it deleted the image being converted."""
        def run(root):
            images = os.path.join(root, "images")
            os.makedirs(f"{images}/qemu/.twinax-upload-{'a' * 32}")
            with unittest.mock.patch.object(store.imagepaths, "IMAGES_ROOT", images):
                with unittest.mock.patch.dict(os.environ, {"TWINAX_JOB": "1"}):
                    self.assertEqual(store.sweep_uploads(), [])
                    self.assertEqual(len(os.listdir(images + "/qemu")), 1)
                store.sweep_uploads()
                self.assertEqual(os.listdir(images + "/qemu"), [])
        self._with_root(run)
        for f in ("store.py", "imagesources.py"):                        # both starts of a job say what it is
            with open(os.path.join(os.path.dirname(store.__file__), f)) as fh:
                self.assertIn('env={**os.environ, "TWINAX_JOB": "1"}', fh.read(), f)

    def test_what_a_cut_install_left_beside_the_images_goes_and_the_old_image_comes_back(self):
        """Final audit B-16."""
        a, b, c = "a" * 32, "b" * 32, "c" * 32
        def run(root):
            images = os.path.join(root, "images")
            for p in (f"qemu/.twinax-upload-{a}", f"qemu/linux-x.twinax-backup-{a}", "qemu/vios-1", f"qemu/vios-1.twinax-backup-{b}",
                      f"qemu/.twinax-upload-{c}", "qemu/.twinax-upload-mine"):
                os.makedirs(f"{images}/{p}")
            os.makedirs(images + "/iol/bin")
            open(f"{images}/iol/bin/.twinax-upload-{a}", "w").close()
            job = {"type": "upload", "image_id": c, "proc": types.SimpleNamespace(poll=lambda: None), "log": ""}
            with unittest.mock.patch.object(store.imagepaths, "IMAGES_ROOT", images), unittest.mock.patch.object(store.core, "jobs", {"j": job}, create=True):
                store.sweep_uploads()
            self.assertEqual(sorted(os.listdir(images + "/qemu")), sorted([f".twinax-upload-{c}", ".twinax-upload-mine", "linux-x", "vios-1"]))
            self.assertEqual(os.listdir(images + "/iol/bin"), [])
        self._with_root(run)

    @unittest.skipUnless(shutil.which("qemu-img"), "qemu-img is not installed")
    def test_a_vmware_descriptor_under_another_name_is_refused(self):
        """BD3-18 reopened: only qcow2 headers were read. A VMware descriptor sent as hda.qcow2 or cdrom.iso was installed,
        and QEMU, which goes by the content, read the file of the server it names."""
        desc = ('# Disk DescriptorFile\nversion=1\nCID=fffffffe\nparentCID=ffffffff\ncreateType="monolithicFlat"\n'
                'RW 8 FLAT "/etc/passwd" 0\n').ljust(512).encode()
        def run(root):
            with unittest.mock.patch.object(store.imagepaths, "IMAGES_ROOT", os.path.join(root, "addons")):
                for name, dest in (("a.qcow2", "hda.qcow2"), ("a.iso", "cdrom.iso")):
                    uid = store.create_upload({"kind": "qemu", "name": "evil", "template": "linux",
                                               "files": [{"filename": name, "size": len(desc), "dest": dest}]})["id"]
                    store.write_upload_chunk(uid, 0, desc, 0)
                    with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, "/etc/passwd"):
                        store.finish_upload_worker(uid, False)
                    self.assertFalse(os.path.exists(os.path.join(root, "addons", "qemu", "linux-evil")))
        self._with_root(run)
        with tempfile.TemporaryDirectory() as d:
            at = os.path.join(d, "x")
            gone = lambda cmd: (127, "not found")                        # a server without qemu-img
            for data, refused, refused_without in ((desc, True, True), (b"# c\n  \n" + desc, True, True), (b"QED\0" + b"\0" * 600, True, True),
                                                   (b"CD001" * 900, False, False), (b"\xeb\x63version=1\n" * 99, False, False)):
                with open(at, "wb") as f:
                    f.write(data)
                with self.subTest(data=data[:12]):
                    self.assertEqual((bool(store.outside_file(at)), bool(store.outside_file(at, gone))), (refused, refused_without))
            subprocess.run(["qemu-img", "create", "-q", "-f", "vmdk", at + ".vmdk", "1M"], check=True)
            self.assertIsNone(store.outside_file(at + ".vmdk"))           # its one extent is itself

    def test_an_image_that_names_another_file_is_refused(self):
        """Audit 12-13, BD3-18: an uploaded qcow2 naming a host file as its backing file let the guest read that file."""
        qcow2 = store.imagepaths.qcow2
        def run(root):
            addons = os.path.join(root, "addons")
            old = store.imagepaths.IMAGES_ROOT
            store.imagepaths.IMAGES_ROOT = addons
            try:
                src = os.path.join(root, "evil.qcow2")
                qcow2.create_overlay(src, "/etc/shadow", "raw", 1 << 20)
                body = open(src, "rb").read()
                os.remove(src)
                uid = store.create_upload({"kind": "qemu", "name": "evil", "template": "linux",
                                           "files": [{"filename": "a.qcow2", "size": len(body), "dest": "hda.qcow2"}]})["id"]
                store.write_upload_chunk(uid, 0, body, 0)
                with self.assertRaisesRegex(RuntimeError, "/etc/shadow"):
                    store.finish_upload_worker(uid, False)
                self.assertFalse(os.path.exists(os.path.join(addons, "qemu", "linux-evil")))
                self.assertEqual(os.listdir(root), ["addons"] if os.path.isdir(addons) else [])
            finally:
                store.imagepaths.IMAGES_ROOT = old
        self._with_root(run)
        for data in ({"backing-filename": "/etc/shadow"}, {"format-specific": {"type": "vmdk", "data": {"extents": [{"filename": "/etc/shadow"}]}}}):
            out = json.dumps({"format": "vmdk", "virtual-size": 1, **data})
            run = lambda cmd, **k: types.SimpleNamespace(returncode=0, stderr="", stdout=out)
            with self.subTest(data=data), self.assertRaisesRegex(RuntimeError, "another file"):
                store.qemu_info("/x.vmdk", run)
        own = json.dumps({"format": "vmdk", "virtual-size": 1, "format-specific": {"type": "vmdk", "data": {"extents": [{"filename": "/x.vmdk"}]}}})
        self.assertEqual(store.qemu_info("/x.vmdk", lambda cmd, **k: types.SimpleNamespace(returncode=0, stderr="", stdout=own))["format"], "vmdk")

    def test_a_head_of_crlf_comment_lines_is_read_at_once(self):
        """CodeQL #129: `#[^\\n]*` and `\\r?` could both take a line's \\r, so a file opening with Windows comment lines (a
        script picked by mistake, on a server without qemu-img) doubled the work per line: the upload's worker spun for good.
        Matched in a child, so the old pattern fails the test on its time instead of hanging the suite."""
        code = "import re,sys; p=re.compile(sys.stdin.buffer.read()); [p.match(h) for h in (b'# c\\r\\n'*800+b'x', b'# c\\r\\n'*800+b'version=1')]"
        try:
            subprocess.run([sys.executable, "-I", "-c", code], input=store.NAMES_FILES.pattern, timeout=5, check=True)
        except subprocess.TimeoutExpired:
            self.fail("800 Windows comment lines took more than 5 s to match")
        crlf = b"# Disk DescriptorFile\r\n# x\r\nversion=1\r\n"                 # a real descriptor saved on Windows still counts
        self.assertTrue(store.NAMES_FILES.match(crlf))
        self.assertIsNone(store.NAMES_FILES.match(b"# c\r\n" * 800 + b"x"))

    def test_unsupported_source_format_is_refused(self):
        run = lambda cmd, **k: types.SimpleNamespace(returncode=0, stderr="", stdout='{"format": "luks", "virtual-size": 1}')
        with self.assertRaisesRegex(RuntimeError, "unsupported"):
            store.qemu_info("/x", run)


@unittest.skipUnless(shutil.which("qemu-img"), "qemu-img is not installed")
class OvaThroughTheCheck(unittest.TestCase):
    def test_the_upload_check_takes_an_ova_disk_and_refuses_one_naming_another_file(self):
        """The upload's safety check (qemu_info, BD3-18) reads an .ova's disks through l6g_vmdisk's json: sources: a disk
        is its own byte range of the .ova (lane l6g_10 was refused live, 12-14); a descriptor naming a host file is not."""
        import l6g_vmdisk as vm
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["qemu-img", "create", "-q", "-f", "vmdk", "-o", "subformat=streamOptimized",
                            os.path.join(d, "boot.vmdk"), "4M"], check=True)
            host = os.path.join(d, "host-secret")         # a file of the server, by its absolute path
            with open(host, "wb") as f:
                f.write(b"s" * 4096)
            with open(os.path.join(d, "data.vmdk"), "w") as f:
                f.write(('# Disk DescriptorFile\nversion=1\nCID=fffffffe\nparentCID=ffffffff\ncreateType="monolithicFlat"\n'
                         f'RW 8 FLAT "{host}" 0\n').ljust(512))
            with open(os.path.join(d, "fw.ovf"), "w") as f:
                f.write('<Envelope xmlns="http://schemas.dmtf.org/ovf/envelope/1" xmlns:ovf="http://schemas.dmtf.org/ovf/envelope/1">'
                        '<References><File ovf:id="f1" ovf:href="boot.vmdk"/><File ovf:id="f2" ovf:href="data.vmdk"/></References>'
                        '<DiskSection><Disk ovf:diskId="d1" ovf:fileRef="f1"/><Disk ovf:diskId="d2" ovf:fileRef="f2"/></DiskSection>'
                        '</Envelope>')
            ova = os.path.join(d, "fw.ova")
            with tarfile.open(ova, "w", format=tarfile.USTAR_FORMAT) as tf:
                for n in ("fw.ovf", "boot.vmdk", "data.vmdk"):
                    tf.add(os.path.join(d, n), n)
            (boot, _, _), (data, _, _) = vm.ova_plan(ova, "hda.qcow2")[0]
            self.assertEqual(store.qemu_info(boot)["format"], "vmdk")
            with self.assertRaisesRegex(RuntimeError, "another file.*host-secret"):
                store.qemu_info(data)


if __name__ == "__main__":
    unittest.main()

import base64, os, sys, tempfile, types, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.EXTRA_ROUTES = {}
fake_core.ADDONS = "/opt/unetlab/addons"
fake_core.DATA = "/nonexistent"
fake_core.SENT = object()
fake_core.need_admin = lambda user: None
fake_core.image_free = lambda name: None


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

GOOD = "type: qemu\nname: Lab\ndescription: My box\ncpu: 1\nram: 1024\nethernet: 2\nconsole: telnet\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20


class Ctx:
    def __init__(self, body=None, q=None):
        self.user, self.body, self.q = {"role": "admin"}, body or {}, q or {}
        self.handler = types.SimpleNamespace(reply=lambda *a, **k: setattr(self, "reply", (a, k)))


class TemplateImport(unittest.TestCase):
    def test_validation(self):
        self.assertEqual(store.validate_template_yaml(GOOD)["ram"], 1024)
        for bad in ("", "- a\n- b\n", "a: [", "type: qemu\nname: x\n", "type: vm\nname: x\ndescription: d\n",
                    "type: qemu\nname: x\ndescription: d\ncpu: 1\nram: 0\nethernet: 1\n",
                    "type: iol\nname: x\ndescription: d\nconsole: ssh\n", "x: !!python/object/apply:os.system ['id']\n"):
            with self.subTest(bad=bad), self.assertRaises(store.Fail):
                store.validate_template_yaml(bad)

    def _run(self, fn):
        with tempfile.TemporaryDirectory() as root:
            old = store.CUSTOM_DIR, store.templates
            store.CUSTOM_DIR = os.path.join(root, "devices")
            store._cache.pop("tpl", None)
            try:
                fn(root)
            finally:
                store.CUSTOM_DIR, store.templates = old
                store._cache.pop("tpl", None)

    def test_collision_needs_replace_and_keeps_the_built_in_one(self):
        """Full review 12-06, D3: a built-in definition replaced is shadowed by the admin's own file; twinax's own
        definition stays as it shipped (EVE's template folders are never written)."""
        import devdefs
        shipped = open(devdefs.DEVICES / "linux.yaml").read()
        def run(root):
            with self.assertRaises(store.Fail) as e:
                store.templates_import(Ctx({"name": "linux", "yaml": GOOD}))
            self.assertEqual(e.exception.code, 409)
            store.templates_import(Ctx({"name": "linux", "yaml": GOOD, "replace": True}))
            self.assertEqual(store.templates()["linux"]["product"], "My box")
            self.assertEqual(open(devdefs.DEVICES / "linux.yaml").read(), shipped)
            self.assertTrue(os.path.isfile(os.path.join(store.CUSTOM_DIR, "linux.yaml")))
        self._run(run)

    def test_new_template_is_listed_as_custom(self):
        def run(root):
            r = store.templates_import(Ctx({"name": "mybox", "yaml": GOOD}))
            self.assertFalse(r["replaced"])
            self.assertEqual(store.custom_list(), [{"name": "mybox", "listname": "My box"}])
            self.assertEqual(store.templates()["mybox"]["type"], "qemu")
            with self.assertRaises(store.Fail):
                store.templates_import(Ctx({"name": "../x", "yaml": GOOD}))
        self._run(run)

    def test_a_type_taken_away_as_a_file_comes_in_whole_on_another_server(self):
        """A5: every type twinax ships, made one's own, exported, imported under another name: nothing lost, saved-config ways included."""
        import devdefs
        def run(root):
            for base in devdefs.names():
                doc = store._base_doc(base)
                if base == "docker":             # a container's settings are its image's: no type of one's own (student D-15)
                    continue
                store._write_custom("mine", doc)
                got = store.templates_file(Ctx(q={"name": "mine"}))
                self.assertEqual(got["name"], "mine.yaml")
                with self.subTest(base=base):
                    store.templates_import(Ctx({"name": "theirs", "yaml": got["text"], "replace": True}))
                    self.assertEqual(store._custom_doc("theirs"), store._custom_doc("mine"))
            for name in ("linux", "../x", "", "gone"):
                with self.assertRaises(store.Fail) as e:
                    store.templates_file(Ctx(q={"name": name}))
                self.assertEqual(e.exception.code, 404)
        self._run(run)

    def test_a_file_in_twinax_own_format_is_checked_like_a_template(self):
        own = "kind: qemu\ndisplay:\n  name: Lab\n  description: My box\ndefaults:\n  cpu: 1\n  ram: 1024\n  ethernet: 2\n"
        self.assertEqual(store.type_doc(own)["defaults"]["ram"], 1024)
        for bad, said in ((own.replace("ram: 1024", "ram: lots"), "ram"), (own.replace("kind: qemu", "kind: vm"), "type must be"),
                          (own.replace("defaults:", "default:"), "lacks"), (own + "variants: [1]\n", "variants"), ("kind: qemu\n", "lacks")):
            with self.subTest(bad=bad), self.assertRaises(store.Fail) as e:
                store.type_doc(bad)
            self.assertIn(said, e.exception.msg)


class HandEdited(unittest.TestCase):
    def test_a_custom_definition_of_the_wrong_shape_is_left_out_alone(self):
        """Final review 12-09, C22: `variants` or `defaults` as a list raised out of templates(): no device list at all."""
        def run(root):
            store.templates_import(Ctx({"name": "mybox", "yaml": GOOD}))
            text = open(os.path.join(store.CUSTOM_DIR, "mybox.yaml")).read()
            with open(os.path.join(store.CUSTOM_DIR, "badvar.yaml"), "w") as f:
                f.write(text + "\nvariants: [1, 2]\n")
            with open(os.path.join(store.CUSTOM_DIR, "baddef.yaml"), "w") as f:
                f.write(text.replace("defaults:", "defaults: [1]\nold_defaults:", 1) if "defaults:" in text else text + "\ndefaults: [1]\n")
            store._cache.pop("tpl", None)
            got = store.templates()
            self.assertIn("mybox", got)
            self.assertNotIn("badvar", got)
            self.assertNotIn("baddef", got)
        TemplateImport._run(self, run)


class WithoutEveNg(unittest.TestCase):
    """Full review 12-06, D3: the catalogue, uploads and custom templates read EVE-NG's template folders only; on a server
    without EVE-NG templates() was {}: no QEMU upload (400), no custom template (404/503), the disk name always virtioa.
    Now twinax's device definitions (devdefs) and the admin's own folder; no PyYAML needed."""
    def setUp(self):
        self.root = tempfile.mkdtemp()
        old = store.CUSTOM_DIR
        store.CUSTOM_DIR = os.path.join(self.root, "devices")
        store._cache.pop("tpl", None)
        def undo():
            store.CUSTOM_DIR = old
            store._cache.pop("tpl", None)
            import shutil
            shutil.rmtree(self.root, ignore_errors=True)
        self.addCleanup(undo)

    def test_templates_come_from_the_device_definitions(self):
        t = store.templates()
        self.assertEqual(t["linux"]["type"], "qemu")
        self.assertEqual(t["c7200"]["type"], "dynamips")
        self.assertTrue(any(v["type"] == "iol" for v in t.values()))
        self.assertGreater(len(t), 100)

    def test_a_qemu_upload_starts_without_eve_ng(self):
        old = store.UPLOAD_ROOT
        store.UPLOAD_ROOT = os.path.join(self.root, "up")
        try:
            r = store.create_upload({"kind": "qemu", "name": "alpine", "template": "linux", "filename": "a.qcow2", "size": 3})
            self.assertTrue(r["id"])
            store.cancel_upload(r["id"])
        finally:
            store.UPLOAD_ROOT = old

    def test_a_type_made_from_another_keeps_what_the_admin_chose(self):
        """Final audit D-04, D-09: 128T could not be started from; aos took its own RAM and console back over the admin's."""
        import devdefs
        from unittest.mock import patch
        with patch.object(store.imagepaths, "IMAGES_ROOT", os.path.join(self.root, "img")), \
                patch.object(devdefs, "CUSTOM", type(devdefs.CUSTOM)(store.CUSTOM_DIR)):
            store.templates_add(Ctx({"name": "my128", "base": "128t"}))
            self.assertTrue(store.templates_get(types.SimpleNamespace(user={"role": "admin"}, q={"base": "aos"}))["ram"])
            store.templates_add(Ctx({"name": "myaos", "base": "aos", "ram": "4096", "console": "vnc"}))
            for cpu in ("GenuineIntel", "AuthenticAMD"):
                d = devdefs.get("myaos", cpu)
                self.assertEqual((d["ram"], d["console"]), (4096, "vnc"), cpu)
                self.assertTrue(d["qemu_options"])                                  # what was not chosen stays the type's own

    def test_custom_template_add_and_delete_without_eve_ng_or_pyyaml(self):
        from unittest.mock import patch
        with patch.dict(sys.modules, {"yaml": None}), patch.object(store.imagepaths, "IMAGES_ROOT", os.path.join(self.root, "img")):
            r = store.templates_add(Ctx({"name": "mylinux", "base": "linux", "description": "My Linux", "ram": "2048"}))
            self.assertEqual(r["name"], "mylinux")
            self.assertEqual(store.custom_list(), [{"name": "mylinux", "listname": "My Linux"}])
            d = store._definition("mylinux")
            self.assertEqual((d["type"], d["ram"], d["description"]), ("qemu", 2048, "My Linux"))
            self.assertEqual(store.templates()["mylinux"]["product"], "My Linux")
            self.assertEqual(store.validate_template_yaml(GOOD)["ram"], 1024)
            store.templates_delete(Ctx({"name": "mylinux"}))
            self.assertEqual(store.custom_list(), [])
            self.assertNotIn("mylinux", store.templates())
            # Codex part 3, D22: two that make one name at once: the second is refused, never written into the first
            store.templates_add(Ctx({"name": "twin", "base": "linux", "description": "First"}))
            real = store.templates
            with patch.object(store, "templates", lambda: {k: v for k, v in real().items() if k != "twin"}):   # its look came first
                with self.assertRaises(store.Fail) as e:
                    store.templates_add(Ctx({"name": "twin", "base": "linux", "description": "Second"}))
            self.assertEqual(e.exception.code, 409)
            self.assertEqual(store._definition("twin")["description"], "First")
            self.assertFalse([f for f in os.listdir(store.CUSTOM_DIR) if f.endswith(".tmp")])

    def test_one_made_from_a_moved_in_template_keeps_its_familys_saved_configs(self):
        """Re-audit 12-14, D-N2: a moved-in template with a built-in's name says nothing of saved configs; the family's
        ways are used for it (devdefs), and for a new one made from it."""
        import devdefs
        from unittest.mock import patch
        os.makedirs(store.CUSTOM_DIR)
        with open(os.path.join(store.CUSTOM_DIR, "vios.yaml"), "w") as f:
            f.write("kind: qemu\ndisplay:\n  name: vIOS\n  description: My vIOS\ndefaults:\n  cpu: 1\n  ethernet: 4\n  ram: 2048\n")
        with patch.object(store.imagepaths, "IMAGES_ROOT", os.path.join(self.root, "img")):
            store.templates_add(Ctx({"name": "myvios", "base": "vios", "description": "Mine"}))
        made, built = store._custom_doc("myvios"), devdefs._load(devdefs.DEVICES / "vios.yaml")
        self.assertEqual((made.get("apply"), made.get("export")), (built["apply"], built["export"]))
        self.assertEqual(made["defaults"]["ram"], 2048)
        # and for one taken away as a file and imported under another name (patch review 12-20)
        store.templates_import(Ctx({"name": "theirvios", "yaml": store.templates_file(Ctx(q={"name": "vios"}))["text"]}))
        theirs = store._custom_doc("theirvios")
        self.assertEqual((theirs.get("apply"), theirs.get("export"), theirs["defaults"]["ram"]), (built["apply"], built["export"], 2048))

    def test_the_disk_name_comes_from_the_definition(self):
        os.makedirs(store.CUSTOM_DIR)
        with open(os.path.join(store.CUSTOM_DIR, "idebox.yaml"), "w") as f:
            f.write("kind: qemu\ndisplay:\n  name: Ide\n  description: Ide box\ndefaults:\n  qemu_options: -drive file=hda.qcow2,if=ide\n")
        self.assertEqual(store.qemu_disk_name("idebox"), "hda.qcow2")
        self.assertEqual(store.qemu_disk_name("linux"), "virtioa.qcow2")


class StagedOnTheImageDisk(unittest.TestCase):
    """Full review 12-06, D8: uploads were staged in /opt/unetlab/tmp and renamed into /var/lib/twinax/images: EXDEV
    when those are two filesystems. Staged under the image root now; a move across filesystems copies, syncs, renames."""
    def test_the_staging_folder_is_inside_the_image_root(self):
        self.assertTrue(store.UPLOAD_ROOT.startswith(store.imagepaths.IMAGES_ROOT.rstrip("/") + "/"))

    def test_a_move_across_filesystems_is_a_copy_then_a_rename(self):
        import errno
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, "a.part"), os.path.join(d, "hda.qcow2")
            with open(src, "wb") as f:
                f.write(b"disk" * 1000)
            real, seen = os.replace, []
            def replace(a, b):
                seen.append((a, b))
                if a == src:
                    raise OSError(errno.EXDEV, "Invalid cross-device link")
                return real(a, b)
            with patch.object(store.os, "replace", replace):
                store._move_in(src, dst)
            self.assertEqual(open(dst, "rb").read(), b"disk" * 1000)
            self.assertFalse(os.path.exists(src))
            self.assertEqual(sorted(os.listdir(d)), ["hda.qcow2"])
            self.assertEqual(seen[-1], (dst + ".twinax-copy", dst))


class Icons(unittest.TestCase):
    def test_validation(self):
        self.assertEqual(store.validate_icon("a.png", PNG), "image/png")
        self.assertEqual(store.validate_icon("a.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0"/></svg>'), "image/svg+xml")
        bad = [("a.png", b"GIF89a"), ("a.png", b""), ("a.png", PNG + b"0" * 600000), ("a.gif", PNG), ("../a.png", PNG), ("a.svg", b"<html/>"),
               ("a.svg", b"<svg><script>alert(1)</script></svg>"), ("a.svg", b"<svg><SCRIPT src=x></SCRIPT></svg>"),
               ("a.svg", b'<svg onload="x()"></svg>'), ("a.svg", b"<svg><rect onclick = 'x'/></svg>"),
               ("a.svg", b'<svg><a href="javascript:x()"/></svg>'), ("a.svg", b"\xff\xfe<svg>")]
        for name, data in bad:
            with self.subTest(name=name), self.assertRaises(store.Fail):
                store.validate_icon(name, data)

    def test_upload_list_get_and_delete(self):
        with tempfile.TemporaryDirectory() as root:
            old = store.icon_dir
            store.icon_dir = lambda: root
            try:
                store.icon_upload(Ctx({"name": "fw.png", "data": base64.b64encode(PNG).decode()}))
                with self.assertRaises(store.Fail):
                    store.icon_upload(Ctx({"name": "fw.png", "data": base64.b64encode(PNG).decode()}))
                with self.assertRaises(store.Fail):
                    store.icon_upload(Ctx({"name": "x.png", "data": "not base64!"}))
                self.assertEqual([i["name"] for i in store.icon_list(Ctx())], ["fw.png"])
                c = Ctx(q={"name": "fw.png"})
                self.assertIs(store.icon_get(c), fake_core.SENT)
                self.assertEqual(c.reply[1]["ctype"], "image/png")
                store.icon_delete(Ctx({"name": "fw.png"}))
                self.assertEqual(store.icon_list(Ctx()), [])
            finally:
                store.icon_dir = old


class ReviewOfTheFixesD(WithoutEveNg):
    """Review of the full review's fixes, D10 (a hand-edited definition failed the whole catalogue; a value the writer
    cannot write was a 500) and D14 (an upload begun before the update was orphaned in the old staging folder)."""
    def setUp(self):
        super().setUp()
        from unittest.mock import patch
        import devdefs
        self.admin = os.path.join(self.root, "admin-devices")
        os.makedirs(self.admin)
        x = patch.object(devdefs, "CUSTOM", __import__("pathlib").Path(self.admin))
        x.start()
        self.addCleanup(x.stop)

    def test_a_definition_missing_a_section_is_left_out_never_the_whole_catalogue(self):
        with open(os.path.join(self.admin, "broken.yaml"), "w") as f:
            f.write("display:\n  name: Broken\n")                      # no kind, no defaults
        t = store.templates()
        self.assertIn("linux", t)
        self.assertNotIn("broken", t)
        self.assertIsNone(store._definition("broken"))

    def test_a_row_says_what_a_device_of_the_type_takes(self):
        """Owner 12-25: the store shows each image's CPUs and memory, from its definition; a value that is no whole
        number above 0 (an admin's own file) is shown as nothing, never as a wrong number."""
        with open(os.path.join(self.admin, "oddbox.yaml"), "w") as f:
            f.write("kind: qemu\ndisplay:\n  name: Odd\n  description: Odd box\ndefaults:\n  cpu: lots\n  ram: -5\n")
        t = store.templates()
        self.assertEqual((t["vjunosswitch"]["cpu"], t["vjunosswitch"]["ram"]), (4, 5120))
        self.assertEqual((t["oddbox"]["cpu"], t["oddbox"]["ram"]), (None, None))
        self.assertEqual([store._whole(v) for v in ("2", " 8 ", 0, "1.5", None, True)], [2, 8, None, None, None, None])

    def test_a_value_the_writer_cannot_keep_is_a_400_naming_it(self):
        with self.assertRaises(FakeFail) as e:
            store.templates_import(Ctx({"name": "floaty", "yaml": GOOD + "ratio: 1.5\n"}))
        self.assertEqual(e.exception.code, 400)
        self.assertIn("ratio", e.exception.msg)


class DeviceNote(unittest.TestCase):
    setUp = WithoutEveNg.setUp                       # its folders only, not its tests again
    def test_a_definitions_note_is_in_its_row(self):
        """vQFX parked 12-09 (owner): the note in devices/vqfxre.yaml reaches store.templates(); other devices have none."""
        t = store.templates()
        self.assertTrue(t["vqfxre"]["note"].startswith("Not yet supported"))
        self.assertEqual(t["viosl2"]["note"], "")


if __name__ == "__main__":
    unittest.main()

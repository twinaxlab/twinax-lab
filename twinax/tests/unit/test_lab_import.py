import io, os, sys, tarfile, tempfile, types, unittest, zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.EXTRA_ROUTES = {}
fake_core.ADDONS = "/opt/unetlab/addons"
fake_core.DATA = "/nonexistent"


class FakeFail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


fake_core.Fail = FakeFail
_previous_core = sys.modules.pop("core", None)
sys.modules["core"] = fake_core
import importlib.util  # noqa: E402
spec = importlib.util.spec_from_file_location("store_lab_import", os.path.join(os.path.dirname(__file__), "..", "..", "store.py"))
store = importlib.util.module_from_spec(spec)   # a private copy: other tests bind the shared one to their own fake core
spec.loader.exec_module(store)
sys.modules.pop("core", None)
if _previous_core is not None:
    sys.modules["core"] = _previous_core

UNL = b'<?xml version="1.0"?><lab name="x"><topology><nodes/></topology></lab>'


def make_zip(members):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, d in members:
            z.writestr(n, d)
    return b.getvalue()


def make_tar(members, link=None):
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        for n, d in members:
            i = tarfile.TarInfo(n)
            i.size = len(d)
            t.addfile(i, io.BytesIO(d))
        if link:
            i = tarfile.TarInfo(link)
            i.type, i.linkname = tarfile.SYMTYPE, "/etc/passwd"
            t.addfile(i)
    return b.getvalue()


class Archives(unittest.TestCase):
    def test_plain_zip_and_tar(self):
        self.assertEqual(store.extract_labs(UNL), [("lab", UNL)])
        z = store.extract_labs(make_zip([("a/one.yaml", UNL), ("two.UNL", UNL), ("readme.txt", b"hi"), ("docker-compose.yaml", b"services: {}\n")]))
        self.assertEqual([n for n, _ in z], ["one.yaml", "two.UNL"])
        t = store.extract_labs(make_tar([("x/lab.yaml", UNL), ("junk.bin", b"1")], link="evil.yaml"))
        self.assertEqual([n for n, _ in t], ["lab.yaml"])

    def test_zip_slip_and_absolute_paths_rejected(self):
        for name in ("../evil.yaml", "a/../../evil.yaml", "/etc/evil.yaml", "C:/evil.yaml", "a\\..\\evil.yaml"):
            with self.subTest(name=name), self.assertRaises(store.Fail):
                store.extract_labs(make_zip([(name, UNL)]))
            with self.subTest(tar=name), self.assertRaises(store.Fail):
                store.extract_labs(make_tar([(name, UNL)]))

    def test_size_cap_and_empty(self):
        with self.assertRaises(store.Fail) as e:
            store.extract_labs(b"x" * 11, cap=10)
        self.assertEqual(e.exception.code, 413)
        with self.assertRaises(store.Fail) as e:
            store.extract_labs(make_zip([("a.yaml", UNL), ("big.dat", b"0" * 5000)]), cap=3000)
        self.assertEqual(e.exception.code, 413)
        with self.assertRaises(store.Fail):
            store.extract_labs(make_zip([("readme.txt", b"hi")]))


class MissingImages(unittest.TestCase):
    def test_detection_per_type(self):
        with tempfile.TemporaryDirectory() as a:
            for d in ("qemu/vios-1", "iol/bin", "dynamips"):
                os.makedirs(f"{a}/{d}")
            open(f"{a}/iol/bin/i86.bin", "w").close()
            open(f"{a}/dynamips/c7200.image", "w").close()
            open(f"{a}/qemu/vios-1/virtioa.qcow2", "w").close()
            nodes = {"1": {"type": "qemu", "image": "vios-1", "name": "R1", "template": "vios"},
                     "2": {"type": "qemu", "image": "vios-2", "name": "R2", "template": "vios"},
                     "3": {"type": "qemu", "image": "vios-2", "name": "R3"},
                     "4": {"type": "iol", "image": "i86.bin", "name": "I1"}, "5": {"type": "iol", "image": "i87.bin", "name": "I2"},
                     "6": {"type": "dynamips", "image": "c7200.image", "name": "D1"}, "7": {"type": "dynamips", "image": "c3725.image", "name": "D2"},
                     "8": {"type": "docker", "image": "alpine:3.20", "name": "C1"}, "9": {"type": "docker", "image": "nginx", "name": "C2"},
                     "10": {"type": "docker", "image": "frr:latest", "name": "C3"}, "11": {"type": "vpcs", "name": "PC"},
                     "12": {"type": "qemu", "image": "../x", "name": "bad"}}
            rows = {(r["type"], r["image"]): r for r in store.lab_images(nodes, a, {"alpine:3.20", "nginx:latest", "frr"})}
        self.assertEqual({k: r["installed"] for k, r in rows.items()},
                         {("qemu", "vios-1"): True, ("qemu", "vios-2"): False, ("iol", "i86.bin"): True, ("iol", "i87.bin"): False,
                          ("dynamips", "c7200.image"): True, ("dynamips", "c3725.image"): False,
                          ("docker", "alpine:3.20"): True, ("docker", "nginx"): True, ("docker", "frr:latest"): True})
        self.assertEqual(rows[("qemu", "vios-2")]["nodes"], ["R2", "R3"])

    def test_twinax_image_folder_first_and_eves_while_it_is_there(self):
        """DEC-A item 3: an image moved to twinax's folder (or uploaded there) is installed; one still only in EVE's too."""
        with tempfile.TemporaryDirectory() as t:
            new, old = f"{t}/twinax", f"{t}/addons"
            for d in (f"{new}/qemu/vios-1", f"{new}/iol/bin", f"{new}/dynamips", f"{old}/qemu/vios-2", f"{old}/iol/bin"):
                os.makedirs(d)
            for f in (f"{new}/iol/bin/i86.bin", f"{new}/dynamips/c7200.image", f"{old}/iol/bin/i87.bin", f"{new}/qemu/vios-1/virtioa.qcow2",
                      f"{old}/qemu/vios-2/hda.qcow2"):
                open(f, "w").close()
            os.makedirs(f"{new}/qemu/vios-3")                       # a download that failed left it empty: not installed (G5)
            nodes = {"1": {"type": "qemu", "image": "vios-1"}, "2": {"type": "qemu", "image": "vios-2"}, "3": {"type": "qemu", "image": "vios-3"},
                     "4": {"type": "iol", "image": "i86.bin"}, "5": {"type": "iol", "image": "i87.bin"}, "6": {"type": "iol", "image": "i88.bin"},
                     "7": {"type": "dynamips", "image": "c7200.image"}, "8": {"type": "dynamips", "image": "c3725.image"},
                     "9": {"type": "iol", "image": "../bin/i86.bin"}}
            got = {(r["type"], r["image"]): r["installed"] for r in store.lab_images(nodes, old, set(), root=new)}
            self.assertEqual(got, {("qemu", "vios-1"): True, ("qemu", "vios-2"): True, ("qemu", "vios-3"): False, ("iol", "i86.bin"): True,
                                   ("iol", "i87.bin"): True, ("iol", "i88.bin"): False, ("dynamips", "c7200.image"): True,
                                   ("dynamips", "c3725.image"): False})
            import shutil
            shutil.rmtree(old)                                        # EVE gone: only twinax's folder is read
            got = {(r["type"], r["image"]): r["installed"] for r in store.lab_images(nodes, old, set(), root=new)}
            self.assertEqual((got[("qemu", "vios-2")], got[("iol", "i87.bin")], got[("iol", "i86.bin")]), (False, False, True))



if __name__ == "__main__":
    unittest.main()

"""F75: the image store says whether its index is complete, old, unavailable or not set up, and still lists the installed
images; F63: products whose icon names no category get one from curated words, and no product is lost by it."""
import importlib.util, os, sys, tempfile, types, unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path.insert(0, ROOT)


class Fail(Exception):
    def __init__(self, code=500, msg=""):
        super().__init__(msg)
        self.code = code


def load_store():
    fake = types.ModuleType("core")
    fake.EXTRA_ROUTES, fake.Fail = {}, Fail
    fake.__getattr__ = lambda name: mock.MagicMock()
    prev = sys.modules.pop("core", None)
    sys.modules["core"] = fake
    try:
        spec = importlib.util.spec_from_file_location("store_index_state_test", os.path.join(ROOT, "store.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
    finally:
        sys.modules.pop("core", None)
        if prev is not None:
            sys.modules["core"] = prev
    return m, fake


ITEM = {"id": 1, "type": "qemu", "name": "vios-15.9", "metadata": {"install_path": "/nowhere/"}}


class IndexState(unittest.TestCase):
    def setUp(self):
        self.store, self.core = load_store()
        self.store.templates = lambda: {}
        self.store.naming = lambda: {}
        self.store.source_entries = lambda: []                 # the image sources have their own tests (test_imagesources)
        self.core.jobs = {}
        self.core.images_installed = lambda: [{"type": "qemu", "name": "csr1000v-17.3", "mb": 900}]
        self.core.installed_path = lambda i: ""

    def answer(self):
        c = types.SimpleNamespace(q={"type": "qemu"})
        return self.store.catalogue(c)

    def names(self, out):
        return sorted(v["name"] for p in out["products"] for v in p["versions"])


    def test_an_image_run_here_is_marked_tested_and_no_other(self):
        self.core.images_installed = lambda: [{"type": "qemu", "name": n, "mb": 9} for n in ("csr1000v-17.3", "vyos-1.5-rolling-amd64", "vyos-1.4")]
        got = {v["name"]: v.get("tested") for p in self.answer()["products"] for v in p["versions"]}
        self.assertEqual(got, {"vyos-1.5-rolling-amd64": True, "vyos-1.4": None, "csr1000v-17.3": None})


    def test_an_installed_image_whose_name_no_start_takes_says_so(self):
        """Duet's round 3, BD3-03: it left the Add device list, unsaid, and the Images page went on calling it installed."""
        self.core.store_index = lambda: [ITEM]
        self.core.images_installed = lambda: [{"type": "qemu", "name": "test-1.0(1)", "mb": 1, "bad_name": "rename it"},
                                              {"type": "qemu", "name": "csr1000v-17.3", "mb": 1}]
        got = {v["name"]: v.get("bad_name") for p in self.answer()["products"] for v in p["versions"]}
        self.assertEqual(got, {"test-1.0(1)": "rename it", "csr1000v-17.3": None})


    def test_no_index_set_up_is_not_an_error(self):
        def none():
            raise Fail(503, "not installed")
        self.core.store_index = none
        out = self.answer()
        self.assertEqual(out["source"]["state"], "none")
        self.assertEqual(self.names(out), ["csr1000v-17.3"])                  # installed images are still listed





    def test_existing_fields_are_kept(self):
        self.core.store_index = lambda: [ITEM]
        self.assertTrue({"products", "vendors", "categories", "total_images", "source"} <= set(self.answer()))


class HostImages(unittest.TestCase):
    """Audit 12-02 (lead's rule): a container image is a lab image when a lab's device uses it or twinax installed it; any
    other image on the host is neither listed (look list row 5) nor removed through twinax lab. No filtering by name."""
    def setUp(self):
        self.store, self.core = load_store()
        self.tmp = tempfile.TemporaryDirectory()
        self.core.LABS = self.core.DATA = self.tmp.name
        os.makedirs(self.tmp.name + "/PFE")
        open(self.tmp.name + "/PFE/a.yaml", "w").write('<lab name="a"><topology><nodes>'
                                                      '<node id="1" type="docker" image="netbox/netbox:v4"/><node id="2" type="qemu" image="vios-15"/>'
                                                      '</nodes></topology></lab>')
        self.store.docker_present = lambda fresh=False: {"netbox/netbox:v4", "ghcr.io/ggml-org/llama.cpp:server", "alpine:3.20", "alpine:latest"}
        self.core.jobs, self.core.store_index, self.core.images_installed = {}, (lambda: []), (lambda: [])
        self.core.need_admin = lambda u: None
        self.store.source_entries = lambda: []
        self.ran = []
        self.core.subprocess = types.SimpleNamespace(run=lambda cmd, **k: (self.ran.append(cmd), types.SimpleNamespace(returncode=0, stderr="", stdout=""))[1])

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_lab_images_can_be_removed(self):
        out = self.store.catalogue(types.SimpleNamespace(q={"type": "docker"}))
        host = {v["name"] for p in out["products"] for v in p["versions"] if v["installed"]}
        self.assertEqual(host, {"netbox/netbox:v4", "alpine:3.20"})
        with self.assertRaises(Fail):
            self.store.docker_remove(types.SimpleNamespace(user={}, body={"image": "ghcr.io/ggml-org/llama.cpp:server"}))
        self.assertEqual(self.ran, [])                                           # docker rmi never ran
        self.store.docker_remove(types.SimpleNamespace(user={}, body={"image": "netbox/netbox:v4"}))
        self.assertEqual(self.ran[0][-2:], ["rmi", "netbox/netbox:v4"])

    def test_every_way_to_write_an_image_is_kept_under_the_name_the_store_lists(self):
        self.core.subprocess.Popen, self.core.subprocess.STDOUT = (lambda *a, **k: types.SimpleNamespace(poll=lambda: 0)), None
        for image in ("busybox:2", "library/busybox:2", "docker.io/busybox:2", "docker.io/library/busybox:2"):
            with self.subTest(image):
                self.assertEqual(self.store.docker_pull(types.SimpleNamespace(user={}, body={"image": image}))["name"], "busybox:2")
                self.assertEqual(self.store.got_here(), {"busybox:2"})

    def test_an_image_installed_here_is_listed_once_per_product_and_can_be_removed(self):
        """Look list row 5: alpine stood twice; and an image just downloaded, used by no lab yet, could not be removed."""
        self.core.subprocess.Popen, self.core.subprocess.STDOUT = (lambda *a, **k: types.SimpleNamespace(poll=lambda: 0)), None
        ask = lambda image: types.SimpleNamespace(user={}, body={"image": image})
        self.store.docker_pull(ask("alpine:latest"))
        products = self.store.catalogue(types.SimpleNamespace(q={"type": "docker"}))["products"]
        alpine = [p for p in products if p["key"] == "alpine"]
        self.assertEqual([(p["product"], sorted(v["version"] for v in p["versions"]), p["installed"]) for p in alpine], [("Alpine Linux host", ["3.20", "latest"], 2)])
        self.assertEqual(len({(p["key"], p["type"]) for p in products}), len(products))
        self.store.docker_remove(ask("alpine:latest"))
        self.assertEqual(self.store.got_here(), set())
        open(self.store._got_file(), "w").write("{broken")                         # a hostile file: nothing is ours, nothing fails
        self.assertEqual(self.store.got_here(), set())


class Categories(unittest.TestCase):
    def setUp(self):
        self.store, _ = load_store()

    def test_curated_words_give_a_category(self):
        cat = self.store.category_of
        for product, key, want in (("FortiGate VM", "fortinet", "Firewalls"), ("Juniper vSRX", "vsrx", "Firewalls"),
                                   ("Cisco vIOS Router", "vios", "Routers"), ("MikroTik CHR", "mikrotik", "Routers"),
                                   ("Arista vEOS", "veos", "Switches"), ("Cisco NX-OSv 9000", "nxosv9k", "Switches"),
                                   ("F5 BIG-IP LTM", "bigip", "Load balancers"), ("Cisco SD-WAN vEdge", "vedge", "SD-WAN and WAN"),
                                   ("Kali Linux", "kali", "Security tools"), ("Windows 10", "win", "Hosts"), ("Ubuntu Server", "linux", "Servers"),
                                   ("Mystery appliance", "mystery", "Other")):
            self.assertEqual(cat({"product": product, "icon": ""}, key), want, product)
        self.assertEqual(cat({"product": "Anything", "icon": "Router.png"}, "x"), "Routers")    # the icon still decides first

    def test_no_word_matches_inside_another_word(self):
        self.assertEqual(self.store.category_of({"product": "Maxwell appliance", "icon": ""}, "maxwell"), "Other")   # not "mx"
        self.assertEqual(self.store.category_of({"product": "Compute node", "icon": ""}, "compute"), "Other")        # not "pc"

    def test_no_product_is_lost_by_a_category(self):
        s, core = load_store()
        s.templates, s.naming = (lambda: {}), (lambda: {})
        s.source_entries = lambda: []
        core.jobs, core.installed_path = {}, (lambda i: "")
        names = ["vios-15", "fortinet-7", "veos-4", "bigip-16", "mystery-1", "kali-2024", "win-10", "linux-ubuntu"]
        core.images_installed = lambda: [{"type": "qemu", "name": n, "mb": 1} for n in names]
        out = s.catalogue(types.SimpleNamespace(q={"type": "qemu"}))
        self.assertEqual(sum(len(p["versions"]) for p in out["products"]), len(names))
        self.assertEqual(out["categories"][-1], "Other")                       # the catch-all comes last


if __name__ == "__main__":
    unittest.main()

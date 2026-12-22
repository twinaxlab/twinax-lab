"""F26/F42: the store's vendor list is curated: no file names, extensions, registry hosts or two-letter fragments;
an unknown maker is "Other"; every product sits under exactly one vendor."""
import importlib.util, os, sys, types, unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path.insert(0, ROOT)
# store imports core, whose import makes the server's folders: a private copy of store on a stand-in core (the pattern
# of test_catalogue), so this test touches nothing outside its process
fake_core = types.ModuleType("core")
fake_core.EXTRA_ROUTES, fake_core.Fail = {}, type("Fail", (Exception,), {})
fake_core.__getattr__ = lambda name: mock.MagicMock()
_prev = sys.modules.pop("core", None)
sys.modules["core"] = fake_core
spec = importlib.util.spec_from_file_location("store_under_test", os.path.join(ROOT, "store.py"))
store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store)
sys.modules.pop("core", None)
if _prev is not None:
    sys.modules["core"] = _prev


class Vendors(unittest.TestCase):
    def test_known_words_give_the_vendor(self):
        self.assertEqual(store.vendor_clean("Juniper-2D-VSRX-S.svg"), "Juniper")
        self.assertEqual(store.vendor_clean("", "vsrx-23.1"), "Juniper")
        self.assertEqual(store.vendor_clean("Fortinet", "FortiGate VM"), "Fortinet")
        self.assertEqual(store.vendor_clean("", "frrouting/frr:v8.4.1"), "FRRouting")

    def test_unknown_or_junk_is_other_never_a_fragment(self):
        for raw, name in (("Ghcr.Io", "ghcr.io/ggml-org/llama.cpp"), ("Tc", "tc-thing"), ("Rg", ""), ("Ccie", ""), ("omniai-api", "omniai-api:latest")):
            v = store.vendor_clean(raw, name)
            self.assertEqual(v, store.OTHER, (raw, name, v))

    def test_every_curated_vendor_reads_like_a_name(self):
        for v in set(store.VENDORS.values()):
            self.assertNotRegex(v, r"\.(svg|png|bin|qcow2|img)$|^[A-Za-z]{1,2}$|/|\\.io\b", v)


if __name__ == "__main__":
    unittest.main()

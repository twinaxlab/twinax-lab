"""Brief L6d in lane L6c's config runner (comes with docs/briefs/eve-removal-L6d-cfgrunner.patch): a device made of several
VMs applies and exports its configuration the way its control part's family does (vMX: the VCP's, vQFX: the RE's,
SR OS: the CPM's)."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import cfgrunner, devdefs


class Methods(unittest.TestCase):
    def test_a_bundle_uses_its_control_parts_methods(self):
        for bundle, family in (("vmxpair", "vmxvcp"), ("vqfxpair", "vqfxre"), ("timosdist", "timoscpm")):
            self.assertEqual(cfgrunner.methods(bundle), cfgrunner.methods(family))
            self.assertNotEqual(cfgrunner.methods(bundle)[0].get("kind"), "none")
            self.assertEqual(cfgrunner._definition(bundle), devdefs.get(family, "GenuineIntel"))
        self.assertEqual(cfgrunner.methods("vios"), (devdefs.apply_method("vios"), devdefs.export_method("vios")))


if __name__ == "__main__":
    unittest.main()

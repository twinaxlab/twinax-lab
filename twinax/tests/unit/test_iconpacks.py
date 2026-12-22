import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import iconpacks as ip


class IconPacks(unittest.TestCase):
    def test_messy_names_come_out_clean(self):
        self.assertEqual(ip.clean_file("Cisco Router (Core)_v2.SVG"), "cisco-router-core-v2.svg")
        self.assertEqual(ip.clean_file("../../etc/passwd.png"), "passwd.png")
        self.assertEqual(ip.clean_file("___.png"), "icon.png")
        self.assertIsNone(ip.clean_file("notes.txt"))
        self.assertEqual(ip.clean_pack("  My Cisco Pack!! "), "my-cisco-pack")
        with self.assertRaises(ValueError):
            ip.clean_pack("***")

    def test_names_never_collide(self):
        out, skipped = ip.plan([("Router.svg", b"a"), ("router.SVG", b"b"), ("readme.md", b"c")], existing={"router-2.svg"})
        self.assertEqual([n for n, _ in out], ["router.svg", "router-3.svg"])
        self.assertEqual(skipped, [("readme.md", "only .svg and .png files")])

    def test_device_kinds_match_by_name(self):
        names = ["core-router.svg", "access-switch.svg", "l3-switch.svg", "fw.svg", "pc.png", "cloud.svg"]
        self.assertEqual(ip.match("router", names), "core-router.svg")
        self.assertEqual(ip.match("switch", names), "access-switch.svg")
        self.assertEqual(ip.match("firewall", names), "fw.svg")
        self.assertEqual(ip.match("client", names), "pc.png")
        self.assertIsNone(ip.match("laptop", names))


if __name__ == "__main__":
    unittest.main()

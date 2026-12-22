"""F42: the host network list is what the host reports (its pnet bridges, what is behind each), labelled for people; the
stored id is never renamed; a bridge with nothing behind it is listed and marked so; no fixed list of ten."""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import hostnets


def fake_sysfs(bridges):
    """bridges: {name: [members]} -> a /sys/class/net copy with bridge/ and brif/ folders."""
    d = tempfile.mkdtemp()
    for b, members in bridges.items():
        os.makedirs(os.path.join(d, b, "bridge"))
        os.makedirs(os.path.join(d, b, "brif"))
        for m in members:
            open(os.path.join(d, b, "brif", m), "w").close()
    os.makedirs(os.path.join(d, "eth0"))                    # not a bridge: never listed
    return d


class HostNets(unittest.TestCase):
    def test_what_the_host_has_in_order_with_labels_and_ids_kept(self):
        d = fake_sysfs({"pnet0": ["eth0", "vunl0_1_0"], "pnet2": [], "pnet9": [], "pnet10": ["eth1"]})
        got = hostnets.networks(d, addr=lambda: {"pnet0": ["192.168.10.222/24"], "pnet9": ["172.29.129.254/24"]}, nat_if="pnet9")
        self.assertEqual([n["id"] for n in got], ["pnet0", "pnet2", "pnet9", "pnet10"])     # numeric order, what exists only
        by = {n["id"]: n for n in got}
        self.assertEqual(by["pnet0"]["label"], "Bridged to eth0 (pnet0)")                   # a device's tap is not "the network"
        self.assertIn("192.168.10.222/24", by["pnet0"]["detail"])
        self.assertEqual(by["pnet2"], {"id": "pnet2", "label": "Not connected (pnet2)", "detail": "nothing is bridged into it on this machine", "usable": False})
        self.assertTrue(by["pnet9"]["label"].startswith("NAT to the internet"))
        self.assertTrue(by["pnet10"]["usable"])

    def test_no_bridges_or_no_sysfs_is_an_empty_list(self):
        self.assertEqual(hostnets.networks(fake_sysfs({}), addr=lambda: {}), [])
        self.assertEqual(hostnets.networks("/nonexistent-sysfs", addr=lambda: {}), [])

    def test_ip_failing_still_lists_the_bridges(self):
        got = hostnets.networks(fake_sysfs({"pnet0": ["eth0"]}), addr=lambda: {})
        self.assertEqual(got[0]["label"], "Bridged to eth0 (pnet0)")


if __name__ == "__main__":
    unittest.main()

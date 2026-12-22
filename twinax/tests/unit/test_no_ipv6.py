"""The host's own IPv6 is never used on a lab's tap, bridge or tunnel (user, 2026-11-29): its kernel sent router
solicitations and listener reports to every device on a link (part 12's Fable session). Off before each is up."""
import os, shutil, sys, tempfile, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import linkend, net

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"


class Switch(unittest.TestCase):
    def setUp(self):
        self.conf = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.conf, True)

    def put(self, dev, val):
        os.makedirs(os.path.join(self.conf, dev))
        open(os.path.join(self.conf, dev, "disable_ipv6"), "w").write(val)

    def test_turns_it_off(self):
        self.put("vunl1_2_0", "0\n")
        self.assertTrue(linkend.no_ipv6("vunl1_2_0", self.conf))
        self.assertEqual(open(os.path.join(self.conf, "vunl1_2_0", "disable_ipv6")).read(), "1")

    def test_already_off_is_not_written(self):
        self.put("nb5", "1\n")
        with patch("builtins.open", wraps=open) as o:
            self.assertTrue(linkend.no_ipv6("nb5", self.conf))
        self.assertTrue(all("w" not in (c.args[1:2] or ("r",))[0] for c in o.call_args_list))

    def test_no_interface_or_no_ipv6_never_raises(self):
        self.assertFalse(linkend.no_ipv6("gone0", self.conf))


class Agent(unittest.TestCase):
    """Every interface the agent makes gets it before its `up` (a tunnel gives a bridge carrier at once)."""

    def setUp(self):
        self.log = []

        def run(cmd):
            self.log.append(cmd)
            if cmd[:4] == ["ip", "-o", "link", "show"]:
                return 0, ""
            if cmd[:2] == ["ip", "route"]:
                return 0, "198.51.100.2 dev eth0 src 198.51.100.1 uid 0"
            return 0, ""
        self.net = net.Net(run)
        p = patch.object(linkend, "no_ipv6", lambda dev, *a: self.log.append(["v6", dev]) or True)
        p.start()
        self.addCleanup(p.stop)

    def off_before_up(self, dev):
        v6 = [i for i, c in enumerate(self.log) if c == ["v6", dev]]
        up = [i for i, c in enumerate(self.log) if c[:3] == ["ip", "link", "set"] and dev in c and c[-1] == "up"]
        self.assertTrue(v6, f"{dev}: IPv6 never turned off")
        if up:
            self.assertLess(v6[0], up[0], f"{dev}: up before its IPv6 was off")

    def test_bridge(self):
        self.net.ensure_bridge("nb7", existing=set())
        self.off_before_up("nb7")

    def test_tap(self):
        self.net.ensure_tap("nt0a1b2c3d0200", "nb7", existing=set())
        self.off_before_up("nt0a1b2c3d0200")

    def test_container_port(self):
        self.net.ensure_veth("nt0a1b2c3d0300", "nb7", "twinax-0a1b2c3d-3", "eth0", existing=set())
        self.assertIn(["v6", "nt0a1b2c3d0300"], self.log)

    def test_device_wiring_taps_and_network(self):
        e = {"lab": LAB, "node": 2, "type": "qemu", "ports": [{"iface": 0, "net_vni": 4242}, {"iface": 1, "net_vni": 4243}]}
        self.net.wire(e)
        for dev in (net.port_tap(e, 0), net.port_tap(e, 1), net.bridge_name(4242), net.bridge_name(4243)):
            self.off_before_up(dev)

    def test_tunnel(self):
        with patch.object(self.net, "route_to", lambda peer: ("198.51.100.1", "eth0")):
            self.assertEqual(self.net.ensure_vxlan(4242, ["198.51.100.2"], "nb4242", existing=set()), [])
        self.off_before_up(net.vxlan_name(4242))


if __name__ == "__main__":
    unittest.main()

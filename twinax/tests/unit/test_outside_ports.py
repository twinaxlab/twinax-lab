"""Engine step 6, plan Tasks 5 and 6: outside networks are named by a tag, each machine says which bridge carries which
tag (a device with an outside cable goes only where its tag is offered), and a device starts with its type's default
number of ports; cabling past what a running device has needs it stopped, said before anything changes."""
import os, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import autoplace, net, outside
from test_autoplace import d, m, plan, skip
from test_devtypes import FILES, FIX, LAB, TPL
import devtypes


def sysfs(**devs):
    """A stand-in /sys/class/net: name -> True for a bridge."""
    root = tempfile.mkdtemp()
    for name, bridge in devs.items():
        os.makedirs(os.path.join(root, name, "bridge") if bridge else os.path.join(root, name))
    return root


def route(dev):
    return lambda cmd: (0, f"default via 192.0.2.1 dev {dev} proto dhcp\n") if cmd[:3] == ["ip", "-4", "-o"] else (0, "")


class Machine(unittest.TestCase):
    def test_a_machine_says_which_bridge_carries_which_tag(self):
        d_ = tempfile.mkdtemp()
        f = os.path.join(d_, "outside.json")
        with open(f, "w") as fh:
            fh.write('{"lab-uplink": "br1", "bad tag!": "x"}')
        got = outside.report(f, route("br0"), sysfs(br0=True, br1=True))
        self.assertEqual(got, [{"tag": "default", "iface": "br0", "usable": True}, {"tag": "lab-uplink", "iface": "br1", "usable": True}])

    def test_a_default_route_on_a_plain_interface_is_never_bridged_by_twinax(self):
        [row] = outside.report("/nonexistent", route("eth0"), sysfs(eth0=False))
        self.assertEqual((row["tag"], row["usable"]), ("default", False))
        self.assertIn("this machine's own interface is never put into one", row["why"])
        self.assertIsNone(outside.bridge_for("default", [row]))

    def test_the_masters_eve_bridges_carry_their_tags(self):
        got = outside.report("/nonexistent", route("eth0"), sysfs(pnet0=True, pnet3=True, eth0=False), eve_pnets=True)
        self.assertEqual({r["tag"]: r["iface"] for r in got}, {"default": "pnet0", "pnet3": "pnet3"})


class Lab(unittest.TestCase):
    VIEW = {"nodes": {1: {"interfaces": {0: {"network_id": 5}, 1: {"network_id": 6}, 2: {"network_id": 7}}}},
            "networks": {5: {"type": "pnet0"}, 6: {"type": "pnet1"}, 7: {"type": "bridge"}}}

    def test_cloud_networks_are_tags(self):
        self.assertEqual(outside.tags_of_node(self.VIEW, 1), ["default", "pnet1"])
        self.assertEqual(outside.tags_of_node(self.VIEW, 1, {"pnet1": "uplink"}), ["default", "uplink"])
        self.assertIsNone(outside.tag_of({"type": "bridge"}))

    def test_the_launch_spec_carries_the_tag_instead_of_a_tunnel(self):
        ports = [{"iface": i, "net_vni": 9, "net_remotes": ["10.0.0.1"]} for i in (0, 1, 2)]
        got = outside.annotate(ports, self.VIEW, 1, {"pnet1": "uplink"})
        self.assertEqual(got[0], {"iface": 0, "net_vni": None, "net_remotes": [], "outside": "default"})
        self.assertEqual(got[1]["outside"], "uplink")
        self.assertEqual(got[2], ports[2])                                       # a network inside the lab: as it was

    def test_a_running_device_started_without_a_tag_keeps_its_wiring_until_its_next_start(self):
        """Review 1, item 10: a member device on a cloud network, started before step 6 (a tunnel), lost it at the first refresh."""
        ports = [{"iface": 0, "net_vni": 9, "net_remotes": ["10.0.0.1"]}]
        started = [{"iface": 0, "net_vni": 9, "net_remotes": ["10.0.0.1"]}]
        self.assertEqual(outside.annotate(ports, self.VIEW, 1, started=started), ports)
        tagged = [{"iface": 0, "net_vni": None, "net_remotes": [], "outside": "default"}]
        self.assertEqual(outside.annotate(ports, self.VIEW, 1, started=tagged)[0]["outside"], "default")   # started with it: kept

    def test_the_agent_puts_the_port_on_its_bridge_for_the_tag(self):
        cmds = []
        n = net.Net(lambda c: (cmds.append(list(c)), (0, ""))[1], outside={"default": "br0"}.get)
        n.wire({"lab": LAB, "node": 1, "type": "qemu", "ports": [{"iface": 0, "outside": "default", "net_vni": None, "net_remotes": []},
                                                                  {"iface": 1, "outside": "nowhere", "net_vni": None, "net_remotes": []}]})
        self.assertIn(["ip", "link", "set", "dev", "nt9858adcd0100", "master", "br0"], cmds)
        self.assertIn(["ip", "link", "set", "dev", "nt9858adcd0101", "nomaster"], cmds)      # no bridge for it here: alone
        self.assertFalse(any(c[:3] == ["ip", "link", "add"] for c in cmds))                  # never a bridge of its own


class Placement(unittest.TestCase):
    UP = {"kvm": True, "outside": [{"tag": "default", "iface": "br0", "usable": True}]}
    PLAIN = {"kvm": True, "outside": [{"tag": "default", "iface": "eth0", "usable": False}]}

    def test_only_a_machine_that_offers_the_tag_is_chosen(self):
        dev = {**d(1), "outside": ["default"]}
        self.assertEqual(plan([dev], [m("s1", 8000, caps=self.PLAIN), m("s2", 4000, caps=self.UP)]), {1: "s2"})
        self.assertEqual(plan([dev], [m("s1", 8000, caps=self.PLAIN)]), {})
        self.assertEqual(plan([d(1)], [m("s1", 8000, caps=self.PLAIN)]), {1: "s1"})          # no outside cable: any machine

    def test_a_pin_to_a_machine_without_the_tag_is_one_sentence(self):
        why = skip([{**d(1), "outside": ["uplink"]}], [m("s1", 8000, caps=self.UP)], pins={1: "s1"})[1]
        self.assertIn("not on the outside network uplink", why)
        self.assertNotIn("/etc/", why)                                                # no backend file in a sentence


class PortCount(unittest.TestCase):
    def test_a_device_with_no_count_starts_with_its_types_default(self):
        s = devtypes.Store(tempfile.mkdtemp())
        devtypes.generate(s, [FIX])
        node = {"name": "SW", "type": "qemu", "template": "viosl2", "image": "viosl2-15.2", "cpu": "1", "ram": "1024", "console": "telnet", "interfaces": {}}
        t = devtypes.type_of(s, node)
        default = (t.get("interfaces") or {}).get("default")
        if not default:
            self.skipTest("the fixture type has no default count")
        got = devtypes.resolve(s, LAB, {"nodes": {2: node}, "networks": {}}, 2, 1, TPL, 32898, {"2": "m1"}, lambda x: "10.0.0.2", FILES)
        self.assertEqual(len(got["ports"]), int(default))


class CablePastThePorts(unittest.TestCase):
    def setUp(self):
        import test_cluster_wiring as W
        self.live = W.live
        self.view = {"nodes": {1: {"name": "R1", "type": "qemu", "ethernet": "2", "interfaces": {}},
                               2: {"name": "S2", "type": "iol", "ethernet": "1", "interfaces": {}}}, "networks": {}}
        self.lab = types.SimpleNamespace(tree=None)

    def check(self, op, running):
        with patch.object(self.live.unl, "view", lambda tree: self.view):
            self.live.check_ports(self.lab, op, running)

    def test_within_the_count_never_asks_a_stop_and_past_it_says_so_first(self):
        self.check({"op": "attach", "node": 1, "iface": 1, "network": 3}, {1})
        self.check({"op": "link", "a": {"node": 2, "iface": 48}, "b": {"node": 1, "iface": 0}, "network": 3}, {1, 2})   # IOL e0/3
        with self.assertRaises(self.live.Fail) as e:
            self.check({"op": "attach", "node": 1, "iface": 2, "network": 3}, {1})
        self.assertIn("started with 2 ports: stop it first", str(e.exception))
        self.check({"op": "attach", "node": 1, "iface": 5, "network": 3}, set())             # stopped: no restart needed at all


if __name__ == "__main__":
    unittest.main()

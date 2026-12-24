"""twinaxnames.py: every name twinax gives on a machine, one place for the master and the agents (engine spec section 9)."""
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import twinaxnames as n

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"


class Names(unittest.TestCase):
    def test_golden_names_and_their_reading_back(self):
        self.assertEqual(n.unit(LAB, 7), "twinax-9858adcd-7")
        self.assertEqual(n.parse_unit("twinax-9858adcd-7.service"), ("9858adcd", 7))
        self.assertIsNone(n.parse_unit("twinax-agent.service"))
        self.assertEqual(n.scope(1, LAB, 7), "twinax-1-9858adcd-7.scope")
        self.assertEqual(n.parse_scope("twinax-1-9858adcd-7.scope"), (1, "9858adcd", 7))
        self.assertEqual((n.eve_tap(1, 7, 2), n.eve_bridge(1, 3), n.tap(LAB, 7, 2), n.bridge(1234)), ("vunl1_7_2", "vnet1_3", "nt9858adcd0702", "nb1234"))
        self.assertEqual(n.parse_tap("nt9858adcd0702"), ("9858adcd", 7, 2))
        self.assertEqual(n.legacy_tap(7, 2), "nt7_2")
        self.assertIsNone(n.parse_tap("nt7_2"))
        self.assertEqual(n.vxlan(16000000), "nx16000000_0000")
        self.assertEqual(n.console_port(0, 0), 32768)
        self.assertEqual(n.console_port(1, 2), 32898)

    def test_every_interface_name_fits_linux_and_a_sweep_owns_only_its_own(self):
        for name in (n.eve_tap(n.MAX_TENANT, n.MAX_NODE, 99), n.tap(LAB, n.MAX_NODE, n.MAX_IFACE), n.bridge(16_000_000), n.vxlan(16_000_000)):
            self.assertLessEqual(len(name), 15, name)
        for kind, name in (("tap", n.tap(LAB, 3, 1)), ("tap", n.legacy_tap(3, 1)), ("bridge", n.bridge(9)), ("vxlan", n.vxlan(9))):
            self.assertTrue(n.OWNED[kind].fullmatch(name))
        for other in (n.eve_tap(1, 3, 1), "eth0", "docker0", n.eve_bridge(1, 2)):
            self.assertFalse(any(rx.fullmatch(other) for rx in n.OWNED.values()), other)

    def test_the_same_node_number_in_two_labs_never_shares_a_tap(self):
        """Open defect of 2026-11-27: nt<node>_<port> carried neither lab nor user, so two labs with a node 1 on one agent
        shared nt1_0. The name carries the lab now (as the unit's name does), and only that kind and the old one are a
        sweep's: never a bridge or a tunnel, whatever digits the lab id starts with."""
        other = "b1234567-0000-4000-8000-000000000001"           # all digits after a b: must never read as a bridge nb<digits>
        self.assertNotEqual(n.tap(LAB, 1, 0), n.tap(other, 1, 0))
        self.assertEqual(n.parse_tap(n.tap(other, 1, 0)), ("b1234567", 1, 0))
        for name in (n.tap(other, 1, 2), n.tap("12345678-0000-4000-8000-000000000001", 10, 10)):
            self.assertTrue(n.OWNED["tap"].fullmatch(name), name)
            self.assertFalse(n.OWNED["bridge"].fullmatch(name) or n.OWNED["vxlan"].fullmatch(name), name)
        self.assertEqual(n.tap(LAB.upper(), 1, 0), n.tap(LAB, 1, 0))      # one name whatever the case of the id
        with self.assertRaises(ValueError):
            n.tap(LAB, 1, n.MAX_IFACE + 1)

    def test_net_wires_a_running_device_on_the_name_it_was_started_with(self):
        import importlib
        net = importlib.import_module("net")
        e = {"lab": LAB, "node": 4, "ports": [{"iface": 0}]}
        self.assertEqual(net.port_tap(e, 0), "nt9858adcd0400")
        self.assertEqual(net.port_tap({**e, "legacy_taps": True}, 0), "nt4_0")
        self.assertEqual(net.Net.names({**e, "legacy_taps": True}), {"nt4_0"})

    def test_a_port_reads_back_as_the_pair_it_was_once_made_from_and_two_ports_never_share_one(self):
        # A2: ports are handed out per device (consoleports); what must be unique per device is made from pair(port)
        self.assertEqual(n.pair(n.console_port(1, 2)), (1, 2))                   # a device on its old number: what it had
        self.assertEqual(n.pair(n.console_port(n.MAX_TENANT, 127)), (n.MAX_TENANT, 127))
        self.assertEqual(len({n.pair(p) for p in range(32768, 65536)}), 65536 - 32768)
        self.assertEqual(n.MAX_NODE, 255)

    def test_the_modules_that_name_things_use_this_one(self):
        import importlib
        net = importlib.import_module("net")
        self.assertIs(net.OWNED, n.OWNED)
        self.assertEqual((net.tap_name(LAB, 7, 2), net.bridge_name(5)), (n.tap(LAB, 7, 2), n.bridge(5)))
        src = {f: open(os.path.join(HERE, "..", "..", f), encoding="utf-8").read() for f in ("core.py", "agent/launcher.py", "agent/net.py")}
        for f, text in src.items():
            self.assertNotRegex(text, r'f"(vunl|vnet|nt|nb|nx)\{', f)              # no name built by hand outside twinaxnames.py
            self.assertNotRegex(text, r'return f"twinax-\{', f)


if __name__ == "__main__":
    unittest.main()

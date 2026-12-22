"""Review 12-02 item 7: a member's lab bridges follow the master's own rule (agent/linkend.bridge_settings): the widest
forward mask the kernel takes (65535, else 65528), no multicast snooping, and no learning delay only for a network the
master says has two ports (net_ends 2, as EVE-NG's `count < 3`); before, members wrote 65528 and ageing 0 everywhere."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
import linkend, net
from unittest.mock import patch


class AgentBridges(unittest.TestCase):
    def make(self, refuse=("65535",), **kw):
        log = []
        def run(cmd):
            log.append(cmd)
            if cmd[:2] == ["sh", "-c"] and any(f"echo {v} " in cmd[2] for v in refuse):
                return 1, "Invalid argument"              # a stock kernel refuses the STP/pause/LACP bits
            return 0, ""
        with patch.object(linkend, "no_ipv6", lambda *a: True):
            net.Net(run).ensure_bridge("nb7", existing=set(), **kw)
        return [c[2] for c in log if c[:2] == ["sh", "-c"]]

    def test_a_stock_kernel_gets_65528_and_a_big_network_learns(self):
        w = self.make()
        self.assertIn("echo 65535 > /sys/class/net/nb7/bridge/group_fwd_mask", w)
        self.assertIn("echo 65528 > /sys/class/net/nb7/bridge/group_fwd_mask", w)
        self.assertIn("echo 0 > /sys/class/net/nb7/bridge/multicast_snooping", w)
        self.assertFalse([x for x in w if "ageing_time" in x])

    def test_a_patched_kernel_keeps_65535_and_two_ports_never_wait(self):
        w = self.make(refuse=(), small=True)
        self.assertNotIn("echo 65528 > /sys/class/net/nb7/bridge/group_fwd_mask", w)
        self.assertIn("echo 0 > /sys/class/net/nb7/bridge/ageing_time", w)

    def test_a_lab_bridge_forgets_no_address(self):
        self.assertEqual(linkend.bridge_settings(True)[-1], ("ageing_time", ("0",)))


if __name__ == "__main__":
    unittest.main()

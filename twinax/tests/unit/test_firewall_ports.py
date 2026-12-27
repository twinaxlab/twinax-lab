"""Audit M-43 (decision D-7) and M-53 (2026-12-04): only ufw got twinax's ports (firewalld hosts blocked the cable tunnels and
the listener), the console range was never opened, and live-move ports sat in the kernel's outgoing range."""
import json, os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
import host  # noqa: E402


class Firewall(unittest.TestCase):
    def setUp(self):
        self.restore = os.path.join(tempfile.mkdtemp(), "restore.json")

    def fake(self, tool, there=()):
        calls, has = [], {(r, p) for r in there for p in (True, False)}          # what firewalld holds: now, and permanent
        def run(cmd, timeout=20):
            calls.append(cmd)
            if cmd[:2] == ["ufw", "status"]:
                return 0, ("Status: active\n\nTo  Action  From\n" + "".join(f"{r}  ALLOW  Anywhere\n" for r in there)
                           if tool == "ufw" else "Status: inactive")
            if cmd[:2] == ["firewall-cmd", "--state"]:
                return (0, "running") if tool == "firewalld" else (1, "")
            q = next((c for c in cmd if c.startswith("--query-port=")), None)
            if q:
                return (0, "yes") if (q.split("=", 1)[1], "--permanent" in cmd) in has else (1, "no")
            if cmd[-1].startswith("--add-port="):
                has.add((cmd[-1].split("=", 1)[1], "--permanent" in cmd))
            return 0, ""
        return run, calls

    def test_firewalld_gets_every_port_now_and_after_a_reboot_and_loses_them_at_removal(self):
        run, calls = self.fake("firewalld")
        got = host.firewall_open(self.restore, [("32768-33023", "tcp")], run=run)
        self.assertIn(("firewalld", "4789/udp"), got)
        self.assertIn(("firewalld", "32768-33023/tcp"), got)
        self.assertIn(["firewall-cmd", "--permanent", "--add-port=8491/tcp"], calls)
        self.assertEqual(host.firewall_open(self.restore, [("32768-33023", "tcp")], run=run), [])   # once
        run2, calls2 = self.fake("firewalld")
        host.firewall_close(self.restore, run=run2)
        self.assertIn(["firewall-cmd", "--permanent", "--remove-port=4789/udp"], calls2)

    def test_a_rule_the_machine_had_is_never_recorded_as_ours(self):
        """Audit 12-13, E1-05: a port the admin had opened was recorded, and the removal took it away."""
        run, calls = self.fake("firewalld", there=("4789/udp",))
        got = host.firewall_open(self.restore, run=run)
        self.assertNotIn(("firewalld", "4789/udp"), got)
        self.assertNotIn(["firewall-cmd", "--permanent", "--add-port=4789/udp"], calls)
        self.assertIn(("firewalld", "8491/tcp"), got)
        run2, calls2 = self.fake("firewalld")
        host.firewall_close(self.restore, run=run2)
        self.assertFalse([c for c in calls2 if "4789/udp" in " ".join(c)], calls2)
        run, calls = self.fake("ufw", there=("49200:49299/tcp",))
        got = host.firewall_open(os.path.join(tempfile.mkdtemp(), "r.json"), run=run)
        self.assertNotIn(("ufw", "49200:49299/tcp"), got)
        self.assertIn(("ufw", "8491/tcp"), got)

    def test_a_rule_of_ours_that_is_gone_is_added_again_and_stays_ours(self):
        """Round 3, E1-N1: written down as ours and gone from the firewall (the older package's removal, a reset): never
        looked at again, so live moves and the tunnels' error correction to this machine stayed shut."""
        for tool, rule in (("firewalld", "49200-49299/tcp"), ("ufw", "49200:49299/tcp")):
            with self.subTest(tool):
                path = os.path.join(tempfile.mkdtemp(), "r.json")
                live = set()

                def run(cmd, timeout=20, live=live, tool=tool):
                    if cmd[:2] == ["ufw", "status"]:
                        return 0, "Status: active\n\nTo  Action  From\n" + "".join(f"{r}  {a}  Anywhere\n" for r, a in live) if tool == "ufw" else "Status: inactive"
                    if cmd[0] == "ufw":
                        (live.discard if "delete" in cmd else live.add)((cmd[3] if "delete" in cmd else cmd[2], "ALLOW"))
                        return 0, ""
                    if "--state" in cmd:
                        return 0, "running"
                    if cmd[0] == "systemctl":
                        return 0, "ActiveState=active"
                    op, r = cmd[-1].split("=", 1)
                    key = (r, "--permanent" in cmd)
                    if op == "--query-port":
                        return (0, "yes") if key in live else (1, "no")
                    (live.add if op == "--add-port" else live.discard)(key)
                    return 0, "success"
                host.firewall_open(path, run=run)
                whole = set(live)
                self.assertEqual(host.firewall_open(path, run=run), [])             # all there: nothing done
                for gone in ([x for x in whole if x[0] == rule], list(whole)):
                    live.difference_update(gone)
                    self.assertIn((tool, rule), host.firewall_open(path, run=run))
                    self.assertEqual(live, whole)
                host.firewall_close(path, run=run)                                  # still ours at the removal
                self.assertEqual(live, set())
        run, calls = self.fake("ufw")
        host.firewall_open(self.restore, run=run)
        denied = lambda cmd, timeout=20: (calls.append(cmd), (0, "Status: active\n\nTo  Action  From\n" + "".join(
            f"{p}  DENY  Anywhere\n" for p in ("8491/tcp", "4789/udp", "4790/udp", "49200:49299/tcp"))))[1]
        calls.clear()
        self.assertEqual(host.firewall_open(self.restore, run=denied), [])          # the admin shut ours: their word
        self.assertEqual([c for c in calls if "allow" in c], [])

    def test_ufw_gets_the_same_ports_and_no_firewall_gets_nothing(self):
        run, calls = self.fake("ufw")
        self.assertIn(("ufw", "49200:49299/tcp"), host.firewall_open(self.restore, run=run))
        run, calls = self.fake(None)
        self.assertEqual(host.firewall_open(os.path.join(tempfile.mkdtemp(), "r.json"), run=run), [])


if __name__ == "__main__":
    unittest.main()

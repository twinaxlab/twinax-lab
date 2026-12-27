import os, re, sys, tempfile, time, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.EXTRA_ROUTES = {}


class Fail(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status, self.msg = status, msg


fake_core.Fail = Fail
fake_core.holds = lambda want, out: bool(want in out or re.search(want, out))      # core.holds (test_duet_limits)
with patch.dict(sys.modules, {"core": fake_core}):
    import checks

LINUX = {"template": "linux", "type": "qemu"}
IOS = {"template": "vios", "type": "qemu"}
EOS = {"template": "veos", "type": "qemu"}
FGT = {"template": "fortinet", "type": "qemu"}
VPCS = {"template": "vpcs", "type": "vpcs"}

LINUX_OK = "PING 10.0.0.2: 56 data bytes\n64 bytes from 10.0.0.2: icmp_seq=1 ttl=64 time=0.4 ms\n\n--- 10.0.0.2 ping statistics ---\n4 packets transmitted, 3 received, 25% packet loss\n"
LINUX_NONE = "--- 10.0.0.9 ping statistics ---\n4 packets transmitted, 0 received, +4 errors, 100% packet loss\n"
IOS_OK = "Type escape sequence to abort.\n!!!!.\nSuccess rate is 80 percent (4/5), round-trip min/avg/max = 1/2/4 ms\n"
IOS_NONE = ".....\nSuccess rate is 0 percent (0/5)\n"
EOS_OK = "PING 10.0.0.2 (10.0.0.2) 72(100) bytes of data.\n80 bytes from 10.0.0.2: icmp_seq=1 ttl=64 time=3 ms\n5 packets transmitted, 5 received, 0% packet loss\n"
FGT_OK = "PING 10.0.0.2 (10.0.0.2): 56 data bytes\n64 bytes from 10.0.0.2: icmp_seq=0 ttl=255 time=0.5 ms\n--- 10.0.0.2 ping statistics ---\n5 packets transmitted, 5 packets received, 0% packet loss\n"
VPCS_OK = "84 bytes from 10.0.0.2 icmp_seq=1 ttl=64 time=0.5 ms\n10.0.0.2 icmp_seq=2 timeout\n84 bytes from 10.0.0.2 icmp_seq=3 ttl=64 time=0.5 ms\n"
VPCS_NONE = "*10.0.0.9 icmp_seq=1 ttl=64 time=0.1 ms (ICMP type:3, code:1, Destination host unreachable)\n"


def ping(**kw):
    return {"kind": "ping", "node": 1, "target": "10.0.0.2", "count": 4, "min_replies": 1, "expect": "pass", "id": "p", **kw}


class Safety(unittest.TestCase):
    def test_only_read_only_commands(self):
        for ok in ("show ip ospf neighbor", "ping 1.1.1.1", "traceroute 1.1.1.1", "display ip routing-table", "get system status"):
            self.assertTrue(checks.command_allowed(ok), ok)
        for bad in ("configure terminal", "conf t", "show ip route\nconf t", "reload", "showfoo", "delete flash:", "execute factoryreset",
                    "diagnose sys top", "", "getconfig", "rm -rf /"):
            self.assertFalse(checks.command_allowed(bad), bad)

    def test_diagnose_sys_only_on_fortigate(self):
        self.assertTrue(checks.command_allowed("diagnose sys top", "fortigate"))
        self.assertFalse(checks.command_allowed("diagnose debug reset", "fortigate"))

    def test_save_refuses_unsafe_command_and_bad_ip(self):
        nodes = {"1": LINUX}
        with self.assertRaises(Fail):
            checks.clean_check({"kind": "command", "node": 1, "command": "configure terminal"}, nodes)
        with self.assertRaises(Fail):
            checks.clean_check({"kind": "ping", "node": 1, "target": "1.1.1.1; reboot"}, nodes)
        c = checks.clean_check({"kind": "port", "node": 1, "target": "10.0.0.5", "port": "22", "expect": "closed"}, nodes)
        self.assertEqual((c["port"], c["expect"]), (22, "fail"))


class Ping(unittest.TestCase):
    def test_commands_per_family(self):
        self.assertEqual(checks.ping_command("vpcs", "10.0.0.2", 3), "ping 10.0.0.2 -c 3")
        self.assertEqual(checks.ping_command("linux", "10.0.0.2", 3), "ping -c 3 -W 2 10.0.0.2")
        self.assertEqual(checks.ping_command("ios", "10.0.0.2", 3), "ping 10.0.0.2 repeat 3 timeout 2")
        self.assertEqual(checks.ping_command("eos", "10.0.0.2", 3), "ping 10.0.0.2 repeat 3")
        self.assertEqual(checks.ping_command("fortigate", "10.0.0.2", 3), "execute ping 10.0.0.2")

    def test_every_family_has_a_ping_or_says_why_not(self):
        for fam in {f for _, f in checks.FAMILIES} | set(checks.BY_TYPE.values()) | {checks.family_of({"template": "frr"})}:
            if fam == "frr":
                with self.assertRaisesRegex(Exception, "from another device"):
                    checks.ping_command(fam, "10.0.0.1", 3)
            else:
                self.assertIn("10.0.0.1", checks.ping_command(fam, "10.0.0.1", 3))

    def test_only_twinaxs_own_frr_type_is_the_frr_family(self):
        self.assertEqual([checks.family_of({"template": t, "type": k}) for t, k in (("frr", "docker"), ("frr-lab", "docker"), ("frr-lab", "qemu"))], ["frr", "linux", None])

    def test_family_detection(self):
        self.assertEqual([checks.family_of(a) for a in (LINUX, IOS, EOS, FGT, VPCS, {"type": "iol", "template": "iol"}, {"template": "x"})],
                         ["linux", "ios", "eos", "fortigate", "vpcs", "ios", None])

    def test_parse_each_family(self):
        self.assertEqual(checks.parse_ping("linux", LINUX_OK), (3, True))
        self.assertEqual(checks.parse_ping("linux", LINUX_NONE), (0, True))
        self.assertEqual(checks.parse_ping("ios", IOS_OK), (4, True))
        self.assertEqual(checks.parse_ping("ios", IOS_NONE), (0, True))
        self.assertEqual(checks.parse_ping("eos", EOS_OK), (5, True))
        self.assertEqual(checks.parse_ping("fortigate", FGT_OK), (5, True))
        self.assertEqual(checks.parse_ping("vpcs", VPCS_OK), (2, True))
        self.assertEqual(checks.parse_ping("vpcs", VPCS_NONE), (0, True))
        for said in ("host (10.99.9.2) not reachable", "No gateway found"):     # live 12-19: a dead target was "did not finish"
            self.assertEqual(checks.parse_ping("vpcs", f"\r\n{said}\r\n\r\n\rVPCS> "), (0, True))
        self.assertEqual(checks.parse_ping("linux", "PING 10.0.0.2: 56 data bytes\n"), (0, False))

    def run_one(self, check, attrs, output):
        return checks.run_check(check, "1", attrs, "lab", lambda t, n, cmd, w: cmd + "\n" + output)

    def test_expect_pass_and_min_replies(self):
        self.assertTrue(self.run_one(ping(), LINUX, LINUX_OK)["pass"])
        self.assertFalse(self.run_one(ping(min_replies=4), LINUX, LINUX_OK)["pass"])
        self.assertFalse(self.run_one(ping(), IOS, IOS_NONE)["pass"])

    def test_expect_fail_needs_a_finished_ping(self):
        self.assertTrue(self.run_one(ping(expect="fail"), IOS, IOS_NONE)["pass"])
        self.assertFalse(self.run_one(ping(expect="fail"), LINUX, LINUX_OK)["pass"])
        unfinished = self.run_one(ping(expect="fail"), LINUX, "PING 10.0.0.2: 56 data bytes\n")
        self.assertFalse(unfinished["pass"])
        self.assertIn("did not finish", unfinished["error"])


class Others(unittest.TestCase):
    def run_one(self, check, attrs, output):
        return checks.run_check(check, "1", attrs, "lab", lambda t, n, cmd, w: cmd + "\n" + output)

    def test_command_match_ignores_echo_and_honours_expect(self):
        c = {"kind": "command", "node": 1, "command": "show ip ospf neighbor", "match": "FULL", "expect": "pass", "id": "c"}
        self.assertTrue(self.run_one(c, IOS, "10.0.0.2 1 FULL/DR 00:00:33 Gi0/0\n")["pass"])
        self.assertFalse(self.run_one(c, IOS, "(none)\n")["pass"])
        self.assertTrue(self.run_one({**c, "expect": "fail"}, IOS, "(none)\n")["pass"])
        self.assertFalse(self.run_one({**c, "command": "show full"}, IOS, "nothing\n")["pass"])     # the echoed command can't match

    def test_a_check_goes_to_the_privileged_prompt_through_the_service(self):
        """A28 (12-21): run on its own (no stand-in), a check reached the console in whatever mode it was."""
        asked = []
        c = {"kind": "command", "node": 1, "command": "show crypto ikev2 sa", "match": "READY", "expect": "pass", "id": "c"}
        with patch.object(fake_core, "console_io", lambda *a, **k: "HQ>show crypto ikev2 sa\n% Invalid input detected\n", create=True), \
             patch.object(fake_core, "check_io", lambda *a: asked.append(a) or "show crypto ikev2 sa\n1 10.0.0.1/500 READY\n", create=True):
            r = checks.run_check(c, "1", IOS, "lab-1", None)
        self.assertTrue(r["pass"], r)
        self.assertEqual(asked, [("1", 1, "lab-1", "vios", "show crypto ikev2 sa", 10)])

    def test_run_refuses_unsafe_command_without_touching_the_device(self):
        sent = []
        c = {"kind": "command", "node": 1, "command": "configure terminal", "match": ".", "id": "c"}
        r = checks.run_check(c, "1", IOS, "lab", lambda *a: sent.append(a) or "")
        self.assertEqual((r["pass"], sent), (False, []))

    def test_port_open_closed(self):
        p = {"kind": "port", "node": 1, "target": "10.0.0.5", "port": 22, "expect": "pass", "id": "t"}
        self.assertTrue(self.run_one(p, LINUX, "TWINAX_OPEN\n")["pass"])
        self.assertFalse(self.run_one(p, LINUX, "TWINAX_CLOSED\n")["pass"])
        self.assertTrue(self.run_one({**p, "expect": "fail"}, LINUX, "TWINAX_CLOSED\n")["pass"])
        self.assertFalse(self.run_one(p, LINUX, "")["pass"])
        self.assertFalse(self.run_one(p, VPCS, "TWINAX_OPEN\n")["pass"])

    def test_evidence_is_capped_and_console_errors_become_failures(self):
        r = self.run_one({"kind": "command", "node": 1, "command": "show run", "match": "x", "id": "c"}, IOS, "y" * 10000)
        self.assertEqual(len(r["evidence"]), checks.MAX_EXCERPT)

        def boom(*a):
            raise Fail(409, "console not reachable")
        r = checks.run_check(ping(), "1", LINUX, "lab", boom)
        self.assertEqual((r["pass"], r["error"]), (False, "console not reachable"))


class Storage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = patch.object(fake_core, "DATA", self.tmp.name)
        p.start()
        self.addCleanup(p.stop)

    def test_round_trip_and_missing_file(self):
        self.assertEqual(checks.load("none"), {"checks": [], "results": {}, "runs": []})
        checks.store("lab", {"checks": [ping()], "results": {}, "runs": []})
        self.assertEqual(checks.load("lab")["checks"][0]["id"], "p")

    def test_job_progress_results_history_and_event(self):
        checks.store("lab", {"checks": [ping(id="a"), ping(id="b", expect="fail")], "results": {}, "runs": [{"passed": 0, "failed": 0, "total": 0, "ts": 1}] * 20})
        events, job, seen = [], {}, []

        def fake(tenant, node, cmd, wait):
            seen.append(dict(job))
            return LINUX_OK
        msg = checks.run_all("lab", "1", {"1": LINUX}, None, events.append, fake)(job)
        d = checks.load("lab")
        self.assertEqual(msg, "1 of 2 checks pass")
        self.assertEqual([s["done"] for s in seen], [0, 1])
        self.assertEqual((job["done"], job["total"]), (2, 2))
        self.assertEqual((d["results"]["a"]["pass"], d["results"]["b"]["pass"]), (True, False))
        self.assertEqual(len(d["runs"]), checks.KEEP_RUNS)
        self.assertEqual({k: events[0][k] for k in ("passed", "failed", "total")}, {"passed": 1, "failed": 1, "total": 2})

    def test_a_lab_that_never_had_checks_is_not_called_deleted(self):
        self.assertEqual("0 of 0 checks pass", checks.run_all("never", "1", {}, None, lambda s: None)({}))

    def test_run_selected_ids_only(self):
        checks.store("lab", {"checks": [ping(id="a"), ping(id="b")], "results": {}, "runs": []})
        checks.run_all("lab", "1", {"1": LINUX}, {"b"}, lambda s: None, lambda *a: LINUX_OK)({})
        self.assertEqual(list(checks.load("lab")["results"]), ["b"])

    def test_one_run_per_lab(self):
        gate = __import__("threading").Event()
        checks.JOBS.start("busy-lab", "checks", lambda j: gate.wait(2))
        with self.assertRaises(checks.Busy):
            checks.JOBS.start("busy-lab", "checks", lambda j: None)
        gate.set()
        time.sleep(0.1)


class AnyDevice(unittest.TestCase):
    def test_a_command_check_runs_on_a_type_outside_the_list(self):
        """Final audit B-07: "show version" on NX-OS or Junos always failed with "cannot choose command syntax"."""
        c = {"kind": "command", "node": 1, "command": "show version", "match": "NX-OS"}
        self.assertTrue(checks.run_check(c, 1, {"template": "nxosv9k", "type": "qemu"}, "lab", lambda *a: "show version\nCisco NX-OS\n")["pass"])
        r = checks.run_check({"kind": "ping", "node": 1, "target": "10.0.0.1", "count": 1}, 1, {"template": "nxosv9k", "type": "qemu"}, "lab", lambda *a: "")
        self.assertIn("unknown device type", r["error"])


if __name__ == "__main__":
    unittest.main()

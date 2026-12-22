"""Effects (owner 12-02): the canvas's traffic effect needs the busier way of a cable, so /lab/traffic?dir=1 gives each
port's packets sent and received per second; without dir the answer is the old sum, unchanged.
Review 12-02 (rounds 3 and 4): one baseline per port for every viewer; every builder and machine (EVE's tap, twinax's own
tap, a member's report), all in the device's view; one /proc/net/dev read per poll; a member's rates against its report's
own time; another lab's EVE tap never answers for this lab."""
import os, sys, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.EXTRA_ROUTES = {}
fake_core.Fail = type("Fail", (Exception,), {})
fake_core.need_lab = lambda user: "/x.yaml"
fake_term = types.ModuleType("term")
fake_term.ws_handshake = fake_term.ws_send = fake_term.ws_recv = lambda *args: None
with patch.dict(sys.modules, {"core": fake_core, "term": fake_term}):
    import live
import linkend

TAP = lambda t, n, i: f"vunl{t}_{n}_{i}"
twinax = lambda lab, n, i: [f"nt{lab[:8]}{int(n):02x}{int(i):02x}", f"nt{n}_{i}"]


def host(rx, tx):
    """What the host side of a tap counts (rx = what the device sent), in the device's view, as /proc/net/dev gives it."""
    return linkend.device_view({"rx_packets": rx, "tx_packets": tx})


class Base(unittest.TestCase):
    def setUp(self):
        live._traffic.clear(); live._traffic_last.clear()
        self.p = [patch.object(live.core, "tap", TAP, create=True), patch.object(live.core, "twinax_taps", twinax, create=True)]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def view(self, n=2):
        return {"nodes": {str(k): {"interfaces": {"0": {}, "1": {}}} for k in range(1, n + 1)}}


class TrafficDir(Base):
    def test_split_and_sum(self):
        tap = twinax("lab-1", 1, 0)[0]                                                     # its lab-bound name: no unit check
        stats = {tap: host(100, 40)}
        lab = types.SimpleNamespace(tree=types.SimpleNamespace(getroot=lambda: {"id": "lab-1"}))
        with patch.object(live.engine, "get", lambda p: lab), patch.object(live, "lab_file", lambda u: "/x.yaml"), \
             patch.object(live.unl, "view", lambda t: {"nodes": {"1": {"interfaces": {"0": {}}}}}), \
             patch.object(live, "_net_dev", lambda: stats), patch.object(live, "_remote_rows", lambda lab: {}), \
             patch.object(live.time, "time", side_effect=[1000.0, 1002.0, 1004.0]):
            c = lambda q: types.SimpleNamespace(user={"tenant": 0}, q=q)
            self.assertEqual(live.r_traffic(c({"dir": "1"})), {})                      # the first read only sets the base
            stats[tap] = host(300, 60)
            self.assertEqual(live.r_traffic(c({"dir": "1"})), {"1:0": {"out": 100.0, "in": 10.0}})
            stats[tap] = host(500, 80)
            self.assertEqual(live.r_traffic(c({})), {"1:0": 110.0})                    # the old shape, the sum


class OneBaselineEveryBuilder(Base):
    def test_a_second_viewer_moments_later_gets_the_same_rates(self):
        self.assertIsNone(live._rate("p", 1000.0, 0, 0))
        self.assertEqual(live._rate("p", 1002.0, 200, 20), (100.0, 10.0))
        self.assertEqual(live._rate("p", 1002.05, 201, 20), (100.0, 10.0))          # 50 ms later: the same answer
        self.assertEqual(live._traffic["p"], (1002.0, 200, 20))                      # and the baseline untouched
        self.assertEqual(live._rate("p", 1004.0, 400, 40), (100.0, 10.0))

    def test_local_and_member_counters_mean_the_same_direction(self):
        """The same host statistics, read here (/proc/net/dev) or reported by a member (its agent's device_view), give the
        same (sent, received): round 4 found the member path reversed."""
        st = host(500, 7)                                         # the device sent 500, was sent 7
        here = live.traffic_ports({"nodes": {"1": {"interfaces": {"0": {}}}}}, 0, "lab-1", 1.0, stats={"nt" + "lab-1"[:8] + "0100": st},
                                  remote={}, unit_here=lambda *a: True)
        there = live.traffic_ports({"nodes": {"1": {"interfaces": {"0": {}}}}}, 0, "lab-1", 1.0, stats={},
                                   remote={"1": {"counters": {"0": st}, "at": 1.0}})
        self.assertEqual(here[0][4], (500, 7))
        self.assertEqual(there[0][4], (500, 7))

    def test_a_twinax_built_device_reads_its_lab_bound_tap_without_a_unit_check(self):
        asked = []
        got = live.traffic_ports(self.view(1), 0, "lab-1abc", 5.0, stats={"ntlab-1abc0100": host(7, 3)}, remote={},
                                 unit_here=lambda *a: asked.append(a) or True)
        self.assertEqual(got, [("1", "0", "ntlab-1abc0100", 5.0, (7, 3))])
        self.assertEqual(asked, [])

    def test_the_older_twinax_name_asks_the_unit_once_per_node(self):
        asked = []
        got = live.traffic_ports(self.view(1), 0, "lab-1", 5.0, stats={"nt1_0": host(1, 1), "nt1_1": host(2, 2)}, remote={},
                                 unit_here=lambda *a: asked.append(a) or True)
        self.assertEqual([g[2] for g in got], ["nt1_0", "nt1_1"])
        self.assertEqual(len(asked), 1)

    def test_an_old_platform_tap_never_answers(self):
        """Part 8: EVE's taps (named by user and node only, so another lab's device could answer) are never read."""
        got = live.traffic_ports(self.view(1), 0, "lab-1", 5.0, stats={"vunl0_1_0": host(9, 9)}, remote={})
        self.assertEqual(got, [])

    def test_a_member_port_is_measured_against_its_reports_time(self):
        """Reports come every 10 s, the canvas asks every 2 s: a poll between two reports answers the last rates (never
        a zero, then five times too much)."""
        def poll(t, report_at, sent):
            row = {"1": {"counters": {"0": host(sent, 0)}, "at": report_at}}
            (n, i, key, at, (s, r)), = live.traffic_ports({"nodes": {"1": {"interfaces": {"0": {}}}}}, 0, "lab-1", t,
                                                          stats={}, remote=row)
            return live._rate(key, at, s, r)
        self.assertIsNone(poll(1000.0, 990.0, 0))
        self.assertEqual(poll(1002.0, 1000.0, 500), (50.0, 0.0))            # a new report: 500 packets in 10 s
        self.assertEqual(poll(1004.0, 1000.0, 500), (50.0, 0.0))            # no new report: the same rate, not 0
        self.assertEqual(poll(1006.0, 1000.0, 500), (50.0, 0.0))
        self.assertEqual(poll(1012.0, 1010.0, 1500), (100.0, 0.0))          # the next report: 1000 in 10 s


class Round5(Base):
    """Review 12-02 round 5: a member that stopped answering gives no traffic (its last rates were answered forever); the
    EVE-owner look never samples CPU (core.node_usage moved the lab rows' cpu_pct baseline) and is kept 3 s."""
    def test_a_member_that_stopped_answering_gives_no_rows(self):
        import ast                                      # cluster opens its database at import: only the method is
        src = open(os.path.join(os.path.dirname(__file__), "..", "..", "cluster.py")).read()   # compiled, with the module's
        tree = ast.parse(src)                                                                   # own RUNNING_STATES
        states = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "RUNNING_STATES")
        fn = next(f for c in tree.body if isinstance(c, ast.ClassDef) and c.name == "Controller" for f in c.body
                  if isinstance(f, ast.FunctionDef) and f.name == "traffic_rows")
        ns = {"RUNNING_STATES": states}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "cluster.py", "exec"), ns)
        cluster = types.SimpleNamespace(Controller=types.SimpleNamespace(traffic_rows=ns["traffic_rows"]))
        ctl = types.SimpleNamespace(
            reports={"m1": {"at": 10.0, "running": [{"lab": "L", "node": 2, "state": "running"}, {"lab": "L", "node": 3, "state": "stopped"}]},
                     "m2": {"at": 11.0, "running": [{"lab": "L", "node": 4, "state": "running"}]}},
            store=types.SimpleNamespace(get=lambda mid: mid),
            _unusable=lambda m, flag: m == "m2")
        rows = cluster.Controller.traffic_rows(ctl, "L")
        self.assertEqual(rows, {"2": {"lab": "L", "node": 2, "state": "running", "at": 10.0}})


if __name__ == "__main__":
    unittest.main()

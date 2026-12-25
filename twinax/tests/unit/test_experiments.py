import csv, io, json, os, sys, tempfile, types, unittest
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
with patch.dict(sys.modules, {"core": fake_core}):
    sys.modules.pop("checks", None)         # a fresh checks, bound to this fake core (same Fail class)
    sys.modules.pop("experiments", None)
    import experiments

LINUX = {"template": "linux", "type": "qemu", "name": "pc1"}
IOS = {"template": "vios", "type": "qemu", "name": "r1"}
LINUX_OK = ("PING 10.0.0.2: 56 data bytes\n64 bytes from 10.0.0.2: icmp_seq=1 ttl=64 time=10.0 ms\n"
            "64 bytes from 10.0.0.2: icmp_seq=2 ttl=64 time=14.0 ms\n64 bytes from 10.0.0.2: icmp_seq=4 ttl=64 time=12.0 ms\n"
            "--- 10.0.0.2 ping statistics ---\n4 packets transmitted, 3 received, 25% packet loss\n"
            "rtt min/avg/max/mdev = 10.000/12.000/14.000/1.633 ms\n")
IOS_OK = "!!!!.\nSuccess rate is 80 percent (4/5), round-trip min/avg/max = 1/2/4 ms\n"
LINUX_NONE = "4 packets transmitted, 0 received, +4 errors, 100% packet loss\n"
VPCS_OK = "84 bytes from 10.0.0.2 icmp_seq=1 ttl=64 time=0.5 ms\n10.0.0.2 icmp_seq=2 timeout\n84 bytes from 10.0.0.2 icmp_seq=3 ttl=64 time=0.7 ms\n"


class Stats(unittest.TestCase):
    def test_linux_loss_latency_jitter(self):
        s = experiments.ping_stats("linux", LINUX_OK, 4)
        self.assertEqual((s["sent"], s["received"], s["loss_pct"]), (4, 3, 25.0))
        self.assertEqual((s["min_ms"], s["avg_ms"], s["max_ms"]), (10.0, 12.0, 14.0))
        self.assertEqual(s["jitter_ms"], 3.0)                     # mean of |14-10| and |12-14|

    def test_ios_summary_has_no_jitter(self):
        s = experiments.ping_stats("ios", IOS_OK, 5)
        self.assertEqual((s["loss_pct"], s["avg_ms"], s["jitter_ms"]), (20.0, 2.0, None))

    def test_total_loss_and_vpcs_and_unfinished(self):
        self.assertEqual(experiments.ping_stats("linux", LINUX_NONE, 4)["loss_pct"], 100.0)
        dead = experiments.ping_stats("vpcs", "\r\nhost (10.99.9.2) not reachable\r\n", 10)
        self.assertEqual((dead["sent"], dead["received"], dead["loss_pct"]), (10, 0, 100.0))
        v = experiments.ping_stats("vpcs", VPCS_OK, 3)
        self.assertEqual((v["sent"], v["received"], v["loss_pct"]), (3, 2, 33.3))
        with self.assertRaises(Fail):
            experiments.ping_stats("linux", "PING 10.0.0.2: 56 data bytes\n", 4)

    def test_iperf_rate(self):
        out = "[  5]  0.00-5.00 sec  55 MBytes  92.0 Mbits/sec  0 sender\n[  5]  0.00-5.04 sec  54 MBytes  90.1 Mbits/sec  receiver\n"
        self.assertEqual(experiments.iperf_rate(out), 90.1)
        self.assertEqual(experiments.iperf_rate("1.2 Gbits/sec sender"), 1200.0)
        with self.assertRaises(Fail):
            experiments.iperf_rate("unable to connect")


class FakeBE:
    tenant, lab_id = "1", "lab"

    def __init__(self, ping_outputs=(), fail_on=None):
        self.nodes = {"1": LINUX, "2": LINUX, "3": IOS}
        self.up, self.quality, self.on, self.calls = {"1:0": True}, {"1:0": {"delay_ms": 0}}, {1, 2, 3}, []
        self.outputs, self.fail_on = list(ping_outputs), fail_on

    attrs = lambda self, n: self.nodes[str(n)]
    name = lambda self, n: self.nodes[str(n)]["name"]
    label = lambda self, p: p["id"]
    running = lambda self, n: n in self.on
    checks = lambda self: []
    profile = lambda self, name: {"delay_ms": 50, "jitter_ms": 0, "loss_pct": 5, "rate_kbit": 0}
    key = lambda self, l: f"{l['node']}:{l['iface']}"
    get_quality = lambda self, l: dict(self.quality[self.key(l)])
    get_up = lambda self, l: self.up[self.key(l)]

    def set_quality(self, l, q):
        self.quality[self.key(l)] = dict(q)

    def set_up(self, l, up):
        self.up[self.key(l)] = up

    def stop_and_wait(self, n):
        self.on.discard(n)

    def start_and_wait(self, n):
        self.on.add(n)

    def exec(self, node, cmd, wait):
        self.calls.append((node, cmd))
        if self.fail_on and self.fail_on in cmd:
            raise RuntimeError("console exploded")
        if cmd.startswith("ping"):
            return cmd + "\n" + (self.outputs.pop(0) if self.outputs else LINUX_OK)
        return cmd + "\n" + "TWINAX_NOIPERF3\n"


PING = {"id": "p1", "kind": "ping", "node": 1, "target": "10.0.0.2", "count": 4}


def run(exp, be):
    events, saved, job = [], [], {}
    try:
        experiments.run_experiment(exp, be, job, lambda r: saved.append(json.loads(json.dumps(r))), lambda k, d: events.append((k, d)))
    except Fail:
        pass
    return saved[-1], events, job


class Faults(unittest.TestCase):
    def exp(self, fault):
        return {"id": "e1", "name": "t", "probes": [PING], "fault": fault}

    def test_impairment_is_applied_during_the_second_run_and_restored(self):
        seen = []
        be = FakeBE([LINUX_OK, LINUX_OK])
        orig = be.exec
        be.exec = lambda n, c, w: (seen.append(dict(be.quality["1:0"])), orig(n, c, w))[1]
        res, events, _ = run(self.exp({"kind": "impairment", "profile": "x", "links": [{"node": 1, "iface": 0}]}), be)
        self.assertEqual([s["delay_ms"] for s in seen], [0, 50])
        self.assertEqual(be.quality["1:0"], {"delay_ms": 0})
        self.assertEqual((res["status"], res["restored"]), ("done", True))
        self.assertEqual([k for k, _ in events], ["experiment.run", "experiment.fault", "experiment.restore", "experiment.done"])

    def test_restores_even_when_a_probe_fails_or_a_fault_step_breaks(self):
        be = FakeBE()
        be.fail_on = "ping"
        res, _, _ = run(self.exp({"kind": "suspend_link", "links": [{"node": 1, "iface": 0}]}), be)
        self.assertTrue(be.up["1:0"])
        self.assertEqual(res["baseline"]["probes"]["p1"]["ok"], False)          # a failed probe is a result, not a crash
        be = FakeBE()
        be.set_up = lambda l, up: (_ for _ in ()).throw(RuntimeError("tc broke")) if not up else be.up.update({"1:0": up})
        res, _, _ = run(self.exp({"kind": "suspend_link", "links": [{"node": 1, "iface": 0}]}), be)
        self.assertEqual(res["status"], "failed")
        self.assertTrue(res["restored"])

    def test_stopped_device_comes_back_and_a_failed_restore_is_reported(self):
        be = FakeBE()
        res, _, _ = run(self.exp({"kind": "stop_device", "node": 2}), be)
        self.assertIn(2, be.on)
        self.assertEqual(res["status"], "done")
        be = FakeBE()
        be.start_and_wait = lambda n: (_ for _ in ()).throw(Fail(504, "did not come back"))
        res, events, _ = run(self.exp({"kind": "stop_device", "node": 2}), be)
        self.assertEqual((res["restored"], res["restore_errors"]), (False, ["did not come back"]))
        self.assertFalse(dict(events)["experiment.restore"]["ok"])

    def test_cancel_still_restores(self):
        be = FakeBE()
        job = {}
        orig = be.set_quality
        def stop_after_apply(l, q):
            orig(l, q)
            job["cancel"] = True
        be.set_quality = stop_after_apply
        saved = []
        experiments.run_experiment(self.exp({"kind": "impairment", "profile": "x", "links": [{"node": 1, "iface": 0}]}), be, job, saved.append, lambda *a: None)
        self.assertEqual((saved[-1]["status"], saved[-1]["restored"]), ("cancelled", True))
        self.assertEqual(be.quality["1:0"], {"delay_ms": 0})


class Compare(unittest.TestCase):
    def test_delta_numbers_and_sentence(self):
        base = {"p1": {"ok": True, "metrics": {"avg_ms": 10.0, "min_ms": 9, "max_ms": 12, "jitter_ms": 1.0, "loss_pct": 0.0}},
                "c": {"ok": True, "metrics": {"failed": 0, "passed": 3}}}
        after = {"p1": {"ok": True, "metrics": {"avg_ms": 58.0, "min_ms": 40, "max_ms": 90, "jitter_ms": 1.0, "loss_pct": 5.0}},
                 "c": {"ok": True, "metrics": {"failed": 2, "passed": 1}}}
        c = experiments.compare([{"id": "p1", "kind": "ping"}, {"id": "c", "kind": "checks"}], base, after)
        self.assertEqual(c["probes"]["p1"]["values"]["avg_ms"], 48.0)
        self.assertEqual(c["probes"]["p1"]["text"], "latency +48 ms, loss +5 %")
        self.assertEqual(c["summary"], "latency +48 ms, loss +5 %; 2 checks failed")

    def test_errors_and_skips_explain_themselves(self):
        ok = {"ok": True, "metrics": {"mbps": 90.0}}
        self.assertEqual(experiments.deltas("iperf", ok, {"ok": True, "metrics": {"mbps": 45.5}})["text"], "throughput -44.5 Mbit/s")
        self.assertIn("skipped before", experiments.deltas("iperf", {"ok": True, "skipped": True, "reason": "no iperf3"}, ok)["text"])
        self.assertIn("error after", experiments.deltas("ping", {"ok": True, "metrics": {"avg_ms": 1}}, {"ok": False, "error": "x is not running"})["text"])


class Iperf(unittest.TestCase):
    P = {"id": "i", "kind": "iperf", "node": 1, "to_node": 2, "target": "10.0.0.2", "seconds": 5}

    def skip(self, **kw):
        be = FakeBE()
        for k, v in kw.items():
            setattr(be, k, v)
        return experiments.run_probe(self.P, be)

    def test_skip_reasons(self):
        self.assertEqual(self.skip(), {**self.skip(), "skipped": True, "reason": "iperf3 is not installed on pc1"})
        self.assertIn("r1 is not a Linux device", experiments.run_probe({**self.P, "to_node": 3}, FakeBE())["reason"])
        be = FakeBE()
        be.on.discard(2)
        self.assertEqual(experiments.run_probe(self.P, be)["reason"], "pc1 is not running")

    def test_measures_when_both_have_iperf3(self):
        be = FakeBE()
        be.exec = lambda n, c, w: ("TWINAX_HASIPERF3\n" if "command -v" in c else "9.5 Mbits/sec receiver\n" if "-c" in c else "")
        r = experiments.run_probe(self.P, be)
        self.assertEqual(r["metrics"], {"mbps": 9.5})


class Storage(unittest.TestCase):
    def test_validation(self):
        nodes = {"1": LINUX, "2": LINUX}
        find = lambda n: {}
        e = experiments.clean_experiment({"name": "a", "probes": [{"kind": "ping", "node": 1, "target": "10.0.0.2"}],
                                          "fault": {"kind": "stop_device", "node": 2}}, nodes, find)
        self.assertEqual((e["probes"][0]["count"], e["fault"]), (10, {"kind": "stop_device", "node": 2}))
        for bad in ({"name": "", "probes": [PING]}, {"name": "a", "probes": []},
                    {"name": "a", "probes": [{"kind": "ping", "node": 9, "target": "10.0.0.2"}]},
                    {"name": "a", "probes": [PING], "fault": {"kind": "stop_device", "node": 7}}):
            with self.assertRaises(Fail):
                experiments.clean_experiment(bad, nodes, find)

    def test_export_csv_and_json(self):
        be = FakeBE([LINUX_OK, LINUX_NONE])
        exp = {"id": "e1", "name": "=evil", "probes": [PING], "fault": {"kind": "suspend_link", "links": [{"node": 1, "iface": 0}]}}
        res, _, _ = run(exp, be)
        ctype, data = experiments.export(exp, [res], "csv")
        rows = list(csv.reader(io.StringIO(data.decode())))
        self.assertEqual(rows[0][:4], ["experiment", "run", "run_started", "phase"])
        self.assertTrue(all(r[0] == "'=evil" for r in rows[1:]))
        self.assertIn(["delta", "p1", "ping", "loss_pct", "75.0"], [r[3:8] for r in rows])
        self.assertEqual(json.loads(experiments.export(exp, [res], "json")[1])["results"][0]["id"], res["id"])

    def test_results_keep_the_last_ten(self):
        with tempfile.TemporaryDirectory() as d, patch.object(fake_core, "DATA", d):
            experiments.store("lab", {"experiments": [{"id": "e1"}]})
            for i in range(12):
                experiments.save_result("lab", {"id": f"r{i}", "exp": "e1"})
            experiments.save_result("lab", {"id": "r11", "exp": "e1", "status": "done"})   # same run again replaces it
            rows = experiments.load("lab")["results"]["e1"]
            self.assertEqual([r["id"] for r in rows][0], "r2")
            self.assertEqual((len(rows), rows[-1]["status"]), (10, "done"))


class LiveCables(unittest.TestCase):
    def test_a_cables_fault_goes_through_its_record_and_comes_back_whole(self):
        """12-25, live: the fault was refused on a device of another machine. The values before come back as they were: the ones
        a profile does not have, and a cable whose values are kept but switched off."""
        kept = {"on": False, "delay_ms": 20, "jitter_ms": 0, "loss_pct": 0, "rate_kbit": 0, "duplicate_pct": 2, "reorder_pct": 0, "corrupt_pct": 0}
        port, put = {"stopped": False, "conditioning": dict(kept)}, []
        v1, engine = types.ModuleType("enginev1"), types.ModuleType("engine")
        engine.get = lambda path: path
        v1.port_state = lambda lab, user, n, i: json.loads(json.dumps(port))
        def set_port(lab, user, n, i, stopped=None, conditioning=None):
            put.append((lab, n, i))
            port.update({k: v for k, v in (("stopped", stopped), ("conditioning", conditioning)) if v is not None})
        v1.set_port = set_port
        core = types.SimpleNamespace(LABS="/labs", need_lab=lambda u: "/x.yaml", live_link=lambda *a: (2, 1, "nt9858adcd0201"), Fail=Fail)
        be = experiments.Live({"tenant": 1}, "", "/x.yaml", "lab", {}, [])
        be.profile = lambda name: {"delay_ms": 600, "jitter_ms": 30, "loss_pct": 1, "rate_kbit": 0}
        with patch.dict(sys.modules, {"enginev1": v1, "engine": engine}), patch.object(experiments, "core", core):
            for fault, during in (({"kind": "impairment", "profile": "Satellite", "links": [{"node": 2, "iface": 1}]},
                                   lambda: (port["conditioning"]["on"], port["conditioning"]["delay_ms"], port["conditioning"]["duplicate_pct"]) == (True, 600, 0)),
                                  ({"kind": "suspend_link", "links": [{"node": 2, "iface": 1}, {"node": 2, "iface": 1}]}, lambda: port["stopped"])):
                undo = []
                experiments.apply_fault(fault, be, undo, lambda d: None)
                self.assertTrue(during(), fault["kind"])
                for fn in reversed(undo):
                    fn()
                self.assertEqual(port, {"stopped": False, "conditioning": kept})
        self.assertEqual(set(put), {("/labs/x.yaml", 2, 1)})


if __name__ == "__main__":
    unittest.main()

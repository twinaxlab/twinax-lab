"""A link's counters for an end on a member are read there when asked (agent POST /counters), not taken from the agent's
last report (every STATS_EVERY_S = 10 s). Before (p6 proofs, 2026-11-29): end a read 61.5 GB against its tap's 90.0 GB
after a 10 s iperf3, the report taken about 3 s into it."""
import os, sys, threading, types, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
import launcher, pairing


class AgentRoute(unittest.TestCase):
    def test_only_the_master_may_ask(self):
        route = pairing.counters_route(lambda body: {"0": {"rx": {"bytes": 1}}})
        self.assertEqual(route({"lab": "L", "node": 1}, "someone")[0], 403)

    def test_the_master_gets_the_ports_read_now(self):
        seen = []
        route = pairing.counters_route(lambda body: seen.append(body) or {"0": {"rx": {"bytes": 7}, "tx": {"bytes": 9}}})
        code, d = route({"lab": "L", "node": 1}, pairing.MASTER_CN)
        self.assertEqual((code, d["counters"]["0"]["tx"]["bytes"], seen), (200, 9, [{"lab": "L", "node": 1}]))

    def test_a_bad_request_is_a_400(self):
        def read(body):
            raise KeyError("lab")
        self.assertEqual(pairing.counters_route(read)({}, pairing.MASTER_CN)[0], 400)


class LauncherReadsNow(unittest.TestCase):
    def fake(self, state="running"):
        k = ("lab1", 2)
        e = {"ports": [{"iface": 0, "net_vni": 7}, {"iface": 1}]}
        return types.SimpleNamespace(lock=threading.Lock(), want={k: e}, states={k: {"state": state}},
                                     entry=lambda key, ent: ent, net_dev=lambda: "dev")

    def test_a_running_device_s_cabled_ports_read_from_the_kernel_now(self):
        f = self.fake()
        with unittest.mock.patch.object(launcher.linkend, "proc_net_dev", lambda text: {"tap0": {"rx": {"bytes": 5}}}), \
             unittest.mock.patch.object(launcher.netmod, "port_tap", lambda e, i: f"tap{i}"):
            got = launcher.Launcher.counters_of(f, "lab1", 2)
        self.assertEqual(got, {"0": {"rx": {"bytes": 5}}})                  # the uncabled port 1 is not a link's end

    def test_a_device_not_running_here_has_none(self):
        self.assertEqual(launcher.Launcher.counters_of(self.fake("stopped"), "lab1", 2), {})


import unittest.mock

if __name__ == "__main__":
    unittest.main()

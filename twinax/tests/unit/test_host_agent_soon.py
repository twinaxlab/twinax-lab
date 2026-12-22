"""The first minute after an install (Fedora test master, 12-06): the server paired its own agent at its once-a-minute look,
so every start asked before that failed "the twinax lab agent on this server is not running" while the agent was up.
Now: a look every 2 s until it is paired, and a start waits for the pairing of an agent that listens."""
import os, sys, types, unittest
from unittest import mock

EV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path.insert(0, EV)
sys.path.insert(0, os.path.join(EV, "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import cluster  # noqa: E402


class Member(types.SimpleNamespace):
    pass


class Store:
    def __init__(self):
        self.rows = []

    def all(self):
        return list(self.rows)


class Ctl:
    def __init__(self, listens=True, pair_after=0):
        self.store, self.listens, self.pair_after, self.asked = Store(), listens, pair_after, 0

    def adopt_local_agent(self):
        self.asked += 1
        if not self.listens or self.asked <= self.pair_after:
            return None
        if not self.store.rows:
            self.store.rows.append(Member(id="m1", state="healthy", caps={"agent_port": cluster.LOCAL_AGENT_PORT}))
            return {"member": "m1"}
        return None


class HostAgentSoon(unittest.TestCase):
    def run_with(self, ctl, wait_s=30, unit=True):
        t = [0.0]
        with mock.patch.object(cluster, "CTL", ctl):
            return cluster.host_agent_soon(wait_s, now=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s),
                                           unit_up=lambda: unit), t[0]

    def test_an_agent_still_starting_is_waited_for_and_paired_for_the_start(self):
        ok, waited = self.run_with(Ctl(listens=True, pair_after=3))      # listens from its 4th look (its restarts)
        self.assertTrue(ok)
        self.assertEqual(waited, 3)

    def test_an_agent_whose_service_is_not_running_is_not_waited_for(self):
        with mock.patch.object(cluster, "_start_own_agent", lambda: False):       # not this server's own to start
            ok, waited = self.run_with(Ctl(listens=False), unit=False)
        self.assertFalse(ok)
        self.assertEqual(waited, 0)

    def test_this_servers_own_agent_that_is_not_running_is_started_by_the_server(self):
        """Audit 12-08, M34: the start was refused with a command for the user to type on the server."""
        asked, t = [], [0.0]
        go = lambda ctl, wait_s=30: cluster.host_agent_soon(wait_s, now=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s),
                                                            unit_up=lambda: bool(asked))       # running once it was started
        with mock.patch.object(cluster, "_start_own_agent", lambda: asked.append(1) or True):
            with mock.patch.object(cluster, "CTL", Ctl(listens=True, pair_after=3)):   # up a moment after its service was started
                self.assertTrue(go(cluster.CTL))
            self.assertEqual(len(asked), 1)                                       # asked once, then waited for
        del asked[:]
        with mock.patch.object(cluster, "_start_own_agent", lambda: False), mock.patch.object(cluster, "CTL", Ctl(listens=False)):
            self.assertFalse(go(cluster.CTL, 5))                                  # it could not be started: "no", at once
        with open(os.path.join(os.path.dirname(__file__), "..", "..", "live.py"), encoding="utf-8") as f:
            self.assertNotIn("sudo systemctl", f.read())                          # no sentence hands the user a command

    def test_a_paired_agent_whose_service_is_down_is_not_waited_for(self):
        """Second pass 12-08, P-2: a paired agent whose service was stopped or had crashed was waited for the whole 30 s
        at every start. It is asked to start once; when it cannot be, the answer is at once."""
        ctl = Ctl(listens=False)
        ctl.store.rows.append(Member(id="m1", state="offline", caps={"agent_port": cluster.LOCAL_AGENT_PORT}))
        with mock.patch.object(cluster, "_start_own_agent", lambda: False):
            ok, waited = self.run_with(ctl, unit=False)
        self.assertEqual((ok, waited), (False, 0))

    def test_the_wait_is_bounded(self):
        ok, waited = self.run_with(Ctl(listens=False), wait_s=30, unit=True)
        self.assertFalse(ok)
        self.assertEqual(waited, 30)

    def test_a_paired_answering_agent_needs_nothing(self):
        ctl = Ctl()
        ctl.store.rows.append(Member(id="m1", state="healthy", caps={"agent_port": cluster.LOCAL_AGENT_PORT}))
        ok, waited = self.run_with(ctl)
        self.assertEqual((ok, waited, ctl.asked), (True, 0, 0))

    def test_the_look_is_every_2_s_until_paired_then_every_minute(self):
        ctl, slept = Ctl(listens=True, pair_after=2), []
        def sleep(s):
            slept.append(s)
            if len(slept) >= 4:
                raise SystemExit
        with mock.patch.object(cluster, "CTL", ctl), mock.patch.object(cluster.time, "sleep", sleep):
            with self.assertRaises(SystemExit):
                cluster._adopt_forever()
        self.assertEqual(slept, [2, 2, 60, 60])

    def test_only_this_servers_own_agent_is_waited_for(self):
        # an agent that is not the master package's (no drop-in: a workstation that is a member) is never waited for
        with mock.patch.object(cluster, "MASTER_DROPIN", "/nonexistent-twinax-dropin"):
            self.assertFalse(cluster._agent_unit_up())

    def test_the_start_path_asks_for_it_where_there_is_no_eve_ng(self):
        src = open(os.path.join(EV, "live.py"), encoding="utf-8").read()
        body = src[src.index("def master_runtime"):src.index("def no_builder")]
        self.assertLess(body.index("cl.host_agent_soon()"), body.index("master_choice("))


if __name__ == "__main__":
    unittest.main()

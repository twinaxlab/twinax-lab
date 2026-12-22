"""A move reads its own start's answer (2026-11-25: a start that failed on the target left no "failed" row to find, the
move waited its whole 180 s and could only say "it took too long")."""
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import placement


class Live:
    def __init__(self, result=None):
        self.asked, self.result = [], result
        self.RUNTIME = {"start": self.run("start"), "stop": self.run("stop")}

    def run(self, action):
        def go(lab, op, user, cookie, **kw):
            self.asked.append((action, op["nodes"]))
            self.ops_seen = getattr(self, "ops_seen", []) + [op]
            self.kw_seen = getattr(self, "kw_seen", []) + [kw]
            if self.result:
                import time
                self.res = {"action": action, "at": time.time(), **self.result}
        return go

    def remote_running(self, lab):
        return set()

    def last_result(self, lab_id, node):
        return getattr(self, "res", None)


class Ctl:
    reports = {}


class MoveResult(unittest.TestCase):
    def ops(self, live):
        slept = []
        o = placement.LabOps(None, live, Ctl(), object(), "lab-1", {"tenant": 1}, "cookie", sleep=slept.append)
        return o, slept

    def test_a_start_that_failed_says_why_at_once(self):
        o, slept = self.ops(Live({"ok": False, "state": "failed", "reason": "console port 32908 is in use on this machine: a connection of python3 (pid 7)"}))
        ok, why = o.start(12)
        self.assertFalse(ok)
        self.assertIn("console port 32908 is in use", why)
        self.assertEqual(slept, [])                                            # not after 180 s

    def test_a_moves_start_goes_ahead_of_the_ordered_start_and_its_stop_does_not(self):
        """Review of 5c, item 9: its own wait (START_WAIT_S) must not run out behind a busy queue."""
        live = Live({"ok": False, "state": "failed", "reason": "x"})
        o, _ = self.ops(live)
        o.start(12); o.stop(12)
        self.assertEqual([op.get("first") for op in live.ops_seen], [True, None])

    def test_a_moves_start_is_not_judged_by_the_quota_again(self):
        """fixes3 review, item 8: the device ran a moment ago; its start after the move's stop was judged again and could be
        refused (the device then stayed down, its user over no quota of their own making). Not an op key: a caller of the
        lab's op route cannot set it."""
        live = Live({"ok": False, "state": "failed", "reason": "x"})
        o, _ = self.ops(live)
        o.start(12); o.stop(12)
        self.assertEqual(live.kw_seen, [{"_quota": False}, {}])
        self.assertTrue(all("_quota" not in op for op in live.ops_seen))

    def test_the_end_of_a_move_frees_the_slot_on_the_machine_it_left(self):
        import mover, types
        told = []
        fake = types.SimpleNamespace(ORDER=types.SimpleNamespace(gone=lambda lab, node: told.append((lab, node))))
        sys.modules["live"], was = fake, sys.modules.get("live")
        try:
            m = mover.Mover.__new__(mover.Mover)
            import threading
            m.lock, m.learned, m.now = threading.Lock(), {}, lambda: 10.0
            m._end({"lab": "L", "node": 3, "kind": "live", "at": 1.0}, "done")
        finally:
            if was is None:
                sys.modules.pop("live", None)
            else:
                sys.modules["live"] = was
        self.assertEqual(told, [("L", 3)])

    def test_an_older_answer_or_another_verbs_answer_is_not_this_start(self):
        live = Live()
        live.res = {"action": "start", "ok": False, "state": "failed", "reason": "old", "at": 1.0}      # from an earlier start
        o, slept = self.ops(live)
        o.START_WAIT_S = 0.05
        ok, why = o.start(12)
        self.assertEqual((ok, why), (False, "it took too long"))
        live.res = {"action": "stop", "ok": False, "state": "failed", "reason": "x", "at": 9e12}        # a stop's answer
        self.assertEqual(o.start(12), (False, "it took too long"))

    def test_a_start_whose_device_comes_up_is_done(self):
        live = Live({"ok": True, "state": "running", "reason": ""})
        live.remote_running = lambda lab: {12}
        o, _ = self.ops(live)
        self.assertEqual(o.start(12), (True, ""))

    def test_a_failure_on_another_machine_is_not_this_starts(self):
        """Review 12-11: a move rolled back starts the device at the source while the target still reports it failed."""
        class Placed:
            def member_of(self, lab, node):
                return "src"
        ctl = Ctl()
        ctl.placement = Placed()
        ctl.reports = {"dst": {"running": [{"lab": "lab-1", "node": 12, "state": "failed", "reason": "no licence"}]},
                       "src": {"running": [{"lab": "lab-1", "node": 12, "state": "running"}]}}
        o = placement.LabOps(None, Live(), ctl, object(), "lab-1", {"tenant": 1}, "cookie")
        self.assertEqual(o.failed_reason(12), "")
        ctl.reports["src"]["running"][0].update(state="failed", reason="no room")
        self.assertEqual(o.failed_reason(12), "no room")


    def test_on_this_server_its_own_agents_report_is_read(self):
        """Review 12-11: a device placed on "this server" runs under the server's own agent's id, not MASTER's."""
        class Placed:
            def member_of(self, lab, node):
                return placement.MASTER
        ctl = Ctl()
        ctl.placement = Placed()
        ctl.reports = {"own-agent": {"running": [{"lab": "lab-1", "node": 12, "state": "failed", "reason": "no room"}]}}
        o = placement.LabOps(None, Live(), ctl, object(), "lab-1", {"tenant": 1}, "cookie")
        o.master_start = lambda node: "own-agent"
        self.assertEqual(o.failed_reason(12), "no room")


if __name__ == "__main__":
    unittest.main()

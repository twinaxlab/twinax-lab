"""F16: a device that failed to start stays failed (state stopped, with its reason) on every poll and after a reload, until
its next start, stop, wipe or delete. Before, only a crash was kept; a failed start read as stopped at the next poll."""
import os, sys, tempfile, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import enginestate as es


class FailedStateKept(unittest.TestCase):
    def test_a_failed_start_is_kept_like_a_crash(self):
        for reason in ("not started: console port 35715 is in use", "stopped on its own", "out of memory"):
            self.assertTrue(es.kept_failure({"state": "stopped", "since": 1, "reason": reason}), reason)
            st = es.node_state({"machine_ok": True, "has_disk": True, "died": reason})
            self.assertEqual((st["name"], st["reason"]), ("stopped", reason))

    def test_nothing_else_is_kept(self):
        self.assertFalse(es.kept_failure({"state": "stopped", "since": 1, "reason": None}))
        self.assertFalse(es.kept_failure({"state": "started", "since": 1, "reason": "x"}))
        self.assertFalse(es.kept_failure({}))

    def test_the_next_power_action_clears_it(self):
        with tempfile.TemporaryDirectory() as d:
            since = es.Since(d)
            since.update("lab", 3, "stopped", "not started: console port 1 is in use", 10.0, announce=True)
            self.assertTrue(es.kept_failure(since.get("lab", 3)))
            since.update("lab", 3, "queued", None, 11.0, announce=True)        # the user starts it again
            since.update("lab", 3, "stopped", None, 12.0, announce=True)       # and it stops normally
            self.assertFalse(es.kept_failure(since.get("lab", 3)))
            self.assertTrue(es.kept_failure(es.Since(d).get("lab", 3)) is False, "read back from disk, as after a restart")


class Merge(unittest.TestCase):
    """Review 12-02: within one stopped state a reason only gets more specific; a poll or a crash notice never loses it;
    only a verb's own result clears it."""
    def test_rank(self):
        self.assertEqual([es.reason_rank(r) for r in (None, "", "stopped on its own", "out of memory: killed")], [0, 0, 1, 2])

    def test_crash_notice_and_poll_keep_the_sentence(self):
        with tempfile.TemporaryDirectory() as d:
            since = es.Since(d)
            since.update("lab", 3, "stopped", "its start failed: no licence", 10.0, announce=True, merge=True)
            since.update("lab", 3, "stopped", "stopped on its own", 11.0, announce=True, merge=True)      # crash after
            since.update("lab", 3, "stopped", None, 12.0, merge=True)                                     # a poll
            self.assertEqual(since.get("lab", 3)["reason"], "its start failed: no licence")

    def test_crash_first_then_the_failed_sentence_wins(self):
        with tempfile.TemporaryDirectory() as d:
            since = es.Since(d)
            since.update("lab", 3, "stopped", "stopped on its own", 10.0, announce=True, merge=True)
            since.update("lab", 3, "stopped", "its start failed: no licence", 11.0, announce=True, merge=True)
            self.assertEqual(since.get("lab", 3)["reason"], "its start failed: no licence")

    def test_a_stop_clears_it(self):
        with tempfile.TemporaryDirectory() as d:
            since = es.Since(d)
            since.update("lab", 3, "stopped", "its start failed", 10.0, announce=True, merge=True)
            since.update("lab", 3, "stopped", None, 11.0, announce=True)                                  # the user's stop
            self.assertFalse(es.kept_failure(since.get("lab", 3)))

    def test_forget_on_delete(self):
        with tempfile.TemporaryDirectory() as d:
            since = es.Since(d)
            since.update("lab", 3, "stopped", "its start failed", 10.0, announce=True)
            since.forget("lab", 3)
            self.assertEqual(since.get("lab", 3), {})                     # a new device given id 3 is never_built


class EmitState(unittest.TestCase):
    """The event path itself (live.emit_state): a failed start without a reason gets the default sentence and is kept."""
    def setUp(self):
        fake_core = types.ModuleType("core")
        fake_core.DATA, fake_core.EXTRA_ROUTES = "/unused", {}
        fake_core.Fail = type("Fail", (Exception,), {})
        fake_core.need_lab = lambda user: "/x.yaml"
        fake_term = types.ModuleType("term")
        fake_term.ws_handshake = fake_term.ws_send = fake_term.ws_recv = lambda *args: None
        with patch.dict(sys.modules, {"core": fake_core, "term": fake_term}):
            import live
        self.live, self.d = live, tempfile.mkdtemp()
        self.v1 = types.ModuleType("enginev1"); self.v1.SINCE = es.Since(self.d)
        root = types.SimpleNamespace(get=lambda k: "lab")
        self.sent = []
        self.lab = types.SimpleNamespace(tree=types.SimpleNamespace(getroot=lambda: root),
                                         emit=lambda p, by, prev=None: self.sent.append(p))

    def emit(self, payload):
        with patch.dict(sys.modules, {"enginev1": self.v1, "enginestate": es}):
            self.live.emit_state(self.lab, payload, "admin")

    def test_reasonless_failed_start_is_kept(self):
        self.emit({"op": "state", "node": 4, "state": "failed", "action": "start"})
        self.assertEqual(self.v1.SINCE.get("lab", 4)["reason"], es.DEFAULT_FAILED)
        self.assertEqual(self.sent[-1]["reason"], es.DEFAULT_FAILED)

    def test_failed_then_crashed_keeps_the_sentence(self):
        self.emit({"op": "state", "node": 4, "state": "failed", "action": "start", "reason": "its start failed: no licence"})
        self.emit({"op": "state", "node": 4, "state": "stopped", "action": "crashed"})
        self.assertEqual(self.v1.SINCE.get("lab", 4)["reason"], "its start failed: no licence")

    def test_a_second_refusal_says_its_own_sentence(self):
        """Review 12-02 round 2: a start refused before it began (no room, quota) is not a crash notice: its sentence
        replaces the one kept from an earlier refusal."""
        self.emit({"op": "state", "node": 4, "state": "failed", "action": "start", "reason": "not started: no room", "unstarted": True})
        self.emit({"op": "state", "node": 4, "state": "failed", "action": "start", "reason": "not started: over the quota", "unstarted": True})
        self.assertEqual(self.v1.SINCE.get("lab", 4)["reason"], "not started: over the quota")

    def test_crashed_then_failed_takes_the_sentence(self):
        self.emit({"op": "state", "node": 4, "state": "stopped", "action": "crashed"})
        self.emit({"op": "state", "node": 4, "state": "failed", "action": "start"})
        self.assertEqual(self.v1.SINCE.get("lab", 4)["reason"], es.DEFAULT_FAILED)


if __name__ == "__main__":
    unittest.main()

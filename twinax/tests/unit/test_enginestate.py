import os, sys, tempfile, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import enginestate as es

LAB = "9858adcd-0000-4000-8000-000000000001"


class NodeState(unittest.TestCase):
    def st(self, **f):
        return es.node_state({"machine_ok": True, **f})

    def test_the_six_states_are_distinct_and_each_has_its_facts(self):
        got = {
            "never_built": self.st(),
            "stopped": self.st(has_disk=True),
            "queued": self.st(has_disk=True, pending="start"),
            "started": self.st(running=True, has_disk=True),
            "ready": self.st(running=True, ready=True, has_pattern=True),
            "unreachable": es.node_state({"machine_ok": False, "running": True, "ready": True}),
        }
        self.assertEqual([v["name"] for v in got.values()], list(got))
        self.assertEqual(set(got), set(es.STATES))

    def test_readiness_is_never_a_guess(self):
        self.assertEqual(self.st(running=True, has_pattern=True)["readiness"], "pending")
        self.assertEqual(self.st(running=True)["readiness"], "unknown")          # a type with no pattern: unknown for as long as it runs
        self.assertEqual(self.st(running=True, ready=True, has_pattern=True)["readiness"], "ready")

    def test_a_silent_machine_wins_over_everything_and_is_not_stopped(self):
        for f in ({}, {"running": True}, {"running": True, "ready": True}, {"pending": "start"}, {"has_disk": True, "died": "crashed"}):
            s = es.node_state({"machine_ok": False, **f})
            self.assertEqual((s["name"], s["reason"]), ("unreachable", "its machine does not answer"))
        self.assertEqual(es.node_state({"machine_ok": False, "machine_why": "asleep"})["reason"], "asleep")

    def test_stopped_carries_why_when_twinax_did_not_ask(self):
        self.assertNotIn("reason", self.st(has_disk=True))
        self.assertEqual(self.st(has_disk=True, died="crashed")["reason"], "stopped on its own")
        self.assertEqual(self.st(has_disk=True, died="silent")["reason"], "its machine went silent")
        self.assertEqual(self.st(has_disk=True, died="shutdown")["reason"], "the server was shut down")
        self.assertEqual(self.st(has_disk=True, died="out of memory")["reason"], "out of memory")

    def test_a_running_device_is_never_queued_and_a_wiped_one_is_never_built(self):
        self.assertEqual(self.st(running=True, pending="start", has_disk=True)["name"], "started")
        self.assertEqual(self.st(has_disk=False, died="crashed")["name"], "never_built")


class Legacy(unittest.TestCase):
    def test_what_each_old_event_means(self):
        f = es.from_legacy
        self.assertEqual((f("starting"), f("reloading"), f("running", "start")), (("queued", None), ("queued", None), ("started", None)))
        self.assertEqual((f("stopped", "stop"), f("stopped", "crashed"), f("stopped", "wipe")), (("stopped", None), ("stopped", "crashed"), ("never_built", None)))
        self.assertEqual((f("failed", "start"), f("unavailable", "start")), (("stopped", None), ("unreachable", None)))
        self.assertEqual(f("wiped", "wipe"), ("never_built", None))
        self.assertEqual((f("stopping"), f("wiping"), f("failed", "stop")), (None, None, None))       # nothing changed yet


class Links(unittest.TestCase):
    def test_states(self):
        self.assertEqual(es.link_state({}), "up")
        self.assertEqual(es.link_state({"stopped": True}), "stopped")
        self.assertEqual(es.link_state({"disconnected": True}), "disconnected")
        self.assertEqual(es.link_state({"stopped": True, "disconnected": True}), "disconnected")


class Settled(unittest.TestCase):
    def n(self, name, wanted):
        return {"state": {"name": name}, "wanted": wanted}

    def test_settled_needs_no_pending_verb_and_every_state_as_wanted(self):
        ok = [self.n("ready", "running"), self.n("started", "running"), self.n("stopped", "stopped"), self.n("never_built", "stopped")]
        self.assertTrue(es.settled(ok))
        self.assertFalse(es.settled(ok, pending=[{"node": 1, "verb": "start"}]))
        self.assertFalse(es.settled(ok + [self.n("stopped", "running")]))
        self.assertFalse(es.settled(ok + [self.n("started", "stopped")]))
        self.assertFalse(es.settled(ok + [self.n("queued", "running")]))
        self.assertFalse(es.settled(ok, links=[{"pending": True}]))

    def test_an_unreachable_node_does_not_hold_it_back(self):
        self.assertTrue(es.settled([self.n("unreachable", "running"), self.n("ready", "running")]))

    def test_a_node_with_no_wanted_state_follows_what_is_observed(self):
        self.assertTrue(es.settled([{"state": {"name": "started"}, "wanted": None}]))      # started by EVE's own UI


class SinceStore(unittest.TestCase):
    def test_since_moves_only_when_the_state_changes_and_survives_a_restart(self):
        d = tempfile.mkdtemp()
        s = es.Since(d)
        self.assertEqual(s.update(LAB, 3, "started", None, 100.0), (100.0, None))
        self.assertEqual(s.update(LAB, 3, "started", None, 150.0), (100.0, None))          # still started: time-in-state keeps running
        self.assertEqual(s.update(LAB, 3, "ready", None, 160.0), (160.0, {"state": "started", "since": 100.0}))
        again = es.Since(d)                                                               # a restarted service
        self.assertEqual(again.update(LAB, 3, "ready", None, 999.0), (160.0, None))
        self.assertEqual(again.get(LAB, 3), {"state": "ready", "since": 160.0, "reason": None})
        self.assertEqual(again.update(LAB, 3, "stopped", "stopped on its own", 200.0)[1], {"state": "ready", "since": 160.0})
        self.assertEqual(again.get(LAB, 3)["reason"], "stopped on its own")

    def test_a_full_disk_never_refuses_the_reading_of_a_lab(self):
        d = tempfile.mkdtemp()
        full = es.Since(d)
        with patch.object(es.os, "replace", side_effect=OSError(28, "No space left on device")):
            with full.batch():
                self.assertEqual(full.update("L", 1, "started", None, 5.0)[0], 5.0)
            self.assertEqual(full.update("L", 1, "started", None, 9.0)[0], 5.0)
            full.update("L", 1, "stopped", None, 9.5)
        self.assertEqual(os.listdir(d), [])                    # no half file left behind
        full.update("L", 2, "started", None, 10.0)             # room again: the next change writes them all
        self.assertEqual(es.Since(d).get("L", 1)["since"], 9.5)

    def test_the_event_still_carries_the_state_before_when_a_read_saw_the_change_first(self):
        s = es.Since(tempfile.mkdtemp())
        s.update(LAB, 3, "started", None, 100.0, announce=True)
        self.assertEqual(s.update(LAB, 3, "stopped", None, 200.0), (200.0, {"state": "started", "since": 100.0}))      # a read, a moment before the event
        self.assertEqual(s.update(LAB, 3, "stopped", None, 200.2, announce=True), (200.0, {"state": "started", "since": 100.0}))
        self.assertEqual(s.update(LAB, 3, "stopped", None, 201.0, announce=True), (200.0, None))                       # told once
        self.assertEqual(s.update(LAB, 3, "started", None, 300.0, announce=True), (300.0, {"state": "stopped", "since": 200.0}))
        self.assertEqual(s.update(LAB, 3, "started", None, 301.0, announce=True), (300.0, None))                       # the event itself changed it: nothing kept

    def test_forget(self):
        d = tempfile.mkdtemp()
        s = es.Since(d)
        s.update(LAB, 3, "started", None, 1.0); s.update(LAB, 4, "started", None, 1.0)
        s.forget(LAB, 3)
        self.assertEqual((s.get(LAB, 3), s.get(LAB, 4)["state"]), ({}, "started"))
        s.forget(LAB)
        self.assertFalse(os.path.exists(os.path.join(d, f"{LAB}.json")))
        self.assertEqual(es.Since(d).get(LAB, 4), {})


if __name__ == "__main__":
    unittest.main()

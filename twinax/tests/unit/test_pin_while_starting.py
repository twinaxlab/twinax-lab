"""Audit M-49 (2026-12-04): a pin was allowed while the device's start was in flight: it ran on one machine, pinned to
another. The pin is refused (409, with the device's name) while a start or reload of it is pending; allowed otherwise."""
import os, sys, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import placement, unl  # noqa: E402

SAMPLE = os.path.join(os.path.dirname(__file__), "fixtures", "sample.unl")


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


class PinWhileStarting(unittest.TestCase):
    def setUp(self):
        tree = unl.load(open(SAMPLE).read())
        self.lab = types.SimpleNamespace(tree=tree)
        self.lab_id = tree.getroot().get("id")
        self.pending = []
        live = types.SimpleNamespace(can_edit=lambda u: None, lab_file=lambda u: "/x.yaml", outside_table=lambda lab_id: {},
                                     announce_placement=lambda *a, **k: None)
        engine = types.SimpleNamespace(get=lambda path: self.lab)
        ev1 = types.SimpleNamespace(WANTED=types.SimpleNamespace(pending=lambda lab_id: list(self.pending)))
        self.core = types.SimpleNamespace(EXTRA_ROUTES={}, Fail=Fail, TMP="/nonexistent")
        self.assigned = []
        self.cur, self.copy_at, self.seeded, self.running = None, None, [], False
        ctl = types.SimpleNamespace(is_running_remote=lambda *a: self.running, store=types.SimpleNamespace(all=lambda: [], get=lambda m: None),
                                    pin_conflict=lambda *a: None, placement=types.SimpleNamespace(member_of=lambda lab, node: self.cur),
                                    sync=types.SimpleNamespace(as_of=lambda *a, **k: self.copy_at, mark_seed=lambda lab, node: self.seeded.append(node)))
        self.p = patch.dict(sys.modules, {"live": live, "engine": engine, "enginev1": ev1})
        self.p.start()
        self.addCleanup(self.p.stop)
        patch.object(placement, "assign", lambda store, lab, node, member, *a, **k: (self.assigned.append(member), member)[1]).start()
        self.addCleanup(patch.stopall)
        placement.register(self.core, lambda: ctl)
        self.route = self.core.EXTRA_ROUTES[("POST", "/lab/placement")]

    def pin(self, node=1, member="master"):
        return self.route(types.SimpleNamespace(user={"tenant": 1, "username": "u"}, body={"node": node, "member": member}))

    def test_a_pin_never_marks_the_seed_itself_its_start_decides(self):
        """Review 12-07 item 1: marking at the pin started a device from the server's older copy on the very machine that
        held its newer disk (its placement read "master" once stopped). Where the copy came from decides, at the start
        (cluster.seed_elsewhere, tested in test_cluster_sync)."""
        self.copy_at = 1733300000.0
        self.pin(member="sat1")
        self.cur = "sat1"
        self.pin(member="sat1")
        self.assertEqual(self.seeded, [])

    def test_a_pin_is_refused_while_the_devices_start_is_under_way(self):
        self.pending = [{"node": 1, "verb": "start", "since": 0}]
        with self.assertRaises(Fail) as e:
            self.pin()
        self.assertEqual(e.exception.code, 409)
        self.assertIn("is starting", e.exception.msg)
        self.assertEqual(self.assigned, [])

    def test_a_pin_goes_when_nothing_or_only_a_stop_is_pending(self):
        self.assertEqual(self.pin()["node"], 1)
        self.pending = [{"node": 1, "verb": "stop", "since": 0}, {"node": 2, "verb": "start", "since": 0}]
        self.assertEqual(self.pin()["node"], 1)
        self.assertEqual(len(self.assigned), 2)


if __name__ == "__main__":
    unittest.main()

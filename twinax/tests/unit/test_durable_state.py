"""Audit M-06 (12-04): an empty or torn desired.json loaded as "nothing wanted" and every member stopped all its devices;
it was saved by rename without fsync. Now: synced, the previous good copy kept as .bak and used when the main file is
unreadable (said at ERROR); both unreadable still reads empty, said with its repair (fail-stop is the owner's D-1)."""
import json, os, sys, tempfile, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from test_cluster_desired import Cluster  # noqa: E402,F401  (imports cluster with a fake core first)
import cluster, placement  # noqa: E402


def rd(p):
    with open(p) as f:
        return json.load(f)


class Durable(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.p = os.path.join(self.dir, "desired.json")

    def test_save_syncs_the_file_before_the_rename_and_the_folder_after(self):
        order = []
        real_fsync, real_replace = os.fsync, os.replace
        with patch.object(placement.os, "fsync", lambda fd: order.append("fsync") or real_fsync(fd)), \
             patch.object(placement.os, "replace", lambda a, b: order.append("replace " + os.path.basename(b)) or real_replace(a, b)):
            placement.save_json(self.p, {"a": 1})
        self.assertEqual(order[:3], ["fsync", "replace desired.json", "fsync"])  # file, rename, folder (durable adds its own)
        placement.save_json(self.p, {"a": 2})
        self.assertEqual((rd(self.p + ".bak"), rd(self.p)), ({"a": 1}, {"a": 2}))

    def test_an_empty_main_file_uses_its_previous_copy(self):
        d = cluster.Desired(self.p)
        d.data = {"sat1": {"v": 500, "devices": [{"lab": "L", "node": 1}], "wipe": []}}
        d._save()
        d.data["sat1"]["v"] = 501
        d._save()
        open(self.p, "w").close()                                              # a power cut left it empty
        with self.assertLogs("twinax.placement", "ERROR") as logs:
            back = cluster.Desired(self.p)
        self.assertIn("one change older", logs.output[0])
        self.assertEqual(back.get("sat1")["devices"], [{"lab": "L", "node": 1}])
        back._commit("sat1")                                                   # the next change is still a new version
        self.assertGreater(back.version("sat1"), 501)

    def test_an_unreadable_main_file_never_replaces_its_good_copy(self):
        placement.save_json(self.p, {"good": 1})
        placement.save_json(self.p, {"good": 2})
        open(self.p, "w").write("{torn")
        placement.save_json(self.p, {"good": 3})
        self.assertEqual((rd(self.p + ".bak"), rd(self.p)), ({"good": 1}, {"good": 3}))

    def test_a_crash_between_the_two_renames_loads_the_last_state(self):
        """Batch 2 review item 5: main gone, .bak and .part present (the cut between the renames of save_json)."""
        d = cluster.Desired(self.p)
        d.data = {"sat1": {"v": 700, "devices": [{"lab": "L", "node": 4}], "wipe": []}}
        d._save()
        os.replace(self.p, self.p + ".bak")
        open(self.p + ".part", "w").write(json.dumps({"sat1": {"v": 701, "devices": [], "wipe": []}}))
        with self.assertLogs("twinax.placement", "ERROR"):
            back = cluster.Desired(self.p)
        self.assertEqual((back.version("sat1"), back.get("sat1")["devices"]), (700, [{"lab": "L", "node": 4}]))
        back._commit("sat1")
        self.assertGreater(back.version("sat1"), 701)

    def test_both_unreadable_reads_empty_and_says_how_to_repair(self):
        open(self.p, "w").write("{")
        open(self.p + ".bak", "w").write("")
        with self.assertLogs("twinax.placement", "ERROR") as logs:
            d = cluster.Desired(self.p)
        self.assertEqual(d.get("sat1")["devices"], [])
        self.assertIn("do not delete it", logs.output[0])

    def test_a_new_server_starts_empty_without_a_word(self):
        d = cluster.Desired(self.p)
        self.assertEqual(d.get("sat1")["devices"], [])

    def test_placement_uses_the_previous_copy_too(self):
        p = os.path.join(self.dir, "placement.json")
        placement.save_json(p, {"L": {"1": "sat1"}})
        placement.save_json(p, {"L": {"1": "sat1", "2": "sat1"}})
        open(p, "w").write("garbage")
        with self.assertLogs("twinax.placement", "ERROR"):
            s = placement.Store(p)
        self.assertEqual(s.member_of("L", 1), "sat1")


if __name__ == "__main__":
    unittest.main()


class FailStop(unittest.TestCase):
    """D-1 (lead, 12-04): desired.json and its .bak both unreadable: no list served, nothing written, no start here."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.p = os.path.join(self.dir, "desired.json")
        open(self.p, "w").write("{torn")
        open(self.p + ".bak", "w").write("")
        with self.assertLogs("twinax.placement", "ERROR"):
            self.d = cluster.Desired(self.p)

    def test_nothing_is_written_and_no_list_is_served(self):
        self.assertTrue(self.d.broken)
        for change in (lambda: self.d.put("sat1", {"lab": "L", "node": 1}), lambda: self.d.remove("sat1", "L", 1),
                       lambda: self.d.drop("sat1"), lambda: self.d._save()):
            with self.assertRaises(RuntimeError):
                change()
        self.assertEqual(open(self.p).read(), "{torn")                     # the broken file is never replaced
        self.assertIsNone(self.d.version("sat1"))                          # the heartbeat names no version
        self.d.touch("sat1")                                               # the heartbeat path never raises
        self.assertEqual(self.d.replace_addr("10.0.0.1", "10.0.0.2"), [])

    def test_a_missing_file_with_no_copy_is_a_new_server_not_broken(self):
        d = cluster.Desired(os.path.join(self.dir, "fresh.json"))
        self.assertFalse(d.broken)


class FailStopController(Cluster):
    def test_the_controller_serves_no_list_and_refuses_a_start_here(self):
        self.ctl.desired.broken = "desired.json and its previous copy are unreadable"
        cn = next(iter(self.ctl.store.all())).id
        with self.assertRaises(RuntimeError):
            self.ctl.get_desired(cn)
        import time as _t
        t0 = _t.monotonic()
        self.assertEqual(self.ctl.wait_change(cn, 7, "h1", hold_s=0.3), {"v": 7, "labs_h": "h1"})
        self.assertGreaterEqual(_t.monotonic() - t0, 0.25)                 # held, never a quick loop
        with self.assertRaises(RuntimeError):
            self.ctl.fence("L", 1)

    def test_while_broken_no_hash_asks_for_a_fetch_a_crash_is_still_told_and_a_member_stays_whole(self):
        """Review of D-1 (12-04): the heartbeat's labs_h made the member fetch /desired five times a second (each a 500 with a
        traceback); a member's crash report raised in unwant before the crash was told; remove_member left half a member."""
        cn = next(iter(self.ctl.store.all())).id
        self.ctl.labs_source = lambda: ["L"]
        self.assertIn("labs_h", self.ctl.heartbeat(cn, {"id": cn, "seq": 1}))
        self.ctl.desired.broken = "desired.json and its previous copy are unreadable"
        self.assertNotIn("labs_h", self.ctl.heartbeat(cn, {"id": cn, "seq": 2}))
        told = []
        self.ctl.on_device_failed = lambda lab, node, reason, oom=None: told.append((lab, node))
        self.ctl.report(cn, {"running": [{"lab": "L", "node": 3, "state": "running"}]})
        self.ctl.report(cn, {"running": [{"lab": "L", "node": 3, "state": "failed", "reason": "segfault"}]})
        self.assertEqual(told, [("L", 3)])
        with self.assertRaises(RuntimeError):
            self.ctl.remove_member(cn)
        self.assertIsNotNone(self.ctl.store.get(cn))

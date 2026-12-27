import csv, io, json, os, shutil, sqlite3, sys, tempfile, types, unittest
from contextlib import closing
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.LABS = "/unused/labs"
fake_core.EXTRA_ROUTES = {}
fake_core.tap = lambda tenant, node, iface: f"vunl{int(tenant)}_{int(node)}_{int(iface)}"
with patch.dict(sys.modules, {"core": fake_core}), patch("threading.Thread.start"):
    import events


class Events(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = os.path.join(self.temp.name, "events.sqlite")
        events._streak.clear()
        events._active.clear()
        events._failed_at.clear(); events._starting.clear(); events._held.clear()
        while not events._queue.empty():
            events._queue.get_nowait()

    def flush(self):
        items = []
        while not events._queue.empty():
            items.append(events._queue.get_nowait())
        events.write_batch(self.db, items)

    def engine_event(self, op, by="admin", at=1000):
        events.on_engine_event("/unused/x.yaml", {"v": 1, "op": op, "by": by, "at": at})

    def kinds(self, **kw):
        return [e["kind"] for e in events.read_events(self.db, "lab-a", **kw)]

    def test_engine_events_recorded_and_moves_skipped(self):
        with patch.object(events, "_lab_id", return_value="lab-a"):
            self.engine_event({"op": "move", "node": 1, "left": 5, "top": 5})
            self.engine_event({"op": "move_many", "items": []})
            self.engine_event({"op": "state", "nodes": [1], "state": "starting", "total": 1})
            self.engine_event({"op": "add_node", "ids": [4, 5]})
            self.engine_event({"op": "link", "a": {"node": 1, "iface": 0}, "b": {"node": 2, "iface": 1}, "network": 9})
            self.engine_event({"op": "set_node", "id": 1, "attrs": {"name": "r1"}})
            self.engine_event({"op": "set_node", "id": 1, "attrs": {"ram": 512}})
            self.engine_event({"op": "state", "node": 1, "state": "running", "action": "start"})
            self.engine_event({"op": "state", "node": 2, "state": "failed", "action": "stop"})
            self.engine_event({"op": "state", "node": 3, "state": "stopped", "action": "crashed"}, by="admin")
            self.engine_event({"op": "snapshot", "action": "take", "step": 1})
            self.engine_event({"op": "snapshot", "action": "taken", "point": "p", "label": "L"})
            self.flush()
        rows = events.read_events(self.db, "lab-a")
        self.assertEqual([e["kind"] for e in rows][::-1], [
            "device.add", "device.add", "link.add", "device.rename", "device.start", "device.failed",
            "device.crashed", "experiment.savepoint_taken"])
        link = next(e for e in rows if e["kind"] == "link.add")
        self.assertEqual((link["link"], link["user"], link["ts"]), ("1:0-2:1", "admin", 1.0))

    def test_one_failure_one_line_with_its_reason(self):
        """F16: a failed start gave two lines (the user's "failed" and the engine's "crashed"); now one, with the reason."""
        with patch.object(events, "_lab_id", return_value="lab-f"):
            self.engine_event({"op": "state", "node": 3, "state": "failed", "action": "start", "reason": "console port 1 is in use"})
            self.engine_event({"op": "state", "node": 3, "state": "stopped", "action": "crashed"}, by="twinax")
            self.flush()
        rows = events.read_events(self.db, "lab-f")
        self.assertEqual([e["kind"] for e in rows], ["device.failed"])
        self.assertEqual(rows[0]["detail"]["reason"], "console port 1 is in use")

    def test_a_reload_refused_before_its_stop_is_one_failure_line_of_a_device_that_runs_on(self):
        """Review of the C3 fix, item 2: state "running" with action reload was recorded as a reload done."""
        got = events.translate({"op": {"op": "state", "node": 6, "state": "running", "action": "reload", "kept": True,
                                       "reason": "R6 boots with UEFI ... It was not stopped"}})
        self.assertEqual(got, [("device.failed", 6, None, {"action": "reload", "kept": True,
                                                            "reason": "R6 boots with UEFI ... It was not stopped"})])

    def test_a_crash_on_its_own_is_kept(self):
        with patch.object(events, "_lab_id", return_value="lab-c"):
            self.engine_event({"op": "state", "node": 4, "state": "failed", "action": "start"})
            self.engine_event({"op": "state", "node": 4, "state": "running", "action": "start"})
            self.engine_event({"op": "state", "node": 4, "state": "stopped", "action": "crashed"})
            self.flush()
        self.assertEqual([e["kind"] for e in events.read_events(self.db, "lab-c")][::-1], ["device.failed", "device.start", "device.crashed"])

    def test_one_failure_one_line_when_the_crash_comes_first(self):
        """Review 12-02: a member's crash report (or the local pidfd notice) arrives before the failed start's result."""
        with patch.object(events, "_lab_id", return_value="lab-c"):
            self.engine_event({"op": "state", "nodes": [5], "state": "starting", "total": 1}, at=1000)
            self.engine_event({"op": "state", "node": 5, "state": "stopped", "action": "crashed"}, by="twinax", at=2000)
            self.engine_event({"op": "state", "node": 5, "state": "failed", "action": "start", "reason": "no licence"}, at=3000)
            self.flush()
        kinds = [e["kind"] for e in events.read_events(self.db, "lab-c")]
        self.assertEqual([k for k in kinds if k != "device.start"], ["device.failed"])

    def test_a_crash_during_a_start_that_then_runs_is_kept(self):
        """Review 12-02 round 2, item 4: the device died while its start was being confirmed, which then said running."""
        with patch.object(events, "_lab_id", return_value="lab-r"):
            self.engine_event({"op": "state", "nodes": [7], "state": "starting", "total": 1}, at=1000)
            self.engine_event({"op": "state", "node": 7, "state": "stopped", "action": "crashed"}, at=2000)
            self.engine_event({"op": "state", "node": 7, "state": "running", "action": "start"}, at=3000)
            self.flush()
        kinds = [e["kind"] for e in events.read_events(self.db, "lab-r")]
        self.assertIn("device.crashed", kinds)
        self.assertNotIn((7,), [k for k in events._starting])

    def test_an_unavailable_start_ends_its_mark(self):
        with patch.object(events, "_lab_id", return_value="lab-u"):
            self.engine_event({"op": "state", "nodes": [8], "state": "starting", "total": 1}, at=1000)
            self.engine_event({"op": "state", "node": 8, "state": "unavailable", "action": "start"}, at=2000)
            self.engine_event({"op": "state", "node": 8, "state": "stopped", "action": "crashed"}, at=9000)
            self.flush()
        self.assertIn("device.crashed", [e["kind"] for e in events.read_events(self.db, "lab-u")])

    def test_a_stop_says_a_crash_held_by_a_start_without_result(self):
        with patch.object(events, "_lab_id", return_value="lab-h"):
            self.engine_event({"op": "state", "nodes": [9], "state": "starting", "total": 1}, at=1000)
            self.engine_event({"op": "state", "node": 9, "state": "stopped", "action": "crashed"}, at=2000)
            self.engine_event({"op": "state", "node": 9, "state": "stopped", "action": "stop"}, at=3000)
            self.flush()
        self.assertIn("device.crashed", [e["kind"] for e in events.read_events(self.db, "lab-h")])

    def test_a_failed_stop_never_hides_a_later_crash(self):
        with patch.object(events, "_lab_id", return_value="lab-s"):
            self.engine_event({"op": "state", "node": 6, "state": "failed", "action": "stop"}, at=1000)
            self.engine_event({"op": "state", "node": 6, "state": "stopped", "action": "crashed"}, at=5000)
            self.flush()
        self.assertIn("device.crashed", [e["kind"] for e in events.read_events(self.db, "lab-s")])

    def test_alarm_starts_and_ends_once(self):
        caps = lambda lab, node: 100
        def feed(cpu):
            events.observe_samples([(1, "1", "lab-a", 7, cpu, 100, 0, 0, {"up_s": 900})], caps)
        for cpu in (95, 95):
            feed(cpu)
        self.flush()
        self.assertEqual(self.kinds(), [])
        for cpu in (95, 99, 99):
            feed(cpu)
        feed(10)
        feed(10)
        self.flush()
        self.assertEqual(self.kinds(), ["alarm.end", "alarm.start"])
        feed(10)
        events.observe_samples([], caps)
        self.flush()
        self.assertEqual(self.kinds(), ["alarm.end", "alarm.start"])

    def test_alarm_on_ram_and_device_gone(self):
        caps = lambda lab, node: None
        for _ in range(3):
            events.observe_samples([(1, "1", "lab-a", 7, None, 990, 0, 0, {"wall_used_mb": 950, "mem_max_mb": 1000})], caps)
        events.observe_samples([(2, "1", "lab-a", 8, None, 1, 0, 0, {})], caps)       # device 7 vanished
        self.flush()
        rows = events.read_events(self.db, "lab-a")
        self.assertEqual([e["kind"] for e in rows], ["alarm.end", "alarm.start"])
        self.assertEqual(rows[1]["detail"]["resource"], "ram")

    def test_a_normal_boot_raises_no_alarm(self):
        """12-21: a switch image at full CPU while it boots, its RAM all touched but under its wall, said a red "cpu+ram"."""
        def feed(own):
            for _ in range(4):
                events.observe_samples([(1, "1", "lab-a", 7, 200, 4090, 0, 0, {"wall_used_mb": 4090, "mem_max_mb": 4608, **own})], lambda lab, node: 200)
            self.flush()
            return self.kinds()
        self.assertEqual(feed({"up_s": 60}), [])
        self.assertEqual(feed({"up_s": 130, "ready": 118.2}), ["alarm.start"])     # ready, and still at full CPU: now it is said
        self.assertEqual(events.read_events(self.db, "lab-a")[0]["detail"]["resource"], "cpu")
        events.observe_samples([(1, "1", "lab-a", 8, 1, 1, 0, 0, {})], lambda lab, node: 200)       # stopped
        self.assertEqual(feed({"up_s": 700}), ["alarm.start", "alarm.end", "alarm.start"])     # a type that never says "ready"

    def test_filters_and_prune(self):
        for ts, kind, node in ((10, "device.add", 1), (20, "link.add", 2), (30, "alarm.start", 1)):
            events.record("lab-a", "u", kind, node, ts=ts)
        events.record("lab-b", "u", "device.add", 1, ts=40)
        self.flush()
        self.assertEqual(self.kinds(kind="alarms"), ["alarm.start"])
        self.assertEqual(self.kinds(node=1), ["alarm.start", "device.add"])
        self.assertEqual(self.kinds(since=15), ["alarm.start", "link.add"])
        events.prune(self.db, 25)
        self.assertEqual(self.kinds(), ["alarm.start"])
        self.assertEqual(len(events.read_events(self.db, "lab-b")), 1)

    def test_export_csv_and_jsonl(self):
        events.record("lab-a", "u", "link.add", 1, "1:0", {"network": 3}, ts=2)
        events.record("lab-a", "u", "device.add", 2, ts=1)
        self.flush()
        ctype, data = events.export(self.db, "lab-a", "csv")
        rows = list(csv.DictReader(io.StringIO(data.decode())))
        self.assertEqual([r["kind"] for r in rows], ["device.add", "link.add"])
        self.assertEqual(json.loads(rows[1]["detail"]), {"network": 3})
        ctype, data = events.export(self.db, "lab-a", "jsonl")
        lines = [json.loads(x) for x in data.decode().splitlines()]
        self.assertEqual([x["node"] for x in lines], [2, 1])

    def test_route_events(self):
        self.assertEqual(events.route_event("POST", "/link/state", {"node": 1, "iface": 0, "up": False}, {}, {})[0],
                         "experiment.link_down")
        self.assertEqual(events.route_event("POST", "/link/quality", {"node": 1, "iface": 0, "loss_pct": 5}, {}, {})[3],
                         {"loss_pct": 5})
        self.assertEqual(events.route_event("POST", "/configsets/apply", {"name": "a"}, {}, {})[0], "experiment.config_apply")
        self.assertEqual(events.route_event("POST", "/workbook/run", {}, {}, {"tasks": [], "passed": 3, "total": 4}),
                         ("experiment.checks", None, None, {"passed": 3, "total": 4}))
        self.assertIsNone(events.route_event("GET", "/link/state", {}, {}, {}))

    def test_the_last_lines_of_a_lab_deleted_right_after_stay_under_its_id_and_leave_no_trace_in_the_log(self):
        # audit 66: the writer resolved the id when it ran; a lab deleted by then was opened again and its lines dropped
        sample = os.path.join(os.path.dirname(__file__), "fixtures", "sample.unl")
        path = os.path.join(self.temp.name, "gone.yaml")
        shutil.copy(sample, path)
        engine = events.engine
        self.addCleanup(engine.forget_all)
        engine.forget_all()
        engine.get(path)                                   # the lab the event came from
        events.record(path, "admin", "device.stop", 1, None, {})
        engine.forget(path)                                # the delete: saved, dropped from memory, file removed
        os.remove(path)
        with self.assertNoLogs(events.log, "ERROR"):
            self.flush()
        self.assertEqual([e["kind"] for e in events.read_events(self.db, "8389f4fd-5044-466e-bccc-9cb9c2bfee39")],
                         ["device.stop"])

    def test_recording_never_raises(self):
        with patch.object(events._queue, "put_nowait", side_effect=RuntimeError):
            events.record("lab-a", "u", "device.add")
        events.on_engine_event("/x.yaml", None)
        events.on_engine_event("/x.yaml", {"op": {"op": "add_node", "ids": 5}})
        with patch.object(events, "_lab_id", side_effect=RuntimeError):
            events.record("lab-a", "u", "device.add")
            self.flush()
        self.assertEqual(self.kinds(), [])
        events.record("lab-a", "u", "device.add", "not-a-number")
        self.flush()
        self.assertEqual(self.kinds(), [])


if __name__ == "__main__":
    unittest.main()

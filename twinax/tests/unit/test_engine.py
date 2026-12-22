import os, shutil, sys, tempfile, threading, time, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import engine, labstore, unl  # noqa: E402

SAMPLE = os.path.join(os.path.dirname(__file__), "fixtures", "sample.unl")


def read(path):
    with open(path) as f:
        return f.read()


def pos_on_disk(path, node=1):
    v = unl.view(labstore.tree(path))
    return v["nodes"][node]["left"], v["nodes"][node]["top"]


class Engine(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "lab.yaml")
        shutil.copy(SAMPLE, self.path)
        engine.forget_all()
        self.lab = engine.get(self.path)

    def tearDown(self):
        engine.forget_all()
        shutil.rmtree(self.dir, ignore_errors=True)

    def move(self, left, top=1, node=1):
        return self.lab.apply({"op": "move", "node": node, "left": left, "top": top}, "admin")

    def test_apply_bumps_version_and_notifies(self):
        got = []
        engine.subscribe(self.path, got.append)
        ev = self.move(10)
        self.assertEqual((ev["v"], ev["by"]), (1, "admin"))
        self.assertEqual(got[0]["v"], 1)
        self.assertEqual(got[0]["op"]["left"], 10)
        self.assertIsInstance(ev["at"], int)

    def test_an_attribute_edit_carries_the_values_it_replaced(self):
        left, top = pos_on_disk(self.path)
        ev = self.lab.apply({"op": "move", "node": 1, "left": 555, "top": 444}, "moh")
        self.assertEqual(ev["prev"], {"left": left, "top": top})
        ev = self.lab.apply({"op": "move_many", "items": [{"kind": "node", "id": 1, "left": 1, "top": 2}]}, "moh")
        self.assertEqual(ev["prev"], {"items": [{"kind": "node", "id": 1, "left": 555, "top": 444}]})
        name = unl.view(self.lab.tree)["nodes"][1]["name"]
        ev = self.lab.apply({"op": "set_node", "id": 1, "attrs": {"name": "renamed"}}, "moh")
        self.assertEqual(ev["prev"], {"attrs": {"name": name}})
        self.assertNotIn("prev", self.lab.apply({"op": "add_network", "name": "n", "left": 1, "top": 1}, "moh"))      # nothing was there before

    def test_write_within_50ms(self):
        """One edit is saved by the one timer it arms, 50 ms later, never by the edit itself. The wait armed and the save's own
        processor time are judged, not the clock: a busy machine or a slow disk made the save late and the test red."""
        real, armed, go, cost = threading.Timer, [], threading.Event(), []
        self.addCleanup(go.set)

        def timer(delay, save):
            def held():                                           # the real timer; its save waits until the file was looked at
                go.wait(30)
                t = time.thread_time()
                save()
                cost.append(time.thread_time() - t)
            armed.append(delay)
            return real(delay, held)
        with patch.object(engine.threading, "Timer", timer):
            self.move(11)
            t = self.lab._timer
            self.assertNotEqual(pos_on_disk(self.path)[0], 11)    # not written synchronously
            self.assertEqual(len(armed), 1)
            self.assertLessEqual(armed[0], 0.05)
            go.set()
            t.join(30)
        self.assertEqual(pos_on_disk(self.path)[0], 11)           # by that timer alone: no second one was needed
        self.assertEqual(len(armed), 1)
        self.assertLess(cost[0], 0.1)                             # what was left of the old limit of 150 ms for the save itself
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o644")

    def test_debounce_burst(self):
        start = time.time()
        for i in range(120):
            self.move(i)
            time.sleep(2 / 120)
        took = time.time() - start
        time.sleep(0.15)
        self.assertLessEqual(self.lab.writes, took / engine.WRITE_DELAY + 2)
        self.assertEqual(pos_on_disk(self.path)[0], 119)

    def test_external_write_reloads(self):
        got = []
        engine.subscribe(self.path, got.append)
        self.lab.flush()
        text = read(self.path).replace('name="PC2"', 'name="PC2-ext"')
        time.sleep(0.01)
        with open(self.path, "w") as f:
            f.write(text)
        os.utime(self.path, ns=(time.time_ns(), time.time_ns() + 10_000_000))
        self.assertTrue(self.lab.reload_if_changed())
        self.assertEqual(self.lab.snapshot()["lab"]["nodes"][2]["name"], "PC2-ext")
        self.assertTrue(any(e.get("reload") for e in got))
        self.assertFalse(self.lab.reload_if_changed())             # only once

    def test_own_write_is_not_external(self):
        self.move(12)
        self.lab.flush()
        self.assertFalse(self.lab.reload_if_changed())

    def test_pending_edit_flushed_before_reload(self):
        self.move(13)                                              # pending, not yet on disk
        self.lab.flush()
        self.assertEqual(pos_on_disk(self.path)[0], 13)

    def test_external_change_keeps_pending(self):
        self.lab.flush()
        self.move(13)                                              # pending, not yet on disk
        text = read(self.path).replace('name="PC2"', 'name="PC2-ext"')
        with open(self.path, "w") as f:
            f.write(text)
        os.utime(self.path, ns=(time.time_ns(), time.time_ns() + 10_000_000))
        self.assertTrue(self.lab.reload_if_changed())
        v = unl.view(labstore.tree(self.path))
        self.assertEqual((v["nodes"][2]["name"], v["nodes"][1]["left"]), ("PC2-ext", 13))

    def test_an_external_write_inside_the_write_delay_is_kept(self):
        """Audit M-08 (12-04): EVE saved a node change during twinax's 50 ms debounce; the timer wrote the older tree over it."""
        self.lab.flush()
        self.move(777)                                             # pending, its timer not fired yet
        text = read(self.path).replace('name="PC2"', 'name="PC2-eve"')
        with open(self.path, "w") as f:
            f.write(text)
        os.utime(self.path, ns=(time.time_ns(), time.time_ns() + 10_000_000))
        self.lab.flush()                                           # the timer fires before the watcher looked
        v = unl.view(labstore.tree(self.path))
        self.assertEqual((v["nodes"][2]["name"], v["nodes"][1]["left"]), ("PC2-eve", 777))

    def test_a_failed_save_keeps_the_edit_and_tries_again(self):
        """Audit M-09 (12-04): a save that raised (disk full) had cleared its timer: the edit lived only in memory."""
        self.lab.flush()
        real = engine.os.replace
        fails = [1]
        def flaky(a, b):
            if fails:
                fails.pop()
                raise OSError(28, "No space left on device")
            return real(a, b)
        engine.RETRY_SAVE, old = 0.05, engine.RETRY_SAVE
        try:
            engine.os.replace = flaky
            self.move(321)
            with self.assertRaises(OSError):                       # a caller reading the file next must not go on
                self.lab.flush()
            self.assertIsNotNone(self.lab._dirty_since)
            time.sleep(0.4)                                        # the retry timer saves it
            self.assertEqual(pos_on_disk(self.path)[0], 321)
            self.assertIsNone(self.lab._dirty_since)
            self.assertFalse([f for f in os.listdir(self.dir) if f.endswith(".tmp")])
        finally:
            engine.os.replace, engine.RETRY_SAVE = real, old

    def test_a_lab_whose_folder_is_gone_stops_retrying(self):
        """Review of M-09: the retry never ended for a lab whose folder was deleted (a timer and a log line every 2 s)."""
        self.move(5)
        shutil.rmtree(self.dir)
        self.assertTrue(self.lab.flush())                          # said once, edits dropped, nothing armed
        self.assertIsNone(self.lab._dirty_since)
        self.assertIsNone(self.lab._timer)

    def test_forget_of_an_unsaved_lab_raises_and_keeps_it(self):
        """Review of M-09: forget() cancelled the retry and the caller moved the file without the edits."""
        real = engine.os.replace
        engine.os.replace = lambda a, b: (_ for _ in ()).throw(OSError(28, "No space left on device"))
        try:
            self.move(66)
            with self.assertRaises(OSError):
                engine.forget(self.path)
            self.assertIs(engine.get(self.path), self.lab)        # still known, still retried
        finally:
            engine.os.replace = real
        self.lab.flush()
        self.assertEqual(pos_on_disk(self.path)[0], 66)

    def test_an_unsaved_idle_lab_is_not_dropped(self):
        real = engine.os.replace
        engine.os.replace = lambda a, b: (_ for _ in ()).throw(OSError(28, "No space left on device"))
        try:
            self.move(67)
            self.lab.used = 0                                      # idle for ever, nobody subscribed
            engine.IDLE_DROP, old = 0, engine.IDLE_DROP
            lab, items = self.lab, None
            engine._watch_one(self.path, lab)                      # one look of the watcher
            self.assertIs(engine._labs.get(self.path), lab)
        finally:
            engine.os.replace, engine.IDLE_DROP = real, old

    def test_an_outside_write_and_a_failed_save_still_send_one_reload(self):
        """Review of M-09 item 5: the reload taken just before a failed save was never announced."""
        got = []
        engine.subscribe(self.path, got.append)
        self.lab.flush()
        self.move(70)
        text = read(self.path).replace('name="PC2"', 'name="PC2-eve"')
        with open(self.path, "w") as f:
            f.write(text)
        os.utime(self.path, ns=(time.time_ns(), time.time_ns() + 10_000_000))
        real = engine.os.replace
        engine.os.replace = lambda a, b: (_ for _ in ()).throw(OSError(28, "No space left on device"))
        try:
            with self.assertRaises(OSError):
                self.lab.flush()
        finally:
            engine.os.replace = real
        self.assertEqual(sum(1 for e in got if e.get("reload")), 1)
        vs = [e["v"] for e in got]
        self.assertEqual(vs, sorted(vs))                            # in version order

    def test_save_at_stop_is_bounded_and_saves_the_others(self):
        """Review of M-09 item 3: the stop's save waited without limit on a lab lock held by a stalled browser."""
        other = os.path.join(self.dir, "other.yaml")
        shutil.copy(SAMPLE, other)
        busy = engine.get(other)
        self.move(88)
        busy.apply({"op": "move", "node": 1, "left": 99, "top": 1}, "admin")
        held = threading.Event()
        def hold():
            with busy.lock:
                held.set(); time.sleep(2)
        threading.Thread(target=hold, daemon=True).start()
        held.wait()
        t0 = time.monotonic()
        done = engine.save_at_stop(timeout=0.5)
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertFalse(done)
        self.assertEqual(list(engine._labs)[0], self.path)
        self.assertEqual(pos_on_disk(self.path)[0], 88)           # the free lab was saved before the busy one held the stop

    def test_a_save_during_an_eve_write_is_not_overwritten(self):
        """Audit N-1 (12-04, reproduced): EVE-NG reads the lab, twinax saves user B's move, EVE-NG writes its older copy with
        user A's new device: B's move was gone from disk and memory. Now B's save waits and lands on top of EVE's file."""
        self.lab.flush()
        with engine.eve_writing(self.path):
            text = read(self.path)                                 # EVE-NG reads the file
            self.move(321)                                         # user B moves node 1 meanwhile
            self.lab._quiet()                                      # twinax's timer save waits for EVE-NG
            with open(self.path, "w") as f:                        # EVE-NG writes its older copy, with A's change
                f.write(text.replace('name="PC2"', 'name="PC2-eve"'))
            os.utime(self.path, ns=(time.time_ns(), time.time_ns() + 10_000_000))
        v = unl.view(labstore.tree(self.path))
        self.assertEqual((v["nodes"][2]["name"], v["nodes"][1]["left"]), ("PC2-eve", 321))
        self.assertIsNone(self.lab._dirty_since)

    def eve_write_in_thread(self, during, hold=0.3):
        """EVE-NG's API call in another thread: reads the file, `during()` runs, then it writes its older copy with A's change."""
        inside, done = threading.Event(), threading.Event()
        def eve():
            with engine.eve_writing(self.path):
                text = read(self.path)
                inside.set()
                time.sleep(hold)
                with open(self.path, "w") as f:
                    f.write(text.replace('name="PC2"', 'name="PC2-eve"'))
                os.utime(self.path, ns=(time.time_ns(), time.time_ns() + 10_000_000))
            done.set()
        t = threading.Thread(target=eve, daemon=True); t.start()
        inside.wait(5)
        out = during()
        t.join(5)
        return out

    def test_flush_during_an_eve_write_waits_for_it_and_saves_on_top(self):
        """Review of N-1, item 1: flush() said "saved" while the save was only deferred, so a start, a clone or a save point
        read the file without B's edit. It waits for EVE-NG's write, then saves B's edit on top of it."""
        self.lab.flush()
        self.move(321)
        self.eve_write_in_thread(self.lab.flush)
        v = unl.view(labstore.tree(self.path))
        self.assertEqual((v["nodes"][2]["name"], v["nodes"][1]["left"]), ("PC2-eve", 321))

    def test_forget_during_an_eve_write_keeps_the_edits(self):
        """Item 1: forget() (rename, move, trash) cancelled the timer of a deferred save: the edits were lost for good."""
        self.lab.flush()
        self.move(654)
        self.eve_write_in_thread(lambda: engine.forget(self.path))
        self.assertEqual(pos_on_disk(self.path)[0], 654)

    def test_a_flush_that_outwaits_eve_raises_and_keeps_the_edits(self):
        self.lab.flush()
        self.move(777)
        with patch.object(engine, "EVE_WAIT_S", 0.1):
            with self.assertRaises(OSError):
                self.eve_write_in_thread(self.lab.flush, hold=0.5)
        self.assertIsNotNone(self.lab._dirty_since)
        self.lab.flush()
        self.assertEqual(pos_on_disk(self.path)[0], 777)

    def test_a_flush_in_the_late_window_of_a_timed_out_eve_call_does_not_wait(self):
        """Review round 2, item 4: after an EVE-NG call timed out, its gate stays EVE_LATE_S; a flush there waited the full
        EVE_WAIT_S holding the caller's lab lock, then failed anyway. It fails at once (the edits kept, saved after)."""
        self.lab.flush()
        self.move(135)
        with patch.object(engine, "EVE_LATE_S", 0.5):
            with self.assertRaises(TimeoutError):
                with engine.eve_writing(self.path):
                    raise TimeoutError("timed out")
            t0 = time.monotonic()
            with self.assertRaises(OSError):
                self.lab.flush()
            self.assertLess(time.monotonic() - t0, 0.3)
            time.sleep(0.7)                                        # the late window is over: saved on top
        self.lab.flush()
        self.assertEqual(pos_on_disk(self.path)[0], 135)

    def test_the_stop_saves_even_during_an_eve_write(self):
        """Item 1: save_at_stop said True with the edits only deferred; nothing saves them after the stop."""
        self.lab.flush()
        self.move(432)
        self.assertTrue(self.eve_write_in_thread(lambda: engine.save_at_stop(timeout=2)))

    def test_an_eve_write_waits_for_a_save_already_under_way(self):
        """Item 3: a save past its busy check and an EVE-NG write entering then: EVE-NG read the old file, the save landed,
        EVE-NG wrote its older copy over it and nothing was left to replay. The write now waits for the save."""
        self.lab.flush()
        self.move(246)
        in_replace, go, order = threading.Event(), threading.Event(), []
        real = os.replace
        def slow(a, b):
            if b == self.path:
                in_replace.set(); go.wait(5)
            real(a, b); order.append("saved")
        with patch.object(engine.os, "replace", slow):
            t = threading.Thread(target=self.lab.flush, daemon=True); t.start()
            in_replace.wait(5)
            def eve():
                with engine.eve_writing(self.path):
                    order.append("eve reads")
            e = threading.Thread(target=eve, daemon=True); e.start()
            time.sleep(0.2)
            self.assertEqual(order, [])                            # EVE-NG's call has not begun
            go.set(); t.join(5); e.join(5)
        self.assertEqual(order, ["saved", "eve reads"])

    def test_flush_all_saves_every_open_lab(self):
        self.lab.flush()
        self.move(42)
        engine.flush_all()
        self.assertEqual(pos_on_disk(self.path)[0], 42)

    def test_apply_sees_unwatched_external_replace(self):
        """No subscriber, so the watcher does not look; the file is replaced; the next edit must build on the new file."""
        text = read(self.path).replace('name="PC2"', 'name="PC2-new"').replace('id="8389f4fd', 'id="11111111')
        os.remove(self.path)
        with open(self.path, "w") as f:
            f.write(text)
        os.utime(self.path, ns=(time.time_ns(), time.time_ns() + 10_000_000))
        self.move(14)
        self.lab.flush()
        v = unl.view(labstore.tree(self.path))
        self.assertEqual((v["id"][:8], v["nodes"][2]["name"], v["nodes"][1]["left"]), ("11111111", "PC2-new", 14))

    def test_get_sees_a_lab_re_made_at_the_same_path(self):
        """Deleted and imported again behind twinax's back (EVE's API): every reader (ops, placement, cluster) gets the new lab id,
        and the old lab's unsaved edits are not put on the new one."""
        self.lab._pending = [{"op": "move", "node": 1, "left": 999, "top": 1}]    # an edit of the OLD lab not saved yet
        text = read(self.path).replace('id="8389f4fd', 'id="22222222')
        os.remove(self.path)
        with open(self.path, "w") as f:
            f.write(text)
        os.utime(self.path, ns=(time.time_ns(), time.time_ns() + 10_000_000))
        lab = engine.get(self.path)
        self.assertIs(lab, self.lab)
        self.assertEqual(lab.tree.getroot().get("id")[:8], "22222222")
        self.assertNotEqual(unl.view(lab.tree)["nodes"][1]["left"], 999)

    def test_snapshot_sees_unwatched_external_change(self):
        text = read(self.path).replace('name="PC2"', 'name="PC2-snap"')
        with open(self.path, "w") as f:
            f.write(text)
        os.utime(self.path, ns=(time.time_ns(), time.time_ns() + 10_000_000))
        self.assertEqual(self.lab.snapshot()["lab"]["nodes"][2]["name"], "PC2-snap")

    def test_emit_event_without_edit(self):
        got = []
        engine.subscribe(self.path, got.append)
        before = read(self.path)
        ev = self.lab.emit({"op": "state", "node": 1, "state": "running"}, "admin")
        self.assertEqual((ev["v"], got[0]["op"]["state"]), (1, "running"))
        time.sleep(0.1)
        self.assertEqual(read(self.path), before)                  # nothing to save
        self.assertEqual(self.lab.writes, 0)

    def test_events_since(self):
        for i in range(3):
            self.move(i)
        self.assertEqual([e["v"] for e in self.lab.events_since(1)], [2, 3])
        self.assertEqual(self.lab.events_since(3), [])
        for i in range(600):
            self.move(i)
        self.assertIsNone(self.lab.events_since(1))

    def test_a_page_of_another_run_of_the_lab_is_sent_a_snapshot(self):
        """Final list 39 (reader of the app fixes): the count also starts again when a lab leaves memory without a restart (idle
        for 10 min, or forgotten): a page at 5 was handed the events of another run on top of its own base."""
        first = getattr(self.lab, "run", None)                           # what the page was told in its hello
        for i in range(5):
            self.move(i)
        engine.forget(self.path)
        again = engine.get(self.path)
        for i in range(7):
            again.apply({"op": "move", "node": 1, "left": 10 * i, "top": 7}, "bob")
        since = lambda v, run: again.events_since(v, run) if first else again.events_since(v)
        self.assertIsNone(since(5, first))
        self.assertEqual([e["v"] for e in since(5, again.run)], [6, 7])
        self.assertEqual([e["v"] for e in again.events_since(5)], [6, 7])     # a page that sends no run (an older one): as before

    def test_a_page_ahead_of_the_lab_is_sent_a_snapshot(self):
        """App audit 4: the service restarted (its count starts again at 0) and a page comes back at 5: it is not told
        "nothing missed" (an empty list), it gets the whole lab."""
        self.move(1)
        self.assertIsNone(self.lab.events_since(5))
        self.assertEqual(self.lab.events_since(1), [])

    def test_bad_op_changes_nothing(self):
        with self.assertRaises(unl.OpError):
            self.lab.apply({"op": "move", "node": 99, "left": 1, "top": 1}, "admin")
        self.assertEqual(self.lab.version, 0)

    def test_one_lab_per_path(self):
        self.assertIs(engine.get(self.path), self.lab)

    def test_concurrent_applies(self):
        def worker(n):
            for i in range(50):
                self.move(i, node=n)
        ts = [threading.Thread(target=worker, args=(n,)) for n in (1, 2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(self.lab.version, 100)
        self.assertEqual(sorted(e["v"] for e in self.lab.history)[-1], 100)


if __name__ == "__main__":
    unittest.main()

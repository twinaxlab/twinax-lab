import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import syncstore

LAB = "11111111-2222-3333-4444-555555555555"


class Fake:
    """qemu-img stand-in: `commit` appends the increment's text to its backing file, so the merged copy is checkable."""
    def __init__(self, fail=None):
        self.calls, self.fail, self.backing = [], fail, {}

    def __call__(self, cmd):
        self.calls.append(cmd)
        if self.fail and self.fail in cmd:
            return 1, "boom"
        if cmd[1] == "rebase":
            self.backing[cmd[-1]] = cmd[cmd.index("-b") + 1]
        if cmd[1] == "commit":
            inc = cmd[-1]
            over = self.backing.get(inc) or self.backing[inc + ".part"]          # it is in the file: a rename takes it along
            with open(over, "a") as b, open(inc) as i:
                b.write(i.read())
        return 0, ""


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = 1000.0
        self.run = Fake()
        self.s = syncstore.SyncStore(os.path.join(self.tmp.name, "sync"), self.run, lambda: self.t)

    def tearDown(self):
        self.tmp.cleanup()

    def up(self, text, **kw):
        p = os.path.join(self.tmp.name, f"up{len(os.listdir(self.tmp.name))}.part")
        open(p, "w").write(text)
        a = dict(lab=LAB, node=3, disk="hda.qcow2", gen="g1", seq=0, kind="full", path=p, base="/base/hda.qcow2")
        a.update(kw)
        a["disk"] = a["disk"].replace(".", "_")
        return self.s.receive(**a)

    def overlay(self):
        return open(self.s.overlay_path(LAB, 3, "hda_qcow2")).read()

    def test_full_then_increments_merge(self):
        self.assertEqual(self.up("A")["ok"], True)
        self.assertEqual(self.up("B", seq=1, kind="inc")["seq"], 1)
        self.assertEqual(self.up("C", seq=2, kind="inc")["seq"], 2)
        self.assertEqual(self.overlay(), "ABC")
        self.assertEqual(self.s.state(LAB, 3)["hda_qcow2"]["seq"], 2)

    def test_a_copy_replaced_half_way_is_dropped_at_the_next_start(self):
        """Codex part 3, A13: a full copy replaced the old file before its record said so; a cut in between left the new
        file under the old generation, and a seed tag given before named other contents."""
        from unittest import mock
        self.assertTrue(self.up("A")["ok"])
        with mock.patch.object(self.s, "_write_meta", side_effect=SystemExit):          # the service cut right there
            with self.assertRaises(SystemExit):
                self.up("NEW", gen="g2")
        d = self.s._dir(LAB, 3, "hda_qcow2")
        self.assertTrue(os.path.exists(os.path.join(d, self.s.PUBLISHING)))
        # final review 12-09, C26: until then no reader takes the new file under the old record's time
        self.assertIsNone(self.s.overlay_path(LAB, 3, "hda_qcow2"))
        self.assertEqual(self.s.state(LAB, 3), {})
        self.s.sweep()                                                                 # the next start
        self.assertIsNone(self.s.overlay_path(LAB, 3, "hda_qcow2"))
        self.assertEqual(self.s.state(LAB, 3), {})                                     # no copy: the next is a full one
        self.assertTrue(self.up("B", gen="g3")["ok"])
        self.assertFalse(os.path.exists(os.path.join(d, self.s.PUBLISHING)))           # a whole publication leaves no mark

    def test_a_copy_is_pointed_at_its_image_in_the_images_own_format(self):
        """A vMX's hdc.qcow2 is a raw disk: its copy pointed at it as qcow2 refused every increment (lane l6d, 12-07)."""
        raw, q = os.path.join(self.tmp.name, "hdc.qcow2"), os.path.join(self.tmp.name, "hda.qcow2")
        open(raw, "wb").write(b"\0" * 512)
        open(q, "wb").write(b"QFI\xfb" + b"\0" * 508)
        self.up("A", base=raw)
        self.up("B", disk="hda.qcow2", base=q, lab=LAB)
        rebases = [c for c in self.run.calls if c[:3] == ["qemu-img", "rebase", "-u"] and c[c.index("-b") + 1] in (raw, q)]
        self.assertEqual([(c[c.index("-b") + 1], c[c.index("-F") + 1]) for c in rebases], [(raw, "raw"), (q, "qcow2")])

    def test_a_copy_pointed_at_a_raw_image_as_qcow2_is_pointed_again_and_takes_its_increment(self):
        """Review 12-07 item 3: a copy taken before the format fix refused every increment until its QEMU restarted."""
        raw = os.path.join(self.tmp.name, "hdc.qcow2")
        open(raw, "wb").write(b"\0" * 512)
        self.up("A", base=raw)
        fixed = []
        real = self.run.__call__
        def run(cmd):                                              # the first commit fails as qemu-img did on the old copy
            if cmd[1] == "commit" and not fixed:
                return 1, "Could not open backing file: Image is not in qcow2 format"
            if cmd[1] == "rebase" and "raw" in cmd:
                fixed.append(cmd)
            return real(cmd)
        self.s.run = run
        self.assertEqual(self.up("B", seq=1, kind="inc", base=raw)["seq"], 1)
        self.assertEqual(len(fixed), 1)
        self.assertEqual(self.overlay(), "AB")

    def test_an_increment_that_could_not_be_pointed_at_the_copy_is_never_committed(self):
        """Review 2 of 12-07: the retry ran after a failed rebase too, and committed the increment into the agent's image path."""
        raw = os.path.join(self.tmp.name, "hdc.qcow2")
        open(raw, "wb").write(b"\0" * 512)
        self.up("A", base=raw)
        calls = []
        real = self.run.__call__
        def run(cmd):
            calls.append(cmd)
            if cmd[1] == "rebase" and cmd[-1].endswith("inc-1.qcow2.part"):
                return 127, "fork failed"
            return real(cmd)
        self.s.run = run
        with self.assertRaises(syncstore.SyncError):
            self.up("B", seq=1, kind="inc", base=raw)
        self.assertFalse([c for c in calls if c[1] == "commit"])
        self.assertEqual(self.overlay(), "A")
        self.assertEqual(self.s.state(LAB, 3)["hda_qcow2"]["seq"], 0)

    def test_duplicate_is_acknowledged_not_applied_twice(self):
        self.up("A"); self.up("B", seq=1, kind="inc")
        self.assertEqual(self.up("B", seq=1, kind="inc"), {"ok": True, "seq": 1})
        self.assertEqual(self.overlay(), "AB")

    def test_gap_answers_the_seq_expected(self):
        self.up("A")
        self.assertEqual(self.up("D", seq=3, kind="inc"), {"ok": False, "expect": 1})
        self.assertEqual(self.overlay(), "A")

    def test_new_generation_needs_a_full(self):
        self.up("A")
        self.assertEqual(self.up("X", gen="g2", seq=1, kind="inc"), {"ok": False, "expect": 0, "need": "full"})
        self.up("Z", gen="g2")
        self.assertEqual(self.overlay(), "Z")

    def test_failed_apply_keeps_the_old_copy_and_leaves_no_part(self):
        self.up("A")
        self.run.fail = "commit"
        with self.assertRaises(syncstore.SyncError):
            self.up("B", seq=1, kind="inc")
        self.assertEqual(self.overlay(), "A")
        self.assertEqual(self.s.state(LAB, 3)["hda_qcow2"]["seq"], 0)
        d = os.path.dirname(self.s.overlay_path(LAB, 3, "hda_qcow2"))
        self.assertEqual([f for f in os.listdir(d) if f.endswith(".part")], [])

    def test_no_increment_is_left_once_it_is_in_the_copy(self):
        self.up("A")
        for i in range(1, 6):
            self.up(str(i), seq=i, kind="inc")
        d = os.path.dirname(self.s.overlay_path(LAB, 3, "hda_qcow2"))
        self.assertEqual(sorted(f for f in os.listdir(d) if f.startswith("inc-")), [])

    def test_as_of_is_the_oldest_disk(self):
        self.assertIsNone(self.s.as_of(LAB, 3))
        self.up("A")
        self.t = 2000.0
        self.up("B", disk="hdb.qcow2")
        self.assertEqual(self.s.as_of(LAB, 3), 1000.0)

    def test_sweep_removes_stale_parts_and_bad_names_are_refused(self):
        self.up("A")
        d = os.path.dirname(self.s.overlay_path(LAB, 3, "hda_qcow2"))
        open(os.path.join(d, "overlay.qcow2.part"), "w").write("half")
        syncstore.SyncStore(self.s.dir, self.run)
        self.assertFalse(os.path.exists(os.path.join(d, "overlay.qcow2.part")))
        with self.assertRaises(syncstore.SyncError):
            self.up("A", lab="../x")

    def test_a_slow_merge_holds_only_its_own_device(self):
        """Audit M-29: one device's increment (whole-overlay copy + qemu-img commit, minutes for 10 GB) never makes another
        device's start (seed_with_tags), copy or forget wait; the same device still waits, so its copy is never read half-merged."""
        import threading
        self.up("A"); self.up("X", node=4)
        go, inside = threading.Event(), threading.Event()
        real = self.run
        def slow(cmd):
            if cmd[1] == "commit" and f"{os.sep}3{os.sep}" in cmd[-1]:      # device 3's merge is the slow one
                inside.set(); go.wait(5)
            return real(cmd)
        self.s.run = slow
        t = threading.Thread(target=lambda: self.up("B", seq=1, kind="inc")); t.start()
        self.assertTrue(inside.wait(5))
        other = []
        u = threading.Thread(target=lambda: other.append((self.s.seed_with_tags(LAB, 4), self.up("Y", node=4, seq=1, kind="inc")["ok"],
                                                          self.s.forget(LAB, 5))))
        u.start(); u.join(2)
        self.assertEqual(other, [(([], {}), True, None)])          # device 4 went on while device 3 merges
        same = threading.Thread(target=lambda: other.append(self.s.seed_with_tags(LAB, 3))); same.start(); same.join(0.3)
        self.assertTrue(same.is_alive())                           # device 3 itself waits for its merge
        whole = threading.Thread(target=lambda: self.s.forget(LAB)); whole.start(); whole.join(0.3)
        self.assertTrue(whole.is_alive())                          # so does forgetting the whole lab
        go.set(); t.join(5); same.join(5); whole.join(5)
        self.assertFalse(t.is_alive() or same.is_alive() or whole.is_alive())
        self.assertEqual(self.s.state(LAB, 3), {})                 # the whole lab went, after the merge finished

    def test_a_first_upload_during_the_removal_of_its_lab_is_refused(self):
        """Review round 2, item 9: forget(lab) took the device locks that existed; a first upload of another device of the
        lab got a fresh lock and wrote into the tree being removed."""
        self.s._forgetting.add(LAB)
        with self.assertRaises(syncstore.SyncError):
            self.up("A", node=9)
        self.s._forgetting.discard(LAB)
        self.assertTrue(self.up("A", node=9)["ok"])

    def test_forget(self):
        self.up("A")
        self.s.forget(LAB, 3)
        self.assertEqual(self.s.state(LAB, 3), {})


if __name__ == "__main__":
    unittest.main()

import time, json, os, socket, sys, tempfile, threading, unittest, unittest.mock

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # never the real twinax QEMU a member agent installed here
import launcher, sync

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"


class FakeQmp:
    """One QEMU: a dirty-byte counter, the commands received, an optional failing command."""
    cmds, dirty, fail, backing, size = [], 0, None, "/cache/base.qcow2", None

    def __init__(self, sock, timeout=10.0):
        self.events = []

    def cmd(self, name, args=None, timeout=10.0):
        FakeQmp.cmds.append((name, args))
        if name == FakeQmp.fail:
            raise sync.QmpError(f"{name}: boom")
        if name == "query-named-block-nodes":
            return [{"node-name": "nd0", "dirty-bitmaps": [] if FakeQmp.dirty is None else [{"name": "twinax-sync", "count": FakeQmp.dirty}],
                     "image": {"full-backing-filename": FakeQmp.backing, "backing-image": {"format": "qcow2"}, "actual-size": FakeQmp.size}}]
        return {}

    def wait_job(self, job, timeout):
        FakeQmp.cmds.append(("wait", job))

    def close(self):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now, self.sent, self.reply, self.upload_error = 1000.0, [], {"ok": True}, None
        FakeQmp.cmds, FakeQmp.dirty, FakeQmp.fail, FakeQmp.backing, FakeQmp.size = [], 0, None, "/cache/base.qcow2", None
        self.sock = os.path.join(self.tmp.name, "qmp.sock")
        self.S = sync.Syncer(self.devices, self.upload, qmp=FakeQmp, run=self.qimg, clock=lambda: self.now, wall=lambda: 5.0)

    def devices(self):
        return [{"lab": LAB, "node": 2, "sock": self.sock, "disks": [("virtioa.qcow2", "nd0")]}]

    def qimg(self, cmd):
        if cmd[:2] == ["qemu-img", "create"]:
            self.made = cmd
            with open(cmd[-1], "wb") as f:
                f.write(b"x" * 100)
        return 0, ""

    def upload(self, q, path, deadline):
        if self.upload_error:
            raise OSError(self.upload_error)
        self.sent.append((dict(q), os.path.getsize(path), os.path.exists(path)))
        return dict(self.reply)

    def names(self):
        return [c[0] for c in FakeQmp.cmds]

    def backups(self):
        return [c[1] for c in FakeQmp.cmds if c[0] == "blockdev-backup"]

    def part_files(self):
        d = os.path.join(self.tmp.name, "sync")
        return os.listdir(d) if os.path.isdir(d) else []


class Late(Base):
    """Duet A-504: the last copy was made and sent, but the server's answer did not come in the stop's time."""
    def stop(self):
        self.S.tick(); self.sent.clear()                       # the first full copy
        FakeQmp.dirty, self.upload_error = 4096, "timed out"
        self.S.final(LAB[:8], 2)
        self.S.devices = lambda: []
        self.k = (LAB, 2)

    def test_it_is_sent_again_after_the_stop_and_then_said_to_be_there(self):
        self.stop()
        self.assertEqual((list(self.S.failed), list(self.S.late)), ([self.k], [self.k]))
        self.S.tick()
        self.assertEqual(list(self.S.late), [self.k])
        self.now += sync.KNOWN_S + 1                           # its session is kept meanwhile
        self.upload_error = None
        self.S.tick()
        self.assertEqual([(s[0]["kind"], s[0]["seq"], s[2]) for s in self.sent], [("inc", 1, True)])
        self.assertEqual((self.S.failed, self.S.late, self.part_files()), ({}, {}, []))
        self.now += 1; self.S.tick()
        self.assertEqual(self.S.st, {})                        # and it ends then

    def test_never_when_the_stops_own_copy_was_not_made_or_the_disk_is_another_one(self):
        self.stop()
        self.S.late.clear(); self.S.failed.clear()
        self.S.devices = self.devices
        FakeQmp.fail = "blockdev-backup"
        self.S.st[(LAB, 2, "virtioa.qcow2")]["pending"] = None
        self.S.final(LAB[:8], 2)
        self.assertEqual((list(self.S.failed), self.S.late), ([(LAB, 2)], {}))
        FakeQmp.fail = None
        self.S.final(LAB[:8], 2)
        self.assertEqual(list(self.S.late), [(LAB, 2)])
        self.S.devices, self.upload_error = (lambda: []), None
        with open(os.path.join(self.tmp.name, "virtioa.qcow2"), "w"):
            pass                                               # put back from a save point: written long after the copy (wall 5.0)
        self.sent.clear(); self.S.tick()
        self.assertEqual((self.sent, self.S.late, list(self.S.failed)), ([], {}, [(LAB, 2)]))

    def test_started_again_here_its_next_stop_decides(self):
        self.stop()
        self.S.devices, self.upload_error = self.devices, None
        self.S.tick()
        self.assertEqual(self.S.late, {})


class Cycles(Base):
    def test_the_copys_file_is_made_without_a_qemu_img_process(self):
        import qcow2
        base = os.path.join(self.tmp.name, "base.qcow2")
        qcow2.create_overlay(base, "/nonexistent", "raw", 1 << 30)
        FakeQmp.backing, self.made, self.S.native_disk = base, None, True
        made = []
        orig = qcow2.create_overlay
        qcow2.create_overlay = lambda *a: (made.append(a), orig(*a))[1]
        try:
            self.S.final(LAB[:8], 2)
        finally:
            qcow2.create_overlay = orig
        self.assertIsNone(self.made)                           # no qemu-img inside the stop
        self.assertEqual(made[0][1:], (base, "qcow2", 1 << 30))
        self.assertEqual(self.sent[0][0]["kind"], "full")

    def test_first_cycle_is_a_full_copy_with_a_new_bitmap(self):
        self.S.tick()
        self.assertEqual(self.names()[:3], ["block-dirty-bitmap-remove", "block-dirty-bitmap-add", "query-named-block-nodes"])
        b = self.backups()[0]
        self.assertEqual((b["sync"], b["device"], b["compress"]), ("top", "nd0", True))
        self.assertNotIn("bitmap", b)
        self.assertEqual(self.sent[0][0]["kind"], "full")
        self.assertEqual(self.sent[0][0]["seq"], 0)
        self.assertEqual(self.made[:9], ["qemu-img", "create", "-q", "-f", "qcow2", "-b", "/cache/base.qcow2", "-F", "qcow2"])
        self.assertEqual(self.part_files(), [])               # the file is gone once the master acknowledged it
        self.assertIn("blockdev-del", self.names())

    def test_nothing_changed_nothing_sent(self):
        self.S.tick()
        n = len(self.sent)
        for _ in range(5):
            self.now += 400
            self.S.tick()
        self.assertEqual(len(self.sent), n)

    def test_a_big_change_waits_for_the_interval_then_an_incremental_goes_out(self):
        self.S.tick()
        FakeQmp.dirty = 50 << 20
        self.now += 60
        self.S.tick()
        self.assertEqual(len(self.sent), 1)                  # too big for the quick path, interval not reached
        self.now += sync.INTERVAL_S
        self.S.tick()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual((self.sent[1][0]["kind"], self.sent[1][0]["seq"], self.sent[1][0]["gen"]), ("inc", 1, self.sent[0][0]["gen"]))
        b = self.backups()[1]
        self.assertEqual((b["sync"], b["bitmap"], b["bitmap-mode"]), ("incremental", "twinax-sync", "on-success"))

    def test_a_small_change_goes_out_after_the_guest_settled(self):
        self.S.tick()
        self.now += 25
        FakeQmp.dirty = 4096                                  # a saved config
        self.S.tick()
        self.assertEqual(len(self.sent), 1)                  # just seen: wait until it stops changing
        self.now += sync.SETTLE_S
        self.S.tick()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[1][0]["kind"], "inc")

    def test_a_failed_upload_keeps_the_file_and_resends_the_same_seq(self):
        self.S.tick()
        FakeQmp.dirty = 4096
        self.now += sync.INTERVAL_S
        self.upload_error = "link down"
        self.S.tick()
        self.assertEqual(len(self.part_files()), 1)          # still there: it is what the master has not got yet
        n_backups = len(self.backups())
        self.upload_error = None
        self.S.tick()                                         # inside the retry delay: nothing
        self.assertEqual(len(self.sent), 1)
        self.now += sync.RETRY_S
        self.S.tick()
        self.assertEqual(len(self.backups()), n_backups)     # not copied again: the pending file is sent
        self.assertEqual((self.sent[1][0]["kind"], self.sent[1][0]["seq"]), ("inc", 1))
        self.assertEqual(self.part_files(), [])

    def test_the_master_asking_for_a_full_restarts_the_session(self):
        self.S.tick()
        gen = self.sent[0][0]["gen"]
        FakeQmp.dirty = 4096
        self.now += sync.INTERVAL_S
        self.reply = {"ok": False, "expect": 0, "need": "full"}
        self.S.tick()
        self.reply = {"ok": True}
        self.now += 1
        self.S.tick()
        self.assertEqual(self.sent[-1][0]["kind"], "full")
        self.assertNotEqual(self.sent[-1][0]["gen"], gen)

    def test_a_background_copy_never_fills_the_disk_and_a_stops_copy_is_still_tried(self):
        """Final audit A-02."""
        import types
        dev = {"sock": os.path.join(self.enterContext(__import__("tempfile").TemporaryDirectory()), "qmp.sock")}
        q = types.SimpleNamespace(cmd=lambda *a, **k: [])
        with unittest.mock.patch.object(sync.Syncer, "_size", lambda s, q, nn: 30 << 30), unittest.mock.patch.object(sync.Syncer, "_backing", side_effect=sync.QmpError("it went on")):
            self.S.free = lambda d: 20 << 30
            with self.assertRaisesRegex(sync.QmpError, "not enough free disk"):
                self.S._backup(q, dev, "nd0", "a.qcow2", {"seq": -1, "gen": "g"}, None)
            for free, left in ((20 << 30, 5), (40 << 30, None)):
                self.S.free = lambda d: free
                with self.assertRaisesRegex(sync.QmpError, "it went on"):
                    self.S._backup(q, dev, "nd0", "a.qcow2", {"seq": -1, "gen": "g"}, left)

    def test_a_failing_backup_job_leaves_no_file_and_is_retried_later(self):
        FakeQmp.fail = "blockdev-backup"
        self.S.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(self.part_files(), [])
        self.assertIn("blockdev-del", self.names())
        FakeQmp.fail = None
        self.S.tick()
        self.assertEqual(self.sent, [])                      # retry delay
        self.now += sync.RETRY_S
        self.S.tick()
        self.assertEqual(len(self.sent), 1)

    def test_qemu_gone_does_not_raise(self):
        def boom(sock):
            raise sync.QmpError("no socket")
        self.S.qmp = boom
        self.S.tick()                                         # no exception
        self.assertEqual(self.sent, [])

    def test_a_restarted_qemu_has_no_bitmap_and_gets_a_new_session_with_a_full_copy(self):
        self.S.tick()
        gen = self.sent[0][0]["gen"]
        FakeQmp.dirty = None                                  # a new QEMU process: the bitmap is gone
        self.now += 30
        self.S.tick()
        self.assertEqual((self.sent[-1][0]["kind"], self.sent[-1][0]["seq"]), ("full", 0))
        self.assertNotEqual(self.sent[-1][0]["gen"], gen)

    def test_a_restart_after_a_failed_upload_leaves_only_the_new_copy(self):
        # Duet A3:LIVE-14 (12-14): the full copy's upload failed on a full disk, the device restarted: the old session's
        # pending copy stayed in sync/ for good (one full disk copy per such restart)
        self.upload_error = "Broken pipe"
        self.S.tick()
        old = self.part_files()
        self.assertEqual(len(old), 1)
        self.upload_error, FakeQmp.dirty = None, None          # a new QEMU process: no bitmap, a new session
        self.now += sync.RETRY_S
        self.S.tick()
        self.assertEqual(self.part_files(), [])                # the new full copy sent and dropped; the old one gone too
        self.assertEqual((self.sent[-1][0]["kind"], self.sent[-1][0]["seq"]), ("full", 0))

    def test_a_device_gone_after_a_failed_upload_leaves_no_copy(self):
        self.upload_error = "Broken pipe"
        self.S.tick()
        self.assertEqual(len(self.part_files()), 1)
        self.S.devices = lambda: []
        self.now += sync.KNOWN_S + 1
        self.S.tick()
        self.assertEqual((self.S.st, self.part_files()), ({}, []))

    def test_a_gone_devices_session_with_a_copy_going_is_ended_at_a_later_tick(self):
        self.upload_error = "Broken pipe"
        self.S.tick()
        self.S.devices = lambda: []
        self.now += sync.KNOWN_S + 1
        key = next(iter(self.S.st))
        lk = self.S._lock(key)
        lk.acquire()                                           # a stop's last copy holds it
        self.S.tick()
        self.assertEqual(len(self.part_files()), 1)            # never deleted under the copy
        lk.release()
        self.S.tick()
        self.assertEqual((self.S.st, self.part_files()), ({}, []))

    def test_a_stopped_device_starts_a_new_session_next_time(self):
        self.S.tick()
        gen = self.sent[0][0]["gen"]
        self.S.devices = lambda: []
        self.S.tick()
        self.assertEqual(len(self.S.st), 1)                   # not at once: the last cycle before its stop still needs it
        self.now += sync.KNOWN_S + 1
        self.S.tick()
        self.assertEqual(self.S.st, {})
        self.S.devices = lambda: [{"lab": LAB, "node": 2, "sock": self.sock, "disks": [("virtioa.qcow2", "nd0")]}]
        self.S.tick()
        self.assertEqual(self.sent[-1][0]["kind"], "full")
        self.assertNotEqual(self.sent[-1][0]["gen"], gen)


class DirtyLive(Base):
    """Review 6, item 2: the warm move's "disk untouched" read is "not known" while any copy of the device's disks is under
    way or its upload is in flight (the bitmap reads 0 then while the master has not the bytes), and never waits for one."""
    def test_clean_only_when_no_copy_is_under_way(self):
        self.S.tick()                                           # the first full copy is on the master
        FakeQmp.dirty = 0
        self.assertEqual(self.S.dirty_live(LAB, 2), 0)
        key = (LAB, 2, "virtioa.qcow2")
        self.S.st[key]["pending"] = {"seq": 1}                  # an upload in flight
        self.assertIsNone(self.S.dirty_live(LAB, 2))
        self.S.st[key]["pending"] = None
        lk = self.S._lock(key)
        lk.acquire()                                            # a copy pass holds the disk (its job or its upload)
        try:
            before = len(FakeQmp.cmds)
            t0 = time.monotonic()
            self.assertIsNone(self.S.dirty_live(LAB, 2))
            self.assertLess(time.monotonic() - t0, 0.5)         # never waited for
            self.assertEqual(len(FakeQmp.cmds), before)         # and QEMU not asked meanwhile
        finally:
            lk.release()
        FakeQmp.dirty = 4096
        self.assertEqual(self.S.dirty_live(LAB, 2), 4096)


class GracefulLastCopy(Base):
    def devices(self):
        return [{"lab": LAB, "node": 2, "sock": self.sock, "disks": [("virtioa.qcow2", "nd0")], "graceful": True}]

    def test_a_graceful_guest_shuts_itself_down_paused_before_its_last_copy(self):
        """Review 6, item 6: a guest that honours the power button was paused before its last copy and then power-cut. Now
        QEMU is told to pause instead of exiting at the guest's shutdown, the button is pressed, and the copy follows."""
        orig = FakeQmp.cmd

        def cmd(q, name, args=None, timeout=10.0):
            if name == "query-status":
                FakeQmp.cmds.append((name, args))
                return {"status": "shutdown"}
            return orig(q, name, args, timeout)
        FakeQmp.cmd = cmd
        try:
            self.S.final(LAB[:8], 2)                                          # never synced: its last copy is a full one
        finally:
            FakeQmp.cmd = orig
        names = self.names()
        self.assertEqual(names[:4], ["set-action", "system_powerdown", "query-status", "stop"])
        self.assertEqual(FakeQmp.cmds[0][1], {"shutdown": "pause"})
        self.assertIn("blockdev-backup", names[4:])                           # the copy after the guest shut down

    def down_after(self, n):
        orig, seen = FakeQmp.cmd, []
        def cmd(q, name, args=None, timeout=10.0):
            if name == "query-status":
                seen.append(1)
                FakeQmp.cmds.append((name, args))
                return {"status": "shutdown" if len(seen) > n else "running"}
            return orig(q, name, args, timeout)
        return unittest.mock.patch.object(FakeQmp, "cmd", cmd)

    def test_a_batch_asks_every_graceful_guest_at_once_and_each_last_copy_only_pauses_it(self):
        """Review 12-11, item 2: the graces ran one after the other (N guests, N x 5 s of one 20 s budget). Asked together
        at the batch's start, they cost one grace; final() then pauses without pressing the button again."""
        with self.down_after(2):
            self.S.ask_down([(LAB[:8], 2)], grace=2)
            self.assertEqual(self.names(), ["set-action", "system_powerdown", "query-status", "query-status", "query-status"])
            FakeQmp.cmds.clear()
            self.S.final(LAB[:8], 2, budget=3)
        names = self.names()
        self.assertNotIn("system_powerdown", names)
        self.assertEqual(names[0], "stop")
        self.assertIn("blockdev-backup", names)

    def test_a_guest_asked_by_an_earlier_batch_is_asked_again_by_the_next(self):
        """Review 12-11 (2), item 4: `downs` went stale (a device asked, then never copied): a later stop paused it unasked."""
        with self.down_after(0):
            self.S.ask_down([(LAB[:8], 2)], grace=0.2)
            self.assertIn((LAB, 2), self.S.downs)
            self.assertEqual(self.S.ask_down([("other000", 9)], grace=0.2), set())
        self.assertEqual(self.S.downs, set())
        self.assertEqual(self.S.ask_down([], grace=0), set())

    def test_with_no_time_left_a_graceful_guest_is_not_touched_and_the_reason_is_kept(self):
        """Review 12-11, item 2: at budget 0 the guest was pressed and paused 0.2 s later, then killed by its stop. Now
        nothing is sent: its own stop (qstop.py) gives it its whole grace; the missing copy is said."""
        self.S.final(LAB[:8], 2, budget=0)
        self.assertEqual(self.names(), [])
        self.assertEqual(self.S.failed[(LAB, 2)], "no time was left in this stop for its last copy")


class SeveralVMs(Base):
    """Audit 12-08, M42: a device of several VMs has one QEMU per part. Only the control part's disks were listed, so the
    other parts' disks never reached the master and a quick move started them from their image."""
    PART = ("vfp-virtioa.qcow2", "nd0")

    def setUp(self):
        super().setUp()
        self.vfp, by = os.path.join(self.tmp.name, "parts", "qmp-vfp.sock"), []
        self.by = by

        class PerSock(FakeQmp):
            def __init__(self, sock, timeout=10.0):
                self.sock = sock

            def cmd(self, name, args=None, timeout=10.0):
                by.append((os.path.basename(self.sock), name))
                return FakeQmp.cmd(self, name, args, timeout)
        self.S.qmp = PerSock

    def devices(self):
        return [{"lab": LAB, "node": 2, "sock": self.sock, "disks": [("virtioa.qcow2", "nd0"), (*self.PART, self.vfp)]}]

    def test_every_parts_disk_is_copied_through_its_own_qemu(self):
        self.S.tick()
        self.assertEqual([(q["disk"], q["kind"]) for q, _, _ in self.sent], [("virtioa.qcow2", "full"), ("vfp-virtioa.qcow2", "full")])
        self.assertEqual([s for s, n in self.by if n == "blockdev-backup"], ["qmp.sock", "qmp-vfp.sock"])
        self.assertNotEqual(self.S.st[(LAB, 2, "virtioa.qcow2")]["gen"], self.S.st[(LAB, 2, "vfp-virtioa.qcow2")]["gen"])

    def test_every_part_is_paused_before_the_last_copy_of_any_disk(self):
        self.S.final(LAB[:8], 2)
        self.assertEqual(self.by[:2], [("qmp-vfp.sock", "stop"), ("qmp.sock", "stop")])          # the control part last
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn((LAB, 2), self.S.failed)

    def test_the_unsynced_bytes_of_a_device_are_those_of_all_its_parts(self):
        self.S.tick()
        FakeQmp.dirty = 4096
        del self.by[:]
        self.assertEqual(self.S.dirty_live(LAB, 2), 8192)
        self.assertEqual(sorted({s for s, _ in self.by}), ["qmp-vfp.sock", "qmp.sock"])

    def test_the_agent_lists_the_other_parts_disks_with_their_sockets(self):
        import l6d_multirun
        e = {"qemu": {"disks": [{"file": "virtioa.qcow2"}]},
             "multivm": {"parts": [{"name": "vcp"}, {"name": "vfp", "qemu": {"disks": [{"file": "cd.iso", "cdrom": True}, {"file": "virtioa.qcow2"}]}}]}}
        self.assertEqual(launcher.sync_disks(e) + l6d_multirun.sync_disks(e, "/wd"),
                         [("virtioa.qcow2", "nd0"), ("vfp-virtioa.qcow2", "nd1", "/wd/parts/qmp-vfp.sock")])
        self.assertEqual(l6d_multirun.sync_disks({"qemu": {"disks": []}}, "/wd"), [])          # a device of one VM: nothing more


class LastCycle(Base):
    def test_final_syncs_what_changed_since_the_last_cycle(self):
        self.S.tick()
        FakeQmp.dirty = 4096
        self.S.final(LAB[:8], 2)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[1][0]["kind"], "inc")

    def test_final_still_finds_a_device_the_master_already_removed_from_the_desired_list(self):
        self.S.tick()
        self.S.devices = lambda: []                           # a stop: the desired list lost it before the unit is stopped
        FakeQmp.dirty = 4096
        self.S.final(LAB[:8], 2)
        self.assertEqual((len(self.sent), self.sent[-1][0]["kind"]), (2, "inc"))

    def test_final_with_nothing_changed_still_sends_an_empty_copy(self):
        """12-09, a vMX quick move live: its untouched disk sent nothing at the stop, its copy stayed older than the stop,
        and the master refused the start on the target. Every disk's copy now dates from the stop."""
        self.S.tick()
        self.S.final(LAB[:8], 2)
        self.assertEqual((len(self.sent), self.sent[-1][0]["kind"]), (2, "inc"))

    def test_final_whose_increment_the_master_refuses_sends_the_whole_disk_at_once(self):
        """Lanes 12-09, l6d_6: the master had dropped its copy (a snapshot restore) and refused the stop's increment; the
        stop failed and the move with it, though a whole copy fit in its time. Now the whole disk goes at once."""
        self.S.tick()
        gen = self.sent[0][0]["gen"]
        replies = [{"ok": False, "expect": 0, "need": "full"}, {"ok": True}]
        self.upload = lambda q, p, d, f=self.upload: (f(q, p, d), replies.pop(0) if replies else {"ok": True})[1]
        self.S.upload = self.upload
        self.S.final(LAB[:8], 2)
        self.assertEqual([(x[0]["kind"], x[0]["gen"] == gen) for x in self.sent[1:]], [("inc", True), ("full", False)])
        self.assertNotIn((LAB, 2), self.S.failed)
        replies[:] = [{"ok": False, "need": "full"}] * 5                 # refused again and again: said, never looped
        self.S.final(LAB[:8], 2)
        self.assertIn("wants a full copy", self.S.failed[(LAB, 2)])
        self.assertLessEqual(len(self.sent), 2 + 4)

    def test_a_periodic_pass_with_nothing_changed_sends_nothing(self):
        self.S.tick()
        self.S.tick()
        self.assertEqual(len(self.sent), 1)

    def test_final_for_a_device_never_synced_sends_a_full_copy(self):
        self.S.final(LAB[:8], 2)
        self.assertEqual(self.sent[0][0]["kind"], "full")

    def test_final_ignores_other_devices_and_never_raises(self):
        self.S.final("deadbeef", 2)
        self.S.final(LAB[:8], 7)
        self.upload_error = "down"
        self.S.final(LAB[:8], 2)
        self.assertEqual(self.sent, [])

    def test_final_gets_a_bounded_deadline(self):
        got = []
        self.S.upload = lambda q, p, deadline: got.append(deadline) or {"ok": True}
        self.S.final(LAB[:8], 2, budget=7)
        self.assertEqual(got, [self.now + 7])


class LastCopyFailures(Base):
    """Audit M-04 + M-13 (12-04): the last copy before a stop failed in silence (only logged), was taken while the guest
    still wrote, could be an older pending copy, and waited without a bound behind a copy in flight. A Move then started the
    device elsewhere from an older disk."""
    KEY = (LAB, 2)

    def test_the_guest_is_paused_before_its_last_copy(self):
        self.S.tick()
        FakeQmp.cmds.clear()
        FakeQmp.dirty = 4096
        self.S.final(LAB[:8], 2)
        names = self.names()
        self.assertEqual(names[0], "stop")
        self.assertLess(names.index("stop"), names.index("blockdev-backup"))
        self.assertNotIn(self.KEY, self.S.failed)

    def test_a_failed_last_copy_is_told(self):
        self.S.tick()
        FakeQmp.dirty = 4096
        self.upload_error = "the master is down"
        self.S.final(LAB[:8], 2)
        self.assertIn("failed", self.S.failed[self.KEY])
        self.upload_error = None
        FakeQmp.dirty = 4096
        self.S.final(LAB[:8], 2)                                    # the next stop's copy decides again
        self.assertNotIn(self.KEY, self.S.failed)

    def test_an_older_pending_copy_is_followed_by_a_copy_of_this_moment(self):
        self.S.tick()
        FakeQmp.dirty = 4096
        self.upload_error = "blip"
        self.now += sync.INTERVAL_S
        self.S.tick()                                               # made, its upload failed: pending
        self.upload_error = None
        FakeQmp.dirty = 8192
        before = len(self.sent)
        self.S.final(LAB[:8], 2)
        self.assertEqual(len(self.sent) - before, 2)                # the older one, then a new one
        self.assertEqual([q["seq"] for q, _, _ in self.sent[-2:]], [1, 2])

    def test_a_copy_in_flight_never_holds_the_stop_beyond_its_budget(self):
        import threading, time as _t
        self.S.tick()
        lock = self.S._lock((LAB, 2, "virtioa.qcow2"))
        lock.acquire()                                              # the periodic pass is in a long first copy
        try:
            real = self.S.clock
            self.S.clock = _t.monotonic
            t0 = _t.monotonic()
            self.S.final(LAB[:8], 2, budget=0.8)
            self.assertLess(_t.monotonic() - t0, 2)
            self.S.clock = real
        finally:
            lock.release()
        self.assertIn("still going", self.S.failed[self.KEY])

    def test_a_periodic_copy_in_flight_is_cancelled_at_the_stop_and_the_stop_copies_at_once(self):
        """Lab d 12-11: a stop waited its whole budget for a first full copy in flight, then took no copy. The stop now
        cancels that job (its copier lets the disk go on BLOCK_JOB_CANCELLED) and takes its own copy."""
        import threading
        self.S.tick()
        lock = self.S._lock((LAB, 2, "virtioa.qcow2"))
        lock.acquire()                                              # the periodic pass is in a long copy
        cancelled = threading.Event()
        def copier():
            cancelled.wait(5)                                       # what wait_job does: it ends on the cancel
            lock.release()
        t = threading.Thread(target=copier)
        t.start()
        real = FakeQmp.cmd
        def cmd(q, name, args=None, timeout=10.0):
            if name == "block-job-cancel":
                cancelled.set()
            return real(q, name, args, timeout)
        with unittest.mock.patch.object(FakeQmp, "cmd", cmd):
            FakeQmp.dirty = 4096
            before = len(self.sent)
            self.S.final(LAB[:8], 2, budget=3)
        t.join(5)
        self.assertIn(("block-job-cancel", {"device": "twinax-nd0", "force": True}), FakeQmp.cmds)
        self.assertEqual(len(self.sent) - before, 1)               # its own copy went
        self.assertNotIn(self.KEY, self.S.failed)


class StopFits(Base):
    def test_a_first_full_copy_that_cannot_end_in_time_is_never_begun(self):
        """Review 12-11, item 1: lab d node 10's 12 GB first copy was begun at its stop and ran out the whole budget, then
        the devices after it had none. It is refused at once, the reason kept."""
        FakeQmp.size = 10 << 30
        self.S.final(LAB[:8], 2, budget=5)
        self.assertNotIn("blockdev-backup", self.names())
        self.assertIn("cannot be made in the 5 s left in this stop", self.S.failed[(LAB, 2)])
        FakeQmp.size, FakeQmp.cmds[:] = 1 << 20, []                          # one that fits goes
        self.S.final(LAB[:8], 2, budget=5)
        self.assertIn("blockdev-backup", self.names())
        self.assertNotIn((LAB, 2), self.S.failed)

    def test_a_cancel_sent_before_the_periodic_job_began_is_sent_again(self):
        """Review 12-11, item 3: the periodic pass held the disk but had not begun its job: the one cancel found none and
        the job then ran for minutes. The cancel is asked again each round until the disk is free."""
        lock = self.S._lock((LAB, 2, "virtioa.qcow2"))
        lock.acquire()
        cancels = []
        def copier():
            for _ in range(100):                                             # its job begins after the first cancel
                if len(cancels) >= 2:
                    break
                time.sleep(0.05)
            lock.release()
        t = threading.Thread(target=copier)
        t.start()
        orig = FakeQmp.cmd
        def cmd(q, name, args=None, timeout=10.0):
            if name == "block-job-cancel":
                cancels.append(1)
                if len(cancels) == 1:
                    raise sync.QmpError("no such job")
            return orig(q, name, args, timeout)
        with unittest.mock.patch.object(FakeQmp, "cmd", cmd):
            self.S.final(LAB[:8], 2, budget=5)
        t.join(5)
        self.assertGreaterEqual(len(cancels), 2)
        self.assertIn("blockdev-backup", self.names())
        self.assertNotIn((LAB, 2), self.S.failed)


class Sweep(unittest.TestCase):
    def test_half_transfers_are_removed_at_start_and_overlays_stay(self):
        with tempfile.TemporaryDirectory() as t:
            wd = os.path.join(t, "labs", LAB, "2")
            os.makedirs(os.path.join(wd, "sync"))
            open(os.path.join(wd, "sync", "inc-1.part"), "w").close()
            open(os.path.join(wd, "virtioa.qcow2"), "w").close()
            sync.Syncer.sweep(t)
            self.assertFalse(os.path.exists(os.path.join(wd, "sync")))
            self.assertTrue(os.path.exists(os.path.join(wd, "virtioa.qcow2")))
            sync.Syncer.sweep(os.path.join(t, "nothing"))     # no labs folder: fine


class QmpClient(unittest.TestCase):
    """The real client against a fake QEMU on a unix socket."""

    def serve(self, script):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        path = os.path.join(d, "q.sock")
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(path)
        srv.listen(1)

        def run():
            c, _ = srv.accept()
            f = c.makefile("rw")
            f.write(json.dumps({"QMP": {"version": {}}}) + "\n"); f.flush()
            for reply in script:
                req = json.loads(f.readline())
                for out in reply(req):
                    f.write(json.dumps(out) + "\n"); f.flush()
            c.close(); srv.close()
        threading.Thread(target=run, daemon=True).start()
        return path

    def test_commands_events_and_a_finished_job(self):
        ok = lambda req: [{"return": {}}]
        path = self.serve([ok,
                           lambda req: [{"return": [{"node-name": "nd0"}]}],
                           lambda req: [{"event": "JOB_STATUS_CHANGE", "data": {}}, {"return": {}},
                                        {"event": "BLOCK_JOB_COMPLETED", "data": {"device": "j1", "type": "backup"}}]])
        q = sync.Qmp(path)
        self.assertEqual(q.cmd("query-named-block-nodes"), [{"node-name": "nd0"}])
        q.cmd("blockdev-backup", {"job-id": "j1"})
        q.wait_job("j1", 5)
        q.close()

    def test_an_error_reply_and_a_failed_job_raise(self):
        path = self.serve([lambda req: [{"return": {}}],
                           lambda req: [{"error": {"class": "GenericError", "desc": "no such node"}}],
                           lambda req: [{"return": {}}, {"event": "BLOCK_JOB_COMPLETED", "data": {"device": "j1", "error": "No space left on device"}}]])
        q = sync.Qmp(path)
        with self.assertRaisesRegex(sync.QmpError, "no such node"):
            q.cmd("block-dirty-bitmap-add", {"node": "x"})
        q.cmd("blockdev-backup")
        with self.assertRaisesRegex(sync.QmpError, "No space"):
            q.wait_job("j1", 5)

    def test_no_socket_is_a_qmp_error(self):
        with self.assertRaises(sync.QmpError):
            sync.Qmp("/nonexistent/q.sock")


class Names(unittest.TestCase):
    def test_sync_disks_skips_cdroms_and_names_follow_the_launch_command(self):
        e = {"qemu": {"disks": [{"file": "cdrom.iso", "cdrom": True, "index": 0, "if": "ide"},
                                {"file": "hda.qcow2", "index": 0, "if": "ide"}, {"file": "hdb.qcow2", "index": 1, "if": "ide"}]}}
        self.assertEqual(launcher.sync_disks(e), [("hda.qcow2", "nd1"), ("hdb.qcow2", "nd2")])
        self.assertEqual(launcher.sync_disks({"qemu": None}), [])




class CopySocket(Base):
    """12-11, lab d: QEMU serves one client per QMP socket; the periodic copy held the device's socket for its whole backup
    job (minutes for a first full copy), so a stop's pause waited 10 s for no answer and 5 stops were not confirmed in
    30 s. The copies have a socket of their own."""

    def setUp(self):
        super().setUp()
        self.opened = []
        test = self

        class Where(FakeQmp):
            def __init__(self, sock, timeout=10.0):
                if sock in test.dead:
                    raise sync.QmpError("cannot talk to QEMU: QEMU did not answer in time")
                test.opened.append(os.path.basename(sock))
        self.dead = set()
        self.S.qmp = Where
        self.copy = sync.copy_socket(self.sock)

    def test_its_name_and_a_path_too_long_to_bind(self):
        self.assertEqual(sync.copy_socket("/wd/qmp.sock"), "/wd/copy-qmp.sock")
        self.assertEqual(sync.copy_qmp_args("/wd/qmp.sock"), ["-qmp", "unix:/wd/copy-qmp.sock,server=on,wait=off"])
        long = "/" + "d" * 98 + "/qmp.sock"                       # 108 bytes with "copy-": QEMU could not bind it
        self.assertIsNone(sync.copy_socket(long))
        self.assertEqual(sync.copy_qmp_args(long), [])

    def test_a_copy_goes_through_the_copy_socket_and_a_pause_through_the_devices_own(self):
        open(self.copy, "w").close()
        self.S.tick()
        self.assertEqual(set(self.opened), {"copy-qmp.sock"})
        del self.opened[:]
        self.S.final(LAB[:8], 2)
        self.assertEqual(self.opened[0], "qmp.sock")              # the pause
        self.assertEqual(set(self.opened[1:]), {"copy-qmp.sock"})  # its last copy

    def test_a_qemu_without_one_is_copied_as_before(self):
        self.S.tick()                                              # started before the copy socket existed
        self.assertEqual(self.opened, ["qmp.sock"])
        self.assertEqual([q["kind"] for q, _, _ in self.sent], ["full"])

    def test_a_copy_socket_that_does_not_answer_never_sends_a_periodic_copy_to_the_devices_own(self):
        """Review 12-11, item 2: a slow or held copy socket (a snapshot holds it as the copies' lock) sent the periodic copy
        back to the device's own socket for minutes: the defect again. It waits for its retry; a stop's copy falls back."""
        open(self.copy, "w").close()
        self.dead.add(self.copy)
        self.S.tick()
        self.assertEqual((self.opened, self.sent), ([], []))
        self.S.final(LAB[:8], 2)
        self.assertEqual(self.opened, ["qmp.sock", "qmp.sock"])   # the pause, then its last copy on the device's own
        self.assertEqual([q["kind"] for q, _, _ in self.sent], ["full"])

    def test_the_agent_starts_every_qemu_with_its_copy_socket(self):
        import l6d_multirun
        e = {"name": "R1", "ram": 512, "cpu": 1, "console_port": 32769, "ports": [], "qemu": {"arch": "x86_64", "disks": [], "options": ""}}
        cmd = launcher.qemu_command(e, {}, "/wd")
        i = cmd.index("-qmp")
        self.assertEqual(cmd[i:i + 4], ["-qmp", "unix:/wd/qmp.sock,server=on,wait=off", "-qmp", "unix:/wd/copy-qmp.sock,server=on,wait=off"])
        self.assertIn("copy_qmp_args(where", open(l6d_multirun.__file__).read())      # each part of a device of several VMs too


class OneClientPerSocket(unittest.TestCase):
    """The same, against sockets that serve one client at a time as QEMU's QMP does: a copy holding its socket never delays
    a stop's pause on the device's own."""

    def qemu(self, path, served):
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(path)
        srv.listen(4)
        self.addCleanup(srv.close)

        def run():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                try:                                               # a client that gave up while waiting: the next one
                    f = c.makefile("rw")
                    f.write(json.dumps({"QMP": {"version": {}}}) + "\n"); f.flush()
                    for line in f:                                 # one client until it leaves: the next waits in the backlog
                        served.append((os.path.basename(path), json.loads(line)["execute"]))
                        f.write(json.dumps({"return": {}}) + "\n"); f.flush()
                except OSError:
                    pass
                c.close()
        threading.Thread(target=run, daemon=True).start()

    def test_a_pause_is_answered_while_a_copy_holds_its_socket(self):
        d = tempfile.mkdtemp(dir="/tmp")
        self.addCleanup(__import__("shutil").rmtree, d, True)
        main, served = os.path.join(d, "qmp.sock"), []
        self.qemu(main, served)
        self.qemu(sync.copy_socket(main), served)
        S = sync.Syncer(lambda: [], lambda *a: {"ok": True})
        held = S._copier(main)                                     # a full copy in flight: its connection stays open
        self.addCleanup(held.close)
        t0 = time.monotonic()
        S._pause({"lab": LAB, "node": 2, "sock": main, "disks": []})
        self.assertLess(time.monotonic() - t0, 2.0)                # was 10 s for no answer, then the stop ran out of time
        self.assertIn(("qmp.sock", "stop"), served)
        self.assertIn(("copy-qmp.sock", "qmp_capabilities"), served)

    def test_a_held_copy_socket_stops_the_periodic_copy_and_a_snapshot_waits_for_a_copy(self):
        """Review 12-11, item 1: a snapshot holds the copy socket for its whole session (the copies' lock), so no copy runs
        and no sync bitmap comes back between dropping it and loadvm; and it waits for a copy in flight, as before."""
        d = tempfile.mkdtemp(dir="/tmp")
        self.addCleanup(__import__("shutil").rmtree, d, True)
        main, served = os.path.join(d, "qmp.sock"), []
        self.qemu(main, served)
        self.qemu(sync.copy_socket(main), served)
        S = sync.Syncer(lambda: [], lambda *a: {"ok": True})
        snap = socket.socket(socket.AF_UNIX)                        # a snapshot's session holds the copy socket
        snap.connect(sync.copy_socket(main))
        snap.recv(4096)
        with self.assertRaises(sync.QmpError):
            S._copier(main)                                          # the periodic copy: later, never on the device's own
        S._copier(main, last=True).close()                           # a stop's copy: the device's own
        snap.close()
        sys.path.insert(0, os.path.join(HERE, "..", ".."))
        with unittest.mock.patch("os.makedirs"):                       # core makes its folders under /opt at import
            import snapshots
        held = S._copier(main)                                       # now a copy in flight holds it
        with unittest.mock.patch.object(snapshots, "COPY_WAIT_S", 0.5):
            with self.assertRaisesRegex(snapshots.Fail, "did not end"):
                snapshots.qmp_monitor(main, "info status")
        held.close()
        time.sleep(0.1)
        self.assertEqual(snapshots.qmp_monitor(main, "info status"), "")
        self.assertIn(("qmp.sock", "human-monitor-command"), served)

    def test_a_copy_socket_file_nobody_listens_on_is_as_none(self):
        """Recheck 12-11, watch item 1: after a rollback an older agent's QEMU leaves the file without listening on it:
        the copies and the snapshots go on through the device's own socket, never stopped by it."""
        d = tempfile.mkdtemp(dir="/tmp")
        self.addCleanup(__import__("shutil").rmtree, d, True)
        main, served = os.path.join(d, "qmp.sock"), []
        self.qemu(main, served)
        dead = socket.socket(socket.AF_UNIX)
        dead.bind(sync.copy_socket(main))
        dead.close()                                                 # the file stays, nothing listens
        S = sync.Syncer(lambda: [], lambda *a: {"ok": True})
        S._copier(main).close()
        sys.path.insert(0, os.path.join(HERE, "..", ".."))
        with unittest.mock.patch("os.makedirs"):
            import snapshots
        time.sleep(0.1)
        self.assertEqual(snapshots.qmp_monitor(main, "info status"), "")


if __name__ == "__main__":
    unittest.main()

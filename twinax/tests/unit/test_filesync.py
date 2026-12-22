"""What an IOL device or a container keeps of its own reaches the master, and comes back on a Move (agent/sync.py FileSync)."""
import os, shutil, subprocess, sys, tempfile, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
import launcher, sync

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp, self.clock, self.ups = tempfile.mkdtemp(), Clock(), []
        self.wd = os.path.join(self.tmp, "labs", LAB, "3")
        os.makedirs(self.wd)
        self.devs = [{"lab": LAB, "node": 3, "type": "iol", "dir": self.wd}]
        self.answer = {"ok": True}
        self.F = sync.FileSync(lambda: list(self.devs), self.upload, clock=self.clock)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def upload(self, q, path, deadline):
        names = subprocess.run(["tar", "--list", "--file", path], capture_output=True, text=True).stdout.split()
        keep = os.path.join(self.tmp, f"kept-{len(self.ups)}.tar")
        shutil.copyfile(path, keep)
        self.ups.append({**q, "names": sorted(names), "copy": keep})
        return self.answer

    def write(self, name, text):
        with open(os.path.join(self.wd, name), "w") as f:
            f.write(text)


class Copies(Base):
    def test_a_saved_config_goes_out_once_after_it_settled_and_only_its_own_files(self):
        self.F.tick()
        self.assertEqual(self.ups, [])                                         # it has saved nothing yet: nothing to copy
        self.write("nvram_00003", "config v1"); self.write("vlan.dat-00003", "vlans"); self.write("iourc", "the licence"); self.write("wrapper.txt", "log")
        self.F.tick()
        self.assertEqual(self.ups, [])                                         # still being written, for all we know
        self.clock.t += sync.DATA_SETTLE_S + 1
        self.F.tick()
        self.assertEqual([(u["disk"], u["kind"], u["seq"], u["names"]) for u in self.ups], [("data.tar", "full", 0, ["nvram_00003", "vlan.dat-00003"])])
        self.clock.t += 600
        self.F.tick()
        self.assertEqual(len(self.ups), 1)                                     # unchanged: never sent again
        self.assertEqual(os.listdir(os.path.join(self.wd, "sync")), [])        # no half file left

    def test_a_change_is_sent_again_and_a_refused_copy_is_tried_again(self):
        self.write("nvram_00003", "v1")
        self.clock.t += 20; self.F.tick(); self.clock.t += 20; self.F.tick()
        self.assertEqual(len(self.ups), 1)
        self.write("nvram_00003", "v2 longer")
        self.answer = {"ok": False}
        self.clock.t += 20; self.F.tick(); self.clock.t += 20; self.F.tick()
        self.assertEqual(len(self.ups), 2)                                     # sent, not taken
        self.answer = {"ok": True}
        self.clock.t += sync.RETRY_S + 1; self.F.tick()
        self.assertEqual(len(self.ups), 3)
        self.clock.t += 100; self.F.tick()
        self.assertEqual(len(self.ups), 3)

    def test_the_stop_copies_at_once_even_a_device_that_already_left_the_list(self):
        self.write("nvram_00003", "v1")
        self.F.tick()                                                          # seen once while wanted
        self.devs = []                                                         # the stop was decided: it is no longer wanted
        self.F.final(LAB[:8], 3)
        self.assertEqual(len(self.ups), 1)                                     # no settle time: its files no longer change
        self.F.final(LAB[:8], 3)
        self.assertEqual([u["kind"] for u in self.ups], ["full", "same"])     # unchanged: confirmed, not sent again (F4)
        self.F.final(LAB[:8], 4)                                               # a stop of another device: nothing of this one
        self.assertEqual(len(self.ups), 2)

    def test_at_a_stop_unchanged_files_are_confirmed_and_a_refused_confirmation_sends_them(self):
        """Recheck F4 (12-09): unchanged files sent nothing at a stop, so the master's copy predated the stop and a quick
        move of an idle IOL, VPCS or container device was refused. Now the stop always reaches the master."""
        self.write("nvram_00003", "v1")
        self.F.tick(); self.clock.t += sync.DATA_SETTLE_S + 1; self.F.tick()
        self.assertEqual([u["kind"] for u in self.ups], ["full"])
        self.F.final(LAB[:8], 3)
        self.assertEqual([(u["kind"], u["gen"]) for u in self.ups][1:], [("same", self.ups[0]["gen"])])
        self.assertNotIn((LAB, 3), self.F.failed)
        self.answer = {"ok": False, "need": "full"}                            # an older master, or it lost its copy
        self.F.final(LAB[:8], 3)
        self.assertEqual([u["kind"] for u in self.ups][2:], ["same", "full"])
        self.assertEqual(self.ups[-1]["names"], ["nvram_00003"])

    def test_at_a_stop_a_device_with_no_files_sends_an_empty_copy(self):
        self.F.tick()
        self.F.final(LAB[:8], 3)
        self.assertEqual([(u["kind"], u["names"]) for u in self.ups], [("full", [])])
        self.devs = [{"lab": LAB, "node": 4, "type": "docker", "dir": os.path.join(self.tmp, "labs", LAB, "4")}]
        os.makedirs(self.devs[0]["dir"])                                       # a container that never wrote: no layer folder
        self.F.tick()
        self.F.final(LAB[:8], 4)
        self.assertEqual([(u["node"], u["kind"], u["names"]) for u in self.ups][1:], [(4, "full", [])])

    def test_a_failing_upload_never_raises_into_a_stop(self):
        self.write("nvram_00003", "v1"); self.F.tick()
        def boom(q, path, deadline):
            raise OSError("link down")
        self.F.upload = boom
        self.F.final(LAB[:8], 3)                                               # returns


class AllGone(Base):
    """Audit M-23 (12-04): with every saved file deleted (or the folder unreadable for a moment) the signature read as
    "nothing": the failure was cleared, nothing was sent, and a move brought the master's old archive back."""
    def test_files_all_deleted_after_a_copy_send_an_empty_one(self):
        self.write("nvram_00003", "config v1")
        self.F.tick()                                                  # seen; sent once it settled
        self.clock.t += sync.DATA_SETTLE_S + 1
        self.F.tick()
        os.remove(os.path.join(self.wd, "nvram_00003"))               # `erase` of everything it had saved
        self.F.final(LAB[:8], 3)
        self.assertEqual([u["names"] for u in self.ups], [["nvram_00003"], []])  # the master's copy now has nothing either

    def test_an_unreadable_folder_is_a_failure_never_no_files(self):
        self.write("nvram_00003", "config v1")
        self.F.tick()                                                  # seen; sent once it settled
        self.clock.t += sync.DATA_SETTLE_S + 1
        self.F.tick()
        real = os.listdir
        def deny(p):
            if os.path.abspath(p) == os.path.abspath(self.wd):
                raise PermissionError(13, "denied")
            return real(p)
        from unittest.mock import patch
        with patch.object(sync.os, "listdir", deny):
            self.F.final(LAB[:8], 3)
        self.assertEqual(len(self.ups), 1)                             # nothing sent in its place
        self.assertIn("could not be read", self.F.failed[(LAB, 3)])


class StopBudget(Base):
    def test_the_archive_at_a_stop_is_bounded_by_its_budget(self):
        """Audit M-34: a container's whole layer was archived at its stop with a 30-minute limit, under the launcher's lock:
        every other device on the member waited. At a stop the archive gets the stop's budget."""
        got = []
        def run(cmd, timeout=None):
            got.append(timeout)
            return sync._tar(cmd, timeout=timeout)
        self.F.run = run
        self.write("nvram_00003", "config")
        self.F.tick()                                                  # known here (not settled yet: nothing sent)
        self.F.final(LAB[:8], 3, budget=7)
        self.assertTrue(got and got[-1] <= 7, got)


class OneDeviceNeverHoldsAnother(Base):
    """Found by review before the first deploy: one lock for all devices, held across the archive and the upload. A large
    layer going up then held every stop on that machine (and with it every start, stop and report) until it was done."""
    def test_a_stop_is_not_held_by_another_devices_upload_and_waits_for_its_own_only_within_its_budget(self):
        import threading, time
        wd2 = os.path.join(self.tmp, "labs", LAB, "4")
        os.makedirs(wd2)
        open(os.path.join(wd2, "nvram_00004"), "w").write("other device")
        self.write("nvram_00003", "v1")
        self.devs = [{"lab": LAB, "node": 3, "type": "iol", "dir": self.wd}, {"lab": LAB, "node": 4, "type": "iol", "dir": wd2}]
        go, inside, real = threading.Event(), threading.Event(), time.monotonic
        def slow(q, path, deadline):
            if q["node"] == 3:
                inside.set(); go.wait(10)                                      # device 3's upload hangs on a slow link
            return self.upload(q, path, deadline)
        F = sync.FileSync(lambda: list(self.devs), slow, clock=real)
        F.tick()                                                               # both seen
        t = threading.Thread(target=F.final, args=(LAB[:8], 3), daemon=True); t.start()
        self.assertTrue(inside.wait(5))
        t0 = real()
        F.final(LAB[:8], 4)                                                    # another device stops meanwhile
        self.assertLess(real() - t0, 2.0)
        self.assertEqual([u["node"] for u in self.ups], [4])
        F.final(LAB[:8], 3, budget=0.3)                                        # the same device: waited for, but only its budget
        self.assertLess(real() - t0, 4.0)
        self.assertIn((LAB, 3), F.failed)                                      # and said: the master must not move it from older data
        go.set(); t.join(5)
        F.final(LAB[:8], 3)
        self.assertNotIn((LAB, 3), F.failed)                                   # a copy that got through clears it

    def test_a_copy_that_fails_at_the_stop_is_remembered_and_a_busy_writer_is_copied_all_the_same(self):
        self.write("nvram_00003", "v1"); self.F.tick()
        self.answer = {"ok": False}
        self.F.final(LAB[:8], 3)
        self.assertIn("did not take it", self.F.failed[(LAB, 3)])
        self.answer = {"ok": True}
        self.clock.t += sync.RETRY_S + 1; self.F.tick()
        self.assertEqual(self.F.failed, {})
        n = len(self.ups)
        for i in range(40):                                                    # it writes every 10 s, for ever: never "settled"
            self.clock.t += 10; self.write("nvram_00003", f"busy {i}"); self.F.tick()
        self.assertGreaterEqual(len(self.ups) - n, 1)                          # copied anyway, DATA_MAX_WAIT_S after the last copy


class Layer(Base):
    def test_a_containers_layer_goes_whole_and_comes_back_as_it_was(self):
        up = os.path.join(self.wd, "upper")
        os.makedirs(os.path.join(up, "etc", "app"))
        open(os.path.join(up, "etc", "app", "conf"), "w").write("mine")
        os.symlink("conf", os.path.join(up, "etc", "app", "link"))
        os.chmod(os.path.join(up, "etc", "app", "conf"), 0o640)
        self.devs = [{"lab": LAB, "node": 3, "type": "docker", "dir": self.wd}]
        self.F.tick(); self.F.final(LAB[:8], 3)
        self.assertEqual(len(self.ups), 1)
        self.assertIn("etc/app/conf", self.ups[0]["names"])
        back = os.path.join(self.tmp, "back")
        self.assertIsNone(sync.data_restore(self.ups[0]["copy"], back, None))
        self.assertEqual(open(os.path.join(back, "etc", "app", "conf")).read(), "mine")
        self.assertEqual(os.stat(os.path.join(back, "etc", "app", "conf")).st_mode & 0o777, 0o640)
        self.assertEqual(os.readlink(os.path.join(back, "etc", "app", "link")), "conf")
        self.assertEqual(sync.data_signature(up, None) is None, False)
        self.assertIsNone(sync.data_signature(os.path.join(self.tmp, "nothing"), None))
        self.assertIsNotNone(sync.data_restore("/nonexistent.tar", back, None))                       # says why


class Seed(Base):
    """A Move: the device starts on its new machine from the master's copy, and only when it has nothing of its own there."""
    def launcher(self, fetched):
        L = launcher.Launcher(self.tmp, None, run=lambda c: (0, ""), port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        src = os.path.join(self.tmp, "master-copy.tar")
        os.makedirs(os.path.join(self.tmp, "src"))
        open(os.path.join(self.tmp, "src", "nvram_00003"), "w").write("saved on the old machine")
        subprocess.run(["tar", "--create", "--file", src, "-C", os.path.join(self.tmp, "src"), "nvram_00003"], check=True)
        def seeder(lab, node, disk, dest):
            fetched.append((lab, node, disk))
            shutil.copyfile(src, dest)
        L.seeder = seeder
        return L

    def test_it_is_fetched_once_and_never_over_what_is_here(self):
        got = []
        L, e = self.launcher(got), {"lab": LAB, "node": 3, "type": "iol", "seed": ["data.tar"]}
        L._seed_data((LAB, 3), {**e, "seed": []}, self.wd)
        self.assertEqual(got, [])                                              # no Move: nothing fetched
        L._seed_data((LAB, 3), e, self.wd)
        self.assertEqual(got, [(LAB, 3, "data.tar")])
        self.assertEqual(open(os.path.join(self.wd, "nvram_00003")).read(), "saved on the old machine")
        self.assertFalse(os.path.exists(os.path.join(self.wd, "data.tar.part")))
        self.write("nvram_00003", "newer, written here")
        L._seed_data((LAB, 3), e, self.wd)
        self.assertEqual(len(got), 1)                                          # it has its own now: never overwritten
        self.assertEqual(open(os.path.join(self.wd, "nvram_00003")).read(), "newer, written here")

    def test_a_vpcs_takes_its_saved_address_to_its_new_machine(self):
        """Audit 12-08, M100: a stopped VPCS pinned elsewhere booted without the address its `save` wrote."""
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
        import clusterspec
        self.assertEqual(set(sync.DATA_TYPES), set(clusterspec.SAVES))           # the agent's list and the master's, in step
        self.write("startup.vpc", "ip 10.0.0.5/24 10.0.0.1\n")
        self.write("vpcs.pid", "41")
        root, names = sync.data_plan({"type": "vpcs"}, self.wd)
        self.assertEqual((root, sync.data_files(self.wd, names)), (self.wd, ["startup.vpc"]))
        src = os.path.join(self.tmp, "vpcs.tar")
        subprocess.run(["tar", "--create", "--file", src, "-C", self.wd, "startup.vpc"], check=True)
        L = launcher.Launcher(self.tmp, None, run=lambda c: (0, ""), port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        L.seeder = lambda lab, node, disk, dest: shutil.copyfile(src, dest)
        there = os.path.join(self.tmp, "there")
        os.makedirs(there)
        L._seed_data((LAB, 3), {"lab": LAB, "node": 3, "type": "vpcs", "seed": ["data.tar"]}, there)
        self.assertEqual(open(os.path.join(there, "startup.vpc")).read(), "ip 10.0.0.5/24 10.0.0.1\n")

    def test_older_files_of_its_own_are_set_aside_for_the_masters_named_copy(self):
        """Review 12-03 round 3 item 2: files it saved here long ago never stand in for the master's newer copy; a second
        start from the same seed keeps what it wrote since."""
        got = []
        L = self.launcher(got)
        self.write("nvram_00003", "saved here two hours ago")
        e = {"lab": LAB, "node": 3, "type": "iol", "seed": ["data.tar"], "seed_of": {"data.tar": "g2:0:500.0"}}
        L._seed_data((LAB, 3), e, self.wd)
        self.assertEqual(got, [(LAB, 3, "data.tar")])
        self.assertEqual(open(os.path.join(self.wd, "nvram_00003")).read(), "saved on the old machine")
        aside = [f for f in os.listdir(self.wd) if f.startswith(".before-move-")]
        self.assertEqual(open(os.path.join(self.wd, aside[0], "nvram_00003")).read(), "saved here two hours ago")
        self.write("nvram_00003", "newer, written here")
        L._seed_data((LAB, 3), e, self.wd)
        self.assertEqual(len(got), 1)                                          # this seed's files: kept
        self.assertEqual(open(os.path.join(self.wd, "nvram_00003")).read(), "newer, written here")

    def test_unmarked_restored_files_are_removed_and_the_older_set_stays(self):
        """Review round 6 item 4: as for a disk, restored files with no mark go before the error is raised."""
        got = []
        L = self.launcher(got)
        self.write("nvram_00003", "older here")
        e = {"lab": LAB, "node": 3, "type": "iol", "seed": ["data.tar"], "seed_of": {"data.tar": "g2:0:500.0"}}
        boom = launcher.LaunchError("disk full")
        with patch.object(launcher, "_seed_mark", side_effect=lambda path, tag: (_ for _ in ()).throw(boom) if tag else None):
            with self.assertRaises(launcher.LaunchError):
                L._seed_data((LAB, 3), e, self.wd)
        self.assertFalse(os.path.exists(os.path.join(self.wd, "nvram_00003")))
        aside = [f for f in os.listdir(self.wd) if f.startswith(".before-move-")]
        self.assertEqual(open(os.path.join(self.wd, aside[0], "nvram_00003")).read(), "older here")
        self.assertFalse(sync.half_taken(self.wd))                             # nothing half is left to find

    def test_unmarked_files_that_cannot_be_removed_stay_half_taken_for_the_next_start(self):
        """W1 beside round 6 item 4: when the unmarked files cannot be removed at once, the 'being copied' note stays, so the
        next start drops them and fetches again; the older set stays aside either way."""
        got = []
        L = self.launcher(got)
        self.write("nvram_00003", "older here")
        e = {"lab": LAB, "node": 3, "type": "iol", "seed": ["data.tar"], "seed_of": {"data.tar": "g2:0:500.0"}}
        boom = launcher.LaunchError("disk full")
        with patch.object(launcher, "_seed_mark", side_effect=lambda path, tag: (_ for _ in ()).throw(boom) if tag else None), \
                patch.object(L, "_data_drop", side_effect=OSError("busy")):
            with self.assertRaises(launcher.LaunchError):
                L._seed_data((LAB, 3), e, self.wd)
        self.assertTrue(sync.half_taken(self.wd))
        self.assertEqual(len(got), 1)
        L._seed_data((LAB, 3), e, self.wd)                                     # the next start: the half is dropped, fetched again
        self.assertEqual(len(got), 2)
        self.assertEqual(open(os.path.join(self.wd, "nvram_00003")).read(), "saved on the old machine")
        self.assertFalse(sync.half_taken(self.wd))
        aside = [f for f in os.listdir(self.wd) if f.startswith(".before-move-")]
        self.assertEqual(open(os.path.join(self.wd, aside[0], "nvram_00003")).read(), "older here")

    def test_a_containers_older_layer_is_renamed_aside(self):
        got = []
        L = self.launcher(got)
        up = os.path.join(self.wd, "upper")
        os.makedirs(os.path.join(up, "etc"))
        open(os.path.join(up, "etc", "old"), "w").write("old")
        L._seed_data((LAB, 3), {"lab": LAB, "node": 3, "type": "docker", "seed": ["data.tar"], "seed_of": {"data.tar": "g1:0:1.0"}}, self.wd)
        self.assertEqual(len(got), 1)
        aside = [f for f in os.listdir(self.wd) if f.startswith("upper.before-move-")]
        self.assertTrue(os.path.exists(os.path.join(self.wd, aside[0], "etc", "old")))

    def test_older_files_are_not_uploaded_while_a_move_waits_for_the_masters_copy(self):
        """Review round 4 item 1: the file sync sent the older local files as a full copy 15 s after the entry came, which
        replaced the master's newer copy and spent the seed before _seed_data ran. Listed again once the seed is taken."""
        import types, twinax_agent
        self.write("nvram_00003", "saved here two hours ago")
        e = {"lab": LAB, "node": 3, "type": "iol", "seed": ["data.tar"], "seed_of": {"data.tar": "g2:0:500.0"}}
        me = types.SimpleNamespace(copy_on=True, desired={"devices": [e]}, launcher=types.SimpleNamespace(workdir=lambda lab, node: self.wd))
        self.assertEqual(twinax_agent.Agent.data_devices(me), [])
        L = self.launcher([])
        L._seed_data((LAB, 3), e, self.wd)
        self.assertEqual([d["node"] for d in twinax_agent.Agent.data_devices(me)], [3])
        me.desired = {"devices": [{**e, "seed_of": {}}]}                       # an older master names no copy: as before
        self.assertEqual(len(twinax_agent.Agent.data_devices(me)), 1)

    def test_a_copy_that_cannot_be_had_fails_the_start_with_a_sentence(self):
        L = self.launcher([])
        def gone(lab, node, disk, dest):
            raise OSError("the server does not answer")
        L.seeder = gone
        with self.assertRaises(launcher.LaunchError) as err:
            L._seed_data((LAB, 3), {"lab": LAB, "node": 3, "type": "iol", "seed": ["data.tar"]}, self.wd)
        self.assertIn("the server does not answer", str(err.exception))

    def test_the_copy_is_made_after_the_unit_has_ended(self):
        order = []
        L = launcher.Launcher(self.tmp, None, run=lambda c: (order.append(c[:2]), (0, ""))[1], port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        L.after_stop = lambda lab8, node, budget=None: order.append(("copy", lab8, node))
        L._stop_units([(LAB[:8], 3)])
        self.assertEqual(order, [["systemctl", "stop"], ("copy", LAB[:8], 3)])
        order.clear()
        L._stop_units([(LAB[:8], 3)], sync=False)                              # a moved device: its data is the target's now
        self.assertEqual(order, [["systemctl", "stop"]])


if __name__ == "__main__":
    unittest.main()

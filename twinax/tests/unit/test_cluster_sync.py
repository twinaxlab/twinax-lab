import os, sys, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from test_cluster_desired import Cluster, LAB, live      # first: it imports cluster with a fake core
import cluster


class Sync(Cluster):
    def setUp(self):
        super().setUp()
        self.ctl.sync.run = lambda cmd: (0, "")           # no qemu-img offline
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))

    def send(self, cn="sat1", **kw):
        p = os.path.join(self.tmp.name, "up.part")
        open(p, "wb").close()
        q = {"lab": LAB, "node": "2", "disk": "hda.qcow2", "gen": "g1", "seq": "0", "kind": "full"}
        q.update(kw)
        return self.ctl.receive_sync(cn, q, p)

    def test_not_synced_until_a_copy_arrives_then_the_move_offers_it(self):
        self.assertFalse(self.ctl.disk_synced(LAB, 2))
        self.assertTrue(self.send()["ok"])
        self.assertTrue(self.ctl.disk_synced(LAB, 2))
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
        self.set_state("offline")
        m = self.ctl.moves(LAB)[2]
        self.assertTrue(m["synced"])
        self.assertEqual(m["as_of"], self.ctl.sync.as_of(LAB, 2))

    def test_the_backing_image_is_the_masters_own_never_the_members(self):
        calls = []
        self.ctl.sync.run = lambda cmd: calls.append(cmd) or (0, "")
        self.ctl.addons = os.path.join(self.tmp.name, "addons")
        os.makedirs(os.path.join(self.ctl.addons, "qemu", "viosl2-15.2"))
        img = os.path.join(self.ctl.addons, "qemu", "viosl2-15.2", "hda.qcow2")
        open(img, "w").close()
        self.send(base="/etc/shadow")                          # a member-supplied path is ignored
        rebase = next(c for c in calls if c[1] == "rebase")           # after the image's format is asked (syncstore._format)
        self.assertEqual(rebase[rebase.index("-b") + 1], img)
        calls.clear()
        self.send(disk="missing.qcow2")                        # an image file the master does not have: no rebase at all
        self.assertEqual(calls, [])

    def test_a_parts_disk_of_a_device_of_several_vms_lies_over_that_parts_image(self):
        """Audit 12-08, M42: the other parts' disks now come too, named "<part>-<file>"; each lies over its part's own
        image here, not the device's."""
        from unittest.mock import patch
        self.ctl.addons = os.path.join(self.tmp.name, "addons")
        for image in ("vmxvcp-18", "vmxvfp-18"):
            os.makedirs(os.path.join(self.ctl.addons, "qemu", image))
            open(os.path.join(self.ctl.addons, "qemu", image, "virtioa.qcow2"), "w").close()
        dev = {"lab": LAB, "node": 2, "image": "vmxvcp-18",
               "multivm": {"parts": [{"name": "vcp", "image": "vmxvcp-18"}, {"name": "vfp", "image": "vmxvfp-18"}]}}
        with patch.object(self.ctl.desired, "get", return_value={"devices": [dev]}):
            self.assertEqual(self.ctl._base_of("sat1", LAB, 2, "virtioa.qcow2"), os.path.join(self.ctl.addons, "qemu", "vmxvcp-18", "virtioa.qcow2"))
            self.assertEqual(self.ctl._base_of("sat1", LAB, 2, "vfp-virtioa.qcow2"), os.path.join(self.ctl.addons, "qemu", "vmxvfp-18", "virtioa.qcow2"))
            self.assertIsNone(self.ctl._base_of("sat1", LAB, 2, "vfp-nothere.qcow2"))

    def test_the_server_sweeps_its_disk_copies_when_it_starts(self):
        """Codex part 3, A13: the sweep that drops a copy cut half-way was never called."""
        import inspect
        src = inspect.getsource(cluster.Controller.__init__) if hasattr(cluster, "Controller") else open(cluster.__file__).read()
        self.assertIn("self.sync.sweep()", src)

    def test_a_saved_machine_type_the_qemu_does_not_have_is_said(self):
        """Audit 12-08, M66 (owner: start with the nearest machine type, and say so): the nearest was taken in silence."""
        self.assertEqual(cluster.saved_machine("-machine type=pc-q35-2.4,accel=kvm -cpu host"), "pc-q35-2.4")
        self.assertEqual(cluster.saved_machine("-M pc-1.0 -nographic"), "pc-1.0")
        self.assertEqual(cluster.saved_machine("-machine accel=kvm,type=pc-i440fx-2.4"), "pc-i440fx-2.4")
        for alias in ("-machine type=pc,accel=kvm", "-M q35", "-cpu host", "", None):
            self.assertIsNone(cluster.saved_machine(alias), alias)          # an alias is the QEMU's own to choose: nothing to say
        from unittest.mock import patch
        got = []
        self.ctl.on_machine = lambda *a: got.append(a)
        dev = {"lab": LAB, "node": 2, "type": "qemu", "qemu": {"options": "-machine type=pc-q35-2.4 -cpu host"}}
        row = {"lab": LAB, "node": 2, "state": "running", "machine": "pc-q35-9.2"}
        with patch.object(self.ctl.desired, "get", return_value={"devices": [dev], "wipe": [], "labs": []}):
            self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": [row]})
            self.assertEqual(got, [(LAB, 2, "sat1", "pc-q35-2.4", "pc-q35-9.2")])
            del got[:]
            self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": [{**row, "machine": "pc-q35-2.4"}]})
            self.assertEqual(got, [])                                       # runs on what it asked for

    def test_a_cloud_that_waits_is_said_in_the_lab_once_and_again_when_it_connects(self):
        """12-10, lab d: a TAP cloud waiting on a host tap another program held was said only in the journal."""
        from unittest.mock import patch
        got = []
        self.ctl.on_cloud_wait = lambda *a: got.append(a)
        row = {"lab": LAB, "node": 2, "state": "running", "cloud_wait": "its cloud waits: another program holds the host tap tap0"}
        with patch.object(self.ctl.desired, "get", return_value={"devices": [], "wipe": [], "labs": []}):
            self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": [row, {"lab": LAB, "node": 3, "state": "stopped"}]})
        self.assertEqual(got, [(LAB, 2, "sat1", row["cloud_wait"]), (LAB, 3, "sat1", None)])   # a stopped one is forgotten (live: test_cluster_desired)
        del got[:]
        with patch.object(self.ctl.desired, "get", return_value={"devices": [], "wipe": [], "labs": []}):
            self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": []})    # both gone from its report (moved away)
        self.assertEqual(sorted(got), [(LAB, 2, "sat1", None), (LAB, 3, "sat1", None)])

    def test_a_device_a_full_disk_holds_is_said_in_the_lab(self):
        from unittest.mock import patch
        got = []
        self.ctl.on_disk_wait = lambda *a: got.append(a)
        rows = [{"lab": LAB, "node": 2, "state": "running", "disk_wait": "it stands still"}], [{"lab": LAB, "node": 2, "state": "running"}], []
        with patch.object(self.ctl.desired, "get", return_value={"devices": [], "wipe": [], "labs": []}):
            for r in rows:
                self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": r})
        self.assertEqual([g[3] for g in got], ["it stands still", "", None])

    def test_move_to_a_machine_seeds_the_start_from_the_synced_copy_once(self):
        self.send()
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), [])                  # nothing happens by itself
        self.ctl.sync.mark_seed(LAB, 2)                                        # the user pressed Move
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), ["hda.qcow2"])
        self.ctl.request("sat1", LAB, 2, "stop")
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        entry = self.ctl.get_desired("sat1")["devices"][0]
        self.assertEqual(entry["seed"], ["hda.qcow2"])
        self.assertTrue(os.path.exists(self.ctl.seed_file("sat1", {"lab": LAB, "node": "2", "disk": "hda.qcow2"})))
        self.send(seq="0", kind="full", gen="g2")                              # its own copy arrives: the seed is spent
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), [])
        with self.assertRaises(PermissionError):
            self.ctl.seed_file("sat1", {"lab": LAB, "node": "2", "disk": "hda.qcow2"})

    def test_a_start_where_the_copy_was_taken_uses_its_own_disk(self):
        """Review 12-07 item 1: the machine that took the copy keeps its own, possibly newer, disk (pinned there again)."""
        self.send()
        self.ctl.request("sat1", LAB, 2, "stop")
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertNotIn("seed", self.ctl.get_desired("sat1")["devices"][0])

    def test_a_start_on_another_machine_than_the_copys_starts_from_it_however_it_got_there(self):
        """Review 12-07 item 1: a pin, a pin removed or the planner: the device starts from its last copy, never blank."""
        self.send()
        self.ctl.sync.note_from(LAB, 2, "sat2")                                # its last copy came from another machine
        self.ctl.request("sat1", LAB, 2, "stop")
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertEqual(self.ctl.get_desired("sat1")["devices"][0]["seed"], ["hda.qcow2"])

    def _stop_copy(self, cn, gen):
        """The copy an agent takes at a stop: sent while it still reports the device stopping (holders lets it in)."""
        self.ctl.report(cn, {"id": cn, "v": 0, "running": [{"lab": LAB, "node": 2, "state": "stopping"}]})
        self.clock.t += 5
        self.send(cn=cn, gen=gen)
        self.ctl.report(cn, {"id": cn, "v": 0, "running": []})

    def _spare(self):
        self.ctl.store.upsert(cluster.cs.Member(id="sat2", name="spare", addr="100.64.0.3", state="healthy",
                                                caps={"kvm": True, "vpcs": True, "wipe_first": True}, last_seen=self.clock.t))

    def _every_disk_at_stop(self, mid="sat1", caps=("every_disk_at_stop",)):
        m = self.ctl.store.get(mid)
        self.ctl.store.upsert(cluster.cs.Member(**{**m.__dict__, "caps": {**(m.caps or {}), **{c: True for c in caps}}}))

    def _data_at_stop(self, kind="full", gen="d1"):
        """What an agent sends of a device's own files at its stop (data.tar), while it still reports it stopping."""
        self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": [{"lab": LAB, "node": 2, "state": "stopping"}]})
        self.clock.t += 5
        got = self.send(disk="data.tar", gen=gen, kind=kind)
        self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": []})
        return got

    def test_a_forced_move_from_a_dead_machine_starts_from_the_copy_it_promised(self):
        """Audit 12-13, A2-02: Move away from a machine that does not answer recorded "its newest disk is there, as of
        now"; the start on the new machine was then refused though the user was told it starts from the copy."""
        self._spare()
        self.assertTrue(self.send()["ok"])                                    # a copy reached the server while it ran
        self.clock.t += 60
        self.set_state("offline")
        self.ctl.release(LAB, 2)
        self.assertNotIn("sat1", self.ctl.desired.kept_on(LAB, 2))
        self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))
        self.assertFalse(self.ctl.desired.has("sat1", LAB, 2))               # it still leaves that machine's list

    def test_a_forced_move_with_no_copy_starts_fresh_as_it_said(self):
        """Final list 44: no copy ever reached the server; it once stopped on a third machine, then ran on the dead one. The Move
        said "it starts fresh", then the start was refused: "Its newest disk is on third". A start that never ran on the dead
        machine still names the third one: its disk is the newest there is."""
        self._spare()
        self.ctl.store.upsert(cluster.cs.Member(id="sat3", name="third", addr="100.64.0.9", state="healthy", caps={"kvm": True}, last_seen=self.clock.t))
        self.ctl.desired.remove("sat1", LAB, 2)                             # (setUp ran it there first: that run is not this case)
        self.clock.t += 60
        for ran, refused in ((True, False), (False, True)):
            with self.subTest(ran=ran):
                self.ctl.desired.put("sat3", self.spec(2)()); self.ctl.desired.remove("sat3", LAB, 2)      # stopped on third
                self.clock.t += 3600
                self.ctl.desired.put("sat1", self.spec(2)())
                if ran:
                    self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": [{"lab": LAB, "node": 2, "state": "running"}]})
                self.clock.t += 3600
                self.set_state("offline")
                self.ctl.release(LAB, 2, "sat1")
                got = self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu")
                self.assertEqual(bool(got), refused, got)
                self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": []})
                self.set_state("healthy")
        self.ctl.desired.data["sat1"]["seen_at"] = [[LAB, 2, "x"], [LAB], 5]                # a row it never wrote: not known
        self.assertIsNone(self.ctl.desired.seen_at("sat1", LAB, 2))

    def test_a_forced_move_is_not_refused_for_a_machine_it_stopped_on_before_the_copy(self):
        """Re-audit 12-14, A2-02: it once stopped on a third machine; after the Move that older row was "the newest stop"
        and the promised start was refused. A stop after the copy still names that machine: its disk is the newer one."""
        self._spare()
        self.ctl.store.upsert(cluster.cs.Member(id="sat3", name="third", addr="100.64.0.9", state="healthy", caps={"kvm": True}, last_seen=self.clock.t))
        for when, refused in (("before", False), ("after", True)):
            with self.subTest(when):
                self.ctl.desired.put("sat1", self.spec(2)())
                if when == "before":
                    self.ctl.desired.put("sat3", self.spec(2)()); self.ctl.desired.remove("sat3", LAB, 2)
                    self.clock.t += 60
                self.assertTrue(self.send(gen=when)["ok"])
                self.clock.t += 60
                if when == "after":
                    self.ctl.desired.put("sat3", self.spec(2)()); self.ctl.desired.remove("sat3", LAB, 2)
                self.set_state("offline")
                self.ctl.release(LAB, 2)
                got = self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu")
                self.assertEqual(bool(got), refused, got)
                if refused:
                    self.assertIn("newest disk is on third", got)
                self.set_state("healthy")

    def test_a_running_device_lost_at_a_start_after_a_restart_is_still_held_there(self):
        """Re-audit 12-14, A-N1: this server restarted (no report yet), the machine went silent, Start was given up: nothing
        noted that the device had been running there, and it started elsewhere from the older copy with nothing said."""
        self._spare()
        self._every_disk_at_stop()
        self.assertTrue(self.send()["ok"])
        self.clock.t += 600
        self.ctl.reports.clear(); self.ctl.ran.clear(); getattr(self.ctl, "unseen", set()).clear()      # what a restart forgets
        self.ctl.sleep = lambda s: setattr(self.clock, "t", self.clock.t + s)                       # its agent says nothing
        self.assertFalse(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.assertIn("newest disk is on evepro", self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu") or "started from the older copy")

    def test_a_second_start_on_a_machine_that_never_answered_does_not_make_it_the_holder(self):
        """The same wish twice: the first start put it on the list, nothing ever showed it there (A2-03 stays)."""
        self._spare()
        self.assertTrue(self.send()["ok"])
        self.ctl.request("sat1", LAB, 2, "stop")
        self.ctl.request("sat2", LAB, 2, "start", self.spec(2), cancelled=lambda: self.ctl.desired.has("sat2", LAB, 2))
        self.assertTrue(self.ctl.desired.has("sat2", LAB, 2))                 # a later verb took the first one's place
        self.assertFalse(self.ctl.request("sat2", LAB, 2, "start", self.spec(2))["ok"])
        self.assertNotIn("sat2", self.ctl.desired.kept_on(LAB, 2))

    def _restart(self):
        """This server restarts: its list is read from the disk again, everything it only remembered is gone."""
        self.ctl.reports.clear(); self.ctl.ran.clear(); self.ctl.uploads.clear(); getattr(self.ctl, "unseen", set()).clear()
        self.ctl.desired = cluster.Desired(self.ctl.desired.path, self.ctl.desired.now)

    def test_a_first_start_that_never_ran_there_does_not_make_that_machine_the_holder(self):
        """Readers 12-15, W3 and W4: "starting" is also an image on its way there; one such report, then a restart of this
        server; or Stop pressed before it ran, the machine answering or not: the one really holding the disk was refused."""
        for how in ("restart", "stop", "stop, silent", "ran"):
            with self.subTest(how):
                self.setUp()
                self._spare()
                self._every_disk_at_stop(); self._every_disk_at_stop("sat2")
                self.assertTrue(self.send()["ok"])
                self.clock.t += 60
                self.ctl.request("sat1", LAB, 2, "stop")
                self._stop_copy("sat1", "g2")
                self.clock.t += 60
                self.ctl.request("sat2", LAB, 2, "start", self.spec(2), cancelled=lambda: self.ctl.desired.has("sat2", LAB, 2))
                rep = lambda **e: self.ctl.report("sat2", {"id": "sat2", "v": 10**10, "running": [{"lab": LAB, "node": 2, **e}] if e else []})
                rep(state="starting", **({"up_s": 600} if how == "ran" else {}))          # booting for ten minutes: it runs
                self.ctl.sleep = lambda s: (setattr(self.clock, "t", self.clock.t + s), how != "restart" and rep())
                if how == "restart":
                    self._restart()
                    self.assertFalse(self.ctl.request("sat2", LAB, 2, "start", self.spec(2))["ok"])
                else:
                    if how == "stop, silent":
                        m = self.ctl.store.get("sat2")
                        self.ctl.store.upsert(cluster.cs.Member(**{**m.__dict__, "state": "offline"}))
                    self.ctl.request("sat2", LAB, 2, "stop")
                self.assertEqual(sorted(self.ctl.desired.kept_on(LAB, 2)), ["sat1", "sat2"] if how == "ran" else ["sat1"])
                got = self.ctl.seed_elsewhere("sat1", LAB, 2, "qemu")
                self.assertIn("newest disk is on spare", got) if how == "ran" else self.assertIsNone(got)

    def test_a_move_of_a_guessed_copy_starts_from_that_copy(self):
        """W2: the user was told "It will start from the copy synced at ...", and the new machine kept its own older disk."""
        self._spare()
        self._every_disk_at_stop("sat2", caps=("seed_if_older", "every_disk_at_stop"))
        self._unknown_copy("hda.qcow2")
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
        self.ctl.note_origins()
        self.ctl.placement.set(LAB, 2, "sat2")
        self.ctl.sync.mark_seed(LAB, 2)                                       # placement.r_move
        self.ctl.request("sat2", LAB, 2, "start", self.spec(2), cancelled=lambda: self.ctl.desired.has("sat2", LAB, 2))
        e = self.ctl.desired.get("sat2")["devices"][0]
        self.assertEqual(e["seed_of"], {"hda.qcow2": self.ctl.sync.tags(LAB, 2)["hda.qcow2"][0]})
        self.assertNotIn("seed_if_older", e)

    def _third(self):
        self.ctl.store.upsert(cluster.cs.Member(id="sat3", name="third", addr="100.64.0.9", state="healthy", caps={"kvm": True, "wipe_first": True},
                                                last_seen=self.clock.t))

    def test_a_restart_during_a_first_start_does_not_make_that_machine_the_holder(self):
        """Readers 12-15, K4: the mark "nothing showed it there yet" was only in memory. After a restart during a start on a
        silent machine, that machine was recorded as holding the newest disk, and the one really holding it was refused."""
        self._spare()
        self._every_disk_at_stop()
        self.assertTrue(self.send()["ok"])
        self.clock.t += 60
        self.ctl.request("sat1", LAB, 2, "stop")
        self._stop_copy("sat1", "g2")
        self.clock.t += 60
        self.ctl.request("sat2", LAB, 2, "start", self.spec(2), cancelled=lambda: self.ctl.desired.has("sat2", LAB, 2))
        self._restart()
        self.ctl.sleep = lambda s: setattr(self.clock, "t", self.clock.t + s)
        self.assertFalse(self.ctl.request("sat2", LAB, 2, "start", self.spec(2))["ok"])
        self.assertNotIn("sat2", self.ctl.desired.kept_on(LAB, 2))
        self.assertIsNone(self.ctl.seed_elsewhere("sat1", LAB, 2, "qemu"))
        self.assertNotIn("unseen", self.ctl.get_desired("sat2"))              # the agent is told nothing of it

    def test_a_machine_its_report_showed_it_on_is_the_holder_after_a_restart(self):
        """The other side of K4: shown there once, the mark is gone from the disk too."""
        self._spare()
        self._every_disk_at_stop()
        self.assertTrue(self.send()["ok"])
        self.ctl.request("sat1", LAB, 2, "stop")
        self.ctl.request("sat2", LAB, 2, "start", self.spec(2), cancelled=lambda: self.ctl.desired.has("sat2", LAB, 2))
        self.ctl.report("sat2", {"id": "sat2", "v": 0, "running": [{"lab": LAB, "node": 2, "state": "running"}]})
        self._restart()
        self.ctl.sleep = lambda s: setattr(self.clock, "t", self.clock.t + s)
        self.assertFalse(self.ctl.request("sat2", LAB, 2, "start", self.spec(2))["ok"])
        self.assertIn("sat2", self.ctl.desired.kept_on(LAB, 2))

    def test_a_stop_before_the_copy_never_outranks_it_whatever_the_route(self):
        """Readers 12-15, K2: stopped once on a third machine, it later ran on evepro, whose copy is newer; evepro dies and is
        removed. Every start elsewhere said the newest disk is on that third machine. Only the Move's own clean-up knew better."""
        self._spare()
        self._third()
        self.ctl.desired.put("sat3", self.spec(2)()); self.ctl.desired.remove("sat3", LAB, 2)
        self.clock.t += 60
        self._every_disk_at_stop()
        self.assertTrue(self.send(gen="a")["ok"])
        self.ctl.request("sat1", LAB, 2, "stop")
        self._stop_copy("sat1", "b")
        self.set_state("offline")
        self.clock.t += 100000
        self.ctl.remove_member("sat1")
        self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), ["hda.qcow2"])
        self.ctl.desired.put("sat3", self.spec(2)()); self.ctl.desired.remove("sat3", LAB, 2)     # a stop after it still does
        self.assertIn("newest disk is on third", self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu") or "")

    def _unknown_copy(self, *disks):
        """A copy of the old server: no note of the machine it came from, no stop row."""
        for d in disks:
            self.assertTrue(self.send(disk=d)["ok"])
        self.ctl.request("sat1", LAB, 2, "stop")
        self.ctl.desired.forget_kept("sat1", LAB, 2)
        os.remove(os.path.join(self.ctl.sync._dir(LAB, 2), "from"))

    def test_the_first_file_sent_does_not_end_the_permission_for_the_other_disks(self):
        """Readers 12-15, K5: a device of several VMs takes its copy disk by disk; its small files went up seconds into the
        start, the copy was then "known", and the next disk was refused; the start after that had no copy at all to take."""
        self._unknown_copy("hda.qcow2", "vfp-hda.qcow2", "data.tar")
        q = lambda d: {"lab": LAB, "node": "2", "disk": d}
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertTrue(self.ctl.seed_file("sat1", q("hda.qcow2")))
        self.assertTrue(self.send(disk="data.tar", gen="own")["ok"])
        self.assertTrue(self.ctl.seed_file("sat1", q("vfp-hda.qcow2")))
        self.ctl.request("sat1", LAB, 2, "stop")
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))               # given up before it took that disk: still there for it
        self.assertEqual(self.ctl.get_desired("sat1")["devices"][0].get("seed"), ["hda.qcow2", "vfp-hda.qcow2"])
        for d in ("hda.qcow2", "vfp-hda.qcow2"):
            self.assertTrue(self.send(disk=d, gen="own")["ok"])
        self.ctl.request("sat1", LAB, 2, "stop")
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertNotIn("seed", self.ctl.get_desired("sat1")["devices"][0])  # every disk is its own now
        with self.assertRaises(PermissionError):
            self.ctl.seed_file("sat1", q("vfp-hda.qcow2"))

    def test_the_agent_is_told_when_a_copy_of_no_known_machine_was_taken(self):
        """Readers 12-15, K3: "its own files win" held for files a week older than the copy, and for a wrong guess the copy
        won over newer ones. The age decides, on the machine, whichever it is; an older agent is asked as before."""
        self._spare()
        self._unknown_copy("hda.qcow2")
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})                    # a pin made since: only a guess
        self.ctl.note_origins()
        for dates in (True, False):
            for mid in ("sat1", "sat2"):
                with self.subTest(dates=dates, mid=mid):
                    self._every_disk_at_stop(mid, caps=("every_disk_at_stop",))
                    m = self.ctl.store.get(mid)
                    self.ctl.store.upsert(cluster.cs.Member(**{**m.__dict__, "caps": {**m.caps, "seed_if_older": dates}}))
                    self.ctl.sync.clear_seed(LAB, 2)
                    self.ctl.request(mid, LAB, 2, "start", self.spec(2), cancelled=lambda: self.ctl.desired.has(mid, LAB, 2))
                    e = next(x for x in self.ctl.desired.get(mid)["devices"] if int(x["node"]) == 2)
                    self.assertEqual(e["seed"], ["hda.qcow2"])
                    if not dates and mid == "sat2":
                        self.assertIn("seed_of", e)                           # it cannot compare: the copy, as a Move
                    else:
                        tag, at = e["seed_if_older"]["hda.qcow2"]
                        self.assertNotIn("seed_of", e)
                        self.assertEqual(at, self.ctl.sync.as_of(LAB, 2))
                        self.assertEqual(tag, self.ctl.sync.tags(LAB, 2)["hda.qcow2"][0])
                    self.ctl.desired.remove(mid, LAB, 2, record=False)

    def test_old_files_on_this_server_do_not_refuse_the_copy_elsewhere(self):
        """Readers 12-15, K3: this server's own agent held files of an earlier run, and every other machine was refused
        ("Its newest disk is on ...") although the newer copy is here."""
        self._spare()
        self._third()
        self._unknown_copy("hda.qcow2")
        at = self.ctl.sync.as_of(LAB, 2)
        own = os.path.join(self.tmp.name, "agent", "labs", LAB, "2")
        os.makedirs(own)
        p = os.path.join(own, "hda.qcow2")
        with open(p, "w") as f:
            f.write("x")
        with patch.dict(os.environ, {"TWINAX_AGENT_DIR": os.path.join(self.tmp.name, "agent")}), \
                patch.object(self.ctl, "_own_agent_id", return_value="sat3"):
            os.utime(p, (at - 604800, at - 604800))
            self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))
            os.utime(p, (at + 60, at + 60))                                   # written since the copy: they are the newest
            self.assertIn("newest disk is on third", self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu") or "")

    def test_a_copy_of_no_known_machine_is_there_for_a_start_that_finds_nothing(self):
        """Re-audit 12-14, A2-04: a stopped device with no pin is placed nowhere, so its old copy got no origin and the next
        start was blank, anywhere. The agent is given the copy with no name for it: it keeps files of its own (launcher,
        test_an_existing_overlay_is_never_replaced_by_a_seed). A pin made since it ran is only a guess: the same there."""
        for pinned in (None, "sat1"):
            with self.subTest(pinned=pinned):
                self.ctl.desired.put("sat1", self.spec(2)())
                self.assertTrue(self.send(gen=f"g-{pinned}")["ok"])
                self.ctl.request("sat1", LAB, 2, "stop")
                self.ctl.desired.forget_kept("sat1", LAB, 2)                  # the old server kept no stop rows, no origin
                os.remove(os.path.join(self.ctl.sync._dir(LAB, 2), "from"))
                if pinned:
                    self.ctl.placement.set_auto(LAB, [2], {2: pinned})
                self.ctl.note_origins()
                self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
                entry = self.ctl.get_desired("sat1")["devices"][0]
                self.assertEqual(entry.get("seed"), ["hda.qcow2"])
                self.assertNotIn("seed_of", entry)                            # or its own newer disk would be set aside
                q = {"lab": LAB, "node": "2", "disk": "hda.qcow2"}
                self.assertTrue(os.path.exists(self.ctl.seed_file("sat1", q)))
                self.assertTrue(self.send(gen=f"own-{pinned}")["ok"])         # its own copy: known from here on
                self.ctl.request("sat1", LAB, 2, "stop")
                self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
                self.assertNotIn("seed", self.ctl.get_desired("sat1")["devices"][0])
                with self.assertRaises(PermissionError):
                    self.ctl.seed_file("sat1", q)

    def test_a_copy_the_old_server_took_is_started_from_elsewhere_not_blank(self):
        """Audit 12-13, A2-04: copies of the old server have no `from` note; a device stopped on a member before the
        upgrade started blank on any other machine. At service start the copy is noted as its last placed member's."""
        self._spare()
        self.assertTrue(self.send()["ok"])
        self.ctl.request("sat1", LAB, 2, "stop")
        self.ctl.desired.forget_kept("sat1", LAB, 2)                          # the old server kept no stop rows
        os.remove(os.path.join(self.ctl.sync._dir(LAB, 2), "from"))
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
        self.assertEqual(self.ctl.note_origins(), [(LAB, 2, "sat1")])
        self.assertEqual(self.ctl.note_origins(), [])                         # once
        self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), ["hda.qcow2"])     # from the copy, not blank
        self.assertIsNone(self.ctl.seed_elsewhere("sat1", LAB, 2, "qemu"))   # its own machine: its own files

    def test_a_start_its_machine_never_reported_does_not_make_it_the_disks_holder(self):
        """Audit 12-13, A2-03: a start on a machine lost during it (never in a report) recorded that machine as holding
        the newest disk; every other machine, the one really holding it included, then refused the start."""
        self._spare()
        self._every_disk_at_stop()
        self.assertTrue(self.send()["ok"])
        self.clock.t += 60
        self.ctl.request("sat1", LAB, 2, "stop")
        self._stop_copy("sat1", "g2")                                         # stopped on evepro, its copy current
        self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))
        got = self.ctl.request("sat2", LAB, 2, "start", self.spec(2))        # spare never answers (no agent there)
        self.assertFalse(got["ok"])
        self.assertNotIn("sat2", self.ctl.desired.kept_on(LAB, 2))
        self.assertIsNone(self.ctl.seed_elsewhere("sat1", LAB, 2, "qemu"))   # the way back (a quick move's rollback)

    def test_files_unchanged_at_a_stop_are_confirmed_and_judged_like_a_disk(self):
        """Recheck F4 (12-09): an idle IOL, VPCS or container device sent nothing at its stop; its copy predated the stop
        and every start elsewhere was refused. Its agent now confirms the copy at the stop (`same`)."""
        self._spare()
        self._every_disk_at_stop(caps=cluster.STOP_CAPS)
        self.send(disk="data.tar", gen="d1")                                   # its files, copied while it ran
        self.clock.t += 60
        self.ctl.request("sat1", LAB, 2, "stop")
        self.assertIn("newest disk is on evepro", self.ctl.seed_elsewhere("sat2", LAB, 2, "iol"))   # no word at the stop
        self.assertEqual(self._data_at_stop("same", gen="other")["need"], "full")   # not the copy it holds: the whole one
        self.assertIn("newest disk is on evepro", self.ctl.seed_elsewhere("sat2", LAB, 2, "iol"))
        self.assertTrue(self._data_at_stop("same")["ok"])
        self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "iol"))

    def test_a_device_that_never_saved_anything_moves_once_its_stop_said_so(self):
        """Recheck F4 (b): no copy at all (a VPCS never saved) was refused everywhere but its last machine."""
        self._spare()
        self._every_disk_at_stop(caps=cluster.STOP_CAPS)
        self.ctl.request("sat1", LAB, 2, "stop")
        self.assertIsNotNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "vpcs"))  # nothing heard from its stop: its machine decides
        self.assertTrue(self._data_at_stop("full")["ok"])                      # the agent's empty copy at the stop
        self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "vpcs"))

    def test_a_stop_is_judged_by_what_its_agent_sent_then_not_by_an_update_since(self):
        """Recheck F4, low: the capability was read at the start, not at the stop: a device stopped under an older agent,
        then the agent updated, was refused though its copy was current."""
        self._spare()
        self.send()
        self.clock.t += 60
        self.ctl.request("sat1", LAB, 2, "stop")                               # an older agent: nothing for an untouched disk
        self._every_disk_at_stop(caps=cluster.STOP_CAPS)                       # updated since
        self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))
        self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "iol"))

    def test_a_disk_kept_past_its_last_copy_never_starts_elsewhere(self):
        """Final review 12-09, Opus 3: a stop with no copy after it (alone, or the copy dropped by a snapshot restore or
        "Edit files"): a start on another machine booted the older copy, or blank. Now refused, naming the machine."""
        self._spare()
        self._every_disk_at_stop()
        self.send()                                                            # a periodic copy, then the stop
        self.clock.t += 60
        self.ctl.request("sat1", LAB, 2, "stop")
        r = self.ctl.request("sat2", LAB, 2, "start", self.spec(2))
        self.assertFalse(r["ok"])
        self.assertIn("newest disk is on evepro", r["reason"])
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), [])
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])   # where its disk is: as before

    def test_an_agent_that_sends_only_changed_disks_is_not_judged_by_the_copys_time(self):
        """12-09, live: an older agent sends nothing at a stop for an untouched disk, so its copy is older than the stop
        though current; the time rule refused every quick move of such a device. Its copy is used, as before Opus 3."""
        self._spare()
        self.send()
        self.clock.t += 60
        self.ctl.request("sat1", LAB, 2, "stop")
        self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), ["hda.qcow2"])

    def test_a_disk_that_never_reached_the_master_stays_where_it_is_whatever_the_agent(self):
        """Recheck2 R1 (12-09): a stop not stamped with the cap (an older agent, or a stop kept before this master) was no
        longer judged at all: a QEMU disk whose copy was dropped (Edit files, a snapshot restore) started blank elsewhere.
        Every agent sends a disk's first copy at once, so "no copy from that machine" never needed the cap."""
        self._spare()
        self.clock.t += 60
        self.ctl.request("sat1", LAB, 2, "stop")                               # an older agent, no copy here
        self.assertIn("newest disk is on evepro", self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))
        self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "iol"))     # its files: an older agent sent none, as before
        self._every_disk_at_stop(caps=cluster.STOP_CAPS)
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.ctl.request("sat1", LAB, 2, "stop")
        with self.ctl.desired.lock:                                            # a stop kept by the master before this one
            for x in self.ctl.desired.data["sat1"].get("kept") or []:
                x.pop("full", None)
        self.assertIn("newest disk is on evepro", self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))

    def _runs_then_dies(self, secs, up_s=None):
        """sat1 (an agent that sends everything at a stop) reports the device running for `secs`, then ended by itself."""
        self._spare()
        self._every_disk_at_stop(caps=cluster.STOP_CAPS)
        self.ctl.on_device_failed = lambda *a, **k: None
        row = {"lab": LAB, "node": 2, "state": "running", **({"up_s": up_s} if up_s is not None else {})}
        self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": []})                    # heard from before this run
        self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": [row]})
        self.clock.t += secs
        self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": [dict(row, state="failed", reason="IOL has no licence key for mac")]})
        self.assertFalse(self.ctl.desired.has("sat1", LAB, 2))                  # a crashed device stays stopped

    def test_a_device_that_ended_as_it_started_starts_again_from_what_it_started_with(self):
        """12-11, live: R1 (IOL) ended 2 s after its start on a member whose name its licence lacked. Recorded as a stop
        with its every-file promise (its agent sends nothing after a device ends), it could start only there."""
        self._runs_then_dies(2, up_s=1)
        self.assertEqual(self.ctl.desired.kept_on(LAB, 2), {})                  # nothing newer is held there
        self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "iol"))

    def test_a_device_that_ran_then_crashed_still_starts_only_where_its_newest_state_is(self):
        """Review 12-11: a VM that ran all day and was ended for memory must not start elsewhere from an older copy."""
        for secs, up_s in ((2, 4000), (60, None)):                               # its agent's up_s, or this server's own look
            with self.subTest(secs=secs, up_s=up_s):
                self.ctl.desired.put("sat1", self.spec(2)())
                self._runs_then_dies(secs, up_s)
                self.assertIn("newest disk is on evepro", self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))
                self.assertIn("newest disk is on evepro", self.ctl.seed_elsewhere("sat2", LAB, 2, "iol"))
                self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": []})

    def test_a_device_that_ended_during_this_servers_restart_counts_as_having_run(self):
        """Review 12-11: a VM ran all day and was ended for memory while this server restarted; the first report after
        it carries the row failed, with no up_s (a dead unit has no usage). Read as brief, it started elsewhere from an
        older copy."""
        self._spare()
        self._every_disk_at_stop(caps=cluster.STOP_CAPS)
        self.ctl.on_device_failed = lambda *a, **k: None
        self.ctl.reports.pop("sat1", None)                                      # this server just restarted
        self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": [{"lab": LAB, "node": 2, "state": "failed", "waits": True,
                                                                   "reason": "ended for memory"}]})
        self.assertFalse(self.ctl.desired.has("sat1", LAB, 2))
        self.assertIn("sat1", self.ctl.desired.kept_on(LAB, 2))
        self.assertIn("newest disk is on evepro", self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))

    def test_a_start_that_ends_at_once_leaves_an_earlier_stops_record_as_it_was(self):
        self._spare()
        self._every_disk_at_stop(caps=cluster.STOP_CAPS)
        self.ctl.request("sat1", LAB, 2, "stop")                                # a real stop: its record stays the holder
        before = self.ctl.desired.kept_on(LAB, 2)
        self.clock.t += 60
        self.ctl.desired.put("sat1", self.spec(2)())
        self._runs_then_dies(2, up_s=1)
        self.assertEqual(self.ctl.desired.kept_on(LAB, 2), before)

    def test_a_copy_taken_at_its_stop_still_starts_elsewhere(self):
        self._spare()
        self.ctl.request("sat1", LAB, 2, "stop")
        self._stop_copy("sat1", "g2")                                          # the stop's own copy, after the stop
        self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))   # goes on (sat2 is a test member with no agent)
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), ["hda.qcow2"])   # from the stop's copy

    def test_the_machine_with_the_latest_stop_holds_the_newest_disk(self):
        """It ran on sat1, then on sat2 from sat1's copy: sat1's old disk is no longer the newest; sat2's copy at its stop is."""
        self._spare()
        self.ctl.request("sat1", LAB, 2, "stop")
        self._stop_copy("sat1", "g2")
        self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))
        self.ctl.desired.put("sat2", self.spec(2)())                           # it runs on sat2 now
        self.ctl.report("sat2", {"id": "sat2", "v": 0, "running": [{"lab": LAB, "node": 2, "state": "running"}]})
        self.ctl.placement.set_auto(LAB, [2], {2: "sat2"})
        self.clock.t += 60
        self.ctl.request("sat2", LAB, 2, "stop")
        self._stop_copy("sat2", "g3")
        self.assertEqual(sorted(self.ctl.desired.kept_on(LAB, 2)), ["sat1", "sat2"])
        self.assertIsNone(self.ctl.seed_elsewhere("sat1", LAB, 2, "qemu"))   # sat2's copy at its stop is the newest
        self.assertEqual(self.ctl.sync.came_from(LAB, 2), "sat2")

    def test_a_moved_in_disk_on_this_servers_agent_starts_here_only(self):
        """Opus 3 (b): the move-in step lays disks in this server's agent folder, with no stop record and no copy."""
        from unittest.mock import patch
        self._spare()
        self.ctl.request("sat1", LAB, 2, "stop")
        with self.ctl.desired.lock:                                            # a device never run under twinax: no record
            for m in self.ctl.desired.data.values():
                m["kept"] = []
        with patch.object(self.ctl, "_own_agent_id", return_value="sat1"), patch.object(self.ctl, "holds_here", return_value=True):
            r = self.ctl.request("sat2", LAB, 2, "start", self.spec(2))
            self.assertFalse(r["ok"])
            self.assertIn("newest disk is on evepro", r["reason"])
        with patch.object(self.ctl, "_own_agent_id", return_value="sat1"), patch.object(self.ctl, "holds_here", return_value=False):
            self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu"))   # nothing here: as before

    def test_the_machine_it_stopped_on_last_may_still_send_its_last_copy(self):
        """Duet A-504, A-509: a last copy that did not fit in the stop arrives after it; it was refused, the device being on no
        list any more. Never after a wipe, nor once it runs elsewhere."""
        self.ctl.store.upsert(cluster.cs.Member(id="sat2", name="spare", addr="100.64.0.3", state="healthy",
                                                caps={"kvm": True, "vpcs": True}, last_seen=self.clock.t))
        self.send()
        self.ctl.request("sat1", LAB, 2, "stop")
        self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": [], "data_failed": [[LAB, 2, "out of time"]], "data_late": [[LAB, 2, 40], "x"]})
        self.assertEqual(self.ctl.data_late("sat1", LAB, 2), 40)
        r = self.ctl.request("sat2", LAB, 2, "start", self.spec(2))
        self.assertIn("still being copied", r["reason"])
        q = {"lab": LAB, "node": "2"}
        self.ctl.sync_allowed("sat1", q, 1); self.ctl.sync_done(1)
        with self.assertRaises(PermissionError):
            self.ctl.sync_allowed("sat2", q, 1)
        self.clock.t += 5
        self.assertTrue(self.send(gen="g2")["ok"])
        self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": []})
        self.assertIsNone(self.ctl.data_late("sat1", LAB, 2))
        r = self.ctl.request("sat2", LAB, 2, "start", self.spec(2))
        self.assertIn("the agent did not answer", r["reason"])                   # asked to start there (nothing plays sat2 here),
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), ["hda.qcow2"])        # from that copy
        with patch.object(self.ctl.desired, "holders", return_value=["sat2"]), self.assertRaises(PermissionError):
            self.send(gen="g3")                                                  # it runs elsewhere now
        self.ctl.unwant("sat1", LAB, 2, "wiped", wipe=True)
        with self.assertRaises(PermissionError):
            self.send(gen="g3")

    def test_a_copy_its_machine_could_not_finish_is_never_started_from_elsewhere(self):
        self.ctl.store.upsert(cluster.cs.Member(id="sat2", name="spare", addr="100.64.0.3", state="healthy",
                                                caps={"kvm": True, "vpcs": True}, last_seen=self.clock.t))
        self.send()
        self.ctl.sync.note_from(LAB, 2, "sat2")
        self.ctl.report("sat2", {"id": "sat2", "v": 0, "running": [], "data_failed": [[LAB, 2, "the last copy of its disk hda.qcow2 failed"]]})
        self.ctl.request("sat1", LAB, 2, "stop")
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertFalse(r["ok"])
        self.assertIn("could not be copied from spare", r["reason"])
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), [])

    def test_a_disk_that_never_reached_the_master_is_not_a_blank_start_elsewhere(self):
        """Review 2 of 12-07: only its data.tar arrived, its disk copy failed: a start elsewhere booted blank in silence."""
        self.ctl.store.upsert(cluster.cs.Member(id="sat2", name="spare", addr="100.64.0.3", state="healthy",
                                                caps={"kvm": True, "vpcs": True}, last_seen=self.clock.t))
        self.send(disk="data.tar")
        self.ctl.sync.note_from(LAB, 2, "sat2")
        self.ctl.report("sat2", {"id": "sat2", "v": 0, "running": [], "data_failed": [[LAB, 2, "its disk hda.qcow2 was not copied in the 30 s before its stop"]]})
        self.ctl.request("sat1", LAB, 2, "stop")
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertFalse(r["ok"])
        self.assertIn("could not be copied from spare", r["reason"])

    def test_a_device_whose_copies_all_failed_is_not_a_blank_start_elsewhere(self):
        """Audit 12-08, M98: its first and its last copy both failed, so no copy and no machine were noted here: the check
        returned early and the start elsewhere booted blank, though the machine it ran on said its copy had failed. The
        same when an older copy from a third machine is here: never started from that one in silence."""
        for mid, name in (("sat2", "spare"), ("sat3", "third")):
            self.ctl.store.upsert(cluster.cs.Member(id=mid, name=name, addr="100.64.0.9", state="healthy",
                                                    caps={"kvm": True, "vpcs": True}, last_seen=self.clock.t))
        said = [[LAB, 2, "the last copy of its disk hda.qcow2 failed"]]
        self.ctl.report("sat2", {"id": "sat2", "v": 0, "running": [], "data_failed": said})
        self.send()
        self.ctl.sync.note_from(LAB, 2, "sat3")                                # an older copy, from a third machine
        self.ctl.request("sat1", LAB, 2, "stop")
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertFalse(r["ok"])
        self.assertIn("could not be copied from spare", r["reason"])
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), [])
        self.ctl.sync.forget(LAB, 2)                                           # and with nothing of it here at all
        self.assertIsNone(self.ctl.sync.came_from(LAB, 2))
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertFalse(r["ok"])
        self.assertIn("could not be copied from spare", r["reason"])
        self.ctl.report("sat2", {"id": "sat2", "v": 0, "running": []})         # wiped there, or copied since: said no more
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.ctl.request("sat1", LAB, 2, "stop")
        self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": [], "data_failed": said})
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])   # on the machine that has it: always

    def test_a_data_copy_never_spends_a_disks_seed(self):
        """Review 12-02 item 1 (part 7): a moved QEMU device's restored day0.img made its data.tar reach the master first; that
        full copy cleared the whole device's seed and the disk was then refused: the retry booted blank."""
        self.send()
        self.send(disk="data.tar")
        self.ctl.sync.mark_seed(LAB, 2)
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), ["data.tar", "hda.qcow2"])
        self.send(disk="data.tar", gen="g2")                                   # the new machine's data copy arrives first
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), ["hda.qcow2"])
        self.assertTrue(os.path.exists(self.ctl.seed_file("sat1", {"lab": LAB, "node": "2", "disk": "hda.qcow2"})))
        self.send(gen="g2")                                                    # then its own disk copy: spent
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), [])

    def test_a_seed_written_before_12_02_still_means_every_disk(self):
        self.send()
        d = self.ctl.sync._dir(LAB, 2)
        open(os.path.join(d, "seed"), "w").close()
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), ["hda.qcow2"])

    def test_a_qemu_device_with_only_its_data_copy_is_not_synced(self):
        """Review 12-02 item 2: data.tar alone (a config disk's files) is not the device's disk."""
        self.send(disk="data.tar")
        self.assertEqual(self.ctl._kind(LAB, 2), "qemu")
        self.assertFalse(self.ctl.disk_synced(LAB, 2))
        self.send()
        self.assertTrue(self.ctl.disk_synced(LAB, 2))

    def test_after_a_move_released_it_a_data_copy_alone_is_still_not_synced(self):
        """Review round 2 item 1: Move releases the device first, then asked "synced?" with no type to read: data.tar alone
        read as a synced disk and the device booted blank. The type is noted beside its copy when the copy arrives."""
        self.send(disk="data.tar")
        self.assertEqual(self.ctl.sync.kind(LAB, 2), "qemu")
        self.set_state("offline")                                              # Move: only from a machine that does not answer
        self.ctl.release(LAB, 2)
        self.assertIsNone(self.ctl._kind(LAB, 2))                             # nothing left to read it from
        self.assertFalse(self.ctl.disk_synced(LAB, 2))
        self.assertIsNone(self.ctl.sync.as_of(LAB, 2))                        # mover.py's plain call too
        self.assertNotIn(2, self.ctl.sync_times(LAB))
        src = open(os.path.join(os.path.dirname(__file__), "..", "..", "placement.py")).read()
        self.assertIn('at = ctl.sync.as_of(lab_id, nid, disks_only=kind == "qemu")', src)
        self.assertIn('keeps = kind in clusterspec.SAVES', src)

    def test_a_member_that_comes_back_after_a_move_cannot_change_the_waiting_copy(self):
        """Review round 4 item 5: the old machine returns, still reporting the device; its last sync must not change the copy
        a Move named (the new machine would then set aside its own newer disk)."""
        self.send()
        self.ctl.placement.set_auto(LAB, [2], {2: "sat9"})                     # Move: placed on the new machine first
        self.ctl.sync.mark_seed(LAB, 2)
        self.set_state("offline")
        self.ctl.release(LAB, 2)
        self.ctl.reports["sat1"] = {"at": self.clock.t, "running": [{"lab": LAB, "node": 2, "state": "running"}]}
        with self.assertRaises(PermissionError):
            self.send(seq="1", kind="inc")
        seed, tags = self.ctl.sync.seed_with_tags(LAB, 2)
        self.assertEqual(seed, ["hda.qcow2"])
        self.assertEqual(set(tags), {"hda.qcow2"})

    def test_a_machine_says_how_old_the_copies_of_its_devices_are(self):
        """Cluster design, section 11: the Machines page names the last sync. The oldest copy counts, one without a copy is
        said, and a machine that runs nothing, or this server's own agent, says nothing."""
        m = self.ctl.store.get("sat1")
        self.ctl.reports["sat1"] = {"at": self.clock.t, "running": []}
        self.assertIsNone(self.ctl.last_copy(m))
        self.ctl.reports["sat1"]["running"] = [{"lab": LAB, "node": 2, "state": "running"}, {"lab": LAB, "node": 7, "state": "running"}]
        kinds = {(LAB, 2): "qemu", (LAB, 7): "qemu", (LAB, 8): "iol"}
        self.ctl._kind = lambda lab, node: kinds.get((lab, node))
        self.assertEqual(self.ctl.last_copy(m), {"at": None, "missing": 2})
        self.ctl.reports["sat1"]["running"] += [{"lab": LAB, "node": 8, "state": "running"},      # copied at its stop: not owed one now
                                                {"lab": LAB, "node": 7, "state": "stopped"}]
        self.assertEqual(self.ctl.last_copy(m), {"at": None, "missing": 2})
        self.send()
        at = self.ctl.sync.as_of(LAB, 2)
        self.assertIsNotNone(at)
        self.assertEqual(self.ctl.last_copy(m), {"at": at, "missing": 1})
        self.assertEqual(next(x for x in self.ctl.view()["members"] if x["id"] == "sat1")["copied"], {"at": at, "missing": 1})
        self.assertIsNone(self.ctl.last_copy(self.ctl.local()))
        m.caps = {**(m.caps or {}), "agent_port": 1}
        self.assertIsNone(self.ctl.last_copy(m))

    def test_the_new_machines_copy_at_its_stop_is_taken_inside_the_seed_window(self):
        """Review round 5 item 1: stopped (or moved on) before its first copy landed, the device is no longer wanted there
        when its last copy arrives; it is still placed there, so the copy is taken and ends the seed."""
        self.send()
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
        self.ctl.sync.mark_seed(LAB, 2)
        self.ctl.request("sat1", LAB, 2, "stop")                               # no longer desired on sat1
        self.assertNotIn("sat1", self.ctl.desired.holders(LAB, 2))
        self.ctl.reports["sat1"] = {"at": self.clock.t, "running": [{"lab": LAB, "node": 2, "state": "stopping"}]}
        self.assertTrue(self.send(gen="g9")["ok"])
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), [])

    def test_a_returning_old_member_cannot_overwrite_the_copy_after_the_seed_ended(self):
        """Review round 6 item 2: the device runs on sat2 (wanted there), its seed spent; sat1 comes back still reporting it
        and sends a full at its stop: refused, sat2's copy stays."""
        self.send()
        self.ctl.store.upsert(cluster.cs.Member(id="sat2", name="spare", addr="100.64.0.3", state="healthy",
                                                caps={"kvm": True, "vpcs": True}, last_seen=self.clock.t))
        self.ctl.desired.put("sat2", self.spec(2)())
        self.ctl.request("sat1", LAB, 2, "stop")
        self.ctl.reports["sat1"] = {"at": self.clock.t, "running": [{"lab": LAB, "node": 2, "state": "running"}]}
        self.assertNotIn("sat1", self.ctl.desired.holders(LAB, 2))
        with self.assertRaises(PermissionError):
            self.send(gen="g-old")
        self.assertTrue(self.send(cn="sat2", gen="g-new")["ok"])              # the machine it runs on: taken

    def test_seed_is_for_the_member_the_device_is_placed_on_only(self):
        self.send()
        self.ctl.sync.mark_seed(LAB, 2)
        with self.assertRaises(PermissionError):
            self.ctl.seed_file("sat1", {"lab": LAB, "node": "9", "disk": "hda.qcow2"})
        with self.assertRaises(PermissionError):
            self.ctl.seed_file("sat1", {"lab": LAB, "node": "2", "disk": "../../etc/passwd"})

    def test_sync_times_and_dropping_the_lab_forgets_the_copies(self):
        self.send()
        self.assertEqual(list(self.ctl.sync_times(LAB)), [2])
        self.ctl.drop_lab(LAB)
        self.assertEqual(self.ctl.sync_times(LAB), {})
        self.assertFalse(self.ctl.disk_synced(LAB, 2))

    def away(self, seconds=700):
        """The lab's file is gone that long: the machines' requests and the orphan look every 30 s go on meanwhile."""
        self.ctl.labs_source = lambda: ["b-lab"]
        for i in range(seconds // 10):
            self.clock.t += 10
            self.ctl.get_desired("sat1")
            if i % 3 == 0:
                self.ctl.sweep_orphans({"b-lab"}, {})

    def stopped_with_a_copy(self):
        self.ctl.labs_source = lambda: [LAB, "b-lab"]
        self._every_disk_at_stop()
        self.assertTrue(self.send()["ok"])
        self.ctl.placement.set(LAB, 2, "sat1")
        self.ctl.request("sat1", LAB, 2, "stop")                               # nothing is desired any more, the copy stays
        self._stop_copy("sat1", "g2")
        self.ctl.get_desired("sat1")
        self.assertTrue(self.ctl.disk_synced(LAB, 2))

    def back(self):
        self.ctl.labs_source = lambda: [LAB, "b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        return self.ctl.get_desired("sat1")

    def test_copies_of_a_stopped_device_go_at_a_delete_and_a_week_after_its_file_went_missing(self):
        self.stopped_with_a_copy()
        self.ctl.lab_deleted(LAB)
        self.assertFalse(self.ctl.disk_synced(LAB, 2))                         # deleted in twinax: at once
        for restart in (False, True):
            with self.subTest(restart=restart):
                self.setUp()
                self.stopped_with_a_copy()
                self.away()
                self.assertTrue(self.ctl.disk_synced(LAB, 2))
                if restart:
                    self.ctl = cluster.Controller(self.tmp.name, now=self.clock)
                self.clock.t += cluster.GONE_KEEP_S - 700
                self.away(60)
                self.assertTrue(self.ctl.disk_synced(LAB, 2))
                self.away(700)
                self.assertFalse(self.ctl.disk_synced(LAB, 2))
                self.assertEqual((self.ctl.placement.pins(LAB), self.ctl.desired.keepers(LAB, 2)), ({}, []))
                self.assertEqual(self.ctl._labs["gone"], {})                   # nothing of it is kept for good

    def test_a_lab_whose_file_was_away_still_knows_where_its_newest_disk_is(self):
        """Second readers 12-15 (machine 2): after ten minutes the server dropped its copies, the pin and the record of the
        machine holding the disk; back, the lab's devices started empty, there or on any other machine."""
        for copy_is_current in (True, False):
            with self.subTest(copy_is_current=copy_is_current):
                self.setUp()
                self._spare()
                self.stopped_with_a_copy()
                if not copy_is_current:                                        # it ran again and was stopped with no copy taken
                    self.clock.t += 60
                    self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
                    self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": [{"lab": LAB, "node": 2, "state": "running"}]})
                    self.clock.t += 60
                    self.ctl.request("sat1", LAB, 2, "stop")
                self.away()
                d = self.ctl.get_desired("sat1")
                self.assertEqual((d["labs"], d.get("labs_away")), (["b-lab"], [LAB]))      # "not deleted": its folder is set aside
                d = self.back()
                self.assertEqual((d.get("labs_away"), d["labs_back"], d["wipe"]), (None, [LAB], []))
                self.assertEqual(self.ctl.placement.pins(LAB), {"2": "sat1"})
                said = self.ctl.seed_elsewhere("sat2", LAB, 2, "qemu")
                if copy_is_current:
                    self.assertIsNone(said)
                    self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), ["hda.qcow2"])      # elsewhere: from the copy, never empty
                else:
                    self.assertIn("newest disk is on evepro", said)

    def test_a_wipe_just_after_the_file_is_back_is_asked_with_the_lab_on_the_list(self):
        """Second reader of 73a296b: the machine was asked to wipe while its list did not name the lab yet (up to 40 s): no folder
        there, so called done, and the set-aside disks came back behind it."""
        for how in ("request", "wipe_everywhere", "reload"):
            with self.subTest(how):
                self.setUp()
                self.stopped_with_a_copy()
                self.away()
                self.ctl.get_desired("sat1")                               # the list has just been read: not due for 10 s
                self.ctl.labs_source = lambda: [LAB, "b-lab"]              # the file is back
                heard, unwant = [], self.ctl.unwant

                def asked(mid, *a, **kw):
                    r = unwant(mid, *a, **kw)
                    d = self.ctl.get_desired(mid)
                    heard.append((LAB in d["labs"], d.get("labs_back"), [w["node"] for w in d["wipe"]]))
                    return r
                with patch.object(self.ctl, "unwant", asked):
                    if how == "request":
                        self.ctl.request("sat1", LAB, 2, "wipe")
                    elif how == "reload":                                  # (it would start without its set-aside disk)
                        self.ctl.request("sat1", LAB, 2, "reload", self.spec(2))
                    else:
                        self.ctl.wipe_everywhere(LAB, 2, only=["sat1"])
                self.assertEqual(heard[0], (True, [LAB], [] if how == "reload" else [2]))

    def test_a_running_device_of_a_lab_whose_file_was_away_keeps_its_disk_through_a_restart(self):
        """The list is written without the lab a few seconds before its devices are taken off: the service restarted just
        then, and the look for orphans had their disks deleted there, and the copies here."""
        self.ctl.labs_source = lambda: [LAB, "b-lab"]
        self.assertTrue(self.send()["ok"])
        self.ctl.get_desired("sat1")
        self.ctl.labs_source = lambda: ["b-lab"]
        for _ in range(100):
            self.clock.t += 10
            self.ctl.get_desired("sat1")
            if self.ctl._labs["list"] == ["b-lab"]:
                break
        self.assertTrue(self.ctl.desired.has("sat1", LAB, 2))                  # that moment
        self.ctl = cluster.Controller(self.tmp.name, now=self.clock)
        with self.assertLogs("cluster", "INFO") as said:
            self.away()
        self.assertFalse([l for l in said.output if "disk wiped" in l])
        self.assertTrue(self.ctl.disk_synced(LAB, 2))
        d = self.ctl.get_desired("sat1")
        self.assertEqual((d["devices"], d["wipe"], d.get("labs_away")), ([], [], [LAB]))

    def test_a_deleted_lab_is_never_said_to_be_away(self):
        """Deleted in twinax: its folders on the machines go at once, as before, and give their room back."""
        self.stopped_with_a_copy()
        self.ctl.labs_source = lambda: ["b-lab"]
        self.ctl.lab_deleted(LAB)
        self.assertNotIn("labs_away", self.ctl.get_desired("sat1"))
        self.away()
        self.assertNotIn("labs_away", self.ctl.get_desired("sat1"))

    def test_a_last_copy_of_a_deleted_lab_that_comes_late_does_not_stay(self):
        """Deleted while its device stops, the lab is named once more by a walk begun before: what comes in meanwhile goes after the
        ten minutes, as before. Only a lab whose file is missing is kept."""
        self.stopped_with_a_copy()
        self.ctl.lab_deleted(LAB)
        self.assertFalse(self.ctl.disk_synced(LAB, 2))
        self.ctl.get_desired("sat1")                                           # that walk
        self.ctl.desired.put("sat1", self.spec(2)())
        self.assertTrue(self.send(gen="g9")["ok"])
        self.away()
        self.assertFalse(self.ctl.disk_synced(LAB, 2))
        self.assertNotIn(LAB, self.ctl._labs["gone"])

    def test_a_machine_that_deleted_the_folder_is_offered_the_copy_at_the_next_start(self):
        """An agent from before this fix deletes the folder of a lab no longer listed: back, the device started empty there
        and its first copy then replaced the good one. Offered with no name and no date: an agent that has files of its own
        keeps them (test_launcher). Also for a device that ran when the file went (its last copy comes after its stop)."""
        for running in (False, True):
            with self.subTest(running=running):
                self.setUp()
                self.stopped_with_a_copy()
                if running:
                    self.ctl.desired.put("sat1", self.spec(2)())
                self.away()
                if running:
                    self.assertFalse(self.ctl.desired.has("sat1", LAB, 2))
                    self._stop_copy("sat1", "g3")
                self.ctl = cluster.Controller(self.tmp.name, now=self.clock)   # the service restarted meanwhile
                self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": []})
                self.ctl.labs_source = lambda: [LAB, "b-lab"]
                self.ctl.request("sat1", LAB, 2, "start", self.spec(2), cancelled=lambda: self.ctl.desired.has("sat1", LAB, 2))
                e = self.ctl.desired.get("sat1")["devices"][0]
                self.assertEqual((e.get("seed"), e.get("seed_of"), e.get("seed_if_older")), (["hda.qcow2"], None, None))
                self.assertTrue(self.ctl.seed_file("sat1", {"lab": LAB, "node": "2", "disk": "hda.qcow2"}))     # and it may fetch it

    def test_a_lab_never_away_is_started_with_no_offer(self):
        self.stopped_with_a_copy()
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2), cancelled=lambda: self.ctl.desired.has("sat1", LAB, 2))
        self.assertNotIn("seed", self.ctl.desired.get("sat1")["devices"][0])

    def test_a_lab_back_for_weeks_is_still_said_to_a_machine_that_was_off(self):
        """That machine set the folder aside, was switched off, and is back long after the lab: its folder must come back."""
        self.stopped_with_a_copy()
        self.away()
        self.back()
        for _ in range(30):
            self.clock.t += 86400
            self.assertEqual(self.ctl.get_desired("sat1").get("labs_back"), [LAB])
        self.assertTrue(self.ctl.disk_synced(LAB, 2))                          # listed: nothing of it is dropped
        self.assertEqual(self.ctl.placement.pins(LAB), {"2": "sat1"})

    def test_only_the_member_that_runs_the_device_may_send(self):
        with self.assertRaises(PermissionError):
            self.send(node="9")
        self.assertFalse(self.ctl.disk_synced(LAB, 9))


class RenamedImage(Cluster):
    def test_a_start_elsewhere_after_the_images_folder_was_renamed_is_given_a_copy_that_names_it(self):
        """Duet V-6: the copy still named the old folder, and the machine that fetched it refused the start: "wipe it"."""
        import shutil, subprocess
        import qcow2
        if not shutil.which("qemu-img"):
            self.skipTest("no qemu-img")
        img = lambda *a: subprocess.run(["qemu-img", *a], check=True, capture_output=True)
        self.ctl.addons = os.path.join(self.tmp.name, "addons")
        old, new, up = (os.path.join(self.ctl.addons, "qemu", n) for n in ("X", "Y", "up"))
        os.makedirs(old)
        img("create", "-q", "-f", "qcow2", old + "/hda.qcow2", "8M")
        spec = lambda image: lambda: {**self.spec(2)(), "image": image}
        self.ctl.request("sat1", LAB, 2, "start", spec("X"))
        self.ctl.request("sat1", LAB, 2, "stop")                               # its first copy comes when it is off the list already
        img("create", "-q", "-u", "-f", "qcow2", "-F", "qcow2", "-b", "/member/images/qemu/X/hda.qcow2.plain", up, "8M")
        self.assertTrue(self.ctl.receive_sync("sat1", {"lab": LAB, "node": "2", "disk": "hda.qcow2", "gen": "g1", "seq": "0", "kind": "full"}, up)["ok"])
        self.ctl.sync.note_from(LAB, 2, "sat2")                                # the copy came from another machine
        os.rename(old, new)
        self.ctl.request("sat1", LAB, 2, "start", spec("Y"))
        self.assertEqual(self.ctl.get_desired("sat1")["devices"][0]["seed"], ["hda.qcow2"])
        served = self.ctl.seed_file("sat1", {"lab": LAB, "node": "2", "disk": "hda.qcow2"})
        self.assertEqual(qcow2.info(served)["backing"], new + "/hda.qcow2")


if __name__ == "__main__":
    unittest.main()


class SyncGate(Cluster):
    """Audit M-01 (12-04): /sync streamed the whole body to disk before asking who sent it. Now who and how much are
    checked first: a refused upload reads no byte and writes no file."""
    def setUp(self):
        super().setUp()
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))

    def post(self, cn, size, node="2"):
        h = object.__new__(cluster._Handler)
        h.ctl, h.close_connection, said = self.ctl, False, []
        h.path = f"/sync?lab={LAB}&node={node}&disk=hda.qcow2&gen=g1&seq=0&kind=full"
        h.headers = {"Content-Length": str(size)}
        class Body:
            def read(self, n): raise AssertionError("the body was read before the sender was checked")
        h.rfile = Body()
        h.connection = type("C", (), {"getpeercert": lambda self: {"subject": ((("commonName", cn),),)} if cn else {}})()
        h._reply = lambda code, body: said.append((code, body))
        h._sync()
        left = [f for f in os.listdir(self.ctl.dir) if f.startswith("upload-")]
        return said[0][0], h.close_connection, left

    def test_no_certificate_is_refused_before_any_byte(self):
        self.assertEqual(self.post(None, 500 << 30), (403, True, []))

    def test_an_unknown_member_is_refused_before_any_byte(self):
        self.assertEqual(self.post("stranger", 1 << 20), (403, True, []))      # never removed here: refused, not "removed" (M-26)

    def test_a_member_that_does_not_run_the_device_is_refused(self):
        self.assertEqual(self.post("sat1", 1 << 20, node="7"), (403, True, []))

    def test_a_body_bigger_than_the_free_space_is_refused(self):
        self.assertEqual(self.post("sat1", 1 << 60), (507, True, []))

    def test_uploads_in_flight_count_against_the_free_space(self):
        """Review of M-01: each upload was checked alone; two 8 GB copies into 12 GB both passed and filled the disk."""
        from unittest.mock import patch
        q = {"lab": LAB, "node": "2"}
        keep = self.ctl.SYNC_FREE_KEEP
        with patch.object(cluster.shutil, "disk_usage", lambda p: type("U", (), {"free": keep + (12 << 30)})()):
            self.ctl.sync_allowed("sat1", q, 8 << 30)
            with self.assertRaises(OSError):
                self.ctl.sync_allowed("sat1", q, 8 << 30)
            self.ctl.sync_done(8 << 30)
            self.ctl.sync_allowed("sat1", q, 8 << 30)              # the first one ended: room again
        self.ctl.sync_done(8 << 30)

    def test_the_running_member_is_taken_and_the_count_released(self):
        """The positive case: the device's member sends a copy; it is read, handed over and the in-flight count goes back."""
        h = object.__new__(cluster._Handler)
        h.ctl, h.close_connection, said = self.ctl, False, []
        h.path = f"/sync?lab={LAB}&node=2&disk=hda.qcow2&gen=g1&seq=0&kind=full"
        h.headers = {"Content-Length": "4"}
        h.rfile = type("B", (), {"read": lambda self, n: b"abcd"[:n]})()
        h.connection = type("C", (), {"getpeercert": lambda self: {"subject": ((("commonName", "sat1"),),)}})()
        h._reply = lambda code, body: said.append((code, body))
        self.ctl.sync.run = lambda cmd: (0, "")
        h._sync()
        self.assertEqual(said[0][0], 200, said)
        self.assertEqual(self.ctl._inflight, 0)
        self.assertFalse([f for f in os.listdir(self.ctl.dir) if f.startswith("upload-")])


class MoveRoute(Cluster):
    """Review 12-03 round 3 item 1, through the route itself (placement.r_move): an IOL device on a dead member, moved
    (a) to a member's agent: started from its saved copy, (b) to this server's other builder, which cannot take data.tar:
    said fresh, never marked, (c) never synced: said fresh."""
    send = Sync.send

    def setUp(self):
        super().setUp()
        self.ctl.sync.run = lambda cmd: (0, "")
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        import placement, types as _t
        from unittest.mock import patch as _patch
        self.ctl.store.upsert(cluster.cs.Member(id="sat2", name="spare", addr="100.64.0.3", state="healthy",
                                                caps={"kvm": True, "vpcs": True, "iol": True}, last_seen=self.clock.t))
        self.core = _t.SimpleNamespace(EXTRA_ROUTES={}, Fail=type("Fail", (Exception,), {}))
        lab = _t.SimpleNamespace(tree=_t.SimpleNamespace(getroot=lambda: {"id": LAB}))
        view = {"nodes": {2: {"id": 2, "name": "R1", "type": "iol", "template": "iol", "image": "x.bin"}}, "networks": {}}
        engine = _t.ModuleType("engine"); engine.get = lambda path: lab
        import autoplace, unl
        for p in (_patch.dict(sys.modules, {"engine": engine, "live": live, "core": live.core}), _patch.object(unl, "view", lambda tree: view),
                  _patch.object(autoplace, "neighbours", lambda v: {}), _patch.object(live, "can_edit", lambda u: None, create=True),
                  _patch.object(live, "lab_file", lambda u: "/x.unl", create=True),
                  _patch.object(live, "announce_placement", lambda *a: None, create=True)):
            p.start(); self.addCleanup(p.stop)
        placement.register(self.core, lambda: self.ctl)
        self.move = lambda member: self.core.EXTRA_ROUTES[("POST", "/lab/placement/move")](
            _t.SimpleNamespace(user={"username": "u", "tenant": 0, "role": "admin"}, body={"node": 2, "member": member}, cookie=None))
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})

    def saved(self):
        self.send(disk="data.tar")
        self.ctl.sync.note_kind(LAB, 2, "iol")

    def test_to_a_members_agent_it_starts_from_its_saved_copy(self):
        self.saved()
        self.set_state("offline")
        r = self.move("sat2")
        self.assertFalse(r["fresh"])
        self.assertIn("It will start from the copy synced at", r["message"])
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), ["data.tar"])

    def test_to_this_server_with_no_agent_that_takes_it_is_refused_and_never_marked(self):
        self.saved()
        self.set_state("offline")
        # "the master" builds nothing itself: the move is refused before anything changes, and the synced copy stays the
        # device's (review of C, items 1 and 6)
        with self.assertRaises(Exception):
            self.move("master")
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), [])     # a refused move marks no copy to start from
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")

    def test_after_a_start_given_up_or_a_stop_the_promised_start_is_not_refused(self):
        """Readers 12-15, K1: this server restarted, the machine is silent, the user gives its Start up (or presses Stop),
        then Move: it answered "will start from the copy synced at ...", and that start was refused for that same machine."""
        for how in ("start given up", "stop"):
            with self.subTest(how):
                self.ctl.desired.put("sat1", self.spec(2)())
                self.ctl.placement.set(LAB, 2, "sat1")
                self.set_state("healthy")
                Sync._every_disk_at_stop(self, caps=cluster.STOP_CAPS)        # an agent that sends everything at a stop
                self.saved()
                self.clock.t += 600
                self.ctl.reports.clear(); self.ctl.ran.clear()
                self.ctl.sleep = lambda s: setattr(self.clock, "t", self.clock.t + s)
                if how == "stop":                                             # it ran there; pressed while the machine is silent
                    self.ctl.report("sat1", {"id": "sat1", "v": 0, "running": [{"lab": LAB, "node": 2, "state": "running"}]})
                    self.ctl.reports.clear()
                    self.set_state("offline")
                    self.assertEqual(self.ctl.request("sat1", LAB, 2, "stop")["state"], "unavailable")
                else:
                    self.assertFalse(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
                self.assertIn("sat1", self.ctl.desired.kept_on(LAB, 2))
                self.set_state("offline")
                self.assertIn("It will start from the copy synced at", self.move("sat2")["message"])
                self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "iol"))
                self.ctl.sync.clear_seed(LAB, 2)

    def away(self, now=False, paths=None):
        """The administrator's "Start them on another machine" (POST /manage/cluster/away), with what it asked to start."""
        import types as _t
        started, recs = [], {2: {"by": "alice"}}
        self.core.need_admin = lambda u: None
        self.core.lab_paths = lambda want=None: {LAB: "/alice/x.unl"} if paths is None else paths
        self.core.tenant_of = lambda lab, node: 3
        engine1 = _t.ModuleType("enginev1"); engine1.WANTED = _t.SimpleNamespace(get=lambda lab: recs)
        with patch.dict(sys.modules, {"enginev1": engine1}), patch.object(live, "start_wanted", lambda *a: started.append(a), create=True):
            r = self.core.EXTRA_ROUTES[("POST", "/manage/cluster/away")](
                _t.SimpleNamespace(user={"username": "root", "role": "admin"}, body={"id": "sat1", "now": now}, cookie=None))
        return r, started

    def test_a_silent_machine_says_what_it_held_and_all_of_it_starts_elsewhere_as_its_owner(self):
        self.saved()
        self.set_state("offline")
        card = next(m for m in self.ctl.view()["members"] if m["id"] == "sat1")
        self.assertEqual([(e["lab"], e["node"]) for e in card["held"]], [(LAB, 2)])
        self.assertTrue(card["may_run"])
        r, started = self.away()                                      # it may still run them there: said first, nothing done
        self.assertTrue(r["needs_now"])
        self.assertEqual(started, [])
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")
        r, started = self.away(now=True)
        self.assertEqual((r["started"], r["fresh"], r["failed"]), (1, [], []))
        self.assertEqual(started, [(LAB, [2], "alice", 3)])
        self.assertEqual(self.ctl.held_by("sat1"), [])
        r, started = self.away(now=True)                              # pressed twice: nothing left to do
        self.assertEqual((r["started"], started), (0, []))

    def test_the_question_is_always_asked_and_says_how_old_the_copies_are(self):
        """The reader of 12-19: after 10.5 minutes of silence one press moved and started everything, unasked, with no word of
        the copies it starts from."""
        self.saved()
        self.set_state("offline")
        self.clock.t += 3600                                          # its devices have stopped there by themselves
        self.assertFalse(next(m for m in self.ctl.view()["members"] if m["id"] == "sat1")["may_run"])
        r, started = self.away()
        self.assertTrue(r["needs_now"])
        self.assertIn("They start from the copies on this server from ", r["message"])
        self.assertNotIn("may still run", r["message"])
        self.assertEqual(started, [])
        with patch.object(self.ctl, "_as_of", lambda lab, node: None), patch.object(self.ctl, "_kind", lambda lab, node: "qemu"):
            self.assertIn("No copy here, so it starts as new: ", self.away()[0]["message"])

    def test_one_device_that_cannot_be_moved_never_strands_the_others(self):
        """The reader of 12-19: a damaged lab file answered 500 after other labs' devices had left the machine, not started;
        a second press said it held none."""
        import types as _t
        self.saved()
        self.set_state("offline")
        real = self.ctl.held_by("sat1")
        bad = {"lab": "0000", "node": 9, "name": "R9"}
        move = live.lab_file
        def lab_file(user):
            if user["lab"] == "/bad.unl":
                raise SyntaxError("no element found")                # what a damaged file gives (ET.ParseError is one)
            return move(user)
        for held in (real + [bad], [bad] + real):
            with self.subTest([h["name"] for h in held]):
                if not self.ctl.held_by("sat1"):                      # the second round: it holds the device again
                    self.ctl.desired.put("sat1", self.spec(2)()); self.ctl.placement.set(LAB, 2, "sat1")
                with patch.object(self.ctl, "held_by", lambda mid: held), patch.object(live, "lab_file", lab_file):
                    r, started = self.away(now=True, paths={LAB: "/alice/x.unl", "0000": "/bad.unl"})
                self.assertEqual((r["started"], [f["name"] for f in r["failed"]]), (1, ["R9"]))
                self.assertEqual(started, [(LAB, [2], "alice", 3)])
                self.assertIn("move it from its lab", r["failed"][0]["why"])     # it may still be pinned to the silent machine

    def test_a_device_whose_lab_is_gone_is_named_and_an_answering_machine_is_refused(self):
        self.set_state("offline")
        r, started = self.away(now=True, paths={})
        self.assertEqual((r["started"], started, len(r["failed"])), (0, [], 1))
        self.assertIn("no longer exists", r["failed"][0]["why"])
        self.set_state("healthy")
        with self.assertRaises(Exception):
            self.away(now=True)
        self.assertEqual(next(m for m in self.ctl.view()["members"] if m["id"] == "sat1")["held"], [])

    def test_a_move_cut_half_way_is_done_by_pressing_it_again(self):
        """K2: the pin was written first; cut before the device left the dead machine, a second Move was refused (the new
        machine answers) and the device stayed on the dead one's list. Cut at each write, the second Move does it all."""
        for where, what in ((self.ctl.desired, "remove"), (self.ctl.desired, "forget_kept"), (self.ctl.placement, "set")):
            with self.subTest(cut=what):
                self.ctl.placement.set(LAB, 2, "sat1")
                self.set_state("healthy")
                self.ctl.desired.put("sat1", self.spec(2)())
                self.saved()
                self.set_state("offline")
                with patch.object(where, what, side_effect=OSError("No space left on device")), self.assertRaises(OSError):
                    self.move("sat2")
                self.assertIn("It will start from the copy synced at", self.move("sat2")["message"])
                self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat2")
                self.assertFalse(self.ctl.desired.has("sat1", LAB, 2))
                self.assertIsNone(self.ctl.seed_elsewhere("sat2", LAB, 2, "iol"))
                self.ctl.sync.clear_seed(LAB, 2)

    def test_never_synced_it_starts_fresh(self):
        self.set_state("offline")
        r = self.move("sat2")
        self.assertTrue(r["fresh"])
        self.assertIn("What it saved stayed on", r["message"])
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), [])


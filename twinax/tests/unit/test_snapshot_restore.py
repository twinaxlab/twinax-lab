"""Snapshot and save-point restores go through the engine's verbs and never touch a disk whose device did not stop
(review of part 5a, item 10: `restore_node` ignored the stop's result, so a Start pressed during a restore had
`qemu-img snapshot -a` run on a running device's disk)."""
import importlib.util, json, os, sys, tempfile, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
LAB = "9858adcd-4628-4df5-a179-9106e3c27500"


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


class Restore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.calls, self.stop_ok, self.start_ok = [], True, True
        core = types.ModuleType("core")
        self.core = core
        core.DATA, core.Fail, core.EXTRA_ROUTES, core.need_lab = self.tmp, Fail, {}, lambda u: u["lab"]
        live = types.ModuleType("live")
        live.agent_dir = lambda lab_id, n: f"{self.tmp}/agent/{lab_id}/{int(n)}"    # this server's agent's folder for the device
        self.member, self.members = None, {}                                     # where devices are placed (None: this server)
        self.held, self.copies, self.kept = {}, {}, {}                           # members holding a device; synced copies here;
        self.stops = {}                                                          # machines that kept a stopped device's files
        live._cluster = lambda: types.SimpleNamespace(                           # (stops: when it stopped on each)
            member_of=lambda lab_id, n: self.members.get(int(n), self.member),
            CTL=types.SimpleNamespace(holders=lambda lab_id, n: self.held.get(int(n), []),
                                      desired=types.SimpleNamespace(keepers=lambda lab_id, n: self.kept.get(int(n), []),
                                                                    kept_on=lambda lab_id, n: dict(self.stops.get(int(n), {}))),
                                      sync=types.SimpleNamespace(as_of=lambda lab_id, n: self.copies.get(int(n)))))
        live.verb_and_wait = lambda lab, verb, nodes, user, **k: (self.calls.append((verb, nodes[0], k.get("here"))),
                                                                  {nodes[0]: ((verb != "stop" or self.stop_ok) and (verb != "start" or self.start_ok), "x")})[1]
        self.p = patch.dict(sys.modules, {"core": core, "live": live, "engine": types.ModuleType("engine")})
        self.p.start()
        spec = importlib.util.spec_from_file_location("snapshots_restore_test", os.path.join(HERE, "..", "..", "snapshots.py"))
        self.s = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.s)
        self.s.run = lambda *cmd, **k: self.calls.append(("run",) + cmd)
        self.s.running_here = lambda lab, tenant: {3}                            # on this server's agent (test_snapshot_agent)
        self.s.holds_snapshot = lambda agent, f, name: "1"                       # stand-in disks (the real reading: test_final_close)
        md = self.s.meta_dir(LAB, 3)
        os.makedirs(md)
        json.dump({"kind": "qemu", "ram": False, "running": True}, open(f"{md}/before.json", "w"))
        d = self.s.node_dir(1, LAB, 3)
        os.makedirs(d)
        open(f"{d}/virtioa.qcow2", "w").close()

    def tearDown(self):
        self.p.stop()

    def test_a_restore_goes_through_the_verbs_and_stops_when_the_device_did_not_stop(self):
        self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "before", "moh")
        self.assertEqual([c[0] for c in self.calls], ["stop", "run", "start"])     # (the thaw is the agent's: test_snapshot_agent)
        self.assertTrue(all(c[2] is True for c in self.calls if c[0] in ("stop", "start")))    # never placed on another machine
        self.calls.clear()
        self.stop_ok = False                                                     # a Start pressed meanwhile took the stop's place
        with self.assertRaises(Fail) as e:
            self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "before", "moh")
        self.assertEqual(e.exception.code, 409)
        self.assertNotIn("run", [c[0] for c in self.calls])                       # no qemu-img on a running device's disk

    def test_a_stopped_device_restored_without_its_memory_is_said(self):
        """Duet B-412: a snapshot with memory put back on a device that was off said "restored", its unsaved config gone."""
        md = self.s.meta_dir(LAB, 3)
        json.dump({"kind": "qemu", "ram": True, "running": True}, open(f"{md}/withram.json", "w"))
        self.s.running_here = lambda lab, tenant: set()
        self.assertIn("restore again while it runs", self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "withram", "moh").get("note", ""))
        self.assertIsNone(self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "before", "moh").get("note"))

    def test_a_device_that_did_not_start_again_after_a_restore_is_said(self):
        """Final review 12-09, C4: every restore branch ignored the start's result: "restored", the device down."""
        self.start_ok = False
        m = self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "before", "moh")
        self.assertTrue(m.get("down"))
        self.start_ok = True
        self.assertFalse(self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "before", "moh").get("down"))

    def test_a_device_on_a_member_is_never_snapshotted_nor_wiped_from_here(self):
        """Audit M-02 (12-04): the master has no folder for a device on a member, so its snapshot was "empty" and the restore
        wiped the member's real device."""
        self.member = "sat1"
        for call in (lambda: self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "before", "moh"),
                     lambda: self.s.take_node(None, LAB, 1, 3, "x", "moh")):
            with self.assertRaises(Fail) as e:
                call()
            self.assertEqual(e.exception.code, 409)
        self.assertFalse([c for c in self.calls if c[0] in ("stop", "wipe", "run")])

    def test_a_container_no_agent_holds_is_empty_and_no_engine_is_asked(self):
        """EVE removal, Part 8: the old platform's Docker is never on a twinax server; its commit is never run."""
        self.s.node_of = lambda lab, nid: {"type": "docker", "name": "c1"}
        with patch.object(self.s.subprocess, "run", side_effect=AssertionError("no engine to ask")):
            self.assertEqual(self.s.take_node(None, LAB, 1, 4, "x", "moh", running=set())["kind"], "empty")

    def test_an_old_snapshot_kept_in_the_old_platforms_docker_is_refused_before_anything(self):
        md = self.s.meta_dir(LAB, 3)
        json.dump({"kind": "docker", "image": "twinax-snap/x:old", "running": True}, open(f"{md}/old.json", "w"))
        with self.assertRaises(Fail) as e:
            self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "old", "moh")
        self.assertIn("not on this server", e.exception.msg)
        self.assertFalse([c for c in self.calls if c[0] in ("stop", "wipe", "start")])

    def test_a_monitor_command_that_never_finishes_is_a_failure(self):
        """Audit M-12 (12-04): `savevm` that timed out was taken as done and the snapshot recorded with its RAM."""
        import contextlib, socket, threading
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
        def console():
            c, _ = srv.accept()
            c.recv(100)                                                          # Ctrl-a c: the monitor's prompt
            c.sendall(b"QEMU monitor\r\n(qemu) ")
            c.recv(100)                                                          # the command: echoed, never finished
            c.sendall(b"savevm x\r\n")
            time.sleep(3); c.close()
        threading.Thread(target=console, daemon=True).start()
        self.core.console_dial = lambda t, n, lab=None: srv.getsockname()[1]
        self.core.console_lock = lambda t, n, lab_id=None: contextlib.nullcontext()
        with self.assertRaises(Fail) as e:
            self.s.monitor(1, 3, "savevm x", timeout=1)
        self.assertEqual(e.exception.code, 504)
        srv.close()

    def test_take_node_fails_when_qemu_did_not_keep_the_snapshot(self):
        """Review of M-12: `savevm` recorded with its RAM although `info snapshots` did not list it."""
        self.s.node_of = lambda lab, nid: {"type": "qemu", "name": "R3"}
        self.s.monitor = lambda tenant, nid, cmd, timeout=600, **k: "" if cmd.startswith("savevm") else "ID TAG VM SIZE\n1 other 10 MiB"
        with self.assertRaises(Fail):
            self.s.take_node(None, LAB, 1, 3, "snap1", "moh", running={3})
        self.assertFalse(os.path.exists(f"{self.s.meta_dir(LAB, 3)}/snap1.json"))

    def lab(self, drop=None):
        import unl
        text = open(os.path.join(HERE, "fixtures", "sample.unl")).read()
        if drop:
            t = unl.load(text)
            for n in t.getroot().iter("node"):
                if n.get("id") == str(drop):
                    t.getroot().find("topology/nodes").remove(n)
            text = unl.dump(t)
        path = os.path.join(self.tmp, "lab.unl")
        open(path, "w").write(text)
        lab = types.SimpleNamespace(tree=unl.load(text), flush=lambda: None, emit=lambda *a, **k: None, _pending=[],
                                    reload_if_changed=lambda: None)
        return lab, path, text

    def test_a_save_point_leaves_a_member_device_out_and_says_it(self):
        """Review of M-02: a device on a member is recorded "elsewhere" and its restore leaves it alone, said in the result."""
        self.members = {3: "sat1"}
        lab, path, _ = self.lab()
        m = self.s.take_point(lab, path, LAB, 1, "/t.yaml", "sp", "moh")
        self.assertEqual((m["nodes"]["3"]["kind"], m["elsewhere"]), ("elsewhere", [3]))
        self.calls.clear()
        said = self.s.restore_point(lab, path, LAB, 1, "/t.yaml", m["id"], "moh")
        self.assertIn("left as they are", said)
        self.assertFalse([c for c in self.calls if len(c) > 1 and c[1] == 3 and c[0] in ("stop", "wipe")])

    def test_a_lab_renamed_since_keeps_its_name_when_an_older_save_point_is_restored(self):
        """Duet B-404: the file kept its new name and Home showed the old one."""
        self.members = {3: "sat1"}
        lab, path, _ = self.lab()
        m = self.s.take_point(lab, path, LAB, 1, "/t.yaml", "sp", "moh")
        new = os.path.join(self.tmp, "renamed.yaml")
        os.rename(path, new)
        self.s.restore_point(lab, new, LAB, 1, "/renamed.yaml", m["id"], "moh")
        import labstore
        self.assertEqual(labstore.read(new).tree.getroot().get("name"), "renamed")

    def test_a_save_point_says_which_devices_came_back_without_their_memory(self):
        """Review 2 of 12-07, item 3: a device whose RAM state could not be loaded was restored from its disks and restarted,
        and the lab-wide restore said only "restored"."""
        lab, path, _ = self.lab()
        last = []
        self.s.monitor = lambda t, n, cmd, timeout=600, **k: (last.append(cmd.split()[1]) or "") if cmd.startswith("savevm") \
            else f"ID TAG VM SIZE\n1 {last[-1]} 10 MiB" if cmd.startswith("info") else ""
        m = self.s.take_point(lab, path, LAB, 1, "/t.yaml", "sp", "moh")
        ids = sorted(int(n) for n in m["nodes"])
        with patch.object(self.s, "restore_node", lambda lab, lab_id, tenant, labname, nid, name, by:
                          {"kind": "qemu", **({"note": "its memory could not be restored"} if nid == ids[0] else {})}):
            said = self.s.restore_point(lab, path, LAB, 1, "/t.yaml", m["id"], "moh")
        self.assertIn(f"node(s) {ids[0]}: their memory could not be restored", said)

    def test_a_stopped_device_whose_disk_a_member_synced_here_is_left_alone(self):
        """Review round 2 item 1: a stop drops a device's automatic placement, so it read as "on this server": with no folder
        here it was "empty", and its restore's wipe forgot the copy its next start would use."""
        self.copies = {2: 1733270000}                                            # node 2: stopped, no folder here, a member's copy
        lab, path, _ = self.lab()
        last = []                                                                # node 3 runs here: its savevm is listed
        self.s.monitor = lambda t, n, cmd, timeout=600, **k: (last.append(cmd.split()[1]) or "") if cmd.startswith("savevm") \
            else f"ID TAG VM SIZE\n1 {last[-1]} 10 MiB" if cmd.startswith("info") else ""
        m = self.s.take_point(lab, path, LAB, 1, "/t.yaml", "sp", "moh")
        self.assertEqual(m["nodes"]["2"]["kind"], "elsewhere")
        self.calls.clear()
        self.s.restore_point(lab, path, LAB, 1, "/t.yaml", m["id"], "moh")
        self.assertFalse([c for c in self.calls if len(c) > 1 and c[1] == 2 and c[0] in ("stop", "wipe")])
        with self.assertRaises(Fail):
            self.s.take_node(None, LAB, 1, 2, "x", "moh", running=set())

    def test_a_stopped_device_whose_files_another_machine_kept_is_left_alone(self):
        """Second pass 12-08, P-6: a VPCS stopped on member B (no placement, no copy on the server: a VPCS is never copied)
        was recorded "empty, held nothing anywhere"; restoring the save point wiped B's real device."""
        self.kept = {2: ["sat1"]}
        lab, path, _ = self.lab()
        last = []
        self.s.monitor = lambda t, n, cmd, timeout=600, **k: (last.append(cmd.split()[1]) or "") if cmd.startswith("savevm") \
            else f"ID TAG VM SIZE\n1 {last[-1]} 10 MiB" if cmd.startswith("info") else ""
        m = self.s.take_point(lab, path, LAB, 1, "/t.yaml", "sp", "moh")
        self.assertEqual(m["nodes"]["2"]["kind"], "elsewhere")
        self.calls.clear()
        self.s.restore_point(lab, path, LAB, 1, "/t.yaml", m["id"], "moh")
        self.assertFalse([c for c in self.calls if len(c) > 1 and c[1] == 2 and c[0] in ("stop", "wipe")])

    def test_the_newest_stop_says_where_the_disk_is_never_the_first_keeper_by_name(self):
        """Audit 12-13, A2-01 (Duet ran it): kept {sat1: older, own: newer} answered sat1; Save as image flattened sat1's
        stale overlay and its switch wiped the server's newest disk."""
        self.s.host_agent = lambda: "own"
        self.kept, self.stops = {2: ["own", "sat1"]}, {2: {"sat1": 1000000.0, "own": 1003600.0}}
        self.assertIsNone(self.s.on_member(LAB, 2, 1, set()))                     # the newest stop was on this server
        self.stops = {2: {"sat1": 1003600.0, "own": 1000000.0, "sat0": 999.0}}
        self.assertEqual(self.s.on_member(LAB, 2, 1, set()), "sat1")

    def test_a_device_a_member_still_holds_is_not_snapshotted_here(self):
        self.held = {3: ["sat1"]}
        with self.assertRaises(Fail) as e:
            self.s.take_node(None, LAB, 1, 3, "x", "moh", running=set())
        self.assertEqual(e.exception.code, 409)

    def test_a_restore_that_would_drop_a_member_device_is_refused_before_anything(self):
        """Review of M-02 item 1: restoring a save point without a device that runs on a member replaced the lab file, and
        the orphan sweep then wiped that device's disk there. Refused first: no before-restore point, the file untouched."""
        import time as _t
        self.members = {3: "sat1"}
        lab, path, text = self.lab()
        _, _, without = self.lab(drop=3)
        pid = "20261204-000000"
        d = f"{self.s.points_dir(LAB)}/{pid}"
        os.makedirs(d)
        open(d + "/lab.yaml", "w").write(without)
        json.dump({"id": pid, "label": "old", "nodes": {"1": {"kind": "empty", "ram": False, "running": False}}},
                  open(d + "/meta.json", "w"))
        open(path, "w").write(text)
        with self.assertRaises(Fail) as e:
            self.s.restore_point(lab, path, LAB, 1, "/t.yaml", pid, "moh")
        self.assertEqual(e.exception.code, 409)
        self.assertIn("3", e.exception.msg)
        self.assertEqual(len(self.s.list_points(LAB)), 1)                    # no before-restore point was taken
        self.assertEqual(open(path).read(), text)

    def test_an_old_empty_record_never_wipes_a_device_that_has_data(self):
        """Audit N-6 (12-04): an "empty" record written before the M-02/M-03 fixes (a member device, a failed docker
        commit) restored by a wipe once the device was on this server."""
        md = self.s.meta_dir(LAB, 3)
        json.dump({"kind": "empty", "ram": False, "running": False}, open(f"{md}/old.json", "w"))     # no "checked" mark
        self.calls.clear()
        with self.assertRaises(Fail) as e:                       # node 3's folder holds virtioa.qcow2 (setUp)
            self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "old", "moh")
        self.assertEqual(e.exception.code, 409)
        self.assertNotIn("wipe", [c[0] for c in self.calls])
        os.remove(f"{self.s.node_dir(1, LAB, 3)}/virtioa.qcow2")  # nothing to lose now: the old record restores
        self.calls.clear()
        self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "old", "moh")
        self.assertIn("wipe", [c[0] for c in self.calls])

    def test_a_save_point_with_an_old_empty_record_leaves_that_device_and_says_so_before_touching_anything(self):
        """Review of N-6 item 2: the 409 fired inside the restore loop, after the lab file was replaced and earlier nodes
        restored, and said "nothing was restored". The node is known first, left as it is, and named in the result."""
        lab, path, _ = self.lab()
        last = []
        self.s.monitor = lambda t, n, cmd, timeout=600, **k: (last.append(cmd.split()[1]) or "") if cmd.startswith("savevm") \
            else f"ID TAG VM SIZE\n1 {last[-1]} 10 MiB" if cmd.startswith("info") else ""
        m = self.s.take_point(lab, path, LAB, 1, "/t.yaml", "sp", "moh")
        json.dump({"kind": "empty", "ram": False, "running": False},                 # as written before 12-04: no "checked"
                  open(f"{self.s.meta_dir(LAB, 3)}/sp-{m['id']}.json", "w"))
        self.calls.clear()
        said = self.s.restore_point(lab, path, LAB, 1, "/t.yaml", m["id"], "moh")
        self.assertIn("node(s) 3 were left as they are", said)
        self.assertFalse([c for c in self.calls if len(c) > 1 and c[1] == 3 and c[0] in ("stop", "wipe")])
        self.assertTrue(os.path.exists(f"{self.s.node_dir(1, LAB, 3)}/virtioa.qcow2"))

    def test_a_save_point_with_an_old_platform_docker_record_restores_the_rest_and_names_it(self):
        """Review of Part 8 step 2, item 1: restore_node refuses a "docker" record (an image of EVE's Docker) with a 409 the
        loop did not catch: the lab file was swapped and the nodes after it never restored. It is known first and named."""
        lab, path, _ = self.lab()
        last = []
        self.s.monitor = lambda t, n, cmd, timeout=600, **k: (last.append(cmd.split()[1]) or "") if cmd.startswith("savevm") \
            else f"ID TAG VM SIZE\n1 {last[-1]} 10 MiB" if cmd.startswith("info") else ""
        m = self.s.take_point(lab, path, LAB, 1, "/t.yaml", "sp", "moh")
        self.assertGreater(len(m["nodes"]), 1, m)
        json.dump({"kind": "docker", "image": "eve-gui-server:latest", "ram": False, "running": False},
                  open(f"{self.s.meta_dir(LAB, 1)}/sp-{m['id']}.json", "w"))           # the first node: the others come after it
        self.calls.clear()
        restored, real = [], self.s.restore_node
        with patch.object(self.s, "restore_node", lambda *a: restored.append(a[4]) or real(*a)):
            said = self.s.restore_point(lab, path, LAB, 1, "/t.yaml", m["id"], "moh")
        self.assertTrue(said.startswith("restored save point"), said)
        self.assertIn("node(s) 1 were left as they are: this save point kept them as images of the old platform's Docker", said)
        self.assertEqual(restored, [2, 3])                                                 # the rest restored
        self.assertFalse([c for c in self.calls if len(c) > 1 and c[1] == 1 and c[0] in ("stop", "wipe")])

    def test_an_old_empty_record_of_a_node_deleted_since_is_judged_by_the_save_points_lab(self):
        """Review round 2, item 1: the pre-check asked the current lab for the node's type: a node deleted since the save
        point made the whole restore fail with "no node 3"."""
        lab, path, _ = self.lab()
        last = []
        self.s.monitor = lambda t, n, cmd, timeout=600, **k: (last.append(cmd.split()[1]) or "") if cmd.startswith("savevm") \
            else f"ID TAG VM SIZE\n1 {last[-1]} 10 MiB" if cmd.startswith("info") else ""
        m = self.s.take_point(lab, path, LAB, 1, "/t.yaml", "sp", "moh")
        json.dump({"kind": "empty", "ram": False, "running": False}, open(f"{self.s.meta_dir(LAB, 3)}/sp-{m['id']}.json", "w"))
        gone, _, _ = self.lab(drop=3)                                                 # node 3 deleted since
        self.calls.clear()
        said = self.s.restore_point(gone, path, LAB, 1, "/t.yaml", m["id"], "moh")
        self.assertIn("node(s) 3 were left as they are", said)

    def take_sp(self):
        lab, path, _ = self.lab()
        last = []
        self.s.monitor = lambda t, n, cmd, timeout=600, **k: (last.append(cmd.split()[1]) or "") if cmd.startswith("savevm") \
            else f"ID TAG VM SIZE\n1 {last[-1]} 10 MiB" if cmd.startswith("info") else ""
        return lab, path, self.s.take_point(lab, path, LAB, 1, "/t.yaml", "sp", "moh")

    def test_a_save_point_names_a_qemu_device_whose_disks_went_with_its_delete_and_never_starts_it(self):
        """Final review 12-09, Opus 1: the deleted device's overlay (which holds the save point's internal snapshot) is
        wiped everywhere, and the restore ran nothing, started it blank and said "restored"."""
        lab, path, m = self.take_sp()
        import shutil
        shutil.rmtree(self.s.node_dir(1, LAB, 3))                                   # M122: its disks wiped with the delete
        self.calls.clear()
        said = self.s.restore_point(lab, path, LAB, 1, "/t.yaml", m["id"], "moh")
        self.assertIn("(node 3) deleted since this save point: back in the lab with its cables and settings, as a new device", said)
        self.assertFalse([c for c in self.calls if len(c) > 1 and c[1] == 3 and c[0] in ("stop", "start", "wipe", "run")])

    def test_a_disk_that_does_not_list_the_snapshot_is_never_restored_nor_started(self):
        with patch.object(self.s, "holds_snapshot", lambda agent, f, name: False), self.assertRaises(self.s.Gone):
            self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "before", "moh")
        self.assertEqual([c[0] for c in self.calls], [])
        self.calls.clear()
        with patch.object(self.s, "holds_snapshot", lambda agent, f, name: None), self.assertRaisesRegex(self.s.Fail, "could not be read"):
            self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "before", "moh")
        self.assertEqual(self.calls, [])                                             # not stopped for a restore that cannot be

    def test_a_number_that_cannot_be_looked_up_stops_nothing(self):
        """Duet V-31: the device was stopped, then "Could not apply snapshot 'no-such'"."""
        with open(self.s.meta_dir(LAB, 3) + "/before.json") as f:
            meta = f.read()
        with open(self.s.meta_dir(LAB, 3) + "/1.json", "w") as f:
            f.write(meta.replace('"before"', '"1"'))
        with patch.object(self.s, "holds_snapshot", lambda agent, f, name: None), self.assertRaisesRegex(self.s.Fail, "it was left as it is"):
            self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "1", "moh")
        self.assertEqual(self.calls, [])

    def test_a_running_device_whose_disk_cannot_be_listed_gets_its_memory_back_or_is_left_running(self):
        """QEMU knows its own disks: refused before it was asked, a restore that would have worked did not happen."""
        p = self.s.meta_dir(LAB, 3) + "/before.json"
        with open(p) as f:
            meta = json.load(f)
        with open(p, "w") as f:
            json.dump({**meta, "ram": True, "running": True}, f)
        said = []
        def refuses(cmd, timeout=600):
            raise self.s.Fail(409, "no such snapshot")
        with patch.object(self.s, "running_here", lambda lab, tenant: {3}), patch.object(self.s, "holds_snapshot", lambda agent, f, name: None):
            with patch.object(self.s, "monitor_of", lambda *a: lambda cmd, timeout=600: said.append(cmd) or ""):
                self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "before", "moh")
            self.assertEqual(said, ["loadvm before"])
            with patch.object(self.s, "monitor_of", lambda *a: refuses), self.assertRaisesRegex(self.s.Fail, "was not restored"):
                self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "before", "moh")
        self.assertFalse([c for c in self.calls if c[0] in ("stop", "start", "run")])

    def test_one_disk_without_the_snapshot_and_none_is_put_back(self):
        """Duet B-413: a disk added since the snapshot; the first one went back, the second stayed as it was."""
        with open(self.s.node_dir(1, LAB, 3) + "/virtiob.qcow2", "wb") as f:
            f.write(b"QFI\xfb")
        with patch.object(self.s, "holds_snapshot", lambda agent, f, name: not f.endswith("virtiob.qcow2")), self.assertRaises(self.s.Fail) as e:
            self.s.restore_node(None, LAB, 1, "/t.yaml", 3, "before", "moh")
        self.assertIn("virtiob.qcow2", str(e.exception)); self.assertEqual(self.calls, [])

    def test_a_deleted_devices_records_are_set_aside_and_its_save_points_name_it(self):
        """Final review 12-09, Opus 2: the records stayed under the number, so a new device given it listed the old one's
        snapshots and restored its NVRAM or layer into itself."""
        lab, path, m = self.take_sp()
        self.assertTrue(self.s.set_aside(LAB, 3))
        self.assertEqual(self.s.list_node(LAB, 3), [])                              # a new device numbered 3 lists nothing
        self.assertTrue(os.listdir(f"{self.s.ROOT}/{LAB}/deleted"))                 # kept, never destroyed
        self.assertFalse(self.s.set_aside(LAB, 3))
        self.calls.clear()
        said = self.s.restore_point(lab, path, LAB, 1, "/t.yaml", m["id"], "moh")
        self.assertIn("(node 3) deleted since this save point: back in the lab with its cables and settings, as a new device", said)
        self.assertFalse([c for c in self.calls if len(c) > 1 and c[1] == 3 and c[0] in ("stop", "start", "wipe", "run")])

    def test_a_record_of_another_type_is_never_restored_into_the_device(self):
        md = self.s.meta_dir(LAB, 3)
        json.dump({"kind": "files", "type": "iol", "ram": False, "running": False}, open(f"{md}/old.json", "w"))
        self.s.node_of = lambda lab, nid: {"type": "qemu", "name": "R3"}
        with self.assertRaises(self.s.Gone):
            self.s.restore_node(object(), LAB, 1, "/t.yaml", 3, "old", "moh")
        self.assertEqual(self.calls, [])

    def test_a_new_empty_record_is_marked_checked(self):
        self.s.node_of = lambda lab, nid: {"type": "vpcs", "name": "PC9"}
        self.assertTrue(self.s.take_node(None, LAB, 1, 9, "fresh", "moh", running=set())["checked"])


if __name__ == "__main__":
    unittest.main()

"""Snapshots of devices this server's own agent builds (EVE removal, lane L5: the master is just a node). The same
snapshot as for a device of EVE's builder, taken from the agent's folder for the device: the QEMU monitor through the
device's QMP socket, qemu-img on its disks there, its state files, a container's own layer."""
import importlib.util, json, os, socket, sys, tarfile, tempfile, threading, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
HOST = "m-host"


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


class Qmp:
    """A QEMU's QMP socket: one client at a time, the greeting, then an answer to each command."""
    def __init__(self, path, answers=None):
        self.cmds, self.answers = [], answers or (lambda cmd: "")
        self.bitmaps = {}                                # node -> named dirty bitmaps (the agent's disk sync keeps one)
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(4)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            with c, c.makefile("rwb", buffering=0) as f:
                f.write(b'{"QMP": {"version": {}, "capabilities": []}}\n')
                for line in f:
                    d = json.loads(line)
                    if d["execute"] == "qmp_capabilities":
                        f.write(b'{"return": {}}\n')
                        continue
                    if d["execute"] == "query-named-block-nodes":       # a format node and its file node, as QEMU lists them
                        nodes = [{"node-name": n, "dirty-bitmaps": [{"name": b, "count": 0} for b in bs]} for n, bs in self.bitmaps.items()]
                        f.write(json.dumps({"return": nodes + [{"node-name": n + "-file"} for n in self.bitmaps]}).encode() + b"\n")
                        continue
                    if d["execute"] == "block-dirty-bitmap-remove":
                        self.bitmaps[d["arguments"]["node"]].discard(d["arguments"]["name"])
                        f.write(b'{"return": {}}\n')
                        continue
                    cmd = d["arguments"]["command-line"]
                    self.cmds.append(cmd)
                    if cmd.startswith("loadvm") and any(self.bitmaps.values()):     # QEMU's own refusal
                        f.write(b'{"return": "Error: Could not load snapshot on twinaxd0: Device has active dirty bitmaps\\r\\n"}\n')
                        continue
                    f.write(b'{"event": "STOP", "timestamp": {}}\n')              # events come in between: never taken for the answer
                    got = self.answers(cmd)
                    f.write(json.dumps({"error": {"class": "GenericError", "desc": got[1]}} if isinstance(got, tuple) else {"return": got}).encode() + b"\n")

    def close(self):
        self.srv.close()


class AgentDevices(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.calls, self.forgot, self.remote, self.members, self.held, self.owed = [], [], set(), {}, {}, set()
        core = types.ModuleType("core")
        core.DATA, core.Fail, core.EXTRA_ROUTES, core.need_lab = self.tmp, Fail, {}, lambda u: u["lab"]
        live = types.ModuleType("live")
        live.remote_running = lambda lab, **k: set(self.remote)
        live.need_known = lambda lab: None                   # what runs is known (its unknown case: test_full_review_d)
        live.agent_dir = lambda lab_id, n: os.path.join(self.tmp, "agent", "labs", lab_id, str(int(n)))
        live.agent_holds = lambda lab_id, n: os.path.isdir(live.agent_dir(lab_id, n)) and bool(os.listdir(live.agent_dir(lab_id, n)))
        store = types.SimpleNamespace(all=lambda: [{"id": "sat1", "caps": {"kvm": True}}, {"id": HOST, "caps": {"kvm": True, "agent_port": 8492}}])
        ctl = types.SimpleNamespace(store=store, holders=lambda lab_id, n: self.held.get(int(n), []),
                                    sync=types.SimpleNamespace(as_of=lambda lab_id, n: None, forget=lambda lab_id, n: (self.forgot.append(int(n)), self.calls.append(("forget", int(n))))),
                                    set_frozen=lambda mid, lab_id, n, on: self.calls.append(("freeze" if on else "unfreeze", mid, n)), _name_of=lambda m: "member-mac",
                                    owes_wipe=lambda mid, lab_id, n: (mid, n) in self.owed)
        live._cluster = lambda: types.SimpleNamespace(member_of=lambda lab_id, n: self.members.get(int(n)), CTL=ctl)
        live.verb_and_wait = lambda lab, verb, nodes, user, **k: (self.calls.append((verb, nodes[0])), {nodes[0]: (True, "x")})[1]
        self.live = live
        self.p = patch.dict(sys.modules, {"core": core, "live": live, "engine": types.ModuleType("engine")})
        self.p.start()
        self.addCleanup(self.p.stop)
        spec = importlib.util.spec_from_file_location("snapshots_agent_test", os.path.join(HERE, "..", "..", "snapshots.py"))
        self.s = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.s)
        self.s.holds_snapshot = lambda agent, f, name: "1"          # stand-in disks (the real reading: test_final_close)
        self.s.run = lambda *cmd, **k: self.calls.append(("run",) + cmd)
        self.s.frozen_now = lambda lab_id, n: True          # the kernel's word that a frozen device holds still
        self.nodes = {}
        self.s.node_of = lambda lab, nid: self.nodes[int(nid)]
        self.lab = types.SimpleNamespace(tree=types.SimpleNamespace(getroot=lambda: types.SimpleNamespace(get=lambda k: LAB)))

    def device(self, n, typ, files=(), on_host=True, running=False):
        self.nodes[n] = {"name": f"n{n}", "type": typ, "image": "x"}
        d = self.live.agent_dir(LAB, n)
        os.makedirs(d, exist_ok=True)
        for f in files:
            os.makedirs(os.path.dirname(os.path.join(d, f)), exist_ok=True)
            with open(os.path.join(d, f), "w") as fh:
                fh.write(f"{f} of {n}")
        if running:
            self.members[n] = HOST if on_host else "sat1"
            self.remote.add(n)
        return d

    def test_where_a_devices_files_are(self):
        self.assertEqual(self.s.host_agent(), HOST)
        d = self.device(2, "qemu", ["virtioa.qcow2"])
        self.assertEqual(self.s.node_dir(1, LAB, 2), d)                           # the agent's folder: it keeps what the device saved
        self.assertEqual(self.s.node_dir(1, LAB, 9), self.live.agent_dir(LAB, 9))      # second pass P-7: the agent's, the only builder
        self.members[9] = HOST                                                    # placed on this server's agent (it starts now)
        self.assertEqual(self.s.node_dir(1, LAB, 9), self.live.agent_dir(LAB, 9))
        self.device(3, "qemu", running=True)
        self.device(4, "qemu", on_host=False, running=True)
        self.assertEqual(self.s.running_here(self.lab, 1), {3})                   # this server's agent's, never another machine's
        self.assertIsNone(self.s.on_member(LAB, 3, 1, {3}))
        self.assertEqual(self.s.on_member(LAB, 4, 1, set()), "sat1")
        with self.assertRaises(Fail) as e:                                        # a device on another machine stays out, as before
            self.s.take_node(self.lab, LAB, 1, 4, "x", "moh")
        self.assertEqual(e.exception.code, 409)

    def test_a_running_qemu_device_is_saved_and_put_back_with_its_ram_through_its_qmp_socket(self):
        d = self.device(3, "qemu", ["virtioa.qcow2"], running=True)
        q = Qmp(os.path.join(d, "qmp.sock"), lambda cmd: "List of snapshots present on all disks:\nID TAG VM SIZE DATE VM CLOCK ICOUNT\n"
                                                         "--  before  210 MiB 2026-12-05 10:00:00 00:01:02.3\n" if cmd == "info snapshots" else "")
        self.addCleanup(q.close)
        meta = self.s.take_node(self.lab, LAB, 1, 3, "before", "moh")
        self.assertEqual((meta["kind"], meta["ram"], meta["running"], meta["size_mb"]), ("qemu", True, True, 210))
        self.assertEqual(q.cmds, ["savevm before", "info snapshots"])
        self.assertIn(("unfreeze", HOST, 3), self.calls)                          # a frozen device runs on first
        self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 3, "before", "moh")
        self.assertEqual(q.cmds[-1], "loadvm before")
        self.assertEqual(self.forgot, [3])                                        # the cluster's copy of its disk is of the state before: never a Move's start
        self.assertFalse([c for c in self.calls if c[0] in ("stop", "start", "run")])
        self.s.delete_node_snap(LAB, 1, 3, "before", self.lab)
        self.assertEqual(q.cmds[-1], "delvm before")
        self.assertFalse(os.path.exists(f"{self.s.meta_dir(LAB, 3)}/before.json"))

    def test_a_restore_while_the_disk_sync_tracks_changes_drops_its_bitmap_first(self):
        """The agent's disk sync keeps a dirty bitmap (twinax-sync) on every disk of a running QEMU, and QEMU loads no
        snapshot while one exists: every restore of a running device of an agent failed (lane proof 12-06)."""
        d = self.device(3, "qemu", ["virtioa.qcow2"], running=True)
        q = Qmp(os.path.join(d, "qmp.sock"), lambda cmd: "")
        self.addCleanup(q.close)
        q.bitmaps = {"twinaxd0": {"twinax-sync"}, "twinaxd1": {"twinax-sync"}}
        os.makedirs(self.s.meta_dir(LAB, 3), exist_ok=True)
        with open(f"{self.s.meta_dir(LAB, 3)}/before.json", "w") as f:
            json.dump({"kind": "qemu", "ram": True, "running": True}, f)
        self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 3, "before", "moh")
        self.assertEqual(q.cmds, ["loadvm before"])
        self.assertEqual(q.bitmaps, {"twinaxd0": set(), "twinaxd1": set()})
        self.assertEqual(self.forgot, [3])                                        # the sync starts again with a whole copy

    def test_a_ram_snapshot_the_running_device_cannot_load_restores_its_disks_and_restarts_it(self):
        """Review 12-07: a snapshot with RAM taken before the device's hardware changed (its cards' ROM size) was refused
        by QEMU and nothing was restored: its disks are put back, it boots again, and the result says so."""
        d = self.device(3, "qemu", ["virtioa.qcow2"], running=True)
        q = Qmp(os.path.join(d, "qmp.sock"), lambda cmd: "Error: Size mismatch: 0000:00:03.0/virtio-net-pci.rom: 0x80000 != 0x100000" if cmd.startswith("loadvm") else "")
        self.addCleanup(q.close)
        os.makedirs(self.s.meta_dir(LAB, 3), exist_ok=True)
        with open(f"{self.s.meta_dir(LAB, 3)}/before.json", "w") as f:
            json.dump({"kind": "qemu", "ram": True, "running": True}, f)
        meta = self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 3, "before", "moh")
        self.assertIn("memory could not be restored", meta["note"])
        did = [c for c in self.calls if c[0] in ("stop", "start", "run", "forget")]
        # the master's copy is forgotten while it is stopped: after the start, the agent's new copy went too and the next
        # stop failed (lanes 12-09, l6d_6)
        self.assertEqual([c[0] for c in did], ["stop", "run", "forget", "start"])
        self.assertEqual(did[1][2:], ("snapshot", "-a", "before", f"{d}/virtioa.qcow2"))

    def test_qemu_saying_no_is_a_failure_and_a_disk_busy_with_its_copy_is_asked_again(self):
        d = self.device(3, "qemu", ["virtioa.qcow2"], running=True)
        said = iter(["Error: Node 'twinaxd0' is busy: block device is in use by block job: backup", "", "nothing listed", ""])
        q = Qmp(os.path.join(d, "qmp.sock"), lambda cmd: next(said))
        self.addCleanup(q.close)
        with patch.object(self.s.time, "sleep", lambda s: None), self.assertRaises(Fail) as e:
            self.s.take_node(self.lab, LAB, 1, 3, "before", "moh")
        self.assertEqual(q.cmds, ["savevm before", "savevm before", "info snapshots", "delvm before"])     # asked again once the copy let go; what it left is taken back
        self.assertIn("did not keep the snapshot", e.exception.msg)                # recorded only when QEMU lists it
        self.assertFalse(os.path.exists(f"{self.s.meta_dir(LAB, 3)}/before.json"))
        q.answers = lambda cmd: ("x", "State blocked by non-migratable CPU device (invtsc flag)")
        with self.assertRaises(Fail) as e:
            self.s.take_node(self.lab, LAB, 1, 3, "before", "moh")
        self.assertIn("invtsc", e.exception.msg)
        os.remove(os.path.join(d, "qmp.sock"))
        with self.assertRaises(Fail) as e:                                        # no QEMU behind the socket: said, never taken as done
            self.s.take_node(self.lab, LAB, 1, 3, "before", "moh")
        self.assertEqual(e.exception.code, 502)

    def test_a_disk_copy_that_takes_long_is_waited_for(self):
        """12-25, live: on a busy server a disk copy held its socket past 30 s and the whole save point failed."""
        d = self.device(3, "qemu", ["virtioa.qcow2"], running=True)
        q = Qmp(os.path.join(d, "qmp.sock"), lambda cmd: "ID TAG VM SIZE\n1 before 10 MiB" if cmd == "info snapshots" else "")
        copy = Qmp(os.path.join(d, "copy-qmp.sock"))
        self.addCleanup(q.close); self.addCleanup(copy.close)
        held = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        held.connect(os.path.join(d, "copy-qmp.sock")); held.recv(4096)            # the copy under way
        threading.Timer(1.0, held.close).start()
        with patch.object(self.s, "QMP_WAIT_S", 0.3):
            self.assertTrue(self.s.take_node(self.lab, LAB, 1, 3, "before", "moh")["ram"])

    def test_a_snapshot_that_fails_takes_back_what_it_wrote(self):
        """Review 12-26: the device a save point failed on kept what it had written, listed nowhere."""
        left = lambda n: os.listdir(self.s.meta_dir(LAB, n))
        d = self.device(3, "qemu", ["virtioa.qcow2"], running=True)
        q = Qmp(os.path.join(d, "qmp.sock"), lambda cmd: ("x", "too slow") if cmd == "info snapshots" else "")
        self.addCleanup(q.close)
        with self.assertRaises(Fail) as e:
            self.s.take_node(self.lab, LAB, 1, 3, "sp-1", "moh")
        self.assertIn("too slow", e.exception.msg)
        self.assertEqual((q.cmds, left(3)), (["savevm sp-1", "info snapshots", "delvm sp-1"], []))
        q.cmds.clear()
        with patch.object(self.s, "qmp_monitor", side_effect=self.s.CopyBusy(409, "a disk copy did not end")) as m, self.assertRaises(Fail):
            self.s.take_node(self.lab, LAB, 1, 3, "sp-2", "moh")
        self.assertEqual(m.call_count, 1)                                          # never sent: the same copy is not waited for twice
        self.device(5, "qemu", ["virtioa.qcow2", "virtiob.qcow2"])
        ran = []
        def run(*cmd, **k):
            if cmd[-1].endswith("virtiob.qcow2"):
                raise Fail(500, "disk full")
        with patch.object(self.s, "run", run), patch.object(self.s.subprocess, "run", lambda cmd, **k: ran.append(cmd[-4:])), self.assertRaises(Fail):
            self.s.take_node(self.lab, LAB, 1, 5, "sp-1", "moh")
        self.assertEqual([(c[1], os.path.basename(c[3])) for c in ran[-2:]], [("-d", "virtioa.qcow2"), ("-d", "virtiob.qcow2")])
        self.device(6, "docker", ["upper/etc/x"])
        def tar(*a):
            open(a[2], "w").close()
            raise Fail(500, "disk full")
        with patch.object(self.s, "_tar", tar), self.assertRaises(Fail):
            self.s.take_node(self.lab, LAB, 1, 6, "sp-1", "moh")
        self.assertEqual(left(6), [])
        self.device(7, "iol", ["nvram_00007"])
        with patch.object(self.s.shutil, "copy2", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.s.take_node(self.lab, LAB, 1, 7, "sp-1", "moh")
        self.assertEqual(left(7), [])
        self.s.take_node(self.lab, LAB, 1, 7, "sp-1", "moh")                       # a re-take that fails keeps the one before
        with patch.object(self.s.json, "dump", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.s.take_node(self.lab, LAB, 1, 7, "sp-1", "moh")
        self.assertEqual(sorted(left(7)), ["sp-1.files", "sp-1.json"])

    def test_a_failed_snapshot_that_could_not_be_taken_back_is_listed_to_delete(self):
        """Review 12-26: when the clean-up failed too, only the server's log knew of the memory left on the disk."""
        d = self.device(3, "qemu", ["virtioa.qcow2"], running=True)
        slow = [True]
        q = Qmp(os.path.join(d, "qmp.sock"), lambda cmd: ("x", "too slow") if slow[0] and not cmd.startswith("savevm") else "")
        self.addCleanup(q.close)
        with self.assertRaises(Fail) as e:
            self.s.take_node(self.lab, LAB, 1, 3, "sp-1", "moh")
        self.assertIn("device 3 may still hold sp-1", e.exception.msg)
        self.assertIn("too slow", e.exception.msg)                                 # its cause first
        self.assertEqual([(m["name"], m["incomplete"]) for m in self.s.list_node(LAB, 3)], [("sp-1", True)])
        with self.assertRaises(Fail) as e:
            self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 3, "sp-1", "moh")
        self.assertIn("never finished", e.exception.msg)
        slow[0] = False
        self.calls.clear()
        self.s.delete_node_snap(LAB, 1, 3, "sp-1", self.lab)
        self.assertIn(("unfreeze", HOST, 3), self.calls)                           # a frozen device does not answer
        self.assertEqual((q.cmds[-1], self.s.list_node(LAB, 3)), ("delvm sp-1", []))

    def test_a_save_points_snapshot_is_not_deleted_while_it_is_being_taken(self):
        gone = []
        self.live.can_edit = lambda u: None
        c = types.SimpleNamespace(user={}, body={"node": 3, "name": "sp-1"})
        with patch.object(self.s, "lab_ctx", lambda c: ("", self.lab, LAB, 1, "/t.yaml")), patch.object(self.s, "delete_node_snap", lambda *a: gone.append(a[3])):
            with patch.object(self.s.JOBS, "state", lambda k: {"running": True, "label": "save point x"}):
                with self.assertRaises(Fail) as e:
                    self.s.r_node_delete(c)
                self.assertIn("save point x is still running", e.exception.msg)
                self.s.r_node_delete(types.SimpleNamespace(user={}, body={"node": 3, "name": "mine"}))
            self.s.r_node_delete(c)                                                # none under way: one a cut save point left goes
        self.assertEqual(gone, ["mine", "sp-1"])

    def test_a_state_that_could_not_be_deleted_keeps_its_record_and_is_said(self):
        """Review 12-26: `delvm` failed on a busy server, the record went anyway: memory left on the disk, listed nowhere."""
        d = self.device(3, "qemu", ["virtioa.qcow2"], running=True)
        held = [True]
        def says(cmd):
            if cmd.startswith("delvm") and held[0]:
                return ("x", "timed out")
            return "ID TAG VM SIZE\n1 sp-9 10 MiB" if cmd == "info snapshots" and held[0] else ""
        q = Qmp(os.path.join(d, "qmp.sock"), says)
        self.addCleanup(q.close)
        self.s.take_node(self.lab, LAB, 1, 3, "sp-9", "moh")
        p = f"{self.s.points_dir(LAB)}/9"
        os.makedirs(p)
        with open(p + "/meta.json", "w") as f:
            json.dump({"nodes": {"3": {}, "4": {}}}, f)                            # 4: on another machine, it has none
        with self.assertRaises(Fail) as e:
            self.s.delete_point(self.lab, LAB, 1, "9")
        self.assertIn("device(s) 3 still hold", e.exception.msg)
        self.assertEqual((os.path.exists(p), [m["name"] for m in self.s.list_node(LAB, 3)]), (False, ["sp-9"]))
        held[0] = False                                                            # and it can be deleted again
        self.s.delete_node_snap(LAB, 1, 3, "sp-9", self.lab)
        self.assertEqual(self.s.list_node(LAB, 3), [])

    def test_a_save_point_that_fails_leaves_nothing_of_itself(self):
        """12-25, live: a save point cut at device 13 of 16 kept the memory of the first ones on their disks, listed nowhere."""
        d = self.device(3, "qemu", ["virtioa.qcow2"], running=True)
        self.device(4, "iol", ["nvram_00004"])
        path = os.path.join(self.tmp, "lab.yaml")
        open(path, "w").close()
        q = Qmp(os.path.join(d, "qmp.sock"), lambda cmd: f"ID TAG VM SIZE\n1 {q.cmds[0].split()[1]} 10 MiB" if cmd == "info snapshots" else "")
        self.addCleanup(q.close)
        self.lab.flush, self.lab.emit = lambda: None, lambda *a, **k: None
        real = self.s.take_node
        def cut(lab, lab_id, tenant, nid, *a):
            if nid == 4:
                raise Fail(409, "a disk copy did not end")
            return real(lab, lab_id, tenant, nid, *a)
        with patch.object(self.s.unl, "view", lambda tree: {"nodes": {3: {}, 4: {}}}), patch.object(self.s, "take_node", cut), self.assertRaises(Fail) as e:
            self.s.take_point(self.lab, path, LAB, 1, "/t.yaml", "sp", "moh")
        self.assertEqual(e.exception.msg, "a disk copy did not end")               # its cause, not the clean-up's
        self.assertEqual([c.split()[0] for c in q.cmds], ["savevm", "info", "delvm"])
        self.assertEqual((os.listdir(self.s.points_dir(LAB)), self.s.list_node(LAB, 3)), ([], []))

    def test_a_stopped_uefi_device_is_saved_with_its_variable_store(self):
        """Second pass P-17: the device's own UEFI variable store (qcow2 now) goes with its disks; a raw one (from
        before, or where it could not be converted) cannot hold a snapshot and is left as it is."""
        d = self.device(2, "qemu", ["virtioa.qcow2"])
        with open(f"{d}/uefi-vars.fd", "wb") as f:
            f.write(b"QFI\xfb" + b"\0" * 60)
        self.s.take_node(self.lab, LAB, 1, 2, "s1", "moh")
        self.assertEqual([c[2:] for c in self.calls if c[0] == "run"],
                         [("snapshot", "-c", "s1", f"{d}/virtioa.qcow2"), ("snapshot", "-c", "s1", f"{d}/uefi-vars.fd")])
        self.calls.clear()
        with open(f"{d}/uefi-vars.fd", "wb") as f:
            f.write(b"\0" * 64)
        self.s.take_node(self.lab, LAB, 1, 2, "s2", "moh")
        self.assertEqual([c[2:] for c in self.calls if c[0] == "run"], [("snapshot", "-c", "s2", f"{d}/virtioa.qcow2")])

    def test_a_stopped_qemu_device_is_saved_in_its_disks_in_the_agents_folder(self):
        d = self.device(2, "qemu", ["virtioa.qcow2", "day0.img", "wrapper.txt"])
        meta = self.s.take_node(self.lab, LAB, 1, 2, "s1", "moh")
        self.assertEqual((meta["kind"], meta["ram"], meta["running"]), ("qemu", False, False))
        self.assertEqual([c[2:] for c in self.calls if c[0] == "run"], [("snapshot", "-c", "s1", f"{d}/virtioa.qcow2")])
        self.assertEqual(os.path.basename([c for c in self.calls if c[0] == "run"][0][1]), "qemu-img")
        self.calls.clear()
        self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 2, "s1", "moh")
        self.assertEqual([c[2:] for c in self.calls if c[0] == "run"], [("snapshot", "-a", "s1", f"{d}/virtioa.qcow2")])
        self.assertEqual((self.forgot, [c for c in self.calls if c[0] in ("stop", "start")]), ([2], []))     # it was stopped: it stays stopped

    def test_an_iol_devices_saved_files_come_from_and_go_back_to_the_agents_folder(self):
        d = self.device(5, "iol", ["nvram_00005", "vlan.dat-00005", "NETMAP", "wrapper.txt"])
        socket.socket(socket.AF_UNIX).bind(os.path.join(d, "console.sock"))        # never copied: not a file of the device
        meta = self.s.take_node(self.lab, LAB, 1, 5, "s1", "moh")
        self.assertEqual(meta["kind"], "files")
        self.assertEqual(sorted(os.listdir(f"{self.s.meta_dir(LAB, 5)}/s1.files")), ["NETMAP", "nvram_00005", "vlan.dat-00005"])
        with open(os.path.join(d, "nvram_00005"), "w") as f:
            f.write("changed since")
        self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 5, "s1", "moh")
        with open(os.path.join(d, "nvram_00005")) as f:
            self.assertEqual(f.read(), "nvram_00005 of 5")
        self.assertEqual(self.forgot, [5])

    def test_a_retake_that_fails_half_way_keeps_the_copy_it_was_to_replace(self):
        """Audit 12-13, A2-08: the old copy was removed before the new one was made; a copy that failed then left none,
        and the restore deleted the device's NVRAM for files that were not there."""
        from unittest import mock
        d = self.device(5, "iol", ["nvram_00005", "vlan.dat-00005"])
        self.s.take_node(self.lab, LAB, 1, 5, "s1", "moh")
        kept = f"{self.s.meta_dir(LAB, 5)}/s1.files"
        with mock.patch.object(self.s.shutil, "copy2", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                self.s.take_node(self.lab, LAB, 1, 5, "s1", "moh")
        self.assertEqual(sorted(os.listdir(kept)), ["nvram_00005", "vlan.dat-00005"])        # the copy it was to replace
        os.rename(kept, kept + ".old")                                                       # a swap cut between its renames
        with open(os.path.join(d, "nvram_00005"), "w") as f:
            f.write("changed since")
        self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 5, "s1", "moh")
        with open(os.path.join(d, "nvram_00005")) as f:
            self.assertEqual(f.read(), "nvram_00005 of 5")
        # a re-take while only that ".old" is left, cut at its last rename: the whole copy is still there (lead's pass:
        # the re-take removed ".old" before its own copy took the name)
        real = os.rename
        def cut(a, b):
            if a.endswith(".files.part"):
                raise OSError(5, "cut")
            return real(a, b)
        with mock.patch.object(self.s.os, "rename", side_effect=cut), self.assertRaises(OSError):
            self.s.take_node(self.lab, LAB, 1, 5, "s1", "moh")
        self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 5, "s1", "moh")
        with open(os.path.join(d, "nvram_00005")) as f:
            self.assertEqual(f.read(), "nvram_00005 of 5")

    def test_a_disk_about_to_be_deleted_is_neither_saved_nor_restored_into(self):
        """Second reader of the ar23 review, 3: the deleted lab's NVRAM went into a save point, and back from it."""
        d = self.device(5, "iol", ["nvram_00005"])
        self.s.take_node(self.lab, LAB, 1, 5, "clean", "moh")
        self.owed.add((HOST, 5))
        for verb in (lambda: self.s.take_node(self.lab, LAB, 1, 5, "later", "moh"), lambda: self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 5, "clean", "moh")):
            with self.assertRaises(Fail) as e:
                verb()
            self.assertIn("start the device once", e.exception.msg)
        self.remote.add(5)                                                     # running: that disk is gone already
        self.members[5] = HOST
        self.s._not_on_member(LAB, 5, "a snapshot", 1, {5})

    def test_a_files_restore_drops_what_the_device_saved_after_the_snapshot(self):
        """Antigravity 8: a VLAN database, a saved VPCS config or day-0's done mark made after the snapshot stayed and
        booted as live state; files a snapshot never takes (its sockets, its wrapper, a disk) stay."""
        d = self.device(5, "iol", ["nvram_00005", "wrapper.txt"])
        self.s.take_node(self.lab, LAB, 1, 5, "clean", "moh")
        for f in ("vlan.dat-00005", ".day0-done", "virtioa.qcow2"):
            with open(os.path.join(d, f), "w") as g:
                g.write("later")
        self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 5, "clean", "moh")
        self.assertEqual(sorted(os.listdir(d)), ["nvram_00005", "virtioa.qcow2", "wrapper.txt"])

    def test_a_containers_own_layer_is_saved_as_one_archive_and_put_back_whole(self):
        d = self.device(7, "docker", ["upper/etc/motd", "upper/root/.ash_history", "config.json"], running=True)
        meta = self.s.take_node(self.lab, LAB, 1, 7, "s1", "moh")
        self.assertEqual((meta["kind"], meta["running"]), ("layer", True))
        with tarfile.open(f"{self.s.meta_dir(LAB, 7)}/s1.layer.tar") as t:
            self.assertEqual(sorted(n for n in t.getnames() if not t.getmember(n).isdir()), ["./etc/motd", "./root/.ash_history"])
        os.remove(os.path.join(d, "upper/etc/motd"))                              # what it changed since
        with open(os.path.join(d, "upper/new"), "w") as f:
            f.write("later")
        self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 7, "s1", "moh")
        self.assertEqual(sorted(os.listdir(os.path.join(d, "upper"))), ["etc", "root"])
        with open(os.path.join(d, "upper/etc/motd")) as f:
            self.assertEqual(f.read(), "upper/etc/motd of 7")
        self.assertEqual([c for c in self.calls if c[0] in ("stop", "start")], [("stop", 7), ("start", 7)])
        self.assertEqual((self.forgot, os.path.exists(os.path.join(d, "upper.before-restore"))), ([7], False))
        with open(f"{self.s.meta_dir(LAB, 7)}/s1.layer.tar", "w") as f:           # an archive that cannot be read: the layer stays as it was
            f.write("not a tar")
        with self.assertRaises(Fail):
            self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 7, "s1", "moh")
        self.assertEqual(sorted(os.listdir(os.path.join(d, "upper"))), ["etc", "root"])
        self.assertFalse(os.path.exists(os.path.join(d, "upper.restoring")))   # nothing half-extracted left beside it
        # Codex part 3, A14: a cut left the live layer aside and a half-extracted one in its place; the retry, with an
        # archive that could not be read, deleted the original. Now the original comes back first, whatever happens next
        os.replace(os.path.join(d, "upper"), os.path.join(d, "upper.before-restore"))
        os.makedirs(os.path.join(d, "upper", "half"))
        with self.assertRaises(Fail):
            self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 7, "s1", "moh")
        self.assertEqual(sorted(os.listdir(os.path.join(d, "upper"))), ["etc", "root"])
        self.assertFalse(os.path.exists(os.path.join(d, "upper.before-restore")))
        self.s.delete_node_snap(LAB, 1, 7, "s1", self.lab)
        self.assertEqual(os.listdir(self.s.meta_dir(LAB, 7)), [])

    def test_a_device_that_never_started_is_empty_and_no_engine_is_asked_on_a_server_without_one(self):
        self.nodes[8] = {"name": "c", "type": "docker", "image": "alpine:3.20"}
        with patch.object(self.s.subprocess, "run", side_effect=AssertionError("no engine to ask here")):
            meta = self.s.take_node(self.lab, LAB, 1, 8, "s1", "moh")
            self.assertEqual((meta["kind"], meta.get("checked")), ("empty", 2))     # it held nothing anywhere: proven here
            self.assertFalse(self.s._has_data(LAB, 1, 8, "docker"))
        self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 8, "s1", "moh")            # put back by a wipe
        self.assertEqual([c for c in self.calls if c[0] in ("stop", "wipe", "start")], [("wipe", 8)])


class ReviewOfL5(AgentDevices):
    """Review of lane L5 (Fable, 12-05), items 4 and 5, and the device lanes' review (L6d, item 1)."""
    def test_a_stopped_device_whose_agent_folder_has_files_is_never_recorded_empty(self):
        self.live.agent_holds = lambda lab_id, n: False                          # as the real one says of a VPCS: no disk, no NVRAM
        d = self.device(6, "vpcs", ["startup.vpc"])
        self.assertEqual(self.s.node_dir(1, LAB, 6), d)
        meta = self.s.take_node(self.lab, LAB, 1, 6, "s1", "moh")
        self.assertEqual(meta["kind"], "files")
        self.assertEqual(os.listdir(f"{self.s.meta_dir(LAB, 6)}/s1.files"), ["startup.vpc"])

    def test_an_empty_record_of_an_earlier_version_never_wipes_a_device_whose_folder_has_files(self):
        self.live.agent_holds = lambda lab_id, n: False
        self.nodes[6] = {"name": "pc", "type": "vpcs", "image": ""}
        self.assertEqual(self.s.take_node(self.lab, LAB, 1, 6, "fresh", "moh")["kind"], "empty")
        rec = f"{self.s.meta_dir(LAB, 6)}/fresh.json"
        with open(rec) as f:
            meta = json.load(f)
        for mark in (True, None):                                                 # as earlier versions wrote "empty"
            with open(rec, "w") as f:
                json.dump({**meta, "checked": mark}, f)
            self.device(6, "vpcs", ["startup.vpc"])                               # it ran since and saved its config
            with self.assertRaises(Fail) as e:
                self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 6, "fresh", "moh")
            self.assertEqual(e.exception.code, 409)
            self.assertNotIn("wipe", [c[0] for c in self.calls])

    def test_a_baseline_taken_before_the_first_boot_is_restored_by_a_wipe(self):
        """Audit 12-08, M54: every "empty" record was refused once the device had data, also the one this version proved
        empty when it took it; the old version put the device back to nothing."""
        self.live.agent_holds = lambda lab_id, n: False
        self.nodes[6] = {"name": "pc", "type": "vpcs", "image": ""}
        self.assertEqual(self.s.take_node(self.lab, LAB, 1, 6, "fresh", "moh")["checked"], 2)
        self.device(6, "vpcs", ["startup.vpc"])                                   # it ran since and saved its config
        self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 6, "fresh", "moh")
        self.assertEqual([c for c in self.calls if c[0] in ("stop", "wipe", "start")], [("wipe", 6)])

    def test_a_running_container_is_archived_only_once_the_kernel_holds_it_still(self):
        """Audit 12-08, M44: the freeze was asked and the archive begun at once, before the agent had applied it."""
        self.device(7, "docker", ["upper/etc/motd"], running=True)
        asked, tars = [], []
        self.s.frozen_now = lambda lab_id, n: (asked.append(1), len(asked) >= 3)[1]      # frozen at the third look
        real = self.s._tar
        self.s._tar = lambda *a: (tars.append(len(asked)), real(*a))[1]
        self.s.take_node(self.lab, LAB, 1, 7, "s1", "moh")
        self.assertEqual(tars, [3])                                               # not before
        self.s.frozen_now = lambda lab_id, n: False                               # an agent that never applies it
        with patch.object(self.s, "FREEZE_WAIT_S", 0.2), self.assertRaises(Fail) as e:
            self.s.take_node(self.lab, LAB, 1, 7, "s2", "moh")
        self.assertEqual((e.exception.code, tars, self.calls[-1]), (409, [3], ("unfreeze", HOST, 7)))   # no archive; it runs on
        self.assertFalse(os.path.exists(f"{self.s.meta_dir(LAB, 7)}/s2.json"))

    def test_a_snapshot_kept_in_the_old_platforms_docker_is_never_restored_where_that_image_is_not(self):
        """Audit 12-08, M43: the device's current state was wiped first, then its start failed on the missing image."""
        d = self.device(7, "docker", ["upper/etc/motd"], running=True)
        os.makedirs(self.s.meta_dir(LAB, 7), exist_ok=True)
        with open(f"{self.s.meta_dir(LAB, 7)}/old.json", "w") as f:
            json.dump({"name": "old", "node": 7, "kind": "docker", "image": "twinax-snap/abcd-7:old", "was_image": "alpine:3.20"}, f)
        self.lab.apply = lambda *a: self.calls.append(("apply",))
        with patch.object(self.s.subprocess, "run", side_effect=AssertionError("no engine to ask here")):
            with self.assertRaises(Fail) as e:
                self.s.restore_node(self.lab, LAB, 1, "/t.yaml", 7, "old", "moh")
        self.assertEqual(e.exception.code, 409)
        self.assertEqual([c for c in self.calls if c[0] in ("stop", "wipe", "start", "apply")], [])
        self.assertTrue(os.path.isfile(os.path.join(d, "upper/etc/motd")))

    def test_a_running_containers_layer_is_archived_frozen_and_a_file_changed_while_read_is_refused(self):
        self.device(7, "docker", ["upper/etc/motd"], running=True)
        seen, real = [], self.s._tar
        self.s._tar = lambda *a: (seen.append((a[0], [c for c in self.calls if c[0] in ("freeze", "unfreeze")][-1:])), real(*a))[1]
        self.s.take_node(self.lab, LAB, 1, 7, "s1", "moh")
        self.assertEqual(seen, [("--create", [("freeze", HOST, 7)])])           # frozen while the archive was made ...
        self.assertEqual(self.calls[-1], ("unfreeze", HOST, 7))                  # ... and let go after it
        self.s._tar = lambda *a: (_ for _ in ()).throw(Fail(500, "tar: disk full"))
        with self.assertRaises(Fail):
            self.s.take_node(self.lab, LAB, 1, 7, "s2", "moh")
        self.assertEqual(self.calls[-1], ("unfreeze", HOST, 7))                  # let go whatever happened
        self.s._tar = real
        done = lambda code: types.SimpleNamespace(returncode=code, stdout="", stderr="tar: ./etc/motd: file changed as we read it")
        with patch.object(self.s.subprocess, "run", lambda *a, **k: done(1)):
            with self.assertRaises(Fail):   # GNU tar's "changed as read": not one moment of a device that holds still (M44)
                self.s._tar("--create", "--file", "/dev/null", "-C", self.tmp, ".")
            with self.assertRaises(Fail):
                self.s._tar("--extract", "--file", "/dev/null", "-C", self.tmp)
        with patch.object(self.s.subprocess, "run", lambda *a, **k: done(2)), self.assertRaises(Fail):
            self.s._tar("--create", "--file", "/dev/null", "-C", self.tmp, ".")

    def test_a_stopped_device_of_several_vms_snapshots_and_deletes_every_parts_disk(self):
        d = self.device(9, "qemu", ["virtioa.qcow2", "parts/vfp-virtioa.qcow2"])
        self.s.take_node(self.lab, LAB, 1, 9, "s1", "moh")
        self.assertEqual([c[-1] for c in self.calls if c[0] == "run"], [f"{d}/virtioa.qcow2", f"{d}/parts/vfp-virtioa.qcow2"])
        ran = []
        with patch.object(self.s.subprocess, "run", lambda cmd, **k: ran.append(cmd)):
            self.s.delete_node_snap(LAB, 1, 9, "s1", self.lab)
        self.assertEqual([c[-1] for c in ran if "-d" in c], [f"{d}/virtioa.qcow2", f"{d}/parts/vfp-virtioa.qcow2"])


if __name__ == "__main__":
    unittest.main()

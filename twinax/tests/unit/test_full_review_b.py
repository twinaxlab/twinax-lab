"""Full review of the agent, 12-06 (area B): one test per item, each failing before its fix."""
import os, sys, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))

import launcher, l6f_swnet, net as netmod  # noqa: E402
from test_launcher import Base, LAB, vpcs  # noqa: E402


def switch(node=7):
    return {"lab": LAB, "node": node, "type": "ethswitch", "name": "SW1", "ethernet": 2, "cpu": 0, "ram": 64, "console": "telnet",
            "console_port": 32907, "qemu": None, "sw": {"kind": "ethswitch", "ports": 2},
            "ports": [{"iface": 0, "vlan": {"mode": "access", "vlan": 10}}, {"iface": 1, "vlan": {"mode": "access", "vlan": 10}}]}


class Wiring(Base):
    def test_a_cloud_this_machine_lacks_leaves_the_device_unwired_and_wired_again_next_pass(self):
        """B3: net.wire swallowed a cloud with no bridge, a failed pair, a failed attach: the device was recorded as wired
        and never wired again. Now each is in wire()'s answer and the next pass tries again."""
        L = self.launcher()
        calls = []
        L.net.outside = lambda tag: calls.append(tag) or None
        e = {**vpcs(), "ports": [{"iface": 0, "mac": "00:50:01:00:01:00", "net_vni": None, "net_remotes": [], "outside": "card:eth9"}]}
        k = (LAB, 1)
        L._wire(k, e)
        self.assertNotIn(k, L.wired)
        L.wire_retry[k]["at"] = 0                                     # its wait over (the review's item 2: a back-off)
        L._wire(k, e)
        self.assertEqual(calls, ["card:eth9", "card:eth9"])          # tried again, not skipped as wired

    def test_a_failed_switch_setting_or_tap_batch_is_reported(self):
        n = netmod.Net(run=lambda c, *a: (1, "") if c[:2] == ["ip", "tuntap"] else (0, "[]" if "show" in c else ""))
        n.links = lambda: set()
        with patch.object(netmod.linkend, "no_ipv6", lambda *a: None):
            self.assertTrue(n.wire(vpcs()))                              # the tap could not be made
        n = netmod.Net(run=lambda c, *a: (0, "[]" if "show" in c else ""))
        n.links = lambda: set()
        with patch.object(netmod.linkend, "no_ipv6", lambda *a: None), patch.object(netmod.l6f_swnet, "configure", lambda e, run: ["vlan 10 refused"]):
            self.assertIn("switch", n.wire(switch()))


class SwitchStart(Base):
    def test_a_switch_whose_unit_fails_leaves_no_namespace(self):
        """B4: its namespace and bridge are made before its unit; a unit that never started has no ExecStopPost, so the
        bridge kept switching the lab's frames."""
        L = self.launcher()
        real = self.host.run
        self.host.run = None
        L.run = lambda c, *a: (1, "Job failed") if c[0] == "systemd-run" else real(c)
        gone = []
        with patch.object(l6f_swnet, "prepare", lambda e, wd, run: None), patch.object(l6f_swnet, "cleanup", lambda e, run: gone.append(e["node"])):
            L.reconcile([switch()])
        self.assertEqual(gone, [7])
        self.assertEqual(self.states(L)[(LAB, 7)][0], "failed")


class Adoption(Base):
    def test_an_agent_restarted_while_a_device_waits_at_its_gate_says_go(self):
        """B2: an agent restarted between the unit's start and its start word: the unit waited GO_WAIT_S and ended by
        itself ("stopped on its own"). Adopted now, it is wired and told to go."""
        L = self.launcher()
        k = (LAB, 1)
        wd = L.workdir(*k)
        os.makedirs(wd, exist_ok=True)
        gate = os.path.join(wd, "go")
        os.mkfifo(gate, 0o600)
        got = []

        def reader():
            with open(gate, "rb") as f:                                 # the unit's `cat "$0"`
                got.append(f.read())
        t = threading.Thread(target=reader, daemon=True)
        t.start()
        time.sleep(0.05)
        wired = []
        L._wire = lambda k, e: wired.append(k)
        self.assertTrue(L._adopt_gated(k, vpcs()))
        t.join(2)
        self.assertEqual(got, [b"go\n"])
        self.assertEqual(wired, [k])

    def test_a_gate_nobody_waits_on_is_left_alone(self):
        L = self.launcher()
        k = (LAB, 1)
        os.makedirs(L.workdir(*k), exist_ok=True)
        os.mkfifo(os.path.join(L.workdir(*k), "go"), 0o600)
        L._wire = lambda k, e: None
        self.assertFalse(L._adopt_gated(k, vpcs()))


class LiveMoveAndConfigDisk(unittest.TestCase):
    def test_a_live_move_is_refused_only_while_the_running_qemu_holds_the_config_disk(self):
        """Second pass 12-08, P-15: the record of a config disk given once at a first boot refused every live move of the
        device for good, also once that disk was no longer attached."""
        import json, migrate, tempfile, shutil
        wd = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, wd)
        m = migrate.Migrator.__new__(migrate.Migrator)
        m.workdir_of = lambda lab, node: wd
        e = {"lab": LAB, "node": 2}
        q = lambda blocks: types.SimpleNamespace(cmd=lambda name, *a: blocks)
        self.assertFalse(m._holds_config_disk(e, q([])))                                  # no config disk ever: never
        with open(os.path.join(wd, ".day0-done"), "w") as f:
            json.dump({"disk": ["day0.img", "vfat", None]}, f)
        self.assertTrue(m._holds_config_disk(e, q([{"device": "", "qdev": "/machine/peripheral-anon/device[3]",
                                                     "inserted": {"node-name": "twinaxday0", "file": f"{wd}/day0.img"}}])))
        self.assertFalse(m._holds_config_disk(e, q([{"device": "", "inserted": {"node-name": "nd0", "file": f"{wd}/virtioa.qcow2"}}])))
        with open(os.path.join(wd, ".day0-done"), "w") as f:                               # a family's own, named disk
            json.dump({"disk": ["config.iso", "iso9660", None]}, f)
        self.assertTrue(m._holds_config_disk(e, q([{"device": "ide1-cd0", "inserted": {"file": f"{wd}/config.iso"}}])))
        broken = types.SimpleNamespace(cmd=lambda *a: (_ for _ in ()).throw(OSError("gone")))
        self.assertTrue(m._holds_config_disk(e, broken))                                   # not known: as before, refused


class MovedQemuData(Base):
    def test_a_moved_device_keeps_its_named_config_disk_and_its_uefi_variables(self):
        """B6: the data plan carried day0.img only: a family's named disk (config.iso) and uefi-vars.fd stayed behind."""
        import json, sync
        wd = os.path.join(self.tmp, "wd")
        os.makedirs(wd)
        with open(os.path.join(wd, ".day0-done"), "w") as f:
            json.dump({"files": ["profile"], "disk": ["config.iso", "iso9660", None], "image": True, "options": "-cdrom config.iso"}, f)
        root, names = sync.data_plan({"type": "qemu"}, wd)
        self.assertIn("config.iso", names)
        self.assertIn("uefi-vars.fd", names)

    def test_a_named_always_disk_is_built_before_its_options_are_decided(self):
        """B6: on a later start the named disk was looked for BEFORE the `always` files rebuilt it: after a Move it was not
        there yet, so the run options that attach it were dropped (a Catalyst 9000V without its profile)."""
        import json
        L = self.launcher()
        k = (LAB, 2)
        wd = L.workdir(*k)
        os.makedirs(wd, exist_ok=True)
        with open(os.path.join(wd, launcher.DAY0_DONE), "w") as f:
            json.dump({"files": ["conf"], "disk": ["config.iso", "iso9660", None], "image": True, "options": "-cdrom config.iso", "booted": True}, f)
        e = {"type": "qemu", "qemu": {"disks": []}, "day0": {"disk": {"image": "config.iso", "format": "iso9660"},
                                                          "files": [{"name": "conf", "how": "disk", "always": True, "text": "x"}]}}
        out = L._day0(k, e, wd, False)
        self.assertTrue(os.path.isfile(os.path.join(wd, "config.iso")))
        self.assertEqual(out["options"], "-cdrom config.iso")


def agent(probe=lambda: {}, link=None):
    import tempfile, twinax_agent

    class OK:
        def __init__(self):
            self.bodies, self.reply = [], {"ok": True}

        def post(self, path, body):
            self.bodies.append(body)
            return dict(self.reply)
    d = tempfile.mkdtemp()
    open(os.path.join(d, "id"), "w").write("abc123")
    return twinax_agent.Agent(d, link=link or OK(), sleep=lambda s: None, probe=probe, resources=lambda: {})


class AgentLoop(unittest.TestCase):
    def test_a_named_agent_that_cannot_be_taken_does_not_pull_the_desired_state_on_every_beat(self):
        """B7: force_pull compared the master's named version with VERSION: an update that could not be taken (gone back
        once, its 10-minute wait) pulled /desired every 2 s for ever."""
        a = agent()
        a.link.reply = {"ok": True, "ag": "9.9.9"}
        a.heartbeat()
        self.assertTrue(a.force_pull)                                       # not known yet: pulled once to learn its package
        a.force_pull = False
        a.want_ag = {"version": "9.9.9", "file": "x.deb"}
        for _ in range(3):
            a.heartbeat()
        self.assertFalse(a.force_pull)

    def test_an_agent_update_waits_while_work_would_be_cut(self):
        """B2: install_agent restarted the agent in the middle of a device start, a move or a disk edit."""
        a = agent()
        started = []
        a.launcher = types.SimpleNamespace(jobs={("L", 1): types.SimpleNamespace(is_alive=lambda: True)}, held={},
                                           cache=types.SimpleNamespace(progress=lambda: {}, ensure=lambda *x: started.append(1)))
        a.want_ag = {"version": "9.9.9", "file": "x.deb"}
        with patch.object(threading, "Thread", lambda *x, **kw: started.append(kw.get("name")) or types.SimpleNamespace(start=lambda: None)):
            a.install_agent()
            self.assertEqual(started, [])
            self.assertEqual(a.ag_waits, "a device is starting")
            a.launcher.jobs = {}
            a.launcher.held = {("L", 1): "edited"}
            a.install_agent()
            self.assertEqual(started, [])
            a.launcher.held = {}
            a.launcher.cache.progress = lambda: {"img": {"state": "copying"}}
            a.install_agent()
            self.assertEqual(started, [])
            a.launcher.cache.progress = lambda: {"img": {"state": "ready"}}
            a.install_agent()
        self.assertEqual(started, ["agent-update"])

    def test_the_repair_of_a_cut_update_waits_for_the_work_too(self):
        """Re-audit 12-14, E1-N9: after a power cut the agent put its package in again while it was starting the lab's
        devices; that install restarts the agent and cut those starts."""
        import json
        import l6g_selfupdate as su
        a, slept, installed = agent(), [], []
        starting = {("L", 1): types.SimpleNamespace(is_alive=lambda: len(slept) < 3)}
        a.launcher = types.SimpleNamespace(jobs=starting, held={}, lock=threading.RLock(), starts_held=None, cache=None,
                                           run=lambda cmd: (3, "inactive"))
        with open(os.path.join(a.d, "x.deb"), "w") as f:
            f.write("x")
        mark = {"version": "9.9.9", "path": f.name, "kind": "rpm", "current": "9.9.8", "by": "", "at": 1}

        def put(b):
            with open(os.path.join(a.d, su.BUSY_FILE), "w") as f:
                json.dump(b, f)

        def install(*x, **kw):
            installed.append((len(slept), bool(a.launcher.starts_held)))      # what it waited, and no start may begin now
            return "u1"
        put(mark)
        # the agent's start called settle_cut itself before: the same test shows the fault there
        settle = getattr(a, "settle_update", lambda **kw: su.settle_cut(a.d))
        with patch.object(su, "_whole", lambda *x: False), patch.object(su, "install", install):
            self.assertEqual(settle(sleep=slept.append), "again")
            self.assertEqual(installed, [(3, True)])
            self.assertFalse(a.launcher.starts_held())                          # its unit is over: starts go on
            self.assertFalse(a.ag_busy)
            put(mark)                                                           # work that never ends: after its limit it goes on
            now = [0.0]
            a.clock, starting[("L", 1)].is_alive = (lambda: now[0]), (lambda: True)
            self.assertEqual(a.settle_update(limit=20, sleep=lambda s: now.__setitem__(0, now[0] + s)), "again")
            self.assertEqual((len(installed), now[0]), (2, 20.0))
            put(mark)                                                           # another update began meanwhile: its mark stays its own
            a.launcher.starts_held = None
            newer = {**mark, "version": "9.9.10", "at": 2}
            self.assertIsNone(a.settle_update(limit=5, sleep=lambda s: (put(newer), now.__setitem__(0, now[0] + s))))
            self.assertEqual((len(installed), su._busy(a.d), a.launcher.starts_held), (2, newer, None))

    def test_the_capabilities_are_read_beside_the_heartbeat(self):
        """B20: the 10-minute capability probe ran in the heartbeat: seconds on a busy machine, read "late"."""
        import caps, twinax_agent
        gate, done = threading.Event(), []

        def slow():
            gate.wait(5)
            done.append(1)
            return {"x": 1}
        with patch.object(caps, "probe", slow), patch.object(twinax_agent.caps, "probe", slow):
            a = agent(probe=slow)
            a.seq = 1                                                        # not the first beat
            a.set_wall = lambda: None
            a.last_caps = -1e9
            t0 = time.monotonic()
            a.heartbeat()
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertNotIn("caps", a.link.bodies[-1])
            gate.set()
            end = time.monotonic() + 5
            while a.caps_busy and time.monotonic() < end:
                time.sleep(0.01)
            a.heartbeat()
        self.assertEqual(a.link.bodies[-1]["caps"]["x"], 1)


class Clouds(unittest.TestCase):
    def test_two_wirings_at_once_share_one_clouds(self):
        """B13: Launcher.clouds() was made lazily with no lock: two threads made two, each with its own lock."""
        import outside
        L = launcher.Launcher.__new__(launcher.Launcher)
        L.run, L._clouds = (lambda c: (0, "")), None
        real = outside.Clouds.__init__

        def slow(self, *a, **kw):
            time.sleep(0.05)
            real(self, *a, **kw)
        got = []
        with patch.object(outside.Clouds, "__init__", slow):
            ts = [threading.Thread(target=lambda: got.append(L.clouds())) for _ in range(4)]
            [t.start() for t in ts]
            [t.join(5) for t in ts]
        self.assertEqual(len({id(c) for c in got}), 1)


class Disks(Base):
    def test_a_device_whose_disk_is_being_edited_is_not_started(self):
        """B19: an edit or a flatten checked "not running" once; a start in between failed on the disk's lock and read
        "stopped on its own". The disk is held meanwhile and the start refused with a sentence."""
        import l6e_disks
        L = self.launcher()
        L.HOLD_WAIT_S = 0.3                                              # a start waits for the edit to end (review, item 7)
        with l6e_disks._Hold(L, LAB, 1, "edited"):
            L.reconcile([vpcs()])
            st = self.states(L)[(LAB, 1)]
            with self.assertRaises(l6e_disks.Refused):
                with l6e_disks._Hold(L, LAB, 1, "flattened"):
                    pass
        self.assertEqual(st[0], "failed")
        self.assertIn("being edited", st[1])
        self.assertEqual(L.held, {})

    def test_the_mounted_disk_sweep_never_holds_the_agents_start(self):
        """B18: sweep_nbd ran inside routes(), on the start path, its timeouts past the agent's watchdog."""
        import l6e_disks
        gate = threading.Event()
        with patch.object(l6e_disks, "sweep_nbd", lambda: gate.wait(5)), patch.object(l6e_disks, "sweep", lambda root: None):
            t0 = time.monotonic()
            l6e_disks.routes(types.SimpleNamespace(lock=threading.Lock(), states={}, workdir=lambda *a: "/x"), self.tmp, qimg="qemu-img")
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertFalse(l6e_disks.NBD_READY.is_set())
            gate.set()
            self.assertTrue(l6e_disks.NBD_READY.wait(5))


class NoForks(unittest.TestCase):
    def test_the_links_are_read_from_the_kernel_with_no_fork(self):
        """B22: every pass and every wiring started `ip -o link show` (three times per sweep)."""
        n = netmod.Net()
        with patch.object(netmod.subprocess, "run", side_effect=AssertionError("forked")):
            self.assertIn("lo", n.links())
        calls = []
        n2 = netmod.Net(run=lambda c, *a: calls.append(c) or (0, ""))
        n2.sweep(set())
        self.assertEqual(sum(1 for c in calls if c[:4] == ["ip", "-o", "link", "show"]), 1)

    def test_one_display_probe_cache(self):
        """B23: the launcher kept a second cache of the QEMU display probe, beside the capabilities' one."""
        import display
        asked = []
        with patch.object(display, "caps", lambda q, **kw: asked.append(q) or {"kinds": [], "spice": False}), patch.dict(display._caps_seen, clear=True):
            display.caps_cached("/bin/true")
            launcher.Launcher.display_caps(None, "/bin/true")
        self.assertEqual(asked, ["/bin/true"])

    def test_flood_filters_in_place_are_not_put_again(self):
        """B23: every wiring replaced every flood filter of every port of the bridge."""
        import outside, tempfile, shutil, json
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        os.makedirs(os.path.join(d, "nb5", "bridge"))
        for f, v in (("group_fwd_mask", "0x0"), ("stp_state", "0")):
            open(os.path.join(d, "nb5", "bridge", f), "w").write(v)
        for p in ("nt1", "nt2"):
            os.makedirs(os.path.join(d, "nb5", "brif", p))
        filters = {}

        def run(c):
            if c[:3] == ["tc", "-j", "filter"]:
                return 0, json.dumps([{"pref": x} for x in filters.get(c[5], ())])
            if c[:3] == ["tc", "qdisc", "show"]:
                return 0, "clsact"
            if c[:3] == ["tc", "filter", "replace"]:
                filters.setdefault(c[4], set()).add(int(c[7]))
                done.append(c)
            return 0, ""
        done = []
        outside.flood("nb5", run, sysfs=d)
        first = len(done)
        self.assertGreater(first, 0)
        done.clear()
        outside.flood("nb5", run, sysfs=d)
        self.assertEqual(done, [])


# ---------------------------------------------------------------- the review of these fixes (12-06): one test per item
def fr(node=8):
    return {"lab": LAB, "node": node, "type": "frswitch", "name": "FR1", "ethernet": 0, "cpu": 0, "ram": 32, "console": "telnet",
            "console_port": 32908, "qemu": None, "ports": [],
            "sw": {"kind": "frswitch", "ports": 2, "map": [[0, 102, 1, 201]], "links": []}}


class SwitchTell(Base):
    def _runner(self, wd, conf_sha):
        """A stand-in runner: READY naming this process (its cmdline names the settings file), as l6f_swrun writes it."""
        import json
        proc = os.path.join(self.tmp, "proc")
        os.makedirs(os.path.join(proc, "4242"), exist_ok=True)
        with open(os.path.join(proc, "4242", "cmdline"), "wb") as f:
            f.write(b"python3\0l6f_swrun.py\0" + os.path.join(wd, l6f_swnet.CONF).encode() + b"\x00127.0.0.1\x0032908\x00")
        with open(os.path.join(wd, l6f_swnet.READY), "w") as f:
            json.dump({"pid": 4242, "sha": conf_sha}, f)
        return proc

    def test_a_running_fr_switch_is_told_by_its_own_pid_never_systemctl_kill_whom(self):
        """Item 1: `systemctl kill --kill-whom=main` is unknown to systemd before 252 (Ubuntu 22.04, Debian 11, EL8): the
        reload failed every pass. The runner is now signalled by its own pid, checked by its command line."""
        wd = os.path.join(self.tmp, "w")
        os.makedirs(wd)
        e = fr()
        self.assertIsNone(l6f_swnet.write(e, wd))
        old = l6f_swnet.conf_sha(wd)
        proc = self._runner(wd, old)
        sent = []
        self.assertEqual(l6f_swnet.tell(e, wd, kill=lambda pid, sig: sent.append((pid, sig)), proc=proc), "done")
        e2 = {**e, "sw": {**e["sw"], "map": [[0, 103, 1, 301]]}}
        self.assertIsNone(l6f_swnet.write(e2, wd))
        self.assertNotEqual(l6f_swnet.conf_sha(wd), old)
        import signal
        self.assertEqual(l6f_swnet.tell(e2, wd, kill=lambda pid, sig: sent.append((pid, sig)), proc=proc), "wait")
        self.assertEqual(sent, [(4242, signal.SIGHUP)])
        src = open(os.path.join(HERE, "..", "..", "agent", "l6f_swnet.py"), encoding="utf-8").read()
        self.assertNotIn("--kill-whom", src)

    def test_no_signal_to_a_runner_still_starting_nor_for_a_change_not_its_own(self):
        """Item 4: (b) a HUP before the runner's handler is in ended it; (a) an MTU probe change rewrote and signalled
        every switch (and its LMI state was lost); (c) after an agent restart a changed map was never given."""
        wd = os.path.join(self.tmp, "w")
        os.makedirs(wd)
        e = fr()
        l6f_swnet.write(e, wd)
        sent = []
        self.assertEqual(l6f_swnet.tell(e, wd, kill=lambda *a: sent.append(a), proc=os.path.join(self.tmp, "none")), "wait")
        self.assertEqual(sent, [])                                         # no READY: starting, nothing sent
        mtime = os.stat(os.path.join(wd, l6f_swnet.CONF)).st_mtime_ns
        time.sleep(0.01)
        self.assertIsNone(l6f_swnet.write(e, wd))                          # the same settings: never rewritten
        self.assertEqual(os.stat(os.path.join(wd, l6f_swnet.CONF)).st_mtime_ns, mtime)
        # (c) through the launcher: an adopted switch (was None) whose runner runs by an older map is told
        L = self.launcher()
        k = (LAB, 8)
        wd = L.workdir(*k)
        os.makedirs(wd, exist_ok=True)
        l6f_swnet.write(fr(), wd)
        proc = self._runner(wd, "an-older-map")
        told = []
        real = l6f_swnet.tell
        with patch.object(l6f_swnet, "tell", lambda e, wd: real(e, wd, kill=lambda *a: told.append(a), proc=proc)), \
                patch.object(L.net, "wire", lambda *a: []):
            L._wire(k, fr())
            self.assertEqual(len(told), 1)
            L.mtu["10.0.0.9"] = 1600                                         # (a) a peer's MTU changed: not the switch's
            L._wire(k, fr())
            self.assertEqual(len(told), 2)                                   # still told: its runner never answered (stand-in)
            with open(os.path.join(wd, l6f_swnet.READY), "w") as f:          # it took it
                import json
                json.dump({"pid": 4242, "sha": l6f_swnet.conf_sha(wd)}, f)
            L.mtu["10.0.0.9"] = 1500
            L._wire(k, fr())
            L._wire(k, fr())
        self.assertEqual(len(told), 2)
        self.assertNotIn(k, L.sw_tell)

    def test_a_reload_keeps_the_lmi_state_and_counters(self):
        """Item 4a: the reload made a new engine with heard/seq/told empty: every PVC read inactive until the far end was
        heard again, and the routers' adjacencies dropped."""
        import l6f_swrun, l6f_fratm
        old, new = l6f_fratm.FrSwitch([(0, 102, 1, 201)]), l6f_fratm.FrSwitch([(0, 102, 1, 201), (0, 103, 2, 301)])
        old.heard, old.seq, old.told, old.kind = {0: 5.0, 1: 6.0}, {0: 7}, {0: {102}}, {0: "ansi"}
        old.counts["in"], old.per_pvc = 40, {(0, 102): 9}
        l6f_swrun._carry(old, new)
        self.assertEqual((new.heard, new.seq, new.told, new.kind), (old.heard, old.seq, old.told, old.kind))
        self.assertEqual((new.counts["in"], new.per_pvc), (40, {(0, 102): 9}))
        self.assertEqual(l6f_swrun.READY, l6f_swnet.READY)


class WireRetry(Base):
    def test_a_failed_wiring_is_tried_again_later_each_time_not_on_every_pass(self):
        """Item 2: a dead port re-ran the whole wiring on every 2 s pass under the launcher's lock, for ever."""
        L = self.launcher()
        k, e = (LAB, 1), vpcs()
        tries = []
        now = [100.0]
        with patch.object(L.net, "wire", lambda e, mtu: tries.append(1) or ["outside card:eth9"]), \
                patch.object(launcher.time, "monotonic", lambda: now[0]):
            for _ in range(5):
                L._wire(k, e)                                              # the same pass time: tried once
            self.assertEqual(len(tries), 1)
            now[0] += 2.1
            L._wire(k, e)
            self.assertEqual(len(tries), 2)
            now[0] += 2.1                                                  # the wait doubled to 4 s
            L._wire(k, e)
            self.assertEqual(len(tries), 2)
            for _ in range(20):
                now[0] += 61
                L._wire(k, e)
            self.assertEqual(L.wire_retry[k]["delay"], 60.0)               # never longer than 60 s
        self.assertNotIn(k, L.wired)

    def test_ovs_that_did_not_answer_is_not_asked_per_port_on_every_pass(self):
        import l6f_ovsnet
        calls = []
        run = lambda c: calls.append(c) or (1, "database connection failed")
        with patch.dict(l6f_ovsnet._DOWN, {"until": 0.0}):
            self.assertTrue(l6f_ovsnet.attach(run, 5, "nt1", {}))
            n = len(calls)
            for tap in ("nt2", "nt3", "nt4"):
                self.assertIn("did not answer", l6f_ovsnet.attach(run, 5, tap, {})[0])
            self.assertEqual(len(calls), n)                                  # no 5 s timeout per port meanwhile


class FloodByIndex(unittest.TestCase):
    def test_a_port_made_again_under_its_name_gets_its_filters_again(self):
        """Item 3: the cache kept a mirror whose target had been deleted and made again (same name, same words): its
        LACPDUs never reached the container again."""
        import outside, tempfile, shutil, json
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        os.makedirs(os.path.join(d, "nb5", "bridge"))
        for f, v in (("group_fwd_mask", "0x0"), ("stp_state", "0")):
            open(os.path.join(d, "nb5", "bridge", f), "w").write(v)
        for p, i in (("nt1", "11"), ("nt2", "12")):
            os.makedirs(os.path.join(d, "nb5", "brif", p))
            os.makedirs(os.path.join(d, p))
            open(os.path.join(d, p, "ifindex"), "w").write(i)
        filters, done = {}, []

        def run(c):
            if c[:3] == ["tc", "-j", "filter"]:
                return 0, json.dumps([{"pref": x} for x in filters.get(c[5], ())])
            if c[:3] == ["tc", "qdisc", "show"]:
                return 0, "clsact"
            if c[:3] == ["tc", "filter", "replace"]:
                filters.setdefault(c[4], set()).add(int(c[7]))
                done.append(c)
            return 0, ""
        with patch.dict(outside._FLOOD_SET, clear=True):
            outside.flood("nb5", run, sysfs=d)
            done.clear()
            open(os.path.join(d, "nt2", "ifindex"), "w").write("99")       # nt2 deleted and made again
            outside.flood("nb5", run, sysfs=d)
        self.assertTrue(done)
        self.assertTrue(all(c[4] == "nt1" or c[4] == "nt2" for c in done))
        self.assertTrue(any(c[4] == "nt1" and "nt2" in c for c in done))  # nt1's mirror to the new nt2 put again


class GatedDay0(Base):
    def test_an_adopted_gated_first_boot_is_recorded(self):
        """Item 5: _adopt_gated recorded nothing for an IOL/Dynamips/QEMU device (only .day0-pending): its next start gave
        the day-0 files again over what the user saved."""
        import json
        L = self.launcher()
        k = (LAB, 1)
        wd = L.workdir(*k)
        os.makedirs(wd, exist_ok=True)
        with open(os.path.join(wd, launcher.DAY0_PENDING), "w") as f:
            json.dump({"files": ["startup-config"]}, f)
        gate = os.path.join(wd, "go")
        os.mkfifo(gate, 0o600)
        t = threading.Thread(target=lambda: open(gate, "rb").read(), daemon=True)
        t.start()
        time.sleep(0.05)
        L._wire = lambda k, e: None
        self.assertTrue(L._adopt_gated(k, vpcs()))
        t.join(2)
        with open(os.path.join(wd, launcher.DAY0_DONE)) as f:
            self.assertTrue(json.load(f)["booted"])
        self.assertFalse(os.path.exists(os.path.join(wd, launcher.DAY0_PENDING)))


class HoldReview(Base):
    def test_the_flatten_hold_is_let_go_when_its_headers_cannot_be_sent(self):
        """Item 6: send_response/end_headers ran outside the try whose finally lets the hold go: a reset connection left
        the device never startable here and every agent update waiting."""
        import l6e_disks, inspect, re
        src = inspect.getsource(l6e_disks.routes)
        body = src[src.index("def flatten_route"):src.index("flatten_route.stream")]
        self.assertRegex(body, r"try:[^\n]*\n\s*h\.send_response\(200\)")

    def test_a_start_waits_for_a_short_edit_and_an_edit_is_refused_while_it_starts(self):
        """Item 7: hold then busy check, and the start refused on the hold: a disk listing and a Start pressed together
        both failed. The hold is taken only when not busy, in one step; a start waits for it to go."""
        import l6e_disks
        L = self.launcher()
        L.want = {}                                                       # it has had the server's list once
        k = (LAB, 1)
        h = l6e_disks._Hold(L, LAB, 1, "edited", busy=lambda: l6e_disks._busy_locked(L, LAB, 1)).__enter__()
        threading.Timer(0.3, lambda: h.__exit__(None, None, None)).start()
        t0 = time.monotonic()
        L._hold_wait(k)                                                   # a start's thread: waits, never refused at once
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(L.steps[k][0], "waiting while its disk is being edited")
        L.states[k] = {"state": "starting", "reason": ""}
        with self.assertRaises(l6e_disks.Refused):                        # it starts now: no edit
            with l6e_disks._Hold(L, LAB, 1, "edited", busy=lambda: l6e_disks._busy_locked(L, LAB, 1)):
                pass
        self.assertEqual(L.held, {})


class AgentJustStarted(Base):
    def test_a_disk_edit_before_the_first_list_is_refused_never_taken_as_not_busy(self):
        """Audit 12-13, A3-06: after an agent restart, before its first reconcile, a running device read as not busy."""
        import l6e_disks
        L = self.launcher()
        self.assertIsNone(getattr(L, "want", None))
        with self.assertRaises(l6e_disks.Refused) as e:
            with l6e_disks._Hold(L, LAB, 1, "edited", busy=lambda: l6e_disks._busy_locked(L, LAB, 1)):
                pass
        self.assertIn("started a moment ago", str(e.exception))
        L.want = {}
        with l6e_disks._Hold(L, LAB, 1, "edited", busy=lambda: l6e_disks._busy_locked(L, LAB, 1)):
            pass


class ForwardBack(unittest.TestCase):
    def _clouds(self, nat_out):
        import outside, tempfile, shutil, json
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        os.makedirs(os.path.join(d, "proc", "net", "ipv4"))
        open(os.path.join(d, "proc", "net", "ipv4", "ip_forward"), "w").write("1")
        os.makedirs(os.path.join(d, "state"))
        json.dump({"was": "0"}, open(os.path.join(d, "state", "forward.json"), "w"))
        run = lambda c: (0, nat_out) if c[:2] == ["nft", "list"] else (0, "")
        c = outside.Clouds(run, state_dir=os.path.join(d, "state"), proc=os.path.join(d, "proc"), spawn=lambda *a: True)
        return c, d

    def test_forwarding_is_never_turned_on_without_its_value_written_down(self):
        """Codex part 3, A20: the record could not be written and forwarding was turned on all the same: nothing could
        give the machine its own value back."""
        import json
        c, d = self._clouds("")
        open(os.path.join(d, "proc", "net", "ipv4", "ip_forward"), "w").write("0")
        os.remove(os.path.join(d, "state", "forward.json"))
        with patch.object(json, "dump", side_effect=OSError(28, "No space left on device")):
            why = c._forward_on()
        self.assertIn("could not be written down", why)
        self.assertEqual(open(os.path.join(d, "proc", "net", "ipv4", "ip_forward")).read().strip(), "0")
        self.assertEqual(c._forward_on(), "")                          # written down: turned on
        self.assertEqual(json.load(open(os.path.join(d, "state", "forward.json"))), {"was": "0"})

    def test_forwarding_stays_on_while_someone_else_routes(self):
        """Item 8: the last routed cloud put forwarding back to 0 though the master's NAT switch (or Docker) needed it."""
        with patch("shutil.which", lambda n: "/usr/sbin/" + n):
            c, d = self._clouds("table ip nat {\n chain POSTROUTING {\n  oifname \"eth0\" masquerade\n }\n}")
            c._forward_back()
            self.assertEqual(open(os.path.join(d, "proc", "net", "ipv4", "ip_forward")).read(), "1")
            self.assertFalse(os.path.exists(os.path.join(d, "state", "forward.json")))   # the record goes: it is theirs too
            c, d = self._clouds("table inet filter {\n}")
            c._forward_back()
            self.assertEqual(open(os.path.join(d, "proc", "net", "ipv4", "ip_forward")).read().strip(), "0")


class NatKept(unittest.TestCase):
    def test_only_an_explicit_enabled_true_keeps_the_nat_cloud(self):
        """Item 11: a settings file of other settings ({"block_lan": false}) read as "the switch is on"."""
        import outside, tempfile, json
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        self.addCleanup(os.unlink, f.name)
        c = outside.Clouds(lambda c: (0, ""), settings=f.name, spawn=lambda *a: True)
        for body, kept in (({"block_lan": False}, False), ({"enabled": True}, True), ({"enabled": False}, False)):
            json.dump(body, open(f.name, "w"))
            self.assertEqual(c._nat_kept(), kept, body)
        os.unlink(f.name)
        open(f.name, "w").close()
        self.assertFalse(c._nat_kept())


class DroppedResults(unittest.TestCase):
    def test_a_tunnel_found_down_is_brought_up_before_it_is_called_connected(self):
        """Audit 12-08, M56: a first try stopped before the tunnel's link-up; the retry found it there, attached and
        isolated it, and answered "connected" for a tunnel that was down."""
        ran = []
        n = netmod.Net(run=lambda c, *a: ran.append(list(c)) or (0, ""))
        name = netmod.vxlan_name(5)
        fdb = "00:00:00:00:00:00 dst 10.0.0.2 self permanent\n"                          # it sends there already
        n.run = lambda c, *a: ran.append(list(c)) or (0, fdb if "show" in c else "")
        n.master_of, n.isolate = (lambda d: "nb5"), (lambda d: True)
        with patch.object(netmod.linkend, "no_ipv6", lambda *a: None):
            n.is_up = lambda d: False
            self.assertEqual(n.ensure_vxlan(5, ["10.0.0.2"], "nb5", existing={name}), [])
            self.assertEqual([c for c in ran if c[0] != "bridge"], [["ip", "link", "set", "dev", name, "up"]])
            ok, n.run = n.run, lambda c, *a: (0, fdb) if "show" in c else (1, "RTNETLINK answers: Network is down")
            self.assertEqual(n.ensure_vxlan(5, ["10.0.0.2"], "nb5", existing={name}), ["10.0.0.2"])   # still down: not connected
            del ran[:]
            n.run, n.is_up = ok, (lambda d: True)
            self.assertEqual(n.ensure_vxlan(5, ["10.0.0.2"], "nb5", existing={name}), [])
            self.assertEqual([c for c in ran if c[0] != "bridge"], [])                   # up already: nothing changed

    def test_a_port_put_on_no_bridge_or_an_unisolated_tunnel_is_reported(self):
        """Item 12: the bridge join of a pair, a tunnel's master and isolate, a bridge not made, link values and flood
        failures were dropped: the device was recorded as wired with a dead or looping port."""
        n = netmod.Net(run=lambda c, *a: (1, "") if c[-2:] == ["master", "nb5"] else (0, ""))
        self.assertFalse(n.ensure_veth("nt1", "nb5", "ns", "eth0", existing={"nt1"}))
        n = netmod.Net(run=lambda c, *a: (1, "") if "isolated" in c else (0, ""))
        n.route_to = lambda peer: ("10.0.0.1", "eth0")
        self.assertEqual(n.ensure_vxlan(5, ["10.0.0.2"], "nb5", existing=set()), ["10.0.0.2"])
        n = netmod.Net(run=lambda c, *a: (1, "") if c[:4] == ["ip", "link", "add", "name"] else (0, "[]" if "show" in c else ""))
        n.links = lambda: set()
        e = {**vpcs(), "ports": [{"iface": 0, "mac": "00:50:01:00:01:00", "net_vni": 5, "net_remotes": [], "net_ends": 2}]}
        with patch.object(netmod.linkend, "no_ipv6", lambda *a: None):
            self.assertIn("nb5", n.wire(e))
        n = netmod.Net(run=lambda c, *a: (0, "[]" if "show" in c else ""))
        n.links = lambda: set()
        e = {**vpcs(), "ports": [{"iface": 0, "mac": "00:50:01:00:01:00", "net_vni": None, "net_remotes": [], "link": {"down": False}}]}
        with patch.object(netmod.linkend, "no_ipv6", lambda *a: None), patch.object(netmod.Net, "apply_links", lambda self, e: {}), \
                patch.object(netmod.Net, "reflood", lambda self, b=None: ["nb9"]):
            got = n.wire(e)
        self.assertIn("link values of port 0", got)
        self.assertIn("link-local frames on nb9", got)


class DhcpUnit(unittest.TestCase):
    def test_a_starting_dhcp_unit_is_not_started_twice_and_a_lost_record_still_stops_it(self):
        """Item 13: the pid file was trusted right after systemd-run (a second device's start spawned again on the existing
        name, then stopped and restarted the first); a lost record left twinaxcloud-dhcp-<b> on a deleted bridge."""
        import outside, tempfile, shutil
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        spawned, stopped = [], []
        run = lambda c: (0, "") if c[:3] == ["systemctl", "is-active", "--quiet"] else (0, "")
        c = outside.Clouds(run, state_dir=os.path.join(d, "s"), lease_dir=os.path.join(d, "l"), run_dir=os.path.join(d, "r"),
                           spawn=lambda u, a: spawned.append(u) or True, stop=lambda u: stopped.append(u))
        c._dns = lambda: ["1.1.1.1"]
        self.assertTrue(c._dhcp("nc5", "10.0.0.10", "10.0.0.200", "10.0.0.1"))
        self.assertTrue(c._dhcp("nc5", "10.0.0.10", "10.0.0.200", "10.0.0.1"))
        self.assertEqual(spawned, ["twinaxcloud-dhcp-nc5"])                  # the second saw the unit active: no second start
        c._teardown("nc6", {})
        self.assertIn("twinaxcloud-dhcp-nc6", stopped)


class UefiStore(Base):
    def test_a_moved_store_of_another_size_is_set_aside_and_made_again(self):
        """Item 14: a moved uefi-vars.fd of a 2 MB build under a 4 MB firmware may not boot; nothing checked it."""
        wd = os.path.join(self.tmp, "u")
        os.makedirs(wd)
        tmpl = os.path.join(self.tmp, "VARS.fd")
        open(tmpl, "wb").write(b"\0" * 4096)
        open(os.path.join(wd, "uefi-vars.fd"), "wb").write(b"\1" * 2048)
        fw = {"code": "/x/CODE.fd", "code_format": "raw", "vars": tmpl, "vars_format": "raw", "secure": False, "smm": False}
        got = launcher.uefi_store_fits(["-bios", "OVMF_CODE.fd"], "x86_64", wd, pick=lambda *a: fw)
        self.assertEqual(got, fw)
        self.assertFalse(os.path.exists(os.path.join(wd, "uefi-vars.fd")))
        self.assertEqual(len([f for f in os.listdir(wd) if f.startswith("uefi-vars.fd.before-move-")]), 1)
        open(os.path.join(wd, "uefi-vars.fd"), "wb").write(b"\1" * 4096)  # the right size: kept
        launcher.uefi_store_fits(["-bios", "OVMF_CODE.fd"], "x86_64", wd, pick=lambda *a: fw)
        self.assertTrue(os.path.exists(os.path.join(wd, "uefi-vars.fd")))


class ContainerLines(Base):
    def test_a_running_container_whose_lines_never_ran_gets_them_at_adoption(self):
        """Item 15: the agent ended between the start word and the network lines: adopted as running, it never got them."""
        import json
        L = self.launcher()
        k = (LAB, 3)
        os.makedirs(L.workdir(*k), exist_ok=True)
        ran = []
        L._crun_state = lambda rt, cid: {"status": "running", "pid": 777}
        L._day0_started = lambda k: None
        L._netns_lines = lambda k, d0: ran.append(d0["netns"])
        L._netns_said = lambda k, d0: None
        with patch.object(launcher.ctr, "runtime", lambda: ("crun", "/usr/bin/crun")), \
                patch.object(launcher, "_netns_of", lambda e, files=None: ["ip addr add 10.1.1.1/24 dev eth0"]):
            self.assertTrue(L._adopt_created(k, {"type": "docker"}))
            self.assertEqual(len(ran), 1)
            with open(os.path.join(L.workdir(*k), launcher.NETNS_RAN), "w") as f:
                json.dump({"pid": 777}, f)
            self.assertTrue(L._adopt_created(k, {"type": "docker"}))
        self.assertEqual(len(ran), 1)                                     # ran into this very run already: not again


class UpdateTiming(unittest.TestCase):
    def test_the_install_waits_when_work_began_during_the_download_and_starts_wait_while_it_installs(self):
        """Item 9: the busy check ran before the download only; starts that began meanwhile were cut."""
        import twinax_agent
        a = agent()
        jobs = {}
        a.launcher = types.SimpleNamespace(jobs=jobs, held={}, lock=threading.RLock(), starts_held=None,
                                           run=lambda c: (0, ""),
                                           cache=types.SimpleNamespace(progress=lambda: {},
                                                                       ensure=lambda *x: jobs.update({("L", 1): types.SimpleNamespace(is_alive=lambda: True)}) or {"x.deb": "/c/x.deb"}))
        a.want_ag = {"version": "9.9.9", "file": "x.deb"}
        installed = []
        with patch.object(twinax_agent.l6g_selfupdate, "check_sha256", lambda *x: None), \
                patch.object(twinax_agent.l6g_selfupdate, "install", lambda *x, **kw: installed.append(1) or "twinax-agent-update-9"), \
                patch.object(twinax_agent.l6g_selfupdate, "packaging", lambda: "deb"), \
                patch.object(threading, "Thread", lambda target=None, **kw: types.SimpleNamespace(start=target)):
            a.install_agent()
            self.assertEqual(installed, [])                               # a start began during the download
            self.assertLess(a.ag_try, 0)                                  # asked again next round
            jobs.clear()
            a.launcher.cache.ensure = lambda *x: {"x.deb": "/c/x.deb"}
            a.install_agent()
        self.assertEqual(installed, [1])
        self.assertTrue(a.launcher.starts_held())                         # no new start while its unit runs


    def test_a_named_qemu_that_cannot_be_taken_does_not_pull_on_every_beat(self):
        """Item 10: the B7 loop for the named QEMU: /desired every 2 s while a failed install waits."""
        import twinax_agent
        a = agent()
        a.link.reply = {"ok": True, "nq": "9.2-twinax1"}
        with patch.object(twinax_agent.twinaxqemu, "current", lambda: "9.1-twinax1"):
            a.heartbeat()
            self.assertTrue(a.force_pull)
            a.force_pull = False
            a.want_nq = {"version": "9.2-twinax1", "file": "q.tar"}
            for _ in range(3):
                a.heartbeat()
        self.assertFalse(a.force_pull)

    def test_a_probe_asked_while_one_runs_is_asked_again_next_beat(self):
        """Item 16: last_caps was set even when the probe thread was busy: a new QEMU was told 10 minutes late."""
        import caps
        a = agent(probe=caps.probe)
        a.seq, a.caps_busy, a.last_caps = 5, True, -1e9
        a.heartbeat()
        self.assertLess(a.last_caps, 0)

    def test_a_host_tap_made_since_the_last_look_is_looked_at_next_beat(self):
        """12-11 live test: a TAP cloud on a tap made after the last 10-minute look was refused "not on the outside network"
        until the next look. A tap made while a look runs is looked at again once it is done."""
        import caps, twinax_agent, outside
        taps, started, dflt = [["tap0"]], [], ["eno1"]
        a = agent(probe=caps.probe)
        a.seq, a.caps_busy, a.last_caps, a.taps_seen = 5, False, a.clock(), ("tap0", "eno1")
        fake = lambda **k: types.SimpleNamespace(start=lambda: started.append(1))
        with patch.object(outside, "host_taps", lambda *x: list(taps[0])), patch.object(outside, "default_iface", lambda *x: dflt[0]), \
             patch.object(twinax_agent.threading, "Thread", fake):
            a.heartbeat()
            self.assertEqual(started, [])                         # nothing new: the 10-minute look stays where it was
            taps[0] = ["tap0", "tap1"]
            a.caps_busy = True                                     # a look already runs: asked again when it is done
            a.heartbeat()
            self.assertLess(a.last_caps, 0)
            self.assertEqual(a.taps_seen, ("tap0", "eno1"))
            a.caps_busy = False
            a.heartbeat()
            self.assertEqual((started, a.taps_seen), ([1], ("tap0", "tap1", "eno1")))
            a.caps_busy = False
            a.heartbeat()
            self.assertEqual(started, [1])                         # seen: not looked at again on every beat
            taps[0] = ["tap0"]                                     # one gone counts too
            a.heartbeat()
            self.assertEqual(started, [1, 1])
            a.caps_busy = False                                    # the default route moved to a VLAN interface (audit
            dflt[0] = "eno1.10"                                    # 12-14, E2:LIVE-08): Cloud0 offered no more, at once
            a.heartbeat()
            self.assertEqual(started, [1, 1, 1])


class StartsHeld(Base):
    def test_a_launcher_holds_new_starts_while_its_agent_installs(self):
        """Item 9: once the install runs, no new start thread begins (its restart would cut it)."""
        L = self.launcher()
        L.starts_held = lambda: True
        L.reconcile([vpcs()])
        self.assertEqual(self.states(L)[(LAB, 1)], ("starting", "waiting: this machine's agent is being updated"))
        L.starts_held = lambda: False
        L.reconcile([vpcs()])
        self.assertNotEqual(self.states(L)[(LAB, 1)][1], "waiting: this machine's agent is being updated")
        self.assertIsNone(L.starts_held)


class HubAgeing(unittest.TestCase):
    def test_a_hub_ages_nothing_and_learns_nothing(self):
        """Item 17: learning off was set after ensure_veth had brought the port up; a frame between them was kept 300 s."""
        args = l6f_swnet.bridge_args("ethhub")
        self.assertEqual(args[args.index("ageing_time") + 1], "0")
        lines = []
        with patch.object(l6f_swnet, "_batch", lambda run, ip, ns, l: lines.extend(l) or []):
            l6f_swnet.configure({"type": "ethhub", "lab": LAB, "node": 9, "ports": [{"iface": 0}, {"iface": 1}]}, lambda c: (0, ""))
        self.assertEqual(lines[0], "link set dev br0 type bridge ageing_time 0")


if __name__ == "__main__":
    unittest.main()

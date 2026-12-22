"""Cluster plan 6: a machine says it sleeps / reboots / powers off; the server's own sleep and shutdown reach the members
(freeze / stop); long silence stops the devices; memory savers are applied and put back; the watchdog ping."""
import os, socket, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import host, twinax_agent, cluster, clusterstate as cs


class Fs:
    """A tiny /sys + /proc and the commands tune() runs."""
    def __init__(self, files, zram=""):
        self.files, self.zram, self.cmds = dict(files), zram, []

    def read(self, p):
        return self.files.get(p)

    def write(self, p, v):
        if p not in self.files:
            return False
        self.files[p] = "always [madvise] never" if p == host.THP and v == "madvise" else str(v)
        return True

    def run(self, cmd):
        self.cmds.append(cmd)
        if cmd[:2] == ["zramctl", "--noheadings"]:
            return 0, self.zram
        if cmd[:2] == ["zramctl", "--find"]:
            return 0, "/dev/zram0"
        return 0, ""


MEM = "MemTotal:        8000000 kB\nSwapTotal:             0 kB\n"


class Tune(unittest.TestCase):
    def setUp(self):
        self.r = os.path.join(tempfile.mkdtemp(), "restore.json")

    def test_turns_on_what_is_off_and_puts_it_back(self):
        fs = Fs({host.KSM: "0", host.THP: "[always] madvise never", "/proc/meminfo": MEM})
        did = host.tune(self.r, fs.run, fs.read, fs.write, which=lambda c: "/usr/bin/" + c)
        self.assertEqual(did, ["ksm", "thp", "zram"])
        self.assertEqual(fs.files[host.KSM], "1")
        self.assertIn(["zramctl", "--find", "--size", "3906M", "--algorithm", "zstd"], fs.cmds)        # half the RAM
        self.assertIn(["swapon", "-p", "100", "/dev/zram0"], fs.cmds)
        self.assertEqual(host.tune(self.r, Fs({host.KSM: "1", host.THP: "always [madvise] never", "/proc/meminfo": MEM}, "zram0").run,
                                   fs.read, fs.write, which=lambda c: c), [])                          # again: nothing, the original stays recorded
        fs.cmds.clear()
        self.assertEqual(host.untune(self.r, fs.run, fs.write), ["zram", "ksm", "thp"])
        self.assertEqual((fs.files[host.KSM], fs.files[host.THP]), ("0", "always"))
        self.assertEqual(fs.cmds, [["swapoff", "/dev/zram0"], ["zramctl", "--reset", "/dev/zram0"]])
        self.assertEqual(host.untune(self.r, fs.run, fs.write), [])

    def test_what_the_machine_already_has_is_never_touched(self):
        fs = Fs({host.KSM: "1", host.THP: "always [madvise] never", "/proc/meminfo": MEM}, zram="/dev/zram0 zstd 4G")
        self.assertEqual(host.tune(self.r, fs.run, fs.read, fs.write, which=lambda c: c), [])
        self.assertEqual(host.untune(self.r, fs.run, fs.write), [])                                    # not ours: stays

    def test_a_machine_without_these_features_is_skipped(self):
        fs = Fs({})
        self.assertEqual(host.tune(self.r, fs.run, fs.read, fs.write, which=lambda c: None), [])

    def test_down_kind_only_when_the_machine_really_goes_down(self):
        self.assertEqual(host.down_kind(lambda c: (0, "12 reboot.target start waiting")), "reboot")
        self.assertEqual(host.down_kind(lambda c: (0, "9 poweroff.target start waiting\n8 shutdown.target start waiting")), "poweroff")
        self.assertIsNone(host.down_kind(lambda c: (0, "")))                                           # a plain stop, an upgrade

    def test_going_flag_and_watchdog_ping(self):
        p = os.path.join(tempfile.mkdtemp(), "run", "going")
        host.set_going("sleep", p)
        self.assertEqual(host.going(p), "sleep")
        host.set_going("wake", p)
        self.assertIsNone(host.going(p))
        self.assertFalse(host.notify("WATCHDOG=1", env={}))
        path = os.path.join(tempfile.mkdtemp(), "n")
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.bind(path)
            self.assertTrue(host.notify("WATCHDOG=1", env={"NOTIFY_SOCKET": path}))
            self.assertEqual(s.recv(64), b"WATCHDOG=1")


class ConsoleSurvival(unittest.TestCase):
    """How consoles outlive a stop of the recorder is chosen from the systemd version each machine reports."""

    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "twinax-console.service.d", "10-survive-stop.conf")
        self.cmds, self.active = [], set()

    def sh(self, cmd):
        self.cmds.append(list(cmd))
        if cmd[:2] == ["systemctl", "--version"]:
            return 0, self.version
        if cmd[:2] in (["systemctl", "is-active"], ["systemctl", "is-enabled"]):
            return (0 if cmd[2] in self.active else 3), ""
        if cmd[:3] == ["systemctl", "enable", "--now"]:
            self.active.add(cmd[3])
        if cmd[:3] == ["systemctl", "disable", "--now"]:
            self.active.discard(cmd[3])
        return 0, ""

    def test_the_mode_follows_the_version_and_the_recorder_that_is_there(self):
        self.version = "systemd 249 (249.11-0ubuntu3.23)\n+PAM +AUDIT"
        self.assertEqual(host.systemd_version(self.sh), 249)
        self.assertEqual(host.survival_mode(249, "/usr/lib/twinax-agent/bin/x86_64/twinax-console"), "holder")
        self.assertEqual(host.survival_mode(253, "/x"), "holder")
        self.assertEqual(host.survival_mode(254, "/x"), "preserve")
        self.assertEqual(host.survival_mode(257, "/x"), "preserve")
        self.assertEqual(host.survival_mode(257, None), "none")             # the Python recorder: its devices dial again
        self.assertEqual(host.survival_mode(None, "/x"), "none")            # no systemd to ask

    def test_a_new_systemd_is_told_to_keep_the_store_and_gets_no_holder(self):
        self.assertTrue(host.console_survival("preserve", self.sh, path=self.path))
        self.assertIn("FileDescriptorStorePreserve=yes", open(self.path).read())
        self.assertIn(["systemctl", "daemon-reload"], self.cmds)
        self.assertEqual(self.active, set())
        self.cmds.clear()
        self.assertFalse(host.console_survival("preserve", self.sh, path=self.path))      # again: nothing to do, nothing reloaded
        self.assertNotIn(["systemctl", "daemon-reload"], self.cmds)

    def test_an_old_systemd_gets_the_holder_and_the_recorder_is_pointed_at_it(self):
        self.assertTrue(host.console_survival("holder", self.sh, path=self.path))
        text = open(self.path).read()
        self.assertIn(f"Environment=TWINAX_CONSOLE_HOLD={host.HOLD_SOCK}", text)
        self.assertIn(f"Wants={host.HOLD_UNIT}", text)
        self.assertNotIn("FileDescriptorStorePreserve", text)               # a setting this systemd does not know
        self.assertEqual(self.active, {host.HOLD_UNIT})
        self.assertFalse(host.console_survival("holder", self.sh, path=self.path))
        self.assertTrue(host.console_survival("preserve", self.sh, path=self.path))        # the machine was upgraded: the holder goes
        self.assertEqual(self.active, set())

    def test_removal_takes_the_drop_in_and_the_holder_away(self):
        host.console_survival("holder", self.sh, path=self.path)
        self.assertTrue(host.console_survival("none", self.sh, path=self.path))
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(self.active, set())
        self.assertFalse(host.console_survival("none", self.sh, path=self.path))


class IolCap(unittest.TestCase):
    def test_a_machine_runs_iol_only_with_a_32_bit_loader_its_libgcc_and_both_native_helpers(self):
        import caps
        d = tempfile.mkdtemp()
        loader, gcc = os.path.join(d, "ld-linux.so.2"), (os.path.join(d, "libgcc_s.so.1"),)
        self.assertFalse(caps._iol(loader, d, gcc))
        open(loader, "w").close()
        for b in ("twinax-iol", "twinax-console"):
            open(os.path.join(d, b), "w").close(); os.chmod(os.path.join(d, b), 0o755)
        self.assertFalse(caps._iol(loader, d, gcc))                    # the loader and the helpers, but no 32-bit libgcc_s
        with open(gcc[0], "wb") as f:
            f.write(b"\x7fELF\x02")
        self.assertFalse(caps._iol(loader, d, gcc))                    # the 64-bit one is no use to it
        with open(gcc[0], "wb") as f:
            f.write(b"\x7fELF\x01")
        self.assertTrue(caps._iol(loader, d, gcc))
        os.remove(loader)
        self.assertFalse(caps._iol(loader, d, gcc))                    # a machine that cannot start 32-bit programs
        os.remove(os.path.join(d, "twinax-iol")); open(loader, "w").close()
        self.assertFalse(caps._iol(loader, d, gcc))                    # no runner for this processor
        self.assertIn("iol", caps.probe())


class HostId(unittest.TestCase):
    def test_the_host_id_in_use_is_written_once_and_removed_with_the_agent(self):
        d = tempfile.mkdtemp()
        r, path = os.path.join(d, "restore.json"), os.path.join(d, "hostid")
        self.assertEqual(host.pin_hostid(r, lambda c: (0, "a8c0de64"), path), "a8c0de64")
        self.assertEqual(open(path, "rb").read(), bytes.fromhex("64dec0a8") if sys.byteorder == "little" else bytes.fromhex("a8c0de64"))
        self.assertIsNone(host.pin_hostid(r, lambda c: (0, "4b644d18"), path))          # already fixed: a drifted value never replaces it
        self.assertIn("host id", host.untune(r, lambda c: (0, ""), lambda p, v: True))
        self.assertFalse(os.path.exists(path))

    def test_a_file_that_was_there_or_an_unreadable_id_is_left_alone(self):
        d = tempfile.mkdtemp()
        r, path = os.path.join(d, "restore.json"), os.path.join(d, "hostid")
        open(path, "wb").write(b"\x01\x02\x03\x04")
        self.assertIsNone(host.pin_hostid(r, lambda c: (0, "a8c0de64"), path))
        self.assertEqual(host.untune(r, lambda c: (0, ""), lambda p, v: True), [])        # not ours: stays
        self.assertTrue(os.path.exists(path))
        os.remove(path)
        for bad in ("", "00000000", "not-hex"):
            self.assertIsNone(host.pin_hostid(r, lambda c: (0, bad), path))
        self.assertFalse(os.path.exists(path))


class NotifySocket(unittest.TestCase):
    def test_importing_the_module_never_takes_the_service_managers_socket_from_its_process(self):
        """The server imports host.py for its helpers: its own READY and watchdog messages must still find the socket."""
        import importlib, subprocess
        code = ("import os, sys; sys.path.insert(0, %r); import host; print(os.environ.get('NOTIFY_SOCKET')); "
                "host.keep_notify_socket(); print(os.environ.get('NOTIFY_SOCKET'), host._SOCKET)") % os.path.dirname(host.__file__)
        out = subprocess.run([sys.executable, "-c", code], env={**os.environ, "NOTIFY_SOCKET": "/run/x"}, capture_output=True, text=True).stdout.split()
        self.assertEqual(out, ["/run/x", "None", "/run/x"])       # still there after the import; the agent's own call takes it


class ReservePorts(unittest.TestCase):
    """Console ports are kept out of the kernel's choice for outgoing connections (a move failed on one, 2026-11-25)."""

    def setUp(self):
        self.r = os.path.join(tempfile.mkdtemp(), "restore.json")
        self.files = {host.PORT_RANGE: "32768\t60999", host.PORT_RESERVED: ""}
        self.read = lambda p: self.files.get(p)
        self.write = lambda p, v: (self.files.__setitem__(p, str(v).strip()), True)[1]

    def test_the_span_is_reserved_once_and_put_back(self):
        self.assertEqual(host.reserve_ports(self.r, 32768, 34815, self.read, self.write), "32768-34815")
        self.assertEqual(self.files[host.PORT_RESERVED], "32768-34815")
        self.assertIsNone(host.reserve_ports(self.r, 32768, 34815, self.read, self.write))        # already there: nothing written
        self.assertEqual(host.untune(self.r, lambda c: (0, ""), self.write), ["reserved ports"])
        self.assertEqual(self.files[host.PORT_RESERVED], "")

    def test_what_the_admin_reserved_stays_and_comes_back(self):
        self.files[host.PORT_RESERVED] = "8080,40000-40010"
        host.reserve_ports(self.r, 32768, 34815, self.read, self.write)
        self.assertEqual(self.files[host.PORT_RESERVED], "8080,40000-40010,32768-34815")
        host.reserve_ports(self.r, 32768, 36000, self.read, self.write)                           # the span grew (a new tenant)
        self.assertEqual(self.files[host.PORT_RESERVED], "8080,40000-40010,32768-34815,32768-36000")
        host.untune(self.r, lambda c: (0, ""), self.write)
        self.assertEqual(self.files[host.PORT_RESERVED], "8080,40000-40010")

    def test_only_the_part_inside_the_automatic_range_and_never_most_of_it(self):
        self.files[host.PORT_RANGE] = "40000 60999"
        self.assertIsNone(host.reserve_ports(self.r, 32768, 34815, self.read, self.write))        # below the automatic range: nothing to do
        self.files[host.PORT_RANGE] = "32768 60999"
        self.assertIsNone(host.reserve_ports(self.r, 32768, 60999, self.read, self.write))        # never more than half of it
        self.assertEqual(host.reserve_ports(self.r, 20000, 33000, self.read, self.write), "32768-33000")
        self.files.pop(host.PORT_RESERVED)
        self.assertIsNone(host.reserve_ports(self.r, 32768, 34815, self.read, self.write))        # a kernel without the setting


class Launcher:
    threaded = False

    def __init__(self):
        self.calls = []

    def freeze(self, on):
        self.calls.append(("freeze", on))

    def park(self, why, sync=False):
        self.calls.append(("park", why, sync))

    def unpark(self, why):
        self.calls.append(("unpark", why))


class Link:
    def __init__(self):
        self.reply, self.bodies, self.up = {"ok": True}, [], True

    def post(self, path, body):
        if not self.up:
            raise ConnectionError("down")
        self.bodies.append(body)
        return dict(self.reply)


def agent(link, clock):
    d = tempfile.mkdtemp()
    open(os.path.join(d, "id"), "w").write("abc123")
    a = twinax_agent.Agent(d, link=link, sleep=lambda s: None, clock=clock, probe=lambda: {}, resources=lambda: {})
    a.launcher = Launcher()
    return a


class Hold(unittest.TestCase):
    def setUp(self):
        self.t = [0.0]
        self.link = Link()
        self.a = agent(self.link, lambda: self.t[0])

    def test_the_servers_sleep_freezes_and_its_wake_thaws(self):
        self.a.heartbeat()
        self.assertEqual(self.a.launcher.calls, [("freeze", False)])           # the first word is always applied: nothing stays frozen by an old agent
        self.link.reply = {"ok": True, "frozen": True}
        self.a.heartbeat(); self.a.heartbeat()
        self.link.reply = {"ok": True}
        self.a.heartbeat()
        self.assertEqual(self.a.launcher.calls[1:], [("freeze", True), ("freeze", False)])

    def test_the_servers_shutdown_stops_the_devices_once_with_a_last_copy(self):
        self.link.reply = {"ok": True, "park": "the server was shut down"}
        self.a.heartbeat(); self.a.heartbeat()
        self.assertEqual([c for c in self.a.launcher.calls if c[0] == "park"], [("park", "the server was shut down", True)])

    def test_the_servers_return_after_its_shutdown_starts_the_parked_devices_again(self):
        """12-03 (Y6 rerun): parked by the shutdown, the member's device stayed down after the master's reboot. The unpark
        runs in sync(), right after a fresh /desired and before the reconcile (Fable 12-03, item 3)."""
        self.link.reply = {"ok": True, "park": "the server was shut down"}
        self.a.heartbeat()
        self.link.reply = {"ok": True}
        self.a.heartbeat(); self.a.heartbeat()
        self.assertEqual(self.a.unpark_why, "the server was shut down")
        self.assertTrue(self.a.force_pull)
        self.assertFalse([c for c in self.a.launcher.calls if c[0] == "unpark"])      # not on the heartbeat's thread
        order = []
        self.a.launcher.unpark = lambda why: order.append(("unpark", why))
        self.a.launcher.reconcile = lambda devices, wipe=(), labs=None: order.append(("reconcile", len(devices)))
        self.a.link.get = lambda path: order.append(("pull", path)) or {"v": 7, "devices": [], "labs": []}
        self.a.peers = lambda: []
        self.a.launcher.report = lambda *a, **k: []
        self.a.send_report = lambda *a, **k: None
        self.a.sync()
        self.assertEqual(order, [("pull", "/desired"), ("unpark", "the server was shut down"), ("reconcile", 0)])
        self.assertIsNone(self.a.unpark_why)

    def test_a_park_arriving_again_cancels_an_unpark_not_yet_done(self):
        self.link.reply = {"ok": True, "park": "the server was shut down"}
        self.a.heartbeat()
        self.link.reply = {"ok": True}
        self.a.heartbeat()
        self.link.reply = {"ok": True, "park": "the server was shut down"}
        self.a.heartbeat()
        self.assertIsNone(self.a.unpark_why)

    def test_no_copies_while_the_master_says_no_other_machine_could_use_them(self):
        """Second pass 12-08, P-13: the master's heartbeat answer `copy: False` (its own agent, alone): no disk or file
        copy, periodic or at a stop; any other answer: copies as before."""
        self.a.desired = {"devices": [{"lab": "L", "node": 1, "type": "iol"}]}
        self.link.reply = {**self.link.reply, "copy": False}
        self.a.heartbeat()
        self.assertFalse(self.a.copy_on)
        self.assertEqual(self.a.data_devices(), [])
        self.assertEqual(self.a.sync_devices(), [])
        self.link.reply = {k: v for k, v in self.link.reply.items() if k != "copy"}
        self.a.heartbeat()
        self.assertTrue(self.a.copy_on)

    def test_the_servers_own_agent_never_parks_while_the_service_is_silent(self):
        """Second pass 12-08, P-12 (the lead's answer to question 15): a member parks when its server is silent, because
        the server may meanwhile start a device elsewhere; a server that is down starts nothing. Its own agent's devices
        run on, as they did before the migration."""
        import pairing
        from unittest import mock
        with mock.patch.object(pairing, "LISTEN", pairing.PORT + 1):
            self.a.last_ok = -1e9                                      # not heard for far longer than the rule's time
            self.assertFalse(self.a.silent())
            self.assertFalse(self.a.parked)

    def test_after_a_silent_park_the_devices_wait_for_the_user(self):
        self.a.heartbeat()
        self.link.up = False
        self.t[0] = 601
        self.assertTrue(self.a.silent())
        self.link.up = True
        self.a.heartbeat()
        self.assertFalse([c for c in self.a.launcher.calls if c[0] == "unpark"])

    def test_ten_minutes_of_silence_stop_the_devices_thirty_when_the_server_sleeps(self):
        self.a.heartbeat()
        self.link.up = False
        self.t[0] = 599
        self.a.heartbeat(); self.assertFalse(self.a.silent())
        self.t[0] = 601
        self.assertTrue(self.a.silent()); self.assertFalse(self.a.silent())    # once
        self.assertEqual(self.a.launcher.calls[-1][0], "park")
        self.assertIn("10 minutes", self.a.launcher.calls[-1][1])
        b = agent(Link(), lambda: self.t[0])
        b.link.reply = {"ok": True, "frozen": True}
        b.heartbeat()
        b.link.up = False
        self.t[0] += 1700
        self.assertFalse(b.silent())                                           # asleep: frozen devices wait 30 minutes
        self.t[0] += 200
        self.assertTrue(b.silent())
        self.assertIn("asleep", b.launcher.calls[-1][1])

    def test_the_heartbeat_carries_this_machines_own_word(self):
        with mock.patch.object(host, "going", lambda: "reboot"):
            self.a.heartbeat()
        self.a.heartbeat()
        self.assertEqual([b.get("going") for b in self.link.bodies], ["reboot", None])

    def test_a_clock_far_off_the_servers_is_reported(self):
        self.link.reply = {"ok": True, "now": self.a.wall() - 300}
        self.a.heartbeat()
        self.assertIn("300 s off", " ".join(self.a.selfcheck()))


class Master(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.now = [1000.0]
        self.ctl = cluster.Controller(os.path.join(self.tmp, "m"), now=lambda: self.now[0], sleep=lambda s: None)
        self.ctl.store.upsert(cs.Member(id="m1", name="sat", addr="10.0.0.2", state="healthy", last_seen=1000.0))

    def beat(self, **extra):
        self.seq = getattr(self, "seq", 0) + 1
        return self.ctl.heartbeat("m1", {"id": "m1", "boot": "b", "seq": self.seq, "rtt_ms": 1, "loss_pct": 0, "res": {}, **extra})

    def test_a_member_that_says_it_sleeps_or_goes_down_shows_so(self):
        for why, state in (("sleep", "sleeping"), ("reboot", "rebooting"), ("poweroff", "powered_off")):
            self.assertEqual(self.beat(going=why)["state"], state)
        self.assertEqual(self.beat()["state"], "healthy")                      # awake again: an ordinary heartbeat

    def test_a_reboot_that_never_comes_back_is_offline(self):
        self.beat(going="reboot")
        self.assertEqual(cs.tick(self.ctl.store, 1000 + cs.REBOOT_WAIT_S - 1), [])
        self.assertEqual(cs.tick(self.ctl.store, 1000 + cs.REBOOT_WAIT_S + 1), [("m1", "rebooting", "offline")])

    def test_the_servers_own_sleep_and_shutdown_ride_on_every_reply(self):
        d = os.path.join(self.tmp, "run")
        os.makedirs(d)
        self.assertEqual(self.ctl.hold(d), {})
        open(os.path.join(d, "sleeping"), "w").close()
        self.assertEqual(self.ctl.hold(d), {"frozen": True})
        open(os.path.join(d, "down"), "w").close()
        self.assertIn("shut down", self.ctl.hold(d)["park"])
        with mock.patch.object(cluster, "HOLD_DIR", d):
            self.assertIn("park", self.beat())


if __name__ == "__main__":
    unittest.main()


class Pressure(unittest.TestCase):
    """What the ordered start goes by (engine step 5c): the kernel's own figure, or None where it keeps none."""
    def test_some_avg10_is_read_and_a_kernel_without_it_gives_none(self):
        import caps, tempfile
        d = tempfile.mkdtemp()
        open(os.path.join(d, "cpu"), "w").write("some avg10=12.50 avg60=3.10 avg300=1.00 total=123\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        open(os.path.join(d, "memory"), "w").write("garbage\n")
        self.assertEqual(caps.pressure("cpu", d), 12.5)
        self.assertIsNone(caps.pressure("memory", d))
        self.assertIsNone(caps.pressure("io", d))
        r = caps.resources()
        self.assertIn("psi_cpu", r); self.assertGreaterEqual(r["cpus"], 1)

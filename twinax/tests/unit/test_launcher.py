import copy, json, os, re, shutil, subprocess, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # never the real twinax QEMU a member agent installed here
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import images, launcher, twinax_agent, net

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
PEER, PEER2 = "192.0.2.9", "192.0.2.10"
VNI = 9580247


def vios(remotes=(PEER,), **kw):
    e = {"lab": LAB, "node": 2, "name": "switch", "type": "qemu", "image": "viosl2-15.2", "cpu": 1, "ram": 1024, "ethernet": 2,
         "console": "telnet", "console_port": 32898,
         "qemu": {"arch": "x86_64", "nic": "e1000", "options": "-machine type=pc,accel=kvm -serial mon:stdio -nographic -no-user-config -nodefaults -rtc base=utc -cpu host",
                  "disks": [{"file": "virtioa.qcow2", "if": "virtio", "index": 0, "cdrom": False, "size": 44938752}]},
         "ports": [{"iface": 0, "mac": "00:50:01:00:02:00", "net_vni": VNI, "net_remotes": list(remotes)},
                   {"iface": 1, "mac": "00:50:01:00:02:01", "net_vni": None, "net_remotes": []}]}
    e.update(kw)
    return e


def vpcs():
    return {"lab": LAB, "node": 1, "name": "VPC", "type": "vpcs", "image": "", "cpu": 1, "ram": 0, "ethernet": 1, "console": "telnet",
            "console_port": 32897, "qemu": None, "ports": [{"iface": 0, "mac": "00:50:01:00:01:00", "net_vni": VNI, "net_remotes": []}]}


class Host:
    """A fake machine: systemd units, network devices, MTUs, pings. Records every command."""

    def __init__(self):
        self.cmds, self.units, self.mtu, self.fdb = [], {}, {"eth0": 1500}, {}
        self.links = {"lo", "eth0", "docker0"}
        self.ping_ok = {}
        self.stopped = []
        self.packed, self.measure, self.convert_fails, self.backing = 0, 100 << 20, False, {}
        self.makes_own_taps = False

    def count(self, *prefix):
        return sum(1 for c in self.cmds if c[:len(prefix)] == list(prefix))

    def run(self, cmd):
        c = list(cmd)
        self.cmds.append(c)
        if c[0] == "systemd-run":
            argv, gate = [w.replace("$$", "$") for w in c[c.index("--") + 2:]], None      # as systemd hands them over
            if argv[:2] == ["sh", "-c"] and 'exec "$@"' in argv[2]:          # a unit that waits for its start word: what it will run
                gate, argv = argv[3], argv[4:]
            self.units[c[c.index("--unit") + 1]] = {"cmd": c, "argv": argv, "gate": gate}
            if self.makes_own_taps and argv[0].startswith("qemu-system"):    # a QEMU that is running makes the taps it was told of
                self.links |= {a.split("ifname=")[1].split(",")[0] for a in argv if a.startswith("tap,") and "ifname=" in a}
            return 0, ""
        if c[:2] == ["systemctl", "show"]:
            blocks = [f"Id={n}.service\nActiveState=active" for n in self.units] + ["Id=twinax-agent.service\nActiveState=active", "Id=twinax-bad.service\nActiveState=inactive"]
            return 0, "\n\n".join(blocks) + "\n"
        if c[:2] == ["systemctl", "is-active"]:
            return (0 if c[-1].removesuffix(".service") in self.units else 3), ""
        if c[:2] == ["systemctl", "stop"]:
            name = c[2].removesuffix(".service")
            self.stopped.append(name)
            self.units.pop(name, None)
            return 0, ""
        if c[:2] == ["qemu-img", "check"]:
            return 0, json.dumps({"compressed-clusters": self.packed})
        if c[:2] == ["qemu-img", "measure"]:
            return 0, json.dumps({"required": self.measure})
        if c[:2] == ["qemu-img", "convert"]:
            if self.convert_fails:
                return 1, "No space left on device"
            open(c[-1], "w").close()
            return 0, ""
        if c[:2] == ["qemu-img", "info"]:
            return 0, json.dumps({"format": "qcow2", **({"backing-filename": self.backing[c[-1]]} if c[-1] in self.backing else {})})
        if c[:2] == ["qemu-img", "create"]:
            open(c[-1], "w").close()
            return 0, ""
        if c[0] == "ping":
            size = int(c[c.index("-s") + 1]) if "-s" in c else 56
            if self.ping_ok.get((c[-1], size), size == 56 and (c[-1], "any") in self.ping_ok):
                return 0, "2 packets transmitted, 2 received\nrtt min/avg/max/mdev = 0.500/0.800/1.000/0.100 ms\n"
            return 1, "ping: local error: message too long"
        if c[:3] == ["ip", "-o", "link"] and c[3:4] == ["show"]:
            if c[4:5] == ["dev"]:
                return (0, f"2: {c[5]}: <UP> mtu {self.mtu.get(c[5], 1500)} qdisc") if c[5] in self.links else (1, "")
            return 0, "\n".join(f"{i}: {n}{'@NONE' if n.startswith('nx') else ''}: <UP> mtu {self.mtu.get(n, 1500)} qdisc" for i, n in enumerate(sorted(self.links), 1)) + "\n"
        if c[:5] == ["ip", "-4", "-o", "route", "get"]:
            return 0, f"{c[5]} via 192.0.2.1 dev eth0 src 192.0.2.2 uid 0\n"
        if c[:2] == ["bridge", "fdb"]:
            to = self.fdb.setdefault(c[c.index("dev") + 1], [])
            if c[2] == "show":
                return 0, "".join(f"00:00:00:00:00:00 dst {d} self permanent\n" for d in to)
            if (c[-1] in to) != (c[2] == "append"):      # the kernel takes one that is there already (test_tunnels.Fake)
                (to.append if c[2] == "append" else to.remove)(c[-1])
            return 0, ""
        if c[:3] == ["ip", "tuntap", "add"]:
            self.links.add(c[4])
        elif c[:3] == ["ip", "link", "add"]:
            self.links.add(c[4] if c[3] == "name" else c[3])
        elif c[:3] == ["ip", "link", "del"]:
            self.links.discard(c[4])
        elif c[:3] == ["ip", "link", "set"] and "mtu" in c:
            self.mtu[c[c.index("dev") + 1]] = int(c[c.index("mtu") + 1])
        return 0, ""


class Cache:
    def __init__(self, root, fail=None, gate=None):
        self.root, self.fail, self.gate, self.calls = root, fail, gate, 0

    def ensure(self, kind, image, files):
        self.calls += 1
        if self.gate:
            self.gate.wait(5)
        if self.fail:
            raise self.fail
        d = os.path.join(self.root, kind, image)
        os.makedirs(d, exist_ok=True)
        return {f["file"]: os.path.join(d, f["file"]) for f in files}

    def progress(self):
        return {}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.host = Host()
        self.busy, self.up = set(), True
        os.environ["TWINAX_AGENT_DIR"] = self.tmp
        self.addCleanup(os.environ.pop, "TWINAX_AGENT_DIR", None)
        # never the real twinax QEMU of this machine, whichever module set twinaxqemu.ROOT or imported it first (the setdefault
        # above is read once, at twinaxqemu's import: test_bench_gate imported it before, and the 12 QEMU tests failed)
        p = patch.object(launcher.twinaxqemu, "ROOT", "/nonexistent-twinax-qemu")
        p.start()
        self.addCleanup(p.stop)
        # nor this machine's free space: the reserve is 2 GiB and the tests' folder is a tmpfs that may hold less (12-03: two
        # uncompressed-copy tests failed when /tmp had 2.1 GiB free); the test that wants "no room" asks for 2**60 bytes
        p = patch.object(launcher, "PLAIN_ROOM", 0)
        p.start()
        self.addCleanup(p.stop)

    def launcher(self, cache=None, threaded=False):
        return launcher.Launcher(self.tmp, cache or Cache(self.tmp), run=self.host.run, port_free=lambda p: p not in self.busy,
                                 port_open=lambda p: self.up, threaded=threaded)

    def states(self, L):
        return {(r["lab"], r["node"]): (r["state"], r["reason"]) for r in L.report()}

    def wd(self, node=2):
        return os.path.join(self.tmp, "labs", LAB, str(node))


class Commands(Base):
    def test_qemu_command_golden_for_a_vios_l2(self):
        L = self.launcher()
        L.reconcile([vios()])
        argv = self.host.units["twinax-9858adcd-2"]["argv"]
        self.assertEqual(argv, [
            "qemu-system-x86_64", "-name", "guest=switch", "-m", "1024", "-smp", "1",
            "-machine", "type=pc,accel=kvm,smm=off", "-no-user-config", "-nodefaults", "-rtc", "base=utc", "-cpu", "host",   # template options, minus -serial/-nographic
            "-display", "none", "-monitor", "none", "-serial", "telnet:0.0.0.0:32898,server,nowait",
            "-qmp", f"unix:{self.wd()}/qmp.sock,server=on,wait=off",
            "-qmp", f"unix:{self.wd()}/copy-qmp.sock,server=on,wait=off",      # the disk copies' own (12-11)
            "-drive", f"file={self.wd()}/virtioa.qcow2,if=none,id=twinaxd0,media=disk,format=qcow2,node-name=nd0",
            "-netdev", "tap,id=nt0,ifname=nt9858adcd0200,script=no,downscript=no", "-device", "e1000,netdev=nt0,mac=00:50:01:00:02:00",
            "-netdev", "tap,id=nt1,ifname=nt9858adcd0201,script=no,downscript=no", "-device", "e1000,netdev=nt1,mac=00:50:01:00:02:01",
            "-object", "iothread,id=twinaxio", "-device", "virtio-blk-pci,drive=twinaxd0,iothread=twinaxio"])      # the disk's own thread; after the cards:
                                                                                                             # the address `if=virtio` gave it
    def start_with(self, how, entry=None):
        """One QEMU device started the given way -> (commands in order, index of the unit's start, the unit, words said)."""
        said = []
        self.host.cmds.clear(); self.host.units.clear(); self.host.links = {"lo", "eth0", "docker0"}
        self.host.makes_own_taps = how == "own"
        with patch.object(launcher, "QEMU_START", how):
            L = self.launcher()
            L._go = lambda gate, wait_s=0.0: said.append((gate, len(self.host.cmds))) or True
            L.reconcile([entry or vios()])
        cmds = list(self.host.cmds)
        return cmds, next(i for i, c in enumerate(cmds) if c[0] == "systemd-run"), self.host.units.get("twinax-9858adcd-2"), said, L

    def test_qemu_never_runs_while_one_of_its_taps_is_being_made(self):
        """Bug F1: the unit was started and `ip tuntap add` ran right after, so QEMU's claim on a tap could land while ip
        held it ("Device or resource busy", the device dead at its start). Whatever the way of starting, from the moment
        QEMU can run no tap of its own is made by anything else."""
        for how in launcher.QEMU_STARTS:
            cmds, started, unit, said, L = self.start_with(how)
            runs_from = said[0][1] if unit["gate"] else started          # a unit that waits runs QEMU only once its word is said
            made = [i for i, c in enumerate(cmds) if c[:3] == ["ip", "tuntap", "add"]]
            self.assertEqual([i for i in made if i >= runs_from], [], how)
            self.assertEqual(self.states(L)[(LAB, 2)][0], "starting", how)
            self.assertIn(["ip", "link", "set", "dev", "nt9858adcd0200", "master", f"nb{VNI}"], cmds, how)        # and it is on its network
            self.assertIn(["ip", "link", "set", "dev", "nt9858adcd0201", "up"], cmds, how)

    def test_the_three_ways_of_starting_a_qemu_device(self):
        cmds, started, unit, said, _ = self.start_with("gate")           # the unit first (the service manager is not kept waiting
        made = [i for i, c in enumerate(cmds) if c[:3] == ["ip", "tuntap", "add"]]      # behind new interfaces), QEMU held until they are there
        self.assertTrue(len(made) == 2 and min(made) > started)
        self.assertEqual([g for g, _ in said], [os.path.join(self.wd(), "go")])
        self.assertEqual(unit["argv"][0], "qemu-system-x86_64")
        cmds, started, unit, said, _ = self.start_with("wire")           # the taps first, then the unit, no word
        made = [i for i, c in enumerate(cmds) if c[:3] == ["ip", "tuntap", "add"]]
        self.assertTrue(len(made) == 2 and max(made) < started and not said and unit["gate"] is None)
        cmds, started, unit, said, _ = self.start_with("own")            # QEMU makes them: nothing else does
        self.assertEqual([c for c in cmds if c[:3] == ["ip", "tuntap", "add"]], [])
        self.assertTrue(not said and unit["gate"] is None)
        self.assertEqual(launcher.Launcher._start_of({**vios(), "incoming": True}), "wire")      # the target of a live move: on its networks first
        self.assertIn(launcher.QEMU_START, launcher.QEMU_STARTS)

    def test_a_qemu_that_makes_no_tap_is_a_failed_start_with_its_reason(self):
        self.host.makes_own_taps = False
        with patch.object(launcher, "QEMU_START", "own"), patch.object(launcher, "OWN_TAPS_S", 0.05):
            L = self.launcher()
            L.reconcile([vios()])
        state, reason = self.states(L)[(LAB, 2)]
        self.assertEqual(state, "failed")
        self.assertIn("did not make its network interfaces (nt9858adcd0200, nt9858adcd0201)", reason)
        self.assertIn("twinax-9858adcd-2", self.host.stopped)              # nothing of it is left running

    def test_any_other_kind_is_wired_first(self):
        self.host.cmds.clear()
        L2 = self.launcher()
        L2.reconcile([vpcs()])                                                 # any other kind: its interface first
        cmds = self.host.cmds
        self.assertLess(next(i for i, c in enumerate(cmds) if c[:3] == ["ip", "tuntap", "add"]), next(i for i, c in enumerate(cmds) if c[0] == "systemd-run"))

    def test_smm_is_switched_off_only_where_nothing_else_is_asked(self):
        f = launcher.smm_off
        self.assertEqual(f(["-machine", "type=pc-i440fx-10.2,accel=kvm", "-cpu", "host"]), ["-machine", "type=pc-i440fx-10.2,accel=kvm,smm=off", "-cpu", "host"])
        self.assertEqual(f(["-M", "q35", "-enable-kvm"]), ["-M", "q35,smm=off", "-enable-kvm"])
        for keep in (["-machine", "type=pc,accel=kvm,smm=on"],                                   # it says what it wants
                     ["-machine", "type=pc,accel=tcg"],                                          # no KVM: nothing to save
                     ["-machine", "type=q35,accel=kvm", "-drive", "if=pflash,file=OVMF_CODE.fd"],   # UEFI firmware: secure boot needs it
                     ["-cpu", "host", "-enable-kvm"]):                                           # no machine option to add it to
            self.assertEqual(f(keep), keep)
        e = vios()
        e["qemu"]["arch"] = "aarch64"
        self.assertNotIn("smm=off", " ".join(launcher.qemu_command(e, {"virtioa.qcow2": "/a"})))   # not an x86 machine

    def test_disks_keep_their_order_and_only_virtio_ones_get_the_thread(self):
        e = vios()
        e["qemu"]["disks"] = [{"file": "b.qcow2", "if": "virtio", "index": 1, "cdrom": False}, {"file": "a.qcow2", "if": "virtio", "index": 0, "cdrom": False},
                              {"file": "c.qcow2", "if": "ide", "index": 0, "cdrom": False}, {"file": "cd.iso", "if": "ide", "index": 0, "cdrom": True}]
        argv = launcher.qemu_command(e, {"a.qcow2": "/a", "b.qcow2": "/b", "c.qcow2": "/c", "cd.iso": "/cd"}, "/wd")
        devs = [a for a in argv if a.startswith("virtio-blk-pci")]
        self.assertEqual(devs, ["virtio-blk-pci,drive=twinaxd0,iothread=twinaxio", "virtio-blk-pci,drive=twinaxd1,iothread=twinaxio"])    # in the order given, as `if=virtio` did
        self.assertEqual(argv.count("iothread,id=twinaxio"), 1)
        self.assertGreater(argv.index(devs[0]), max(i for i, a in enumerate(argv) if a.startswith("e1000")))
        self.assertIn("file=/c,if=ide,index=0,media=disk,format=qcow2,node-name=nd2", argv)                                         # not a virtio disk: as it was
        self.assertIn("file=/b,if=none,id=twinaxd0,media=disk,format=qcow2,node-name=nd0", argv)                                      # the sync's node names are unchanged
        with patch.object(launcher, "DISK_THREAD", False):
            old = launcher.qemu_command(e, {"a.qcow2": "/a", "b.qcow2": "/b", "c.qcow2": "/c", "cd.iso": "/cd"}, "/wd")
        self.assertIn("file=/a,if=virtio,index=0,media=disk,format=qcow2,node-name=nd1", old)
        self.assertNotIn("-object", old)

    def test_vpcs_command_golden(self):
        """EVE-NG's VPCS, started EVE-NG's way (user, 2026-11-30)."""
        L = self.launcher()
        with patch.object(launcher, "VPCS_BIN", "vpcs"):
            L.reconcile([vpcs()])
        self.assertEqual(self.host.units["twinax-9858adcd-1"]["argv"], ["vpcs", "-m", "1", "-N", "VPC", "-i", "1", "-p", "32897", "-e", "-d", "nt9858adcd0100"])

    def test_unit_is_transient_limited_and_logs_to_the_workdir(self):
        L = self.launcher()
        L.reconcile([vios(ram=2048, cpu=2)])
        cmd = self.host.units["twinax-9858adcd-2"]["cmd"]
        self.assertEqual(cmd[:2], ["systemd-run", "--unit"])
        for want in ("--collect", "-p", "MemoryMax=2560M", "CPUQuota=300%", f"--working-directory={self.wd()}"):
            self.assertIn(want, cmd)
        self.assertEqual(self.wd(), os.path.join(self.tmp, "labs", LAB, "2"))
        self.assertTrue(any(a.startswith("StandardOutput=append:") and a.endswith("wrapper.txt") for a in cmd))

    def test_the_freeze_verb_is_applied_once_per_change_and_reported(self):
        L = self.launcher()
        L.reconcile([vpcs()])                                                    # started
        L.reconcile([vpcs()])                                                    # running: nobody froze it, no call to systemd for that
        self.assertEqual(self.host.count("systemctl", "freeze") + self.host.count("systemctl", "thaw"), 0)
        L.reconcile([{**vpcs(), "frozen": True}])
        L.reconcile([{**vpcs(), "frozen": True}])
        self.assertEqual(self.host.count("systemctl", "freeze", "twinax-9858adcd-1.service"), 1)
        self.assertTrue(L.report()[0].get("frozen"))
        L.reconcile([vpcs()])
        self.assertEqual(self.host.count("systemctl", "thaw", "twinax-9858adcd-1.service"), 1)
        self.assertNotIn("frozen", L.report()[0])
        L.reconcile([{**vpcs(), "frozen": True}])
        L.freeze(False)                                                          # the master's wake thaws every device...
        L.reconcile([{**vpcs(), "frozen": True}])                                # ...and the user's freeze is applied again
        self.assertEqual(self.host.count("systemctl", "freeze", "twinax-9858adcd-1.service"), 3)

    def test_the_masters_sleep_freeze_is_kept_and_a_stop_thaws_first(self):
        """Review items 3 and 9: the next pass thawed every device 2 s after the master said it sleeps; a frozen device's last
        disk copy (QMP) waited on a QEMU that could not answer."""
        L = self.launcher()
        L.reconcile([vpcs()])
        L._kernel_frozen = lambda k: True                                         # what the kernel says once the sleep froze them
        L.freeze(True)
        L.reconcile([vpcs()])
        L.reconcile([vpcs()])
        self.assertEqual(self.host.count("systemctl", "thaw"), 0)                 # asleep: stays frozen
        L.reconcile([])                                                           # stopped while frozen
        self.assertLess(next(i for i, c in enumerate(self.host.cmds) if c[:2] == ["systemctl", "thaw"]),
                        next(i for i, c in enumerate(self.host.cmds) if c[:2] == ["systemctl", "stop"]))
        L.freeze(False)
        L._kernel_frozen = lambda k: False
        L.reconcile([vpcs()])
        self.assertFalse(L.asleep)

    def test_a_device_that_ends_while_the_machine_shuts_down_is_not_a_crash(self):
        """Review item 2: during a reboot the device units stop before the agent; said "failed", the master dropped them
        and the boot did not start them again."""
        L = self.launcher()
        L.reconcile([vpcs()])
        L.reconcile([vpcs()])
        real = self.host.run
        self.host.units.clear()                                                   # its unit ended with the shutdown
        L.run = lambda c: (0, "stopping\n") if list(c) == ["systemctl", "is-system-running"] else real(c)
        L.reconcile([vpcs()])
        self.assertNotEqual(self.states(L)[(LAB, 1)][0], "failed")
        L.run = lambda c: (0, "running\n") if list(c) == ["systemctl", "is-system-running"] else real(c)
        L.reconcile([vpcs()])
        self.assertEqual(self.states(L)[(LAB, 1)][0], "failed")                 # an ordinary day: it did crash

    def test_a_type_that_names_another_way_of_limiting_gets_it_and_no_other(self):
        """Plan 5a Task 4 / T7: MemoryHigh with a loose MemoryMax, CPU weight instead of a quota, each only for a type that
        says so (after its gate); every other device keeps the wall and the quota exactly as before."""
        def limits(**engine):
            e = vios(ram=2048, cpu=2)
            e["engine"] = engine
            cmd = launcher.unit_command(e, self.tmp, ["qemu"])
            return [cmd[i + 1] for i, a in enumerate(cmd) if a == "-p" and cmd[i + 1].startswith(("Memory", "CPU"))]
        self.assertEqual(limits(), ["MemoryMax=2560M", "CPUQuota=300%"])
        self.assertEqual(limits(memory="high"), ["MemoryHigh=2560M", "MemoryMax=5120M", "CPUQuota=300%"])
        self.assertEqual(limits(cpu_share="weight"), ["MemoryMax=2560M", "CPUWeight=300"])
        self.assertEqual(limits(memory="max", cpu_share="quota"), ["MemoryMax=2560M", "CPUQuota=300%"])

    def test_cdrom_is_attached_read_only_without_an_overlay(self):
        e = vios()
        e["qemu"]["disks"].append({"file": "cdrom.iso", "if": "ide", "index": 0, "cdrom": True, "size": 10})
        L = self.launcher()
        L.reconcile([e])
        argv = self.host.units["twinax-9858adcd-2"]["argv"]
        self.assertIn(f"file={self.tmp}/qemu/viosl2-15.2/cdrom.iso,if=ide,index=2,media=cdrom,readonly=on", argv)
        self.assertEqual(self.host.count("qemu-img", "create"), 1)

    def test_overlay_backs_onto_the_cached_base(self):
        L = self.launcher()
        L.reconcile([vios()])
        create = next(c for c in self.host.cmds if c[:2] == ["qemu-img", "create"])
        self.assertEqual(create, ["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", f"{self.tmp}/qemu/viosl2-15.2/virtioa.qcow2", f"{self.wd()}/virtioa.qcow2"])

    def test_a_console_no_machine_gives_is_refused_with_a_reason(self):
        L = self.launcher()                               # a vnc, spice or rdp console is a screen now (test_gconsole_wiring.py)
        L.reconcile([vios(console="ssh")])
        st, why = self.states(L)[(LAB, 2)]
        self.assertEqual(st, "failed")
        self.assertIn("ssh", why)
        self.assertEqual(self.host.count("systemd-run"), 0)


class Reconcile(Base):
    def test_reconcile_idempotent(self):
        L = self.launcher()
        for _ in range(4):
            L.reconcile([vios()])
        self.assertEqual(self.host.count("systemd-run"), 1)                         # never a second QEMU
        self.assertEqual(self.host.count("qemu-img", "create"), 1)
        self.assertEqual(self.host.count("ip", "tuntap", "add"), 2)                 # one tap per NIC, once
        self.assertEqual(sum(1 for c in self.host.cmds if c[:3] == ["ip", "link", "add"] and "vxlan" in c), 1)   # no duplicate vxlan
        self.assertEqual(self.states(L), {(LAB, 2): ("running", "")})

    def test_a_start_that_is_not_confirmed_yet_stays_starting(self):
        self.up = False                                                             # console not answering yet
        L = self.launcher()
        L.reconcile([vios()])
        L.reconcile([vios()])
        self.assertEqual(self.states(L), {(LAB, 2): ("starting", "")})
        self.up = True
        L.reconcile([vios()])
        self.assertEqual(self.states(L)[(LAB, 2)][0], "running")

    def test_agent_restart_readopts_running_units(self):
        L = self.launcher()
        L.reconcile([vios()])
        again = self.launcher()                                                     # the agent restarted: no memory, units still run
        again.reconcile([vios()])
        again.reconcile([vios()])
        self.assertEqual(self.host.count("systemd-run"), 1)
        self.assertEqual(self.states(again), {(LAB, 2): ("running", "")})
        show = [c for c in self.host.cmds if c[:2] == ["systemctl", "show"]]
        self.assertIn("twinax-*", show[0])

    def test_sweep_of_orphans_touches_only_twinax_things(self):
        self.host.units["twinax-aaaaaaaa-9"] = {"cmd": [], "argv": []}
        self.host.links |= {"nt9_0", "nb77", "nx77_0001", "tap-other", "vnet1_1"}
        L = self.launcher()
        L.reconcile([])
        self.assertEqual(self.host.stopped, ["twinax-aaaaaaaa-9"])                    # not twinax-agent, not the inactive one
        self.assertEqual(self.host.links, {"lo", "eth0", "docker0", "tap-other", "vnet1_1"})

    def test_the_agent_gets_one_last_sync_before_a_unit_is_stopped(self):
        L = self.launcher()
        seen = []
        L.before_stop = lambda lab8, node, budget=None: seen.append((lab8, node, list(self.host.stopped)))
        L.reconcile([vios()])
        L.reconcile([])
        self.assertEqual(seen, [("9858adcd", 2, [])])                               # called before the stop
        L.before_stop = lambda *a, **k: 1 / 0
        L.reconcile([vios()])
        L.reconcile([])                                                              # a failing hook never blocks the stop
        self.assertEqual(self.host.stopped, ["twinax-9858adcd-2", "twinax-9858adcd-2"])

    def test_the_last_copies_of_one_stop_share_one_budget(self):
        """Lab d 12-11: five last copies of 20 s each ran one after the other and every stop of the batch was unconfirmed
        past the master's 30 s. One budget for the batch: a device after a slow copy gets what is left, never a fresh 20 s."""
        L = self.launcher()
        got, asked, files = [], [], []
        def last_copy(lab8, node, budget=None):
            got.append(budget)
            time.sleep(budget)                                                       # a copy that takes all it was given
        L.before_stop = last_copy
        L.before_stops = lambda k8s: asked.append(sorted(k8s))
        L.after_stop = lambda lab8, node, budget=None: files.append(budget)
        L.reconcile([{**vios(), "node": n, "console_port": 33000 + n} for n in (2, 3)])
        with patch.object(launcher.syncmod, "STOP_BUDGET_S", 0.4), patch.object(launcher.syncmod, "STOP_TOTAL_S", 5.0), \
                patch.object(launcher.syncmod, "STOP_FLOOR_S", 0.0):
            L.reconcile([])
        self.assertEqual(asked, [[("9858adcd", 2), ("9858adcd", 3)]])                # the graceful guests asked once, together
        self.assertEqual(len(got), 2)
        self.assertLessEqual(got[0], 0.2)                                            # its share, not the whole budget
        self.assertGreater(got[1], 0.1)                                              # the second still gets time (review 12-11)
        self.assertTrue(files and all(1.0 <= b <= 5.0 for b in files))               # the files' copies end within the batch's total

    def test_a_stops_shares_go_to_the_devices_with_a_disk_to_copy_never_under_the_floor(self):
        """Review 12-11 (2), item 1: the budget was divided over every unit (IOL, VPCS, containers copy nothing here): one
        QEMU among 15 others got 1.25 s of 20; in a 50-unit stop the first ones got under 0.5 s and no copy at all."""
        L = self.launcher()
        got = {}
        L.before_stop = lambda lab8, node, budget=None: got.__setitem__(node, budget)
        L.before_stops = lambda k8s: {("9858adcd", 2)}                              # the one QEMU of the batch
        L.reconcile([{**vios(), "node": n, "console_port": 33000 + n} for n in range(2, 18)])
        L.reconcile([])
        self.assertGreater(got[2], launcher.syncmod.STOP_BUDGET_S - 1)                # nearly the whole budget
        got.clear()
        L.before_stops = lambda k8s: set(k8s)                                        # 50 that all copy
        L.reconcile([{**vios(), "node": n, "console_port": 33000 + n} for n in range(2, 52)])
        L.reconcile([])
        self.assertGreaterEqual(min(got.values()), launcher.syncmod.STOP_FLOOR_S - 0.1)   # the first ones too: the floor

    def test_every_frozen_device_is_thawed_before_the_graceful_guests_are_asked(self):
        """Review 12-11 (2), item 2: a frozen QEMU never answers; asked before its thaw, it lost 2 s and its copy."""
        L = self.launcher()
        order = []
        orig = L.run
        def run(c, *a, **k):
            if list(c)[:2] == ["systemctl", "thaw"]:
                order.append("thaw")
            return orig(c, *a, **k)
        L.run = run
        L.before_stop = lambda *a, **k: None
        L.before_stops = lambda k8s: order.append("ask") or None
        L.reconcile([{**vios(), "node": n, "console_port": 33000 + n} for n in (2, 3, 4)])
        L.asleep = True
        L.reconcile([])
        self.assertEqual(order, ["thaw", "thaw", "thaw", "ask"])

    def test_a_handed_over_device_is_never_asked_to_shut_down(self):
        """Review 12-11 (2), item 4: a device handed over (its source QEMU in postmigrate) was pressed and waited for."""
        L = self.launcher()
        asked = []
        L.before_stop = lambda *a, **k: None
        L.before_stops = lambda k8s: asked.extend(k8s) or None
        L.reconcile([{**vios(), "node": n, "console_port": 33000 + n} for n in (2, 3)])
        L.skip_final.add(("9858adcd", 3))
        L.reconcile([])
        self.assertEqual(asked, [("9858adcd", 2)])

    # ---- the console recorder
    def rec(self, up=True, attach_ok=True):
        """A fake recorder: remembers what it was asked, holds attachments like the real one."""
        asked, held = [], {}
        def call(req):
            asked.append(req)
            if not up:
                return None
            op, key = req["op"], (req.get("lab"), req.get("node"))
            if op == "ping":
                return {"ok": True}
            if op == "attach":
                if not attach_ok:
                    return {"ok": False, "error": "no"}
                held[key] = {"lab": key[0], "node": key[1], "upstream": req["upstream"], "serve": req.get("serve"), "tag": req.get("tag"), "connected": False}
                return {"ok": True, "boot": 1}
            if op in ("detach", "remove"):
                held.pop(key, None)
                return {"ok": True}
            if op == "list":
                return {"ok": True, "devices": list(held.values())}
            return {"ok": False}
        return call, asked, held

    def rlauncher(self, call):
        return launcher.Launcher(self.tmp, Cache(self.tmp), run=self.host.run, port_free=lambda p: p not in self.busy, port_open=lambda p: self.up,
                                 threaded=False, recorder=call, qemu_version="10.2.4")

    def test_console_plan(self):
        e, wd = vios(), "/w"
        self.assertEqual(launcher.console_plan(e, wd, False), {"serial": ["-serial", "telnet:0.0.0.0:32898,server,nowait"], "attach": None, "vpcs_port": 32898})
        p = launcher.console_plan(e, wd, True, "10.2.4")
        self.assertEqual(p["serial"], ["-chardev", "socket,id=twinaxser,path=/w/console.sock,reconnect-ms=500", "-serial", "chardev:twinaxser"])
        self.assertEqual(p["attach"], {"upstream": {"listen": "/w/console.sock"}, "serve": 32898, "tag": "twinax-agent"})
        self.assertIn("reconnect=1", launcher.console_plan(e, wd, True, "8.2.2")["serial"][1])
        v = launcher.console_plan(vpcs(), wd, True, private_port=41000)
        self.assertEqual((v["vpcs_port"], v["attach"]), (41000, {"upstream": {"connect": ["127.0.0.1", 41000]}, "serve": 32897, "tag": "twinax-agent"}))
        self.assertNotEqual(launcher.console_plan(vpcs(), wd, True)["vpcs_port"], 32897)          # a fresh private port every start
        n = launcher.console_plan(e, wd, True, "10.2.4", wrap="/x/twinax-console")                  # a native recorder: handed over already connected
        self.assertEqual(n["serial"], ["-chardev", "socket,id=twinaxser,fd={fd}", "-serial", "chardev:twinaxser"])
        self.assertEqual((n["wrap"], n["attach"]["upstream"]), (["/x/twinax-console", "exec-with", "/w/console.sock", "--"], {"listen": "/w/console.sock"}))
        self.assertNotIn("wrap", launcher.console_plan(vpcs(), wd, True, wrap="/x/twinax-console"))  # VPCS listens itself: nothing to hand over

    def test_with_a_native_recorder_qemu_is_started_through_it_with_its_console_already_connected(self):
        call, asked, held = self.rec()
        native = lambda req: {"ok": True, "attached": 0, "native": True} if req["op"] == "ping" else call(req)
        L = self.rlauncher(native)
        with patch.object(launcher, "native_console", lambda: "/usr/lib/twinax-agent/bin/x86_64/twinax-console"):
            L.reconcile([vios()])
        cmd = self.host.units["twinax-9858adcd-2"]["argv"]
        i = cmd.index("exec-with")
        self.assertEqual(cmd[i - 1:i + 3], ["/usr/lib/twinax-agent/bin/x86_64/twinax-console", "exec-with", f"{self.wd()}/console.sock", "--"])
        self.assertIn("qemu-system", cmd[i + 3])                                                  # the device's own command follows, untouched
        self.assertIn("socket,id=twinaxser,fd={fd}", cmd)
        self.assertFalse(any("reconnect" in a for a in cmd))
        with patch.object(launcher, "native_console", lambda: None):                              # the recorder is native but this machine has no launcher: QEMU dials
            self.setUp()
            L = self.rlauncher(native)
            L.reconcile([vios()])
        self.assertIn(f"socket,id=twinaxser,path={self.wd()}/console.sock,reconnect-ms=500", self.host.units["twinax-9858adcd-2"]["argv"])

    def test_a_running_device_the_recorder_lost_is_told_to_dial_again_after_three_looks(self):
        call, asked, held = self.rec()
        L = self.rlauncher(call)
        L.reconcile([vios()])
        self.up = True
        told = []
        with patch.object(L, "rewire", lambda key, sock: told.append((key, sock)) or True):
            for _ in range(2):
                L.reconcile([vios()])
            self.assertEqual(told, [])                                                            # it may still be on its way in
            L.reconcile([vios()])
            self.assertEqual(told, [((LAB, 2), f"{self.wd()}/console.sock")])
            for _ in range(3):
                L.reconcile([vios()])
            self.assertEqual(len(told), 1)                                                        # asked once, not at every look
            next(iter(held.values()))["connected"] = True
            L.reconcile([vios()])
            self.assertEqual(L.rec_lost, {})

    def test_with_a_recorder_the_device_is_attached_before_its_unit_exists(self):
        call, asked, held = self.rec()
        L = self.rlauncher(call)
        L.reconcile([vios(), vpcs()])
        ops = [(r["op"], r.get("node")) for r in asked if r["op"] in ("attach",)]
        self.assertEqual(sorted(ops), [("attach", 1), ("attach", 2)])
        at = next(r for r in asked if r["op"] == "attach" and r["node"] == 2)
        self.assertEqual((at["upstream"], at["serve"], at["boot"], at["tag"]), ({"listen": f"{self.wd()}/console.sock"}, 32898, "new", "twinax-agent"))
        cmd = self.host.units["twinax-9858adcd-2"]["argv"]
        self.assertIn(f"socket,id=twinaxser,path={self.wd()}/console.sock,reconnect-ms=500", cmd)
        self.assertNotIn("telnet:0.0.0.0:32898,server,nowait", cmd)
        vp = next(r for r in asked if r["op"] == "attach" and r["node"] == 1)["upstream"]["connect"][1]
        self.assertIn(str(vp), self.host.units["twinax-9858adcd-1"]["argv"])           # VPCS on its private port, which the recorder dials
        self.assertNotEqual(vp, 32897)
        self.assertEqual({r["node"]: r.get("rec") for r in L.report()}, {1: True, 2: True})

    def test_no_recorder_or_a_refused_attach_is_todays_console(self):
        for call in (self.rec(up=False)[0], self.rec(attach_ok=False)[0]):
            self.setUp()
            L = self.rlauncher(call)
            L.reconcile([vios()])
            self.assertIn("telnet:0.0.0.0:32898,server,nowait", self.host.units["twinax-9858adcd-2"]["argv"])
            self.assertEqual([r.get("rec") for r in L.report()], [None])

    def test_running_means_the_device_reached_the_recorder_not_that_the_recorders_port_is_open(self):
        call, asked, held = self.rec()
        L = self.rlauncher(call)
        self.up = True                                                               # the recorder's own port is open from the start
        L.reconcile([vios()])
        L.reconcile([vios()])
        self.assertEqual(self.states(L)[(LAB, 2)][0], "starting")
        held[(LAB, 2)]["connected"] = True                                           # QEMU dialled in
        L.reconcile([vios()])
        self.assertEqual(self.states(L)[(LAB, 2)][0], "running")

    def test_a_stopped_or_dead_device_gives_its_console_back_and_others_are_left_alone(self):
        call, asked, held = self.rec()
        L = self.rlauncher(call)
        L.reconcile([vios()])
        held[("eve-lab", 7)] = {"lab": "eve-lab", "node": 7, "upstream": {"connect": ["127.0.0.1", 32775]}, "serve": None, "connected": True}   # the master's own
        asked.clear()
        L.reconcile([])                                                              # stopped
        order = [("detach" if r.get("op") == "detach" else None) for r in asked]
        self.assertIn({"op": "detach", "lab": LAB, "node": 2, "end": True}, asked)   # the recorder lets go BEFORE the unit is stopped
        self.assertEqual(self.host.stopped[-1], "twinax-9858adcd-2")
        L.reconcile([])
        self.assertEqual(sorted(held), [("eve-lab", 7)])
        again = self.rlauncher(call)                                                 # a restarted agent with a device the recorder still holds
        held[(LAB, 2)] = {"lab": LAB, "node": 2, "upstream": {"listen": f"{self.wd()}/console.sock"}, "serve": 32898, "tag": "twinax-agent", "connected": False}
        again.reconcile([])
        self.assertEqual(sorted(held), [("eve-lab", 7)])

    def test_a_port_still_held_for_a_stopped_device_of_another_lab_is_freed_before_the_start(self):
        call, asked, held = self.rec()
        L = self.rlauncher(call)
        other = "11111111-2222-4333-8444-555555555555"
        held[(other, 2)] = {"lab": other, "node": 2, "upstream": {"listen": f"{self.tmp}/labs/{other}/2/console.sock"}, "serve": 32898, "tag": "twinax-agent", "connected": False}
        L.reconcile([vios()])                                                        # same console port, the other lab's device is gone
        self.assertNotIn((other, 2), held)
        self.assertIn((LAB, 2), held)
        self.assertEqual(self.states(L)[(LAB, 2)][0], "starting")

    def test_a_port_that_frees_a_moment_later_is_waited_for_not_refused(self):
        call, asked, held = self.rec()
        L = self.rlauncher(call)
        self.busy.add(32897)                                                         # the device that just stopped still holds the console port
        threading.Timer(0.3, lambda: self.busy.discard(32897)).start()
        L.reconcile([vpcs()])
        self.assertEqual(self.states(L)[(LAB, 1)][0], "starting")
        self.busy.add(32898)
        L._wait_free = lambda p, seconds=0.2: launcher.Launcher._wait_free(L, p, 0.2)
        L.reconcile([vpcs(), vios()])
        self.assertEqual(self.states(L)[(LAB, 2)], ("failed", "console port 32898 is in use on this machine"))

    def test_a_wipe_removes_the_record(self):
        call, asked, held = self.rec()
        L = self.rlauncher(call)
        L.reconcile([vios()])
        L.reconcile([], wipe=[{"lab": LAB, "node": 2}])                       # this pass stops it (it still ran when the pass looked) ...
        self.assertNotIn({"op": "remove", "lab": LAB, "node": 2}, asked)      # ... and its record is never removed under a device that runs
        L.reconcile([], wipe=[{"lab": LAB, "node": 2}])
        self.assertIn({"op": "remove", "lab": LAB, "node": 2}, asked)         # gone with its disk, once it is down

    def test_the_target_of_a_live_move_continues_the_same_boot(self):
        call, asked, held = self.rec()
        L = self.rlauncher(call)
        L.reconcile([{**vios(), "incoming": True}])
        self.assertEqual(next(r for r in asked if r["op"] == "attach")["boot"], "same")

    def test_a_compressed_image_is_run_from_an_uncompressed_copy_made_once(self):
        self.host.packed = 1628
        os.makedirs(f"{self.tmp}/qemu/viosl2-15.2")
        open(f"{self.tmp}/qemu/viosl2-15.2/virtioa.qcow2", "w").close()               # the cached image file
        L = self.launcher()
        L.reconcile([vios(), {**vios(), "node": 5, "console_port": 33005}])
        base = f"{self.tmp}/qemu/viosl2-15.2/virtioa.qcow2"
        self.assertEqual(self.host.count("qemu-img", "convert"), 1)                  # two devices, one copy
        creates = [c for c in self.host.cmds if c[:2] == ["qemu-img", "create"]]
        self.assertEqual([c[c.index("-b") + 1] for c in creates], [base + ".plain"] * 2)
        self.assertTrue(os.path.exists(base + ".plain"))
        self.assertFalse(os.path.exists(base + ".plain.part"))

    def test_an_uncompressed_image_is_used_as_it_is(self):
        L = self.launcher()
        L.reconcile([vios()])
        self.assertEqual(self.host.count("qemu-img", "convert"), 0)

    def test_no_room_or_a_failed_copy_starts_from_the_original(self):
        self.host.packed, base = 5, f"{self.tmp}/qemu/viosl2-15.2/virtioa.qcow2"
        self.host.measure = 1 << 60                                                  # would not leave room on the disk
        L = self.launcher()
        L.reconcile([vios()])
        self.assertEqual(self.host.count("qemu-img", "convert"), 0)
        self.host.measure, self.host.convert_fails = 1 << 20, True
        L.reconcile([{**vios(), "node": 5, "console_port": 33005}])
        self.assertEqual(self.states(L)[(LAB, 5)][0], "starting")                    # never a refused start for a missed speed-up
        creates = [c for c in self.host.cmds if c[:2] == ["qemu-img", "create"]]
        self.assertEqual([c[c.index("-b") + 1] for c in creates], [base, base])
        self.assertFalse(os.path.exists(base + ".plain.part"))

    def test_two_copies_made_at_once_never_fill_the_disk_together(self):
        """Review of the 12-13 fixes, item 3: each copy (one lock per image now) checked the free space alone; two 15 GB
        images with 25 GB free both started and the disk filled under the running devices. What a copy being made will
        still write counts against the others."""
        self.host.packed, self.host.measure = 5, 15 << 30
        d = f"{self.tmp}/qemu"
        for img in ("a", "b"):
            os.makedirs(f"{d}/{img}")
            open(f"{d}/{img}/virtioa.qcow2", "w").close()
        L = self.launcher()
        dev = os.stat(f"{d}/a").st_dev
        free = os.statvfs_result((4096, 4096, 0, 0, (25 << 30) // 4096, 0, 0, 0, 0, 255))
        with patch.object(launcher.os, "statvfs", lambda p: free):
            L._plain_reserved[dev] = 15 << 30                                        # a's copy is being made
            self.assertEqual(L._make_plain(f"{d}/b/virtioa.qcow2", f"{d}/b/virtioa.qcow2.plain"), f"{d}/b/virtioa.qcow2")
            self.assertEqual(self.host.count("qemu-img", "convert"), 0)
            L._plain_reserved[dev] = 0                                               # a's is done: b fits now
            self.assertEqual(L._make_plain(f"{d}/b/virtioa.qcow2", f"{d}/b/virtioa.qcow2.plain"), f"{d}/b/virtioa.qcow2.plain")
        self.assertEqual(L._plain_reserved[dev], 0)                                  # its own share given back

    def test_a_disk_made_before_the_copy_existed_is_pointed_at_it(self):
        L = self.launcher()
        L.reconcile([vios()])
        L.reconcile([])                                                              # stopped: its disk stays
        base, disk = f"{self.tmp}/qemu/viosl2-15.2/virtioa.qcow2", f"{self.wd()}/virtioa.qcow2"
        os.makedirs(os.path.dirname(base), exist_ok=True)
        open(base, "w").close()                                                      # the image itself, as the cache would have it
        self.host.packed, self.host.backing = 9, {disk: base}
        L.reconcile([vios()])
        self.assertIn(["qemu-img", "rebase", "-u", "-b", base + ".plain", "-F", "qcow2", disk], self.host.cmds)
        self.assertEqual(self.host.count("qemu-img", "create"), 1)

    def test_stops_overlap_and_a_last_copy_that_needs_the_launchers_lock_never_hangs(self):
        import time
        L = self.launcher()
        devs = [{**vpcs(), "node": n, "console_port": 33000 + n, "ports": []} for n in range(1, 13)]
        L.reconcile(devs)
        order = []
        def last_copy(lab8, node, budget=None):
            with L.lock:                                                             # what the real last copy does (it asks the launcher)
                order.append(("copy", node))
        L.before_stop = last_copy
        orig = self.host.run
        def run(c):
            if list(c)[:2] == ["systemctl", "stop"]:
                time.sleep(0.1)                                                      # a stop that takes a while
                order.append(("stop", int(c[2].removesuffix(".service").rsplit("-", 1)[1])))
            return orig(c)
        L.run = run
        done = threading.Event()
        t0 = time.monotonic()
        t = threading.Thread(target=lambda: (L.reconcile([]), done.set()), daemon=True)
        t.start()
        self.assertTrue(done.wait(5), "the agent hung stopping several devices")
        self.assertLess(time.monotonic() - t0, 0.6)                                  # twelve 0.1 s stops one after the other would be 1.2 s
        self.assertEqual(sorted(self.host.stopped), sorted(f"twinax-9858adcd-{n}" for n in range(1, 13)))
        for n in range(1, 13):                                                       # each device: its own last copy, then its stop
            self.assertLess(order.index(("copy", n)), order.index(("stop", n)))

    def test_a_moved_device_starts_from_the_masters_synced_copy(self):
        L = self.launcher()
        got = []
        L.seeder = lambda lab, node, disk, dest: (got.append((lab, node, disk)), open(dest, "w").write("synced"))
        L.reconcile([vios(seed=["virtioa.qcow2"])])
        self.assertEqual(got, [(LAB, 2, "virtioa.qcow2")])
        self.assertEqual(open(f"{self.wd()}/virtioa.qcow2").read(), "synced")
        self.assertFalse(os.path.exists(f"{self.wd()}/virtioa.qcow2.part"))
        self.assertEqual(self.host.count("qemu-img", "create"), 0)
        rebase = next(c for c in self.host.cmds if c[:3] == ["qemu-img", "rebase", "-u"])
        self.assertTrue(rebase[rebase.index("-b") + 1].endswith("/viosl2-15.2/virtioa.qcow2"))     # onto this machine's own copy of the image

    def test_an_existing_overlay_is_never_replaced_by_a_seed(self):
        L = self.launcher()
        os.makedirs(self.wd())
        open(f"{self.wd()}/virtioa.qcow2", "w").write("mine")
        L.seeder = lambda *a: self.fail("fetched")
        L.reconcile([vios(seed=["virtioa.qcow2"])])
        self.assertEqual(open(f"{self.wd()}/virtioa.qcow2").read(), "mine")

    def _aged(self, files, at):
        """The device's own files here: {path under its folder: seconds from the copy's time}."""
        for f, off in files.items():
            p = os.path.join(self.wd(), f)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w").write(f"own {f}")
            os.utime(p, (at + off, at + off))

    def test_a_copy_of_no_known_machine_wins_only_over_older_files(self):
        """Readers 12-15, K3: the server does not know which machine its copy is from. Files a week older than it won, and
        their first upload replaced the newer copy; they are now put aside, never deleted. Newer ones stay."""
        at = 1_700_000_000.0
        for off, want in ((-604800, "synced"), (-600, "own virtioa.qcow2"), (3600, "own virtioa.qcow2")):
            with self.subTest(off=off):
                self.setUp()                                                 # a machine on which nothing runs yet (W8)
                L = self.launcher()
                L.seeder = lambda lab, node, disk, dest: open(dest, "w").write("synced")
                self._aged({"virtioa.qcow2": off}, at)
                L.reconcile([vios(seed=["virtioa.qcow2"], seed_if_older={"virtioa.qcow2": ["g1:0:1", at]})])
                self.assertEqual(self.host.count("systemd-run"), 1)
                self.assertEqual(open(f"{self.wd()}/virtioa.qcow2").read(), want)
                aside = [open(os.path.join(self.wd(), f)).read() for f in os.listdir(self.wd()) if ".before-move-" in f]
                self.assertEqual(aside, ["own virtioa.qcow2"] if want == "synced" else [])
                if want == "synced":                                         # it ran, stopped before its own copy: the same one, kept
                    open(f"{self.wd()}/virtioa.qcow2", "w").write("synced, then written here")
                    os.utime(f"{self.wd()}/virtioa.qcow2", (at - 604800, at - 604800))
                    L._older_aside((LAB, 2), vios(seed=["virtioa.qcow2"], seed_if_older={"virtioa.qcow2": ["g1:0:1", at]}), self.wd())
                    self.assertEqual(open(f"{self.wd()}/virtioa.qcow2").read(), "synced, then written here")

    def test_the_age_is_compared_on_one_clock(self):
        """Readers 12-15, W6: this machine's clock dates its files, the server's the copy: two hours behind, a disk written
        after the copy was put aside for it. The difference is the one the agent measures at every heartbeat."""
        at = 1_700_000_000.0
        for skew in (0.0, -7200.0, 7200.0):
            for off, older in ((1800, False), (-7000, True)):
                with self.subTest(skew=skew, off=off):
                    self.setUp()
                    L = self.launcher()
                    L.seeder = lambda lab, node, disk, dest: open(dest, "w").write("synced")
                    self._aged({"virtioa.qcow2": off + skew}, at)
                    L.skew = skew
                    L.reconcile([vios(seed=["virtioa.qcow2"], seed_if_older={"virtioa.qcow2": ["g1:0:1", at]})])
                    self.assertEqual(open(f"{self.wd()}/virtioa.qcow2").read(), "synced" if older else "own virtioa.qcow2")

    def test_half_of_a_copy_is_never_the_devices_own_files(self):
        """W1: the agent was killed, or the disk full, while the copy was unpacked: the next start went on with that half, and
        it was sent over the whole copy. With the real tar; whichever way the copy is named; a container's layer too."""
        at = 1_700_000_000.0
        src = os.path.join(self.tmp, "src")
        os.makedirs(src)
        for f in ("nvram_00002", "vlan.dat-00002"):
            open(f"{src}/{f}", "w").write(f"good {f}")
            os.utime(f"{src}/{f}", (at - 50, at - 50))
        good = os.path.join(self.tmp, "good.tar")
        subprocess.run(["tar", "-cf", good, "-C", src, "nvram_00002", "vlan.dat-00002"], check=True)

        class Killed(BaseException):
            pass
        for kind in ("iol", "docker"):
            for named in ({"seed_of": {"data.tar": "d1:0:1"}}, {"seed_if_older": {"data.tar": ["d1:0:1", at]}}, {}):
                for how in ("killed", "disk full"):
                    with self.subTest(kind=kind, named=named, how=how):
                        shutil.rmtree(self.wd(), ignore_errors=True)
                        os.makedirs(self.wd())
                        own = os.path.join(self.wd(), "upper") if kind == "docker" else self.wd()
                        e, k = {"lab": LAB, "node": 2, "type": kind, "seed": ["data.tar"], **named}, (LAB, 2)
                        L = self.launcher()
                        L.seeder = lambda lab, node, disk, dest: shutil.copyfile(good, dest)
                        real = lambda c: (subprocess.run([x for x in c if not x.startswith("--xattrs")]).returncode, "")

                        def half(cmd):
                            real(["tar", "--extract", "--file", good, "-C", cmd[cmd.index("-C") + 1], "nvram_00002"])
                            if how == "killed":
                                raise Killed
                            return 2, "tar: vlan.dat-00002: Cannot write: No space left on device"
                        L.run_tar = half
                        with self.assertRaises(Killed if how == "killed" else launcher.LaunchError):
                            L._seed_data(k, e, self.wd())
                        self.assertTrue(os.path.exists(f"{own}/nvram_00002"))
                        me = types.SimpleNamespace(copy_on=True, desired={"devices": [e]}, launcher=types.SimpleNamespace(workdir=lambda *k: self.wd()))
                        self.assertEqual(twinax_agent.Agent.data_devices(me), [])              # never sent as its own
                        sent = []
                        fs = launcher.syncmod.FileSync(lambda: [], lambda *a: sent.append(a))
                        fs.known[k] = {"dev": {**e, "dir": self.wd()}, "seen": 0}            # nor at a stop, by one known from before
                        fs.final(LAB[:8], 2)
                        self.assertEqual(sent, [])
                        L.run_tar = real
                        with self.assertRaisesRegex(launcher.LaunchError, "wipe it to start it fresh"):
                            L._seed_data(k, {**e, "seed": []}, self.wd())                    # no copy to give any more: never half in silence
                        L._older_aside(k, e, self.wd())
                        L._seed_data(k, e, self.wd())
                        self.assertEqual(sorted(f for f in os.listdir(own) if f[:2] in ("nv", "vl")), ["nvram_00002", "vlan.dat-00002"])
                        self.assertEqual([f for f in os.listdir(self.wd()) if "before-move" in f or "taking" in f], [])
                        open(f"{own}/nvram_00002", "w").write("saved here since")
                        L._seed_data(k, {**e, "seed": []}, self.wd())                        # whole, and its own from now on
                        self.assertEqual(open(f"{own}/nvram_00002").read(), "saved here since")

    def test_the_whole_device_is_judged_never_half_of_it(self):
        """K3: one disk of it was not written for weeks, another an hour after the copy: its own set is the newer one, all of
        it stays, also once the other disk is known (its name gone from the list). All of it old: all of it goes aside."""
        at = 1_700_000_000.0
        two = ["virtioa.qcow2", "hdb.qcow2"]
        def entry(named):
            e = vios(seed=named, seed_if_older={d: ["g1:0:1", at] for d in named})
            e["qemu"]["disks"].append({**e["qemu"]["disks"][0], "file": "hdb.qcow2", "index": 1})
            return e
        for ages, named, want in (((-1209600, -604800), two, ["synced"] * 2), ((3600, -1209600), two, [f"own {d}" for d in two]),
                                  ((3600, -1209600), two[1:], [f"own {d}" for d in two])):
            with self.subTest(ages=ages, named=named):
                self.setUp()
                self._aged(dict(zip(two, ages)), at)
                L = self.launcher()
                L.seeder = lambda lab, node, disk, dest: open(dest, "w").write("synced")
                L.reconcile([entry(named)])
                self.assertEqual(self.host.count("systemd-run"), 1)
                self.assertEqual([open(os.path.join(self.wd(), d)).read() for d in two], want)
        shutil.rmtree(self.wd())                                              # the same with a part of a device of several VMs
        disks = ["virtioa.qcow2", "hdb.qcow2", "vfp-hda.qcow2"]
        here = {"virtioa.qcow2": 3600, "hdb.qcow2": -1209600, "parts/vfp-hda.qcow2": -1209600}
        L = self.launcher()
        L.seeder = lambda *a: self.fail("fetched")
        for named in (disks, disks[1:]):
            self._aged(here, at)
            L._older_aside((LAB, 2), vios(seed=named, seed_if_older={d: ["g1:0:1", at] for d in named}), self.wd())
            self.assertEqual([f for f in here if not os.path.exists(os.path.join(self.wd(), f))], [], named)
        self._aged({f: -1209600 for f in here}, at)
        L._older_aside((LAB, 2), vios(seed=disks, seed_if_older={d: ["g1:0:1", at] for d in disks}), self.wd())
        self.assertEqual([f for f in here if os.path.exists(os.path.join(self.wd(), f))], [])
        self.assertEqual(sum(".before-move-" in f for _, _, fs in os.walk(self.wd()) for f in fs), 3)

    def test_saved_files_older_than_a_copy_of_no_known_machine_are_put_aside_and_not_sent(self):
        """K3 for what a device keeps in files: not sent over the copy before its start has taken it."""
        at = 1_700_000_000.0
        e = {"lab": LAB, "node": 2, "type": "vpcs", "seed": ["data.tar"], "seed_if_older": {"data.tar": ["d1:0:1", at]}}
        me = types.SimpleNamespace(copy_on=True, desired={"devices": [e]}, launcher=types.SimpleNamespace(workdir=lambda *k: self.wd()))
        sent = lambda: len(twinax_agent.Agent.data_devices(me)) == 1
        self.assertFalse(sent(), "an empty copy over the good one, at a stop pressed before its start took it")
        for off, older in ((-604800, True), (3600, False)):
            with self.subTest(off=off):
                shutil.rmtree(self.wd(), ignore_errors=True)
                L = self.launcher()
                L.seeder = lambda *a: None
                self._aged({"startup.vpc": off}, at)
                self.assertEqual(sent(), not older)
                L._older_aside((LAB, 2), e, self.wd())
                self.assertEqual(os.path.exists(f"{self.wd()}/startup.vpc"), not older)
                kept = [open(os.path.join(d, f)).read() for d, _, fs in os.walk(self.wd()) for f in fs]
                self.assertEqual(kept, ["own startup.vpc"])

    def test_an_older_overlay_here_is_set_aside_for_the_masters_named_copy(self):
        """Review 12-03 round 3 item 2: the device ran here before and moved away; Move back with the master's newer copy:
        the old overlay is kept aside (never deleted), the seed is taken, and a restart keeps what it took (its marker)."""
        L = self.launcher()
        os.makedirs(self.wd())
        open(f"{self.wd()}/virtioa.qcow2", "w").write("two hours old")
        got = []
        L.seeder = lambda lab, node, disk, dest: (got.append(disk), open(dest, "w").write("synced at 21:40"))
        L.reconcile([vios(seed=["virtioa.qcow2"], seed_of={"virtioa.qcow2": "g7:12:1000.0"})])
        self.assertEqual(got, ["virtioa.qcow2"])
        self.assertEqual(open(f"{self.wd()}/virtioa.qcow2").read(), "synced at 21:40")
        aside = [f for f in os.listdir(self.wd()) if f.startswith("virtioa.qcow2.before-move-")]
        self.assertEqual(len(aside), 1)
        self.assertEqual(open(f"{self.wd()}/{aside[0]}").read(), "two hours old")
        self.assertEqual(open(f"{self.wd()}/virtioa.qcow2.seed").read(), "g7:12:1000.0")
        open(f"{self.wd()}/virtioa.qcow2", "w").write("synced, then written here")     # it ran, stopped before its own copy
        self.assertTrue(launcher._seed_mark_of(f"{self.wd()}/virtioa.qcow2") == "g7:12:1000.0")
        L._overlay(self.wd(), "virtioa.qcow2", "/base", (LAB, 2), vios(seed=["virtioa.qcow2"], seed_of={"virtioa.qcow2": "g7:12:1000.0"}))
        self.assertEqual(open(f"{self.wd()}/virtioa.qcow2").read(), "synced, then written here")   # same seed: kept
        self.assertEqual(got, ["virtioa.qcow2"])

    def test_a_copy_offered_with_no_name_is_taken_only_where_there_is_nothing(self):
        """What the server offers after a lab's file was missing (cluster.py, "seed" alone): never over the machine's own files."""
        for own in (None, "two hours old, and the newest there is"):
            for kind in ("qemu", "vpcs"):
                with self.subTest(own=own, kind=kind):
                    self.setUp()
                    L, got = self.launcher(), []
                    disk, name = ("virtioa.qcow2", "virtioa.qcow2") if kind == "qemu" else ("data.tar", "startup.vpc")
                    L.seeder = lambda lab, node, d, dest: (got.append(d), open(dest, "w").write("the copy"))
                    L.run_tar = lambda cmd: (0, "")
                    os.makedirs(self.wd())
                    if own:
                        open(f"{self.wd()}/{name}", "w").write(own)
                        os.utime(f"{self.wd()}/{name}", (1.0, 1.0))
                    if kind == "qemu":
                        L._overlay(self.wd(), disk, "/base", (LAB, 2), vios(seed=[disk]))
                        self.assertEqual(open(f"{self.wd()}/{name}").read(), own or "the copy")
                    else:
                        with patch.object(launcher.syncmod, "data_restore", lambda *a: None):
                            L._seed_data((LAB, 2), {"lab": LAB, "node": 2, "type": kind, "seed": [disk]}, self.wd())
                        if own:
                            self.assertEqual(open(f"{self.wd()}/{name}").read(), own)
                    self.assertEqual(got, [] if own else [disk])

    def test_an_older_set_aside_copy_stays_when_the_new_seed_cannot_be_had(self):
        """Audit M-37: older set-aside copies were deleted before the new seed was fetched; a failed seed then left the
        device with no recovery copy at all. They go only once the new copy is in place and marked."""
        L = self.launcher()
        os.makedirs(self.wd())
        open(f"{self.wd()}/virtioa.qcow2.before-move-100", "w").write("the oldest kept copy")
        open(f"{self.wd()}/virtioa.qcow2", "w").write("older here")
        def fail(*a):
            raise OSError("the master is down")
        L.seeder = fail
        L.reconcile([vios(seed=["virtioa.qcow2"], seed_of={"virtioa.qcow2": "g9:1:9.0"})])
        aside = sorted(f for f in os.listdir(self.wd()) if f.startswith("virtioa.qcow2.before-move-"))
        self.assertEqual(len(aside), 2)                                      # nothing pruned: the seed never arrived
        self.assertIn("virtioa.qcow2.before-move-100", aside)

    def test_only_the_newest_set_aside_copy_is_kept(self):
        """Review round 4 item 2: a move loop leaves one set-aside copy per disk, never one per trip."""
        L = self.launcher()
        os.makedirs(self.wd())
        L.seeder = lambda lab, node, disk, dest: open(dest, "w").write("synced")
        for i, tag in enumerate(("g1:0:1.0", "g2:0:2.0", "g3:0:3.0")):
            open(f"{self.wd()}/virtioa.qcow2", "w").write(f"older {i}")
            launcher._seed_mark(f"{self.wd()}/virtioa.qcow2", None)
            with patch.object(launcher.time, "time", return_value=1000.0 + i):
                L._overlay(self.wd(), "virtioa.qcow2", "/base", (LAB, 2), vios(seed=["virtioa.qcow2"], seed_of={"virtioa.qcow2": tag}))
        aside = sorted(f for f in os.listdir(self.wd()) if ".before-move-" in f)
        self.assertEqual(aside, ["virtioa.qcow2.before-move-1002"])
        self.assertEqual(open(f"{self.wd()}/{aside[0]}").read(), "older 2")

    def test_an_unmarked_fetched_disk_is_removed_and_the_older_aside_stays(self):
        """Review round 6 item 5 (fix a of round 5): the mark cannot be written: the fetched copy goes, the device's own
        older copy stays set aside, so a retry never drops it."""
        L = self.launcher()
        os.makedirs(self.wd())
        open(f"{self.wd()}/virtioa.qcow2", "w").write("older")
        L.seeder = lambda lab, node, disk, dest: open(dest, "w").write("synced")
        boom = launcher.LaunchError("disk full")
        with patch.object(launcher, "_seed_mark", side_effect=lambda path, tag: (_ for _ in ()).throw(boom) if tag else None):
            with self.assertRaises(launcher.LaunchError):
                L._overlay(self.wd(), "virtioa.qcow2", "/base", (LAB, 2), vios(seed=["virtioa.qcow2"], seed_of={"virtioa.qcow2": "g1:0:1.0"}))
        self.assertFalse(os.path.exists(f"{self.wd()}/virtioa.qcow2"))
        aside = [f for f in os.listdir(self.wd()) if f.startswith("virtioa.qcow2.before-move-")]
        self.assertEqual([open(f"{self.wd()}/{a}").read() for a in aside], ["older"])

    def test_a_mark_that_cannot_be_written_fails_the_start(self):
        """Review round 4 item 4: without it, the next start would set aside what the device wrote since."""
        with self.assertRaises(launcher.LaunchError):
            launcher._seed_mark("/nonexistent-dir/virtioa.qcow2", "g1:0:1.0")
        launcher._seed_mark("/nonexistent-dir/virtioa.qcow2", None)            # removing a missing mark is not an error

    def test_a_failed_seed_fails_the_start_it_never_starts_fresh_in_silence(self):
        L = self.launcher()
        L.seeder = lambda *a: (_ for _ in ()).throw(RuntimeError("404 no synced disk"))
        L.reconcile([vios(seed=["virtioa.qcow2"])])
        state, why = self.states(L)[(LAB, 2)]
        self.assertEqual(state, "failed")
        self.assertIn("synced disk", why)
        self.assertEqual(self.host.count("systemd-run"), 0)
        self.assertFalse(os.path.exists(f"{self.wd()}/virtioa.qcow2"))

    def test_removed_from_desired_stops_the_unit_and_keeps_the_overlay(self):
        L = self.launcher()
        L.reconcile([vios()])
        L.reconcile([])
        self.assertEqual(self.host.stopped, ["twinax-9858adcd-2"])
        self.assertEqual(self.states(L), {})
        self.assertTrue(os.path.exists(f"{self.wd()}/virtioa.qcow2"))               # a plain stop keeps the disk
        self.assertNotIn("nt9858adcd0200", self.host.links)

    def test_wipe_deletes_the_overlay_and_folder(self):
        L = self.launcher()
        L.reconcile([vios()])
        L.reconcile([])
        L.reconcile([], wipe=[{"lab": LAB, "node": 2}])
        self.assertFalse(os.path.exists(self.wd()))
        L.reconcile([], wipe=[{"lab": LAB, "node": 2}])                              # idempotent

    def test_a_stopped_devices_overlay_stays_while_its_lab_exists(self):
        L = self.launcher()
        L.reconcile([vios()], labs=[LAB])
        L.reconcile([], labs=[LAB])                                                 # stopped: out of the desired state, lab still known
        lab_dir = os.path.join(self.tmp, "labs", LAB)
        for _ in range(3):
            L.reconcile([], labs=[LAB])
        self.assertTrue(os.path.exists(os.path.join(lab_dir, "2", "virtioa.qcow2")))

    def test_a_lab_folder_goes_when_the_master_no_longer_knows_the_lab(self):
        L = self.launcher()
        L.reconcile([vios()], labs=[LAB])
        L.reconcile([], labs=[LAB])
        lab_dir = os.path.join(self.tmp, "labs", LAB)
        L.reconcile([], labs=["someother-lab"])
        self.assertTrue(os.path.exists(lab_dir))                                    # made a moment ago: the master's list may not know it yet
        os.utime(lab_dir, (time.time() - 600, time.time() - 600))
        L.reconcile([], labs=["someother-lab"])
        self.assertFalse(os.path.exists(lab_dir))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "labs-gone")))       # deleted in twinax: its room is given back at once

    def test_what_a_labs_devices_printed_goes_with_its_folder_here(self):
        """Second reader of 73a296b, beside: a lab deleted in twinax left its console text on the other machines for ever."""
        L, dropped = self.launcher(), []
        L.reconcile([vios()], labs=[LAB])
        L.reconcile([], labs=[LAB])
        answer = {"ok": True}

        def recorder(r):
            self.assertNotEqual(r["op"], "remove_lab")                              # another server on this machine may hold the same lab
            if r["op"] == "remove":
                dropped.append((r["lab"], r["node"]))
                return answer
        L.recorder = recorder
        lab_dir, gone = os.path.join(self.tmp, "labs", LAB), os.path.join(self.tmp, "labs-gone")
        node = [int(n) for n in os.listdir(lab_dir)][0]
        old = os.path.join(gone, f"{LAB}-{int(time.time()) - launcher.GONE_KEEP_S - 10}")
        os.utime(lab_dir, (time.time() - 600, time.time() - 600))
        L.labs_away = [LAB]
        L.reconcile([], labs=["someother-lab"])
        self.assertEqual(dropped, [])                                               # only away: kept, as its disks are
        os.rename(os.path.join(gone, os.listdir(gone)[0]), old)
        os.makedirs(os.path.join(old.replace(LAB, LAB + "-left"), "7"))
        L.reconcile([], labs=["someother-lab"])
        self.assertEqual(sorted(dropped), sorted([(LAB, node), (LAB, 7)]))          # for good, a week later
        dropped.clear()
        os.makedirs(os.path.join(lab_dir, "5"))
        os.makedirs(os.path.join(old, str(node)))
        L.labs_away = []
        L.reconcile([], labs=[LAB, "someother-lab"])
        self.assertEqual((dropped, os.listdir(gone)), ([], []))                     # the lab is in use here: its text stays
        os.utime(lab_dir, (time.time() - 600, time.time() - 600))
        L.reconcile([], labs=["someother-lab"])
        self.assertEqual((dropped, os.path.exists(lab_dir)), ([(LAB, 5)], False))   # deleted in twinax: at once
        for back in (False, True):                                                  # a recorder that does not answer just then
            with self.subTest(back=back):
                dropped.clear()
                for n in ("5", "6"):
                    os.makedirs(os.path.join(lab_dir, n))
                os.utime(lab_dir, (time.time() - 600, time.time() - 600))
                answer = None
                L.reconcile([], labs=["someother-lab"])
                self.assertEqual(len(dropped), 1)                                   # (one that hangs holds a pass up once, not per device)
                answer = {"ok": True}
                dropped.clear()
                if back:
                    os.makedirs(os.path.join(lab_dir, "5"))                         # in use here again: what it prints now stays
                L.reconcile([], labs=[LAB, "someother-lab"])
                L.reconcile([], labs=[LAB, "someother-lab"])
                self.assertEqual(sorted(dropped), [(LAB, 6)] if back else [(LAB, 5), (LAB, 6)])

    def test_another_machine_sets_the_folder_of_a_lab_that_is_only_away_aside(self):
        """Second readers 12-15 (machine 2): the server says which unlisted labs were not deleted in twinax (`labs_away`)."""
        L = self.launcher()
        L.reconcile([vios()], labs=[LAB])
        L.reconcile([], labs=[LAB])
        lab_dir = os.path.join(self.tmp, "labs", LAB)
        with open(os.path.join(lab_dir, "2", "mine"), "w") as f:
            f.write("x")
        os.utime(lab_dir, (time.time() - 600, time.time() - 600))
        L.labs_away = [LAB]
        L.reconcile([], labs=["someother-lab"])
        self.assertFalse(os.path.exists(lab_dir))
        L.labs_away, L.labs_back = [], [LAB]
        L.reconcile([], labs=[LAB, "someother-lab"])
        self.assertTrue(os.path.exists(os.path.join(lab_dir, "2", "mine")))

    def test_this_servers_own_agent_sets_a_lab_folder_aside_and_drops_it_a_week_later(self):
        """Audit 12-13, A3-01: on this server's own agent a device's disk is the only copy; a lab no longer listed (a file
        removed by hand) lost it at once."""
        cache = Cache(self.tmp)
        cache.local = True
        L = self.launcher(cache)
        L.reconcile([vios()], labs=[LAB])
        L.reconcile([], labs=[LAB])
        lab_dir = os.path.join(self.tmp, "labs", LAB)
        os.utime(lab_dir, (time.time() - 600, time.time() - 600))
        L.reconcile([], labs=["someother-lab"])
        self.assertFalse(os.path.exists(lab_dir))
        gone = os.listdir(os.path.join(self.tmp, "labs-gone"))
        self.assertEqual(len(gone), 1)
        self.assertTrue(gone[0].startswith(LAB + "-"))
        old = os.path.join(self.tmp, "labs-gone", gone[0])
        os.rename(old, os.path.join(self.tmp, "labs-gone", f"{LAB}-{int(time.time()) - launcher.GONE_KEEP_S - 10}"))
        L.reconcile([], labs=["someother-lab"])
        self.assertEqual(os.listdir(os.path.join(self.tmp, "labs-gone")), [])

    def test_a_lab_that_is_back_gets_its_folder_back_before_its_devices_start(self):
        """Duet's round 3, A3-01: the folder stayed in labs-gone and the devices booted on empty disks, with no word."""
        cache = Cache(self.tmp)
        cache.local = True
        L = self.launcher(cache)
        lab_dir, gone = os.path.join(self.tmp, "labs", LAB), os.path.join(self.tmp, "labs-gone")
        def away(text):
            os.makedirs(os.path.join(lab_dir, "2"), exist_ok=True)
            with open(os.path.join(lab_dir, "2", "mine"), "w") as f:
                f.write(text)
            os.utime(lab_dir, (time.time() - 600, time.time() - 600))
            L.labs_back = []
            L.reconcile([], labs=["someother-lab"])
            self.assertFalse(os.path.exists(lab_dir))
        seen, real = [], L._one
        L._one = lambda k, e, alive: (seen.append(os.path.exists(os.path.join(lab_dir, "2", "mine"))), real(k, e, alive))[1]
        away("first")
        L.labs_back = [LAB]
        L.reconcile([vios()], labs=[LAB])
        self.assertEqual((seen[0], os.listdir(gone)), (True, []))                # there before the start looked
        L.reconcile([], labs=[LAB])
        L.reconcile([], [{"lab": LAB, "node": 2}], labs=[LAB])                    # wiped since: never brought back
        L.reconcile([], labs=[LAB])
        self.assertFalse(os.path.exists(os.path.join(lab_dir, "2")))
        away("second")
        os.makedirs(os.path.join(lab_dir, "3"))                                  # a device made its own folder meanwhile
        os.makedirs(os.path.join(gone, os.listdir(gone)[0], "3"))
        L.labs_back = [LAB]
        L.reconcile([], labs=[LAB])
        self.assertEqual(sorted(os.listdir(lab_dir)), ["2", "3"])
        self.assertTrue(os.listdir(gone)[0].startswith(LAB + "-left-"))           # what was not used: kept its week, not used again

    def test_a_folder_that_cannot_come_back_never_boots_an_empty_disk(self):
        cache = Cache(self.tmp)
        cache.local = True
        L = self.launcher(cache)
        os.makedirs(os.path.join(self.tmp, "labs-gone", f"{LAB}-{int(time.time())}", "2"))
        L.labs_back = [LAB]
        with patch.object(launcher.durable, "moved", side_effect=OSError(28, "No space left on device")):
            L.reconcile([vios()], labs=[LAB])
        self.assertEqual((L.report()[0]["state"], L.report()[0]["reason"]), ("failed", launcher.BACK_FAILED))
        L.reconcile([vios()], labs=[LAB])                                         # the next pass puts it back, and the start goes on
        self.assertNotEqual(L.report()[0]["state"], "failed")
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "labs", LAB, "2")))

    def test_when_the_units_cannot_be_listed_nothing_is_concluded(self):
        # Found by reading after a start that came to nothing (2026-11-24): one failed `systemctl show` read as "nothing runs"
        # marked every device "stopped on its own"; the master then dropped them and the next pass stopped them.
        L = self.launcher()
        L.reconcile([vios()], labs=[LAB])
        L.reconcile([vios()], labs=[LAB])
        self.assertEqual(L.report()[0]["state"], "running")
        real = L.run
        L.run = lambda cmd, *a, **k: (1, "Failed to get properties: Connection timed out") if cmd[:2] == ["systemctl", "show"] else real(cmd, *a, **k)
        L.reconcile([vios()], labs=[LAB])
        L.reconcile([], labs=[])                                                   # even asked to stop everything: not on a guess
        self.assertEqual(L.report()[0]["state"], "running")
        self.assertIn(f"twinax-{LAB[:8]}-2", self.host.units)
        L.run = real
        L.reconcile([vios()], labs=[LAB])
        self.assertEqual(L.report()[0]["state"], "running")

    def test_no_list_from_the_master_means_no_sweep(self):
        L = self.launcher()
        L.reconcile([vios()])
        L.reconcile([])
        L.reconcile([], labs=None)
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "labs", LAB)))

    def test_lab_sweep_spares_wanted_labs_live_units_and_the_image_cache(self):
        L = self.launcher()
        L.reconcile([vios()], labs=[])                                              # wanted although absent from the list: kept
        lab_dir = os.path.join(self.tmp, "labs", LAB)
        self.assertTrue(os.path.exists(lab_dir))
        old = os.path.join(self.tmp, "labs", "deadbeef-0000")                       # a leftover of a deleted lab
        os.makedirs(os.path.join(old, "1")); open(os.path.join(old, "1", "x.qcow2"), "w").close()
        os.utime(old, (time.time() - 600, time.time() - 600))
        self.host.units["twinax-deadbeef-1"] = {}                                     # ...but one of its units is still there
        L.reconcile([vios()], labs=[])
        self.assertTrue(os.path.exists(old))
        self.assertNotIn("twinax-deadbeef-1", self.host.units)                       # reconcile stopped the stray unit; the folder goes next pass
        os.makedirs(os.path.join(self.tmp, "images", "qemu", "img"))
        L.reconcile([vios()], labs=[])
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "images", "qemu", "img")))
        self.assertTrue(os.path.exists(lab_dir))

    def test_report_carries_cpu_ram_and_uptime_from_the_unit(self):
        L = self.launcher()
        mono = time.monotonic()
        calls = {"n": 0}

        def run(cmd):
            if cmd[:2] == ["systemctl", "show"]:
                calls["n"] += 1
                return 0, (f"Id=twinax-9858adcd-2.service\nActiveState=active\nMemoryCurrent={512 * 1048576}\n"
                           f"CPUUsageNSec={calls['n'] * 2_000_000_000}\nActiveEnterTimestampMonotonic={int((mono - 90) * 1e6)}\n\n"
                           "Id=twinax-9858adcd-1.service\nActiveState=active\nMemoryCurrent=[not set]\nCPUUsageNSec=[not set]\nActiveEnterTimestampMonotonic=0\n")
            return self.host.run(cmd)
        L.run = run
        L.reconcile([vios()])
        time.sleep(1.05)
        L.reconcile([vios()])
        r = [x for x in L.report() if x["node"] == 2][0]
        self.assertEqual((r["mem_mb"], r["up_s"] >= 90), (512, True))
        self.assertGreater(r["cpu_pct"], 0)
        self.assertEqual(r["cpu_s"], calls["n"] * 2.0)                            # the running total, for the ordered start's own samples

    def test_port_busy_reason(self):
        self.busy.add(32898)
        L = self.launcher()
        L.reconcile([vios()])
        self.assertEqual(self.states(L)[(LAB, 2)], ("failed", "console port 32898 is in use on this machine"))
        self.assertEqual(self.host.count("systemd-run"), 0)
        L.reconcile([vios()])                                                        # stays failed until the master removes it
        self.assertEqual(self.host.count("systemd-run"), 0)
        L.reconcile([])
        self.assertEqual(self.states(L), {})

    def test_image_error_is_the_failure_reason(self):
        L = self.launcher(Cache(self.tmp, fail=images.ImageError("virtioa.qcow2: checksum mismatch, the copy was deleted")))
        L.reconcile([vios()])
        st, why = self.states(L)[(LAB, 2)]
        self.assertEqual(st, "failed")
        self.assertIn("checksum mismatch", why)

    def test_a_device_that_dies_is_reported_failed_with_its_last_log_line(self):
        L = self.launcher()
        L.reconcile([vios()])
        L.reconcile([vios()])
        open(f"{self.wd()}/wrapper.txt", "w").write("starting\nqemu-system-x86_64: could not open disk image\n")
        self.host.units.clear()                                                      # the unit is gone
        L.reconcile([vios()])
        st, why = self.states(L)[(LAB, 2)]
        self.assertEqual(st, "failed")
        self.assertIn("could not open disk image", why)
        L.reconcile([vios()])
        self.assertEqual(self.host.count("systemd-run"), 1)                          # no restart loop

    def test_slow_image_copy_does_not_block_reconcile(self):
        gate = threading.Event()
        L = self.launcher(Cache(self.tmp, gate=gate), threaded=True)
        L.reconcile([vios()])                                                        # returns at once
        self.assertEqual(self.states(L), {(LAB, 2): ("starting", "")})
        L.reconcile([vios()])                                                        # still copying: no second start
        self.assertEqual(self.host.count("systemd-run"), 0)
        gate.set()
        L.jobs[(LAB, 2)].join(5)
        L.reconcile([vios()])
        self.assertEqual(self.host.count("systemd-run"), 1)
        self.assertEqual(self.states(L)[(LAB, 2)][0], "running")


class OldLook(Base):
    def test_a_device_started_after_the_pass_looked_is_never_called_dead(self):
        """One pass reads what runs at its start. A start that finishes after that read left a device that "was launched
        and is not among the running": it was taken for a device that died (and a container was cleaned away under it)."""
        L = self.launcher()
        L.reconcile([vios()])
        real = L.adopt
        L.adopt = lambda: {}                                                       # the list this pass read, before the start finished
        L.reconcile([vios()])
        self.assertNotEqual(self.states(L)[(LAB, 2)][0], "failed")                 # a fresh look at that one unit says it runs
        L.adopt = real
        del self.host.units[f"twinax-{LAB[:8]}-2"]                                   # and one that really is gone is still said so
        L.reconcile([vios()])
        self.assertEqual(self.states(L)[(LAB, 2)][0], "failed")


class SaysWhy(Base):
    """Every stop leaves a line that says why; a wipe that is done is reported; a held console port names its holder."""

    def test_a_device_the_server_no_longer_asks_for_is_stopped_with_a_line(self):
        L = self.launcher()
        L.reconcile([vios()])
        with self.assertLogs("twinax-agent", "INFO") as logs:
            L.reconcile([], wipe=[{"lab": LAB, "node": 2}])
        self.assertEqual(self.host.stopped, [f"twinax-{LAB[:8]}-2"])
        self.assertTrue(any(f"{LAB[:8]}/2: stopping it, the server no longer asks" in l and "disk to be deleted" in l for l in logs.output), logs.output)

    def test_a_wipe_is_reported_once_its_folder_is_gone_and_only_then(self):
        L = self.launcher()
        L.reconcile([vios()])
        self.assertTrue(os.path.isdir(self.wd()))
        L.reconcile([], wipe=[{"lab": LAB, "node": 2}])                       # this pass stops the unit: it still ran when the pass looked
        self.assertEqual(L.wiped, [])
        with self.assertLogs("twinax-agent", "INFO") as logs:
            L.reconcile([], wipe=[{"lab": LAB, "node": 2}, {"lab": "never-here", "node": 7}])
        self.assertFalse(os.path.exists(self.wd()))
        self.assertEqual(sorted(L.wiped), sorted([(LAB, 2), ("never-here", 7)]))      # nothing of it is here (any more): done
        self.assertTrue(any("its disk here is deleted" in l for l in logs.output), logs.output)
        L.reconcile([vios()], wipe=[{"lab": LAB, "node": 2}])                 # wanted again: never wiped, never reported
        self.assertEqual(L.wiped, [])

    def test_a_start_marked_wipe_first_deletes_the_old_folder_before_it_starts_and_only_once(self):
        """Review of lane L5, item 3: a start put on the list while its wipe was still pending cancelled the wipe, and the
        device came back on its old disk. The mark makes the agent delete the old folder first, then confirm."""
        L = self.launcher()
        L.reconcile([vios()])
        L.reconcile([])                                                      # stopped: its disk stays here
        old = os.path.join(self.wd(), "old-data")
        open(old, "w").close()
        units = []
        real = L.run
        L.run = lambda cmd, *a, **k: (units.append(os.path.exists(old)) if cmd[0] == "systemd-run" else None, real(cmd, *a, **k))[1]
        L.reconcile([vios(wipe_first=7)])
        self.assertEqual(units, [False])                                     # the folder was gone when the unit was made
        self.assertEqual(L.wiped, [(LAB, 2)])                                # confirmed: the master takes the mark off
        open(old, "w").close()                                               # what the new run writes is its own
        L.reconcile([vios(wipe_first=7)])                                    # the mark is still there (not yet taken off): never again
        self.assertTrue(os.path.exists(old))
        self.assertEqual(L.wiped, [(LAB, 2)])
        L.reconcile([vios()])                                                # taken off: nothing to say any more
        self.assertEqual(L.wiped, [])

    def test_a_marked_device_that_already_runs_is_confirmed_only_after_an_update_from_an_agent_without_records(self):
        """The first pass of an agent that never wrote its marks down (updated from one that kept them in memory) takes a
        running unit as wiped: the agent before it may have wiped and started it."""
        L = self.launcher()
        L.reconcile([vios()])
        os.remove(os.path.join(L.root, "wipe-first.json"))                   # as an older agent left it: no record at all
        open(os.path.join(self.wd(), "new-data"), "w").close()
        L2 = self.launcher()
        L2.reconcile([vios(wipe_first=7)])
        self.assertTrue(os.path.exists(os.path.join(self.wd(), "new-data")))
        self.assertEqual(L2.wiped, [(LAB, 2)])

    def test_a_running_unit_with_no_record_of_the_mark_is_stopped_and_wiped_never_called_done(self):
        """Codex part 3, A16: a member that missed a removal saw the new device's start while the old unit still ran; the
        running unit counted as proof of the wipe, the server cleared the mark, and the old disk lived on."""
        L = self.launcher()
        L.reconcile([vios()])
        open(os.path.join(self.wd(), "old-data"), "w").close()
        L.reconcile([vios(wipe_first=7)])
        self.assertEqual(L.wiped, [])                                        # not told as done
        self.assertTrue(os.path.exists(os.path.join(self.wd(), "old-data")))  # not deleted under a unit that still runs
        self.assertEqual(self.host.count("systemctl", "stop"), 1)            # its old unit is stopped first
        L.reconcile([vios(wipe_first=7)])                                    # next pass: nothing runs, the wipe goes, then the start
        self.assertFalse(os.path.exists(os.path.join(self.wd(), "old-data")))
        self.assertEqual(L.wiped, [(LAB, 2)])

    def test_a_device_wiped_after_its_old_unit_was_stopped_starts(self):
        """agy A-20: its old run, ended for the wipe, read "the device stopped on its own" and it was never started."""
        L = self.launcher()
        L.reconcile([vios()])
        starts = self.host.count("systemd-run")
        for _ in range(3):
            L.reconcile([vios(wipe_first=7)])
        self.assertNotEqual(self.states(L)[(LAB, 2)][0], "failed", self.states(L))
        self.assertEqual(self.host.count("systemd-run"), starts + 1)

    def test_a_wipe_waits_for_a_start_that_is_under_way(self):
        """agy A-21: told as done while the start went on, which made the folder and its day-0 record again."""
        L, on, there = self.launcher(threaded=True), threading.Event(), threading.Event()
        def launch(k, e):
            there.set(); on.wait(10)
            os.makedirs(self.wd(), exist_ok=True)
        L._launch = launch
        L.reconcile([vios()])
        there.wait(10)
        L.reconcile([], wipe=[{"lab": LAB, "node": 2}])
        self.assertEqual(L.wiped, [])
        on.set(); L.jobs[(LAB, 2)].join(10)
        L.reconcile([], wipe=[{"lab": LAB, "node": 2}])
        self.assertEqual((L.wiped, os.path.exists(self.wd())), ([(LAB, 2)], False))

    def test_a_start_that_ends_while_the_pass_looks_is_not_wiped_under_its_unit(self):
        """The unit appears just after the running ones were listed and the thread ends: neither said it was there."""
        L = self.launcher()
        L.reconcile([vios()])
        job, look = unittest.mock.Mock(), L.adopt
        job.is_alive.return_value = True
        L.jobs[(LAB, 2)] = job
        def adopt():
            job.is_alive.return_value = False                                # it ended, its unit was not in the list yet
            look()
            return {}
        with patch.object(L, "adopt", adopt):
            L.reconcile([], wipe=[{"lab": LAB, "node": 2}])
        self.assertEqual((L.wiped, os.path.exists(self.wd())), ([], True))

    def test_a_wipe_done_before_a_start_is_never_done_again_after_the_host_restarts(self):
        """Audit 12-08, M45: the marks applied lived in memory only. The master never got the confirmation, the host
        restarted (nothing runs, a new agent), the same mark came again, and the folder the device had written to since
        was deleted."""
        L = self.launcher()
        L.reconcile([vios()])
        L.reconcile([])
        L.reconcile([vios(wipe_first=7)])                                    # wiped, then started
        new = os.path.join(self.wd(), "new-data")
        open(new, "w").close()                                               # what the device wrote since
        self.host.units.clear()                                              # the host restarted: no unit, a new agent run
        L2 = self.launcher()
        L2.reconcile([vios(wipe_first=7)])
        self.assertTrue(os.path.exists(new))
        self.assertEqual(L2.wiped, [(LAB, 2)])                               # confirmed again, so the master takes the mark off
        L2.reconcile([vios()])
        L3 = self.launcher()
        self.assertEqual(L3.wipe_first, {})                                  # a mark taken off is forgotten on disk too
        L3.reconcile([])                                                     # stopped again (a wipe is of a stopped device)
        L3.reconcile([vios(wipe_first=9)])                                   # a later wipe is another mark: that one is done
        self.assertFalse(os.path.exists(new))

    def test_a_wipe_that_cannot_be_written_down_does_not_start_the_device(self):
        L = self.launcher()
        L.reconcile([vios()])
        L.reconcile([])
        with patch.object(launcher, "_write_text", side_effect=OSError("disk full")), self.assertLogs("twinax-agent", "WARNING"):
            L.reconcile([vios(wipe_first=7)])
        self.assertEqual((self.states(L)[(LAB, 2)][0], L.wiped, self.host.count("systemd-run")), ("failed", [], 1))
        L.reconcile([vios(wipe_first=7)])                                    # written down now: the start goes on
        self.assertEqual((self.states(L)[(LAB, 2)][0], L.wiped), ("starting", [(LAB, 2)]))

    def test_a_folder_that_cannot_be_deleted_fails_the_start(self):
        L = self.launcher()
        L.reconcile([vios()])
        L.reconcile([])
        with patch.object(launcher.shutil, "rmtree", lambda *a, **k: None):
            L.reconcile([vios(wipe_first=7)])
        self.assertEqual(self.states(L)[(LAB, 2)][0], "failed")
        self.assertIn("could not be deleted", self.states(L)[(LAB, 2)][1])
        self.assertEqual((L.wiped, self.host.count("systemd-run")), ([], 1))     # only the first start's unit: never on the old disk
        L.reconcile([vios(wipe_first=7)])                                    # it can be deleted now: the start goes on
        self.assertEqual((self.states(L)[(LAB, 2)][0], L.wiped), ("starting", [(LAB, 2)]))

    def test_park_and_freeze_say_why(self):
        L = self.launcher()
        L.reconcile([vios()])
        with self.assertLogs("twinax-agent", "INFO") as logs:
            L.freeze(True)
            L.park("the server was shut down")
        self.assertTrue(any("freezing 1 device" in l for l in logs.output), logs.output)
        self.assertTrue(any("stopping every device here" in l and "the server was shut down" in l for l in logs.output), logs.output)

    def test_a_device_parked_by_the_servers_shutdown_starts_again_at_its_return(self):
        """12-03 (Y6 rerun): after the master's reboot a lab wanted running came back without its member device: parked by
        the shutdown, it stayed failed while the master still wanted it. unpark(why) lets the next pass start it; a device
        parked for another reason (the server silent) keeps waiting for the user."""
        L = self.launcher()
        L.reconcile([vios()])
        why = "the server was shut down: stopped here, the disk is kept"
        L.park(why)
        self.assertEqual(self.states(L)[(LAB, 2)][0], "failed")
        L.reconcile([vios()])
        self.assertEqual(self.states(L)[(LAB, 2)][0], "failed")           # waits: nothing starts on its own
        self.assertEqual(L.unpark("the server did not answer for 10 minutes: stopped here, the disk is kept"), [])
        self.assertEqual(L.unpark(why), [(LAB, 2)])
        L.reconcile([vios()])
        self.assertIn(self.states(L)[(LAB, 2)][0], ("starting", "running"))

    def test_unpark_starts_only_what_is_still_wanted_and_never_another_failure(self):
        """Fable 12-03: a device failed for its own reason before the park stays failed; one no longer wanted is not
        started; a silent-parked device survives an unpark of the shutdown; the caches of an unparked device are cleared."""
        L = self.launcher()
        L.reconcile([vios()])
        L.states[(LAB, 2)] = {"state": "failed", "reason": "the device stopped on its own"}
        why = "the server was shut down: stopped here, the disk is kept"
        L.park(why)
        self.assertEqual(L.unpark(why), [])                                     # its own failure: still the user's
        L2 = self.launcher()
        L2.reconcile([vios()])
        silent = "the server did not answer for 10 minutes: stopped here, the disk is kept"
        L2.park(silent)
        self.assertEqual(L2.unpark(why), [])                                    # parked as silent: waits for the user
        self.assertEqual(self.states(L2)[(LAB, 2)][0], "failed")
        L3 = self.launcher()
        L3.reconcile([vios()])
        L3.park(why)
        L3.wired[(LAB, 2)] = "old-signature"
        self.assertEqual(L3.unpark(why), [(LAB, 2)])
        self.assertNotIn((LAB, 2), L3.wired)
        L3.reconcile([])                                                        # no longer wanted at the return
        self.assertNotIn((LAB, 2), self.states(L3))

    def test_a_console_port_held_by_someone_names_the_holder(self):
        self.busy.add(32898)
        real = self.host.run
        def run(cmd):
            if list(cmd)[:1] == ["ss"]:
                return 0, 'ESTAB 0 0 192.168.1.5:32898 192.168.1.9:8491 users:(("python3",pid=4242,fd=7))\n'
            return real(cmd)
        L = launcher.Launcher(self.tmp, Cache(self.tmp), run=run, port_free=lambda p: p not in self.busy, port_open=lambda p: True, threaded=False)
        launcher_wait, L._wait_free = L._wait_free, lambda p, seconds=0: p not in self.busy
        with self.assertLogs("twinax-agent", "WARNING") as logs:
            L.reconcile([vios()])
        why = self.states(L)[(LAB, 2)]
        self.assertEqual(why[0], "failed")
        self.assertIn("console port 32898 is in use on this machine: a connection of python3 (pid 4242) to 192.168.1.9:8491", why[1])
        self.assertTrue(any("not started" in l and "python3 (pid 4242)" in l for l in logs.output), logs.output)

    def test_port_holder_tells_a_listener_from_a_connection(self):
        self.assertIn("telnetd (pid 9) listens on it", launcher.port_holder(5, lambda c: (0, 'LISTEN 0 5 0.0.0.0:5 0.0.0.0:* users:(("telnetd",pid=9,fd=3))\n')))
        self.assertEqual(launcher.port_holder(5, lambda c: (1, "")), "")
        self.assertEqual(launcher.port_holder(5, lambda c: (0, "")), "")

    def test_a_start_that_sits_in_one_step_says_which(self):
        gate = threading.Event()
        L = self.launcher(cache=Cache(self.tmp, gate=gate), threaded=True)
        L.reconcile([vios()])
        try:
            for _ in range(200):
                if (L.steps.get((LAB, 2)) or ("",))[0].startswith("getting its disk ready"):
                    break
                time.sleep(0.01)
            what, since, n = L.steps[(LAB, 2)]
            L.steps[(LAB, 2)] = (what, since - launcher.SLOW_STEP_S - 1, n)       # as if it had been there that long
            with self.assertLogs("twinax-agent", "WARNING") as logs:
                L.reconcile([vios()])
            self.assertTrue(any("its start has been getting its disk ready" in l for l in logs.output), logs.output)
            self.assertIn("getting its disk ready", self.states(L)[(LAB, 2)][1])   # the master sees it too
        finally:
            gate.set()
            L.jobs[(LAB, 2)].join(5)
        self.assertNotIn((LAB, 2), L.steps)


def iol():
    return {"lab": LAB, "node": 7, "name": "SW7", "type": "iol", "image": "L2-ADV.bin", "cpu": 1, "ram": 512, "ethernet": 1, "console": "telnet",
            "console_port": 32903, "qemu": None,
            "iol": {"app_id": 7, "nvram": 1024, "ethernet": 1, "serial": 0, "files": [{"file": "L2-ADV.bin", "size": 3}, {"file": "iourc", "size": 2}],
                    "libs": [{"file": "libcrypto.so.4", "size": 1}]},
            "ports": [{"iface": i, "mac": "", "net_vni": VNI if i == 0 else None, "net_remotes": []} for i in (0, 16, 32, 48)]}


class Iol(Base):
    """twinax's own IOL builder: the device's standard streams are the recorder's connection, twinax-iol carries its frames."""

    def rec(self):
        asked = []
        def call(req):
            asked.append(req)
            if req["op"] == "ping":
                return {"ok": True, "native": True}
            if req["op"] == "list":
                return {"ok": True, "devices": [{"lab": LAB, "node": 7, "tag": launcher.TAG, "connected": True, "upstream": {"listen": "x"}, "serve": 32903}]}
            return {"ok": True}
        return call, asked

    def launcher_with(self, call):
        cache = Cache(self.tmp)
        real = cache.ensure
        def ensure(kind, image, files):
            got = real(kind, image, files)
            for p in got.values():
                open(p, "w").close()
            return got
        cache.ensure = ensure
        return launcher.Launcher(self.tmp, cache, run=self.host.run, port_free=lambda p: True, port_open=lambda p: True, threaded=False, recorder=call)

    def test_the_command_line_names_every_port_by_its_byte_and_the_devices_own_arguments(self):
        cmd = launcher.iol_command(iol(), "/img/L2-ADV.bin", "/bin/twinax-iol")
        self.assertEqual(cmd, ["/bin/twinax-iol", "run", "--id", "7", "--bridge", "1023",
                               "--port", "0/0=nt9858adcd0700", "--port", "0/1=nt9858adcd0710", "--port", "0/2=nt9858adcd0720", "--port", "0/3=nt9858adcd0730",
                               "--", "/img/L2-ADV.bin", "-e", "1", "-s", "0", "-n", "1024", "-q", "-m", "512", "7"])
        two = iol(); two["iol"]["ethernet"] = 2
        two["ports"] = [{"iface": i, "mac": "", "net_vni": None, "net_remotes": []} for i in (0, 1, 16, 17)]
        self.assertIn("1/1=nt9858adcd0711", launcher.iol_command(two, "/i", "/r"))       # e1/1: group 1, unit 1
        woken = launcher.iol_command(iol(), "/i", "/r", "/wd/wake.sock")
        self.assertEqual(woken[woken.index("--") - 2:woken.index("--")], ["--wake", "/wd/wake.sock"])
        bad = iol(); bad["iol"]["app_id"] = 1023
        with self.assertRaises(launcher.LaunchError):
            launcher.iol_command(bad, "/i", "/r")

    def test_the_console_is_the_recorders_connection_and_nothing_else(self):
        plan = launcher.console_plan(iol(), "/wd", True, wrap="/bin/twinax-console")
        self.assertEqual(plan["wrap"], ["/bin/twinax-console", "exec-with", "/wd/console.sock", "--stdio", "--"])
        self.assertEqual(plan["attach"], {"upstream": {"listen": "/wd/console.sock", "wake": "/wd/wake.sock"}, "serve": 32903, "tag": launcher.TAG})
        self.assertEqual(plan["wake"], "/wd/wake.sock")                          # the keystroke wake: recorder and runner, one socket
        for up, wrap in ((False, "/bin/twinax-console"), (True, None)):
            with self.assertRaises(launcher.LaunchError):                         # never an IOL nobody records or can reach
                launcher.console_plan(iol(), "/wd", up, wrap=wrap)

    def test_it_starts_in_a_unit_with_its_own_tmp_its_libraries_and_its_licence(self):
        call, asked = self.rec()
        L = self.launcher_with(call)
        with patch.object(launcher, "native_console", lambda: "/bin/twinax-console"), patch.object(launcher, "native_iol", lambda: "/bin/twinax-iol"), \
                patch.object(launcher, "runner_wakes", lambda r: True):
            L.reconcile([iol()])
            L.reconcile([iol()])
        self.assertEqual(self.states(L), {(LAB, 7): ("running", "")})
        unit = self.host.units[f"twinax-{LAB[:8]}-7"]["cmd"]
        self.assertIn("TemporaryFileSystem=/tmp:mode=1777,size=16m", unit)              # never a part of the host's /tmp, which may be full
        tail = unit[unit.index("--") + 1:]
        self.assertEqual(tail[0], launcher.ENTRY)
        self.assertTrue(tail[1].startswith("LD_LIBRARY_PATH=") and tail[1].endswith("/iol/lib"), tail[1])
        self.assertEqual(tail[2:4], [f"IOURC={os.path.join(self.wd(7), 'iourc')}", f"HOME={self.wd(7)}"])      # IOL is told where its licence is
        # its unit is started first and waits for one word (the service manager is slow right after new interfaces appear)
        self.assertEqual(tail[4:8], ["sh", "-c", f'timeout {launcher.GO_WAIT_S} cat "$$0" > /dev/null && exec "$$@"', os.path.join(self.wd(7), "go")])
        self.assertEqual(tail[8:13], ["/bin/twinax-console", "exec-with", os.path.join(self.wd(7), "console.sock"), "--stdio", "--"])
        self.assertEqual(tail[13:15], ["/bin/twinax-iol", "run"])
        self.assertTrue(os.path.exists(os.path.join(self.wd(7), "iourc")))         # the licence, where the device runs
        self.assertEqual(self.host.count("ip", "tuntap", "add"), 4)                # its four ports: made by the launcher (they outlive
        cmds = self.host.cmds                                                      # the runner's worker), after the unit, before the word
        self.assertLess(next(i for i, c in enumerate(cmds) if c[0] == "systemd-run"), next(i for i, c in enumerate(cmds) if c[:3] == ["ip", "tuntap", "add"]))
        wake = os.path.join(self.wd(7), "wake.sock")
        self.assertTrue(any(r.get("op") == "attach" and r["upstream"] == {"listen": os.path.join(self.wd(7), "console.sock"), "wake": wake} for r in asked))
        self.assertEqual(tail[tail.index("--wake") + 1], wake)                    # the runner takes the wakes on the same socket
        self.assertTrue(os.access(os.path.join(self.tmp, "iol", "bin", "L2-ADV.bin"), os.X_OK))

    def runner(self, usage):
        p = os.path.join(self.tmp, f"runner{len(os.listdir(self.tmp))}")
        with open(p, "w") as f:
            f.write(f"#!/bin/sh\necho '{usage}' >> {p}.asked\necho 'usage: twinax-iol run --id <n> --bridge <n> {usage} -- <IOL binary>' >&2\nexit 2\n")
        os.chmod(p, 0o755)
        return p

    def test_a_runner_that_does_not_know_wake_is_never_given_it(self):
        old, new = self.runner("[--port <bay>/<unit>=<tap>]..."), self.runner("[--port <bay>/<unit>=<tap>]... [--wake <socket>]")
        self.assertFalse(launcher.runner_wakes(old))                             # an older binary beside a newer launcher
        self.assertTrue(launcher.runner_wakes(new))
        self.assertFalse(launcher.runner_wakes("/nonexistent/twinax-iol"))
        for _ in range(3):
            launcher.runner_wakes(old)
        self.assertEqual(len(open(old + ".asked").read().splitlines()), 1)       # asked once per binary, not per start
        call, asked = self.rec()
        L = self.launcher_with(call)
        with patch.object(launcher, "native_console", lambda: "/bin/twinax-console"), patch.object(launcher, "native_iol", lambda: old):
            L.reconcile([iol()])
            L.reconcile([iol()])
        self.assertEqual(self.states(L), {(LAB, 7): ("running", "")})
        unit = self.host.units[f"twinax-{LAB[:8]}-7"]["cmd"]
        self.assertNotIn("--wake", unit)                                         # the device starts, without the wake

    def test_without_the_runner_or_the_native_recorder_it_says_why(self):
        call, _ = self.rec()
        L = self.launcher_with(call)
        with patch.object(launcher, "native_console", lambda: "/bin/twinax-console"), patch.object(launcher, "native_iol", lambda: None):
            L.reconcile([iol()])
        self.assertIn("no IOL runner", self.states(L)[(LAB, 7)][1])
        L2 = self.launcher_with(lambda req: {"ok": True} if req["op"] != "ping" else {"ok": True, "native": False})
        with patch.object(launcher, "native_iol", lambda: "/bin/twinax-iol"):
            L2.reconcile([iol()])
        self.assertIn("native console recorder", self.states(L2)[(LAB, 7)][1])


class Tunnels(Base):
    def vxlans(self):
        return [c for c in self.host.cmds if c[:3] == ["ip", "link", "add"] and "vxlan" in c]

    def test_the_networks_tunnel_has_the_spec_vni_and_df_unset(self):
        L = self.launcher()
        L.reconcile([vios()])
        (c,) = self.vxlans()
        self.assertEqual(c[3], net.vxlan_name(VNI))
        for want in (["id", str(VNI)], ["dstport", "4789"], ["df", "unset"]):
            i = c.index(want[0])
            self.assertEqual(c[i:i + 2], want)
        self.assertFalse({"local", "remote"} & set(c))                        # every peer from the address its own route gives
        self.assertEqual(self.host.fdb, {net.vxlan_name(VNI): [PEER]})
        self.assertIn("nolearning", c)
        self.assertIn(["ip", "link", "set", "dev", "nb%d" % VNI, "up"], self.host.cmds)
        self.assertIn(["ip", "link", "set", "dev", "nt9858adcd0200", "master", f"nb{VNI}"], self.host.cmds)   # the tap joins the network bridge
        self.assertIn(["ip", "link", "set", "dev", "nt9858adcd0201", "nomaster"], self.host.cmds)             # uncabled NIC: no bridge
        self.assertTrue(len(net.vxlan_name(VNI)) <= 15)
        self.assertIn(["ip", "link", "set", "dev", net.vxlan_name(VNI), "mtu", "1500"], self.host.cmds) # guest frames of 1500 cross

    def test_a_live_moves_target_is_wired_before_its_qemu_starts_and_the_flip_changes_nothing(self):
        L = self.launcher()
        L.reconcile([vios(incoming=True)])
        n = next(i for i, c in enumerate(self.host.cmds) if c[0] == "systemd-run")
        before = self.host.cmds[:n]
        self.assertIn(["ip", "link", "set", "dev", "nt9858adcd0200", "master", f"nb{VNI}"], before)    # paused, but on its network already
        self.assertTrue(any(c[:3] == ["ip", "link", "add"] and "vxlan" in c for c in before))
        self.assertIn("-incoming", self.host.units[next(iter(self.host.units))]["argv"])
        m = len(self.host.cmds)
        L.reconcile([vios()])                                                        # the flip: same ports, no longer incoming
        self.assertEqual([c for c in self.host.cmds[m:] if c[:2] == ["ip", "link"] and c[2] in ("add", "del", "set")], [])
        self.assertEqual((self.host.count("systemd-run"), self.host.stopped), (1, []))

    def test_df_is_left_alone_when_the_pair_carries_1600(self):
        L = self.launcher()
        L.mtu = {PEER: 1600}
        L.reconcile([vios()])
        (c,) = self.vxlans()
        self.assertEqual(c[c.index("df") + 1], "inherit")

    def test_a_machine_that_left_is_taken_off_while_another_device_starts(self):
        """Readers 12-15, T2: the same machine by its other address: it was sent everything twice until no start ran."""
        L = self.launcher()
        L.reconcile([vios()])
        ready = threading.Event()
        self.addCleanup(ready.set)
        L.jobs[("other", 9)] = threading.Thread(target=ready.wait, args=(60,), daemon=True)      # its image is being copied
        L.jobs[("other", 9)].start()
        L.reconcile([vios(remotes=(PEER2,))])
        self.assertEqual(self.host.fdb, {net.vxlan_name(VNI): [PEER2]})

    def test_remote_added_and_removed_in_place_without_a_restart(self):
        L = self.launcher()
        L.reconcile([vios()])
        L.reconcile([vios(remotes=(PEER, PEER2))])                                  # another machine joined the network
        self.assertEqual(self.host.fdb, {net.vxlan_name(VNI): [PEER, PEER2]})
        self.assertEqual(len(self.vxlans()), 1)                                     # the kernel takes one per network
        L.reconcile([vios(remotes=(PEER2,))])                                       # the first one left
        self.assertEqual(self.host.fdb, {net.vxlan_name(VNI): [PEER2]})
        self.assertIn(net.vxlan_name(VNI), self.host.links)
        L.reconcile([vios(remotes=())])
        self.assertFalse([n for n in self.host.links if n.startswith("nx")])
        self.assertIn(f"nb{VNI}", self.host.links)                                  # the local bridge stays for the taps
        self.assertEqual(self.host.count("systemd-run"), 1)                         # the device never restarted
        self.assertEqual(self.host.stopped, [])

    def test_no_route_to_the_peer_is_retried_not_remembered(self):
        orig = self.host.run
        down = {"on": True}

        def run(c):
            if c[:5] == ["ip", "-4", "-o", "route", "get"] and down["on"]:
                return 2, "RTNETLINK answers: Network is unreachable"
            return orig(c)
        self.host.run = run
        L = launcher.Launcher(self.tmp, Cache(self.tmp), run=lambda c: self.host.run(c), port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        L.reconcile([vios()])
        self.assertEqual(self.vxlans(), [])
        down["on"] = False
        L.reconcile([vios()])
        self.assertEqual(len(self.vxlans()), 1)


class FakeLink:
    def __init__(self, desired):
        self.desired, self.gets, self.posts, self.fail_get = desired, 0, [], False

    def get(self, path):
        assert path == "/desired"
        self.gets += 1
        if self.fail_get:
            raise ConnectionError("down")
        return copy.deepcopy(self.desired)

    def post(self, path, body):
        self.posts.append((path, body))
        return {"ok": True}


def agent_dir():
    d = tempfile.mkdtemp()
    open(os.path.join(d, "id"), "w").write("abc123")
    return d


class AgentSync(Base):
    def make(self, desired, **kw):
        self.link = FakeLink(desired)
        self.L = self.launcher()
        self.clock = [1000.0]
        self.agent = twinax_agent.Agent(agent_dir(), link=self.link, sleep=lambda s: None, probe=lambda: {}, resources=lambda: {},
                                      launcher=self.L, sh=self.host.run, clock=lambda: self.clock[0], **kw)
        return self.agent

    def desired(self, v=5, devices=None, probe=(PEER,), wipe=(), **extra):
        return {"v": v, "devices": devices if devices is not None else [vios()], "wipe": list(wipe), "probe": [{"peer": p} for p in probe], **extra}

    def test_a_changed_lab_list_is_pulled_and_swept_without_a_new_desired_version(self):
        a = self.make(self.desired(labs=[LAB], labs_h="h1", devices=[]))
        os.makedirs(os.path.join(self.tmp, "labs", "dead-lab", "1"))
        os.utime(os.path.join(self.tmp, "labs", "dead-lab"), (time.time() - 600, time.time() - 600))
        self.link.post = lambda path, body: {"ok": True, "desired_v": 5, "labs_h": self.link.desired["labs_h"]}
        a.heartbeat()
        a.sync()
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "labs", "dead-lab")))
        gets = self.link.gets
        a.sync()
        self.assertEqual(self.link.gets, gets)                                      # nothing new announced: no pull
        os.makedirs(os.path.join(self.tmp, "labs", "dead2", "1"))
        os.utime(os.path.join(self.tmp, "labs", "dead2"), (time.time() - 600, time.time() - 600))
        self.link.desired["labs_h"] = "h2"
        a.heartbeat()                                                               # its reply: the set of labs changed
        a.sync()
        self.assertEqual(self.link.gets, gets + 1)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "labs", "dead2")))

    def test_stat_figures_alone_do_not_trigger_a_report(self):
        a = self.make(self.desired())
        a.want_v = 5
        a.sync()
        a.sync()                                                                    # starting -> running settles
        n = len(self.link.posts)
        self.L.usage[(LAB[:8], 2)] = {"cpu_pct": 12.0, "mem_mb": 300, "up_s": 5}
        self.L.disk_seen[(LAB, 2)] = (float("inf"), 77)                             # its disk use moved too (C1-12)
        a.sync()
        self.assertEqual(len(self.link.posts), n)
        self.clock[0] += twinax_agent.STATS_EVERY_S + 1                               # ...but they are refreshed every few seconds
        a.sync()
        self.assertEqual(len(self.link.posts), n + 1)
        self.assertEqual(self.link.posts[-1][1]["running"][0]["cpu_pct"], 12.0)

    def test_the_members_the_master_lists_are_kept_for_the_member_to_member_checks(self):
        """Audit 12-13, E2-08: a removed member's certificate is refused once the master's list no longer names it."""
        a = self.make(self.desired(members=["m1", "m2", 7]))
        a.want_v = 5
        a.sync()
        self.assertEqual(a.desired["members"], {"m1", "m2"})
        b = self.make(self.desired())                                               # a master from before: not told
        b.want_v = 5
        b.sync()
        self.assertIsNone(b.desired["members"])

    def test_desired_is_fetched_only_when_its_version_changes_and_reported_with_v(self):
        self.host.ping_ok[(PEER, 1472)] = True
        a = self.make(self.desired())
        a.sync()
        self.assertEqual(self.link.gets, 0)                                         # the heartbeat has not announced anything yet
        a.want_v = 5                                                                # heartbeat reply: desired_v
        a.sync()
        a.sync()
        self.assertEqual(self.link.gets, 1)
        path, body = self.link.posts[0]
        self.assertEqual((path, body["v"], body["id"]), ("/report", 5, "abc123"))
        self.assertEqual(body["running"], [{"lab": LAB, "node": 2, "state": "starting", "reason": "", "disk_mb": 0}])   # its folder, empty
        self.assertEqual(self.link.posts[-1][1]["running"][0]["state"], "running")
        self.assertEqual(self.host.count("systemd-run"), 1)

    def test_master_never_heard_means_nothing_is_stopped_or_swept(self):
        self.host.units["twinax-9858adcd-2"] = {"cmd": [], "argv": []}
        self.host.links |= {"nt2_0", "nb5"}
        a = self.make(self.desired())
        a.sync()                                                                    # restart while the master is down
        a.sync()
        self.assertEqual((self.host.stopped, self.link.posts), ([], []))
        self.assertIn("nt2_0", self.host.links)

    def test_heartbeat_reply_sets_the_wanted_version(self):
        a = self.make(self.desired())
        a.link.post = lambda path, body: {"ok": True, "desired_v": 42}
        a.heartbeat()
        self.assertEqual(a.want_v, 42)

    def test_fetch_failure_keeps_everything_running(self):
        a = self.make(self.desired())
        a.want_v = 5
        a.sync()
        self.link.fail_get = True
        a.want_v = 6
        a.sync()
        self.assertEqual(self.host.stopped, [])
        self.assertEqual(self.host.count("systemd-run"), 1)

    def test_probe_result_is_reported_with_the_largest_passing_size(self):
        self.host.ping_ok[(PEER, 1472)] = True
        a = self.make(self.desired())
        a.want_v = 5
        a.sync()
        probes = self.link.posts[-1][1]["probes"]
        self.assertEqual(probes, [{"peer": PEER, "ok": True, "rtt_ms": 0.8, "mtu": 1472}])
        sizes = [int(c[c.index("-s") + 1]) for c in self.host.cmds if c[0] == "ping" and "-s" in c]
        self.assertEqual(sizes, [1600, 1472])                                       # 1600 first, then 1472
        self.assertEqual(self.L.mtu, {PEER: 1472})
        self.assertEqual(self.host.mtu["eth0"], 1500)                               # no raise: 1600 did not pass

    def test_probe_again_every_five_minutes_and_for_a_new_peer(self):
        self.host.ping_ok[(PEER, 1472)] = True
        a = self.make(self.desired())
        a.want_v = 5
        a.sync()                                                                    # a cable of the device ends there: known before it is wired
        n = self.host.count("ping")
        self.assertGreater(n, 0)
        a.sync()
        self.assertEqual(self.host.count("ping"), n)
        self.clock[0] += 100
        a.measure()
        self.assertEqual(self.host.count("ping"), n)
        self.clock[0] += 250
        a.measure()
        self.assertGreater(self.host.count("ping"), n)
        self.link.desired = self.desired(v=6, probe=(PEER, PEER2))                   # an address changed: the list differs
        a.want_v = 6
        n = self.host.count("ping")
        a.sync()
        a.measure()
        self.assertTrue(any(c[0] == "ping" and c[-1] == PEER2 for c in self.host.cmds[n:]))

    def test_an_address_that_never_answers_holds_back_no_start_stop_or_report(self):
        """The master's view lagged (2026-11-25: 12 stopped devices of 100 still listed 3 s later): probes of dead addresses
        (up to 12 s of pings each, every minute) ran inside the pass that starts, stops and reports."""
        a = self.make(self.desired(devices=[vpcs()], probe=(PEER, PEER2)))          # neither answers; no cable of ours ends on them
        a.want_v = 5
        a.sync()
        self.assertEqual(self.host.count("ping"), 0)
        self.assertEqual(self.link.posts[-1][0], "/report")                         # started and said so, without one ping
        self.clock[0] += 400                                                        # both are due again
        self.link.desired = self.desired(v=6, devices=[], probe=(PEER, PEER2))
        a.want_v = 6
        a.sync()
        self.assertEqual(self.host.count("ping"), 0)
        self.assertEqual(self.link.posts[-1][1]["running"], [])                     # stopped and said so, at once
        a.measure()
        self.assertGreater(self.host.count("ping"), 0)                              # they are still looked at: by the thread that measures
        self.assertTrue(a.kick.is_set())                                            # and what it finds is wired and reported at once

    def test_an_address_a_cable_ends_on_is_known_before_the_device_is_wired(self):
        self.host.ping_ok[(PEER, 1472)] = True
        dev = vpcs()
        dev["ports"][0]["net_remotes"] = [PEER]
        a = self.make(self.desired(devices=[dev]))
        a.want_v = 5
        a.sync()
        self.assertGreater(self.host.count("ping"), 0)
        self.assertEqual(a.launcher.mtu.get(PEER), 1472)

    def test_1600_raises_the_route_interface_mtu_and_leave_undoes_it(self):
        self.host.ping_ok[(PEER, 1600)] = True
        a = self.make(self.desired())
        a.want_v = 5
        a.sync()
        self.assertEqual(self.host.mtu["eth0"], 1600)
        saved = json.load(open(os.path.join(self.tmp, "restore.json")))
        self.assertEqual(saved["mtu"], {"eth0": 1500})
        self.assertEqual([p for p in self.link.posts[-1][1]["probes"]][0]["mtu"], 1600)
        done = twinax_agent.undo_mtu(net.Net(self.host.run))
        self.assertEqual((done, self.host.mtu["eth0"]), ({"eth0": 1500}, 1500))
        self.assertNotIn("mtu", json.load(open(os.path.join(self.tmp, "restore.json"))))

    def test_mtu_record_keeps_the_original_and_the_sysctl_part(self):
        json.dump({"sysctl": {"net.core.rmem_max": "212992"}}, open(os.path.join(self.tmp, "restore.json"), "w"))
        twinax_agent.record_mtu("eth0", 1500)
        twinax_agent.record_mtu("eth0", 1600)                                         # our own raise is never "the original"
        d = json.load(open(os.path.join(self.tmp, "restore.json")))
        self.assertEqual((d["mtu"], d["sysctl"]), ({"eth0": 1500}, {"net.core.rmem_max": "212992"}))

    def test_no_raise_for_a_peer_no_device_needs(self):
        self.host.ping_ok[(PEER2, 1600)] = True
        a = self.make(self.desired(probe=(PEER2,)))                                  # PEER2 is the master only: no tunnel to it
        a.want_v = 5
        a.sync()
        self.assertEqual(self.host.mtu["eth0"], 1500)

    def test_probe_peer_small_packets_only_and_unreachable(self):
        self.host.ping_ok[(PEER, "any")] = True
        self.assertEqual(twinax_agent.probe_peer(PEER, self.host.run), {"peer": PEER, "ok": True, "rtt_ms": 0.8, "mtu": None})
        self.assertEqual(twinax_agent.probe_peer(PEER2, self.host.run), {"peer": PEER2, "ok": False, "rtt_ms": None, "mtu": None})


class SELinuxEntry(unittest.TestCase):
    """Fedora/RHEL policy forbids systemd (init_t) to execute qemu: the unit starts it through env (a plain bin_t file)."""
    def test_unit_starts_through_env(self):
        cmd = launcher.unit_command({"type": "vpcs", "lab": "0123456789abcdef", "node": 3}, tempfile.mkdtemp(), ["vpcs", "-m", "3"])
        self.assertEqual(cmd[cmd.index("--") + 1:], ["/usr/bin/env", "vpcs", "-m", "3"])


class NodeIdentity(unittest.TestCase):
    """Each device gets its node's UUID (vIOS derives its MAC from it: two devices without one shared 0050.0100.8001)."""
    def spec(self, **kw):
        e = {"type": "qemu", "name": "S1", "ram": 512, "cpu": 1, "console_port": 33000, "node": 1, "lab": "0123456789abcdef", "ports": [],
             "qemu": {"arch": "x86_64", "nic": "e1000", "options": "-uuid 11111111-1111-1111-1111-111111111111 -machine type=pc", "disks": []}}
        e.update(kw)
        return e

    def test_uuid_passed_and_template_one_dropped(self):
        cmd = launcher.qemu_command(self.spec(uuid="905e8ede-93e8-4909-9f7b-b09c540f3d41"), {})
        self.assertEqual(cmd.count("-uuid"), 1)
        self.assertEqual(cmd[cmd.index("-uuid") + 1], "905e8ede-93e8-4909-9f7b-b09c540f3d41")

    def test_the_familys_cpu_topology_is_kept_when_it_fits_the_count(self):
        """Audit 12-13, D1-06: `-smp 3,sockets=1` (Aruba, licensed per socket) lost its topology with the family's count."""
        def smp(cpu, options):
            q = {"arch": "x86_64", "nic": "e1000", "options": options, "disks": []}
            cmd = launcher.qemu_command(self.spec(cpu=cpu, qemu=q), {})
            return cmd[cmd.index("-smp") + 1]
        self.assertEqual(smp(4, "-smp 3,sockets=1 -machine type=pc"), "4,sockets=1")
        self.assertEqual(smp(4, "-smp 2,sockets=2,cores=1,threads=1"), "4")                 # does not fit 4: left out
        self.assertEqual(smp(3, "-smp 3,sockets=3,maxcpus=8,bogus=x"), "3,sockets=3")       # only topology keys
        self.assertEqual(smp(2, "-machine type=pc"), "2")
        notes = []
        self.assertEqual(launcher.smp_value(3, "-smp 4,cores=2", notes), "3")
        self.assertIn("does not fit 3 CPUs", notes[0])

    def test_a_family_without_a_serial_port_gets_none_when_its_console_is_a_screen(self):
        """Audit 12-13, D1-09: `-serial none` (firewalls, servers) still got a serial port the guest never had."""
        self.assertTrue(launcher.serial_none("-machine type=pc -serial none -nographic"))
        self.assertFalse(launcher.serial_none("-serial mon:stdio"))
        self.assertFalse(launcher.serial_none("-machine type=pc"))
        src = open(launcher.__file__).read()
        self.assertIn('if serial_none((e.get("qemu") or {}).get("options")):', src)       # in the screen branch only

    def test_bad_or_missing_uuid_is_not_passed(self):
        for u in (None, "x; rm -rf /", "905E8EDE-93E8-4909-9F7B-B09C540F3D41-"):
            self.assertNotIn("-uuid", launcher.qemu_command(self.spec(uuid=u), {}))


class StartStillRunning(Base):
    """A device whose start still runs on its thread (its unit is up, no `launched` yet) is not "adopted after an agent
    restart": the start thread wires it itself, and a pass that wired it too ran a second net.wire beside it (two
    ensure_veth at once on one veth: deploy1-fixes12, c9692ef6/19, night of 2026-11-29)."""

    def test_a_pass_leaves_a_device_alone_while_its_start_job_runs_then_wires_it_as_any_running_one(self):
        L = self.launcher(threaded=True)
        k = (LAB, 1)
        self.host.units["twinax-9858adcd-1"] = {"cmd": [], "argv": []}         # the start made its unit a moment ago
        gate = threading.Event()
        self.addCleanup(gate.set)
        job = threading.Thread(target=gate.wait, args=(10,), daemon=True)    # the start thread, still wiring
        job.start()
        L.jobs[k] = job
        L.states[k] = {"state": "starting", "reason": ""}
        wired = []
        L.net.wire = lambda e, mtu=None: wired.append(int(e["node"])) or True
        L.reconcile([vpcs()])
        L.reconcile([vpcs()])
        self.assertEqual(wired, [])                                          # the start thread's own wiring only
        self.assertFalse(L.states[k].get("launched"))                        # not taken for an adoption
        self.assertEqual(self.states(L)[k], ("starting", ""))
        gate.set()
        job.join(5)
        L.states[k] = {"state": "starting", "reason": "", "launched": True}  # what the start thread records at its end
        L.reconcile([vpcs()])
        self.assertEqual(wired, [1])                                         # from then on, as any running device
        self.assertEqual(self.host.count("systemd-run"), 0)                  # and never a second start


class ConsoleAtTheEnd(Base):
    """A device that stopped on its own says, in the journal, how the recorder held its console at that look; and the
    recorder is never let go of a console in silence. Night of 2026-11-29 (c9692ef6/19): a container's shell ended 0.1 s
    after its start, and nothing said whether its terminal was closed from its side or taken from it first."""

    def died(self, listed):
        asked = []
        def call(req):
            asked.append(req)
            return {"ok": True, "devices": listed} if req["op"] == "list" else {"ok": True}
        L = launcher.Launcher(self.tmp, Cache(self.tmp), run=self.host.run, port_free=lambda p: True, port_open=lambda p: True,
                              threaded=False, recorder=call)
        L.states[(LAB, 1)] = {"state": "running", "reason": "", "launched": True}       # it ran; its unit is gone now
        L.recorded[(LAB, 1)] = True
        with self.assertLogs("twinax-agent", "INFO") as got:
            L.reconcile([vpcs()])
        self.assertEqual(self.states(L)[(LAB, 1)], ("failed", "the device stopped on its own"))     # what the master is told: unchanged
        return asked, "\n".join(got.output)

    def test_a_console_closed_from_the_device_side_says_so_and_is_let_go_with_a_line(self):
        asked, said = self.died([{"lab": LAB, "node": 1, "tag": launcher.TAG, "connected": False, "clients": 0, "bytes": 8, "upstream": {"listen": "x"}}])
        self.assertIn(f"device {LAB[:8]}/1 stopped on its own (its console: closed from the device side, 0 viewer(s), 8 bytes this boot)", said)
        self.assertIn(f"device {LAB[:8]}/1: its console record is closed here, it no longer runs", said)
        self.assertTrue(any(r["op"] == "detach" and r["node"] == 1 for r in asked))

    def test_a_console_the_recorder_no_longer_held_says_so(self):
        asked, said = self.died([])
        self.assertIn(f"device {LAB[:8]}/1 stopped on its own (its console: the recorder no longer held it)", said)
        self.assertFalse(any(r["op"] == "detach" for r in asked))


if __name__ == "__main__":
    unittest.main()


class FromTheKernelsTable(Base):
    """The running device units read from the control-group tree (no program started, nothing asked of systemd)."""
    def tree(self, units):
        d = os.path.join(self.tmp, "system.slice")
        for name, (populated, mem, usec) in units.items():
            os.makedirs(os.path.join(d, name))
            open(os.path.join(d, name, "cgroup.events"), "w").write(f"populated {populated}\nfrozen 0\n")
            if mem is not None:
                open(os.path.join(d, name, "memory.current"), "w").write(f"{mem}\n")
            open(os.path.join(d, name, "cpu.stat"), "w").write(f"usage_usec {usec}\nuser_usec 1\nsystem_usec 1\n")
        return d

    def test_only_device_units_with_a_process_count_and_their_figures_are_read(self):
        d = self.tree({"twinax-9858adcd-2.service": (1, 300 << 20, 2_000_000), "twinax-9858adcd-3.service": (0, 1, 1),      # 3: its last process has gone
                       "twinax-agent.service": (1, 5, 5), "twinax-console.service": (1, 5, 5), "docker-abc.scope": (1, 5, 5),
                       "twinax-00000000-12.service": (1, None, 7)})                                                         # no memory accounting: still alive
        got = launcher.cgroup_units(d)
        self.assertEqual(sorted(got), [("00000000", 12), ("9858adcd", 2)])
        self.assertEqual((got[("9858adcd", 2)]["MemoryCurrent"], got[("9858adcd", 2)]["CPUUsageNSec"]), (str(300 << 20), "2000000000"))
        self.assertNotIn("MemoryCurrent", got[("00000000", 12)])
        L = self.launcher()
        self.assertIsNone(L.cgroup)                                              # a stand-in for the machine: systemd is "asked", as the other tests do
        L.cgroup = d
        self.assertEqual(L.adopt(), {("9858adcd", 2): "active", ("00000000", 12): "active"})
        self.assertEqual(self.host.count("systemctl", "show"), 0)                 # nothing was started to find out
        self.assertEqual(L.usage[("9858adcd", 2)]["mem_mb"], 300)
        self.assertLessEqual(L.usage[("9858adcd", 2)]["up_s"], 2)

    def test_a_table_that_cannot_be_read_is_never_nothing_runs(self):
        L = self.launcher()
        L.cgroup = os.path.join(self.tmp, "not-there")
        with self.assertRaises(launcher.CannotLook):
            L.adopt()
        L.reconcile([vios()])                                                    # the pass is skipped: nothing started, stopped or failed on a guess
        self.assertEqual(self.host.count("systemd-run"), 0)


class RunningFor(FromTheKernelsTable):
    """A23 (12-21): "Running for" began again from zero for every device: the start was the control group folder's mtime,
    which the kernel gives anew when it drops and rebuilds the folder's inode. The start of the unit's oldest process is the truth."""
    def proc(self, pids):
        root = os.path.join(self.tmp, "proc")
        os.makedirs(root, exist_ok=True)
        open(os.path.join(root, "stat"), "w").write("cpu  1 2 3\nbtime 1700000000\nprocesses 9\n")
        for pid, (name, ticks) in pids.items():
            os.makedirs(os.path.join(root, str(pid)), exist_ok=True)
            rest = " ".join(["S"] + ["0"] * 18 + [str(ticks)] + ["0"] * 30)
            open(os.path.join(root, str(pid), "stat"), "w").write(f"{pid} ({name}) {rest}\n")
        return root

    def test_the_oldest_process_gives_the_start_and_a_rebuilt_folder_changes_nothing(self):
        hz = os.sysconf("SC_CLK_TCK")
        d = self.tree({"twinax-9858adcd-2.service": (1, 1 << 20, 10)})
        cg = os.path.join(d, "twinax-9858adcd-2.service")
        open(os.path.join(cg, "cgroup.procs"), "w").write("41\n40\n77\n")
        proc = self.proc({40: ("qemu-system-x86) (odd", 500 * hz), 41: ("qemu helper", 900 * hz)})     # 77 ended meanwhile
        L = self.launcher()
        L.cgroup = d
        with patch.object(launcher, "PROC", proc, create=True):
            os.utime(cg, (time.time() - 5, time.time() - 5))
            L.adopt()
            first = L.born[("9858adcd", 2)]
            os.utime(cg, (time.time(), time.time()))                         # the kernel rebuilt the folder: a new mtime
            L.adopt()
        self.assertEqual((first, L.born[("9858adcd", 2)]), (1700000000 + 500, 1700000000 + 500))
        self.assertGreater(L.usage[("9858adcd", 2)]["up_s"], 3600)

    def test_a_clock_step_moves_the_next_start_with_it(self):
        """Review 12-22 (A23): the boot time was read once per agent life; the kernel's btime moves when the clock is stepped
        (NTP), so every later start was off by the step and an OOM death's journal read began after the kill."""
        hz = os.sysconf("SC_CLK_TCK")
        d = self.tree({"twinax-9858adcd-2.service": (1, 1 << 20, 10)})
        cg = os.path.join(d, "twinax-9858adcd-2.service")
        open(os.path.join(cg, "cgroup.procs"), "w").write("40\n")
        proc = self.proc({40: ("a", 500 * hz)})
        with patch.object(launcher, "PROC", proc, create=True):
            self.assertEqual(launcher.oldest_start(cg), 1700000000 + 500)
            open(os.path.join(proc, "stat"), "w").write("cpu  1 2 3\nbtime 1699996400\nprocesses 9\n")   # stepped back 1 h
            self.assertEqual(launcher.oldest_start(cg), 1699996400 + 500)

    def test_a_device_running_across_a_clock_step_keeps_its_true_start(self):
        """Second reader 12-23 (A23): the start was kept on the wall clock; NTP stepping it back an hour left a running
        device's start an hour in the future (Running for 0, the OOM journal read from after the kill)."""
        hz = os.sysconf("SC_CLK_TCK")
        d = self.tree({"twinax-9858adcd-2.service": (1, 1 << 20, 10)})
        cg = os.path.join(d, "twinax-9858adcd-2.service")
        open(os.path.join(cg, "cgroup.procs"), "w").write("40\n")
        proc = self.proc({40: ("a", 500 * hz)})
        L = self.launcher()
        L.cgroup = d
        with patch.object(launcher, "PROC", proc, create=True):
            with patch.object(launcher, "boot_wall", lambda: 1700000000.0, create=True):
                L.adopt()
                self.assertEqual(L.born[("9858adcd", 2)], 1700000000 + 500)
            with patch.object(launcher, "boot_wall", lambda: 1699996400.0, create=True):    # the clock stepped back 1 h
                L.adopt()                                                       # the same folder: no new look at /proc
        self.assertEqual(L.born[("9858adcd", 2)], 1699996400 + 500)

    def test_no_readable_process_falls_back_to_the_folder_time(self):
        d = self.tree({"twinax-9858adcd-2.service": (1, 1 << 20, 10)})
        cg = os.path.join(d, "twinax-9858adcd-2.service")
        hz = os.sysconf("SC_CLK_TCK")
        self.assertIsNone(launcher.oldest_start(cg, self.proc({})))           # no cgroup.procs
        open(os.path.join(cg, "cgroup.procs"), "w").write("41\n40\n")
        self.assertEqual(launcher.oldest_start(cg, self.proc({40: ("a", 500 * hz), 41: ("b", 900 * hz)})), 1700000000 + 500)
        open(os.path.join(cg, "cgroup.procs"), "w").write("12\n")
        self.assertIsNone(launcher.oldest_start(cg, self.proc({})))           # its one process gone
        open(os.path.join(self.tmp, "proc", "stat"), "w").write("cpu 1\n")    # no btime line
        self.assertIsNone(launcher.oldest_start(cg, os.path.join(self.tmp, "proc")))


class NativeLook(FromTheKernelsTable):
    def test_many_devices_are_read_by_the_native_helper_and_a_failing_helper_takes_nothing_with_it(self):
        d = self.tree({f"twinax-9858adcd-{n}.service": (1, 1 << 20, 1000) for n in range(1, 13)})
        L = self.launcher()
        L.cgroup, L.units_bin = d, "/x/twinax-units"
        calls = []
        def run(cmd):
            calls.append(list(cmd))
            return 0, "".join(f"9858adcd {n} 2097152 5000 {time.time() - 3}\n" for n in range(1, 13)) + "9858adcd 99 - - 1.5\n"
        L.run = run
        self.assertEqual(len(L.adopt()), 12)                                      # the first look: nothing known yet, read here
        self.assertEqual(calls, [])
        got = L.adopt()                                                           # twelve devices known: the helper reads
        self.assertEqual(calls, [["/x/twinax-units", d]])
        self.assertEqual(len(got), 13)
        self.assertEqual((L.usage[("9858adcd", 3)]["mem_mb"], L.usage[("9858adcd", 3)]["up_s"]), (2, 3))
        self.assertIsNone(L.usage[("9858adcd", 99)]["mem_mb"])
        L.run = lambda cmd: (2, "twinax-units: cannot")                             # the helper fails: the same answer, read here
        self.assertEqual(len(L.adopt()), 12)


class MeasuredLook(Base):
    """Which way reads the running units is measured on each machine: the native reader won from 12 devices on server-1
    and member-mac and lost at every count on a busy desktop (raw-step5a/units-bench-*.txt). Generic, never a constant."""
    def look(self, native_s, python_s, devices=20, looks=200):
        L = self.launcher()
        L.units_bin, L.usage = "/x/twinax-units", {("9858adcd", n): {} for n in range(devices)}
        used = []
        for _ in range(looks):
            way = L._look_way()
            used.append(way)
            L._look_took(way, native_s if way == "native" else python_s)
        return used

    def test_each_machine_uses_its_faster_way_and_still_times_the_other_now_and_then(self):
        slow_native = self.look(0.008, 0.004)
        self.assertEqual(slow_native[:6].count("native"), 3)                     # both timed first
        self.assertGreater(slow_native[6:].count("python"), 180)
        self.assertGreater(slow_native[6:].count("native"), 0)                   # rechecked: a load that changes is seen
        fast_native = self.look(0.002, 0.006)
        self.assertGreater(fast_native[6:].count("native"), 180)
        self.assertEqual(self.look(0.0001, 0.009, devices=5), ["python"] * 200)   # few devices: never worth starting a program

    def test_the_journal_says_when_the_way_changes(self):
        L = self.launcher()
        L.units_bin, L.usage = "/x/twinax-units", {("9858adcd", n): {} for n in range(20)}
        with self.assertLogs("twinax-agent", level="INFO") as said:
            for _ in range(10):
                w = L._look_way()
                L._look_took(w, 0.002 if w == "native" else 0.004)
        lines = [l for l in said.output if "running devices are read" in l]
        self.assertEqual(len(lines), 1)
        self.assertIn("native helper", lines[0])

    def test_a_new_device_count_is_timed_afresh(self):
        L = self.launcher()
        L.units_bin, L.usage = "/x/twinax-units", {("9858adcd", n): {} for n in range(16)}
        for _ in range(10):
            L._look_took(L._look_way(), 0.001)
        L.usage = {("9858adcd", n): {} for n in range(40)}
        self.assertEqual(L._look_way(), "native")
        self.assertEqual(L.look_cost, {"native": [], "python": []})


class LastWords(Base):
    def test_a_device_that_printed_only_on_its_console_says_why_it_ended(self):
        import base64
        asked = []
        def rec(req):
            asked.append(req)
            if req["op"] == "read":
                tail = b"\r\n***************\r\n\x1b[0mIOU License Error: invalid license\r\n\r\n"
                return {"ok": True, "boot": 2, "info": [{"n": 1, "bytes": 5}, {"n": 2, "bytes": 20000}], "data": base64.b64encode(tail).decode()}
            return {"ok": True, "devices": []}
        L = self.launcher()
        L.recorder = rec
        os.makedirs(L.workdir(LAB, 7))
        self.assertEqual(L._last_words((LAB, 7)), "IOU License Error: invalid license")
        self.assertEqual([r["offset"] for r in asked if r["op"] == "read"], [0, 20000 - 4096])      # a long boot: its end is read
        open(os.path.join(L.workdir(LAB, 7), "wrapper.txt"), "w").write("qemu-system-x86_64: -drive: could not open\n")
        self.assertEqual(L._last_words((LAB, 7)), "qemu-system-x86_64: -drive: could not open")     # the unit's own output comes first
        os.remove(os.path.join(L.workdir(LAB, 7), "wrapper.txt"))
        L.recorder = lambda req: None                                                                # no recorder: no reason, never an error
        self.assertEqual(L._last_words((LAB, 7)), "")


class Readiness(Base):
    """Engine step 5c: the type's readiness line is given to the recorder with the device, and what the recorder saw is
    what the agent reports. Nothing here makes a device ready by time."""
    def recorder(self, ready=None, late=None, boot=None):
        self.asked = []
        def rec(req):
            self.asked.append(req)
            if req["op"] == "list":
                return {"ok": True, "devices": [{"lab": LAB, "node": 2, "tag": launcher.TAG, "connected": True, "upstream": {"listen": "x"}, "serve": 32898,
                                                 "ready": ready, "ready_pattern": True, **({"ready_late": late} if late else {}),
                                                 **({"boot": boot} if boot is not None else {})}]}
            return {"ok": True, "native": True}
        return rec

    def test_the_pattern_goes_with_the_attach_and_ready_comes_back_in_the_report(self):
        L = self.launcher()
        L.recorder = self.recorder(ready=None)
        e = vios(engine={"readiness": "Press RETURN to get started"})
        L.reconcile([e]); L.reconcile([e])
        attach = next(r for r in self.asked if r["op"] == "attach")
        self.assertEqual(attach["ready"], "Press RETURN to get started")
        row = L.report()[0]
        self.assertEqual(row["state"], "running")
        self.assertNotIn("ready", row)                                           # it runs; its console has not said so yet
        L.recorder = self.recorder(ready=8.77)
        L.reconcile([e])
        self.assertEqual(L.report()[0]["ready"], 8.77)
        self.assertNotIn("ready_late", L.report()[0])
        self.assertTrue(L.report()[0].get("ready_pattern"))                       # its recorder watches for its line (review of 5c, 2b)
        L.recorder = self.recorder(ready=12.4, late="typed")                      # ready, but not a time to ready (step 5c)
        L.reconcile([e])
        self.assertEqual((L.report()[0]["ready"], L.report()[0]["ready_late"]), (12.4, "typed"))
        L.recorder = self.recorder(ready=12.4, boot=3)                             # which boot (audit 12-13, A1-09)
        L.reconcile([e])
        self.assertEqual(L.report()[0]["ready_boot"], 3)
        L.recorder = self.recorder(ready=None)                                    # a new boot: not ready again
        L.reconcile([e])
        self.assertNotIn("ready", L.report()[0])

    def test_a_type_with_no_pattern_sends_none_and_is_never_ready(self):
        L = self.launcher()
        L.recorder = self.recorder(ready=None)
        L.reconcile([vios()]); L.reconcile([vios()])
        self.assertNotIn("ready", next(r for r in self.asked if r["op"] == "attach"))
        self.assertNotIn("ready", L.report()[0])


class NameClash(unittest.TestCase):
    def test_two_labs_sharing_their_first_8_characters_never_share_a_devices_names(self):
        """Audit L-10: unit and tap names carry the lab id's first 8 characters: a second lab with the same start and the
        same device number would take the first one's unit and taps. Its start is refused with the reason."""
        L = launcher.Launcher(tempfile.mkdtemp(), None, run=lambda cmd, **k: (0, ""), threaded=False)
        a, b = "9858adcd-0000-4000-8000-00000000000a", "9858adcd-1111-4000-8000-00000000000b"
        L.states[(a, 3)] = {"state": "running", "reason": ""}
        failed = []
        L._fail = lambda k, err: failed.append((k, str(err)))
        L._launch = lambda k, e: self.fail("launched")
        L._start((b, 3), {"lab": b, "node": 3})
        self.assertEqual(failed[0][0], (b, 3))
        self.assertIn("same 8 characters", failed[0][1])


class OldSystemd(unittest.TestCase):
    """Audit M-20 (12-04): units were started with StandardOutput=append:, which systemd takes from 240 only: on RHEL 8 (239)
    or Ubuntu 18.04 (237) no device started. There the unit's own shell appends to the same log."""
    E = {"lab": "9858adcd-4628-4df5-a179-9106e3c27500", "node": 3, "type": "vpcs"}

    def cmd(self, version):
        from unittest.mock import patch
        with patch.dict(launcher._SD, {"v": version}):
            return launcher.unit_command(self.E, "/w", ["vpcs", "-m", "1"], env=["A=1"])

    def test_a_modern_systemd_appends_by_itself(self):
        c = self.cmd(252)
        self.assertIn("StandardOutput=append:/w/wrapper.txt", c)
        self.assertEqual(c[c.index("--") + 1:], [launcher.ENTRY, "A=1", "vpcs", "-m", "1"])

    def test_an_older_one_gets_no_append_and_the_shell_appends(self):
        c = self.cmd(239)
        self.assertFalse([w for w in c if w.startswith("Standard")])
        self.assertEqual(c[c.index("--") + 1:], ["/bin/sh", "-c", launcher.APPEND_SH.replace("$", "$$"), "/w/wrapper.txt", "A=1", "vpcs", "-m", "1"])

    def test_an_unknown_version_is_taken_as_modern(self):
        self.assertIn("StandardError=append:/w/wrapper.txt", self.cmd(None))


class GivenUp(Base):
    def test_a_start_given_up_before_its_unit_leaves_no_disk_of_its_image(self):
        """Duet V-24: stopped while the driver CD was fetched, given another image: "its disk was made from ...: wipe it", and
        it had never run. A disk of an earlier run stays."""
        import qcow2
        for ran_before in (False, True):
            L = self.launcher()
            L.native_disk = True
            e = vios()
            e["qemu"]["drivers"] = {"file": "virtio-win.iso", "size": 1}
            k, disk = (LAB, 2), os.path.join(self.wd(), "virtioa.qcow2")
            real = L.cache.ensure
            def ensure(kind, image, files):
                got = real(kind, image, files)
                for p in got.values():
                    if not os.path.exists(p):
                        qcow2.create_overlay(p, "/none", "raw", 1 << 20)
                if kind == "firmware":
                    self.assertTrue(os.path.exists(disk))
                    L.want = {}                                            # Stop
                return got
            L.cache.ensure = ensure
            if ran_before:
                os.makedirs(self.wd(), exist_ok=True)
                qcow2.create_overlay(disk, os.path.join(self.tmp, "qemu", e["image"], "virtioa.qcow2"), "qcow2", 1 << 20)
            L.reconcile([e])
            self.assertEqual((os.path.exists(disk), self.host.units), (ran_before, {}))


    def test_the_right_image_after_a_wrong_one_boots_with_the_startup_config(self):
        """Duet V-47: the short start with the wrong image counted as the first boot, so the right one booted blank."""
        import qcow2
        for ran in (False, True):                                          # a second disk that holds data: it did boot
            wd = tempfile.mkdtemp(dir=self.tmp)
            new, old = (os.path.join(self.tmp, "qemu", x + str(ran), "a.qcow2") for x in ("new", "old"))
            for p in (new, old):
                os.makedirs(os.path.dirname(p))
                qcow2.create_overlay(p, "/none", "raw", 1 << 20)
            L = self.launcher()
            L.native_disk, L._own_backing = True, lambda *a: None
            e = {"qemu": {"disks": [{"file": "a.qcow2"}, {"file": "b.qcow2"}, {"file": "c.iso", "cdrom": True}]}}
            for n in "ab":
                qcow2.create_overlay(os.path.join(wd, n + ".qcow2"), old, "qcow2", 1 << 20)
            with open(os.path.join(wd, launcher.DAY0_DONE), "w") as f:
                f.write('{"booted": true, "put": true}')
            real = qcow2.blank
            with unittest.mock.patch.object(launcher.qcow2, "blank", lambda p: real(p) and not (ran and p.endswith("b.qcow2"))):
                L._overlay(wd, "a.qcow2", new, (LAB, 2), e)
            self.assertEqual(launcher.first_boot(wd, e), not ran)

    def test_a_blank_disk_of_a_start_an_agent_was_killed_in_is_made_again_and_a_written_one_never(self):
        import qcow2
        new, old = (os.path.join(self.tmp, "img", x, "virtioa.qcow2") for x in ("new", "old"))
        for p in (new, old):
            os.makedirs(os.path.dirname(p))
            qcow2.create_overlay(p, "/none", "raw", 1 << 20)
        L = self.launcher()
        L.native_disk = True
        disk = os.path.join(self.tmp, "virtioa.qcow2")
        L._own_backing = lambda *a: None                        # these folders are no cache of images
        images = unittest.mock.patch.object(launcher.qcow2, "image_of", lambda p: os.path.basename(os.path.dirname(p)) if p else None)
        with images:
            for hold in (None, "blank", "snapshot"):
                if os.path.exists(disk):
                    os.remove(disk)
                qcow2.create_overlay(disk, old, "qcow2", 1 << 20)
                if hold == "snapshot":
                    with open(disk, "r+b") as f:
                        f.seek(60); f.write(b"\0\0\0\1")
                with unittest.mock.patch.object(qcow2, "allocated", lambda p, h=hold: 65536 if h is None else 0):
                    if hold == "blank":
                        L._overlay(self.tmp, "virtioa.qcow2", new)
                    else:
                        with self.assertRaisesRegex(launcher.LaunchError, "wipe it"):
                            L._overlay(self.tmp, "virtioa.qcow2", new)
                self.assertEqual(qcow2.info(disk)["backing"], new if hold == "blank" else old, hold)

    def test_a_start_that_never_got_going_leaves_a_first_boot_and_one_that_ran_does_not(self):
        """Duet V-17, the reader's cases: the screen's file, or a disk, of a start given up read as "it booted before"."""
        from test_launcher_day0 import CLOUD
        for console in ("telnet", "vnc"):
            for end in ("given up", "unit refused", "ran"):
                with self.subTest(console=console, end=end):
                    shutil.rmtree(self.wd(), ignore_errors=True)
                    self.host = Host()
                    L = self.launcher()
                    e = vios(console=console)
                    real, start = L.cache.ensure, L._unit_start
                    if end == "given up":
                        L.cache.ensure = lambda *a: (real(*a), setattr(L, "want", {}))[0]
                    elif end == "unit refused":
                        L._unit_start = lambda *a, **k: (1, "refused")
                    L.reconcile([e])
                    self.assertEqual(launcher.first_boot(self.wd(), e), end != "ran")
                    if end != "ran":
                        L.cache.ensure, L._unit_start = real, start
                        L.states.clear()
                        L.reconcile([{**e, "day0": CLOUD}])
                        self.assertEqual(L.day0[(LAB, 2)]["result"], "applied", L.states)


    def test_a_device_moved_here_after_a_start_that_failed_here_is_no_first_boot(self):
        """The mark of the failed start stayed: the next start gave the startup config again, over what the device had saved."""
        import qcow2
        from test_launcher_day0 import CLOUD
        for how in ({"incoming": True}, {"seed": ["virtioa.qcow2"]}):
            for files in ({}, {"day0": CLOUD}):
                with self.subTest(how=how, files=bool(files)):
                    shutil.rmtree(self.wd(), ignore_errors=True)
                    self.host = Host()
                    L = self.launcher()
                    L.seeder = lambda lab, node, name, part: qcow2.create_overlay(part, "/none", "raw", 1 << 20)
                    real = L.cache.ensure
                    L.cache.ensure = unittest.mock.Mock(side_effect=RuntimeError("away"))
                    L.reconcile([vios(**files)])
                    self.assertTrue(launcher.first_boot(self.wd(), vios()))
                    L.cache.ensure = real
                    L.states.clear()
                    L.reconcile([vios(**files, **how)])
                    self.assertTrue(self.host.units, L.states)
                    self.assertFalse(launcher.first_boot(self.wd(), vios()))
                    self.host.units.clear(); L.states.clear()
                    L.reconcile([vios(day0=CLOUD)])
                    self.assertEqual(L.day0[(LAB, 2)]["result"], "skipped")

    def test_a_unit_that_only_waited_at_its_gate_has_not_booted(self):
        for e in (vios(), iol()):
            L = self.launcher()
            L.net.wire = unittest.mock.Mock(side_effect=RuntimeError("wiring failed"))
            wd = self.wd(e["node"])
            os.makedirs(wd, exist_ok=True)
            with open(os.path.join(wd, launcher.DAY0_PENDING), "w") as f:
                f.write('{"own": {"x": "1"}}')
            self.assertEqual(L._start_of(e), "gate")
            L.reconcile([e])
            self.assertEqual(L.states[(LAB, e["node"])]["state"], "failed")
            self.assertTrue(launcher.first_boot(wd, e))
            self.assertEqual(launcher._pending(wd), {"own": {"x": "1"}})       # with what it records

    def test_a_device_let_go_at_its_gate_later_has_booted(self):
        """Its wiring failed, then its stop too: the next pass gave it the start word, and the mark stayed for its next start."""
        wd = self.wd()
        os.makedirs(wd)
        with open(os.path.join(wd, launcher.DAY0_PENDING), "w") as f:
            f.write('{"own": {"x": "1"}}')
        os.mkfifo(os.path.join(wd, "go"))
        L = self.launcher()
        r = os.open(os.path.join(wd, "go"), os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, r)
        with patch.object(launcher.os, "write", side_effect=BrokenPipeError):      # its gate ended meanwhile: it never ran
            self.assertFalse(L._adopt_gated((LAB, 2), vios()))
        self.assertTrue(launcher.first_boot(wd, vios()))
        self.assertEqual(launcher._pending(wd), {"own": {"x": "1"}})           # with what it records
        self.assertTrue(L._adopt_gated((LAB, 2), vios()))
        self.assertEqual(os.read(r, 9), b"go\n")
        self.assertFalse(launcher.first_boot(wd, vios()))

    def test_files_never_all_put_in_here_do_not_count_after_a_move(self):
        import qcow2
        wd = self.wd()
        os.makedirs(wd)
        with open(os.path.join(wd, launcher.DAY0_DONE), "w") as f:
            f.write('{"files": ["a"], "put": false, "booted": false}')
        L = self.launcher()
        L.seeder = lambda lab, node, name, part: qcow2.create_overlay(part, "/none", "raw", 1 << 20)
        self.assertTrue(launcher.first_boot(wd, vios()))
        L.reconcile([vios(seed=["virtioa.qcow2"])])
        self.assertTrue(self.host.units, L.states)
        self.assertFalse(launcher.first_boot(wd, vios()))

    def test_a_damaged_disk_is_never_blank(self):
        import qcow2, struct
        p = os.path.join(self.tmp, "x.qcow2")
        def made(change=None):
            qcow2.create_overlay(p, "/x/a.qcow2", "qcow2", 1 << 30)
            if change:
                with open(p, "r+b") as f:
                    change(f)
            return qcow2.blank(p)
        self.assertTrue(made())
        self.assertFalse(made(lambda f: f.truncate(3 << 16)))                   # its table cut off
        self.assertFalse(made(lambda f: (f.seek(0, 2), f.write(b"D" * (1 << 20)))))    # clusters no table names


class PlainCopy(Base):
    """Audit 12-13, A3-02 / A3-03: an image's uncompressed copy is never an older image's, a failed copy is not tried at
    every start, and a copy that takes minutes never holds a start."""
    def image(self):
        d = f"{self.tmp}/qemu/img-1"
        os.makedirs(d, exist_ok=True)
        path = f"{d}/virtioa.qcow2"
        open(path, "w").close()
        return path

    def test_a_replaced_image_never_runs_from_the_old_images_copy(self):
        self.host.packed = 3
        path = self.image()
        old = time.time() - 1000
        open(path + ".plain", "w").close()
        os.utime(path + ".plain", (old + 500, old + 500))           # a copy made after the first image's last write...
        other = path + ".new"
        open(other, "w").close()
        os.utime(other, (old, old))                                  # ...then an older file put in its place (a hard link)
        os.replace(other, path)
        L = self.launcher()
        self.assertEqual(L._plain(path), path + ".plain")
        self.assertEqual(self.host.count("qemu-img", "convert"), 1)  # made again from the image there now
        self.assertEqual(L._plain(path), path + ".plain")
        self.assertEqual(self.host.count("qemu-img", "convert"), 1)  # and kept

    def test_an_image_replaced_while_it_was_copied_never_gets_the_old_ones_copy(self):
        """Round 3, A-N2: the copy of the old image was put in place after the new one arrived, newer than it, and every later
        device of that image booted the old one. Replaced, or only removed yet (the new one still on its way)."""
        for arrives in (True, False):
            with self.subTest(arrives=arrives):
                self.setUp()
                self.host.packed = 3
                path, real, left = self.image(), self.host.run, [1]

                def run(cmd):
                    rc = real(cmd)
                    if list(cmd[:2]) == ["qemu-img", "convert"] and left[0]:
                        left[0] = 0
                        os.remove(path)
                        if arrives:
                            open(path, "w").write("the new image")
                    return rc
                L = self.launcher()
                L.run = L.run_long = run
                self.assertEqual(L._plain(path), path)
                self.assertFalse([f for f in os.listdir(os.path.dirname(path)) if ".plain" in f])
                open(path, "w").write("the new image")
                self.assertEqual(L._plain(path), path + ".plain")                 # the next start makes the new one's
                self.assertEqual(self.host.count("qemu-img", "convert"), 2)

    def test_a_failed_copy_is_not_tried_again_for_the_same_file(self):
        self.host.packed, self.host.convert_fails = 3, True
        path = self.image()
        L = self.launcher()
        self.assertEqual(L._plain(path), path)
        self.assertEqual(L._plain(path), path)
        self.assertEqual(self.host.count("qemu-img", "convert"), 1)
        os.utime(path, (time.time() + 5, time.time() + 5))         # another file: tried again
        self.assertEqual(L._plain(path), path)
        self.assertEqual(self.host.count("qemu-img", "convert"), 2)

    def test_a_copy_that_takes_long_never_holds_a_start(self):
        self.host.packed = 3
        path, gate, real = self.image(), threading.Event(), self.host.run

        def run(cmd):
            if list(cmd[:2]) == ["qemu-img", "convert"]:
                gate.wait(10)
            return real(cmd)
        L = launcher.Launcher(self.tmp, Cache(self.tmp), run=run, port_free=lambda p: True, port_open=lambda p: True, threaded=True)
        t0 = time.time()
        self.assertEqual(L._plain(path), path)                       # this start goes on from the original
        self.assertEqual(L._plain(path), path)                       # and so does the next while it is made
        self.assertLess(time.time() - t0, 2)
        gate.set()
        for t in [t for t in threading.enumerate() if t.name == "plain-copy"]:
            t.join(10)
        self.assertEqual(self.host.count("qemu-img", "convert"), 1)
        self.assertEqual(L._plain(path), path + ".plain")            # the next start takes the copy

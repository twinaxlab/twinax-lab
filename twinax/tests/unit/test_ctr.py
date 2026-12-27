"""twinax's container builder (agent/ctr.py): the OCI runtime run directly, everything a container needs made before it starts."""
import json, os, sys, tempfile, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # as test_launcher: never the real twinax QEMU installed on this machine
import ctr, launcher, net as netmod

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
# the machine's /run/twinax-agent is not this test's to write (test_the_process_file_is_under_run); made once even when this
# module is imported twice (as test_ctr by test_launcher_day0, and by its dotted name): a second folder broke PID's match
ctr.PID_DIR = getattr(ctr, "_test_pid_dir", None) or tempfile.mkdtemp()
ctr._test_pid_dir = ctr.PID_DIR
PID = ctr.PID_DIR


def box(node=9, **kw):
    e = {"lab": LAB, "node": node, "name": "C 1", "type": "docker", "image": "alpine:3.20", "cpu": 1, "ram": 256, "ethernet": 2, "console": "telnet",
         "console_port": 32905, "qemu": None, "ctr": {"key": "alpine_3.20", "files": [{"file": "rootfs.tar", "size": 5}], "cmd": ["/bin/sh"], "env": ["PATH=/img/bin", "LANG=C"], "cwd": "/root"},
         "ports": [{"iface": 0, "mac": "50:01:00:09:00:00", "net_vni": 77, "net_remotes": []}, {"iface": 1, "mac": "50:01:00:09:00:01", "net_vni": None, "net_remotes": []}]}
    e.update(kw)
    return e


class Config(unittest.TestCase):
    def test_the_config_is_the_images_own_process_in_the_devices_own_namespace_with_a_terminal(self):
        c = ctr.config(box())
        p = c["process"]
        self.assertEqual((p["terminal"], p["args"], p["cwd"]), (True, ["/bin/sh"], "/root"))
        self.assertEqual(p["env"], ["PATH=/img/bin", "LANG=C", "TERM=xterm"])           # the image's own PATH wins
        self.assertIn("CAP_NET_ADMIN", p["capabilities"]["effective"])                  # a lab host sets its own addresses
        self.assertNotIn("CAP_SYS_ADMIN", p["capabilities"]["bounding"])
        self.assertNotIn("CAP_MKNOD", p["capabilities"]["bounding"])                    # root inside it cannot make a node for the machine's disk
        self.assertEqual(c["hostname"], "C-1")
        ns = {n["type"]: n.get("path") for n in c["linux"]["namespaces"]}
        self.assertEqual(ns["network"], "/run/netns/twinax-9858adcd-9")                   # made and wired before the container starts
        self.assertEqual(set(ns), {"pid", "ipc", "uts", "mount", "cgroup", "network"})
        self.assertEqual(c["root"], {"path": "rootfs", "readonly": False})
        json.dumps(c)

    def test_a_container_with_its_own_init_gets_what_systemd_needs_and_no_other_does(self):
        """cEOS (its type's container.init): what its systemd needs (SYS_ADMIN, its own cgroup tree writable); what reaches
        the machine itself is refused another way (the first cut copied containerlab's "privileged"; patch review 12-11:
        SYS_ADMIN implies bpf/perf/syslog/swap, so a seccomp list refuses them, and the machine's parts of /sys stay
        read-only); still its own namespaces; the /sys mount writable (its startup-config is applied only then) and the tun
        device its data plane needs (Etba died without it, 12-11 hand boot). A plain container keeps the narrow set,
        read-only /sys and no tun."""
        mounts = lambda c: {m["destination"]: m.get("options", []) for m in c["mounts"]}
        plain, init = ctr.config(box()), ctr.config(box(ctr={**box()["ctr"], "init": True}))
        self.assertIn("ro", mounts(plain)["/sys"])
        self.assertIn("ro", mounts(plain)["/sys/fs/cgroup"])
        self.assertNotIn("ro", mounts(init)["/sys"])
        self.assertNotIn("ro", mounts(init)["/sys/fs/cgroup"])
        self.assertEqual(mounts(init)["/dev/net/tun"], ["bind", "rw", "nosuid", "noexec"])   # bound: the unit refuses mknod
        self.assertNotIn("/dev/net/tun", mounts(plain))
        self.assertNotIn("devices", init["linux"])
        caps = init["process"]["capabilities"]
        self.assertIn("CAP_SYS_ADMIN", caps["bounding"])
        for machine in ("CAP_SYS_MODULE", "CAP_SYS_RAWIO", "CAP_SYS_TIME", "CAP_BPF", "CAP_PERFMON", "CAP_SYSLOG",
                        "CAP_MAC_ADMIN", "CAP_MAC_OVERRIDE", "CAP_MKNOD", "CAP_SYS_BOOT", "CAP_DAC_READ_SEARCH"):
            self.assertNotIn(machine, caps["bounding"])
        # SYS_ADMIN stands in for bpf/perf/syslog/swap in the kernel: those calls are refused by name, on every x86 ABI
        # (cEOS's programs are i686); a plain container has no filter of its own here
        sc = init["linux"]["seccomp"]
        self.assertEqual(sc["defaultAction"], "SCMP_ACT_ALLOW")
        self.assertEqual(set(sc["architectures"]), {"SCMP_ARCH_X86_64", "SCMP_ARCH_X86", "SCMP_ARCH_X32"})
        denied = {n for r in sc["syscalls"] if r["action"] == "SCMP_ACT_ERRNO" for n in r["names"]}
        self.assertLessEqual({"kexec_load", "kexec_file_load", "open_by_handle_at", "swapon", "swapoff", "syslog", "bpf",
                              "perf_event_open", "sched_setattr"}, denied)
        # real-time scheduling escapes the CPU wall: sched_setscheduler to FIFO/RR/DEADLINE refused, flags masked off
        rt = [r for r in sc["syscalls"] if r["names"] == ["sched_setscheduler"]]
        self.assertEqual(sorted(a["valueTwo"] for r in rt for a in r["args"]), [1, 2, 6])
        for r in rt:
            self.assertEqual((r["action"], r["args"][0]["index"], r["args"][0]["value"], r["args"][0]["op"]),
                             ("SCMP_ACT_ERRNO", 1, 0xff, "SCMP_CMP_MASKED_EQ"))
        self.assertNotIn("seccomp", plain["linux"])
        self.assertEqual(caps["bounding"], caps["effective"])
        self.assertEqual({n["type"] for n in init["linux"]["namespaces"]}, {"pid", "ipc", "uts", "mount", "cgroup", "network"})
        self.assertEqual(ctr.config(box(ctr={**box()["ctr"], "init": "yes"}))["process"]["capabilities"], plain["process"]["capabilities"])
        # /proc/sys: every container gets only its own netns's net/ writable (Etba crashed on a read-only /proc/sys, 12-11
        # hand boot; a NAT node's ip_forward write stopped it, Branch-B 12-11); kernel/, vm/... stay read-only, and an
        # unreadable /proc/sys keeps the whole one ro
        for ro in (plain["linux"]["readonlyPaths"], init["linux"]["readonlyPaths"]):
            self.assertNotIn("/proc/sys", ro)
            self.assertNotIn("/proc/sys/net", ro)
            self.assertIn("/proc/sys/kernel", ro)
            self.assertIn("/proc/sys/vm", ro)
        self.assertEqual(ctr._sys_but_net(lambda p: ["vm", "net", "kernel"]), ["/proc/sys/kernel", "/proc/sys/vm"])
        def refused(p): raise PermissionError(p)
        self.assertEqual(ctr._sys_but_net(refused), ["/proc/sys"])
        # a writable /sys reaches the machine by plain file writes (power/state, cpu online, a disk's delete): an init
        # gets only its own network cards and its cgroup writable; anything unreadable keeps the whole /sys read-only
        tree = {"/sys": ["block", "bus", "class", "devices", "firmware", "fs", "kernel", "module", "power"],
                "/sys/class": ["gpio", "net"], "/sys/devices": ["pci0000:00", "system", "virtual"],
                "/sys/devices/virtual": ["block", "net", "thermal"], "/sys/fs": ["cgroup", "selinux"]}
        self.assertEqual(ctr._sys_ro(tree.__getitem__),
                         ["/sys/block", "/sys/bus", "/sys/kernel", "/sys/module", "/sys/power", "/sys/class/gpio",
                          "/sys/devices/pci0000:00", "/sys/devices/system", "/sys/devices/virtual/block",
                          "/sys/devices/virtual/thermal", "/sys/fs/selinux"])
        self.assertIsNone(ctr._sys_ro(refused))
        if os.path.isdir("/sys/power"):                                   # on this machine's own /sys
            for p in ("/sys/power", "/sys/kernel", "/sys/block", "/sys/module", "/sys/devices/system"):
                self.assertIn(p, ro)
            self.assertNotIn("/sys/class", ro)
        real = ctr._sys_ro
        try:
            ctr._sys_ro = lambda: None
            self.assertIn("ro", mounts(ctr.config(box(ctr={**box()["ctr"], "init": True})))["/sys"])
        finally:
            ctr._sys_ro = real

    def test_only_cgroup_v2_machines_say_they_run_a_container_with_its_own_init(self):
        """On cgroup v1, or v2 without nsdelegate, a delegated device could raise its own memory wall (patch review 12-11):
        no ctr_init there; the last mount on the cgroup folder is the one in force; an unreadable table says no."""
        import caps
        with tempfile.TemporaryDirectory() as d:
            mi = os.path.join(d, "mountinfo")
            line = lambda opts, fs="cgroup2": f"35 24 0:30 / {d} rw,nosuid,nodev,noexec,relatime shared:9 - {fs} cgroup2 {opts}\n"
            put = lambda *ls: open(mi, "w").write("22 1 0:21 / /proc rw - proc proc rw\n" + "".join(ls))
            put(line("rw,seclabel,nsdelegate,memory_recursiveprot"))
            self.assertEqual(caps._ctr_init(d, mi), 0)                            # v1: no cgroup.controllers
            open(os.path.join(d, "cgroup.controllers"), "w").close()
            self.assertEqual(caps._ctr_init(d, mi), 1)
            put(line("rw,seclabel,memory_recursiveprot"))
            self.assertEqual(caps._ctr_init(d, mi), 0)                            # v2 without nsdelegate
            put(line("rw,nsdelegate"), line("rw", fs="tmpfs"))
            self.assertEqual(caps._ctr_init(d, mi), 0)                            # over-mounted by something else
            put(line("rw"), line("rw,nsdelegate"))
            self.assertEqual(caps._ctr_init(d, mi), 1)
            self.assertEqual(caps._ctr_init(d, os.path.join(d, "missing")), 0)
        # this machine, as the agent reads it: said either way, never an error
        self.assertIn(caps._ctr_init(), (0, 1))

    def test_an_image_with_nothing_said_gets_a_shell(self):
        self.assertEqual(ctr.config(box(ctr={"key": "x", "files": []}))["process"]["args"], ["/bin/sh"])

    def test_the_runtime_runs_in_the_foreground_and_hands_its_terminal_to_the_recorders_socket(self):
        self.assertEqual(ctr.run_argv("crun", "/usr/bin/crun", "/wd", "twinax-9858adcd-9", "/wd/console.sock"),
                         ["/usr/bin/crun", "--cgroup-manager=disabled", "run", "--bundle", "/wd", "--console-socket", "/wd/console.sock", "twinax-9858adcd-9"])
        self.assertEqual(ctr.runtime(lambda n: "/usr/bin/crun" if n == "crun" else None), ("crun", "/usr/bin/crun"))
        self.assertEqual(ctr.runtime(lambda n: "/usr/sbin/runc" if n == "runc" else None), (None, None))     # runc cannot hand its terminal over in the foreground
        self.assertEqual(ctr.runtime(lambda n: None), (None, None))


class Files(unittest.TestCase):
    def setUp(self):
        self.d, self.cmds = tempfile.mkdtemp(), []

    def sh(self, cmd):
        self.cmds.append(list(cmd))
        if cmd[0] == "tar":
            open(os.path.join(cmd[cmd.index("-C") + 1], "bin"), "w").close()
        return 0, ""

    def test_a_leftover_unpack_of_a_restarted_agent_is_ended_before_the_new_one(self):
        """Audit 12-13, A3-05: the agent's unit kills only the agent; its tar ran on in the same .part folder."""
        import subprocess
        part = os.path.join(self.d, "rootfs.part")
        os.makedirs(part)
        fake = os.path.join(self.d, "fakebin")
        os.makedirs(fake)
        os.symlink(os.path.realpath(sys.executable), os.path.join(fake, "tar"))   # a long-running `tar` naming the folder
        wait = "import time; time.sleep(60)"
        p = subprocess.Popen([os.path.join(fake, "tar"), "-c", wait, "-C", part])
        other = subprocess.Popen([os.path.join(fake, "tar"), "-c", wait, "-C", self.d])
        try:
            import time
            end = time.monotonic() + 5
            while time.monotonic() < end and not all(                            # both exec'd (cmdline is theirs)
                    open(f"/proc/{q.pid}/cmdline", "rb").read().startswith(fake.encode()) for q in (p, other)):
                time.sleep(0.01)
            self.assertEqual(ctr._stop_writers(part), [p.pid])
            self.assertIsNotNone(p.wait(timeout=5))
            self.assertIsNone(other.poll())                                      # another folder's tar is left alone
        finally:
            for q in (p, other):
                if q.poll() is None:
                    q.kill()
                q.wait()

    def test_an_image_is_unpacked_once_and_again_only_when_its_file_changed(self):
        tar, dest = os.path.join(self.d, "rootfs.tar"), os.path.join(self.d, "rootfs")
        open(tar, "w").write("12345")
        self.assertIsNone(ctr.unpack(tar, dest, self.sh))
        self.assertTrue(os.path.exists(os.path.join(dest, "bin")))
        self.assertIsNone(ctr.unpack(tar, dest, self.sh))
        self.assertEqual(sum(c[0] == "tar" for c in self.cmds), 1)
        os.utime(tar, ns=(1, 1))
        self.assertIsNone(ctr.unpack(tar, dest, self.sh))
        self.assertEqual(sum(c[0] == "tar" for c in self.cmds), 2)
        self.assertEqual(ctr.unpack(tar, dest + "2", lambda c: (2, "tar: short read")), "tar: short read")
        self.assertFalse(os.path.exists(dest + "2"))                                    # never a half-unpacked image

    def test_prepare_makes_the_disk_layer_the_namespace_and_the_config_and_cleans_an_earlier_run_first(self):
        wd = os.path.join(self.d, "9")
        with patch.object(ctr, "runtime", lambda: ("crun", "/usr/bin/crun")), patch.object(ctr, "mounted", lambda p: False):
            self.assertIsNone(ctr.prepare(box(), wd, "/img/rootfs", self.sh))
        self.assertEqual(self.cmds[0], ["/usr/bin/crun", "--root=/run/crun", "delete", "--force", "twinax-9858adcd-9"])
        self.assertIn(["mount", "-t", "overlay", "overlay", "-o", f"lowerdir=/img/rootfs,upperdir={wd}/upper,workdir={wd}/work", f"{wd}/rootfs"], self.cmds)
        self.assertIn(["ip", "netns", "add", "twinax-9858adcd-9"], self.cmds)
        self.assertEqual(json.load(open(os.path.join(wd, "config.json")))["hostname"], "C-1")
        self.assertEqual(ctr.prepare(box(), wd, "/img/rootfs", lambda c: (32, "mount: bad") if c[0] == "mount" else (0, "")).split(":")[0], "the device's disk layer could not be mounted")

    def test_leftovers_are_found_by_name(self):
        d = tempfile.mkdtemp()
        for n in ("twinax-9858adcd-9", "twinax-00000000-12", "somebody-elses", "twinax-short-1"):
            open(os.path.join(d, n), "w").close()
        self.assertEqual(ctr.leftovers(d), [("00000000", 12, "twinax-00000000-12"), ("9858adcd", 9, "twinax-9858adcd-9")])
        self.assertEqual(ctr.leftovers(os.path.join(d, "none")), [])

    def test_an_unpacked_image_knows_localhost(self):
        """Found live 12-27: an image's /etc/hosts is empty (an engine writes it at each run), so no program in a device
        could reach "localhost" by its name. Put in the image, never in a device's own layer: with a file there, a device
        whose first start failed counted as booted and never got its configuration (reader Z1)."""
        tar = os.path.join(self.d, "h.tar"); open(tar, "w").close()
        for n, (text, want) in enumerate(((None, "127.0.0.1\tlocalhost\n"), ("", "127.0.0.1\tlocalhost\n"), ("192.0.2.1 mine\n", "192.0.2.1 mine\n"))):
            dest = os.path.join(self.d, f"image{n}")
            hosts = os.path.join(dest, "etc", "hosts")
            def run(cmd):
                if cmd[0] == "tar":
                    os.mkdir(os.path.join(cmd[cmd.index("-C") + 1], "etc"))
                    if text is not None:
                        with open(os.path.join(cmd[cmd.index("-C") + 1], "etc", "hosts"), "w") as f:
                            f.write(text)
                return 0, ""
            self.assertIsNone(ctr.unpack(tar, dest, run))
            self.assertTrue(open(hosts).read().startswith(want))
            open(hosts, "w").close()                                                  # as an agent before 0.10.7 unpacked it
            self.assertIsNone(ctr.unpack(tar, dest, run))
            self.assertIn("127.0.0.1\tlocalhost\n", open(hosts).read())

    def test_a_start_writes_nothing_in_the_devices_own_layer(self):
        wd = os.path.join(self.d, "z1")
        def run(cmd):
            if cmd[:2] == ["mount", "-t"]:                                            # what is written in the root lands in the layer
                os.rmdir(os.path.join(wd, "rootfs")); os.symlink(os.path.join(wd, "upper"), os.path.join(wd, "rootfs"))
                os.mkdir(os.path.join(wd, "upper", "etc"))
            return (1, "no namespace") if cmd[:3] == ["ip", "netns", "add"] else (0, "")
        with patch.object(ctr, "runtime", lambda: ("crun", "/crun")), patch.object(ctr, "mounted", lambda p: False):
            self.assertIn("no namespace", ctr.prepare(box(), wd, "/img/rootfs", run))
        self.assertEqual(os.listdir(os.path.join(wd, "upper", "etc")), [])

    def test_the_hosts_file_never_leaves_the_devices_root(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "hosts"); open(out, "w").close()
            for n, link in enumerate(("etc", "etc/hosts")):
                root = os.path.join(d, f"root{n}"); os.mkdir(root)
                if n:
                    os.mkdir(os.path.join(root, "etc"))
                os.symlink(out if n else d, os.path.join(root, link))
                ctr.hosts_file(root)
            os.makedirs(os.path.join(d, "root2", "etc")); os.mkfifo(os.path.join(d, "root2", "etc", "hosts"))
            ctr.hosts_file(os.path.join(d, "root2"))                                 # nor waits on something that is no file
            self.assertEqual(os.path.getsize(out), 0)


class Wire(unittest.TestCase):
    def test_a_containers_port_is_a_pair_with_one_end_inside_it_made_once(self):
        cmds = []
        def run(cmd):
            cmds.append(list(cmd))
            return 0, ""
        n = netmod.Net(run)
        n.links = lambda: set()
        self.assertTrue(n.ensure_veth("nt9_0", "nb77", "twinax-9858adcd-9", "eth0", "50:01:00:09:00:00", set()))
        self.assertEqual(cmds[0], ["ip", "link", "add", "nt9_0", "type", "veth", "peer", "name", "eth0", "netns", "twinax-9858adcd-9"])
        self.assertIn(["ip", "-n", "twinax-9858adcd-9", "link", "set", "dev", "eth0", "address", "50:01:00:09:00:00"], cmds)
        self.assertIn(["ip", "link", "set", "dev", "nt9_0", "master", "nb77"], cmds)
        cmds.clear()
        self.assertTrue(n.ensure_veth("nt9_0", None, "twinax-9858adcd-9", "eth0", None, {"nt9_0"}))      # it is there, other end inside: only (re)placed
        self.assertEqual(cmds[0], ["ip", "-n", "twinax-9858adcd-9", "link", "show", "dev", "eth0"])
        self.assertEqual([c[:3] for c in cmds[1:]], [["ip", "link", "set"], ["ip", "link", "set"]])
        self.assertIn("nomaster", cmds[1])

    def test_the_pair_of_an_earlier_run_is_never_taken_for_this_ones(self):
        """The host end's name is still there from the container's last run (its namespace is going, the kernel removes
        the pair a moment later): taken for "wired", the new container ran with no interface and was never wired again."""
        cmds = []
        def run(cmd):
            cmds.append(list(cmd))
            return (1, "Cannot find device") if cmd[:2] == ["ip", "-n"] and "show" in cmd else (0, "")
        n = netmod.Net(run)
        self.assertTrue(n.ensure_veth("nt9_0", "nb77", "twinax-9858adcd-9", "eth0", "50:01:00:09:00:00", {"nt9_0"}))
        self.assertEqual(cmds[1], ["ip", "link", "del", "dev", "nt9_0"])                               # the old one goes first
        self.assertEqual(cmds[2], ["ip", "link", "add", "nt9_0", "type", "veth", "peer", "name", "eth0", "netns", "twinax-9858adcd-9"])


class Launch(unittest.TestCase):
    def test_a_container_is_prepared_wired_and_started_with_its_terminal_on_the_recorder(self):
        tmp, cmds, asked = tempfile.mkdtemp(), [], []
        units = {}
        def run(cmd):
            c = list(cmd); cmds.append(c)
            if c[0] == "systemd-run":
                units[c[c.index("--unit") + 1]] = c
            if c[:2] == ["systemctl", "show"]:
                return 0, "\n\n".join(f"Id={n}.service\nActiveState=active" for n in units) + "\n"
            if c[0] == "tar":
                open(os.path.join(c[c.index("-C") + 1], "bin"), "w").close()
            return 0, ""
        def rec(req):
            asked.append(req)
            if req["op"] == "ping":
                return {"ok": True, "native": True}
            if req["op"] == "list":
                return {"ok": True, "devices": [{"lab": LAB, "node": 9, "tag": launcher.TAG, "connected": bool(units), "upstream": {"listen": "x"}, "serve": 32905}]}
            return {"ok": True}
        class Cache:
            def ensure(self, kind, image, files):
                d = os.path.join(tmp, kind, image); os.makedirs(d, exist_ok=True)
                open(os.path.join(d, "rootfs.tar"), "w").write("tar")
                return {"rootfs.tar": os.path.join(d, "rootfs.tar")}
            def progress(self):
                return {}
        L = launcher.Launcher(tmp, Cache(), run=run, port_free=lambda p: True, port_open=lambda p: True, threaded=False, recorder=rec)
        L.run_tar = run                                                          # the image is unpacked by the long-running runner, not the 30 s one
        said = []
        L._go = lambda gate, wait_s=0.0: (cmds.append(["go", gate]), said.append(gate), True)[2]     # the start word, said when the interfaces are in place
        with patch.object(launcher, "native_console", lambda: "/bin/twinax-console"), patch.object(ctr, "runtime", lambda *a: ("crun", "/usr/bin/crun")), \
                patch.object(ctr, "mounted", lambda p: False), patch.object(ctr, "leftovers", lambda *a: []):
            L.reconcile([box()])
            L.reconcile([box()])
        wd = os.path.join(tmp, "labs", LAB, "9")
        unit = units["twinax-9858adcd-9"]
        self.assertIn("KillMode=mixed", unit)
        self.assertIn("DevicePolicy=closed", unit)                                # no device of the machine is the container's to open
        self.assertIn(f"TimeoutStopSec={launcher.CTR_STOP_MS}ms", unit)
        # the runtime creates the container and leaves: the unit's main process is the container's own (its RAM is the
        # container's alone: 2.9 MB with the runtime kept in the foreground, 0.6 for containerlab), read from the pid file
        self.assertIn("Type=forking", unit)
        self.assertIn(f"PIDFile={PID}/twinax-9858adcd-9.pid", unit)
        self.assertEqual(unit[unit.index("--") + 1:], [launcher.ENTRY, "/usr/bin/crun", "--root=/run/crun", "--cgroup-manager=disabled", "create", "--bundle", wd,
                                                       "--console-socket", f"{wd}/console.sock", "--pid-file", f"{PID}/twinax-9858adcd-9.pid", "twinax-9858adcd-9"])
        self.assertEqual(said, [])                                                # the runtime's own start is the start word
        self.assertIn(["/usr/bin/crun", "--root=/run/crun", "start", "twinax-9858adcd-9"], cmds)
        attach = next(r for r in asked if r["op"] == "attach")
        self.assertEqual(attach["upstream"], {"listen": f"{wd}/console.sock", "pty": True})
        order = [c for c in cmds if c[:3] == ["ip", "netns", "add"] or (c[:3] == ["ip", "link", "add"] and "veth" in c) or c[0] in ("mount", "systemd-run")
                 or (c[0].endswith("crun") and "start" in c)]
        # its unit is started before its interfaces are made (the service manager is slow right after new interfaces), the
        # container waits inside it, created, and is started last: everything it needs exists before its program runs
        self.assertEqual([c[0] if c[0] != "ip" else " ".join(c[:3]) for c in order], ["mount", "ip netns add", "systemd-run", "ip link add", "ip link add", "/usr/bin/crun"])
        self.assertEqual({(r["lab"], r["node"]): r["state"] for r in L.report()}, {(LAB, 9): "running"})

    def test_what_a_wanted_or_running_container_holds_is_never_swept_and_a_gone_ones_is(self):
        tmp, cmds = tempfile.mkdtemp(), []
        L = launcher.Launcher(tmp, None, run=lambda c: (cmds.append(list(c)), (0, ""))[1], port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        os.makedirs(os.path.join(tmp, "labs", LAB, "9"))
        with patch.object(ctr, "leftovers", lambda *a: [("9858adcd", 9, "twinax-9858adcd-9")]), patch.object(ctr, "runtime", lambda *a: ("crun", "/usr/bin/crun")), \
                patch.object(ctr, "mounted", lambda p: True), patch.object(os.path, "exists", lambda p: True):
            L._sweep_containers({("9858adcd", 9): "active"}, set())                  # it runs
            L._sweep_containers({}, {("9858adcd", 9)})                               # wanted: started by this very pass, or about to be
            self.assertEqual(cmds, [])
            L._sweep_containers({}, set())                                           # gone and not wanted: what it left goes
        self.assertIn(["/usr/bin/crun", "--root=/run/crun", "delete", "--force", "twinax-9858adcd-9"], cmds)
        self.assertIn(["ip", "netns", "del", "twinax-9858adcd-9"], cmds)

    def test_the_start_word_is_said_to_whoever_waits_and_nobody_waiting_is_noticed(self):
        d = tempfile.mkdtemp()
        gate = os.path.join(d, "go")
        os.mkfifo(gate)
        got = []
        import threading
        t = threading.Thread(target=lambda: got.append(open(gate).read()), daemon=True)      # the runtime's side: `cat go`
        t.start()
        self.assertTrue(launcher.Launcher._go(gate))
        t.join(3)
        self.assertEqual(got, ["go\n"])
        t0 = __import__("time").monotonic()
        self.assertFalse(launcher.Launcher._go(gate, wait_s=0.2))                             # nobody came to listen
        self.assertLess(__import__("time").monotonic() - t0, 1.0)

    def test_a_container_the_runtime_cannot_start_stops_its_unit_and_says_why(self):
        tmp, cmds = tempfile.mkdtemp(), []
        def run(c):
            cmds.append(list(c))
            if "start" in c[1:3] and c[0].endswith("crun"):
                return 1, "crun: container not created"
            if c[0] == "tar":
                os.makedirs(c[c.index("-C") + 1], exist_ok=True)
            return 0, ""
        class Cache:
            def ensure(self, kind, image, files):
                d = os.path.join(tmp, kind, image); os.makedirs(d, exist_ok=True)
                open(os.path.join(d, "rootfs.tar"), "w").write("tar")
                return {"rootfs.tar": os.path.join(d, "rootfs.tar")}
            def progress(self):
                return {}
        L = launcher.Launcher(tmp, Cache(), run=run, port_free=lambda p: True, port_open=lambda p: True, threaded=False,
                              recorder=lambda req: {"ok": True, "native": True, "devices": []})
        L.run_tar = run
        with patch.object(launcher, "native_console", lambda: "/bin/twinax-console"), patch.object(ctr, "runtime", lambda *a: ("crun", "/usr/bin/crun")), \
                patch.object(ctr, "mounted", lambda p: False), patch.object(ctr, "leftovers", lambda *a: []):
            L.reconcile([box()])
        self.assertIn(["systemctl", "stop", "twinax-9858adcd-9.service"], cmds)
        self.assertIn("could not be started: crun: container not created", L.report()[0]["reason"])

    def machine(self, tmp, status="created", start_rc=0, wire_error=None, units=None, unit_rc=0, states=None):
        """A stand-in machine for these starts: units known to systemd, crun's state and start answers."""
        cmds, units = [], ({} if units is None else units)
        def run(cmd):
            c = list(cmd); cmds.append(c)
            if c[0] == "systemd-run":
                if unit_rc:
                    wd = next(w.split("=", 1)[1] for w in c if w.startswith("--working-directory="))
                    open(os.path.join(wd, "wrapper.txt"), "w").write("crun: mount `proc` to `/proc`: Operation not permitted\n")
                    return unit_rc, "Job for twinax-9858adcd-9.service failed because the control process exited with error code."
                units[c[c.index("--unit") + 1]] = c
            if c[:2] == ["systemctl", "show"]:
                return 0, "\n\n".join(f"Id={n}.service\nActiveState=active" for n in units) + "\n"
            if c[:2] == ["systemctl", "stop"]:
                units.pop(c[2].replace(".service", ""), None)
            if c[0] == "tar":
                os.makedirs(c[c.index("-C") + 1], exist_ok=True)
            if c[0].endswith("crun") and "state" in c:
                st = states.pop(0) if states else status                  # successive answers, then `status`
                if st is None:
                    return 1, "crun: cannot read the state"
                return 0, json.dumps({"status": st, "pid": 4242})
            if c[0].endswith("crun") and "start" in c:
                return start_rc, "" if start_rc == 0 else "crun: cannot start"
            return 0, ""
        class Cache:
            def ensure(self, kind, image, files):
                d = os.path.join(tmp, kind, image); os.makedirs(d, exist_ok=True)
                open(os.path.join(d, "rootfs.tar"), "w").write("tar")
                return {"rootfs.tar": os.path.join(d, "rootfs.tar")}
            def progress(self):
                return {}
        L = launcher.Launcher(tmp, Cache(), run=run, port_free=lambda p: True, port_open=lambda p: True, threaded=False,
                              recorder=lambda req: {"ok": True, "native": True, "devices": []})
        L.run_tar = run
        if wire_error:
            def boom(e, mtu):
                raise wire_error
            L.net.wire = boom
        return L, cmds, units

    def patches(self):
        from contextlib import ExitStack
        st = ExitStack()
        for p in (patch.object(launcher, "native_console", lambda: "/bin/twinax-console"), patch.object(ctr, "runtime", lambda *a: ("crun", "/usr/bin/crun")),
                  patch.object(ctr, "mounted", lambda p: False), patch.object(ctr, "leftovers", lambda *a: [])):
            st.enter_context(p)
        return st

    def test_a_failed_create_says_what_the_runtime_said(self):
        tmp = tempfile.mkdtemp()
        L, cmds, units = self.machine(tmp, unit_rc=1)
        with self.patches():
            L.reconcile([box()])
        self.assertIn("Operation not permitted", L.report()[0]["reason"])

    def test_an_exception_in_the_wiring_after_the_unit_stops_the_unit(self):
        tmp = tempfile.mkdtemp()
        L, cmds, units = self.machine(tmp, wire_error=RuntimeError("ip: no such device"))
        with self.patches():
            L.reconcile([box()])
        self.assertIn(["systemctl", "stop", "twinax-9858adcd-9.service"], cmds)     # never left created and never started
        self.assertFalse([c for c in cmds if c[0].endswith("crun") and "start" in c])
        self.assertEqual(L.report()[0]["state"], "failed")
        self.assertIn("no such device", L.report()[0]["reason"])

    def test_an_agent_restarted_between_the_units_start_and_the_runtimes_start_starts_it(self):
        tmp = tempfile.mkdtemp()
        L, cmds, units = self.machine(tmp, status="created", units={"twinax-9858adcd-9": ["systemd-run"]})
        with self.patches():
            L.reconcile([box()])                                   # a new agent: no state, the unit is there
        self.assertIn(["/usr/bin/crun", "--root=/run/crun", "state", "twinax-9858adcd-9"], cmds)
        starts = [i for i, c in enumerate(cmds) if c[0].endswith("crun") and "start" in c]
        self.assertEqual(len(starts), 1)
        self.assertNotIn(["systemctl", "stop", "twinax-9858adcd-9.service"], cmds)
        self.assertTrue(L.states[(LAB, 9)]["launched"])            # started now, then adopted

    def test_a_container_started_at_its_adoption_gets_its_network_lines(self):
        """Full review 12-06, B14: a container started by _adopt_created (created before an agent restart) never ran its
        saved network lines (`ip addr add`): _launch runs them, and this start skipped _launch."""
        tmp = tempfile.mkdtemp()
        L, cmds, units = self.machine(tmp, status="created", units={"twinax-9858adcd-9": ["systemd-run"]})
        lines = {"files": [{"name": "network", "how": "netns", "text": "ip addr add 10.0.0.9/24 dev eth0\n"}]}
        with self.patches():
            L.reconcile([box(day0=lines)])
        self.assertTrue([c for c in cmds if c[:4] == ["ip", "netns", "exec", "twinax-9858adcd-9"] and "10.0.0.9/24" in c], cmds)

    def test_a_created_container_that_cannot_be_started_after_a_restart_has_its_unit_stopped(self):
        tmp = tempfile.mkdtemp()
        L, cmds, units = self.machine(tmp, status="created", start_rc=1, units={"twinax-9858adcd-9": ["systemd-run"]})
        with self.patches():
            L.reconcile([box()])
        self.assertIn(["systemctl", "stop", "twinax-9858adcd-9.service"], cmds)
        self.assertNotIn("launched", L.states[(LAB, 9)])            # the next pass starts it the usual way

    def test_an_unreadable_runtime_state_leaves_it_unadopted_then_adopts_after_three(self):
        tmp = tempfile.mkdtemp()
        L, cmds, units = self.machine(tmp, states=[None, None, None], units={"twinax-9858adcd-9": ["systemd-run"]})
        with self.patches():
            L.reconcile([box()])
            self.assertNotIn((LAB, 9), L.states)                     # not adopted, nothing stopped on a guess
            L.reconcile([box()])
            self.assertNotIn((LAB, 9), L.states)
            L.reconcile([box()])                                     # the third unreadable answer: adopted as before the check
        self.assertTrue(L.states[(LAB, 9)]["launched"])
        self.assertNotIn(["systemctl", "stop", "twinax-9858adcd-9.service"], cmds)
        self.assertFalse([c for c in cmds if c[0].endswith("crun") and "start" in c])

    def test_a_start_that_said_no_but_went_through_is_adopted_not_stopped(self):
        tmp = tempfile.mkdtemp()
        L, cmds, units = self.machine(tmp, states=["created", "running"], start_rc=1, units={"twinax-9858adcd-9": ["systemd-run"]})
        with self.patches():
            L.reconcile([box()])
        self.assertNotIn(["systemctl", "stop", "twinax-9858adcd-9.service"], cmds)
        self.assertTrue(L.states[(LAB, 9)]["launched"])

    def test_a_running_container_found_after_a_restart_is_only_adopted(self):
        tmp = tempfile.mkdtemp()
        L, cmds, units = self.machine(tmp, status="running", units={"twinax-9858adcd-9": ["systemd-run"]})
        with self.patches():
            L.reconcile([box()])
        self.assertFalse([c for c in cmds if c[0].endswith("crun") and "start" in c])
        self.assertTrue(L.states[(LAB, 9)]["launched"])

    def test_the_runtimes_two_steps(self):
        self.assertEqual(ctr.start_argv("/usr/bin/crun", "twinax-9858adcd-9"), ["/usr/bin/crun", "--root=/run/crun", "start", "twinax-9858adcd-9"])
        self.assertEqual(ctr.create_argv("crun", "/usr/bin/crun", "/wd", "twinax-9858adcd-9", "/wd/console.sock"),
                         ["/usr/bin/crun", "--root=/run/crun", "--cgroup-manager=disabled", "create", "--bundle", "/wd", "--console-socket", "/wd/console.sock",
                          "--pid-file", f"{PID}/twinax-9858adcd-9.pid", "twinax-9858adcd-9"])

    def test_the_process_file_is_under_run_not_in_the_lab_folder(self):
        import importlib
        fresh = importlib.reload(ctr)                      # the module's own value, not this test file's stand-in
        try:
            self.assertEqual(fresh.pid_path("twinax-9858adcd-9"), "/run/twinax-agent/twinax-9858adcd-9.pid")
            line = launcher.unit_command(box(), "/var/lib/twinax-agent/labs/x/9", ["/usr/bin/crun"])
            self.assertIn("PIDFile=/run/twinax-agent/twinax-9858adcd-9.pid", line)
        finally:
            fresh.PID_DIR = PID

    def test_only_a_container_with_its_own_init_has_its_groups_delegated(self):
        """cEOS's systemd makes groups under its unit's: only its unit says Delegate=yes (systemd then leaves them alone)."""
        plain = launcher.unit_command(box(), "/wd", ["/usr/bin/crun"])
        init = launcher.unit_command(box(ctr={**box()["ctr"], "init": True}), "/wd", ["/usr/bin/crun"])
        self.assertNotIn("Delegate=yes", plain)
        self.assertEqual(init[init.index("Delegate=yes") - 1], "-p")
        self.assertIn("DevicePolicy=closed", init)                       # still no device of the machine

    def test_without_a_runtime_it_says_why(self):
        tmp = tempfile.mkdtemp()
        L = launcher.Launcher(tmp, None, run=lambda c: (0, ""), port_free=lambda p: True, port_open=lambda p: True, threaded=False,
                              recorder=lambda req: {"ok": True, "native": True, "devices": []})
        with patch.object(launcher, "native_console", lambda: "/bin/twinax-console"), patch.object(ctr, "runtime", lambda *a: (None, None)), patch.object(ctr, "leftovers", lambda *a: []):
            L.reconcile([box()])
        self.assertIn("no container runtime", L.report()[0]["reason"])


if __name__ == "__main__":
    unittest.main()


class OneStart(unittest.TestCase):
    """A device's taps are made with one start of `ip`; when that fails, command by command as before."""
    def test_the_real_machine_gets_one_batch_and_a_failed_batch_falls_back(self):
        calls, single = [], []
        class P:
            def __init__(self, rc):
                self.returncode, self.stdout, self.stderr = rc, "", ""
        n = netmod.Net()                                               # the real runner: the batch is used
        cmds = n.tap_cmds("nt9_0", "nb77", set()) + n.tap_cmds("nt9_1", None, {"nt9_1"})
        self.assertEqual(cmds, [["tuntap", "add", "dev", "nt9_0", "mode", "tap"], ["link", "set", "dev", "nt9_0", "master", "nb77"], ["link", "set", "dev", "nt9_0", "up"],
                                ["link", "set", "dev", "nt9_1", "nomaster"], ["link", "set", "dev", "nt9_1", "up"]])
        with patch.object(netmod.subprocess, "run", lambda argv, **kw: (calls.append((argv, kw.get("input"))), P(0))[1]):
            self.assertTrue(n.batch(cmds))
        self.assertEqual(calls, [(["ip", "-batch", "-"], "tuntap add dev nt9_0 mode tap\nlink set dev nt9_0 master nb77\nlink set dev nt9_0 up\n"
                                                         "link set dev nt9_1 nomaster\nlink set dev nt9_1 up\n")])
        def run(argv, **kw):
            if argv[:2] == ["ip", "-batch"]:
                return P(1)
            single.append(argv)
            return P(0)
        with patch.object(netmod.subprocess, "run", run):
            self.assertTrue(n.batch(cmds))                              # every command still ran, each on its own
        self.assertEqual(single, [["ip", *c] for c in cmds])
        self.assertTrue(n.batch([]))

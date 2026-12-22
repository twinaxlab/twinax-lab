"""Every disk file name an image can carry becomes a QEMU line QEMU takes (second pass 12-08, P-10: sata*, scsi*, megasas*
went out as `-drive if=<bus>`, which QEMU refuses, and virtide*/lsi* were not disks at all)."""
import os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
import clusterspec, launcher

NAMES = ("virtioa.qcow2", "hda.qcow2", "virtidea.qcow2", "sataa.qcow2", "scsia.qcow2", "lsia.qcow2", "megasasa.qcow2", "mptsasa.qcow2")


def line(names, path):
    ds = clusterspec.disks("qemu", "img", lambda k, i: [(n, 10) for n in names])
    e = {"lab": "0" * 8 + "-0000-0000-0000-" + "0" * 12, "node": 1, "name": "x", "type": "qemu", "ram": 64, "cpu": 1, "console_port": 32769,
         "ports": [], "qemu": {"arch": "x86_64", "options": "-machine type=pc -nographic", "nic": "e1000", "disks": ds}}
    return ds, launcher.qemu_command(e, {n: path for n in names})


class DiskBuses(unittest.TestCase):
    def test_one_rule_for_what_a_disk_is(self):
        import imagepaths
        for name in NAMES + ("cdrom.iso",):
            self.assertTrue(imagepaths.DISK_NAME.match(name), name)
            self.assertEqual(bool(clusterspec.DISK_RE.match(name)), name != "cdrom.iso", name)
        self.assertFalse(imagepaths.DISK_NAME.match("README.txt"))

    def test_every_name_is_a_disk_with_a_bus_the_agent_knows(self):
        for name in NAMES:
            ds, cmd = line([name], "/x/d.qcow2")
            self.assertEqual(len(ds), 1, name)
            text = " ".join(cmd)
            self.assertNotIn("if=sata", text)
            self.assertNotIn("if=scsi", text)
            self.assertNotIn("if=megasas", text)
        _, cmd = line(["sataa.qcow2", "satab.qcow2"], "/x/d.qcow2")
        self.assertEqual(cmd.count("ahci,id=twinaxsata"), 1)                      # one controller, both disks on it
        self.assertIn("ide-hd,drive=twinaxd0,bus=twinaxsata.0", cmd)
        self.assertIn("ide-hd,drive=twinaxd1,bus=twinaxsata.1", cmd)
        e = {"lab": "0" * 36, "node": 1, "name": "x", "type": "qemu", "ram": 64, "cpu": 1, "console_port": 32769, "ports": [],
             "qemu": {"arch": "x86_64", "options": "", "nic": "e1000", "disks": [{"file": "a.qcow2", "if": "nvme", "index": 0, "cdrom": False}]}}
        with self.assertRaises(launcher.LaunchError):
            launcher.qemu_command(e, {"a.qcow2": "/x/a.qcow2"})                 # never written into the line as it came

    @unittest.skipUnless(shutil.which("qemu-system-x86_64") and shutil.which("qemu-img"), "no QEMU on this machine")
    def test_qemu_itself_takes_every_line(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        disk = os.path.join(d, "d.qcow2")
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", disk, "16M"], check=True)
        for name in NAMES:
            _, cmd = line([name], disk)
            cmd = ["qemu-system-x86_64"] + [c for c in cmd[1:]]
            cut = cmd.index("-serial") if "-serial" in cmd else None           # no console port taken by a check
            if cut is not None:
                del cmd[cut:cut + 2]
            try:
                p = subprocess.run(cmd + ["-S", "-serial", "none"], capture_output=True, text=True, timeout=4)
                self.fail(f"{name}: QEMU refused its line: {(p.stderr or p.stdout).strip()[-300:]}")
            except subprocess.TimeoutExpired:
                pass                                                            # it stood there, paused: the line is taken


MAC_OPTS = ('-machine q35,accel=kvm -usb -drive id=ESP,if=none,format=qcow2,file=ESP.qcow2 -device ide-hd,drive=ESP '
            '-device isa-applesmc,osk="x"')


class FilesTheOptionsName(unittest.TestCase):
    """M112/M118 (12-09): as EVE's builder did, an image's kernel.img is the device's kernel, and a plain NAME.qcow2 its
    family's options open by name (macOS's ESP.qcow2) gets its own overlay, which the options are pointed at."""
    FILES = [("ESP.qcow2", 5), ("kernel.img", 7), ("sataa.qcow2", 9), ("other.qcow2", 3), ("notes.txt", 1)]

    def spec(self, opts=MAC_OPTS):
        return clusterspec.disks("qemu", "img", lambda k, i: self.FILES, opts)

    def test_the_spec_lists_them_and_nothing_the_options_do_not_open(self):
        ds = {d["file"]: d for d in self.spec()}
        self.assertEqual(sorted(ds), ["ESP.qcow2", "kernel.img", "sataa.qcow2"])
        self.assertEqual((ds["ESP.qcow2"]["if"], ds["ESP.qcow2"]["cdrom"]), ("options", False))     # synced and moved as a disk
        self.assertEqual((ds["kernel.img"]["if"], ds["kernel.img"]["cdrom"]), ("kernel", True))     # read-only, no overlay
        self.assertNotIn("ESP.qcow2", [d["file"] for d in self.spec("-machine q35")])
        self.assertTrue(clusterspec.opened_by('-drive file="ESP.qcow2",if=none', "ESP.qcow2"))
        self.assertFalse(clusterspec.opened_by("-drive file=myESP.qcow2", "ESP.qcow2"))

    def test_a_bus_named_disk_the_old_options_open_is_attached_once(self):
        """Audit 12-13, D1-04: old saved options with -drive file=mptsasa.qcow2 also got it on its bus: one overlay twice."""
        files = [("mptsasa.qcow2", 9)]
        ds = clusterspec.disks("qemu", "img", lambda k, i: files, "-drive file=mptsasa.qcow2,if=none,id=d0 -device mptsas1068")
        self.assertEqual([(d["file"], d["if"]) for d in ds], [("mptsasa.qcow2", "options")])
        self.assertEqual([(d["file"], d["if"]) for d in clusterspec.disks("qemu", "img", lambda k, i: files, "")],
                         [("mptsasa.qcow2", "mptsas")])                         # no such options: its bus, as always

    def command(self, paths, workdir=None, day0_disk=None):
        e = {"lab": "0" * 36, "node": 1, "name": "mac", "type": "qemu", "ram": 64, "cpu": 1, "console_port": 32769, "ports": [],
             "qemu": {"arch": "x86_64", "options": MAC_OPTS, "nic": "e1000", "disks": self.spec()}}
        return launcher.qemu_command(e, paths, workdir, day0_disk=day0_disk)

    def test_the_line_opens_the_overlay_and_the_kernel(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        cmd = self.command({"ESP.qcow2": f"{d}/ESP.qcow2", "kernel.img": "/cache/kernel.img", "sataa.qcow2": f"{d}/sataa.qcow2"}, d,
                           day0_disk=(f"{d}/day0.iso", "iso", None))
        self.assertEqual(cmd[cmd.index("-kernel") + 1], "/cache/kernel.img")
        esp = [w for w in cmd if "id=ESP" in w]
        self.assertEqual(esp, [f"id=ESP,if=none,format=qcow2,file={d}/ESP.qcow2,node-name=nd0"])       # its node: synced, moved
        self.assertIn("bootindex=0", " ".join(w for w in cmd if "drive=twinaxd2" in w))                   # the real disk still boots first
        self.assertEqual(launcher.sync_disks({"qemu": {"disks": self.spec()}}), [("ESP.qcow2", "nd0"), ("sataa.qcow2", "nd2")])

    @unittest.skipUnless(shutil.which("qemu-system-x86_64") and shutil.which("qemu-img"), "no QEMU on this machine")
    def test_qemu_itself_takes_the_line(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        for n in ("ESP.qcow2", "sataa.qcow2"):
            subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", os.path.join(d, n), "16M"], check=True)
        with open(os.path.join(d, "kernel.img"), "wb") as f:
            f.write(b"\0" * 4096)
        cmd = self.command({n: os.path.join(d, n) for n in ("ESP.qcow2", "kernel.img", "sataa.qcow2")})
        cmd = ["qemu-system-x86_64"] + [c.replace("accel=kvm", "accel=tcg") for c in cmd[1:]]
        cut = cmd.index("-serial")
        del cmd[cut:cut + 2]
        try:
            p = subprocess.run(cmd + ["-S", "-serial", "none"], capture_output=True, text=True, timeout=4)
            self.fail(f"QEMU refused the line: {(p.stderr or p.stdout).strip()[-300:]}")
        except subprocess.TimeoutExpired:
            pass                                                                # it stood there, paused: the line is taken

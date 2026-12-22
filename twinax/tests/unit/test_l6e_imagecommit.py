"""Lane L6e (inventory row #90): save a device as a new image, shrink an image, edit a disk's files offline. Real qcow2
files made by qemu-img and written by qemu-io (no OS image needed); a member's agent answers over a real mutual-TLS
listener; libguestfs opens a real ext4 filesystem."""
import base64, hashlib, json, os, shutil, subprocess, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
with patch("os.makedirs"):                      # core makes its folders under /opt at import
    import core
import imagepaths  # noqa: E402
import l6e_disks as disks  # noqa: E402
import l6e_imagecommit as ic  # noqa: E402
import pairing  # noqa: E402
import pki  # noqa: E402

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
MB = 1 << 20


def sh(*cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError(f"{cmd}: {p.stdout}{p.stderr}")
    return p.stdout


def write(path, pattern, offset, length):
    sh("qemu-io", "-f", "qcow2", "-c", f"write -P {pattern} {offset} {length}", path)


def base_image(path, size="16M"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sh("qemu-img", "create", "-q", "-f", "qcow2", path, size)
    write(path, "0x11", 0, "1M")


def overlay(path, base):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sh("qemu-img", "create", "-q", "-f", "qcow2", "-b", base, "-F", "qcow2", path)
    write(path, "0xab", 2 * MB, "64k")


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def same(a, b):
    return subprocess.run(["qemu-img", "compare", "-q", a, b]).returncode == 0


def backing(path):
    return json.loads(sh("qemu-img", "info", "-U", "--output=json", path)).get("backing-filename")


class Holder:
    """A process holding a disk the way a running QEMU does (qemu-nbd takes the same image lock)."""
    def __init__(self, path, d):
        self.sock = os.path.join(d, "nbd.sock")
        self.p = subprocess.Popen(["qemu-nbd", "-k", self.sock, "-f", "qcow2", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.time() + 10
        while not os.path.exists(self.sock) and time.time() < end:
            time.sleep(0.05)

    def stop(self):
        self.p.kill()
        self.p.wait()


class Tmp(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(prefix="l6e-test-")
        self.d = self.t.name

    def tearDown(self):
        self.t.cleanup()


# ---------------------------------------------------------------- the disk work itself
class Flatten(Tmp):
    def test_a_device_disk_becomes_one_standalone_image_and_nothing_else_changes(self):
        base, ov, out = f"{self.d}/base.qcow2", f"{self.d}/dev/virtioa.qcow2", f"{self.d}/new/virtioa.qcow2"
        base_image(base)
        overlay(ov, base)
        os.makedirs(os.path.dirname(out))
        before = (sha(base), sha(ov))
        seen = []
        got = disks.flatten(ov, out, progress=seen.append)
        self.assertEqual((sha(base), sha(ov)), before)                            # the base and the device's disk only read
        self.assertIsNone(backing(out))                                           # standalone: no base needed
        self.assertTrue(same(ov, out))
        self.assertEqual(got, {"file": "virtioa.qcow2", "size": os.path.getsize(out), "sha256": sha(out)})
        self.assertEqual(os.listdir(os.path.dirname(out)), ["virtioa.qcow2"])     # no .part left

    def test_a_disk_a_running_device_holds_is_refused_and_nothing_is_left(self):
        base, ov, out = f"{self.d}/base.qcow2", f"{self.d}/ov.qcow2", f"{self.d}/out/ov.qcow2"
        base_image(base)
        overlay(ov, base)
        os.makedirs(os.path.dirname(out))
        h = Holder(ov, self.d)
        try:
            with self.assertRaises(disks.Refused) as e:
                disks.flatten(ov, out)
        finally:
            h.stop()
        self.assertIn("stop the device first", str(e.exception))
        self.assertEqual(os.listdir(os.path.dirname(out)), [])
        with open(out, "w"):
            pass
        with self.assertRaises(disks.Refused):                                     # never over an existing file
            disks.flatten(ov, out)

    def test_snapshots_in_a_disk_are_listed(self):
        base, ov = f"{self.d}/base.qcow2", f"{self.d}/ov.qcow2"
        base_image(base)
        overlay(ov, base)
        self.assertEqual(disks.snapshots_of(ov), [])
        sh("qemu-img", "snapshot", "-c", "before-test", ov)
        self.assertEqual(disks.snapshots_of(ov), ["before-test"])
        info = disks.disk_info(self.d, ["ov.qcow2", "hdb.qcow2"])
        self.assertEqual((info["ov.qcow2"]["overlay"], info["ov.qcow2"]["snapshots"], info["hdb.qcow2"]["overlay"]),
                         (True, ["before-test"], False))


class Shrink(Tmp):
    def test_lossless_shrink_keeps_every_device_disk_over_the_image_valid(self):
        img = f"{self.d}/hda.qcow2"
        sh("qemu-img", "create", "-q", "-f", "qcow2", "-o", "preallocation=full", img, "32M")
        write(img, "0x22", MB, "1M")
        ov = f"{self.d}/dev.qcow2"
        overlay(ov, img)
        guest = sh("qemu-img", "convert", "-O", "raw", ov, f"{self.d}/before.raw") or sha(f"{self.d}/before.raw")
        os.chmod(img, 0o640)
        r = disks.shrink(img)
        self.assertFalse(r["kept"])
        self.assertLess(r["after"], r["before"] // 4)
        self.assertEqual(os.stat(img).st_mode & 0o777, 0o640)                    # its mode stays
        sh("qemu-img", "convert", "-O", "raw", ov, f"{self.d}/after.raw")
        self.assertEqual(sha(f"{self.d}/after.raw"), sha(f"{self.d}/before.raw"))  # the device sees the same bytes
        self.assertEqual(sorted(os.listdir(self.d)), ["after.raw", "before.raw", "dev.qcow2", "hda.qcow2"])
        self.assertTrue(disks.shrink(img)["kept"])                                # nothing to win: the file is left as it is

    def test_an_image_with_saved_snapshots_is_never_shrunk(self):
        """Codex part 3, D19: the conversion kept the present state only and dropped every saved checkpoint for good."""
        img = f"{self.d}/hda.qcow2"
        sh("qemu-img", "create", "-q", "-f", "qcow2", "-o", "preallocation=full", img, "32M")
        sh("qemu-img", "snapshot", "-c", "clean", img)
        with self.assertRaises(disks.Refused) as e:
            disks.shrink(img)
        self.assertIn("saved snapshots", str(e.exception))
        self.assertEqual(disks.snapshots_of(img), ["clean"])                        # untouched

    @unittest.skipUnless(shutil.which("virt-sparsify"), "virt-sparsify (libguestfs) is not installed on this machine")
    def test_deep_shrink_drops_free_space_inside_the_guest(self):
        root = f"{self.d}/root"
        os.makedirs(f"{root}/etc")
        with open(f"{root}/etc/motd", "w") as f:
            f.write("hello\n")
        raw = f"{self.d}/fs.raw"
        sh("truncate", "-s", "48M", raw)
        sh("mkfs.ext4", "-q", "-d", root, raw)
        img = f"{self.d}/hda.qcow2"
        sh("qemu-img", "convert", "-O", "qcow2", raw, img)
        sh("qemu-io", "-f", "qcow2", "-c", "write -P 0x5a 20M 8M", img)          # garbage in the filesystem's free space
        r = disks.shrink(img, deep=True)
        self.assertLess(r["after"], r["before"] - 6 * MB)
        self.assertEqual(disks.Edit(img, "guestfs").read("/dev/sda", "/etc/motd"), b"hello\n")


# ---------------------------------------------------------------- offline editing
@unittest.skipUnless(shutil.which("guestfish"), "libguestfs is not installed on this machine")
class EditGuestfs(Tmp):
    def test_files_inside_a_device_disk_are_listed_read_written_and_removed_and_its_image_stays(self):
        root = f"{self.d}/root"
        os.makedirs(f"{root}/etc")
        with open(f"{root}/etc/motd", "w") as f:
            f.write("hello\n")
        raw, base, ov = f"{self.d}/fs.raw", f"{self.d}/base.qcow2", f"{self.d}/ov.qcow2"
        sh("truncate", "-s", "32M", raw)
        sh("mkfs.ext4", "-q", "-d", root, raw)
        sh("qemu-img", "convert", "-O", "qcow2", raw, base)
        sh("qemu-img", "create", "-q", "-f", "qcow2", "-b", base, "-F", "qcow2", ov)
        was = sha(base)
        ed = disks.Edit(ov, "guestfs")
        self.assertEqual(ed.filesystems(), [{"fs": "/dev/sda", "type": "ext4"}])
        body = {"op": "write", "fs": "/dev/sda", "path": "/etc/hostname", "data": base64.b64encode(b"r1\n").decode()}
        self.assertEqual(disks.do_edit(ed, body), {"written": "/etc/hostname", "size": 3})
        got = disks.do_edit(ed, {"op": "read", "fs": "/dev/sda", "path": "/etc/hostname"})
        self.assertEqual(base64.b64decode(got["data"]), b"r1\n")
        self.assertEqual(ed.remove("/dev/sda", "/etc/motd"), {"removed": "/etc/motd"})
        names = {e["name"]: e for e in ed.ls("/dev/sda", "/etc")}
        self.assertEqual((sorted(names), names["hostname"]["kind"], names["hostname"]["size"]), (["hostname"], "file", 3))
        self.assertEqual(sha(base), was)                                          # the image under it never changed
        with self.assertRaises(disks.Refused) as e:
            ed.ls("/dev/sda", "/no/such")
        self.assertEqual(e.exception.code, 400)


class EditRules(Tmp):
    def test_paths_and_methods(self):
        for bad in ("etc", "/etc/../x", '/a"b', "/a\\b", "/a\nb"):
            with self.assertRaises(disks.Refused):
                disks.clean_path(bad)
        self.assertEqual(disks.clean_path("/etc//motd"), "/etc/motd")
        self.assertEqual(disks.edit_method(which=lambda n: "/usr/bin/" + n), "guestfs")
        self.assertEqual(disks.edit_method(which=lambda n: None if n == "guestfish" else "/x", nbd=lambda: True, euid=lambda: 0), "nbd")
        self.assertIsNone(disks.edit_method(which=lambda n: None if n == "guestfish" else "/x", nbd=lambda: True, euid=lambda: 1000))
        self.assertIsNone(disks.edit_method(which=lambda n: None, nbd=lambda: True, euid=lambda: 0))
        with open(f"{self.d}/x.qcow2", "wb") as f:
            f.write(disks.QCOW2_MAGIC)
        with patch.object(disks, "edit_method", lambda: None), self.assertRaises(disks.Refused) as e:
            disks.Edit(f"{self.d}/x.qcow2")
        self.assertIn("no tool", str(e.exception))

    def test_listing_parsed_from_guestfish(self):
        out = ("total 3\ndrwxr-xr-x. 2 1000 1000 1024 Dec  5 16:08 .\ndrwxr-xr-x. 4 root root 1024 Dec  5 16:08 ..\n"
               "-rw-r--r--. 1 1000 1000    6 Dec  5 16:08 motd\nlrwxrwxrwx 1 0 0 7 Jan  1  2024 rc -> rc.d/x\n"
               "crw-rw-rw- 1 0 0 1, 3 Dec  5 16:08 null\ndrwxr-xr-x 2 0 0 4096 Dec  5 16:08 my dir\n")
        self.assertEqual(disks.parse_ll(out), [
            {"name": "my dir", "kind": "dir", "size": 4096}, {"name": "motd", "kind": "file", "size": 6},
            {"name": "null", "kind": "other", "size": 0}, {"name": "rc", "kind": "link", "size": 7, "target": "rc.d/x"}])

    def test_the_nbd_path_attaches_mounts_works_and_always_detaches(self):
        mnt_root = f"{self.d}/fs"
        os.makedirs(f"{mnt_root}/etc")
        os.symlink("/etc/passwd", f"{mnt_root}/etc/out")
        cmds = []

        def run(cmd, timeout=None, env=None):
            cmds.append(cmd)
            if cmd[0] == "lsblk":
                return 0, json.dumps({"blockdevices": [{"name": "/dev/nbd3", "fstype": None, "children": [
                    {"name": "/dev/nbd3p1", "fstype": "ext4"}, {"name": "/dev/nbd3p2", "fstype": "swap"}]}]})
            if cmd[0] == "mount":                                           # stands in for the kernel's mount: a bind of a folder
                os.rmdir(cmd[-1])
                os.symlink(mnt_root, cmd[-1])
            if cmd[0] == "umount":
                os.remove(cmd[-1])
                os.makedirs(cmd[-1])
            return 0, ""
        disk = f"{self.d}/d.qcow2"
        with open(disk, "wb") as f:
            f.write(disks.QCOW2_MAGIC)
        with patch.object(disks, "nbd_connect", lambda d, fmt, ro, run: "/dev/nbd3"):
            ed = disks.Edit(disk, "nbd", run=run)
            self.assertEqual(ed.filesystems(), [{"fs": "/dev/sda1", "type": "ext4"}])
            ed.write("/dev/sda1", "/etc/hostname", b"r1\n")
            self.assertEqual(open(f"{mnt_root}/etc/hostname", "rb").read(), b"r1\n")
            self.assertEqual(ed.read("/dev/sda1", "/etc/hostname"), b"r1\n")
            with self.assertRaises(disks.Refused) as e:                       # a link out of the disk's filesystem
                ed.read("/dev/sda1", "/etc/out")
            self.assertIn("outside", str(e.exception))
            with self.assertRaises(disks.Refused):
                ed.ls("/dev/sda2", "/")                                     # swap is not a filesystem to open
        mounts = [c for c in cmds if c[0] == "mount"]
        self.assertEqual(mounts[0][:3], ["mount", "-o", "rw,nosuid,nodev,noexec"])
        self.assertEqual(mounts[1][:3], ["mount", "-o", "ro,nosuid,nodev,noexec"])
        self.assertEqual(sum(1 for c in cmds if c[:2] == ["qemu-nbd", "--disconnect"]), 5)   # every call let the device go

    def test_nbd_connect_takes_a_free_device_and_says_lock(self):
        for n in ("nbd0", "nbd1"):
            os.makedirs(f"{self.d}/{n}")
            with open(f"{self.d}/{n}/size", "w") as f:
                f.write("0" if n == "nbd1" else "2048")
        cmds = []
        self.enterContext(patch.object(disks, "RUN_DIR", f"{self.d}/run"))
        dev = disks.nbd_connect("/x.qcow2", "qcow2", True, lambda c, timeout=None, env=None: (cmds.append(c), (0, ""))[1],
                                devs=[f"{self.d}/nbd0", f"{self.d}/nbd1"])
        # a read attaches over a throwaway overlay: a dirty ext4/XFS journal replays there (review fix 2)
        self.assertEqual((dev, cmds[0]), ("/dev/nbd1", ["qemu-nbd", "--connect=/dev/nbd1", "-f", "qcow2", "--snapshot", "/x.qcow2"]))
        with self.assertRaises(disks.Refused) as e:
            disks.nbd_connect("/x.qcow2", "qcow2", False, lambda c, timeout=None, env=None: (1, 'Failed to get "write" lock'),
                              devs=[f"{self.d}/nbd1"])
        self.assertIn("stop the device first", str(e.exception))


class ReviewFixes(Tmp):
    """The device-lanes review of L6e (brief L6e2): every name inside a guest's filesystem is the guest's, a read never
    fails on a dirty journal, and nothing an edit attached or mounted outlives a crash."""

    def mount_root(self):
        root = f"{self.d}/fs"
        os.makedirs(f"{root}/etc")
        with open(f"{root}/etc/hostname", "wb") as f:
            f.write(b"old\n")
        os.chmod(f"{root}/etc/hostname", 0o640)
        host = f"{self.d}/host-secret"
        with open(host, "wb") as f:
            f.write(b"host\n")
        return root, host

    def test_a_write_never_follows_a_name_the_guest_planted(self):
        root, host = self.mount_root()
        os.symlink(host, f"{root}/etc/hostname.l6e-part")                 # the old temp name, planted as a link
        os.link(host, f"{root}/etc/motd.l6e-part")                        # and as a hard link
        disks.dir_write(root, "/etc/hostname", b"r1\n")
        disks.dir_write(root, "/etc/motd", b"hi\n")
        disks.dir_write(root, "/etc/new", b"n\n")
        with open(host, "rb") as f:
            self.assertEqual(f.read(), b"host\n")                         # the host's file is untouched
        with open(f"{root}/etc/hostname", "rb") as f:
            self.assertEqual(f.read(), b"r1\n")
        self.assertEqual(os.stat(f"{root}/etc/hostname").st_mode & 0o777, 0o640)   # its mode kept, set through the fd
        self.assertEqual(os.stat(f"{root}/etc/new").st_mode & 0o777, 0o644)
        self.assertEqual(sorted(os.listdir(f"{root}/etc")), ["hostname", "hostname.l6e-part", "motd", "motd.l6e-part", "new"])
        os.symlink(host, f"{root}/etc/out")                               # a link out of the filesystem: refused both ways
        os.symlink("/", f"{root}/up")
        for path in ("/etc/out", "/up/etc/x"):
            with self.assertRaises(disks.Refused):
                disks.dir_write(root, path, b"x")
            with self.assertRaises(disks.Refused):
                disks.dir_read(root, path)
        os.mkfifo(f"{root}/etc/fifo")                                     # never opened: it would hang the reader
        with self.assertRaises(disks.Refused):
            disks.dir_read(root, "/etc/fifo")
        with self.assertRaises(disks.Refused):
            disks.dir_write(root, "/etc/fifo", b"x")
        with self.assertRaises(disks.Refused):
            disks.dir_write(root, "/", b"x")
        with open(host, "rb") as f:
            self.assertEqual(f.read(), b"host\n")

    def test_a_read_attaches_over_a_throwaway_overlay_and_a_running_disk_is_still_refused(self):
        disk = f"{self.d}/d.qcow2"
        base_image(disk)
        was = sha(disk)
        sock = f"{self.d}/r.sock"
        p = subprocess.Popen(["qemu-nbd", "-t", "-k", sock, "-f", "qcow2", "--snapshot", disk], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            end = time.time() + 10
            while not os.path.exists(sock) and time.time() < end:
                time.sleep(0.05)
            sh("qemu-io", "-f", "raw", "-c", "write -P 0x77 0 64k", f"nbd+unix:///?socket={sock}")     # what a replay writes
            sh("qemu-io", "-f", "raw", "-c", "read -P 0x77 0 64k", f"nbd+unix:///?socket={sock}")   # fails on other bytes
        finally:
            p.kill()
            p.wait()
            p.stderr.close()
        self.assertEqual(sha(disk), was)                                  # the disk itself never changed
        h = Holder(disk, self.d)                                          # a running device holds it: --snapshot is refused
        try:
            r = subprocess.run(["qemu-nbd", "-k", f"{self.d}/s2.sock", "-f", "qcow2", "--snapshot", disk], capture_output=True, text=True, timeout=20)
        finally:
            h.stop()
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(disks._locked(r.stderr), r.stderr)

    def test_the_hosts_lvm_never_takes_a_guest_volume_and_what_is_stacked_is_let_go(self):
        cmds = []
        run = lambda c, timeout=None, env=None: (cmds.append(c), (0, ""))[1]
        rule = f"{self.d}/rules.d/65-twinax-l6e-nbd.rules"
        disks.quiet_host(run, rule)
        disks.quiet_host(run, rule)                                       # once: udev reloads only when it changed
        self.assertEqual(cmds, [["udevadm", "control", "--reload"]])
        with open(rule) as f:
            text = f.read()
        self.assertIn('KERNEL=="nbd*", ENV{ID_FS_TYPE}=="LVM2_member", ENV{DM_UDEV_DISABLE_OTHER_RULES_FLAG}="1"', text)
        sysfs = f"{self.d}/sys"
        for d in ("nbd3/nbd3p2/holders/dm-0", "dm-0/holders/dm-1", "dm-0/dm", "dm-1/dm", "nbd4/holders/md127"):
            os.makedirs(f"{sysfs}/{d}")
        for d, n in (("dm-0", "vg-pool_tdata"), ("dm-1", "vg-root")):
            with open(f"{sysfs}/{d}/dm/name", "w") as f:
                f.write(n + "\n")
        self.assertEqual(disks.holders("/dev/nbd3", sysfs), ["dm-1", "dm-0"])       # the top first
        cmds.clear()
        self.assertEqual(disks.release("/dev/nbd3", run, sysfs), ["vg-root", "vg-pool_tdata"])
        self.assertEqual(cmds, [["dmsetup", "remove", "--retry", "vg-root"], ["dmsetup", "remove", "--retry", "vg-pool_tdata"]])
        cmds.clear()
        disks.release("/dev/nbd4", run, sysfs)
        self.assertEqual(cmds, [["mdadm", "--stop", "/dev/md127"]])
        self.assertEqual(disks.nbd_parts("/dev/nbd3", lambda c, timeout=None: (0, json.dumps({"blockdevices": [{"name": "/dev/nbd3", "children": [
            {"name": "/dev/nbd3p1", "fstype": "ext4"}, {"name": "/dev/nbd3p2", "fstype": "LVM2_member"}]}]}))),
            [{"fs": "/dev/sda1", "type": "ext4", "dev": "/dev/nbd3p1"}])  # a volume group's container is no filesystem

    def test_the_partitions_are_waited_for_after_the_disk_is_attached(self):
        """The kernel reads an nbd disk's partition table after `qemu-nbd --connect` returns: a look before then found no
        filesystem and a read that had just worked said "pick one of the disk's filesystems" (lane proof 12-06)."""
        early = {"blockdevices": [{"name": "/dev/nbd3"}]}
        late = {"blockdevices": [{"name": "/dev/nbd3", "children": [{"name": "/dev/nbd3p1", "fstype": "ext4"}]}]}
        looks, slept = [], []

        def run(c, timeout=None):
            if c[0] == "lsblk":
                looks.append(1)
                return 0, json.dumps(early if len(looks) < 3 else late)
            return 0, ""
        self.assertEqual(disks.nbd_settled("/dev/nbd3", "/dev/sda1", run, sleep=slept.append), [{"fs": "/dev/sda1", "type": "ext4", "dev": "/dev/nbd3p1"}])
        self.assertEqual(len(looks), 3)
        looks.clear()                                                   # a disk with no filesystem at all: a bounded wait, then nothing
        self.assertEqual(disks.nbd_settled("/dev/nbd3", None, lambda c, timeout=None: (0, json.dumps(early)), tries=4, sleep=slept.append), [])

    def test_what_a_dead_edit_left_is_let_go_at_start_and_a_live_ones_is_not(self):
        me, dead = disks._me(), "999999999-1"
        sysfs, run_dir = f"{self.d}/sys", f"{self.d}/run"
        os.makedirs(run_dir)
        for n, pid in (("nbd1", "4242"), ("nbd2", "4343"), ("nbd5", "4545")):
            os.makedirs(f"{sysfs}/{n}")
            with open(f"{sysfs}/{n}/pid", "w") as f:
                f.write(pid + "\n")
        for n, owner, pid in (("nbd1", dead, "4242"), ("nbd2", me, "4343"), ("nbd5", dead, "1")):   # nbd5: since given to another
            with open(f"{run_dir}/{n}", "w") as f:
                f.write(f"{owner} {pid}\n")
        with open(f"{self.d}/mounts", "w") as f:
            f.write(f"/dev/nbd1p1 /tmp/l6e-mnt-{dead}-abc ext4 rw 0 0\n/dev/nbd2p1 /tmp/l6e-mnt-{me}-def ext4 rw 0 0\n"
                    "/dev/sda1 / ext4 rw 0 0\n/dev/nbd0p1 /mnt/l6e-mnt-x ext4 rw 0 0\n")
        cmds = []
        run = lambda c, timeout=None, env=None: (cmds.append(c), (0, ""))[1]
        self.assertEqual(disks.sweep_nbd(run, euid=lambda: 1000, mounts=f"{self.d}/mounts", run_dir=run_dir, sysfs=sysfs), [])
        got = disks.sweep_nbd(run, euid=lambda: 0, mounts=f"{self.d}/mounts", run_dir=run_dir, sysfs=sysfs)
        self.assertEqual(got, [f"/tmp/l6e-mnt-{dead}-abc", "/dev/nbd1"])
        self.assertEqual(cmds, [["umount", f"/tmp/l6e-mnt-{dead}-abc"], ["qemu-nbd", "--disconnect", "/dev/nbd1"]])
        self.assertEqual(sorted(os.listdir(run_dir)), ["nbd2"])            # the live edit's note stays

    def test_an_edit_notes_its_device_and_lets_it_go(self):
        os.makedirs(f"{self.d}/nbd1")
        with open(f"{self.d}/nbd1/size", "w") as fh:
            fh.write("0")
        run_dir = f"{self.d}/run"
        self.enterContext(patch.object(disks, "RUN_DIR", run_dir))
        cmds = []

        def run(c, timeout=None, env=None):
            cmds.append(c)
            if c[0] == "qemu-nbd" and c[1].startswith("--connect"):          # the kernel names the qemu-nbd that serves it
                with open(f"{self.d}/nbd1/pid", "w") as fh:
                    fh.write("777\n")
            return 0, ""
        dev = disks.nbd_connect("/x.qcow2", "qcow2", False, run, devs=[f"{self.d}/nbd1"])
        with open(f"{run_dir}/nbd1") as f:
            self.assertEqual(f.read().split(), [disks._me(), "777"])
        disks.nbd_disconnect(dev, run)
        self.assertEqual(os.listdir(run_dir), [])
        self.assertIn(["qemu-nbd", "--disconnect", "/dev/nbd1"], cmds)


# ---------------------------------------------------------------- the master: save a device, the member's agent
class Fakes(Tmp):
    """A lab with one QEMU device (node 3, vios-15.6) whose disk is here or on member sat1, with images in a temp folder."""
    def setUp(self):
        super().setUp()
        d = self.d
        self.images, self.legacy = f"{d}/images", f"{d}/addons"
        os.makedirs(self.legacy)
        for p in (patch.object(imagepaths, "IMAGES_ROOT", self.images), patch.object(imagepaths, "LEGACY", self.legacy),
                  patch.object(core, "LABS", f"{d}/labs")):
            p.start()
            self.addCleanup(p.stop)
        self.base = f"{self.images}/qemu/vios-15.6/virtioa.qcow2"
        base_image(self.base)
        base_image(f"{self.images}/qemu/vios-15.6/virtiob.qcow2", "8M")          # a disk the device never wrote
        self.node = {"id": 3, "name": "R1", "type": "qemu", "template": "vios", "image": "vios-15.6"}
        self.here_dir = f"{d}/here/3"
        self.running, self.remote, self.member = set(), set(), None
        self.ops, self.verbs, self.states, self.snaps = [], [], [], []
        T = self
        snap = types.ModuleType("snapshots")
        snap.running_here = lambda lab, tenant: set(T.running)
        snap.on_member = lambda lab_id, nid, tenant=None, running=None: T.member
        snap.node_dir = lambda tenant, lab_id, nid: T.here_dir
        snap.agent_built = lambda lab_id, nid: False
        snap.qemu_img = lambda agent: "qemu-img"
        snap.lab_ctx = lambda c: ("/lab.yaml", T.lab, LAB, 0, "lab.yaml")
        snap.node_of = lambda lab, nid: dict(T.node)
        snap.list_node = lambda lab_id, nid: list(T.snaps)
        snap.delete_node_snap = lambda lab_id, tenant, nid, name, lab=None: T.snaps.remove(next(s for s in T.snaps if s["name"] == name))
        live = types.ModuleType("live")
        live.remote_running = lambda lab: set(T.remote)
        live._cluster = lambda: T.cl
        live.can_edit = lambda user: None
        live.do_op = lambda path, op, user, cookie: T.ops.append(op)
        live.verb_and_wait = lambda lab, verb, nodes, user, cookie=None: (T.verbs.append((verb, nodes)), {nodes[0]: (True, "stopped")})[1]
        live._result = lambda *a: None
        live.emit_state = lambda lab, payload, by: T.states.append(payload)
        p = patch.dict(sys.modules, {"snapshots": snap, "live": live})
        p.start()
        self.addCleanup(p.stop)
        self.lab = types.SimpleNamespace(tree=None)
        self.cl = None

    def new_image(self, name="vios-15.6-R1"):
        return f"{self.images}/qemu/{name}"


class SaveHere(Fakes):
    def test_a_stopped_device_on_this_server_becomes_a_new_image_of_its_type(self):
        overlay(f"{self.here_dir}/virtioa.qcow2", self.base)
        pre = ic.preflight(self.lab, LAB, 0, 3, self.node)
        self.assertEqual((pre["version"], pre["where"], pre["files"], pre.get("why")), ("15.6-R1", "this server", ["virtioa.qcow2", "virtiob.qcow2"], None))
        was = sha(self.base)
        j = {}
        self.assertEqual(ic.save(self.lab, LAB, 0, 3, self.node, "15.6-R1", j), "vios-15.6-R1")
        new = self.new_image()
        self.assertEqual(sorted(os.listdir(new)), ["virtioa.qcow2", "virtiob.qcow2"])
        self.assertTrue(same(f"{self.here_dir}/virtioa.qcow2", f"{new}/virtioa.qcow2"))
        self.assertIsNone(backing(f"{new}/virtioa.qcow2"))
        self.assertEqual(sha(f"{new}/virtiob.qcow2"), sha(f"{self.images}/qemu/vios-15.6/virtiob.qcow2"))
        self.assertEqual(sha(self.base), was)
        self.assertEqual(imagepaths.files_of("qemu", "vios-15.6-R1", legacy=self.legacy)[0][0], "virtioa.qcow2")   # found where devices look
        with self.assertRaises(core.Fail) as e:                                    # the same name twice: refused
            ic.save(self.lab, LAB, 0, 3, self.node, "15.6-R1")
        self.assertIn("already there", e.exception.msg)

    def test_refusals_running_never_started_not_qemu_synced_copy_only(self):
        with self.assertRaises(core.Fail) as e:
            ic.save(self.lab, LAB, 0, 3, self.node, "x")
        self.assertIn("never started", e.exception.msg)
        overlay(f"{self.here_dir}/virtioa.qcow2", self.base)
        self.running = {3}
        with self.assertRaises(core.Fail) as e:
            ic.preflight(self.lab, LAB, 0, 3, self.node)
        self.assertIn("stop it first", e.exception.msg)
        self.running, self.remote = set(), {3}
        with self.assertRaises(core.Fail):
            ic.preflight(self.lab, LAB, 0, 3, self.node)
        self.remote, self.member = set(), "a member (its last copy is kept on this server)"
        with self.assertRaises(core.Fail) as e:                                   # the master's synced copy is never the source
            ic.preflight(self.lab, LAB, 0, 3, self.node)
        self.assertIn("start it once", e.exception.msg)
        self.assertIn("only QEMU", ic.preflight(self.lab, LAB, 0, 3, {**self.node, "type": "iol"})["why"])
        self.assertFalse(os.path.exists(self.new_image("vios-x")))

    def test_a_disk_a_running_qemu_holds_leaves_nothing_in_the_store(self):
        overlay(f"{self.here_dir}/virtioa.qcow2", self.base)
        h = Holder(f"{self.here_dir}/virtioa.qcow2", self.d)
        try:
            with self.assertRaises(core.Fail) as e:
                ic.save(self.lab, LAB, 0, 3, self.node, "15.6-R1")
        finally:
            h.stop()
        self.assertIn("stop the device first", e.exception.msg)
        self.assertEqual(os.listdir(f"{self.images}/qemu"), ["vios-15.6"])          # no new folder, no .part

    def test_names(self):
        self.assertEqual(ic.default_version({"image": "vios-15.6", "template": "vios", "name": "Core R1"}), "15.6-Core-R1")
        self.assertEqual(ic.default_version({"image": "other", "template": "vios", "name": "x"}), "other-x")
        for bad in ("", "a b", "-x", "x/y", "x" * 200):
            with self.assertRaises(core.Fail):
                ic.new_name("vios", bad)
        os.makedirs(f"{self.legacy}/qemu/vios-old")
        with self.assertRaises(core.Fail):                                         # a name taken in the old folder too
            ic.new_name("vios", "old")
        ic._stage(f"{self.images}/qemu/vios-wip{ic.PART}")                    # a save that a stop cut: its marked folder
        with self.assertRaises(core.Fail):
            ic.new_name("vios", "wip")
        with self.assertRaises(core.Fail):
            ic.new_name("vios", "x" + ic.PART)                                 # never a name of that ending (Codex part 3, D18)
        ic.sweep()
        self.assertFalse(os.path.exists(f"{self.images}/qemu/vios-wip{ic.PART}"))
        self.assertEqual(ic.new_name("vios", "wip"), "vios-wip")

    def test_the_route_holds_the_device_switches_it_and_drops_snapshots_only_when_asked(self):
        overlay(f"{self.here_dir}/virtioa.qcow2", self.base)
        sh("qemu-img", "snapshot", "-c", "s1", f"{self.here_dir}/virtioa.qcow2")
        self.snaps = [{"name": "s1", "kind": "qemu"}]
        user = {"username": "admin", "role": "admin", "tenant": 0}
        c = types.SimpleNamespace(user=user, cookie="k", q={}, body={"node": 3, "version": "15.6-R1", "switch": True})
        with self.assertRaises(core.Fail) as e:
            ic.r_save(c)
        self.assertIn("s1", e.exception.msg)
        self.assertIsNone(ic.held_why(LAB, 3))
        c.body["drop_snapshots"] = True
        got = ic.r_save(c)
        self.assertEqual((got["image"], got["key"]), ("vios-15.6-R1", f"node:{LAB}:3"))
        for _ in range(600):
            st = ic.JOBS.state(got["key"])
            if not st["running"]:
                break
            time.sleep(0.05)
        self.assertTrue(st["last"]["ok"], st["last"])
        self.assertIn("saved as vios-15.6-R1", st["last"]["message"])
        self.assertEqual(self.ops, [{"op": "set_node", "id": 3, "attrs": {"image": "vios-15.6-R1"}}])
        self.assertEqual((self.verbs, self.snaps), ([("wipe", [3])], []))
        self.assertIsNone(ic.held_why(LAB, 3))

    def test_the_switch_holds_the_device_to_its_end_and_a_failed_wipe_sets_the_image_back(self):
        overlay(f"{self.here_dir}/virtioa.qcow2", self.base)
        seen = {}

        def wipe(lab, verb, nodes, user, cookie=None):                  # live.power: its own check of the holds first
            self.verbs.append((verb, nodes))
            seen["own"] = ic.refuse_held(self.lab, LAB, nodes, verb, "admin")      # the switch's own wipe passes
            t = threading.Thread(target=lambda: seen.update(other=ic.held_why(LAB, 3)))   # anyone else still waits
            t.start()
            t.join()
            return {nodes[0]: (False, "failed")}
        self.enterContext(patch.object(sys.modules["live"], "verb_and_wait", wipe))
        c = types.SimpleNamespace(user={"username": "admin", "role": "admin", "tenant": 0}, cookie="k", q={},
                                  body={"node": 3, "version": "15.6-R1", "switch": True})
        got = ic.r_save(c)
        for _ in range(600):
            st = ic.JOBS.state(got["key"])
            if not st["running"]:
                break
            time.sleep(0.05)
        self.assertTrue(st["last"]["ok"], st["last"])
        self.assertEqual(seen, {"own": [3], "other": "its disk is being saved as the image vios-15.6-R1"})
        self.assertEqual(self.ops, [{"op": "set_node", "id": 3, "attrs": {"image": "vios-15.6-R1"}},
                                    {"op": "set_node", "id": 3, "attrs": {"image": "vios-15.6"}}])   # set back
        self.assertIn("keeps vios-15.6", st["last"]["message"])
        self.assertIsNone(ic.held_why(LAB, 3))
        self.assertTrue(os.path.isdir(self.new_image()))                  # the new image stays in the store

    def test_a_bundle_is_saved_under_its_control_family_with_its_own_partner(self):
        import l6d_multivm as mv
        for img in ("vmxvcp-17.1", "vmxvfp-17.1", "vmxvfp-18.2"):
            base_image(f"{self.images}/qemu/{img}/virtioa.qcow2")
        write(f"{self.images}/qemu/vmxvfp-17.1/virtioa.qcow2", "0x17", 0, "64k")
        self.node = {"id": 3, "name": "R1", "type": "qemu", "template": "vmxpair", "image": "vmxvcp-17.1"}
        overlay(f"{self.here_dir}/virtioa.qcow2", f"{self.images}/qemu/vmxvcp-17.1/virtioa.qcow2")
        pre = ic.preflight(self.lab, LAB, 0, 3, self.node)
        self.assertEqual((pre["template"], pre["version"]), ("vmxvcp", "17.1-R1"))   # the popup's fixed part and name
        self.assertEqual(ic.save(self.lab, LAB, 0, 3, self.node, "17.1-R1"), "vmxvcp-17.1-R1")
        vfp = next(p for p in mv.BUNDLES["vmxpair"]["variants"][0]["parts"] if p["name"] == "vfp")
        # the saved image runs with the partner the device ran with, never another release's (18.2). A name of the same
        # release finds that partner as it is (audit 12-08, M74: by release, no longer "the newest"), so it is not copied
        self.assertEqual(mv.partner_image(vfp, "vmxvcp", "vmxvcp-17.1-R1", mv.folders()), "vmxvfp-17.1")
        self.assertFalse(os.path.exists(f"{self.images}/qemu/vmxvfp-17.1-R1"))
        self.assertEqual(ic.partner_copies(self.node, "vmxvcp-mylab"), [("vmxvfp-mylab", "vmxvfp-17.1")])   # a name of no release:
                                                                                                            # its own copy, as before
        self.assertFalse([n for n in os.listdir(f"{self.images}/qemu") if n.endswith(ic.PART)])
        shutil.rmtree(f"{self.images}/qemu/vmxvfp-18.2")                 # one VFP: the new name already finds it
        self.assertEqual(ic.partner_copies(self.node, "vmxvcp-17.1-R2"), [])
        self.assertEqual(ic.partner_copies({**self.node, "template": "vios", "image": "vios-15.6"}, "vios-15.6-R2"), [])
        os.makedirs(f"{self.images}/qemu/vmxvfp-18.2")
        os.makedirs(f"{self.images}/qemu/vmxvfp-17.1-R3")                 # a partner name already taken: refused, nothing made
        with self.assertRaises(core.Fail) as e:
            ic.save(self.lab, LAB, 0, 3, self.node, "17.1-R3")
        self.assertIn("vmxvfp-17.1-R3", e.exception.msg)
        self.assertFalse(os.path.exists(f"{self.images}/qemu/vmxvcp-17.1-R3"))

    def test_a_shrinks_copy_left_by_a_stop_is_swept_at_start(self):
        part = f"{self.images}/qemu/vios-15.6/virtioa.qcow2.shrink.part"
        with open(part, "wb") as f:
            f.write(b"x")
        ic.sweep()
        self.assertFalse(os.path.exists(part))
        self.assertTrue(os.path.exists(self.base))

    def test_a_held_device_does_not_start_reload_or_wipe_the_others_do(self):
        with ic.hold(LAB, 3, "its disk is being saved as the image vios-x"):
            self.assertEqual(ic.refuse_held(self.lab, LAB, [2, 3, 4], "start", "admin"), [2, 4])
            self.assertEqual(self.states[0]["reason"], "not started: its disk is being saved as the image vios-x")
            with self.assertRaises(core.Fail) as e:
                ic.refuse_held(self.lab, LAB, [3], "wipe", "admin")
            self.assertEqual(e.exception.code, 409)
            with self.assertRaises(core.Fail):                                     # one work at a time on a device
                with ic.hold(LAB, 3, "edit"):
                    pass
        self.assertEqual(ic.refuse_held(self.lab, LAB, [3], "start", "admin"), [3])


class Member(Fakes):
    """The device's disk is on member sat1: its agent flattens there, over the cluster's own mutual-TLS listener."""
    def setUp(self):
        super().setUp()
        self.member, self.owed = "sat1", set()
        self.master_dir, self.agent_dir = f"{self.d}/master", f"{self.d}/agent"
        os.makedirs(self.agent_dir)
        pki.server_files(self.master_dir)
        shutil.copy(f"{self.master_dir}/ca.pem", f"{self.agent_dir}/ca.pem")
        self.wd = f"{self.d}/agentroot/labs/{LAB}/3"
        self.launcher = types.SimpleNamespace(lock=threading.Lock(), states={}, want={}, root=f"{self.d}/agentroot",
                                              workdir=lambda lab, node: f"{self.d}/agentroot/labs/{lab}/{int(node)}")
        routes = disks.routes(self.launcher, self.launcher.root, "qemu-img")
        self.srv = pairing._serve(self.agent_dir, 0, "127.0.0.1", routes, client_ca=f"{self.agent_dir}/ca.pem")
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        m = types.SimpleNamespace(name="member-hp", dial="", addr="127.0.0.1", caps={"agent_port": self.srv.server_address[1]}, fp=None)
        self.cl = types.SimpleNamespace(CTL=types.SimpleNamespace(store=types.SimpleNamespace(get=lambda mid: m if mid == "sat1" else None),
                                                                 dir=self.master_dir, agent_port=8491,
                                                                 owes_wipe=lambda mid, lab, n: (mid, lab, n) in self.owed), pairing=pairing, pki=pki)
        # the member's cached copy of the image (its own path): the device's disk is an overlay of it there
        self.cached = f"{self.d}/agentroot/images/qemu/vios-15.6/virtioa.qcow2"
        os.makedirs(os.path.dirname(self.cached))
        shutil.copy(self.base, self.cached)
        overlay(f"{self.wd}/virtioa.qcow2", self.cached)

    def test_the_members_disk_is_flattened_there_and_brought_in_with_its_sha256(self):
        pre = ic.preflight(self.lab, LAB, 0, 3, self.node)
        self.assertEqual((pre["where"], pre["disks"]["virtioa.qcow2"]["overlay"], pre["disks"]["virtiob.qcow2"]["overlay"]), ("member-hp", True, False))
        j = {}
        self.assertEqual(ic.save(self.lab, LAB, 0, 3, self.node, "15.6-R1", j), "vios-15.6-R1")
        new = self.new_image()
        self.assertTrue(same(f"{self.wd}/virtioa.qcow2", f"{new}/virtioa.qcow2"))
        self.assertIsNone(backing(f"{new}/virtioa.qcow2"))
        self.assertEqual(sorted(os.listdir(new)), ["virtioa.qcow2", "virtiob.qcow2"])
        self.assertEqual(os.listdir(f"{self.launcher.root}/l6e"), [])               # the member's job folder dropped

    def test_a_job_the_master_forgot_goes_at_the_next_call_without_a_restart(self):
        old = f"{self.launcher.root}/l6e/deadbeef00"
        os.makedirs(old)
        os.utime(old, (time.time() - 2 * 86400,) * 2)
        ic.Agent("sat1", self.cl).call("/l6e/info", {"lab": LAB, "node": 3, "files": ["virtioa.qcow2"]})
        self.assertFalse(os.path.exists(old))

    def test_a_device_running_there_is_refused_by_its_agent(self):
        self.launcher.states[(LAB, 3)] = {"state": "running"}
        with self.assertRaises(core.Fail) as e:
            ic.preflight(self.lab, LAB, 0, 3, self.node)
        self.assertIn("starting or running on member-hp", e.exception.msg)
        with self.assertRaises(core.Fail) as e:                                    # asked directly: the agent says no itself
            ic.Agent("sat1", self.cl).flatten(LAB, 3, ["virtioa.qcow2"], "ab12cd34ef")
        self.assertIn("stop it first", e.exception.msg)

    def test_a_transfer_that_does_not_match_its_sha256_keeps_nothing(self):
        ag = ic.Agent("sat1", self.cl)
        got = ag.flatten(LAB, 3, ["virtioa.qcow2"], "ab12cd34ef")[0]
        dst = f"{self.d}/in/virtioa.qcow2"
        os.makedirs(os.path.dirname(dst))
        with self.assertRaises(core.Fail) as e:
            ag.fetch("ab12cd34ef", "virtioa.qcow2", dst, "0" * 64, got["size"])
        self.assertIn("did not arrive whole", e.exception.msg)
        self.assertEqual(os.listdir(os.path.dirname(dst)), [])
        self.assertEqual(ag.fetch("ab12cd34ef", "virtioa.qcow2", dst, got["sha256"], got["size"]), got["sha256"])
        ag.drop("ab12cd34ef")
        self.assertFalse(os.path.exists(f"{self.launcher.root}/l6e/ab12cd34ef"))

    def test_only_the_master_and_an_older_agent_is_named(self):
        sess = pairing.Session("127.0.0.1", self.srv.server_address[1], 5)        # no client certificate: refused at TLS
        try:
            with self.assertRaises(Exception):
                sess.call("/l6e/info", {"lab": LAB, "node": 3, "files": []})
        finally:
            sess.close()
        ag = ic.Agent("sat1", self.cl)
        with patch.object(ag, "_open", lambda timeout=5: types.SimpleNamespace(call=lambda p, b: (404, {"error": "unknown"}), close=lambda: None)):
            with self.assertRaises(core.Fail) as e:
                ag.call("/l6e/info", {})
        self.assertIn("older than image saving", e.exception.msg)

    @unittest.skipUnless(shutil.which("guestfish"), "libguestfs is not installed on this machine")
    def test_a_members_device_disk_is_edited_there(self):
        root = f"{self.d}/root"
        os.makedirs(f"{root}/etc")
        raw = f"{self.d}/fs.raw"
        sh("truncate", "-s", "32M", raw)
        sh("mkfs.ext4", "-q", "-d", root, raw)
        os.remove(f"{self.wd}/virtioa.qcow2")
        sh("qemu-img", "convert", "-O", "qcow2", raw, self.cached)
        sh("qemu-img", "create", "-q", "-f", "qcow2", "-b", self.cached, "-F", "qcow2", f"{self.wd}/virtioa.qcow2")
        c = types.SimpleNamespace(user={"username": "u", "role": "editor", "tenant": 0}, cookie="", q={},
                                  body={"node": 3, "disk": "virtioa.qcow2", "op": "write", "fs": "/dev/sda", "path": "/etc/hostname",
                                        "data": base64.b64encode(b"r1\n").decode()})
        self.owed.add(("sat1", LAB, 3))                          # the deleted lab's disk: what is written there goes at the next start
        with self.assertRaises(core.Fail) as e:
            ic.r_edit(c)
        self.assertIn("start the device once", e.exception.msg)
        self.owed.clear()
        self.assertEqual(ic.r_edit(c), {"written": "/etc/hostname", "size": 3})
        self.assertEqual(disks.Edit(f"{self.wd}/virtioa.qcow2", "guestfs").read("/dev/sda", "/etc/hostname"), b"r1\n")
        self.assertIsNone(ic.held_why(LAB, 3))


class Images(Fakes):
    def unl(self, image):
        os.makedirs(f"{self.d}/labs/Users", exist_ok=True)
        with open(f"{self.d}/labs/Users/a.unl", "w") as f:
            f.write(f'<lab id="{LAB}"><topology><nodes><node id="1" type="qemu" image="{image}"/></nodes></topology></lab>')

    def test_shrink_of_an_image_and_its_refusals(self):
        img = f"{self.images}/qemu/vios-15.6/virtioa.qcow2"
        with patch.object(core, "running_rows", lambda strict=False: []):
            msg = ic.shrink_image("vios-15.6", False)
            self.assertIn("vios-15.6:", msg)
            self.unl("vios-15.6")
            with self.assertRaises(core.Fail) as e:
                ic.shrink_image("vios-15.6", True)
            self.assertIn("lossless", e.exception.msg)
            v = ic.image_view("vios-15.6")
            self.assertEqual((v["used_by"], v["edit_writes"], v["deep"], [x["file"] for x in v["disks"]]),
                             (1, False, False, ["virtioa.qcow2", "virtiob.qcow2"]))
            os.makedirs(f"{self.legacy}/qemu/asav-9")
            with self.assertRaises(core.Fail) as e:
                ic.shrink_image("asav-9", False)
            self.assertIn("only reads", e.exception.msg)
        with patch.object(core, "running_rows", lambda strict=False: [{"lab_id": LAB, "node": 1}]), \
                patch.object(core, "lab_paths", lambda ids: {LAB: "/Users/a.yaml"}), \
                patch.object(core, "lab_nodes", lambda p: {"1": {"image": "vios-15.6"}}):
            with self.assertRaises(core.Fail) as e:
                ic.shrink_image("vios-15.6", False)
            self.assertIn("running device", e.exception.msg)
        self.assertTrue(os.path.isfile(img))

    def test_an_image_a_lab_uses_is_read_but_never_written(self):
        self.unl("vios-15.6")
        user = {"username": "admin", "role": "admin", "tenant": 0}
        c = types.SimpleNamespace(user=user, cookie="", q={}, body={"image": "vios-15.6", "disk": "virtioa.qcow2", "op": "write", "fs": "/dev/sda",
                                                                    "path": "/x", "data": ""})
        with self.assertRaises(core.Fail) as e:
            ic.r_edit(c)
        self.assertIn("1 device(s) in labs use this image", e.exception.msg)
        c.body.update(op="filesystems")
        seen = []

        class Ed:
            def __init__(self, disk):
                seen.append(disk)
                self.method = "guestfs"

            def filesystems(self):
                return []
        self.assertEqual(ic.do_edit(c, Ed), {"method": "guestfs", "filesystems": []})
        self.assertEqual(seen, [self.base])
        c.body.update(disk="../vios-15.6/virtioa.qcow2")
        with self.assertRaises(core.Fail):
            ic.r_edit(c)
        self.assertEqual(ic.labs_using("vios-15.6"), [(f"{self.d}/labs/Users/a.unl", 1)])
        # audit 12-08, M21: a node written without an id (any lab on the server, the Trash included) raised, and every image
        # tool answered an error 500. It still uses its image: counted, as node 0
        os.makedirs(f"{self.d}/labs/Trash", exist_ok=True)
        with open(f"{self.d}/labs/Trash/odd.unl", "w") as f:
            f.write('<lab name="odd" id="x"><topology><nodes><node type="qemu" image="vios-15.6" name="R1"/></nodes></topology></lab>')
        self.assertEqual(sorted(ic.labs_using("vios-15.6")), [(f"{self.d}/labs/Trash/odd.unl", 0), (f"{self.d}/labs/Users/a.unl", 1)])
        # Codex part 3, D20: a lab that cannot be read is said, never counted as "not using it"
        with open(f"{self.d}/labs/Trash/broken.unl", "w") as f:
            f.write("<lab name=")
        unread = []
        ic.labs_using("vios-15.6", unread=unread)
        self.assertEqual(unread, [f"{self.d}/labs/Trash/broken.unl"])
        if os.geteuid() != 0:                              # a folder it cannot read is said too (final review 12-09, C14)
            os.makedirs(f"{self.d}/labs/Users/locked")
            os.chmod(f"{self.d}/labs/Users/locked", 0)
            try:
                unread = []
                ic.labs_using("vios-15.6", unread=unread)
                self.assertIn(f"{self.d}/labs/Users/locked", unread)
            finally:
                os.chmod(f"{self.d}/labs/Users/locked", 0o755)



class StagingIsMarked(unittest.TestCase):
    def test_only_a_folder_the_save_made_is_ever_swept(self):
        """Codex part 3, D18: every image folder whose name ended in .l6e-part was deleted at each start of the service,
        and such a name was a legal image name: an uploaded image of that name lost its disks."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        base = os.path.join(d, "qemu")
        users = os.path.join(base, "linux-lab" + ic.PART)
        os.makedirs(users)
        open(os.path.join(users, "virtioa.qcow2"), "w").close()
        ours = os.path.join(base, "linux-new" + ic.PART)
        ic._stage(ours)
        with unittest.mock.patch.object(ic.log, "warning"):
            ic.sweep(d)
        self.assertTrue(os.path.isfile(os.path.join(users, "virtioa.qcow2")))   # not ours: left as it is
        self.assertFalse(os.path.exists(ours))
        ic._stage(ours)
        ic._publish(ours, os.path.join(base, "linux-new"))
        self.assertEqual(os.listdir(os.path.join(base, "linux-new")), [])       # the mark never reaches the image
        import store
        for bad in ("x.l6e-part", "x.part"):
            with self.assertRaises(store.Fail):         # store's own: test_store_import may have loaded it on a stand-in core
                store.validate_upload_name(bad)



class KernelMountIsAdminOnly(unittest.TestCase):
    def test_without_libguestfs_only_an_administrator_opens_a_disk(self):
        """Second pass 12-08, P-26: on a machine without libguestfs the disk is mounted in the machine's own kernel, as
        root; any editor could ask it."""
        ed = types.SimpleNamespace(method="nbd", filesystems=lambda: [{"fs": "/dev/nbd0p1", "type": "ext4"}])
        with self.assertRaises(disks.Refused) as e:
            disks.do_edit(ed, {"op": "filesystems"})
        self.assertEqual(e.exception.code, 403)
        self.assertEqual(disks.do_edit(ed, {"op": "filesystems", "kernel_ok": True})["method"], "nbd")
        safe = types.SimpleNamespace(method="guestfs", filesystems=lambda: [])
        self.assertEqual(disks.do_edit(safe, {"op": "filesystems"})["method"], "guestfs")   # its own small VM: anyone who may edit


class NewFileIsNew(unittest.TestCase):
    def test_a_new_file_never_takes_the_place_of_one_that_is_there(self):
        """Codex part 3, C10: "New file" named after a guest's config emptied it."""
        written = []
        ed = types.SimpleNamespace(ls=lambda fs, folder: [{"name": "hostname", "kind": "file", "size": 3}],
                                   write=lambda fs, path, data: written.append(path) or {"written": path, "size": len(data)})
        with self.assertRaises(disks.Refused) as e:
            disks.do_edit(ed, {"op": "write", "fs": "/dev/sda", "path": "/etc/hostname", "data": "", "new": True})
        self.assertEqual((e.exception.code, written), (409, []))
        with self.assertRaises(disks.Refused):                       # a FAT or NTFS disk folds case (helper, part 3)
            disks.do_edit(ed, {"op": "write", "fs": "/dev/sda", "path": "/etc/HOSTNAME", "data": "", "new": True})
        self.assertEqual(disks.do_edit(ed, {"op": "write", "fs": "/dev/sda", "path": "/etc/new.conf", "data": "", "new": True})["written"],
                         "/etc/new.conf")
        disks.do_edit(ed, {"op": "write", "fs": "/dev/sda", "path": "/etc/hostname", "data": "eA=="})   # Save of an open file: as before
        self.assertEqual(written, ["/etc/new.conf", "/etc/hostname"])


class JobsAreTheAdmins(unittest.TestCase):
    def test_a_job_is_read_by_an_admin_only(self):
        """B2-12: any signed-in account read another lab's save-as-image progress and errors by its key."""
        key = {"key": f"node:{LAB}:3"}
        for role in ("user", "editor"):
            c = types.SimpleNamespace(user={"username": "u", "role": role, "tenant": 0}, cookie="k", q=key, body={})
            with self.assertRaises(ic.Fail, msg=role):
                ic.r_jobs(c)
        ic.r_jobs(types.SimpleNamespace(user={"username": "admin", "role": "admin", "tenant": 0}, cookie="k", q=key, body={}))


if __name__ == "__main__":
    unittest.main()

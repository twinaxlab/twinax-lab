"""Day-0 files on twinax's builder (engine step 7, Task 2; proofs X1, X2): given at a device's first boot only, the way its
type says (a config disk for QEMU, a file and its arguments for IOL, files and environment lines inside a container),
never again once it has its own disk, never to a device that was running before this agent (its folder is not empty),
and what became of them is in the report (one event on the master)."""
import json, os, sys, tempfile, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, HERE)
from test_launcher import Base, Cache, LAB, iol, vios                 # the same fake machine as the launcher's tests
from test_ctr import box
import cfgdisk, ctr, launcher

CLOUD = {"files": [{"name": "user-data", "how": "disk", "path": "user-data", "text": "#cloud-config\nhostname: s\n", "argv": []},
                   {"name": "meta-data", "how": "disk", "path": "meta-data", "text": "instance-id: i\n", "argv": []}],
         "disk": {"label": "cidata", "format": "vfat", "bus": None}}


def day0_of(L, k):
    return next((r.get("day0") for r in L.report() if (r["lab"], r["node"]) == k), None)


class Qemu(Base):
    def test_first_boot_builds_a_read_only_config_disk_and_every_later_start_keeps_that_same_file(self):
        L = self.launcher()
        L.reconcile([vios(day0=CLOUD)])
        argv = self.host.units["twinax-9858adcd-2"]["argv"]
        disk = os.path.join(self.wd(), "day0.img")
        self.assertIn(f"file={disk},if=none,id=twinaxday0,format=raw,readonly=on", argv)
        self.assertEqual(argv[argv.index(f"file={disk},if=none,id=twinaxday0,format=raw,readonly=on") + 2], "virtio-blk-pci,drive=twinaxday0")
        from test_cfgdisk import parse
        self.assertEqual(parse(open(disk, "rb").read())[0], {"user-data": b"#cloud-config\nhostname: s\n", "meta-data": b"instance-id: i\n"})
        self.assertEqual(day0_of(L, (LAB, 2))["result"], "applied")
        self.assertTrue(os.path.exists(os.path.join(self.wd(), launcher.DAY0_DONE)))
        before = open(disk, "rb").read()
        L.reconcile([])                                                        # stopped (even a few seconds into its first boot)
        changed = {**CLOUD, "files": [{**CLOUD["files"][0], "text": "#cloud-config\nhostname: other\n"}, CLOUD["files"][1]]}
        L.reconcile([vios(day0=changed)])                                      # started again: the disk it booted with, as it was
        argv = self.host.units["twinax-9858adcd-2"]["argv"]
        self.assertIn(f"file={disk},if=none,id=twinaxday0,format=raw,readonly=on", argv)    # review 1, item 6: never dropped
        self.assertEqual(open(disk, "rb").read(), before)                     # never rebuilt
        d = day0_of(L, (LAB, 2))
        self.assertEqual(d["result"], "skipped")
        self.assertIn("next first boot", d["reason"])
        self.assertIn("config disk stays attached", d["reason"])

    def test_a_config_disk_on_ide_is_one_qemu_starts_with(self):
        """QEMU refuses a read-only IDE hard disk ("Block node is read-only"): the device never started (12-20)."""
        L = self.launcher()
        L.reconcile([vios(day0={**CLOUD, "disk": {**CLOUD["disk"], "format": "vfat", "bus": "ide"}})])
        argv = self.host.units["twinax-9858adcd-2"]["argv"]
        i = argv.index("ide-hd,drive=twinaxday0")
        self.assertTrue(argv[i - 2].endswith("if=none,id=twinaxday0,format=raw"), argv[i - 2])

    def test_a_moved_qemu_device_fetches_every_synced_disk_before_its_data_is_restored(self):
        """Review 12-02 item 1: data.tar (day0.img) restored before the disk fetch reached the master first and spent the
        disk's seed: the move failed, then booted blank. For QEMU: overlays, then saved data and day-0, then the command."""
        import inspect
        src = inspect.getsource(launcher.Launcher._launch)
        q = src[src.index('if e["type"] == "qemu":\n            q = e["qemu"]'):]
        q = q[:q.index('elif e["type"] == "docker"')]
        self.assertLess(q.index("self._overlay("), q.index("self._seed_data("))
        self.assertLess(q.index("self._seed_data("), q.index("self._day0("))
        self.assertLess(q.index("self._day0("), q.index("qemu_command("))
        head = src[:src.index('if e["type"] == "qemu":\n            q = e["qemu"]')]
        self.assertIn('if e["type"] != "qemu":', head[head.rindex("self._seed_data(") - 200:])

    def test_an_iso_rides_on_an_ide_cdrom(self):
        cmd = launcher.qemu_command(vios(), {"virtioa.qcow2": "/wd/v.qcow2"}, day0_disk=("/wd/day0.img", "iso", None))
        i = cmd.index("-device", cmd.index("file=/wd/day0.img,if=none,id=twinaxday0,format=raw,readonly=on,media=cdrom"))
        self.assertEqual(cmd[i + 1], "ide-cd,drive=twinaxday0")

    def test_the_config_disk_comes_after_every_disk_and_card_and_never_boots(self):
        """Review 1, item 5: the image's disks keep their PCI addresses (the config disk is the very last device), the
        image's first disk is the one to boot, and the FAT boot sector hands over at once (int 18h)."""
        cmd = launcher.qemu_command(vios(), {"virtioa.qcow2": "/wd/v.qcow2"}, day0_disk=("/wd/day0.img", "vfat", None))
        devs = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-device"]
        self.assertEqual(devs[-1], "virtio-blk-pci,drive=twinaxday0")
        self.assertIn("virtio-blk-pci,drive=twinaxd0,iothread=twinaxio,bootindex=0", devs)
        self.assertLess(devs.index("virtio-blk-pci,drive=twinaxd0,iothread=twinaxio,bootindex=0"), len(devs) - 1)
        plain = launcher.qemu_command(vios(), {"virtioa.qcow2": "/wd/v.qcow2"})
        self.assertFalse(any("bootindex" in a for a in plain))                 # without a config disk, nothing changes
        self.assertEqual(cfgdisk.fat_image({"a": b"x"}, "cidata")[0x3E:0x40], b"\xcd\x18")
        self.assertEqual(cfgdisk.fat_image({"a": b"x"}, "cidata")[0:2], b"\xeb\x3c")      # the jump lands on it

    def test_a_live_move_of_a_device_with_its_config_disk_is_refused_with_a_sentence(self):
        import migrate
        L = self.launcher()
        L.reconcile([vios(day0=CLOUD)])
        m = migrate.Migrator(lambda lab, node: L.workdir(lab, node), self.tmp, threaded=False)
        with self.assertRaises(migrate.Aborted) as e:
            m._source(type("J", (), {"e": {"lab": LAB, "node": 2, "disks": []}, "state": ""})(), {"name": "web-1"}, None)
        self.assertIn("live move does not carry it", str(e.exception))

    def test_a_cold_move_carries_the_config_disk_with_the_devices_own_data(self):
        import sync
        self.assertEqual(sync.data_plan({"type": "qemu"}, "/wd"), ("/wd", ["day0.img", ".day0-done", "uefi-vars.fd"]))
        self.assertIn("day0", sync.data_plan({"type": "iol"}, "/wd")[1])
        L = self.launcher()
        L.reconcile([vios(day0=CLOUD)])
        self.assertEqual(sync.data_files(self.wd(), ["day0.img", ".day0-done"]), [".day0-done", "day0.img"])
        moved = os.path.join(self.tmp, "labs", LAB, "5")                       # what the target restores from the master's copy
        os.makedirs(moved)
        for n in (".day0-done", "day0.img"):
            open(os.path.join(moved, n), "wb").write(open(os.path.join(self.wd(), n), "rb").read())
        d0 = L._day0((LAB, 5), vios(node=5, day0=CLOUD, seed=["data.tar"]), moved, False)
        self.assertEqual(d0["disk"][0], os.path.join(moved, "day0.img"))

    def test_a_first_boot_that_cannot_be_recorded_stops_the_device(self):
        """Review 1, item 10: an unrecorded first boot would give the files again over what the device changed."""
        L = self.launcher()
        real = os.replace
        def fail(a, b):
            if str(b).endswith(launcher.DAY0_DONE):
                raise OSError("read-only file system")
            return real(a, b)
        with patch.object(launcher.os, "replace", fail), patch.object(launcher, "_write_text", side_effect=lambda p, t: (_ for _ in ()).throw(OSError("read-only")) if p.endswith(launcher.DAY0_DONE) else None):
            L.reconcile([vios(day0=CLOUD)])
        self.assertEqual(self.states(L)[(LAB, 2)][0], "failed")
        self.assertIn("could not be recorded", self.states(L)[(LAB, 2)][1])
        self.assertIn("twinax-9858adcd-2", self.host.stopped)

    def test_a_pending_first_boot_counts_only_while_the_device_has_nothing_of_its_own(self):
        os.makedirs(os.path.join(self.wd(7), "upper"))
        open(os.path.join(self.wd(7), launcher.DAY0_PENDING), "w").write("{}")
        self.assertTrue(launcher.first_boot(self.wd(7), {}))
        open(os.path.join(self.wd(7), "nvram_00007"), "wb").write(bytes(64))   # IOS's blank NVRAM: nothing saved in it
        self.assertTrue(launcher.first_boot(self.wd(7), {}))
        import iolnvram
        open(os.path.join(self.wd(7), "nvram_00007"), "wb").write(iolnvram.nvram_write("hostname MINE\n", 64))
        self.assertFalse(launcher.first_boot(self.wd(7), {}))
        os.remove(os.path.join(self.wd(7), "nvram_00007"))
        open(os.path.join(self.wd(7), "upper", "etc"), "w").close()
        self.assertFalse(launcher.first_boot(self.wd(7), {}))

    def test_a_device_running_before_this_agent_never_gets_day0_files(self):
        os.makedirs(self.wd())
        open(os.path.join(self.wd(), "virtioa.qcow2"), "w").close()           # its disk from an earlier boot
        L = self.launcher()
        L.reconcile([vios(day0=CLOUD)])
        self.assertFalse(any("twinaxday0" in a for a in self.host.units["twinax-9858adcd-2"]["argv"]))
        self.assertFalse(os.path.exists(os.path.join(self.wd(), "day0.img")))
        self.assertEqual(day0_of(L, (LAB, 2))["result"], "skipped")

    def test_a_wipe_makes_the_next_start_a_first_boot_again(self):
        L = self.launcher()
        L.reconcile([vios(day0=CLOUD)])
        L.reconcile([])
        L.reconcile([], wipe=[{"lab": LAB, "node": 2}])
        self.assertFalse(os.path.exists(self.wd()))
        L.reconcile([vios(day0=CLOUD)])
        self.assertTrue(any("twinaxday0" in a for a in self.host.units["twinax-9858adcd-2"]["argv"]))

    def test_a_move_target_is_never_a_first_boot(self):
        self.assertFalse(launcher.first_boot(self.wd(), vios(incoming=True)))
        self.assertFalse(launcher.first_boot(self.wd(), vios(seed=["virtioa.qcow2"])))
        self.assertTrue(launcher.first_boot(self.wd(), vios()))

    def test_files_that_cannot_be_given_fail_the_start_with_the_reason(self):
        L = self.launcher()
        with patch.object(cfgdisk, "fat_image", side_effect=cfgdisk.DiskError("too big for a config disk")):
            L.reconcile([vios(day0=CLOUD)])
        st, why = self.states(L)[(LAB, 2)]
        self.assertEqual(st, "failed")
        self.assertIn("day-0 files could not be given", why)
        self.assertNotIn("twinax-9858adcd-2", self.host.units)                   # never a start without them
        self.assertEqual(day0_of(L, (LAB, 2))["result"], "failed")
        self.assertTrue(launcher.first_boot(self.wd(), vios(day0=CLOUD)))     # a failed start is still a first boot
        L = self.launcher()                                                    # tried again (the agent's next start of it)
        L.reconcile([vios(day0=CLOUD)])
        self.assertTrue(any("twinaxday0" in a for a in self.host.units["twinax-9858adcd-2"]["argv"]))

    def test_a_config_disk_is_for_qemu_only_and_no_console_typing(self):
        self.assertRaises(launcher.LaunchError, self.launcher()._day0, (LAB, 1), {"type": "vpcs", "day0": CLOUD}, self.wd(1), True)
        con = {"files": [{"name": "c", "how": "console", "path": "c", "text": "x", "argv": []}]}
        self.assertRaises(launcher.LaunchError, self.launcher()._day0, (LAB, 2), vios(day0=con), self.wd(), True)


class Iol(Base):
    def launcher_iol(self):
        from test_launcher import Iol as T
        def call(req):
            if req["op"] == "ping":
                return {"ok": True, "native": True}
            if req["op"] == "list":
                return {"ok": True, "devices": []}
            return {"ok": True}
        return T.launcher_with(self, call)

    def start(self, L, e):
        with patch.object(launcher, "native_console", lambda: "/bin/twinax-console"), patch.object(launcher, "native_iol", lambda: "/bin/twinax-iol"), \
                patch.object(launcher, "runner_wakes", lambda r: False):
            L.reconcile([e])
        return self.host.units[f"twinax-{LAB[:8]}-7"]["argv"]

    def test_the_startup_config_goes_into_its_nvram_never_over_one_it_saved(self):
        # given as `-c`, IOS ran the config but found its NVRAM empty and asked its setup dialog at every start (12-10)
        import iolnvram
        d0 = {"files": [{"name": "startup-config", "how": "file", "path": "startup-config", "text": "hostname SW7\n", "argv": ["-c", "{file}"]}]}
        L = self.launcher_iol()
        argv = self.start(L, {**iol(), "day0": d0})
        cfg = os.path.join(self.wd(7), "day0", "startup-config")               # day0/: carried with its own data on a Move
        nv = os.path.join(self.wd(7), "nvram_00007")
        self.assertEqual(open(cfg).read(), "hostname SW7\n")
        self.assertEqual(iolnvram.nvram_read(open(nv, "rb").read()), "hostname SW7\n")
        self.assertEqual(os.path.getsize(nv), int(iol()["iol"].get("nvram") or 1024) * 1024)
        self.assertEqual(argv[-3:], ["-m", "512", "7"])                       # no `-c`: the device's own words end at its number
        L.reconcile([])
        with open(nv, "wb") as f:                                              # it saved its own (write memory)
            f.write(iolnvram.nvram_write("hostname MINE\n", 64))
        argv = self.start(L, {**iol(), "day0": d0})
        self.assertEqual(argv[-3:], ["-m", "512", "7"])
        self.assertEqual(iolnvram.nvram_read(open(nv, "rb").read()), "hostname MINE\n")

    D0 = {"files": [{"name": "startup-config", "how": "file", "path": "startup-config", "text": "hostname SW7\n", "argv": ["-c", "{file}"]}]}

    def nvrams(self):
        return sorted(n for n in os.listdir(self.wd(7)) if "nvram_" in n)

    def test_an_nvram_that_cannot_be_written_fails_the_start_leaves_nothing_and_the_next_start_gives_it(self):
        # IOL review item 1: a leftover temp named nvram_* was read as a saved NVRAM, and the device booted empty
        import errno, iolnvram
        real = os.replace
        def full(src, dst):
            if os.path.basename(dst).startswith("nvram_"):
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(src, dst)
        L = self.launcher_iol()
        with patch.object(launcher.os, "replace", full):
            with self.assertRaises(KeyError):
                self.start(L, {**iol(), "day0": self.D0})
        st, why = self.states(L)[(LAB, 7)]
        self.assertEqual(st, "failed")
        self.assertIn("could not be put in its NVRAM", why)
        self.assertEqual(self.nvrams(), [])                                    # no temp, no NVRAM
        self.assertTrue(launcher.first_boot(self.wd(7), iol()))
        argv = self.start(self.launcher_iol(), {**iol(), "day0": self.D0})
        self.assertEqual(argv[-3:], ["-m", "512", "7"])                       # no `-c` among the device's own words
        self.assertEqual(iolnvram.nvram_read(open(os.path.join(self.wd(7), "nvram_00007"), "rb").read()), "hostname SW7\n")

    def test_every_write_is_on_disk_before_its_rename(self):
        # IOL review item 2: a new file cut by a power loss is empty, and an empty NVRAM never got its config again
        order = []
        real_sync, real_replace = os.fsync, os.replace
        with patch.object(launcher.os, "fsync", lambda fd: (order.append("fsync"), real_sync(fd))), \
                patch.object(launcher.os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b))):
            launcher._write_text(os.path.join(self.tmp, "f"), b"x")
        self.assertEqual(order[:2], ["fsync", "replace"])                      # (the durable rename syncs again after)
        self.assertEqual(os.listdir(self.tmp).count("f"), 1)

    def test_a_saved_nvram_is_never_written_over_and_dash_c_is_never_passed(self):
        # IOL review item 3: the guard itself, outside a first boot (a start given its arguments again)
        import iolnvram
        os.makedirs(self.wd(7))
        nv, cfg = os.path.join(self.wd(7), "nvram_00007"), os.path.join(self.tmp, "startup-config")
        open(nv, "wb").write(iolnvram.nvram_write("hostname MINE\n", 64))
        open(cfg, "w").write("hostname SW7\n")
        before = open(nv, "rb").read()
        self.assertEqual(launcher.iol_day0(self.wd(7), iol(), ["-x", "-c", cfg], False), ["-x"])
        self.assertEqual(open(nv, "rb").read(), before)

    def test_a_config_larger_than_its_nvram_fails_the_start_with_nothing_written(self):
        e = {**iol(), "day0": {"files": [{**self.D0["files"][0], "text": "x" * 70000}]}}
        e["iol"] = {**e["iol"], "nvram": 64}
        L = self.launcher_iol()
        with self.assertRaises(KeyError):
            self.start(L, e)
        st, why = self.states(L)[(LAB, 7)]
        self.assertEqual(st, "failed")
        self.assertIn("could not be put in its NVRAM", why)
        self.assertEqual(day0_of(L, (LAB, 7))["result"], "failed")             # never "applied" over it
        self.assertEqual(self.nvrams(), [])
        self.assertNotIn(f"twinax-{LAB[:8]}-7", self.host.units)

    def test_a_moved_device_keeps_the_nvram_it_came_with(self):
        import iolnvram
        os.makedirs(self.wd(7))
        nv = os.path.join(self.wd(7), "nvram_00007")
        open(nv, "wb").write(iolnvram.nvram_write("hostname MOVED\n", 1024))
        before = open(nv, "rb").read()
        argv = self.start(self.launcher_iol(), {**iol(), "day0": self.D0, "seed": ["data.tar"]})
        self.assertEqual(argv[-3:], ["-m", "512", "7"])
        self.assertEqual(open(nv, "rb").read(), before)

    def test_a_start_that_fails_after_its_nvram_is_written_is_still_a_first_boot(self):
        # IOL review item 4: it read "booted before", and the lab's edited config was never given
        import iolnvram
        bad = {**iol(), "day0": self.D0}
        bad["iol"] = {**bad["iol"], "links": [{"iface": 0, "local": ["8.8.8.8", 1], "remote": ["127.0.0.1", 2]}]}
        L = self.launcher_iol()
        with self.assertRaises(KeyError):
            self.start(L, bad)
        self.assertEqual(self.states(L)[(LAB, 7)][0], "failed")
        self.assertEqual(self.nvrams(), ["nvram_00007"])                       # written before the serial link was refused
        self.assertTrue(launcher.first_boot(self.wd(7), iol()))
        big = {**iol(), "day0": {"files": [{**self.D0["files"][0], "text": "x" * 2000000}]}}
        with self.assertRaises(KeyError):                                      # recheck 1: a second failed start in between,
            self.start(self.launcher_iol(), big)                               # before the NVRAM is written again
        self.assertTrue(launcher.first_boot(self.wd(7), iol()))
        edited = {"files": [{**self.D0["files"][0], "text": "hostname EDITED\n"}]}
        L = self.launcher_iol()
        self.start(L, {**iol(), "day0": edited})
        self.assertEqual(iolnvram.nvram_read(open(os.path.join(self.wd(7), "nvram_00007"), "rb").read()), "hostname EDITED\n")
        self.assertEqual(day0_of(L, (LAB, 7))["result"], "applied")
        L.reconcile([])                                                        # booted: its NVRAM is its own from now on
        self.assertFalse(launcher.first_boot(self.wd(7), iol()))

    def test_a_blank_nvram_ios_left_gets_the_config_a_compressed_one_is_kept(self):
        # live 12-11: an IOL booted under the old agent (`-c`) kept the blank NVRAM IOS made, and asked its setup dialog at
        # every start since; the new rule "a saved NVRAM wins" kept that blank one too
        import iolnvram, struct
        os.makedirs(os.path.join(self.wd(7), "day0"))
        cfg = os.path.join(self.wd(7), "day0", "startup-config")
        open(cfg, "w").write("hostname SW7\n")
        json.dump({"files": ["startup-config"], "argv": ["-c", "{wd}/day0/startup-config"], "env": [], "needs": ["day0/startup-config"],
                   "booted": True, "put": True}, open(os.path.join(self.wd(7), launcher.DAY0_DONE), "w"))
        nv = os.path.join(self.wd(7), "nvram_00007")
        open(nv, "wb").write(bytes.fromhex("00000001c1f30000") + bytes(256 * 1024 - 8))   # what IOS left (live bytes)
        L = self.launcher_iol()
        argv = self.start(L, {**iol(), "day0": self.D0})
        self.assertEqual(argv[-3:], ["-m", "512", "7"])
        self.assertEqual(iolnvram.nvram_read(open(nv, "rb").read()), "hostname SW7\n")
        self.assertEqual(day0_of(L, (LAB, 7))["result"], "applied")
        L.reconcile([])
        packed = bytearray(iolnvram.nvram_write("x", 64))
        struct.pack_into(">H", packed, 2, 2)                                   # format 2: compressed (`service compress-config`)
        open(nv, "wb").write(bytes(packed))
        self.start(self.launcher_iol(), {**iol(), "day0": self.D0})
        self.assertEqual(open(nv, "rb").read(), bytes(packed))                 # a config IOS saved, unreadable here: never written over

    def test_a_path_outside_its_folder_is_refused(self):
        d0 = {"files": [{"name": "x", "how": "file", "path": "../../etc/passwd", "text": "x", "argv": []}]}
        with self.assertRaises(launcher.LaunchError):
            self.launcher()._day0((LAB, 7), {**iol(), "day0": d0}, self.wd(7), True)


class Container(unittest.TestCase):
    def test_files_go_inside_its_own_layer_and_env_lines_to_its_process_every_start(self):
        tmp, units = tempfile.mkdtemp(), {}
        def run(cmd):
            c = list(cmd)
            if c[0] == "systemd-run":
                units[c[c.index("--unit") + 1]] = c
            if c[:2] == ["systemctl", "show"]:
                return 0, "\n\n".join(f"Id={n}.service\nActiveState=active" for n in units) + "\n"
            if c[:2] == ["systemctl", "stop"]:
                units.pop(c[2].removesuffix(".service"), None)
            if c[0] == "tar":
                os.makedirs(os.path.join(c[c.index("-C") + 1], "etc"), exist_ok=True)
            return 0, ""
        def rec(req):
            return {"ok": True, "native": True} if req["op"] == "ping" else {"ok": True, "devices": []} if req["op"] == "list" else {"ok": True}
        class C:
            def ensure(self, kind, image, files):
                d = os.path.join(tmp, kind, image); os.makedirs(d, exist_ok=True)
                open(os.path.join(d, "rootfs.tar"), "w").write("tar")
                return {"rootfs.tar": os.path.join(d, "rootfs.tar")}
            def progress(self):
                return {}
        L = launcher.Launcher(tmp, C(), run=run, port_free=lambda p: True, port_open=lambda p: True, threaded=False, recorder=rec)
        L.run_tar = run
        L._go = lambda gate, wait_s=0.0: True
        d0 = {"files": [{"name": "frr.conf", "how": "file", "path": "/etc/frr/frr.conf", "text": "hostname C1\n", "argv": []},
                        {"name": "env", "how": "env", "path": "env", "text": "# lab\nMODE=lab\n", "argv": []}]}
        wd = os.path.join(tmp, "labs", LAB, "9")
        with patch.object(launcher, "native_console", lambda: "/bin/twinax-console"), patch.object(ctr, "runtime", lambda *a: ("crun", "/usr/bin/crun")), \
                patch.object(ctr, "mounted", lambda p: False), patch.object(ctr, "leftovers", lambda *a: []):
            L.reconcile([box(day0=d0)])
            self.assertEqual(open(os.path.join(wd, "rootfs", "etc", "frr", "frr.conf")).read(), "hostname C1\n")
            env = json.load(open(os.path.join(wd, "config.json")))["process"]["env"]
            self.assertEqual(env[0], "MODE=lab")                                # the user's line wins over the image's own
            self.assertEqual(day0_of(L, (LAB, 9))["result"], "applied")
            L.reconcile([])
            os.unlink(os.path.join(wd, launcher.DAY0_DONE))                     # a Move: only its layer came (review 1, item 7)
            L.reconcile([box(day0=d0)])
            self.assertIn("MODE=lab", json.load(open(os.path.join(wd, "config.json")))["process"]["env"])   # from the spec
            L.reconcile([])
            os.unlink(os.path.join(wd, "config.json"))
            open(os.path.join(wd, "rootfs", "etc", "frr", "frr.conf"), "w").write("hostname changed in the device\n")
            L.reconcile([box(day0=d0)])
            self.assertIn("MODE=lab", json.load(open(os.path.join(wd, "config.json")))["process"]["env"])   # still its environment
            self.assertEqual(open(os.path.join(wd, "rootfs", "etc", "frr", "frr.conf")).read(), "hostname changed in the device\n")

    def harness(self, fail_start):
        """A launcher on a fake machine whose runtime's start word fails while `fail_start` says so."""
        tmp, units = tempfile.mkdtemp(), {}
        def run(cmd):
            c = list(cmd)
            if c[0] == "systemd-run":
                units[c[c.index("--unit") + 1]] = c
            if c[:2] == ["systemctl", "show"]:
                return 0, "\n\n".join(f"Id={n}.service\nActiveState=active" for n in units) + "\n"
            if c[:2] == ["systemctl", "stop"]:
                units.pop(c[2].removesuffix(".service"), None)
            if c[0] == "tar":
                os.makedirs(os.path.join(c[c.index("-C") + 1], "etc"), exist_ok=True)
            if len(c) > 2 and c[2] == "start" and fail_start():
                return 1, "crun: start: the container's process is gone"
            return 0, ""
        def rec(req):
            return {"ok": True, "native": True} if req["op"] == "ping" else {"ok": True, "devices": []} if req["op"] == "list" else {"ok": True}
        class C:
            def ensure(self, kind, image, files):
                d = os.path.join(tmp, kind, image); os.makedirs(d, exist_ok=True)
                open(os.path.join(d, "rootfs.tar"), "w").write("tar")
                return {"rootfs.tar": os.path.join(d, "rootfs.tar")}
            def progress(self):
                return {}
        L = launcher.Launcher(tmp, C(), run=run, port_free=lambda p: True, port_open=lambda p: True, threaded=False, recorder=rec)
        L.run_tar = run
        L._go = lambda gate, wait_s=0.0: True
        return L, os.path.join(tmp, "labs", LAB, "9")

    D0 = {"files": [{"name": "frr.conf", "how": "file", "path": "/etc/frr/frr.conf", "text": "hostname C1\n", "argv": []}]}

    def patched(self):
        return [patch.object(launcher, "native_console", lambda: "/bin/twinax-console"), patch.object(ctr, "runtime", lambda *a: ("crun", "/usr/bin/crun")),
                patch.object(ctr, "mounted", lambda p: False), patch.object(ctr, "leftovers", lambda *a: [])]

    def test_a_start_that_fails_after_its_files_are_in_never_reads_booted_before(self):
        """Review 2 of the merge, item 4: the start word failed once the files were in its layer; .day0-pending stayed, the
        layer was no longer empty, and the next start said "it booted before" of a device that never booted."""
        failing = [True]
        L, wd = self.harness(lambda: failing[0])
        ps = self.patched()
        for p in ps:
            p.start(); self.addCleanup(p.stop)
        L.reconcile([box(day0=self.D0)])
        self.assertEqual(self.states_of(L)[(LAB, 9)], "failed")
        os.makedirs(os.path.join(wd, "upper", "etc", "frr"), exist_ok=True)          # the overlay's upper holds what was put in
        open(os.path.join(wd, "upper", "etc", "frr", "frr.conf"), "w").write("hostname C1\n")
        self.assertEqual((day0_of(L, (LAB, 9)) or {}).get("reason"), "its files are in; it has not booted yet")
        failing[0] = False
        L.reconcile([])
        L.reconcile([box(day0=self.D0)])
        d = day0_of(L, (LAB, 9))
        self.assertEqual((d["result"], d.get("reason")), ("applied", None))
        self.assertTrue(json.load(open(os.path.join(wd, launcher.DAY0_DONE)))["booted"])
        self.assertFalse(os.path.exists(os.path.join(wd, launcher.DAY0_PENDING)))
        L.reconcile([])
        L.reconcile([box(day0=self.D0)])                                              # a later start: it booted with them
        self.assertEqual(day0_of(L, (LAB, 9))["result"], "skipped")

    def test_a_container_adopted_after_an_agent_restart_boots_with_its_files(self):
        """Review 2 of the merge, item 4: created with its files in, the agent restarted before the start word, and
        _adopt_created started it without recording its first boot."""
        L, wd = self.harness(lambda: False)
        os.makedirs(wd)
        open(os.path.join(wd, launcher.DAY0_DONE), "w").write(json.dumps({"files": ["frr.conf"], "booted": False}))
        seen = iter(["created", "running"])
        with patch.object(ctr, "runtime", lambda *a: ("crun", "/usr/bin/crun")), patch.object(L, "_crun_status", lambda rt, cid: next(seen)), \
                patch.object(L, "_wire", lambda k, e: None):
            self.assertTrue(L._adopt_created((LAB, 9), box(day0=self.D0)))
        self.assertTrue(json.load(open(os.path.join(wd, launcher.DAY0_DONE)))["booted"])
        self.assertEqual(L.day0[(LAB, 9)]["result"], "applied")

    def test_a_start_that_stopped_between_two_files_gives_them_all_again(self):
        """Review 3 of the merge, item 3: the second of two files could not be written; the first was in its layer and the
        next start said "it booted before" with half of them. .day0-done says put: false until the last write."""
        L, wd = self.harness(lambda: False)
        for p in self.patched():
            p.start(); self.addCleanup(p.stop)
        d0 = {"files": [{"name": "frr.conf", "how": "file", "path": "/etc/frr/frr.conf", "text": "hostname C1\n", "argv": []},
                        {"name": "daemons", "how": "file", "path": "/etc/frr/daemons", "text": "ospfd=yes\n", "argv": []}]}
        real = launcher._write_text
        def second_fails(path, text):
            if path.endswith("/etc/frr/daemons"):
                raise OSError("No space left on device")
            return real(path, text)
        with patch.object(launcher, "_write_text", second_fails):
            L.reconcile([box(day0=d0)])
        self.assertEqual(self.states_of(L)[(LAB, 9)], "failed")
        self.assertEqual(json.load(open(os.path.join(wd, launcher.DAY0_DONE)))["put"], False)
        os.makedirs(os.path.join(wd, "upper", "etc", "frr"), exist_ok=True)          # the overlay's upper: the first file only
        open(os.path.join(wd, "upper", "etc", "frr", "frr.conf"), "w").write("hostname C1\n")
        self.assertTrue(launcher.first_boot(wd, box(day0=d0)))
        L.reconcile([])
        L.reconcile([box(day0=d0)])
        self.assertEqual(open(os.path.join(wd, "rootfs", "etc", "frr", "daemons")).read(), "ospfd=yes\n")
        self.assertEqual((day0_of(L, (LAB, 9))["result"], day0_of(L, (LAB, 9)).get("reason")), ("applied", None))
        rec = json.load(open(os.path.join(wd, launcher.DAY0_DONE)))
        self.assertEqual((rec["put"], rec["booted"]), (True, True))

    def test_adopted_while_already_running_records_its_boot_and_a_failed_record_never_stops_it(self):
        L, wd = self.harness(lambda: False)
        os.makedirs(wd)
        open(os.path.join(wd, launcher.DAY0_DONE), "w").write(json.dumps({"files": ["frr.conf"], "booted": False, "put": True}))
        with patch.object(ctr, "runtime", lambda *a: ("crun", "/usr/bin/crun")), patch.object(L, "_crun_status", lambda rt, cid: "running"):
            self.assertTrue(L._adopt_created((LAB, 9), box(day0=self.D0)))
        self.assertTrue(json.load(open(os.path.join(wd, launcher.DAY0_DONE)))["booted"])
        open(os.path.join(wd, launcher.DAY0_DONE), "w").write(json.dumps({"files": ["frr.conf"], "booted": False, "put": True}))
        stops = []
        L.run = lambda cmd: (stops.append(cmd) if cmd[:2] == ["systemctl", "stop"] else None) or (0, "")
        with patch.object(ctr, "runtime", lambda *a: ("crun", "/usr/bin/crun")), patch.object(L, "_crun_status", lambda rt, cid: "running"), \
                patch.object(launcher, "_write_text", side_effect=OSError("read-only file system")):
            self.assertTrue(L._adopt_created((LAB, 9), box(day0=self.D0)))
        self.assertEqual(stops, [])                                                    # logged, never stopped
        self.assertEqual(L.day0[(LAB, 9)]["result"], "applied")

    @staticmethod
    def states_of(L):
        return {(r["lab"], r["node"]): r["state"] for r in L.report()}

    def test_a_link_in_the_images_files_is_never_followed(self):
        tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(tmp, "rootfs"))
        os.symlink("/etc", os.path.join(tmp, "rootfs", "etc"))
        L = launcher.Launcher(tmp, None, run=lambda c: (0, ""), port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        with self.assertRaises(launcher.LaunchError):
            L._day0_put((LAB, 9), tmp, {"put": [("/etc/frr.conf", "x")], "files": ["frr.conf"]})
        self.assertFalse(os.path.exists("/etc/.frr.conf.day0-" + str(os.getpid())))


if __name__ == "__main__":
    unittest.main()

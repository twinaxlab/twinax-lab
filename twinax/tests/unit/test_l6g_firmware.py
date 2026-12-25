"""Brief L6g (5): UEFI firmware and the Windows driver disk for QEMU devices (agent/l6g_firmware), and the master's copy of
the driver disk (l6g_fwstore). Firmware descriptors and files are made in a temp folder: no real firmware is needed."""
import subprocess, json, os, shlex, sys, tempfile, unittest, unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import l6g_firmware as fw
import l6g_fwstore

WIN = "-machine type=pc,accel=kvm -cpu host -vga std -usbdevice tablet -boot order=cd -drive file=/opt/qemu/share/qemu/virtio-win-drivers.img,index=1,if=floppy,readonly"
XRV = "-cpu host -machine type=pc-q35-4.2,accel=kvm -drive if=pflash,format=raw,readonly=on,file=OVMF_CODE.fd -serial mon:stdio -display none"
OSX = '-machine q35,accel=kvm -drive if=pflash,format=raw,readonly,file="OVMF_CODE.fd" -drive if=pflash,format=raw,file="OVMF_VARS-1024x768.fd" -vga qxl'


class Firmware(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.d = self.t.name
        self.addCleanup(self.t.cleanup)
        self.own, self.sys = os.path.join(self.d, "own"), os.path.join(self.d, "sys")
        os.makedirs(self.own)
        os.makedirs(self.sys)

    def desc(self, folder, name, code, tmpl, arch="x86_64", machines=("pc-i440fx-*", "pc-q35-*"), features=()):
        for f in (code, tmpl):
            with open(os.path.join(self.d, f), "wb") as fh:
                fh.write(b"\x00" * 64)
        doc = {"interface-types": ["uefi"], "mapping": {"device": "flash", "executable": {"filename": os.path.join(self.d, code), "format": "raw"},
               "nvram-template": {"filename": os.path.join(self.d, tmpl), "format": "raw"}},
               "targets": [{"architecture": arch, "machines": list(machines)}], "features": list(features)}
        with open(os.path.join(folder, name), "w") as fh:
            json.dump(doc, fh)

    def test_wants_reads_what_a_definition_asks(self):
        self.assertEqual(fw.wants(WIN), {"uefi": False, "secure": False, "drivers": True})
        self.assertEqual(fw.wants(XRV), {"uefi": True, "secure": False, "drivers": False})
        self.assertEqual(fw.wants("-drive if=pflash,file=OVMF_CODE.secboot.fd"), {"uefi": True, "secure": True, "drivers": False})
        self.assertEqual(fw.wants("-machine pc -cpu host"), {"uefi": False, "secure": False, "drivers": False})

    def test_own_firmware_first_then_system_and_plain_before_secure(self):
        self.desc(self.sys, "30-sys.json", "sys-code.fd", "sys-vars.fd")
        self.desc(self.own, "50-own-secure.json", "own-sec.fd", "own-vars.fd", features=("secure-boot", "requires-smm"))
        self.desc(self.own, "60-own.json", "own-code.fd", "own-vars.fd")
        ds = fw.descriptors([self.own, self.sys])
        self.assertEqual(fw.pick("x86_64", "pc-i440fx-10.2", descs=ds)["code"], os.path.join(self.d, "own-code.fd"))
        sec = fw.pick("x86_64", "q35", secure=True, descs=ds)
        self.assertTrue(sec["secure"] and sec["smm"])
        self.assertIsNone(fw.pick("aarch64", "virt", descs=ds, known={}))

    def test_enrolled_keys_are_never_given_to_a_plain_uefi_device(self):
        self.desc(self.sys, "20-enrolled.json", "enr.fd", "enr-vars.fd", features=("enrolled-keys", "secure-boot"))
        self.desc(self.sys, "40-plain.json", "plain.fd", "plain-vars.fd")
        self.assertEqual(fw.pick("x86_64", "pc", descs=fw.descriptors([self.own, self.sys]))["code"], os.path.join(self.d, "plain.fd"))

    def test_broken_or_missing_descriptor_files_are_skipped(self):
        with open(os.path.join(self.sys, "10-broken.json"), "w") as fh:
            fh.write("{not json")
        self.desc(self.sys, "20-gone.json", "x.fd", "y.fd")
        os.unlink(os.path.join(self.d, "x.fd"))
        self.assertEqual(fw.descriptors([self.own, self.sys]), [])

    def test_known_distro_pairs_when_no_descriptor(self):
        got = fw.pick("x86_64", "pc", descs=[], known={"x86_64": [("/a/CODE.fd", "/a/VARS.fd")]}, exists=lambda p: p.startswith("/a/"))
        self.assertEqual((got["code"], got["vars"]), ("/a/CODE.fd", "/a/VARS.fd"))
        self.assertIsNone(fw.pick("x86_64", "pc", secure=True, descs=[], known={"x86_64": [("/a/C", "/a/V")]}, exists=lambda p: True))

    def test_rewrite_gives_a_code_drive_and_the_devices_own_variable_store(self):
        self.desc(self.own, "60-own.json", "own-code.fd", "own-vars.fd")
        f = fw.pick("x86_64", "pc-q35-4.2", descs=fw.descriptors([self.own]))
        wd = os.path.join(self.d, "run")
        os.makedirs(wd)
        toks, extra, notes = fw.rewrite(shlex.split(XRV), "x86_64", wd, f)
        self.assertNotIn("file=OVMF_CODE.fd", " ".join(toks))
        self.assertIn(f"if=pflash,format=raw,unit=0,readonly=on,file={f['code']}", toks)
        # second pass P-17: the device's own store is qcow2 (QEMU refused savevm with a writable raw flash drive)
        self.assertIn(f"if=pflash,format=qcow2,unit=1,file={os.path.join(wd, fw.VARS_NAME)}", toks)
        self.assertTrue(fw.is_qcow2(os.path.join(wd, fw.VARS_NAME)))
        self.assertEqual(fw.vars_size(os.path.join(wd, fw.VARS_NAME)), fw.vars_size(f["vars"]))      # as the firmware sees it
        before = open(os.path.join(wd, fw.VARS_NAME), "rb").read()
        fw.rewrite(shlex.split(XRV), "x86_64", wd, f)
        self.assertEqual(open(os.path.join(wd, fw.VARS_NAME), "rb").read(), before)       # kept across a restart
        self.assertEqual(extra, [])

    def test_a_raw_store_from_before_is_converted_once_with_its_variables(self):
        self.desc(self.own, "60-own.json", "own-code.fd", "own-vars.fd")
        f = fw.pick("x86_64", "pc-q35-4.2", descs=fw.descriptors([self.own]))
        wd = os.path.join(self.d, "run2")
        os.makedirs(wd)
        store = os.path.join(wd, fw.VARS_NAME)
        with open(store, "wb") as fh:                                   # the guest's boot entries, written while it was raw
            fh.write(b"mine" * 16384)
        toks, _, _ = fw.rewrite(shlex.split(XRV), "x86_64", wd, f)
        self.assertTrue(fw.is_qcow2(store))
        back = os.path.join(wd, "back.raw")
        subprocess.run(["qemu-img", "convert", "-f", "qcow2", "-O", "raw", store, back], check=True)
        self.assertEqual(open(back, "rb").read(), b"mine" * 16384)
        def broken(src, dst, fmt):
            raise OSError("no qemu-img here")
        wd3 = os.path.join(self.d, "run3"); os.makedirs(wd3)
        toks, _, _ = fw.rewrite(shlex.split(XRV), "x86_64", wd3, f, convert=broken)     # where it cannot convert: raw, as before
        self.assertIn(f"if=pflash,format=raw,unit=1,file={os.path.join(wd3, fw.VARS_NAME)}", toks)

    def test_two_pflash_drives_of_a_definition_become_one_pair(self):
        self.desc(self.own, "60-own.json", "c.fd", "v.fd")
        toks, _, _ = fw.rewrite(shlex.split(OSX), "x86_64", None, fw.pick("x86_64", "q35", descs=fw.descriptors([self.own])))
        self.assertEqual(sum(1 for t in toks if "if=pflash" in t), 2)
        self.assertTrue(any(t.endswith(",snapshot=on") for t in toks))      # no run folder: the template is never written

    def test_a_pair_with_one_file_here_is_replaced_whole_one_drive_per_unit(self):
        """Codex part 3, D16: the code file was here, the variable store an old machine's path: the code drive was kept and
        the replacement pair added too, and QEMU refused unit 0 twice."""
        self.desc(self.own, "60-own.json", "c.fd", "v.fd")
        here = os.path.join(self.d, "OVMF_CODE.fd")
        open(here, "w").close()
        toks = shlex.split(f"-machine q35 -drive if=pflash,format=raw,unit=0,readonly=on,file={here} "
                           "-drive if=pflash,format=raw,unit=1,file=/opt/old/OVMF_VARS.fd")
        out, _, _ = fw.rewrite(toks, "x86_64", None, fw.pick("x86_64", "q35", descs=fw.descriptors([self.own])))
        flash = [t for t in out if "if=pflash" in t]
        self.assertEqual(len(flash), 2)
        self.assertEqual(sorted(t.split("unit=")[1][0] for t in flash), ["0", "1"])

    def test_secure_firmware_turns_smm_on(self):
        self.desc(self.own, "50-s.json", "s.fd", "sv.fd", features=("secure-boot", "requires-smm"))
        toks, _, _ = fw.rewrite(shlex.split("-machine q35,accel=kvm -drive if=pflash,file=OVMF_CODE.secboot.fd"), "x86_64", None,
                                fw.pick("x86_64", "q35", True, descs=fw.descriptors([self.own])))
        self.assertIn("q35,accel=kvm,smm=on", toks)
        self.assertIn("driver=cfi.pflash01,property=secure,value=on", toks)

    def test_no_firmware_is_a_sentence_not_a_broken_start(self):
        with self.assertRaises(fw.Missing) as e:
            fw.rewrite(shlex.split(XRV), "riscv64", None)
        self.assertIn("no UEFI firmware", str(e.exception))

    def test_a_users_own_firmware_file_is_left_alone(self):
        own = os.path.join(self.d, "OVMF_mine.fd")
        open(own, "w").close()
        toks = shlex.split(f"-machine pc -drive if=pflash,format=raw,file={own}")
        self.assertEqual(fw.rewrite(toks, "x86_64", None)[0], toks)

    def test_driver_floppy_becomes_a_cd_at_the_end_or_a_note(self):
        toks, extra, notes = fw.rewrite(shlex.split(WIN), "x86_64", None, drivers="/c/virtio-win.iso")
        self.assertNotIn("if=floppy", " ".join(toks))
        self.assertEqual(extra, ["-drive", "file=/c/virtio-win.iso,if=none,id=twinaxdrv,media=cdrom,readonly=on,format=raw",
                                 "-device", "ide-cd,drive=twinaxdrv"])
        toks, extra, notes = fw.rewrite(shlex.split(WIN), "x86_64", None, drivers=None)
        self.assertEqual(extra, [])
        self.assertIn("starts without it", notes[0])

    def test_options_asking_for_nothing_are_unchanged(self):
        toks = shlex.split("-machine type=pc,accel=kvm -cpu host -nographic")
        self.assertEqual(fw.rewrite(toks, "x86_64", None), (toks, [], []))

    def test_driver_iso_from_distro_then_the_masters_copy(self):
        self.assertEqual(fw.driver_iso(self.d, paths=("/x/virtio-win.iso",), exists=lambda p: p == "/x/virtio-win.iso"), "/x/virtio-win.iso")
        cached = os.path.join(self.d, "firmware", "virtio-win", "virtio-win.iso")
        self.assertEqual(fw.driver_iso(self.d, paths=(), exists=lambda p: p == cached), cached)
        self.assertIsNone(fw.driver_iso(self.d, paths=(), exists=lambda p: False))

    def test_caps(self):
        self.desc(self.own, "60-own.json", "c.fd", "v.fd")
        c = fw.caps(fw.descriptors([self.own]), iso="")
        self.assertIn("x86_64", c["uefi"])
        self.assertFalse(c["virtio_win"])


def iso(path, size=1 << 20, names=(b"NETKVM", b"VIOSTOR", b"BALLOON")):
    """An ISO 9660 image as genisoimage lays it out: the primary volume descriptor at sector 16, its root directory record
    (extent, length) pointing at sector 18, where `names` are the root's entries."""
    def record(name, lba=0, length=0):
        n = 33 + len(name) + (len(name) + 1) % 2
        return bytes([n, 0]) + lba.to_bytes(4, "little") + lba.to_bytes(4, "big") + length.to_bytes(4, "little") \
            + length.to_bytes(4, "big") + bytes(7) + b"\x02" + bytes(2) + b"\x01\x00\x00\x01" + bytes([len(name)]) + name \
            + bytes((len(name) + 1) % 2)
    with open(path, "wb") as f:
        f.truncate(size)
        f.seek(16 * 2048)
        f.write(b"\x01CD001\x01" + bytes(149) + record(b"\x00", 18, 2048))
        f.seek(18 * 2048)
        f.write(record(b"\x00", 18, 2048) + record(b"\x01", 18, 2048) + b"".join(record(n) for n in names))


class FwStore(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = self.t.name
        self.addCleanup(self.t.cleanup)
        l6g_fwstore._state.update(failed_at=0.0, error="", busy=False)

    def test_families_from_definitions(self):
        defs = {"win": {"type": "qemu", "qemu_options": WIN}, "linux": {"type": "qemu", "qemu_options": "-machine pc"},
                "vpcs": {"type": "vpcs"}}
        self.assertEqual(l6g_fwstore.families(defs, defs.get), ["win"])

    def test_the_shipped_windows_definitions_want_the_driver_disk(self):
        import devdefs
        self.assertIn("win", l6g_fwstore.families(["win", "winserver", "vios"], lambda n: devdefs.get(n, "GenuineIntel")))

    def test_needed_only_when_an_image_of_such_a_family_is_here(self):
        os.makedirs(os.path.join(self.root, "qemu", "linux-ubuntu"))
        self.assertFalse(l6g_fwstore.needed(["win"], self.root, legacy=None))
        os.makedirs(os.path.join(self.root, "qemu", "win-10"))
        self.assertFalse(l6g_fwstore.needed(["win"], self.root, legacy=None))     # empty: a failed download's (G5)
        open(os.path.join(self.root, "qemu", "win-10", "virtioa.qcow2"), "w").close()
        self.assertTrue(l6g_fwstore.needed(["win"], self.root, legacy=None))

    def test_fetch_checks_the_download_and_path_of_serves_it(self):
        src = os.path.join(self.root, "src.iso")
        iso(src, l6g_fwstore.MIN_SIZE + 4096)
        opener = lambda req, timeout: open(src, "rb")
        p = l6g_fwstore.fetch(self.root, url="https://example.invalid/v.iso", opener=opener, say=lambda s: None)
        self.assertTrue(l6g_fwstore.is_iso(p))
        self.assertEqual(l6g_fwstore.path_of("virtio-win", "virtio-win.iso", self.root, distro=())[0], p)
        self.assertEqual(l6g_fwstore.offer(self.root, distro=())["size"], os.path.getsize(src))
        with self.assertRaises(ValueError):
            l6g_fwstore.path_of("virtio-win", "../x", self.root, distro=())

    def test_a_cut_download_is_resumed_and_never_kept_cut(self):
        """Lanes 12-09: a connection cut mid-download ends read() with b"" and no error: the cut file was taken for the
        whole one ("not an ISO image" below 50 MB; past it a cut ISO passed the header check). The size decides now."""
        import io
        src = os.path.join(self.root, "src.iso")
        iso(src, l6g_fwstore.MIN_SIZE + 4096)
        data, cut = open(src, "rb").read(), l6g_fwstore.MIN_SIZE + 1000
        asked = []

        def server(ranges=True, cuts=1):
            def opener(req, timeout):
                at = int((req.get_header("Range") or "bytes=0-")[6:-1])
                asked.append(at)
                r = io.BytesIO(data[at:cut] if len(asked) <= cuts else data[at:])   # the first answers stop short
                r.status, r.headers = (206 if at and ranges else 200), {"Content-Length": str(len(data) - at)}
                return r
            return opener
        p = l6g_fwstore.fetch(self.root, opener=server(), say=lambda s: None)
        self.assertEqual((asked, open(p, "rb").read() == data), ([0, cut], True))
        os.remove(p); os.remove(os.path.join(os.path.dirname(p), "source.json"))
        for kw in ({"ranges": False}, {"cuts": l6g_fwstore.RESUMES + 1}):            # cannot resume / cut every time
            asked.clear()
            with self.assertRaises(OSError):
                l6g_fwstore.fetch(self.root, opener=server(**kw), say=lambda s: None)
            self.assertIsNone(l6g_fwstore.path(self.root, distro=()))
            self.assertEqual(os.listdir(os.path.join(self.root, "firmware", "virtio-win")), [])

    def test_a_download_that_is_not_an_iso_is_never_kept(self):
        src = os.path.join(self.root, "page.html")
        with open(src, "wb") as f:
            f.write(b"<html>" * 20000000)
        with self.assertRaises(ValueError):
            l6g_fwstore.fetch(self.root, opener=lambda req, timeout: open(src, "rb"), say=lambda s: None)
        self.assertIsNone(l6g_fwstore.path(self.root, distro=()))
        self.assertEqual(os.listdir(os.path.join(self.root, "firmware", "virtio-win")), [])

    def test_an_iso_without_the_driver_folders_is_never_the_driver_disk(self):
        """Audit 12-13, BD3-12: any ISO of the right size given the driver disk's name was served to Windows guests."""
        d = os.path.join(self.root, "firmware", "virtio-win")
        os.makedirs(d)
        own = os.path.join(d, "virtio-win.iso")
        for names in ((), (b"BOOT", b"EFI")):
            iso(own, l6g_fwstore.MIN_SIZE + 4096, names)
            self.assertIsNone(l6g_fwstore.path(self.root, distro=()))
            self.assertIsNone(l6g_fwstore.path(self.root, distro=(own,)))
            with self.assertRaisesRegex(ValueError, "not the virtio-win driver disk"):
                l6g_fwstore.fetch(self.root, opener=lambda req, timeout: open(own, "rb"), say=lambda s: None)
        with open(own, "wb") as f:                                       # "CD001" alone, as the old check took it
            f.truncate(l6g_fwstore.MIN_SIZE + 4096)
            f.seek(16 * 2048 + 1)
            f.write(b"CD001")
        self.assertIsNone(l6g_fwstore.path(self.root, distro=()))
        iso(own, l6g_fwstore.MIN_SIZE + 4096)
        self.assertEqual(l6g_fwstore.path(self.root, distro=()), own)

    def test_ensure_fetches_once_and_waits_after_a_failure(self):
        os.makedirs(os.path.join(self.root, "qemu", "win-10"))
        open(os.path.join(self.root, "qemu", "win-10", "virtioa.qcow2"), "w").close()
        calls = []

        def bad(root):
            calls.append(root)
            raise OSError("no network")
        with unittest.mock.patch.object(l6g_fwstore, "DISTRO", ()), unittest.mock.patch.object(l6g_fwstore.imagepaths, "LEGACY", None):
            self.assertFalse(l6g_fwstore.ensure(["win"], self.root, now=lambda: 1e6, do_fetch=bad))
            self.assertFalse(l6g_fwstore.ensure(["win"], self.root, now=lambda: 1e6 + 60, do_fetch=bad))
        self.assertEqual(len(calls), 1)
        self.assertIn("no network", l6g_fwstore.status(self.root)["error"])


if __name__ == "__main__":
    unittest.main()

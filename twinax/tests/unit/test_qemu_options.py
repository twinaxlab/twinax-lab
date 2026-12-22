"""A device family's QEMU options, as the one modern QEMU takes them (launcher.modern_options, caps.resolve_machine).

The families' definitions keep the options their vendors' images were run with years ago; twinax QEMU 10.2.4 has removed or
renamed some. One test per translation, and one that every definition in twinax/devices, translated, uses only what
that QEMU has: its own lists are the fixtures (fixtures/qemu-10.2.4: `-help`, `-machine help`, `-device help`, `-cpu help`,
`-vga help`, taken from server-1's twinax QEMU on 2026-12-05)."""
import glob, tempfile, os, re, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
import caps, launcher  # noqa: E402

FIX = os.path.join(HERE, "fixtures", "qemu-10.2.4")


def fixture(name):
    with open(os.path.join(FIX, name + ".txt")) as f:
        return f.read()


MACHINES = fixture("machines")
RES = lambda n: caps.resolve_machine(n, MACHINES)      # noqa: E731


def modern(text):
    notes = []
    return launcher.sanitize_options(text, notes), notes


class EachTranslation(unittest.TestCase):
    def test_nodefconfig_is_no_user_config_once(self):
        self.assertEqual(modern("-nodefconfig -nodefaults")[0], ["-no-user-config", "-nodefaults"])
        self.assertEqual(modern("-nodefconfig -no-user-config -nodefaults")[0], ["-no-user-config", "-nodefaults"])
        self.assertEqual(modern("-no-user-config -nodefconfig")[0], ["-no-user-config"])

    def test_realtime_mlock_is_overcommit_mem_lock(self):
        self.assertEqual(modern("-realtime mlock=off -cpu host")[0], ["-overcommit", "mem-lock=off", "-cpu", "host"])
        self.assertEqual(modern("-realtime mlock=on")[0], ["-overcommit", "mem-lock=on"])
        self.assertEqual(modern("-realtime -cpu host")[0], [])                 # a value it never had: gone with its option, said

    def test_no_hpet_and_no_acpi_are_machine_properties(self):
        got, notes = modern("-machine type=pc,accel=kvm -no-hpet -no-acpi")
        self.assertEqual(got, ["-machine", "type=pc,accel=kvm", "-machine", "hpet=off", "-machine", "acpi=off"])
        self.assertEqual(notes, ["-no-hpet -> -machine hpet=off", "-no-acpi -> -machine acpi=off"])
        # the machine type is still the first -machine's, and pinned once
        self.assertEqual(launcher.pin_machine(got, RES)[0][:2], ["-machine", "type=pc-i440fx-10.2,accel=kvm"])
        self.assertEqual(launcher.pin_machine(modern("-no-hpet")[0], RES)[0], ["-machine", "type=pc-i440fx-10.2,hpet=off"])

    def test_no_kvm_irqchip_and_localtime(self):
        self.assertEqual(modern("-no-kvm-irqchip")[0], ["-machine", "kernel-irqchip=off"])
        self.assertEqual(modern("-localtime")[0], ["-rtc", "base=localtime"])

    def test_two_dashes_are_one_option(self):
        got = modern("--machine pc-q35-2.4,accel=kvm --nodefaults --serial mon:stdio --nographic")[0]
        self.assertEqual(got, ["-machine", "pc-q35-2.4,accel=kvm", "-nodefaults"])       # and the launcher's own are still taken out
        self.assertEqual(launcher.pin_machine(got, RES), (["-machine", "pc-q35-10.2,accel=kvm", "-nodefaults"], "pc-q35-10.2"))

    def test_the_removed_scsi_disk_device_is_scsi_hd(self):
        self.assertEqual(modern("-device scsi-disk,bus=scsi0.0,drive=d0,bootindex=0 -device scsi-disk -device usb-kbd")[0],
                         ["-device", "scsi-hd,bus=scsi0.0,drive=d0,bootindex=0", "-device", "scsi-hd", "-device", "usb-kbd"])

    def test_a_display_card_this_qemu_is_built_without_is_the_standard_one(self):
        self.assertEqual(modern("-vga qxl")[0], ["-vga", "std"])
        self.assertEqual(modern("-vga virtio -vga std")[0], ["-vga", "virtio", "-vga", "std"])
        self.assertNotIn("qxl", fixture("vga"))

    def test_a_bare_readonly_on_a_drive_says_on(self):
        self.assertEqual(modern("-drive if=pflash,format=raw,readonly,file=OVMF_CODE.fd")[0], ["-drive", "if=pflash,format=raw,readonly=on,file=OVMF_CODE.fd"])
        self.assertEqual(modern("-drive file=x.iso,readonly=on,snapshot")[0], ["-drive", "file=x.iso,readonly=on,snapshot=on"])

    def test_a_word_that_belongs_to_no_option_is_dropped_and_said(self):
        got, notes = modern("-rtc base=utc cpu host -nodefaults")
        self.assertEqual(got, ["-rtc", "base=utc", "-nodefaults"])                 # QEMU would take `cpu` for a disk image and not start
        self.assertEqual(notes, ["dropped 'cpu': it belongs to no option", "dropped 'host': it belongs to no option"])

    def test_an_option_nothing_knows_is_passed_on_and_said(self):
        got, notes = modern("-frobnicate now -cpu host -lonely")
        self.assertEqual(got, ["-frobnicate", "now", "-cpu", "host", "-lonely"])
        self.assertEqual(notes, ["unknown option -frobnicate", "unknown option -lonely"])

    def test_what_needs_no_change_is_untouched(self):
        text = "-machine type=pc,accel=kvm -cpu host,+svm -vga std -usbdevice tablet -boot order=cd -rtc base=utc,driftfix=slew " \
               "-smbios type=1,product=KVM -global kvm-pit.lost_tick_policy=discard -icount 1 -enable-kvm -no-shutdown -usb -nodefaults"
        got, notes = modern(text)
        self.assertEqual((" ".join(got), notes), (text, []))
        self.assertEqual(modern('-smbios type=1,manufacturer="Cisco Systems Inc.",product="KVM"')[0], ["-smbios", "type=1,manufacturer=Cisco Systems Inc.,product=KVM"])

    def test_a_pc_type_this_qemu_no_longer_has_is_its_familys_current_one(self):
        for old, now in (("pc-1.0", "pc-i440fx-10.2"), ("pc-0.14", "pc-i440fx-10.2"), ("pc-i440fx-2.4", "pc-i440fx-10.2"),
                         ("pc-q35-2.4", "pc-q35-10.2"), ("pc-q35-4.2", "pc-q35-10.2"), ("pc", "pc-i440fx-10.2"), ("q35", "pc-q35-10.2"),
                         ("pc-i440fx-5.0", "pc-i440fx-5.0"), ("pc-q35-9.2", "pc-q35-9.2"),      # one it still has: the guest keeps it
                         ("microvm", "microvm"), ("isapc", "isapc"), ("virt", "virt")):         # not a PC family name: never guessed
            self.assertEqual(RES(old), now, old)
        self.assertEqual(caps.resolve_machine("pc-1.0", ""), "pc-1.0")           # no list of this QEMU's machines: nothing is guessed
        self.assertEqual(launcher.pin_machine(["-machine", "type=pc-1.0,accel=kvm"], RES), (["-machine", "type=pc-i440fx-10.2,accel=kvm"], "pc-i440fx-10.2"))

    def test_a_32_bit_pc_family_runs_on_the_x86_64_program_where_there_is_no_i386_one(self):
        have = lambda *names: (lambda p: p if os.path.basename(p) in names else None)
        self.assertEqual(launcher.qemu_arch("i386", have("qemu-system-x86_64")), "x86_64")
        self.assertEqual(launcher.qemu_arch("i386", have("qemu-system-x86_64", "qemu-system-i386")), "i386")
        self.assertEqual(launcher.qemu_arch("i386", have()), "i386")               # neither: the name it asked for, and QEMU's own error
        self.assertEqual(launcher.qemu_arch("aarch64", have("qemu-system-x86_64")), "aarch64")
        # second pass P-40: twinax's own QEMU installed: its x86_64 program, even where the distribution's i386 one is there too
        from unittest.mock import patch as _p
        with _p.object(launcher.twinaxqemu, "current", lambda: "9.2.0"):
            self.assertEqual(launcher.qemu_arch("i386", have("qemu-system-x86_64", "qemu-system-i386")), "x86_64")

        e = {"name": "a", "ram": 64, "cpu": 1, "console_port": 1, "ports": [], "qemu": {"arch": "i386", "options": "", "nic": "e1000", "disks": []}}
        from unittest.mock import patch
        with patch.object(launcher.shutil, "which", have("qemu-system-x86_64")):
            self.assertEqual(os.path.basename(launcher.qemu_command(e, {})[0]), "qemu-system-x86_64")
            # audit 12-13, D1-14: no port and no -nodefaults: QEMU added its own user-mode card, a way onto this host's network
            argv = launcher.qemu_command(e, {})
            self.assertEqual(argv[argv.index("-nic") + 1], "none")


class TheListsAreThisQemus(unittest.TestCase):

    def test_a_family_keeps_its_count_of_serial_ports(self):
        """Second pass P-39: IOS XRv 9000 names four serial ports, XRv 8102 two; every one was taken out and the guest
        booted with the launcher's one console."""
        opts = "-serial mon:stdio -nographic -serial null -serial tcp:0.0.0.0:9,server -serial null"
        self.assertEqual(launcher.further_serials(opts), ["-serial", "null"] * 3)      # never the family's own target
        self.assertEqual(launcher.further_serials("-serial mon:stdio"), [])
        self.assertEqual(launcher.further_serials(""), [])

    def test_the_launchers_option_lists_are_the_help_of_qemu_10_2_4(self):
        names = set()
        for line in fixture("help").splitlines():
            m = re.match(r"(--?[A-Za-z0-9_-]+)(?:/(-[a-z]+))?( or -help)?(\s|$)", line)
            if m:
                names.update(n.replace("--", "-") for n in (m.group(1), m.group(2)) if n)
        names |= {"-help", "-M", "-hdd"}                                         # `-h or -help`, the short -machine, `-hdc/-hdd`
        self.assertEqual(sorted(launcher.QEMU_FLAGS | launcher.QEMU_VALUED), sorted(names))
        self.assertFalse(launcher.QEMU_FLAGS & launcher.QEMU_VALUED)
        gone = set(launcher.REMOVED_FLAGS) | {"-realtime"}
        self.assertFalse(gone & names, "an option translated as removed is in this QEMU's help")
        for words in launcher.REMOVED_FLAGS.values():                            # and what each becomes is an option it has
            self.assertIn(words[0], names)
        self.assertIn("-overcommit", names)
        devices = set(re.findall(r'name "([^"]+)"', fixture("devices")))
        for old, new in launcher.REMOVED_DEVICES.items():
            self.assertNotIn(old, devices)
            self.assertIn(new, devices)


STRAYS = {("timosiom-ng", "amd"), ("vwaas", "amd")}      # definitions with a word that belongs to no option (reported to lane L3): never more


class NothingOfTheHost(unittest.TestCase):
    """Audit 12-13, D1-02 (critical, old and new): a node's stored options reached a root QEMU with only the launcher's own
    options removed; `-incoming exec:`, `-drive file=/dev/sda`, `-virtfs local,path=/` and others passed."""

    def test_what_reaches_the_host_is_refused(self):
        for text in ("-incoming 'exec:touch /tmp/x'", "-drive file=/dev/sda,format=raw", "-virtfs local,path=/,mount_tag=h",
                     "-chardev pipe,id=x,path=/tmp/p", "-qmp tcp:0.0.0.0:4444,server", "-pidfile /etc/x", "-D /etc/x",
                     "-drive file=nbd:10.0.0.1:10809", "-drive file=fat:rw:/", "-drive driver=vvfat,dir=/", "-drive file.filename=/etc/shadow",
                     "-drive file=x.qcow2,format=vvfat", "-cdrom /etc/shadow", "-bios /root/x.fd", "-fda /dev/fd0",
                     "-device vfio-pci,host=01:00.0", "-device usb-host,hostbus=1", "-device loader,file=/etc/shadow",
                     "-smbios file=/etc/shadow", "-fw_cfg name=opt/x,file=/etc/shadow", "-machine pc,dumpdtb=/etc/x",
                     "-netdev tap,id=n,script=/tmp/evil", "-net user,smb=/", "-object memory-backend-file,id=m,mem-path=/dev/mem",
                     "-nodefaults /dev/sda", "-nodefaults nbd:10.0.0.1:1", "/dev/sda", "-set drive.x.file=/dev/sda",
                     "-usbdevice disk:/dev/sda", "--incoming defer", "-bios /proc/self/root/OVMF.fd", "-dump-vmstate /etc/x",
                     "-drive file=/usr/share/OVMF/../../../dev/sda/OVMF.fd",
                     # the driver by `driver=`, as JSON, or as -global's (review of the 12-13 fixes, item 1)
                     "-device qemu-xhci -device driver=usb-host,hostbus=1,hostaddr=2", "-device id=x,driver=vfio-pci,host=01:00.0",
                     '-device {"driver":"usb-host","hostbus":1,"hostaddr":2}', "-global driver=usb-host,property=hostbus,value=1",
                     "-global vfio-pci.x-no-mmap=on",
                     # Duet's round 3 (D1-02), and what QEMU reads as two parts where one was read here: ",,,"
                     "-smbios type=11,path=/etc/shadow", "-smbios type=11,value=a,,,path=/etc/shadow",
                     "-drive if=none,serial=a,,,file=/etc/shadow,format=raw", "-icount shift=auto,rr=record,rrfile=hda.qcow2",
                     "-machine pc,dumpdtb=x", "-drive file=console.log,format=raw", "-fda hda.qcow2", "-bios hda.qcow2",
                     "-device u2f-passthru"):
            with self.assertRaises(launcher.LaunchError, msg=text):
                launcher.sanitize_options(text)

    def test_firmware_driver_disks_and_the_devices_own_files_still_pass(self):
        for text in ("-drive if=pflash,format=raw,readonly,file=OVMF_CODE.fd -bios OVMF.fd -cdrom config.iso",
                     "-drive file=/opt/qemu/share/qemu/virtio-win-drivers.img,index=1,if=floppy,readonly",
                     "-drive if=pflash,format=raw,unit=0,readonly=on,file=/usr/share/edk2/ovmf/OVMF_CODE.fd",
                     "-smbios type=1,product=IPS-4240/4255,version=1.0 -device e1000,mac=aa:bb:cc:00:00:01 -rtc base=2006-06-17T16:01:21",
                     "-machine type=pc,accel=kvm -cpu host,+pcid,hv_spinlocks=0x1fff -usbdevice tablet -device usb-kbd -global kvm-pit.lost_tick_policy=discard"):
            launcher.sanitize_options(text)

    def test_a_link_with_a_firmware_name_is_the_file_it_leads_to(self):
        with tempfile.TemporaryDirectory() as d:
            os.symlink("/etc/passwd", os.path.join(d, "OVMF_VARS.fd"))
            with self.assertRaises(launcher.LaunchError):
                launcher.sanitize_options(f"-drive if=pflash,format=raw,file={d}/OVMF_VARS.fd")

    def test_a_disk_the_options_open_is_what_it_is_and_no_other_file_is_written(self):
        """D-N1: the options opened the device's own overlay with format=raw: the guest wrote its header, and named a host
        file as its backing file for the next start. Asked of the whole line a device starts with."""
        disks = [{"file": "virtioa.qcow2", "if": "options", "index": 0}, {"file": "hda.qcow2", "if": "ide", "index": 0}]
        def settle(text):
            e = {"lab": "0" * 8 + "-0000-0000-0000-" + "0" * 12, "node": 1, "name": "x", "type": "qemu", "ram": 64, "cpu": 1, "console_port": 32769,
                 "ports": [], "qemu": {"arch": "x86_64", "options": text, "nic": "e1000", "disks": disks}}
            line = launcher.qemu_command(e, {d["file"]: "/d/" + d["file"] for d in disks})
            return line[line.index("-drive") + 1]                # the options come first in the line, its own disks after
        for text in ("-drive file=virtioa.qcow2,format=raw,if=ide", "-drive format=vmdk,file=virtioa.qcow2,if=ide",
                     "-drive file=virtioa.qcow2,format=qcow2,format=raw,if=ide", "-drive file=virtioa.qcow2,if=ide"):
            self.assertEqual(launcher._kv(settle(text)).count(("format", "qcow2")), 1, text)
            self.assertEqual([v for k, v in launcher._kv(settle(text)) if k == "format"], ["qcow2"], text)
        self.assertEqual(settle("-drive id=ESP,if=none,format=qcow2,file=virtioa.qcow2"), "id=ESP,if=none,format=qcow2,file=/d/virtioa.qcow2")
        for text in ("-drive file=hda.qcow2,format=raw", "-drive file=other.qcow2", "-drive file=virtioa.qcow2,file=x.iso",
                     "-drive file=stick.qcow2,format=raw,format=qcow2"):
            with self.assertRaises(launcher.LaunchError, msg=text):
                settle(text)
        self.assertEqual(dict(launcher._kv(settle("-drive file=tools.iso,media=cdrom"))), {"file": "tools.iso", "media": "cdrom", "snapshot": "on", "format": "raw"})
        self.assertEqual(dict(launcher._kv(settle("-drive if=none,id=stick,format=raw,file=virtiob.qcow2"))),      # vJunos's config
                         {"if": "none", "id": "stick", "format": "raw", "file": "virtiob.qcow2", "snapshot": "on"})   # stick: read, never written

    def test_a_firmware_store_every_device_shares_is_never_written(self):
        settle = lambda text: launcher.settle_files(launcher.sanitize_options(text), [])[1]
        with tempfile.TemporaryDirectory() as d:
            fw = os.path.join(d, "OVMF_VARS.fd")
            open(fw, "w").close()
            self.assertIn("snapshot=on", settle(f"-drive if=pflash,format=raw,file={fw}"))   # shared by every device here
            self.assertNotIn("snapshot", settle(f"-drive if=pflash,format=raw,readonly,file={fw}"))
            self.assertEqual(dict(launcher._kv(settle(f"-pflash {fw}")))["snapshot"], "on")

    def test_every_definition_shipped_and_every_old_one_passes(self):
        import json
        try:
            import yaml
        except ImportError:
            raise unittest.SkipTest("no YAML reader here")
        seen = []
        def walk(x):
            if isinstance(x, dict):
                for k, v in x.items():
                    if k in ("qemu_options", "options") and isinstance(v, str) and v.strip().startswith("-"):
                        seen.append(v)
                    else:
                        walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)
        for path in glob.glob(os.path.join(ROOT, "devices", "*.yaml")):
            with open(path) as f:
                walk(yaml.safe_load(f))
        for path in glob.glob(os.path.join(ROOT, "devtypes", "*.json")):
            with open(path) as f:
                walk(json.load(f))
        self.assertGreater(len(seen), 150)
        for v in seen:
            launcher.sanitize_options(v)


class EveryDefinition(unittest.TestCase):
    """Every family's options, translated, are options, devices, machine types, CPU models and display cards twinax QEMU has."""
    @classmethod
    def setUpClass(cls):
        try:
            import yaml
        except ImportError:
            raise unittest.SkipTest("no YAML reader here")
        cls.rows = []
        for path in sorted(glob.glob(os.path.join(ROOT, "devices", "*.yaml"))):
            with open(path) as f:
                d = yaml.safe_load(f)
            for which, src in [("defaults", d.get("defaults") or {})] + sorted((d.get("variants") or {}).items()):
                if d.get("kind") == "qemu" or src.get("qemu_options"):
                    cls.rows.append((os.path.basename(path)[:-5], which, {**(d.get("defaults") or {}), **src}))

    def test_there_are_definitions_to_check(self):
        self.assertGreater(len([r for r in self.rows if r[2].get("qemu_options")]), 150)

    def test_no_definition_has_an_option_this_qemu_does_not_know(self):
        known, bad, strays = launcher.QEMU_FLAGS | launcher.QEMU_VALUED, [], set()
        for name, which, src in self.rows:
            toks, notes = modern(src.get("qemu_options") or "")
            bad += [f"{name}/{which}: {n}" for n in notes if n.startswith("unknown")]
            bad += [f"{name}/{which}: {t} is not an option of this QEMU" for t in toks if t.startswith("-") and t not in known
                    and toks[toks.index(t) - 1] not in launcher.QEMU_VALUED]
            if any(n.startswith("dropped") for n in notes):
                strays.add((name, which))
        self.assertEqual(bad, [], "\n".join(bad))
        self.assertLessEqual(strays, STRAYS, "a definition has a word that belongs to no option: correct its qemu_options")

    def test_every_machine_type_device_card_cpu_and_network_card_exists_in_this_qemu(self):
        machines = {l.split()[0] for l in MACHINES.splitlines()[1:] if l.strip()}
        devices = set(re.findall(r'name "([^"]+)"', fixture("devices")))
        cards = {l.split()[0] for l in fixture("vga").splitlines() if l.strip()}
        cpus = fixture("cpus")
        models = set(re.findall(r"^\s{2}(\S+)", cpus.split("Recognized CPUID flags")[0], re.M)) | {"host", "max", "base"}
        flags = set(cpus.split("Recognized CPUID flags:")[1].split())
        bad = []
        for name, which, src in self.rows:
            toks = launcher.pin_machine(modern(src.get("qemu_options") or "")[0], RES)[0]
            for opt, val in zip(toks, toks[1:]):
                if opt == "-machine":
                    t = next((p[5:] if p.startswith("type=") else p for i, p in enumerate(val.split(",")) if p.startswith("type=") or (i == 0 and "=" not in p)), None)
                    if t is not None and (t not in machines or not re.fullmatch(r"pc-(i440fx|q35)-\d+\.\d+", t)):
                        bad.append(f"{name}/{which}: machine type {t}")
                elif opt == "-device" and val.split(",")[0] not in devices:
                    bad.append(f"{name}/{which}: device {val.split(',')[0]}")
                elif opt == "-vga" and val not in cards:
                    bad.append(f"{name}/{which}: display card {val}")
                elif opt == "-cpu":
                    model, *rest = val.split(",")
                    if model not in models:
                        bad.append(f"{name}/{which}: cpu model {model}")
                    for f in rest:
                        f = f.lstrip("+-").replace("_", "-")
                        f = {"sse3": "pni"}.get(f, f)                              # QEMU's own second name for the flag
                        if "=" not in f and not f.startswith("hv-") and f not in flags:
                            bad.append(f"{name}/{which}: cpu flag {f}")
            nic = launcher.NIC_ALIAS.get(src.get("qemu_nic") or "e1000", src.get("qemu_nic") or "e1000")
            if nic not in devices:
                bad.append(f"{name}/{which}: network card {nic}")
            if (src.get("qemu_arch") or "x86_64") not in ("x86_64", "i386"):
                bad.append(f"{name}/{which}: qemu_arch {src.get('qemu_arch')}")
        self.assertEqual(bad, [], "\n".join(bad))


if __name__ == "__main__":
    unittest.main()

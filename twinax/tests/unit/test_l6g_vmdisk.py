"""Brief L6g (6): VirtualBox and VMware disks (vdi, vmdk, ova) to qcow2 (l6g_vmdisk), and the move-in reader's use of it.
Real images are made with qemu-img and qemu-io where installed; the parsers run everywhere."""
import os, shutil, struct, subprocess, sys, tarfile, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import l6g_vmdisk as vm

QEMU = shutil.which("qemu-img") and shutil.which("qemu-io")
OVF = b"""<?xml version="1.0"?>
<Envelope xmlns="http://schemas.dmtf.org/ovf/envelope/1" xmlns:ovf="http://schemas.dmtf.org/ovf/envelope/1"
 xmlns:rasd="http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_ResourceAllocationSettingData">
 <References><File ovf:id="f2" ovf:href="data.vmdk"/><File ovf:id="f1" ovf:href="boot.vmdk"/></References>
 <DiskSection><Disk ovf:diskId="d2" ovf:fileRef="f2"/><Disk ovf:diskId="d1" ovf:fileRef="f1"/></DiskSection>
 <VirtualSystem ovf:id="fw1"><OperatingSystemSection ovf:id="101"><Description>Linux</Description></OperatingSystemSection>
  <VirtualHardwareSection>
   <Item><rasd:ResourceType>3</rasd:ResourceType><rasd:VirtualQuantity>4</rasd:VirtualQuantity></Item>
   <Item><rasd:AllocationUnits>byte * 2^30</rasd:AllocationUnits><rasd:ResourceType>4</rasd:ResourceType><rasd:VirtualQuantity>2</rasd:VirtualQuantity></Item>
   <Item><rasd:ResourceType>10</rasd:ResourceType></Item><Item><rasd:ResourceType>10</rasd:ResourceType></Item>
   <Item><rasd:HostResource>ovf:/disk/d1</rasd:HostResource><rasd:ResourceType>17</rasd:ResourceType></Item>
   <Item><rasd:HostResource>ovf:/disk/d2</rasd:HostResource><rasd:ResourceType>17</rasd:ResourceType></Item>
  </VirtualHardwareSection></VirtualSystem></Envelope>"""

VMX = '''.encoding = "UTF-8"
displayName = "fw1"
numvcpus = "2"
memsize = "4096"
scsi0:1.fileName = "fw1-1.vmdk"
scsi0:0.fileName = "fw1.vmdk"
sata0:0.fileName = "tools.iso"
sata0:0.deviceType = "cdrom-image"
ide1:0.fileName = "old.vmdk"
ide1:0.present = "FALSE"
ethernet0.present = "TRUE"
ethernet1.present = "TRUE"
nvme0:0.fileName = "fast.vmdk"
'''

VBOX = """<?xml version="1.0"?>
<VirtualBox xmlns="http://www.virtualbox.org/" version="1.16-linux">
 <Machine uuid="{aaaa}" name="r1" OSType="Linux_64">
  <MediaRegistry><HardDisks>
   <HardDisk uuid="{base}" location="r1.vdi" format="VDI" type="Normal">
     <HardDisk uuid="{snap}" location="Snapshots/{snap}.vdi" format="VDI"/>
   </HardDisk>
   <HardDisk uuid="{data}" location="/abs/data.vdi" format="VDI" type="Normal"/>
  </HardDisks></MediaRegistry>
  <Hardware><CPU count="2"/><Memory RAMSize="1024"/><Firmware type="EFI"/>
   <Network><Adapter slot="0" enabled="true"/><Adapter slot="1" enabled="false"/></Network></Hardware>
  <StorageControllers>
   <StorageController name="SATA" type="AHCI">
     <AttachedDevice type="HardDisk" port="1" device="0"><Image uuid="{data}"/></AttachedDevice>
     <AttachedDevice type="HardDisk" port="0" device="0"><Image uuid="{snap}"/></AttachedDevice>
     <AttachedDevice type="DVD" port="2" device="0"/>
   </StorageController>
  </StorageControllers>
 </Machine>
</VirtualBox>"""


class Parsers(unittest.TestCase):
    def test_disk_names_follow_the_first(self):
        self.assertEqual(vm.disk_names("hda.qcow2", 3), ["hda.qcow2", "hdb.qcow2", "hdc.qcow2"])
        self.assertEqual(vm.disk_names("virtioa.qcow2", 2), ["virtioa.qcow2", "virtiob.qcow2"])
        with self.assertRaises(vm.Bad):
            vm.disk_names("disk.img", 1)
        with self.assertRaises(vm.Bad):
            vm.disk_names("hdz.qcow2", 2)

    def test_ovf_order_and_machine(self):
        info = vm.ovf_info(OVF)
        self.assertEqual(info["disks"], ["boot.vmdk", "data.vmdk"])           # hardware order, not file order
        self.assertEqual((info["cpus"], info["ram_mb"], info["nics"], info["os"], info["name"]), (4, 2048, 2, "Linux", "fw1"))
        self.assertIn("4 processors, 2048 MB of memory, 2 network cards", vm.describe(info))
        with self.assertRaises(vm.Bad):
            vm.ovf_info(b"<not")

    def test_vmx_disks_in_bus_order_without_cdroms_or_absent_ones(self):
        self.assertEqual(vm.vmx_disks(VMX), ["fw1.vmdk", "fw1-1.vmdk", "fast.vmdk"])
        self.assertEqual(vm.vmx_info(VMX)["nics"], 2)
        self.assertEqual(vm.vmx_info(VMX)["ram_mb"], 4096)

    def test_vbox_disks_with_their_snapshot_chain(self):
        got = vm.vbox_disks(VBOX)
        self.assertEqual(got, [("Snapshots/{snap}.vdi", ["Snapshots/{snap}.vdi", "r1.vdi"]), ("/abs/data.vdi", ["/abs/data.vdi"])])
        info = vm.vbox_info(VBOX)
        self.assertEqual((info["cpus"], info["ram_mb"], info["nics"], info["firmware"]), (2, 1024, 1, "EFI"))

    def test_a_damaged_machine_file_is_said_and_never_hangs(self):
        """Final audit E-21, E-26: a disk listed inside itself never ended; one without a place ended the whole project."""
        attached = '<StorageController><AttachedDevice type="HardDisk"><Image uuid="{1}"/></AttachedDevice></StorageController>'
        for disks in ('<HardDisk uuid="{1}" location="a.vdi"><HardDisk uuid="{1}" location="b.vdi"/></HardDisk>', '<HardDisk uuid="{1}"/>'):
            with self.assertRaises(vm.Bad):
                vm.vbox_disks(f"<VirtualBox><Machine><HardDisks>{disks}</HardDisks>{attached}</Machine></VirtualBox>")

    def test_json_source_carries_its_own_driver(self):
        src = vm.offset_source("/x/a.ova", 1536, 4096, "vmdk")
        self.assertTrue(src.startswith("json:"))
        self.assertNotIn("-f", vm.convert_command(src, "/o.qcow2", "vmdk"))
        self.assertEqual(vm.convert_command("/a.vdi", "/o", "vdi")[3:5], ["-f", "vdi"])


@unittest.skipUnless(QEMU, "qemu-img and qemu-io are not installed")
class RealImages(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.d = self.t.name
        self.addCleanup(self.t.cleanup)

    def run_ok(self, *cmd):
        subprocess.run(cmd, check=True, capture_output=True)

    def same(self, a, b):
        return subprocess.run(["qemu-img", "compare", "-q", a, b]).returncode == 0

    def test_ova_disks_are_converted_in_place_without_unpacking(self):
        for name, pat in (("boot.vmdk", "0x41"), ("data.vmdk", "0x42")):
            p = os.path.join(self.d, name)
            self.run_ok("qemu-img", "create", "-q", "-f", "vmdk", "-o", "subformat=streamOptimized", p, "4M")
            self.run_ok("qemu-io", "-f", "vmdk", "-c", f"write -P {pat} 1M 64k", p)
        with open(os.path.join(self.d, "fw.ovf"), "wb") as f:
            f.write(OVF)
        ova = os.path.join(self.d, "fw.ova")
        with tarfile.open(ova, "w", format=tarfile.USTAR_FORMAT) as tf:
            for n in ("fw.ovf", "boot.vmdk", "data.vmdk"):
                tf.add(os.path.join(self.d, n), n)
        plan, info = vm.ova_plan(ova, "hda.qcow2")
        self.assertEqual([p[2] for p in plan], ["hda.qcow2", "hdb.qcow2"])
        for (src, fmt, dest), orig in zip(plan, ("boot.vmdk", "data.vmdk")):
            out = os.path.join(self.d, dest)
            self.run_ok(*vm.convert_command(src, out, fmt))
            self.assertTrue(self.same(out, os.path.join(self.d, orig)))

    def test_two_disks_of_one_name_in_two_folders_are_two_disks(self):
        """Codex part 3, D15: os/disk.vmdk and data/disk.vmdk were both read from the last member of that name."""
        for folder, pat in (("os", "0x41"), ("data", "0x42")):
            os.makedirs(os.path.join(self.d, "app", folder))
            p = os.path.join(self.d, "app", folder, "disk.vmdk")
            self.run_ok("qemu-img", "create", "-q", "-f", "vmdk", "-o", "subformat=streamOptimized", p, "4M")
            self.run_ok("qemu-io", "-f", "vmdk", "-c", f"write -P {pat} 1M 64k", p)
        with open(os.path.join(self.d, "app", "fw.ovf"), "wb") as f:
            f.write(OVF.replace(b"data.vmdk", b"data/disk.vmdk").replace(b"boot.vmdk", b"os/disk.vmdk"))
        ova = os.path.join(self.d, "fw.ova")
        with tarfile.open(ova, "w", format=tarfile.USTAR_FORMAT) as tf:
            for n in ("fw.ovf", "os/disk.vmdk", "data/disk.vmdk"):
                tf.add(os.path.join(self.d, "app", n), "app/" + n)
        plan, info = vm.ova_plan(ova, "hda.qcow2")
        for (src, fmt, dest), orig in zip(plan, ("os/disk.vmdk", "data/disk.vmdk")):
            out = os.path.join(self.d, dest)
            self.run_ok(*vm.convert_command(src, out, fmt))
            self.assertTrue(self.same(out, os.path.join(self.d, "app", orig)), orig)

    def test_an_ova_naming_a_missing_disk_is_refused(self):
        with open(os.path.join(self.d, "fw.ovf"), "wb") as f:
            f.write(OVF)
        ova = os.path.join(self.d, "fw.ova")
        with tarfile.open(ova, "w") as tf:
            tf.add(os.path.join(self.d, "fw.ovf"), "fw.ovf")
        with self.assertRaises(vm.Bad):
            vm.ova_plan(ova, "hda.qcow2")

    def make_diff(self, base, out, writes):
        """A VirtualBox differencing image of `base`: qemu-img makes a plain VDI of the same layout, its header is made a
        diff naming the base, and only the written blocks are allocated in it."""
        self.run_ok("qemu-img", "create", "-q", "-f", "vdi", out, "8M")
        for off, pat in writes:
            self.run_ok("qemu-io", "-f", "vdi", "-c", f"write -P {pat} {off} 64k", out)
        with open(base, "rb") as f:
            bh = vm.vdi_header(f)
        with open(out, "r+b") as f:
            f.seek(76)
            f.write(struct.pack("<I", vm.VDI_DIFF))
            f.seek(424)
            f.write(bytes.fromhex(bh["uuid"]))

    def test_a_virtualbox_snapshot_chain_is_flattened_to_its_current_state(self):
        base, snap = os.path.join(self.d, "base.vdi"), os.path.join(self.d, "snap.vdi")
        self.run_ok("qemu-img", "create", "-q", "-f", "vdi", base, "8M")
        self.run_ok("qemu-io", "-f", "vdi", "-c", "write -P 0x41 0 2M", "-c", "write -P 0x42 4M 1M", base)
        self.make_diff(base, snap, [("1M", "0x43"), ("6M", "0x44")])
        out = os.path.join(self.d, "hda.qcow2")
        vm.convert_disk([snap, base], out)
        want = os.path.join(self.d, "want.raw")
        self.run_ok("qemu-img", "convert", "-O", "raw", base, want)
        with open(want, "r+b") as f:                                  # what the guest sees: the snapshot's blocks over the base's
            for off, b in ((1 << 20, 0x43), (6 << 20, 0x44)):
                f.seek(off)
                f.write(bytes([b]) * 65536 + b"\0" * ((1 << 20) - 65536))
        self.assertTrue(self.same(out, want))
        self.assertEqual(sorted(os.listdir(self.d)), ["base.vdi", "hda.qcow2", "snap.vdi", "want.raw"])    # no leftovers

    def test_a_chain_that_does_not_link_is_refused(self):
        a, b = os.path.join(self.d, "a.vdi"), os.path.join(self.d, "b.vdi")
        self.run_ok("qemu-img", "create", "-q", "-f", "vdi", a, "8M")
        self.run_ok("qemu-img", "create", "-q", "-f", "vdi", b, "8M")
        with self.assertRaises(vm.Bad):
            vm.flatten_vdi([b, a], os.path.join(self.d, "o.raw"))

    def test_a_base_disk_cut_short_is_refused_never_filled_with_zeros(self):
        """Duet E-208."""
        base, snap = os.path.join(self.d, "base.vdi"), os.path.join(self.d, "snap.vdi")
        self.run_ok("qemu-img", "create", "-q", "-f", "vdi", base, "8M")
        self.run_ok("qemu-io", "-f", "vdi", "-c", "write -P 0x41 0 8M", base)
        self.make_diff(base, snap, [("1M", "0x43")])
        os.truncate(base, os.path.getsize(base) // 2)
        with self.assertRaisesRegex(vm.Bad, "cut short"):
            vm.flatten_vdi([snap, base], os.path.join(self.d, "o.raw"))

    def test_a_plain_disk_converts_through_qemu_img(self):
        src = os.path.join(self.d, "x.vdi")
        self.run_ok("qemu-img", "create", "-q", "-f", "vdi", src, "4M")
        self.run_ok("qemu-io", "-f", "vdi", "-c", "write -P 0x55 0 1M", src)
        out = vm.convert_disk([src], os.path.join(self.d, "virtioa.qcow2"))
        self.assertTrue(self.same(out, src))


if __name__ == "__main__":
    unittest.main()

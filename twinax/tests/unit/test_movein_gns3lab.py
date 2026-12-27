"""A GNS3 project becomes a twinax lab (cutover, 12-10): devices with their own disks on their image's copy, cables, clouds,
drawings; the project is only read; what does not come is named; a run that fails leaves nothing."""
import subprocess, base64, hashlib, json, os, shutil, sys, tempfile, types, unittest
from unittest.mock import patch

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path[:0] = [ROOT, os.path.join(ROOT, "agent")]
import labstore, qcow2, unl
from movein import gns3lab

R, FW, PC, SW, CL, OLD = (f"0000000{i}-aaaa-4bbb-8ccc-00000000000{i}" for i in range(1, 7))
TPL = {"generic": {"type": "qemu", "console": "vnc", "icon": "Server.png"}, "pfsense": {"type": "qemu", "console": "telnet", "qemu_options": "-nographic"},
       "vios": {"type": "qemu", "console": "telnet", "qemu_options": "-serial mon:stdio -cpu host", "qemu_version": "2.4.0"}}


def sums(top):
    return {os.path.relpath(os.path.join(d, f), top): hashlib.sha256(open(os.path.join(d, f), "rb").read()).hexdigest()
            for d, _, fs in os.walk(top) for f in fs}


def node(uid, typ, name, x=0, y=0, **props):
    top = {k: props.pop(k) for k in ("console_type", "symbol") if k in props}
    return {"node_id": uid, "node_type": typ, "name": name, "x": x, "y": y, "properties": props, **top}


def link(a, an, ap, b, bn, bp, **kw):
    return {"nodes": [{"node_id": a, "adapter_number": an, "port_number": ap}, {"node_id": b, "adapter_number": bn, "port_number": bp}], **kw}


class Gns3Lab(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self.free, self.ran, self.say, self.rebased = 100 << 30, [], {}, []
        room = patch.object(gns3lab.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=self.free))
        room.start()
        self.addCleanup(room.stop)
        self.proj, self.pics = os.path.join(self.t, "GNS3/projects/p"), os.path.join(self.t, "GNS3/images/QEMU")
        self.images, self.agent, self.labs = (os.path.join(self.t, d) for d in ("images", "agent", "labs"))
        for d in (self.proj, self.pics, self.labs):
            os.makedirs(d)
        for f in ("router.qcow2", "pfsense.qcow2"):
            with open(os.path.join(self.t, "raw"), "wb") as w:
                w.truncate(1 << 20)
            qcow2.create_overlay(os.path.join(self.pics, f), os.path.join(self.t, "raw"), "raw", 1 << 20)
            self.no_backing(os.path.join(self.pics, f))
        self.disk(R, "router.qcow2")
        self.disk(FW, "pfsense.qcow2")
        os.makedirs(f"{self.proj}/project-files/vpcs/{PC}")
        with open(f"{self.proj}/project-files/vpcs/{PC}/startup.vpc", "w") as f:
            f.write("ip 10.0.0.1/24\n")
        self.topo = {"type": "topology", "name": "d", "topology": {
            "nodes": [node(R, "qemu", "R 1", -300, 10, hda_disk_image="router.qcow2", hda_disk_interface="ide", ram=1024, cpus=2, adapters=4,
                           adapter_type="e1000", mac_address="0c:fd:c3:c5:00:00", options="-cpu host -smbios type=1", console_type="telnet", symbol=":/symbols/router.svg"),
                      node(FW, "qemu", "FW", 0, 10, hda_disk_image="pfsense.qcow2", hda_disk_interface="virtio", ram=2048, cpus=2, adapters=4,
                           adapter_type="virtio-net-pci", mac_address="0c:a1:bc:d1:00:00", options="-cpu host", console_type="vnc"),
                      node(PC, "vpcs", "PC"), node(OLD, "dynamips", "Old"),
                      node(SW, "ethernet_switch", "SW", ports_mapping=[{"port_number": i, "type": "access", "vlan": 1} for i in range(8)]),
                      node(CL, "cloud", "Net", ports_mapping=[{"port_number": 0, "type": "ethernet", "interface": "eth0"}, {"port_number": 1, "type": "tap", "interface": "tap-cloud"},
                                                              {"port_number": 2, "type": "ethernet", "interface": "gone0"}, {"port_number": 3, "type": "ethernet", "interface": "vpn0"}])],
            "links": [link(R, 2, 0, FW, 3, 0), link(FW, 1, 0, SW, 0, 5), link(PC, 0, 0, SW, 0, 7), link(R, 0, 0, CL, 0, 1), link(FW, 0, 0, CL, 0, 2),
                      link(R, 1, 0, OLD, 0, 0), link(R, 3, 0, CL, 0, 3, filters={"delay": [10]})],
            "drawings": [{"x": -50, "y": -80, "z": 2, "rotation": 0, "svg": '<svg width="80" height="20"><text fill="#ff0000" font-size="12.0" font-weight="bold">DMZ &lt;a&gt;\nzone</text></svg>'},
                         {"x": 0, "y": 0, "z": 0, "rotation": 90, "svg": '<svg width="200" height="100"><rect width="200" height="100" fill="#00ff00" fill-opacity="0.5" stroke="#000000" stroke-width="2"/></svg>'},
                         {"x": 0, "y": 0, "svg": '<svg width="9" height="9"><image href="x"/></svg>'}, {"svg": '<!DOCTYPE a [<!ENTITY x "y">]><svg><text>&x;</text></svg>'}]}}
        self.save()

    @staticmethod
    def no_backing(path):                              # a plain image: the header's backing name taken out
        with open(path, "r+b") as f:
            f.seek(8)
            f.write(bytes(12))

    def disk(self, uid, base, name="hda_disk.qcow2"):
        d = f"{self.proj}/project-files/qemu/{uid}"
        os.makedirs(d, exist_ok=True)
        qcow2.create_overlay(os.path.join(d, name), os.path.join(self.pics, base), "qcow2", 1 << 20)
        with open(os.path.join(d, name), "ab") as f:
            f.write(uid.encode())

    def run_tool(self, cmd):
        """qemu-img, by what the import asks of it."""
        self.ran.append(cmd)
        if cmd[1] == "info":
            with open(cmd[-1], "rb") as f:
                head = f.read(4)
            return 0, json.dumps({"format": {b"QFI\xfb": "qcow2", b"KDMV": "vmdk"}.get(head, "raw")})
        if cmd[1] == "rebase":
            self.rebased.append((cmd[cmd.index("-b") + 1], cmd[cmd.index("-F") + 1], cmd[-1]))
        if cmd[1] == "compare":                        # both are whole and in their final place: image and disk
            self.assertTrue(all(os.path.isfile(x) for x in cmd[-2:]) and all(os.path.isfile(b) for b, _, _ in self.rebased), cmd)
        return self.say.get(cmd[1], (0, ""))

    def save(self):
        with open(f"{self.proj}/d.gns3", "w") as f:
            json.dump(self.topo, f)

    def project(self, **kw):
        cards = {"eth0": "card:eth0", "tap-cloud": "tap:tap-cloud", "vpn0": "other"}
        p = gns3lab.Project(self.proj, names=kw.pop("names", {"router.qcow2": "vios"}), template=TPL.get, card=cards.get,
                            ports=lambda a: [f"p{i}" for i in range(a["ethernet"])], run=self.run_tool)
        p.build()
        p.plan(self.images, self.agent)
        return p

    def test_a_damaged_project_file_is_refused_in_a_sentence(self):
        """Audit 12-13, E3-14 (Duet ran them): a project nested beyond reading, a RAM of 400 digits and a drawing's font
        size of 1e308 ended the importer in a traceback whose last line the page showed."""
        with open(f"{self.proj}/d.gns3", "w") as f:
            f.write("[" * 100000 + "]" * 100000)
        with self.assertRaisesRegex(gns3lab.Refused, "not a readable GNS3 project"):
            self.project()
        self.topo["topology"]["nodes"][0]["properties"]["ram"] = 10 ** 400
        self.topo["topology"]["drawings"][0]["svg"] = '<svg width="80" height="20"><text font-size="1e308">big</text></svg>'
        self.save()
        p = self.project()                                       # read: the RAM falls back, the size is bounded
        self.assertTrue(p)

    def bring(self, p, **kw):
        self.rebased = []
        return p.bring(self.images, self.agent, self.labs, **{"say": lambda *_: None, "held": lambda files: {}, **kw})

    def nothing(self):
        top = lambda d: sorted(os.listdir(d)) if os.path.isdir(d) else []
        self.assertEqual((top(self.labs), top(self.agent), top(self.images), top(os.path.join(self.images, "qemu"))), ([], [], ["qemu"], []))

    def test_the_lab_its_disks_and_its_notes(self):
        before = sums(os.path.join(self.t, "GNS3"))
        p = self.project()
        path = self.bring(p)
        self.assertEqual(sums(os.path.join(self.t, "GNS3")), before)                     # the project is only read
        self.assertEqual(path, os.path.join(self.labs, "d.yaml"))
        v = unl.view(labstore.tree(path))
        n = {x["name"]: x for x in v["nodes"].values()}
        self.assertEqual(set(n), {"R_1", "FW", "PC", "SW"})
        r, fw = n["R_1"], n["FW"]
        self.assertEqual((r["template"], r["image"], str(r["ram"]), r["console"]), ("vios", "vios-router", "1024", "telnet"))
        self.assertEqual((fw["template"], fw["image"], fw["console"]), ("pfsense", "pfsense-pfsense", "vnc"))
        raw = {e.get("name"): e for e in p.root.iter("node")}
        self.assertEqual((raw["R_1"].get("firstmac"), raw["R_1"].get("uuid"), raw["R_1"].get("qemu_nic")), ("0c:fd:c3:c5:00:00", R, "e1000"))
        self.assertIn("-vga std", raw["FW"].get("qemu_options"))                         # the project's console is a screen
        self.assertEqual(raw["FW"].get("qemu_options").count("-cpu host"), 1)
        lab = os.path.join(self.agent, p.root.get("id"))
        self.assertTrue(open(os.path.join(lab, raw["R_1"].get("id"), "hda.qcow2"), "rb").read().endswith(R.encode()))
        self.assertTrue(open(os.path.join(lab, raw["FW"].get("id"), "virtioa.qcow2"), "rb").read().endswith(FW.encode()))
        self.assertEqual(open(os.path.join(lab, raw["PC"].get("id"), "startup.vpc")).read(), "ip 10.0.0.1/24\n")
        self.assertEqual(os.listdir(self.agent), [p.root.get("id")])                     # nothing half made beside it
        self.assertIn((os.path.join(self.images, "qemu/vios-router/hda.qcow2"), "qcow2"), [x[:2] for x in self.rebased])
        self.assertEqual(len(self.rebased), 2)
        self.assertEqual(sum(c[1] == "compare" for c in self.ran), 2)                    # each disk proven against its original
        self.assertEqual(os.listdir(self.images), ["qemu"])
        nets = {e.get("id"): e for e in p.root.iter("network")}
        plug = {(e.get("name"), i.get("id")): nets[i.get("network_id")] for e in p.root.iter("node") for i in e.iter("interface")}
        self.assertIs(plug["R_1", "2"], plug["FW", "3"])
        self.assertIs(plug["R_1", "0"], next(e for e in nets.values() if e.get("type") == "tap:tap-cloud"))
        self.assertEqual((plug["FW", "0"].get("type"), plug["FW", "0"].get("visibility")), ("bridge", "1"))     # no such card here
        self.assertIn(("SW", "5"), plug)
        self.assertNotIn(("R_1", "1"), plug)                                             # its other end did not come
        notes = "\n".join(p.notes)
        for said in ("Old: not brought", "gone0, which this machine does not have", "vpn0, which a cloud cannot use", "was not brought: one of its ends was not", "packet filters", "-smbios type=1"):
            self.assertIn(said, notes)
        self.assertEqual(notes.count("a drawing that"), 2)
        texts = [base64.b64decode(e.find("data").text).decode() for e in p.root.iter("textobject")]
        self.assertEqual(len(texts), 2)
        self.assertIn("DMZ &lt;a&gt;<br>zone", texts[0])
        self.assertIn("rotate(90deg)", texts[1])
        self.assertTrue(all(int(e.get("left")) >= 0 and int(e.get("top")) >= 0 for e in p.root.iter("node")))

    def test_a_spice_console_comes_over_as_spice(self):
        """12-14, LF-7: a GNS3 device with a SPICE console became a VNC one (twinax had no spice console then)."""
        self.topo["topology"]["nodes"][1]["console_type"] = "spice+agent"
        self.save()
        p = self.project()
        v = unl.view(labstore.tree(self.bring(p)))
        fw = next(x for x in v["nodes"].values() if x["name"] == "FW")
        self.assertEqual(fw["console"], "spice")
        self.assertIn("-vga std", next(e for e in p.root.iter("node") if e.get("name") == "FW").get("qemu_options"))

    def test_what_stays_in_the_project_is_named(self):
        os.makedirs(f"{self.proj}/snapshots")
        for f in ("README.txt", "snapshots/a.gns3project", f"project-files/qemu/{R}/hdb_disk.qcow2"):
            with open(os.path.join(self.proj, f), "w") as w:
                w.write("x")
        self.assertEqual(self.project().left(), ["README.txt (1 bytes)", f"project-files/qemu/{R}/hdb_disk.qcow2 (1 bytes)", "snapshots/a.gns3project (1 bytes)"])
        self.topo["topology"]["nodes"][0]["properties"]["linked_clone"] = False          # it wrote into the image: its old layer is not its disk
        self.save()
        p = self.project()
        self.assertIn(f"project-files/qemu/{R}/hda_disk.qcow2", "\n".join(p.left()))
        self.assertNotIn(R, "".join(f for _, f, _, _ in p.files))

    def test_files_the_emulators_wrote_are_not_named(self):
        """A33 (12-21): "Stays in the project" listed Dynamips' ilt_* tables and *_stdout.txt beside what a person made."""
        d = f"{self.proj}/project-files/dynamips/{R}"
        os.makedirs(d, exist_ok=True)
        for f in ("ilt_c7200_i1_IO.bin", "c7200_i1_rom", "c7200_i1_lock", "c7200_i1_log.txt", "dynamips_i1_stdout.txt",
                  "c7200-adv.image-256.ghost", "qemu.log", "my-notes.txt"):
            with open(os.path.join(d, f), "w") as w:
                w.write("x")
        with open(os.path.join(self.proj, "session.log"), "w") as w:          # outside project-files: a person's, named
            w.write("x")
        left = "\n".join(self.project().left())
        for f in ("ilt_", "_rom", "_lock", "_log.txt", "_stdout.txt", ".ghost", "qemu.log"):
            self.assertNotIn(f, left)
        self.assertIn(f"project-files/dynamips/{R}/my-notes.txt (1 bytes)", left)
        self.assertIn("session.log (1 bytes)", left)

    def test_the_image_check_needs_no_python_3_11(self):
        """Python 3.10 (supported) has no hashlib.file_digest: the check reads the file itself, any size, same answer."""
        with patch.object(gns3lab, "hashlib", types.SimpleNamespace(md5=hashlib.md5)):      # 3.10's hashlib, for this check
            r = self.topo["topology"]["nodes"][0]["properties"]
            with open(os.path.join(self.pics, "router.qcow2"), "rb") as f:
                r["hda_disk_image_md5sum"] = hashlib.md5(f.read()).hexdigest()
            self.save()
            self.bring(self.project())
        big = os.path.join(self.tmp_big(), "big")
        with open(big, "wb") as f:
            f.write(os.urandom((1 << 20) * 2 + 7))
        with open(big, "rb") as f:
            want = hashlib.md5(f.read()).hexdigest()
        with open(big, "rb") as f:
            self.assertEqual(gns3lab._md5(f).hexdigest(), want)

    def tmp_big(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def test_the_image_is_the_one_the_project_was_made_with(self):
        r = self.topo["topology"]["nodes"][0]["properties"]
        with open(os.path.join(self.pics, "router.qcow2"), "rb") as f:
            r["hda_disk_image_md5sum"] = hashlib.md5(f.read()).hexdigest()
        self.save()
        self.bring(self.project())
        shutil.rmtree(self.images); shutil.rmtree(self.agent); os.remove(self.labs + "/d.yaml")
        r["hda_disk_image_md5sum"] = "0" * 32
        self.save()
        with self.assertRaisesRegex(gns3lab.Refused, "checksum differs"):
            self.bring(self.project())
        self.nothing()
        os.makedirs(self.pics + "/sub")                                                  # same last name, another file
        shutil.copy(self.pics + "/router.qcow2", self.pics + "/sub/router.qcow2")
        r["hda_disk_image"] = "sub/router.qcow2"
        self.save()
        with self.assertRaisesRegex(gns3lab.Refused, "lies on"):
            self.project()

    def test_a_project_folder_from_another_computer_comes(self):
        """Duet E-107: its disks name their image by the old computer's path, and the whole project was refused."""
        disk, node = f"{self.proj}/project-files/qemu/{R}/hda_disk.qcow2", self.topo["topology"]["nodes"][0]["properties"]
        away = lambda p: subprocess.run(["qemu-img", "rebase", "-u", "-f", "qcow2", "-b", p, "-F", "qcow2", disk], check=True, capture_output=True)
        if not shutil.which("qemu-img"):
            self.skipTest("no qemu-img")
        self.disk(R, "router.qcow2")
        away("/home/alice/GNS3/images/QEMU/router.qcow2")
        fmt = patch.object(gns3lab.Project, "format", lambda s, p: "qcow2")
        with fmt:
            self.project()
            node["hda_disk_image_md5sum"] = "0" * 32
            self.save()
            with open(os.path.join(self.pics, "router.qcow2.md5sum"), "w") as f:
                f.write("1" * 32)
            with self.assertRaisesRegex(gns3lab.Refused, "Export portable project"):          # same name, another image
                self.project()
            node.pop("hda_disk_image_md5sum")
            self.save()
            away("/home/alice/GNS3/images/QEMU/other.qcow2")
            with self.assertRaisesRegex(gns3lab.Refused, "Export portable project"):
                self.project()

    def test_a_project_folder_from_another_computer_is_brought_to_its_end(self):
        """The list step took it, and the copy step ended with "Could not open backing file" (Duet's check of E-107)."""
        if not shutil.which("qemu-img"):
            self.skipTest("no qemu-img")
        real = lambda cmd: (lambda p: (p.returncode, p.stdout + p.stderr))(subprocess.run(cmd, capture_output=True, text=True))
        for uid, name in ((R, "router.qcow2"), (FW, "pfsense.qcow2")):
            subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", f"{self.pics}/{name}", "1M"], check=True)
            disk = f"{self.proj}/project-files/qemu/{uid}/hda_disk.qcow2"
            os.remove(disk)
            subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-b", f"{self.pics}/{name}", "-F", "qcow2", disk], check=True)
            subprocess.run(["qemu-io", "-c", "write -q -P 7 64k 64k", disk], check=True, capture_output=True, stdin=subprocess.DEVNULL)
        away = f"{self.proj}/project-files/qemu/{R}/hda_disk.qcow2"
        subprocess.run(["qemu-img", "rebase", "-u", "-f", "qcow2", "-b", "/srv/alice/GNS3/images/QEMU/router.qcow2", "-F", "qcow2", away], check=True)
        kept = sums(self.proj)
        with patch.object(gns3lab, "tool", real):
            p = self.project()
            p.run = real
            self.assertIn("holds no checksum of router.qcow2", "\n".join(p.notes))         # taken by its name only: said
            self.assertNotIn("pfsense.qcow2:", "\n".join(p.notes))
            self.assertTrue(os.path.isfile(self.bring(p)))
            self.assertEqual(sums(self.proj), kept)
            made = next(os.path.join(d, f) for d, _, fs in os.walk(self.agent) for f in fs if f == "hda.qcow2")
            with open(made, "r+b") as f:                                   # and a copy that is not the same is still seen
                pass
            src = next(x for x in p.files if x[3] and x[0].host(x[1]) == away)
            self.assertEqual(real(["qemu-img", "compare", "-q", p.original(src[0], src[1], src[3]), made])[0], 0)
            subprocess.run(["qemu-io", "-c", "write -q -P 9 64k 64k", made], check=True, capture_output=True, stdin=subprocess.DEVNULL)
            self.assertEqual(real(["qemu-img", "compare", "-q", p.original(src[0], src[1], src[3]), made])[0], 1)

    def test_an_image_of_another_format_is_never_read_as_a_plain_disk(self):
        os.remove(f"{self.proj}/project-files/qemu/{R}/hda_disk.qcow2")
        with open(self.pics + "/router.qcow2", "wb") as f:
            f.write(b"KDMV" + bytes(5000))
        p = self.project()
        self.assertIn("is a vmdk format", "\n".join(p.notes))
        self.assertNotIn("R_1", [e.get("name") for e in p.root.iter("node")])

    def test_a_disk_that_changes_meanwhile_or_is_not_the_same_is_refused(self):
        def touch(text):
            if text.startswith("compare"):
                with open(f"{self.proj}/project-files/qemu/{R}/hda_disk.qcow2", "ab") as f:
                    f.write(b"!")
        with self.assertRaisesRegex(gns3lab.Refused, "changed while"):
            self.bring(self.project(), say=touch)
        self.nothing()
        self.say = {"compare": (1, "Content mismatch")}
        with self.assertRaisesRegex(gns3lab.Refused, "not proven the same"):
            self.bring(self.project())
        self.nothing()

    def test_an_image_folder_that_appears_meanwhile_is_not_touched(self):
        other = os.path.join(self.images, "qemu/vios-router")
        def appear(text):
            if text.startswith("copy") and not os.path.isdir(other):
                os.makedirs(other)
                with open(other + "/hda.qcow2", "w") as f:
                    f.write("uploaded")
        with self.assertRaises(FileExistsError):
            self.bring(self.project(), say=appear)
        with open(other + "/hda.qcow2") as f:
            self.assertEqual(f.read(), "uploaded")
        self.assertEqual((os.listdir(self.agent), os.listdir(self.labs), os.listdir(self.images + "/qemu")), ([], [], ["vios-router"]))

    def test_the_folder_is_kept_fresh_until_the_server_has_listed_the_lab(self):
        up, slept = iter([False] * 3 + [True] * 20), []
        os.makedirs(self.agent)
        os.utime(self.agent, (1, 1))
        self.assertTrue(gns3lab.settle(self.agent, lambda: next(up), slept.append))
        self.assertGreaterEqual(sum(slept[3:]), 30)
        self.assertGreater(os.stat(self.agent).st_mtime, 1000)
        self.assertFalse(gns3lab.settle(self.agent, lambda: False, slept.append, tries=3))
        self.assertFalse(gns3lab.settle(self.agent + "/gone", lambda: True, slept.append))     # listed, but its disks are gone (recheck 13)

    def test_a_stop_right_after_the_lab_is_there_keeps_it(self):
        import onewriter
        real = onewriter.publish
        def cut(*a):
            real(*a)
            raise gns3lab.Refused("it was stopped")
        with patch("onewriter.publish", cut):
            p = self.project()
            self.assertEqual(self.bring(p), self.labs + "/d.yaml")
        self.assertEqual((os.listdir(self.agent), os.listdir(self.labs)), ([p.root.get("id")], ["d.yaml"]))

    def test_what_a_power_cut_left_goes_at_the_next_run_and_a_copy_is_read_back(self):
        for d in (self.images, self.agent):
            os.makedirs(d + "/.import-old/x")
        os.makedirs(self.agent + "/" + R)
        with patch.object(gns3lab, "_sha", lambda p: "other"), self.assertRaisesRegex(gns3lab.Refused, "read back"):
            self.bring(self.project())
        self.assertEqual((os.listdir(self.agent), os.listdir(self.images)), ([R], ["qemu"]))

    def test_two_devices_of_one_id_are_refused(self):
        self.topo["topology"]["nodes"][1]["node_id"] = R
        self.save()
        with self.assertRaisesRegex(gns3lab.Refused, "damaged"):
            self.project()

    def test_a_second_import_shares_the_image_and_takes_a_new_name(self):
        self.bring(self.project())
        p = self.project()
        self.assertEqual([d for _, _, d, _ in p.files if d.startswith(self.images)], [])
        self.assertEqual(self.bring(p), os.path.join(self.labs, "d-2.yaml"))
        self.assertEqual(len(os.listdir(self.agent)), 2)

    def test_another_image_of_the_same_name_is_never_used_or_changed(self):
        other = os.path.join(self.images, "qemu/vios-router")
        os.makedirs(other)
        with open(other + "/hda.qcow2", "w") as f:
            f.write("someone else's")
        self.bring(self.project())
        self.assertEqual(open(other + "/hda.qcow2").read(), "someone else's")
        self.assertTrue(os.path.isfile(os.path.join(self.images, "qemu/vios-router-2/hda.qcow2")))

    def test_a_failed_run_leaves_nothing(self):
        with self.assertRaisesRegex(gns3lab.Refused, "in use"):
            self.bring(self.project(), held=lambda files: {files[0]: 7})
        self.say = {"rebase": (1, "no")}
        with self.assertRaisesRegex(gns3lab.Refused, "pointed"):
            self.bring(self.project())
        self.say = {}
        self.free = 5 << 30
        with self.assertRaisesRegex(gns3lab.Refused, "not enough free space"):
            self.bring(self.project())
        self.free = 100 << 30
        with patch("onewriter.publish", side_effect=OSError("disk")), self.assertRaises(OSError):      # the very last step
            self.bring(self.project())
        self.nothing()

    def test_a_disk_on_another_image_than_the_project_says_is_refused(self):
        os.remove(f"{self.proj}/project-files/qemu/{R}/hda_disk.qcow2")
        self.disk(R, "pfsense.qcow2")
        with self.assertRaisesRegex(gns3lab.Refused, "lies on"):
            self.project()

    def test_a_disk_or_image_whose_data_is_in_another_file_is_never_handed_to_a_device(self):
        def external(path):                            # incompatible bit 2: the data lives in a file the header names
            with open(path, "r+b") as f:
                f.seek(72)
                f.write((4).to_bytes(8, "big"))
        disk = f"{self.proj}/project-files/qemu/{R}/hda_disk.qcow2"
        external(disk)
        with self.assertRaisesRegex(gns3lab.Refused, "another file"):
            self.project()
        os.remove(disk)
        self.disk(R, "router.qcow2")
        external(os.path.join(self.pics, "router.qcow2"))
        p = self.project()
        self.assertIn("R 1: not brought: its image router.qcow2 keeps its data in another file", "\n".join(p.notes))
        self.assertNotIn("R_1", [a["name"] for a, _, _, _ in p.nodes.values()])

    def test_the_model_set_on_each_network_card_wins(self):
        """Project "d": its servers say virtio and ran e1000, by their per-card setting."""
        fw = self.topo["topology"]["nodes"][1]
        fw["custom_adapters"] = [{"adapter_number": i, "adapter_type": "e1000"} for i in range(4)]
        self.save()
        p = self.project()
        self.assertEqual([e.get("qemu_nic") for e in p.root.iter("node") if e.get("name") == "FW"], ["e1000"])
        self.assertNotIn("network card", "\n".join(p.notes))
        fw["custom_adapters"] = [{"adapter_number": 1, "adapter_type": "rtl8139", "mac_address": "00:11:22:33:44:55"}]
        self.save()
        notes = "\n".join(self.project().notes)
        self.assertIn("several models", notes)
        self.assertIn("a MAC address set on one network card", notes)

    def test_an_unknown_device_name_and_a_folder_that_is_no_project(self):
        with self.assertRaisesRegex(gns3lab.Refused, "no device of that name"):
            self.project(names={"router.qcow2": "nope"})
        with self.assertRaises(gns3lab.Refused):
            gns3lab.Project(self.labs)

    def test_the_agent_leaves_an_import_alone_while_it_is_copied(self):
        import launcher
        self.assertIsNone(launcher.NAME_OK.match(".import-" + R))


if __name__ == "__main__":
    unittest.main()

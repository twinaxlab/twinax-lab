"""Move to twinax from GNS3 (L7, 2026-12-05): projects (.gns3 JSON, revision 9) with their node files (QEMU overlays and
the image each names, IOU NVRAM and VLAN database, Dynamips NVRAM and configs, VPCS scripts, Docker volumes), captures
and snapshots; the images folder, appliances, symbols, templates, the IOU licence, remote computes and the GNS3 VM;
server settings; clouds and NAT nodes with the host cards they use; GNS3 3.x users from its database. Node kinds twinax
has no counterpart for are named with the reason."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from movein import common

FIX = os.path.join(os.path.dirname(__file__), "..", "movein-fixtures", "gns3")
PROJ = "/home/alice/GNS3/projects/lab1"
R1, SW1, R2, PC1, D1 = (f"0000000{i}-aaaa-4bbb-8ccc-00000000000{i}" for i in (1, 2, 3, 4, 5))


def by_path(items):
    return {i.path: i for i in items}


class Gns3(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = common.scan(FIX)

    def test_detected(self):
        self.assertEqual(self.plan.platform, "gns3")

    def test_project_and_its_files(self):
        labs = by_path(self.plan.labs)
        p = labs[f"{PROJ}/lab1.gns3"]
        self.assertEqual(p.kind, "project")
        self.assertEqual((p.info["project_id"], p.info["revision"], p.info["nodes"], p.info["links"], p.info["drawings"]),
                         ("p-1111", 9, 12, 3, 1))
        self.assertEqual(p.info["node_types"]["qemu"], 2)
        self.assertEqual(p.info["variables"], ["LAB"])                 # names only: the values are secrets (L7b)
        self.assertEqual(p.secret["variables"], {"LAB": "1"})
        self.assertEqual(labs[f"{PROJ}/lab1.gns3.backup"].kind, "project-backup")
        self.assertEqual(labs[f"{PROJ}/notes.txt"].kind, "attachment")
        snap = labs[f"{PROJ}/snapshots/before_011220_120000.gns3project"]
        self.assertEqual((snap.kind, snap.info["entries"]), ("snapshot", 2))

    def test_node_disks_and_configs(self):
        d = by_path(self.plan.device_disks)
        ov = d[f"{PROJ}/project-files/qemu/{R1}/hda_disk.qcow2"]
        self.assertEqual(ov.info["base_image"], "/home/alice/GNS3/images/QEMU/vios.qcow2")
        self.assertEqual([s["name"] for s in ov.info["snapshots"]], ["configured"])
        self.assertEqual(ov.info["node_name"], "R1")
        self.assertEqual(d[f"{PROJ}/project-files/iou/{SW1}/nvram_00001"].kind, "nvram")
        self.assertEqual(d[f"{PROJ}/project-files/iou/{SW1}/vlan.dat-00001"].kind, "vlan-db")
        self.assertEqual(d[f"{PROJ}/project-files/dynamips/{R2}/c7200_i1_nvram"].kind, "nvram")
        vol = d[f"{PROJ}/project-files/docker/{D1}"]
        self.assertEqual((vol.kind, vol.info["files"]), ("container-volume", 2))
        cfg = by_path(self.plan.configs)
        self.assertIn(f"{PROJ}/project-files/iou/{SW1}/startup-config.cfg", cfg)
        self.assertIn(f"{PROJ}/project-files/dynamips/{R2}/configs/i1_startup-config.cfg", cfg)
        self.assertEqual(cfg[f"{PROJ}/project-files/vpcs/{PC1}/startup.vpc"].info["node_name"], "PC1")
        self.assertIn(f"{PROJ}/project-files/captures/R1_Ethernet0_to_SW1_Ethernet0.pcap", by_path(self.plan.captures))

    def test_skipped_and_unknown(self):
        skipped = {s["path"] for s in self.plan.skipped}
        self.assertIn(f"{PROJ}/project-files/qemu/{R1}/qemu.log", skipped)
        self.assertIn(f"{PROJ}/project-files/dynamips/{R2}/c7200-adv.image-256.ghost", skipped)
        self.assertEqual([u["path"] for u in self.plan.unknown], [f"{PROJ}/project-files/qemu/{R1}/strange.dat"])

    def test_images_appliances_symbols_templates(self):
        im = by_path(self.plan.images)
        vios = im["/home/alice/GNS3/images/QEMU/vios.qcow2"]
        self.assertEqual((vios.kind, vios.info["md5"], vios.info["used_by"]), ("qemu", "0" * 32, 1))
        self.assertEqual(im["/home/alice/GNS3/images/IOU/L2.bin"].kind, "iou")
        self.assertEqual(im["/home/alice/GNS3/images/IOS/c7200.image"].kind, "dynamips")
        self.assertNotIn("/home/alice/GNS3/images/QEMU/vios.qcow2.md5sum", im)
        d = {(i.kind, i.name) for i in self.plan.definitions}
        self.assertIn(("appliance", "My box"), d)
        self.assertIn(("symbol", "mine.svg"), d)
        self.assertIn(("base-config", "iou_l2_base_startup-config.txt"), d)
        self.assertIn(("template", "vIOS"), d)
        self.assertNotIn(("template", "Cloud"), d)              # built-in: twinax has its own
        self.assertIn(("template", "Alpine"), d)                # GNS3 3.x database

    def test_licences_and_remote_computes(self):
        lic = {(i.kind, i.path) for i in self.plan.licences}
        self.assertIn(("iourc", "/home/alice/.iourc"), lic)
        emb = [i for i in self.plan.licences if i.kind == "iourc-embedded"][0]
        self.assertIn("iourc_content", emb.secret)
        rc = {i.name: i for i in self.plan.remote_computes}
        self.assertEqual(rc["GNS3 VM"].info["host"], "192.168.56.101")
        self.assertIn("password", rc["GNS3 VM"].secret)
        self.assertTrue([i for i in self.plan.remote_computes if i.kind == "gns3-vm"])
        self.assertIn("10.9.9.9:3080", rc)
        self.assertIn("Remote", rc)
        self.assertTrue(any("R9" in w and "vm1" in w for w in self.plan.warnings))

    def test_accounts(self):
        acc = {(i.kind, i.name): i for i in self.plan.accounts}
        login = acc[("server-login", "alice")]
        self.assertEqual(login.info["hash_kind"], "plaintext")
        self.assertIn("password", login.secret)
        self.assertEqual(acc[("account", "admin")].info["hash_kind"], "bcrypt")
        self.assertIn(("group", "Students"), acc)

    def test_settings(self):
        s = {(i.kind, i.name): i for i in self.plan.settings}
        self.assertEqual(s[("server-settings", "Qemu")].info["enable_kvm"], "True")
        self.assertNotIn("password", s[("server-settings", "Server")].info)
        self.assertIn(("desktop-client", "gns3_gui.conf"), s)
        self.assertEqual(s[("console-types", "console types in use")].info, {"telnet": 6, "none": 6})

    def test_clouds_nat_and_host_cards(self):
        h = {(i.kind, i.name): i for i in self.plan.hostnet}
        cloud = h[("cloud", "lab1: Cloud1")]
        self.assertEqual([(p["type"], p.get("interface")) for p in cloud.info["ports"]],
                         [("ethernet", "eth0"), ("tap", "tap0"), ("udp", None)])
        self.assertEqual(h[("nat", "lab1: NAT1")].info["interface"], "virbr0")
        self.assertEqual(h[("server-interfaces", "allowed interfaces")].info,
                         {"allowed_interfaces": ["eth0", "virbr0"], "default_nat_interface": "virbr0"})
        self.assertEqual(h[("nat-network", "default")].info["bridge"], "virbr0")
        self.assertEqual(h[("card", "eth0")].info["kind"], "wired")

    def test_containers(self):
        ctr = [i for i in self.plan.containers if i.kind == "container"][0]
        self.assertEqual((ctr.name, ctr.info["node_name"], ctr.info["project"]), ("D1-1", "D1", "lab1"))
        self.assertIn("alpine:latest", {i.name for i in self.plan.containers if i.kind == "image"})

    def test_cannot_carry_named(self):
        names = " | ".join(c["name"] + ": " + c["reason"] for c in self.plan.cannot_carry)
        self.assertIn("VB1", names)
        for n in ("FR1", "Switch1", "Hub1"):                      # twinax has all three switches (audit 12-08, M142)
            self.assertNotIn(n, names)

    def test_switches_come_as_twinax_builtin_switches(self):
        sw = {v["name"]: v for v in by_path(self.plan.labs)[f"{PROJ}/lab1.gns3"].info["switches"].values()}
        self.assertEqual(sw["Switch1"], {"name": "Switch1", "type": "ethswitch", "ethernet": 2,
                                         "switchports": "0=access 10; 1=trunk all native 1"})
        self.assertEqual(sw["FR1"], {"name": "FR1", "type": "frswitch", "serial": 4, "dlcis": "1:102=2:201"})

    def test_a_switch_twinax_cannot_take_says_why(self):
        from movein import gns3
        atm = {"node_type": "atm_switch", "name": "A1", "properties": {"mappings": {"1:0:100": "2:0:200", "3:5": "4:6"}}}
        self.assertEqual(gns3.builtin_switch(atm), ({"name": "A1", "type": "atmswitch", "serial": 5,
                                                    "vcs": "1:0:100=2:0:200; 3:5=4:6"}, None))
        for props, says in (({"mappings": {"1:5": "2:5"}}, "DLCI"), ({"mappings": "junk"}, None)):
            sw, why = gns3.builtin_switch({"node_type": "frame_relay_switch", "name": "F", "properties": props})
            self.assertEqual((sw is None, says and says in why), (bool(says), says and True))   # junk: an empty table
        sw, why = gns3.builtin_switch({"node_type": "ethernet_switch", "properties": {"ports_mapping": [{"port_number": "x"}]}})
        self.assertIsNone(sw)
        self.assertIn("could not be read", why)
        sw, why = gns3.builtin_switch({"node_type": "ethernet_switch", "properties": {"ports_mapping": [
            {"port_number": 0, "type": "access", "vlan": 9999}]}})
        self.assertIn("VLAN", why)
        # audit 12-13, E3-13: a port number of 10**9 built a table of that many ports before the count was checked
        import tracemalloc
        far = 10 ** 9
        for node in ({"node_type": "ethernet_switch", "properties": {"ports_mapping": [{"port_number": far, "type": "access", "vlan": 5}]}},
                     {"node_type": "frame_relay_switch", "properties": {"mappings": {f"{far}:101": "1:102"}}},      # and the other
                     {"node_type": "atm_switch", "properties": {"mappings": {"1:0:100": f"{far}:0:200"}}}):         # two (E3:11)
            with self.subTest(node["node_type"]):
                tracemalloc.start()
                sw, why = gns3.builtin_switch(node)
                peak = tracemalloc.get_traced_memory()[1]
                tracemalloc.stop()
                self.assertIsNone(sw)
                self.assertIn("at most", why)
                self.assertLess(peak, 10 ** 7)

    def test_owner_files(self):
        own = by_path(self.plan.owner_files)
        self.assertIn("/home/alice/Documents", own)
        for p in own:
            self.assertFalse(p.startswith(("/home/alice/GNS3", "/home/alice/.config/GNS3", "/home/bob/.config/GNS3")), p)
        self.assertNotIn("/home/alice/.iourc", own)


class Gns3ProjectFolder(unittest.TestCase):
    def test_a_project_folder_alone(self):
        plan = common.scan(os.path.join(FIX, PROJ.lstrip("/")))
        self.assertEqual(plan.platform, "gns3")
        p = [i for i in plan.labs if i.kind == "project"][0]
        self.assertEqual(p.path, "/lab1.gns3")
        ov = [i for i in plan.device_disks if i.path.endswith("hda_disk.qcow2")][0]
        self.assertIsNone(ov.info["base_image"])                  # the images folder is not in a project folder
        self.assertTrue(any("vios.qcow2" in w for w in plan.warnings))
        self.assertEqual(plan.owner_files, [])


if __name__ == "__main__":
    unittest.main()

"""Dynamips routers through the builders' shared files (EVE removal, lane L6a): the master's description of a router
(clusterspec, live), where it may run (placement, caps), how its image and its saved files travel (cluster, sync), and
what the agent's launcher makes of it (its unit, its console through the recorder, its startup configuration at its
first boot only). agent/dynrun.py itself is tested in test_dynrun.py."""
import importlib.util, json, os, subprocess, sys, tempfile, types, unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
from test_cluster_desired import LAB, ADDR, node, live        # first: it imports cluster with a fake core
from test_iol_serial import iol
from test_launcher import Base, Cache, VNI
import autoplace, caps, cluster, clusterspec, devdefs, dynrun, launcher, placement, sync
# live.dyn_view reads a router's slots through decc_routes, which imports core: core makes its folders under /opt at
# import (run alone, this file failed on the server's folder; in the suite another file had imported it first)
with patch("os.makedirs"):
    import decc_routes  # noqa: F401

IMAGE = "c3725-adventerprisek9-mz.124-15.T14.image"
FILES = lambda kind, image: {("dynamips", ""): [(IMAGE, 97_000_000), ("c7200-adv.image", 5), ("notes.txt", 1)],
                             ("iol", "bin"): [("L2.bin", 100), ("iourc", 35)], ("iol", "lib"): []}.get((kind, image), [])
TPL = {f: devdefs.get(f, "GenuineIntel") for f in ("c1710", "c3725", "c7200")}


def router(nid, name, family="c3725", slots=None, ifs=None, **kw):
    """A Dynamips node as the lab view gives it once live.dyn_view has put its slots on it."""
    return {**node(nid, name, "dynamips"), "template": family, "image": IMAGE if family == "c3725" else "c7200-adv.image", "ram": "", "nvram": "",
            "ethernet": "", "idlepc": "", "slots": dict(slots or {}), "interfaces": dict(ifs or {}), **kw}


def eth(net=0, name="fa0/0"):
    return {"name": name, "type": "ethernet", "network_id": net}


def ser(peer, pif, name="s2/0"):
    return {"name": name, "type": "serial", "network_id": 0, "remote_id": peer, "remote_if": pif}


class Spec(unittest.TestCase):
    def build(self, view, nid=3, family="c3725", place=None, **kw):
        return clusterspec.build(LAB, {"networks": {}, **view}, nid, 1, TPL[family], 32899, place or {str(n): "sat1" for n in view["nodes"]}, ADDR, FILES, **kw)

    def test_a_3725_is_described_from_its_node_its_family_and_its_slots(self):
        s = self.build({"nodes": {3: router(3, "R3", slots={1: "NM-1FE-TX"}, ifs={0: eth(7), 16: eth(0, "fa1/0")}), 4: router(4, "R4", ifs={0: eth(7)})},
                        "networks": {7: {"id": 7, "type": "bridge"}}})
        self.assertEqual(s["type"], "dynamips")
        self.assertEqual(s["image"], IMAGE)
        self.assertEqual((s["cpu"], s["ram"], s["console"], s["console_port"], s["qemu"]), (1, 256, "telnet", 32899, None))
        self.assertEqual(s["dyn"], {"family": "c3725", "options": "-P 3725 -o 4 -c 0x2102 -X --disk0 128 --disk1 128", "nvram": 128,
                                    "idlepc": "0x60c08728", "slots": {"1": "NM-1FE-TX"}, "files": [{"file": IMAGE, "size": 97_000_000}]})
        self.assertEqual([p["iface"] for p in s["ports"]], [0, 1, 16])                # the board's two, then slot 1's: 16 * slot + port
        self.assertEqual([p["mac"] for p in s["ports"]], ["50:01:00:03:00:00", "50:01:00:03:00:01", "50:01:00:03:00:10"])   # the one MAC rule
        self.assertEqual(s["ports"][0]["net_vni"], clusterspec.vni(LAB, 7))
        self.assertEqual(s["ports"][0].get("net_ends"), 2)
        self.assertIsNone(s["ports"][2]["net_vni"])
        self.assertEqual(s["ethernet"], 3)

    def test_the_nodes_own_values_win_over_its_familys(self):
        s = self.build({"nodes": {3: router(3, "R3", ram="192", nvram="256", idlepc="0x60aa1da0")}})
        self.assertEqual((s["ram"], s["dyn"]["nvram"], s["dyn"]["idlepc"]), (192, 256, "0x60aa1da0"))

    def test_a_7200_and_a_1710(self):
        s = self.build({"nodes": {3: router(3, "R7", "c7200", slots={1: "PA-8E", 6: "PA-FE-TX"})}}, family="c7200")
        self.assertEqual([p["iface"] for p in s["ports"]], [0] + list(range(16, 24)) + [96])
        self.assertEqual(s["dyn"]["options"], "-P 7200 -t npe-400 -o 4 -c 0x2102 -X --disk0 128 --disk1 128")
        self.assertEqual(s["dyn"]["slots"], {"1": "PA-8E", "6": "PA-FE-TX"})
        one = self.build({"nodes": {3: router(3, "R1", "c1710", image=IMAGE)}}, family="c1710")
        self.assertEqual(([p["iface"] for p in one["ports"]], one["ram"], one["dyn"]["idlepc"]), ([0, 1], 96, "0x80369ac4"))

    def test_what_cannot_be_built_is_refused_in_a_sentence_before_any_machine_is_asked(self):
        cases = (({"nodes": {3: {k: v for k, v in router(3, "R3").items() if k != "slots"}}}, "c3725", "were not read from the lab"),
                 ({"nodes": {3: router(3, "R3", image="absent.image")}}, "c3725", "is not on the master"),
                 ({"nodes": {3: router(3, "R3", image="../etc/passwd")}}, "c3725", "bad image name"),
                 ({"nodes": {3: router(3, "R3", slots={1: "PA-8E"})}}, "c3725", "does not take the module PA-8E"),
                 ({"nodes": {3: router(3, "R3", slots={4: "NM-1FE-TX"})}}, "c3725", "no slot 4"),
                 ({"nodes": {3: router(3, "R3", ifs={16: eth(7, "fa1/0")})}}, "c3725", "a cable on a port it does not have"),
                 ({"nodes": {3: router(3, "R3", idlepc="60c08728")}}, "c3725", "bad idle-PC"),
                 ({"nodes": {3: router(3, "R3", template="c2600")}}, "c3725", "not a Dynamips router"),
                 ({"nodes": {3: router(3, "R3", "c7200")}}, "c3725", "not a Dynamips router"))          # a 7200 node with a 3725's options
        for view, family, word in cases:
            with self.subTest(word=word), self.assertRaises(clusterspec.SpecError) as err:
                self.build(view, family=family)
            self.assertIn(word, str(err.exception))
        bad = {"options": {**TPL["c3725"]["options"], "dynamips_options": {"value": "-P 3725 -H 7200"}}}
        with self.assertRaises(clusterspec.SpecError) as err:
            clusterspec.build(LAB, {"nodes": {3: router(3, "R3")}, "networks": {}}, 3, 1, bad, 32899, {"3": "sat1"}, ADDR, FILES)
        self.assertIn("-H", str(err.exception))

    def test_a_refresh_of_a_running_routers_ports_never_drops_its_module_ports(self):
        view = {"nodes": {3: router(3, "R3", slots={2: "NM-16ESW"})}, "networks": {}}
        ports = clusterspec.ports_of(LAB, view, 3, 1, {"3": "sat1"}, ADDR)
        self.assertEqual([p["iface"] for p in ports], [0, 1] + list(range(32, 48)))
        del view["nodes"][3]["slots"]                                                 # a view that was not through live.dyn_view
        with self.assertRaises(clusterspec.SpecError):
            clusterspec.ports_of(LAB, view, 3, 1, {"3": "sat1"}, ADDR)

    # ---- serial links
    def test_two_routers_joined_by_a_serial_link_get_the_two_loopback_ends_iol_devices_get(self):
        view = {"nodes": {3: router(3, "R3", slots={2: "NM-4T"}, ifs={32: ser(4, 49)}),
                          4: router(4, "R4", "c7200", slots={3: "PA-4T+"}, ifs={49: ser(3, 32, "s3/1")})}}
        a, b = self.build(view), self.build(view, 4, "c7200")
        self.assertEqual(a["dyn"]["links"], [{"iface": 32, "local": ["127.64.1.3", 30032], "remote": ["127.64.1.4", 30049], "peer": 4, "peer_iface": 49}])
        self.assertEqual(b["dyn"]["links"], [{"iface": 49, "local": ["127.64.1.4", 30049], "remote": ["127.64.1.3", 30032], "peer": 3, "peer_iface": 32}])
        self.assertEqual([p["iface"] for p in a["ports"]], [0, 1])                    # a serial port has no tap
        self.assertEqual(dynrun.serial_args(a["dyn"]["links"]), ["--serial", "2/0=127.64.1.3:30032:127.64.1.4:30049"])

    def test_a_router_and_an_iol_device_share_a_serial_link(self):
        view = {"nodes": {3: router(3, "R3", slots={1: "NM-4T"}, ifs={16: ser(4, 1)}), 4: {**iol(4, "SW4"), "interfaces": {1: ser(3, 16, "s1/0")}}}}
        r = self.build(view)
        i = clusterspec.build(LAB, {"networks": {}, **view}, 4, 1, {}, 32900, {"3": "sat1", "4": "sat1"}, ADDR, FILES)
        self.assertEqual(r["dyn"]["links"][0]["remote"], i["iol"]["links"][0]["local"])
        self.assertEqual(i["iol"]["links"][0]["remote"], r["dyn"]["links"][0]["local"])
        self.assertEqual(launcher.serial_front(i["iol"]["links"])[2:4], ["--udp", "1/0=127.64.1.4:30001:127.64.1.3:30016"])

    def test_a_switch_is_told_which_of_its_cables_go_to_a_switch(self):
        import l6f_switches
        view = {"nodes": {5: {**node(5, "A", "frswitch"), "interfaces": {0: ser(6, 0), 1: ser(4, 32)}}, 6: node(6, "B", "frswitch"), 4: router(4, "R4", slots={2: "NM-4T"})}}
        self.assertEqual([bool(l.get("switch")) for l in l6f_switches.serial_links(view, 5, 1, {})], [True, False])

    def test_a_switch_port_takes_only_its_own_kind_of_line(self):
        # a Frame Relay switch's port is serial, an ATM switch's ATM: the router's end must be the same kind (move-in review)
        def link(iface, peer):
            r = router(4, "R4", "c7200", slots={1: "PA-A1", 2: "PA-4T+", 3: "PA-POS-OC3"}, ifs={iface: ser(peer, 0)})
            view = {"nodes": {4: r, 5: node(5, "FR", "frswitch"), 6: node(6, "ATM", "atmswitch")}}
            return clusterspec.serial_links(view, 4, 1, {})
        self.assertEqual(link(32, 5)[0]["peer"], 5)                 # serial -> Frame Relay
        self.assertEqual(link(16, 6)[0]["peer"], 6)                 # ATM -> ATM
        for iface, peer, said in ((16, 5, "an ATM port to a serial port"), (48, 5, "a POS port to a serial port"),
                                  (32, 6, "a serial port to an ATM port")):
            with self.subTest(iface=iface, peer=peer), self.assertRaises(clusterspec.SpecError) as err:
                link(iface, peer)
            self.assertIn(said, str(err.exception))

    def test_a_serial_link_on_a_port_without_a_serial_module_or_to_another_machine_is_refused(self):
        with self.assertRaises(clusterspec.SpecError) as err:
            self.build({"nodes": {3: router(3, "R3", slots={2: "NM-1FE-TX"}, ifs={32: ser(4, 32)}), 4: router(4, "R4", slots={2: "NM-4T"})}})
        self.assertIn("put a serial module in that slot", str(err.exception))
        with self.assertRaises(clusterspec.SpecError) as err:
            self.build({"nodes": {3: router(3, "R3", slots={2: "NM-4T"}, ifs={32: ser(4, 0)}), 4: node(4, "PC", "vpcs")}})
        self.assertIn("is not an IOL device or a Dynamips router", str(err.exception))
        view = {"nodes": {3: router(3, "R3", slots={2: "NM-4T"}, ifs={32: ser(4, 32)}), 4: router(4, "R4", slots={2: "NM-4T"})}}
        with self.assertRaises(clusterspec.SpecError) as err:
            self.build(view, place={"3": "sat1", "4": "sat2"}, running={4})
        self.assertIn("Both ends of a serial link run on one machine", str(err.exception))


LAB_XML = f"""<lab name="d" id="{LAB}"><topology><nodes>
<node id="3" name="R3" type="dynamips" template="c3725" image="{IMAGE}" idlepc="0x60c08728" nvram="128" ram="256" console="telnet">
  <slot id="1" module="NM-1FE-TX"/><slot id="2" module=""/>
  <interface id="0" name="fa0/0" type="ethernet" network_id="1"/></node>
<node id="4" name="R7" type="dynamips" template="c7200" image="c7200-adv.image" console="telnet"><slot id="6" module="PA-8E"/></node>
<node id="5" name="PC" type="vpcs" template="vpcs" console="telnet"/>
</nodes><networks><network id="1" name="n" type="bridge"/></networks></topology></lab>"""


class Master(unittest.TestCase):
    def lab(self):
        return types.SimpleNamespace(tree=ET.ElementTree(ET.fromstring(LAB_XML)), path="/d.yaml")

    def test_the_slots_the_lab_file_keeps_as_elements_are_put_on_the_view(self):
        lab = self.lab()
        view = live.dyn_view(lab, live.unl.view(lab.tree))
        self.assertEqual(view["nodes"][3]["slots"], {1: "NM-1FE-TX"})                 # an empty slot is left out
        self.assertEqual(view["nodes"][4]["slots"], {6: "PA-8E"})
        self.assertNotIn("slots", view["nodes"][5])
        s = clusterspec.build(LAB, view, 3, 1, TPL["c3725"], 32899, {"3": "sat1"}, ADDR, FILES)
        self.assertEqual([p["iface"] for p in s["ports"]], [0, 1, 16])
        self.assertNotIn("slots", live.unl.view(lab.tree)["nodes"][3])                # the lab view's own shape is as it was
        attrs = types.SimpleNamespace(tree=ET.ElementTree(ET.fromstring(
            '<lab id="x"><topology><nodes><node id="2" name="R2" type="dynamips" template="c7200" slot1="PA-FE-TX" slot2=""/></nodes></topology></lab>')))
        self.assertEqual(live.dyn_view(attrs, live.unl.view(attrs.tree))["nodes"][2]["slots"], {1: "PA-FE-TX"})   # kept as attributes: read too

    def test_a_cable_to_a_running_router_is_judged_by_its_slots_never_by_a_count(self):
        lab = self.lab()
        live.check_ports(lab, {"op": "attach", "node": 3, "iface": 16}, {3})          # slot 1 holds a module: it has that port
        live.check_ports(lab, {"op": "attach", "node": 4, "iface": 103}, {4})         # the 7200's last PA-8E port
        with self.assertRaises(live.Fail) as err:
            live.check_ports(lab, {"op": "attach", "node": 3, "iface": 32}, {3})      # slot 2 is empty
        self.assertIn("put the module with that port in its slot", str(err.exception))

    def test_a_router_is_placed_only_where_dynamips_runs(self):
        # integration review 12-06, item 6: `dynamips` meant "a program on PATH" for agents up to 0.7.20, whose launcher
        # refuses the type; only `dynamips_run` (reported by an agent that runs routers) places one
        self.assertEqual(placement.NEEDS["dynamips"], "dynamips_run")
        self.assertEqual(autoplace.NEEDS, placement.NEEDS)
        self.assertTrue(live.agent_builds({"type": "dynamips", "console": "telnet"}))
        host = {"id": "h", "state": "healthy", "caps": {"dynamips_run": True, "agent_port": 1}}
        self.assertEqual(placement.runtime_for(placement.MASTER, host, "dynamips"), "h")
        self.assertEqual(placement.runtime_for(placement.MASTER, {**host, "caps": {"agent_port": 1}}, "dynamips"), placement.MASTER)
        old = {**host, "caps": {"dynamips": True, "agent_port": 1}}              # an agent up to 0.7.20 with dynamips on PATH
        self.assertEqual(placement.runtime_for(placement.MASTER, old, "dynamips"), placement.MASTER)
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
        with open(os.path.join(here, "agent", "caps.py")) as f:                  # the agent says both (no full probe here)
            self.assertIn('"dynamips_run": bool(_safe(_dynamips)), "multivm": True', f.read())
        import mover                                                           # a move asks the planner's caps (NEEDS)
        self.assertTrue(mover.cannot_run({"type": "dynamips"}, {"dynamips": True}))
        self.assertEqual(mover.cannot_run({"type": "dynamips"}, {"dynamips_run": True}), "")

    def test_what_a_router_saved_is_known_wherever_it_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "labs", LAB, "3")
            os.makedirs(d)
            with patch.dict(os.environ, {"TWINAX_AGENT_DIR": tmp}):
                for name in ("c3725_i3_log.txt", "c3725_i3_lock", "wrapper.txt", "ilt_2023010200_mips64j"):
                    open(os.path.join(d, name), "w").close()
                self.assertFalse(live.agent_holds(LAB, 3))                            # its log and its lock are not what it saved
                open(os.path.join(d, "c3725_i3_rom"), "w").close()
                self.assertTrue(live.agent_holds(LAB, 3))                             # a snapshot is then taken from the agent's folder

    def test_images_lie_side_by_side_and_are_served_as_one_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "dynamips"))
            with open(os.path.join(tmp, "dynamips", IMAGE), "wb") as f:
                f.write(b"12345")
            ctl = types.SimpleNamespace(addons=tmp, ctr_dir=None)
            self.assertEqual(cluster.Controller.image_file(ctl, "dynamips", "bin", IMAGE), (os.path.join(tmp, "dynamips", IMAGE), 5))
            for image, name in (("other", IMAGE), ("bin", "../x"), ("..", IMAGE)):
                with self.subTest(image=image, name=name), self.assertRaises(ValueError):
                    cluster.Controller.image_file(ctl, "dynamips", image, name)
            with self.assertRaises(FileNotFoundError):
                cluster.Controller.image_file(ctl, "dynamips", "bin", "absent.image")
        import images
        self.assertIn("dynamips", images.KINDS)

    def test_the_shipped_types_carry_the_labs_startup_config_as_a_file_for_dynamips(self):
        import day0files, devtypes
        store = devtypes.Store(tempfile.mkdtemp())
        for family in ("c1710", "c3725", "c7200"):
            t = devtypes.type_of(store, {"template": family, "type": "dynamips"})
            self.assertEqual(t["builder"], "auto")                                    # never "only twinax lab's builder": the other one keeps its own
            self.assertEqual(devtypes.readiness_pattern(t, "twinax"), r"Press RETURN to get started|initial configuration dialog\? \[yes/no\]")
            self.assertEqual([(f["name"], f["how"], f["lab_config"], f["generator"], f["argv"]) for f in day0files.declared(t)],
                             [("startup-config", "file", True, False, ["-C", "{file}"])])
            got = day0files.Store(tempfile.mkdtemp()).delivery(LAB, 3, t, "R3", "hostname R3\n", True)
            self.assertEqual(got, {"files": [{"name": "startup-config", "how": "file", "path": "startup-config", "text": "hostname R3\n", "argv": ["-C", "{file}"]}]})
            self.assertIsNone(day0files.Store(tempfile.mkdtemp()).delivery(LAB, 3, t, "R3", "hostname R3\n", False))   # the lab's rule: config="1"


class Travel(unittest.TestCase):
    def test_a_move_carries_its_nvram_and_flash_and_never_its_log_or_its_lock(self):
        root, names = sync.data_plan({"type": "dynamips"}, "/wd")
        self.assertEqual(root, "/wd")
        with tempfile.TemporaryDirectory() as d:
            for f in ("c3725_i3_rom", "c3725_i3_slot0", "c3725_i3_slot1", "c7200_i3_nvram", "c7200_i3_bootflash", "c7200_i3_disk0", "c1700_i3_nvram",
                      "c3725_i3_lock", "c3725_i3_log.txt", "c3725_i3_ssa", "dynamips_log.txt", "ilt_2023010200_mips64j", "wrapper.txt", "serial32.run", ".day0-done"):
                open(os.path.join(d, f), "w").close()
            os.mkdir(os.path.join(d, "day0"))
            self.assertEqual(sync.data_files(d, names), [".day0-done", "c1700_i3_nvram", "c3725_i3_rom", "c3725_i3_slot0", "c3725_i3_slot1",
                                                         "c7200_i3_bootflash", "c7200_i3_disk0", "c7200_i3_nvram", "day0"])
            self.assertEqual([f for f in sync.data_files(d, names) if f.startswith("c")], dynrun.kept_files(d))

    def test_its_flash_is_archived_with_its_holes(self):
        self.assertIn("--sparse", sync.TAR_KEEP)
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "src"), os.path.join(tmp, "dst")
            os.mkdir(src), os.mkdir(dst)
            with open(os.path.join(src, "c7200_i3_disk0"), "wb") as f:
                f.truncate(128 << 20)
                f.seek(64 << 20)
                f.write(b"vlan.dat")
            tar = os.path.join(tmp, "data.tar")
            subprocess.run(["tar", "--create", "--file", tar, "-C", src, *sync.TAR_KEEP, "c7200_i3_disk0"], check=True)
            self.assertLess(os.path.getsize(tar), 1 << 20)                            # 128 MB of nothing is not copied
            self.assertIsNone(sync.data_restore(tar, dst, None))
            with open(os.path.join(dst, "c7200_i3_disk0"), "rb") as f:
                self.assertEqual(os.fstat(f.fileno()).st_size, 128 << 20)
                f.seek(64 << 20)
                self.assertEqual(f.read(8), b"vlan.dat")
            self.assertLess(os.stat(os.path.join(dst, "c7200_i3_disk0")).st_blocks * 512, 1 << 20)

    def test_the_agent_says_whether_dynamips_runs_here_and_why_not(self):
        with patch.object(dynrun, "find", lambda: ("/opt/twinax/bin/dynamips", (0, 2, 26), frozenset())):
            self.assertEqual((caps._dynamips(), caps._dynamips_why()), ("/opt/twinax/bin/dynamips", None))
        with patch.object(dynrun, "find", lambda: (None, None, "twinax lab has no Dynamips for this processor (riscv64)")):
            self.assertEqual((caps._dynamips(), caps._dynamips_why()), (None, "twinax lab has no Dynamips for this processor (riscv64)"))

    def test_a_snapshot_of_a_router_is_its_files_and_its_flash_keeps_its_holes(self):
        with open(os.path.join(HERE, "..", "..", "snapshots.py")) as f:
            src = f.read()
        import re, clusterspec
        self.assertIn("FLASH = re.compile(clusterspec.DYN_FLASH)", src)                # the one list (full review 12-06, C17)
        flash = re.compile(clusterspec.DYN_FLASH)
        for name, is_flash in (("c7200_i3_disk0", True), ("c3725_i3_slot1", True), ("c1700_i3_bootflash", True), ("c2600_i3_flash1", True), ("c7200_i3_nvram", False),
                               ("c3725_i3_rom", False), ("xc7200_i3_disk0", False), ("c7200_i3_disk0.bak", False)):
            self.assertEqual(bool(flash.fullmatch(name)), is_flash, name)
        self.assertTrue(all(dynrun.FILE_RE.match(n) for n in ("c7200_i3_disk0", "c3725_i3_slot1", "c1700_i3_bootflash")))

    def test_a_2600s_flash_files_are_kept_and_moved(self):
        """Full review 12-06: a 2600 keeps flash0/flash1 (Dynamips' dev_flash); the agent's kept-file list missed them, so a
        Move or a sync dropped the router's flash. The agent's list is the server's (clusterspec.DYN_FILE), name for name."""
        import fnmatch
        self.assertEqual(dynrun.FILE_RE.pattern, "^" + clusterspec.DYN_FILE + "$")
        for n in ("c2600_i3_flash0", "c2600_i3_flash1"):
            self.assertTrue(dynrun.FILE_RE.match(n), n)
            self.assertTrue(any(fnmatch.fnmatch(n, p) for p in dynrun.DATA), n)
        names = ["c2600_i3_nvram", "c2600_i3_flash0", "c7200_i3_disk0", "c3725_i3_slot1", "c1700_i3_bootflash", "c7200_i3_rom", "other"]
        self.assertEqual([n for n in names if dynrun.FILE_RE.match(n)], [n for n in names if any(fnmatch.fnmatch(n, p) for p in dynrun.DATA)])
        from test_snapshot_agent import AgentDevices                                  # the fake server of the snapshot tests
        h = AgentDevices("test_where_a_devices_files_are")
        h.setUp()
        self.addCleanup(h.doCleanups)
        h.s.run = lambda *cmd, **k: subprocess.run(cmd, check=True)                   # the real copy, not a record of it
        d = h.device(5, "dynamips", ["c3725_i5_rom", "c3725_i5_log.txt", "wrapper.txt"])
        with open(os.path.join(d, "c3725_i5_slot0"), "wb") as f:
            f.truncate(128 << 20)
            f.seek(64 << 20)
            f.write(b"vlan.dat")
        meta = h.s.take_node(h.lab, "9858adcd-4628-4df5-a179-9106e3c27500", 1, 5, "s1", "moh")
        self.assertEqual((meta["kind"], meta["running"]), ("files", False))
        kept = f"{h.s.meta_dir('9858adcd-4628-4df5-a179-9106e3c27500', 5)}/s1.files"
        self.assertEqual(sorted(os.listdir(kept)), ["c3725_i5_log.txt", "c3725_i5_rom", "c3725_i5_slot0"])
        self.assertLess(os.stat(os.path.join(kept, "c3725_i5_slot0")).st_blocks * 512, 1 << 20)   # 128 MB of nothing is not copied
        self.assertLess(meta["size_mb"], 200)
        with open(os.path.join(d, "c3725_i5_rom"), "w") as f:
            f.write("saved since")
        os.remove(os.path.join(d, "c3725_i5_slot0"))
        h.s.restore_node(h.lab, "9858adcd-4628-4df5-a179-9106e3c27500", 1, "/t.yaml", 5, "s1", "moh")
        with open(os.path.join(d, "c3725_i5_rom")) as f:
            self.assertEqual(f.read(), "c3725_i5_rom of 5")                           # the configuration it had then
        with open(os.path.join(d, "c3725_i5_slot0"), "rb") as f:
            f.seek(64 << 20)
            self.assertEqual(f.read(8), b"vlan.dat")
        self.assertLess(os.stat(os.path.join(d, "c3725_i5_slot0")).st_blocks * 512, 1 << 20)


def dyn(slots=None, ports=(0, 1), **kw):
    e = {"lab": LAB, "node": 3, "name": "R3", "type": "dynamips", "image": IMAGE, "cpu": 1, "ram": 256, "ethernet": len(ports), "console": "telnet",
         "console_port": 32899, "qemu": None,
         "dyn": {"family": "c3725", "options": "-P 3725 -o 4 -c 0x2102 -X --disk0 128 --disk1 128", "nvram": 128, "idlepc": "0x60c08728",
                 "slots": slots or {}, "files": [{"file": IMAGE, "size": 5}]},
         "ports": [{"iface": i, "mac": f"50:01:00:03:00:{i:02x}", "net_vni": VNI if i == 0 else None, "net_remotes": []} for i in ports]}
    e.update(kw)
    return e


CONFIG = {"files": [{"name": "startup-config", "how": "file", "path": "startup-config", "text": "hostname R3\n", "argv": ["-C", "{file}"]}]}
FOUND = ("/opt/twinax/bin/dynamips", (0, 2, 26), dynrun.FEATURES)


class Agent(Base):
    """The launcher with the fake machine of its own tests: what the unit of a router is."""

    def recorder(self, native=True, connected=True):
        self.asked = []
        def call(req):
            self.asked.append(req)
            if req["op"] == "ping":
                return {"ok": True, "native": native}
            if req["op"] == "list":
                return {"ok": True, "devices": [{"lab": LAB, "node": 3, "tag": launcher.TAG, "connected": connected, "upstream": {"connect": ["127.0.0.1", 1]}, "serve": 32899}]}
            return {"ok": True}
        return call

    def launcher_with(self, call=None):
        return launcher.Launcher(self.tmp, Cache(self.tmp), run=self.host.run, port_free=lambda p: True, port_open=lambda p: self.up, threaded=False, recorder=call)

    def start(self, L, e, found=FOUND):
        with patch.object(dynrun, "find", lambda: found), patch.object(launcher, "_any_free_port", lambda: 20123):
            L.reconcile([e])
        return self.host.units.get(f"twinax-{LAB[:8]}-3")

    def test_the_unit_runs_the_runner_in_front_of_dynamips_on_a_port_the_recorder_dials(self):
        L = self.launcher_with(self.recorder())
        e = dyn(slots={"1": "NM-1FE-TX"}, ports=(0, 1, 16))
        u = self.start(L, e)
        image = os.path.join(self.tmp, "dynamips", "bin", IMAGE)
        self.assertEqual(u["argv"], [sys.executable, os.path.abspath(dynrun.__file__), "run", "--", "/opt/twinax/bin/dynamips",
                                     "-P", "3725", "-o", "4", "-c", "0x2102", "-X", "--disk0", "128", "--disk1", "128",
                                     "-i", "3", "-r", "256", "-n", "128", "--idle-pc", "0x60c08728", "-m", "50:01:00:03:00:00",
                                     "-T", "20123", "--console-binding-addr", "127.0.0.1", "--noctrl", "-p", "1:NM-1FE-TX",
                                     "-s", "0:0:tap:nt9858adcd0300", "-s", "0:1:tap:nt9858adcd0301", "-s", "1:0:tap:nt9858adcd0310", image])
        attach = next(r for r in self.asked if r["op"] == "attach")
        self.assertEqual((attach["upstream"], attach["serve"], attach["boot"]), ({"connect": ["127.0.0.1", 20123]}, 32899, "new"))
        self.assertEqual(self.states(L)[(LAB, 3)][0], "starting")
        L.reconcile([e])                                                              # the next look: the recorder holds its console
        self.assertEqual(self.states(L)[(LAB, 3)][0], "running")

    def test_its_unit_waits_for_its_taps_and_is_limited_and_stopped_through_the_runner(self):
        L = self.launcher_with(self.recorder())
        u = self.start(L, dyn())
        self.assertTrue(u["gate"])                                                    # Dynamips never opens a tap before the launcher made it
        cmds = self.host.cmds
        made = [i for i, c in enumerate(cmds) if c[:3] == ["ip", "tuntap", "add"]]
        self.assertGreater(min(made), next(i for i, c in enumerate(cmds) if c[0] == "systemd-run"))
        c = u["cmd"]
        props = [c[i + 1] for i, w in enumerate(c) if w == "-p"]
        self.assertIn("KillMode=mixed", props)                                        # the stop goes to the runner, which asks Dynamips
        self.assertIn("MemoryMax=512M", props)
        self.assertIn("CPUQuota=200%", props)
        self.assertIn("TimeoutStopSec=10", props)
        self.assertGreater(10, dynrun.STOP_S)                                         # the runner's own limit ends first
        self.assertEqual(launcher.Launcher._start_of(dyn()), "gate")

    def test_its_startup_config_is_given_at_its_first_boot_and_never_again(self):
        L = self.launcher_with(self.recorder())
        argv = self.start(L, dyn(day0=CONFIG))["argv"]
        cfg = os.path.join(self.wd(3), "day0", "startup-config")
        with open(cfg) as f:
            self.assertEqual(f.read(), "hostname R3\n")
        self.assertEqual(argv[argv.index("-C") + 1], cfg)
        self.assertLess(argv.index("-C"), argv.index("-s"))
        for made in ("c3725_i3_rom", "c3725_i3_slot0", "c3725_i3_log.txt"):           # what Dynamips makes at its first start
            open(os.path.join(self.wd(3), made), "w").close()
        L.reconcile([])
        again = self.start(L, dyn(day0={"files": [{**CONFIG["files"][0], "text": "hostname OTHER\n"}]}))["argv"]
        self.assertNotIn("-C", again)                                                 # its NVRAM is its own now: what it saved stays
        with open(cfg) as f:
            self.assertEqual(f.read(), "hostname R3\n")
        report = next(r for r in L.report() if (r["lab"], r["node"]) == (LAB, 3))
        self.assertEqual(report["day0"]["result"], "skipped")

    def test_a_first_start_that_never_got_going_gives_the_config_again(self):
        L = self.launcher_with(self.recorder())
        self.assertIsNone(self.start(L, dyn(day0=CONFIG), found=(None, None, "twinax lab has no Dynamips for this processor (riscv64)")))
        self.assertEqual(self.states(L)[(LAB, 3)], ("failed", "this machine cannot run Dynamips routers: twinax lab has no Dynamips for this processor (riscv64)"))
        L.reconcile([])
        self.assertIn("-C", self.start(L, dyn(day0=CONFIG))["argv"])

    def test_without_a_recorder_its_console_is_the_console_port_itself(self):
        argv = self.start(self.launcher_with(None), dyn())["argv"]
        self.assertEqual(argv[argv.index("-T") + 1], "32899")
        self.assertEqual(argv[argv.index("--console-binding-addr") + 1], "0.0.0.0")

    def test_a_serial_link_is_the_runners_option_and_a_unix_port_of_dynamips(self):
        link = {"iface": 32, "local": ["127.64.1.3", 30032], "remote": ["127.64.1.4", 30049], "peer": 4, "peer_iface": 49}
        e = dyn(slots={"2": "NM-4T"})
        e["dyn"]["links"] = [link]
        argv = self.start(self.launcher_with(self.recorder()), e)["argv"]
        self.assertEqual(argv[2:6], ["run", "--serial", "2/0=127.64.1.3:30032:127.64.1.4:30049", "--"])
        self.assertIn("2:0:unix:serial32.dyn:serial32.run", argv)

    def test_a_description_the_router_cannot_have_fails_the_start_with_its_sentence(self):
        L = self.launcher_with(self.recorder())
        self.assertIsNone(self.start(L, dyn(slots={"1": "PA-8E"})))
        self.assertIn("does not take the module PA-8E", self.states(L)[(LAB, 3)][1])
        self.assertFalse(self.host.units)

    def test_a_router_that_ends_by_itself_is_said_with_the_runners_last_line(self):
        L = self.launcher_with(self.recorder())
        self.start(L, dyn())
        with open(os.path.join(self.wd(3), "wrapper.txt"), "w") as f:
            f.write("C3725 'default': starting simulation\ndynrun: Dynamips ended by itself (exit code 1): load_elf_image: invalid ELF file\n")
        self.host.units.clear()                                                       # its unit is gone
        L.reconcile([dyn()])
        self.assertEqual(self.states(L)[(LAB, 3)], ("failed", "the device stopped on its own: dynrun: Dynamips ended by itself (exit code 1): "
                                                              "load_elf_image: invalid ELF file"))


if __name__ == "__main__":
    unittest.main()

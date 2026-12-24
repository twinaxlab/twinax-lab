import os, shutil, sys, tempfile, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.EXTRA_ROUTES = {}
fake_core.Fail = type("Fail", (Exception,), {})
fake_core.need_lab = lambda user: "/x.yaml"
fake_term = types.ModuleType("term")
fake_term.ws_handshake = fake_term.ws_send = fake_term.ws_recv = lambda *args: None
with patch.dict(sys.modules, {"core": fake_core, "term": fake_term}):
    import live
engine, unl = live.engine, live.unl      # the instances live uses: patch.dict drops them from sys.modules on exit

LAB = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<lab name="t" id="00000000-0000-0000-0000-000000000000"><topology><nodes>
<node id="1" name="a" type="vpcs" template="vpcs" image="" ethernet="1" delay="0" icon="PC.svg" config="0" left="1" top="1"/>
<node id="3" name="b" type="vpcs" template="vpcs" image="" ethernet="1" delay="0" icon="PC.svg" config="0" left="1" top="1"/>
</nodes><networks/></topology></lab>"""

ICONS = {"Switch.svg": "x", "PC.svg": "x", "Router.png": "x"}
TPL = {
    "vpcs": {"type": "vpcs", "options": {
        "name": {"value": "VPC"}, "icon": {"value": "PC.svg", "list": ICONS}, "config": {"value": "0", "list": {"0": "None"}},
        "delay": {"value": 0}}},
    "viosl2": {"type": "qemu", "options": {
        "image": {"value": "viosl2-15.2", "list": ["viosl2-15.0", "viosl2-15.2"]},
        "name": {"value": "Switch"}, "icon": {"value": "Switch.svg", "list": ICONS}, "uuid": {"value": ""},
        "cpulimit": {"value": 1}, "cpu": {"value": 1}, "ram": {"value": 1024}, "ethernet": {"value": 8},
        "firstmac": {"value": ""}, "qemu_version": {"value": "2.4.0"}, "qemu_arch": {"value": "x86_64"},
        "qemu_nic": {"value": ""}, "qemu_options": {"value": "-machine type=pc"}, "config": {"value": "0"},
        "delay": {"value": 0}, "console": {"value": "telnet"}}},
    "iol": {"type": "iol", "options": {
        "image": {"value": "i1", "list": ["i1"]}, "name": {"value": "R"}, "icon": {"value": "Router.png"},
        "nvram": {"value": 1024}, "ram": {"value": 1024}, "ethernet": {"value": 1}, "serial": {"value": 0},
        "config": {"value": "0"}, "delay": {"value": 0}}},
    "docker": {"type": "docker", "options": {
        "image": {"value": "d1", "list": ["d1"]}, "name": {"value": "Dock"}, "icon": {"value": "PC.svg"},
        "ram": {"value": 1024}, "ethernet": {"value": 1}, "config": {"value": "0"}, "delay": {"value": 0}}},
    "linux": {"type": "qemu", "options": {
        "image": {"value": "l1", "list": ["l1"]}, "name": {"value": "Linux"}, "icon": {"value": "PC.svg"},
        "cpu": {"value": 1}, "ram": {"value": 2048}, "ethernet": {"value": 1}, "cpulimit": {"value": 1},
        "firstmac": {"value": ""}, "console": {"value": "vnc"}, "config": {"value": "0"}, "delay": {"value": 0}}},
    "vjunosevo": {"type": "dynamips", "options": {"name": {"value": "J"}}},
}


class AddNode(unittest.TestCase):
    def setUp(self):
        live._tpl_cache.clear()
        self.dir = tempfile.mkdtemp()
        path = os.path.join(self.dir, "t.yaml")
        with open(path, "w") as f:
            f.write(LAB)
        self.lab = engine.Lab(path)
        self.user = {"username": "u", "tenant": "2"}
        self.calls = []

    def tearDown(self):
        self.lab.flush()
        shutil.rmtree(self.dir, ignore_errors=True)

    def eve(self, path, cookie, method="GET", body=None):
        self.calls.append((method, path))
        if method == "GET":
            return {"data": TPL.get(path.rsplit("/", 1)[1])}
        return {"status": "success"}

    def add(self, **op):
        with patch.object(live.core, "eve", self.eve, create=True):
            ev = live.add_node(self.lab, op, self.user, "c")
        return ev, unl.view(self.lab.tree)["nodes"]

    def test_qemu_matches_eve_written_node(self):
        ev, nodes = self.add(template="viosl2", left=700, top=120)
        n = nodes[2]
        self.assertEqual(ev["op"]["ids"], [2])
        uuid = n.pop("uuid")
        self.assertEqual(len(uuid), 36)
        n.pop("interfaces")
        self.assertEqual(n, {"id": 2, "name": "Switch1", "type": "qemu", "template": "viosl2", "image": "viosl2-15.2",
            "console": "telnet", "cpu": "1", "cpulimit": "1", "ram": "1024", "ethernet": "8", "firstmac": "",
            "qemu_options": "-machine type=pc", "qemu_version": "2.4.0", "qemu_arch": "x86_64", "delay": "0",
            "icon": "Switch.svg", "config": "0", "left": 700, "top": 120})
        self.assertEqual(list(self.lab.tree.getroot().find("topology/nodes")[-1].attrib)[:5],
                         ["id", "name", "type", "template", "image"])
        self.assertEqual([c for c in self.calls if c[0] != "GET"], [])

    def test_a_new_device_never_boots_what_a_deleted_one_of_its_number_left(self):
        """Second pass 12-08, P-11: a device deleted and a new one added took its number and booted its saved config or
        disk. Its files are deleted first; when they cannot be, the add is refused with why, never a silent old boot."""
        wiped = []
        ctl = types.SimpleNamespace(desired=types.SimpleNamespace(keepers=lambda lab, n: ["m1"] if n == 2 else []),
                                    sync=types.SimpleNamespace(as_of=lambda lab, n: None, forget=lambda lab, n: wiped.append(("sync", n))),
                                    wipe_everywhere=lambda lab, n: wiped.append(("wipe", n)))
        cl = types.SimpleNamespace(CTL=ctl)
        with patch.object(live, "_cluster", lambda: cl), patch.object(live, "agent_holds", lambda lab, n: False):
            ev, nodes = self.add(template="vpcs")
            self.assertEqual((ev["op"]["ids"], wiped), ([2], [("wipe", 2), ("sync", 2)]))
            ctl.wipe_everywhere = lambda lab, n: "the agent on m1 does not answer"
            ctl.desired.keepers = lambda lab, n: ["m1"]               # number 4 has leftovers that cannot go now
            with self.assertRaisesRegex(live.Fail, "device number 4 .*does not answer"):
                self.add(template="vpcs")
        self.assertNotIn(4, unl.view(self.lab.tree)["nodes"])

    def test_a_deleted_or_reused_number_sets_its_snapshot_records_aside(self):
        """Final review 12-09, Opus 2: a deleted device's snapshot records stayed under its number, and a new device given
        it listed them and restored the old device's NVRAM or layer into itself."""
        aside = []
        snaps = types.ModuleType("snapshots")
        snaps.set_aside = lambda lab_id, n: aside.append(n)
        with patch.dict(sys.modules, {"snapshots": snaps}), patch.object(live, "_cluster", lambda: None), \
                patch.object(live, "remote_running", lambda lab: set()), \
                patch.object(live.engine, "get", lambda p: self.lab):
            live.do_op(self.lab.path, {"op": "delete_node", "id": 3}, self.user, "c")
            self.assertEqual(aside, [3])
            self.add(template="vpcs")
            self.assertEqual(aside, [3, 2])

    def test_vpcs_and_lowest_free_id(self):
        _, nodes = self.add(template="vpcs", left=480, top=240)
        n = nodes[2]
        n.pop("interfaces")
        self.assertEqual(n, {"id": 2, "name": "VPC1", "type": "vpcs", "template": "vpcs", "image": "", "ethernet": "1",
                             "delay": "0", "icon": "PC.svg", "config": "0", "left": 480, "top": 240})

    def test_iol_docker_and_firstmac(self):
        _, nodes = self.add(template="iol", left=5, top=6)
        self.assertEqual((nodes[2]["name"], nodes[2]["ethernet"], nodes[2]["serial"], nodes[2]["console"], nodes[2]["nvram"]),
                         ("R1", "1", "0", "", "1024"))
        _, nodes = self.add(template="docker", ethernet=0)
        self.assertEqual((nodes[4]["ethernet"], nodes[4]["ram"], "uuid" in nodes[4]), ("1", "1024", False))
        _, nodes = self.add(template="linux")
        self.assertEqual((nodes[5]["firstmac"], nodes[5]["console"]), ("00:50:02:00:05:00", "vnc"))

    def test_count_spreads_and_names(self):
        ev, nodes = self.add(template="vpcs", count=7, left=100, top=10)
        self.assertEqual(ev["op"]["ids"], [2, 4, 5, 6, 7, 8, 9])
        self.assertEqual([nodes[i]["name"] for i in (2, 9)], ["VPC1", "VPC7"])
        self.assertEqual([(nodes[i]["left"], nodes[i]["top"]) for i in (2, 4, 8, 9)], [(100, 10), (160, 10), (100, 90), (160, 90)])

    def test_a_new_device_gets_the_first_free_number(self):
        """Look row 74: two PCs added one after the other were both "VPC", and a built-in switch was "Node3"."""
        self.add(template="vpcs")
        _, nodes = self.add(template="vpcs")
        self.assertEqual([nodes[i]["name"] for i in (2, 4)], ["VPC1", "VPC2"])
        _, nodes = self.add(template="vpcs", name="VPC7")                            # a name asked for is kept
        self.assertEqual(nodes[5]["name"], "VPC7")
        self.assertEqual(live.new_names("VPC", ["vpc1", "VPC3", None], 3), ["VPC2", "VPC4", "VPC5"])
        self.assertEqual(live.new_names("vIOS-L2", [], 1), ["vIOS-L2-1"])
        self.assertEqual(live.new_names("My box (2)", [], 1), ["My-box-2-1"])
        self.assertEqual(live.new_names("", ["Node1"], 1), ["Node2"])
        self.assertEqual({live.l6f_switches.INFO[t]["stem"] for t in live.l6f_switches.TYPES}, {"SW", "HUB", "FRSW", "ATMSW"})

    def test_a_classic_icon_name_is_kept(self):
        """Cutover 12-10: twinax ships no Desktop.png, so a PC given that icon was saved as a router."""
        _, nodes = self.add(template="viosl2", icon="Desktop.png")
        self.assertEqual(nodes[2]["icon"], "Desktop.png")
        _, nodes = self.add(template="viosl2", icon="uploaded/acme/router-x.svg")       # an icon pack's: a duplicate lost it (recheck 8)
        self.assertEqual(nodes[4]["icon"], "uploaded/acme/router-x.svg")

    def test_a_spice_template_gives_a_spice_device(self):
        """12-14, LF-7: a template whose console is spice made a telnet device (the list had no spice)."""
        with patch.dict(TPL["linux"]["options"], {"console": {"value": "spice"}}):
            live._tpl_cache.clear()
            _, nodes = self.add(template="linux")
        self.assertEqual(nodes[2]["console"], "spice")

    def test_overrides_and_invalid_values(self):
        _, nodes = self.add(template="viosl2", name="bad name!", icon="../nope.png", image="../nope", ram=-1, cpu=0, ethernet=0,
                            left=-5, top=3)
        n = nodes[2]
        self.assertEqual((n["name"], n["icon"], n["image"], n["ram"], n["cpu"], n["ethernet"]),
                         ("Node2", "Router.png", "viosl2-15.2", "1024", "1", "4"))
        self.assertTrue(100 <= n["left"] <= 924)

    def test_a_named_image_that_is_not_installed_is_kept(self):
        """LF-19 (12-14): it was swapped for the newest installed one with nothing said; kept, "Missing images" lists it."""
        _, nodes = self.add(template="viosl2", image="viosl2-gone")
        self.assertEqual(nodes[2]["image"], "viosl2-gone")
        _, nodes = self.add(template="viosl2")                                       # none named: the template's own
        self.assertEqual(nodes[4]["image"], "viosl2-15.2")

    def test_event_and_reload_pushed_and_saved(self):
        seen = []
        engine.subscribe(self.lab.path, seen.append)
        ev, _ = self.add(template="vpcs")
        engine.unsubscribe(self.lab.path, seen.append)
        self.assertEqual([bool(e.get("reload")) for e in seen], [False, True])
        self.assertEqual(ev["v"], seen[0]["v"])
        with open(self.lab.path) as f:
            self.assertIn("name: VPC1", f.read())

    def test_template_cached(self):
        self.add(template="vpcs")
        self.add(template="vpcs")
        self.assertEqual(len([c for c in self.calls if c[0] == "GET"]), 1)

    def test_unmapped_type_asks_eve(self):
        posted = {}

        def eve(path, cookie, method="GET", body=None):
            if method == "GET":
                return {"data": TPL["vjunosevo"]}
            posted.update(body)
            with open(self.lab.path) as f:
                text = f.read().replace("</nodes>", '<node id="2" name="J2" type="dynamips"/></nodes>')
            with open(self.lab.path, "w") as f:
                f.write(text)
            os.utime(self.lab.path, (1, 1))
            return {"status": "success"}

        with patch.object(live.core, "eve", eve, create=True), self.assertLogs(level="WARNING") as lg:
            ev = live.add_node(self.lab, {"template": "vjunosevo"}, self.user, "c")
        self.assertEqual(posted["template"], "vjunosevo")
        self.assertEqual(ev["op"]["ids"], [2])
        self.assertIn("asking the template route", lg.output[0])

    def test_a_default_image_not_listed_falls_to_the_newest_release(self):
        """Second reader 12-23: the fallback was the last of a list sorted as text, viosl2-15.9 after viosl2-15.10."""
        tpl = {**TPL["viosl2"], "options": {**TPL["viosl2"]["options"],
                                             "image": {"value": "gone", "list": sorted(["viosl2-15.10", "viosl2-15.6", "viosl2-15.9"])}}}
        self.assertEqual(live.build_nodes("viosl2", tpl, {"count": 1}, set(), 2)[0]["image"], "viosl2-15.10")

    def test_id_over_limit_asks_eve(self):
        nodes = unl.view(self.lab.tree)["nodes"]
        self.assertIsNone(live.build_nodes("vpcs", TPL["vpcs"], {"count": 256}, set(nodes), 2))        # past 255 (A2: was 127)
        self.assertEqual(len(live.build_nodes("vpcs", TPL["vpcs"], {"count": 200}, set(nodes), 2)), 200)

    def test_replay_refuses_taken_id(self):
        with self.assertRaises(unl.OpError):
            unl.apply(self.lab.tree, {"op": "add_node", "nodes": [{"id": 1, "name": "x"}]})


class DeviceNote(unittest.TestCase):
    def test_a_parked_device_says_so_in_the_device_list(self):
        """vQFX parked 12-09 (owner): a definition's or bundle's note reaches its device-list row; others carry none."""
        listed = {"data": {"vqfxre": "vQFX-RE", "vqfxpair": "vQFX", "viosl2": "vIOS-L2"}}
        info = {"vqfxre": {"type": "qemu", "icon": "", "note": "Not yet supported: x"}, "viosl2": {"type": "qemu", "icon": "", "note": ""}}
        st = types.SimpleNamespace(templates=lambda: info, custom_list=lambda: [], category_of=lambda i: "x")
        sw = types.SimpleNamespace(device_rows=lambda: [])
        with patch.dict(sys.modules, {"store": st, "l6f_switches": sw}), patch.object(live.core, "eve", lambda *a: listed, create=True), \
                patch.object(live, "l6f_switches", sw, create=True):
            rows = {r["template"]: r["note"] for r in live.r_devices(types.SimpleNamespace(cookie=None))}
        self.assertEqual(rows["vqfxre"], "Not yet supported: x")
        self.assertTrue(rows["vqfxpair"].startswith("Not yet supported"))      # the one-device vQFX (l6d_multivm.BUNDLES)
        self.assertEqual(rows["viosl2"], "")


if __name__ == "__main__":
    unittest.main()


class SavedState(unittest.TestCase):
    def test_a_vpcs_config_and_day0s_mark_are_saved_state(self):
        """Antigravity 10: the rule behind "a device left files here" missed VPCS's startup.vpc and day-0's done mark, so
        a new device given the number booted with the old one's settings and without its own day-0."""
        import clusterspec
        for f, held in (("startup.vpc", True), (".day0-done", True), ("NETMAP", False), ("wrapper.txt", False)):
            d = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, d, True)
            open(os.path.join(d, f), "w").close()
            self.assertEqual(clusterspec.holds_files(d), held, f)

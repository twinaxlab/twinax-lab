"""core.topology_import against a fake EVE that behaves as the real one: a hidden network (visibility 0: a direct
device-to-device link) that nothing is wired to is dropped at the next write of the lab. Before (p6 proofs,
2026-11-29): the import made the hidden network, then the first node's write dropped it, and every direct link of the
imported lab was lost (both PCs on network 0) with "success" answered."""
import importlib.util, json, os, sys, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
spec = importlib.util.spec_from_file_location("topology_import_core", os.path.join(HERE, "..", "..", "core.py"))
core = importlib.util.module_from_spec(spec)
with patch("os.makedirs"):                                # its data folders are the server's
    spec.loader.exec_module(core)


class FakeEve:
    def __init__(self, fail_put=False):
        self.nets, self.nodes, self.fail_put = {}, {}, fail_put

    def _prune(self):                     # EVE: an empty hidden network goes away when the lab is written
        used = {v for n in self.nodes.values() for v in n["ifaces"].values()}
        for i in [i for i, n in self.nets.items() if str(n.get("visibility")) == "0" and i not in used]:
            del self.nets[i]

    def __call__(self, path, cookie, method="GET", body=None):
        if path == "/api/labs" and method == "POST":
            return {"status": "success"}
        if path.endswith("/networks") and method == "POST":
            i = len(self.nets) + 1
            self.nets[i] = dict(body)
            return {"status": "success", "data": {"id": i}}
        if "/networks/" in path and method == "PUT":
            i = int(path.rsplit("/", 1)[1])
            if i not in self.nets:
                return {"status": "fail", "message": "no such network"}
            self.nets[i].update(body)
            self._prune()
            return {"status": "success"}
        if path.endswith("/nodes") and method == "POST":
            i = len(self.nodes) + 1
            self.nodes[i] = {"name": body.get("name"), "ifaces": {}}
            self._prune()
            return {"status": "success", "data": {"id": i}}
        if path.endswith("/interfaces") and method == "PUT":
            if self.fail_put:
                return {"status": "fail", "message": "interface busy"}
            i = int(path.split("/nodes/")[1].split("/")[0])
            if all(":" in str(v) for v in body.values()):        # a serial cable: "node:interface"
                self.nodes[i].setdefault("serial", {}).update(body)
                return {"status": "success"}
            if any(int(v) not in self.nets for v in body.values()):
                return {"status": "fail", "message": "no such network"}
            self.nodes[i]["ifaces"].update({k: int(v) for k, v in body.items()})
            self._prune()
            return {"status": "success"}
        return {"status": "success"}


TOPO = {"networks": [{"name": "c1", "type": "bridge", "visibility": "0"}],
        "nodes": [{"name": "PC1", "type": "vpcs", "interfaces": {"0": "c1"}}, {"name": "PC2", "type": "vpcs", "interfaces": {"0": "c1"}}]}


class HiddenLinks(unittest.TestCase):
    def run_import(self, fake):
        free = types.SimpleNamespace(decide=lambda *a: (True, ""))
        with patch.object(core, "eve", fake), patch.object(core.os.path, "isfile", lambda p: False), \
                patch.dict(sys.modules, {"policy": free}):
            return core.topology_import({"name": "u"}, "cookie", {"path": "/", "name": "t", "topology": TOPO})

    def test_a_name_with_a_dot_is_imported(self):
        """C1-01: the import refused "v1.2", a name every other way of naming a lab allows."""
        fake = FakeEve()
        with patch.object(core, "eve", fake), patch.object(core.os.path, "isfile", lambda p: False), \
                patch.dict(sys.modules, {"policy": types.SimpleNamespace(decide=lambda *a: (True, ""))}):
            core.topology_import({"name": "u"}, "cookie", {"path": "/", "name": "v1.2", "topology": TOPO})

    def test_a_direct_link_keeps_both_ends_and_its_hidden_visibility(self):
        fake = FakeEve()
        self.run_import(fake)
        self.assertEqual(list(fake.nets), [1])
        self.assertEqual(str(fake.nets[1]["visibility"]), "0")
        self.assertEqual([n["ifaces"] for n in fake.nodes.values()], [{"0": 1}, {"0": 1}])

    def test_two_networks_of_one_name_keep_their_own_cables(self):
        """Final audit B-10: every cable went to the last one. A file from before carries names only and still comes in."""
        fake = FakeEve()
        topo = {"networks": [{"id": "4", "name": "Switch", "type": "bridge", "visibility": "1"}, {"id": "7", "name": "Switch", "type": "bridge", "visibility": "1"}],
                "nodes": [{"name": f"PC{k}", "type": "vpcs", "interfaces": {"0": "Switch"}, "interface_networks": {"0": net}} for k, net in ((1, "4"), (2, "7"))]}
        with patch.dict(TOPO, topo, clear=True):
            self.run_import(fake)
        self.assertEqual(([n["ifaces"] for n in fake.nodes.values()], [sorted(n) for n in fake.nets.values()][0].count("id")), ([{"0": 1}, {"0": 2}], 0))

    def test_a_file_edited_by_hand_is_wired_as_it_now_says(self):
        """Second reader 12-26, 4: the numbers beside the names won, so the cable stayed on the old network."""
        fake = FakeEve()
        topo = {"networks": [{"id": "4", "name": "LAN1", "type": "bridge", "visibility": "1"}, {"id": "7", "name": "LAN2", "type": "bridge", "visibility": "1"}],
                "nodes": [{"name": "PC1", "type": "vpcs", "interfaces": {"0": "LAN2"}, "interface_networks": {"0": "4", "1": "4"}}]}
        with patch.dict(TOPO, topo, clear=True):
            self.run_import(fake)
        self.assertEqual([n["ifaces"] for n in fake.nodes.values()], [{"0": 2}])

    def test_wiring_that_fails_is_never_answered_as_success(self):
        with self.assertRaises(core.Fail):
            self.run_import(FakeEve(fail_put=True))


class Replace(unittest.TestCase):
    """Review round 2 of audit M-14 (12-04): replace named the lab by path + name, past the dispatcher's folder check: a
    locked editor stopped another folder's devices and dropped its cluster state, even when EVE refused the delete."""
    def test_a_locked_user_is_refused_before_anything_stops(self):
        locked = types.SimpleNamespace(decide=lambda user, folder, tenant, method, path, body: (path.startswith("/api/labs/alice/"), "own folder only"))
        stops = []
        labs = types.SimpleNamespace(summary=lambda p: {"id": "x"}, id_elsewhere=lambda i, p: False, stop_devices=stops.append, forget_lab=stops.append)
        with patch.dict(sys.modules, {"policy": locked, "labs": labs}), patch.object(core, "eve", FakeEve()), \
                patch.object(core.os.path, "isfile", lambda p: True):
            with self.assertRaises(core.Fail) as e:
                core.topology_import({"username": "alice", "folder": "/alice"}, "c", {"path": "/bob", "name": "x", "replace": True, "topology": {}})
        self.assertEqual(e.exception.code, 403)
        self.assertEqual(stops, [])

    def test_a_refused_delete_forgets_nothing(self):
        free = types.SimpleNamespace(decide=lambda *a: (True, ""))
        forgot = []
        labs = types.SimpleNamespace(summary=lambda p: {"id": "x"}, id_elsewhere=lambda i, p: False, stop_devices=lambda p: None, forget_lab=forgot.append)
        refuse = lambda path, cookie, method="GET", body=None: {"status": "fail", "message": "not allowed"}
        with patch.dict(sys.modules, {"policy": free, "labs": labs}), patch.object(core, "eve", refuse), \
                patch.object(core.os.path, "isfile", lambda p: True):
            with self.assertRaises(core.Fail):
                core.topology_import({"username": "u"}, "c", {"path": "/", "name": "x", "replace": True, "topology": {}})
        self.assertEqual(forgot, [])


LAB = """<?xml version="1.0"?>
<lab name="ser" id="11111111-2222-4333-8444-555555555555" version="3" author="ann" scripttimeout="120" lock="1">
<description>two routers</description><body>&lt;p&gt;read me&lt;/p&gt;</body>
<topology><nodes>
<node id="1" name="R1" type="iol" template="iol" serial="1"><interface id="16" type="serial" remote_id="3" remote_if="17"/></node>
<node id="2" name="SW" type="ethswitch" template="ethswitch" ethernet="4" switchports="1=trunk 10,20"/>
<node id="3" name="R2" type="iol" template="iol" serial="1"><interface id="17" type="serial" remote_id="1" remote_if="16"/></node>
</nodes><networks/></topology></lab>"""


class RoundTrip(unittest.TestCase):
    """Audit 12-13, C1-11: File > Export lab file wrote no serial cable, no lab details and no switch settings, and the
    import of that file said "imported" with all three gone."""

    def test_serial_cables_switch_settings_and_lab_details_come_back(self):
        import tempfile
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "ser.yaml"), "w") as f:
            f.write(LAB)
        with patch.object(core, "LABS", d), patch.object(core, "need_lab", lambda u: "/ser.yaml"), \
                patch.dict(sys.modules, {"day0files": None}):
            topo = core.topology_export({"name": "u"}, "c")
        self.assertEqual(topo["nodes"][0]["serials"], {"16": [2, "17"]})
        self.assertEqual(topo["nodes"][1]["switch"], {"switchports": "1=trunk 10,20"})
        self.assertEqual({k: topo["meta"][k] for k in ("author", "version", "scripttimeout", "lock")},
                         {"author": "ann", "version": "3", "scripttimeout": "120", "lock": "1"})
        fake, applied = FakeEve(), []
        doc = types.SimpleNamespace(apply=lambda op, by: applied.append(op))
        with patch.object(core, "eve", fake), patch.object(core.os.path, "isfile", lambda p: False), \
                patch.dict(sys.modules, {"policy": types.SimpleNamespace(decide=lambda *a: (True, "")),
                                         "engine": types.SimpleNamespace(get=lambda p: doc)}):
            core.topology_import({"name": "u", "username": "u"}, "cookie", {"path": "/", "name": "back", "topology": topo})
        self.assertEqual(fake.nodes[1].get("serial"), {"16": "3:17"})                     # once, from its lower end
        self.assertNotIn("serial", fake.nodes[3])
        self.assertEqual(applied[0], {"op": "set_switch", "id": 2, "attrs": {"switchports": "1=trunk 10,20"}})
        self.assertEqual(applied[-1]["op"], "set_meta")
        self.assertEqual(applied[-1]["attrs"]["lock"], "1")
        self.assertIn("read me", applied[-1]["attrs"]["body"])


from test_eveapi_api import Base                                                                     # noqa: E402

UUID = "11111111-2222-4333-8444-555555555555"
MIXED = f"""<?xml version="1.0"?>
<lab name="mix" id="{UUID}" version="1"><topology><nodes>
<node id="1" name="R1" type="dynamips" template="c7200" image="" ram="256" nvram="128" idlepc="0x0"><slot id="1" module="PA-8T"/>
 <interface id="0" name="fa0/0" type="ethernet" network_id="1"/><interface id="16" name="s1/0" type="serial" remote_id="2" remote_if="17"/>
 <interface id="18" name="s1/2" type="serial" remote_id="4" remote_if="5"/></node>
<node id="2" name="R2" type="dynamips" template="c7200" image="" ram="256" nvram="128" idlepc="0x0" slot1="PA-8T">
 <interface id="17" name="s1/1" type="serial" remote_id="1" remote_if="16"/></node>
<node id="3" name="SW" type="ethswitch" template="ethswitch" ethernet="12" switchports="1=trunk 10,20 native 1">
 <interface id="11" name="e11" type="ethernet" network_id="1"/></node>
<node id="4" name="FR" type="frswitch" template="frswitch" serial="6" ethernet="0">
 <interface id="5" name="s5" type="serial" remote_id="1" remote_if="18"/></node>
<node id="5" name="HUB" type="ethhub" template="ethhub" ethernet="4"/>
<node id="6" name="ATM" type="atmswitch" template="atmswitch" serial="4" ethernet="0"/>
</nodes><networks><network id="1" type="bridge" name="c1" visibility="0" left="1" top="2"/></networks></topology></lab>"""


ROUTERS = f"""<?xml version="1.0"?>
<lab name="two" id="{UUID}" version="1"><topology><nodes>
<node id="1" name="R1" type="dynamips" template="c7200" image="" ram="256" nvram="128" idlepc="0x0"><slot id="1" module="PA-8T"/>
 <interface id="16" name="s1/0" type="serial" remote_id="2" remote_if="17"/></node>
<node id="2" name="R2" type="dynamips" template="c7200" image="" ram="256" nvram="128" idlepc="0x0" slot1="PA-8T">
 <interface id="17" name="s1/1" type="serial" remote_id="1" remote_if="16"/></node>
</nodes><networks/></topology></lab>"""


NETLAB = """\
name: routed
module: [ ospf ]
defaults:
  device: iol
nodes:
  r1:
  r2:
  h1:
    device: linux
  h2:
    device: linux
  lone:
  f1:
    device: frr
links:
- r1-r2
- r2-f1
- h1-r1
- h2-r2
- lone
"""


class RealRoundTrip(Base):
    """Duet's round 3 (B1-N2, C1-N1, C1-11): the import of an exported lab through the real API and the real engine. The stand-in
    above took what the API refuses: a built-in switch, and a cable on a port the router's module gives."""

    def setUp(self):
        super().setUp()
        self.admin()
        import engine
        self.engine = engine
        self.be._definitions = lambda: self.be.__class__._definitions(self.be)          # the real families
        self.be.icon_ok = lambda n: True
        self.who = {"username": "admin", "tenant": "0", "folder": "/"}
        for p in (patch.object(core, "LABS", self.labs), patch.object(core, "eve", self.eve),
                  patch.dict(sys.modules, {"policy": types.SimpleNamespace(decide=lambda *a: (True, ""))})):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(engine.forget_all)
        import day0files, devtypes
        own = types.SimpleNamespace(devtypes=devtypes, STORE=devtypes.Store(os.path.join(self.data, "engine"), shipped_dir=os.path.join(os.path.dirname(devtypes.__file__), "devtypes")))
        p = patch.dict(sys.modules, {"enginetypes": own, "core": core})
        p.start()
        self.addCleanup(p.stop)
        self.day0 = day0files.Store(os.path.join(self.data, "day0"))

    def eve(self, path, cookie, method="GET", body=None):
        return self.ask(method, path, body)[1]

    def export(self, text, name="mix"):
        self.lab(name, text)
        with patch.object(core, "need_lab", lambda u: f"/{name}.yaml"):
            return core.topology_export(self.who, "c")

    def load(self, topo, name="back"):
        got = core.topology_import(self.who, "c", {"path": "/", "name": name, "topology": topo})
        self.engine.get(os.path.join(self.labs, name + ".yaml")).flush()
        with open(os.path.join(self.labs, name + ".yaml"), encoding="utf-8") as f:
            return got, core.labstore.parse(f.read()).tree.getroot()

    def test_a_cloud_comes_in_from_another_platforms_file_and_from_our_own_export(self):
        """Duet V-46: a Cisco Modeling Labs file with an external connector, and any lab with a NAT cloud exported as JSON, was refused whole."""
        cml = ("lab: {title: x, version: 0.2.0}\nnodes:\n- {id: n0, label: a, node_definition: alpine, x: 0, y: 0, interfaces: [{id: i0, label: eth0, slot: 0, type: physical}]}\n"
               "- {id: n1, label: ext, node_definition: external_connector, x: 9, y: 9, interfaces: [{id: i0, label: port, slot: 0, type: physical}]}\n"
               "links:\n- {id: l0, n1: n0, i1: i0, n2: n1, i2: i0}\n")
        got = core.topology_import(self.who, "c", {"path": "/", "name": "cml", "file": cml})
        self.engine.get(os.path.join(self.labs, "cml.yaml")).flush()
        with open(os.path.join(self.labs, "cml.yaml"), encoding="utf-8") as f:
            text = f.read()
        self.assertEqual([n.get("type") for n in core.labstore.parse(text).tree.getroot().iter("network")], ["nat"], got)
        for i, cloud in enumerate(("nat", "card:eth0", "private:3", "lan:203.0.113.0-24")):
            _, root = self.load({"name": "c", "networks": [{"id": 1, "name": "out", "type": cloud, "visibility": 1}], "nodes": []}, f"back{i}")
            self.assertEqual([n.get("type") for n in root.iter("network")], [cloud])
        with self.assertRaises(core.Fail):
            self.load({"name": "c", "networks": [{"id": 1, "name": "out", "type": "no such", "visibility": 1}], "nodes": []}, "bad")

    def test_routers_with_modules_and_built_in_switches_come_back_with_every_cable(self):
        topo = self.export(MIXED)
        got, root = self.load(topo)
        self.assertEqual([n["name"] for n in got["nodes"]], ["R1", "R2", "SW", "FR", "HUB", "ATM"])
        want = core.labstore.parse(MIXED).tree.getroot()

        def shape(r):
            names = {n.get("id"): n.get("name") for n in r.iter("node")}
            nets = {n.get("id"): (n.get("name"), n.get("visibility")) for n in r.iter("network")}
            out = {}
            for n in r.iter("node"):
                slots = {k[4:]: v for k, v in n.attrib.items() if k.startswith("slot")}
                slots.update({s.get("id"): s.get("module") for s in n.findall("slot")})
                out[n.get("name")] = (n.get("type"), n.get("template"), n.get("ethernet") or "0", n.get("serial") or "0",
                                      n.get("switchports"), {k: v for k, v in slots.items() if v},
                                      sorted((i.get("id"), i.get("name"), i.get("type"), nets.get(i.get("network_id")),
                                              names.get(i.get("remote_id")), i.get("remote_if")) for i in n.iter("interface")))
            return out
        self.assertEqual(shape(root), shape(want))

    def test_two_routers_joined_by_a_serial_module_come_back_joined(self):
        topo = self.export(ROUTERS)
        root = self.load(topo)[1]
        self.assertEqual([(i.get("name"), i.get("remote_id"), i.get("remote_if")) for i in root.iter("interface")],
                         [("s1/0", "2", "17"), ("s1/1", "1", "16")])

    def test_startup_configs_come_back_and_what_a_json_file_has_no_place_for_is_said(self):
        """Duet B-211: the file held the flag "boots from its config" and not the config; nothing said so."""
        import unl
        tree = core.labstore.parse(ROUTERS).tree
        ids = [int(n.get("id")) for n in tree.getroot().iter("node")]
        for nid, op in ((ids[0], {"config": "hostname \u00e9t\u00e9\n", "boot_from_saved": True}), (ids[1], {"config": "kept, not booted from\n", "boot_from_saved": False})):
            unl.apply(tree, {"op": "set_config", "node": nid, **op})
        with patch("labfile.beside", lambda *a: {"day0": {}}):
            topo = self.export(core.labstore.text(tree))
        self.assertNotIn("notes", topo)
        root = self.load(json.loads(json.dumps(topo)))[1]
        back = core.labstore.parse(open(os.path.join(self.labs, "back.yaml"), encoding="utf-8").read()).tree
        self.assertEqual([(unl.startup_config(back, n.get("id")), n.get("config") or "0") for n in root.iter("node")],
                         [("hostname \u00e9t\u00e9\n", "1"), ("kept, not booted from\n", "0")])
        with patch("labfile.beside", lambda *a: {"workbook": {"checks": []}}):
            topo = self.export(core.labstore.text(tree), "more")
        self.assertIn("workbook", topo["notes"][0])
        self.assertEqual(self.load(topo, "third")[0]["left_out"], topo["notes"])

    def test_an_export_of_the_import_is_the_same_file(self):
        topo = self.export(MIXED)
        self.load(topo)
        with patch.object(core, "need_lab", lambda u: "/back.yaml"):
            again = core.topology_export(self.who, "c")
        for k in ("networks", "nodes"):
            self.assertEqual([{a: b for a, b in n.items() if a not in DEFAULTS} for n in again[k]],
                             [{a: b for a, b in n.items() if a not in DEFAULTS} for n in topo[k]])

    def test_a_declared_lab_is_made_then_changed_to_what_its_file_says(self):
        """F30: the first apply makes the lab from its file; the next ones change it to match, by the canvas's own edits."""
        import declare
        text = MIXED
        first = lambda t, dry=False: declare.apply(types.SimpleNamespace(user=self.who, cookie="c", body={"lab": "/decl.yaml", "file": t, "dry": dry}))
        self.assertEqual(first(text, dry=True), {"lab": "/decl.yaml", "made": False, "plan": ["make the lab decl from the file"]})
        self.assertFalse(os.path.exists(os.path.join(self.labs, "decl.yaml")))
        self.assertTrue(first(text)["made"])
        path = os.path.join(self.labs, "decl.yaml")
        self.engine.get(path).flush()
        lab_id = core.labstore.id_of(path)
        self.assertEqual(first(text), {"lab": "/decl.yaml", "made": False, "plan": [], "done": True})   # the same file: nothing
        want = core.labstore.parse(text).tree
        n = next(n for n in want.getroot().iter("node") if n.get("name") == "R2")
        n.set("left", str(int(n.get("left") or 0) + 40))
        got = first(core.labstore.text(want))
        self.assertEqual(got["plan"], ["change R2: left"])
        self.engine.get(path).flush()
        after = core.labstore.parse(open(path, encoding="utf-8").read()).tree
        self.assertEqual(next(x for x in after.getroot().iter("node") if x.get("name") == "R2").get("left"), n.get("left"))
        self.assertEqual(core.labstore.id_of(path), lab_id)                              # the same lab: its id kept

    def netlab(self, text=NETLAB, name="routed", **more):
        """A netlab file in through the real API, twinax's planner included (review of ar28e, 9) -> (the answer, {device: config})."""
        folder = lambda what: ["L3-ADV.bin"] if what == "iol" else []
        with patch.dict(sys.modules, {"core": core}):
            import day0, day0files, events
            with patch.object(self.be, "_folder", folder), patch("eveapi.default", lambda: self.be), patch.object(day0files, "store", lambda: self.day0), \
                    patch.object(day0, "core", core), patch.object(events, "record", lambda *a: None):
                got = core.topology_import(self.who, "c", {"path": "/", "name": name, "file": text, **more})
        self.engine.flush_all()
        root = core.labstore.tree(os.path.join(self.labs, name + ".yaml")).getroot()
        import unl
        tree = core.labstore.tree(os.path.join(self.labs, name + ".yaml"))
        return got, {n.get("name"): unl.startup_config(tree, int(n.get("id"))) for n in root.iter("node") if n.get("config") == "1"}

    def test_a_netlab_file_comes_in_addressed_and_routed(self):
        got, configs = self.netlab()
        self.assertEqual(set(configs), {"r1", "r2", "h1", "h2", "lone"})
        text = {k: v.decode() if isinstance(v, bytes) else v for k, v in configs.items()}
        import day0
        ids, lab_id = {n["name"]: n["id"] for n in got["nodes"]}, core.labstore.tree(os.path.join(self.labs, "routed.yaml")).getroot().get("id")
        text["f1"] = self.day0.texts(lab_id, ids["f1"])["frr.conf"]                          # its own file, not a startup config
        with patch.object(day0, "core", core), patch.dict(sys.modules, {"day0files": types.SimpleNamespace(store=lambda: self.day0)}):
            state = lambda: day0.startup_state("/routed.yaml", "c", {str(ids["f1"]): {"template": "frr"}}, lab_id)
            self.assertEqual(state(), {ids["f1"]: False})                                    # a new plan may replace the last one
            self.day0.put(lab_id, ids["f1"], {"day0": {"files": [{"name": "frr.conf", "how": "file"}]}}, "frr.conf", "mine\n")
            self.assertEqual(state(), {ids["f1"]: True})                                     # never the user's own
        self.assertIn("interface e0/0", text["r1"])
        self.assertIn(" ip address 10.1.0.1 255.255.255.252", text["r1"])
        self.assertIn("router ospf 1", text["r1"])
        self.assertIn(" ip address 10.1.0.2 255.255.255.252", text["r2"])
        self.assertIn("interface eth0\n description to r2 e0/1\n ip address 10.1.0.6/30\n no shutdown\n", text["f1"])
        self.assertIn("router ospf\n ospf router-id 0.0.0.6\n network 10.1.0.4/30 area 0\n", text["f1"])
        self.assertRegex(text["h1"], r"ip 172\.16\.\d+\.2/24 172\.16\.\d+\.1")
        self.assertTrue(any(x.startswith("lone e0/0") and "no address" in x for x in got["left_out"]), got["left_out"])

    def test_a_netlab_file_the_planner_refuses_leaves_nothing_and_replace_keeps_the_old_lab(self):
        with self.assertRaisesRegex(core.Fail, "too small"):
            self.netlab(NETLAB + "addressing:\n  p2p: 10.0.0.0/31\n")
        time.sleep(1.2)
        self.assertEqual([f for f in os.listdir(self.labs) if not f.startswith(".")], [])
        self.netlab()
        path = os.path.join(self.labs, "routed.yaml")
        was = open(path, encoding="utf-8").read()
        with self.assertRaisesRegex(core.Fail, "here already"):
            self.netlab()
        with patch.object(__import__("labs"), "stop_devices", lambda p: None), patch.object(__import__("labs"), "forget_lab", lambda i: None):
            with self.assertRaisesRegex(core.Fail, "too small"):
                self.netlab(NETLAB + "addressing:\n  p2p: 10.0.0.0/31\n", replace=True)
            self.assertEqual(open(path, encoding="utf-8").read(), was)
            self.assertEqual(self.netlab(replace=True)[0]["lab"], "/routed.yaml")
        with self.assertRaisesRegex(Exception, "This is not a twinax lab file"):               # not text at all
            core.topology_import(self.who, "c", {"path": "/", "name": "x", "file": {"nodes": []}})

    def test_a_cml_lab_comes_in_with_its_configs_and_says_what_stays_out(self):
        """Release order G step 2: a CML file through the real import, its startup configs written to the devices."""
        cml = ("lab:\n  title: from cml\n  version: 0.3.0\n  notes: keep\nlinks:\n  - id: l0\n    n1: n0\n    n2: n1\n    i1: i0\n    i2: i0\n"
               "nodes:\n  - id: n0\n    label: R1\n    node_definition: iol-xe\n    x: 0\n    y: 0\n    configuration: |-\n      hostname R1\n      end\n"
               "    interfaces:\n      - id: i0\n        label: Ethernet0/0\n        type: physical\n"
               "  - id: n1\n    label: R2\n    node_definition: iol-xe\n    x: 200\n    y: 0\n    configuration: ''\n"
               "    interfaces:\n      - id: i0\n        label: Ethernet0/0\n        type: physical\n"
               "  - id: n2\n    label: weird\n    node_definition: nothing-here\n    x: 0\n    y: 100\n    configuration: ''\n    interfaces: []\n")
        got, configs = self.netlab(cml, name="fromcml")
        text = {k: v.decode() if isinstance(v, bytes) else v for k, v in configs.items()}
        self.assertEqual(text, {"R1": "hostname R1\nend"})
        self.assertEqual(sorted(n["name"] for n in got["nodes"]), ["R1", "R2"])
        self.assertIn("weird was not brought: twinax has no device for CML's nothing-here", got["left_out"])
        self.assertIn("its notes were not brought: they are in the file", got["left_out"])

    def test_a_lab_goes_out_to_each_tool_by_its_route(self):
        import base64
        import moveout
        self.netlab()
        with patch.object(moveout.core, "LABS", self.labs), patch.object(moveout.core, "need_lab", lambda u: "/routed.yaml"):
            for as_, end in (("gns3", ".gns3project"), ("containerlab", ".clab.yml"), ("netlab", ".netlab.yml")):
                d = moveout.r_out(types.SimpleNamespace(user=self.who, q={"as": as_}))
                self.assertEqual(d["name"], "routed" + end)
                self.assertTrue(base64.b64decode(d["data"]) and d["notes"])
            with self.assertRaisesRegex(Exception, "as must be"):
                moveout.r_out(types.SimpleNamespace(user=self.who, q={}))

    def fails_and_leaves_nothing(self, topo):
        with self.assertRaises(Exception):
            self.load(topo)
        time.sleep(1.2)                                                                 # past the engine's own save
        self.assertEqual(sorted(f for f in os.listdir(self.labs) if not f.startswith(".")), ["mix.yaml"])

    def test_a_lab_with_twinaxs_own_types_goes_out_and_comes_back(self):
        """An FRR router or a DNS server is no family of the API: the import of one's own export refused it (12-20)."""
        text = f"""<lab name="own" id="{UUID}" version="1"><topology><nodes><node id="1" name="F" type="docker" template="frr" image="quay.io/frrouting/frr:10.2.1" ethernet="4" ram="256"/>
<node id="2" name="D" type="docker" template="svc-dns" image="twinax/svc-dns:1" ethernet="1" ram="64"/></nodes><networks/></topology></lab>"""
        root = self.load(self.export(text, "own"))[1]
        self.assertEqual([(n.get("template"), n.get("image"), n.get("ethernet"), n.get("ram")) for n in root.iter("node")],
                         [("frr", "quay.io/frrouting/frr:10.2.1", "4", "256"), ("svc-dns", "twinax/svc-dns:1", "1", "64")])
        with self.assertRaisesRegex(core.Fail, "20022"):
            self.load({"name": "x", "networks": [], "nodes": [{"name": "x", "type": "docker", "template": "nosuch"}]}, "x")
        bare = self.load({"name": "y", "networks": [], "nodes": [{"name": "F", "type": "docker", "template": "frr"}]}, "y")[1].find(".//node")
        self.assertEqual((bare.get("ethernet"), bare.get("ram")), ("4", "256"))              # no sizes named: its type's

    def test_an_import_that_fails_leaves_no_lab_and_the_next_try_works(self):
        topo = self.export(ROUTERS)
        bad = {**topo, "nodes": [dict(n) for n in topo["nodes"]]}
        bad["nodes"][0].pop("slot1", None)                                              # the port of its cable is not there
        self.fails_and_leaves_nothing(bad)
        self.fails_and_leaves_nothing({**topo, "nodes": ["not a device"]})
        self.load({**topo, "nodes": [{k: v for k, v in n.items() if k != "serials"} for n in topo["nodes"]]})

    def test_a_file_of_the_wrong_shape_is_refused_with_what_is_wrong(self):
        topo = self.export(ROUTERS)
        one = topo["nodes"][0]
        with self.assertRaises(core.Fail) as e:                       # its name a number, none given beside it (Automation, the box left empty)
            core.topology_import({"username": "t"}, "", {"path": "/", "topology": {**topo, "name": 5}})
        self.assertIn("name must be text", e.exception.msg)
        for bad, said in ((["x"], "not an object"), ({**topo, "nodes": {"a": 1}}, "nodes must be a list"), ({**topo, "nodes": ["no"]}, "device 1"),
                          ({**topo, "networks": [5]}, "network 1"), ({**topo, "nodes": [{**one, "interfaces": ["net"]}]}, "interfaces of " + one["name"]),
                          ({**topo, "nodes": [{**one, "interfaces": {"0": ["net"]}}]}, "interfaces of "), ({**topo, "nodes": [{**one, "serials": [1]}]}, "serials of ")):
            with self.assertRaises(core.Fail) as e:
                core.topology_import({"username": "t"}, "", {"path": "/", "name": "odd", "topology": bad})
            self.assertEqual(e.exception.code, 400)
            self.assertIn(said, e.exception.msg)
        self.assertEqual(sorted(f for f in os.listdir(self.labs) if not f.startswith(".")), ["mix.yaml"])

    def test_an_import_whose_last_step_fails_leaves_no_lab_either(self):
        """The settings go in through the live engine, whose own later save must not bring the dropped file back."""
        topo = self.export(MIXED)
        self.fails_and_leaves_nothing({**topo, "nodes": [{**n, **({"switch": {"switchports": "1=nonsense"}} if n["name"] == "SW" else {})}
                                                         for n in topo["nodes"]]})
        self.fails_and_leaves_nothing({**topo, "meta": {"scripttimeout": "x" * 9}})
        self.load(topo)

    def test_an_import_onto_a_lab_that_is_there_leaves_it_alone(self):
        topo = self.export(MIXED)
        before = open(os.path.join(self.labs, "mix.yaml"), encoding="utf-8").read()
        with self.assertRaises(core.Fail):
            core.topology_import(self.who, "c", {"path": "/", "name": "mix", "topology": topo})
        self.assertEqual(open(os.path.join(self.labs, "mix.yaml"), encoding="utf-8").read(), before)

    def real_labs(self):
        """The app's own labs module over this core and the real engine; -> (module, what it stopped, what it forgot)."""
        stopped, forgot = [], []
        with patch.dict(sys.modules, {"core": core, "live": types.SimpleNamespace(), "store": types.ModuleType("store")}):
            spec = importlib.util.spec_from_file_location("labs_import_test", os.path.join(HERE, "..", "..", "labs.py"))
            labs = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(labs)
        for p in (patch.object(labs, "stop_devices", stopped.append), patch.object(labs, "forget_lab", forgot.append),
                  patch.dict(sys.modules, {"labs": labs})):
            p.start()
            self.addCleanup(p.stop)
        return labs, stopped, forgot

    def files(self):
        return sorted(f for f in os.listdir(self.labs) if not f.startswith("."))

    def replace(self, name, topo):
        return core.topology_import(self.who, "c", {"path": "/", "name": name, "replace": True, "topology": topo})

    def test_replace_keeps_the_old_lab_until_the_new_one_is_whole(self):
        """Final list 8: the old lab was deleted first: an import with one refused device, or a name the API refuses, left neither."""
        _, stopped, forgot = self.real_labs()
        topo, old = self.export(ROUTERS), UUID[:-1] + "7"
        for i, name in enumerate(("plain", "trail ", ".dot")):
            self.lab(name, ROUTERS.replace('name="two"', f'name="{name}"').replace(UUID, UUID[:-1] + "789"[i]))
        was = {f: open(os.path.join(self.labs, f), encoding="utf-8").read() for f in self.files()}
        bad = {**topo, "nodes": [*topo["nodes"], {"name": "x", "type": "nosuch", "template": "vpcs"}]}
        for name, t in (("plain", bad), ("trail ", topo), (".dot", topo)):
            with self.assertRaises(core.Fail):
                self.replace(name, t)
        self.engine.flush_all()
        self.assertEqual(({f: open(os.path.join(self.labs, f), encoding="utf-8").read() for f in self.files()}, stopped, forgot), (was, [], []))
        locked = {**topo, "meta": {"lock": "1"}}                                # and a whole one takes its place, a locked one too
        got = self.replace("plain", locked)
        self.assertEqual((got["lab"], [n["name"] for n in got["nodes"]]), ("/plain.yaml", ["R1", "R2"]))
        self.assertEqual((self.files(), stopped, forgot), (sorted(was), [os.path.join(self.labs, "plain.yaml")], [old]))
        root = core.labstore.tree(os.path.join(self.labs, "plain.yaml")).getroot()
        self.assertEqual((root.get("name"), root.get("lock"), root.get("id") == old, len(list(root.iter("interface")))), ("plain", "1", False, 2))
        self.engine.flush_all()
        self.assertEqual(self.files(), sorted(was))
        self.assertEqual(self.replace("fresh", topo)["lab"], "/fresh.yaml")       # nothing to replace: made

    def test_replace_of_one_of_two_labs_with_one_id_leaves_the_others_devices_and_disks_alone(self):
        """Third reader of the ar23 review, 1: the other lab's devices were stopped and its disks forgotten with the replaced one."""
        _, stopped, forgot = self.real_labs()
        topo = self.export(ROUTERS)                                              # mix.yaml keeps this id
        self.lab("plain", ROUTERS)
        self.replace("plain", topo)
        self.assertEqual((self.files(), stopped, forgot), (["mix.yaml", "plain.yaml"], [], []))

    def test_replace_that_is_refused_or_beaten_at_its_end_loses_no_lab(self):
        labs, stopped, forgot = self.real_labs()
        topo = self.export(ROUTERS)
        self.lab("plain", ROUTERS.replace(UUID, UUID[:-1] + "7"))
        real, before = core.eve, self.files()
        with patch.object(core, "eve", lambda path, c, method="GET", body=None:
                          {"status": "fail", "message": "no"} if (path, method) == ("/api/labs/plain.yaml", "DELETE") else real(path, c, method, body)):
            with self.assertRaises(core.Fail):
                self.replace("plain", topo)
        self.assertEqual((self.files(), forgot), (before, []))                   # the old one, and no half of the new one
        with patch.object(labs, "forget_lab", side_effect=OSError("disk full")), self.assertLogs(level="ERROR"):
            self.replace("plain", topo)                                          # the old one is out: the new one still comes
        self.assertEqual(self.files(), before)
        with patch.object(labs, "put_at", side_effect=FileExistsError("plain")), self.assertRaises(core.Fail) as e:
            self.replace("plain", topo)                                          # another lab took the name in that instant
        left = [f for f in self.files() if f not in ("mix.yaml", "plain.yaml")]
        self.assertEqual(len(left), 1)
        self.assertIn(left[0], e.exception.msg)                                  # the new one is kept, and its name said


DEFAULTS = ("console", "cpu", "ram", "nvram", "idlepc", "icon", "config", "delay", "left", "top", "ethernet", "serial")

if __name__ == "__main__":
    unittest.main()

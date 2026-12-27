import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import devtypes, engineobj as eo

LAB = "9858adcd-0000-4000-8000-000000000001"


def node(nid, typ="qemu", template="viosl2", ifs=None, **kw):
    return {"id": nid, "name": f"N{nid}", "type": typ, "template": template, "image": "viosl2-15.2" if typ == "qemu" else "", "cpu": "1", "ram": "1024",
            "ethernet": "4", "console": "telnet", "left": 10 * nid, "top": 20, "icon": "x.png",
            "interfaces": {i: {"name": f"e{i}", "type": "ethernet", "network_id": net} for i, net in (ifs or {}).items()}, **kw}


def view(nodes, nets):
    return {"id": LAB, "name": "t", "nodes": {n["id"]: n for n in nodes},
            "networks": {i: {"id": i, "name": f"net{i}", "type": "bridge", "visibility": v, "left": 0, "top": 0} for i, v in nets.items()}, "texts": {}}


STORE = devtypes.Store(tempfile.mkdtemp())
MACHINES = [{"id": "master", "name": "twinax", "state": "healthy"}, {"id": "m2", "name": "member-mac", "state": "healthy"}]


def facts(v, **kw):
    types = {nid: devtypes.type_of(STORE, n) for nid, n in v["nodes"].items()}
    return {"view": v, "lab_path": "/t.yaml", "version": 7, "me": "moh", "machines": MACHINES, "types": types, **kw}


class Links(unittest.TestCase):
    V = view([node(1, ifs={0: 1, 1: 2}), node(2, ifs={0: 1, 2: 2}), node(3, ifs={0: 2}), node(4, ifs={0: 3, 1: 3})], {1: 0, 2: 1, 3: 0})

    def test_a_cable_is_one_link_named_by_its_lower_end_and_a_shared_network_is_one_link_per_attachment(self):
        t = eo.link_table(self.V)
        self.assertEqual(t["l1-0"], {"a": {"node": 1, "iface": 0}, "b": {"node": 2, "iface": 0}, "network": 1})
        self.assertEqual({k: v["b"] for k, v in t.items() if v["network"] == 2}, {"l1-1": {"network": 2}, "l2-2": {"network": 2}, "l3-0": {"network": 2}})
        self.assertEqual(t["l4-0"], {"a": {"node": 4, "iface": 0}, "b": {"node": 4, "iface": 1}, "network": 3})       # a loop cable on one device
        self.assertEqual(len(t), 5)

    def test_both_ends_of_a_cable_point_at_the_same_link(self):
        lbe = eo.link_of(eo.link_table(self.V))
        self.assertEqual((lbe[(1, 0)], lbe[(2, 0)], lbe[(4, 1)], lbe[(3, 0)]), ("l1-0", "l1-0", "l4-0", "l3-0"))

    def test_link_objects_carry_state_conditioning_and_whether_both_devices_run(self):
        f = facts(self.V, usage={"1": {"cpu_pct": 1, "mem_mb": 2, "uptime_s": 3}}, remote={"2": {"state": "running", "member": "m2"}},
                  links={"l1-0": {"stopped": True, "conditioning": {"on": False, "delay_ms": 50}}}, quality={(3, 0): {"delay_ms": 20}})
        by = {l["id"]: l for l in eo.link_objects(f)}
        # conditioning per direction since step 6 ({"a": toward end a, "b": toward end b}); a one-set record holds both
        self.assertEqual((by["l1-0"]["state"], by["l1-0"]["live"], by["l1-0"]["conditioning"]["a"]["on"], by["l1-0"]["conditioning"]["b"]["delay_ms"]), ("stopped", True, False, 50))
        self.assertEqual((by["l3-0"]["live"], by["l3-0"]["conditioning"]["a"]["delay_ms"], by["l3-0"]["conditioning"]["a"]["on"]), (False, 20, True))
        self.assertEqual((by["l4-0"]["state"], by["l4-0"]["live"], by["l4-0"]["counters"]), ("up", False, None))
        self.assertEqual([l["id"] for l in eo.link_objects(f)], ["l1-0", "l1-1", "l2-2", "l3-0", "l4-0"])


class Nodes(unittest.TestCase):
    V = view([node(1, ifs={0: 1, 1: 2}), node(2, ifs={0: 1}), node(3, typ="iol", template="iol", ifs={0: 2}), node(4, typ="docker", template="docker")], {1: 0, 2: 1})

    def test_ports_have_the_names_the_canvas_shows(self):
        """Final audit D-02: a second rule gave eth0 to a CSR and counted one too high after a management port."""
        for tpl, want in (("csr1000vng", ["Gi1", "Gi2"]), ("arubacx", ["mgmt", "1/1/1"]), ("asav", ["Mgmt0/0", "Gi0/0"])):
            v = view([node(1, template=tpl, ifs={0: 1, 1: 1})], {1: 1})
            self.assertEqual([i["name"] for i in eo.node_object(facts(v), 1)["interfaces"]], want)
            from movein import gns3lab
            self.assertEqual(list(gns3lab._ports({"type": "qemu", "template": tpl, "ethernet": 2}).values()), want)
        v = view([node(1, "dynamips", "c3725", {16: 1}, slot1="NM-1FE-TX")], {1: 1})
        self.assertEqual([i["name"] for i in eo.node_object(facts(v), 1)["interfaces"]], ["fa1/0"])

    def test_a_running_local_device(self):
        f = facts(self.V, usage={"1": {"cpu_pct": 3.5, "mem_mb": 380, "uptime_s": 60}}, has_disk={"1": True}, since={"1": {"since": 100.0}},
                  recorded={"1"}, addresses={(1, 0): {"mac": "50:00", "ipv4": ["10.0.0.1"], "ipv6": [], "last_seen": 5}}, pins={"1": "master"})
        n = eo.node_object(f, 1)
        self.assertEqual((n["state"], n["wanted"]), ({"name": "started", "readiness": "pending", "since": 100.0}, "running"))     # its type has a readiness line: not seen yet
        self.assertEqual(eo.node_object({**f, "ready": {"1": 8.7}}, 1)["state"]["name"], "ready")                                    # its console said so
        self.assertEqual(eo.node_object({**f, "usage": {"4": {"cpu_pct": 0, "mem_mb": 3, "uptime_s": 5}}}, 4)["state"]["readiness"], "unknown")    # a type with no line: never ready
        self.assertEqual(n["machine"], {"id": "master", "name": "twinax", "pinned": True})
        self.assertEqual(n["usage"], {"cpu_pct": 3.5, "mem_mb": 380, "up_s": 60})
        self.assertEqual((n["type"], n["kind"], n["node_type"], n["console"]), ("viosl2", "switch", "qemu", {"kind": "telnet", "recorded": True}))
        self.assertEqual([(i["id"], i["name"], i["label"], i.get("link"), i["live"]) for i in n["interfaces"]],
                         [(0, "Gi0/0", "e0", "l1-0", True), (1, "Gi0/1", "e1", "l1-1", True)])        # the device's real names, from its type
        self.assertEqual((n["interfaces"][0]["addresses"]["ipv4"], n["interfaces"][1]["addresses"]), (["10.0.0.1"], {}))

    def test_a_device_on_a_member_and_on_a_silent_one(self):
        f = facts(self.V, where={"2": "m2"}, remote={"2": {"state": "running", "cpu_pct": 1, "mem_mb": 300, "up_s": 9, "rec": True}}, recorded={"2"}, synced={"2": 1234.0})
        n = eo.node_object(f, 2)
        self.assertEqual((n["state"]["name"], n["machine"]["name"], n["usage"]["up_s"], n["disk"]), ("started", "member-mac", 9, {"synced_at": 1234.0}))
        f = facts(self.V, where={"2": "m2"}, remote={"2": {"state": "running", "cpu_pct": 1}}, unavailable={"2": "member-mac does not answer"})
        n = eo.node_object(f, 2)
        self.assertEqual((n["state"]["name"], n["state"]["reason"]), ("unreachable", "member-mac does not answer"))

    def test_stopped_never_built_queued_and_crashed(self):
        f = facts(self.V, has_disk={"1": True, "3": True}, died={"3": "crashed"}, pending={"2": "start"}, wanted={"2": "running", "3": "stopped"})
        got = {n["id"]: n for n in eo.lab_object(f)["nodes"]}
        self.assertEqual({i: (n["state"]["name"], n["wanted"]) for i, n in got.items()},
                         {1: ("stopped", "stopped"), 2: ("queued", "running"), 3: ("stopped", "stopped"), 4: ("never_built", "stopped")})
        self.assertEqual(got[3]["state"]["reason"], "stopped on its own")
        self.assertNotIn("usage", got[1])
        self.assertEqual(got[3]["interfaces"][0]["name"], "e0/0")                      # IOL's own naming rule

    def test_the_lab_object(self):
        f = facts(self.V, usage={"1": {"cpu_pct": 1, "mem_mb": 2, "uptime_s": 3}}, has_disk={"1": True}, pending={"2": "start"})
        lab = eo.lab_object(f)
        self.assertEqual((lab["id"], lab["path"], lab["version"], lab["me"], lab["settled"]), (LAB, "/t.yaml", 7, "moh", False))
        self.assertEqual([n["id"] for n in lab["nodes"]], [1, 2, 3, 4])
        self.assertEqual([(n["id"], n["count"]) for n in lab["networks"]], [(1, 2), (2, 2)])
        self.assertEqual(lab["machines"], MACHINES)
        self.assertTrue(eo.lab_object(facts(self.V, has_disk={"1": True}))["settled"])

    def test_a_lab_is_ready_when_settled_and_every_running_device_said_so_and_a_true_time_is_shown(self):
        """Engine step 5c: what a script waits for after Start. A type with no line counts once it runs; one whose line was
        seen late (typed into first, part of its boot unseen) is ready without a time."""
        run = {"1": {"cpu_pct": 1, "mem_mb": 2, "uptime_s": 3}, "4": {"cpu_pct": 0, "mem_mb": 3, "uptime_s": 5}}
        wanted = {"1": "running", "4": "running"}
        lab = eo.lab_object(facts(self.V, usage=run, wanted=wanted, has_disk={"1": True}))
        self.assertEqual((lab["settled"], lab["ready"]), (True, False))            # node 1 (vIOS-L2) has not said it yet
        lab = eo.lab_object(facts(self.V, usage=run, wanted=wanted, has_disk={"1": True}, ready={"1": 8.7}))
        self.assertEqual((lab["settled"], lab["ready"]), (True, True))             # node 4 (a container, no line) counts as it runs
        self.assertEqual(lab["nodes"][0]["state"]["ready_s"], 8.7)
        lab = eo.lab_object(facts(self.V, usage=run, wanted=wanted, has_disk={"1": True}, ready={"1": 12.4}, ready_late={"1"}))
        self.assertEqual((lab["ready"], "ready_s" in lab["nodes"][0]["state"]), (True, False))
        self.assertFalse(eo.lab_object(facts(self.V, usage=run, wanted=wanted, ready={"1": 8.7}, pending={"2": "start"}))["ready"])

    def test_every_object_has_the_shape_the_api_description_gives_it(self):
        f = facts(self.V, usage={"1": {"cpu_pct": 1, "mem_mb": 2, "uptime_s": 3}}, has_disk={"1": True}, pending={"2": "start"})
        lab = eo.lab_object(f)
        def fits(obj, name):
            always, maybe = set(eo.SHAPES[name]["always"]), set(eo.SHAPES[name]["sometimes"])
            self.assertEqual((always - set(obj), set(obj) - always - maybe), (set(), set()), name)
        fits(lab, "lab")
        for n in lab["nodes"]:
            fits(n, "node")
        for l in lab["links"]:
            fits(l, "link")

    def test_the_description_lists_every_route_with_its_shape_and_refuses_a_shape_it_does_not_know(self):
        d = eo.describe([("GET", "/v1/labs/{lab}", "The lab", "lab"), ("GET", "/v1/labs/{lab}/nodes/{id}", "One node", "node")])
        self.assertEqual(sorted(d["paths"]), ["/api/twinax/v1/labs/{lab}", "/api/twinax/v1/labs/{lab}/nodes/{id}"])
        ref = d["paths"]["/api/twinax/v1/labs/{lab}/nodes/{id}"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]["properties"]["data"]["$ref"]
        self.assertEqual(ref, "#/components/schemas/node")
        self.assertIn("state", d["components"]["schemas"]["node"]["required"])
        with self.assertRaises(KeyError):                       # a new route must say what it answers with
            eo.describe([("GET", "/v1/new", "Something", "not-described")])

    def test_every_v1_route_names_a_shape_that_is_described(self):
        import re
        src = open(os.path.join(os.path.dirname(__file__), "..", "..", "enginev1.py"), encoding="utf-8").read()
        table = src[src.index("ROUTES = ["):src.index("PATTERN_ROUTES.append")]
        names = re.findall(r'"([a-z]+)"\)\)?,?\s*$', table, re.M)
        self.assertGreaterEqual(len(names), 7)
        self.assertEqual([n for n in names if n not in eo.SHAPES], [])


if __name__ == "__main__":
    unittest.main()

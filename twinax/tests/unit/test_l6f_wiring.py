"""Brief L6f, the wiring into the shared files (docs/briefs/eve-removal-L6f.patch): the engine takes the new ops, a locked
lab refuses edits, the snapshot carries the lab's details, the built-in switches are added, described and placed like
any device, an Open vSwitch network's ports carry its settings and need a machine with OVS, and the agent wires a switch's
ports and an OVS port."""
import base64, json, os, shutil, struct, sys, tempfile, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
from test_cluster_desired import live                  # first: it imports live with a fake core
import autoplace, clusterspec, l6f_switches, unl
import labstore
import engine as plain_engine                          # this process's own engine, unl and labstore (one ElementTree)
engine = live.engine                                   # the engine module live itself holds (imported under its fake core)
import launcher, net as netmod

SAMPLE = os.path.join(HERE, "fixtures", "sample.unl")


def read(path):
    with open(path) as f:
        return f.read()


class EngineOps(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "lab.yaml")
        shutil.copy(SAMPLE, self.path)
        engine.forget_all()
        self.lab = engine.get(self.path)

    def tearDown(self):
        engine.forget_all()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_new_ops_are_versioned_saved_and_say_what_they_replaced(self):
        plain_engine.forget_all()
        self.lab = plain_engine.get(self.path)
        ev = self.lab.apply({"op": "set_meta", "attrs": {"author": "Ana", "body": "<p>x</p><script>y</script>"}}, "admin")
        self.assertEqual(ev["op"]["attrs"]["body"], "<p>x</p>")
        self.assertEqual(ev["prev"], {"attrs": {"author": None, "body": None}})
        self.lab.flush()
        on_disk = labstore.tree(self.path)
        self.assertEqual(on_disk.getroot().get("author"), "Ana")
        with self.assertRaises(unl.OpError):
            self.lab.apply({"op": "set_switch", "id": 1, "attrs": {"switchports": ""}}, "admin")    # not a built-in switch
        self.assertEqual(self.lab.version, 1)

    def test_locked_lab_refuses_edits_but_runs_and_unlocks(self):
        self.lab.apply({"op": "set_meta", "attrs": {"lock": "1"}}, "admin")
        user = {"username": "admin", "role": "admin", "tenant": 0, "lab": "/lab.yaml"}
        with patch.object(live, "Fail", Exception):
            with self.assertRaisesRegex(Exception, "locked"):
                live.do_op(self.path, {"op": "move", "node": 1, "left": 1, "top": 1}, user, "")
            ev = live.do_op(self.path, {"op": "set_meta", "attrs": {"lock": "0"}}, user, "")
        self.assertEqual(ev["op"]["attrs"], {"lock": "0"})


    def test_picture_bytes_never_ride_in_an_event(self):
        """Review L6f2 item 3: with an 8 MiB picture, the events delivered and kept (history) stay small; the replay list
        holds the whole op until the save; the file has the bytes; a delete's prev names them (`kept`) and its undo works."""
        plain_engine.forget_all()
        self.lab = plain_engine.get(self.path)
        got = []
        plain_engine.subscribe(self.path, got.append)
        png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">IIBBBBB", 640, 480, 8, 2, 0, 0, 0)
        data = base64.b64encode(png + b"\0" * ((8 << 20) - len(png))).decode()
        ev = self.lab.apply({"op": "add_picture", "name": "plan", "data": data}, "admin")
        self.assertEqual(self.lab._pending[-1]["data"], data)                 # the replay over an external change needs it
        self.lab.flush()
        self.assertEqual(labstore.read(self.path).pictures()[ev["op"]["id"]]["data"], data)
        dele = self.lab.apply({"op": "delete_picture", "id": ev["op"]["id"]}, "admin")
        undo = self.lab.apply({"op": "add_picture", "id": ev["op"]["id"], "name": dele["prev"]["name"], "kept": dele["prev"]["kept"]}, "admin")
        for e in [ev, dele, undo] + got + list(self.lab.history):
            self.assertLess(len(json.dumps(e)), 4096)
        self.assertEqual(len(got), 3)
        self.assertNotIn("data", dele["prev"])
        self.assertEqual(labstore.Lab(self.lab.tree).pictures()[ev["op"]["id"]]["data"], data)
        plain_engine.unsubscribe(self.path, got.append)

    def test_hostile_body_is_sanitised_in_the_snapshot_and_lab_details(self):
        """Review L6f2 item 2: a body put in the lab file unchecked (an import) reaches no page raw."""
        import xml.etree.ElementTree as ET
        t = unl.load(read(SAMPLE))
        ET.SubElement(t.getroot(), "body").text = '<p>hi</p><img src=x onerror="alert(1)"><svg onload="alert(2)"></svg><a href="javascript:alert(3)">x</a>'
        with open(self.path, "w") as f:
            f.write(unl.dump(t))
        engine.forget_all()
        lab = engine.get(self.path)
        user = {"username": "admin", "role": "admin", "tenant": 0, "lab": "/lab.yaml"}
        with patch.object(live, "remote_running", lambda *a: set()), \
                patch.object(live, "remote_unavailable", lambda *a: {}), patch.object(live, "placement_view", lambda *a: {}), \
                patch.dict(sys.modules, {"enginev1": type(sys)("enginev1")}):
            sys.modules["enginev1"].lab_read = lambda *a: {}
            snap = live.full_snapshot(lab, user)
        with patch.dict(sys.modules, {"core": live.core, "live": live, "engine": engine}):
            import l6f_routes
        with patch.object(l6f_routes, "_lab", lambda c: lab):
            details = l6f_routes.r_details(None)
        for body in (snap["lab"]["meta"]["body"], details["body"]):
            self.assertEqual(body, "<p>hi</p><a>x</a>")


class StartingSwitch(unittest.TestCase):
    def test_a_frame_relay_switch_being_started_keeps_its_table(self):
        """Review of the C10 fix, item 4: a FR/ATM switch's table was refused only while it ran, not within its start."""
        import xml.etree.ElementTree as ET
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        t = unl.load(read(SAMPLE))
        ET.SubElement(t.getroot().find("topology/nodes"), "node", {"id": "9", "name": "FR", "type": "frswitch", "template": "frswitch", "serial": "4"})
        path = os.path.join(d, "lab.yaml")
        with open(path, "w") as f:
            f.write(unl.dump(t))
        engine.forget_all()
        self.addCleanup(engine.forget_all)
        lab = engine.get(path)
        with patch.dict(sys.modules, {"core": live.core, "live": live, "engine": engine}):
            import l6f_routes
        import placement
        user = {"username": "admin", "role": "admin", "tenant": 0, "lab": "/lab.yaml"}
        op = {"op": "set_switch", "id": 9, "attrs": {"dlcis": "0:102=1:201"}}
        with patch.object(l6f_routes, "_running", lambda lab, user: set()), patch.object(l6f_routes, "Fail", Exception), \
                patch.object(placement, "in_flight", lambda lab_id, nid: int(nid) == 9):
            with self.assertRaisesRegex(Exception, "is starting"):
                l6f_routes.set_switch(lab, op, user, "")
        self.assertEqual(lab.version, 0)
        nodes = lab.tree.getroot().find("topology/nodes")
        nodes.append(nodes.makeelement("node", {"id": "8", "name": "SW", "type": "ethswitch", "template": "ethswitch", "ethernet": "8"}))
        with patch.object(l6f_routes, "_running", lambda lab, user: {8}), patch.object(l6f_routes, "Fail", Exception), \
                patch.object(placement, "in_flight", lambda lab_id, nid: False):           # audit 12-13, C2-19: as set_node
            with self.assertRaisesRegex(Exception, "number of ports"):
                l6f_routes.set_switch(lab, {"op": "set_switch", "id": 8, "attrs": {"ethernet": "12"}}, user, "")
        self.assertEqual(lab.version, 0)


class BuiltInDevices(unittest.TestCase):
    def test_a_new_switch_node_is_made_without_asking_anyone(self):
        tpl = live.template_data("frswitch", None)
        self.assertEqual(tpl["type"], "frswitch")
        nodes = live.build_nodes("frswitch", tpl, {"name": "FR", "left": 10, "top": 10}, set(), 0)
        n = nodes[0]
        self.assertEqual((n["type"], n["template"], n["serial"], n["ethernet"], n["ram"], n["console"]), ("frswitch", "frswitch", 4, 0, 64, "telnet"))
        self.assertEqual(n["icon"], l6f_switches.INFO["frswitch"]["icon"])

    def test_spec_and_placement(self):
        t = unl.load(read(SAMPLE))
        nodes = t.getroot().find("topology/nodes")
        import xml.etree.ElementTree as ET
        ET.SubElement(nodes, "node", {"id": "9", "name": "SW", "type": "ethswitch", "template": "ethswitch", "ethernet": "2", "switchports": "1=access 20"})
        v = unl.view(t)
        e = clusterspec.build("lab", v, 9, 0, None, 32777, {"9": "m1"}, lambda *a: None, lambda *a: [])
        self.assertEqual(e["sw"]["kind"], "ethswitch")
        self.assertEqual(e["ports"][1]["vlan"], {"mode": "access", "vlan": 20})
        refreshed = clusterspec.ports_of("lab", v, 9, 0, {"9": "m1"}, lambda *a: None)      # the refresh a cable change makes
        self.assertEqual(refreshed[1]["vlan"], {"mode": "access", "vlan": 20})
        m = {"id": "m1", "caps": {"swnodes": True}}
        self.assertTrue(autoplace._can_run(m, {"type": "ethswitch"}))
        self.assertFalse(autoplace._can_run({"id": "m2", "caps": {}}, {"type": "ethswitch"}))
        self.assertFalse(autoplace._can_run({"id": "m1", "caps": {"kvm": True}}, {"type": "qemu", "ovs": True}))
        master = {"id": "master", "caps": {"kvm": True, "swnodes": True}}       # "the master" itself builds nothing (Part 8)
        self.assertFalse(autoplace._can_run(master, {"type": "ethswitch"}))
        self.assertFalse(autoplace._can_run(master, {"type": "qemu"}))
        self.assertTrue(autoplace._can_run({"id": "m1", "caps": {"kvm": True, "ovs": True}}, {"type": "qemu", "ovs": True}))

    def test_ovs_network_ports_carry_its_settings(self):
        t = unl.load(read(SAMPLE))
        t.getroot().find("topology/networks/network[@id='1']").set("type", "ovs")
        t.getroot().find("topology/networks/network[@id='1']").set("ovs_controller", "tcp:192.0.2.1:6653")
        ports = clusterspec.ports_of("lab", unl.view(t), 1, 0, {}, lambda *a: None)
        self.assertEqual(ports[0]["net_ovs"]["controller"], ["tcp:192.0.2.1:6653"])
        self.assertNotIn("net_ends", ports[0])

    def test_iol_serial_cable_to_a_frame_relay_switch(self):
        import xml.etree.ElementTree as ET
        t = ET.ElementTree(ET.fromstring('<lab id="x"><topology><nodes>'
                                         '<node id="1" name="R1" type="iol" ethernet="1" serial="1"/>'
                                         '<node id="2" name="FR" type="frswitch" serial="4"/></nodes><networks/></topology></lab>'))
        unl.apply(t, {"op": "serial_link", "a": {"node": 1, "iface": 1}, "b": {"node": 2, "iface": 0}})
        links = clusterspec.serial_links(unl.view(t), 1, 0, {})
        self.assertEqual((links[0]["peer"], links[0]["remote"]), (2, clusterspec.serial_end(0, 2, 0)))


class Agent(unittest.TestCase):
    def test_switch_unit_removes_its_namespace_when_it_ends(self):
        e = {"lab": "abcdef01-0000", "node": 3, "type": "ethswitch", "ram": 64, "cpu": 0}
        cmd = launcher.unit_command(e, "/tmp/x", ["true"])
        self.assertIn("ExecStopPost=-/usr/bin/env ip netns delete twinax-abcdef01-3", cmd)

    def test_wire_puts_a_switch_port_into_its_namespace_and_sets_its_vlan(self):
        calls = []

        def run(cmd, *a):
            calls.append(list(cmd))
            if cmd[:3] == ["ip", "-n", "twinax-abcdef01-3"] and cmd[3:5] == ["link", "show"]:
                return 1, ""
            return 0, "[]" if "show" in cmd else ""
        n = netmod.Net(run=run)
        n.links = lambda: set()
        e = {"lab": "abcdef01-0000", "node": 3, "type": "ethswitch", "ports": [{"iface": 0, "net_vni": None, "vlan": {"mode": "access", "vlan": 30}}]}
        with patch.object(netmod.linkend, "no_ipv6", lambda *a: None):
            n.wire(e)
        tap = netmod.tap_name("abcdef01-0000", 3, 0)
        self.assertIn(["ip", "link", "add", tap, "type", "veth", "peer", "name", "eth0", "netns", "twinax-abcdef01-3"], calls)
        self.assertTrue(any(c[:3] == ["bridge", "-n", "twinax-abcdef01-3"] for c in calls))

    def test_wire_puts_an_ovs_port_on_its_ovs_bridge(self):
        calls = []
        n = netmod.Net(run=lambda cmd, *a: (calls.append(list(cmd)), (0, ""))[1])
        n.links = lambda: set()
        e = {"lab": "abcdef01-0000", "node": 4, "type": "qemu", "ports": [{"iface": 0, "net_vni": 77, "net_remotes": [], "net_ovs": {"fail_mode": "standalone"}}]}
        with patch.object(netmod.linkend, "no_ipv6", lambda *a: None), patch.object(netmod.l6f_ovsnet, "present", lambda: True):
            n.wire(e)
        tap = netmod.tap_name("abcdef01-0000", 4, 0)
        self.assertIn(["ovs-vsctl", "--timeout=5", "--may-exist", "add-port", "no77", tap], calls)
        self.assertFalse(any(c[:4] == ["ip", "link", "add", "name"] and "nb77" in c for c in calls))   # no Linux bridge: nothing to tunnel


if __name__ == "__main__":
    unittest.main()

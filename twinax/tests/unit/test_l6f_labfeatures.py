"""Brief L6f, the master's side: the built-in switches' settings and launch spec (l6f_switches), Open vSwitch network
settings (l6f_ovs), the lab's details (l6f_labmeta), pictures and maps (l6f_picmaps), their ops (l6f_ops), and the round
trip of every new lab element through the YAML lab format (labstore) and back to .unl."""
import base64, json, os, struct, sys, unittest, zlib
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import clusterspec, l6f_labmeta, l6f_ops, l6f_ovs, l6f_picmaps, l6f_switches, labstore, unl
from l6f_switches import Bad
sys.path.append(os.path.join(HERE, "..", "..", "agent"))       # last: the agent's module names never shadow the master's
import l6f_ovsnet


def png(w, h):
    raw = b"".join(b"\x00" + b"\x00\x00\x00" * w for _ in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


LAB = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<lab name="l6f" id="11111111-2222-3333-4444-555555555555" version="1" scripttimeout="300" lock="0">
  <topology>
    <nodes>
      <node id="1" name="R1" type="iol" template="iol" image="i86bi.bin" ethernet="1" serial="1" nvram="1024" ram="256" left="100" top="100">
        <interface id="0" name="e0/0" type="ethernet" network_id="1"/>
      </node>
      <node id="2" name="SW" type="ethswitch" template="ethswitch" image="" ethernet="4" ram="64" console="telnet" left="200" top="100">
        <interface id="0" name="e0" type="ethernet" network_id="1"/>
        <interface id="1" name="e1" type="ethernet" network_id="2"/>
      </node>
      <node id="3" name="FR" type="frswitch" template="frswitch" image="" ethernet="0" serial="4" ram="64" console="telnet" left="300" top="100"/>
      <node id="4" name="R2" type="iol" template="iol" image="i86bi.bin" ethernet="1" serial="1" nvram="1024" ram="256" left="400" top="100"/>
      <node id="5" name="ATM" type="atmswitch" template="atmswitch" image="" ethernet="0" serial="4" ram="64" console="telnet" left="500" top="100"/>
    </nodes>
    <networks>
      <network id="1" type="bridge" name="Net-1" left="0" top="0" visibility="0" icon="lan.png"/>
      <network id="2" type="ovs" name="OVS" left="0" top="0" visibility="1" icon="lan.png"/>
    </networks>
  </topology>
</lab>
"""


def tree():
    return ET.ElementTree(ET.fromstring(LAB.split("?>", 1)[1]))


class SwitchSettings(unittest.TestCase):
    def test_ports_grammar_and_refusals(self):
        t = l6f_switches.parse_switchports("1=access 10; 2=trunk 10,20,30-40 native 5; 3=dot1q-tunnel 100", 4)
        self.assertEqual(t[0], {"mode": "access", "vlan": 1})
        self.assertEqual(t[2], {"mode": "trunk", "allowed": [[10, 10], [20, 20], [30, 40]], "native": 5})
        self.assertEqual(t[3]["mode"], "qinq")
        self.assertEqual(l6f_switches.format_switchports(t), "1=access 10; 2=trunk 10,20,30-40 native 5; 3=qinq 100")
        for bad in ("4=access 1", "1=access 0", "1=access 10; 1=access 11", "1=routed", "x=access 1", "1=trunk 10 native", "2=trunk 20-10"):
            with self.subTest(bad=bad):
                self.assertRaises(Bad, l6f_switches.parse_switchports, bad, 4)

    def test_pvcs_and_vcs(self):
        self.assertEqual(l6f_switches.parse_dlcis("0:102=1:201;0:103=2:301", 4), [(0, 102, 1, 201), (0, 103, 2, 301)])
        for bad in ("0:102", "0:15=1:201", "0:102=9:201", "0:102=1:201; 0:102=2:301", "0:102=0:102"):
            with self.subTest(bad=bad):
                self.assertRaises(Bad, l6f_switches.parse_dlcis, bad, 4)
        self.assertEqual(l6f_switches.parse_vcs("0:1:100=1:2:200; 0:5=2:6", 4), [((0, 1, 100), (1, 2, 200)), ((0, 5, None), (2, 6, None))])
        for bad in ("0:1:100=1:2", "0:300:100=1:2:200", "0:1:5=1:2:200", "0:1:100=1:2:200; 0:1:100=3:3:300"):
            with self.subTest(bad=bad):
                self.assertRaises(Bad, l6f_switches.parse_vcs, bad, 4)

    def test_check_attrs(self):
        sw = {"type": "ethswitch", "ethernet": "4"}
        self.assertEqual(l6f_switches.check_attrs(sw, {"switchports": " 1=access  10 "}), {"switchports": "1=access 10"})
        self.assertRaises(Bad, l6f_switches.check_attrs, sw, {"dlcis": "0:102=1:201"})          # not this switch's table
        self.assertRaises(Bad, l6f_switches.check_attrs, {"type": "iol"}, {"switchports": ""})
        fr = {"type": "frswitch", "serial": "4", "dlcis": "0:102=3:201", "interfaces": {3: {"type": "serial", "remote_id": "1"}}}
        self.assertRaises(Bad, l6f_switches.check_attrs, fr, {"serial": "2"})                     # port 3 has a cable
        self.assertRaises(Bad, l6f_switches.check_attrs, {**fr, "interfaces": {}}, {"serial": "2"})   # its table names port 3
        self.assertEqual(l6f_switches.check_attrs({**fr, "interfaces": {}, "dlcis": ""}, {"serial": "2"}), {"serial": "2"})

    def test_definitions_and_names(self):
        d = l6f_switches.template("frswitch")
        self.assertEqual((d["type"], d["serial"], d["ethernet"]), ("frswitch", 4, 0))
        self.assertEqual(d["options"]["ram"]["value"], d["ram"])
        self.assertEqual(l6f_switches.iface_names({"type": "atmswitch", "serial": "3"}), {0: "a0", 1: "a1", 2: "a2"})
        self.assertEqual(l6f_switches.iface_names({"type": "ethswitch"}), {i: f"e{i}" for i in range(8)})
        self.assertEqual(l6f_switches.new_node_attrs("ethhub", {"ethernet": 16})["ethernet"], 16)
        self.assertEqual({r["template"] for r in l6f_switches.device_rows()}, set(l6f_switches.TYPES))


class SwitchSpec(unittest.TestCase):
    def view(self, **attrs):
        t = tree()
        for e in t.getroot().iter("node"):
            for k, v in attrs.get(e.get("id"), {}).items():
                e.set(k, v)
        return unl.view(t), t

    def test_ethernet_switch_entry_carries_each_port_vlan(self):
        v, _ = self.view(**{"2": {"switchports": "1=trunk 10,20 native 1"}})
        addr = lambda m, *a: "10.0.0.1"
        e = l6f_switches.build("lab", v, 2, 0, 32770, {"2": "m1", "1": "m1"}, addr)
        self.assertEqual((e["type"], e["ethernet"], e["sw"]["kind"], e["sw"]["qinq"]), ("ethswitch", 4, "ethswitch", False))
        self.assertEqual([p["iface"] for p in e["ports"]], [0, 1, 2, 3])
        ann = l6f_switches.annotate_ports(v["nodes"][2], e["ports"])
        self.assertEqual(ann[1]["vlan"], {"mode": "trunk", "allowed": [[10, 10], [20, 20]], "native": 1})
        self.assertEqual(ann[0]["vlan"], {"mode": "access", "vlan": 1})
        self.assertEqual(l6f_switches.annotate_ports(v["nodes"][3], e["ports"]), [])      # FR: no Ethernet port at all
        self.assertIs(l6f_switches.annotate_ports(v["nodes"][1], e["ports"]), e["ports"])

    def test_fr_switch_entry_has_its_serial_cables_and_table(self):
        t = tree()
        unl.apply(t, {"op": "serial_link", "a": {"node": 1, "iface": 1, "iface_name": "s1/0"}, "b": {"node": 3, "iface": 0, "iface_name": "s0"}})
        unl.apply(t, {"op": "serial_link", "a": {"node": 4, "iface": 1, "iface_name": "s1/0"}, "b": {"node": 3, "iface": 1, "iface_name": "s1"}})
        t.getroot().find(".//node[@id='3']").set("dlcis", "0:102=1:201")
        v = unl.view(t)
        e = l6f_switches.build("lab", v, 3, 0, 32771, {}, lambda *a: None)
        self.assertEqual(e["ports"], [])
        self.assertEqual(e["sw"]["map"], [[0, 102, 1, 201]])
        self.assertEqual([(l["iface"], l["peer"], l["peer_iface"]) for l in e["sw"]["links"]], [(0, 1, 1), (1, 4, 1)])
        self.assertEqual(e["sw"]["links"][0]["local"], clusterspec.serial_end(0, 3, 0))
        self.assertEqual(e["sw"]["links"][0]["remote"], clusterspec.serial_end(0, 1, 1))   # what R1's own link names as local

    def test_refusals_said_in_a_sentence(self):
        t = tree()
        unl.apply(t, {"op": "serial_link", "a": {"node": 1, "iface": 1}, "b": {"node": 5, "iface": 0}})   # IOL to ATM
        v = unl.view(t)
        with self.assertRaisesRegex(clusterspec.SpecError, "ATM port"):
            l6f_switches.build("lab", v, 5, 0, 32773, {}, lambda *a: None)
        t.getroot().find(".//node[@id='3']").set("dlcis", "0:5=1:201")
        with self.assertRaisesRegex(clusterspec.SpecError, "settings cannot be used"):
            l6f_switches.build("lab", unl.view(t), 3, 0, 32771, {}, lambda *a: None)
        t2 = tree()
        unl.apply(t2, {"op": "serial_link", "a": {"node": 1, "iface": 1}, "b": {"node": 3, "iface": 0}})
        with self.assertRaisesRegex(clusterspec.SpecError, "another machine"):
            l6f_switches.build("lab", unl.view(t2), 3, 0, 32771, {"1": "m2", "3": "m1"}, lambda *a: None, running={1})


class Ovs(unittest.TestCase):
    def test_settings_checked(self):
        net = {"type": "ovs"}
        self.assertEqual(l6f_ovs.check_attrs(net, {"ovs_controller": " tcp:192.0.2.1:6653   ptcp:6653 ", "ovs_protocols": "openflow13,OpenFlow10",
                                                   "ovs_fail_mode": "secure", "ovs_stp": "1"}),
                         {"ovs_controller": "tcp:192.0.2.1:6653 ptcp:6653", "ovs_protocols": "OpenFlow10,OpenFlow13", "ovs_fail_mode": "secure", "ovs_stp": "1"})
        for bad in ({"ovs_controller": "udp:1.2.3.4:1"}, {"ovs_controller": "tcp:1.2.3.4:99999"}, {"ovs_protocols": "OpenFlow16"},
                    {"ovs_fail_mode": "open"}, {"ovs_stp": "yes"}, {"icon": "x.png"}, {"name": ""}):
            with self.subTest(bad=bad):
                self.assertRaises(l6f_ovs.Bad, l6f_ovs.check_attrs, net, bad)
        self.assertRaises(l6f_ovs.Bad, l6f_ovs.check_attrs, {"type": "bridge"}, {"ovs_stp": "1"})
        self.assertEqual(l6f_ovs.check_attrs({"type": "bridge"}, {"name": "LAN 2"}), {"name": "LAN 2"})
        # owner 12-24: a network's name dragged by hand, on any network: two whole numbers, "" = placed for it again
        self.assertEqual(l6f_ovs.check_attrs({"type": "bridge"}, {"name_at": "-40,25"}), {"name_at": "-40,25"})
        self.assertEqual(l6f_ovs.check_attrs({"type": "pnet0"}, {"name_at": ""}), {"name_at": ""})
        for bad in ("1,2,3", "a,b", "12345,0", "1.5,2"):
            with self.subTest(bad=bad):
                self.assertRaises(l6f_ovs.Bad, l6f_ovs.check_attrs, {"type": "bridge"}, {"name_at": bad})

    def test_ports_placement_and_offer(self):
        v = unl.view(tree())
        self.assertEqual(l6f_ovs.port_fields(v, 2), {"net_ovs": {"controller": [], "protocols": [], "fail_mode": "standalone", "stp": False}})
        self.assertEqual(l6f_ovs.port_fields(v, 1), {})
        self.assertTrue(l6f_ovs.node_on_ovs(v, 2))
        self.assertFalse(l6f_ovs.node_on_ovs(v, 1))
        self.assertTrue(l6f_ovs.offered([{"caps": {"ovs": True}}]))
        self.assertFalse(l6f_ovs.offered([{"caps": {}}, {"caps": {"ovs": False}}]))

        class CL:
            class CTL:
                pool_members = staticmethod(lambda: [{"id": "m1", "name": "box", "caps": {}}, {"id": "m2", "caps": {"ovs": True}}])
        spec = {"ports": [{"iface": 0, "net_ovs": {}}]}
        with self.assertRaisesRegex(clusterspec.SpecError, "Open vSwitch is not installed on box"):
            l6f_ovs.check(spec, "m1", CL)
        l6f_ovs.check(spec, "m2", CL)
        l6f_ovs.check({"ports": [{"iface": 0}]}, "m1", CL)


    def test_hostile_controller_list_from_a_lab_file_never_reaches_ovs_vsctl(self):
        """Review L6f2 item 1: an imported lab (or one moved in, or written by EVE's API) is not checked by set_network.
        Whatever its ovs_* attributes say, the agent's ovs-vsctl argv carries only whole controller addresses."""
        evil = "tcp:192.0.2.1:6653 -- del-br br-ext -- add-port br-int evil0 ptcp:6633 bare --if-exists"
        self.assertEqual(l6f_ovs.settings_of({"type": "ovs", "ovs_controller": evil, "ovs_protocols": "OpenFlow13,--,del-br",
                                              "ovs_fail_mode": "secure -- del-br x", "ovs_stp": "1"}),
                         {"controller": ["tcp:192.0.2.1:6653", "ptcp:6633:127.0.0.1"], "protocols": ["OpenFlow13"], "fail_mode": "standalone", "stp": True})
        with self.assertRaisesRegex(l6f_ovs.Bad, "on this machine only"):             # E2-12: said, not "not an address"
            l6f_ovs.check_attrs({"type": "ovs"}, {"ovs_controller": "ptcp:6653:10.0.0.5"})
        for bad in ("--", "add-port", "del-br", "bare", "tcp:1.2.3.4:6653 --", "tcp:1.2.3.4:６６５３",
                    "ptcp:6653:0.0.0.0", "pssl:6653:192.0.2.1"):                  # E2-12: listening off this machine
            with self.subTest(bad=bad):
                self.assertRaises(l6f_ovs.Bad, l6f_ovs.check_attrs, {"type": "ovs"}, {"ovs_controller": bad})
        t = tree()
        t.getroot().find(".//network[@id='2']").set("ovs_controller", evil)
        imported = [unl.load(unl.dump(t))]                                                   # a .unl import
        try:
            imported.append(labstore.from_yaml(labstore.Lab(t).to_yaml()).tree)              # and a YAML one
        except Exception as e:                                                               # labyaml missing: the .unl case still runs
            self.assertIsInstance(e, (ImportError, ModuleNotFoundError))
        for lab in imported:
            with self.subTest(lab=type(lab).__name__):
                s = l6f_ovs.port_fields(unl.view(lab), 2)["net_ovs"]
                argv = l6f_ovsnet.bridge_cmd(42, s)
                for word in ("del-br", "br-ext", "add-port", "br-int", "evil0", "bare", "--if-exists"):
                    self.assertNotIn(word, argv)
                self.assertEqual(argv, l6f_ovsnet.bridge_cmd(42, {"controller": ["tcp:192.0.2.1:6653", "ptcp:6633"]}))


class Details(unittest.TestCase):
    def test_body_sanitised(self):
        got = l6f_labmeta.sanitize_body('<h2 onclick="x()">Lab</h2><script>steal()</script><p>a<a href="javascript:x">b</a>'
                                        '<a href="https://example.org/?a=1&b=2">c</a><iframe src="x"></iframe><style>p{}</style><b>d')
        self.assertEqual(got, '<h2>Lab</h2><p>a<a>b</a><a href="https://example.org/?a=1&amp;b=2" rel="noopener noreferrer" target="_blank">c</a><b>d</b></p>')
        self.assertEqual(l6f_labmeta.sanitize_body("1 < 2 & 3"), "1 &lt; 2 &amp; 3")

    def test_check_meta(self):
        self.assertEqual(l6f_labmeta.check_meta({"author": " Ana ", "lock": True, "scripttimeout": "600", "body": "<p>x</p>"}),
                         {"author": "Ana", "lock": "1", "scripttimeout": "600", "body": "<p>x</p>"})
        self.assertEqual(l6f_labmeta.check_meta({"author": None}), {"author": None})
        for bad in ({"author": "a\nb"}, {"version": "x" * 65}, {"scripttimeout": "-1"}, {"scripttimeout": "86401"}, {"lock": "2"}, {"name": "x"}, {}):
            with self.subTest(bad=bad):
                self.assertRaises(l6f_labmeta.Bad, l6f_labmeta.check_meta, bad)

    def test_lock_refuses_edits_not_runs_and_unlock(self):
        t = tree()
        self.assertIsNone(l6f_labmeta.refusal(t, {"op": "move", "node": 1, "left": 1, "top": 1}))
        t.getroot().set("lock", "1")
        self.assertEqual(l6f_labmeta.refusal(t, {"op": "move", "node": 1, "left": 1, "top": 1}), l6f_labmeta.LOCKED)
        self.assertEqual(l6f_labmeta.refusal(t, {"op": "set_meta", "attrs": {"lock": "0", "author": "x"}}), l6f_labmeta.LOCKED)
        for ok in ({"op": "start", "all": True}, {"op": "stop", "node": 1}, {"op": "set_meta", "attrs": {"lock": "0"}}):
            self.assertIsNone(l6f_labmeta.refusal(t, ok))
        self.assertEqual(l6f_labmeta.script_timeout(t), 300)
        t.getroot().set("scripttimeout", "x")
        self.assertEqual(l6f_labmeta.script_timeout(t), l6f_labmeta.DEFAULT_SCRIPT_TIMEOUT)
        self.assertTrue(l6f_labmeta.public(t)["locked"])

    HOSTILE = ('<img src=x onerror="alert(1)"><svg onload="alert(2)"><script>alert(3)</script></svg><svg/><p>ok '
               '<a href="javascript:alert(4)">j</a><a href=" jav&#x09;ascript:alert(5)">k</a><a href="JaVaScRiPt:alert(6)">l</a>'
               '<a href="&#106;avascript:alert(7)">m</a><b onmouseover="alert(8)">b</b></p><math><mi>x</mi></math>'
               '<iframe srcdoc="<script>alert(9)</script>"></iframe><!-- <img src=x onerror=alert(10)> -->')

    def test_hostile_body_in_the_lab_file_is_sanitised_on_the_way_out(self):
        """Review L6f2 item 2: a body written into the lab file unchecked (an import, a lab moved in, EVE's API) is
        sanitised by public() (GET /lab/details, the snapshot's lab.meta) and in set_meta's prev, never sent raw."""
        t = tree()
        ET.SubElement(t.getroot(), "body").text = self.HOSTILE
        body = l6f_labmeta.public(t)["body"]
        for bad in ("<img", "onerror", "<svg", "onload", "<script", "javascript", "alert(", "<iframe", "srcdoc", "onmouseover", "<math"):
            self.assertNotIn(bad.lower(), body.lower())
        self.assertTrue(body.startswith("<p>ok <a>j</a><a>k</a><a>l</a><a>m</a><b>b</b></p>"), body)
        self.assertEqual(l6f_labmeta.meta(t)["body"], self.HOSTILE)                        # the file itself is not rewritten by a read
        prev = {}
        l6f_ops.apply(t, {"op": "set_meta", "attrs": {"body": "<p>new</p>"}}, prev)
        self.assertNotIn("onerror", prev["attrs"]["body"])                                  # the event's prev: no raw body either
        self.assertNotIn("<img", json.dumps(prev))


class Pictures(unittest.TestCase):
    def test_map_read_and_written_in_eve_form(self):
        html = ("<map><area shape='rect' coords='110,80,10,20' href='telnet://{{IP}}:{{NODE3}}' onclick='x()'>"
                "<area shape='circle' coords='50,50,10' href='http://example.org/'><area shape='poly' coords='1,1,2'>"
                "<area shape='star' coords='1,2,3'><area coords='0,0,5,5' href='javascript:alert(1)'></map>")
        a = l6f_picmaps.parse_map(html)
        self.assertEqual([(x["shape"], x["coords"], x["node"]) for x in a], [("rect", [10, 20, 110, 80], 3), ("circle", [50, 50, 10], None), ("rect", [0, 0, 5, 5], None)])
        self.assertEqual(l6f_picmaps.clean_map(html),
                         "<area shape='rect' coords='10,20,110,80' href='telnet://{{IP}}:{{NODE3}}'>\n"
                         "<area shape='circle' coords='50,50,10' href='http://example.org/'>\n<area shape='rect' coords='0,0,5,5'>")
        self.assertEqual(l6f_picmaps.nodes_named(html), [3])
        self.assertEqual(l6f_picmaps.parse_map(l6f_picmaps.build_map([{"shape": "poly", "coords": [1, 1, 50, 1, 25, 40], "node": 7}]))[0]["node"], 7)
        for bad in ([{"shape": "rect", "coords": [1, 2, 3]}], [{"shape": "x", "coords": [1, 2, 3, 4]}], [{"shape": "rect", "coords": [1, 2, 3, 4], "href": "file:///etc"}], "x"):
            with self.subTest(bad=bad):
                self.assertRaises(l6f_picmaps.Bad, l6f_picmaps.build_map, bad)

    def test_image_read_from_its_bytes(self):
        self.assertEqual(l6f_picmaps.image_info(png(30, 20)), ("image/png", 30, 20))
        gif = b"GIF89a" + struct.pack("<HH", 7, 9) + b"\x00" * 10
        self.assertEqual(l6f_picmaps.image_info(gif), ("image/gif", 7, 9))
        jpg = b"\xff\xd8\xff\xe0" + struct.pack(">H", 4) + b"JF" + b"\xff\xc0" + struct.pack(">HBHH", 11, 8, 48, 64) + b"\x00" * 8
        self.assertEqual(l6f_picmaps.image_info(jpg), ("image/jpeg", 64, 48))
        self.assertRaises(l6f_picmaps.Bad, l6f_picmaps.image_info, b"<svg onload='x'/>")
        op = l6f_picmaps.check_op({"op": "add_picture", "name": " plan ", "type": "text/html", "data": base64.b64encode(png(4, 3)).decode()})
        self.assertEqual((op["type"], op["width"], op["height"], op["name"]), ("image/png", 4, 3, "plan"))
        self.assertRaises(l6f_picmaps.Bad, l6f_picmaps.check_op, {"op": "add_picture", "data": "!!"})


class OpsAndRoundTrip(unittest.TestCase):
    """Every new lab element, made by its op, survives YAML and .unl exactly (labstore = lane L2's format)."""

    def made(self):
        t = tree()
        b64 = base64.b64encode(png(8, 6)).decode()
        for op in ({"op": "set_switch", "id": 2, "attrs": {"switchports": "1=trunk 10,20 native 1; 2=qinq 30"}},
                   {"op": "set_switch", "id": 3, "attrs": {"dlcis": "0:102=1:201"}},
                   {"op": "set_switch", "id": 5, "attrs": {"vcs": "0:1:100=1:2:200; 2:5=3:6", "serial": "6"}},
                   {"op": "set_network", "id": 2, "attrs": {"ovs_controller": "tcp:192.0.2.1:6653", "ovs_protocols": "OpenFlow13"}},
                   {"op": "set_network", "id": 1, "attrs": {"name_at": "-40,25"}},
                   {"op": "set_node", "id": 1, "attrs": {"name_at": "12,-30"}},
                   {"op": "set_meta", "attrs": {"author": "Ana", "description": "two lines\nof text", "body": "<p>do <b>this</b></p><script>x</script>",
                                                "scripttimeout": "900", "version": "3"}},
                   {"op": "add_picture", "name": "plan", "data": b64, "areas": [{"shape": "rect", "coords": [1, 1, 5, 5], "node": 2}]},
                   {"op": "serial_link", "a": {"node": 1, "iface": 1, "iface_name": "s1/0"}, "b": {"node": 3, "iface": 0, "iface_name": "s0"}}):
            l6f_ops.apply(t, op, {})
        return t

    def test_ops_write_and_say_what_they_replaced(self):
        t = tree()
        prev = {}
        out = l6f_ops.apply(t, {"op": "set_switch", "id": 2, "attrs": {"switchports": "1=access 10"}}, prev)
        self.assertEqual(out["attrs"], {"switchports": "1=access 10"})
        self.assertEqual(prev, {"attrs": {"switchports": None}})
        l6f_ops.apply(t, {"op": "set_switch", "id": 2, "attrs": {"switchports": ""}})
        self.assertNotIn("switchports", t.getroot().find(".//node[@id='2']").attrib)          # all default again: no attribute
        with self.assertRaises(unl.OpError) as e:
            l6f_ops.apply(t, {"op": "set_switch", "id": 1, "attrs": {"switchports": ""}})
        self.assertEqual(e.exception.code, 400)

    def test_the_port_count_and_its_table_are_one_change_and_one_undo(self):
        """Audit 12-13, C2-19: the switch popup sent set_node (ethernet) then set_switch: two changes, two undo steps."""
        t = tree()
        e = t.getroot().find(".//node[@id='2']")
        was = e.get("ethernet")
        prev = {}
        out = l6f_ops.apply(t, {"op": "set_switch", "id": 2, "attrs": {"ethernet": "12", "switchports": "11=access 20"}}, prev)
        self.assertEqual(out["attrs"], {"ethernet": "12", "switchports": "11=access 20"})
        self.assertEqual(prev, {"attrs": {"ethernet": was, "switchports": None}})                     # the one undo puts both back
        with self.assertRaises(unl.OpError):                                                          # the table names e11
            l6f_ops.apply(t, {"op": "set_switch", "id": 2, "attrs": {"ethernet": "8"}})
        sw = {"type": "ethswitch", "ethernet": "8", "interfaces": {6: {"network_id": "3"}}}
        self.assertRaises(Bad, l6f_switches.check_attrs, sw, {"ethernet": "4"})                       # e6 has a cable
        self.assertEqual(l6f_switches.check_attrs(sw, {"ethernet": "7"}), {"ethernet": "7"})
        self.assertRaises(Bad, l6f_switches.check_attrs, {"type": "frswitch", "serial": "4"}, {"ethernet": "2"})
        self.assertRaises(Bad, l6f_switches.check_attrs, sw, {"ethernet": "65"})
        self.assertEqual(l6f_switches.check_attrs({"type": "ethhub"}, {"ethernet": ""}), {"ethernet": "8"})   # undo to "none stored"
        before = ET.tostring(t.getroot())
        for bad in ({"op": "set_network", "id": 1, "attrs": {"ovs_stp": "1"}}, {"op": "set_meta", "attrs": {"lock": "7"}},
                    {"op": "add_picture", "name": "x", "data": "bm90IGFuIGltYWdl"}, {"op": "set_switch", "id": 9, "attrs": {}}):
            with self.subTest(bad=bad), self.assertRaises(unl.OpError):
                l6f_ops.apply(t, bad, {})
        self.assertEqual(ET.tostring(t.getroot()), before)                                 # a refused op changes nothing
        self.assertEqual(l6f_ops.apply(t, {"op": "move", "node": 1, "left": 5, "top": 6}, {})["op"], "move")   # unl's ops as before

    def test_every_element_round_trips_through_yaml_and_unl(self):
        lab = labstore.Lab(self.made())
        meta, pics, view = lab.meta(), lab.pictures(), lab.view()
        self.assertEqual(meta["body"], "<p>do <b>this</b></p>")                              # the script was taken out
        self.assertEqual(pics[1]["map"], "<area shape='rect' coords='1,1,5,5' href='telnet://{{IP}}:{{NODE2}}'>")
        text = lab.to_yaml()
        for needle in ('switchports: "1=trunk 10,20 native 1; 2=qinq 30"', "dlcis: \"0:102=1:201\"", "ovs_controller:", "author: Ana", "map:"):
            self.assertIn(needle, text)
        back = labstore.from_yaml(text)
        self.assertEqual(back.to_yaml(), text)
        self.assertEqual((back.meta(), back.pictures(), back.view()), (meta, pics, view))
        self.assertEqual(back.view()["nodes"][3]["interfaces"][0], {"name": "s0", "type": "serial", "network_id": 0, "remote_id": 1, "remote_if": 1})
        self.assertEqual(labstore.lost_between(lab.tree, back.tree), [])
        unl_text = back.to_unl()
        again = labstore.Lab(unl.load(unl_text))
        self.assertEqual((again.meta(), again.pictures(), again.view()), (meta, pics, view))

    def test_pictures_edit_and_delete(self):
        t = self.made()
        l6f_ops.apply(t, {"op": "set_picture", "id": 1, "name": "floor", "areas": [{"shape": "circle", "coords": [4, 4, 2], "node": 3}]})
        p = labstore.Lab(t).pictures()[1]
        self.assertEqual((p["name"], l6f_picmaps.nodes_named(p["map"])), ("floor", [3]))
        prev = {}
        l6f_ops.apply(t, {"op": "delete_picture", "id": 1}, prev)
        self.assertEqual(labstore.Lab(t).pictures(), {})
        self.assertEqual(prev["name"], "floor")

    def test_picture_ops_events_carry_no_bytes_and_undo_uses_the_kept_ones(self):
        """Review L6f2 item 3: an event (every page, the lab's history) never holds a picture's bytes; a delete or a
        replace keeps the old bytes server-side, named by `kept` in its prev, and the undo sends that name back."""
        t = tree()
        big = base64.b64encode(png(8, 6) + b"\0" * (1 << 20)).decode()
        prev = {}
        norm = l6f_ops.apply(t, {"op": "add_picture", "name": "plan", "data": big}, prev)
        self.assertEqual(norm["data"], big)                                                 # the whole op: the replay needs it
        shown = l6f_ops.shown(norm)
        self.assertNotIn("data", shown)
        self.assertLess(len(json.dumps(shown)), 1024)
        self.assertEqual(shown["id"], 1)
        text = {"op": "add_text", "data": "x"}
        self.assertIs(l6f_ops.shown(text), text)                                            # other ops' data (a text object) stays
        other = base64.b64encode(png(4, 4)).decode()
        prev = {}
        l6f_ops.apply(t, {"op": "set_picture", "id": 1, "data": other}, prev)
        self.assertNotIn("data", prev)
        self.assertLess(len(json.dumps(prev)), 1024)
        l6f_ops.apply(t, {"op": "set_picture", "id": 1, "kept": prev["kept"]})            # undo of the replace
        self.assertEqual(labstore.Lab(t).pictures()[1]["data"], big)
        prev = {}
        l6f_ops.apply(t, {"op": "delete_picture", "id": 1}, prev)
        self.assertNotIn("data", prev)
        self.assertLess(len(json.dumps(prev)), 1024)
        back = l6f_ops.apply(t, {"op": "add_picture", "id": 1, "name": prev["name"], "map": prev.get("map"), "kept": prev["kept"]})   # undo
        self.assertNotIn("kept", back)
        self.assertEqual(labstore.Lab(t).pictures()[1]["data"], big)
        t2 = tree()
        t2.getroot().set("id", "99999999-2222-3333-4444-555555555555")                     # another lab never gets these bytes
        with self.assertRaises(unl.OpError) as e:
            l6f_ops.apply(t2, {"op": "add_picture", "name": "x", "kept": prev["kept"]})
        self.assertEqual(e.exception.code, 409)
        with self.assertRaises(unl.OpError):
            l6f_ops.apply(t, {"op": "add_picture", "name": "x", "kept": "0" * 64})



class PictureCoordinates(unittest.TestCase):
    def test_a_coordinate_too_large_for_a_number_leaves_out_its_area_only(self):
        """Codex part 3, B27: inf or 1e999 raised OverflowError and the lab's whole list of pictures failed."""
        import l6f_picmaps
        self.assertIsNone(l6f_picmaps._coords("rect", "0,0,1e999,5"))
        self.assertIsNone(l6f_picmaps._coords("circle", "inf,2,3"))
        self.assertEqual(l6f_picmaps._coords("rect", "0,0,10,5"), [0, 0, 10, 5])


class EmbedIsVoid(unittest.TestCase):
    def test_an_embed_hides_nothing_that_follows_it(self):
        """Codex part 3, B26: <embed> has no end tag; counted as a region, it hid every instruction after it, and a save
        then lost them for good."""
        import l6f_labmeta
        out = l6f_labmeta.sanitize_body('<p>one</p><embed src="x.swf"><p>Step 2: ping R2</p><img src="y.png"><p>Step 3</p>')
        self.assertIn("Step 2: ping R2", out)
        self.assertIn("Step 3", out)
        self.assertNotIn("embed", out)
        self.assertNotIn("img", out)
        self.assertNotIn("alert", l6f_labmeta.sanitize_body("<object><p>alert</p></object><p>kept</p>"))   # a region still is one


if __name__ == "__main__":
    unittest.main()


class SuperscriptDigits(unittest.TestCase):
    """A hand-edited or foreign lab with "²" where a number goes: refused or left out, never a crash (L2j follow-up)."""

    def test_script_timeout_and_colspan_ignore_superscript_digits(self):
        import xml.etree.ElementTree as ET
        import l6f_labmeta
        root = ET.fromstring('<lab name="x" id="y" scripttimeout="²"/>')
        self.assertEqual(l6f_labmeta.script_timeout(root), l6f_labmeta.DEFAULT_SCRIPT_TIMEOUT)

    def test_node_dict_skips_superscript_interface_id(self):
        import xml.etree.ElementTree as ET
        import l6f_ops
        e = ET.fromstring('<node id="1"><interface id="²" name="e0"/><interface id="2" name="e1"/></node>')
        self.assertEqual(list(l6f_ops._node_dict(e)["interfaces"]), [2])

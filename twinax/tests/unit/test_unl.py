import os, sys, unittest, unittest.mock
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import unl  # noqa: E402

SAMPLE = open(os.path.join(os.path.dirname(__file__), "fixtures", "sample.unl")).read()
BARE = '<lab name="e" id="e"/>'                              # a lab file with no <topology> and no <objects>
ODD = (SAMPLE.replace('config="0" left="220" top="300"', 'config="0" left="abc" top=""', 1)   # hand-edited positions
       .replace('config="0" left="620" top="300"', 'config="0" left="620.6" top="300"', 1))
assert ODD.count('left="abc"') == 1 and ODD.count('left="620.6"') == 1


def same(a, b):
    """Element trees equal in tag, attributes and text (whitespace-only text ignored)."""
    if a.tag != b.tag or a.attrib != b.attrib or (a.text or "").strip() != (b.text or "").strip():
        return False
    return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))


class Unl(unittest.TestCase):
    def setUp(self):
        self.t = unl.load(SAMPLE)

    def node(self, i):
        return self.t.getroot().find(f"./topology/nodes/node[@id='{i}']")

    def test_roundtrip_keeps_unknown(self):
        out = unl.dump(self.t)
        self.assertTrue(out.startswith('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'))
        again = ET.fromstring(out.encode())
        self.assertTrue(same(ET.fromstring(SAMPLE.encode()), again))
        self.assertEqual(again.find("./topology/nodes/node[@id='1']").get("foo"), "bar")
        self.assertIsNotNone(again.find("./objects/configs/config[@id='1']"))
        self.assertIsNotNone(again.find("./objects/textobjects/textobject[@id='1']"))

    def test_a_character_xml_cannot_hold_never_leaves_a_file_no_reader_opens(self):
        """Audit 12-13, B1-01/B1-02: a terminal escape in a node name (canvas) or a text field (API) was written as it was;
        the next load failed "not well-formed" and the lab could not be opened again."""
        unl.apply(self.t, {"op": "set_node", "id": 1, "attrs": {"name": "R\x1b[0m"}})
        self.node(2).set("icon", "a\x00b")
        self.t.getroot().set("description", "x\x0b\x0c\x1f￾￿\ud800y\tz")
        again = unl.load(unl.dump(self.t))
        self.assertEqual(again.getroot().find("./topology/nodes/node[@id='1']").get("name"), "R�[0m")
        self.assertEqual(again.getroot().get("description"), "x" + "�" * 6 + "y\tz")   # tab, newline, CR are XML
        self.assertEqual(unl.dump(again), unl.dump(unl.load(unl.dump(again))))                # stable once written

    def test_a_port_count_has_a_ceiling_everywhere(self):
        """Audit 12-13, B1-03 (Duet ran it): ethernet=2000000 was saved; every listing then took 25 s and 800 MB."""
        with self.assertRaises(unl.OpError):
            unl.apply(self.t, {"op": "set_node", "id": 1, "attrs": {"ethernet": 2000000}})
        with self.assertRaises(unl.OpError):
            unl.apply(self.t, {"op": "add_node", "nodes": [{"id": 90, "name": "x", "type": "qemu", "ethernet": "129"}]})
        unl.apply(self.t, {"op": "set_node", "id": 1, "attrs": {"ethernet": unl.MAX_PORTS}})
        text = SAMPLE.replace('<node id="1"', '<node serial="999999" id="1"', 1).replace('ethernet="', 'ethernet="2000000', 1)
        n = unl.load(text).getroot().find("./topology/nodes/node[@id='1']")
        self.assertEqual((n.get("ethernet"), n.get("serial")), (str(unl.MAX_PORTS), str(unl.MAX_PORTS)))   # an imported file
        import importlib
        ifnames = importlib.import_module("eveapi.ifnames")
        self.assertEqual(len(ifnames.ethernets({"type": "qemu", "template": "x", "ethernet": 2000000}, {})), unl.MAX_PORTS)

    def test_a_port_count_written_another_way_has_the_same_ceiling(self):
        """Duet's round 3, B1-03 (ran it): `+2000000` in an imported file passed the ceiling and built 2,000,000 ports; so
        did an interface with the id 1999999. Every spelling a reader takes, through the readers themselves."""
        import clusterspec, devtypes, engineobj
        lab = lambda eth, iface="0": unl.view(unl.load(
            f'<lab><topology><nodes><node id="1" type="qemu" template="x" ethernet="{eth}">'
            f'<interface id="{iface}" name="far" type="ethernet" network_id="1"/></node></nodes></topology></lab>'))
        def most(v):
            obj = engineobj.node_object({"view": v}, 1)
            return max(len(clusterspec.ports_of("l", v, 1, 0, {}, lambda *a: None)), obj["ethernet"])
        with unittest.mock.patch.object(devtypes, "iface_names", lambda t, n: self.assertLessEqual(n, 256) or ["e"] * n):
            for eth in ("+2000000", " 2000000 ", "2000000x", "2_000_000", "2000000.5", "0002000000", "9" * 5000, "+" + "0" * 5000 + "2000000"):
                self.assertEqual(most(lab(eth)), unl.MAX_PORTS, eth[:20])
            for eth, want in (("4", 4), (" +4", 4), ("128", 128), ("-5", 1), ("", 1), ("x", 1)):
                self.assertEqual(most(lab(eth)), want, eth)
            self.assertEqual(most(lab("4", "1999999")), 4)
            self.assertEqual(most(lab("4", "63")), 64)                       # an IOL port's own id still counts
            self.assertEqual(engineobj.node_object({"view": lab("4", "-9")}, 1)["interfaces"][0]["name"], "far")   # no such port: its own name

    def test_view_shape(self):
        v = unl.view(self.t)
        self.assertEqual(v["nodes"][3]["template"], "fortinet")
        self.assertEqual(v["nodes"][1]["interfaces"][0]["network_id"], 1)
        self.assertEqual(v["networks"][1]["name"], "LAN")
        self.assertEqual(v["texts"][1]["name"], "txt 1")

    def test_view_serial_ends(self):
        """L2e: a serial cable's other end (remote_id, remote_if) is in the view, as ints, only when the file has it."""
        t = unl.load('<lab><topology><nodes><node id="2" type="iol">'
                     '<interface id="0" name="e0/0" type="ethernet" network_id="1"/>'
                     '<interface id="16" name="s1/0" type="serial" remote_id="3" remote_if="16"/>'
                     '<interface id="17" name="s1/1" type="serial" remote_id="0" remote_if="0"/>'
                     '<interface id="18" name="s1/2" type="serial" remote_id="3"/>'
                     '<interface id="19" name="s1/3" type="serial" remote_id="x" remote_if=""/>'
                     '</node></nodes></topology></lab>')
        ifs = unl.view(t)["nodes"][2]["interfaces"]
        self.assertEqual(ifs[0], {"name": "e0/0", "type": "ethernet", "network_id": 1})
        self.assertEqual(ifs[16], {"name": "s1/0", "type": "serial", "network_id": 0, "remote_id": 3, "remote_if": 16})
        self.assertEqual(ifs[17], {"name": "s1/1", "type": "serial", "network_id": 0, "remote_id": 0, "remote_if": 0})
        self.assertEqual(ifs[18], {"name": "s1/2", "type": "serial", "network_id": 0, "remote_id": 3})
        self.assertEqual(ifs[19], {"name": "s1/3", "type": "serial", "network_id": 0})     # not a number: left out, no crash

    def test_view_and_serial_ends_with_odd_numbers(self):
        """L2i: "²" passes isdigit() and "--5" passes lstrip("-").isdigit(), and int() refuses both: the view leaves such a
        value as text (a serial end out), and the serial cable lookups skip it, instead of raising."""
        t = unl.load('<lab><topology><nodes><node id="2" type="iol" left="--5" top="\u00b2">'
                     '<interface id="16" name="s1/0" type="serial" remote_id="\u00b2" remote_if="16"/>'
                     '<interface id="17" name="s1/1" type="serial" remote_id="3" remote_if="--5"/>'
                     '<interface id="18" name="s1/2" type="serial" remote_id="--5" remote_if="\u00b2"/>'
                     '<interface id="19" name="s1/3" type="serial" remote_id="-3" remote_if="-"/>'
                     '</node><node id="3" type="iol"/></nodes></topology></lab>')
        v = unl.view(t)
        self.assertEqual((v["nodes"][2]["left"], v["nodes"][2]["top"]), ("--5", "\u00b2"))
        ifs = v["nodes"][2]["interfaces"]
        self.assertEqual([ifs[k].get("remote_id") for k in (16, 17, 18, 19)], [None, 3, None, -3])
        self.assertEqual([ifs[k].get("remote_if") for k in (16, 17, 18, 19)], [16, None, None, None])
        before = unl.dump(t)
        unl.apply(t, {"op": "delete_node", "id": 3})           # looks for serial halves pointing at 3: none is whole
        self.assertIn('remote_id="3"', unl.dump(t))
        unl.apply(t, {"op": "detach", "node": 2, "iface": 16})
        self.assertNotEqual(unl.dump(t), before)

    # L2j: every other spot that read a number from the file with isdigit() (or none) before int()
    ODD_IDS = ("²", "--5", "", "-", "x")

    def test_next_id_skips_ids_that_are_not_numbers(self):
        """_next_id: a network, text or picture id "²" (isdigit() but not int()) or "--5" is skipped, never raised on;
        a negative one is no id to count from either."""
        for bad in self.ODD_IDS + ("-7",):
            t = unl.load(f'<lab><topology><nodes><node id="1" name="A"/><node id="2" name="B"/></nodes><networks>'
                         f'<network id="{bad}" type="bridge"/><network id="3" type="bridge"/></networks></topology>'
                         f'<objects><textobjects><textobject id="{bad}" type="text"/></textobjects></objects></lab>')
            self.assertEqual(unl.apply(t, {"op": "add_network"})["id"], 4, bad)
            self.assertEqual(unl.apply(t, {"op": "link", "a": {"node": 1, "iface": 0}, "b": {"node": 2, "iface": 0}})["network"], 5)
            self.assertEqual(unl.apply(t, {"op": "add_text"})["id"], 1, bad)
            self.assertEqual(unl._next_id(ET.fromstring(f'<p><picture id="{bad}"/></p>'), "picture"), 1, bad)

    def test_detach_on_a_node_whose_id_is_not_a_number(self):
        """_detach: a node id "²" passed isdigit() and then raised in _pointing's int(); now it frees the port only."""
        for bad in self.ODD_IDS:
            t = unl.load(f'<lab><topology><nodes><node id="{bad}"><interface id="0" name="e0" type="ethernet" '
                         f'network_id="1"/></node><node id="3"><interface id="16" name="s1/0" type="serial" remote_id="1" '
                         f'remote_if="0"/></node></nodes><networks><network id="1" visibility="0"/></networks></topology></lab>')
            n = t.getroot().find("topology/nodes/node")
            self.assertEqual(unl._detach(t.getroot(), n, 0), [], bad)
            self.assertIsNone(n.find("interface"), bad)
            self.assertIsNone(t.getroot().find("topology/networks/network"), bad)     # the dead hidden bridge went too
            self.assertIsNotNone(t.getroot().find("topology/nodes/node[@id='3']/interface"), bad)    # not its cable

    def test_delete_node_with_an_interface_id_that_is_not_a_number(self):
        """delete_node: a serial half pointing at its own node, on an interface id "²", raised in int(); it is now not
        one of the node's own cables to report (its other half is), and the node goes."""
        for bad in self.ODD_IDS:
            t = unl.load(f'<lab><topology><nodes><node id="2" type="iol">'
                         f'<interface id="{bad}" name="s1/0" type="serial" remote_id="2" remote_if="17"/>'
                         f'<interface id="17" name="s1/1" type="serial" remote_id="2" remote_if="16"/>'
                         f'</node></nodes></topology></lab>')
            r = unl.apply(t, {"op": "delete_node", "id": 2})
            self.assertIsNone(r.get("serial"), bad)
            self.assertIsNone(t.getroot().find("topology/nodes/node"), bad)

    def test_view_network_id_that_is_not_a_number(self):
        """_iface_view: network_id "x", "²" or "--5" raised in int(); it names no network the view has: 0, as a missing one."""
        for bad in self.ODD_IDS:
            t = unl.load(f'<lab><topology><nodes><node id="1"><interface id="0" name="e0" type="ethernet" network_id="{bad}"/>'
                         f'<interface id="1" name="e1" type="ethernet" network_id="-2"/></node></nodes></topology></lab>')
            ifs = unl.view(t)["nodes"][1]["interfaces"]
            self.assertEqual((ifs[0]["network_id"], ifs[1]["network_id"]), (0, -2), bad)

    def test_view_leaves_out_items_whose_id_is_not_a_number(self):
        """view(): an interface or text id "²" raised in int() (a missing text id in d["id"]); a node or network with such
        an id was keyed by its text, which callers then sort with the int keys. All four are left out; the file keeps them."""
        for bad in self.ODD_IDS:
            text = (f'<lab><topology><nodes><node id="1"><interface id="{bad}" name="x" type="ethernet" network_id="1"/>'
                    f'<interface id="2" name="e2" type="ethernet" network_id="1"/></node><node id="{bad}" name="odd"/>'
                    f'</nodes><networks><network id="1"/><network id="{bad}"/></networks></topology><objects><textobjects>'
                    f'<textobject id="{bad}" name="odd"/><textobject id="4" name="t"/><textobject name="no id"/></textobjects>'
                    f'</objects></lab>')
            t = unl.load(text)
            v = unl.view(t)
            self.assertEqual((list(v["nodes"]), list(v["nodes"][1]["interfaces"]), list(v["networks"]), list(v["texts"])),
                             ([1], [2], [1], [4]), bad)
            self.assertTrue(same(t.getroot(), ET.fromstring(text)), bad)

    def test_an_id_with_a_quote_in_it(self):
        """_drop_network/_tidy_hidden looked a network_id from the file up with an XPath predicate: a quote in it raised
        SyntaxError ("invalid predicate") on detach, attach and delete_node. The lookup is now a plain compare."""
        text = ('<lab><topology><nodes><node id="1"><interface id="0" name="e0" type="ethernet" network_id="a\'b"/>'
                '<interface id="1" name="e1" type="ethernet" network_id="a\'b"/></node><node id="2"><interface id="0" '
                'name="e0" type="ethernet" network_id="a\'b"/></node></nodes><networks><network id="a\'b" visibility="0"/>'
                '<network id="9" visibility="1"/></networks></topology></lab>')
        for ops, kept in (([{"op": "attach", "node": 1, "iface": 1, "network": 9}], True),     # two ends left: kept
                          ([{"op": "detach", "node": 1, "iface": 0}], True),
                          ([{"op": "detach", "node": 1, "iface": 0}, {"op": "delete_node", "id": 2}], False),
                          ([{"op": "delete_node", "id": 1}], False)):                       # one end left: a dead link
            t = unl.load(text)
            for op in ops:
                unl.apply(t, op)
            self.assertIsNotNone(t.getroot().find("topology/networks/network[@id='9']"), ops)
            self.assertEqual(len(t.getroot().findall("topology/networks/network")) == 2, kept, ops)
            unl.view(t)

    def test_infinity_as_an_id_is_refused(self):
        """_int: JSON's Infinity (json.loads gives float inf) raised OverflowError in int(): a 400 like any bad id now."""
        import json
        for op in ({"op": "delete_node", "id": "Infinity"}, {"op": "move", "node": "-Infinity", "left": 1, "top": 1},
                   {"op": "add_network", "visibility": "Infinity"}, {"op": "add_text", "id": "Infinity"}):
            op = json.loads(json.dumps(op).replace('"Infinity"', "Infinity").replace('"-Infinity"', "-Infinity"))
            before = unl.dump(self.t)
            with self.assertRaises(unl.OpError, msg=op) as e:
                unl.apply(self.t, op)
            self.assertEqual(e.exception.code, 400)
            self.assertEqual(unl.dump(self.t), before)

    def test_move(self):
        unl.apply(self.t, {"op": "move", "node": 1, "left": 10, "top": 20})
        self.assertEqual((self.node(1).get("left"), self.node(1).get("top")), ("10", "20"))

    def test_move_many(self):
        unl.apply(self.t, {"op": "move_many", "items": [{"kind": "node", "id": 2, "left": 5, "top": 6},
                                                          {"kind": "network", "id": 1, "left": 7, "top": 8}]})
        self.assertEqual(self.node(2).get("left"), "5")
        self.assertEqual(self.t.getroot().find("./topology/networks/network[@id='1']").get("top"), "8")

    def test_link_creates_hidden_bridge(self):
        unl.apply(self.t, {"op": "detach", "node": 1, "iface": 0})
        unl.apply(self.t, {"op": "detach", "node": 2, "iface": 0})
        r = unl.apply(self.t, {"op": "link", "a": {"node": 1, "iface": 0, "iface_name": "eth0"},
                                "b": {"node": 2, "iface": 0, "iface_name": "eth0"}})
        self.assertEqual(r["network"], 2)
        net = self.t.getroot().find("./topology/networks/network[@id='2']")
        self.assertEqual(net.get("visibility"), "0")
        self.assertEqual(self.node(1).find("interface[@id='0']").get("network_id"), "2")
        self.assertEqual(self.node(2).find("interface[@id='0']").get("network_id"), "2")
        unl.apply(self.t, {"op": "unlink", "network": 2})
        self.assertIsNone(self.t.getroot().find("./topology/networks/network[@id='2']"))
        self.assertIsNone(self.node(1).find("interface[@id='0']"))
        self.assertIsNone(self.node(2).find("interface[@id='0']"))

    def test_delete_node_frees_network(self):
        unl.apply(self.t, {"op": "detach", "node": 1, "iface": 0})
        unl.apply(self.t, {"op": "detach", "node": 2, "iface": 0})
        r = unl.apply(self.t, {"op": "link", "a": {"node": 1, "iface": 0, "iface_name": "eth0"},
                                "b": {"node": 2, "iface": 0, "iface_name": "eth0"}})
        unl.apply(self.t, {"op": "delete_node", "id": 1})
        self.assertIsNone(self.node(1))
        self.assertIsNone(self.t.getroot().find(f"./topology/networks/network[@id='{r['network']}']"))
        self.assertIsNone(self.node(2).find("interface[@id='0']"))
        self.assertIsNotNone(self.t.getroot().find("./topology/networks/network[@id='1']"))  # visible LAN stays

    def test_delete_node_removes_config(self):
        unl.apply(self.t, {"op": "delete_node", "id": 1})
        self.assertIsNone(self.t.getroot().find("./objects/configs/config[@id='1']"))

    def test_attach_and_networks(self):
        r = unl.apply(self.t, {"op": "add_network", "name": "WAN", "type": "bridge", "left": 1, "top": 2, "visibility": 1})
        unl.apply(self.t, {"op": "attach", "node": 3, "iface": 2, "iface_name": "port3", "network": r["id"]})
        i = self.node(3).find("interface[@id='2']")
        self.assertEqual((i.get("name"), i.get("type"), i.get("network_id")), ("port3", "ethernet", str(r["id"])))
        unl.apply(self.t, {"op": "delete_network", "id": r["id"]})
        self.assertIsNone(self.node(3).find("interface[@id='2']"))

    def test_a_name_put_by_hand_is_kept_and_only_as_two_whole_numbers(self):
        # owner 12-24: a device's name dragged on the drawing stays there (name_at "x,y"; "" = placed again)
        prev = {}
        unl.apply(self.t, {"op": "set_node", "id": 1, "attrs": {"name_at": "-30,42"}}, prev)
        self.assertEqual(self.node(1).get("name_at"), "-30,42")
        self.assertEqual(prev["attrs"], {"name_at": None})
        unl.apply(self.t, {"op": "set_node", "id": 1, "attrs": {"name_at": ""}})
        self.assertEqual(self.node(1).get("name_at"), "")
        for bad in ("1,2,3", "a,b", "12345,0", "1.5,2", "1, 2", "1,2\n"):
            with self.assertRaises(unl.OpError, msg=bad):
                unl.apply(self.t, {"op": "set_node", "id": 1, "attrs": {"name_at": bad}})
        self.assertEqual(self.node(1).get("name_at"), "")

    def test_set_node(self):
        unl.apply(self.t, {"op": "set_node", "id": 3, "attrs": {"name": "FW-A", "ram": 2048}})
        self.assertEqual((self.node(3).get("name"), self.node(3).get("ram")), ("FW-A", "2048"))

    def test_lock_and_front(self):
        unl.apply(self.t, {"op": "set_node", "id": 1, "attrs": {"locked": "1", "z": 5}})
        self.assertEqual((self.node(1).get("locked"), self.node(1).get("z")), ("1", "5"))

    def test_texts(self):
        r = unl.apply(self.t, {"op": "add_text", "name": "note", "type": "text", "data": "PGI+aGk8L2I+"})
        self.assertEqual(r["id"], 2)
        unl.apply(self.t, {"op": "set_text", "id": 2, "data": "eA=="})
        self.assertEqual(unl.view(self.t)["texts"][2]["data"], "eA==")
        unl.apply(self.t, {"op": "delete_text", "id": 2})
        self.assertNotIn(2, unl.view(self.t)["texts"])

    def test_texts_created_when_missing(self):
        t = unl.load('<?xml version="1.0"?><lab name="x" id="y"><topology><nodes/></topology></lab>')
        unl.apply(t, {"op": "add_text", "name": "n", "type": "text", "data": ""})
        self.assertIsNotNone(t.getroot().find("./objects/textobjects/textobject[@id='1']"))

    def test_bad_op(self):
        for op in ({"op": "nope"}, {"op": "set_node", "id": 3, "attrs": {"uuid": "x"}},
                   {"op": "move", "node": 99, "left": 1, "top": 1}, {"op": "move", "node": 1, "left": "a", "top": 1}):
            with self.assertRaises(unl.OpError) as e:
                unl.apply(self.t, op)
            self.assertEqual(e.exception.code, 400)

    def test_refused_network_add_leaves_nothing(self):
        """A bad value used to be found after an empty <network/> was appended: every later view raised KeyError."""
        labs = [SAMPLE, '<lab name="e" id="e"/>']
        for text in labs:
            for op in ({"op": "add_network", "visibility": "x"}, {"op": "add_network", "left": "a"},
                       {"op": "add_network", "top": None}, {"op": "add_network", "id": 1},
                       {"op": "add_network", "id": 0}, {"op": "add_network", "id": "x"}):
                t = unl.load(text)
                before = ET.tostring(t.getroot())
                if op.get("id") == 1 and text != SAMPLE:
                    continue
                with self.assertRaises(unl.OpError, msg=op):
                    unl.apply(t, op)
                self.assertEqual(ET.tostring(t.getroot()), before, op)
        unl.view(self.t)

    def test_add_node_refuses_one_id_twice(self):
        n = len(self.t.getroot().findall("./topology/nodes/node"))
        for items in ([{"id": 60, "name": "a"}, {"id": 60, "name": "b"}], [{"id": 60}, {"id": "60"}]):
            with self.assertRaises(unl.OpError) as e:
                unl.apply(self.t, {"op": "add_node", "nodes": items})
            self.assertEqual(e.exception.code, 400)
            self.assertEqual(len(self.t.getroot().findall("./topology/nodes/node")), n)
        r = unl.apply(self.t, {"op": "add_node", "nodes": [{"id": 60, "name": "a"}, {"id": 61, "name": "b"}]})
        self.assertEqual(r["ids"], [60, 61])

    def test_add_node_without_id_adds_nothing(self):
        """An item with no id (or not a whole number) used to fail after the items before it were appended."""
        before = unl.dump(self.t)
        for items in ([{"id": 50, "name": "ok"}, {"name": "no id"}], [{"id": 50}, {"id": "x"}], [{"id": None}]):
            with self.assertRaises(unl.OpError, msg=items) as e:
                unl.apply(self.t, {"op": "add_node", "nodes": items})
            self.assertEqual(e.exception.code, 400)
            self.assertEqual(unl.dump(self.t), before, items)

    def test_move_many_bad_item_moves_nothing(self):
        """A bad item used to be found after the items before it had moved."""
        before = unl.dump(self.t)
        good = {"kind": "node", "id": 1, "left": 1, "top": 1}
        for bad in ({"kind": "x"}, {"kind": "node", "id": 99, "left": 1, "top": 1},
                    {"kind": "network", "id": 1, "left": "a", "top": 1}, {"kind": "node", "id": 2, "left": 1}):
            with self.assertRaises(unl.OpError, msg=bad) as e:
                unl.apply(self.t, {"op": "move_many", "items": [good, bad]}, {})
            self.assertEqual(e.exception.code, 400)
            self.assertEqual(unl.dump(self.t), before, bad)

    # every op unl.apply knows, with calls it refuses (on SAMPLE: a lab that has all its containers)
    REFUSED = {
        "move": [{"op": "move"}, {"op": "move", "node": 99, "left": 1, "top": 1},
                 {"op": "move", "node": 1, "left": 1, "top": "a"}, {"op": "move", "network": 1, "left": None, "top": 1},
                 {"op": "move", "node": 1, "left": float("inf"), "top": 1}],
        "move_many": [{"op": "move_many", "items": [{"kind": "node", "id": 1, "left": 1, "top": 1},
                                                    {"kind": "network", "id": 1, "left": 2, "top": 2}, {"kind": "text"}]},
                      {"op": "move_many", "items": [{"kind": "node", "id": 1, "left": 1, "top": 1},
                                                    {"kind": "node", "id": 2, "left": 1, "top": "b"}]}],
        "set_node": [{"op": "set_node", "id": 99, "attrs": {"name": "x"}},
                     {"op": "set_node", "id": 1, "attrs": {"name": "x", "uuid": "y"}},
                     {"op": "set_node", "id": 1, "attrs": {"name": "x", "ram": "lots"}}],
        "add_node": [{"op": "add_node", "nodes": []}, {"op": "add_node", "nodes": [{"id": 50}, {"id": 1}]},
                     {"op": "add_node", "nodes": [{"id": 50}, {"id": 50}]},
                     {"op": "add_node", "nodes": [{"id": 50, "name": "ok"}, {"name": "no id"}]},
                     {"op": "add_node", "nodes": [{"id": 50}, {"id": "x"}]}],
        "delete_node": [{"op": "delete_node", "id": 99}, {"op": "delete_node", "id": "x"}],
        "add_network": [{"op": "add_network", "id": 1}, {"op": "add_network", "id": 0},
                        {"op": "add_network", "left": "a"}, {"op": "add_network", "visibility": "x"}],
        "delete_network": [{"op": "delete_network", "id": 99}, {"op": "delete_network"}],
        "attach": [{"op": "attach", "node": 99, "iface": 0, "network": 1},
                   {"op": "attach", "node": 3, "iface": 2, "network": 99},
                   {"op": "attach", "node": 3, "iface": "x", "network": 1},
                   {"op": "attach", "node": 3, "iface": 2, "network": 1, "type": "serial"}],
        "detach": [{"op": "detach", "node": 99, "iface": 0}, {"op": "detach", "node": 1, "iface": "x"}],
        "link": [{"op": "link", "a": {"node": 1, "iface": 5}, "b": {"node": 99, "iface": 5}},
                 {"op": "link", "a": {"node": 1, "iface": 5}, "b": {"node": 1, "iface": 5}},
                 {"op": "link", "a": {"node": 1, "iface": 5}, "b": {"node": 2, "iface": "x"}},
                 {"op": "link", "a": {"node": 1, "iface": 5}, "b": {"node": 2, "iface": 5, "type": "serial"}}],
        "set_config": [{"op": "set_config"}, {"op": "set_config", "node": 99, "config": "x"}, {"op": "set_config", "node": "x", "config": "x"},
                       {"op": "set_config", "node": 99, "boot_from_saved": True}, {"op": "set_config", "node": 1},
                       {"op": "set_config", "node": 1, "config": 5}, {"op": "set_config", "node": 1, "boot_from_saved": "yes"},
                       {"op": "set_config", "node": 1, "config": "kept", "boot_from_saved": 1},      # the second word is refused: nothing kept
                       {"op": "set_config", "node": 1, "config": "not base64 !", "b64": True}],
        "serial_link": [{"op": "serial_link", "a": {"node": 1, "iface": 16}, "b": {"node": 99, "iface": 16}},
                        {"op": "serial_link", "a": {"node": 1, "iface": 16}, "b": {"node": 1, "iface": 16}},
                        {"op": "serial_link", "a": {"node": 1, "iface": 0}, "b": {"node": 2, "iface": 16}},   # eth0
                        {"op": "serial_link", "a": {"node": 1, "iface": 16}, "b": {"node": 2, "iface": 16, "type": "ethernet"}},
                        {"op": "serial_link", "a": {"node": 1, "iface": 16}, "b": {"node": 2, "iface": "x"}},
                        {"op": "serial_link", "a": {"node": 1, "iface": 16}}],
        "serial_unlink": [{"op": "serial_unlink", "node": 99, "iface": 16}, {"op": "serial_unlink", "node": 1, "iface": 0},
                          {"op": "serial_unlink", "node": 1, "iface": 16}, {"op": "serial_unlink", "node": 1, "iface": "x"}],
        "unlink": [{"op": "unlink", "network": 99}, {"op": "unlink"}],
        "add_text": [{"op": "add_text", "id": 1}, {"op": "add_text", "id": "x"}],
        "set_text": [{"op": "set_text", "id": 99, "data": "x"}],
        "delete_text": [{"op": "delete_text", "id": 99}],
    }

    def test_every_refused_op_leaves_the_lab_byte_identical(self):
        """Any half-done edit is caught here: a refused call must not change unl.dump(tree) by one byte. A new op in
        unl.apply fails this test until it gets its refused calls above."""
        import inspect, re
        known = set(re.findall(r'kind == "(\w+)"', inspect.getsource(unl.apply)))
        self.assertEqual(set(self.REFUSED), known)
        for name, lab in (("sample", SAMPLE), ("bare", BARE), ("odd positions", ODD)):
            for op in [o for ops in self.REFUSED.values() for o in ops] + [{"op": "nope"}, {}]:
                t = unl.load(lab)
                before = unl.dump(t)
                if name == "bare" and op in self.BARE_ACCEPTS:
                    unl.apply(t, op, {})                    # an id that is free on a lab with nothing in it
                    continue
                with self.assertRaises(unl.OpError, msg=(name, op)):
                    unl.apply(t, op, {})
                self.assertEqual(unl.dump(t), before, (name, op))

    # REFUSED calls that only clash with SAMPLE's items, so the bare lab accepts them
    BARE_ACCEPTS = [{"op": "add_node", "nodes": [{"id": 50}, {"id": 1}]}, {"op": "add_network", "id": 1},
                    {"op": "add_text", "id": 1}]

    def test_bare_lab_gets_its_sections_only_from_a_successful_edit(self):
        t = unl.load(BARE)
        unl.view(t)
        self.assertEqual(unl.dump(t), unl.dump(unl.load(BARE)))      # looking does not add sections either
        unl.apply(t, {"op": "add_node", "nodes": [{"id": 1, "name": "a"}]})
        unl.apply(t, {"op": "add_text", "data": "x"})
        root = t.getroot()
        self.assertIsNotNone(root.find("topology/nodes/node[@id='1']"))
        self.assertIsNone(root.find("topology/networks"))
        self.assertIsNotNone(root.find("objects/textobjects/textobject[@id='1']"))

    def test_link_with_non_numeric_positions_in_the_file(self):
        t = unl.load(ODD)                                   # node 1: left="abc" top=""; node 2: left="620.6" top="300"
        out = unl.apply(t, {"op": "link", "a": {"node": 1, "iface": 5}, "b": {"node": 2, "iface": 5}})
        net = t.getroot().find(f"topology/networks/network[@id='{out['network']}']")
        self.assertEqual((net.get("left"), net.get("top")), ("310", "150"))    # a bad value counts as 0, as a missing one
        self.assertEqual(len(unl._members(t.getroot(), out["network"])), 2)


# three IOL routers: R2 has an Ethernet cable on e0/0, R3 a free serial port EVE wrote as remote_id="0", R4 nothing
SERIAL = ('<lab name="s" id="s"><topology><nodes>'
          '<node id="2" name="R2" type="iol" ethernet="1" serial="1" left="0" top="0">'
          '<interface id="0" name="e0/0" type="ethernet" network_id="1"/></node>'
          '<node id="3" name="R3" type="iol" ethernet="1" serial="1" left="0" top="0">'
          '<interface id="17" name="s1/1" type="serial" remote_id="0" remote_if="0"/></node>'
          '<node id="4" name="R4" type="iol" ethernet="1" serial="1" left="0" top="0"/>'
          '</nodes><networks><network id="1" type="bridge" name="LAN" left="0" top="0" visibility="1" icon="lan.png"/>'
          '</networks></topology></lab>')
CABLE = {"op": "serial_link", "a": {"node": 2, "iface": 16, "iface_name": "s1/0"}, "b": {"node": 3, "iface": 16, "iface_name": "s1/0"}}


class Serial(unittest.TestCase):
    """L2f: serial cables through unl.apply: serial_link / serial_unlink, and no half left pointing at nothing."""

    def setUp(self):
        self.t = unl.load(SERIAL)
        unl.apply(self.t, CABLE)

    def half(self, nid, iid):
        e = self.t.getroot().find(f"topology/nodes/node[@id='{nid}']/interface[@id='{iid}']")
        return None if e is None else dict(e.attrib)

    def dangling(self):
        """Every serial half whose other end is not a half pointing back at it."""
        v, bad = unl.view(self.t), []
        for nid, n in v["nodes"].items():
            for iid, f in n["interfaces"].items():
                if f["type"] == "serial" and f.get("remote_id"):
                    far = (v["nodes"].get(f["remote_id"]) or {"interfaces": {}})["interfaces"].get(f.get("remote_if", 0)) or {}
                    if (far.get("remote_id"), far.get("remote_if")) != (nid, iid):
                        bad.append((nid, iid))
        return bad

    def test_serial_link_writes_both_halves(self):
        self.assertEqual(self.half(2, 16), {"id": "16", "name": "s1/0", "type": "serial", "remote_id": "3", "remote_if": "16"})
        self.assertEqual(self.half(3, 16), {"id": "16", "name": "s1/0", "type": "serial", "remote_id": "2", "remote_if": "16"})
        self.assertEqual(self.half(2, 0)["network_id"], "1")                  # the Ethernet cable is untouched
        ifs = unl.view(self.t)["nodes"]
        self.assertEqual((ifs[2]["interfaces"][16]["remote_id"], ifs[3]["interfaces"][16]["remote_if"]), (3, 16))
        self.assertEqual(self.dangling(), [])
        # a free port EVE wrote as remote_id="0" is free: it takes the cable and keeps its name
        unl.apply(self.t, {"op": "serial_link", "a": {"node": 4, "iface": 16}, "b": {"node": 3, "iface": 17}})
        self.assertEqual(self.half(3, 17), {"id": "17", "name": "s1/1", "type": "serial", "remote_id": "4", "remote_if": "16"})
        self.assertEqual(self.half(4, 16), {"id": "16", "name": "16", "type": "serial", "remote_id": "3", "remote_if": "17"})
        # a cable from a device to itself (two of its own ports)
        unl.apply(self.t, {"op": "serial_link", "a": {"node": 4, "iface": 17}, "b": {"node": 4, "iface": 18}})
        self.assertEqual((self.half(4, 17)["remote_if"], self.half(4, 18)["remote_if"]), ("18", "17"))
        self.assertEqual(self.dangling(), [])

    def test_serial_link_refuses_an_end_that_is_not_free(self):
        # a half from another tool pointing at R4 s1/2, which has no half of its own: that port is taken too
        self.t.getroot().find("topology/nodes/node[@id='3']").append(
            ET.Element("interface", {"id": "18", "name": "s1/2", "type": "serial", "remote_id": "4", "remote_if": "18"}))
        for a, b, code in (({"node": 4, "iface": 16}, {"node": 2, "iface": 16}, 409),     # R2 s1/0 has the cable
                           ({"node": 3, "iface": 16}, {"node": 4, "iface": 16}, 409),     # so has R3 s1/0
                           ({"node": 2, "iface": 0}, {"node": 4, "iface": 16}, 400),      # e0/0 is not serial
                           ({"node": 4, "iface": 16}, {"node": 4, "iface": 18}, 409)):    # R4 s1/2 is pointed at
            before = unl.dump(self.t)
            with self.assertRaises(unl.OpError) as e:
                unl.apply(self.t, {"op": "serial_link", "a": a, "b": b})
            self.assertEqual(e.exception.code, code, (a, b))
            self.assertEqual(unl.dump(self.t), before, (a, b))

    def test_serial_unlink_and_its_undo(self):
        cabled = unl.dump(self.t)
        out = unl.apply(self.t, {"op": "serial_unlink", "node": 3, "iface": 16})          # from either end
        self.assertEqual((self.half(2, 16), self.half(3, 16)), (None, None))
        self.assertEqual(out["a"], {"node": 3, "iface": 16, "iface_name": "s1/0"})
        self.assertEqual(out["b"], {"node": 2, "iface": 16, "iface_name": "s1/0"})
        unl.apply(self.t, {"op": "serial_link", "a": out["a"], "b": out["b"]})          # the undo puts it back
        self.assertEqual(self.half(2, 16), {"id": "16", "name": "s1/0", "type": "serial", "remote_id": "3", "remote_if": "16"})
        self.assertEqual(self.half(3, 16), {"id": "16", "name": "s1/0", "type": "serial", "remote_id": "2", "remote_if": "16"})
        unl.apply(self.t, {"op": "serial_unlink", "node": 2, "iface": 16})
        self.assertEqual(unl.dump(self.t), unl.dump(unl.load(SERIAL)))                 # link + unlink = nothing
        with self.assertRaises(unl.OpError):
            unl.apply(self.t, {"op": "serial_unlink", "node": 2, "iface": 16})
        self.assertNotEqual(cabled, unl.dump(self.t))

    def test_detach_and_delete_node_clear_the_far_end(self):
        """The bug: detach and delete_node left the other half pointing at a port or a device that is gone."""
        out = unl.apply(self.t, {"op": "detach", "node": 2, "iface": 16})
        self.assertEqual((self.half(2, 16), self.half(3, 16)), (None, None))
        self.assertEqual(self.dangling(), [])
        self.assertEqual(out["serial"], [{"a": {"node": 2, "iface": 16, "iface_name": "s1/0"},
                                          "b": {"node": 3, "iface": 16, "iface_name": "s1/0"}}])
        unl.apply(self.t, {"op": "serial_link", **out["serial"][0]})                     # detach's undo
        self.assertEqual(self.half(3, 16)["remote_id"], "2")

        unl.apply(self.t, {"op": "serial_link", "a": {"node": 2, "iface": 17}, "b": {"node": 2, "iface": 18}})
        out = unl.apply(self.t, {"op": "delete_node", "id": 2})
        self.assertIsNone(self.half(3, 16))
        self.assertEqual(self.dangling(), [])
        self.assertEqual(out["serial"], [{"a": {"node": 2, "iface": 17, "iface_name": "17"}, "b": {"node": 2, "iface": 18, "iface_name": "18"}},
                                         {"a": {"node": 2, "iface": 16, "iface_name": "s1/0"}, "b": {"node": 3, "iface": 16, "iface_name": "s1/0"}}])
        # delete_node's undo: the node back, then its cables
        unl.apply(self.t, {"op": "add_node", "nodes": [{"id": 2, "name": "R2", "type": "iol"}]})
        for c in out["serial"]:
            unl.apply(self.t, {"op": "serial_link", **c})
        self.assertEqual(self.half(3, 16)["remote_id"], "2")
        self.assertEqual(self.half(2, 18)["remote_if"], "17")
        self.assertEqual(self.dangling(), [])

    def test_a_network_on_a_serial_end_lets_the_far_end_go(self):
        unl.apply(self.t, {"op": "attach", "node": 2, "iface": 16, "network": 1})
        self.assertEqual(self.half(2, 16)["network_id"], "1")
        self.assertIsNone(self.half(3, 16))
        self.assertEqual(self.dangling(), [])

    def test_link_of_type_serial_names_serial_link(self):
        before = unl.dump(self.t)
        with self.assertRaises(unl.OpError) as e:
            unl.apply(self.t, {"op": "link", "a": {"node": 4, "iface": 16, "type": "serial"}, "b": {"node": 3, "iface": 17}})
        self.assertIn("serial_link", e.exception.msg)
        self.assertEqual(unl.dump(self.t), before)

    def test_attach_of_type_serial_names_serial_link(self):
        """L2g: a serial port on a network is refused like `link`, the lab left byte-identical."""
        unl.apply(self.t, {"op": "add_network", "id": 7})
        before = unl.dump(self.t)
        with self.assertRaises(unl.OpError) as e:
            unl.apply(self.t, {"op": "attach", "node": 4, "iface": 16, "network": 7, "type": "serial"})
        self.assertEqual(e.exception.code, 400)
        self.assertIn("serial_link", e.exception.msg)
        self.assertEqual(unl.dump(self.t), before)


if __name__ == "__main__":
    unittest.main()

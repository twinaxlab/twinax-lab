"""The lab document behind the EVE-compatible API: what a lab's nodes, interfaces, networks and objects read as, and
that an edit changes only what it names. The interface names are the ones the old platform gave (observed on it for
every family; a sample of the families whose names follow no pattern in their definition is pinned here)."""
import base64, importlib.util, os, sys, types, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, ROOT)
import unl


def load(name, path, **kw):
    spec = importlib.util.spec_from_file_location(name, path, **kw)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


api = sys.modules.get("twx_eveapi") or load("twx_eveapi", os.path.join(ROOT, "eveapi", "__init__.py"),
                                            submodule_search_locations=[os.path.join(ROOT, "eveapi")])
from twx_eveapi import ifnames, labdoc, php

NAMES = {"vios": ["Gi0/0", "Gi0/1", "Gi0/2", "Gi0/3", "Gi0/4"], "viosl2": ["Gi0/0", "Gi0/1", "Gi0/2", "Gi0/3", "Gi1/0", "Gi1/1"],
         "asav": ["Mgmt0/0", "Gi0/0", "Gi0/1"], "vmx": ["em0 / fxp0", "em1 / Internal use", "em2 / ge-0/0/0", "em3 / ge-0/0/1"],
         "xrv": ["Mgmt0/0/CPU0/0", "Gi0/0/0/0", "Gi0/0/0/1"], "riverbed": ["PRI", "AUX", "LAN0_0", "WAN0_0", "em40", "em51"],
         "a10": ["Mgmt", "E1", "E2"], "vsrxng": ["fxp0", "ge-0/0/0", "ge-0/0/1"], "nxosv9k": ["Mgmt0", "E1/1", "E1/2"],
         "titanium": ["Mgmt0", "E2/1", "E2/2"], "csr1000vng": ["Gi1", "Gi2", "Gi3"], "veos": ["Mgmt1", "Eth1", "Eth2"]}
DEFS = {"vios": {"type": "qemu", "config_script": "config_vios.py", "qemu_version": "2.4.0", "qemu_arch": "x86_64", "qemu_options": "-nographic"},
        "linux": {"type": "qemu"}, "iol": {"type": "iol", "config_script": "embedded"}, "c7200": {"type": "dynamips"},
        "vpcs": {"type": "vpcs", "config_script": "embedded"}, "docker": {"type": "docker"},
        "timos": {"type": "qemu", "eth_name": ["Not Used"], "eth_format": "p1/1/{1-48}"}, "newfam": {"type": "qemu", "eth_format": "Eth{1}/{1-8}"}}
LAB = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<lab name="t" id="11111111-2222-4333-8444-555555555555" version="3" scripttimeout="100" lock="0" author="me" twinax_extra="keep">
  <description>a &amp; b</description>
  <topology>
    <nodes>
      <node id="1" name="R1" type="qemu" template="vios" image="vios-1" console="telnet" cpu="2" cpulimit="1" ram="512" ethernet="4"
            uuid="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee" delay="0" icon="Router.png" config="1" left="10" top="20" z="5" link_style="curved">
        <interface id="0" name="Gi0/0" type="ethernet" network_id="1"/>
        <interface id="1" name="Gi0/1" type="ethernet" network_id="2"/>
      </node>
      <node id="2" name="I1" type="iol" template="iol" image="i86.bin" ethernet="1" nvram="64" ram="256" serial="1" console="" delay="0" icon="Router.png" config="0" left="30" top="40">
        <interface id="0" name="e0/0" type="ethernet" network_id="1"/>
        <interface id="1" type="serial" name="s1/0" remote_id="3" remote_if="1"/>
      </node>
      <node id="3" name="I2" type="iol" template="iol" image="i86.bin" ethernet="1" nvram="64" ram="256" serial="1" console="" delay="0" icon="Router.png" config="0" left="50" top="60">
        <interface id="1" type="serial" name="s1/0" remote_id="2" remote_if="1"/>
        <interface id="16" name="e0/1" type="ethernet" network_id="2"/>
      </node>
      <node id="4" name="D1" type="dynamips" template="c7200" image="c7200-x.image" idlepc="0x62f21000" nvram="128" ram="256" console="" delay="0" icon="Router.png" config="0" left="1" top="1">
        <slot id="1" module="PA-4E"/>
      </node>
    </nodes>
    <networks>
      <network id="1" type="bridge" name="LAN" left="5" top="6" visibility="1" icon="lan.png"/>
      <network id="2" type="bridge" name="p2p" left="5" top="6" visibility="0" icon="lan.png"/>
      <network id="3" type="bridge" name="lonely hidden" left="5" top="6" visibility="0" icon="lan.png"/>
    </networks>
  </topology>
  <objects>
    <configs><config id="1">%s</config><config id="9">%s</config></configs>
  </objects>
</lab>
""" % (base64.b64encode(b"hostname R1\n").decode(), base64.b64encode(b"gone").decode())


class Doors:
    def definition(self, name):
        return DEFS.get(name)

    def has_template(self, name):
        return name in DEFS

    def images(self, kind, template):
        return {"vios": ["vios-0", "vios-1"], "iol": ["i86.bin"], "c7200": ["c7200-x.image"], "vpcs": [""]}.get(template, [])

    def icon_ok(self, name):
        return name in ("Router.png", "Desktop.png")

    def net_icon_ok(self, name):
        return False

    def network_types(self):
        return {t: t for t in ("bridge", "ovs", "pnet0")}


def doc(text=LAB, tenant=2):
    return labdoc.Doc(unl.load(text), "t.unl", Doors(), tenant, "lab.example")


class InterfaceNames(unittest.TestCase):
    def test_the_families_with_names_of_their_own(self):
        for family, want in NAMES.items():
            got = ifnames.ethernets({"type": "qemu", "template": family, "ethernet": len(want)})
            self.assertEqual(list(got.values()), want, family)

    def test_a_definitions_own_rule(self):
        e = lambda fmt, names, n: list(ifnames.from_definition(names, fmt, n))
        self.assertEqual(e(None, None, 3), ["e0", "e1", "e2"])
        self.assertEqual(e("Gi{1}", None, 3), ["Gi1", "Gi2", "Gi3"])
        self.assertEqual(e("p1/1/{1-48}", ["Not Used"], 3), ["Not Used", "p1/1/1", "p1/1/2"])
        self.assertEqual(e("Eth{1}/{1-2}", None, 5), ["Eth1/1", "Eth1/2", "Eth2/1", "Eth2/2", "Eth3/1"])
        self.assertEqual(e("ge-0/{0}/{0-10}", ["fxp0", "", "x"], 4), ["fxp0", "ge-0/0/0", "x", "ge-0/0/1"])
        self.assertEqual(list(ifnames.ethernets({"type": "qemu", "template": "timos-22", "ethernet": 2}, DEFS["timos"]).values()), ["Not Used", "p1/1/1"])
        self.assertEqual(list(ifnames.ethernets({"type": "qemu", "template": "newfam", "ethernet": 2}, DEFS["newfam"]).values()), ["Eth1/1", "Eth1/2"])

    def test_iol_containers_and_dynamips(self):
        self.assertEqual(ifnames.ethernets({"type": "iol", "ethernet": 2}), {0: "e0/0", 16: "e0/1", 32: "e0/2", 48: "e0/3", 1: "e1/0", 17: "e1/1", 33: "e1/2", 49: "e1/3"})
        self.assertEqual(ifnames.serials({"type": "iol", "ethernet": 1, "serial": 1}), {1: "s1/0", 17: "s1/1", 33: "s1/2", 49: "s1/3"})
        self.assertEqual(ifnames.ethernets({"type": "docker", "ethernet": 2}), {0: "eth0", 1: "eth1"})
        self.assertEqual(ifnames.ethernets({"type": "vpcs", "ethernet": 1}), {0: "eth0"})
        self.assertEqual(ifnames.ethernets({"type": "dynamips", "template": "c3725", "slot1": "NM-1FE-TX"}), {0: "fa0/0", 1: "fa0/1", 16: "fa1/0"})
        self.assertEqual(ifnames.ethernets({"type": "dynamips", "template": "c7200", "slot2": "PA-4E"}), {0: "fa0/0", 32: "e2/0", 33: "e2/1", 34: "e2/2", 35: "e2/3"})


class Reading(unittest.TestCase):
    def test_lab_details(self):
        m = doc().meta()
        self.assertEqual(m, {"author": "me", "description": "a &amp; b", "body": "", "filename": "t.unl", "id": "11111111-2222-4333-8444-555555555555",
                             "name": "t", "version": "3", "scripttimeout": 300, "lock": 0})

    def test_a_lab_without_an_id_gets_one(self):
        d = doc('<lab name="x"></lab>')
        self.assertTrue(d.fresh_id)
        self.assertRegex(d.id, labdoc.UUID)
        self.assertEqual((d.meta()["version"], d.meta()["scripttimeout"], d.meta()["lock"]), (0, 0, 0))

    def test_a_qemu_node(self):
        d = doc()
        n = d.nodes()[1]
        self.assertEqual(d.node_detail(n, 2), {
            "console": "telnet", "config": "1", "delay": 0, "left": 10, "icon": "Router.png", "image": "vios-1", "name": "R1", "status": 2,
            "template": "vios", "type": "qemu", "top": 20, "url": "telnet://lab.example:33025", "cpulimit": 1, "cpu": 2, "ethernet": 4, "ram": 512,
            "uuid": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", "firstmac": None, "qemu_options": "-nographic", "qemu_version": "2.4.0",
            "qemu_arch": "x86_64", "qemu_nic": ""})
        listed = d.node_listed(n, 0)
        self.assertEqual((listed["id"], listed["config_list"], listed["status"]), (1, {}, 0))
        self.assertNotIn("cpulimit", listed)
        self.assertEqual(d.interfaces(n)["ethernet"], {0: {"name": "Gi0/0", "network_id": 1}, 1: {"name": "Gi0/1", "network_id": 2},
                                                      2: {"name": "Gi0/2", "network_id": 0}, 3: {"name": "Gi0/3", "network_id": 0}})

    def test_iol_and_dynamips_nodes(self):
        d = doc()
        i1, dyn = d.nodes()[2], d.nodes()[4]
        out = d.node_detail(i1, 0)
        self.assertEqual((out["console"], out["ethernet"], out["nvram"], out["ram"], out["serial"], out["config"]), ("", 1, 64, 256, 1, 0))
        self.assertEqual(d.interfaces(i1)["serial"][1], {"name": "s1/0", "remote_id": 3, "remote_if": 1, "remote_if_name": "s1/0"})
        out = d.node_detail(dyn, 0)
        self.assertEqual((out["idlepc"], out["slot1"]), ("0x62f21000", "PA-4E"))
        self.assertEqual(sorted(d.interfaces(dyn)["ethernet"]), [0, 16, 17, 18, 19])

    def test_the_newest_installed_image_is_by_release_and_no_name_breaks_the_order(self):
        """Second reader 12-23: the newest was the last by text (vios-15.9 after vios-15.10), and the order key raised on a
        name with a superscript digit ("²" passes isdigit, int() refuses it)."""
        self.assertEqual(labdoc.Doc._image("qemu", "", ["vios-15.10", "vios-15.9"]), "vios-15.10")
        got = sorted(["x-1²", "vios-15.10", "vios-15.9", "", "lab2"], key=php.natural_key)
        self.assertEqual(got.index("vios-15.9") + 1, got.index("vios-15.10"))

    def test_an_image_that_is_not_installed_reads_as_the_lab_names_it(self):
        """BD3-N7: it read as the newest installed one (the old platform's answer), so a client that sent back what it read
        wrote that one in the lab: the swap LF-19 removed."""
        d = doc(LAB.replace('image="vios-1"', 'image="vios-gone"'))
        seen = d.node_listed(d.nodes()[1], 0)
        self.assertEqual(seen["image"], "vios-gone")
        self.assertEqual(d.edit_node({**seen, "id": "1"}), 0)
        self.assertEqual(d._node_el(1).get("image"), "vios-gone")
        self.assertEqual(d.edit_node({"id": "1", "image": "vios-gone"}), 0)
        d._node_el(1).set("image", "../../etc")                           # never a path: the newest installed one
        self.assertEqual(d.nodes()[1]["image"], "vios-1")

    def test_networks_and_topology(self):
        d = doc()
        nets = d.networks()
        self.assertEqual((nets[1]["count"], nets[1]["visibility"], nets[2]["count"], nets[2]["visibility"], nets[3]["count"]), (2, 1, 2, "0", 0))
        topo = d.topology()
        self.assertIn({"type": "ethernet", "source": "node1", "source_type": "node", "source_label": "Gi0/0", "destination": "network1",
                       "destination_type": "network", "destination_label": ""}, topo)
        self.assertIn({"type": "ethernet", "source": "node3", "source_type": "node", "source_label": "e0/1", "destination": "node1",
                       "destination_type": "node", "destination_label": "Gi0/1", "network_id": 2}, topo)       # the hidden network: one cable
        self.assertIn({"type": "serial", "source": "node3", "source_type": "node", "source_label": "s1/0", "destination": "node2",
                       "destination_type": "node", "destination_label": "s1/0", "network_id": 0}, topo)
        self.assertEqual(len(topo), 4)
        self.assertEqual(d.links()["serial"][2][1], "I1 s1/0")

    def test_answers_read_as_the_old_json(self):
        self.assertEqual(php.listed({}), [])
        self.assertEqual(php.listed({0: "a", 1: "b"}), ["a", "b"])
        self.assertEqual(php.listed({1: "a"}), {"1": "a"})
        self.assertEqual(php.listed({"data": {}, "x": {0: {"n": {}}}}), {"data": [], "x": [{"n": []}]})
        self.assertEqual((php.number("12abc"), php.number("abc"), php.number(None), php.number(True), php.number(3.9)), (12, 0, 0, 1, 3))
        self.assertEqual(php.entities("a & <b> 'c' é"), "a &amp; &lt;b&gt; &#039;c&#039; &eacute;")
        self.assertEqual([x for x in sorted(["lab10", "Lab2", "lab1"], key=php.natural_key)], ["lab1", "Lab2", "lab10"])


class ContainerConsole(unittest.TestCase):
    def test_a_containers_console_address_is_its_console_port_like_any_devices(self):
        """Audit 12-08, M61: the address named the old platform's Docker daemon, which is not there."""
        d = types.SimpleNamespace(host="lab.example", tenant=1, id="abc")
        d.port = lambda nid: labdoc.Doc.port(d, nid)
        url = lambda m: labdoc.Doc.url(d, m)
        self.assertEqual(url({"type": "docker", "console": "telnet", "id": 3, "name": "c1"}), "telnet://lab.example:32899")
        self.assertEqual(url({"type": "docker", "console": "vnc", "id": 3, "name": "c1"}), "vnc://lab.example:32899")


class WhatTheDeviceRunsWith(unittest.TestCase):
    def test_a_node_without_uuid_or_first_mac_shows_the_ones_its_device_gets(self):
        """Audit 12-08, M33: a new random id at every read, and a first MAC the device does not run with."""
        import clusterspec
        text = LAB.replace(' uuid="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"', "").replace('template="vios"', 'template="linux"')
        d = doc(text)
        n = d.nodes()[1]
        self.assertEqual(n["uuid"], d.nodes()[1]["uuid"])                                     # the same at every read
        self.assertEqual(n["uuid"], clusterspec.node_uuid(d.id, 1, {}))
        self.assertEqual(n["firstmac"], clusterspec.eve_mac(2, 1, 0))                         # port 0 of the device as it runs


class Editing(unittest.TestCase):
    def test_a_dynamips_node_mixing_both_slot_spellings(self):
        """Audit 12-08, M195: slot<N> attributes beside <slot> elements are read as the engine starts them, and an edit
        of such a bay leaves no older spelling behind."""
        d = doc(LAB.replace('idlepc="0x62f21000"', 'idlepc="0x62f21000" slot2="PA-4E"'))
        out = d.node_detail(d.nodes()[4], 0)
        self.assertEqual((out["slot1"], out["slot2"]), ("PA-4E", "PA-4E"))
        self.assertEqual(d.edit_node({"id": "4", "slot2": ""}), 0)
        self.assertNotIn("slot2", d._node_el(4).attrib)

    def test_a_module_sent_back_as_it_is_is_not_a_change_of_ports(self):
        """Second reading of G step 5: a running router whose file says slot1="PA-4E" refused a script's PUT of the same node."""
        d = doc(LAB.replace('idlepc="0x62f21000"', 'idlepc="0x62f21000" slot2="PA-4E"').replace('<slot id="1" module="PA-4E"/>', '<slot id="1" module="PA-4E"/><slot id="3" module=""/>'))
        had = d.port_parts("4")
        self.assertEqual(had[2], {"1": "PA-4E", "2": "PA-4E"})
        self.assertEqual(d.edit_node({"id": "4", "slot1": "PA-4E", "slot2": "PA-4E", "slot3": "", "left": 9}), 0)
        self.assertEqual(d.port_parts("4"), had)
        d.edit_node({"id": "4", "slot2": ""})
        self.assertNotEqual(d.port_parts("4"), had)
        self.assertIsNone(d.port_parts("99"))

    def test_an_edit_keeps_everything_it_does_not_name(self):
        d = doc()
        self.assertEqual(d.edit_node({"id": "1", "name": "R1b", "left": 99, "firstmac": "aa:bb:cc:00:11:22"}), 0)
        d.tidy()
        e = d._node_el(1)
        self.assertEqual((e.get("name"), e.get("left"), e.get("z"), e.get("link_style"), e.get("firstmac")), ("R1b", "99", "5", "curved", "aa:bb:cc:00:11:22"))
        self.assertEqual(d.root.get("twinax_extra"), "keep")
        self.assertEqual(d.nodes()[1]["firstmac"], "aa:bb:cc:00:11:22")
        self.assertEqual(d.edit_node({"id": "1", "name": "bad name!"}), 20026)             # nothing valid named: not changed
        self.assertEqual(d.edit_node({"id": "1", "image": "vios-0"}), 0)                    # audit 12-08, M8: the image alone
        self.assertEqual(next(n for n in d.root.iter("node") if n.get("id") == "1").get("image"), "vios-0")
        self.assertEqual(d.edit_node({"id": "1", "image": "i86.bin"}), 20026)              # another template's image: refused
        self.assertEqual(d.edit_node({"id": "8", "name": "x"}), 20024)

    def test_a_port_count_past_the_ceiling_is_not_taken(self):
        """Audit 12-13, B1-03: ethernet=2000000 through the API made every listing of the lab cost 25 s and 800 MB."""
        d = doc()
        was = d._node_el(1).get("ethernet")
        self.assertEqual(d.edit_node({"id": "1", "ethernet": 2000000}), 20026)
        self.assertEqual(d._node_el(1).get("ethernet"), was)
        rc, nid = d.add_node({"type": "qemu", "template": "linux", "name": "L9", "ethernet": 2000000})
        self.assertEqual(rc, 0)
        self.assertLessEqual(int(d._node_el(nid).get("ethernet")), 128)

    def test_every_attribute_of_every_corpus_node_outlives_an_edit_and_a_save(self):
        """DEC-A item 4: a write through the EVE-compatible API keeps every node attribute twinax (or another tool) put
        there: `locked`, `z`, `custom_attr`, the SR OS card fields, and every other one in the lab corpus."""
        corpus = os.path.join(HERE, "..", "labcorpus")
        seen = set()
        for f in sorted(os.listdir(corpus)):
            if not f.endswith(".unl"):
                continue
            try:
                d = doc(open(os.path.join(corpus, f), encoding="utf-8").read())
            except Exception:                              # a corpus file that is malformed on purpose
                continue
            d.tidy()                                       # what every save does (a cable to a network that is gone goes)
            for e in list(d._all(d._topology("nodes"), "node")):
                before = dict(e.attrib)
                kids = [(k.tag, dict(k.attrib)) for k in e]
                if d.edit_node({"id": e.get("id"), "left": 77}) != 0:
                    continue
                d.tidy()
                again = doc(unl.dump(d.tree))._node_el(int(e.get("id")))
                want = {**before, "left": "77"}
                self.assertEqual(dict(again.attrib), want, f"{f} node {e.get('id')}")
                self.assertEqual([(k.tag, dict(k.attrib)) for k in again], kids, f"{f} node {e.get('id')}")
                seen |= set(before)
        self.assertEqual({"locked", "z", "custom_attr", "sat"} - seen, set())  # the corpus still holds the attributes in question

    def test_tidy_drops_only_what_a_save_always_dropped(self):
        d = doc()
        d.tidy()
        self.assertEqual(sorted(d.networks()), [1, 2])                                     # the hidden network with nothing on it
        self.assertEqual(d.config_data(1), "hostname R1\n")
        self.assertEqual(d.config_data(9), "")                                             # the config of a node that is gone

    def test_cabling(self):
        d = doc()
        self.assertEqual(d.connect(1, {"2": 1}), 0)
        self.assertEqual(d.nodes()[1]["eth"][2]["network_id"], 1)
        self.assertEqual(d.connect(1, {"2": ""}), 0)
        self.assertEqual(d.nodes()[1]["eth"][2]["network_id"], 0)
        self.assertEqual(d.connect(1, {"0": 7}), 20033)                                    # no such network
        self.assertEqual(d.connect(1, {"9": 1}), 20034)                                    # no such interface
        self.assertEqual(d.connect(9, {"0": 1}), 20032)
        self.assertEqual(d.connect(1, {"9": ""}), 20035)
        self.assertEqual(d.connect(2, {"17": "3:17"}), 0)                                  # a serial cable has two ends
        self.assertEqual(d.nodes()[3]["ser"][17], {"name": "s1/1", "remote_id": 2, "remote_if": 17})
        self.assertEqual(d.connect(2, {"1": ""}), 0)                                       # unplugged here: the far end lets go
        self.assertEqual(d.nodes()[3]["ser"][1]["remote_id"], 0)

    def test_deleting_a_node_takes_its_cables_and_config(self):
        d = doc()
        d.delete_node(1)
        d.tidy()
        self.assertEqual(sorted(d.nodes()), [2, 3, 4])
        self.assertEqual(d.config_data(1), "")
        self.assertEqual(d.networks()[2]["count"], 1)

    def test_a_named_image_that_is_not_installed_is_kept_and_never_swapped(self):
        """LF-19 (12-14): an imported lab's Linux "linux-gone" booted the newest installed Linux, and a Docker device ran
        another container, with nothing said; kept, it shows in "Missing images" and its start says it is missing."""
        d = doc()
        rc, nid = d.add_node({"type": "qemu", "template": "vios", "name": "V1", "image": "vios-gone"})
        self.assertEqual((rc, d._node_el(nid).get("image")), (0, "vios-gone"))
        rc, nid = d.add_node({"type": "qemu", "template": "vios", "name": "V2"})            # none named: the newest installed
        self.assertEqual(d._node_el(nid).get("image"), "vios-1")
        for bad in ("../../etc", "a;rm -rf /", "-x", "x" * 300):                            # never a path or a shell word
            rc, nid = d.add_node({"type": "qemu", "template": "vios", "name": "V3", "image": bad})
            self.assertEqual(d._node_el(nid).get("image"), "vios-1", bad)

    def test_adding_nodes(self):
        d = doc()
        rc, nid = d.add_node({"type": "qemu", "template": "linux", "name": "L1", "ethernet": 2, "left": "50%", "top": 10, "icon": "nope.png"})
        self.assertEqual((rc, nid), (0, 5))
        m = d.nodes()[5]
        self.assertEqual((m["name"], m["left"], m["icon"], m["ethernet"], m["firstmac"]), ("L1", 512, "Router.png", 2, "00:50:02:00:05:00"))
        self.assertRegex(d._node_el(5).get("uuid"), labdoc.UUID)
        self.assertEqual(d.add_node({"type": "qemu", "template": "unknown"}), (20022, None))
        self.assertEqual(d.add_node({"template": "linux"}), (20022, None))
        rc, nid = d.add_node({"type": "iol", "template": "iol", "name": "I3", "ethernet": 1, "serial": 1})
        self.assertEqual(sorted(d.nodes()[nid]["ser"]), [1, 17, 33, 49])

    def test_a_node_added_without_its_values_gets_its_familys(self):
        """12-13: an API call naming no RAM gave an ASAv 1024 MB and one CPU, and it hung at boot; the page always sends
        the family's values, a script now gets the same. The call's own values still win."""
        DEFS["big"] = {"type": "qemu", "ram": 4096, "cpu": 2, "ethernet": 8, "console": "vnc"}
        try:
            d = doc()
            rc, nid = d.add_node({"type": "qemu", "template": "big", "name": "B1"})
            e = d._node_el(nid)
            self.assertEqual((rc, e.get("ram"), e.get("cpu"), e.get("ethernet"), e.get("console")), (0, "4096", "2", "8", "vnc"))
            rc, nid = d.add_node({"type": "qemu", "template": "big", "name": "B2", "ram": 512, "cpu": 1, "console": "telnet"})
            e = d._node_el(nid)
            self.assertEqual((e.get("ram"), e.get("cpu"), e.get("console")), ("512", "1", "telnet"))
            rc, nid = d.add_node({"type": "qemu", "template": "linux", "name": "L2"})        # a family naming none
            e = d._node_el(nid)
            self.assertEqual((e.get("ram"), e.get("cpu"), e.get("ethernet"), e.get("console")), ("1024", "1", "4", "telnet"))
        finally:
            del DEFS["big"]

    def test_a_spice_console_is_kept_and_named_in_its_address(self):
        """12-14, LF-7: SPICE (agent/display.py, the relay, the link helper) was filtered to telnet when a device was added
        or read, so no device could have it."""
        d = doc()
        for con in ("spice", "html5_spice"):
            rc, nid = d.add_node({"type": "qemu", "template": "linux", "name": "S" + con[:2], "console": con})
            self.assertEqual((rc, d._node_el(nid).get("console")), (0, con))
            self.assertEqual(d.nodes()[nid]["console"], con)
        rc, nid = d.add_node({"type": "qemu", "template": "linux", "name": "Sx", "console": "carrier-pigeon"})
        self.assertEqual(d._node_el(nid).get("console"), "telnet")
        h = types.SimpleNamespace(host="lab.example", tenant=1, id="abc")
        h.port = lambda nid: labdoc.Doc.port(h, nid)
        self.assertEqual(labdoc.Doc.url(h, {"type": "qemu", "console": "spice", "id": 3, "name": "s"}), "spice://lab.example:32899")
        self.assertEqual([labdoc.Doc.url(h, {"type": "qemu", "console": c, "id": 3, "name": "s"}).split(":")[0]
                          for c in ("html5_spice", "html5_vnc", "html5_telnet", "telnet")], ["spice", "vnc", "telnet", "telnet"])
        self.assertTrue(labdoc.Doc.url(h, {"type": "qemu", "console": "html5_rdp", "id": 3, "name": "s"}).startswith("/rdp/"))

    def test_the_one_console_list_covers_every_screen_the_agent_builds(self):
        """12-14, LF-7 review: the list was copied per caller and spice was lost in each copy; every caller now reads this one."""
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "agent"))
        import display
        self.assertEqual(set(labdoc.PLAIN_CONSOLES), {"telnet", *display.KINDS})
        self.assertTrue(set(display.ALIASES) <= set(labdoc.CONSOLES))

    def test_a_full_lab_refuses_one_more_node(self):
        d = doc('<lab name="x" id="11111111-2222-4333-8444-555555555555"><topology><nodes>%s</nodes></topology></lab>'
                % "".join(f'<node id="{i}" type="vpcs" template="vpcs" name="P{i}" ethernet="1"/>' for i in range(1, 256)))
        self.assertEqual(d.add_node({"type": "vpcs", "template": "vpcs"}), (20046, None))                        # 255 (A2: was 127)
        d = doc('<lab name="x" id="11111111-2222-4333-8444-555555555555"><topology><nodes>%s</nodes></topology></lab>'
                % "".join(f'<node id="{i}" type="vpcs" template="vpcs" name="P{i}" ethernet="1"/>' for i in range(1, 200)))
        self.assertEqual(d.add_node({"type": "vpcs", "template": "vpcs"}), (0, 200))

    def test_networks_texts_pictures_configs(self):
        d = doc()
        self.assertEqual(d.add_network({"type": "pnet0", "name": "Out"}), (0, 4))
        self.assertEqual((d.networks()[4]["visibility"], d.networks()[4]["icon"]), (1, "cloud.png"))
        self.assertEqual(d.add_network({"type": "nope"}), (20021, None))
        self.assertIs(d.edit_network({"id": "1"}), False)
        d.be.net_icon_ok = lambda name: name == "lan.png"                 # audit 12-08, M84: the icon alone is a change
        self.assertEqual(d.edit_network({"id": "1", "icon": "lan.png"}), 0)
        self.assertIs(d.edit_network({"id": "1", "icon": "lan.png"}), False)    # the same one again is not
        self.assertEqual(d.edit_network({"id": "9", "name": "x"}), 20023)
        self.assertEqual(d.delete_network(1), 0)
        self.assertEqual(d.nodes()[1]["eth"][0]["network_id"], 0)
        self.assertEqual(d.add_text({"type": "text"}), (20042, None))
        self.assertEqual(d.add_text({"type": "text", "data": "QQ==", "name": "t"}), (0, 1))
        self.assertIs(d.edit_text({"id": "1", "data": ""}), False)
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGP8z8DAwMDAxMDAwMDAAAANHQEDasKb6QAAAABJRU5ErkJggg==")
        self.assertEqual(labdoc.image_size(png), (2, 2))
        self.assertEqual(d.add_picture({"data": png, "type": "image/png", "name": "p", "map": "<area href='telnet://{{IP}}:{{NODE1}}'>\n<area href='x://{{NODE77}}'>"}), 0)
        self.assertEqual(d.add_picture({"data": b"not a picture", "type": "image/png"}), 20017)
        self.assertEqual(d.add_picture({"data": png, "type": "image/gif"}), 20017)
        self.assertEqual(d.mapped(d.pictures()[1]), "<area href='telnet://lab.example:33025'>\n<area href='x://{{NODE77}}'>")
        # audit 12-08, M196: everything around the node links stays as stored
        d.edit_picture({"id": "1", "map": "<map name='m'><area shape='rect' coords='1,2,3,4' href=\"telnet://{{IP}}:{{NODE1}}\" alt='R1'>"
                                          "<area href='https://example.org/doc'></map> note"})
        self.assertEqual(d.mapped(d.pictures()[1]), "<map name='m'><area shape='rect' coords='1,2,3,4' href=\"telnet://lab.example:33025\" alt='R1'>"
                                                    "<area href='https://example.org/doc'></map> note")
        self.assertEqual(d.set_config(2, "hostname I1\r\n"), 0)
        self.assertEqual(d.config_data(2), "hostname I1\r\n")
        self.assertEqual(d.set_config(2, ""), 0)
        self.assertEqual((d.config_data(2), d.nodes()[2]["config"]), ("", 0))
        self.assertEqual(d.set_config(9, "x"), 20024)

    def test_lab_edit(self):
        d = doc()
        self.assertEqual(d.edit({}), 20030)
        self.assertEqual(d.edit({"name": "bad/name"}), 20030)
        self.assertEqual(d.edit({"description": "", "body": "<p>x</p>", "version": "7", "scripttimeout": "900", "author": ""}), 0)
        m = d.meta()
        self.assertEqual((m["description"], m["body"], m["version"], m["scripttimeout"], m["author"]), ("", "&lt;p&gt;x&lt;/p&gt;", "7", 900, ""))
        self.assertEqual([c.tag for c in d.root][:2], ["body", "topology"])
        d.lock(True)
        self.assertEqual(d.meta()["lock"], 1)


class IdlePc(unittest.TestCase):
    def test_a_new_dynamips_router_has_its_types_idle_value(self):
        """Final audit D-15: without it the router keeps a whole core busy."""
        import devdefs
        for given, want in ((None, str(devdefs.get("c3725", "intel")["idlepc"]).lower()), ("0x60C08728", "0x60c08728"), ("nonsense", "0x0")):
            d = doc(LAB)
            d.be.definition, d.be.has_template = lambda name: devdefs.get(name, "intel"), lambda name: True
            rc, nid = d.add_node({"type": "dynamips", "template": "c3725", "name": "R", "image": "", **({"idlepc": given} if given else {})})
            self.assertEqual(d.nodes()[nid].get("idlepc"), want, rc)


if __name__ == "__main__":
    unittest.main()

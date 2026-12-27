"""Release order G step 2: a Cisco Modeling Labs lab (YAML), a VIRL topology (.virl) and a Kathará lab.conf as labs of twinax.
The files here are written for these tests in the shapes of the public samples (never copied from them)."""
import os, sys, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from labyaml.yamlsub import loads  # noqa: E402
from movein import labtexts as lt  # noqa: E402

KINDS = {"vios": ("qemu", 4), "viosl2": ("qemu", 4), "iol": ("iol", 1), "vpcs": ("vpcs", 1), "docker": ("docker", 1),
         "csr1000vng": ("qemu", 4), "asav": ("qemu", 4)}
IMAGES = ("vios-15.9", "viosl2-15.2", "L3-X-15.4.bin", "L2-X-15.2.bin", "kathara/base", "kathara/frr")


def here(kind, tpl):
    return sorted(x for x in IMAGES if x.startswith(tpl + "-") or kind == "iol" and x.endswith(".bin") or kind == "docker" and "/" in x)


def ports(a):
    if a["type"] == "iol":
        return {i % 4 * 16 + i // 4: f"Ethernet{i // 4}/{i % 4}" for i in range(4 * a["ethernet"])}   # as twinax numbers IOL ports
    if a["type"] in ("vpcs", "docker"):
        return {i: f"eth{i}" for i in range(max(a["ethernet"], 1))}
    return {i: f"GigabitEthernet0/{i}" for i in range(a["ethernet"])}


definition = lambda t: {"type": KINDS[t][0], "ethernet": KINDS[t][1]} if t in KINDS else {}
labdoc = types.ModuleType("eveapi.labdoc")
labdoc.MAX_NODE = 127


def run(fn, data):
    with patch.dict(sys.modules, {"eveapi.labdoc": labdoc}):
        return fn(data, definition, here, ports)


def wires(t):
    at = {}
    for n in t["nodes"]:
        for p, net in n["interfaces"].items():
            at.setdefault(net, set()).add((n["name"], int(p)))
    return at


def phys(*names, loop=True):
    """A CML node's interfaces: Loopback0 first (i0) when `loop`, then the physical ones."""
    out = [{"id": "i0", "label": "Loopback0", "type": "loopback"}] if loop else []
    return out + [{"id": f"i{len(out) + k}", "label": n, "slot": k, "type": "physical"} for k, n in enumerate(names)]


def cml():
    return {"annotations": [{"type": "text", "x1": 0, "y1": -80, "text_content": "Core"}],
            "lab": {"title": "Branch lab", "description": "two routers", "notes": "read me", "version": "0.2.2"},
            "links": [{"id": "l0", "n1": "n0", "n2": "n1", "i1": "i1", "i2": "i1", "conditioning": {}},
                      {"id": "l1", "n1": "n1", "n2": "n2", "i1": "i2", "i2": "i0"},
                      {"id": "l2", "n1": "n3", "n2": "n2", "i1": "i0", "i2": "i1"},
                      {"id": "l3", "n1": "n4", "n2": "n5", "i1": "i0", "i2": "i0"},
                      {"id": "l4", "n1": "n0", "n2": "n6", "i1": "i2", "i2": "i0", "conditioning": {"enabled": True, "latency": 50}}],
            "nodes": [{"id": "n0", "label": "R 1", "node_definition": "iosv", "x": -200, "y": -100, "ram": 1024, "cpus": 2, "boot_disk_size": 8,
                       "configuration": "hostname R1", "interfaces": phys("GigabitEthernet0/0", "GigabitEthernet0/1")},
                      {"id": "n1", "label": "SW1", "node_definition": "ioll2-xe", "x": 0, "y": 0,
                       "configuration": [{"name": "ios_config.txt", "content": "hostname SW1"}, {"name": "extra.txt", "content": "x"}],
                       "interfaces": phys("Ethernet0/1", "Ethernet0/2")},
                      {"id": "n2", "label": "hub", "node_definition": "unmanaged_switch", "x": 100, "y": 0, "configuration": "",
                       "interfaces": phys("port0", "port1", loop=False)},
                      {"id": "n3", "label": "pc", "node_definition": "alpine", "x": 200, "y": 100, "configuration": "ip addr add 10.0.0.9/24 dev eth0",
                       "interfaces": phys("eth0", loop=False)},
                      {"id": "n4", "label": "nx", "node_definition": "nxosv9000-weird", "x": 0, "y": 200, "configuration": "", "interfaces": phys("e1", loop=False)},
                      {"id": "n5", "label": "R5", "node_definition": "csr1000v", "x": 50, "y": 200, "configuration": [], "interfaces": phys("GigabitEthernet1", loop=False)},
                      {"id": "n6", "label": "Internet", "node_definition": "external_connector", "x": -300, "y": -100, "configuration": "default",
                       "interfaces": phys("port", loop=False)}]}


CML_TEXT = """\
lab:
  title: t
  version: 0.2.2
links:
  - id: l0
    n1: n0
    n2: n1
    i1: i0
    i2: i0
    conditioning: {}
nodes:
  - id: n0
    label: a
    node_definition: iosv
    x: 0
    y: 0
    configuration: |-
      hostname a
      !
    interfaces:
      - id: i0
        label: GigabitEthernet0/0
        slot: 0
        type: physical
  - id: n1
    label: b
    node_definition: iosv
    x: 100
    y: 0
    configuration: ''
    interfaces:
      - id: i0
        label: GigabitEthernet0/0
        slot: 0
        type: physical
"""


class Cml(unittest.TestCase):
    def test_the_file_as_cml_writes_it_is_read(self):
        y = loads(CML_TEXT)
        self.assertTrue(lt.is_cml(y))
        t = run(lt.read_cml, y)
        self.assertEqual((t["configs"], wires(t)["link-1"]), ({"a": "hostname a\n!"}, {("a", 0), ("b", 0)}))

    def test_a_lab_with_its_places_configs_switch_and_outside(self):
        y = cml()
        self.assertTrue(lt.is_cml(y))
        t = run(lt.read_cml, y)
        self.assertEqual(t["name"], "Branch lab")
        n = {d["name"]: d for d in t["nodes"]}
        self.assertEqual(sorted(n), ["R-1", "R5", "SW1", "pc"])                   # nx: no such type here, said
        self.assertEqual((n["R-1"]["template"], n["SW1"]["image"], n["pc"]["template"]), ("vios", "L2-X-15.2.bin", "vpcs"))
        self.assertEqual((n["R-1"]["left"], n["R-1"]["top"], n["Internet" if False else "SW1"]["left"]), (220, 120, 420))  # moved to 120
        self.assertEqual(t["configs"], {"R-1": "hostname R1", "SW1": "hostname SW1"})
        self.assertEqual((n["R-1"]["ram"], n["R-1"]["cpu"]), (1024, 2))              # its own memory and processors come too
        nets = {x["name"]: x for x in t["networks"]}
        self.assertEqual((nets["hub"]["type"], nets["Internet"]["type"]), ("bridge", "nat"))
        w = wires(t)
        self.assertEqual(w["link-1"], {("R-1", 0), ("SW1", 16)})                  # Gi0/0 <-> Ethernet0/1 by name
        self.assertEqual(w["hub"], {("SW1", 32), ("pc", 0)})                      # a plain switch is a network
        self.assertEqual(w["Internet"], {("R-1", 1)})
        self.assertNotIn("link-4", w)                                            # its end on nx went with nx
        said = " | ".join(t["notes"])
        for words in ("nx was not brought: twinax has no device for CML's nxosv9000-weird", "its drawings", "its notes were not brought",
                      "SW1: its file extra.txt was not brought", "pc: its startup script was not brought", "a Linux host is a PC",
                      "link 5: its delay and loss were not brought", "R 1: its boot_disk_size was not brought", "link 4: its end on nx",
                      "Internet: an outside connector is NAT here"):
            self.assertIn(words, said)

    def test_two_switches_cabled_are_one_network(self):
        y = cml()
        y["nodes"].append({"id": "n9", "label": "hub2", "node_definition": "unmanaged_switch", "x": 0, "y": 0, "interfaces": [{"id": "i0", "label": "port0"}, {"id": "i1", "label": "port1"}]})
        y["links"] += [{"id": "l8", "n1": "n2", "n2": "n9", "i1": "i0", "i2": "i0"}, {"id": "l9", "n1": "n5", "n2": "n9", "i1": "i0", "i2": "i1"}]
        t = run(lt.read_cml, y)
        self.assertNotIn("hub2", {x["name"] for x in t["networks"]})
        self.assertIn(("R5", 0), wires(t)["hub"])

    def test_what_is_wrong_is_said(self):
        y = cml()
        y["links"].append({"id": "l9", "n1": "n0", "n2": "zz", "i1": "i1", "i2": "i0"})
        with self.assertRaisesRegex(ValueError, "names 'zz'"):
            run(lt.read_cml, y)
        self.assertFalse(lt.is_cml({"version": 1, "lab": {}, "nodes": []}))
        self.assertFalse(lt.is_cml({"name": "x", "nodes": {}}))


VIRL = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<topology xmlns="http://www.cisco.com/VIRL" schemaVersion="0.9">
  <node name="iosv-1" type="SIMPLE" subtype="IOSv" location="300,200">
    <extensions><entry key="config" type="string">hostname iosv-1</entry></extensions>
    <interface id="0" name="GigabitEthernet0/1"/>
    <interface id="1" name="GigabitEthernet0/2"/>
  </node>
  <node name="iosv-2" type="SIMPLE" subtype="IOSv" location="500,200">
    <interface id="0" name="GigabitEthernet0/1"/>
  </node>
  <node name="flat-1" type="ASSET" subtype="FLAT" location="300,50"><interface id="0" name="link0"/></node>
  <node name="odd" type="SIMPLE" subtype="Ostinato" location="1,1"><interface id="0" name="eth0"/></node>
  <connection src="/virl:topology/virl:node[1]/virl:interface[2]" dst="/virl:topology/virl:node[2]/virl:interface[1]"/>
  <connection src="/virl:topology/virl:node[3]/virl:interface[1]" dst="/virl:topology/virl:node[1]/virl:interface[1]"/>
</topology>
"""


class Virl(unittest.TestCase):
    def test_nodes_by_place_cables_by_position(self):
        self.assertTrue(lt.is_virl(VIRL))
        t = run(lt.read_virl, VIRL)
        w = wires(t)
        self.assertEqual(w["link-1"], {("iosv-1", 2), ("iosv-2", 1)})            # interface[2] = Gi0/2, by its position
        self.assertEqual(w["flat-1"], {("iosv-1", 1)})
        self.assertEqual(t["configs"], {"iosv-1": "hostname iosv-1"})
        self.assertIn("odd was not brought: twinax has no device for VIRL's Ostinato", t["notes"])

    def test_no_doctype_and_bad_positions(self):
        with self.assertRaisesRegex(ValueError, "DOCTYPE"):
            run(lt.read_virl, '<!DOCTYPE x [<!ENTITY a "b">]>' + VIRL)
        with self.assertRaisesRegex(ValueError, "connection 1"):
            run(lt.read_virl, VIRL.replace("node[2]/virl:interface[1]", "node[9]/virl:interface[1]"))
        self.assertFalse(lt.is_virl('<lab name="x" version="1"><topology/></lab>'))

    def test_a_zero_padded_node_and_a_place_past_any_number(self):
        """Review of step 2, item 5: node[01] is node 1 (was a KeyError, a 500), a place of 1e999 is set in the grid
        (was an OverflowError)."""
        w = wires(run(lt.read_virl, VIRL.replace("node[2]/virl:interface[1]", "node[02]/virl:interface[1]")))
        self.assertEqual(w["link-1"], {("iosv-1", 2), ("iosv-2", 1)})
        t = run(lt.read_virl, VIRL.replace('location="500,200"', 'location="1e999,200"'))
        self.assertTrue(all(isinstance(n["left"], int) for n in t["nodes"]))


KATHARA = """# a test lab
LAB_NAME="ospf"
LAB_DESCRIPTION="three routers"
r1[0]="A"
r1[1]="B"
r1[image]="kathara/frr"
r2[0]="A"
r3[0]="B"
r3[1]="C"
pc[0]=B
pc[mem]=64
"""


class Kathara(unittest.TestCase):
    def test_machines_and_collision_domains(self):
        self.assertTrue(lt.is_kathara(KATHARA))
        t = run(lt.read_kathara, KATHARA)
        self.assertEqual(t["name"], "ospf")
        n = {d["name"]: d for d in t["nodes"]}
        self.assertEqual((n["r1"]["image"], n["r2"]["image"], n["r1"]["type"]), ("kathara/frr", "kathara/base", "docker"))
        w = wires(t)
        self.assertEqual(w["link-1"], {("r1", 0), ("r2", 0)})                    # two ends: a cable
        self.assertEqual(w["B"], {("r1", 1), ("r3", 0), ("pc", 0)})              # three: a switch
        self.assertEqual(w["link-3"], {("r3", 1)})                               # one alone: still its network
        self.assertIn("pc: its mem was not brought", t["notes"])

    def test_a_line_it_cannot_read(self):
        with self.assertRaisesRegex(ValueError, "line 2"):
            run(lt.read_kathara, 'r1[0]=A\nthis is not\n')
        self.assertFalse(lt.is_kathara("version: 1\nname: x\n"))
        self.assertFalse(lt.is_kathara("<lab/>"))
        self.assertFalse(lt.is_kathara("version: 1\nname: x\ntopology:\n  nodes:\n    - config: |\n        IPS[0]=10.0.0.1\n"))   # item 6


class FinalAudit(unittest.TestCase):
    def test_two_links_to_one_network_are_both_brought(self):
        """E-31: with port names twinax does not know, the second one was dropped and said to be on the next free port."""
        from movein import netlab
        d = {"R": {"type": "qemu", "template": "vios", "ethernet": 4}}
        wires_, notes = {"R": [("hub", "Gi1"), ("hub", "Gi2")]}, []
        netlab.wire(d, wires_, ports, notes)
        got = d["R"].get("interfaces") or {}
        self.assertEqual(len(got), 2, d)

    def test_a_comment_in_a_virl_file_is_no_doctype(self):
        run(lt.read_virl, VIRL.replace("?>", "?><!-- made by hand -->", 1) if "?>" in VIRL else "<!-- made by hand -->" + VIRL)


if __name__ == "__main__":
    unittest.main()

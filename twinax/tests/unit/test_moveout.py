"""A lab taken to GNS3, containerlab and netlab (moveout.py, A3): what goes out is read back by twinax's own importers, and
what the other tool has no place for is named."""
import base64, io, json, os, shutil, sys, tempfile, types, unittest, zipfile
from unittest.mock import patch

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path[:0] = [ROOT, os.path.join(ROOT, "agent")]
import labstore
with patch("os.makedirs"):                                # core's data folders are the server's
    import moveout
from labyaml.yamlsub import loads
from movein import clab, gns3lab, netlab as nl


def b64(s):
    return base64.b64encode(s.encode()).decode()


def node(i, name, typ, template, ifaces, **kw):
    inner = "".join(f'<interface id="{k}" name="{n}" type="ethernet" network_id="{w}"/>' if not isinstance(w, tuple) else
                    f'<interface id="{k}" name="{n}" type="serial" remote_id="{w[0]}" remote_if="{w[1]}"/>' for k, (n, w) in ifaces.items())
    more = "".join(f' {k}="{v}"' for k, v in kw.items())
    return f'<node id="{i}" name="{name}" type="{typ}" template="{template}" left="{150 * i}" top="200" console="telnet"{more}>{inner}</node>'


def lab(nodes, networks, configs=()):
    nets = "".join(f'<network id="{i}" type="{t}" name="{n}" left="300" top="60" visibility="{v}"/>' for i, t, n, v in networks)
    conf = "".join(f'<config id="{i}">{b64(c)}</config>' for i, c in configs)
    return labstore.parse(('<?xml version="1.0"?><lab name="L" id="11111111-2222-4333-8444-555555555555" version="1"><topology><nodes>'
                           + "".join(nodes) + f"</nodes><networks>{nets}</networks></topology><objects><configs>{conf}</configs></objects></lab>").encode()).tree


IOL = "L3-X-15.4.bin"


def sample():
    """R1 and R2 (IOL) on a serial and an Ethernet cable; R2, the PC, the server and the VM on the network LAN; the server and the VM
    also on the outside."""
    return lab([node(1, "R 1", "iol", "iol", {16: ("e0/1", 1), 2: ("s2/0", (2, 18))}, image=IOL, ethernet=2, serial=2, ram=512, nvram=256, config=1),
                node(2, "R2", "iol", "iol", {0: ("e0/0", 1), 18: ("s2/1", (1, 2)), 1: ("e1/0", 2)}, image=IOL, ethernet=2, serial=2, ram=512, nvram=256),
                node(3, "PC", "vpcs", "vpcs", {0: ("eth0", 2)}, ethernet=1, config=1),
                node(4, "srv", "docker", "docker", {0: ("eth0", 3), 1: ("eth1", 2)}, image="alpine:3.20", ethernet=2, ram=256),
                node(5, "V", "qemu", "vios", {1: ("Gi0/1", 2), 0: ("Gi0/0", 3)}, image="vios-15.9", ethernet=4, ram=1024, cpu=1, config=1)],
               [(1, "bridge", "Net-1", 0), (2, "bridge", "LAN", 1), (3, "nat", "Out", 1)],
               [(1, "hostname R1\nend\n"), (3, "ip 10.0.0.5/24 10.0.0.1\n"), (5, "hostname V\nend\n")])


def cables(back):
    """{(device, interface)} sets of an importer's lab (Project or Topology), one per network or serial cable."""
    nets, out, name = {}, set(), {str(v[0]["id"]): v[0]["name"] for v in back.nodes.values()}
    for a, el, *_ in back.nodes.values():
        for i in el.iter("interface"):
            if i.get("type") == "serial":
                out.add(frozenset({(a["name"], i.get("id")), (name[i.get("remote_id")], i.get("remote_if"))}))
            else:
                nets.setdefault(i.get("network_id"), set()).add((a["name"], i.get("id")))
    return out | {frozenset(v) for v in nets.values()}


class Out(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        room = patch.object(gns3lab.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=100 << 30))
        room.start()
        self.addCleanup(room.stop)

    def gns3(self, tree, files=lambda image: ["virtioa.qcow2"]):
        name, data, notes = moveout.gns3(tree, "L", files)
        self.assertEqual(name, "L.gns3project")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return json.loads(z.read("project.gns3")), {n: z.read(n).decode() for n in z.namelist() if n != "project.gns3"}, notes, data

    def test_gns3_every_device_cable_and_config_is_in_the_project(self):
        p, inside, notes, _ = self.gns3(sample())
        n = {x["name"]: x for x in p["topology"]["nodes"]}
        self.assertEqual({k: v["node_type"] for k, v in n.items()}, {"R-1": "iou", "R2": "iou", "PC": "vpcs", "srv": "docker", "V": "qemu",
                                                                     "LAN": "ethernet_switch", "Out": "nat", "Out-switch": "ethernet_switch"})
        self.assertEqual((p["type"], p["revision"], len(p["project_id"])), ("topology", 9, 36))
        self.assertEqual((n["V"]["properties"]["hda_disk_image"], n["V"]["properties"]["hda_disk_interface"]), ("vios-15.9-virtioa.qcow2", "virtio"))
        self.assertEqual((n["R-1"]["properties"]["application_id"], n["R-1"]["properties"]["path"]), (1, IOL))
        names = {x["node_id"]: x["name"] for x in p["topology"]["nodes"]}
        links = {frozenset((names[e["node_id"]], e["adapter_number"], e["port_number"]) for e in x["nodes"]): x["link_type"] for x in p["topology"]["links"]}
        self.assertEqual(links[frozenset({("R-1", 0, 1), ("R2", 0, 0)})], "ethernet")
        self.assertEqual(links[frozenset({("R-1", 2, 0), ("R2", 2, 1)})], "serial")
        self.assertIn(frozenset({("Out", 0, 0), ("Out-switch", 0, 0)}), links)
        self.assertEqual(len(links), 2 + 4 + 3)
        ends = [e for link in links for e in link]
        self.assertEqual(len(ends), len(set(ends)), "one port holds two cables")
        self.assertEqual(sorted(inside.values()), ["hostname R1\nend\n", "hostname V\nend\n", "ip 10.0.0.5/24 10.0.0.1\n"])
        self.assertIn("project-files/iou/" + n["R-1"]["node_id"] + "/startup-config.cfg", inside)
        self.assertTrue(any("vios-15.9-virtioa.qcow2" in x and "qemu/vios-15.9/virtioa.qcow2" in x for x in notes), notes)
        self.assertTrue(any(x.startswith("V: GNS3 gives no startup config") for x in notes), notes)

    def test_gns3_the_project_comes_back_as_the_same_lab(self):
        _, _, _, data = self.gns3(sample())
        arc = os.path.join(self.t, "L.gns3project")
        with open(arc, "wb") as f:
            f.write(data)
        folder, _ = gns3lab.unpack(arc, os.path.join(self.t, "in"), say=lambda *_: None)
        iou = os.path.join(self.t, "GNS3/images/IOU")
        os.makedirs(iou)
        os.makedirs(os.path.join(self.t, "GNS3/images/QEMU"))
        with open(os.path.join(iou, IOL), "wb") as f:
            f.write(b"\x7fELF")
        back = gns3lab.Project(folder, os.path.join(self.t, "GNS3/images/QEMU"), template={}.get)
        root = back.build()
        self.assertEqual({v[0]["name"] for v in back.nodes.values()} - {"LAN", "Out-switch"}, {"R-1", "R2", "PC", "srv"}, back.notes)
        got = cables(back)
        self.assertIn(frozenset({("R-1", "16"), ("R2", "0")}), got)
        self.assertIn(frozenset({("R-1", "2"), ("R2", "18")}), got)
        r1 = next(v[0] for v in back.nodes.values() if v[0]["name"] == "R-1")
        self.assertEqual([r1[k] for k in ("ram", "nvram", "ethernet", "serial")], [512, 256, 2, 2])
        self.assertEqual([base64.b64decode(c.text).decode() for c in root.iter("config")], ["hostname R1\nend\n"])

    def test_gns3_an_image_not_here_is_still_named(self):
        _, _, notes, _ = self.gns3(sample(), files=lambda image: [])
        self.assertTrue(any("vios-15.9-hda.qcow2: it is not on this server either." in x for x in notes), notes)

    def test_containerlab_kinds_ports_addresses_and_configs(self):
        name, data, notes = moveout.clab(sample(), "my lab")
        self.assertEqual(name, "my lab.clab.yml")
        t = loads(data.decode())
        n = t["topology"]["nodes"]
        self.assertEqual({k: v["kind"] for k, v in n.items()}, {"R-1": "cisco_iol", "R2": "cisco_iol", "PC": "linux", "srv": "linux", "V": "cisco_vios", "LAN": "bridge"})
        self.assertEqual(n["PC"]["exec"], ["ip addr add 10.0.0.5/24 dev eth1", "ip route replace default via 10.0.0.1"])
        self.assertEqual((n["R-1"]["startup-config"], n["V"]["startup-config"], n["V"]["image"]), ("hostname R1\nend\n", "hostname V\nend\n", "vrnetlab/cisco_vios:15.9"))
        ends = [tuple(x["endpoints"]) for x in t["topology"]["links"]]
        self.assertIn(("R-1:eth1", "R2:eth1"), ends)            # R2's e0/0 is containerlab's own port there: each of its ports one further
        self.assertIn(("R2:eth5", "LAN:tx1-1"), ends)
        self.assertIn(("srv:eth1", "LAN:tx1-3"), ends)          # srv and V: their first port is the outside's, as containerlab's is
        self.assertIn(("V:eth1", "LAN:tx1-4"), ends)
        self.assertEqual(len(ends), 5)
        self.assertTrue(any(x.startswith("R2: containerlab keeps the first port") for x in notes), notes)
        self.assertFalse(any(x.startswith(("V: containerlab keeps", "srv: containerlab keeps")) for x in notes), notes)
        self.assertTrue(any(x.startswith("The serial cable R 1 s2/0 - R2 s2/1 stays here") for x in notes), notes)

    def test_containerlab_comes_back_with_its_containers_cables_and_configs(self):
        tree = lab([node(1, "sw1", "docker", "ceos", {1: ("Et1", 1), 2: ("Et2", 2)}, image="ceos:4.32", ethernet=4, config=1),
                    node(2, "h1", "docker", "docker", {1: ("eth1", 1)}, image="alpine:3.20", ethernet=2),
                    node(3, "h2", "docker", "docker", {1: ("eth1", 2)}, image="alpine:3.20", ethernet=2)],
                   [(1, "bridge", "a", 0), (2, "bridge", "b", 0)], [(1, "hostname sw1\nvlan 10\n")])
        _, data, notes = moveout.clab(tree, "dc")
        self.assertEqual(notes, [moveout.STAYS])
        path = os.path.join(self.t, "dc.clab.yml")
        with open(path, "wb") as f:
            f.write(data)
        back = clab.Topology(path, template={}.get, card=lambda _: None, run=lambda cmd: (0, ""), store=None)
        root = back.build()
        self.assertEqual({v[0]["name"]: v[0]["template"] for v in back.nodes.values()}, {"sw1": "ceos", "h1": "docker", "h2": "docker"})
        self.assertIn(frozenset({("sw1", "1"), ("h1", "1")}), cables(back))
        self.assertIn(frozenset({("sw1", "2"), ("h2", "1")}), cables(back))
        self.assertEqual([base64.b64decode(c.text).decode() for c in root.iter("config")], ["hostname sw1\nvlan 10\n"])

    def test_containerlab_a_vm_comes_back_as_the_device_it_was(self):
        """A32 (12-21): the import left out every VM kind the export writes (cisco_iol, cisco_vios, ...): named, never brought."""
        tree = lab([node(1, "R1", "iol", "iol", {16: ("e0/1", 1), 1: ("e1/0", 2)}, image=IOL, ethernet=2, config=1),
                    node(2, "V", "qemu", "vios", {1: ("Gi0/1", 1)}, image="vios-15.9", ethernet=4, config=1),
                    node(3, "S", "iol", "iol", {16: ("e0/1", 2)}, image="L2-X.bin", ethernet=1),
                    node(4, "E", "qemu", "veos", {2: ("Et2", 2)}, image="veos-4.29.2F", ethernet=4),
                    node(5, "W", "qemu", "vios", {1: ("Gi0/1", 3)}, image="vios-16.1", ethernet=4)],
                   [(1, "bridge", "a", 0), (2, "bridge", "b", 1), (3, "bridge", "c", 2)], [(1, "hostname R1\nend\n"), (2, "hostname V\nend\n")])
        _, data, _ = moveout.clab(tree, "vms")
        path = os.path.join(self.t, "vms.clab.yml")
        with open(path, "wb") as f:
            f.write(data)
        defs = {"iol": {"type": "iol", "ethernet": 1, "ram": 1024, "nvram": 1024}, "vios": {"type": "qemu", "ethernet": 4, "ram": 1024, "cpu": 1},
                "viosl2": {"type": "qemu", "ethernet": 8}, "veos": {"type": "qemu", "ethernet": 4}}
        here = {("iol", "iol"): [IOL, "L2-X.bin"], ("qemu", "vios"): ["vios-15.6", "vios-15.9", "vios-15.10"]}
        ports = lambda a: {i % 4 * 16 + i // 4: f"e{i // 4}/{i % 4}" for i in range(4 * a["ethernet"])} if a["type"] == "iol" else \
            {i: f"Gi0/{i}" for i in range(a["ethernet"])}
        import eveapi
        with patch.object(eveapi, "default", lambda: types.SimpleNamespace(images=lambda kind, tpl: sorted(here.get((kind, tpl), [])))):     # sorted, as the real list
            back = clab.Topology(path, template=defs.get, ports=ports, card=lambda _: None, run=lambda cmd: (0, ""), store=None)
            root = back.build()
        got = {v[0]["name"]: (v[0]["type"], v[0]["template"], v[0]["image"]) for v in back.nodes.values()}
        self.assertEqual(got, {"R1": ("iol", "iol", IOL), "V": ("qemu", "vios", "vios-15.9"), "S": ("iol", "iol", "L2-X.bin"),
                               "E": ("qemu", "veos", "veos-not-here"), "W": ("qemu", "vios", "vios-15.10")}, back.notes)
        self.assertIn("W: its image vrnetlab/cisco_vios:16.1 is not on this server: it has vios-15.10, the newest vios here", back.notes)   # review 12-22
        self.assertIn(frozenset({("R1", "16"), ("V", "1")}), cables(back))          # IOL e0/1 and Gi0/1: the same ports again
        self.assertIn(frozenset({("R1", "1"), ("S", "16"), ("E", "2")}), cables(back))
        self.assertEqual(sorted(base64.b64decode(c.text).decode() for c in root.iter("config")), ["hostname R1\nend\n", "hostname V\nend\n"])
        self.assertTrue(any(x.startswith("E: no veos image is on this server") for x in back.notes), back.notes)
        self.assertFalse(any("needs containerlab's own set-up" in x for x in back.notes), back.notes)
        r1 = next(v[0] for v in back.nodes.values() if v[0]["name"] == "R1")
        self.assertEqual((r1["ethernet"], r1["nvram"]), (2, 1024))

    def test_netlab_devices_links_and_interface_names(self):
        name, data, notes = moveout.netlab(sample(), "my long lab name")
        t = loads(data.decode())
        self.assertEqual((name, t["name"]), ("my long lab name.netlab.yml", "my-long-lab-"))
        self.assertEqual({k: v["device"] for k, v in t["nodes"].items()}, {"R-1": "iol", "R2": "iol", "PC": "linux", "srv": "linux", "V": "iosv"})
        self.assertIn({"R-1": {"ifname": "e0/1"}, "R2": {"ifname": "e0/0"}}, t["links"])
        self.assertIn({"R2": {"ifname": "e1/0"}, "PC": {"ifname": "eth0"}, "srv": {"ifname": "eth1"}, "V": {"ifname": "Gi0/1"}}, t["links"])
        self.assertTrue(any("serial" not in x and "stays here: netlab has no such link" in x for x in notes), notes)
        self.assertTrue(any(x.startswith("The startup configs stay here") for x in notes), notes)

    # ---------------------------------------------------------------- netlab, in
    def netlab(self, text, images=("vios-15.9", "L2-X.bin", IOL)):
        here = lambda kind, tpl: sorted(x for x in images if x.startswith(tpl + "-") or kind == "iol" and x.endswith(".bin"))   # as the real list
        ports = lambda a: {i % 4 * 16 + i // 4: f"e{i // 4}/{i % 4}" for i in range(4 * a["ethernet"])} if a["type"] == "iol" else \
            {i: ("Mgmt1" if a["template"] == "veos" and i == 0 else f"eth{i}" if a["type"] in ("vpcs", "docker") else f"Gi0/{i}") for i in range(a["ethernet"])}
        kinds = {"vios": ("qemu", 4), "veos": ("qemu", 2), "iol": ("iol", 1), "vpcs": ("vpcs", 1), "docker": ("docker", 1)}
        return nl.read(loads(text), lambda t: {"type": kinds[t][0], "ethernet": kinds[t][1]} if t in kinds else {}, here, ports)

    def wires(self, topo):
        at = {}
        for n in topo["nodes"]:
            for p, net in n["interfaces"].items():
                at.setdefault(net, set()).add((n["name"], p))
        return [at[n["name"]] for n in topo["networks"] if n["name"] in at]

    def test_netlab_every_form_of_a_link_and_where_a_device_comes_from(self):
        t = self.netlab("""\
name: demo
module: [ ospf, bgp ]
provider: clab
defaults:
  device: iosv
addressing:
  p2p:
    ipv4: 10.9.0.0/16
groups:
  hosts:
    members: [ h1, h2 ]
    device: linux
nodes:
  r1:
  r2:
    device: iol
    bgp:
      as: 65000
  sw:
    device: ioll2
  e1:
    device: eos
  h1:
  h2:
  x:
    device: sros
links:
- r1-r2
- [ r2, sw ]
- r1:
    ifname: Gi0/3
  e1:
  bandwidth: 1000
- interfaces:
  - sw
  - node: h1
- [ sw, h2, r1 ]
- r1-x
""")
        n = {x["name"]: x for x in t["nodes"]}
        self.assertEqual({k: (v["template"], v["image"]) for k, v in n.items()},
                         {"r1": ("vios", "vios-15.9"), "r2": ("iol", IOL), "sw": ("iol", "L2-X.bin"), "e1": ("veos", "veos-not-here"), "h1": ("vpcs", ""), "h2": ("vpcs", "")})
        self.assertEqual(self.wires(t), [{("r1", "0"), ("r2", "0")}, {("r2", "16"), ("sw", "0")}, {("r1", "3"), ("e1", "1")}, {("sw", "16"), ("h1", "0")},
                                         {("sw", "32"), ("h2", "0"), ("r1", "1")}, {("r1", "2")}])
        self.assertEqual([x["visibility"] for x in t["networks"]], [0, 0, 0, 0, 1, 1])
        self.assertEqual(t["plan"], {"ospf": True, "pools": {"p2p": "10.9.0.0/16", "lan": "172.16.0.0/16"}})
        for part in ("provider", "bgp configuration", "r2: its bgp", "x was not brought", "e1: no image", "link 3: its bandwidth"):
            self.assertTrue(any(part in x for x in t["notes"]), (part, t["notes"]))

    def test_netlab_a_device_gets_the_ports_its_links_need(self):
        t = self.netlab("defaults:\n  device: eos\nnodes: [ a, b ]\nlinks: [ a-b, a-b, a-b ]\n")
        self.assertEqual([(x["ethernet"], x["interfaces"]) for x in t["nodes"]], [(4, {"1": "link-1", "2": "link-2", "3": "link-3"})] * 2)

    def test_netlab_what_is_wrong_is_said(self):
        for text, what in (("nodes: [ a ]\nlinks: [ a-b ]\n", "link 1 names 'b'"), ("nodes:\n- device: eos\n", "has no name")):
            with self.assertRaisesRegex(ValueError, what):
                self.netlab(text)
        self.assertFalse(nl.is_netlab({"lab": {}, "nodes": {}}))
        self.assertFalse(nl.is_netlab({"name": "x", "topology": {"nodes": {}}}))

    def test_netlab_a_lab_taken_out_comes_back(self):
        _, data, _ = moveout.netlab(sample(), "L")
        t = self.netlab(data.decode())
        self.assertEqual({(x["name"], x["template"]) for x in t["nodes"]}, {("R-1", "iol"), ("R2", "iol"), ("PC", "vpcs"), ("srv", "docker"), ("V", "vios")})
        w = self.wires(t)
        self.assertIn({("R-1", "16"), ("R2", "0")}, w)
        self.assertIn({("R2", "1"), ("PC", "0"), ("srv", "1"), ("V", "1")}, w)

    def test_netlab_a_dotted_key_is_the_nested_one(self):
        """Duet E-103: `defaults.device: iosv`, the first line of netlab's tutorials, came as a lab with no device."""
        t = self.netlab("defaults.device: iosv\naddressing.lan.ipv4: 10.9.0.0/16\naddressing:\n  p2p.ipv4: 10.8.0.0/16\nmodule: [ ospf ]\n"
                        "nodes: [ r1, r2 ]\nlinks:\n- r1:\n  r2:\n  bgp.advertise: true\n")
        self.assertEqual([(x["name"], x["template"]) for x in t["nodes"]], [("r1", "vios"), ("r2", "vios")])
        self.assertEqual(t["plan"], {"ospf": True, "pools": {"p2p": "10.8.0.0/16", "lan": "10.9.0.0/16"}})
        self.assertTrue(any("link 1: its bgp was not brought" in x for x in t["notes"]), t["notes"])
        for t in ("defaults:\ndefaults.device: iosv\nnodes: [ a ]\n", "defaults.device: iosv\ndefaults:\nnodes: [ a ]\n"):   # an empty line says nothing
            self.netlab(t)
        with self.assertRaisesRegex(Exception, "says defaults twice"):
            self.netlab("defaults: x\ndefaults.device: iosv\nnodes: [ a ]\n")

    def test_netlab_the_right_kind_of_image_or_a_named_missing_one(self):
        """An empty image took any of the type: a switch became a router, and the note said none was here (review, 3)."""
        text = "defaults:\n  device: {}\nnodes: [ a ]\n"
        for device, images, want in (("ioll2", [IOL], "L2-not-here.bin"), ("iol", ["L2-X.bin"], "L3-not-here.bin"),
                                     ("iol", ["x86_64_crb_linux-adventerprisek9-ms.bin", "L2-X.bin"], "x86_64_crb_linux-adventerprisek9-ms.bin"),
                                     ("iosv", ["vios-15.9", "vios-15.10"], "vios-15.10")):     # review 12-22: the newest, not the last by name
            t = self.netlab(text.format(device), images)
            self.assertEqual(t["nodes"][0]["image"], want)
            self.assertEqual(any("no image for it" in x for x in t["notes"]), "not-here" in want)
        t = self.netlab("nodes:\n  a:\n    device: linux\n    image: python:3\n")
        self.assertTrue(any("python:3 is not on this server" in x for x in t["notes"]), t["notes"])

    def test_netlab_nothing_is_left_out_unsaid(self):
        t = self.netlab("""\
defaults:
  device: iosv
  ospf:
    area: 1
addressing:
  loopback:
    ipv4: 10.0.0.0/24
  lan: 172.20.0.0/16
  p2p:
    ipv4: 10.8.0.0/16
    ipv6: 2001:db8::/48
groups:
  all_hosts:
    members: [ inner ]
    device: linux
    config: [ x ]
  inner:
    members: [ h ]
nodes: [ r, h ]
links:
- r-h
- r-r
""")
        self.assertEqual({n["name"]: n["template"] for n in t["nodes"]}, {"r": "vios", "h": "vpcs"})        # a group in a group
        self.assertEqual(t["plan"]["pools"], {"p2p": "10.8.0.0/16", "lan": "172.20.0.0/16"})
        self.assertFalse(any("OSPF router id" in x for x in t["notes"]))                     # it asks for no OSPF
        for part in ("defaults for ospf", "its loopback addresses", "p2p addresses: ipv6", "group all_hosts: its config", "link 2: it names a device twice", "loopback addresses were not made"):
            self.assertTrue(any(part in x for x in t["notes"]), (part, t["notes"]))

    def test_netlab_a_port_by_any_of_its_names(self):
        t = self.netlab("""\
defaults:
  device: iol
nodes: [ a, b ]
links:
- a:
    ifname: Ethernet0/2
  b:
    ifname: eth0/3
- a:
    ifname: Ethernet0/2
  b:
""")
        self.assertEqual([n["interfaces"] for n in t["nodes"]], [{"0": "link-2", "32": "link-1"}, {"0": "link-2", "48": "link-1"}])
        self.assertTrue(any("a: its port Ethernet0/2 is taken" in x for x in t["notes"]), t["notes"])

    def test_netlab_more_devices_than_a_lab_holds(self):
        with self.assertRaisesRegex(ValueError, "a lab here takes 255"):                # A2 (G step 3): 255, was 127
            self.netlab("defaults:\n  device: linux\nnodes: [ " + ", ".join(f"h{i}" for i in range(256)) + " ]\n")

    def test_containerlab_bridges_have_names_linux_takes_and_ports_no_two_alike(self):
        """A bridge's ports are interfaces of the machine itself: `Network 1` and `Network 2` gave the same one (review, 5)."""
        tree = lab([node(1, "A", "docker", "docker", {1: ("eth1", 1), 2: ("eth2", 2), 3: ("eth3", 3)}, image="a", ethernet=4),
                    node(2, "B", "docker", "docker", {1: ("eth1", 1), 2: ("eth2", 2)}, image="a", ethernet=4),
                    node(3, "A switch with a long name", "ethswitch", "ethswitch", {0: ("e0", 3), 1: ("e1", 4)}, ethernet=8, switchports="1=trunk 10"),
                    node(4, "A switch with a long nose", "ethswitch", "ethswitch", {0: ("e0", 4)}, ethernet=8)],
                   [(1, "bridge", "Network of people 1", 1), (2, "bridge", "Network of people 2", 1), (3, "bridge", "c", 0), (4, "bridge", "d", 0)])
        _, data, notes = moveout.clab(tree, "L")
        t = loads(data.decode())["topology"]
        bridges = {k for k, v in t["nodes"].items() if v["kind"] == "bridge"}
        ports = [e.split(":")[1] for x in t["links"] for e in x["endpoints"] if e.split(":")[0] in bridges]
        self.assertEqual((len(bridges), len(ports), len(set(ports))), (4, 7, 7))
        self.assertTrue(all(len(x) <= 15 for x in [*bridges, *ports]), (bridges, ports))
        self.assertTrue(any("its VLANs stay here" in x for x in notes), notes)

    def test_gns3_a_routers_modules_as_the_lab_keeps_them(self):
        """Made through the API a module is an element, not an attribute: it was lost and its cable had no port (review, 6)."""
        tree = labstore.parse(b"""<lab name="L" id="11111111-2222-4333-8444-555555555555" version="1"><topology><nodes>
<node id="1" name="R1" type="dynamips" template="c7200" image="c7200-x.image" left="1" top="1"><slot id="1" module="PA-8T"/></node>
<node id="2" name="R2" type="dynamips" template="c7200" image="c7200-x.image" left="1" top="1" slot1="PA-GE"/></nodes><networks/></topology></lab>""").tree
        p, *_ = self.gns3(tree)
        self.assertEqual([n["properties"]["slot1"] for n in p["topology"]["nodes"]], ["PA-8T", "PA-GE"])

    def test_gns3_every_disk_of_an_image_has_a_place_or_a_note(self):
        p, _, notes, _ = self.gns3(sample(), files=lambda image: ["cdrom.iso", "hda.qcow2", "megasasa.qcow2", "virtioa.qcow2"])
        props = next(n["properties"] for n in p["topology"]["nodes"] if n["name"] == "V")
        self.assertEqual([props[k] for k in ("hda_disk_image", "hdb_disk_image", "hdb_disk_interface", "cdrom_image")],
                         ["vios-15.9-hda.qcow2", "vios-15.9-virtioa.qcow2", "virtio", "vios-15.9-cdrom.iso"])
        self.assertTrue(any("megasasa.qcow2 of its image has no place" in x for x in notes), notes)

    def test_every_container_goes_out_and_both_tables_agree(self):
        """twinax's own light types keep their type as the template: they were left behind as unknown (review, 8)."""
        tree = lab([node(1, "F", "docker", "frr", {0: ("eth0", 1)}, image="quay.io/frrouting/frr:10.2.1"), node(2, "D", "docker", "svc-dns", {0: ("eth0", 1)}, image="twinax/svc-dns:1")],
                   [(1, "nat", "Out", 1)])
        self.assertEqual({k: v["device"] for k, v in loads(moveout.netlab(tree, "L")[1].decode())["nodes"].items()}, {"F": "frr", "D": "linux"})
        self.assertTrue(any("without the way outside" in x for x in moveout.netlab(tree, "L")[2]))
        self.assertEqual(loads(moveout.netlab(tree, "L")[1].decode())["provider"], "clab")       # netlab refused an IOL or a container without it (its own run, 12-20)
        self.assertNotIn("provider", loads(moveout.netlab(lab([node(1, "V", "qemu", "vios", {}, image="vios-1")], []), "L")[1].decode()))
        self.assertEqual(set(loads(moveout.clab(tree, "L")[1].decode())["topology"]["nodes"]), {"F", "D"})
        for ours, _ in nl.DEVICES.values():
            self.assertIn(ours, moveout.NETLAB)

    def test_the_frr_image_is_the_types_own(self):
        with open(os.path.join(os.path.dirname(moveout.__file__), "devtypes", "frr.json")) as f:
            self.assertEqual(json.load(f)["get"]["image"], nl.FRR)

    def test_names_never_collide_and_never_carry_anything_else(self):
        self.assertEqual(moveout.plain({1: "a b", 2: "a-b", 3: "A B", 4: "é", 5: "../x: y"}), {1: "a-b", 2: "a-b-2", 3: "A-B-3", 4: "node4", 5: "x-y"})


if __name__ == "__main__":
    unittest.main()

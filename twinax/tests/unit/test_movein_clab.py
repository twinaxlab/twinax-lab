"""Moving in from containerlab (12-11): a topology file becomes a lab through the GNS3 importer's own path; containers with
their bind files, bridges as networks, eth0 on one NAT network, kinds twinax cannot run named, never brought half-working."""
import base64, contextlib, io, json, os, shutil, subprocess, sys, tempfile, types, unittest
from unittest.mock import patch

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path[:0] = [ROOT, os.path.join(ROOT, "agent")]
import labstore, unl
from movein import clab, gns3lab
from movein.common import Source

TOPO = """\
name: dc1
topology:
  defaults:
    kind: linux
  kinds:
    linux:
      image: alpine:3.20
      binds:
        - /lib/modules:/lib/modules:ro
  groups:
    routers:
      image: frrouting/frr:v8.4.1
      memory: 512MB
      cpu: 1.5
  nodes:
    c1:
      group: routers
      binds:
        - conf/frr.conf:/etc/frr/frr.conf
        - files:/opt/x
      env:
        A: "1"
      exec:
        - ip addr add 10.0.0.1/24 dev eth1
      labels:
        graph-posX: "100"
        graph-posY: "50"
    c2: {}
    br1:
      kind: bridge
    srl:
      kind: nokia_srlinux
      image: ghcr.io/nokia/srlinux
  links:
    - endpoints: ["c1:eth1", "c2:eth1"]
    - endpoints: ["c1:eth2", "br1:eth1"]
    - endpoints: ["c2:eth2", "br1:eth2"]
    - type: veth
      endpoints:
        - node: c1
          interface: eth3
        - node: c2
          interface: data0
    - endpoints: ["c1:eth4", "mgmt-net:c1-e4"]
    - type: macvlan
      endpoint:
        node: c2
        interface: eth5
      host-interface: enp1s0
    - endpoints: ["c2:eth6", "macvlan:wlan9"]
    - endpoints: ["c1:eth7", "srl:e1-1"]
    - type: vxlan
      endpoint:
        node: c1
        interface: eth8
"""


def put(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


class Store:
    def __init__(self):
        self.pulled = []

    def images(self):
        return []

    def pull(self, image, say):
        self.pulled.append(image)


class Clab(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        room = patch.object(gns3lab.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=100 << 30))
        room.start()
        self.addCleanup(room.stop)
        self.dir = os.path.join(self.t, "home/lab")
        self.images, self.agent, self.labs = (os.path.join(self.t, d) for d in ("images", "agent", "labs"))
        os.makedirs(self.labs)
        put(os.path.join(self.dir, "conf/frr.conf"), b"hostname c1\n")
        put(os.path.join(self.dir, "files/a.sh"), b"#!/bin/sh\n")
        put(os.path.join(self.dir, "files/sub/b.txt"), b"b\n")
        put(os.path.join(self.t, "home/secret"), b"not the lab's")
        self.file = os.path.join(self.dir, "dc1.clab.yml")
        put(self.file, TOPO.encode())
        self.store = Store()

    def topology(self, path=None):
        cards = {"enp1s0": "card:enp1s0"}
        p = clab.Topology(path or self.file, template={}.get, card=cards.get, run=lambda cmd: (0, ""), store=self.store)
        p.build()
        p.plan(self.images, self.agent)
        return p

    def bring(self, p):
        path = p.bring(self.images, self.agent, self.labs, say=lambda *_: None, held=lambda files: {})
        p.fetch_images(lambda *_: None)
        with open(path, encoding="utf-8") as f:
            return labstore.parse(f.read()).tree.getroot()

    def test_a_topology_comes_with_its_containers_networks_and_bind_files(self):
        p = self.topology()
        root = self.bring(p)
        el = {e.get("name"): e for e in root.iter("node")}
        self.assertEqual(set(el), {"c1", "c2"})
        c1, c2 = el["c1"], el["c2"]
        # defaults -> kind -> group -> node: c1's group gives its image, memory and cpu; c2 has its kind's image
        self.assertEqual([c1.get(k) for k in ("type", "template", "image", "ram", "cpu")], ["docker", "docker", "frrouting/frr:v8.4.1", "512", "2"])
        self.assertEqual((c2.get("image"), c2.get("ram"), c2.get("cpu")), ("alpine:3.20", "1024", "1"))
        self.assertEqual((c1.get("ethernet"), c2.get("ethernet")), ("8", "7"))     # c1 eth0..eth7, c2 eth0..eth6 (data0 is eth3)
        nets = {n.get("id"): n for n in root.iter("network")}
        ifs = {(e.get("name"), i.get("id")): nets[i.get("network_id")] for e in root.iter("node") for i in e.iter("interface")}
        self.assertIs(ifs["c1", "1"], ifs["c2", "1"])                             # a cable
        self.assertEqual(ifs["c1", "1"].get("visibility"), "0")
        self.assertIs(ifs["c1", "2"], ifs["c2", "2"])                             # both on bridge br1
        self.assertEqual((ifs["c1", "2"].get("name"), ifs["c1", "2"].get("type"), ifs["c1", "2"].get("visibility")), ("br1", "bridge", "1"))
        self.assertIs(ifs["c1", "3"], ifs["c2", "3"])                             # c2's data0 took the next free port, eth3
        self.assertIs(ifs["c1", "0"], ifs["c2", "0"])                             # containerlab's management network
        self.assertEqual(ifs["c1", "0"].get("type"), "nat")
        self.assertIs(ifs["c1", "4"], ifs["c1", "0"])                             # mgmt-net: that same network
        self.assertEqual(ifs["c2", "5"].get("type"), "card:enp1s0")                # macvlan on a card this machine has
        self.assertEqual(ifs["c2", "6"].get("type"), "bridge")                     # wlan9: not here, a network inside the lab
        self.assertNotIn(("c1", "7"), ifs)                                         # its other end, srl, did not come
        self.assertEqual((c1.get("left"), c1.get("top")) != (c2.get("left"), c2.get("top")), True)
        lab = os.path.join(self.agent, p.root.get("id"), c1.get("id"))
        read = lambda f: open(os.path.join(lab, f), "rb").read()
        self.assertEqual((read("upper/etc/frr/frr.conf"), read("upper/opt/x/a.sh"), read("upper/opt/x/sub/b.txt")),
                         (b"hostname c1\n", b"#!/bin/sh\n", b"b\n"))
        self.assertEqual(sorted(self.store.pulled), ["alpine:3.20", "frrouting/frr:v8.4.1"])
        notes = "\n".join(p.notes)
        for said in ("srl: not brought: its kind nokia_srlinux", "c1: its bind /lib/modules:/lib/modules:ro was not brought",
                     "c1: its env was not brought (a container here has its image's environment): A=1",
                     "c1: its exec was not brought (nothing runs after a container starts here): type on its console: ip addr add 10.0.0.1/24 dev eth1", "c2: its interface data0 is eth3 here", "c1:eth7 - srl:e1-1 was not brought",
                     "the vxlan link #9 was not brought", "no card wlan9"):
            self.assertIn(said, notes)
        self.assertEqual(p.left(), [])

    def write(self, text, template={}.get):
        put(self.file, text.encode())
        p = clab.Topology(self.file, template=template, card=lambda c: None, run=lambda cmd: (0, ""), store=self.store)
        p.build()
        p.plan(self.images, self.agent)
        return p

    def test_a_vms_port_by_its_own_name_is_that_port(self):
        """Duet E-105: Ethernet0/3 became the next free port: the config was on another port than its cable."""
        p = self.write("name: v\ntopology:\n  nodes:\n    r1: {kind: cisco_iol, image: 'vrnetlab/cisco_iol:17.12.01'}\n"
                       "    c: {kind: linux, image: alpine}\n    e: {kind: ceos, image: 'ceos:4.32'}\n  links:\n"
                       "    - endpoints: ['r1:Ethernet0/3', 'c:eth1']\n    - endpoints: ['r1:Ethernet1/0', 'e:Ethernet5']\n",
                       {"iol": {"type": "iol", "ethernet": 1}}.get)
        ids = {(e.get("name"), i.get("id")) for e in p.root.iter("node") for i in e.iter("interface")}
        self.assertLessEqual({("c", "1"), ("e", "5"), ("r1", "48"), ("r1", "1")}, ids)

    def test_containerlabs_own_words_and_defaults_are_read(self):
        """Duet E-106 (${NAME:=value}, __clabNodeName__) and E-104 (YAML that twinax's own files never use)."""
        put(os.path.join(self.dir, "cfg/c1.conf"), b"hostname c1\n")
        p = self.write("name: ${LAB:=dc9}\ntopology:\n  nodes:\n    c1:\n      kind: linux\n      image: frr:${V:-${W:=8.4}}\n"
                       "      binds: ['cfg/__clabNodeName__.conf:/etc/frr.conf']\n    c2: {kind: linux, image: '${NOVALUE}'}\n"
                       "  # ${NOT:=read}\n  links:\n    - endpoints: ['c1:eth1', 'c2:eth1']\n")
        el = {e.get("name"): e for e in p.root.iter("node")}
        self.assertEqual((p.root.get("name"), el["c1"].get("image")), ("dc9", "frr:8.4"))
        self.assertTrue([f for f in p.files if f[1].endswith("cfg/c1.conf")])
        self.assertIn("the variable NOVALUE has no value here", "\n".join(p.notes))
        if __import__("importlib").util.find_spec("yaml"):
            p = self.write("name: y\ntopology:\n  nodes:\n    c1: {kind: linux, image: alpine, cpu: 1.5,\n      ports: [[1, 2], [3]]}\n")
            self.assertEqual([e.get("name") for e in p.root.iter("node")], ["c1"])

    def test_a_topology_sent_alone_brings_no_file_of_where_it_lies(self):
        alone = os.path.join(self.dir, ".twinax-upload-movein-1/project.gns3project")   # where and how an upload is kept
        put(alone, TOPO.encode())
        self.assertEqual(clab.topology_file(alone), alone)
        p = self.topology(alone)
        self.assertFalse([f for f in p.files if "upper/" in f[2]])
        self.assertIn("c1: its bind conf/frr.conf:/etc/frr/frr.conf was not brought (the topology came alone, from the browser)", "\n".join(p.notes))
        named = os.path.join(self.dir, "lab.yml")                                # containerlab -t takes any name: by path its binds come
        shutil.copy(self.file, named)
        self.assertTrue([f for f in self.topology(named).files if f[2].endswith("upper/etc/frr/frr.conf")])

    def test_a_bind_never_reaches_out_of_the_topologys_folder(self):
        with open(self.file, "a") as f:
            f.write("")
        text = TOPO.replace("        - files:/opt/x\n", "        - ../secret:/etc/s\n        - /etc:/etc2\n")
        put(self.file, text.encode())
        p = self.topology()
        self.assertFalse([f for f in p.files if "secret" in f[1] or f[2].endswith("/etc2")])
        notes = "\n".join(p.notes)
        self.assertIn("../secret:/etc/s was not brought", notes)
        self.assertIn("/etc:/etc2 was not brought", notes)

    def test_what_is_not_a_topology_is_said_and_never_guessed(self):
        self.assertIsNone(clab.topology_file(os.path.join(self.t, "home/secret")))
        put(os.path.join(self.t, "z.zip"), b"PK\x03\x04topology:\n")
        self.assertIsNone(clab.topology_file(os.path.join(self.t, "z.zip")))
        put(os.path.join(self.t, "g/p.gns3"), b"{}")
        put(os.path.join(self.t, "g/x.clab.yml"), b"topology:\n")
        self.assertIsNone(clab.topology_file(os.path.join(self.t, "g")))          # a GNS3 project folder stays one
        self.assertEqual(clab.topology_file(self.dir), self.file)
        put(self.file, b"name: a\ntopology: !t\n  nodes: {}\n")         # a tag (an anchor is read since 12-26)
        with self.assertRaisesRegex(gns3lab.Refused, "cannot be read: .*line 2"):
            clab.Topology(self.file)
        put(self.file, b"name: a\ntopology: 3\n")
        with self.assertRaisesRegex(gns3lab.Refused, "has no topology"):
            clab.Topology(self.file)

    def test_a_topology_with_virtual_machines_is_planned_whole(self):
        """Final audit E-04: its VMs carry the name of an image of this server, and the plan looked for GNS3 image files."""
        put(self.file, b"name: v\ntopology:\n  nodes:\n    r1:\n      kind: cisco_vios\n    r2:\n      kind: cisco_iol\n    pc:\n      kind: linux\n"
                       b"      image: alpine:3.20\n  links:\n    - endpoints: [\"r1:eth1\", \"pc:eth1\"]\n")
        types_ = {t: {"type": "iol" if t == "iol" else "qemu", "ethernet": 1} for t in ("vios", "viosl2", "iol")}
        p = clab.Topology(self.file, template=types_.get, ports=lambda a: {i: f"e{i}" for i in range(9)}, card={}.get, run=lambda cmd: (0, ""), store=self.store)
        p.installed = lambda typ, tpl: []
        p.build()
        p.plan(self.images, self.agent)
        self.assertEqual(sorted((a["name"], a["image"]) for a, _, _, _ in p.nodes.values() if a["type"] != "docker"),
                         [("r1", "vios-not-here"), ("r2", "L3-not-here.bin")])

    def test_a_bind_place_never_leads_out_of_the_devices_folder(self):
        put(self.file, TOPO.replace("        - files:/opt/x\n", "        - conf/frr.conf:/../../../../../../etc/cron.d/x\n").encode())
        p = self.topology()
        self.assertFalse([f for f in p.files if "cron.d" in f[2]])
        self.assertIn("frr.conf:/../../../../../../etc/cron.d/x was not brought (it names no place in the container)", "\n".join(p.notes))
        self.assertEqual(p.binds("c1", ["conf/frr.conf:/a\0b"]), [])                # a NUL: named, never a traceback
        self.assertEqual(p.binds("c1", ["conf/frr.conf:/", "conf/frr.conf:/."]), [])  # the container's root is no file's place
        # the second wall, for every importer: a file whose place resolves out of its device's folder stops the plan
        with patch.object(clab.Topology, "binds", lambda self, name, b: [("/conf/frr.conf", "upper/../../../x")]):
            q = clab.Topology(self.file, template={}.get, card={}.get, run=lambda cmd: (0, ""), store=self.store)
            q.build()
            with self.assertRaisesRegex(gns3lab.Refused, "would land outside its folder"):
                q.plan(self.images, self.agent)
        self.assertFalse(os.path.exists(os.path.join(self.t, "x")))

    def test_hostile_numbers_and_names_are_said_never_a_traceback(self):
        many = "".join(f"    - endpoints: [\"c2:p{i}\", \"br1:q{i}\"]\n" for i in range(130))
        text = (TOPO.replace('graph-posX: "100"', 'graph-posX: "inf"').replace("cpu: 1.5", "cpu: 1e400")
                .replace("  links:\n", "  links:\n" + many))
        put(self.file, text.encode())
        p = self.topology()
        el = {e.get("name"): e for e in p.root.iter("node")}
        self.assertNotIn("c2", el)                                               # 130 more cards than it can have: left out, said
        self.assertEqual(el["c1"].get("cpu"), "1")                               # 1e400 is no number
        self.assertIn("c1: its cpu", "\n".join(p.notes))
        put(self.file, TOPO.replace("cpu: 1.5", "cpu: 1e9").encode())
        p = self.topology()
        self.assertEqual({e.get("name"): e.get("cpu") for e in p.root.iter("node")}["c1"], str(clab.MAX_CPU))

    def test_a_port_cabled_twice_keeps_its_first_cable_and_says_the_second(self):
        put(self.file, TOPO.replace("  links:\n", '  links:\n    - endpoints: ["c1:eth01", "c2:eth9"]\n').encode())
        p = self.topology()
        c1 = [e for e in p.root.iter("node") if e.get("name") == "c1"][0]
        ids = [i.get("id") for i in c1.iter("interface")]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("c1 eth1 is already cabled", "\n".join(p.notes))

    def test_a_deep_or_huge_file_is_refused_in_words(self):
        put(self.file, ("topology:\n  nodes:\n    x:\n      " + "- " * 3000 + "a\n").encode())
        with self.assertRaisesRegex(gns3lab.Refused, "cannot be read"):
            clab.Topology(self.file)
        put(self.file, b"topology:\n  nodes: {}\n" + b"#" * (2 << 20) + b"\n")
        with self.assertRaisesRegex(gns3lab.Refused, "over 1 MB"):
            clab.Topology(self.file)

    def test_nothing_is_dropped_unsaid(self):
        os.symlink("/etc", os.path.join(self.dir, "files/etc-link"))
        os.chmod(os.path.join(self.dir, "files/a.sh"), 0o4755)
        text = ("mgmt:\n  network: m1\nprefix: x\n" + TOPO.replace("        - files:/opt/x\n", "        - files:/opt/x\n        - conf/frr.conf:/etc/ro.conf:ro\n")
                .replace('graph-posY: "50"', 'graph-posY: "50"\n        graph-icon: router')
                .replace("    br1:\n      kind: bridge\n", "    br1:\n      kind: bridge\n    br2:\n      kind: ovs-bridge\n")
                .replace("  links:\n", '  links:\n    - endpoints: ["br1:p1", "br2:p1"]\n    - endpoints: ["c1:eth9", "c2:eth9"]\n      mtu: 9000\n'
                         "    - type: veth\n      endpoints:\n        - node: c1\n          interface: eth10\n          mac: 02:00:00:00:00:01\n"
                         "        - node: c2\n          interface: eth10\n"))
        put(self.file, text.encode())
        p = self.topology()
        root = self.bring(p)
        notes = "\n".join(p.notes)
        for said in ("the topology's mgmt was not brought", "the topology's prefix was not brought", "its mtu was not brought",
                     "its end's mac was not brought", "/etc/ro.conf:ro is a writable file of the container here (ro not kept)",
                     "c1: its labels graph-icon were not brought", "br1: containerlab's bridge on the host is a network inside the lab",
                     "br1:p1 - br2:p1 was not brought: it joins no device", "/files/etc-link"):
            self.assertIn(said, notes)
        c1 = [e for e in root.iter("node") if e.get("name") == "c1"][0]
        a = os.path.join(self.agent, p.root.get("id"), c1.get("id"), "upper/opt/x/a.sh")
        self.assertEqual(os.stat(a).st_mode & 0o7777, 0o755)                     # setuid never lands on the host

    def test_ceos_nodes_come_as_twinax_ceos_with_their_startup_config(self):
        """The owner's Branch-B shape (12-11): cEOS nodes with startup-config files beside the topology, a linux node, a
        bridge. A cEOS node is twinax's ceos type, starts from its config (the lab's startup config of it), its image is
        never fetched (Arista's) and that is said; a config outside the folder is named, never read."""
        put(os.path.join(self.dir, "r2.txt.partial"), b"hostname r2\ninterface Ethernet1\n   no switchport\n")
        put(self.file, b"""name: branch
topology:
  kinds:
    ceos:
      image: ceos:4.34.1F
  nodes:
    r2:
      kind: ceos
      startup-config: r2.txt.partial
    spine:
      kind: ceos
      startup-config: ../secret
    nat:
      kind: linux
      image: alpine:3.20
    br:
      kind: bridge
  links:
    - endpoints: ["r2:eth1", "spine:eth1"]
    - endpoints: ["r2:eth2", "br:e1"]
    - endpoints: ["nat:eth1", "br:e2"]
""")
        p = self.topology()
        root = self.bring(p)
        el = {e.get("name"): e for e in root.iter("node")}
        self.assertEqual(set(el), {"r2", "spine", "nat"})
        r2, spine = el["r2"], el["spine"]
        self.assertEqual([r2.get(k) for k in ("type", "template", "image", "ram", "config", "icon")],
                         ["docker", "ceos", "ceos:4.34.1F", "2048", "1", clab.CEOS_ICON])
        self.assertEqual((spine.get("template"), spine.get("config")), ("ceos", "0"))
        cfg = {c.get("id"): base64.b64decode(c.text) for c in root.findall("objects/configs/config")}
        self.assertEqual(cfg, {r2.get("id"): b"hostname r2\ninterface Ethernet1\n   no switchport\n"})
        self.assertEqual(self.store.pulled, ["alpine:3.20"])                      # Arista's image is never fetched
        notes = "\n".join(p.notes)
        self.assertIn("r2: its image ceos:4.34.1F is Arista's cEOS-lab: twinax does not fetch it", notes)
        self.assertIn("spine: its startup-config ../secret was not brought (it is not a file beside the topology)", notes)
        self.assertNotIn("startup-config was not brought: containerlab does not use one", notes)

    def test_an_unreadable_or_growing_startup_config_is_named_never_the_topology_refused(self):
        """patch review 12-11: a file that passes the checks but cannot be opened (another user's 0600, removed between
        the checks) or grows past 1 MB while read is named; the rest of the topology comes."""
        put(os.path.join(self.dir, "r2.cfg"), b"hostname r2\n")
        put(os.path.join(self.dir, "r3.cfg"), b"hostname r3\n")
        put(self.file, b"""name: b
topology:
  nodes:
    r2: {kind: ceos, image: "ceos:1", startup-config: r2.cfg}
    r3: {kind: ceos, image: "ceos:1", startup-config: r3.cfg}
""")
        real = Source.read_bytes
        def flaky(src, path, n=-1, offset=0):
            if path.endswith("r2.cfg"):
                raise PermissionError(13, "Permission denied")
            return b"x" * ((1 << 20) + 1)                          # r3 grew after its size check
        with patch.object(Source, "read_bytes", flaky):
            p = self.topology()
            root = self.bring(p)
        self.assertIs(Source.read_bytes, real)
        self.assertEqual({e.get("name"): e.get("config") for e in root.iter("node")}, {"r2": "0", "r3": "0"})
        notes = "\n".join(p.notes)
        self.assertIn("r2: its startup-config r2.cfg was not brought (it could not be read: Permission denied)", notes)
        self.assertIn("r3: its startup-config r3.cfg was not brought (it grew over 1 MB while read)", notes)

    def test_memory_as_containerlab_writes_it(self):
        self.assertEqual([clab.memory_mb(x) for x in ("512MB", "1Gb", "2GiB", "1g", "100", "lots", None)], [512, 1024, 2048, 1024, 1, None, None])

    def test_the_importer_lists_a_topology_given_by_path(self):
        import imagepaths
        out = io.StringIO()
        with patch.object(imagepaths, "IMAGES_ROOT", self.images), patch.object(imagepaths, "AGENT_LABS", self.agent), \
                contextlib.redirect_stdout(out), patch.object(gns3lab, "card_kind", lambda n: None):
            self.assertEqual(gns3lab.main([self.file]), 0)
        got = json.loads(out.getvalue())
        self.assertEqual(sorted(d.split(":")[0] for d in got["devices"]), ["c1", "c2"])
        self.assertEqual(got["images_to_fetch"], ["alpine:3.20", "frrouting/frr:v8.4.1"])

    def test_run_as_a_module_it_is_one_module(self):
        """python3 -m movein.gns3lab runs the module by its name: the containerlab classes raise the Refused it catches."""
        r = subprocess.run([sys.executable, "-m", "movein.gns3lab", os.path.join(self.t, "nothing.clab.yml")], cwd=ROOT,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("not imported:", r.stderr)
        put(os.path.join(self.t, "bad.clab.yml"), b"topology: 3\n")
        r = subprocess.run([sys.executable, "-m", "movein.gns3lab", os.path.join(self.t, "bad.clab.yml")], cwd=ROOT,
                           capture_output=True, text=True, timeout=60)
        self.assertIn("not imported: bad.clab.yml is not a containerlab topology", r.stderr)
        self.assertNotIn("Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main()

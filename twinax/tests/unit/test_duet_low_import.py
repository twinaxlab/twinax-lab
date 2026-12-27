"""Duet's low findings in the device types (D-1xx) and in what is brought in from other tools (E-1xx), one test each."""
import json, os, re, subprocess, sys, tempfile, types, unittest
from pathlib import Path
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "agent")]
import own_modules
OWN = own_modules.Own()
with patch("os.makedirs"):
    import core
import day0, day0files, devdefs, store
import test_labtexts as lts
import test_movein_clab as mc
import test_movein_gns3kinds as mg
from eveapi import ifnames
from movein import clab, labtexts
setUpModule, tearDownModule = OWN.done()


def node(nid, name, template, ifaces, type="qemu"):
    return {"id": nid, "name": name, "template": template, "type": type, "image": "",
            "interfaces": {i: {"name": n, "type": "ethernet", "network_id": net} for i, (n, net) in ifaces.items()}}


class Types(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for p in (patch.object(store, "CUSTOM_DIR", d.name), patch.object(devdefs, "CUSTOM", Path(d.name)),
                  patch.object(core, "need_admin", lambda u: None), patch.object(store.imagepaths, "IMAGES_ROOT", d.name + "/images")):
            p.start()
            self.addCleanup(p.stop)
        store._cache.pop("tpl", None)
        self.addCleanup(store._cache.pop, "tpl", None)

    def add(self, name, base):
        return store.templates_add(types.SimpleNamespace(user={}, body={"name": name, "base": base, "description": name}))

    def test_a_router_gets_one_address_of_a_subnet(self):                 # D-108
        view = {"nodes": {n["id"]: n for n in (node(1, "R1", "vios", {0: ("GigabitEthernet0/0", 1), 1: ("GigabitEthernet0/1", 2)}),
                       node(3, "SW", "viosl2", {0: ("GigabitEthernet0/0", 1), 1: ("GigabitEthernet0/1", 2), 2: ("GigabitEthernet0/2", 3)}),
                       node(4, "PC1", "vpcs", {0: ("eth0", 3)}, "vpcs"))},
                "networks": {i: {"id": i, "name": f"Net{i}", "visibility": 0} for i in (1, 2, 3)}}
        res = day0.plan(view, addressing=True)
        self.assertEqual({(r["device"], r["port"]): r["ip"] for r in res["rows"] if r["device"] != "SW"},
                         {("R1", "GigabitEthernet0/0"): "10.10.0.1/24", ("R1", "GigabitEthernet0/1"): "", ("PC1", "eth0"): "10.10.0.2/24"})

    def test_ports_have_the_names_the_device_gives_them(self):            # D-115
        self.assertEqual(list(ifnames.ethernets({"type": "qemu", "template": "junipervrr", "ethernet": 4}).values()), ["em0", "em1", "em2", "em3"])
        for cpu in ("GenuineIntel", "AuthenticAMD"):
            self.assertEqual(devdefs.get("vtedge", cpu)["eth_format"], "ge0/{0}")

    def test_an_own_type_never_takes_a_ready_made_devices_name(self):     # D-117
        for name in ("frr", "ceos", "vmxpair", "ethswitch"):
            with self.assertRaises(core.Fail) as e:
                self.add(name, "linux")
            self.assertEqual(e.exception.code, 409)
            with self.assertRaises(core.Fail):
                store.templates_import(types.SimpleNamespace(user={}, body={"name": name, "yaml": "type: qemu\nname: X\ndescription: X\n"}))
        self.add("mybox", "linux")

    def test_a_host_named_by_a_number_keeps_its_name(self):               # D-118
        import yaml
        doc = json.load(open(os.path.join(ROOT, "devtypes", "linux-host.json")))
        texts = [t for t in re.findall(r'"template": "((?:[^"\\]|\\.)*hostname(?:[^"\\]|\\.)*)"', json.dumps(doc))]
        self.assertEqual(len(texts), 2)
        for t in texts:
            for host in ("100", "no", "null", "pc-1"):
                got = yaml.safe_load(day0files.render(json.loads(f'"{t}"'), {"hostname": host, "instance": "i"}))
                self.assertEqual(got.get("hostname", got.get("local-hostname")), host)


class Gns3(mg.Kinds):
    def test_what_a_project_holds_and_a_lab_does_not_is_named_with_its_text(self):     # E-112, E-113, E-115
        t = self.topo["topology"]
        c1 = next(n for n in t["nodes"] if n["name"] == "C1")
        c1["properties"].update(start_command="sh -c run", environment="A=1\nB=2", usage="Login is admin / cisco")
        t["nodes"][0].update(port_name_format="Gi{0}", first_port_name="mgmt")
        t["nodes"][1].update(port_name_format="Ethernet{0}")
        self.topo["variables"] = [{"name": "SITE", "value": "lyon"}]
        t["links"][0]["link_style"] = {"color": "#ff0000"}
        t["links"].append(mg.link(mg.D2, 0, 0, mg.R2, 0, 1))              # D2 (a c2691) is left out
        self.save()
        notes = "\n".join(self.project().notes)
        for said in ("C1: its environment variables were not brought (a container here runs its image's own command with its image's environment): A=1 B=2",
                     "): sh -c run", "C1: its usage text was not brought: Login is admin / cisco", "R1: its own port names were not brought: Gi{0}",
                     "R1: its own first port name was not brought: mgmt", "the project's variable SITE was not brought: lyon",
                     "the cables' own colours and lines were not brought", "the cable D2 - R2 was not brought"):
            self.assertIn(said, notes)
        self.assertNotIn("set them in the device's settings", notes)
        self.assertNotIn("R2: its own port names", notes)


for name in [n for n in dir(mg.Kinds) if n.startswith("test_")]:          # only the setting is borrowed
    setattr(Gns3, name, None)


class Clab(mc.Clab):
    def test_every_level_and_every_name_of_a_topology_counts(self):       # E-112, E-113, E-116
        mc.put(self.file, b"""name: x
topology:
  defaults:
    env: {DEF: "1"}
  kinds:
    linux:
      image: alpine:3.20
      env: {KIND: "2"}
      exec: [echo kind]
  nodes:
    c1:
      kind: linux
      cmd: sleep 9
      env: {NODE: x}
      exec: [echo node]
    r1: {kind: vr-csr, image: "vrnetlab/csr:1"}
  links:
    - endpoints: ["c1:eth1", "r1:eth1"]
""")
        mc.put(self.file + ".annotations.json", b"{}")
        t = {"csr1000v": {"type": "qemu"}, "csr1000vng": {"type": "qemu"}}
        p = clab.Topology(self.file, template=lambda n: t.get(n), card=lambda c: None, run=lambda cmd: (0, ""), store=self.store)
        p.build()
        notes = "\n".join(p.notes)
        for said in ("DEF=1 KIND=2 NODE=x", "echo kind; echo node", "c1: its cmd was not brought (a container here has no such setting): sleep 9", "dc1.clab.yml.annotations.json"):
            self.assertIn(said, notes)
        self.assertIn("r1", {n[0]["name"] for n in p.nodes.values()}, notes)


for name in [n for n in dir(mc.Clab) if n.startswith("test_")]:
    setattr(Clab, name, None)


class Texts(unittest.TestCase):
    def test_kathara_takes_both_quotes_and_names_a_mac_address(self):     # E-114
        self.assertEqual(lts.run(labtexts.read_kathara, "LAB_NAME=\"Bob's lab\"\nr1[0]=\"A\"\n")["name"], lts.run(labtexts.read_kathara, "LAB_NAME=Bob's lab\nr1[0]=A\n")["name"])
        t = lts.run(labtexts.read_kathara, "LAB_NAME='one'\nr1[0]='A'\nr2[0]=\"A\"\nr1[image]='kathara/frr'\nr2[1]=\"B/00:00:00:00:00:01\"\n")
        self.assertEqual((t["name"], {d["name"]: d["image"] for d in t["nodes"]}["r1"]), ("one", "kathara/frr"))
        self.assertEqual(lts.wires(t)["link-1"], {("r1", 0), ("r2", 0)})
        self.assertIn("r2: the MAC address of its eth1 was not brought: 00:00:00:00:00:01", t["notes"])

    def test_a_note_names_the_device_as_the_file_shows_it(self):          # E-115
        devices = [{"key": "n1", "name": "R1", "tpl": "vios"}, {"key": "n2", "name": "SW-A", "net": "bridge"}, {"key": "n3", "name": "Odd"}]
        links = [[("n1", "GigabitEthernet9/9/9"), ("n2", "")], [("n1", "GigabitEthernet8/8/8"), ("n2", "")], [("n1", ""), ("n3", "")]]
        t = lts.run(lambda data, *a: labtexts.assemble("x", devices, links, *a, []), None)
        self.assertIn("R1: its port GigabitEthernet9/9/9", "\n".join(t["notes"]))
        self.assertIn("its end on Odd was not brought", "\n".join(t["notes"]))
        self.assertNotIn("n1", "\n".join(t["notes"]))
        self.assertEqual(list(t["nodes"][0]["interfaces"].values()), ["SW-A", "SW-A"])      # both cables to one switch


class Disk(unittest.TestCase):
    def test_removing_the_server_takes_its_proxy_out(self):               # E-206
        with open(os.path.join(ROOT, "install.sh")) as f:
            text = f.read()
        part = text[text.index('if [ "${1:-}" = --remove ]'):]
        part = part[:part.index("\nfi\n")]
        line = part[part.index('    [ ! -f "$O/l6g_proxy.py" ]'):part.index("    rm -f $UNITS")]
        self.assertLess(part.index("l6g_proxy"), part.index('code_out "$O"'))
        with tempfile.TemporaryDirectory() as d:
            with open(d + "/l6g_proxy.py", "w") as f:
                f.write("def apply(url):\n    open('gone', 'w').write(repr(url))\n")
            subprocess.run(["bash", "-c", "set -e\n" + line], env={**os.environ, "O": d}, check=True)
            self.assertEqual(open(d + "/gone").read(), "''")
            os.unlink(d + "/l6g_proxy.py")
            subprocess.run(["bash", "-c", "set -e\n" + line], env={**os.environ, "O": d}, check=True)


if __name__ == "__main__":
    unittest.main()

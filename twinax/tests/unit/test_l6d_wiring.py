"""Brief L6d wired into the shared files (comes with docs/briefs/eve-removal-L6d.patch): the start path builds a bundle
node's parts and a lone Nokia node's SMBIOS line (live.run_options -> devtypes.resolve), new nodes of those families are
made natively (live.build_nodes, never a built-in licence), the agent runs every part in the device's one unit
(launcher._launch with a fake machine: one unit, every lab port's tap, the parts' lines, the summed limits), a move is
always by restart, a running snapshot goes to every part, the node settings take a Nokia node's three values, and the
EVE-compatible API lists the bundles with their images. Labs that model vMX or vQFX as two nodes stay two plain devices."""
import json, os, sys, threading, types, unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "agent"))
from test_cluster_desired import live                  # live with a stand-in core, as the cluster tests have it
import clusterspec, devdefs, devtypes, l6d_multivm as mv, mover, unl
import launcher, l6d_multirun as mr
import test_launcher as tl
import test_snapshot_agent as sa

NAMES = ["vmxvcp-18.2R1", "vmxvfp-18.2R1", "vqfxre-18.4R1", "vqfxpfe-18.4R1", "timoscpm-20.10.R1", "timos-20.10.R1"]
INTEL = "GenuineIntel"


def files(kind, image):
    return [("virtioa.qcow2", 1000)] if image else []


def view_of(*nodes, networks=None):
    return {"nodes": {n["id"]: n for n in nodes}, "networks": networks or {}}


def bundle_node(nid=2, t="vmxpair", image="vmxvcp-18.2R1", **kw):
    d = mv.definition(t, INTEL)
    return {"id": nid, "name": f"R{nid}", "type": "qemu", "template": t, "image": image, "ram": str(d["ram"]), "cpu": str(d["cpu"]),
            "ethernet": str(d["ethernet"]), "uuid": "11111111-2222-3333-4444-555555555555", "interfaces": {}, **kw}


def build(view, nid, tenant=1):
    """The launch spec the start path gives a device placed on an agent (live.run_options -> devtypes.resolve)."""
    tpl = live.run_options(view["nodes"][nid]["template"], None, INTEL)
    with patch.object(mv, "folders", lambda kind="qemu": NAMES):
        s = devtypes.resolve(None, tl.LAB, view, nid, tenant, tpl, 32768 + 128 + nid, {str(n): "sat1" for n in view["nodes"]},
                             lambda m, *a: None, files)
    return {k: v for k, v in s.items() if k != "engine"}


class StartPath(unittest.TestCase):
    def test_a_bundle_node_starts_as_its_parts(self):
        s = build(view_of(bundle_node()), 2)
        self.assertEqual([p["name"] for p in s["multivm"]["parts"]], ["vcp", "vfp"])
        self.assertEqual(s["multivm"]["parts"][1]["image"], "vmxvfp-18.2R1")
        self.assertEqual((s["ram"], s["cpu"], len(s["ports"])), (6144, 4, 11))

    def test_a_lone_nokia_node_boots_with_its_line(self):
        for t, image in (("timos", "timos-20.10.R1"), ("timoscpm", "timoscpm-20.10.R1"), ("timosiom", "timoscpm-20.10.R1")):
            n = {"id": 4, "name": "S", "type": "qemu", "template": t, "image": image, "ram": "2048", "cpu": "1", "ethernet": "4", "interfaces": {}}
            s = build(view_of(n), 4)
            self.assertTrue(s["qemu"]["smbios"].startswith("TIMOS:"), t)
            self.assertNotIn("license-file", s["qemu"]["smbios"])
            self.assertNotIn("multivm", s)
            argv = launcher.qemu_command({**s, "ports": []}, {"virtioa.qcow2": "/d"}, None)
            self.assertEqual(argv[argv.index("-smbios") + 1], "type=1,product=" + s["qemu"]["smbios"])

    def test_vmx_and_vqfx_as_two_nodes_keep_working_as_they_are(self):
        """EVE's way: VCP and VFP (RE and PFE) as two nodes cabled on their em1. Two plain QEMU devices on one network."""
        for a, b, ia, ib in (("vmxvcp", "vmxvfp", "vmxvcp-18.2R1", "vmxvfp-18.2R1"), ("vqfxre", "vqfxpfe", "vqfxre-18.4R1", "vqfxpfe-18.4R1")):
            na = {"id": 1, "name": "VCP", "type": "qemu", "template": a, "image": ia, "ram": "2048", "cpu": "1", "ethernet": "2", "interfaces": {1: {"network_id": 7}}}
            nb = {"id": 2, "name": "VFP", "type": "qemu", "template": b, "image": ib, "ram": "4096", "cpu": "3", "ethernet": "4", "interfaces": {1: {"network_id": 7}}}
            v = view_of(na, nb, networks={7: {"type": "bridge", "name": "int"}})
            sa_, sb = build(v, 1), build(v, 2)
            for s in (sa_, sb):
                self.assertNotIn("multivm", s)
                self.assertNotIn("smbios", s["qemu"])
            self.assertEqual(sa_["ports"][1]["net_vni"], sb["ports"][1]["net_vni"])
            self.assertEqual(sa_["qemu"]["options"], devdefs.get(a, INTEL)["qemu_options"])

    def test_new_nokia_nodes_are_made_here_without_a_built_in_licence(self):
        tpl = devdefs.get("timoscpm", INTEL)
        nodes = live.build_nodes("timoscpm", tpl, {"count": 1}, set(), 1)
        self.assertIsNotNone(nodes)
        self.assertEqual((nodes[0]["management_address"], nodes[0]["timos_line"]), ("1.1.1.1/24", "slot=A chassis=SR-12 card=cpm5"))
        self.assertNotIn("timos_license", nodes[0])
        nodes = live.build_nodes("timoscpm", tpl, {"count": 1, "timos_license": "cf3:/my.lic"}, set(), 1)
        self.assertEqual(nodes[0]["timos_license"], "cf3:/my.lic")
        self.assertIsNotNone(live.build_nodes("timos-ng", devdefs.get("timos-ng", INTEL), {}, set(), 1))
        self.assertIsNotNone(live.build_nodes("timosiom", devdefs.get("timosiom", INTEL), {}, set(), 1))

    def test_a_new_bundle_node_has_the_sums_and_no_run_options_of_its_own(self):
        tpl = mv.template_data("vmxpair", INTEL, names=NAMES)
        n = live.build_nodes("vmxpair", tpl, {"count": 1}, set(), 1)[0]
        self.assertEqual((n["template"], n["image"], n["ram"], n["cpu"], n["ethernet"]), ("vmxpair", "vmxvcp-18.2R1", 6144, 4, 11))
        self.assertFalse({"qemu_options", "qemu_version", "qemu_arch", "qemu_nic"} & set(n))
        n = live.build_nodes("timosdist", mv.template_data("timosdist", INTEL, names=NAMES), {"count": 1}, set(), 1)[0]
        self.assertEqual(n["timos_line"], "slot=A chassis=SR-12 card=cpm5")

    def test_add_node_finds_a_bundle_whoever_answers_the_template_route(self):
        seen = {}

        class Got(Exception):
            pass

        def catch(t, tpl, op, taken, tenant, have=()):
            seen["tpl"] = tpl
            raise Got()
        lab = types.SimpleNamespace(lock=threading.Lock(), reload_if_changed=lambda: None,
                                    tree=ET.ElementTree(ET.fromstring('<lab name="x" id="1"><topology><nodes/><networks/></topology></lab>')))
        with patch.object(live, "template_data", lambda t, cookie: None), patch.object(live, "build_nodes", catch), \
                patch.object(mv, "folders", lambda kind="qemu": NAMES), self.assertRaises(Got):
            live.add_node(lab, {"template": "vqfxpair"}, {"tenant": 1, "username": "u"}, "")
        self.assertEqual(seen["tpl"]["options"]["image"]["value"], "vqfxre-18.4R1")


class AgentUnit(tl.Base):
    start_with = tl.Commands.start_with                  # one device started the given way on a fake machine

    def entry(self, **kw):
        s = build(view_of(bundle_node(**kw)), 2)
        return {**s, "engine": {}}

    def test_every_part_runs_in_the_devices_one_unit(self):
        e = self.entry()
        cmds, started, unit, said, L = self.start_with("gate", e)
        self.assertEqual(unit["argv"][1:3], [os.path.abspath(mr.__file__).replace(".pyc", ".py"), "run"])
        self.assertEqual(unit["gate"], os.path.join(self.wd(), "go"))
        with open(unit["argv"][3]) as f:
            plan = json.load(f)
        ctl, vfp = plan["parts"]
        taps = sorted(c[4] for c in cmds if c[:3] == ["ip", "tuntap", "add"])
        self.assertEqual(taps, sorted(launcher.netmod.port_tap(e, i) for i in range(11)))      # every lab port, wherever its part is
        self.assertIn(f"ifname={launcher.netmod.port_tap(e, 0)}", " ".join(ctl["argv"]))
        self.assertTrue(all(f"ifname={launcher.netmod.port_tap(e, i)}" in " ".join(vfp["argv"]) for i in range(1, 11)))
        self.assertNotIn(f"ifname={launcher.netmod.port_tap(e, 1)}", " ".join(ctl["argv"]))
        self.assertIn(f"file={self.wd()}/parts/vfp-virtioa.qcow2", " ".join(vfp["argv"]))
        self.assertEqual(ctl["argv"][ctl["argv"].index("-m") + 1], "2048")
        self.assertEqual(launcher.qemu_command(e, {"virtioa.qcow2": "/d"}, "/w"), launcher.qemu_command(mr.control_entry(e), {"virtioa.qcow2": "/d"}, "/w"))
        mem, cpu = mr.limits(e)
        self.assertIn(f"MemoryMax={mem}M", unit["cmd"])
        self.assertIn(f"CPUQuota={cpu}%", unit["cmd"])
        self.assertEqual(self.states(L)[(tl.LAB, 2)][0], "starting")

    def test_a_screen_console_goes_on_the_control_parts_qemu(self):
        """Full review 12-06, B15: a VNC console's arguments went last of the supervisor's own line (`l6d_multirun.py run
        <plan> -vnc ...`), so the device never started."""
        e = {**self.entry(), "console": "vnc"}
        with patch.object(launcher.display, "qemu_args", lambda *a, **kw: (["-vnc", "unix:/w/vnc.sock"], {})), \
                patch.object(launcher.display, "write_info", lambda *a: None):
            cmds, started, unit, said, L = self.start_with("gate", e)
        self.assertNotIn("-vnc", unit["argv"])
        with open(unit["argv"][3]) as f:
            ctl = json.load(f)["parts"][0]
        self.assertEqual(ctl["argv"][-2:], ["-vnc", "unix:/w/vnc.sock"])

    def test_a_graceful_device_presses_every_parts_button(self):
        e = self.entry()
        cmd = launcher.unit_command({**e, "engine": {"graceful": True}}, self.wd(), ["x"])
        stop = next(w for w in cmd if w.startswith("ExecStop="))
        self.assertIn(f"l6d_multirun.py stop {self.wd()}/multivm.json {launcher.GRACE_S}", stop)
        one = launcher.unit_command({**tl.vios(), "engine": {"graceful": True}}, self.wd(), ["x"])
        self.assertTrue(any("qstop.py" in w for w in one))                     # one VM: as before

    def test_one_vm_is_untouched(self):
        cmds, started, unit, said, L = self.start_with("gate")
        self.assertEqual(unit["argv"][0], "qemu-system-x86_64")
        self.assertFalse(os.path.exists(os.path.join(self.wd(), mr.PLAN)))
        self.assertNotIn("-smbios", unit["argv"])


class Moves(unittest.TestCase):
    def test_a_bundle_moves_by_restart(self):
        end = {"agent": "0.7.20", "caps": {"arch": "x86_64", "kvm": True}}
        kind, why = mover.decide(end, end, {"type": "qemu", "multivm": {"parts": [{}, {}]}, "qemu": {"options": ""}}, "pc")
        self.assertEqual(kind, "quick")
        self.assertIn("several VMs", why)


class Snapshots(unittest.TestCase):
    setUp = sa.AgentDevices.setUp
    device = sa.AgentDevices.device

    def test_a_running_bundle_is_saved_loaded_and_deleted_on_every_part(self):
        d = self.device(3, "qemu", ["virtioa.qcow2"], running=True)
        os.makedirs(os.path.join(d, "parts"))
        info = lambda cmd: "ID TAG VM SIZE DATE VM CLOCK ICOUNT\n--  before  210 MiB 2026-12-05 10:00:00 00:01:02.3\n" if cmd == "info snapshots" else ""
        ctl, part = sa.Qmp(os.path.join(d, "qmp.sock"), info), sa.Qmp(os.path.join(d, "parts", "qmp-vfp.sock"), info)
        self.addCleanup(ctl.close)
        self.addCleanup(part.close)
        with open(os.path.join(d, mv.PLAN), "w") as f:
            json.dump({"parts": [{"name": "vcp", "qmp": os.path.join(d, "qmp.sock")}, {"name": "vfp", "qmp": os.path.join(d, "parts", "qmp-vfp.sock")}]}, f)
        self.s.take_node(self.lab, sa.LAB, 1, 3, "before", "moh")
        self.assertEqual(part.cmds, ["savevm before"])
        self.s.restore_node(self.lab, sa.LAB, 1, "/l.yaml", 3, "before", "moh")
        self.assertEqual(part.cmds[-2:], ["info snapshots", "loadvm before"])
        self.assertIn("loadvm before", ctl.cmds)
        self.s.delete_node_snap(sa.LAB, 1, 3, "before", self.lab)
        self.assertEqual((ctl.cmds[-1], part.cmds[-1]), ("delvm before", "delvm before"))


class Settings(unittest.TestCase):
    def test_a_nokia_nodes_three_values_can_be_set(self):
        tree = ET.ElementTree(ET.fromstring('<lab name="x" id="1"><topology><nodes><node id="1" name="S" type="qemu" template="timoscpm"/></nodes>'
                                            '<networks/></topology></lab>'))
        unl.apply(tree, {"op": "set_node", "id": 1, "attrs": {"timos_license": "cf3:/l", "timos_line": "slot=A chassis=SR-7 card=cpm5",
                                                             "management_address": "10.0.0.2/24"}})
        n = tree.getroot().find("./topology/nodes/node")
        self.assertEqual((n.get("timos_license"), n.get("timos_line")), ("cf3:/l", "slot=A chassis=SR-7 card=cpm5"))
        with self.assertRaises(unl.OpError):
            unl.apply(tree, {"op": "set_node", "id": 1, "attrs": {"uuid": "x"}})    # QEMU options are settable since 12-14


class EveApi(unittest.TestCase):
    def setUp(self):
        from eveapi import api
        from eveapi.backend import Backend
        self.api = api
        self.be = Backend(labs="/nonexistent", data="/nonexistent", _folder=lambda kind: NAMES if kind == "qemu" else [], icons=lambda: {})

    def test_bundles_are_listed_with_the_images_that_have_every_part(self):
        listed = self.be.templates()
        self.assertFalse(listed["vmxpair"].endswith(".missing"))
        self.assertTrue(listed["vqfxpair"] and not listed["vqfxpair"].endswith(".missing"))
        self.assertEqual(self.be.images("qemu", "vmxpair"), ["vmxvcp-18.2R1"])
        self.assertEqual(self.be.images("qemu", "timosdist"), ["timoscpm-20.10.R1"])
        self.assertEqual(self.be.images("qemu", "vmxvcp"), ["vmxvcp-18.2R1"])                   # a part family alone: as before

    def test_the_licence_is_never_offered_by_a_definition(self):
        for t in ("timoscpm", "timosdist"):
            got = self.api.template_options(types.SimpleNamespace(be=self.be), t, self.be.definition(t))
            o = got["data"]["options"]
            self.assertEqual(o["timos_license"]["value"], "")
            self.assertEqual(o["timos_line"]["value"], "slot=A chassis=SR-12 card=cpm5")
        from eveapi import ifnames
        self.assertEqual(list(ifnames.ethernets({"type": "qemu", "template": "timosdist", "ethernet": 10}, self.be.definition("timosdist")).values())[:3],
                         ["A/1", "1/1/1", "1/1/2"])


if __name__ == "__main__":
    unittest.main()

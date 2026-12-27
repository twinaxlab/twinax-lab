"""Brief L6d: devices made of several VMs. The master's side (l6d_multivm: the bundles' definitions, the parts of a node,
their sizes, images, internal wiring and Nokia SMBIOS line, snapshots over every part) and the agent's side
(agent/l6d_multirun: each part's QEMU line, the wiring rewrite, and the supervisor with fake parts: start order, one unit
stop, a part that dies, one that never answers, one that ignores the stop, nothing left behind). Where this machine has
QEMU, the hub inside the control part's QEMU really carries frames between two parts' ends. Nothing here needs root;
ports and loopback addresses are picked free for each test."""
import json, os, random, shutil, signal, socket, subprocess, sys, tempfile, textwrap, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
AGENT = os.path.join(ROOT, "agent")
sys.path.insert(0, ROOT)
sys.path.insert(0, AGENT)
import clusterspec, devdefs, l6d_multivm as mv
import l6d_multirun as mr
import launcher

LAB = "abcdef01-2345-6789-abcd-ef0123456789"
INTEL = "GenuineIntel"


def node(t, **kw):
    d = mv.definition(t, INTEL)
    base = {"id": 3, "name": "R3", "type": "qemu", "template": t, "image": kw.pop("image", ""), "ram": d["ram"], "cpu": d["cpu"],
            "ethernet": d["ethernet"], "uuid": "11111111-2222-3333-4444-555555555555", "interfaces": {}}
    return {**base, **kw}


def files(kind, image):
    return [("virtioa.qcow2", 1000)] if image else []


def spec_of(t, n, names, tenant=1):
    """The node's launch spec: clusterspec.build's, extended with its parts (by build itself once the L6d patch is in)."""
    tpl = mv.definition(t, INTEL)
    view = {"nodes": {3: n}, "networks": {}}
    real = mv.folders
    mv.folders = lambda kind="qemu": names
    try:
        s = clusterspec.build(LAB, view, 3, tenant, tpl, 32768 + 128 + 3, {}, lambda m, *a: None, files)
        return s if "multivm" in s else mv.extend(s, view, 3, tenant, tpl, files, names=names)
    finally:
        mv.folders = real


class Definitions(unittest.TestCase):
    def test_every_bundle_has_the_template_shape_and_its_parts(self):
        for t in mv.BUNDLES:
            for vendor in (INTEL, "AuthenticAMD", "other"):
                d = mv.definition(t, vendor)
                self.assertEqual(d["type"], "qemu")
                for k in ("name", "description", "icon", "console", "cpu", "ram", "ethernet", "eth_name", "eth_format", "qemu_options"):
                    self.assertIn(k, d)
                    self.assertEqual(d["options"][k]["value"], d[k])
                for v in d["multivm"]["variants"]:
                    self.assertEqual(v["parts"][0]["family"], v["control"])
                    for p in v["parts"]:
                        self.assertEqual(p["def"]["ram"], devdefs.get(p["family"], vendor)["ram"])
        self.assertIsNone(mv.definition("vmxvcp", INTEL))
        self.assertIsNone(mv.definition("nope", INTEL))

    def test_default_sizes_and_ports_are_the_part_families_own(self):
        self.assertEqual((mv.definition("vmxpair")["ram"], mv.definition("vmxpair")["cpu"], mv.definition("vmxpair")["ethernet"]), (2048 + 4096, 1 + 3, 1 + 10))
        self.assertEqual((mv.definition("vqfxpair")["ram"], mv.definition("vqfxpair")["ethernet"]), (3072 + 2048, 1 + 12))
        self.assertEqual((mv.definition("timosdist")["ram"], mv.definition("timosdist")["ethernet"]), (2048 + 2048, 1 + 8))

    def test_names_of_the_ports(self):
        self.assertEqual(mv.eth_names("vmxpair", 3), ["em0 / fxp0", "ge-0/0/0", "ge-0/0/1"])
        self.assertEqual(mv.eth_names("vqfxpair", 2), ["em0 / fxp0", "xe-0/0/0"])
        self.assertEqual(mv.eth_names("timosdist", 11), ["A/1"] + [f"1/1/{i}" for i in range(1, 9)] + ["2/1/1", "2/1/2"])
        t = mv.devtype("timosdist")
        self.assertEqual(len(t["interfaces"]["names"]), 81)
        self.assertEqual(t["builder"], "twinax")

    def test_shipped_type_files_are_what_the_module_says(self):
        for t in mv.BUNDLES:
            path = os.path.join(ROOT, "devtypes", f"{t}.json")
            if not os.path.exists(path):
                self.skipTest("the type files come with the L6d patch")
            with open(path) as f:
                self.assertEqual(json.load(f), mv.devtype(t))

    def test_config_methods_are_the_control_familys(self):
        self.assertEqual(mv.config_family("vmxpair", "vmxvcp-18.2R1"), "vmxvcp")
        self.assertEqual(mv.config_family("timosdist", "timoscpm-ng-23.10"), "timoscpm-ng")
        self.assertEqual(mv.config_family("timosdist", "timoscpm-20.10"), "timoscpm")
        self.assertEqual(mv.config_family("vios", "vios-15.9"), "vios")


class Images(unittest.TestCase):
    NAMES = ["vmxvcp-18.2R1", "vmxvcp-19.1R1", "vmxvfp-18.2R1", "vqfxre-18.4R1", "vqfxpfe-20.2R1", "vqfxpfe-18.4R1-cosim",
             "timoscpm-20.10.R1", "timoscpm-ng-23.10.R1", "timosiom-ng-23.10.R1", "vios-15.9"]

    def test_a_partner_is_the_same_version_else_the_newest_else_none(self):
        p = lambda t, i: mv.definition(t)["multivm"]["variants"][i]["parts"][1]
        self.assertEqual(mv.partner_image(p("vmxpair", 0), "vmxvcp", "vmxvcp-18.2R1", self.NAMES), "vmxvfp-18.2R1")
        self.assertIsNone(mv.partner_image(p("vmxpair", 0), "vmxvcp", "vmxvcp-19.1R1", self.NAMES))   # audit 12-08, M74: never
        self.assertEqual(mv.partner_image(p("vmxpair", 0), "vmxvcp", "vmxvcp-18.2R1.9-lab", self.NAMES + ["vmxvfp-17.4R2"]),
                         "vmxvfp-18.2R1")                                           # another release's; the same release under
        self.assertEqual(mv._release("17.1-R1"), "17.1")                            # another name is taken
        self.assertIsNone(mv.partner_image(p("vmxpair", 0), "vmxvcp", "vmxvcp-1", ["vmxvcp-1"]))
        # SR OS: one image for every card; an -ng line card is never taken for a classic control card
        self.assertEqual(mv.partner_image(p("timosdist", 1), "timoscpm", "timoscpm-20.10.R1", self.NAMES), "timoscpm-20.10.R1")
        self.assertEqual(mv.partner_image(p("timosdist", 0), "timoscpm-ng", "timoscpm-ng-23.10.R1", self.NAMES), "timosiom-ng-23.10.R1")

    def test_a_partner_of_the_same_release_under_its_own_role_tag(self):
        """The image catalogues and EVE name a vMX's two halves vmxvcp-<v>-domestic-VCP and vmxvfp-<v>-domestic-VFP: the newest VFP of
        another release was taken instead of its own (lane proof 12-06)."""
        p = mv.definition("vmxpair")["multivm"]["variants"][0]["parts"][1]
        names = ["vmxvcp-17.1R1.8-domestic-VCP", "vmxvfp-17.1R1.8-domestic-VFP", "vmxvfp-24.4R1.9"]
        self.assertEqual(mv.partner_image(p, "vmxvcp", "vmxvcp-17.1R1.8-domestic-VCP", names), "vmxvfp-17.1R1.8-domestic-VFP")

    def test_offered_images_have_every_partner(self):
        self.assertEqual(mv.images("vmxpair", self.NAMES), ["vmxvcp-18.2R1"])        # 19.1R1 has no forwarding image of its release (M74)
        self.assertEqual(mv.images("vmxpair", ["vmxvcp-18.2R1"]), [])
        self.assertEqual(mv.images("timosdist", self.NAMES), ["timoscpm-20.10.R1", "timoscpm-ng-23.10.R1"])
        t = mv.template_data("vqfxpair", INTEL, names=self.NAMES)
        self.assertEqual(t["options"]["image"]["value"], "vqfxre-18.4R1")
        self.assertEqual(list(t["options"]["image"]["list"]), ["vqfxre-18.4R1"])


class Parts(unittest.TestCase):
    NAMES = Images.NAMES

    def test_vmx_two_parts_one_internal_link_lab_ports_in_order(self):
        s = spec_of("vmxpair", node("vmxpair", image="vmxvcp-18.2R1"), self.NAMES)
        vcp, vfp = s["multivm"]["parts"]
        self.assertEqual((vcp["name"], vcp["role"], vfp["name"], vfp["image"]), ("vcp", "control", "vfp", "vmxvfp-18.2R1"))
        self.assertEqual([n.get("lab") for n in vcp["nics"]], [0, None])
        self.assertEqual([n.get("lab") for n in vfp["nics"]], [None, None] + list(range(1, 11)))
        self.assertTrue(vfp["nics"][0]["none"])
        a, b = vcp["nics"][1]["udp"], vfp["nics"][1]["udp"]
        self.assertEqual((a["local"], a["remote"]), (b["remote"], b["local"]))     # the two ends face each other
        self.assertTrue(a["local"][0].startswith("127.128.1."))
        self.assertEqual((s["ram"], s["cpu"], vcp["ram"], vfp["ram"]), (6144, 4, 2048, 4096))
        self.assertEqual(s["qemu"], vcp["qemu"])
        self.assertNotIn("smbios", vcp["qemu"])
        self.assertNotEqual(vcp["uuid"], vfp["uuid"])

    def test_every_lab_port_is_on_exactly_one_part(self):
        for t, eth in (("vmxpair", 1), ("vmxpair", 23), ("vqfxpair", 13), ("timosdist", 1), ("timosdist", 9), ("timosdist", 30), ("timosdist", 81)):
            img = {"vmxpair": "vmxvcp-18.2R1", "vqfxpair": "vqfxre-18.4R1", "timosdist": "timoscpm-20.10.R1"}[t]
            ram = 64 << 10
            s = spec_of(t, node(t, image=img, ethernet=eth, ram=ram), self.NAMES)
            labs = sorted(n["lab"] for p in s["multivm"]["parts"] for n in p["nics"] if "lab" in n)
            self.assertEqual(labs, list(range(eth)), (t, eth))
            self.assertEqual(sorted(p["iface"] for p in s["ports"]), list(range(eth)))

    def test_too_many_ports_or_too_little_ram_is_a_sentence(self):
        with self.assertRaises(clusterspec.SpecError) as e:
            spec_of("vmxpair", node("vmxpair", image="vmxvcp-18.2R1", ethernet=30), self.NAMES)
        self.assertIn("network cards", str(e.exception))
        with self.assertRaises(clusterspec.SpecError) as e:
            spec_of("vmxpair", node("vmxpair", image="vmxvcp-18.2R1", ram=4096), self.NAMES)
        self.assertIn("needs 6144 MB", str(e.exception))
        with self.assertRaises(clusterspec.SpecError) as e:
            spec_of("timosdist", node("timosdist", image="timoscpm-20.10.R1", ethernet=82), self.NAMES)
        self.assertIn("at most 81 ports", str(e.exception))
        with self.assertRaises(clusterspec.SpecError) as e:
            spec_of("vmxpair", node("vmxpair", image="vmxvcp-1"), ["vmxvcp-1"])
        self.assertIn("vmxvfp image", str(e.exception))

    def test_more_ram_is_shared_and_cpus_follow_the_node(self):
        s = spec_of("vmxpair", node("vmxpair", image="vmxvcp-18.2R1", ram=9216, cpu=8), self.NAMES)
        vcp, vfp = s["multivm"]["parts"]
        self.assertEqual((vcp["ram"], vfp["ram"], s["ram"]), (3072, 6144, 9216))
        self.assertEqual((vcp["cpu"], vfp["cpu"]), (2, 6))

    def test_sr_os_cards_and_their_fabric(self):
        one = spec_of("timosdist", node("timosdist", image="timoscpm-20.10.R1"), self.NAMES)["multivm"]
        self.assertEqual([p["name"] for p in one["parts"]], ["cpm", "iom1"])
        self.assertIn("udp", one["parts"][0]["nics"][1])                     # two parts: a plain tunnel
        self.assertNotIn("hubs", one["parts"][0])
        three = spec_of("timosdist", node("timosdist", image="timoscpm-20.10.R1", ethernet=20, ram=8192), self.NAMES)["multivm"]
        cpm, *ioms = three["parts"]
        self.assertEqual([p["name"] for p in ioms], ["iom1", "iom2", "iom3"])
        self.assertEqual(cpm["nics"][1].get("hub"), "sf")                    # three or more: the hub in the control part
        ends = {tuple(h["remote"]): tuple(h["local"]) for h in cpm["hubs"]}
        for iom in ioms:
            sf = iom["nics"][1]["udp"]
            self.assertEqual(ends[tuple(sf["local"])], tuple(sf["remote"]))  # each card's fabric end faces one hub end
        lines = [p["qemu"]["smbios"] for p in three["parts"]]
        self.assertTrue(lines[0].startswith("TIMOS:address=1.1.1.1/24@active slot=A chassis=SR-12 card=cpm5"))
        self.assertEqual(lines[2], "TIMOS:slot=2 chassis=SR-12 card=iom3-xp-b mda/1=m10-1gb-sfp-b mda/2=isa-bb")
        self.assertEqual(len({p["qemu"]["smbios"] for p in three["parts"]}), 4)
        self.assertEqual([len([n for n in p["nics"] if "lab" in n]) for p in ioms], [8, 8, 3])

    def test_the_ng_line_takes_its_own_card_family(self):
        s = spec_of("timosdist", node("timosdist", image="timoscpm-ng-23.10.R1", ram=8192, cpu=4), self.NAMES)
        cpm, iom = s["multivm"]["parts"]
        self.assertEqual((cpm["family"], iom["family"], iom["image"]), ("timoscpm-ng", "timosiom-ng", "timosiom-ng-23.10.R1"))
        self.assertIn("card=cpm5", cpm["qemu"]["smbios"])
        self.assertIn("chassis=SR-12", iom["qemu"]["smbios"])               # the card follows the control card's chassis

    def test_chassis_and_slot_follow_the_users_line(self):
        n = node("timosdist", image="timoscpm-20.10.R1", timos_line="slot=A chassis=SR-7 card=cpm5", ethernet=12, ram=6144)
        p = spec_of("timosdist", n, self.NAMES)["multivm"]["parts"]
        self.assertIn("chassis=SR-7", p[1]["qemu"]["smbios"])
        self.assertIn("slot=2", p[2]["qemu"]["smbios"])
        self.assertEqual(mv.card_line("chassis=sr-1s slot=A", "card=iom4-e", 3), "slot=3 card=iom4-e chassis=sr-1s")


class Licence(unittest.TestCase):
    def test_a_lone_nokia_node_gets_its_line_and_never_a_built_in_licence(self):
        for fam in ("timos", "timos-ng", "timoscpm", "timoscpm-ng"):
            tpl = devdefs.get(fam, INTEL)
            got = mv.smbios_of({"template": fam}, tpl)["smbios"]
            self.assertIn("@active", got)
            self.assertNotIn("license-file", got)                       # timoscpm's definition has a licence URL: never used
            self.assertNotIn("sim_license", got)
        got = mv.smbios_of({"template": "timoscpm", "timos_license": "cf3:/my.lic", "management_address": "10.0.0.5/24"}, devdefs.get("timoscpm", INTEL))
        self.assertEqual(got["smbios"], "TIMOS:address=10.0.0.5/24@active license-file=cf3:/my.lic slot=A chassis=SR-12 card=cpm5")
        iom = mv.smbios_of({"template": "timosiom", "timos_license": "cf3:/x"}, devdefs.get("timosiom", INTEL))["smbios"]
        self.assertTrue(iom.startswith("TIMOS:slot=1 ") and "license" not in iom and "address" not in iom)

    def test_the_bundle_takes_the_licence_from_the_node_only(self):
        s = spec_of("timosdist", node("timosdist", image="timoscpm-20.10.R1"), Images.NAMES)
        self.assertNotIn("license-file", s["multivm"]["parts"][0]["qemu"]["smbios"])
        s = spec_of("timosdist", node("timosdist", image="timoscpm-20.10.R1", timos_license="ftp://u:p@h/l.txt"), Images.NAMES)
        self.assertIn("license-file=ftp://u:p@h/l.txt", s["multivm"]["parts"][0]["qemu"]["smbios"])
        self.assertNotIn("license-file", s["multivm"]["parts"][1]["qemu"]["smbios"])

    def test_new_nodes_keep_address_and_line_and_a_licence_only_when_given(self):
        body = {k: v["value"] for k, v in devdefs.get("timoscpm", INTEL)["options"].items()}
        self.assertEqual(mv.node_attrs("timoscpm", body, {}), {"management_address": "1.1.1.1/24", "timos_line": "slot=A chassis=SR-12 card=cpm5"})
        self.assertEqual(mv.node_attrs("timoscpm", body, {"timos_license": "cf3:/l"})["timos_license"], "cf3:/l")
        self.assertEqual(mv.node_attrs("vios", {"ram": 512}, {}), {})

    def test_smbios_words_and_qemus_escape(self):
        self.assertEqual(mv.smbios_of({}, devdefs.get("vmxvcp", INTEL)), {})
        self.assertEqual(mr.smbios_args({"smbios": "TIMOS:license-file=ftp://a,b slot=A"}), ["-smbios", "type=1,product=TIMOS:license-file=ftp://a,,b slot=A"])
        self.assertEqual(mr.smbios_args({"smbios": "x"}), [])
        self.assertEqual(mr.smbios_args({}), [])


class LegacyTwoNodeLabs(unittest.TestCase):
    def test_vmx_and_vqfx_as_two_nodes_stay_two_plain_devices(self):
        """EVE's way (VCP and VFP as two nodes cabled on their em1): nothing of this lane touches them."""
        for fam in ("vmxvcp", "vmxvfp", "vqfxre", "vqfxpfe"):
            tpl = devdefs.get(fam, INTEL)
            self.assertFalse(mv.is_multi(tpl))
            self.assertEqual(mv.smbios_of({"template": fam}, tpl), {})


class Snapshots(unittest.TestCase):
    def test_snapshot_verbs_go_to_every_part(self):
        calls, have = [], {"c": " s1 ", "p1": " s1 ", "p2": " "}

        def ask_one(path, cmd, timeout=600):
            calls.append((path, cmd))
            if cmd == "info snapshots":
                return have[path]
            if cmd.startswith("delvm") and path == "p2":
                raise RuntimeError("no such snapshot")
            return "ok"

        class Fail(Exception):
            def __init__(self, code, msg):
                super().__init__(msg); self.code = code
        ask = mv.monitor_all("c", ["p1", "p2"], ask_one, Fail)
        ask("savevm s2")
        self.assertEqual([c for c in calls if c[1] == "savevm s2"], [("c", "savevm s2"), ("p1", "savevm s2"), ("p2", "savevm s2")])
        with self.assertRaises(Fail) as e:
            ask("loadvm s1")                                         # p2 has no s1: nothing is loaded anywhere
        self.assertEqual(e.exception.code, 409)
        self.assertFalse(any(c[1] == "loadvm s1" for c in calls))
        ask("delvm s1")                                             # a part that never had it is fine
        self.assertEqual(ask("info snapshots"), " s1 ")
        self.assertEqual(mv.monitor_all("c", [], ask_one, Fail)("savevm z"), "ok")

    def test_a_part_that_still_holds_a_deleted_snapshot_is_said_and_every_part_is_asked(self):
        """Review 12-26: a part's failed `delvm` was hidden, and a control part without the snapshot kept the others from being asked."""
        busy = RuntimeError("a disk copy did not end"); busy.unsent = True
        for why, holds, wrong in (("its delvm timed out", {"c", "p1", "p2"}, {"p1": RuntimeError("timed out")}),
                                  ("never sent", {"c", "p1", "p2"}, {"p1": busy}),
                                  ("the control part has none", {"p1", "p2"}, {"c": RuntimeError("no such snapshot")})):
            asked, left = [], set(holds)
            def ask_one(path, cmd, timeout=600):
                asked.append((path, cmd))
                if cmd == "info snapshots":
                    return " s1 " if path in left else "none"
                if path in wrong:
                    raise wrong[path]
                left.discard(path)
                return ""
            ask = mv.monitor_all("c", ["p1", "p2"], ask_one, None)
            if "p1" in wrong:
                with self.assertRaises(RuntimeError, msg=why) as e:
                    ask("delvm s1")
                self.assertIs(e.exception, wrong["p1"])
                self.assertEqual((left, ("p1", "info snapshots") in asked), ({"p1"}, wrong["p1"] is not busy), why)
                wrong.clear()
            ask("delvm s1")                                          # and a second try reaches it
            self.assertEqual(left, set(), why)

    def test_part_sockets_from_the_agents_plan(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        self.assertEqual(mv.part_sockets(d), [])
        with open(os.path.join(d, mv.PLAN), "w") as f:
            json.dump({"parts": [{"name": "vcp", "qmp": "/a"}, {"name": "vfp", "qmp": "/b"}]}, f)
        self.assertEqual(mv.part_sockets(d), ["/b"])


# ------------------------------------------------------------------------------------------------ the agent's side
def entry_of(t="vmxpair", **kw):
    s = spec_of(t, node(t, image={"vmxpair": "vmxvcp-18.2R1", "timosdist": "timoscpm-20.10.R1"}[t], **kw), Images.NAMES)
    return {**s, "engine": {}}


class Lines(unittest.TestCase):
    def test_each_part_gets_its_nics_in_order_and_private_ones_wired_inside(self):
        e = entry_of()
        ce = mr.control_entry(e)
        self.assertEqual((ce["ram"], ce["cpu"]), (2048, 1))
        argv = mr.wire(launcher.qemu_command(ce, {"virtioa.qcow2": "/d/v.qcow2"}, "/w"), mr.parts_of(e)[0])
        nets = [argv[i + 1] for i, w in enumerate(argv) if w == "-netdev"]
        self.assertTrue(nets[0].startswith(f"tap,id=nt0,ifname={launcher.netmod.port_tap(e, 0)},"))
        self.assertRegex(nets[1], r"^socket,id=nt201,udp=127\.128\.1\.3:\d+,localaddr=127\.128\.1\.3:\d+$")
        vfp = mr.parts_of(e)[1]
        pe = mr.part_entry(e, vfp)
        argv = mr.wire(launcher.qemu_command(pe, {"virtioa.qcow2": "/d/f.qcow2"}, None, serial=[]), vfp)
        nets = [argv[i + 1] for i, w in enumerate(argv) if w == "-netdev"]
        devs = [argv[i + 1] for i, w in enumerate(argv) if w == "-device" and "mac=" in argv[i + 1]]
        self.assertEqual(len(devs), 12)
        self.assertNotIn("netdev=", devs[0])                             # its own management card: there, unplugged
        self.assertTrue(nets[0].startswith("socket,id=nt201,"))
        self.assertEqual([n.split(",")[1] for n in nets[1:]], [f"id=nt{i}" for i in range(1, 11)])
        self.assertTrue(all(launcher.netmod.port_tap(e, i) in n for i, n in zip(range(1, 11), nets[1:])))
        self.assertIn(f"-name", argv)
        self.assertEqual(argv[argv.index("-name") + 1], "guest=" + e["name"] + "-vfp")
        self.assertEqual(argv[argv.index("-m") + 1], "4096")

    def test_the_control_vm_takes_the_qemu_options_and_card_the_user_set_on_the_node(self):
        """Audit 12-08, M92: a two-part device's control VM ignored the node's own QEMU options and card model."""
        names = ["vmxvcp-18.2R1", "vmxvfp-18.2R1"]
        tpl = mv.definition("vmxpair", INTEL)
        base = spec_of("vmxpair", node("vmxpair", image="vmxvcp-18.2R1", qemu_options=tpl["qemu_options"]), names)
        got = spec_of("vmxpair", node("vmxpair", image="vmxvcp-18.2R1", qemu_options="-machine type=q35 -nodefaults",
                                      qemu_nic="virtio-net-pci"), names)
        self.assertEqual((got["qemu"]["options"], got["qemu"]["nic"]), ("-machine type=q35 -nodefaults", "virtio-net-pci"))
        self.assertNotEqual(base["qemu"]["options"], "-machine type=q35 -nodefaults")     # the type's own: the part's, as before
        bare = spec_of("vmxpair", node("vmxpair", image="vmxvcp-18.2R1"), names)       # none of its own: the part's whole string
        self.assertEqual(bare["qemu"]["options"], base["qemu"]["options"])
        self.assertIn("-machine", bare["qemu"]["options"])

    def test_the_hub_lives_in_the_control_part(self):
        e = entry_of("timosdist", ethernet=20, ram=8192)
        cpm = mr.parts_of(e)[0]
        argv = mr.wire(launcher.qemu_command(mr.control_entry(e), {"virtioa.qcow2": "/d/v.qcow2"}, "/w"), cpm)
        nets = [argv[i + 1] for i, w in enumerate(argv) if w == "-netdev"]
        self.assertIn("hubport,id=nt201,hubid=0", nets)
        self.assertEqual(sum(1 for n in nets if n.startswith("hubport,id=nhp")), 3)
        self.assertEqual(sum(1 for n in nets if n.startswith("socket,id=nh")), 3)

    def test_limits_count_every_part(self):
        self.assertEqual(mr.limits(entry_of()), (2048 + 512 + 4096 + 1024, (1 + 1) * 100 + (3 + 1) * 100))

    def test_a_bad_end_never_reaches_qemu(self):
        with self.assertRaises(ValueError):
            mr._end(["10.0.0.1", 31000])
        with self.assertRaises(ValueError):
            mr._end(["127.0.0.1,x=1", 31000])


class Prepare(unittest.TestCase):
    def test_parts_images_disks_and_plan(self):
        wd = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, wd)

        class Cache:
            got = []

            def ensure(self, kind, image, fl):
                self.got.append(image)
                return {f["file"]: f"/cache/{image}/{f['file']}" for f in fl}

        class L:
            cache = Cache()

            def _overlay(self, d, name, base, k=None, e=None):
                p = os.path.join(d, name)
                open(p, "w").close()
                return p

            def _plain(self, p):
                return p
        e = {**entry_of(), "lab": LAB, "node": 3, "name": "R3", "console_port": 32899}
        argv = mr.prepare(L(), (LAB, 3), e, wd, ["qemu-ctl", "-name", "R3"], None)
        self.assertEqual(argv[1:3], [os.path.abspath(mr.__file__), "run"])
        with open(argv[3]) as f:
            plan = json.load(f)
        self.assertEqual([p["name"] for p in plan["parts"]], ["vcp", "vfp"])
        self.assertEqual(plan["parts"][0]["argv"], ["qemu-ctl", "-name", "R3"])
        self.assertEqual(plan["parts"][0]["qmp"], os.path.join(wd, "qmp.sock"))
        vfp = plan["parts"][1]["argv"]
        self.assertIn(f"file={wd}/parts/vfp-virtioa.qcow2", " ".join(vfp))
        self.assertEqual(vfp[-4:], ["-qmp", f"unix:{wd}/parts/qmp-vfp.sock,server=on,wait=off",
                                    "-qmp", f"unix:{wd}/parts/copy-qmp-vfp.sock,server=on,wait=off"])    # the copies' own (12-11)
        self.assertIn(f"socket,id=twinaxser,path={wd}/parts/console-vfp.sock,server=on,wait=off,logfile={wd}/parts/console-vfp.log,logappend=on", vfp)
        self.assertEqual(plan["parts"][1]["log"], f"{wd}/parts/console-vfp.log")       # the supervisor keeps it bounded
        self.assertEqual(L.cache.got, ["vmxvfp-18.2R1"])
        self.assertEqual(mv.part_sockets(wd), [f"{wd}/parts/qmp-vfp.sock"])
        with open(os.path.join(wd, mv.PLAN), "w") as f:                    # Codex part 3, A17: a plan that cannot be read
            f.write("{cut")                                                 # is "parts not known", never "one VM"
        with self.assertRaises(mv.PartsUnknown):
            mv.part_sockets(wd)
        self.assertEqual(mv.part_sockets(tempfile.mkdtemp(dir=wd)), [])     # a device with no parts folder is one VM
        gate = ["sh", "-c", 'timeout 20 cat "$0" > /dev/null && exec "$@"', os.path.join(wd, "go")]
        argv = mr.prepare(L(), (LAB, 3), e, wd, gate + ["qemu-ctl", "-name", "R3"], None)
        self.assertEqual(argv[:4], gate)                                   # the supervisor waits behind the same start word
        with open(argv[-1]) as f:
            self.assertEqual(json.load(f)["parts"][0]["argv"], ["qemu-ctl", "-name", "R3"])
        with self.assertRaises(launcher.LaunchError):
            mr.prepare(L(), (LAB, 3), {**e, "incoming": True}, wd, [], None)
        seen = []                                                          # full review 12-06, B23: the part's disk is
        L._overlay = lambda self, d, name, base, k=None, e=None: seen.append((name, k, e and e.get("seed"))) or os.path.join(d, name)
        mr.prepare(L(), (LAB, 3), {**e, "seed": ["vfp-virtioa.qcow2"]}, wd, ["qemu-ctl"], None)     # given the device's entry:
        self.assertEqual(seen, [("vfp-virtioa.qcow2", (LAB, 3), ["vfp-virtioa.qcow2"])])         # a Move's seed reaches it
        # audit 12-08, M42: the part's disk has a named block node (its copy to the master asks QEMU for it by name), and
        # a Move that brings the control part's disk and none of this part's is refused, never started from the image
        self.assertIn("node-name=nd0", " ".join(vfp))
        with self.assertRaises(launcher.LaunchError) as c:
            mr.prepare(L(), (LAB, 3), {**e, "seed": ["virtioa.qcow2"]}, tempfile.mkdtemp(dir=wd), ["qemu-ctl"], None)
        self.assertIn("VFP part was never copied", str(c.exception))
        # helper item 17: an old overlay of the part here (another day's run here) with the copy taken just now: refused;
        # one written since that copy was taken here (it ran here after the move): used
        wd2 = tempfile.mkdtemp(dir=wd)
        part = os.path.join(mr.paths(wd2, "vfp")["dir"], "vfp-virtioa.qcow2")
        os.makedirs(os.path.dirname(part))
        open(part, "w").close()
        os.utime(part, (1000, 1000))
        open(os.path.join(wd2, "virtioa.qcow2.seed"), "w").write("copy-7")
        with self.assertRaises(launcher.LaunchError):
            mr.prepare(L(), (LAB, 3), {**e, "seed": ["virtioa.qcow2"]}, wd2, ["qemu-ctl"], None)
        os.utime(part, None)
        mr.prepare(L(), (LAB, 3), {**e, "seed": ["virtioa.qcow2"]}, wd2, ["qemu-ctl"], None)


# ------------------------------------------------------------------------------------------------ the supervisor
FAKE = textwrap.dedent("""
    import os, signal, socket, sys, time
    name, sock, log, delay, die, stubborn = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4]), float(sys.argv[5]), sys.argv[6] == "1"
    def w(word):
        with open(log, "a") as f:
            f.write(f"{word} {name} {os.getpid()}\\n")
    def bye(*a):
        w("stop")
        if not stubborn:
            try: os.remove(sock)
            except OSError: pass
            os._exit(0)
    signal.signal(signal.SIGTERM, bye)
    w("start")
    time.sleep(delay)
    if delay < 99:
        s = socket.socket(socket.AF_UNIX); s.bind(sock); s.listen(8)
        w("up")
    end = time.time() + die if die > 0 else None
    while True:
        time.sleep(0.02)
        if end and time.time() > end:
            w("died"); os._exit(3)
""")


class Supervisor(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.fake = os.path.join(self.d, "fake.py")
        with open(self.fake, "w") as f:
            f.write(FAKE)
        self.log = os.path.join(self.d, "log")
        self.proc = None
        self.addCleanup(self._kill)

    def _kill(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill(); self.proc.wait()
        if self.proc:
            self.proc.stdout.close()
        for line in self.lines():
            try:
                os.kill(int(line[2]), signal.SIGKILL)
            except (ProcessLookupError, ValueError, IndexError):
                pass

    def lines(self):
        try:
            with open(self.log) as f:
                return [l.split() for l in f.read().splitlines()]
        except OSError:
            return []

    def start(self, parts, logs=None, **kw):
        plan = {"parts": [{"name": n, "qmp": os.path.join(self.d, f"{n}.sock"), "console": None,
                           "argv": [sys.executable, self.fake, n, os.path.join(self.d, f"{n}.sock"), self.log, str(delay), str(die), "1" if stub else "0"],
                           **({"log": logs[n]} if logs and n in logs else {})}
                          for n, delay, die, stub in parts], **kw}
        path = os.path.join(self.d, "plan.json")
        with open(path, "w") as f:
            json.dump(plan, f)
        self.proc = subprocess.Popen([sys.executable, os.path.abspath(mr.__file__), "run", path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return plan

    def wait_for(self, word, name, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            if any(l[0] == word and l[1] == name for l in self.lines()):
                return True
            time.sleep(0.02)
        self.fail(f"no '{word} {name}' in {self.lines()}; supervisor: {self.proc.stdout.read() if self.proc.poll() is not None else 'running'}")

    def alive(self):
        out = []
        for l in self.lines():
            try:
                os.kill(int(l[2]), 0)
                with open(f"/proc/{int(l[2])}/stat") as f:
                    if f.read().split(")")[-1].split()[0] != "Z":
                        out.append(l[1])
            except (ProcessLookupError, FileNotFoundError):
                pass
        return sorted(set(out))

    def test_a_log_that_cannot_be_cut_back_never_ends_the_device(self):
        """Audit 12-08, M105: on a full disk the cut raised, left the supervisor's loop and every part was stopped."""
        said = []
        r = mr.Runner({"parts": [], "log_every_s": 30})
        with mock.patch.object(mr, "cut_log", side_effect=OSError(28, "No space left on device")), mock.patch.object(mr, "say", said.append):
            r._cut({"name": "vfp", "log": "/x/console-vfp.log"})
            r._cut({"name": "vfp", "log": "/x/console-vfp.log"})
        self.assertEqual(len(said), 1)                                   # said once, not at every look
        self.assertIn("not cut back", said[0])
        log = os.path.join(self.d, "c.log")                              # and the cut itself leaves no half-written tail
        with open(log, "wb") as f:
            f.write(b"x" * 50)
        with mock.patch.object(mr.os, "replace", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                mr.cut_log(log, 10)
        self.assertEqual(sorted(os.listdir(self.d)), ["c.log", "fake.py"])
        self.assertEqual(os.path.getsize(log), 50)                       # nothing of the log was dropped

    def test_the_control_part_starts_first_and_the_others_once_it_answers(self):
        self.start([("ctl", 0.4, 0, False), ("p1", 0.3, 0, False), ("p2", 0, 0, False)])
        self.wait_for("up", "p1")
        self.wait_for("up", "p2")
        words = [(l[0], l[1]) for l in self.lines()]
        self.assertEqual(words[:2], [("start", "ctl"), ("up", "ctl")])          # nothing else runs before the control part answers
        self.assertEqual(sorted(words[2:]), [("start", "p1"), ("start", "p2"), ("up", "p1"), ("up", "p2")])
        self.assertLess(words.index(("start", "p2")), words.index(("up", "p1")))   # the others together: p2 never waits for p1
        time.sleep(0.3)                                                  # the supervisor's own look at their sockets (every 50 ms)
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.proc.wait(10), 0)
        self.assertIn("every part runs: ctl, p1, p2", self.proc.stdout.read())

    def test_a_stop_ends_every_part_last_started_first_and_leaves_nothing(self):
        plan = self.start([("ctl", 0, 0, False), ("p1", 0, 0, False), ("p2", 0, 0, False)])
        self.wait_for("up", "p1")                                        # the others start together: each one's own word
        self.wait_for("up", "p2")
        self.assertEqual(self.alive(), ["ctl", "p1", "p2"])
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.proc.wait(10), 0)
        stops = [l[1] for l in self.lines() if l[0] == "stop"]
        self.assertEqual(stops, ["p2", "p1", "ctl"])
        self.assertEqual(self.alive(), [])
        self.assertFalse(any(os.path.exists(p["qmp"]) for p in plan["parts"]))
        self.assertIn("stop asked", self.proc.stdout.read())

    def test_a_part_that_ends_takes_the_device_down_with_it(self):
        self.start([("ctl", 0, 0, False), ("p1", 0, 0.5, False)])
        self.assertEqual(self.proc.wait(10), 1)
        self.assertIn(("died", "p1"), [(l[0], l[1]) for l in self.lines()])
        self.assertIn(("stop", "ctl"), [(l[0], l[1]) for l in self.lines()])
        self.assertEqual(self.alive(), [])
        self.assertIn("part p1 ended (exit code 3): the device stops with it", self.proc.stdout.read())

    def test_a_part_that_never_answers_fails_the_start_and_nothing_is_left(self):
        self.start([("ctl", 999, 0, False), ("p1", 0, 0, False)], start_wait_s=0.5)
        self.assertEqual(self.proc.wait(10), 1)
        self.assertNotIn("p1", [l[1] for l in self.lines()])            # nothing starts after a control part that did not come up
        self.assertEqual(self.alive(), [])
        self.assertIn("part ctl did not answer in 0.5 s", self.proc.stdout.read())
        self.proc.stdout.close()
        self.start([("ctl", 0, 0, False), ("p1", 999, 0, False), ("p2", 0, 0, False)], start_wait_s=0.5)
        self.assertEqual(self.proc.wait(10), 1)
        self.assertEqual(self.alive(), [])
        self.assertIn("part p1 did not answer in 0.5 s", self.proc.stdout.read())

    def test_a_part_that_ignores_the_stop_is_killed(self):
        self.start([("ctl", 0, 0, False), ("p1", 0, 0, True)], stop_wait_s=0.5)
        self.wait_for("up", "p1")
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.proc.wait(10), 0)
        self.assertEqual(self.alive(), [])
        self.assertIn("part p1 did not end in 0.5 s: killed", self.proc.stdout.read())

    def test_a_part_that_ignores_the_stop_never_takes_the_control_parts_time(self):
        """agy A-13: the control part, with the device's disk, was killed the moment it was asked to end."""
        self.start([("ctl", 0, 0, False), ("p1", 0, 0, True)], stop_wait_s=0.5)
        self.wait_for("up", "p1")
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.proc.wait(10), 0)
        self.assertIn(("stop", "ctl"), [(l[0], l[1]) for l in self.lines()])
        self.assertNotIn("part ctl did not end", self.proc.stdout.read())

    def pid(self, name):
        return next(int(l[2]) for l in self.lines() if l[1] == name)

    def test_a_part_that_ends_with_the_units_stop_is_no_failure(self):
        """agy A-14: systemd signals every process of the unit at once; the stop was answered as a failed device."""
        for order in (("p1", None), (None, "p1")):
            self.start([("ctl", 0, 0, False), ("p1", 0, 0, False)])
            self.wait_for("up", "p1")
            time.sleep(0.2)
            os.kill(self.proc.pid, signal.SIGSTOP)               # both are waiting when it looks
            for who in order:
                os.kill(self.pid(who) if who else self.proc.pid, signal.SIGTERM)
            time.sleep(0.2)
            os.kill(self.proc.pid, signal.SIGCONT)
            self.assertEqual(self.proc.wait(10), 0, order)
            self.assertEqual(self.alive(), [])
            self.proc.stdout.close()
            os.remove(self.log)

    def test_a_part_that_shuts_down_first_does_not_cut_the_others_short(self):
        self.start([("ctl", 0, 0, False), ("p1", 0, 0, False)])
        self.wait_for("up", "p1")
        plan = os.path.join(self.d, "plan.json")
        time.sleep(0.2)
        with mock.patch.object(mr, "powerdown_all", lambda p, s: {}):
            self.assertEqual(mr.main(["stop", plan, "1"]), 0)
        os.kill(self.pid("p1"), signal.SIGTERM)                  # down first, cleanly
        time.sleep(0.5)
        self.assertEqual((self.proc.poll(), self.alive()), (None, ["ctl"]))
        os.kill(self.pid("ctl"), signal.SIGTERM)
        self.assertEqual(self.proc.wait(10), 0)
        self.proc.stdout.close()
        os.remove(self.log)
        self.start([("ctl", 0, 0, False), ("p1", 0, 0.5, False)])       # the next run: a part that dies is a failure again
        self.assertEqual(self.proc.wait(10), 1)

    def test_a_parts_console_log_stays_bounded_while_it_runs(self):
        log = os.path.join(self.d, "console-p1.log")
        with open(log, "wb") as f:
            f.write(b"run before\n")                                     # the run before's tail goes to .1 at start
        self.start([("ctl", 0, 0, False), ("p1", 0, 0, False)], logs={"p1": log}, log_every_s=0.05, log_max=1000)
        self.wait_for("up", "p1")
        with open(log + ".1", "rb") as f:
            self.assertEqual(f.read(), b"run before\n")
        self.assertEqual(os.path.getsize(log), 0)
        with open(log, "ab") as f:                                       # a chatty part: QEMU appends (logappend=on)
            for i in range(50):
                f.write(b"%04d" % i + b"x" * 96)
        end = time.time() + 5
        while os.path.getsize(log) and time.time() < end:
            time.sleep(0.02)
        self.assertEqual(os.path.getsize(log), 0)
        with open(log + ".1", "rb") as f:
            kept = f.read()
        self.assertEqual((len(kept), kept[:4], kept[-4:]), (1000, b"0040", b"xxxx"))   # its last 1000 bytes
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.proc.wait(10), 0)

    def test_cut_log(self):
        log = os.path.join(self.d, "c.log")
        self.assertFalse(mr.cut_log(log, 10))                            # no log yet: nothing to do
        with open(log, "wb") as f:
            f.write(b"0123456789")
        self.assertFalse(mr.cut_log(log, 10))
        with open(log, "ab") as f:
            f.write(b"ab")
        self.assertTrue(mr.cut_log(log, 10))
        with open(log + ".1", "rb") as f:
            self.assertEqual(f.read(), b"23456789ab")
        self.assertEqual(os.path.getsize(log), 0)
        os.remove(log)
        os.symlink(log + ".1", log)                                      # never followed
        self.assertFalse(mr.cut_log(log, 1, fresh=True))

    def test_a_stop_while_starting_leaves_nothing(self):
        self.start([("ctl", 0, 0, False), ("p1", 999, 0, False)])
        self.wait_for("start", "p1")
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.proc.wait(10), 0)
        self.assertEqual(self.alive(), [])


@unittest.skipUnless(shutil.which("qemu-system-x86_64"), "no QEMU on this machine")
class RealQemuWiring(unittest.TestCase):
    """The generated netdev lines on a real QEMU: the hub in the control part carries frames between the parts' ends, and
    a part's tunnel line is taken as it is. No guest is needed: the hub forwards in QEMU itself."""

    def free_udp(self, ip, n):
        socks, out = [], []
        for _ in range(n):
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind((ip, 0))
            socks.append(s); out.append(s.getsockname()[1])
        for s in socks:
            s.close()
        return out

    def test_hub_and_tunnel_lines_carry_frames(self):
        ip = f"127.{random.randint(192, 250)}.{random.randint(1, 250)}.{random.randint(1, 250)}"
        h1, h2, p1, p2 = self.free_udp(ip, 4)
        part = {"nics": [{"nic": 0, "mac": "50:01:00:03:10:00", "hub": "sf"}],
                "hubs": [{"link": "sf", "local": [ip, h1], "remote": [ip, p1]}, {"link": "sf", "local": [ip, h2], "remote": [ip, p2]}]}
        base = ["qemu-system-x86_64", "-machine", "q35", "-accel", "tcg", "-nodefaults", "-display", "none", "-m", "64",
                "-netdev", "tap,id=nt200,ifname=ntx,script=no,downscript=no", "-device", "e1000,netdev=nt200,mac=50:01:00:03:10:00"]
        argv = mr.wire(base, part)
        a, b = (socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in range(2))
        a.bind((ip, p1)); b.bind((ip, p2))
        a.settimeout(5); b.settimeout(5)
        q = subprocess.Popen(argv, stderr=subprocess.PIPE, text=True)
        try:
            frame = bytes.fromhex("ffffffffffff500100031001") + b"\x88\xb5" + bytes(range(46))
            got = None
            for _ in range(50):                                   # until QEMU listens
                a.sendto(frame, (ip, h1))
                try:
                    b.settimeout(0.1)
                    got = b.recv(2048)
                    break
                except socket.timeout:
                    if q.poll() is not None:
                        break
            self.assertEqual(got, frame, q.stderr.read() if q.poll() is not None else "")
            b.settimeout(5)
            b.sendto(frame[::-1], (ip, h2))
            self.assertEqual(a.recv(2048), frame[::-1])
        finally:
            q.terminate(); q.wait(10); q.stderr.close()
            a.close(); b.close()
        tunnel = {"nics": [{"nic": 0, "mac": "50:01:00:03:11:00", "udp": {"local": [ip, h1], "remote": [ip, p1]}}]}
        q = subprocess.Popen(mr.wire(base, tunnel), stderr=subprocess.PIPE, text=True)
        try:
            time.sleep(1.0)
            self.assertIsNone(q.poll(), q.stderr.read() if q.poll() is not None else "")
        finally:
            q.terminate(); q.wait(10); q.stderr.close()


if __name__ == "__main__":
    unittest.main()

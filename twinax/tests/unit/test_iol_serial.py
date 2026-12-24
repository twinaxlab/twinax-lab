"""IOL serial links on twinax's builder (EVE removal, lane L5): the master's description of a link (clusterspec.serial_links),
what the agent puts in front of the runner for it (launcher.serial_front, iolfds.py), and two stand-in devices that
exchange frames over one, through the shipped native runner and through the Python one."""
import os, signal, socket, subprocess, sys, tempfile, types, unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
from test_cluster_desired import LAB, ADDR, node, live        # first: it imports cluster with a fake core
from test_iol_native import FAKE
import clusterspec, iolfds, launcher

AGENT = os.path.join(HERE, "..", "..", "agent")
NATIVE = os.path.join(AGENT, "bin", os.uname().machine, "twinax-iol")
FILES = lambda kind, image: {("iol", "bin"): [("L2.bin", 100), ("iourc", 35)], ("iol", "lib"): []}.get((kind, image), [])


def iol(nid, name, peer=None, **kw):
    """An IOL node with one Ethernet group and one serial group; s1/0 (interface 1) goes to `peer`'s s1/1 (interface 17)."""
    ifs = {0: {"name": "e0/0", "type": "ethernet", "network_id": 0}}
    if peer:
        ifs[1] = {"name": "s1/0", "type": "serial", "network_id": 0, "remote_id": peer, "remote_if": 17}
    return {**node(nid, name, "iol"), "image": "L2.bin", "ram": 256, "nvram": 256, "ethernet": 1, "serial": 1, "template": "iol",
            "interfaces": ifs, **kw}


class Spec(unittest.TestCase):
    VIEW = {"nodes": {3: iol(3, "R3", 4), 4: iol(4, "R4")}, "networks": {}}

    def build(self, nid=3, view=None, place=None, **kw):
        return clusterspec.build(LAB, view or self.VIEW, nid, 1, {}, 32899, place or {"3": "sat1", "4": "sat1"}, ADDR, FILES, **kw)

    def test_a_serial_link_is_two_loopback_ends_named_by_user_node_and_interface(self):
        s = self.build()
        self.assertEqual(s["iol"]["links"], [{"iface": 1, "local": ["127.64.1.3", 30001], "remote": ["127.64.1.4", 30017], "peer": 4, "peer_iface": 17}])
        self.assertEqual([p["iface"] for p in s["ports"]], [0, 16, 32, 48])           # its Ethernet ports only: a serial port has no tap
        self.assertNotIn("links", self.build(4)["iol"])                               # R4's own interface names no link in this view
        back = {"nodes": {**self.VIEW["nodes"], 4: iol(4, "R4", 3, interfaces={17: {"type": "serial", "remote_id": 3, "remote_if": 1}})}}
        self.assertEqual(self.build(4, back)["iol"]["links"][0]["local"], s["iol"]["links"][0]["remote"])     # each end's remote is the other's local
        self.assertEqual(self.build(4, back)["iol"]["links"][0]["remote"], s["iol"]["links"][0]["local"])

    def test_two_devices_on_one_machine_never_share_an_end(self):
        ends = {tuple(clusterspec.serial_end(t, n, i)) for t in (0, 1, 255) for n in (1, 127, 255, 256, 1022) for i in (1, 17, 63)}
        self.assertEqual(len(ends), 3 * 5 * 3)
        self.assertTrue(all(ip.startswith("127.") and not ip.startswith("127.0.") and 30000 <= port < 30256 for ip, port in ends))

    def test_two_labs_of_one_user_with_the_same_numbers_get_their_own_ends_and_macs(self):
        # A2: who(nid) -> the device's kept console port; on its old number a device gets exactly what it had before
        old = self.build()
        ports = {("A", 3): 32899, ("A", 4): 32900, ("B", 3): 34816, ("B", 4): 34817}
        lab = lambda name: self.build_who(lambda n: ports[(name, int(n))])
        a, b = lab("A"), lab("B")
        self.assertEqual((a["iol"]["links"], [p["mac"] for p in a["ports"]]), (old["iol"]["links"], [p["mac"] for p in old["ports"]]))
        self.assertFalse({tuple(l["local"]) for l in a["iol"]["links"]} & {tuple(l["local"]) for l in b["iol"]["links"]})
        self.assertFalse({p["mac"] for p in a["ports"]} & {p["mac"] for p in b["ports"]})
        self.assertEqual(b["iol"]["links"][0]["remote"], clusterspec.serial_end(*clusterspec.pair_of(lambda n: 34817, 4), 17))

    def build_who(self, who, nid=3):
        return clusterspec.build(LAB, self.VIEW, nid, who, {}, who(nid), {"3": "sat1", "4": "sat1"}, ADDR, FILES)

    def test_refusals_say_why(self):
        cases = [({3: iol(3, "R3", 4, serial=0), 4: iol(4, "R4")}, {}, "does not have"),
                 ({3: iol(3, "R3", 9)}, {}, "not in this lab"),
                 ({3: iol(3, "R3", 4), 4: node(4, "S")}, {}, "not an IOL device"),
                 (self.VIEW["nodes"], {"place": {"3": "sat1", "4": "sat2"}, "running": {4}}, "runs on another machine")]
        for nodes, kw, why in cases:
            with self.assertRaises(clusterspec.SpecError) as e:
                self.build(3, {"nodes": nodes, "networks": {}}, **kw)
            self.assertIn(why, str(e.exception))
        # the other end placed elsewhere but not running: nothing to refuse yet (its own start is judged when it comes)
        self.assertTrue(self.build(place={"3": "sat1", "4": "sat2"}, running=set())["iol"]["links"])

    def test_the_view_gets_each_serial_links_other_end_from_the_lab_file(self):
        tree = ET.ElementTree(ET.fromstring(
            '<lab><topology><nodes><node id="3" type="iol"><interface id="1" type="serial" remote_id="4" remote_if="17"/>'
            '<interface id="0" type="ethernet" network_id="1"/></node><node id="4" type="iol"><interface id="17" type="serial" remote_id="3" remote_if="1"/>'
            '<interface id="33" type="serial" remote_id="0" remote_if="0"/></node></nodes></topology></lab>'))
        # L2f: live.serial_view is gone; unl.view (L2e) carries the ends, and _remote_spec reads it as it is
        self.assertFalse(hasattr(live, "serial_view"))
        got = live.unl.view(tree)
        self.assertEqual(got["nodes"][3]["interfaces"], {0: {"name": None, "type": "ethernet", "network_id": 1},
                                                         1: {"name": None, "type": "serial", "network_id": 0, "remote_id": 4, "remote_if": 17}})
        self.assertEqual(got["nodes"][4]["interfaces"], {17: {"name": None, "type": "serial", "network_id": 0, "remote_id": 3, "remote_if": 1},
                                                         33: {"name": None, "type": "serial", "network_id": 0, "remote_id": 0, "remote_if": 0}})
        got["nodes"][3].update(type="iol", ethernet="1", serial="1")
        got["nodes"][4].update(type="iol", ethernet="1", serial="2")
        self.assertEqual([(s["iface"], s["peer"], s["peer_iface"]) for s in clusterspec.serial_links(got, 3, 0, {})], [(1, 4, 17)])
        self.assertEqual([(s["iface"], s["peer"], s["peer_iface"]) for s in clusterspec.serial_links(got, 4, 0, {})], [(17, 3, 1)])   # 33 is free

    def test_a_device_with_a_serial_link_goes_only_to_an_agent_that_carries_it(self):
        pool = [{"id": "sat1", "name": "old", "caps": {"iol": True}}, {"id": "sat2", "name": "new", "caps": {"iol": True, "iol_serial": True}}]
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(pool_members=lambda: pool))
        live.serial_check({"name": "R3"}, "sat2", cl)
        with self.assertRaises(clusterspec.SpecError) as e:
            live.serial_check({"name": "R3"}, "sat1", cl)
        self.assertIn("R3 has a serial link and the agent on old cannot carry it", str(e.exception))


class NewerAgentOnly(unittest.TestCase):
    """Integration review 12-06, items 6 and 7: a device of several VMs, or a Dynamips router, sent to an agent that does
    not run it (it started the control VM alone, or refused the type) is refused at the spec with a sentence."""
    def test_multivm_and_dynamips_go_only_to_an_agent_that_says_it_runs_them(self):
        pool = [{"id": "old", "name": "old", "caps": {"kvm": True, "dynamips": True}},
                {"id": "new", "name": "new", "caps": {"kvm": True, "dynamips_run": True, "multivm": True}}]
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(pool_members=lambda: pool))
        vmx = {"name": "vMX1", "type": "qemu", "multivm": {"parts": [{"name": "vfp"}]}}
        c7200 = {"name": "R7", "type": "dynamips"}
        for spec, says in ((vmx, "vMX1 is made of several VMs and the agent on old cannot run it"),
                           (c7200, "R7 is a Dynamips router and the agent on old cannot run it")):
            live.agent_check(spec, "new", cl)
            with self.assertRaises(clusterspec.SpecError) as e:
                live.agent_check(spec, "old", cl)
            self.assertIn(says, str(e.exception))
        live.agent_check({"name": "PC", "type": "qemu"}, "old", cl)          # a plain device: no new cap needed

    def test_a_container_with_its_own_init_goes_only_to_an_agent_that_says_ctr_init(self):
        """cEOS (12-11): an older agent would start it with a read-only cgroup tree and its systemd would fail inside,
        unsaid. The start, the planner and a Move's offer say the same (autoplace.lacks is the one rule)."""
        import autoplace, mover
        pool = [{"id": "old", "name": "old", "caps": {"container": "crun"}},
                {"id": "new", "name": "new", "caps": {"container": "crun", "ctr_init": 1}}]
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(pool_members=lambda: pool))
        spec = {"name": "r2", "type": "docker", "ctr": {"cmd": ["/sbin/init"], "init": True}}
        live.agent_check(spec, "new", cl)
        with self.assertRaises(clusterspec.SpecError) as e:
            live.agent_check(spec, "old", cl)
        self.assertIn("r2 is a container that runs its own init (like cEOS) and the agent on old cannot run it: that needs an "
                      "up-to-date agent and cgroup v2 mounted with nsdelegate there, or place the device on another machine", str(e.exception))
        self.assertEqual((mover.cannot_run(spec, pool[0]["caps"]), mover.cannot_run(spec, pool[1]["caps"])), ("ctr_init", ""))
        # both causes said (review 2, item 5): on cgroup v1 or without nsdelegate an agent update alone does not help
        self.assertEqual(autoplace._why_not(pool[0], mover._dev_of(spec)),
                         "which cannot run a container with its own init (like cEOS): that needs an up-to-date agent and "
                         "cgroup v2 mounted with nsdelegate there, or pick another machine")
        plain = {"name": "c1", "type": "docker", "ctr": {"cmd": ["/bin/sh"]}}
        live.agent_check(plain, "old", cl)                                    # a plain container: as before
        self.assertEqual(mover.cannot_run(plain, pool[0]["caps"]), "")


class SpecForTheOffer(unittest.TestCase):
    """Full review 12-06, C7/C11: the Move popup and a move built the running device's spec with its own machine's checks
    (an agent older than a newer check: no targets, a move answered 500); a bundle without its parts started its control
    VM alone."""
    def build(self, spec, node, checks=True, tpl=None):
        import devtypes
        view = {"nodes": {1: node}, "networks": {}}
        called = []
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(placement=types.SimpleNamespace(lab=lambda lab_id: {"1": "old"}),
                                                             addr_of=lambda m: "", cpu_mask_of=lambda m: None))
        with patch.object(live, "dyn_view", lambda lab, v: v), patch.object(live.unl, "view", lambda tree: view), \
                patch.object(live, "run_options", lambda *a, **k: {"options": {}} if tpl is None else tpl), patch.object(live, "_cpu_vendor_of", lambda cl, m: ""), \
                patch.object(devtypes, "resolve", lambda *a, **k: dict(spec)), patch.object(live, "day0_delivery", lambda *a, **k: None), \
                patch.object(live, "remote_running", lambda lab, **k: set()), \
                patch.object(live, "_also", lambda cl, lab_id: {}), patch.dict(sys.modules, {"enginetypes": types.SimpleNamespace(STORE=None),
                "conrecm": types.SimpleNamespace(lab_records=lambda lab_id: False)}), \
                patch.object(live.core, "device_port", lambda lab, n, t: 32769, create=True), \
                patch.object(live, "screen_check", lambda *a: called.append("screen")), \
                patch.object(live, "agent_check", lambda *a: called.append("agent")), \
                patch.object(live.l6f_ovs, "check", lambda *a: called.append("ovs")):
            out = live._remote_spec(types.SimpleNamespace(tree=None), "L", 1, 0, None, cl, checks=checks)
        return out, called

    def test_the_offers_spec_skips_its_machines_checks_and_a_bundle_needs_its_parts(self):
        node = {"id": 1, "name": "vMX1", "type": "qemu", "template": "vmx"}
        self.assertEqual(self.build({"type": "qemu", "qemu": {"arch": "x86_64"}}, node)[1], ["screen", "agent", "ovs"])
        self.assertEqual(self.build({"type": "qemu", "qemu": {"arch": "x86_64"}}, node, checks=False)[1], [])
        import l6d_multivm
        bundle = next(iter(l6d_multivm.BUNDLES))
        with self.assertRaises(clusterspec.SpecError) as e:
            self.build({"type": "qemu", "qemu": {"arch": "x86_64"}}, {**node, "template": bundle}, checks=False)
        self.assertIn("would start its control VM alone", str(e.exception))
        self.build({"type": "qemu", "qemu": {"arch": "x86_64"}, "multivm": {"parts": []}}, {**node, "template": bundle})

    def test_a_family_without_a_definition_is_refused_with_why(self):
        """Audit 12-13, D1-13: it started with no options and no KVM, crawled or never booted, and nothing said why."""
        node = {"id": 1, "name": "R9", "type": "qemu", "template": "nosuchfamily"}
        with self.assertRaises(clusterspec.SpecError) as e:
            self.build({"type": "qemu", "qemu": {"arch": "x86_64"}}, node, tpl={})
        self.assertIn("nosuchfamily, which twinax lab has no definition of here", str(e.exception))
        self.build({"type": "iol", "iol": {}}, {**node, "type": "iol"}, tpl={})          # not a QEMU device: its builder needs none


class Icons(unittest.TestCase):
    """Second review 12-06, item 2: the symbol list read EVE's icon folder only; install.sh now puts twinax's symbols in
    its own www/images/icons, and a machine without EVE answered the list with an error (Change symbol offered nothing)."""
    def test_the_symbols_come_from_where_install_sh_puts_them_with_no_eve_folder(self):
        import webfront
        t = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, t, True)
        ours, eve = os.path.join(t, "www", "images"), os.path.join(t, "unetlab", "images")
        os.makedirs(os.path.join(ours, "icons"))
        for f in ("twinax-carbon-router.svg", "twinax-affinity-square-blue-router.svg", "gns3-affinity-square-blue-router.svg", "Router.png"):
            open(os.path.join(ours, "icons", f), "w").close()
        os.makedirs(os.path.join(t, "data", "icons"))
        open(os.path.join(t, "data", "icons", "mine.png"), "w").close()
        cfg = webfront.Config(images=(ours, eve))
        with patch.object(webfront, "Config", lambda: cfg), patch.object(live.core, "DATA", os.path.join(t, "data"), create=True):
            got = live.r_icons(None)
        self.assertEqual(got, ["gns3-affinity-square-blue-router.svg", "twinax-affinity-square-blue-router.svg", "twinax-carbon-router.svg", "uploaded/mine.png"])
        with open(os.path.join(HERE, "..", "..", "install.sh")) as f:          # the folder the list reads is the one install.sh fills
            self.assertIn("I=${ICONS:-$O/www/images/icons}", f.read())
        self.assertEqual(webfront.Config().images[0], "/opt/twinax/www/images")


class Front(unittest.TestCase):
    E = {"lab": LAB, "node": 3, "name": "R3", "type": "iol", "ram": 256, "ports": [],
         "iol": {"app_id": 3, "nvram": 256, "ethernet": 1, "serial": 1}}

    def test_a_device_without_serial_links_starts_exactly_as_before(self):
        cmd = launcher.iol_command(self.E, "/img/L2.bin", "/x/twinax-iol")
        self.assertEqual(cmd[:6], ["/x/twinax-iol", "run", "--id", "3", "--bridge", "1023"])

    def test_each_link_is_opened_in_front_of_the_runner(self):
        e = {**self.E, "iol": {**self.E["iol"], "links": [{"iface": 1, "local": ["127.64.1.3", 30001], "remote": ["127.64.1.4", 30017]},
                                                          {"iface": 17, "local": ["127.64.1.3", 30017], "remote": ["127.64.1.5", 30001]}]}}
        cmd = launcher.iol_command(e, "/img/L2.bin", "/x/twinax-iol", wake="/w")
        self.assertEqual(cmd[:7], [sys.executable, launcher.SERIAL_FRONT, "--udp", "1/0=127.64.1.3:30001:127.64.1.4:30017",
                                   "--udp", "1/1=127.64.1.3:30017:127.64.1.5:30001", "--"])
        self.assertEqual(cmd[7:9], ["/x/twinax-iol", "run"])
        self.assertTrue(os.path.isfile(launcher.SERIAL_FRONT))

    def test_a_link_that_is_not_this_machines_own_is_refused(self):
        for bad in ({"iface": 1, "local": ["10.0.0.1", 30001], "remote": ["127.64.1.4", 30017]},
                    {"iface": 1, "local": ["127.64.1.3", 0], "remote": ["127.64.1.4", 30017]},
                    {"iface": 1, "local": ["127.64.1.3; rm -rf /", 30001], "remote": ["127.64.1.4", 30017]}, {"iface": 1}):
            with self.assertRaises(launcher.LaunchError):
                launcher.iol_command({**self.E, "iol": {**self.E["iol"], "links": [bad]}}, "/img/L2.bin", "/x/twinax-iol")

    def test_the_agent_says_it_carries_serial_links_only_where_it_runs_iol(self):
        import caps
        with patch.object(caps, "_iol", lambda *a, **k: True):
            self.assertTrue(caps._iol_serial())
            self.assertFalse(caps._iol_serial(here=tempfile.mkdtemp()))        # no iolfds.py beside it
        with patch.object(caps, "_iol", lambda *a, **k: False):
            self.assertFalse(caps._iol_serial())

    def test_the_helper_adds_one_port_per_link_to_the_runners_own_options(self):
        self.assertEqual(iolfds.parse("1/3=127.64.1.3:30049:127.64.1.4:30001"), ("1/3", ("127.64.1.3", 30049), ("127.64.1.4", 30001)))
        for bad in ("16/0=127.0.0.1:1:127.0.0.1:2", "1/0=127.0.0.1:1", "x=127.0.0.1:1:127.0.0.1:2"):
            with self.assertRaises(ValueError):
                iolfds.parse(bad)
        got = iolfds.runner_argv(["twinax-iol", "run", "--id", "3", "--port", "0/0=tap", "--", "img", "-e", "1"], [("1/0", 5), ("1/1", 6)])
        self.assertEqual(got, ["twinax-iol", "run", "--id", "3", "--port", "0/0=tap", "--port", "1/0=fd:5", "--port", "1/1=fd:6", "--", "img", "-e", "1"])
        with self.assertRaises(ValueError):
            iolfds.runner_argv(["twinax-iol", "run"], [])


def own_octet(test):
    """A number (the `user` part of a serial link's loopback addresses) no other run of this suite on this machine uses
    now: held by a socket of this test until it ends, so two suites at once never meet on one address."""
    for n in sorted(range(1, 255), key=lambda n: (n * 7919 + os.getpid()) % 251):
        guard = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            guard.bind((f"127.64.{n}.254", 29999))
        except OSError:
            guard.close()
            continue
        test.addCleanup(guard.close)
        return n
    raise unittest.SkipTest("no free loopback address for this test")


class TwoDevices:
    """Two stand-in IOL devices (test_iol_native.FAKE) joined by one serial link, each under its own runner."""
    LIMIT_S = 60

    def setUp(self):
        def late(sig, frame):
            raise TimeoutError(f"{self.id()} did not end within {self.LIMIT_S} s")
        old = signal.signal(signal.SIGALRM, late)
        signal.alarm(self.LIMIT_S)
        self.addCleanup(lambda: (signal.alarm(0), signal.signal(signal.SIGALRM, old)))
        self.user = own_octet(self)                                            # this run's own loopback addresses
        self.procs = []

    def device(self, nid, iface, peer, peer_iface):
        tmp = tempfile.mkdtemp()
        netio = os.path.join(tmp, "netio")
        (lip, lport), (rip, rport) = clusterspec.serial_end(self.user, nid, iface), clusterspec.serial_end(self.user, peer, peer_iface)
        e = {"lab": LAB, "node": nid, "name": f"R{nid}", "type": "iol", "ram": 256, "ports": [],
             "iol": {"app_id": nid, "links": [{"iface": iface, "local": [lip, lport], "remote": [rip, rport]}]}}
        front = launcher.serial_front(e["iol"]["links"])
        cmd = front + self.RUN + ["run", "--id", str(nid), "--bridge", "1023", "--netio", netio, "--", sys.executable, "-c", FAKE, netio, str(nid)]
        p = subprocess.Popen(cmd, cwd=tmp, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.procs.append(p)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(), p.stdin.close(), p.stdout.close()))
        self.assertEqual(p.stdout.readline(), b"ready\r\n")
        return p, tmp

    @staticmethod
    def say(p, line):
        p.stdin.write(line.encode() + b"\n"); p.stdin.flush()

    def test_a_frame_sent_on_one_devices_serial_port_arrives_on_the_others(self):
        a, ta = self.device(3, 1, 4, 17)                                       # R3 s1/0 <-> R4 s1/1
        b, _ = self.device(4, 17, 3, 1)
        with open(os.path.join(ta, "NETMAP")) as f:
            self.assertEqual(f.read(), "3:1/0 1023:1/0\n")                     # the runner is the port's other end
        hdlc = bytes.fromhex("0f000800") + bytes(range(40))                    # not an Ethernet frame: carried as it is
        self.say(a, f"send 1 {hdlc.hex()}")
        self.assertEqual(b.stdout.readline().decode().split(), ["frame", "4", "1023", "17", "17", "0100", hdlc.hex()])
        self.say(b, f"send 17 {hdlc[::-1].hex()}")
        self.assertEqual(a.stdout.readline().decode().split(), ["frame", "3", "1023", "1", "1", "0100", hdlc[::-1].hex()])
        for i in range(100):                                                   # many, both ways, in order
            self.say(a, f"send 1 {i:04x}{'ab' * 30}")
        self.assertEqual([int(b.stdout.readline().decode().split()[6][:4], 16) for _ in range(100)], list(range(100)))

    def test_either_end_may_start_stop_and_start_again(self):
        a, _ = self.device(3, 1, 4, 17)
        self.say(a, "send 1 aa01")                                             # the other end is not up: lost, as on a dead line
        self.say(a, "send 1 aa02")
        b, _ = self.device(4, 17, 3, 1)
        self.say(a, "send 1 aa03")
        self.assertEqual(b.stdout.readline().decode().split()[6], "aa03")      # and the runner of the first end lived through it
        self.say(b, "exit 0")
        b.wait(5)
        self.say(a, "send 1 aa04")
        b2, _ = self.device(4, 17, 3, 1)                                       # the same end again, on the same address
        self.say(a, "send 1 aa05")
        self.assertEqual(b2.stdout.readline().decode().split()[6], "aa05")
        self.say(b2, "send 17 bb01")
        self.assertEqual(a.stdout.readline().decode().split()[6], "bb01")
        self.assertIsNone(a.poll())


@unittest.skipUnless(os.access(NATIVE, os.X_OK), "no shipped twinax-iol for this processor")
class TwoDevicesNative(TwoDevices, unittest.TestCase):
    RUN = [NATIVE]


class TwoDevicesPython(TwoDevices, unittest.TestCase):
    RUN = [sys.executable, os.path.join(AGENT, "iolrun.py")]


class Helper(unittest.TestCase):
    def test_a_link_whose_address_is_taken_ends_the_start_with_its_reason(self):
        n = own_octet(self)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind((f"127.64.{n}.250", 0))
        self.addCleanup(s.close)
        port = s.getsockname()[1]
        r = subprocess.run([sys.executable, os.path.join(AGENT, "iolfds.py"), "--udp", f"1/0=127.64.{n}.250:{port}:127.64.{n}.251:30001",
                            "--", "true", "run", "--", "x"], capture_output=True, text=True, timeout=20)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("cannot be opened", r.stderr)

    def test_the_runner_is_what_runs_with_the_link_handed_down(self):
        n = own_octet(self)
        r = subprocess.run([sys.executable, os.path.join(AGENT, "iolfds.py"), "--udp", f"1/0=127.64.{n}.252:30001:127.64.{n}.253:30001",
                            "--", sys.executable, "-c",
                            "import os, socket, sys; a = sys.argv; fd = int(a[a.index('--port') + 1].split('fd:')[1]);"
                            "s = socket.socket(fileno=fd); print(a[1:], s.getsockname(), s.getpeername(), s.type == socket.SOCK_DGRAM)",
                            "run", "--id", "3", "--", "img"], capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"('127.64.{n}.252', 30001) ('127.64.{n}.253', 30001) True", r.stdout)
        self.assertRegex(r.stdout, r"\['run', '--id', '3', '--port', '1/0=fd:\d+', '--', 'img'\]")


if __name__ == "__main__":
    unittest.main()

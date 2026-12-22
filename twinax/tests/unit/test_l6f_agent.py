"""Brief L6f, the agent's side: the built-in Ethernet switch and hub (agent/l6f_swnet.py: commands with a fake host, then
real ones in a user and network namespace of this test's own: frames really cross VLANs, trunks and the hub), the FR
switch's process (agent/l6f_swrun.py, real UDP cables on loopback and its console), and Open vSwitch networks
(agent/l6f_ovsnet.py, a fake host). Nothing here needs root; the namespace tests skip where unprivileged user namespaces
are turned off."""
import json, os, shutil, socket, subprocess, sys, tempfile, textwrap, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = os.path.join(HERE, "..", "..", "agent")
sys.path.insert(0, AGENT)
import l6f_fratm as fr
import l6f_ovsnet, l6f_swnet, l6f_swrun
import launcher, net as netmod

LAB = "abcdef01-2345-6789-abcd-ef0123456789"



def held_port(test, addr="127.0.0.1"):
    """A TCP port the system gives, held (bound, never listening, SO_REUSEADDR) until the test ends (as test_dynrun's):
    a program binds it beside the hold, a connection to it is refused, and no other run can take it in between."""
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((addr, 0))
    test.addCleanup(s.close)
    return s.getsockname()[1]


class Fake:
    def __init__(self, fail=()):
        self.calls, self.fail = [], fail

    def __call__(self, cmd, *a):
        self.calls.append(list(cmd))
        if any(all(w in cmd for w in f) for f in self.fail):
            return 1, "no"
        if cmd[:2] == ["bridge", "-n"] and "show" in cmd:
            return 0, json.dumps([{"ifname": "eth0", "vlans": [{"vlan": 1, "flags": ["PVID", "Egress Untagged"]}]}])
        return 0, ""


def entry(kind="ethswitch", ports=None, **sw):
    return {"lab": LAB, "node": 7, "type": kind, "name": "SW1", "ethernet": 2, "sw": {"kind": kind, "ports": 2, **sw},
            "ports": ports if ports is not None else [{"iface": 0, "vlan": {"mode": "access", "vlan": 10}},
                                                      {"iface": 1, "vlan": {"mode": "trunk", "allowed": [[1, 4094]], "native": 1}}]}


class SwitchCommands(unittest.TestCase):
    def test_prepare_makes_a_fresh_namespace_with_its_bridge_and_the_runner_file(self):
        with tempfile.TemporaryDirectory() as wd:
            run = Fake()
            self.assertIsNone(l6f_swnet.prepare(entry(qinq=True), wd, run))
            ns = "twinax-abcdef01-7"
            self.assertIn(["ip", "netns", "add", ns], run.calls)
            add = next(c for c in run.calls if "type" in c and "bridge" in c)
            self.assertEqual(add[:3], ["ip", "-n", ns])
            self.assertIn("802.1ad", add)
            self.assertEqual(add[add.index("vlan_filtering") + 1], "1")
            with open(os.path.join(wd, l6f_swnet.CONF)) as f:
                self.assertEqual(json.load(f)["ns"], ns)
            hub = Fake()
            l6f_swnet.prepare(entry("ethhub"), wd, hub)
            add = next(c for c in hub.calls if "type" in c and "bridge" in c)
            self.assertEqual(add[add.index("ageing_time") + 1], "0")      # ageing 0 and learning off per port (B12, review item 17)
            fail = Fake(fail=[("type", "bridge")])
            self.assertIn("could not be made", l6f_swnet.prepare(entry(), wd, fail))
            self.assertEqual(fail.calls[-1], ["ip", "netns", "del", ns])           # never a half-made switch left behind
            fr_ = Fake()
            self.assertIsNone(l6f_swnet.prepare({**entry("frswitch", []), "sw": {"kind": "frswitch", "ports": 4, "map": [[0, 102, 1, 201]], "links": []}}, wd, fr_))
            self.assertEqual(fr_.calls, [])                                       # FR/ATM: no namespace, only the file

    def test_vlans_wanted_and_the_difference_only(self):
        self.assertEqual(l6f_swnet.want_vlans({"mode": "access", "vlan": 10}), [(10, 10, True)])
        self.assertEqual(l6f_swnet.want_vlans({"mode": "trunk", "allowed": [[1, 4094]], "native": 5}), [(1, 4, False), (5, 5, True), (6, 4094, False)])
        self.assertEqual(l6f_swnet.want_vlans({"mode": "trunk", "allowed": [[10, 20]], "native": 1}), [(1, 1, True), (10, 20, False)])
        have = [(1, 1, True, False)]
        self.assertEqual(l6f_swnet.vlan_cmds("eth0", have, [(1, 1, True)]), [])
        self.assertEqual(l6f_swnet.vlan_cmds("eth0", have, [(10, 10, True)]), ["vlan del dev eth0 vid 1", "vlan add dev eth0 vid 10 pvid untagged"])
        self.assertEqual(l6f_swnet.read_vlans('{"eth0": [{"vlan": 1, "flags": ["PVID", "Egress Untagged"]}, {"vlan": 5, "vlanEnd": 9}]}'),
                         {"eth0": [(1, 1, True, False), (5, 9, False, False)]})                       # the older JSON shape too
        self.assertEqual(l6f_swnet.read_vlans("not json"), {})

    def test_configure_sets_the_trunk_tag_and_a_hub_learns_nothing(self):
        """B11 and B12: a dot1q-tunnel added while the switch runs changes its trunks' tag; a hub's ports learn nothing."""
        run = Fake(fail=[("-batch",)])                                         # each line on its own: seen one by one
        l6f_swnet.configure({**entry(), "sw": {"kind": "ethswitch", "ports": 2, "qinq": True}}, run)
        self.assertIn(["ip", "-n", "twinax-abcdef01-7", "link", "set", "dev", "br0", "type", "bridge", "vlan_protocol", "802.1ad"], run.calls)
        hub = Fake(fail=[("-batch",)])
        l6f_swnet.configure({**entry("ethhub"), "ports": [{"iface": 0}, {"iface": 1}]}, hub)
        for i in (0, 1):
            self.assertIn(["ip", "-n", "twinax-abcdef01-7", "link", "set", "dev", f"eth{i}", "type", "bridge_slave", "learning", "off", "flood", "on"], hub.calls)

    def test_a_running_fr_switch_is_told_its_new_map(self):
        """B11: the launcher's signature lacked the switch's settings, and nothing told a running FR/ATM switch."""
        L = launcher.Launcher(tempfile.mkdtemp(), None, run=Fake(), threaded=False)
        self.addCleanup(shutil.rmtree, L.root)
        e = {**entry("frswitch", []), "sw": {"kind": "frswitch", "ports": 2, "map": [[0, 102, 1, 201]], "links": []}}
        k = (LAB, 7)
        os.makedirs(L.workdir(*k))
        L.net.wire = lambda e, mtu: []
        told = []
        with patch.object(l6f_swnet, "tell", lambda e, wd: told.append(e["sw"]["map"]) or "wait"):
            L._wire(k, e)
            e2 = {**e, "sw": {**e["sw"], "map": [[0, 103, 1, 301]]}}
            L._wire(k, e2)
        self.assertEqual(told, [[[0, 102, 1, 201]], [[0, 103, 1, 301]]])      # told until it runs by the file (l6f_swnet.tell)
        with open(os.path.join(L.workdir(*k), l6f_swnet.CONF)) as f:
            self.assertEqual(json.load(f)["map"], [[0, 103, 1, 301]])

    def test_configure_batches_and_falls_back_line_by_line(self):
        run = Fake(fail=[("-batch",)])
        errors = l6f_swnet.configure(entry(), run)
        self.assertEqual(errors, [])
        self.assertIn(["ip", "-n", "twinax-abcdef01-7", "link", "set", "dev", "eth0", "master", "br0", "up"], run.calls)
        self.assertIn(["bridge", "-n", "twinax-abcdef01-7", "vlan", "add", "dev", "eth0", "vid", "10", "pvid", "untagged"], run.calls)
        self.assertEqual(l6f_swnet.configure({**entry(), "type": "docker"}, run), [])
        self.assertEqual(l6f_swnet.stop_post(entry()), "-/usr/bin/env ip netns delete twinax-abcdef01-7")


@unittest.skipUnless(shutil.which("unshare") and shutil.which("ip") and shutil.which("bridge") and shutil.which("ping")
                     and subprocess.run(["unshare", "-rmn", "true"], capture_output=True).returncode == 0, "no unprivileged user namespaces here")
class SwitchForReal(unittest.TestCase):
    """The switch built by l6f_swnet with the real iproute2, in a namespace of this test, and pinged through."""

    SCRIPT = textwrap.dedent("""
        import json, os, subprocess, sys
        sys.path.insert(0, sys.argv[1])
        import l6f_swnet
        def run(cmd, *a):
            p = subprocess.run(cmd, capture_output=True, text=True)
            return p.returncode, p.stdout + p.stderr
        os.makedirs("/run/netns", exist_ok=True)
        kind, ports = sys.argv[2], json.loads(sys.argv[3])
        e = {"lab": "abcdef01-0000", "node": 9, "type": kind, "name": "S", "sw": {"kind": kind, "ports": len(ports)},
             "ports": [{"iface": i, "vlan": v} for i, v in enumerate(ports)]}
        assert l6f_swnet.prepare(e, sys.argv[4], run) is None
        ns = l6f_swnet.ns_of(e)
        # one host per port: the end the lab's device would hold; a trunk's host speaks VLAN 10 tagged
        for i, v in enumerate(ports):
            h = f"h{i}"
            run(["ip", "netns", "add", h])
            run(["ip", "-n", h, "link", "add", "p", "type", "veth", "peer", "name", f"eth{i}", "netns", ns])
            run(["ip", "-n", ns, "link", "set", "dev", f"eth{i}", "up"])   # up before configure, as net.ensure_veth leaves it (review, item 17)
            run(["ip", "-n", h, "link", "set", "p", "up"])
            dev = "p"
            if v.get("mode") == "trunk":
                run(["ip", "-n", h, "link", "add", "link", "p", "name", "p.10", "type", "vlan", "id", "10"])
                run(["ip", "-n", h, "link", "set", "p.10", "up"]); dev = "p.10"
            run(["ip", "-n", h, "addr", "add", f"10.10.0.{i + 1}/24", "dev", dev])
        assert l6f_swnet.configure(e, run) == []
        assert l6f_swnet.configure(e, run) == []          # again: nothing to change
        out = {}                                           # a reply to any of 3 pings: a loaded machine may drop the first
        for i in range(1, len(ports)):
            out[i] = subprocess.run(["ip", "netns", "exec", "h0", "ping", "-c3", "-i0.2", "-W2", f"10.10.0.{i + 1}"], capture_output=True).returncode == 0
        if len(ports) > 2:                                 # the third port's count while h0 and h1 talk (their MACs known by now)
            rx = lambda: int(subprocess.run(["ip", "netns", "exec", "h2", "cat", "/sys/class/net/p/statistics/rx_packets"],
                                            capture_output=True, text=True).stdout.strip() or 0)
            before = rx()
            subprocess.run(["ip", "netns", "exec", "h0", "ping", "-c5", "-i0.2", "-W2", "10.10.0.2"], capture_output=True)
            out["third"] = rx() - before
        print(json.dumps(out))
    """)

    def reach(self, kind, ports):
        with tempfile.TemporaryDirectory() as wd:
            p = subprocess.run(["unshare", "-rmn", "sh", "-c", 'mount -t tmpfs none /run && exec "$0" "$@"', sys.executable, "-c", self.SCRIPT,
                                AGENT, kind, json.dumps(ports), wd], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        return {(int(k) if k.isdigit() else k): v for k, v in json.loads(p.stdout.strip().splitlines()[-1]).items()}

    def test_access_vlans_are_kept_apart_and_a_trunk_carries_its_vlan(self):
        got = self.reach("ethswitch", [{"mode": "access", "vlan": 10}, {"mode": "access", "vlan": 10}, {"mode": "access", "vlan": 20},
                                       {"mode": "trunk", "allowed": [[10, 10], [30, 30]], "native": 1}])
        self.assertEqual({k: v for k, v in got.items() if k != "third"}, {1: True, 2: False, 3: True})
        self.assertLess(got["third"], 5)                                       # a switch: h0 to h1 never reaches port 2

    def test_hub_repeats_to_every_port(self):
        """B12: the hub test only pinged, which a learning switch passes too; the third port must see h0 and h1 talk."""
        got = self.reach("ethhub", [{}, {}, {}])
        self.assertEqual({k: v for k, v in got.items() if k != "third"}, {1: True, 2: True})
        self.assertGreaterEqual(got["third"], 10)                              # 5 requests and 5 replies, repeated to port 2


def free_udp(ip="127.0.0.1"):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((ip, 0))
    port = s.getsockname()[1]
    s.close()
    return port


class FrSwitchProcess(unittest.TestCase):
    """The runner as the unit starts it: two routers' serial cables on loopback, LMI and a PVC, and its console."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # the routers' ends are this test's own sockets, bound once (never found free and let go); the switch's ends are
        # found free (a held UDP port would share the switch's packets with the hold)
        self.a = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); self.a.bind(("127.0.0.1", 0))
        self.b = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); self.b.bind(("127.0.0.1", 0))
        ends = [("127.0.0.1", free_udp()), self.a.getsockname(), ("127.0.0.1", free_udp()), self.b.getsockname()]
        self.a.connect(ends[0]); self.a.settimeout(3)
        self.b.connect(ends[2]); self.b.settimeout(3)
        conf = {"kind": "frswitch", "name": "FR1", "ports": 2, "map": [[0, 102, 1, 201]], "ns": None,
                "links": [{"iface": 0, "local": list(ends[0]), "remote": list(ends[1])}, {"iface": 1, "local": list(ends[2]), "remote": list(ends[3])}]}
        path = os.path.join(self.tmp.name, "conf.json")
        with open(path, "w") as f:
            json.dump(conf, f)
        self.conf, self.path = conf, path
        self.port = held_port(self)                      # the switch's console binds beside the hold (SO_REUSEADDR)
        self.proc = subprocess.Popen([sys.executable, os.path.join(AGENT, "l6f_swrun.py"), path, "127.0.0.1", str(self.port)],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        end = time.monotonic() + 5
        while time.monotonic() < end:
            try:
                self.con = socket.create_connection(("127.0.0.1", self.port), timeout=3)
                break
            except OSError:
                time.sleep(0.02)
        else:
            self.fail("the switch's console never opened: " + self.proc.stderr.read().decode()[-500:])

    def tearDown(self):
        self.proc.terminate()
        self.proc.wait(5)
        for s in (self.a, self.b, self.con):
            s.close()
        self.proc.stdout.close(); self.proc.stderr.close()
        self.tmp.cleanup()

    def read_until(self, word):
        buf = b""
        end = time.monotonic() + 5
        while word.encode() not in buf and time.monotonic() < end:
            buf += self.con.recv(4096)
        return buf.decode(errors="replace")

    def test_lmi_pvc_and_console(self):
        self.assertIn("is ready", self.read_until("FR1> "))          # the readiness line the recorder looks for (devtypes)
        self.b.send(bytes([0x00, 0x01, 0x03, 0x08, 0x00, 0x75, 0x95, 0x01, 0x01, 0x01, 0x03, 0x02, 1, 0]))   # B: link check
        self.assertEqual(fr.lmi_kind(self.b.recv(100)), fr.LMI_ANSI)
        self.a.send(bytes([0xFC, 0xF1, 0x03, 0x09, 0x00, 0x75, 0x01, 0x01, 0x00, 0x03, 0x02, 1, 0]))         # A: Cisco full status
        ans = self.a.recv(100)
        self.assertEqual(fr.lmi_kind(ans), fr.LMI_CISCO)
        i = ans.index(bytes([0x07, 6]))
        self.assertEqual((ans[i + 2] << 8) | ans[i + 3], 102)      # the Cisco LMI's plain 16-bit DLCI (second pass P-16)
        self.assertTrue(ans[i + 4] & 0x02)                                                     # active: B was heard
        self.a.send(fr.address(102) + b"\x03\xcc\x45hello")
        got = self.b.recv(100)
        self.assertEqual((fr.dlci_of(got), got[2:]), (201, b"\x03\xcc\x45hello"))
        self.con.sendall(b"show frame-relay pvc\r\n")
        out = self.read_until("LMI answered")
        self.assertIn("s0 102", out)
        self.assertIn("active", out)
        self.con.sendall(b"configure terminal\r\n")
        self.assertIn("Unknown command", self.read_until("help"))

    def test_a_new_map_is_taken_while_it_runs(self):
        """B11: a PVC changed while the switch ran was never applied (its map was read at its start only). Now the
        launcher rewrites its file and sends SIGHUP (l6f_swnet.reload); the runner takes the new map."""
        self.read_until("FR1> ")
        with open(self.path, "w") as f:
            json.dump({**self.conf, "map": [[0, 103, 1, 301]]}, f)
        self.proc.send_signal(__import__("signal").SIGHUP)
        end = time.monotonic() + 5
        got = None
        while time.monotonic() < end and got is None:
            self.a.send(fr.address(103) + b"\x03\xcc\x45hi")
            try:
                self.b.settimeout(0.2)
                got = self.b.recv(100)
            except OSError:
                pass
        self.assertIsNotNone(got, self.proc.stderr.read1(2000) if self.proc.poll() is not None else "no frame")
        self.assertEqual(fr.dlci_of(got), 301)
        self.assertIsNone(self.proc.poll())                                     # still running

    def test_a_console_that_never_reads_does_not_hold_the_switching(self):
        """B17: clients were blocking with a 2 s timeout: a telnet that stopped reading held every frame. Now non-blocking,
        its waiting output bounded (dropped past OUT_MAX); frames keep flowing meanwhile."""
        self.read_until("FR1> ")
        self.con.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        for _ in range(400):                                                    # answers it never reads
            try:
                self.con.send(b"show frame-relay pvc\r\n")
            except OSError:
                break
        t0 = time.monotonic()
        self.a.send(fr.address(102) + b"\x03\xcc\x45go")
        got = self.b.recv(100)
        self.assertEqual(fr.dlci_of(got), 201)
        self.assertLess(time.monotonic() - t0, 0.5)


class SwitchConsoleWords(unittest.TestCase):
    def test_show_commands_read_the_switch(self):
        run = Fake()
        sw = l6f_swrun.Switch({"kind": "ethswitch", "name": "SW1", "ports": 2, "ns": "twinax-x-1"}, run=run)
        self.assertIn("show vlan", sw.answer("help"))
        self.assertIn("e0", sw.answer("show vlan"))
        self.assertIn("No address learnt", sw.answer("sh mac address-table"))
        self.assertIsNone(sw.answer("exit"))
        hub = l6f_swrun.Switch({"kind": "ethhub", "name": "H", "ports": 2, "ns": "n"}, run=run)
        self.assertIn("repeats every frame", hub.answer("show mac"))
        atm = l6f_swrun.Switch({"kind": "atmswitch", "name": "A", "ports": 2, "map": [[[0, 1, 100], [1, 2, 200]]], "links": []})
        self.assertIn("a0 1/100", atm.answer("show atm vc"))

    def test_line_editing(self):
        c = l6f_swrun.Client(None)
        self.assertEqual(c.feed(b"show vl\x7fvlan\r"), (b"show vl\x08 \x08vlan\r\n", ["show vvlan"]))
        self.assertEqual(c.feed(b"\n"), (b"", []))                    # the LF after a CR is not a second line
        self.assertEqual(c.feed(bytes([255, 251, 1]) + b"x\r\x00")[1], ["x"])


class OvsCommands(unittest.TestCase):
    def test_attach_makes_the_bridge_with_its_settings_and_the_uplink(self):
        run = Fake()
        errs = l6f_ovsnet.attach(run, 42, "nt0001", {"controller": ["tcp:192.0.2.1:6653"], "protocols": ["OpenFlow13"], "fail_mode": "secure", "stp": True},
                                 linux_bridge="nb42", links=lambda: set())
        self.assertEqual(errs, [])
        br = run.calls[0]
        self.assertEqual(br[:5], ["ovs-vsctl", "--timeout=5", "--may-exist", "add-br", "no42"])
        for w in ("fail_mode=secure", "stp_enable=true", "protocols=OpenFlow13", "set-controller", "tcp:192.0.2.1:6653"):
            self.assertIn(w, br)
        self.assertIn(["ovs-vsctl", "--timeout=5", "--may-exist", "add-port", "no42", "nt0001"], run.calls)
        self.assertIn(["ip", "link", "add", "nu42", "type", "veth", "peer", "name", "nv42"], run.calls)
        self.assertIn(["ip", "link", "set", "dev", "nu42", "master", "nb42"], run.calls)
        # Codex part 3, A18: the uplink put on no bridge (or a port left down) was "done": it is said, and wired again
        bad = lambda cmd: (1, "Cannot find device nb42") if cmd[-2:] == ["master", "nb42"] else run(cmd)
        errs = l6f_ovsnet.attach(bad, 42, "nt0001", {}, linux_bridge="nb42", links=lambda: {"nu42"})
        self.assertEqual(len(errs), 1)
        self.assertIn("could not be put on nb42", errs[0])
        plain = l6f_ovsnet.bridge_cmd(5, {})
        self.assertIn("del-controller", plain)
        self.assertIn("clear", plain)

    def test_sweep_keeps_only_wanted_bridges(self):
        l6f_ovsnet._have["v"] = True
        l6f_ovsnet._CLEAN["v"] = False
        self.addCleanup(l6f_ovsnet._CLEAN.update, v=False)

        class Host(Fake):
            def __call__(self, cmd, *a):
                self.calls.append(list(cmd))
                if "list-br" in cmd:
                    return 0, "no42\nno7\nbr-ext\n"
                if "list-ports" in cmd:
                    return 0, "nt0001\n" if cmd[-1] == "no42" else ""
                return 0, ""
        run = Host()
        want = [{"ports": [{"net_vni": 42, "net_ovs": {}}, {"net_vni": 9}]}]
        sysnet = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, sysnet)
        os.makedirs(os.path.join(sysnet, "nt0001"))                          # the wanted device's tap is there: kept
        with patch.object(l6f_ovsnet, "SYS_NET", sysnet):
            gone = l6f_ovsnet.sweep(run, want, links=lambda: {"nu42", "nu7", "nb7"})
        self.assertEqual(gone, ["no7", "nu7"])                               # br-ext is not ours, nb7 is net.sweep's
        gone = set()
        real_run = run
        def run(cmd, *a):                                                    # the kernel lets a port go once it is deleted
            if "del-port" in cmd:
                gone.add(cmd[-1])
            return real_run(cmd, *a)
        with patch.object(l6f_ovsnet, "on_ovs", lambda dev: dev == "nt0001" and dev not in gone):   # nt0002: not an OVS port
            self.assertEqual(l6f_ovsnet.release(run, ["nt0001", "nt0002"]), ["nt0001"])
        l6f_ovsnet._have.clear()

    def test_a_running_ovs_lab_is_looked_at_only_when_its_devices_change(self):
        """Full review 12-06, B8 and B23: with an OVS lab running, every pass forked list-br and list-ports; and a device
        that stopped while others stay on its network left its port on the OVS bridge for ever."""
        l6f_ovsnet._have["v"] = True
        l6f_ovsnet._CLEAN.update(v=False, keep=None)
        self.addCleanup(l6f_ovsnet._have.clear)
        self.addCleanup(l6f_ovsnet._CLEAN.update, v=False, keep=None)
        sysnet = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, sysnet)
        for t in ("nt0001", "nt0002"):
            os.makedirs(os.path.join(sysnet, t))
        ports = ["nt0001", "nt0002"]
        calls = []

        def run(cmd, *a):
            calls.append(list(cmd))
            if "list-br" in cmd:
                return 0, "no42\n"
            if "list-ports" in cmd:
                return 0, "\n".join(ports)
            if "del-port" in cmd:
                ports.remove(cmd[-1])
            return 0, ""
        two = [{"lab": "a", "node": n, "ports": [{"iface": 0, "net_vni": 42, "net_ovs": {}}]} for n in (1, 2)]
        with patch.object(l6f_ovsnet, "SYS_NET", sysnet):
            self.assertEqual(l6f_ovsnet.sweep(run, two), [])
            n = len(calls)
            for _ in range(5):
                l6f_ovsnet.sweep(run, two)
            self.assertEqual(len(calls), n)                                   # nothing changed: no fork
            os.rmdir(os.path.join(sysnet, "nt0002"))                          # device 2 stopped, device 1 stays on no42
            self.assertEqual(l6f_ovsnet.sweep(run, two[:1]), ["nt0002"])
        self.assertEqual(ports, ["nt0001"])

    def test_an_attach_leaves_another_ports_wait_alone(self):
        """B23: attach cleared every stuck port's wait and OVS's own wait, whatever OVS said."""
        l6f_ovsnet._STUCK.clear()
        self.addCleanup(l6f_ovsnet._STUCK.clear)
        self.addCleanup(l6f_ovsnet._DOWN.update, until=0.0)
        l6f_ovsnet._STUCK["nt0009"] = 1e12
        l6f_ovsnet._DOWN["until"] = 1e12
        asked = []
        l6f_ovsnet.attach(lambda cmd, *a: asked.append(cmd) or (0, ""), 42, "nt0001", {})
        self.assertIn("nt0009", l6f_ovsnet._STUCK)
        self.assertEqual((l6f_ovsnet._DOWN["until"], asked), (1e12, []))      # OVS's wait holds: not asked (review, item 2)
        l6f_ovsnet._DOWN["until"] = 0.0
        l6f_ovsnet.attach(lambda cmd, *a: (1, "database connection failed"), 42, "nt0001", {})
        self.assertGreater(l6f_ovsnet._DOWN["until"], time.monotonic())       # did not answer: it waits now
        self.assertIn("nt0009", l6f_ovsnet._STUCK)
        l6f_ovsnet._DOWN["until"] = 0.0
        l6f_ovsnet.attach(lambda cmd, *a: (0, ""), 42, "nt0001", {})
        self.assertEqual(l6f_ovsnet._DOWN["until"], 0.0)

    def test_an_idle_pass_forks_nothing_once_none_of_ours_is_left(self):
        """Integration review 12-06, item 9: every agent pass forked ovs-vsctl (and once per bridge) and a second
        `ip link`, with no OVS network in any lab. Now: one look at the first pass, then nothing until a device is attached."""
        l6f_ovsnet._have["v"] = True
        l6f_ovsnet._CLEAN["v"] = False
        self.addCleanup(l6f_ovsnet._have.clear)
        self.addCleanup(l6f_ovsnet._CLEAN.update, v=False)
        bridges, looked = ["no7"], []

        class Host(Fake):
            def __call__(self, cmd, *a):
                self.calls.append(list(cmd))
                if "list-br" in cmd:
                    return 0, "\n".join(bridges + ["br-ext"])
                if "del-br" in cmd:
                    bridges.remove(cmd[-1])
                return 0, ""
        run = Host()
        links = lambda: looked.append(1) or set()
        self.assertEqual(l6f_ovsnet.sweep(run, [], links), ["no7"])           # the first pass: what an earlier run left
        n = len(run.calls)
        for _ in range(5):                                                    # idle passes: no fork, no link listing
            self.assertEqual(l6f_ovsnet.sweep(run, [], links), [])
        self.assertEqual((len(run.calls), len(looked)), (n, 1))
        self.assertEqual(l6f_ovsnet.release(run, ["nt0001"]), [])
        self.assertEqual(len(run.calls), n)
        l6f_ovsnet.attach(run, 42, "nt0001", {})                              # a device on an OVS network: looked at again
        bridges.append("no42")
        self.assertEqual(l6f_ovsnet.sweep(run, [], links), ["no42"])
        self.assertTrue(l6f_ovsnet._CLEAN["v"])
        bridges.append("no9")                                                 # a delete that fails: looked at again next pass
        run2 = Host()
        l6f_ovsnet._CLEAN["v"] = False
        fail = lambda cmd, *a: (1, "busy") if "del-br" in cmd else run2(cmd)
        l6f_ovsnet.sweep(fail, [], links)
        self.assertFalse(l6f_ovsnet._CLEAN["v"])

    def test_an_ovs_that_does_not_answer_is_looked_at_again(self):
        """Second review 12-06, item 3, and third review items 4 and 6: a failed list-br read as "none of ours" (bridges kept
        across a reboot never swept, a tap OVS took back never released, the device's wiring recorded as done); and an OVS
        that never answers forked on every pass. Now: no answer = not known, asked again after RETRY_S, and a device with
        a tap still on OVS is wired again later (Launcher._wire does not record it)."""
        l6f_ovsnet._have["v"] = True
        l6f_ovsnet._CLEAN["v"] = False
        l6f_ovsnet._DOWN["until"] = 0.0
        self.addCleanup(l6f_ovsnet._have.clear)
        self.addCleanup(l6f_ovsnet._CLEAN.update, v=False)
        self.addCleanup(l6f_ovsnet._DOWN.update, until=0.0)
        self.addCleanup(l6f_ovsnet._STUCK.clear)
        up, bridges, calls, clock = [False], ["no42"], [], [1000.0]

        def run(cmd, *a):
            calls.append(list(cmd))
            if "list-br" in cmd:
                return (0, "\n".join(bridges)) if up[0] else (1, "database connection failed")
            if "list-ports" in cmd:
                return 0, netmod.tap_name("abcdef01-0000", 4, 0) + "\n"
            if "del-br" in cmd:
                bridges.remove(cmd[-1])
            if "del-port" in cmd:
                gone.add(cmd[-1])
            return 0, ""
        gone = set()
        net = netmod.Net(run=run)
        net.links = lambda: set()
        tap = netmod.tap_name("abcdef01-0000", 4, 0)
        e = {"lab": "abcdef01-0000", "node": 4, "type": "qemu", "ports": [{"iface": 0}]}      # now a plain port
        me = types.SimpleNamespace(wired={}, net=net, mtu={}, _sig=lambda e: "sig", wire_retry={}, sw_tell=set(), sw_said={}, WIRE_RETRY=(0.0, 0.0))
        with patch.object(l6f_ovsnet.time, "monotonic", lambda: clock[0]), patch.object(l6f_ovsnet, "on_ovs", lambda d: d == tap and d not in gone), \
                patch.object(netmod.linkend, "no_ipv6", lambda *a: None):
            self.assertEqual(l6f_ovsnet.sweep(run, [], lambda: set()), [])  # OVS not up yet after a boot
            self.assertFalse(l6f_ovsnet._CLEAN["v"])
            launcher.Launcher._wire(me, ("abcdef01-0000", 4), e)
            self.assertEqual(me.wired, {})                                    # not recorded: wired again later
            n = len(calls)
            for _ in range(10):                                               # passes within RETRY_S: no fork
                l6f_ovsnet.sweep(run, [], lambda: set())
            self.assertEqual(len([c for c in calls[n:] if c[0] == "ovs-vsctl"]), 0)
            up[0] = True
            clock[0] += l6f_ovsnet.RETRY_S + 1
            launcher.Launcher._wire(me, ("abcdef01-0000", 4), e)
            self.assertIn(["ovs-vsctl", "--timeout=5", "--if-exists", "del-port", "no42", tap], calls)   # taken off at last
            self.assertEqual(me.wired, {("abcdef01-0000", 4): "sig"})
            self.assertEqual(l6f_ovsnet.sweep(run, [], lambda: set()), ["no42"])
            self.assertTrue(l6f_ovsnet._CLEAN["v"])

    def test_a_port_still_on_ovs_after_its_del_port_is_wired_again_later(self):
        """Fourth review 12-06, item 3: del-port timed out (ovs-vswitchd restarting) and the tap stayed under ovs-system;
        release said it was taken off, the Linux bridge refused it in silence, and the device's wiring was recorded done."""
        l6f_ovsnet._have["v"] = True
        l6f_ovsnet._CLEAN["v"] = False
        l6f_ovsnet._DOWN["until"] = 0.0
        self.addCleanup(l6f_ovsnet._have.clear)
        self.addCleanup(l6f_ovsnet._CLEAN.update, v=False)
        tap = netmod.tap_name("abcdef01-0000", 4, 0)
        vswitchd_up = [False]

        forks, clock = [], [1000.0]

        def run(cmd, *a):
            forks.append(list(cmd))
            if "list-br" in cmd:
                return 0, "no42\n"
            if "list-ports" in cmd:
                return 0, tap + "\n"
            if "del-port" in cmd:
                return (0, "") if vswitchd_up[0] else (1, "timed out waiting for ovs-vswitchd")
            return 0, ""
        net = netmod.Net(run=run)
        net.links = lambda: set()
        e = {"lab": "abcdef01-0000", "node": 4, "type": "qemu", "ports": [{"iface": 0}]}
        me = types.SimpleNamespace(wired={}, net=net, mtu={}, _sig=lambda e: "sig", wire_retry={}, sw_tell=set(), sw_said={}, WIRE_RETRY=(0.0, 0.0))
        self.addCleanup(l6f_ovsnet._DOWN.update, until=0.0)
        self.addCleanup(l6f_ovsnet._STUCK.clear)
        with patch.object(l6f_ovsnet, "on_ovs", lambda d: d == tap and not vswitchd_up[0]), \
                patch.object(l6f_ovsnet.time, "monotonic", lambda: clock[0]), \
                patch.object(netmod.linkend, "no_ipv6", lambda *a: None):
            launcher.Launcher._wire(me, ("abcdef01-0000", 4), e)
            self.assertEqual(me.wired, {})                                    # not recorded: wired again later
            n = len(forks)
            for _ in range(10):                                               # passes within RETRY_S: OVS not asked again
                launcher.Launcher._wire(me, ("abcdef01-0000", 4), e)          # (fifth review 12-06, item 4)
            self.assertEqual([c for c in forks[n:] if c[0] == "ovs-vsctl"], [])
            self.assertEqual(me.wired, {})
            clock[0] += l6f_ovsnet.RETRY_S + 1
            vswitchd_up[0] = True
            launcher.Launcher._wire(me, ("abcdef01-0000", 4), e)
            self.assertEqual(me.wired, {("abcdef01-0000", 4): "sig"})

    def test_one_stuck_port_waits_alone_and_never_holds_back_other_devices_or_the_sweep(self):
        """Sixth review 12-06, item 3: the wait after a port stayed on OVS was OVS-wide: while device A's tap sat on a
        bridge that is not ours, every other device's release got "not known" without a del-port (its tap never reached
        its Linux bridge) and the sweep never ran (unused bridges left behind)."""
        l6f_ovsnet._have["v"] = True
        l6f_ovsnet._CLEAN["v"] = False
        for k in ("_STUCK",):
            getattr(l6f_ovsnet, k).clear()
        l6f_ovsnet._DOWN["until"] = 0.0
        self.addCleanup(l6f_ovsnet._have.clear)
        self.addCleanup(l6f_ovsnet._CLEAN.update, v=False)
        self.addCleanup(l6f_ovsnet._DOWN.update, until=0.0)
        self.addCleanup(l6f_ovsnet._STUCK.clear)
        ta, tb = netmod.tap_name("abcdef01-0000", 1, 0), netmod.tap_name("abcdef01-0000", 2, 0)
        on, bridges, forks, clock = {ta, tb}, ["no42"], [], [1000.0]       # A: on br-ext (not ours); B: on no42

        def run(cmd, *a):
            forks.append(list(cmd))
            if "list-br" in cmd:
                return 0, "\n".join(bridges + ["br-ext"])
            if "list-ports" in cmd:
                return 0, (tb + "\n") if cmd[-1] == "no42" and tb in on else ""
            if "del-port" in cmd:
                on.discard(cmd[-1])
            if "del-br" in cmd:
                bridges.remove(cmd[-1])
            return 0, ""
        net = netmod.Net(run=run)
        net.links = lambda: set()
        ea = {"lab": "abcdef01-0000", "node": 1, "type": "qemu", "ports": [{"iface": 0}]}
        eb = {"lab": "abcdef01-0000", "node": 2, "type": "qemu", "ports": [{"iface": 0}]}
        me = types.SimpleNamespace(wired={}, net=net, mtu={}, _sig=lambda e: "sig", wire_retry={}, sw_tell=set(), sw_said={}, WIRE_RETRY=(0.0, 0.0))
        with patch.object(l6f_ovsnet, "on_ovs", lambda d: d in on), patch.object(l6f_ovsnet.time, "monotonic", lambda: clock[0]), \
                patch.object(netmod.linkend, "no_ipv6", lambda *a: None):
            launcher.Launcher._wire(me, ("abcdef01-0000", 1), ea)              # A first, as in a pass
            launcher.Launcher._wire(me, ("abcdef01-0000", 2), eb)
            self.assertIn(["ovs-vsctl", "--timeout=5", "--if-exists", "del-port", "no42", tb], forks)
            self.assertEqual(me.wired, {("abcdef01-0000", 2): "sig"})            # B wired; A not (it is still on OVS)
            self.assertEqual(l6f_ovsnet.sweep(run, [], lambda: set()), ["no42"]) # the sweep still runs
            n = len(forks)
            for _ in range(10):                                                  # A alone waits RETRY_S: no fork for it
                launcher.Launcher._wire(me, ("abcdef01-0000", 1), ea)
            self.assertEqual([c for c in forks[n:] if c[0] == "ovs-vsctl"], [])
            clock[0] += l6f_ovsnet.RETRY_S + 1
            launcher.Launcher._wire(me, ("abcdef01-0000", 1), ea)               # asked again after its wait
            self.assertTrue(any(c[0] == "ovs-vsctl" for c in forks[n:]))
            self.assertNotIn(("abcdef01-0000", 1), me.wired)

    def test_the_wait_list_changed_by_another_device_meanwhile_never_fails_a_start(self):
        """Seventh review 12-06, item 3: devices start in threads of their own; one cleared or emptied the wait list while
        another walked it: "dictionary changed size during iteration" or KeyError, and that device failed."""
        l6f_ovsnet._have["v"] = True
        self.addCleanup(l6f_ovsnet._have.clear)
        self.addCleanup(l6f_ovsnet._STUCK.clear)
        l6f_ovsnet._STUCK.update({"nt9001": 0.0, "nt9002": 0.0, "nt9003": 0.0})

        def meddling(dev):                     # another thread: an attach clears it, another release purges, one is added
            l6f_ovsnet._STUCK.clear()
            l6f_ovsnet._STUCK[f"x{len(dev)}{dev}"] = 0.0
            return False
        with patch.object(l6f_ovsnet, "on_ovs", meddling):
            self.assertEqual(l6f_ovsnet.release(lambda cmd, *a: (0, ""), ["nt0001"]), [])

    def test_controller_list_never_chains_more_commands(self):
        """Review L6f2 item 1: the lab file is hostile input. A controller list carrying ovs-vsctl's own words ("--",
        "del-br", "add-port") or bare words must not reach the root ovs-vsctl argv: only whole controller addresses do."""
        hostile = ["tcp:192.0.2.1:6653", "--", "del-br", "br-ext", "--", "add-port", "br-int", "evil0", "ptcp:6633", "bare",
                   "tcp:192.0.2.1:6653:x", "tcp:1.2.3.4:0", "ptcp:99999", "tcp:1.2.3.4:６６５３", "tcp:1.2.3.4:6653\n", 7, None,
                   "set-controller", "--if-exists", "-x"]
        got = l6f_ovsnet.bridge_cmd(5, {"controller": hostile, "protocols": ["OpenFlow13", "--", "del-br"], "fail_mode": "secure -- x"})
        clean = l6f_ovsnet.bridge_cmd(5, {"controller": ["tcp:192.0.2.1:6653", "ptcp:6633"], "protocols": ["OpenFlow13"]})
        self.assertEqual(got, clean)
        for word in ("del-br", "add-port", "br-ext", "evil0", "bare", "-x", "--if-exists"):
            self.assertNotIn(word, got)
        self.assertEqual(got.count("set-controller"), 1)
        only_bad = l6f_ovsnet.bridge_cmd(5, {"controller": ["--", "del-br", "br-ext"]})
        self.assertEqual(only_bad[-3:], ["--", "del-controller", "no5"])                 # nothing valid: no controller at all

    def test_controller_pattern_is_the_masters(self):
        sys.path.insert(0, os.path.join(HERE, "..", ".."))
        try:
            import l6f_ovs
        finally:
            sys.path.pop(0)
        self.assertEqual((l6f_ovsnet.TARGET.pattern, l6f_ovsnet.TARGET.flags), (l6f_ovs.TARGET.pattern, l6f_ovs.TARGET.flags))
        for t in ("tcp:192.0.2.1:6653", "ssl:[2001:db8::1]:6653", "ptcp:6653", "pssl:6653:127.0.0.1", "ptcp:6653:[::1]",
                  "tcp:ctl.example:1"):
            self.assertTrue(l6f_ovsnet.is_target(t) and l6f_ovs.is_target(t), t)
        for t in ("pssl:6653:192.0.2.1", "ptcp:6653:0.0.0.0", "ptcp:6653:[::]"):     # E2-12: listening off this machine
            self.assertFalse(l6f_ovsnet.is_target(t) or l6f_ovs.is_target(t), t)

    def test_a_bare_listening_controller_opens_on_loopback_only(self):
        """E2-12: `ptcp:6653` made root's ovs-vswitchd listen on every address, unauthenticated."""
        cmd = l6f_ovsnet.bridge_cmd(5, {"controller": ["ptcp:6653", "tcp:192.0.2.1:6653", "pssl:6654:[::1]"]})
        self.assertEqual(cmd[cmd.index("set-controller") + 2:], ["ptcp:6653:127.0.0.1", "tcp:192.0.2.1:6653", "pssl:6654:[::1]"])


if __name__ == "__main__":
    unittest.main()


class SwitchMapRetry(unittest.TestCase):
    def test_a_map_write_or_signal_that_failed_once_is_tried_again_until_it_holds(self):
        """Audit 12-08, M108: the write of a running FR/ATM switch's new map failed once; the cabling was recorded as done,
        so the write was never tried again and the switch went on forwarding by its old map."""
        k, e = ("abcdef01-0000", 4), {"lab": "abcdef01-0000", "node": 4, "type": sorted(l6f_swnet.SERIAL)[0], "ports": []}
        net = types.SimpleNamespace(wire=lambda e, mtu: None)
        me = types.SimpleNamespace(wired={}, net=net, mtu={}, _sig=lambda e: "sig", wire_retry={}, sw_tell=set(), sw_said={},
                                   WIRE_RETRY=(0.0, 0.0), workdir=lambda *a: "/wd")
        me._sw_tell = lambda k, e, changed: launcher.Launcher._sw_tell(me, k, e, changed)
        writes, tells = ["its settings file could not be written: disk full", None, None], ["the runner could not be told", "done"]
        calls = []
        with patch.object(l6f_swnet, "write", lambda e, wd: calls.append("write") or writes.pop(0)), \
                patch.object(l6f_swnet, "tell", lambda e, wd: calls.append("tell") or tells.pop(0)):
            launcher.Launcher._wire(me, k, e)                 # the write fails; the cabling itself is done
            self.assertEqual((me.wired, calls), ({k: "sig"}, ["write"]))
            launcher.Launcher._wire(me, k, e)                 # nothing changed since: written again all the same
            self.assertEqual(calls, ["write", "write", "tell"])
            self.assertIn(k, me.sw_tell)                      # the signal failed: still owed
            launcher.Launcher._wire(me, k, e)
            self.assertEqual(calls[-2:], ["write", "tell"])
            self.assertEqual((me.sw_tell, me.sw_said), (set(), {}))
            launcher.Launcher._wire(me, k, e)                 # it holds: nothing more is done
            self.assertEqual(len(calls), 5)

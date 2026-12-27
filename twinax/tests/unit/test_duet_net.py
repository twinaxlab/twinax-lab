"""Final audit, Duet's network and disk findings A-610, A-702 to A-705, A-707: each on the fault itself."""
import json, os, shutil, subprocess, sys, tempfile, threading, types, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", ".."), os.path.join(HERE, "..", "..", "agent")]
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import host, l6e_disks as disks, l6f_ovsnet, net, outside  # noqa: E402
from test_clouds import router  # noqa: E402

B, NET = "nc00000001", "172.29.129.0/24"


class Host:
    """iptables, nft and firewall-cmd that keep what they are given; `flush()` is a reload of the host's firewall."""
    def __init__(self, firewalld, policy="ACCEPT"):
        self.firewalld, self.policy, self.ipt, self.nft, self.cmds = firewalld, policy, [], set(), []

    def flush(self):
        self.ipt, self.nft = [], set()

    def __call__(self, cmd, *a, **k):
        self.cmds.append(cmd)
        if cmd[0] == "firewall-cmd":
            return (0, "running") if self.firewalld else (252, "not running")
        if cmd[0] == "nft":
            if cmd[1] == "-f":
                self.nft.add(os.path.basename(cmd[2])[:-4])
            if cmd[1] == "delete":
                self.nft.discard(cmd[4])
            return (1 if cmd[1:3] == ["list", "table"] and cmd[4] not in self.nft else 0), ""
        if cmd[0] == "iptables":
            c = [x for x in cmd[1:] if x != "-w"]
            table = c[1] if c[0] == "-t" else "filter"
            c = c[2:] if c[0] == "-t" else c
            if c[0] == "-S":
                return 0, f"-P FORWARD {self.policy}\n"
            r = (table, tuple(c[1:]))
            if c[0] == "-I":
                self.ipt.insert(0, r)
            elif r not in self.ipt:
                return 1, "Bad rule"
            elif c[0] == "-D":
                self.ipt.remove(r)
            return 0, ""
        return 0, ""


class Firewall(unittest.TestCase):
    def clouds(self, host, kind="nat"):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "sys", B))
        c = outside.Clouds(host, sysfs=os.path.join(d, "sys"), state_dir=os.path.join(d, "st"))
        c._remember(B, id="nat", kind=kind, net=NET, out=None, block_lan=True, dns=["1.1.1.1"], made=True)
        self.assertTrue(c._fw("add", kind, B, NET, None, True, ["1.1.1.1"]))
        return c

    def test_docker_beside_firewalld_lets_the_nat_cloud_through(self):
        h = Host(True, "DROP")
        c = self.clouds(h)
        rules = [" ".join(r) for t, r in h.ipt]
        self.assertIn(f"FORWARD -i {B} -j ACCEPT", rules)
        self.assertIn(f"FORWARD -o {B} -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT", rules)
        self.assertFalse([r for r in rules if "REJECT" in r or "MASQUERADE" in r])          # its own table does those
        c._fw("del", "nat", B, NET, None, True, ["1.1.1.1"])
        self.assertEqual((h.ipt, h.nft), ([], set()))

    def test_firewalld_alone_gets_no_iptables_rule_and_a_private_cloud_never_one(self):
        for h, kind in ((Host(True), "nat"), (Host(True, "DROP"), "private")):
            self.clouds(h, kind)
            self.assertEqual(h.ipt, [])

    def test_rules_a_firewall_reload_took_come_back_in_their_order(self):
        for h in (Host(False), Host(True), Host(True, "DROP")):
            c = self.clouds(h)
            had = (list(h.ipt), set(h.nft))
            self.assertEqual(c.rules_back(), [])                                    # there: nothing is touched
            h.flush()
            self.assertEqual(c.rules_back(), [B])
            self.assertEqual((h.ipt, h.nft), had)
            if h.ipt:
                h.ipt.pop()                                                         # a part of them gone
                self.assertEqual((c.rules_back(), h.ipt), ([B], had[0]))

    def test_docker_started_after_the_cloud_is_seen_a_minute_later(self):
        h = Host(True)
        c = self.clouds(h)
        h.policy = "DROP"
        self.assertEqual(c.rules_back(), [B])
        self.assertIn(("filter", ("FORWARD", "-i", B, "-j", "ACCEPT")), h.ipt)

    def test_a_firewall_slow_to_answer_never_holds_a_start(self):
        """`firewall-cmd --state` takes 10 s where firewalld is installed and off: asked every minute under the lock a start's
        cloud and every pass of the agent need, 1 start in 8 came up to 10 s late (12-27, since agent 0.10.5)."""
        h = Host(False)
        c = self.clouds(h)
        asked, answer, got = threading.Event(), threading.Event(), []
        self.addCleanup(answer.set)

        def slow(cmd, *a, **k):
            if cmd[:2] == ["firewall-cmd", "--state"]:
                asked.set(); answer.wait(20)
            return h(cmd, *a, **k)
        c.run = slow
        h.flush()
        t = threading.Thread(target=lambda: got.append(c.rules_back()), daemon=True)
        t.start()
        self.assertTrue(asked.wait(5))
        free = c.lock.acquire(timeout=2)
        if free:
            c.lock.release()
        self.assertTrue(free, "a start waits while the firewall is asked")
        answer.set(); t.join(5)
        self.assertEqual(got, [[B]])

    def test_the_minute_check_takes_no_lock_while_the_rules_are_there(self):
        for h in (Host(False), Host(True), Host(True, "DROP")):
            c = self.clouds(h)
            c.rules_back()
            got = []
            with c.lock:                                                            # a start is making its cloud
                t = threading.Thread(target=lambda: got.append(c.rules_back()), daemon=True)
                t.start(); t.join(5)
                self.assertEqual(got, [[]])
            t.join(5)

    def test_a_firewalld_that_is_off_is_never_asked(self):
        """Its own tool waits 10 s for an answer nobody gives; systemd says at once that it is off."""
        h = Host(False)
        c = self.clouds(h)

        def run(cmd, *a, **k):
            self.assertNotEqual(cmd[0], "firewall-cmd")
            return (0, "ActiveState=inactive\n") if cmd[0] == "systemctl" else h(cmd, *a, **k)
        self.assertEqual(outside.firewall(run), "iptables")
        c.run, c.fw = run, None
        self.assertEqual((c.forget_stale(), c.rules_back()), ([], []))
        self.assertEqual(host.firewall_open(os.path.join(c.state_dir, "restore.json"), run=run), [])

    def test_a_firewalld_switched_off_is_not_asked_to_take_a_bridge_out(self):
        """Reader V3: each of those calls waits like the first one, under the lock a start needs."""
        h = Host(True)
        c = self.clouds(h)
        h.firewalld = False

        def run(cmd, *a, **k):
            self.assertNotEqual(cmd[0], "firewall-cmd")
            return (0, "ActiveState=inactive\n") if cmd[0] == "systemctl" else h(cmd, *a, **k)
        c.run = run
        self.assertEqual(c.rules_back(), [B])
        self.assertTrue(h.ipt)

    def test_a_bridge_is_noted_as_trusted_only_when_firewalld_took_it(self):
        """Reader W2: noted while firewalld was off, it was never trusted once firewalld ran again."""
        h, on = Host(True), []
        c = self.clouds(h)

        def run(cmd, *a, **k):
            return (0, "ActiveState=" + ("active" if on else "inactive")) if cmd[0] == "systemctl" else h(cmd, *a, **k)
        c.run = run
        c._trust_bridged("nc00000002")
        on.append(1); h.cmds.clear()
        for _ in range(2):
            c._trust_bridged("nc00000002")
        self.assertEqual(sum("--add-interface=nc00000002" in x for x in h.cmds), 2)       # now, and for good; once

    def test_a_cloud_that_only_bridges_is_trusted_once_firewalld_is_switched_on(self):
        """Reader X2: seen only at the agent's next start, where the machine has no cloud with rules of its own."""
        for made, kind in ((outside.DIRECT_MADE, "direct"), (True, "relay")):
            h, on = Host(True), []
            c = self.clouds(h)
            c._remember(B, kind=kind, net=None, made=made)
            c.run = lambda cmd, *a, **k: (0, "ActiveState=" + ("active" if on else "inactive")) if cmd[0] == "systemctl" else h(cmd, *a, **k)
            c.fw = "iptables"                                                       # what the agent found at its start
            self.assertEqual(c.rules_back(), [])
            on.append(1); h.cmds.clear()
            for _ in range(2):
                self.assertEqual(c.rules_back(), [])                                 # no rules of it were lost: nothing is said
            self.assertEqual(sum(f"--add-interface={B}" in x for x in h.cmds), 2)    # now, and for good; once

    def test_another_firewall_started_takes_the_first_ones_rules_away(self):
        h = Host(False)
        c = self.clouds(h)
        h.firewalld = True
        self.assertEqual(c.rules_back(), [B])
        self.assertEqual((h.ipt, h.nft), ([], {B}))

    def test_a_cloud_switched_off_or_gone_gets_nothing(self):
        h = Host(False)
        c = self.clouds(h)
        h.flush()
        c._remember(B, made="changing")
        self.assertEqual((c.rules_back(), h.ipt), ([], []))


class Subnet(unittest.TestCase):
    def net(self, *routes):
        c = outside.Clouds(router(None, {"ip -4 -o route show table all": (0, "\n".join(routes))}), sysfs="/nonexistent")
        got = c._subnet("private:1", 131, B)
        return got and str(got)

    def test_a_vpn_or_many_docker_networks_leave_a_range(self):
        self.assertEqual(self.net(), "172.29.131.0/24")
        self.assertEqual(self.net("0.0.0.0/1 via 10.8.0.1 dev tun0", "128.0.0.0/1 via 10.8.0.1 dev tun0"), "172.29.131.0/24")
        self.assertEqual(self.net("172.29.131.0/24 dev br-1"), "172.29.132.0/24")
        self.assertEqual(self.net("172.16.0.0/12 via 10.8.0.1 dev tun0"), "10.213.131.0/24")
        self.assertEqual(self.net("172.16.0.0/12 dev tun0", "10.0.0.0/8 dev tun0", "192.168.0.0/16 dev tun0"), "198.18.131.0/24")


class Ovs(unittest.TestCase):
    def test_a_cable_moved_to_another_ovs_network_moves_its_port(self):
        on = {}

        def run(cmd, *a, **k):
            if "add-port" in cmd:
                br, dev = cmd[cmd.index("add-port") + 1:][:2]
                if "del-port" in cmd:
                    on.pop(dev, None)
                if on.get(dev, br) != br:
                    return 1, f"ovs-vsctl: \"--may-exist add-port {br} {dev}\" but {dev} is actually attached to bridge {on[dev]}"
                on[dev] = br
            return 0, ""
        self.assertEqual(l6f_ovsnet.attach(run, 100, "nt1", {}), [])
        self.assertEqual(l6f_ovsnet.attach(run, 200, "nt1", {}), [])
        self.assertEqual(on, {"nt1": l6f_ovsnet.bridge_name(200)})


class Said(unittest.TestCase):
    def test_a_port_that_cannot_be_connected_is_said_on_the_device(self):
        said = net.Net.said(["outside nat", "ovs nt1", "ovs", "nb1"])
        self.assertEqual(said, 'not connected yet: its cloud "nat" could not be made on this machine, Open vSwitch did not take its port, '
                               "one of its cables could not be connected. It is tried again by itself")
        with mock.patch("os.makedirs"):
            import core
        got = core.device_extras("L", remote={2: {"cloud_wait": said, "at": 1.0}, 3: {"at": 1.0}}, now=2.0)
        self.assertEqual((got["2"].get("unconnected"), "unconnected" in got["3"]), (said, False))


@unittest.skipUnless(shutil.which("qemu-img"), "no qemu-img")
class Shrink(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        raw, self.img = os.path.join(self.d, "r"), os.path.join(self.d, "virtioa.qcow2")
        with open(raw, "wb") as f:
            f.write((b"twinax" * 11000)[:65536] * 256)                              # 16 MB that packs to very little
        subprocess.run(["qemu-img", "convert", "-c", "-O", "qcow2", raw, self.img], check=True)

    def test_a_compressed_image_stays_compressed_and_never_grows_on_the_disk(self):
        before, most = os.path.getsize(self.img), []
        real = disks._convert

        def convert(cmd, progress=None, **k):
            r = real(cmd, progress, **k)
            most.append(disks.allocated(cmd[-1]))
            return r
        with mock.patch.object(disks, "_convert", convert):
            disks.shrink(self.img)
        self.assertLess(most[0], before * 5 // 4 + (1 << 20))
        self.assertTrue(disks._compressed(self.img, "qemu-img", disks.run_cmd))

    def test_a_saved_disk_counts_what_it_unpacks_to(self):
        asked = []
        with mock.patch.object(disks, "need_free", lambda where, n, *a: asked.append(n)):
            disks.flatten(self.img, os.path.join(self.d, "out.qcow2"))
        self.assertGreaterEqual(asked[0], 16 << 20)


if __name__ == "__main__":
    unittest.main()

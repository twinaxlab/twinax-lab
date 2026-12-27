"""Cluster plan 7: forward error correction for cables over a lossy path, and the control link over MPTCP."""
import os, random, socket, sys, tempfile, unittest, unittest.mock

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import fec, mptcp, twinax_agent, net as netmod


def frames(n, seed=1):
    r = random.Random(seed)
    return [bytes(r.randrange(256) for _ in range(r.randrange(60, 1500))) for _ in range(n)]


class Code(unittest.TestCase):
    def through(self, k, lose, n=40):
        """Send n frames with group size k, drop the packets whose position is in `lose`, return what comes out."""
        enc, dec, sent, out = fec.Encoder(k), fec.Decoder(), frames(n), []
        pkts = [p for f in sent for p in enc.feed(f)] + enc.flush()
        for i, p in enumerate(pkts):
            if i not in lose:
                out += dec.feed(p)
        return sent, out, dec

    def test_nothing_lost_every_frame_once_in_order(self):
        sent, out, dec = self.through(4, set())
        self.assertEqual(out, sent)
        self.assertEqual(dec.rebuilt, 0)

    def test_one_lost_frame_per_group_is_rebuilt_exactly(self):
        sent, out, dec = self.through(4, {1, 7, 13})                  # packets 0-4 = group 0 (4 frames + parity), 5-9 = group 1 ...
        self.assertEqual(sorted(out), sorted(sent))                   # all there (a rebuilt one arrives late: order may differ)
        self.assertEqual(dec.rebuilt, 3)

    def test_a_lost_parity_costs_nothing_and_two_losses_in_a_group_lose_only_those(self):
        sent, out, _ = self.through(4, {4})
        self.assertEqual(out, sent)
        sent, out, dec = self.through(4, {0, 1})
        self.assertEqual(sorted(out), sorted(sent[2:]))
        self.assertEqual(dec.rebuilt, 0)

    def test_k1_sends_every_frame_twice_and_delivers_it_once(self):
        sent, out, dec = self.through(1, {0, 5, 8})                   # packets 2i = frame i, 2i+1 = its copy
        self.assertEqual(sorted(out), sorted(sent))
        self.assertEqual(dec.rebuilt, 2)                              # frames 0 and 4 came from their copies; packet 5 was a copy itself

    def test_error_correction_on_again_loses_nothing(self):
        """Final audit A-01: the far end remembered the first encoder's groups and took the second one's for repeats."""
        dec = fec.Decoder()
        for _ in range(3):
            enc, frames = fec.Encoder(1), [bytes([i]) * 60 for i in range(20)]
            self.assertEqual([f for x in frames for p in enc.feed(x) for f in dec.feed(p)], frames)

    def test_a_group_that_does_not_fill_is_closed_by_flush(self):
        enc, dec = fec.Encoder(8), fec.Decoder()
        a, b = frames(2)
        pkts = enc.feed(a) + enc.feed(b) + enc.flush()
        self.assertEqual(len(pkts), 3)
        self.assertEqual(dec.feed(pkts[0]) + dec.feed(pkts[2]), [a, b])   # b lost, the short group's parity rebuilds it
        self.assertEqual(enc.flush(), [])

    def test_junk_is_ignored(self):
        d = fec.Decoder()
        self.assertEqual(d.feed(b"") + d.feed(b"\x00" * 40) + d.feed(fec.HDR.pack(fec.MAGIC, 9, 0, 0, 0)), [])

    def test_redundancy_follows_the_loss_and_the_policy_does_not_flap(self):
        self.assertEqual([fec.k_for(x) for x in (1.5, 4, 10, 30)], [8, 4, 2, 1])
        p = fec.Policy()
        self.assertEqual([p.sample("a", x) for x in (4, 0, 4, 4)], [0, 0, 0, 4])        # two lossy samples in a row turn it on
        self.assertEqual([p.sample("a", x) for x in (0, 0, 0, None)], [4, 4, 4, 4])     # still on; an unmeasured pass changes nothing
        self.assertEqual(p.sample("a", 0), 0)                                           # four clean ones: direct again
        self.assertEqual(p.sample("b", 50), 0)


class Ping(unittest.TestCase):
    def test_the_relay_check_survives_lost_pings(self):
        class Wan:                                       # the first two pings vanish, the third is answered
            def __init__(self, relay):
                self.relay, self.n = relay, 0

            def sendto(self, pkt, addr):
                self.n += 1
                if self.n >= 3:
                    self.relay.pongs[addr[0]] = self.relay.clock()
        r = fec.Relay()
        r.wan = Wan(r)
        self.assertTrue(r.ping("10.0.0.2", wait=0.3))
        self.assertEqual(r.wan.n, 3)
        r.wan = type("Dead", (), {"sendto": lambda self, p, a: None})()
        self.assertFalse(r.ping("10.0.0.3", wait=0.15))


class Tunnel(unittest.TestCase):
    def test_the_new_destination_is_added_before_the_old_one_goes(self):
        fdb, cmds = ["10.0.0.2"], []

        def run(cmd):
            cmds.append(cmd[2:])
            if cmd[2] == "show":
                return 0, "".join(f"00:00:00:00:00:00 dst {d} self permanent\n" for d in fdb) + "aa:bb:cc:dd:ee:ff master nb1\n"
            (fdb.append if cmd[2] == "append" else fdb.remove)(cmd[-1])
            return 0, ""
        n = netmod.Net(run)
        self.assertTrue(n.set_tunnel_dst("nx1_0000", "10.0.0.2", "169.254.177.2"))
        self.assertEqual([c[0] for c in cmds], ["show", "append", "del"])
        self.assertEqual(fdb, ["169.254.177.2"])
        cmds.clear()
        self.assertTrue(n.set_tunnel_dst("nx1_0000", "10.0.0.2", "169.254.177.2"))
        self.assertEqual([c[0] for c in cmds], ["show"])                 # already so: nothing touched


class Relay:
    def __init__(self):
        self.answers, self.dropped, self.tx = True, [], {}

    def ping(self, peer):
        return self.answers

    def via(self, peer, k):
        self.tx[peer] = {"addr": fec.Relay.NET + peer.rsplit(".", 1)[1]}         # an address of its own, as the real one gives
        return self.tx[peer]["addr"]

    def drop(self, peer):
        self.dropped.append(peer); self.tx.pop(peer, None)


class Net(netmod.Net):
    """The real one over a machine with two tunnels: network 7's, and one that sends nowhere yet."""
    def __init__(self, *to):
        super().__init__(self.kernel)
        self.fdb = {netmod.vxlan_name(7): list(to or ["10.0.0.2"]), "nx9_0000": []}

    def kernel(self, cmd):
        if cmd[:2] == ["bridge", "fdb"]:
            to = self.fdb[cmd[cmd.index("dev") + 1]]
            if cmd[2] == "show":
                return 0, "".join(f"00:00:00:00:00:00 dst {d} self permanent\n" for d in to)
            if cmd[2] == "del" and not to:                                  # as the kernel answers (test_tunnels.Fake, measured)
                return 255, "RTNETLINK answers: No such file or directory"
            if (cmd[-1] in to) != (cmd[2] == "append"):
                (to.append if cmd[2] == "append" else to.remove)(cmd[-1])
        return 0, ""

    def owned(self):
        return {"vxlan": set(self.fdb), "bridge": set(), "tap": set()}

    def addrs(self):
        return []


class Rounds(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "id"), "w") as f:
            f.write("abc123")
        self.loss = 8.0
        self.a = twinax_agent.Agent(d, link=object(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {}, net=Net(),
                                  sh=lambda cmd: (0, f"25 packets transmitted, 23 received, {self.loss}% packet loss"))
        self.a.fec = Relay()
        self.d = d                                                      # no device of ours: the tunnel is found on the machine itself (the master's own, on its host)

    def to(self, net=None):
        return sorted((net or self.a.net).fdb[netmod.vxlan_name(7)])

    def test_a_lossy_path_goes_through_the_relay_and_back_when_clean(self):
        self.a.fec_round(True)
        self.assertEqual(self.to(), ["10.0.0.2"])                         # one lossy sample: still direct
        self.a.fec_round(True)
        self.assertEqual(self.to(), ["169.254.177.2"])
        self.assertIn("error correction on toward 10.0.0.2 (8 % loss)", self.a.selfcheck())
        self.loss = 0.0
        for _ in range(4):
            self.a.fec_round(True)
        self.assertEqual(self.to(), ["10.0.0.2"])
        self.assertEqual(self.a.fec.dropped[-1], "10.0.0.2")

    def test_only_the_lossy_machine_of_a_network_goes_through_the_relay(self):
        """One tunnel serves every machine of a network since E2-N4: a lossy path to one never moves the others."""
        self.a.net.fdb[netmod.vxlan_name(7)].append("10.0.0.3")
        self.a.sh = lambda cmd: (0, f"{self.loss if cmd[-1] == '10.0.0.2' else 0.0}% packet loss")
        self.a.fec_round(True); self.a.fec_round(True)
        self.assertEqual(self.to(), ["10.0.0.3", "169.254.177.2"])
        self.a.sh = lambda cmd: (0, "8.0% packet loss")                    # now both
        self.a.fec_round(True); self.a.fec_round(True)
        self.assertEqual(self.to(), ["169.254.177.2", "169.254.177.3"])
        self.a.fec_off()
        self.assertEqual(self.to(), ["10.0.0.2", "10.0.0.3"])

    def test_a_tunnel_that_could_not_be_read_keeps_its_relay(self):
        """Readers 12-15, W5: one failed read was "sends to nobody": the relay was dropped, the tunnel went on sending to its
        address, and nothing repaired that. The same when the way back to direct could not be made."""
        self.a.fec_round(True); self.a.fec_round(True)
        real, n = self.a.net.run, [0]
        del self.a.fec.dropped[:]
        for which in (1, 2):
            n[0] = 0

            def run(c):
                if c[:3] == ["bridge", "fdb", "show"]:
                    n[0] += 1
                    if n[0] == which:
                        return 1, "cut"
                return real(c)
            self.a.net.run = run
            self.a.fec_round(True)
            self.assertEqual((self.to(), self.a.fec.dropped), (["169.254.177.2"], []), which)
            self.assertEqual(self.a.net.relays, {"169.254.177.2": "10.0.0.2"})
        self.loss = 0.0
        self.a.net.run = lambda c: (1, "cut") if c[:3] == ["bridge", "fdb", "append"] else real(c)
        for _ in range(4):
            self.a.fec_round(True)
        self.assertEqual((self.to(), self.a.fec.dropped), (["169.254.177.2"], []))
        self.a.net.run = real
        self.a.fec_round(True)
        self.assertEqual((self.to(), self.a.fec.dropped), (["10.0.0.2"], ["10.0.0.2"]))

    def test_a_peer_whose_relay_does_not_answer_stays_direct(self):
        self.a.fec.answers = False
        for _ in range(3):
            self.a.fec_round(True)
        self.assertEqual(self.to(), ["10.0.0.2"])

    def test_stopping_the_agent_puts_every_tunnel_back(self):
        self.a.fec_round(True); self.a.fec_round(True)
        self.assertEqual(self.to(), ["169.254.177.2"])
        self.a.fec_off()
        self.assertEqual(self.to(), ["10.0.0.2"])

    def test_an_agent_that_died_with_fec_on_finds_the_peer_again(self):
        self.a.fec_round(True); self.a.fec_round(True)                 # on: the tunnel points at the relay, the map is on disk
        net = Net("169.254.177.2")
        b = twinax_agent.Agent(self.d, link=object(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {}, net=net,
                             sh=lambda cmd: (0, "25 packets transmitted, 25 received, 0% packet loss"))
        b.fec = Relay()
        b.fec_round(True)                                              # a new agent, a clean path: back to the peer itself
        self.assertEqual(self.to(net), ["10.0.0.2"])

    def test_only_peers_that_answered_the_probe_are_speed_tested(self):
        calls = []

        class L:
            def rate_test_peer(self, p, port, n):
                calls.append(p); return 1000
        self.a.link = L()
        self.a.desired["probe"] = [{"peer": "10.0.0.2"}, {"peer": "172.17.0.1"}, {"peer": "10.0.0.3"}]
        self.a.probes = {"10.0.0.2": {"ok": True}, "172.17.0.1": {"ok": False}}        # 10.0.0.3: not probed yet
        self.a.measure_peers()
        self.assertEqual(calls, ["10.0.0.2"])


class Mptcp(unittest.TestCase):
    def sh(self, endpoints="", addrs="", routes=()):
        cmds = []

        def run(cmd):
            cmds.append(cmd)
            if cmd[:4] == ["ip", "mptcp", "endpoint", "show"]:
                return 0, endpoints
            if cmd[:3] == ["ip", "-4", "-o"] and "addr" in cmd:
                return 0, addrs
            if "route" in cmd:                                        # the interface's own routes (table all)
                return 0, ("192.168.1.0/24 proto kernel scope link\nlocal 192.168.1.250 table local\n" if cmd[-1] in routes
                           else "100.64.0.9 table 52\nlocal 172.17.0.1 table local\n")
            return 0, ""
        return run, cmds

    ADDRS = ("2: wlp3s0    inet 192.168.1.250/24 brd 192.168.1.255 scope global wlp3s0\n"
             "3: enx1    inet 192.168.1.249/24 scope global enx1\n4: nb7    inet 10.7.0.1/24 scope global nb7\n"
             "5: docker0    inet 172.17.0.1/16 scope global docker0\n")

    def test_addresses_that_can_reach_the_master_become_extra_paths(self):
        run, cmds = self.sh(addrs=self.ADDRS, routes=("wlp3s0", "enx1"))
        ours = mptcp.endpoints(run, "192.168.1.222", [], tuple(netmod.OWNED.values()))
        self.assertEqual(ours, ["192.168.1.249", "192.168.1.250"])       # not twinax's own bridge, not docker (no route to the master)
        self.assertIn(["ip", "mptcp", "endpoint", "add", "192.168.1.249", "dev", "enx1", "subflow"], cmds)

    def test_the_users_own_endpoints_stay_and_ours_follow_the_addresses(self):
        run, cmds = self.sh(endpoints="192.168.1.250 id 1 subflow dev wlp3s0\n192.168.1.9 id 2 subflow dev old0\n", addrs=self.ADDRS, routes=("wlp3s0", "enx1"))
        ours = mptcp.endpoints(run, "192.168.1.222", ["192.168.1.9"], ())
        self.assertEqual(ours, ["192.168.1.249"])                        # .250 is the user's (never ours); .9 left this machine
        self.assertIn(["ip", "mptcp", "endpoint", "delete", "id", "2"], cmds)
        self.assertNotIn(["ip", "mptcp", "endpoint", "delete", "id", "1"], cmds)
        run, cmds = self.sh(endpoints="100.64.0.5 id 3 subflow dev tailscale0\n", addrs="3: tailscale0    inet 100.64.0.5/32 scope global tailscale0\n")
        self.assertEqual(mptcp.endpoints(run, "192.168.1.222", ["100.64.0.5"], ()), [])   # ours, but its interface has no route to the master: removed
        self.assertIn(["ip", "mptcp", "endpoint", "delete", "id", "3"], cmds)

    def test_dialing_falls_back_and_reports_plain_tcp(self):
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
        s = mptcp.create_connection(srv.getsockname(), 2)
        self.assertEqual(s.getpeername(), srv.getsockname())
        plain = socket.create_connection(srv.getsockname(), 2)
        self.assertIsNone(mptcp.extra_paths(plain))
        for x in (s, plain, srv):
            x.close()

    def test_an_mptcp_socket_that_refuses_nodelay_is_never_used(self):
        """Ubuntu 22.04 (kernel 5.15), 12-12: MPTCP sockets there refuse TCP_NODELAY, which http.client sets on every
        connection: every connection to the master failed after its connect and the agent never reached it."""
        made = []
        real = socket.socket

        class OldKernel(real):
            def __init__(self, family=socket.AF_INET, kind=socket.SOCK_STREAM, proto=0, *a):
                super().__init__(family, kind, 0, *a)               # the test machine's kernel may lack MPTCP: TCP below
                self.mp = proto == mptcp.IPPROTO_MPTCP
                made.append(self)

            def setsockopt(self, level, opt, *v):
                if self.mp and (level, opt) == (socket.IPPROTO_TCP, socket.TCP_NODELAY):
                    raise OSError(95, "Operation not supported")
                return super().setsockopt(level, opt, *v)

        srv = real(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
        with unittest.mock.patch.object(mptcp.socket, "socket", OldKernel):
            self.assertIsNone(mptcp.listener())
            s = mptcp.create_connection(srv.getsockname(), 2)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)        # what http.client does next
            self.assertFalse(s.mp)
            self.assertTrue(all(x.fileno() == -1 for x in made if x.mp))   # the refused MPTCP sockets were closed
        for x in (s, srv):
            x.close()

    def test_the_masters_member_listener_asks_the_same(self):
        import inspect, cluster
        src = inspect.getsource(cluster)
        i = src.index('getattr(socket, "IPPROTO_MPTCP", 262))   # a member with two links')
        self.assertLess(src.index("m.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)", i), src.index("srv.socket = m", i))


if __name__ == "__main__":
    unittest.main()

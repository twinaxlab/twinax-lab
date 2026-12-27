"""Cluster paths (agent 0.3.5): addresses advertised, every address probed, one chosen path per pair of members,
cables that follow it, and no path = a hard constraint for placement."""
import os, sys, unittest
from unittest import mock

HERE = os.path.dirname(__file__)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # never the real twinax QEMU a member agent installed here
from test_cluster_wiring import Cluster, LAB, MASTER_IP, SAT_IP, SAT2_IP, entry     # first: it imports cluster with a fake core
import autoplace, clusterspec, net, twinax_agent, placement
import clusterstate as cs
from test_agent import OK, agent_dir

SAT_B = "203.0.113.2"                  # the second address of sat1 (say, the one the far machine can reach)
SAT2_B = "203.0.113.3"


def pr(peer, ok=True, rtt=1.0, mtu=1472):
    return {"peer": peer, "ok": ok, "rtt_ms": rtt if ok else None, "mtu": mtu if ok else None}


def hb(ctl, mid, seq, **kw):
    ctl.heartbeat(mid, {"id": mid, "seq": seq, **kw})


class Agent(unittest.TestCase):
    def test_addrs_are_global_ipv4_without_what_twinax_made(self):
        out = ("2: eth0    inet 192.168.1.5/24 brd 192.168.1.255 scope global eth0\n"
               "3: nb123    inet 10.9.9.1/24 scope global nb123\n"
               "4: nt5_0    inet 10.9.9.2/24 scope global nt5_0\n"
               "5: wg0    inet 100.64.0.9/32 scope global wg0\n"
               "6: br0    inet 192.168.1.5/24 scope global br0\n")
        host = lambda cmd: (0, out) if cmd[:4] == ["ip", "-4", "-o", "addr"] else (1, "")
        self.assertEqual(net.Net(host).addrs(), ["100.64.0.9", "192.168.1.5"])
        self.assertEqual(net.Net(lambda c: (1, "")).addrs(), [])

    def test_every_address_is_read_and_ours_never_probed_past_what_is_sent(self):
        out = "".join(f"{i}: br{i}    inet 10.10.{i}.1/24 scope global br{i}\n" for i in range(70))
        self.assertEqual(len(net.Net(lambda cmd: (0, out)).addrs()), 70)
        link, mine = OK(), [f"10.10.{i}.1" for i in range(70)]
        a = twinax_agent.Agent(agent_dir(), link=link, sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
        a.net.addrs = lambda: mine
        a.heartbeat(); a.heartbeat()
        self.assertEqual(len(link.bodies[0]["addrs"]), twinax_agent.ADDRS_MAX)
        self.assertNotIn("addrs", link.bodies[1])                   # the cut list is what was sent: not sent again
        a.desired["probe"] = [{"peer": "10.10.69.1"}, {"peer": "198.51.100.9"}]
        self.assertEqual(a.peers(), ["198.51.100.9"])                # the 70th is ours too: never probed

    def test_heartbeat_sends_addrs_first_and_again_only_when_they_change(self):
        link, mine = OK(), [["192.168.1.5"]]
        a = twinax_agent.Agent(agent_dir(), link=link, sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
        a.net.addrs = lambda: mine[0]
        a.heartbeat(); a.heartbeat()
        self.assertEqual(link.bodies[0]["addrs"], ["192.168.1.5"])
        self.assertNotIn("addrs", link.bodies[1])
        mine[0] = ["192.168.1.5", "100.64.0.9"]
        a.addrs_at = -10**9                                         # time to read them again
        a.heartbeat()
        self.assertEqual(link.bodies[2]["addrs"], ["192.168.1.5", "100.64.0.9"])


class Paths(Cluster):
    def setUp(self):
        super().setUp()
        hb(self.ctl, "sat1", 1, addrs=[SAT_IP, SAT_B, "127.0.0.1", "169.254.1.1", "junk", SAT_B])
        hb(self.ctl, "sat2", 1, addrs=[SAT2_IP, SAT2_B])

    def probes(self, mid, *rows):
        self.ctl.report(mid, {"v": self.ctl.desired.version(mid), "running": [], "probes": list(rows)})

    def test_heartbeat_keeps_valid_addresses_only(self):
        self.assertEqual(self.ctl.store.get("sat1").addrs, [SAT_IP, SAT_B])
        hb(self.ctl, "sat1", 2, addrs=[f"198.51.100.{i}" for i in range(100)] + [SAT_IP])
        self.assertEqual(len(self.ctl.store.get("sat1").addrs), 64)
        self.assertNotIn("addrs", self.ctl.view()["members"][1])                  # addresses are never shown

    def test_probe_list_has_every_address_of_the_others_but_never_ours(self):
        self.assertEqual(self.ctl.probe_peers("sat1"), sorted({MASTER_IP, SAT2_IP, SAT2_B}))
        self.assertEqual(self.ctl.probe_peers("sat2"), sorted({MASTER_IP, SAT_IP, SAT_B}))

    def test_an_address_two_members_claim_is_left_out(self):
        hb(self.ctl, "sat2", 2, addrs=[SAT2_IP, "172.17.0.1"])
        hb(self.ctl, "sat1", 3, addrs=[SAT_IP, "172.17.0.1"])
        self.assertNotIn("172.17.0.1", self.ctl.probe_peers("sat1") + self.ctl.probe_peers("sat2"))

    def test_a_shared_address_past_the_sixteenth_is_still_left_out(self):
        # 12-14: server-1 has 19 addresses, its VM bridge 192.168.122.1 the 18th; member-hp has one too. Cut at 16, the
        # master did not know both claim it, server-1 pinged itself there (0.05 ms) and every cable went to itself
        many = [f"10.10.{i}.1" for i in range(17)] + ["192.168.122.1"]
        hb(self.ctl, "sat1", 2, addrs=[SAT_IP] + many)
        hb(self.ctl, "sat2", 2, addrs=[SAT2_IP, "192.168.122.1"])
        self.assertNotIn("192.168.122.1", self.ctl.probe_peers("sat1"))
        self.probes("sat1", pr("192.168.122.1", rtt=0.05), pr(SAT2_IP, rtt=5.0))
        self.assertEqual(self.ctl.addr_of("sat2", "sat1"), SAT2_IP)

    def test_an_end_at_our_own_or_nobodys_address_rewires_the_lab_from_the_placement(self):
        # 12-14 LF-10: after the fix, server-1's running PCx kept its end at 192.168.122.1 (its own): the map cannot fix
        # it (the address no longer says which machine), so the lab's ports are worked out again, once a minute at most
        asked = []
        self.ctl.on_stale_ends = lambda mid, labs: asked.append((mid, labs))
        self.ctl.desired.put("sat1", entry(2, remotes=[SAT2_IP]))
        self.probes("sat1", pr(SAT2_IP, rtt=3.0))
        self.assertEqual(asked, [])                                                # a good end: nothing to do
        self.ctl.desired.put("sat1", entry(3, remotes=["192.168.122.1"]))
        hb(self.ctl, "sat1", 2, addrs=[SAT_IP, "192.168.122.1"])
        hb(self.ctl, "sat2", 2, addrs=[SAT2_IP, "192.168.122.1"])
        self.probes("sat1", pr(SAT2_IP, rtt=3.0))
        self.assertEqual(asked, [("sat1", {LAB: 3})])
        self.probes("sat1", pr(SAT2_IP, rtt=3.0))
        self.assertEqual(len(asked), 1)                                            # not again within the minute
        self.clock.t += 61
        self.ctl.desired.put("sat1", entry(3, remotes=["198.51.100.250"]))       # an address no machine has
        self.probes("sat1", pr(SAT2_IP, rtt=3.0))
        self.assertEqual(asked[-1], ("sat1", {LAB: 3}))
        self.clock.t += 61
        self.ctl.desired.put("sat1", entry(3, remotes=[MASTER_IP]))              # the master as sat1 sees it: fine
        self.probes("sat1", pr(SAT2_IP, rtt=3.0))
        self.assertEqual(len(asked), 2)

    def test_stale_ends_refresh_the_lab_with_its_own_user_never_a_guess(self):
        from test_cluster_wiring import live                        # imported there over a stand-in core
        with mock.patch.object(live.core, "lab_paths", return_value={LAB: "/a.yaml"}, create=True), \
             mock.patch.object(live.core, "LABS", "/labs", create=True), \
             mock.patch.object(live.engine, "get", side_effect=lambda p: ("lab", p)), \
             mock.patch.object(live, "refresh_cluster") as refresh, \
             mock.patch.object(live.core, "tenant_of", side_effect=[7, None], create=True):
            live.ends_stale("sat1", {LAB: 3})
            live.ends_stale("sat1", {LAB: 3})
        refresh.assert_called_once_with(("lab", "/labs/a.yaml"), 7)

    def test_new_addresses_make_every_member_read_its_desired_state_again(self):
        v = self.ctl.desired.version("sat2")
        hb(self.ctl, "sat1", 2, addrs=[SAT_IP, "198.51.100.77"])
        self.assertGreater(self.ctl.desired.version("sat2"), v)

    def test_no_probe_yet_falls_back_to_the_typed_address(self):
        self.assertEqual(self.ctl.addr_of("sat2", "sat1"), SAT2_IP)
        self.assertTrue(self.ctl.reachable("sat1", "sat2"))

    def test_lowest_rtt_wins_and_the_master_keeps_its_own_address(self):
        self.probes("sat1", pr(SAT2_IP, rtt=40.0), pr(SAT2_B, rtt=3.0), pr(MASTER_IP, rtt=0.5))
        self.assertEqual(self.ctl.addr_of("sat2", "sat1"), SAT2_B)
        self.assertEqual(self.ctl.addr_of("sat2"), SAT2_IP)                        # the master still dials the typed one
        self.assertEqual(self.ctl.addr_of("master", "sat1"), MASTER_IP)

    def test_a_pair_uses_its_own_address_each_way(self):
        self.probes("sat1", pr(SAT2_IP, ok=False), pr(SAT2_B, rtt=3.0))
        self.probes("sat2", pr(SAT_IP, rtt=1.0), pr(SAT_B, rtt=9.0))
        self.assertEqual((self.ctl.addr_of("sat2", "sat1"), self.ctl.addr_of("sat1", "sat2")), (SAT2_B, SAT_IP))

    def test_mtu_1600_breaks_a_tie(self):
        self.probes("sat1", pr(SAT2_IP, rtt=2.0, mtu=1472), pr(SAT2_B, rtt=2.0, mtu=1600))
        self.assertEqual(self.ctl.addr_of("sat2", "sat1"), SAT2_B)

    def test_sticky_unless_clearly_better_or_dead(self):
        self.probes("sat1", pr(SAT2_IP, rtt=10.0), pr(SAT2_B, rtt=12.0))
        self.assertEqual(self.ctl.addr_of("sat2", "sat1"), SAT2_IP)
        self.probes("sat1", pr(SAT2_IP, rtt=10.0), pr(SAT2_B, rtt=6.0))              # better, but not by half: stay
        self.assertEqual(self.ctl.addr_of("sat2", "sat1"), SAT2_IP)
        self.probes("sat1", pr(SAT2_IP, rtt=10.0), pr(SAT2_B, rtt=4.0))              # less than half: switch
        self.assertEqual(self.ctl.addr_of("sat2", "sat1"), SAT2_B)
        self.probes("sat1", pr(SAT2_IP, rtt=1.0), pr(SAT2_B, ok=False))              # the current one died: switch at once
        self.assertEqual(self.ctl.addr_of("sat2", "sat1"), SAT2_IP)

    def test_a_stranger_that_answers_small_pings_is_not_the_peer(self):
        """12-25, live: the server advertised its Docker bridge; from the other machine that address left through the internet
        box and a provider's router answered it faster than the server on the LAN, so the lab's cables ended there."""
        self.probes("sat1", pr(SAT2_IP, rtt=14.8, mtu=1472), pr(SAT2_B, rtt=5.1, mtu=None))
        self.assertEqual(self.ctl.path_addr("sat1", "sat2"), SAT2_IP)
        self.ctl._path[("sat1", "sat2")] = SAT2_B                                    # chosen before: left at once, not kept as "good enough"
        self.assertEqual(self.ctl.path_addr("sat1", "sat2"), SAT2_IP)
        self.probes("sat1", pr(SAT2_IP, ok=False), pr(SAT2_B, rtt=5.1, mtu=None))    # the only one that answers (a VPN's small packets)
        self.assertEqual(self.ctl.path_addr("sat1", "sat2"), SAT2_B)

    def test_the_address_where_the_machines_own_agent_answers_wins(self):
        """12-25: a stranger that carries full-size packets, faster than the peer, was still taken for it."""
        who = lambda row, w: {**row, "who": w}
        self.probes("sat1", who(pr(SAT2_IP, rtt=14.8), True), who(pr(SAT2_B, rtt=1.0), False))
        self.assertEqual(self.ctl.path_addr("sat1", "sat2"), SAT2_IP)
        self.probes("sat1", pr(SAT2_IP, rtt=14.8), who(pr(SAT2_B, rtt=1.0), False))        # a firewall kept the question out
        self.assertEqual(self.ctl.path_addr("sat1", "sat2"), SAT2_IP)
        m = self.ctl.store.get("sat2"); m.fp = "ab" * 32; self.ctl.store.upsert(m)
        rows = {r["peer"]: r for r in self.ctl.get_desired("sat1")["probe"]}
        self.assertEqual((rows[SAT2_B], rows[MASTER_IP]), ({"peer": SAT2_B, "port": self.ctl.agent_port, "fp": "ab" * 32}, {"peer": MASTER_IP}))

    def test_the_agent_asks_who_answers(self):
        """Over a real listener: its own certificate, another one, nobody, and a server that does not say whom it means."""
        import hashlib, pairing, ssl
        d = agent_dir()
        cert, key = pairing.ensure_cert(d)
        for name, src in (("cert.pem", cert), ("key.pem", key)):
            with open(src, "rb") as f, open(os.path.join(d, name), "wb") as g:
                g.write(f.read())
        srv = pairing._Server(("127.0.0.1", 0), pairing.BaseHTTPRequestHandler)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); tls.load_cert_chain(cert, key)
        srv.socket = tls.wrap_socket(srv.socket, server_side=True)
        import threading
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        with open(cert) as f:
            fp = hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()
        row = {"peer": "127.0.0.1", "port": srv.server_address[1], "fp": fp}
        try:
            self.assertIs(twinax_agent.peer_is(row, d), True)
            self.assertIs(twinax_agent.peer_is({**row, "fp": "0" * 64}, d), False)
            self.assertIsNone(twinax_agent.peer_is({"peer": "127.0.0.1"}, d))
            a = twinax_agent.Agent(d, link=OK(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
            a.desired["probe"] = [row]
            a.launcher = mock.Mock()
            with mock.patch.object(twinax_agent, "probe_peer", lambda p, sh: pr(p, mtu=1472)):
                a.run_probes(["127.0.0.1"])
            self.assertIs(a.probes["127.0.0.1"]["who"], True)
        finally:
            srv.shutdown(); srv.server_close()
        self.assertIsNone(twinax_agent.peer_is(row, d))             # refused: its agent may be restarting

    def test_an_agent_that_restarts_keeps_its_address(self):
        """The review before 0.5.10: a refusal ranked below silence, so while a machine's agent restarted, the stranger at its
        Docker address (pings, drops the port) took the cables for 5 minutes. One silent look is forgiven, not two."""
        a = twinax_agent.Agent(agent_dir(), link=OK(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
        a.desired["probe"] = [{"peer": p, "port": 8491, "fp": "ab" * 32} for p in (SAT2_IP, SAT2_B)]
        a.launcher = mock.Mock()
        says = {SAT2_IP: True, SAT2_B: None}
        rtt = {SAT2_IP: 14.8, SAT2_B: 1.0}

        def look():
            with mock.patch.object(twinax_agent, "probe_peer", lambda p, sh: pr(p, rtt=rtt[p])), \
                    mock.patch.object(twinax_agent, "peer_is", lambda row, d: says[row["peer"]]):
                a.run_probes([SAT2_IP, SAT2_B])
            self.probes("sat1", *a.probes.values())
            return self.ctl.path_addr("sat1", "sat2")
        self.assertEqual(look(), SAT2_IP)
        says[SAT2_IP] = None
        self.assertEqual(look(), SAT2_IP)
        look()
        self.assertNotIn("who", a.probes[SAT2_IP])                  # silent twice: no longer said to be proven
        says[SAT2_IP] = True; look(); says[SAT2_IP] = False; look()
        self.assertIs(a.probes[SAT2_IP]["who"], False)              # another agent answers there: at once

    def test_a_machine_whose_qemu_is_not_the_clusters_is_named(self):
        """12-22: a reinstall dropped the cluster's QEMU on every machine and no screen or check said so."""
        def seen(want, own="10.2.4", sat="6.2.0", state="healthy"):
            for mid, v in (("sat1", own), ("sat2", sat)):          # sat1 plays the agent beside the server: it starts the server's devices
                m = self.ctl.store.get(mid)
                m.state, m.caps = state, {"qemu_version": v, **({"agent_port": 1} if mid == "sat1" else {})}
                self.ctl.store.upsert(m)
            with mock.patch.object(self.ctl, "twinax_qemu", lambda: want and {"version": want}):
                return [m.get("other_qemu") for m in self.ctl.view()["members"][1:]]
        off = {"has": "6.2.0", "want": "10.2.4"}
        self.assertEqual(seen("10.2.4"), [None, off])
        self.assertEqual(seen("10.2.4", sat="10.2.4"), [None, None])
        self.assertEqual(seen(None), [None, off])                                 # none turned on: against this server's own
        self.assertEqual(seen("10.2.4", own="10.2.2", sat="10.2.4"), [{"has": "10.2.2", "want": "10.2.4"}, None])
        self.assertEqual(seen("10.2.4", state="offline"), [None, None])
        self.assertEqual(seen("10.2.4", sat=None), [None, None])

    def test_no_working_address_means_no_path_in_either_direction(self):
        self.assertEqual(self.ctl.cant_reach("sat1"), [])
        self.probes("sat1", pr(SAT2_IP, ok=False), pr(SAT2_B, ok=False))
        self.assertFalse(self.ctl.reachable("sat1", "sat2"))
        self.assertFalse(self.ctl.reachable("sat2", "sat1"))
        self.assertEqual((self.ctl.cant_reach("sat1"), self.ctl.cant_reach("sat2")), (["lab-pc"], ["evepro"]))
        card = {m["id"]: m for m in self.ctl.view()["members"]}
        self.assertEqual((card["sat1"]["no_path"], card["sat2"]["no_path"], card["master"]["no_path"]), (["lab-pc"], ["evepro"], []))
        self.assertTrue(self.ctl.reachable("master", "sat1"))
        self.state("sat2", "offline")                                              # a machine that is not usable is not mentioned
        self.assertEqual(self.ctl.view()["members"][1]["no_path"], [])

    def test_the_tunnel_end_follows_a_path_change_in_place(self):
        self.ctl.desired.put("sat1", entry(2, remotes=[SAT2_IP]))
        v = self.ctl.desired.version("sat1")
        self.probes("sat1", pr(SAT2_IP, rtt=40.0), pr(SAT2_B, rtt=3.0))
        self.assertEqual(self.ctl.desired.get("sat1")["devices"][0]["ports"][0]["net_remotes"], [SAT2_B])
        self.assertGreater(self.ctl.desired.version("sat1"), v)
        v = self.ctl.desired.version("sat1")
        self.probes("sat1", pr(SAT2_IP, rtt=40.0), pr(SAT2_B, rtt=3.0))              # same answer: no churn
        self.assertEqual(self.ctl.desired.version("sat1"), v)

    def test_a_pair_with_no_path_keeps_its_old_end_until_one_returns(self):
        self.ctl.desired.put("sat1", entry(2, remotes=[SAT2_IP]))
        self.probes("sat1", pr(SAT2_IP, ok=False), pr(SAT2_B, ok=False))
        self.assertEqual(self.ctl.desired.get("sat1")["devices"][0]["ports"][0]["net_remotes"], [SAT2_IP])

    def test_ports_use_the_pair_path(self):
        self.probes("sat1", pr(SAT2_IP, ok=False), pr(SAT2_B, rtt=3.0))
        view = {"nodes": {1: {"interfaces": {0: {"network_id": 1}}, "ethernet": "1", "type": "vpcs"},
                          2: {"interfaces": {0: {"network_id": 1}}, "ethernet": "1", "type": "vpcs"}}, "networks": {1: {}}}
        ports = clusterspec.ports_of(LAB, view, 1, 1, {"1": "sat1", "2": "sat2"}, self.ctl.addr_of, None)
        self.assertEqual(ports[0]["net_remotes"], [SAT2_B])

    def test_a_held_two_port_network_is_sent_without_its_mark(self):
        """Second pass P-19: while a web gateway or the lab browser uses it, a two-port network stays on its bridge."""
        view = {"nodes": {1: {"interfaces": {0: {"network_id": 1}}, "ethernet": "1", "type": "vpcs"},
                          2: {"interfaces": {0: {"network_id": 1}}, "ethernet": "1", "type": "vpcs"}}, "networks": {1: {}}}
        ports = lambda: clusterspec.ports_of(LAB, view, 1, 1, {"1": "sat1", "2": "sat1"}, self.ctl.addr_of, None)
        self.assertEqual(ports()[0].get("net_ends"), 2)
        clusterspec.hold_net(LAB, 1, "web gateway")
        try:
            self.assertNotIn("net_ends", ports()[0])
        finally:
            clusterspec.release_net(LAB, 1, "web gateway")
        self.assertEqual(ports()[0].get("net_ends"), 2)

    def test_dial_fallback_keeps_the_typed_address_first_and_remembers_what_worked(self):
        m = self.ctl.store.get("sat1")
        self.assertEqual(self.ctl._dial_order(m), [SAT_IP, SAT_B])
        tried = []

        def push(member, addr, src):
            tried.append(addr)
            return addr == SAT_B
        with mock.patch.object(self.ctl, "_push", push):
            self.assertTrue(self.ctl.push_master(m, MASTER_IP))
        self.assertEqual(tried, [SAT_IP, SAT_B])
        got = self.ctl.store.get("sat1")
        self.assertEqual((got.dial, got.addr), (SAT_B, SAT_IP))                     # the typed one stays the user's record
        self.assertEqual(self.ctl.addr_of("sat1"), SAT_B)
        with mock.patch.object(self.ctl, "_push", lambda member, addr, src: addr == SAT_IP):
            self.assertTrue(self.ctl.push_master(got, MASTER_IP))
        self.assertEqual((self.ctl.store.get("sat1").dial, self.ctl.addr_of("sat1")), ("", SAT_IP))

    def test_an_address_another_machine_has_too_is_never_dialled(self):
        """The server called its own VM bridge 192.168.122.1, which every host has, every 30 s while a member was off."""
        hb(self.ctl, "sat1", 2, addrs=[SAT_IP, "192.168.122.1"])
        hb(self.ctl, "sat2", 2, addrs=[SAT2_IP, "192.168.122.1"])
        tried = []
        with mock.patch.object(self.ctl, "_push", lambda member, addr, src: tried.append(addr)):
            self.ctl.push_master(self.ctl.store.get("sat1"), MASTER_IP)
        self.assertEqual(tried, [SAT_IP])
        m = self.ctl.store.get("sat1"); m.dial = "192.168.10.20"; self.ctl.store.upsert(m)        # its own agent answered there last,
        hb(self.ctl, "sat2", 2, addrs=[SAT2_IP, "192.168.122.1", "192.168.10.20"])                 # another machine had it once
        tried.clear()
        with mock.patch.object(self.ctl, "_push", lambda member, addr, src: tried.append(addr)):
            self.ctl.push_master(self.ctl.store.get("sat1"), MASTER_IP)
        self.assertEqual(tried, [SAT_IP, "192.168.10.20"])

    def test_nothing_answers_keeps_things_as_they_were(self):
        with mock.patch.object(self.ctl, "_push", lambda member, addr, src: False):
            self.assertFalse(self.ctl.push_master(self.ctl.store.get("sat1"), MASTER_IP))
        self.assertEqual(self.ctl.store.get("sat1").dial, "")


class Placement(unittest.TestCase):
    """A on the master, B on s1, C on s2; s1 and s2 have no path to each other."""
    ms = [{"id": i, "name": i, "state": "healthy", "free_mb": 9000, "total_mb": 10000, "caps": {"kvm": True, "vpcs": True}} for i in ("master", "s1", "s2")]
    reach = staticmethod(lambda a, b: a == b or {a, b} != {"s1", "s2"})

    def dev(self, n):
        return {"node": n, "name": f"R{n}", "type": "qemu", "ram": 1024, "image": "x"}

    def test_a_device_is_never_put_where_a_cabled_neighbour_cannot_be_reached(self):
        got, skipped = autoplace.plan([self.dev(1)], self.ms, {}, None, {1: {2}}, {2: "s1"}, self.reach)
        self.assertNotEqual(got[1], "s2")
        self.assertEqual(skipped, {})

    def test_no_machine_left_means_skipped_with_a_reason(self):
        ms = [m for m in self.ms if m["id"] != "master"]
        got, skipped = autoplace.plan([self.dev(1)], ms, {}, None, {1: {2}}, {2: "s1"}, lambda a, b: a == b)
        self.assertEqual(got, {1: "s1"})                                             # next to its neighbour: fine
        got, skipped = autoplace.plan([self.dev(1)], ms, {}, None, {1: {2, 3}}, {2: "s1", 3: "s2"}, self.reach)
        self.assertEqual(got, {})
        self.assertIn("can reach", skipped[1])

    def test_a_pin_that_breaks_a_cable_is_skipped_naming_both_machines(self):
        got, skipped = autoplace.plan([self.dev(1)], self.ms, {1: "s2"}, None, {1: {2}}, {2: "s1"}, self.reach)
        self.assertEqual(got, {})
        self.assertIn("s2", skipped[1])
        self.assertIn("s1", skipped[1])

    def test_without_a_reach_function_nothing_changes(self):
        got, _ = autoplace.plan([self.dev(1)], self.ms, {1: "s2"}, None, {1: {2}}, {2: "s1"})
        self.assertEqual(got, {1: "s2"})


class Pins(Cluster):
    def setUp(self):
        super().setUp()
        hb(self.ctl, "sat1", 1, addrs=[SAT_IP])
        hb(self.ctl, "sat2", 1, addrs=[SAT2_IP])
        self.ctl.report("sat1", {"v": 0, "running": [], "probes": [pr(SAT2_IP, ok=False)]})

    def test_a_manual_pin_that_breaks_a_cable_is_refused_naming_both(self):
        self.ctl.placement.set(LAB, 2, "sat1")
        why = self.ctl.pin_conflict(LAB, 1, "sat2", {2})
        self.assertIn("lab-pc", why)
        self.assertIn("evepro", why)
        self.assertIsNone(self.ctl.pin_conflict(LAB, 1, "master", {2}))
        self.assertIsNone(self.ctl.pin_conflict(LAB, 1, "sat1", {2}))
        self.assertIsNone(self.ctl.pin_conflict(LAB, 1, "sat2", {3}))               # a neighbour not placed anywhere: on the master

    def test_a_pin_away_from_a_device_on_the_same_nat_is_refused(self):
        """Audit 12-13, E2-03: a NAT (or private) cloud is made on each machine separately: a device moved or pinned away
        from the others on it lands on another copy of that network, reaching none of them."""
        self.ctl.placement.set(LAB, 2, "sat1")
        why = self.ctl.pin_conflict(LAB, 1, "sat2", set(), local=[2])
        self.assertIn("one machine only", why)
        self.assertIsNone(self.ctl.pin_conflict(LAB, 1, "sat1", set(), local=[2]))
        self.assertIsNone(self.ctl.pin_conflict(LAB, 1, "sat2", set()))             # not on such a network: any machine

    def test_two_stopped_devices_on_one_nat_can_be_pinned_together(self):
        """Duet's round 3, A-N3: one with no machine yet was taken as on the master, so each pin was refused because of the
        other, and nothing moved both."""
        for n, peer in ((1, 2), (2, 1)):
            self.assertIsNone(self.ctl.pin_conflict(LAB, n, "sat1", set(), local={peer: ["nat"]}))
            self.ctl.placement.set(LAB, n, "sat1")
        self.assertIn("one machine only", self.ctl.pin_conflict(LAB, 1, "sat2", set(), local={2: ["nat"]}))

    def test_a_pin_to_another_machine_that_bridges_the_same_cloud_is_taken(self):
        """Duet's round 3, E2-N1."""
        self.ctl.placement.set(LAB, 2, "sat1")
        bridge = lambda iface: {"outside": [{"tag": "pnet1", "iface": iface, "usable": True}]}
        for mid, addr, iface in (("sat1", SAT_IP, "pnet1"), ("sat2", SAT2_IP, "br0")):
            hb(self.ctl, mid, 2, addrs=[addr], caps=bridge(iface))
        self.assertIsNone(self.ctl.pin_conflict(LAB, 1, "sat2", set(), local={2: ["pnet1"]}))
        self.assertIn("one machine only", self.ctl.pin_conflict(LAB, 1, "sat2", set(), local={2: ["nat", "pnet1"]}))
        hb(self.ctl, "sat2", 3, addrs=[SAT2_IP], caps=bridge("private:1"))
        self.assertIn("one machine only", self.ctl.pin_conflict(LAB, 1, "sat2", set(), local={2: ["pnet1"]}))


if __name__ == "__main__":
    unittest.main()

"""Adding a member by its IP: the master dials the agent (real TLS sockets on 127.0.0.1), pins it and pairs it."""
import errno, json, os, ssl, subprocess, sys, tempfile, threading, types, unittest
from unittest import mock

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # never the real twinax QEMU a member agent installed here
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import cluster, pairing, pki


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def fake_agent(d, window_s=1800, name="sat", clock=None):
    """An unpaired agent's listener on a free port. Returns (server, port)."""
    srv = pairing.pairing_server(d, "0.3.0", lambda: {"ram_mb": 4000}, name=lambda: name, host="127.0.0.1", port=0, window_s=window_s,
                                 **({"now": clock} if clock else {}))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


class Add(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.agent_dir = tempfile.mkdtemp(dir=self.tmp.name)
        self.srv, self.port = fake_agent(self.agent_dir, clock=self.clock)
        self.route = ("192.168.1.10", False)
        self.ctl = cluster.Controller(os.path.join(self.tmp.name, "m"), now=self.clock, sleep=self.clock.sleep,
                                      route=lambda ip: self.route, agent_port=self.port)

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def test_issue_and_verify_chain(self):
        cert, key = pki.issue(self.tmp.name, "abc")
        p = os.path.join(self.tmp.name, "x.pem")
        open(p, "w").write(cert)
        ca, _ = pki.ensure_ca(self.tmp.name)
        r = subprocess.run(["openssl", "verify", "-CAfile", ca, p], capture_output=True, text=True)
        self.assertIn("OK", r.stdout)
        self.assertEqual(oct(os.stat(os.path.join(self.tmp.name, "ca.key")).st_mode & 0o777), "0o600")

    def test_add_pairs_the_agent_with_the_routes_source_address(self):
        r = self.add()
        m = self.ctl.store.get(r["member"])
        self.assertEqual((m.name, m.addr, m.via, m.state), ("sat", "10.9.8.7", "192.168.1.10", "unreachable"))   # until its first heartbeat
        self.assertEqual(m.caps["ram_mb"], 4000)
        self.assertFalse(r["connected"])                         # nobody sent a heartbeat in this test
        for f in ("cert.pem", "key.pem", "ca.pem", "id"):
            self.assertEqual(oct(os.stat(os.path.join(self.agent_dir, f)).st_mode & 0o777), "0o600", f)
        self.assertEqual(json.load(open(os.path.join(self.agent_dir, "master.json"))), {"m": "192.168.1.10", "p": cluster.PORT})
        self.assertEqual(m.fp, __import__("hashlib").sha256(ssl.PEM_cert_to_DER_cert(open(os.path.join(self.agent_dir, "listen.pem")).read())).hexdigest())
        self.assertTrue(self.srv.done.is_set())

    def add(self, ip="10.9.8.7"):
        return self.ctl.add_member(ip, session=lambda i, port, t: pairing.Session("127.0.0.1", self.port, t))

    def test_the_agent_on_this_host_pairs_itself_as_an_ordinary_member(self):
        self.route = ("10.9.8.7", True)                           # our own address (default route's source)
        # dialled on loopback, kept under this machine's own address (second pass 12-08, P-14)
        sess = lambda i, port, t: (self.assertEqual((i, port), ("127.0.0.1", cluster.LOCAL_AGENT_PORT)), pairing.Session("127.0.0.1", self.port, t))[1]
        with mock.patch.object(cluster, "_tcp_open", lambda h, p: False):
            self.assertIsNone(self.ctl.adopt_local_agent(session=sess))   # no agent here (no twinax-master package): nothing
        with mock.patch.object(cluster, "_tcp_open", lambda h, p: True):
            r = self.ctl.adopt_local_agent(session=sess)
            m = self.ctl.store.get(r["member"])
            self.assertEqual((m.addr, m.via, m.caps["agent_port"]), ("10.9.8.7", "10.9.8.7", cluster.LOCAL_AGENT_PORT))
            self.assertEqual(json.load(open(os.path.join(self.agent_dir, "master.json"))), {"m": "10.9.8.7", "p": cluster.PORT})
            self.assertIsNone(self.ctl.adopt_local_agent(session=sess))   # once
        with self.assertRaisesRegex(ValueError, "that is this server"):
            self.ctl.add_member("10.9.8.8")                       # typed by the admin: still refused

    def test_another_installs_own_agent_from_a_backup_is_never_taken_for_this_ones(self):
        """Second pass 12-08, P-22 (audit M116): a restored backup's list holds the old server's own agent; this server never
        paired its own and every start said its agent was not running."""
        import tempfile as tf
        self.route = ("10.9.8.7", True)
        sess = lambda i, port, t: pairing.Session("127.0.0.1", self.port, t)
        dropin = tf.NamedTemporaryFile(); self.addCleanup(dropin.close)
        ghost = lambda: self.ctl.store.upsert(cluster.cs.Member(id="oldown1", name="old-server", addr="10.1.1.1",
                                                        caps={"agent_port": cluster.LOCAL_AGENT_PORT}))
        with mock.patch.object(cluster, "MASTER_DROPIN", dropin.name), mock.patch.dict(os.environ, {"TWINAX_AGENT_DIR": self.agent_dir}), \
                mock.patch.object(cluster, "_tcp_open", lambda h, p: True):
            ghost()                                                     # a fresh server, the old one's list restored
            r = self.ctl.adopt_local_agent(session=sess)
            self.assertIsNone(self.ctl.store.get("oldown1"))
            mine = self.ctl.store.get(r["member"])
            self.assertEqual(mine.caps["agent_port"], cluster.LOCAL_AGENT_PORT)
            self.assertIsNone(self.ctl.adopt_local_agent(session=sess))   # its own row stays: nothing to do
            # the backup's keys and list replace the live ones: ours is paired under an id no row has
            self.ctl.store.remove(mine.id)
            ghost()
            asked = []                         # never this machine's own systemctl: it asked the owner for a password (12-25)
            with mock.patch.dict(sys.modules, {"core": types.SimpleNamespace(tool=lambda argv, **kw: asked.append(argv))}):
                self.assertIsNone(self.ctl.adopt_local_agent(session=sess))
            self.assertEqual(asked, [["systemctl", "restart", "--no-block", "twinax-agent.service"]])
            self.assertIsNone(self.ctl.store.get("oldown1"))
            self.assertFalse(pairing.paired(self.agent_dir))               # unpaired on this machine: paired on a later round

    def test_the_servers_own_agent_is_told_a_new_address_of_this_server(self):
        """Test master 12-09: restarted on a new DHCP address, the server's own agent kept dialling the old one, was never
        dialled again (it had said it was powering off) and no device could start here."""
        import tempfile as tf
        self.route = ("10.9.8.7", True)
        sess = lambda i, port, t: pairing.Session("127.0.0.1", self.port, t)
        dropin = tf.NamedTemporaryFile(); self.addCleanup(dropin.close)
        with mock.patch.object(cluster, "MASTER_DROPIN", dropin.name), mock.patch.dict(os.environ, {"TWINAX_AGENT_DIR": self.agent_dir}), \
                mock.patch.object(cluster, "_tcp_open", lambda h, p: True):
            mid = self.ctl.adopt_local_agent(session=sess)["member"]
            m = self.ctl.store.get(mid); m.state = "powered_off"; self.ctl.store.upsert(m)
            told = []
            self.ctl._push = lambda mm, a, src: told.append((mm.addr, a, src)) or True
            moved = []
            self.ctl._addr_changed = lambda old, new, who: moved.append((old, new))
            self.assertIsNone(self.ctl.adopt_local_agent(session=sess))
            self.assertEqual(told, [])                                    # its address is still ours: nothing to do
            self.ctl.route = lambda ip: ("10.9.8.99", ip == "10.9.8.99")    # this machine now has another address
            self.assertIsNone(self.ctl.adopt_local_agent(session=sess))
            self.assertEqual(told, [("10.9.8.99", "127.0.0.1", "10.9.8.99")])
            self.assertEqual(self.ctl.store.get(mid).addr, "10.9.8.99")
            self.assertIsNone(self.ctl.adopt_local_agent(session=sess))
            self.assertEqual(len(told), 1)                                # once
            # final review 12-09, Opus 4 / C10: no default route (an offline lab host): the old address stayed for good
            self.ctl.route = lambda ip: (None, ip == "127.0.0.1")         # this machine has no address but loopback now
            self.assertIsNone(self.ctl.adopt_local_agent(session=sess))
            self.assertEqual(told[-1], ("127.0.0.1", "127.0.0.1", "127.0.0.1"))
            self.assertFalse([x for x in moved if x[1].startswith("127.")])   # never loopback as the members' tunnel end (agy 13)
            n = len(told)
            self.assertIsNone(self.ctl.adopt_local_agent(session=sess))
            self.assertEqual(len(told), n)                                # loopback while it has no other: stays
            # recheck F6 (12-09): the network came back: loopback "is still ours", so it stayed for good
            self.ctl.route = lambda ip: ("10.9.8.50", ip in ("127.0.0.1", "10.9.8.50"))
            self.assertIsNone(self.ctl.adopt_local_agent(session=sess))
            self.assertEqual((told[-1], self.ctl.store.get(mid).addr), (("10.9.8.50", "127.0.0.1", "10.9.8.50"), "10.9.8.50"))
            self.ctl.route = lambda ip: (None, ip in ("127.0.0.1", "10.1.1.5"))   # an address of its own, no default route
            m = self.ctl.store.get(mid); m.addr = "10.9.8.99"; self.ctl.store.upsert(m)
            self.assertIsNone(self.ctl.adopt_local_agent(session=sess, addrs=["10.1.1.5"]))
            self.assertEqual(told[-1], ("10.1.1.5", "127.0.0.1", "10.1.1.5"))
            self.assertEqual(moved[0], ("10.9.8.7", "10.9.8.99"))              # a real change: the members follow it

    def test_a_server_with_no_address_of_its_own_still_pairs_its_agent(self):
        """Second pass 12-08, P-14: with no default route and no member, no address was found and the server's own agent
        was never dialled: no device could start on that server."""
        self.route = (None, False)                                # no route to anywhere
        sess = lambda i, port, t: (self.assertEqual((i, port), ("127.0.0.1", cluster.LOCAL_AGENT_PORT)), pairing.Session("127.0.0.1", self.port, t))[1]
        with mock.patch.object(cluster, "_tcp_open", lambda h, p: h == "127.0.0.1"):
            r = self.ctl.adopt_local_agent(session=sess)
        m = self.ctl.store.get(r["member"])
        self.assertEqual((m.addr, m.caps["agent_port"]), ("127.0.0.1", cluster.LOCAL_AGENT_PORT))
        self.assertEqual(json.load(open(os.path.join(self.agent_dir, "master.json"))), {"m": "127.0.0.1", "p": cluster.PORT})
        with self.assertRaisesRegex(ValueError, "enter the IPv4 address"):
            self.ctl.add_member("127.0.0.1")                      # typed by an admin: loopback is never a member

    def test_only_one_pairing(self):
        self.add()
        with self.assertRaisesRegex(ValueError, "already in the cluster"):
            self.add()                                           # same ip
        with self.assertRaisesRegex(ValueError, "already in the cluster|paired with another master"):
            self.add("10.9.8.8")                                 # the agent now says it is paired
        self.assertEqual(len(self.ctl.store.all()), 1)
        m = self.ctl.store.all()[0]                              # it came back on a new address the master already dials
        m.dial, m.addrs = "10.9.8.9", ["10.9.8.9"]
        self.ctl.store.upsert(m)
        with self.assertRaisesRegex(ValueError, "already in the cluster"):
            self.ctl.add_member("10.9.8.9", session=lambda *a: self.fail("an address the master dials is never dialled again"))
        m.dial, m.addrs = "", ["10.9.8.10"]                      # only advertised (a bridge every host may have): dialled first
        self.ctl.store.upsert(m)
        def refused(*a):
            raise ssl.SSLError("the paired agent wants a client certificate")
        with self.assertRaisesRegex(ValueError, "already in the cluster \\(it has the address 10.9.8.10\\)"):
            self.ctl.add_member("10.9.8.10", session=refused)

    def test_paired_to_another_master_says_so(self):
        pairing._write(os.path.join(self.agent_dir, "cert.pem"), "x"); pairing._write(os.path.join(self.agent_dir, "id"), "other")
        with self.assertRaisesRegex(ValueError, "paired with another master"):
            self.add()
        self.assertEqual(self.ctl.store.all(), [])

    def test_window_closed(self):
        srv2, port2 = fake_agent(tempfile.mkdtemp(dir=self.tmp.name), window_s=0)
        try:
            with self.assertRaisesRegex(ValueError, "stopped accepting new pairings"):
                self.ctl.add_member("10.9.8.7", session=lambda i, p, t: pairing.Session("127.0.0.1", port2, t))
        finally:
            srv2.shutdown(); srv2.server_close()
        self.assertEqual(self.ctl.store.all(), [])

    def test_errors_in_plain_words(self):
        for bad in ("", "nope", "127.0.0.1", "0.0.0.0", "1.2.3", "224.0.0.1"):
            with self.assertRaisesRegex(ValueError, "enter the IPv4 address"):
                self.ctl.add_member(bad)
        self.route = (None, False)
        with self.assertRaisesRegex(ValueError, "no route to 10.9.8.7"):
            self.ctl.add_member("10.9.8.7")
        self.route = ("10.9.8.7", True)
        with self.assertRaisesRegex(ValueError, "that is this server"):
            self.ctl.add_member("10.9.8.7")
        self.route = ("192.168.1.10", False)
        free = __import__("socket").socket(); free.bind(("127.0.0.1", 0)); closed = free.getsockname()[1]; free.close()
        with self.assertRaisesRegex(ValueError, "agent is not running on 10.9.8.7"):
            self.ctl.add_member("10.9.8.7", session=lambda i, p, t: pairing.Session("127.0.0.1", closed, t))
        plain = __import__("socket").socket(); plain.bind(("127.0.0.1", 0)); plain.listen(1)       # something that is not an agent
        threading.Thread(target=lambda: plain.accept()[0].close(), daemon=True).start()
        with self.assertRaisesRegex(ValueError, "not answer as a twinax lab agent"):
            self.ctl.add_member("10.9.8.7", session=lambda i, p, t: pairing.Session("127.0.0.1", plain.getsockname()[1], t))
        plain.close()
        for e in (OSError(errno.EHOSTUNREACH, "No route to host"), OSError(errno.ENETUNREACH, "x"), TimeoutError()):
            def silent(i, p, t, e=e):                       # off on our own network, no way there, off behind a router
                raise e
            with self.assertRaisesRegex(ValueError, "10.9.8.7 does not answer: check the address, that the machine is on"):
                self.ctl.add_member("10.9.8.7", session=silent)
        self.assertEqual(self.ctl.store.all(), [])

    def test_clock_off_refused(self):
        self.srv.shutdown(); self.srv.server_close()
        self.srv, self.port = fake_agent(self.agent_dir, clock=lambda: self.clock.t - 400)
        with self.assertRaisesRegex(ValueError, "more than 5 minutes off"):
            self.add()
        self.assertEqual(self.ctl.store.all(), [])

    def test_hb_rejected_when_cert_cn_mismatch_and_reply_carries_the_source(self):
        mid = self.add()["member"]
        with self.assertRaises(PermissionError):
            self.ctl.heartbeat("someone-else", {"id": mid, "seq": 1})
        r = self.ctl.heartbeat(mid, {"id": mid, "seq": 1, "rtt_ms": 5})
        self.assertEqual((r["state"], r["master"]), ("healthy", "192.168.1.10"))

    def test_a_member_never_makes_itself_this_servers_own_agent(self):
        """Audit 12-13, E2-06: a member that reported caps.agent_port became "the agent on this server" (dialled on that
        port, given this host's devices). Only this server's own agent, found on this very machine, keeps the mark."""
        mid = self.add()["member"]
        hb = {"id": mid, "seq": 1, "rtt_ms": 5, "caps": {"arch": "x86_64", "agent_port": 8492}}
        with mock.patch.object(self.ctl, "_own_agent_id", return_value="someone-else"):
            self.ctl.heartbeat(mid, hb)
        self.assertNotIn("agent_port", self.ctl.store.get(mid).caps)
        with mock.patch.object(self.ctl, "_own_agent_id", return_value=mid):
            self.ctl.heartbeat(mid, {**hb, "seq": 2})
        self.assertEqual(self.ctl.store.get(mid).caps["agent_port"], 8492)

    def test_this_servers_own_agent_copies_nothing_while_no_other_machine_could_use_it(self):
        """Second pass 12-08, P-13 (the lead's answer to question 16): on a one-machine server its own agent copied every
        disk to the same machine, and made a last copy before each stop."""
        mid = self.add()["member"]
        r = self.ctl.heartbeat(mid, {"id": mid, "seq": 1, "rtt_ms": 5})
        self.assertNotIn("copy", r)                                       # a member: copies as before
        m = self.ctl.store.get(mid); m.caps = {**(m.caps or {}), "agent_port": 8492}; self.ctl.store.upsert(m)
        r = self.ctl.heartbeat(mid, {"id": mid, "seq": 2, "rtt_ms": 5})
        self.assertIs(r["copy"], False)                                   # this server's own, alone: no copies
        other = type(m)(**{**vars(m), "id": "other", "name": "other", "caps": {}})
        self.ctl.store.upsert(other)
        r = self.ctl.heartbeat(mid, {"id": mid, "seq": 3, "rtt_ms": 5})
        self.assertNotIn("copy", r)                                       # another machine could take its devices: copies

    def test_every_member_hears_the_nat_switch_and_this_servers_own_agent_does_not(self):
        """Re-audit 12-14, E2-01: no member was told. The server's own agent reads the file the server writes itself."""
        mid = self.add()["member"]
        beat = lambda n: self.ctl.heartbeat(mid, {"id": mid, "seq": n, "rtt_ms": 5})
        self.assertNotIn("nat", beat(1))                                  # the settings are not read yet: nothing is said
        self.ctl.nat = lambda: {"on": False, "block_lan": True}
        self.assertEqual(beat(2)["nat"], {"on": False, "block_lan": True})
        with mock.patch.object(self.ctl, "_own_agent_id", return_value=mid):
            self.assertNotIn("nat", beat(3))

    def test_an_older_agents_wall_line_reaches_the_card_as_one_plain_sentence(self):
        """Owner 12-03: workstation (agent 0.7.15 till the final version) showed "no memory wall for labs: ... (4177 MB of
        1553 MB) ...". The master words it for every agent before 0.7.17; other notes pass as they are."""
        mid = self.add()["member"]
        why = "this machine's own programs use more than its reserve (4177 MB of 1553 MB): the lab devices could still grow"
        self.ctl.heartbeat(mid, {"id": mid, "seq": 1, "res": {"wall": {"ok": False, "why": why}},
                                 "notes": [f"no memory wall for labs: {why}; each running device is counted at its full RAM", "disk 91 % full"]})
        self.assertEqual(self.ctl.store.get(mid).res["notes"],
                         ["Labs on this machine have no memory limit right now: this machine's own programs are using the memory kept for them.",
                          "disk 91 % full"])
        self.ctl.heartbeat(mid, {"id": mid, "seq": 2, "res": {"wall": {"ok": True}}, "notes": ["no memory wall for labs: stale"]})
        self.assertEqual(self.ctl.store.get(mid).res["notes"], [])

    def test_source_change_rewrites_peers_and_bumps(self):
        mid = self.add()["member"]
        self.ctl.heartbeat(mid, {"id": mid, "seq": 1})
        self.ctl.desired.put(mid, {"lab": "L", "node": 1, "ports": [{"net_remotes": ["192.168.1.10"]}]})
        v = self.ctl.desired.version(mid)
        self.route = ("172.16.0.2", False); self.clock.t += 60                 # the master moved networks
        r = self.ctl.heartbeat(mid, {"id": mid, "seq": 2})
        self.assertEqual(r["master"], "172.16.0.2")
        self.assertEqual(self.ctl.desired.get(mid)["devices"][0]["ports"][0]["net_remotes"], ["172.16.0.2"])
        self.assertGreater(self.ctl.desired.version(mid), v)

    def test_master_is_never_removable_or_drainable(self):
        for fn in (lambda: self.ctl.remove_member("master"), lambda: self.ctl.set_state("master", "draining")):
            with self.assertRaisesRegex(ValueError, "the server itself"):
                fn()
        self.assertEqual(self.ctl.view()["members"][0]["id"], "master")

    def test_view_sends_quiet_seconds_on_the_masters_own_clock(self):
        self.ctl.store.upsert(cluster.cs.Member(id="q1", name="q", addr="10.9.9.9", state="unreachable", last_seen=self.clock.t - 41.4))
        got = {m["id"]: m for m in self.ctl.view()["members"]}
        self.assertEqual(got["q1"]["quiet_s"], 41)
        self.assertEqual(got["master"]["quiet_s"], 0)

    def test_view_has_no_address_settings(self):
        self.assertEqual(set(self.ctl.view()), {"members", "pool"})
        open(os.path.join(self.ctl.dir, "settings.json"), "w").write("{}")
        cluster.Controller(self.ctl.dir)                         # the stored master address of the old design goes away
        self.assertFalse(os.path.exists(os.path.join(self.ctl.dir, "settings.json")))

    def test_recheck_pushes_the_new_address_when_the_agent_cannot_reach_us(self):
        mid = self.add()["member"]
        self.ctl.heartbeat(mid, {"id": mid, "seq": 1})
        got = []
        msrv = pairing.master_server(self.agent_dir, got.append, port=0, host="127.0.0.1")
        threading.Thread(target=msrv.serve_forever, daemon=True).start()
        try:
            self.ctl.agent_port = msrv.server_address[1]
            m = self.ctl.store.get(mid); m.addr = "127.0.0.1"; m.state = "unreachable"; self.ctl.store.upsert(m)
            self.route = ("172.16.0.2", False)
            self.assertTrue(self.ctl.push_master(m, "172.16.0.2"))
            self.assertEqual(got, ["172.16.0.2"])
            s = pairing.Session("127.0.0.1", msrv.server_address[1], 3)      # no client certificate: refused at the TLS level
            with self.assertRaises(Exception):
                s.call("/master", {"addr": "1.2.3.4"})
        finally:
            msrv.shutdown(); msrv.server_close()

    def test_a_healthy_agent_is_told_our_address_once_and_again_when_it_changes(self):
        """An agent that failed over to another of our addresses during an outage (e.g. a VPN one) stays healthy there, so the
        unreachable-only recheck never told it our usual address again: the master tells every answering agent once per run and
        whenever its address toward it changes."""
        import time as _t
        mid = self.add()["member"]
        self.ctl.heartbeat(mid, {"id": mid, "seq": 1})
        m = self.ctl.store.get(mid); m.state, m.via = "healthy", "192.168.1.10"; self.ctl.store.upsert(m)
        calls = []
        self.ctl.push_master = lambda mm, src: (calls.append(src), self.ctl._told.__setitem__(mm.id, src))
        self.ctl.recheck_routes(); _t.sleep(0.2)
        self.assertEqual(calls, ["192.168.1.10"])
        self.clock.t += 3600; self.ctl.recheck_routes(); _t.sleep(0.2)
        self.assertEqual(calls, ["192.168.1.10"])                               # told: not again
        m = self.ctl.store.get(mid); m.via = "192.168.1.11"; self.ctl.store.upsert(m)
        self.clock.t += 3600; self.ctl.recheck_routes(); _t.sleep(0.2)
        self.assertEqual(calls, ["192.168.1.10", "192.168.1.11"])
        m = self.ctl.store.get(mid); m.addrs = ["192.168.1.77"]; self.ctl.store.upsert(m)    # new DHCP address: we dial a dead one
        self.clock.t += 3600; self.ctl.recheck_routes(); _t.sleep(0.2)
        self.assertEqual(len(calls), 3)                                         # redialled (push_master tries the advertised ones)

    def test_a_machine_that_said_it_powered_off_is_looked_for_again(self):
        """It may come back after this server moved networks: it cannot reach us, so we dial it (test master 12-09)."""
        import time as _t
        mid = self.add()["member"]
        self.ctl.heartbeat(mid, {"id": mid, "seq": 1})
        m = self.ctl.store.get(mid); m.state, m.via = "powered_off", "192.168.1.10"; self.ctl.store.upsert(m)
        calls = []
        self.ctl.push_master = lambda mm, src: calls.append(src)
        self.route = ("192.168.1.20", False)
        self.ctl.recheck_routes(); _t.sleep(0.2)
        self.assertEqual(calls, ["192.168.1.20"])
        # Antigravity 14: asleep at that first try, and with no address list (an older agent), it was never told again
        self.clock.t += 3 * 3600; self.ctl.recheck_routes(); _t.sleep(0.2)
        self.assertEqual(len(calls), 2)

    def test_ratetest_on_the_existing_listener_needs_a_cluster_certificate(self):
        import http.client, ssl
        mid = self.add()["member"]
        msrv = pairing.master_server(self.agent_dir, lambda a: None, port=0, host="127.0.0.1")
        threading.Thread(target=msrv.serve_forever, daemon=True).start()
        port = msrv.server_address[1]

        def post(client):
            ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
            if client:
                ctx.load_cert_chain(os.path.join(self.agent_dir, "cert.pem"), os.path.join(self.agent_dir, "key.pem"))
            c = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=5)
            c.request("POST", "/ratetest", bytes(300000), {"Content-Type": "application/octet-stream"})
            r = c.getresponse()
            return r.status, r.read()
        try:
            st, body = post(True)                                  # another member's certificate (signed by the same CA)
            self.assertEqual(st, 200)
            self.assertIn(b"300000", body)
            with self.assertRaises(Exception):
                post(False)                                        # no certificate: refused at the TLS level
        finally:
            msrv.shutdown(); msrv.server_close()

    def test_a_removed_members_certificate_is_no_longer_taken(self):
        """Audit 12-13, E2-08: its certificate stays valid under the CA for years; the master's list says who is a member."""
        import http.client, ssl
        mid = self.add()["member"]
        self.assertIn(mid, self.ctl.get_desired(mid)["members"])
        listed = {"ids": {mid}}
        msrv = pairing.master_server(self.agent_dir, lambda a: None, port=0, host="127.0.0.1", members=lambda: listed["ids"])
        threading.Thread(target=msrv.serve_forever, daemon=True).start()

        def post():
            ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
            ctx.load_cert_chain(os.path.join(self.agent_dir, "cert.pem"), os.path.join(self.agent_dir, "key.pem"))
            c = http.client.HTTPSConnection("127.0.0.1", msrv.server_address[1], context=ctx, timeout=5)
            c.request("POST", "/ratetest", bytes(1000), {"Content-Type": "application/octet-stream"})
            return c.getresponse().status
        try:
            self.assertEqual(post(), 200)
            listed["ids"] = {"someone-else"}                       # removed: the master's list no longer names it
            self.assertEqual(post(), 403)
            listed["ids"] = None                                   # not told yet (an older master): the CA alone, as before
            self.assertEqual(post(), 200)
        finally:
            msrv.shutdown(); msrv.server_close()


if __name__ == "__main__":
    unittest.main()


class OnlyTheMasterIsTheMaster(unittest.TestCase):
    def test_a_member_certificate_at_the_masters_address_is_refused(self):
        """Audit 12-13, E2-14: the cluster CA signs every member too; an agent took any of them for its master."""
        import http.server
        tmp = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, tmp, True)
        ca, _ = pki.ensure_ca(tmp)
        files = {}
        for who in ("member-7", "me"):
            c, k = pki.issue(tmp, who)
            files[who] = (os.path.join(tmp, who + ".pem"), os.path.join(tmp, who + ".key"))
            open(files[who][0], "w").write(c)
            open(files[who][1], "w").write(k)
        master = pki.server_files(tmp)

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}")

            def log_message(self, *a):
                pass

        def serve(cert):
            s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(*cert)
            s.socket = ctx.wrap_socket(s.socket, server_side=True)
            threading.Thread(target=s.serve_forever, daemon=True).start()
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)
            return s.server_address[1]
        cctx = ssl.create_default_context(cafile=ca)
        cctx.check_hostname = False
        cctx.load_cert_chain(*files["me"])

        def ask(port):
            c = pairing.MasterHTTPS("127.0.0.1", port, context=cctx, timeout=10)
            try:
                c.request("GET", "/")
                return c.getresponse().status
            finally:
                c.close()
        self.assertEqual(ask(serve(master)), 200)
        with self.assertRaises(ssl.SSLError):
            ask(serve(files["member-7"]))

"""Cluster plan 2, Task 5: the master's side of cross-machine networks and consoles (and stale net_remotes)."""
import os, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # never the real twinax QEMU a member agent installed here
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import cluster, clusterspec
import clusterstate as cs

fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.EXTRA_ROUTES = {}
fake_core.Fail = type("Fail", (Exception,), {})
fake_core.need_lab = lambda user: user["lab"]
fake_core.lab_uuid = lambda lab, cookie: LAB
fake_core.console_port = lambda tenant, node: 32768 + 128 * int(tenant) + int(node)
fake_core.console_port_of = lambda lab, node, tenant=None: fake_core.console_port(tenant or 0, node)   # no kept ports here
fake_core.device_port = lambda lab, node, tenant: fake_core.console_port(tenant, node)
fake_core.console_dial = lambda tenant, node, lab=None: fake_core.console_port(tenant, node)   # no recorder: its own port
fake_term = types.ModuleType("term")
fake_term.ws_handshake = fake_term.ws_send = fake_term.ws_recv = lambda *args: None
with patch.dict(sys.modules, {"core": fake_core, "term": fake_term}):
    import live

LAB, LAB2 = "9858adcd-4628-4df5-a179-9106e3c27500", "11111111-4628-4df5-a179-9106e3c27500"
MASTER_IP, SAT_IP, SAT2_IP = "198.51.100.1", "198.51.100.2", "198.51.100.3"


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def node(nid, typ, net_id):
    return {"id": nid, "name": f"n{nid}", "type": typ, "ethernet": "1", "firstmac": "", "console": "telnet", "image": "viosl2-15.2" if typ == "qemu" else "", "interfaces": {0: {"name": "e0", "network_id": net_id}}}


VIEW = {"nodes": {1: node(1, "vpcs", 1), 2: node(2, "qemu", 1), 3: node(3, "vpcs", 2)}, "networks": {1: {"id": 1, "name": "Net", "type": "bridge"}, 2: {"id": 2, "name": "Net2", "type": "bridge"}}}


def entry(nid=2, remotes=()):
    return {"lab": LAB, "node": nid, "name": f"n{nid}", "type": "qemu" if nid == 2 else "vpcs", "image": "", "cpu": 1, "ram": 0, "ethernet": 1, "console": "telnet",
            "console_port": 32896 + nid, "qemu": None, "ports": [{"iface": 0, "mac": f"00:50:01:00:0{nid}:00", "net_vni": clusterspec.vni(LAB, 1), "net_remotes": list(remotes)}]}


class Cluster(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.src = MASTER_IP                                  # the address of this server that the satellites dial (the route's source)
        self.ctl = cluster.Controller(self.tmp.name, now=self.clock, sleep=lambda s: None, route=lambda ip: (self.src, False))
        for mid, name, ip in (("sat1", "evepro", SAT_IP), ("sat2", "lab-pc", SAT2_IP)):
            self.ctl.store.upsert(cs.Member(id=mid, name=name, addr=ip, via=MASTER_IP, state="healthy", caps={"kvm": True, "vpcs": True}, last_seen=self.clock.t))

    def tearDown(self):
        self.tmp.cleanup()

    def state(self, mid, state):
        m = self.ctl.store.get(mid)
        m.state = state
        self.ctl.store.upsert(m)

    def run_report(self, mid, running, **kw):
        self.ctl.report(mid, {"v": self.ctl.desired.version(mid), "running": running, **kw})


class Ports(unittest.TestCase):
    place = {"2": "sat1"}

    def ports(self, running):
        return clusterspec.ports_of(LAB, VIEW, 2, 1, self.place, {"master": MASTER_IP, "sat1": SAT_IP}.get, running)

    def test_a_tunnel_exists_only_while_a_device_on_the_other_machine_runs(self):
        self.assertEqual(self.ports({2})[0]["net_remotes"], [])                      # the vpc on the master is not up
        self.assertEqual(self.ports({1, 2})[0]["net_remotes"], [MASTER_IP])
        self.assertEqual(self.ports(None)[0]["net_remotes"], [MASTER_IP])            # None = count every placed device (old behaviour)

    def test_build_uses_the_same_ports(self):
        spec = clusterspec.build(LAB, VIEW, 2, 1, {}, 32898, self.place, {"master": MASTER_IP, "sat1": SAT_IP}.get,
                                 lambda k, i: [("virtioa.qcow2", 5)], running={1, 2})
        self.assertEqual(spec["ports"], self.ports({1, 2}))

    def test_a_live_moves_target_counts_beside_the_source(self):
        addr = {"master": MASTER_IP, "sat1": SAT_IP, "sat2": SAT2_IP}.get
        p = lambda nid, place, also: clusterspec.ports_of(LAB, VIEW, nid, 1, place, addr, {1, 2}, also)[0]["net_remotes"]
        self.assertEqual(p(1, self.place, {2: "sat2"}), sorted([SAT_IP, SAT2_IP]))       # the peer: both machines during the move
        self.assertEqual(p(1, self.place, None), [SAT_IP])
        self.assertEqual(p(2, {"2": "sat2"}, {2: "sat2"}), [MASTER_IP])                  # the moving device never tunnels to its own copy
        self.assertEqual(p(2, self.place, {2: "sat2"}), [MASTER_IP])


class Desired(Cluster):
    def test_probe_list_is_the_master_and_the_other_usable_members(self):
        self.assertEqual(self.ctl.get_desired("sat1")["probe"], [{"peer": MASTER_IP}, {"peer": SAT2_IP}])
        self.state("sat2", "offline")
        self.assertEqual(self.ctl.get_desired("sat1")["probe"], [{"peer": MASTER_IP}])

    def test_report_keeps_probes_and_the_card_shows_them(self):
        self.run_report("sat1", [], probes=[{"peer": MASTER_IP, "ok": True, "rtt_ms": 0.8, "mtu": 1472}, {"peer": 7}, "junk",
                                           {"peer": SAT2_IP, "ok": False, "rtt_ms": None, "mtu": None}])
        card = {m["id"]: m for m in self.ctl.view()["members"]}
        self.assertEqual(card["sat1"]["probes"], [{"peer": MASTER_IP, "ok": True, "rtt_ms": 0.8, "mtu": 1472},
                                                  {"peer": SAT2_IP, "ok": False, "rtt_ms": None, "mtu": None}])
        self.assertEqual(card["sat2"]["probes"], [])

    def test_master_address_change_rewrites_remotes_and_bumps_the_others(self):
        self.ctl.desired.put("sat1", entry(2, [MASTER_IP]))
        v1, v2 = self.ctl.desired.version("sat1"), self.ctl.desired.version("sat2")
        self.clock.t += 60                                                           # past the route cache
        self.src = "198.51.100.77"                                                   # this server moved networks
        self.ctl.heartbeat("sat2", dict(id="sat2", seq=1))
        d = self.ctl.get_desired("sat1")
        self.assertEqual(d["devices"][0]["ports"][0]["net_remotes"], ["198.51.100.77"])   # the old address is gone from the tunnel ends
        self.assertGreater(d["v"], v1)
        self.assertEqual(self.ctl.desired.version("sat2"), v2)                       # the member that reported it reads nothing new
        v = self.ctl.desired.version("sat1")
        self.clock.t += 60
        self.ctl.heartbeat("sat2", dict(id="sat2", seq=2))                            # same address again: no churn
        self.assertEqual(self.ctl.desired.version("sat1"), v)

    def test_address_change_bumps_members_without_devices_so_they_probe_again(self):
        v = self.ctl.desired.version("sat2")
        self.ctl._addr_changed(MASTER_IP, "198.51.100.77", "sat1")
        self.assertGreater(self.ctl.desired.version("sat2"), v)
        self.assertEqual(self.ctl.desired.version("sat1"), 0)


class Running(Cluster):
    def setUp(self):
        super().setUp()
        self.ctl.placement.set(LAB, 2, "sat1")
        self.ctl.desired.put("sat1", entry(2))
        self.run_report("sat1", [{"lab": LAB, "node": 2, "state": "running", "reason": ""}])

    def test_remote_devices_join_the_running_set(self):
        self.assertEqual(self.ctl.running_remote(LAB), {2})
        self.assertEqual(self.ctl.running_remote(LAB2), set())
        self.assertEqual(self.ctl.unavailable(LAB), {})

    def test_offline_member_makes_its_devices_unavailable_not_running(self):
        self.state("sat1", "offline")
        self.assertEqual(self.ctl.running_remote(LAB), set())
        self.assertEqual(list(self.ctl.unavailable(LAB)), [2])
        self.assertIn("evepro", self.ctl.unavailable(LAB)[2])
        self.assertIn("offline", self.ctl.unavailable(LAB)[2])

    def test_a_stopped_remote_device_is_not_unavailable_when_the_member_is_gone(self):
        self.ctl.desired.remove("sat1", LAB, 2)
        self.ctl.reports.pop("sat1")
        self.state("sat1", "offline")
        self.assertEqual(self.ctl.unavailable(LAB), {})

    def test_console_goes_to_the_member_address_and_the_devices_port(self):
        t = self.ctl.console_target(LAB, 2, 32898)
        self.assertEqual((t["host"], t["port"], t["reason"], t["name"]), (SAT_IP, 32898, "", "evepro"))
        self.assertIsNone(self.ctl.console_target(LAB, 1, 32897))                    # on the master: the usual 127.0.0.1 path

    def test_console_reasons(self):
        self.state("sat1", "offline")
        self.assertIn("offline", self.ctl.console_target(LAB, 2, 32898)["reason"])
        self.state("sat1", "healthy")
        self.ctl.desired.remove("sat1", LAB, 2)
        self.ctl.reports.pop("sat1")
        self.assertEqual(self.ctl.console_target(LAB, 2, 32898)["reason"], "start the device first")

    def test_node_ready_for_a_remote_qemu_uses_its_report_and_console(self):
        r = self.ctl.ready_remote(LAB, 2, {}, io=lambda h, p: ("login: " if (h, p) != (SAT_IP, 32898) else "switch#"))
        self.assertEqual((r["running"], r["console_answering"], r["ready"], r["prompt"]), (True, True, True, "switch#"))

    def test_node_ready_says_the_boot_time_and_uptime_its_agent_reported(self):
        """Audit 12-08, M27: "Boot: N s" and the readiness call's boot_s were empty for every device an agent runs."""
        self.run_report("sat1", [{"lab": LAB, "node": 2, "state": "running", "reason": "", "ready": 41.25, "up_s": 60}])
        r = self.ctl.ready_remote(LAB, 2, {}, io=lambda h, p: "switch#")
        self.assertEqual(r["boot_s"], 41.2)
        self.assertGreaterEqual(r["uptime_s"], 60)

    def test_node_ready_not_ready_when_the_console_is_silent_or_the_member_is_down(self):
        self.assertFalse(self.ctl.ready_remote(LAB, 2, {}, io=lambda h, p: "booting...")["ready"])
        self.assertFalse(self.ctl.ready_remote(LAB, 2, {}, io=lambda h, p: (_ for _ in ()).throw(OSError("refused")))["ready"])
        self.state("sat1", "offline")
        r = self.ctl.ready_remote(LAB, 2, {}, io=lambda h, p: "x#")
        self.assertEqual((r["running"], r["ready"]), (False, False))
        self.assertIn("offline", r["reason"])

    def at_loopback(self, mid):
        """That machine is dialled here, where the test's recorder stands."""
        m = self.ctl.store.get(mid)
        m.dial = "127.0.0.1"
        self.ctl.store.upsert(m)

    def test_a_readiness_check_never_answers_what_the_console_asks(self):
        """Re-audit 12-14, D2-07 (a sibling): the check pressed Enter without a look: someone's `reload` was confirmed."""
        import conrecm, socket, threading
        for screen, key, ready in ((b"R1#reload\r\nProceed with reload? [confirm]", False, False), (b"R1#show ru", False, True),
                                   (b"booting\r\nR1#", True, True)):
            srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(4)
            got = bytearray()

            def talk(c, screen=screen, got=got):
                with c:
                    while True:
                        try:
                            data = c.recv(4096)
                        except OSError:
                            return
                        if not data:
                            return
                        got.extend(data)
                        if conrecm.REPLAY in data:
                            c.sendall(screen)
                        if b"\r" in data:
                            c.sendall(b"\r\nR1#")

            def serve(srv=srv):
                while True:
                    try:
                        c, _ = srv.accept()
                    except OSError:
                        return
                    threading.Thread(target=talk, args=(c,), daemon=True).start()
            threading.Thread(target=serve, daemon=True).start()
            self.run_report("sat1", [{"lab": LAB, "node": 2, "state": "running", "reason": "", "rec": True, "rec_bytes": len(screen)}])
            self.at_loopback("sat1")
            io = lambda h, p, **look: cluster.remote_console_io("127.0.0.1", srv.getsockname()[1], 0.6, **look)
            with patch.object(self.ctl, "console_read", lambda *a, **k: {"missing": "not asked here"}), patch.object(cluster, "CTL", self.ctl):
                r = self.ctl.ready_remote(LAB, 2, {}, io=io)
            srv.close()
            self.assertEqual((b"\r" in got, r["ready"]), (key, ready), (screen, r))
            self.assertEqual("waiting for an answer" in (r.get("reason") or ""), not ready)

    def test_in_a_warm_move_the_target_is_judged_by_its_own_console(self):
        """Readers 12-15, V2: the placement names the source until the switch. A line left on the source's console refused the
        target's Enter for 240 s, and the source at its prompt let Enter into the target's question."""
        import conrecm, socket, threading
        for source, target, key in ((b"R1#sh", b"booting\r\nR1#", True), (b"booting\r\nR1#", b"Repair? [y/n]:", False)):
            srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(4)
            got = bytearray()

            def talk(c, target=target, got=got):
                with c:
                    while True:
                        try:
                            data = c.recv(4096)
                        except OSError:
                            return
                        if not data:
                            return
                        got.extend(data)
                        c.sendall(target if conrecm.REPLAY in data else b"\r\nR1#")

            def serve(srv=srv):
                while True:
                    try:
                        c, _ = srv.accept()
                    except OSError:
                        return
                    threading.Thread(target=talk, args=(c,), daemon=True).start()
            threading.Thread(target=serve, daemon=True).start()
            self.run_report("sat1", [{"lab": LAB, "node": 2, "state": "running", "reason": "", "rec": True, "rec_bytes": len(target)}])
            self.at_loopback("sat1")
            self.ctl.placement.set(LAB, 2, "master")                              # it runs here still; sat1 is where it goes
            local = lambda lab, node, boot=None, offset=0, limit=0: {
                "boot": 1, "boots": [1], "offset": 0, "next": len(source), "data": source, "first_line": "",
                "info": [{"n": 1, "bytes": len(source), "dropped": 0}]}
            with patch.object(conrecm, "read_local", local), patch.object(cluster, "CTL", self.ctl):
                text = cluster.remote_console_io("127.0.0.1", srv.getsockname()[1], 0.6, look=(LAB, 2))
            srv.close()
            self.assertEqual((b"\r" in got, "Repair" in text), (key, not key), text)

    def test_a_readiness_check_reads_the_end_of_a_long_record_when_the_replay_stalls(self):
        """Readers 12-15, Q3: the check had no second source: a replay late or cut off was an empty screen, and Enter went
        into the question. The record's end is asked of that machine."""
        import conrecm, socket, threading
        text = b"a line of the boot\r\n" * 20000 + b"Proceed with reload? [confirm]"

        def read(mid, lab, node, boot, offset, limit):
            data = text[offset:offset + min(limit, 1 << 18)]
            return {"boot": 1, "boots": [1], "offset": offset, "next": offset + len(data), "data": data, "first_line": "",
                    "info": [{"n": 1, "bytes": len(text), "dropped": 0}]}
        for sent in (b"", text[:50000]):
            srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(4)
            got, held = bytearray(), []

            def serve(srv=srv, sent=sent, got=got):
                while True:
                    try:
                        c, _ = srv.accept()
                    except OSError:
                        return
                    held.append(c)
                    threading.Thread(target=talk, args=(c, sent, got), daemon=True).start()

            def talk(c, sent, got):
                with c:
                    while True:
                        try:
                            data = c.recv(4096)
                        except OSError:
                            return
                        if not data:
                            return
                        got.extend(data)
                        for i in range(0, len(sent) if conrecm.REPLAY in data else 0, 2000):      # 25 pieces, 0.3 s apart: it
                            try:                                                                  # is not over in 5 s
                                c.sendall(sent[i:i + 2000])
                            except OSError:
                                return
                            threading.Event().wait(0.3)
            threading.Thread(target=serve, daemon=True).start()
            self.run_report("sat1", [{"lab": LAB, "node": 2, "state": "running", "reason": "", "rec": True}])
            self.at_loopback("sat1")
            io = lambda h, p, **look: cluster.remote_console_io("127.0.0.1", srv.getsockname()[1], 0.6, **look)
            with patch.object(self.ctl, "console_read", read), patch.object(cluster, "CTL", self.ctl):
                r = self.ctl.ready_remote(LAB, 2, {}, io=io)
            srv.close()
            self.assertNotIn(b"\r", bytes(got))
            self.assertFalse(r["ready"])
            self.assertIn("waiting for an answer", r.get("reason") or "")

    def test_node_ready_vpcs_and_tcp_probe(self):
        self.ctl.placement.set(LAB, 3, "sat2")
        self.ctl.desired.put("sat2", {**entry(3), "node": 3})
        self.run_report("sat2", [{"lab": LAB, "node": 3, "state": "running", "reason": ""}])
        r = self.ctl.ready_remote(LAB, 3, {"tcp": "10.0.0.1:22"}, io=lambda h, p: self.fail("vpcs consoles are left alone"), connect=lambda h, p: (h, p) == ("10.0.0.1", 22))
        self.assertEqual((r["console_answering"], r["prompt"], r["tcp_open"], r["ready"]), (True, "VPCS> ", True, True))

    def test_wrapped_node_ready_only_takes_over_for_remote_devices(self):
        core = types.SimpleNamespace(node_ready=lambda user, cookie, q: {"local": True}, need_lab=lambda u: "/t.yaml", lab_uuid=lambda lab, ck: LAB)
        prev, cluster.CTL = cluster.CTL, self.ctl
        try:
            cluster._wrap_node_ready(core)
            self.assertEqual(core.node_ready({}, None, {"node": "1"}), {"local": True})
            with patch.object(cluster, "remote_console_io", lambda h, p, wait=2.5: "switch#"):
                r = core.node_ready({}, None, {"node": "2"})
            self.assertEqual((r["running"], r["ready"], r["member"]), (True, True, "evepro"))
        finally:
            cluster.CTL = prev


class LabNow(unittest.TestCase):
    """A pass holds the lab it was started with; the engine may have let that copy go since (renamed, or idle and dropped)."""

    def setUp(self):
        import shutil
        self.engine = live.engine
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.engine.forget_all()
        self.addCleanup(self.engine.forget_all)
        for n, i in (("a", LAB), ("b", LAB2)):
            with open(os.path.join(HERE, "fixtures", "sample.unl")) as f, open(self.f(n), "w") as out:
                out.write(f.read().replace("8389f4fd-5044-466e-bccc-9cb9c2bfee39", i))
        ids = lambda want: {self.id_of(n): "/" + n for n in os.listdir(self.dir)}
        for p in (patch.object(live.core, "LABS", self.dir, create=True), patch.object(live.core, "_labids", {"at": 1}, create=True),
                  patch.object(live.core, "lab_paths", ids, create=True)):
            p.start()
            self.addCleanup(p.stop)

    f = lambda self, n: os.path.join(self.dir, n + ".yaml")

    def id_of(self, name):
        import labstore
        return labstore.tree(os.path.join(self.dir, name)).getroot().get("id")

    def test_the_lab_is_found_by_its_path_or_by_its_id(self):
        old = self.engine.get(self.f("a"))
        self.assertIs(live.lab_now(self.f("a"), LAB), old)
        self.engine.forget(self.f("a"))                                          # renamed, and another lab takes its name
        os.rename(self.f("a"), self.f("c"))
        self.assertEqual(live.lab_now(self.f("a"), LAB).path, self.f("c"))
        self.engine.forget(self.f("b"))
        os.rename(self.f("b"), self.f("a"))
        self.assertEqual(live.lab_now(self.f("a"), LAB).path, self.f("c"))
        self.engine.forget(self.f("c"))                                          # a removal lets it go too
        os.remove(self.f("c"))
        self.assertIsNone(live.lab_now(self.f("c"), LAB))

    def test_a_pass_reads_the_lab_as_it_is_now_not_the_copy_it_was_handed(self):
        old = self.engine.get(self.f("a"))
        self.engine.forget(self.f("a"))                                          # dropped; an unplug then goes through a new copy
        new = self.engine.get(self.f("a"))
        self.assertIsNot(new, old)
        read = []
        with patch.object(live, "_cluster", lambda: object()), patch.object(live, "_refresh_ports", lambda cl, lab, i: read.append((lab, i)), create=True):
            live.refresh_cluster(old, 1)
        self.assertEqual(read, [(new, LAB)])


class Stale(Cluster):
    """A device starts or stops on any machine: the ports of the remote devices on its networks follow, in place."""

    def setUp(self):
        super().setUp()
        self.prev, cluster.CTL = cluster.CTL, self.ctl
        self.ctl.placement.set(LAB, 2, "sat1")
        self.ctl.desired.put("sat1", entry(2))
        lab = types.SimpleNamespace(tree=types.SimpleNamespace(getroot=lambda: types.SimpleNamespace(get=lambda k: LAB)))
        self.lab = lab
        for p in (patch.object(live, "_cluster", lambda: cluster), patch.object(live.unl, "view", lambda tree: VIEW)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(setattr, cluster, "CTL", self.prev)
        self.run_report("sat1", [{"lab": LAB, "node": 2, "state": "running", "reason": ""}])

    def remotes(self):
        return self.ctl.get_desired("sat1")["devices"][0]["ports"][0]["net_remotes"]

    def peer(self, up=True):
        """Device 1, on the same network as sat1's device 2, runs (or stops) on sat2."""
        self.ctl.placement.set(LAB, 1, "sat2")
        self.run_report("sat2", [{"lab": LAB, "node": 1, "state": "running", "reason": ""}] if up else [])

    def test_a_peer_starting_adds_a_tunnel_end_without_touching_the_device(self):
        v = self.ctl.desired.version("sat1")
        self.peer()
        live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.remotes(), [SAT2_IP])
        self.assertGreater(self.ctl.desired.version("sat1"), v)                       # the agent re-reads and adds the FDB/vxlan in place
        self.assertEqual(len(self.ctl.get_desired("sat1")["devices"]), 1)             # same entry, still one device

    def test_stopping_removes_the_tunnel_end(self):
        self.peer()
        live.refresh_cluster(self.lab, 1)
        self.peer(up=False)
        live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.remotes(), [])

    def test_a_device_a_stop_took_off_the_list_meanwhile_never_comes_back(self):
        """Review 2 of 5c, finding 1: the pass read the list, a stop removed the device, the pass wrote it back with put."""
        self.peer()
        real = self.ctl.desired.get
        def get_then_stop(mid):
            snap = real(mid)
            if mid == "sat1":
                self.ctl.desired.remove("sat1", LAB, 2)                          # the user's Stop lands right after the snapshot
            return snap
        with patch.object(self.ctl.desired, "get", get_then_stop):
            live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])

    def test_nothing_changed_nothing_bumped(self):
        self.peer()
        live.refresh_cluster(self.lab, 1)
        v = self.ctl.desired.version("sat1")
        live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.ctl.desired.version("sat1"), v)

    def test_a_device_on_another_member_counts_too(self):
        self.ctl.placement.set(LAB, 1, "sat2")
        self.run_report("sat2", [{"lab": LAB, "node": 1, "state": "running", "reason": ""}])
        live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.remotes(), [SAT2_IP])

    def test_a_machine_that_has_not_reported_yet_keeps_its_tunnel_ends(self):
        """G step 5 review, item 3: just after a service start, one cable edit took down the lab's cables between machines."""
        self.peer()
        self.ctl.desired.put("sat2", entry(1))
        live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.remotes(), [SAT2_IP])
        self.ctl.reports.pop("sat2")                                             # the service started; sat2 has not reported
        live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.remotes(), [SAT2_IP])

    def test_a_first_report_landing_while_what_runs_is_read_keeps_the_tunnel_ends(self):
        self.peer()
        self.ctl.desired.put("sat2", entry(1))
        live.refresh_cluster(self.lab, 1)
        report, real = self.ctl.reports.pop("sat2"), self.ctl.running_remote
        def late(*a, **k):
            out = real(*a, **k)
            self.ctl.reports["sat2"] = report
            return out
        with patch.object(self.ctl, "running_remote", late):
            live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.remotes(), [SAT2_IP])
        del self.ctl.reports["sat2"]                                             # and the other way round: silent just after
        self.ctl.reports["sat2"] = report
        def goes(*a, **k):
            self.ctl.reports.pop("sat2", None)
            return real(*a, **k)
        with patch.object(self.ctl, "running_remote", goes):
            live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.remotes(), [SAT2_IP])

    def test_an_older_pass_never_puts_back_a_cable_a_newer_one_took_away(self):
        """G step 5 review, item 4: two passes of one lab at once; the first had read the lab before the unplug."""
        import copy, threading
        self.peer()
        now, held, go = {"v": VIEW}, threading.Event(), threading.Event()
        real = live._link_wants
        def slow(lab_id, view):                                                  # the first pass stops between its read and its write
            if not held.is_set():
                held.set()
                go.wait(5)
            return real(lab_id, view)
        with patch.object(live.unl, "view", lambda tree: now["v"]), patch.object(live, "_link_wants", slow):
            a = threading.Thread(target=live.refresh_cluster, args=(self.lab, 1))
            a.start()
            self.assertTrue(held.wait(5))
            now["v"] = copy.deepcopy(VIEW)
            now["v"]["nodes"][2]["interfaces"] = {}                              # unplugged, and its own pass
            b = threading.Thread(target=live.refresh_cluster, args=(self.lab, 1))
            b.start()
            b.join(0.5)
            go.set()
            a.join(5)
            b.join(5)
        self.assertIsNone(self.ctl.get_desired("sat1")["devices"][0]["ports"][0]["net_vni"])

    def test_a_failure_never_raises(self):
        with patch.object(live.unl, "view", side_effect=RuntimeError("boom")):
            with self.assertLogs(level="ERROR"):
                live.refresh_cluster(self.lab, 1)                                     # logged, not raised

    def moving(self, peer="sat3"):
        """Device 2 runs on sat1 and is being moved live to sat2 (pre-wired); device 1 runs on `peer`."""
        self.ctl.store.upsert(cs.Member(id="sat3", name="third", addr="198.51.100.4", via=MASTER_IP, state="healthy", caps={"kvm": True, "vpcs": True}, last_seen=self.clock.t))
        self.ctl.placement.set(LAB, 1, peer)
        self.ctl.desired.put(peer, entry(1))
        self.run_report(peer, [{"lab": LAB, "node": 1, "state": "running", "reason": ""}])
        self.ctl.desired.put("sat2", {**entry(2), "incoming": True})
        self.ctl.mover.jobs[(LAB, 2)] = {"node": 2, "to": "sat2", "state": "running", "prewired": True}

    def remotes_of(self, mid, nid):
        return next(e for e in self.ctl.get_desired(mid)["devices"] if e["node"] == nid)["ports"][0]["net_remotes"]

    def test_during_a_live_move_the_peers_tunnel_to_both_and_the_target_is_wired(self):
        self.moving()
        live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.remotes_of("sat3", 1), sorted([SAT_IP, SAT2_IP]))      # the union: source and target
        self.assertEqual(self.remotes_of("sat2", 2), ["198.51.100.4"])               # the target, as seen from where it is
        self.assertEqual(self.remotes_of("sat1", 2), ["198.51.100.4"])               # the source keeps its own

    def test_after_the_flip_the_source_goes_and_after_an_abort_the_target_goes(self):
        self.moving()
        live.refresh_cluster(self.lab, 1)
        del self.ctl.mover.jobs[(LAB, 2)]["prewired"]                               # aborted: back to the source only
        live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.remotes_of("sat3", 1), [SAT_IP])
        self.ctl.mover.jobs[(LAB, 2)]["prewired"] = True
        live.refresh_cluster(self.lab, 1)
        self.ctl.placement.set(LAB, 2, "sat2")                                       # switched: the flip
        del self.ctl.mover.jobs[(LAB, 2)]["prewired"]
        self.run_report("sat2", [{"lab": LAB, "node": 2, "state": "running", "reason": ""}])
        live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.remotes_of("sat3", 1), [SAT2_IP])

    def test_a_held_warm_copy_is_never_wired_by_a_refresh(self):
        self.moving(peer="sat2")                                                     # the target hosts the peer too
        del self.ctl.mover.jobs[(LAB, 2)]["prewired"]
        held = {**entry(2), "ports": [{**entry(2)["ports"][0], "net_vni": None}]}
        self.ctl.desired.put("sat2", held)
        live.refresh_cluster(self.lab, 1)
        self.assertEqual(next(e for e in self.ctl.get_desired("sat2")["devices"] if e["node"] == 2)["ports"], held["ports"])
        self.assertEqual(self.remotes_of("sat2", 1), [SAT_IP])

    def test_remote_devices_are_in_the_snapshot_running_set_and_unavailable_map(self):
        user = {"tenant": 1, "lab": "/t.yaml", "username": "t"}
        snap = {"version": 1, "lab": {}}
        lab = types.SimpleNamespace(tree=self.lab.tree, snapshot=lambda: snap)
        self.peer()
        out = live.full_snapshot(lab, user)
        self.assertEqual((out["running"], out["unavailable"]), ([1, 2], {}))
        self.state("sat1", "offline")
        out = live.full_snapshot(lab, user)
        self.assertEqual(out["running"], [1])
        self.assertIn("offline", out["unavailable"]["2"])


class Console(Cluster):
    def test_term_connects_to_the_member(self):
        fake = types.ModuleType("core")
        fake.EXTRA_ROUTES = {}
        for k in ("Fail", "need_lab", "lab_uuid", "lab_nodes", "console_port", "console_port_of", "console_dial", "exists"):
            setattr(fake, k, getattr(fake_core, k, lambda *a, **k: None))
        with patch.dict(sys.modules, {"core": fake}):
            sys.modules.pop("term", None)
            import term
            sys.modules.pop("term", None)
        self.ctl.placement.set(LAB, 2, "sat1")
        self.ctl.desired.put("sat1", entry(2))
        self.run_report("sat1", [{"lab": LAB, "node": 2, "state": "running", "reason": ""}])
        prev, cluster.CTL = cluster.CTL, self.ctl
        try:
            with patch.dict(sys.modules, {"cluster": cluster, "core": fake_core}):
                self.assertEqual(term.console_address(LAB, "2", 1), (SAT_IP, 32898, ""))
                self.assertEqual(term.console_address(LAB, "1", 1), ("127.0.0.1", 32768 + 128 + 1, ""))
                self.state("sat1", "offline")
                self.assertIn("offline", term.console_address(LAB, "2", 1)[2])
            cluster.CTL = None
            with patch.dict(sys.modules, {"cluster": cluster, "core": fake_core}):
                self.assertEqual(term.console_address(LAB, "2", 1)[:2], ("127.0.0.1", 32768 + 128 + 2))   # no cluster: as before
        finally:
            cluster.CTL = prev


class NodeUuid(unittest.TestCase):
    def test_lab_uuid_kept_else_stable_derived(self):
        self.assertEqual(clusterspec.node_uuid("lab", 1, {"uuid": "905E8EDE-93E8-4909-9F7B-B09C540F3D41"}), "905e8ede-93e8-4909-9f7b-b09c540f3d41")
        a, b = clusterspec.node_uuid("lab", 1, {}), clusterspec.node_uuid("lab", 2, {"uuid": "bad"})
        self.assertNotEqual(a, b)
        self.assertEqual(a, clusterspec.node_uuid("lab", 1, {}))        # same device, same identity on every start and machine


class EveMacs(unittest.TestCase):
    """Same MACs as EVE gives the device on the master (vIOS-L2 takes its SVI MAC from bytes 1-4: two switches on members shared one)."""
    def test_rule(self):
        self.assertEqual(clusterspec.eve_mac(0, 2, 0), "50:00:00:02:00:00")
        self.assertEqual(clusterspec.eve_mac(1, 513, 3), "50:01:01:01:00:03")
        self.assertNotEqual(clusterspec.eve_mac(1, 1, 0)[:11], clusterspec.eve_mac(1, 2, 0)[:11])


if __name__ == "__main__":
    unittest.main()

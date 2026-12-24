"""The master is just a node (EVE removal, lane L5; Part 8: no other builder at all): a start on this server goes to this
server's own agent, for every type an agent builds, or fails with its sentence."""
import contextlib, os, sys, tempfile, time, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from test_cluster_desired import Cluster, FakeAgent, LAB, PLab, VIEW, node, live      # first: it imports cluster with a fake core
import cluster, placement
import clusterstate as cs

USER = {"tenant": 1, "lab": "/t.yaml", "username": "t"}
DONE = {"start": "running", "stop": "stopped", "wipe": "wiped", "reload": "running"}
SLEEP = time.sleep                                      # the real one: the power worker's own sleeps are patched away below


class Host(Cluster):
    """A master whose own agent is the only other machine: `sat1` is that agent (its caps carry agent_port)."""
    CAPS = {"kvm": True, "vpcs": True, "iol": True, "container": "crun", "agent_port": 8492}

    def setUp(self):
        super().setUp()
        m = self.ctl.store.get("sat1")
        m.caps, m.res = dict(self.CAPS), {"ram_free_mb": 8000}
        self.ctl.store.upsert(m)
        self.order, self.view = [], VIEW
        self.prev = cluster.CTL
        cluster.CTL = self.ctl

    def tearDown(self):
        cluster.CTL = self.prev
        super().tearDown()

    def run_power(self, action, n=2, holds=False, pairs=()):
        lab = PLab(99)
        fake_auto = types.ModuleType("auto")
        fake_auto.wrapper = lambda a, t, l, nn, **k: self.order.append(("wrapper", a, nn)) or True
        fake_auto.why = lambda *a: None
        spec = lambda *a, **k: self.spec(n)()
        ps = [patch.dict(sys.modules, {"auto": fake_auto}), patch.object(live, "_cluster", lambda: cluster),
              patch.object(live, "remote_running", lambda *a, **k: set()), patch.object(live, "admit", lambda *a, **k: ({}, {})),
              patch.object(live, "_remote_spec", spec), patch.object(live.time, "sleep", lambda s: None),
              patch.object(live.unl, "view", lambda tree: self.view),
              patch.object(live, "resolve_note"), patch.object(live, "refresh_cluster"), patch.object(live, "_learn_refusal"),
              patch.object(live, "serial_pairs", lambda lab: list(pairs)), patch.object(live, "agent_holds", lambda *a: holds),
              patch.object(live, "_order_conf", lambda: {"enabled": False})]
        with contextlib.ExitStack() as stack:
            for p in ps:
                stack.enter_context(p)
            live.power(action, DONE[action])(lab, {"nodes": [n]}, USER, None)
            end = time.time() + 60                               # a loaded machine (several suites at once) is slow, never wrong
            while time.time() < end and not [e for e in lab.events if e.get("node") == n and e.get("action") == action]:
                SLEEP(0.01)
        got = [e for e in lab.events if e.get("node") == n and e.get("action") == action]
        self.assertTrue(got, lab.events)
        return got[-1], lab.events


class StartsOnThisServersAgent(Host):
    def test_a_start_on_the_master_is_built_by_its_own_agent(self):
        ev, events = self.run_power("start")
        self.assertEqual(ev["state"], "running", ev)
        self.assertEqual(self.order, [])                                      # no builder of this server's own is ever called
        self.assertEqual([e["node"] for e in self.ctl.get_desired("sat1")["devices"]], [2])
        self.assertEqual(self.ctl.placement.lab(LAB), {"2": "sat1"})          # placed there: every later verb and its console find it
        self.assertEqual(self.ctl.placement.pins(LAB), {})
        # said as this server (second pass P-34): its own agent is this server to the app, as in the machine list
        self.assertTrue(any(e.get("op") == "placement" and e["nodes"]["2"]["id"] == "master" for e in events), events)
        ev, _ = self.run_power("stop")
        self.assertEqual((ev["state"], self.order), ("stopped", []))
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])

    def test_a_pin_to_this_server_stays_a_pin_to_this_server(self):
        self.ctl.placement.set(LAB, 2, "master")
        ev, _ = self.run_power("start")
        self.assertEqual(ev["state"], "running")
        self.assertEqual(self.ctl.placement.pins(LAB), {"2": "sat1"})        # the agent of this server: shown as the master
        host = placement.host_agent(self.ctl.store.all())
        self.assertEqual(placement.shown("sat1", host), "master")

    def test_without_eve_and_without_an_agent_the_start_says_why_and_calls_nothing(self):
        self.set_state("offline")
        ev, _ = self.run_power("start")
        self.assertEqual((ev["state"], self.order), ("failed", []))
        self.assertIn("agent on this server does not answer and could not be started", ev["reason"])   # no command for the user (M34)
        self.view = {**VIEW, "nodes": {2: node(2, "W", console="vnc")}}         # review C13: an away agent is said first, not
        ev, _ = self.run_power("start")                                       # a screen sentence judged from no caps
        self.assertIn("agent on this server does not answer and could not be started", ev["reason"])   # no command for the user (M34)
        self.view = VIEW
        self.set_state("healthy")
        self.view = {**VIEW, "nodes": {2: node(2, "R", "lxc")}}               # a type no agent builds (Dynamips has one: lane L6a)
        ev, _ = self.run_power("start")
        self.assertIn("no builder for that type", ev["reason"])
        self.view = {**VIEW, "nodes": {2: node(2, "R", "dynamips")}}
        ev, _ = self.run_power("start")
        self.assertIn("cannot run Dynamips routers: it has no Dynamips", ev["reason"])
        self.view = {**VIEW, "nodes": {2: node(2, "W", console="vnc")}}
        ev, _ = self.run_power("start")
        self.assertIn("vnc console", ev["reason"])
        m = self.ctl.store.get("sat1")
        m.caps = {"vpcs": True, "agent_port": 8492}
        self.ctl.store.upsert(m)
        self.view = VIEW
        ev, _ = self.run_power("start")
        self.assertIn("cannot run QEMU devices: it has no KVM hardware virtualization", ev["reason"])
        self.assertEqual(self.order, [])

    def test_a_device_whose_disk_is_with_this_servers_agent_says_so_when_that_agent_is_away(self):
        """Review of L5, item 1: with the agent here not answering, its device must never boot blank elsewhere."""
        self.set_state("offline")
        for action in ("start", "reload"):
            self.order.clear()
            ev, _ = self.run_power(action, holds=True)
            self.assertEqual((ev["state"], self.order), ("failed", []))
            self.assertIn("its disk is with this server's agent, which does not answer", ev["reason"])

    def test_a_device_whose_disk_is_with_an_agent_that_is_away_is_not_planned(self):
        """Review of L5, item 1: the planner placed it on another machine, where it would boot blank."""
        view = {"nodes": {1: node(1, "R1", "iol", image="L2.bin"), 4: node(4, "S")}, "networks": {}}
        self.set_state("offline")
        seen = []
        with patch.object(live, "_cluster", lambda: cluster), patch.object(live.unl, "view", lambda tree: view), \
                patch.object(live, "remote_running", lambda lab, **k: set()), \
                patch.object(self.ctl, "has_usable_satellite", lambda: True), patch.object(live, "serial_pairs", lambda lab: []), \
                patch.object(self.ctl, "plan_start", lambda lab, devs, *a, **k: seen.append([d["node"] for d in devs]) or ({}, {})), \
                patch.object(live, "outside_table", lambda lab_id: {}), \
                patch.object(live, "agent_holds", lambda lab_id, n: int(n) == 4):
            live.admit(PLab(1), [1, 4], 1)
        self.assertEqual(seen, [[1]])

    def test_a_stop_and_a_wipe_of_a_stopped_device(self):
        ev, _ = self.run_power("stop")
        self.assertEqual((ev["state"], self.order), ("stopped", []))
        ev, _ = self.run_power("wipe")                                         # placed nowhere: the agent that kept its disk deletes it
        self.assertEqual((ev["state"], self.order), ("wiped", []))
        self.assertEqual(self.ctl.get_desired("sat1")["wipe"], [{"lab": LAB, "node": 2}])

    def test_a_wipe_an_agent_does_not_confirm_is_a_failure_and_one_that_is_away_wipes_later(self):
        self.agent.up = False                                                  # answers nothing: never "wiped" on a guess
        with self.assertLogs(level="WARNING"):
            ev, _ = self.run_power("wipe")
        self.assertEqual(ev["state"], "failed")
        self.assertIn("did not confirm the wipe", ev["reason"])
        self.set_state("offline")
        ev, _ = self.run_power("wipe")                                         # this server's agent away: never "wiped" (review of L5,
        self.assertEqual(ev["state"], "failed")                                # item 3: a start here would find the disk at once)
        self.assertIn("does not answer", ev["reason"])
        self.assertIn({"lab": LAB, "node": 2}, self.ctl.get_desired("sat1")["wipe"])     # it waits on its list for the agent's return


class WipeEverywhere(Host):
    """cluster.Controller.wipe_everywhere: a stopped device's disk goes from every machine that may have kept it."""
    def setUp(self):
        super().setUp()
        self.ctl.store.upsert(cs.Member(id="sat2", name="other", addr="100.64.0.3", state="healthy", caps={"kvm": True}, last_seen=self.clock.t))
        self.other = FakeAgent(self.ctl, self.clock, "sat2")
        both = lambda s: (self.agent(s), self.other(0))
        self.ctl.sleep = both

    def wipes(self, mid):
        return [(w["lab"], w["node"]) for w in self.ctl.get_desired(mid)["wipe"]]

    def test_every_machine_is_asked_and_the_ones_that_answer_are_waited_for(self):
        self.assertIsNone(self.ctl.wipe_everywhere(LAB, 2))
        self.assertEqual((self.wipes("sat1"), self.wipes("sat2")), ([(LAB, 2)], [(LAB, 2)]))
        self.assertGreaterEqual(self.agent.steps, 1)                             # this server's agent saw the list before "wiped" was said

    def test_an_agent_that_says_wiped_ends_the_wait_and_leaves_no_list_behind(self):
        real = self.agent.__call__
        def confirming(secs):
            real(secs)
            self.ctl.report("sat1", {"v": self.ctl.get_desired("sat1")["v"], "running": [], "wiped": [[LAB, 2]]})
        self.ctl.sleep = lambda s: (confirming(s), self.other(0))
        self.assertIsNone(self.ctl.wipe_everywhere(LAB, 2))
        self.assertEqual(self.wipes("sat1"), [])

    def new_agents(self):
        for mid in ("sat1", "sat2"):                                             # agents that know `wipe_first`: only their own word counts
            m = self.ctl.store.get(mid)
            m.caps = {**(m.caps or {}), "wipe_first": True}
            self.ctl.store.upsert(m)

    def test_a_second_wipe_after_a_first_that_timed_out_waits_again(self):
        """Review of L5, item 3 (replaces "a wipe already asked ... is not waited for again"): the second wipe said "wiped"
        at once while the disk could still be there."""
        self.new_agents()
        self.assertIn("did not confirm the wipe", self.ctl.wipe_everywhere(LAB, 2))   # up, but it never says so
        t0 = self.clock.t
        self.assertIn("did not confirm the wipe", self.ctl.wipe_everywhere(LAB, 2))   # asked again: waited again, failed again
        self.assertGreaterEqual(self.clock.t - t0, self.ctl.WIPE_WAIT_S)
        self.agent.confirms = self.other.confirms = True
        self.assertIsNone(self.ctl.wipe_everywhere(LAB, 2))                      # it confirms now: done, and off every list
        self.assertEqual((self.wipes("sat1"), self.wipes("sat2")), ([], []))

    def test_this_servers_agent_away_is_a_failure_and_another_machine_away_is_not(self):
        m = self.ctl.store.get("sat2")
        m.state = "offline"
        self.ctl.store.upsert(m)
        self.assertIsNone(self.ctl.wipe_everywhere(LAB, 2))                      # another machine away: it wipes when it is back
        self.assertEqual(self.wipes("sat2"), [(LAB, 2)])
        self.set_state("offline")
        self.assertIn("does not answer", self.ctl.wipe_everywhere(LAB, 2))

    def test_only_the_machines_that_kept_the_disk_are_asked(self):
        """Review of L5, item 6: every machine got a wipe entry for every wiped device."""
        self.ctl.desired.put("sat2", {**self.spec(2)(), "lab": LAB})
        self.ctl.desired.remove("sat2", LAB, 2)                                  # it stopped there: sat2 keeps its disk
        self.assertEqual(self.ctl.desired.keepers(LAB, 2), ["sat2"])
        self.assertIsNone(self.ctl.wipe_everywhere(LAB, 2))
        self.assertEqual((self.wipes("sat1"), self.wipes("sat2")), ([], [(LAB, 2)]))
        self.assertIsNone(self.ctl.wipe_everywhere(LAB, 3))                      # no record of it anywhere (stopped before records): every machine
        self.assertEqual((self.wipes("sat1"), self.wipes("sat2")), ([(LAB, 3)], [(LAB, 2), (LAB, 3)]))

    def test_only_the_machines_named_are_asked_and_none_when_none_is_named(self):
        """A device placed on a machine: that one and whichever kept an older disk of it (audit 12-08, M7)."""
        self.assertIsNone(self.ctl.wipe_everywhere(LAB, 2, only=set()))
        self.assertEqual((self.wipes("sat1"), self.wipes("sat2")), ([], []))
        self.assertIsNone(self.ctl.wipe_everywhere(LAB, 2, only={"sat2"}))
        self.assertEqual((self.wipes("sat1"), self.wipes("sat2")), ([], [(LAB, 2)]))

    def test_wipe_and_kept_entries_of_a_lab_gone_for_good_leave_the_lists(self):
        gone = "9858adcd-0000-4000-8000-0000000000aa"
        self.ctl.desired.put("sat2", {**self.spec(4)(), "lab": gone})
        self.ctl.desired.remove("sat2", gone, 4)
        self.ctl.wipe_everywhere(LAB, 2)
        self.ctl.wipe_everywhere(gone, 5)
        self.ctl.sweep_orphans({LAB}, {})                                        # first look without it: kept
        self.assertIn((gone, 5), self.wipes("sat1"))
        self.ctl.sweep_orphans({LAB}, {})                                        # second look in a row: gone from every list
        self.assertEqual([w for w in self.wipes("sat1") + self.wipes("sat2") if w[0] == gone], [])
        self.assertEqual(self.ctl.desired.keepers(gone, 4), [])
        self.assertIn((LAB, 2), self.wipes("sat1"))                              # a lab that exists keeps its entries

    def test_a_machine_that_answers_and_does_not_confirm_is_a_failure(self):
        """Audit 12-08, M99: a wipe was called done while a machine that answered had not said its disk was gone."""
        self.other.up = False                                                    # another machine, up but silent: its wipe stays on its list
        said = self.ctl.wipe_everywhere(LAB, 2)
        self.assertIn("other did not confirm the wipe", said)
        self.assertIn("deleted before any start there", said)
        self.assertEqual(self.wipes("sat2"), [(LAB, 2)])                         # still asked: done before any start there
        self.agent.up = False
        self.assertIn("did not confirm the wipe", self.ctl.wipe_everywhere(LAB, 3))
        self.assertLessEqual(self.clock.t - 1_000_000.0, 2 * self.ctl.WIPE_WAIT_S + 1)      # bounded, both times together


class WhoseDeviceItIs(unittest.TestCase):
    """live.agent_builds: the types an agent builds."""
    def test_what_an_agent_builds(self):
        self.assertTrue(live.agent_builds({"type": "iol"}))
        self.assertTrue(live.agent_builds({"type": "docker", "console": "telnet"}))
        self.assertTrue(live.agent_builds({"type": "qemu", "console": "vnc"}))          # a screen: QEMU devices and containers (L6b)
        self.assertFalse(live.agent_builds({"type": "iol", "console": "vnc"}))
        self.assertTrue(live.agent_builds({"type": "dynamips"}))
        self.assertFalse(live.agent_builds({"type": "dynamips", "console": "vnc"}))
        self.assertFalse(live.agent_builds({"type": "lxc"}))


class ReadyHooksOnAgents(unittest.TestCase):
    def test_the_ready_hooks_run_once_per_boot_for_a_device_an_agent_runs(self):
        """Second pass P-5: the saved config pushed at ready (auto.ON_READY) fired only from the old builder's boot
        watcher; a device an agent runs booted blank. Once per boot, also across a restart of the service."""
        import threading
        tmp, got, ev = tempfile.mkdtemp(), [], threading.Event()
        auto = types.SimpleNamespace(ON_READY=[lambda t, n, lab: (got.append((t, n, lab)), ev.set())])
        with patch.dict(sys.modules, {"auto": auto}), patch.object(live.core, "DATA", tmp, create=True), \
                patch.object(live.core, "tenant_of", lambda lab, n: 1, create=True):
            live._ready_hooks(LAB, 2, ("boot-a",))
            self.assertTrue(ev.wait(5))
            live._ready_hooks(LAB, 2, ("boot-a",))                 # the same boot (a restart of the service): not again
            ev.clear()
            live._ready_hooks(LAB, 2, ("boot-b",))
            self.assertTrue(ev.wait(5))
            time.sleep(0.2)
        self.assertEqual(got, [(1, 2, LAB), (1, 2, LAB)])


class BootWatch(unittest.TestCase):
    def test_a_type_that_never_says_ready_has_its_saved_config_pushed_at_its_prompt(self):
        """Audit 12-13, A1-01: "pushed after each boot" ran only on the ready event; 16 types name no readiness line (a
        FortiGate among them), so their config was never pushed and nothing said so. Their console is looked at for a
        prompt as the old boot watcher did, then the ready hooks run once."""
        import threading
        lab = types.SimpleNamespace(tree=None)
        screens = iter(["booting...\n", "", "", "FGVM login: "])
        clock = [0.0]
        seen = []
        auto = types.SimpleNamespace(push_wanted=lambda lab_id, n: n == 2)
        devtypes = types.SimpleNamespace(type_of=lambda store, nd: {"id": "fortinet"}, builder_for=lambda t, m: "twinax",
                                         readiness_pattern=lambda t, b: None if t["id"] == "fortinet" else "ready")
        with patch.dict(sys.modules, {"auto": auto, "devtypes": devtypes, "enginetypes": types.SimpleNamespace(STORE=None)}), \
                patch.object(live.unl, "view", lambda tree: {"nodes": {2: {"type": "qemu"}, 3: {"type": "qemu"}}}), \
                patch.object(live.core, "running_pairs", lambda t: {(LAB, "2"), (LAB, "3")}, create=True), \
                patch.object(live.core, "PROMPT", __import__("re").compile(r"(login:|[Pp]assword:|[>#$%\]] ?)\s*$"), create=True), \
                patch.object(live.core, "console_io", lambda t, n, wait=0, wake=True, lab_id=None: next(screens), create=True), \
                patch.object(live, "ready_seen", lambda *a, **k: seen.append((a, k))):
            self.assertIsNone(live.probe_unready(lab, LAB, 3, 1))                      # switch off: nothing watched
            th = live.probe_unready(lab, LAB, 2, 1, sleep=lambda s: clock.__setitem__(0, clock[0] + s), clock=lambda: clock[0])
            th.join(5)
            devtypes.readiness_pattern = lambda t, b: "login:"                          # a type that says ready itself
            self.assertIsNone(live.probe_unready(lab, LAB, 2, 1))
        self.assertEqual(len(seen), 1)
        (lab_id, n, _s, mark), kw = seen[0]
        self.assertEqual((lab_id, n, mark[0]), (LAB, 2, "probe"))
        self.assertIn("prompt", kw["late"])                                            # no boot time measured from it

    def test_a_question_its_console_waits_on_is_never_given_the_watchs_enter(self):
        """Re-audit 12-14, D2-02/D2-07 (a sibling): a fresh device at its setup question got Enter, its default answer.
        Readers 12-15, Q1: and it got it again once its boot was longer than the record's first page."""
        import conrecm, importlib.util, socket, threading
        spec = importlib.util.spec_from_file_location("bootwatch_core", os.path.join(os.path.dirname(live.__file__), "core.py"))
        real = importlib.util.module_from_spec(spec)
        with patch("os.makedirs"):                                                     # its data folders are the server's
            spec.loader.exec_module(real)
        clock, keys, seen = [0.0], [], []
        boot = b"a line of the boot\r\n" * 30000
        record = iter([boot + b"Setup now [yes]? "] * 3 + [boot + b"Setup now [yes]? no\r\n\r\n"] * 9)
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(8)
        self.addCleanup(srv.close)

        def serve():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                threading.Thread(target=talk, args=(c,), daemon=True).start()

        def talk(c):
            with c:
                try:
                    while True:
                        data = c.recv(4096)
                        if not data:
                            return
                        if b"\r" in data:
                            keys.append(clock[0])
                            c.sendall(b"\r\nfw> ")
                except OSError:
                    pass
        threading.Thread(target=serve, daemon=True).start()
        now = [b""]

        def read(lab_id, n, boot=None, offset=0, limit=1 << 20, target=None):
            if not offset:
                now[0] = next(record)
            data = now[0][offset:offset + min(limit, 1 << 18)]
            return {"boot": 1, "offset": offset, "next": offset + len(data), "data": data, "info": [{"n": 1, "bytes": len(now[0]), "dropped": 0}]}
        auto = types.SimpleNamespace(push_wanted=lambda lab_id, n: True)
        devtypes = types.SimpleNamespace(type_of=lambda store, nd: {"id": "x"}, builder_for=lambda t, m: "twinax", readiness_pattern=lambda t, b: None)
        with patch.dict(sys.modules, {"auto": auto, "devtypes": devtypes, "enginetypes": types.SimpleNamespace(STORE=None)}), \
                patch.object(live.unl, "view", lambda tree: {"nodes": {2: {"type": "qemu"}}}), \
                patch.object(live.core, "running_pairs", lambda t: {(LAB, "2"), (LAB, "3")}, create=True), \
                patch.object(live.core, "PROMPT", real.PROMPT, create=True), patch.object(live.core, "console_io", real.console_io, create=True), \
                patch.object(real, "runs_in", lambda t, n: LAB), \
                patch.object(real, "console_target_of", lambda t, n, lab_id=None: srv.getsockname()), \
                patch.object(conrecm, "served", lambda *a: True), patch.object(conrecm, "here", lambda *a: True, create=True), \
                patch.object(conrecm, "read", read), patch.object(live, "ready_seen", lambda *a, **k: seen.append(a)):
            live.probe_unready(types.SimpleNamespace(tree=None), LAB, 2, 1, sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                               clock=lambda: clock[0]).join(40)
        self.assertEqual(len(keys), 1)
        self.assertGreaterEqual(keys[0], 25)                                           # three looks found the question first
        self.assertEqual(len(seen), 1)                                                 # and once it was answered, the watch went on


class Offered(Host):
    """live.admit: every type an agent builds is offered to the agents, whatever its type file says of builders."""
    def test_iol_and_containers_are_offered_and_what_no_agent_builds_is_not(self):
        view = {"nodes": {1: node(1, "R1", "iol", image="L2.bin"), 2: node(2, "C", "docker", image="alpine:3.20"),
                          3: node(3, "D", "lxc"), 4: node(4, "S")}, "networks": {}}
        seen = []
        def plan(lab, devs, links, local_running=(), together=(), still=None):
            seen.append(([d["node"] for d in devs], list(together)))
            return {}, {}
        with patch.object(live, "_cluster", lambda: cluster), patch.object(live.unl, "view", lambda tree: view), \
                patch.object(live, "remote_running", lambda lab, **k: set()), \
                patch.object(self.ctl, "plan_start", plan), patch.object(live, "serial_pairs", lambda lab: [(1, 9)]), \
                patch.object(live, "outside_table", lambda lab_id: {}):
            live.admit(PLab(1), [1, 2, 3, 4], 1)
        self.assertEqual(seen, [([1, 2, 4], [(1, 9)])])                       # never the lxc device: no agent builds it


class Planner(Host):
    def setUp(self):
        super().setUp()
        self.ctl.store.upsert(cs.Member(id="sat2", name="other", addr="100.64.0.3", state="healthy",
                                        caps={"kvm": True, "vpcs": True, "iol": True}, res={"ram_free_mb": 64000}, last_seen=self.clock.t))
        self.ctl.local = lambda: cs.Member(id="master", name="hp (master)", addr="", state="healthy", caps={"ram_mb": 9000},
                                           res={"ram_free_mb": 8000}, last_seen=1.0)
        self.ctl.reachable = lambda a, b: True

    def devs(self, *nodes, typ="iol"):
        return [{"node": n, "name": f"R{n}", "type": typ, "ram": 256, "image": "L2.bin"} for n in nodes]

    def test_nothing_is_placed_on_the_master_itself(self):
        got, skipped = self.ctl.plan_start(LAB, self.devs(1, 2, typ="qemu"), {})
        self.assertEqual(skipped, {})
        self.assertNotIn("master", got.values())
        self.assertNotIn("handed", self.ctl.pool_members()[0])               # the master is no builder: nothing to hand over

    def test_both_ends_of_a_serial_link_go_to_one_machine(self):
        self.ctl.placement.set(LAB, 1, "sat2")                                # the user's word for one end
        got, skipped = self.ctl.plan_start(LAB, self.devs(1, 2, 3), {}, together=[(1, 2)])
        self.assertEqual((skipped, got[1], got[2]), ({}, "sat2", "sat2"))
        self.assertEqual(self.ctl.placement.pins(LAB), {"1": "sat2"})          # the follower is placed, never pinned
        self.assertEqual(self.ctl.placement.lab(LAB)["2"], "sat2")

    def test_a_free_end_joins_the_end_that_already_runs(self):
        self.ctl.placement.set_auto(LAB, [1], {1: "sat1"})                    # R1 runs on this server's agent
        got, skipped = self.ctl.plan_start(LAB, self.devs(2), {}, together=[(1, 2)])
        self.assertEqual((got, skipped), ({2: "sat1"}, {}))

    def test_a_chain_of_serial_links_is_one_group_and_a_pin_to_this_server_means_its_agent(self):
        self.ctl.placement.set(LAB, 3, "master")
        got, skipped = self.ctl.plan_start(LAB, self.devs(1, 2, 3), {}, together=[(1, 2), (2, 3)])
        self.assertEqual(skipped, {})
        self.assertEqual((got[1], got[2]), ("sat1", "sat1"))

    def test_an_end_that_cannot_join_says_so(self):
        self.ctl.placement.set(LAB, 1, "sat2")
        devs = self.devs(1) + [{**self.devs(2)[0], "ram": 900000}]
        got, skipped = self.ctl.plan_start(LAB, devs, {}, together=[(1, 2)])
        self.assertEqual(list(got), [1])
        self.assertIn("serial link to a device on other", skipped[2])
        self.assertNotIn("pin", skipped[2])

    def test_a_serial_group_goes_where_every_device_of_it_runs_not_where_the_first_landed(self):
        """Full review 12-06, C6: with no anchor the group followed its first device to the machine with the most RAM,
        an older agent that cannot run the other end; the other end was then skipped and the first started alone."""
        m = self.ctl.store.get("sat1")
        m.caps = {**m.caps, "multivm": True}
        self.ctl.store.upsert(m)
        devs = self.devs(1) + [{**self.devs(2, typ="qemu")[0], "multivm": True}]
        got, skipped = self.ctl.plan_start(LAB, devs, {}, together=[(1, 2)])
        self.assertEqual((skipped, got), ({}, {1: "sat1", 2: "sat1"}))

    def test_a_serial_group_no_machine_takes_whole_starts_what_fits_and_says_the_rest(self):
        """Review of the C6 fix, item 3: the whole group was refused, though one machine could run part of it (owner: place
        what fits, report the rest), and each device lost its own reason."""
        devs = self.devs(1) + [{**self.devs(2, typ="qemu")[0], "multivm": True}]        # nobody runs several VMs here
        got, skipped = self.ctl.plan_start(LAB, devs, {}, together=[(1, 2)])
        self.assertEqual(list(got), [1])
        self.assertIn("several VMs", skipped[2])                                       # R2's own reason
        self.assertNotIn("all of them together", skipped[2])

    def test_a_serial_group_goes_to_the_machine_that_takes_most_of_it(self):
        """Item 3 (a): R1, R2 (IOL) and R3 (Dynamips) chained; sat2 runs IOL only, sat1 runs Dynamips only: R1 and R2 start on
        sat2, R3 is skipped with its own reason."""
        m = self.ctl.store.get("sat1")
        m.caps = {"dynamips_run": True}
        self.ctl.store.upsert(m)
        devs = self.devs(1, 2) + self.devs(3, typ="dynamips")
        got, skipped = self.ctl.plan_start(LAB, devs, {}, together=[(1, 2), (2, 3)])
        self.assertEqual(got, {1: "sat2", 2: "sat2"})
        self.assertIn("serial link to a device on other", skipped[3])
        self.assertIn("Dynamips", skipped[3])

    def test_two_serial_groups_never_count_the_same_free_ram_twice(self):
        """Item 3 (c): each group was given a machine by its raw free RAM, not what the plan and the groups before it left:
        both went to the biggest machine, and the second was half skipped though another had the room."""
        self.ctl.store.upsert(cs.Member(id="sat3", name="third", addr="100.64.0.4", state="healthy",
                                        caps={"kvm": True, "iol": True}, res={"ram_free_mb": 45000}, last_seen=self.clock.t))
        devs = [{**d, "ram": 20000} for d in self.devs(1, 2, 3, 4)]
        got, skipped = self.ctl.plan_start(LAB, devs, {}, together=[(1, 2), (3, 4)])
        self.assertEqual(skipped, {})
        self.assertEqual(got[1], got[2])
        self.assertEqual(got[3], got[4])
        self.assertNotEqual(got[1], got[3])

    def test_a_lone_device_keeps_the_plans_own_reason(self):
        """Item 3 (b): a single device of a group (its peer stopped) that no machine runs kept a group sentence."""
        got, skipped = self.ctl.plan_start(LAB, self.devs(1, typ="dynamips"), {}, together=[(1, 9)])
        self.assertEqual(got, {})
        self.assertNotIn("all of them together", skipped[1])
        self.assertIn("Dynamips", skipped[1])

    def test_no_serial_links_plans_once_as_before(self):
        import autoplace
        calls = []
        real = autoplace.plan
        with patch.object(autoplace, "plan", lambda *a, **k: calls.append(1) or real(*a, **k)):
            self.ctl.plan_start(LAB, self.devs(1, 2), {})
            self.ctl.plan_start(LAB, self.devs(1, 2), {}, together=[(1, 2)])
        self.assertLessEqual(len(calls), 3)                                    # the second plan only when the ends were apart


class RunOptions(unittest.TestCase):
    """Where a start takes a family's run options from: twinax lab's own definition, by the CPU maker of the machine the
    device runs on; EVE's template only for a family that has none."""
    def test_the_definition_first_in_the_shape_the_builders_read_and_the_template_only_without_one(self):
        import clusterspec
        asked = []
        defs = types.SimpleNamespace(get=lambda name, vendor: asked.append((name, vendor)) or (
            {"qemu_nic": "vmxnet3", "options": {"qemu_nic": {"value": "vmxnet3"}, "qemu_options": {"value": f"-cpu host -for {vendor}"}}} if name == "vios" else None))
        tpl = {"options": {"qemu_nic": {"value": "e1000"}}}
        no_types = types.SimpleNamespace(STORE=types.SimpleNamespace(get=lambda t: None))
        with patch.dict(sys.modules, {"devdefs": defs, "enginetypes": no_types}), patch.object(live, "template_data", lambda t, cookie: tpl):
            got = live.run_options("vios", None, "AuthenticAMD")
            self.assertEqual((clusterspec._opt({}, got, "qemu_nic"), clusterspec._opt({}, got, "qemu_options")), ("vmxnet3", "-cpu host -for AuthenticAMD"))
            self.assertEqual(clusterspec._opt({"qemu_nic": "rtl8139"}, got, "qemu_nic"), "rtl8139")      # the node's own value still wins
            self.assertIs(live.run_options("mytemplate", None, "GenuineIntel"), tpl)                      # no definition: the template, as before
            live.run_options("vios")                                                                     # no machine named: this server's own maker
        self.assertEqual(asked[:2], [("vios", "AuthenticAMD"), ("mytemplate", "GenuineIntel")])
        self.assertIsInstance(asked[2][1], str)
        broken = types.SimpleNamespace(get=lambda name, vendor: 1 / 0)
        with patch.dict(sys.modules, {"devdefs": broken}), patch.object(live, "template_data", lambda t, cookie: tpl), self.assertLogs(level="ERROR"):
            self.assertIs(live.run_options("vios", None, "GenuineIntel"), tpl)                            # a definition that cannot be read: said, the template

    def test_every_shipped_definition_gives_the_builders_their_keys(self):
        try:
            import devdefs
        except ImportError:
            self.skipTest("no YAML reader here")
        import clusterspec
        with patch.object(live, "template_data", lambda t, cookie: self.fail(f"{t} has no definition")):
            for name in devdefs.names():
                tpl = live.run_options(name, None, "GenuineIntel")
                self.assertIsInstance(tpl.get("options"), dict, name)
                if tpl.get("type") == "qemu":
                    self.assertTrue(clusterspec._opt({}, tpl, "qemu_options"), name)

    def test_every_shipped_type_on_a_vm_starts_with_run_options(self):
        """12-21, from the app's own device list: a type with no definition of its own (Linux host) is run as the family it is
        based on; its start was refused with "no definition of here"."""
        import devtypes, clusterspec, tempfile
        with tempfile.TemporaryDirectory() as d, patch.object(live, "template_data", lambda t, cookie: {}), \
                patch.dict(sys.modules, {"enginetypes": types.SimpleNamespace(STORE=devtypes.Store(d))}):
            store = sys.modules["enginetypes"].STORE
            self.assertIn("linux-host", store.ids())
            for tid in store.ids():
                t = store.get(tid)
                if t.get("node_type") == "qemu" and t.get("get"):
                    self.assertTrue(clusterspec._opt({}, live.run_options(tid, None, "GenuineIntel"), "qemu_options"), tid)
            self.assertEqual(live.run_options("frr", None, "GenuineIntel"), {})             # a container keeps its type's own console

    def test_the_cpu_maker_of_the_machine_the_device_goes_to(self):
        pool = [{"id": "master", "caps": {"cpu_vendor": "GenuineIntel"}}, {"id": "sat9", "caps": {"cpu_vendor": "AuthenticAMD"}}, {"id": "arm", "caps": {}}]
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(pool_members=lambda: pool))
        self.assertEqual([live._cpu_vendor_of(cl, m) for m in ("sat9", "master", "arm", "gone")], ["AuthenticAMD", "GenuineIntel", None, None])
        self.assertIsNone(live._cpu_vendor_of(types.SimpleNamespace(CTL=None), "sat9"))

    def test_this_servers_cpu_maker_and_no_templates_to_generate_from(self):
        import importlib.util
        core = types.ModuleType("core")
        core.DATA, core.EXTRA_ROUTES, core.Fail = tempfile.mkdtemp(), {}, type("Fail", (Exception,), {})
        with patch.dict(sys.modules, {"core": core}):
            spec = importlib.util.spec_from_file_location("enginetypes_l5_test", os.path.join(os.path.dirname(__file__), "..", "..", "enginetypes.py"))
            et = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(et)
        d = tempfile.mkdtemp()
        for text, want in (("processor\t: 0\nvendor_id\t: AuthenticAMD\ncpu family\t: 25\n", "AuthenticAMD"), ("processor\t: 0\nvendor_id\t: GenuineIntel\n", "GenuineIntel"),
                           ("processor\t: 0\nBogoMIPS\t: 48.00\nCPU implementer\t: 0x41\n", "")):       # an ARM machine names no maker there
            with open(os.path.join(d, "cpuinfo"), "w") as f:
                f.write(text)
            self.assertEqual(et.cpu_vendor(os.path.join(d, "cpuinfo")), want)
        self.assertEqual(et.cpu_vendor(os.path.join(d, "nothere")), "")
        with patch.object(et.devtypes, "generate", side_effect=AssertionError("nothing to read")):
            r = et.regenerate()             # never a crash; since P-28 its types come from twinax's own
            self.assertEqual(r["errors"], {})                                                  # definitions
            self.assertIn("vios", r["written"])


if __name__ == "__main__":
    unittest.main()

"""Review of deploy 1, item 5: twinax routes that still went through EVE's builder (devices of twinax's builder were never
reached): the lab reset, the admin's stop and the lab timer's end now use the engine's verbs; and a cable's network is
both of its ends (item 8)."""
import importlib.util, inspect, os, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
LAB = "9858adcd-4628-4df5-a179-9106e3c27500"


def real_core():
    spec = importlib.util.spec_from_file_location("engine_routes_core", os.path.join(HERE, "..", "..", "core.py"))
    core = importlib.util.module_from_spec(spec)
    with patch("os.makedirs"):
        spec.loader.exec_module(core)
    return core


class Verbs:
    """The engine's verb_and_wait, recorded; every node done as asked unless listed in `fail`; `late` ones (verb, node) are
    not finished when the wait ends and still in flight."""
    def __init__(self, fail=(), late=(), refuse=""):
        self.calls, self.fail, self.late, self.quota = [], set(fail), set(late), []
        self.live, self.engine = types.ModuleType("live"), types.ModuleType("engine")
        self.live.verb_and_wait = self.verb_and_wait
        self.live.judge_and_hold = lambda lab, nodes, user: self.calls.append(("quota", sorted(nodes))) or ((refuse, None) if refuse else ("", "room"))
        self.released = []
        self.live.release_room = self.released.append
        self.live.inflight = lambda lab_id: {n: v for v, n in self.late}
        self.live.last_result = lambda lab_id, n: {"reason": "its console port is another device's"} if n in self.fail else None
        self.engine.get = lambda path: Lab(path)

    def verb_and_wait(self, lab, verb, nodes, user, cookie=None, timeout=120, quota=True):
        self.calls.append((lab.path, verb, sorted(nodes), user.get("tenant"), user.get("lab")))
        self.quota.append(quota)
        return {int(n): (int(n) not in self.fail, verb) for n in nodes if (verb, int(n)) not in self.late}

    def modules(self):
        return patch.dict(sys.modules, {"live": self.live, "engine": self.engine})


class Lab:
    def __init__(self, path):
        self.path = path
        self.tree = types.SimpleNamespace(getroot=lambda: types.SimpleNamespace(get=lambda k: LAB))


def step6(core):
    """agent/twinaxnames.py as engine step 6 has it: tap(lab, node, iface) with the lab in the name, legacy_tap for the old one."""
    d = {k: getattr(core.twinaxnames, k) for k in dir(core.twinaxnames) if not k.startswith("__")}
    d.update(tap=lambda lab, n, i: f"nt{lab[:8]}{n:02x}{i:02x}", legacy_tap=lambda n, i: f"nt{n}_{i}")
    return types.SimpleNamespace(**d)


class TapNames(unittest.TestCase):
    """Gap G2: twinax's builder names a port nt<lab8><node><port> from engine step 6; a device started before keeps
    nt<node>_<port>. Both are found, the newer first, whatever this machine's twinaxnames has."""
    def test_both_names_newest_first_and_read_back(self):
        core = real_core()
        self.assertEqual(core.twinax_taps(LAB, 2, 1), ["nt9858adcd0201", "nt2_1"])                       # engine step 6 (part 6): both, newest first
        self.assertEqual(core.parse_twinax_tap("nt9858adcd0201"), ("9858adcd", 2, 1))
        self.assertEqual(core.parse_twinax_tap("nt2_1"), (None, 2, 1))
        self.assertIsNone(core.parse_twinax_tap("vunl1_2_1"))
        with patch.object(core, "twinaxnames", step6(core)):
            self.assertEqual(core.twinax_taps(LAB, 2, 1), ["nt9858adcd0201", "nt2_1"])       # engine step 6: both, newest first
        self.assertEqual(core.twinax_port_here(LAB, 2, 1, unit_here=lambda *a: True, have={"nt2_1"}.__contains__), ("nt2_1", None))
        self.assertEqual(core.twinax_port_here(LAB, 2, 1, unit_here=lambda *a: True, have=set().__contains__),
                         (None, "that interface is not connected to anything"))
        self.assertEqual(core.twinax_port_here(LAB, 2, 1, unit_here=lambda *a: False, have={"nt2_1"}.__contains__), (None, None))


class LiveLink(unittest.TestCase):
    """Gaps G2 and G3: link quality, link state, impairments, experiments and captures reach a port of a device twinax's builder
    runs, on this machine or on another member (12-25: refused there, while the cable popup worked)."""
    @classmethod
    def setUpClass(cls):
        cls.core = real_core()

    def link(self, placed, unit_here, have, remote_up=False):
        core = self.core
        cl = types.ModuleType("cluster")
        cl.member_of = lambda lab, node: placed
        cl.CTL = types.SimpleNamespace(console_target=lambda *a: {"name": "member-mac", "host": "h", "port": 1, "reason": ""},
                                       is_running_remote=lambda lab, node: remote_up)
        with patch.dict(sys.modules, {"cluster": cl}), patch.object(core, "lab_uuid", lambda lab, cookie: LAB), \
                patch.object(core, "eve", lambda path, cookie: {"data": {"ethernet": {"0": {}, "1": {}}}}), \
                patch.object(core, "twinax_unit_here", lambda lab, node: unit_here), patch.object(core, "exists", have.__contains__):
            return core.live_link({"tenant": 1, "lab": "/x.yaml"}, "", {"node": 2, "iface": 1})

    def test_each_place_a_device_can_run(self):
        Fail = self.core.Fail
        with patch.object(self.core, "twinaxnames", step6(self.core)):
            self.assertEqual(self.link("hp-agent", True, {"nt9858adcd0201"}), (2, 1, "nt9858adcd0201"))  # twinax's, this machine (step 6)
        self.assertEqual(self.link("hp-agent", True, {"nt2_1"}), (2, 1, "nt2_1"))                       # started before step 6
        self.assertEqual(self.link("mac", False, set(), remote_up=True), (2, 1, "nt9858adcd0201"))     # that machine's name for it
        with self.assertRaises(Fail) as e:
            self.link("mac", False, set(), remote_up=False)
        self.assertEqual(e.exception.msg, "that node is not running, so the interface does not exist yet")
        with self.assertRaises(Fail) as e:
            self.link(None, False, {"vunl1_2_1"})                    # placed nowhere: no agent holds it (EVE's tap is no port)
        self.assertEqual(e.exception.code, 409)

    def test_a_networks_devices_are_the_agents_ports_on_it(self):
        with patch.object(self.core, "master_of", lambda d: "nb5"), \
                patch.object(self.core.os, "listdir", lambda p: ["nt2_1", "nt9858adcd0301", "ny5", "nx5_0001", "vunl1_4_0"]):
            self.assertEqual(self.core.quality_devs("nt2_1", "network"), ["nt2_1", "nt9858adcd0301"])
        with patch.object(self.core, "master_of", lambda d: None):
            self.assertEqual(self.core.quality_devs("nt2_1", "network"), ["nt2_1"])           # on no bridge: itself
            self.assertEqual(self.core.quality_devs("nt2_1", "link"), ["nt2_1"])

    def test_a_network_with_no_bridge_here_is_its_ports_in_the_lab(self):
        """Codex r2 N-06: an eBPF cable has no bridge: a whole-network call touched one end only."""
        import engineobj, unl
        lab_id = "9858adcd-0000-4000-8000-000000000001"
        table = {"l1": {"a": {"node": 2, "iface": 1}, "b": {"node": 3, "iface": 0}, "network": 5},
                 "l2": {"a": {"node": 4, "iface": 0}, "b": {"node": 6, "iface": 2}, "network": 7}}
        engine = types.ModuleType("engine")
        engine.get = lambda path: types.SimpleNamespace(tree=None)
        me = self.core.twinax_taps(lab_id, 2, 1)[0]
        with patch.object(self.core, "master_of", lambda d: None), patch.dict(sys.modules, {"engine": engine}), \
                patch.object(self.core, "need_lab", lambda u: "/x.yaml"), patch.object(unl, "view", lambda tree: {"id": lab_id}), \
                patch.object(engineobj, "link_table", lambda view: table):
            got = self.core.quality_devs(me, "network", {"lab": "/x.yaml"})
            self.assertEqual(got, [me, self.core.twinax_taps(lab_id, 3, 0)[0]])
            self.assertEqual(self.core.quality_devs(me, "link", {"lab": "/x.yaml"}), [me])          # one link: itself
            # a switch over two machines: this one's bridge holds one port, the lab names the other's too, none twice
            with patch.object(self.core, "master_of", lambda d: "nb5"), patch.object(self.core.os, "listdir", lambda p: ["nt2_1", "nx5_0001"]):
                self.assertEqual(self.core.quality_devs("nt2_1", "network", {"lab": "/x.yaml"}), ["nt2_1", self.core.twinax_taps(lab_id, 3, 0)[0]])
        src = open(self.core.__file__).read() + open(os.path.join(HERE, "..", "..", "impairments.py")).read()
        self.assertIn('quality_devs(dev, body.get("scope"), user)', src)
        self.assertIn("core.quality_devs(dev, scope, c.user)", src)


    def test_a_cable_stopped_from_one_end_is_let_go_from_the_other(self):
        """Review 12-26: the end on another machine stops the cable's record; "up" on the end here only did `ip link set`."""
        core, ran, said = self.core, [], []
        engine, v1 = types.ModuleType("engine"), types.ModuleType("enginev1")
        engine.get, stopped = lambda path: path, [True]
        v1.port_stopped = lambda lab, n, i: stopped[0]
        v1.set_port = lambda lab, user, n, i, stopped=None: said.append((n, i, stopped))
        post = lambda up: core.H.route(None, "POST", "/link/state", {}, {"node": 2, "iface": 1, "up": up}, {"lab": "/x.yaml", "username": "m", "role": "admin", "tenant": 0}, "")
        with patch.dict(sys.modules, {"engine": engine, "enginev1": v1}), patch.object(core, "live_link", lambda *a: (2, 1, "nt2_1")), \
                patch.object(core, "need_lab", lambda u: "/x.yaml"), patch.object(core, "is_up", lambda d: True), \
                patch.object(core, "run", lambda *a, **k: ran.append(a[-1])), patch.object(core, "exists", lambda d: True):
            post(True)
            stopped[0] = False
            post(True); post(False)
            self.assertEqual((said, ran), ([(2, 1, False)], ["up", "up", "down"]))
            with patch.object(core, "exists", lambda d: False):
                self.assertEqual(post(False), {"dev": "nt2_1", "up": False})
        self.assertEqual((said[1:], len(ran)), ([(2, 1, True)], 3))

    def test_a_port_on_another_machine_is_never_set_with_this_machines_tc(self):
        core, ran = self.core, []
        engine, v1 = types.ModuleType("engine"), types.ModuleType("enginev1")
        root = types.SimpleNamespace(get=lambda k: LAB)
        engine.get = lambda path: types.SimpleNamespace(tree=types.SimpleNamespace(getroot=lambda: root))
        asked = []
        v1.condition_port = lambda lab, user, n, i, q, seen=None: asked.append((n, i)) or ("l2-1" if i == 1 else None)
        there = core.twinax_taps(LAB, 2, 1)[0]
        with patch.dict(sys.modules, {"engine": engine, "enginev1": v1}), patch.object(core, "exists", lambda d: False), \
                patch.object(core, "run", lambda *a, **k: ran.append(a) or ""):
            core.link_quality({"lab": "/x.yaml"}, [there], {"delay_ms": 5})
            with self.assertRaises(core.Fail) as e:
                core.link_quality({"lab": "/x.yaml"}, [core.twinax_taps(LAB, 2, 3)[0]], {"delay_ms": 5})
        self.assertEqual((asked, ran, e.exception.msg), ([(2, 1), (2, 3)], [], core.NO_CABLE))


class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.core = real_core()

    def test_the_reset_stops_wipes_and_starts_through_the_engine(self):
        user, eve = {"tenant": 1, "username": "moh", "lab": "/x.yaml"}, []
        v = Verbs(late={("start", 2)})
        with v.modules(), patch.object(self.core, "lab_nodes", lambda lab: {"1": {}, "2": {}}), \
                patch.object(self.core, "eve", lambda *a, **k: eve.append(a) or {"status": "success"}):
            steps = self.core.lab_reset(user, "", {"start": True})
        self.assertEqual([c[1] for c in v.calls], [[1, 2], "stop", "wipe", "start"])
        self.assertEqual(v.calls[1], (self.core.LABS + "/x.yaml", "stop", [1, 2], 1, "/x.yaml"))
        self.assertEqual(v.quota, [True, True, False])                # its start not judged again (asked before the stop)
        self.assertEqual(v.released, ["room"])                         # its room kept from the question to its start (fixes5 review, 6)
        self.assertEqual(steps, {"stop": "success", "wipe": "success", "start": "queued for node(s) 2"})   # still in the queue
        self.assertEqual(eve, [])                                    # nothing of it through EVE's own API

    def test_a_reset_step_that_fails_stops_the_reset_with_its_sentence(self):
        """fixes2 review, item 3: a failed step read as part of a success."""
        user, v = {"tenant": 1, "username": "moh", "lab": "/x.yaml"}, Verbs(fail={2})
        with v.modules(), patch.object(self.core, "lab_nodes", lambda lab: {"1": {}, "2": {}}):
            with self.assertRaises(self.core.Fail) as e:
                self.core.lab_reset(user, "", {"start": True})
        self.assertEqual(e.exception.msg, "the reset's stop failed: node 2: its console port is another device's")
        self.assertEqual([c[1] for c in v.calls], [[1, 2], "stop"])
        self.assertEqual(v.released, ["room"])                         # a reset that failed gives its room back

    def test_a_reset_over_the_quota_is_refused_before_its_stop(self):
        """fixes3 review, item 8: the reset stopped and wiped the lab, then its start was refused by the quota: the lab
        was left down. The quota is asked first; the start then is not judged again."""
        user, v = {"tenant": 1, "username": "moh", "lab": "/x.yaml"}, Verbs(refuse="RAM quota: 4096 MB in use, the limit is 2048 MB")
        with v.modules(), patch.object(self.core, "lab_nodes", lambda lab: {"1": {}, "2": {}}):
            with self.assertRaises(self.core.Fail) as e:
                self.core.lab_reset(user, "", {"start": True})
            self.assertEqual((e.exception.code, e.exception.msg), (403, "RAM quota: 4096 MB in use, the limit is 2048 MB"))
            self.assertEqual(v.calls, [("quota", [1, 2])])           # nothing stopped
            self.core.lab_reset(user, "", {})                        # a reset without a start: no quota to ask
        self.assertEqual([c[1] for c in v.calls[1:]], ["stop", "wipe"])

    def test_the_admins_stop_reaches_both_builders_through_the_engine(self):
        v = Verbs()
        import wanted
        w = wanted.Store(tempfile.mkdtemp())
        w.set(LAB, 5, True, "start", "moh", tenant=1)               # twinax's builder: wanted by user 1, its agent runs it
        w.set(LAB, 6, True, "start", "ali", tenant=2)
        ev1 = types.ModuleType("enginev1")
        ev1.WANTED = w
        cl = types.ModuleType("cluster")
        silent = []                                                  # what a member that does not answer last reported
        cl.CTL = types.SimpleNamespace(running_remote=lambda lab: {5, 6} if lab == LAB else set(),
                                       running_entries=lambda every=False: [{"lab": LAB, "node": n} for n in [5, 6] + (silent if every else [])])
        with v.modules(), patch.dict(sys.modules, {"enginev1": ev1, "cluster": cl}), \
                patch.object(self.core, "lab_paths", lambda want=None: {LAB: "/x.yaml"}), \
                patch.object(self.core, "run", lambda *a, **k: self.fail(f"EVE's wrapper was run: {a}")):
            self.assertEqual(self.core.running_of(1), {"5": LAB})
            self.assertEqual(self.core.admin_stop({"tenant": 1}), {"stopped": [5], "left": []})
            self.assertEqual(v.calls, [(self.core.LABS + "/x.yaml", "stop", [5], 1, "/x.yaml")])
            v.calls.clear()
            self.assertEqual(self.core.admin_stop({"tenant": 1, "node": 5}), {"stopped": [5], "left": []})
            with self.assertRaises(self.core.Fail):
                self.core.admin_stop({"tenant": 1, "node": 6})       # user 2's device
            # recheck F2 (12-09): a member that stopped answering still runs user 1's node 7: no stop reaches it, so it is
            # left, never "done" (stop-all read the lenient list and answered success)
            w.set(LAB, 7, True, "start", "moh", tenant=1)
            silent.append(7)
            self.assertEqual(self.core.admin_stop({"tenant": 1})["left"], [(LAB, 7)])
            self.assertEqual(self.core.admin_stop({"tenant": 1, "node": 7}), {"stopped": [], "left": [(LAB, 7)]})
            cl.CTL.running_entries = lambda every=False: (_ for _ in ()).throw(OSError("unreadable"))
            self.assertEqual(self.core.admin_stop({"tenant": 1})["left"], [("", "?")])   # cannot tell: never "done"

    def test_one_number_in_two_labs_of_a_user_stops_in_both_and_a_refused_stop_is_said(self):
        """Final review 12-09, C15: {node: lab} kept one lab per number, so node 1 of lab B kept running; and a stop that
        was refused or timed out was just absent, so "stop every node" answered success."""
        calls = []
        with patch.object(self.core, "running_pairs", lambda t: {("A", "1"), ("B", "1"), ("B", "2")}), \
                patch.object(self.core, "stop_as", lambda lab, ids, by, t: calls.append((lab, ids)) or [n for n in ids if (lab, n) != ("B", 2)]):
            got = self.core.admin_stop({"tenant": 1})
            self.assertEqual(calls, [("A", [1]), ("B", [1, 2])])
            self.assertEqual(got, {"stopped": [1, 1], "left": [("B", 2)]})
            with self.assertRaises(self.core.Fail) as e:
                self.core.admin_stop({"tenant": 1, "node": 1})          # which lab's node 1: never a guess
            self.assertIn("stop it from its lab", str(e.exception))
            calls.clear()
            self.core.admin_stop({"tenant": 1, "node": 1, "lab_id": "B"})
            self.assertEqual(calls, [("B", [1])])

    def test_a_device_whose_record_has_no_user_is_given_the_pod_of_who_asked(self):
        """fixes2 review, item 9: twinax-built devices were listed with tenant None (the admin's stop sent null)."""
        import wanted
        w = wanted.Store(tempfile.mkdtemp())
        w.set(LAB, 5, True, "start", "moh")                          # an older record: no tenant in it
        w.set(LAB, 6, True, "start", "ali", tenant=2)
        ev1 = types.ModuleType("enginev1")
        ev1.WANTED = w
        cl = types.ModuleType("cluster")
        cl.CTL = types.SimpleNamespace(running_remote=lambda lab: {5, 6})
        asked = []
        with patch.dict(sys.modules, {"enginev1": ev1, "cluster": cl}), \
                patch.object(self.core, "sql", lambda q: asked.append(q) or ([["3", "moh"]] if q == "select id, username from pods" else [])), \
                patch.object(self.core, "DATA", tempfile.mkdtemp()):
            self.assertEqual((self.core.tenant_of(LAB, 5), self.core.tenant_of(LAB, 6), self.core.tenant_of(LAB, 7)), (3, 2, None))
            self.assertEqual(self.core.running_of(3), {"5": LAB})
            self.assertEqual(self.core.running_of(2), {"6": LAB})
        with self.assertRaises(self.core.Fail) as e:
            self.core.admin_stop({"tenant": None})
        self.assertEqual(e.exception.code, 400)

    def test_a_record_without_a_user_goes_by_the_share_map_and_never_by_a_guess(self):
        """fixes3 review, item 7: the own pod of a user who works in someone else's (shared_pods.json) credited the device
        to the wrong user, for good once the admin's stop wrote it into the record; and each device asked the database."""
        import json, wanted
        w = wanted.Store(tempfile.mkdtemp())
        for n, by in ((5, "moh"), (6, "ali"), (7, "sam"), (8, "kim"), (9, "zed")):
            w.set(LAB, n, True, "start", by)                         # older records: no tenant in them
        data = tempfile.mkdtemp()
        with open(os.path.join(data, "shared_pods.json"), "w") as f:
            json.dump({"ali": 4, "sam": {"pod": 3, "lab": "/x.yaml"}, "kim": {"pod": 3, "lab": "/other.yaml"}}, f)
        ev1 = types.ModuleType("enginev1")
        ev1.WANTED = w
        cl = types.ModuleType("cluster")
        cl.CTL = types.SimpleNamespace(running_remote=lambda lab: {5, 6, 7, 8, 9},
                                       running_entries=lambda every=False: [{"lab": LAB, "node": n, "state": "running"} for n in (5, 6, 7, 8, 9)])
        asked = []
        pods = [["1", "moh"], ["2", "ali"], ["6", "sam"], ["7", "kim"]]
        with patch.dict(sys.modules, {"enginev1": ev1, "cluster": cl}), \
                patch.object(self.core, "DATA", data), patch.object(self.core, "lab_paths", lambda want=None: {LAB: "/x.yaml"}), \
                patch.object(self.core, "sql", lambda q: asked.append(q) or (pods if q == "select id, username from pods" else [])):
            got = {r["node"]: r["tenant"] for r in self.core.running_rows()}
            self.assertEqual(got, {5: 1, 6: 4, 7: 3, 8: None, 9: None})     # own pod; fixed; joined this lab; joined another; no pod
            self.assertEqual(len(asked), 1)                                  # one read for all five devices
            self.assertEqual(self.core.running_of(4), {"6": LAB})
            self.assertEqual(self.core.running_of(2), {})                    # ali's own pod is not where ali works

    def test_what_runs_is_listed_from_the_agents_reports(self):
        """fixes2 review, item 11: the routes that count or list running devices (backups, image delete, the users page,
        the pod a lab runs in) read EVE's processes only. Part 8: every device is an agent's, this server's own included."""
        import wanted
        w = wanted.Store(tempfile.mkdtemp())
        w.set(LAB, 5, True, "start", "moh", tenant=1)
        ev1 = types.ModuleType("enginev1")
        ev1.WANTED = w
        cl = types.ModuleType("cluster")
        cl.CTL = types.SimpleNamespace(running_entries=lambda every=False: [{"lab": LAB, "node": 5, "state": "running", "mem_mb": 40},
                                                               {"lab": LAB, "node": 3, "state": "running", "mem_mb": 1}])
        with patch.dict(sys.modules, {"enginev1": ev1, "cluster": cl}), patch.object(self.core, "sql", lambda q: []), \
                patch.object(self.core, "DATA", tempfile.mkdtemp()):
            rows = sorted(self.core.running_rows(), key=lambda r: r["node"])
        self.assertEqual([(r["node"], r["tenant"], r["mem_mb"], r["builder"]) for r in rows], [(3, None, 1, "twinax"), (5, 1, 40, "twinax")])
        with patch.dict(sys.modules, {"cluster": types.ModuleType("cluster")}):
            self.assertEqual(self.core.running_rows(), [])
        # a check before a change never reads a failed read of the members as "nothing runs" (final review 12-09, C16)
        def broken(every=False):
            raise OSError("reports locked")
        bad = types.ModuleType("cluster")
        bad.CTL = types.SimpleNamespace(running_entries=broken)
        with patch.dict(sys.modules, {"cluster": bad}):
            self.assertEqual(self.core.running_rows(), [])
            with self.assertRaises(self.core.Fail):
                self.core.running_rows(strict=True)

    def test_the_lab_timer_end_stops_its_lab_through_the_engine(self):
        v, tmp = Verbs(), tempfile.mkdtemp()
        with open(os.path.join(tmp, "x.yaml"), "w") as f:
            f.write(f'<lab id="{LAB}" name="x"><topology><nodes><node id="1"/><node id="2"/></nodes></topology></lab>')
        with v.modules(), patch.object(self.core, "LABS", tmp), patch.object(self.core, "lab_nodes", lambda lab: {"1": {}, "2": {}}), \
                patch.object(self.core, "lab_paths", lambda want=None: {LAB: "/x.yaml"}):
            self.core.timer_stop("1", {"lab": "/x.yaml", "user": "moh"})
        self.assertEqual(v.calls, [(tmp + "/x.yaml", "stop", [1, 2], 1, "/x.yaml")])

    @staticmethod
    def roles(**names):
        return types.SimpleNamespace(role_of=lambda n: names.get(n, "editor"))

    def test_a_timer_that_ran_out_saves_with_twinax_then_stops_and_ends_even_when_both_fail(self):
        """Integration review 12-06, item 4: the save ran EVE-NG's wrapper outside any try; without it the loop's thread
        ended (no lab timer, no session flush again). Now twinax's exporter saves, and nothing a timer does ends the loop."""
        did, cr = [], types.ModuleType("cfgrunner")
        cr.RUNNER = types.SimpleNamespace(export=lambda rel, nodes, tenant, by: did.append(("export", rel, nodes, tenant, by)) or
                                          {"results": [{"node": 1, "result": "exported"}]})
        timers = {"1": {"lab": "/x.yaml", "user": "moh", "ends": 0}, "2": {"lab": "/y.yaml", "user": "ann", "ends": time.time() + 3600}}
        with patch.dict(sys.modules, {"cfgrunner": cr, "policy": self.roles()}), patch.object(self.core, "timers", timers), \
                patch.object(self.core, "save_state", lambda: None), \
                patch.object(self.core, "timer_stop", lambda tenant, t: did.append(("stop", tenant, t["lab"]))):
            self.core.timers_due(spawn=lambda fn, name: fn())
            self.assertEqual(did, [("export", "/x.yaml", None, 1, "moh"), ("stop", "1", "/x.yaml")])
            self.assertEqual(list(timers), ["2"])                                  # the other timer runs on
            timers["3"] = {"lab": "/z.yaml", "user": "bo", "ends": 0}
            cr.RUNNER = types.SimpleNamespace(export=lambda *a: (_ for _ in ()).throw(OSError("console gone")))
            self.core.timers_due(spawn=lambda fn, name: fn())                       # the save failed: never raises
            self.assertEqual(did[-1], ("stop", "3", "/z.yaml"))
            self.assertEqual(list(timers), ["2"])
        self.assertNotIn("WRAPPER", inspect.getsource(self.core.timers_due) + inspect.getsource(self.core.timer_save))

    def test_the_timer_says_in_the_lab_what_it_saved_or_why_not(self):
        """Audit 12-08, M29: on a locked lab the timer's save was refused and nothing was said before the stop."""
        said = []
        eng = types.SimpleNamespace(get=lambda path: types.SimpleNamespace(emit=lambda op, by: said.append((path.rsplit("/", 1)[1], op, by))))
        cr = types.ModuleType("cfgrunner")
        cr.RUNNER = types.SimpleNamespace(export=lambda *a: {"results": [{"node": 1, "result": "exported"}, {"node": 2, "result": "no_answer"},
                                                                         {"node": 3, "result": "not_running"}]})
        with patch.dict(sys.modules, {"cfgrunner": cr, "engine": eng, "policy": self.roles()}):
            self.core.timer_save("1", {"lab": "/x.yaml", "user": "moh"})
            cr.RUNNER = types.SimpleNamespace(export=lambda *a: (_ for _ in ()).throw(self.core.Fail(409, "the lab is locked")))
            self.core.timer_save("1", {"lab": "/x.yaml", "user": "moh"})
        self.assertEqual(said, [("x.yaml", {"op": "timer", "saved": 1, "missed": 1}, "moh"),
                                ("x.yaml", {"op": "timer", "saved": 0, "reason": "the lab is locked"}, "moh")])

    def test_a_timer_set_by_a_user_saves_nothing_and_says_so(self):
        """Readers 12-15, P3 (D2-08 by another route): the role that may not change labs set a one-minute timer, and the
        exporter wrote over the lab's saved configs."""
        said, ran = [], []
        eng = types.SimpleNamespace(get=lambda path: types.SimpleNamespace(emit=lambda op, by: said.append(op)))
        cr = types.ModuleType("cfgrunner")
        cr.RUNNER = types.SimpleNamespace(export=lambda *a: ran.append(a) or {"results": []})
        with patch.dict(sys.modules, {"cfgrunner": cr, "engine": eng, "policy": self.roles(stu="user")}):
            self.core.timer_save("1", {"lab": "/x.yaml", "user": "stu"})
            self.assertEqual((ran, said), ([], [{"op": "timer", "saved": 0, "reason": "the account that set it may not change labs"}]))
            self.core.timer_save("1", {"lab": "/x.yaml", "user": "ed"})
            self.assertEqual(len(ran), 1)

    def test_a_long_timer_save_never_holds_the_loop_nor_another_users_timer(self):
        """Second review 12-06, item 7: a save of a big lab still booting took minutes inside the 5 s loop."""
        gate, started, done = threading.Event(), [], []
        def save(tenant, t):
            started.append(tenant)
            if tenant == "1":
                gate.wait(5)                                                     # the slow one
        timers = {"1": {"lab": "/x.yaml", "ends": 0}, "2": {"lab": "/y.yaml", "ends": 0}}
        threads = []
        def spawn(fn, name):
            th = threading.Thread(target=fn, daemon=True, name=name)
            threads.append(th)
            th.start()
        self.addCleanup(lambda: [th.join(5) for th in threads])
        with patch.object(self.core, "timers", timers), patch.object(self.core, "save_state", lambda: None), \
                patch.object(self.core, "timer_save", save), patch.object(self.core, "timer_stop", lambda tenant, t: done.append(tenant)):
            t0 = time.monotonic()
            self.core.timers_due(spawn)
            self.core.timers_due(spawn)                                          # the next pass: nothing started twice
            self.assertLess(time.monotonic() - t0, 1)
            for _ in range(100):
                if "2" in done:
                    break
                time.sleep(0.02)
            self.assertEqual(done, ["2"])                                         # the other user's timer was not held
            self.assertIn("1", timers)                                            # still there while it is carried out
            gate.set()
            for _ in range(100):
                if "1" not in timers:
                    break
                time.sleep(0.02)
            self.assertEqual((sorted(done), sorted(started), timers), (["1", "2"], ["1", "2"], {}))
            for th in threads:                                                    # none outlives the patches
                th.join(5)

    def test_a_timer_set_again_during_the_save_is_kept_and_its_lab_not_stopped(self):
        """Third review 12-06, item 5: a new timer set during a long save was kept, yet the lab was stopped at its end."""
        stopped, timers = [], {"1": {"lab": "/x.yaml", "ends": 0}}
        def save(tenant, t):
            timers[tenant] = {"lab": "/x.yaml", "ends": time.time() + 3600}       # the user gives 60 more minutes meanwhile
        with patch.object(self.core, "timers", timers), patch.object(self.core, "save_state", lambda: None), \
                patch.object(self.core, "timer_save", save), patch.object(self.core, "timer_stop", lambda tenant, t: stopped.append(tenant)):
            self.core.timers_due(spawn=lambda fn, name: fn())
        self.assertEqual(stopped, [])
        self.assertIn("1", timers)

    def test_each_lab_has_its_own_timer_that_everyone_in_it_sees(self):
        """Final audit F-02, B-20: one timer per account: a teacher's next lab took the one before, a student saw none."""
        tmp, ids = tempfile.mkdtemp(), {}
        for i in (1, 2):
            ids[i] = LAB[:-1] + str(i)
            with open(os.path.join(tmp, f"s{i}.yaml"), "w") as f:
                f.write(f"id: {ids[i]}\nname: s{i}\n")
        teacher = lambda i: {"tenant": 1, "username": "teacher", "role": "editor", "lab": f"/s{i}.yaml"}
        student = {"tenant": 7, "username": "stu", "role": "user", "lab": "/s1.yaml"}
        did, core = [], self.core
        with patch.object(core, "LABS", tmp), patch.object(core, "timers", {}), patch.object(core, "save_state", lambda: None):
            for i in (1, 2):
                core.timer_set(teacher(i), {"minutes": 60})
            self.assertEqual({t["lab"] for t in core.timers.values()}, {"/s1.yaml", "/s2.yaml"})
            self.assertEqual(core.timer_view(ids[1])["minutes"], 60)
            for m in (0, 600):
                with self.assertRaises(core.Fail) as e:                          # the exam's time is not the student's to change
                    core.timer_set(student, {"minutes": m})
                self.assertEqual(e.exception.code, 403)
            core.timer_set(teacher(2), {"minutes": 0})
            self.assertEqual(list(core.timers), [ids[1]])                        # the other lab's runs on
            core.timers[ids[1]]["ends"] = 0
            with patch.object(core, "lab_paths", lambda want=None: {ids[1]: "/exam/s1.yaml"}), \
                    patch.object(core, "timer_save", lambda tenant, t: None), \
                    patch.object(core, "timer_stop", lambda tenant, t: did.append((tenant, t["lab"]))):
                core.timers_due(spawn=lambda fn, name: fn())                     # renamed meanwhile: found by its id
            self.assertEqual((did, core.timers), ([("1", "/exam/s1.yaml")], {}))
            old = core.timers_saved({"1": {"ends": 5, "lab": "/s2.yaml", "user": "teacher", "minutes": 1}, "3": {"ends": 5, "lab": "/gone.yaml"}})
            self.assertEqual((old[ids[2]]["tenant"], old["3"]["tenant"]), ("1", "3"))   # an older version's, kept by account
            self.assertEqual(core.timers_saved(old), old)

    def test_a_state_that_cannot_be_saved_never_blocks_that_users_next_timer(self):
        """Third review 12-06, item 2: save_state raising (a full disk) left the user in the "ending" set for good."""
        stopped, timers = [], {"1": {"lab": "/x.yaml", "ends": 0}}
        full = lambda: (_ for _ in ()).throw(OSError(28, "No space left on device"))
        with patch.object(self.core, "timers", timers), patch.object(self.core, "save_state", full), \
                patch.object(self.core, "timer_save", lambda tenant, t: None), \
                patch.object(self.core, "timer_stop", lambda tenant, t: stopped.append(t["lab"])):
            self.core.timers_due(spawn=lambda fn, name: fn())
            timers["1"] = {"lab": "/y.yaml", "ends": 0}                            # space freed, a new timer ran out
            self.core.timers_due(spawn=lambda fn, name: fn())
        self.assertEqual(stopped, ["/x.yaml", "/y.yaml"])
        self.assertNotIn("1", self.core._ENDING)

    def test_no_background_job_asks_eves_docker(self):
        """Integration review 12-06, item 10: two background jobs asked EVE's Docker (tcp 4243) every pass. Part 8: they are
        gone; no tick auto.py registers names that Docker."""
        ticks = []
        with patch.dict(sys.modules, {"core": self.core}), patch("os.makedirs"), patch.object(self.core, "TICKS", ticks):
            spec = importlib.util.spec_from_file_location("auto_no_eve", os.path.join(HERE, "..", "..", "auto.py"))
            auto = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(auto)
        self.assertTrue(ticks)
        self.assertFalse({"orphan_containers_tick", "docker_count_tick", "restart_tick"} & {t.__name__ for t in ticks})
        with open(os.path.join(HERE, "..", "..", "auto.py")) as f:
            self.assertNotIn("4243", f.read())


class Quota(unittest.TestCase):
    """Gap G1: the quota counts what this user runs on every builder and machine, and the engine's start asks it."""
    def setUp(self):
        fake = types.ModuleType("core")
        fake.DATA, fake.EXTRA_ROUTES = tempfile.mkdtemp(), {}
        fake.Fail = type("Fail", (Exception,), {})
        labs = {"/a.yaml": {"1": {"ram": "1024", "cpu": "1", "type": "qemu"}, "2": {"ram": "1024", "cpu": "1", "type": "qemu"}},
                "/b.yaml": {"5": {"ram": "2048", "cpu": "2", "type": "qemu"}}}
        fake.lab_nodes = lambda lab: labs.get(lab, {})
        fake.lab_paths = lambda want=None: {LAB: "/a.yaml", "other": "/b.yaml"}
        fake.running_pairs = lambda tenant: {("other", "5")}          # twinax's builder runs node 5 of lab b for this user
        with patch.dict(sys.modules, {"core": fake}):
            spec = importlib.util.spec_from_file_location("policy_quota_test", os.path.join(HERE, "..", "..", "policy.py"))
            self.policy = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.policy)
        self.rules = {"moh": {"role": "admin", "ram_mb": 3072}}
        p = patch.object(self.policy, "rule", lambda u: self.rules.get(u))
        p.start()
        self.addCleanup(p.stop)

    def test_a_device_twinax_builder_runs_counts(self):
        self.assertEqual(self.policy.start_allowed("moh", 1, "/a.yaml", [1]), (True, ""))
        self.assertEqual(self.policy.start_allowed("moh", 1, "/a.yaml", [1, 2]),
                         (False, "RAM quota: 2048 MB in use, this needs 2048 MB more, the limit is 3072 MB"))
        self.assertEqual(self.policy.start_allowed("ali", 1, "/a.yaml", [1, 2]), (True, ""))        # no rule: no quota
        self.assertEqual(self.policy.quota_ok(self.rules["moh"], 1, "GET", "/api/labs/a.yaml/nodes/start")[0], False)   # EVE's start too

    def test_a_start_still_under_way_counts_and_a_replay_is_judged_device_by_device(self):
        """fixes3 review, item 8."""
        fake_live = types.ModuleType("live")
        fake_live.claimed = lambda tenant: {(LAB, 1)} if tenant == 1 else set()     # node 1's start is being made
        with patch.dict(sys.modules, {"live": fake_live}):
            self.assertEqual(self.policy.start_allowed("moh", 1, "/a.yaml", [2]),
                             (False, "RAM quota: 3072 MB in use, this needs 1024 MB more, the limit is 3072 MB"))
            self.assertEqual(self.policy.quota_ok(self.rules["moh"], 1, "GET", "/api/labs/a.yaml/nodes/2/start")[0], False)
        self.assertEqual(self.policy.start_split("moh", 1, "/a.yaml", [1, 2]),
                         {2: "RAM quota: 3072 MB in use, this needs 1024 MB more, the limit is 3072 MB"})   # node 1 fits, 2 does not
        self.assertEqual(self.policy.start_split("ali", 1, "/a.yaml", [1, 2]), {})


class UsersPage(unittest.TestCase):
    """fixes3 review, item 1: the users list was overwritten by the running rows; the admin's Users page raised (devices
    running) or listed no one (none running). Two users; one device of each builder runs, both in moh's pod."""
    def test_every_user_is_listed_with_what_runs_in_their_space(self):
        fake = types.ModuleType("core")
        fake.DATA, fake.EXTRA_ROUTES = tempfile.mkdtemp(), {}
        fake.Fail = type("Fail", (Exception,), {})
        fake.need_admin = lambda user: None
        fake.sql = lambda q: [("1", "moh"), ("2", "ali")] if "from pods" in q else \
            [("ali", "/", "a@x", "Ali"), ("moh", "/", "m@x", "Moh")]
        fake.running_rows = lambda strict=False: [{"tenant": 1, "mem_mb": 300, "builder": "eve"}, {"tenant": 1, "mem_mb": 200, "builder": "twinax"}]
        with patch.dict(sys.modules, {"core": fake}):
            spec = importlib.util.spec_from_file_location("policy_users_test", os.path.join(HERE, "..", "..", "policy.py"))
            policy = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(policy)
            with patch.object(policy, "load", lambda: {"users": {}}):
                out = policy.users_get(types.SimpleNamespace(user={"username": "admin"}))
        got = {u["user"]: (u["running_nodes"], u["running_mb"]) for u in out}
        self.assertEqual(got, {"ali": (0, 0), "moh": (2, 500)})


if __name__ == "__main__":
    unittest.main()

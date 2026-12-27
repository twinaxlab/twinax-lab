"""Engine step 6: the link verbs of the engine API (stop, start, disconnect, connect, conditioning, counters, capture).
A verb stores what the link is wanted to be, refreshes the agent that holds each end (EVE removal, Part 8: every end is
an agent's; the master is just a node), and emits one `link_state` event with the values before (spec sections 6, 10)."""
import importlib.util, os, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import linkend

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
VIEW = {"id": LAB, "name": "t", "nodes": {
    1: {"id": 1, "name": "sw1", "type": "qemu", "template": "viosl2", "interfaces": {0: {"name": "Gi0/0", "network_id": 1}}},
    2: {"id": 2, "name": "pc", "type": "vpcs", "template": "vpcs", "interfaces": {0: {"name": "eth0", "network_id": 1}}},
    3: {"id": 3, "name": "sw3", "type": "qemu", "template": "viosl2", "interfaces": {0: {"name": "Gi0/0", "network_id": 2}}},
    4: {"id": 4, "name": "c4", "type": "docker", "template": "docker", "interfaces": {0: {"name": "eth0", "network_id": 2}}}},
    "networks": {1: {"id": 1, "visibility": 0}, 2: {"id": 2, "visibility": 0}}}


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


class Ctx:
    def __init__(self, user, cookie, q, body, handler):
        self.user, self.cookie, self.q, self.body, self.handler = user, cookie, q, body, handler


class Verbs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        core = types.ModuleType("core")
        core.DATA, core.LABS, core.Fail, core.Ctx = self.tmp, "/labs", Fail, Ctx
        core.Accepted = type("Accepted", (), {"__init__": lambda s, d: setattr(s, "data", d)})
        core.PATTERN_ROUTES, core.EXTRA_ROUTES = [], {}
        core.lab_paths = lambda ids: {LAB: "/x.yaml"} if LAB in ids else {}
        core.NOT_RUNNING = "start the device first"
        core.captures, core.capture_list = {}, lambda user=None: []
        self.events = []
        self.lab = types.SimpleNamespace(version=1, path="/labs/x.yaml", tree=None,
                                         emit=lambda payload, by, prev=None: self.events.append((payload, by, prev)))
        engine = types.ModuleType("engine")
        engine.get = lambda path: self.lab
        enginetypes = types.ModuleType("enginetypes")
        enginetypes.STORE = None
        self.p = patch.dict(sys.modules, {"core": core, "conrecm": types.ModuleType("conrecm"), "enginetypes": enginetypes, "engine": engine})
        self.p.start()
        self.addCleanup(self.p.stop)
        spec = importlib.util.spec_from_file_location("enginev1_links_test", os.path.join(HERE, "..", "..", "enginev1.py"))
        self.v1 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.v1)
        self.core = core
        self.place, self.refreshed = {"1": "sat1", "2": "sat1"}, []
        for p in (patch.object(self.v1.unl, "view", lambda tree: VIEW),
                  patch.object(self.v1, "_placement", lambda lab_id: dict(self.place)),
                  patch.object(self.v1, "_refresh", lambda lab, tenant: self.refreshed.append(tenant)),
                  patch.object(self.v1, "_link_answer", lambda lab, user, lid: {"id": lid, "rec": self.v1.links.store().all(LAB).get(lid)})):
            p.start()
            self.addCleanup(p.stop)

    def call(self, method, path, body=None, q=None):
        for m, rx, fn in self.core.PATTERN_ROUTES:
            hit = rx.fullmatch(path) if m == method else None
            if hit:
                c = Ctx({"role": "admin", "lab": "/x.yaml", "username": "moh", "tenant": 0}, "ck", q or {}, body or {}, None)
                c.m = hit
                return fn(c)
        raise AssertionError(f"no route for {method} {path}")

    def path(self, lid, verb):
        return f"/v1/labs/{LAB}/links/{lid}/{verb}"

    def test_stop_is_stored_handed_to_the_agents_and_announced_with_the_value_before(self):
        got = self.call("POST", self.path("l1-0", "stop"))
        self.assertTrue(got["rec"]["stopped"])
        payload, by, prev = self.events[-1]
        self.assertEqual((payload["op"], payload["link"], payload["now"]["state"], prev["state"], by), ("link_state", "l1-0", "stopped", "up", "moh"))
        self.assertEqual(payload["ends"], [{"end": "a", "member": "sat1"}, {"end": "b", "member": "sat1"}])
        self.call("POST", self.path("l1-0", "start"))
        self.assertEqual((self.events[-1][0]["now"]["state"], self.events[-1][2]["state"]), ("up", "stopped"))
        self.assertEqual(self.refreshed, [0, 0])                                # one desired-state refresh per verb

    def test_a_device_that_is_not_running_gets_the_values_at_its_start_only(self):
        self.place = {}                                                         # held by no agent
        self.call("POST", self.path("l1-0", "stop"))
        self.assertEqual((self.refreshed, self.events[-1][0]["ends"]), ([], []))
        self.assertTrue(self.v1.links.store().all(LAB)["l1-0"]["stopped"])      # kept for its start (its agent's desired state)

    def test_disconnect_on_a_type_that_cannot_see_it_is_one_sentence_and_nothing_else(self):
        with self.assertRaises(Fail) as e:
            self.call("POST", self.path("l1-0", "disconnect"), {"end": "b"})     # the VPCS end
        self.assertEqual(e.exception.code, 409)
        self.assertIn("stop the link instead", e.exception.msg)
        self.assertEqual((self.events, self.refreshed, self.v1.links.store().all(LAB)), ([], [], {}))

    def test_disconnect_of_both_ends_takes_the_ones_that_can_and_says_the_others(self):
        self.place = {"1": "sat1"}                                              # the vIOS-L2 runs on twinax's builder: set_link works
        got = self.call("POST", self.path("l1-0", "disconnect"))
        self.assertEqual(got["rec"]["disconnected"], {"a": True, "b": False})
        self.assertIn("end b:", got["message"])
        self.assertEqual(self.refreshed, [0])
        self.call("POST", self.path("l1-0", "connect"))
        self.assertEqual(self.v1.links.store().all(LAB)["l1-0"]["disconnected"], {"a": False, "b": False})

    def test_a_qemu_on_this_server_is_its_agents_and_has_its_control_socket(self):
        """Part 8: no other builder runs a QEMU here (EVE's had no control socket): the pull is never refused for that."""
        self.assertIsNone(self.v1.pull_problem(VIEW, 1, None))
        with self.assertRaises(Fail) as e:
            self.call("POST", self.path("l1-0", "disconnect"), {"end": "c"})
        self.assertEqual(e.exception.code, 400)

    def test_conditioning_keeps_its_values_off_and_on_and_says_what_is_wrong(self):
        self.call("PUT", self.path("l3-0", "conditioning"), {"delay_ms": 50, "loss_pct": 5})
        rec = self.call("PUT", self.path("l3-0", "conditioning"), {"on": False})["rec"]
        for side in ("a", "b"):                                                 # no `end`: both directions
            c = rec["conditioning"][side]
            self.assertEqual((c["on"], c["delay_ms"], c["loss_pct"]), (False, 50, 5))
        rec = self.call("PUT", self.path("l3-0", "conditioning"), {"on": True})["rec"]
        self.assertEqual(linkend.netem_args(rec["conditioning"]["b"]), ["limit", "5000", "delay", "50ms", "loss", "5%"])
        with self.assertRaises(Fail) as e:
            self.call("PUT", self.path("l3-0", "conditioning"), {"jitter_ms": 4, "delay_ms": 0})
        self.assertEqual((e.exception.code, e.exception.msg), (400, "jitter needs a delay"))
        self.assertEqual(self.events[-1][2]["conditioning"]["a"]["on"], False)  # each change carried the value before

    def test_two_conditioning_changes_at_once_both_land(self):
        """Review 1, item 13: the record was read outside the store's lock, so one of two PUTs at once was lost. Here the
        other PUT lands between this one's start and its write."""
        st = self.v1.links.store()
        orig, first = st.set, [True]

        def set_after_another(lab_id, lid, link, change):
            if first[0] and lid == "l1-0":
                first[0] = False
                orig(lab_id, lid, link, lambda r: self.v1._set_cond(r, {"a": linkend.check({"loss_pct": 3}, self.v1.links.cond_of(r, "a")),
                                                                         "b": linkend.check({"loss_pct": 3}, self.v1.links.cond_of(r, "b"))}))
            return orig(lab_id, lid, link, change)
        with patch.object(st, "set", set_after_another):
            self.call("PUT", self.path("l1-0", "conditioning"), {"delay_ms": 10})
        rec = st.all(LAB)["l1-0"]["conditioning"]["a"]
        self.assertEqual((rec["delay_ms"], rec["loss_pct"]), (10, 3))
        with self.assertRaises(Fail):                                               # a wrong value still says so, and stores nothing
            self.call("PUT", self.path("l1-0", "conditioning"), {"jitter_ms": 9, "delay_ms": 0})
        self.assertEqual(st.all(LAB)["l1-0"]["conditioning"]["a"]["delay_ms"], 10)

    def test_one_direction_is_set_on_its_own(self):
        self.call("PUT", self.path("l1-0", "conditioning"), {"delay_ms": 20, "end": "b"})
        rec = self.v1.links.store().all(LAB)["l1-0"]
        self.assertIsNone(rec["conditioning"]["a"])                             # never set: its wire is left as it is
        self.assertEqual(rec["conditioning"]["b"]["delay_ms"], 20)
        with self.assertRaises(Fail) as e:
            self.call("PUT", self.path("l1-0", "conditioning"), {"delay_ms": 1, "end": "c"})
        self.assertEqual(e.exception.code, 400)

    def test_an_old_profile_keeps_its_round_trip(self):
        """User rule: nothing changes silently for existing labs. Before step 6 an impairment profile or the cable popup's
        /link/quality put netem on the one port it named (scope "interface") or on every port of the network ("network").
        Through the verb the same netem is stored for the same port (its agent applies it), so the round trip is what it was."""
        user = {"username": "u", "tenant": 0}
        old = {"delay_ms": 50, "jitter_ms": 0, "loss_pct": 5, "rate_kbit": 0}
        # what the old code ran: set_quality(dev, values) on node 1 port 0 alone (end a of l1-0)
        old_wire = {"a": linkend.netem_args(linkend.check(old))}
        self.v1.condition_port(self.lab, user, 1, 0, old, set())
        cond = self.v1.links.store().all(LAB)["l1-0"]["conditioning"]
        new_wire = {s: linkend.netem_args(c) for s, c in cond.items() if c is not None}
        self.assertEqual(new_wire, old_wire)                                    # same netem, same port: same round trip
        rtt = lambda wire: sum(float(a[i + 1].rstrip("ms")) for a in wire.values() for i, x in enumerate(a) if x == "delay")
        self.assertEqual(rtt(new_wire), 50.0)                                   # one way delayed: +50 ms of round trip, as before
        # scope "network" named both ports of the cable: both directions, as before
        for n in (1, 2):
            self.v1.condition_port(self.lab, user, n, 0, old, set())
        self.assertEqual(sorted(s for s, c in self.v1.links.store().all(LAB)["l1-0"]["conditioning"].items() if c and c["on"]), ["a", "b"])

    def test_old_callers_condition_through_the_verb_and_clear(self):
        seen, user = set(), {"username": "u", "tenant": 0}
        self.assertEqual(self.v1.condition_port(self.lab, user, 1, 0, {"delay_ms": 7}, seen), "l1-0")
        self.assertEqual(self.v1.condition_port(self.lab, user, 1, 0, {"delay_ms": 7}, seen), "l1-0")
        self.assertEqual(len(self.events), 1)                                   # the same port twice in one call: one change
        self.assertIsNone(self.v1.condition_port(self.lab, user, 1, 5, {"delay_ms": 7}))
        rec = self.v1.links.store().all(LAB)["l1-0"]
        self.assertEqual((rec["conditioning"]["a"]["on"], rec["conditioning"]["a"]["delay_ms"]), (True, 7))
        self.v1.condition_port(self.lab, user, 1, 0, {})                       # the old "clear": all zero = off
        self.assertFalse(self.v1.links.store().all(LAB)["l1-0"]["conditioning"]["a"]["on"])

    def test_a_ports_cable_is_changed_on_whichever_machine_and_confirmed_by_its_agent(self):
        """12-25, live: an experiment's cable fault on a device of another machine was refused; it now goes through the
        cable's record, and comes back only once the agents that run the ends say it is applied."""
        user, left = {"username": "u", "tenant": 0}, [3]
        self.core.NO_CABLE = "that port has no cable"
        away = {}
        def answer(lab, u, lid, f=None):
            left[0] -= 1
            rec = self.v1.links.store().all(LAB).get(lid) or self.v1.links.DEFAULT
            return {"id": lid, "pending": left[0] > 0, "stopped": bool(rec["stopped"]), "conditioning": {s: self.v1.links.cond_of(rec, s) or dict(self.v1.links.OFF) for s in "ab"}}
        with patch.object(self.v1, "_link_answer", answer), patch.object(self.v1, "APPLY_EVERY_S", 0.01), \
                patch.object(self.v1, "facts", lambda lab, u: {"unavailable": dict(away)}):
            self.assertEqual(self.v1.port_state(self.lab, user, 2, 0), {"stopped": False, "conditioning": self.v1.links.OFF})
            left[0] = 3
            self.v1.set_port(self.lab, user, 2, 0, conditioning={"on": True, "delay_ms": 600, "loss_pct": 1})
            self.assertEqual(left[0], 0)                                         # asked until no agent had it still to do
            rec = self.v1.links.store().all(LAB)["l1-0"]
            self.assertEqual((rec["conditioning"]["b"]["delay_ms"], rec["conditioning"]["a"], rec["stopped"]), (600, None, False))   # toward that port only
            self.v1.set_port(self.lab, user, 2, 0, stopped=True)
            self.assertTrue(self.v1.links.store().all(LAB)["l1-0"]["stopped"])
            self.assertEqual(self.v1.links.store().all(LAB)["l1-0"]["conditioning"]["b"]["delay_ms"], 600)
            left[0] = 10 ** 6
            with patch.object(self.v1, "APPLY_S", 0.05), self.assertRaises(Fail) as e:
                self.v1.set_port(self.lab, user, 2, 0, stopped=False)
            self.assertEqual(e.exception.code, 504)                              # never taken as done
            # a machine gone silent has "nothing pending": said as not confirmed, its record kept for when it is back
            left[0] = 0
            away["2"] = "pc-2 is offline"
            for change in ({"conditioning": {"on": True, "delay_ms": 9}}, {"stopped": True}):
                with self.assertRaises(Fail) as e:
                    self.v1.set_port(self.lab, user, 2, 0, **change)
                self.assertIn("pc-2 is offline", e.exception.msg)
            self.assertTrue(self.v1.port_stopped(self.lab, 1, 0))                # one record for both ends
            self.v1.set_port(self.lab, user, 1, 0, conditioning={"on": True, "delay_ms": 9})     # the other end's own machine answers
            away.clear()
            self.v1.set_port(self.lab, user, 1, 0, stopped=False)
            self.assertFalse(self.v1.port_stopped(self.lab, 2, 0))
            for ask in (lambda: self.v1.port_state(self.lab, user, 2, 7), lambda: self.v1.set_port(self.lab, user, 2, 7, stopped=True)):
                with self.assertRaises(Fail) as e:
                    ask()
                self.assertEqual((e.exception.code, e.exception.msg), (409, "that port has no cable"))
        self.assertEqual(set(self.refreshed), {0})

    def test_an_unknown_link_is_404(self):
        with self.assertRaises(Fail) as e:
            self.call("POST", self.path("l9-0", "stop"))
        self.assertEqual(e.exception.code, 404)

    def test_a_capture_on_an_end_on_a_member_is_asked_of_its_agent(self):
        self.place = {"3": "sat1"}
        asked = []
        self.core.capture_remote = lambda member, lab_id, node, iface, user, body, link=None: asked.append((member, node, iface, link)) or {"id": "c9"}
        got = self.call("POST", self.path("l3-0", "capture"), {"end": "a", "packets": 10})
        self.assertEqual((asked, got["id"]), ([("sat1", 3, 0, "l3-0")], "c9"))

    def test_a_capture_with_limits_on_an_end_held_by_no_agent_is_refused(self):
        self.place = {}
        with self.assertRaises(Fail) as e:
            self.call("POST", self.path("l1-0", "capture"), {"packets": 100, "seconds": 10, "filter": "icmp"})
        self.assertEqual((e.exception.code, e.exception.msg), (409, "start the device first"))

    def test_the_lab_read_counts_each_end_from_its_agents_report(self):
        f = {}
        cnt = lambda tx, rx: {"0": {"tx": {"bytes": tx, "packets": 1, "drops": 0}, "rx": {"bytes": rx, "packets": 1, "drops": 0}}}
        remote = {"1": {"state": "running", "up_s": 100, "counters": cnt(10, 20)},
                  "4": {"state": "running", "up_s": 30, "links": {"0": "ab"}, "counters": cnt(3, 4)}}
        self.v1.link_facts(f, VIEW, remote)
        self.assertEqual(f["counters"][(1, 0)]["rx"]["bytes"], 20)
        self.assertNotIn((2, 0), f["counters"])                                 # not in any agent's report: it does not run
        self.assertEqual(f["counters"][(4, 0)]["tx"]["bytes"], 3)
        self.assertAlmostEqual(f["counters_since"][(1, 0)], __import__("time").time() - 100, delta=2)
        self.assertEqual(f["link_sigs"], {4: {"0": "ab"}})

    def test_counters_of_a_link_whose_ends_are_not_here(self):
        self.place = {}
        self.v1._link_answer = lambda lab, user, lid: {"id": lid, "counters": {"a": {"tx": {}, "rx": {}}, "b": None}}
        self.assertEqual(self.call("GET", self.path("l1-0", "counters")), {"id": "l1-0", "a": {"tx": {}, "rx": {}}, "b": None})

    def test_a_links_capture_is_this_labs_never_another_labs_with_the_same_link_id(self):
        """Review 1, item 5: labs A and B both have l1-0; B's verbs must never reach A's capture."""
        self.core.capture_list = lambda user=None: [{"id": "a-cap", "link": "l1-0", "lab": "other-lab", "running": True},
                                          {"id": "b-cap", "link": "l1-0", "lab": LAB, "running": False}]
        self.assertEqual(self.call("GET", self.path("l1-0", "capture"))["id"], "b-cap")
        self.core.capture_list = lambda user=None: [{"id": "a-cap", "link": "l1-0", "lab": "other-lab", "running": True}]
        self.assertEqual(self.call("GET", self.path("l1-0", "capture")), {"link": "l1-0"})
        stopped = []
        self.core.capture_stop = lambda cid, delete=False: stopped.append(cid)
        with self.assertRaises(Fail):
            self.call("DELETE", self.path("l1-0", "capture"))
        self.assertEqual(stopped, [])

    def test_every_link_verb_is_in_the_api_description_once(self):
        paths = self.v1.openapi()["paths"]
        p = "/api/twinax/v1/labs/{lab}/links/{link}"
        for verb in ("stop", "start", "disconnect", "connect"):
            self.assertIn("post", paths[f"{p}/{verb}"])
        import re                                         # two that differ in a placeholder's name only are one (Duet V-30)
        same = [re.sub(r"{\w+}", "{}", x) for x in paths]
        self.assertEqual(sorted(x for x in set(same) if same.count(x) > 1), [])
        ids = [o["operationId"] for m in paths.values() for o in m.values()]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("put", paths[p + "/conditioning"])
        self.assertIn("get", paths[p + "/counters"])
        self.assertEqual(sorted(paths[p + "/capture"]), ["delete", "get", "post"])
        self.assertIn("get", paths[p + "/capture/file"])


if __name__ == "__main__":
    unittest.main()

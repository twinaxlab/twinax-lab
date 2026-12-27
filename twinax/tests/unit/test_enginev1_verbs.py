"""The engine API's verbs that features already carry out (spec section 6, "where what twinax already has sits"): a move, the
pin, RAM snapshots and save points are verbs on a node or a lab under /v1, handed to the feature's own handler as the lab
the path names (one implementation; the old routes and screens keep working)."""
import importlib.util, os, re, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
LAB = "9858adcd-4628-4df5-a179-9106e3c27500"


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


class Accepted:
    def __init__(self, data):
        self.data = data


class Ctx:
    def __init__(self, user, cookie, q, body, handler):
        self.user, self.cookie, self.q, self.body, self.handler = user, cookie, q, body, handler


class Verbs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.seen = []
        core = types.ModuleType("core")
        core.DATA, core.LABS, core.Fail, core.Accepted, core.Ctx = self.tmp, "/labs", Fail, Accepted, Ctx
        core.PATTERN_ROUTES, core.EXTRA_ROUTES = [], {}
        core.lab_paths = lambda ids: {LAB: "/x.yaml"} if LAB in ids else {}
        for key in (("POST", "/lab/placement/move"), ("POST", "/lab/placement"), ("GET", "/snap/node"), ("POST", "/snap/node/take"),
                    ("POST", "/snap/node/restore"), ("POST", "/snap/node/delete"), ("GET", "/snap/points"), ("POST", "/snap/points/take"),
                    ("POST", "/snap/points/restore"), ("POST", "/snap/points/delete")):
            core.EXTRA_ROUTES[key] = lambda c, key=key: (self.seen.append((key, c.user["lab"], dict(c.q), dict(c.body))), {"started": "job"})[1]
        enginetypes = types.ModuleType("enginetypes")
        enginetypes.STORE = None
        engine = types.ModuleType("engine")
        engine.get = lambda path: types.SimpleNamespace(version=42, path=path)
        self.mods = {"core": core, "conrecm": types.ModuleType("conrecm"), "enginetypes": enginetypes, "engine": engine}
        self.p = patch.dict(sys.modules, self.mods)
        self.p.start()
        spec = importlib.util.spec_from_file_location("enginev1_verbs_test", os.path.join(HERE, "..", "..", "enginev1.py"))
        self.v1 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.v1)
        self.core = core

    def tearDown(self):
        self.p.stop()

    def call(self, method, path, body=None, role="admin"):
        for m, rx, fn in self.core.PATTERN_ROUTES:
            hit = rx.fullmatch(path) if m == method else None
            if hit:
                c = Ctx({"role": role, "lab": "/other.yaml", "username": "moh", "tenant": 1}, "ck", {}, body or {}, None)
                c.m = hit
                return fn(c)
        raise AssertionError(f"no route for {method} {path}")

    def test_conditioning_set_on_a_port_before_its_cable_is_shown_as_on(self):
        """Codex r2 N-04: the link leaves that netem on the wire, and the lab's facts no longer read it: shown OFF."""
        import json as js
        rows = [{"kind": "netem", "dev": "ntabc2_1", "options": {"delay": {"delay": 0.05, "jitter": 0.002}, "loss-random": {"loss": 0.1},
                                                                  "rate": {"rate": 125000}}},
                {"kind": "fq_codel", "dev": "eth0", "options": {}}]
        run = lambda argv, **k: types.SimpleNamespace(stdout=js.dumps(rows))
        table = self.v1.quality_table(run=run)
        self.assertEqual(table, {"ntabc2_1": {"delay_ms": 50.0, "jitter_ms": 2.0, "loss_pct": 10.0, "rate_kbit": 1000}})
        self.core.twinax_taps = lambda lab, n, i: [f"ntabc{n}_{i}", f"nt{n}_{i}"]
        self.assertEqual(self.v1.wire_quality(LAB, {(2, 1): None, (3, 0): None}, table), {(2, 1): table["ntabc2_1"]})
        self.assertEqual(self.v1.quality_table(run=lambda *a, **k: (_ for _ in ()).throw(OSError())), {})   # no tc: nothing
        src = open(os.path.join(HERE, "..", "..", "enginev1.py")).read()
        self.assertIn('f["quality"] = wire_quality(lab_id, ports, quality_table())', src)

    def test_each_feature_verb_reaches_its_handler_as_the_named_lab(self):
        n = f"/v1/labs/{LAB}/nodes/3"
        cases = [
            ("POST", n + "/move", {"machine": "m2", "kind": "warm"}, ("POST", "/lab/placement/move"), {}, {"node": 3, "member": "m2", "kind": "warm"}, True),
            ("PUT", n + "/machine", {"machine": "auto"}, ("POST", "/lab/placement"), {}, {"node": 3, "member": ""}, True),
            ("PUT", n + "/machine", {"machine": "m2"}, ("POST", "/lab/placement"), {}, {"node": 3, "member": "m2"}, True),
            ("GET", n + "/snapshots", None, ("GET", "/snap/node"), {"node": "3"}, {}, False),
            ("POST", n + "/snapshots", {"name": "before"}, ("POST", "/snap/node/take"), {}, {"node": 3, "name": "before"}, True),
            ("POST", n + "/snapshots/before/restore", None, ("POST", "/snap/node/restore"), {}, {"node": 3, "name": "before"}, True),
            ("DELETE", n + "/snapshots/before", None, ("POST", "/snap/node/delete"), {}, {"node": 3, "name": "before"}, False),
            ("GET", f"/v1/labs/{LAB}/savepoints", None, ("GET", "/snap/points"), {}, {}, False),
            ("POST", f"/v1/labs/{LAB}/savepoints", {"label": "x"}, ("POST", "/snap/points/take"), {}, {"label": "x"}, True),
            ("POST", f"/v1/labs/{LAB}/savepoints/20261127-101500/restore", None, ("POST", "/snap/points/restore"), {}, {"id": "20261127-101500"}, True),
            ("DELETE", f"/v1/labs/{LAB}/savepoints/20261127-101500", None, ("POST", "/snap/points/delete"), {}, {"id": "20261127-101500"}, False),
        ]
        for method, path, body, key, q, sent, accepted in cases:
            self.seen.clear()
            got = self.call(method, path, body)
            self.assertEqual(self.seen, [(key, "/x.yaml", q, sent)], path)
            self.assertEqual(isinstance(got, Accepted), accepted, path)
            if accepted:
                self.assertEqual(got.data, {"version": 42, "started": "job"})

    def test_bad_bodies_and_unknown_labs_are_refused_with_a_sentence(self):
        n = f"/v1/labs/{LAB}/nodes/3"
        for method, path, body in (("POST", n + "/move", {}), ("POST", n + "/move", {"machine": "m2", "kind": "fast"}), ("PUT", n + "/machine", {})):
            with self.assertRaises(Fail) as e:
                self.call(method, path, body)
            self.assertEqual(e.exception.code, 400)
        with self.assertRaises(Fail) as e:
            self.call("GET", "/v1/labs/11111111-4628-4df5-a179-9106e3c27500/savepoints")
        self.assertEqual(e.exception.code, 404)
        with self.assertRaises(Fail) as e:
            self.call("GET", f"/v1/labs/{LAB}/savepoints", role="user")             # a user's request names its open lab
        self.assertEqual(e.exception.code, 403)
        del self.core.EXTRA_ROUTES[("POST", "/lab/placement")]                      # no cluster on this server: said, not a crash
        with self.assertRaises(Fail) as e:
            self.call("PUT", n + "/machine", {"machine": "m2"})
        self.assertEqual(e.exception.code, 503)

    def test_a_held_wait_answers_when_the_lab_is_ready_woken_by_its_events_and_says_when_it_timed_out(self):
        """Engine step 5c: a script starts a lab and makes one request; no polling."""
        import threading, time
        subs = []
        self.mods["engine"].subscribe = lambda path, fn: subs.append(fn)
        self.mods["engine"].unsubscribe = lambda path, fn: subs.remove(fn)
        state = {"ready": False}
        lab_obj = lambda: {"id": LAB, "nodes": [{"id": 1}], "settled": True, "ready": state["ready"]}
        reads = []
        live = types.ModuleType("live"); live.last_result = lambda lab, n: None
        live.delayed, live.start_failed = (lambda lab: set()), (lambda lab, n: "")
        with patch.dict(sys.modules, {"live": live}), patch.object(self.v1, "lab_read", lambda lab, user: (reads.append(1), lab_obj())[1]):
            def later():
                time.sleep(0.2); state["ready"] = True
                for fn in list(subs):
                    fn({"op": {"op": "state", "node": 1, "state": "ready"}})
            threading.Thread(target=later).start()
            t0 = time.monotonic()
            got = self.call("GET", f"/v1/labs/{LAB}/wait")
            self.assertLess(time.monotonic() - t0, 2)                              # the event woke it, not the 10 s look
            self.assertEqual((got["ready"], got["timed_out"], got["until"]), (True, False, "ready"))
            self.assertLessEqual(len(reads), 3)
            self.assertEqual(subs, [])                                             # nothing left subscribed
            state["ready"] = False
            c = Ctx({"role": "admin", "lab": "/x.yaml", "username": "moh", "tenant": 1}, "ck", {"timeout": "0.1"}, {}, None)
            for m, rx, fn in self.core.PATTERN_ROUTES:
                hit = rx.fullmatch(f"/v1/labs/{LAB}/wait") if m == "GET" else None
                if hit:
                    c.m = hit
                    got = fn(c)
            self.assertEqual((got["ready"], got["timed_out"]), (False, True))
        with patch.dict(sys.modules, {"live": live}), self.assertRaises(Fail):
            c = Ctx({"role": "admin", "lab": "/x.yaml"}, "ck", {"until": "later"}, {}, None)
            for m, rx, fn in self.core.PATTERN_ROUTES:
                hit = rx.fullmatch(f"/v1/labs/{LAB}/wait") if m == "GET" else None
                if hit:
                    c.m = hit
                    fn(c)

    def test_a_held_wait_says_what_holds_the_lab_back_and_a_canvas_edit_wakes_nobody(self):
        """Review of 5c, item 7: "not yet" told from "never": the nodes that hold it, with their sentence."""
        import threading, time
        subs = []
        self.mods["engine"].subscribe = lambda path, fn: subs.append(fn)
        self.mods["engine"].unsubscribe = lambda path, fn: subs.remove(fn)
        live = types.ModuleType("live")
        live.last_result = lambda lab, n: {"reason": "not started: needs 2.0 GB; twinax has 1.1 GB free"} if n == 2 else None
        live.delayed, live.start_failed = (lambda lab: set()), (lambda lab, n: "")
        obj = {"id": LAB, "settled": False, "ready": False, "nodes": [
            {"id": 1, "state": {"name": "started", "readiness": "pending"}, "wanted": "running"},
            {"id": 2, "state": {"name": "stopped", "readiness": "unknown"}, "wanted": "running"},
            {"id": 3, "state": {"name": "ready", "readiness": "ready"}, "wanted": "running"}]}
        reads = []
        with patch.dict(sys.modules, {"live": live}), patch.object(self.v1, "lab_read", lambda lab, user: (reads.append(1), obj)[1]):
            def edits():
                time.sleep(0.1)
                for _ in range(20):
                    for fn in list(subs):
                        fn({"op": {"op": "move", "id": 1}})                       # someone drags a node
            threading.Thread(target=edits).start()
            c = Ctx({"role": "admin", "lab": "/x.yaml", "username": "moh", "tenant": 1}, "ck", {"timeout": "0.5"}, {}, None)
            for m, rx, fn in self.core.PATTERN_ROUTES:
                hit = rx.fullmatch(f"/v1/labs/{LAB}/wait") if m == "GET" else None
                if hit:
                    c.m = hit
                    got = fn(c)
        self.assertEqual(len(reads), 2)                                            # the first look and the last: no read per edit
        self.assertEqual(got["waiting_on"], [{"node": 1, "state": "started", "reason": "its console has not said it is ready yet"},
                                             {"node": 2, "state": "stopped", "reason": "not started: needs 2.0 GB; twinax has 1.1 GB free"}])

    def test_this_servers_machine_runs_what_its_agent_says(self):
        """Full review 12-06, C12: the master's tile said it runs every kind (EVE's builder) and listed "eve"; the device
        panel offered it for types its agent cannot run."""
        host = types.SimpleNamespace(id="hp", caps={"agent_port": 8492, "kvm": True, "vpcs": True})
        pool = [{"id": "master", "name": "hp", "state": "healthy", "caps": {}}, {"id": "hp", "name": "hp", "state": "healthy", "caps": host.caps},
                {"id": "m1", "name": "m1", "state": "healthy", "caps": {"iol": True, "swnodes": True}}]
        ctl = types.SimpleNamespace(pool_members=lambda: pool, store=types.SimpleNamespace(all=lambda: [host]))
        got = {m["id"]: m for m in self.v1.machines(ctl)}
        self.assertEqual(set(got), {"master", "m1"})
        self.assertEqual(got["master"]["runtimes"], ["twinax"])
        self.assertEqual({k for k, v in got["master"]["can"].items() if v}, {"qemu", "vpcs"})
        self.assertEqual({k for k, v in got["m1"]["can"].items() if v}, {"iol", "switch"})
        ctl.store = types.SimpleNamespace(all=lambda: [])                 # no agent here: this server runs nothing
        got = {m["id"]: m for m in self.v1.machines(ctl)}
        self.assertEqual((got["master"]["runtimes"], any(got["master"]["can"].values())), ([], False))

    def test_the_description_lists_the_new_verbs(self):
        paths = self.v1.openapi()["paths"]
        for p, m in (("/api/twinax/v1/labs/{lab}/nodes/{id}/move", "post"), ("/api/twinax/v1/labs/{lab}/nodes/{id}/machine", "put"),
                     ("/api/twinax/v1/labs/{lab}/nodes/{id}/snapshots/{name}", "delete"), ("/api/twinax/v1/labs/{lab}/savepoints/{point}/restore", "post")):
            self.assertIn(m, paths.get(p, {}), p)
        self.assertFalse([p for p in paths if re.search(r"[()\\]", p)])            # every pattern became a readable path


if __name__ == "__main__":
    unittest.main()

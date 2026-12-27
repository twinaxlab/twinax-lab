import contextlib, os, sys, threading, time, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.EXTRA_ROUTES = {}
fake_core.Fail = type("Fail", (Exception,), {})
fake_core.need_lab = lambda user: user["lab"]
fake_term = types.ModuleType("term")
fake_term.ws_handshake = fake_term.ws_send = fake_term.ws_recv = lambda *args: None
with patch.dict(sys.modules, {"core": fake_core, "term": fake_term}):
    import live


class Lab:
    def __init__(self, total, lab_id="lab-id"):
        self.events, self.whole = [], []
        self.total = total
        self.finished = threading.Event()
        self.lock = threading.Lock()
        self.tree = types.SimpleNamespace(getroot=lambda: types.SimpleNamespace(get=lambda k: lab_id))

    def flush(self):
        pass

    def emit(self, op, by, prev=None):
        with self.lock:
            self.whole.append(op)
            self.events.append({k: v for k, v in op.items() if k != "now"})     # the engine's word for it, with its time, has tests of its own
            if len(self.events) == self.total + 1:
                self.finished.set()
        return {"op": op}


class Isolated(unittest.TestCase):
    """2026-12-05 (SilentMachine failed now and then): a verb's threads outlived their test. A held start's re-run then did
    `import auto` for real once the test's stand-in was gone; that import fails here (no server folder) and a failed import
    deletes its name from sys.modules, which took the next test's stand-in `auto` with it. Each test now ends only when the
    threads it started have ended (a queue's own idle loop excepted)."""
    def run(self, result=None):
        before = set(threading.enumerate())
        self.addCleanup(self.no_thread_left, before)
        return super().run(result)

    def no_thread_left(self, before):
        idle = set()
        while True:                                             # again until none is new: a thread joined can have started
            new = set(threading.enumerate()) - before - idle    # another (a held start's re-run starts its own work)
            if not new:
                return
            for t in new:
                fn = getattr(getattr(t, "_target", None), "__func__", None)    # by name: a test's `import order` is a second copy
                if fn is not None and (fn.__module__, fn.__qualname__) == ("order", "Starts._loop") or \
                        getattr(getattr(t, "function", None), "__name__", "") == "save_again":      # wanted's look at a full disk: no server folder here
                    idle.add(t)                                 # lives as long as its queue; waits idle, imports nothing
                    continue
                started = getattr(t, "_started", None)          # listed from its start() call on: joinable once it runs
                if started is not None:
                    started.wait(30)
                t.join(30)
                self.assertFalse(t.is_alive(), f"thread {t.name!r} still runs after its test")


class OnAgent:
    """EVE removal, Part 8: this server has no builder of its own any more; a device starts on an agent (the master is
    just a node). The tests of the verbs' order, quotas and claims, written against the old local builder, run their
    device on member "sat1" here: its agent answers whatever the test's own `auto.wrapper` answers, asked at call time.
    It reports its figures as a real member does: without them the ordered start rightly holds every start, and whether a
    test met that queue hung on which thread read the lab first (12-20: two full runs red, 210 runs of the file alone green)."""
    STATE = {"start": "running", "reload": "running", "stop": "stopped", "wipe": "wiped"}

    def __init__(self):
        self.CTL = types.SimpleNamespace(
            request=self.request, fence=lambda *a, **k: {"ok": True}, learn=lambda *a, **k: None, where=lambda lab_id: {},
            desired=types.SimpleNamespace(keepers=lambda *a: []), wipe_everywhere=lambda *a, **k: None,
            placement=types.SimpleNamespace(pins=lambda lab: {}, drop_auto=lambda *a: None),
            store=types.SimpleNamespace(all=lambda: [], get={"sat1": types.SimpleNamespace(
                name="sat1", res={"ram_free_mb": 1 << 20, "cpus": 64}, caps={}, last_seen=None)}.get),
            reports={}, _unusable=lambda m, start: "", sync=types.SimpleNamespace(forget=lambda *a: None),
            has_usable_satellite=lambda: False)

    def member_of(self, lab_id, n):
        return "sat1"

    def request(self, member, lab_id, n, action, spec, cancelled=None):
        ok = sys.modules["auto"].wrapper(action, 1, "/test.yaml", n, lab_id=lab_id, cancelled=cancelled)
        return {"ok": bool(ok), "state": self.STATE[action] if ok else "failed", "reason": ""}


def on_agent():
    return patch.object(live, "_cluster", OnAgent)


class Power(Isolated):
    def run_power(self, action, nodes, wrapper, agent=False):
        lab = Lab(len(nodes))
        fake_auto = types.ModuleType("auto")
        fake_auto.wrapper = wrapper
        with patch.dict(sys.modules, {"auto": fake_auto}), patch.object(live, "remote_running", lambda *a, **k: set()), \
                patch.object(live, "resolve_note"), patch.object(live, "_learn_refusal"), \
                (on_agent() if agent else contextlib.nullcontext()):    # the fake lab has no .unl tree: its note would log an error
            live.power(action, {"start": "running", "stop": "stopped", "wipe": "wiped", "reload": "running"}[action])(
                lab, {"nodes": nodes}, {"tenant": 1, "lab": "/test.yaml", "username": "test"}, None)
            self.assertTrue(lab.finished.wait(5), "not all nodes finished")
        return lab.events

    def test_a_start_during_a_stop_of_the_same_device_waits_for_it_and_is_not_lost(self):
        order, release, running, stopping = [], threading.Event(), {7}, threading.Event()
        def wrapper(action, tenant, lab, node, **k):
            if action == "stop":
                stopping.set()
                release.wait(3)
                running.discard(node)
            else:
                running.add(node)
            order.append((action, node))
            return True
        lab = Lab(1)
        fake_auto = types.ModuleType("auto")
        fake_auto.wrapper = wrapper
        with patch.dict(sys.modules, {"auto": fake_auto}), patch.object(live, "remote_running", lambda *a, **k: set(running)), \
                patch.object(live, "refresh_cluster"), patch.object(live, "resolve_note"), on_agent():
            user = {"tenant": 1, "lab": "/test.yaml", "username": "test"}
            live.power("stop", "stopped")(lab, {"nodes": [7]}, user, None)
            self.assertTrue(stopping.wait(3))                                    # the stop is being carried out
            live.power("start", "running")(lab, {"nodes": [7]}, user, None)        # the device still shows as running on its agent
            release.set()
            end = __import__("time").time() + 5
            while ("start", 7) not in order and __import__("time").time() < end:
                __import__("time").sleep(0.02)
        self.assertEqual(order, [("stop", 7), ("start", 7)])
        self.assertEqual(live._stopping, {})

    def test_a_device_whose_image_went_while_it_stops_is_told_once(self):
        """Review of 12-20, round 2: its start, held behind the stop, is judged again when the stop is done; and a start where it is."""
        release, running, stopping, why = threading.Event(), {7}, threading.Event(), "its image x is missing on this server"
        def wrapper(action, tenant, lab, node, **k):
            stopping.set()
            release.wait(3)
            running.discard(node)
            return True
        lab, fake_auto = Lab(1), types.ModuleType("auto")
        fake_auto.wrapper = wrapper
        told = lambda: [e["reason"] for e in lab.events if e.get("state") == "failed"]
        def wait(n):
            end = __import__("time").time() + 5
            while len(told()) < n and __import__("time").time() < end:
                __import__("time").sleep(0.02)
        with patch.dict(sys.modules, {"auto": fake_auto}), patch.object(live, "remote_running", lambda *a, **k: set(running)), \
                patch.object(live, "without_image", lambda lab, nodes: {n: why for n in nodes if n not in running}), \
                patch.object(live, "refresh_cluster"), patch.object(live, "resolve_note"), on_agent():
            user = {"tenant": 1, "lab": "/test.yaml", "username": "test"}
            live.power("stop", "stopped")(lab, {"nodes": [7]}, user, None)
            self.assertTrue(stopping.wait(3))
            live.power("start", "running")(lab, {"nodes": [7]}, user, None)
            self.assertEqual(told(), [])                                         # it still shows as running: nothing said yet
            release.set()
            wait(1)
            live.power("start", "running")(lab, {"nodes": [7], "here": True}, user, None)
            wait(2)
        self.assertEqual(told(), [f"not started: {why}"] * 2)
        self.assertEqual((live._stopping, live.inflight(lab.tree.getroot().get("id"))), ({}, {}))

    def test_bounded_parallelism_and_failure_isolation(self):
        lock, release, four = threading.Lock(), threading.Event(), threading.Event()
        active = peak = 0

        def wrapper(action, tenant, lab, node, **k):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
                if active == 4:
                    four.set()
            release.wait(2)
            with lock:
                active -= 1
            if node == 3:
                raise RuntimeError("fake wrapper failure")
            return node != 5

        timer = threading.Timer(0.5, release.set)
        timer.start()
        try:
            with self.assertLogs(level="ERROR") as logged:
                events = self.run_power("start", list(range(1, 10)), wrapper, agent=True)
        finally:
            release.set()
            timer.cancel()
        self.assertTrue(any("Power start failed for node 3" in l for l in logged.output), logged.output)   # threads log in any order
        self.assertTrue(four.is_set(), "four nodes did not run concurrently")
        self.assertEqual(peak, 4)
        self.assertEqual(events[0], {"op": "state", "nodes": list(range(1, 10)), "state": "starting", "total": 9})
        final = events[1:]
        self.assertEqual(sorted(e["node"] for e in final), list(range(1, 10)))
        self.assertEqual([e["done"] for e in final], list(range(1, 10)))
        self.assertTrue(all(e["total"] == 9 and e["action"] == "start" for e in final))
        self.assertEqual({e["node"] for e in final if e["state"] == "failed"}, {3, 5})

    def test_a_device_that_started_has_its_boot_loader_watched_and_a_failed_or_stopped_one_not(self):
        """Review of G5 parts 3 and 4, item 2: the loader watch hangs on every start through twinax, not on day-0 files."""
        asked = []
        runner = types.SimpleNamespace(started=lambda lab_id, n: asked.append(("watch", n)))
        with patch.dict(sys.modules, {"cfgrunner": types.SimpleNamespace(RUNNER=runner)}):
            self.run_power("start", [1, 2], lambda action, tenant, lab, node, **k: node == 1, agent=True)
            self.run_power("reload", [3], lambda *a, **k: True, agent=True)
            self.run_power("stop", [1], lambda *a, **k: True, agent=True)
        self.assertEqual(sorted(asked), [("watch", 1), ("watch", 3)])

    def test_a_device_number_past_255_is_said_and_never_started(self):
        """Review of G step 3, item 5: the old refusal (its console port) went with A2; a number a hand-edited file gives
        past 255 reached the agent, whose tap name has room for 255, and failed there without a sentence."""
        called = []
        events = self.run_power("start", [256], lambda *a, **k: called.append(a) or True, agent=True)
        self.assertEqual((called, events[-1]["state"]), ([], "failed"))
        self.assertIn("past the 255 a lab holds", str(events[-1]))

    def test_a_stop_of_a_device_placed_nowhere_is_done_at_once(self):
        """A device placed on no machine runs nowhere (every device runs on an agent: EVE removal, Part 8): its stop says
        "stopped" and no builder is called."""
        calls = []

        def wrapper(action, tenant, lab, node, **k):
            calls.append((node, action))
            return True

        events = self.run_power("stop", [1, 2, 3], wrapper)
        self.assertEqual({e["node"]: e["state"] for e in events[1:]}, {1: "stopped", 2: "stopped", 3: "stopped"})
        self.assertEqual(calls, [])



class InFlight(Isolated):
    def test_marked_while_asked_and_cleared_when_done(self):
        live._flight("L", [3, 4], "start")
        self.assertEqual(live.inflight("L"), {3: "start", 4: "start"})
        live._flight("L", [3])
        self.assertEqual(live.inflight("L"), {4: "start"})
        live._flight("L", [4])
        self.assertEqual((live.inflight("L"), "L" in live._inflight), ({}, False))
        self.assertEqual(live.inflight("other"), {})


if __name__ == "__main__":
    unittest.main()


class Ready(Isolated):
    """Engine step 5c on the master: what the recorder saw becomes one event and one note per boot, never more."""
    def setUp(self):
        live._ready_seen.clear()
        self.said = []
        self.late = []
        self.p = patch.object(live, "ready_seen", lambda lab, node, s, mark, machine=None, late=None: (self.said.append((lab, node, s, mark)), self.late.append(late)) and True)

    def rows(self, **kw):
        base = {"lab": "L", "node": 3, "tag": "master", "boot": 2, "ready": 8.7}
        return {"ok": True, "devices": [{**base, **kw}]}

    def test_a_look_announces_what_this_servers_recorder_says_and_leaves_the_agents_devices_to_their_report(self):
        with self.p:
            live.ready_look(lambda req: self.rows())
            live.ready_look(lambda req: self.rows(ready=None))                      # not yet: nothing said
            live.ready_look(lambda req: self.rows(tag="twinax-agent"))                # an agent's device: its member's report says it
            live.ready_look(lambda req: None)                                       # no recorder: nothing, no error
        self.assertEqual(self.said, [("L", 3, 8.7, ("boot", 2))])

    def test_once_per_boot_and_again_at_the_next(self):
        calls = []
        with patch.object(live.core, "lab_paths", lambda want=None: {}, create=True):      # the lab is not listed: nothing to emit, still marked
            self.assertTrue(live.ready_seen("L", 3, 8.7, ("boot", 2)))
            self.assertFalse(live.ready_seen("L", 3, 8.7, ("boot", 2)))                    # the same boot: not news
            self.assertTrue(live.ready_seen("L", 3, 9.1, ("boot", 3)))                     # a new boot is
            live.ready_forget(set())                                                       # it stopped: its next boot is news again
            self.assertTrue(live.ready_seen("L", 3, 9.1, ("boot", 3)))

    def test_a_late_readiness_makes_the_device_ready_but_is_never_a_measurement(self):
        """Engine step 5c, the wrong VPCS rows: the recorder says the moment is not a time to ready (something was typed
        into the device first, or part of its boot was not seen). The event says ready without a time; no row is added."""
        with self.p:
            live.ready_look(lambda req: self.rows(ready_late="typed"))
        self.assertEqual(self.late, ["typed"])
        import tempfile
        events, rows = [], []
        lab = types.SimpleNamespace(tree=None)
        store = types.SimpleNamespace(add=lambda *a, **k: rows.append((a, k)))
        fake_types = types.ModuleType("devtypes"); fake_types.type_of = lambda s, n: {"id": "vpcs"}; fake_types.builder_for = lambda t, m: "eve"
        fake_et = types.ModuleType("enginetypes"); fake_et.STORE = None
        with patch.object(live.core, "lab_paths", lambda want=None: {"L": "/x.yaml"}, create=True), patch.object(live.core, "LABS", "", create=True), \
                patch.object(live.engine, "get", lambda p: lab), patch.object(live.unl, "view", lambda t: {"nodes": {3: {"image": "vpcs"}}}), \
                patch.object(live, "emit_state", lambda lab, ev, by: events.append(ev)), patch.object(live, "_measures", lambda: store), \
                patch.dict(sys.modules, {"devtypes": fake_types, "enginetypes": fake_et}):
            self.assertTrue(live.ready_seen("L", 3, 12.4, ("boot", 5), late="typed"))
            self.assertEqual(rows, [])
            self.assertEqual(events[-1], {"op": "state", "node": 3, "state": "ready", "ready_late": "typed"})
            self.assertTrue(live.ready_seen("L", 3, 0.3, ("boot", 6)))
            self.assertEqual(rows, [(("vpcs", "vpcs", "master", "eve"), {"ready_s": 0.3, "mark": ("L", 3, "boot", 6)})])
            self.assertEqual(events[-1]["ready_s"], 0.3)


class Order(Isolated):
    """Engine plan 5a, review focus 1: verbs on one device are carried out in the order asked, and the last one asked wins.
    Before: a stop asked 10 ms after a start found nothing to stop yet, the start then finished, and the device ran with
    "stopped" wanted."""
    def go(self, script, wrapper=None):
        self.order, self.running, self.started, self.release = [], set(), threading.Event(), threading.Event()
        given = wrapper
        def wrapper(action, tenant, lab, node, **k):
            if action == "start":
                self.started.set()
                self.release.wait(3)
                self.running.add(node)
            else:
                self.running.discard(node)
            self.order.append((action, node))
            return True
        import tempfile, wanted
        self.lab_id = "9858adcd-4628-4df5-a179-9106e3c27501"
        self.lab = Lab(99, self.lab_id)
        self.w = wanted.Store(tempfile.mkdtemp())                         # the real wanted store: nothing may be left pending
        ev1 = types.ModuleType("enginev1")
        ev1.WANTED = self.w
        fake_auto = types.ModuleType("auto")
        fake_auto.wrapper = given or wrapper
        with patch.dict(sys.modules, {"auto": fake_auto, "enginev1": ev1}), \
                patch.object(live, "remote_running", lambda *a, **k: set(self.running)), \
                patch.object(live, "refresh_cluster"), patch.object(live, "resolve_note"), on_agent():
            script({"tenant": 1, "lab": "/test.yaml", "username": "test"})
            end = __import__("time").time() + 5
            while __import__("time").time() < end and len([e for e in self.lab.events if "node" in e]) < self.want:
                __import__("time").sleep(0.02)
        # review of 5a, item 4: when the last verb has its result, nothing is in flight and nothing is pending (`settled`)
        self.assertEqual(live.inflight(self.lab_id), {})
        self.assertEqual(self.w.pending(self.lab_id), [])
        self.assertEqual(self.w.get(self.lab_id)[7]["run"], 7 in self.running)

    def test_a_device_without_its_image_stays_off_and_the_rest_starts(self):
        """Owner, 12-20: "a missing image is not a blocker it just wont turn the missing images' nodes not everything". It is set
        aside before the plan (it takes no memory of it), with its reason; a look that fails never stops a start."""
        import tempfile
        images, planned = tempfile.mkdtemp(), []
        os.makedirs(os.path.join(images, "qemu", "vios-1"))
        nodes = {7: {"type": "qemu", "image": "vios-1", "name": "R7"}, 8: {"type": "qemu", "image": "vios-9", "name": "R8"},
                 9: {"type": "docker", "image": "a/b:c", "name": "H9"}, 10: {"type": "docker", "image": "gone:1", "name": "H10"},
                 11: {"type": "iol", "image": "i86bi linux.bin", "name": "SW11"}}
        import ctrimage
        looks = patch.object(ctrimage, "absent", lambda images, root: {"gone:1"} & set(images), create=True)
        fake_store = types.ModuleType("store")
        fake_store.lab_images = lambda asked, addons, docker: [
            {"type": d["type"], "image": d["image"], "installed": os.path.isdir(os.path.join(images, "qemu", d["image"]))} for d in asked.values()]
        def admit(lab, asked, tenant, still=None):
            planned.append(list(asked))
            return {}, {}
        self.want = 5
        def script(user):
            self.release.set()
            with looks, patch.object(live, "admit", admit), patch.object(live.unl, "view", lambda tree: {"nodes": nodes}), \
                    patch.object(live.core, "ADDONS", "/unused", create=True), patch.dict(sys.modules, {"store": fake_store}):
                live.power("start", "running")(self.lab, {"nodes": [7, 8, 9, 10, 11]}, user, None)
        self.go(script)
        self.assertEqual(planned, [[7, 9, 11]])                               # 11: a name twinax refuses, its own start says to rename it
        self.assertEqual(self.running, {7, 9, 11})
        self.assertEqual([e["reason"] for e in self.lab.events if e.get("node") == 10], ["not started: its image gone:1 is missing on this server"])
        off = [e for e in self.lab.events if e.get("node") == 8]
        self.assertEqual([(e["state"], e["reason"]) for e in off], [("failed", "not started: its image vios-9 is missing on this server")])
        broken = types.ModuleType("store")
        with patch.object(live.unl, "view", lambda tree: {"nodes": nodes}), patch.object(live, "remote_running", lambda *a, **k: set()), \
                patch.object(live.core, "ADDONS", "/unused", create=True), patch.dict(sys.modules, {"store": broken}):
            self.assertEqual(live.without_image(self.lab, [7, 8]), {})

    def test_a_start_goes_through_the_ordered_queue_on_the_stand_in_member(self):
        """The path the other tests of this class meet only by chance: the lab is readable and the queue's modules load."""
        self.want, seen = 2, []
        nodes = {7: {"type": "qemu", "name": "R7"}, 9: {"type": "docker", "name": "H9"}}
        real = live.ORDER.run
        def queued(items, *a, **k):
            seen.extend((it.node, it.machine) for it in items)
            return real(items, *a, **k)
        def script(user):
            self.release.set()
            live.power("start", "running")(self.lab, {"nodes": [7, 9]}, user, None)
        with patch.object(live, "without_image", lambda *a: {}), patch.object(live, "admit", lambda *a, **k: ({}, {})), \
                patch.object(live.unl, "view", lambda tree: {"nodes": nodes}), patch.object(live.ORDER, "run", queued), \
                patch.object(live, "_order_conf", lambda: {}), patch.object(live, "serial_pairs", lambda lab: set()), \
                patch.object(live, "_measures", lambda: types.SimpleNamespace(get=lambda *a: None, worst=lambda: None)), \
                patch.dict(sys.modules, {"enginetypes": types.SimpleNamespace(STORE=None)}):
            self.go(script)
        self.assertEqual(sorted(seen), [(7, "sat1"), (9, "sat1")])
        self.assertEqual(self.running, {7, 9})

    def test_a_start_still_being_placed_cannot_overwrite_the_stop_asked_after_it(self):
        """Review item 6: the stop's wanted record landed first, the start's (written after its placement) overwrote it."""
        self.want = 2
        placing = threading.Event()
        said = []
        def admit(lab, nodes, tenant, still=None):
            placing.set()
            self.release.wait(3)
            said.append(still(7))                                    # the real test the start hands to a second plan (12-07):
            return {}, {}                                            # after the stop asked meanwhile, this start is not the last verb
        def script(user):
            with patch.object(live, "admit", admit):
                t = threading.Thread(target=live.power("start", "running"), args=(self.lab, {"nodes": [7]}, user, None))
                t.start()
                self.assertTrue(placing.wait(3))
                live.power("stop", "stopped")(self.lab, {"nodes": [7]}, user, None)
                self.release.set()
                t.join(3)
        self.go(script)
        self.assertEqual(self.running, set())
        self.assertFalse(self.w.get(self.lab_id)[7]["run"])
        self.assertEqual(said, [False])

    def test_a_stop_asked_while_the_start_runs_waits_for_it_and_wins(self):
        self.want = 2
        def script(user):
            live.power("start", "running")(self.lab, {"nodes": [7]}, user, None)
            self.assertTrue(self.started.wait(3))
            live.power("stop", "stopped")(self.lab, {"nodes": [7]}, user, None)
            self.release.set()
        self.go(script)
        self.assertEqual(self.order, [("start", 7), ("stop", 7)])
        self.assertEqual(self.running, set())                                # stopped, as last asked
        self.assertEqual([e["state"] for e in self.lab.events if "node" in e], ["running", "stopped"])

    def test_a_stop_asked_during_the_starts_confirmation_ends_it_at_once(self):
        """fixes14 (container gate, 2026-11-29 09:21): the start's confirmation saw nothing for 2 x 4 s, made EVE's start
        again, and the stop asked 0.6 s into the start waited 10.4 s for its turn. The engine hands the start a way to know
        a later verb was asked: the confirmation ends and the stop runs at once."""
        self.want, times = 2, {}
        def wrapper(action, tenant, lab, node, cancelled=None, **k):
            if action == "start":                                          # EVE's start returned; its device is not seen
                self.started.set()
                end = time.time() + 4
                while time.time() < end and not (cancelled and cancelled()):
                    time.sleep(0.01)
                self.order.append((action, node))
                return False
            times["stop"] = time.monotonic()
            self.running.discard(node)
            self.order.append((action, node))
            return True
        def script(user):
            live.power("start", "running")(self.lab, {"nodes": [7]}, user, None)
            self.assertTrue(self.started.wait(3))
            times["asked"] = time.monotonic()
            live.power("stop", "stopped")(self.lab, {"nodes": [7]}, user, None)
        self.go(script, wrapper)
        self.assertEqual(self.order, [("start", 7), ("stop", 7)])
        self.assertLess(times["stop"] - times["asked"], 0.5, "the stop waited for the start's confirmation")
        ends = [e for e in self.lab.events if "node" in e]
        self.assertEqual([e["state"] for e in ends], ["stopped", "stopped"])    # never "failed": the stop replaced it
        self.assertEqual([e.get("superseded") for e in ends], [True, None])

    def test_of_three_verbs_asked_together_the_last_counts_and_each_has_its_result_event(self):
        self.want = 3
        def script(user):
            live.power("start", "running")(self.lab, {"nodes": [7]}, user, None)
            self.assertTrue(self.started.wait(3))
            live.power("stop", "stopped")(self.lab, {"nodes": [7]}, user, None)
            live.power("start", "running")(self.lab, {"nodes": [7]}, user, None)
            self.release.set()
        self.go(script)
        self.assertNotIn(("stop", 7), self.order)                              # its turn came after the start asked later
        self.assertEqual(self.running, {7})
        ends = [e for e in self.lab.events if "node" in e]
        self.assertEqual(len(ends), 3)                                         # one result per verb: no counter left waiting
        self.assertEqual([e.get("superseded") for e in ends].count(True), 1)
        self.assertTrue(all(e["state"] == "running" for e in ends))            # what the device is, never a stop that did not happen


class SilentMachine(Isolated):
    """Review focus 2: a start for a device whose machine does not answer stays asked (pending) and is carried out when
    the machine is back; the opposite verb cancels it. Before: the wish was marked done and nothing ever started it."""
    def test_the_start_stays_pending_and_a_stop_replaces_it(self):
        done, want = [], []
        ctl = types.SimpleNamespace(has_usable_satellite=lambda: False, fence=lambda *a, **k: {"ok": True},
                                    request=lambda mid, lab, n, action, spec=None, **k: {"ok": False, "state": "unavailable", "reason": "sat1 is unreachable"},
                                    placement=types.SimpleNamespace(pins=lambda lab: {}, drop_auto=lambda *a: None), sync=types.SimpleNamespace(forget=lambda *a: None))
        cl = types.SimpleNamespace(CTL=ctl, member_of=lambda lab, n: "sat1")
        user = {"tenant": 1, "lab": "/test.yaml", "username": "test"}
        with patch.dict(sys.modules, {"auto": types.ModuleType("auto")}), patch.object(live, "_cluster", lambda: cl), \
                patch.object(live, "remote_running", lambda *a, **k: set()), patch.object(live, "refresh_cluster"), \
                patch.object(live, "resolve_note"), patch.object(live, "_learn_refusal"), patch.object(live, "announce_placement"), \
                patch.object(live, "_want", lambda lab, n, run, verb, by, tenant=None: (want.append((verb, n)), len(want))[1]), \
                patch.object(live, "_want_done", lambda lab, n, intent: done.append(intent)), \
                patch.object(live, "waits_for_machine", lambda lab, n: None):
            for verb, state in (("start", "running"), ("stop", "stopped")):
                lab = Lab(1)
                with self.assertLogs(level="WARNING"):
                    live.power(verb, state)(lab, {"nodes": [4]}, user, None)
                    self.assertTrue(lab.finished.wait(5))
                self.assertEqual(lab.events[-1]["state"], "unavailable")
                if verb == "start":
                    self.assertEqual(done, [])                                  # still asked: carried out when sat1 answers again
        self.assertEqual(want, [("start", 4), ("stop", 4)])
        self.assertEqual(done, [2])                                             # the stop is the one that is done (applied when it is back)


class WipeOfAPlacedDevice(Isolated):
    """Audit 12-08, M7 and M99: a wipe of a device placed on a machine reached that machine only, so an older disk kept by
    the machine it ran on before booted again after a move back; and it was called done before any machine said so."""
    def wipe(self, left, keepers=("sat0", "sat1"), placed_ok=True):
        asked = []
        desired = types.SimpleNamespace(keepers=lambda lab, n: list(keepers))
        members = [types.SimpleNamespace(id=m) for m in ("host", "sat0", "sat1", "sat2")]
        ctl = types.SimpleNamespace(has_usable_satellite=lambda: False, fence=lambda *a, **k: {"ok": True}, desired=desired,
                                    store=types.SimpleNamespace(all=lambda: members),
                                    request=lambda mid, lab, n, action, spec=None, **k: (asked.append((action, mid)),
                                        {"ok": placed_ok, "state": "stopped" if placed_ok else "unavailable", "reason": "" if placed_ok else "sat1 is away"})[1],
                                    wipe_everywhere=lambda lab, n, only=None: (asked.append(("everywhere", sorted(only))), left)[1],
                                    placement=types.SimpleNamespace(pins=lambda lab: {"4": "sat1"}, drop_auto=lambda *a: None),
                                    sync=types.SimpleNamespace(forget=lambda *a: asked.append(("forget",))))
        cl = types.SimpleNamespace(CTL=ctl, member_of=lambda lab, n: "sat1")
        user = {"tenant": 1, "lab": "/test.yaml", "username": "test"}
        with patch.dict(sys.modules, {"auto": types.ModuleType("auto")}), patch.object(live, "_cluster", lambda: cl), \
                patch.object(live, "remote_running", lambda *a, **k: set()), patch.object(live, "refresh_cluster"), \
                patch.object(live, "resolve_note"), patch.object(live, "_learn_refusal"), patch.object(live, "announce_placement"), \
                patch.object(live, "_want", lambda lab, n, run, verb, by, tenant=None: 1),patch.object(live, "_want_done", lambda *a: None), \
                patch.object(live, "waits_for_machine", lambda lab, n: None):
            lab = Lab(1)
            live.power("wipe", "wiped")(lab, {"nodes": [4]}, user, None)
            self.assertTrue(lab.finished.wait(5))
        return asked, lab.events[-1]

    def test_every_machine_that_keeps_a_disk_of_it_is_asked_and_waited_for(self):
        asked, ev = self.wipe(None)
        self.assertEqual([a for a in asked if a[0] != "forget"], [("wipe", "sat1"), ("everywhere", ["sat0", "sat1"])])
        self.assertNotEqual(ev["state"], "failed")

    def test_with_no_other_machine_on_record_every_machine_is_asked(self):
        """Second pass 12-08, P-1: a disk left on a machine before keeper records existed was never asked about."""
        asked, ev = self.wipe(None, keepers=("sat1",))
        self.assertIn(("everywhere", ["host", "sat0", "sat1", "sat2"]), asked)

    def test_the_others_are_asked_also_when_the_placed_machine_did_not_answer(self):
        """Second pass 12-08, P-1: the machine it is placed on was away, and the machine that kept an older disk was not
        asked at all; that disk booted again later."""
        asked, ev = self.wipe(None, placed_ok=False)
        self.assertIn(("everywhere", ["sat0"]), asked)

    def test_a_machine_that_does_not_confirm_makes_the_wipe_a_failure(self):
        asked, ev = self.wipe("sat0 did not confirm the wipe in 15 s: the device's disk there may still be there")
        self.assertEqual((ev["state"], "sat0 did not confirm" in ev["reason"]), ("failed", True))


class SeenWithoutAVerb(Isolated):
    """Review focus 3 and 4: a device that crashed is wanted as it was seen, at the moment it is seen. Before: only the next read of its lab did that, so a reboot before it replayed a crashed device."""
    def setUp(self):
        import tempfile, wanted
        self.w = wanted.Store(tempfile.mkdtemp())
        self.ev = types.ModuleType("enginev1")
        self.ev.WANTED = self.w
        self.lab = "9858adcd-4628-4df5-a179-9106e3c27500"

    def test_a_crash_on_a_member_makes_it_wanted_stopped_and_a_verb_in_flight_keeps_its_say(self):
        self.w.done(self.lab, 4, self.w.set(self.lab, 4, True, "start", "moh", tenant=1))
        fake_lab = Lab(9)
        with patch.dict(sys.modules, {"enginev1": self.ev}), patch.object(live.core, "lab_paths", lambda ids: {self.lab: "/t.yaml"}, create=True), \
                patch.object(live.core, "LABS", "/labs", create=True), patch.object(live.engine, "get", lambda p: fake_lab), \
                patch.object(live, "emit_state"):
            live.remote_gone(self.lab, 4, "the device stopped on its own")
            self.assertFalse(self.w.get(self.lab)[4]["run"])
            self.w.set(self.lab, 6, True, "start", "moh", tenant=1)              # a verb in flight keeps its say
            live.remote_gone(self.lab, 6, "the device stopped on its own")
            self.assertTrue(self.w.get(self.lab)[6]["run"])


class WaitedFor(Isolated):
    """verb_and_wait: callers that must go on only when it is done (a snapshot put back, the Trash) use the engine's verb."""
    def test_it_returns_each_nodes_result_and_a_snapshot_start_is_never_placed(self):
        calls = []
        def fake_run(lab, op, user, cookie, _done=None):
            calls.append(op)
            for n in op["nodes"]:
                _done(n, n != 3, "running" if n != 3 else "failed")
        with patch.dict(live.RUNTIME, {"start": fake_run}):
            got = live.verb_and_wait(Lab(1), "start", [2, 3], {"tenant": 1, "lab": "/t.yaml", "username": "x"}, here=True, timeout=2)
        self.assertEqual(got, {2: (True, "running"), 3: (False, "failed")})
        self.assertEqual(calls, [{"op": "start", "nodes": [2, 3], "here": True}])
        self.assertEqual(live.verb_and_wait(Lab(1), "start", [], {}), {})


class Freeze(Isolated):
    """The freeze verb is asked of the device's member (every device runs on an agent): an event either way, with the
    sentence when it could not be done."""
    def test_on_a_member_and_when_it_does_not_run(self):
        lab, user, asked = Lab(9), {"tenant": 1, "username": "moh"}, []
        ctl = types.SimpleNamespace(set_frozen=lambda mid, l, n, on: asked.append((mid, n, on)) or n == 4)
        cl = types.SimpleNamespace(CTL=ctl, member_of=lambda l, n: "sat1" if n in (4, 5) else None)
        with patch.object(live, "_cluster", lambda: cl):
            self.assertEqual(live.freeze_node(lab, 4, True, user), "")
            self.assertEqual(live.freeze_node(lab, 5, True, user), "it does not run")       # its member says no
            self.assertEqual(live.freeze_node(lab, 3, True, user), "it does not run")       # placed nowhere: never asked
        self.assertEqual(asked, [("sat1", 4, True), ("sat1", 5, True)])
        self.assertEqual([(e["node"], e["frozen"], e.get("reason")) for e in lab.events],
                         [(4, True, None), (5, False, "it does not run"), (3, False, "it does not run")])

    def test_a_device_on_this_server_is_asked_of_its_own_agent(self):
        """Codex r2 N-07: placed on "the master" (member_of None) answered "it does not run" while it ran under this
        server's own agent."""
        lab, user, asked = Lab(9), {"tenant": 1, "username": "moh"}, []
        own = [None]
        ctl = types.SimpleNamespace(set_frozen=lambda mid, l, n, on: asked.append((mid, n, on)) or True, _own_agent_id=lambda: own[0])
        cl = types.SimpleNamespace(CTL=ctl, member_of=lambda l, n: None)
        with patch.object(live, "_cluster", lambda: cl):
            self.assertEqual(live.freeze_node(lab, 2, True, user), "it does not run")       # no agent of ours here
            own[0] = "own-agent"
            self.assertEqual(live.freeze_node(lab, 2, True, user), "")
            self.assertEqual(live.freeze_node(lab, 2, False, user), "")
        self.assertEqual(asked, [("own-agent", 2, True), ("own-agent", 2, False)])


class WaitsForItsMachine(Isolated):
    """Review item 5: a start of a device pinned to (or still held by) a silent member is a start that waits, also when
    another member could take devices (admit then skipped it as "failed" and nothing ever started it)."""
    def run_start(self, waits):
        done, lab = [], Lab(1)
        ctl = types.SimpleNamespace(has_usable_satellite=lambda: True, waits_for=lambda l, n: waits,
                                    plan_start=lambda *a, **k: ({}, {4: "pinned to member-mac, which is unreachable: unpin it or move it"}))
        cl = types.SimpleNamespace(CTL=ctl, member_of=lambda l, n: "sat1")
        view = {"nodes": {4: {"type": "qemu", "name": "S", "image": "x"}}}
        fake_autoplace = types.ModuleType("autoplace")
        fake_autoplace.neighbours = lambda v: {}
        with patch.dict(sys.modules, {"auto": types.ModuleType("auto"), "autoplace": fake_autoplace}), patch.object(live, "_cluster", lambda: cl), \
                patch.object(live.unl, "view", lambda tree: view), \
                patch.object(live, "remote_running", lambda *a, **k: set()), patch.object(live, "refresh_cluster"), \
                patch.object(live, "_want", lambda *a, **k: 1), patch.object(live, "_want_done", lambda lab, n, i: done.append(n)), \
                patch.object(live, "waits_for_machine", lambda lab, n: None), patch.object(live, "announce_placement"):
            with self.assertLogs(level="WARNING"):
                live.power("start", "running")(lab, {"nodes": [4]}, {"tenant": 1, "lab": "/t.yaml", "username": "x"}, None)
        return lab.events[-1], done

    def test_it_waits_pending_and_a_skip_for_another_reason_is_still_a_failure(self):
        ev, done = self.run_start("sat1")
        self.assertEqual((ev["state"], done), ("unavailable", []))
        ev, done = self.run_start(None)
        self.assertEqual((ev["state"], done), ("failed", [4]))

    def test_a_machine_that_answers_again_retries_every_waiting_start(self):
        got = []
        sup = types.SimpleNamespace(carry_out_waiting=lambda on: got.append(on) or {})
        cl = types.SimpleNamespace(member_of=lambda l, n: "other")
        with patch.object(live, "_cluster", lambda: cl), patch.object(live, "_supervisor", lambda: sup):
            live.machine_back("sat1")
        self.assertTrue(got[0]("lab", 4))                            # waits on sat1 although it is placed elsewhere (a fence)


class StopDuringAMemberStart(Isolated):
    """Review 1 item 7 and review 2 items 1 to 3: a stop asked while a device starts on a member ends that start's wait at
    once (before, it waited for the whole start: up to 120 s, more while an image copied), through the start's own
    `cancelled` (a later verb was asked), never by touching the member's list behind the start."""
    def test_a_later_verb_ends_the_start_on_the_member_and_the_stop_then_runs(self):
        in_request, asked = threading.Event(), []
        def request(mid, lab, n, action, spec=None, cancelled=None, **k):
            asked.append(action)
            if action == "start":
                in_request.set()
                end = __import__("time").time() + 3
                while not cancelled() and __import__("time").time() < end:      # what cluster._await does with it
                    __import__("time").sleep(0.01)
                return {"ok": False, "state": "starting", "reason": "a later verb took its place"} if cancelled() else {"ok": True, "state": "running", "reason": ""}
            return {"ok": True, "state": "stopped", "reason": ""}
        ctl = types.SimpleNamespace(has_usable_satellite=lambda: False, fence=lambda *a, **k: {"ok": True}, request=request,
                                    unwant=lambda *a, **k: asked.append("unwant"),
                                    placement=types.SimpleNamespace(pins=lambda lab: {}, drop_auto=lambda *a: None), sync=types.SimpleNamespace(forget=lambda *a: None))
        cl = types.SimpleNamespace(CTL=ctl, member_of=lambda lab, n: "sat1")
        user, lab, t0 = {"tenant": 1, "lab": "/t.yaml", "username": "x"}, Lab(3), __import__("time").time()     # 2 "asked" + 2 results
        with patch.dict(sys.modules, {"auto": types.ModuleType("auto")}), patch.object(live, "_cluster", lambda: cl), \
                patch.object(live, "remote_running", lambda *a, **k: set()), \
                patch.object(live, "refresh_cluster"), patch.object(live, "resolve_note"), \
                patch.object(live, "_learn_refusal"), patch.object(live, "announce_placement"), patch.object(live, "_remote_spec"):
            live.power("start", "running")(lab, {"nodes": [6]}, user, None)
            self.assertTrue(in_request.wait(3))
            live.power("stop", "stopped")(lab, {"nodes": [6]}, user, None)
            self.assertTrue(lab.finished.wait(5))
        self.assertLess(__import__("time").time() - t0, 2.5)
        self.assertEqual(asked, ["start", "stop"])                                # nothing unwanted behind the start's back
        ends = [e for e in lab.events if "node" in e]
        self.assertEqual([e["state"] for e in ends], ["stopped", "stopped"])
        self.assertTrue(ends[0].get("superseded"))


class MarksOnAFailure(Isolated):
    """Review 2, item 5: a verb that raised after its marks were set (placement, a flush on a full disk) left them for ever."""
    def test_a_placement_that_raises_leaves_no_mark(self):
        import tempfile, wanted
        w, lab_id = wanted.Store(tempfile.mkdtemp()), "9858adcd-4628-4df5-a179-9106e3c27502"
        ev1 = types.ModuleType("enginev1")
        ev1.WANTED = w
        def admit(*a, **k):
            raise RuntimeError("placement broke")
        with patch.dict(sys.modules, {"enginev1": ev1, "auto": types.ModuleType("auto")}), patch.object(live, "admit", admit), \
                patch.object(live, "remote_running", lambda *a, **k: set()):
            with self.assertRaises(RuntimeError):
                live.power("start", "running")(Lab(1, lab_id), {"nodes": [4, 5]}, {"tenant": 1, "lab": "/t.yaml", "username": "x"}, None)
        self.assertEqual(live.inflight(lab_id), {})
        self.assertEqual(w.pending(lab_id), [])



class Review3(Isolated):
    def test_a_failing_stop_always_lets_a_held_start_go(self):
        """Item 6: a stop that raised after a later Start was asked kept its event in `_stopping`; every later Start of the
        device then waited 120 s."""
        lab_id = "9858adcd-4628-4df5-a179-9106e3c27503"
        lab = Lab(1, lab_id)
        def flush():
            live._ask(lab_id, 8)                                                # a Start asked meanwhile
            raise RuntimeError("the lab file is unreadable")                   # (an OSError no longer stops a Stop: below)
        lab.flush = flush
        with patch.dict(sys.modules, {"auto": types.ModuleType("auto")}), patch.object(live, "remote_running", lambda *a, **k: {8}):
            with self.assertRaises(RuntimeError):
                live.power("stop", "stopped")(lab, {"nodes": [8]}, {"tenant": 1, "lab": "/t.yaml", "username": "x"}, None)
        self.assertNotIn((lab_id, 8), live._stopping)

    def test_a_lab_that_cannot_be_saved_still_lets_stop_go_but_not_start(self):
        """Audit fixes round 2, item 4 (12-04): with the disk full and one unsaved edit, Stop and Wipe (what frees the disk)
        answered 500; they go on, logged. A Start still refuses (EVE reads the file to start)."""
        lab_id = "9858adcd-4628-4df5-a179-9106e3c27504"
        lab = Lab(1, lab_id)
        def flush():
            raise OSError(28, "No space left on device")
        lab.flush = flush
        with patch.dict(sys.modules, {"auto": types.ModuleType("auto")}), patch.object(live, "remote_running", lambda *a, **k: {8}):
            with self.assertLogs("engine", "ERROR"):
                try:
                    live.power("stop", "stopped")(lab, {"nodes": [8]}, {"tenant": 1, "lab": "/t.yaml", "username": "x"}, None)
                except OSError as e:
                    self.fail(f"a Stop was refused for an unsaved lab: {e}")
                except Exception:
                    pass                                                        # what the stop does next is not this test's
            with self.assertRaises(OSError):
                live.power("start", "started")(lab, {"nodes": [8]}, {"tenant": 1, "lab": "/t.yaml", "username": "x"}, None)

    def test_a_stop_whose_look_at_what_runs_fails_still_lets_the_held_start_go(self):
        """2026-12-05 (found by the flaky SilentMachine): a stop whose turn came after a later Start reads what runs to
        say what the device is; when that read raised, the stop never finished. Its `_stopping` mark stayed, the Start
        held behind it waited STOP_HOLD_S (120 s), and the stop's in-flight mark was never cleared."""
        lab_id, order, look_fails = "9858adcd-4628-4df5-a179-9106e3c27505", [], threading.Event()
        lab, user = Lab(99, lab_id), {"tenant": 1, "lab": "/t.yaml", "username": "x"}
        def running(*a, **k):
            if look_fails.is_set():
                look_fails.clear()                                              # once: the stop's own look
                raise OSError(5, "the agents' reports could not be read")
            return {8}
        fake_auto = types.ModuleType("auto")
        fake_auto.wrapper = lambda action, *a, **k: order.append(action) or True
        with patch.dict(sys.modules, {"auto": fake_auto}), patch.object(live, "remote_running", running), patch.object(live, "_cluster", OnAgent), \
                patch.object(live, "quota_refusal", lambda *a: (None, [])), patch.object(live, "admit", lambda *a, **k: ({}, {})), \
                patch.object(live, "_order_conf", lambda: {"enabled": False}), patch.object(live, "_want", lambda *a, **k: None), \
                patch.object(live, "_want_done", lambda *a: None), patch.object(live, "resolve_note"), patch.object(live, "refresh_cluster"):
            with self.assertLogs(level="ERROR") as said:
                with live._turn(lab_id, 8):                                      # the stop waits its turn until the Start is asked
                    live.power("stop", "stopped")(lab, {"nodes": [8]}, user, None)
                    stopped = live._stopping[(lab_id, 8)]
                    live.power("start", "running")(lab, {"nodes": [8]}, user, None)    # held behind the stop
                    look_fails.set()
                self.assertTrue(stopped.wait(5), "the stop never finished: the held Start waits 120 s")
            self.assertIn("what runs could not be read", "\n".join(said.output))
            end = time.time() + 5
            while not [e for e in lab.events if e.get("node") == 8 and e.get("action") == "start"] and time.time() < end:
                time.sleep(0.02)
        ends = [(e["action"], e["state"], e.get("superseded")) for e in lab.events if e.get("node") == 8]
        self.assertEqual(ends, [("stop", "stopped", True), ("start", "running", None)], "\n".join(said.output))
        self.assertEqual(order, [])                                             # it never stopped: the Start finds it running
        self.assertNotIn((lab_id, 8), live._stopping)
        self.assertEqual(live.inflight(lab_id), {})

    def held_start(self, wrapper, running):
        """The patches of a Stop and a Start of node 8 carried out for real, through the stand-in wrapper."""
        fake_auto = types.ModuleType("auto")
        fake_auto.wrapper = wrapper
        return [patch.dict(sys.modules, {"auto": fake_auto}), patch.object(live, "remote_running", lambda *a, **k: set(running)),
                patch.object(live, "_cluster", OnAgent),
                patch.object(live, "quota_refusal", lambda *a: (None, [])), patch.object(live, "admit", lambda *a, **k: ({}, {})),
                patch.object(live, "_order_conf", lambda: {"enabled": False}), patch.object(live, "_want", lambda *a, **k: None),
                patch.object(live, "_want_done", lambda *a: None), patch.object(live, "resolve_note"), patch.object(live, "refresh_cluster")]

    def test_a_refused_start_behind_a_stop_never_runs_and_the_stop_still_goes(self):
        """2026-12-05 (flaky-test-power report, item 5): a Start refused (the lab file could not be saved) while a Stop of
        the same device was in flight still ran its held part once the Stop ended: it started the device after the user was
        told no, and as the last verb asked it made the Stop pass over the device. Now the refused Start never runs."""
        lab_id, order, full, running = "9858adcd-4628-4df5-a179-9106e3c27506", [], threading.Event(), {8}
        lab, user = Lab(99, lab_id), {"tenant": 1, "lab": "/t.yaml", "username": "x"}
        def flush():
            if full.is_set():
                raise OSError(28, "No space left on device")
        lab.flush = flush
        def wrapper(action, tenant, lab, node, **k):
            order.append(action)
            (running.discard if action == "stop" else running.add)(node)
            return True
        before = set(threading.enumerate())
        with contextlib.ExitStack() as stack:
            for p in self.held_start(wrapper, running):
                stack.enter_context(p)
            with live._turn(lab_id, 8):                                          # the stop waits its turn until the Start is refused
                live.power("stop", "stopped")(lab, {"nodes": [8]}, user, None)
                stopped = live._stopping[(lab_id, 8)]
                full.set()
                with self.assertRaises(OSError):
                    live.power("start", "running")(lab, {"nodes": [8]}, user, None)    # held behind the stop, then refused
                full.clear()                                                    # room again: a held part run now would start it
            self.assertTrue(stopped.wait(5), "the stop never finished")
            self.no_thread_left(before)                                         # both verbs' threads have ended, a held re-run too
        self.assertEqual(order, ["stop"])
        ends = [(e["action"], e["state"], e.get("superseded")) for e in lab.events if e.get("node") == 8]
        self.assertEqual(ends, [("stop", "stopped", None)])
        self.assertEqual(running, set())
        self.assertNotIn((lab_id, 8), live._stopping)
        self.assertEqual(live.inflight(lab_id), {})

    def test_a_stop_that_looks_while_a_start_is_being_refused_still_stops(self):
        """2026-12-05, the lead on the held-start fix: the Start took its place in the device's order before its flush could
        refuse it. A Stop whose turn came in between saw "a later verb" and passed over the device; the place given back
        afterwards came too late. The Start is held inside its refusing flush while the Stop takes its turn: the Stop must
        find itself the last verb asked and stop the device."""
        lab_id, order, running = "9858adcd-4628-4df5-a179-9106e3c27508", [], {8}
        lab, user = Lab(99, lab_id), {"tenant": 1, "lab": "/t.yaml", "username": "x"}
        refusing, in_flush, go_on = threading.Event(), threading.Event(), threading.Event()
        def flush():
            if refusing.is_set():
                in_flush.set()
                go_on.wait(5)                                                   # held here until the Stop has had its turn
                raise OSError(28, "No space left on device")
        lab.flush = flush
        def wrapper(action, tenant, lab, node, **k):
            order.append(action)
            (running.discard if action == "stop" else running.add)(node)
            return True
        refused, before = [], set(threading.enumerate())
        def start():
            try:
                live.power("start", "running")(lab, {"nodes": [8]}, user, None)
            except OSError as e:
                refused.append(e)
        with contextlib.ExitStack() as stack:
            for p in self.held_start(wrapper, running):
                stack.enter_context(p)
            turn = live._turn(lab_id, 8)
            turn.acquire()                                                      # the stop waits its turn
            try:
                live.power("stop", "stopped")(lab, {"nodes": [8]}, user, None)
                stopped = live._stopping[(lab_id, 8)]
                refusing.set()
                asker = threading.Thread(target=start)
                asker.start()
                self.assertTrue(in_flush.wait(5), "the start never reached its flush")
            finally:
                turn.release()                                                  # the stop's turn: while the Start is being refused
            self.assertTrue(stopped.wait(5), "the stop never finished")
            go_on.set()
            asker.join(5)
            self.no_thread_left(before)
        self.assertEqual(len(refused), 1, "the Start was not refused")
        self.assertEqual(order, ["stop"])
        ends = [(e["action"], e["state"], e.get("superseded")) for e in lab.events if e.get("node") == 8]
        self.assertEqual(ends, [("stop", "stopped", None)])
        self.assertEqual(running, set())
        self.assertEqual(live.inflight(lab_id), {})

    def test_an_accepted_start_behind_a_stop_runs_once_after_it(self):
        """The other half: a Start answered "accepted" while a Stop of the device is in flight runs once, after the Stop."""
        lab_id, order, running = "9858adcd-4628-4df5-a179-9106e3c27507", [], {8}
        lab, user, stopping, release = Lab(99, lab_id), {"tenant": 1, "lab": "/t.yaml", "username": "x"}, threading.Event(), threading.Event()
        def wrapper(action, tenant, lab, node, **k):
            if action == "stop":
                stopping.set()
                release.wait(5)
            order.append(action)
            (running.discard if action == "stop" else running.add)(node)
            return True
        before = set(threading.enumerate())
        with contextlib.ExitStack() as stack:
            for p in self.held_start(wrapper, running):
                stack.enter_context(p)
            live.power("stop", "stopped")(lab, {"nodes": [8]}, user, None)
            self.assertTrue(stopping.wait(5))                                    # the stop is being carried out
            live.power("start", "running")(lab, {"nodes": [8]}, user, None)        # held behind it, answered "accepted"
            self.assertIn((lab_id, 8), live._stopping)
            release.set()
            self.no_thread_left(before)                                         # the stop, the held start's re-run and its work
        self.assertEqual(order, ["stop", "start"])
        ends = [(e["action"], e["state"]) for e in lab.events if e.get("node") == 8]
        self.assertEqual(ends[0], ("stop", "stopped"))
        self.assertEqual(ends[-1], ("start", "running"))
        self.assertEqual(running, {8})
        self.assertNotIn((lab_id, 8), live._stopping)
        self.assertEqual(live.inflight(lab_id), {})


class OrderedStart(Isolated):
    """Engine step 5c: a start goes through the ordered start (one queue per machine); the verbs of 5a still rule it."""
    def go(self, script, free=100000):
        import order, tempfile, wanted
        self.calls, self.running, self.release = [], set(), threading.Event()
        def wrapper(action, tenant, lab, node, **k):
            self.calls.append((action, node))
            if action == "start":
                if node == 1:
                    self.release.wait(3)
                self.running.add(node)
            else:
                self.running.discard(node)
            return True
        self.lab_id = "9858adcd-4628-4df5-a179-9106e3c27502"
        self.lab = Lab(99, self.lab_id)
        self.w = wanted.Store(tempfile.mkdtemp())
        ev1 = types.ModuleType("enginev1"); ev1.WANTED = self.w
        fake_auto = types.ModuleType("auto"); fake_auto.wrapper = wrapper
        import time as _t
        def usage(m):                                                       # what runs boots for ever: never ready, one CPU busy
            return {(self.lab_id, n): {"cpu_s": _t.monotonic(), "nominal_mb": 1024, "mem_mb": 0, "ready": False, "pattern": True,
                                       "worst_s": 600.0, "units": 1} for n in self.running}
        S = order.Starts(lambda m: {"cpus": 2, "free_mb": free, "reserve_mb": 500, "worst_s": 600.0}, usage, tick=0.05)   # one slot, never calm
        self.S = S
        def items(lab, lab_id, nodes, launch, wanted_, refuse, **k):
            return [order.Item(lab_id, n, "master", lambda n=n: launch(n), lambda n=n: wanted_(n), lambda why, n=n: refuse(n, why),
                               need_mb=1024, key=(50, 0, 0, n)) for n in nodes]
        with patch.dict(sys.modules, {"auto": fake_auto, "enginev1": ev1}), patch.object(live, "ORDER", S), patch.object(live, "order_items", items), \
                patch.object(live, "serial_pairs", lambda lab: []), patch.object(live, "_order_conf", lambda: {}), \
                patch.object(live, "remote_running", lambda *a, **k: set(self.running)), \
                patch.object(live, "refresh_cluster") as self.refresh, patch.object(live, "resolve_note"), on_agent():
            script({"tenant": 1, "lab": "/test.yaml", "username": "test"})
            end = __import__("time").time() + 5
            while __import__("time").time() < end and (live.inflight(self.lab_id) or len([e for e in self.lab.events if "node" in e]) < self.want):
                __import__("time").sleep(0.02)
        self.assertEqual(live.inflight(self.lab_id), {})
        self.assertEqual(self.w.pending(self.lab_id), [])

    def test_devices_start_one_slot_at_a_time_and_a_stop_meanwhile_stops_the_started_and_the_waiting(self):
        self.want = 6
        def script(user):
            live.power("start", "running")(self.lab, {"nodes": [1, 2, 3]}, user, None)
            for _ in range(100):                                                   # 1 boots; 2 and 3 wait their turn
                if ("start", 1) in self.calls:
                    break
                __import__("time").sleep(0.01)
            __import__("time").sleep(0.1)
            self.assertEqual(self.calls, [("start", 1)])
            self.assertEqual(live.inflight(self.lab_id), {1: "start", 2: "start", 3: "start"})   # waiting its turn is in flight: not settled
            self.assertEqual([p["node"] for p in self.w.pending(self.lab_id)], [1, 2, 3])
            live.power("stop", "stopped")(self.lab, {"nodes": [1, 2, 3]}, user, None)
            __import__("time").sleep(0.1)
            self.release.set()
        self.go(script)
        self.assertNotIn(("start", 2), self.calls)                                 # the waiting ones never start
        self.assertNotIn(("start", 3), self.calls)
        self.assertEqual(self.running, set())                                      # and the one that had started is stopped
        self.assertTrue(all(not self.w.get(self.lab_id)[n]["run"] for n in (1, 2, 3)))

    def test_each_device_up_is_wired_at_once_not_when_the_whole_queue_has_gone(self):
        """Review of 5c, item 1: cables and the tunnels between machines waited for the last device of the queue."""
        self.want = 6
        def script(user):
            self.release.set()
            live.power("start", "running")(self.lab, {"nodes": [1, 2, 3]}, user, None)
            mine = lambda: [c for c in self.refresh.call_args_list if c.args and c.args[0] is self.lab]     # this lab's (not an older test's thread)
            end = __import__("time").time() + 3
            while not mine() and __import__("time").time() < end:
                __import__("time").sleep(0.01)
            self.assertTrue(mine())                                                # device 1 is up: its wiring pass ran
            self.assertEqual(self.calls, [("start", 1)])                           # while 2 and 3 still wait their turn
            live.power("stop", "stopped")(self.lab, {"nodes": [1, 2, 3]}, user, None)
        self.go(script)

    def test_a_device_that_does_not_fit_is_said_so_and_the_rest_starts(self):
        self.want = 2
        def script(user):
            self.release.set()
            live.power("start", "running")(self.lab, {"nodes": [1, 2]}, user, None)
        self.go(script, free=2000)                                                 # 2000 - 500 kept: one 1 GB device fits
        failed = [e for e in self.lab.events if e.get("node") == 2]
        self.assertEqual(failed[-1]["state"], "failed")
        self.assertIn("not started: needs 1.0 GB", failed[-1]["reason"])
        self.assertEqual(self.running, {1})
        self.assertTrue(self.w.get(self.lab_id)[2]["run"])                         # wanted stays as asked, for the user to place


class OrderInputs(Isolated):
    def test_pressure_now_comes_from_two_readings_of_the_kernels_running_total(self):
        live._psi_last.clear()
        self.assertIsNone(live._psi_now("m", 100.0, 5_000_000))                    # the first reading says nothing about now
        self.assertEqual(live._psi_now("m", 102.0, 6_000_000), 50.0)               # 1 s of stall in 2 s
        self.assertEqual(live._psi_now("m", 102.001, 6_000_000), 50.0)             # 1 ms later: the last value, not a calm 0 (item 5)
        self.assertEqual(live._psi_now("m", 103.0, 6_000_000), 0.0)
        self.assertIsNone(live._psi_now("m", 200.0, 7_000_000))                    # the one before is too old
        self.assertIsNone(live._psi_now("m", 201.0, None))

    def test_the_agents_caps_are_imported_without_the_path_growing(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
        n = len(sys.path)
        for _ in range(5):
            live._agent_caps()
        self.assertEqual(len(sys.path), n)

    def test_a_priority_written_as_text_is_a_number_or_none(self):
        self.assertEqual((live._int_or_none("40"), live._int_or_none(30.0), live._int_or_none("high"), live._int_or_none(None)), (40, 30, None, None))

    def test_a_stop_marks_only_the_devices_that_ran_with_the_machine_they_ran_on(self):
        """Review 2 of 5c, finding 2: the restart exemption is for a device whose own RAM the stop frees, there only."""
        told = []
        fake = types.SimpleNamespace(gone=lambda lab, node: None, poke=lambda: None, stopped_on=lambda lab, node, m: told.append((node, m)))
        lab = Lab(3)
        fake_auto = types.ModuleType("auto"); fake_auto.wrapper = lambda *a, **k: True
        with patch.dict(sys.modules, {"auto": fake_auto}), patch.object(live, "ORDER", fake), \
                patch.object(live, "remote_running", lambda *a, **k: {1, 2}), \
                patch.object(live, "queue_machine", lambda lab_id, n: "master" if n == 1 else "member-mac"), \
                patch.object(live, "refresh_cluster"), patch.object(live, "resolve_note"):
            live.power("stop", "stopped")(lab, {"nodes": [1, 2, 3]}, {"tenant": 1, "lab": "/t.yaml", "username": "x"}, None)
            self.assertEqual(sorted(told), [(1, "master"), (2, "member-mac")])      # 3 never ran: no exemption
            lab.finished.wait(5)

    def test_a_device_that_ends_frees_its_slot_even_when_its_lab_is_no_longer_found(self):
        """Review of 5c, item 2(c)."""
        told = []
        fake = types.SimpleNamespace(gone=lambda lab, node: told.append((lab, node)))
        with patch.object(live, "ORDER", fake), patch.object(live.core, "lab_paths", lambda want=None: {}, create=True):
            live.remote_gone("L", 5, "x")
        self.assertEqual(told, [("L", 5)])

    def test_the_kernels_running_total_is_read_from_its_pressure_file(self):
        import tempfile
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
        import caps
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "cpu"), "w") as f:
            f.write("some avg10=1.50 avg60=0.80 avg300=0.20 total=123456789\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
        self.assertEqual((caps.pressure_total("cpu", d), caps.pressure("cpu", d)), (123456789, 1.5))
        self.assertIsNone(caps.pressure_total("memory", d))

    def test_serial_pairs_are_read_from_the_lab_file_whatever_the_type(self):
        import xml.etree.ElementTree as ET
        tree = ET.ElementTree(ET.fromstring(
            '<lab><topology><nodes><node id="1" type="iol"><interface id="16" type="serial" remote_id="2" remote_if="16"/>'
            '<interface id="0" type="ethernet" network_id="1"/></node><node id="2" type="iol"><interface id="16" type="serial" remote_id="1" remote_if="16"/>'
            '</node><node id="3" type="qemu"/></nodes></topology></lab>'))
        self.assertEqual(live.serial_pairs(types.SimpleNamespace(tree=tree)), [(1, 2)])


class OomEnd(Isolated):
    """host-reserve: a device the kernel ended for memory is told to the lab as that (which wall), never as "stopped on its
    own" (every device runs on a member's agent: EVE removal, Part 8)."""
    LAB = "9858adcd-4628-4df5-a179-9106e3c27500"

    def emitted(self, payload):
        ev = types.ModuleType("enginev1")
        ev.SINCE = types.SimpleNamespace(update=lambda *a, **k: (1.0, None))
        lab = Lab(1, self.LAB)
        with patch.dict(sys.modules, {"enginev1": ev}):
            live.emit_state(lab, payload, "moh")
        return lab.whole[0]

    def test_the_state_reason_is_the_walls_sentence(self):
        got = self.emitted({"op": "state", "node": 3, "state": "stopped", "action": "crashed", "oom": "wall",
                            "reason": "the device was ended by the memory wall for labs: ..."})
        self.assertEqual(got["now"]["reason"], "the device was ended by the memory wall for labs: ...")
        got = self.emitted({"op": "state", "node": 3, "state": "stopped", "action": "crashed", "reason": "x"})
        self.assertEqual(got["now"]["reason"], "stopped on its own")          # an ordinary crash: as before
        import iolicence
        said = iolicence.plain("the device stopped on its own: box = <16 char license>;", "box")
        got = self.emitted({"op": "state", "node": 3, "state": "stopped", "action": "crashed", "reason": said})
        self.assertEqual(got["now"]["reason"], said)                          # no IOL key: what to do (recheck 5, F1)

    def crash(self, fn):
        events = []
        with patch.object(live.core, "lab_paths", lambda ids: {self.LAB: "/t.yaml"}, create=True), patch.object(live.core, "LABS", "/labs", create=True), \
                patch.object(live.engine, "get", lambda p: Lab(1, self.LAB)), patch.object(live, "_seen"), \
                patch.object(live, "emit_state", lambda lab, ev, by: events.append(ev)):
            fn()
        return events[-1]

    def test_a_device_on_a_member_ended_at_the_wall(self):
        ev = self.crash(lambda: live.remote_gone(self.LAB, 4, "the device was ended by the memory wall for labs", oom="wall"))
        self.assertEqual((ev["oom"], ev["reason"]), ("wall", "the device was ended by the memory wall for labs"))


class WallFacts(Isolated):
    """The ordered start reads each machine's wall from what it reports: a member's heartbeat (live), else its caps."""
    def test_a_members_wall_comes_from_its_heartbeat_else_its_caps(self):
        res = {"ram_free_mb": 9000, "wall": {"ok": True, "max_mb": 27000, "used_mb": 1000}}
        m = types.SimpleNamespace(name="sat", res=res, caps={"ram_mb": 32768, "reserve_mb": 3276, "wall": {"ok": False}}, last_seen=1.0)
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(store=types.SimpleNamespace(get=lambda mid: m), _unusable=lambda *a: False))
        store = types.SimpleNamespace(worst=lambda: None)
        with patch.object(live, "_cluster", lambda: cl), patch.object(live, "_measures", lambda: store):
            f = live.machine_facts("sat1")
            self.assertEqual((f["wall"]["ok"], f["reserve_mb"]), (True, 3276))
            del res["wall"]
            self.assertIsNone(live.machine_facts("sat1")["wall"])                # never the caps' word, up to 10 min old (review 1)


class QuotaOnEveryStart(Isolated):
    """Gap G1: an admin's per-user RAM/CPU quota was asked only by EVE's own start API; a start through twinax's verb (twinax's
    builder, a member, the supervisor's replays, a group, the schedule, the reset) never asked it. The engine's start asks
    it now: refused before anything is marked, with the same sentence, as a 403, an event and a journal line."""
    def start(self, allowed, nodes=(3, 4), up=()):
        lab, asked, wrapped = Lab(len(nodes)), [], []
        pol = types.ModuleType("policy")
        pol.start_allowed = lambda username, tenant, labfile, want: asked.append((username, tenant, labfile, sorted(want))) or allowed
        fake_auto = types.ModuleType("auto")
        fake_auto.wrapper = lambda *a, **k: wrapped.append(a) or True
        with patch.dict(sys.modules, {"policy": pol, "auto": fake_auto}), \
                patch.object(live, "remote_running", lambda *a, **k: set(up)), \
                patch.object(live, "resolve_note"), patch.object(live, "admit", lambda lab, nodes, t, **k: ({}, {})), \
                patch.object(live, "_want", lambda *a, **k: None), \
                patch.object(live, "refresh_cluster"), patch.object(live, "_cluster", OnAgent), \
                patch.object(live, "_order_conf", lambda: {"enabled": False}), patch.object(live.time, "sleep", lambda s: None):
            try:
                live.power("start", "running")(lab, {"nodes": list(nodes)}, {"tenant": 1, "lab": "/q.yaml", "username": "moh"}, None)
                raised = None
            except Exception as e:
                raised = e
            if raised is None:
                lab.finished.wait(5)
        return raised, asked, wrapped, lab.events

    def test_a_start_over_the_quota_is_refused_with_the_same_sentence_and_nothing_starts(self):
        why = "RAM quota: 1024 MB in use, this needs 2048 MB more, the limit is 2048 MB"
        raised, asked, wrapped, events = self.start((False, why), up={4})
        self.assertIsInstance(raised, live.Fail)
        self.assertEqual(raised.args, (403, why))
        self.assertEqual(asked, [("moh", 1, "/q.yaml", [3])])                 # what runs already adds nothing
        self.assertEqual(wrapped, [])
        self.assertEqual((events[-1]["state"], events[-1]["reason"]), ("failed", f"not started: {why}"))
        self.assertEqual(live.last_result("lab-id", 3)["reason"], f"not started: {why}")
        # fixes3 review, item 3: the running node 4 is never named failed (the app took it for stopped), and each refused
        # node gets its own event, so the reason reaches the engine state like every other "not started"
        failed = [e for e in events if e.get("state") == "failed"]
        self.assertEqual([e.get("node") for e in failed], [3])
        self.assertTrue(all("nodes" not in e for e in failed))

    def test_a_start_that_fits_goes_on(self):
        raised, asked, wrapped, events = self.start((True, ""))
        self.assertIsNone(raised)
        self.assertEqual(sorted(a[3] for a in wrapped), [3, 4])


def real_policy(labs, limit, running=None):
    """policy.py itself over a fake core: the lab files `labs`, this user's devices running now `running`, a RAM rule."""
    import importlib.util, tempfile
    fake = types.ModuleType("core")
    fake.DATA, fake.EXTRA_ROUTES, fake.Fail = tempfile.mkdtemp(), {}, live.Fail
    fake.lab_nodes = lambda lab: labs.get(lab, {})
    fake.lab_paths = lambda want=None: {"lab-id": "/q.yaml"}
    fake.running_pairs = lambda tenant: {(l, n) for n, l in (running or {}).items()}
    with patch.dict(sys.modules, {"core": fake}):
        spec = importlib.util.spec_from_file_location("policy_power_test", os.path.join(os.path.dirname(__file__), "..", "..", "policy.py"))
        pol = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pol)
    pol.rule = lambda u: {"role": "admin", "ram_mb": limit} if u == "moh" else None
    return pol


class QuotaJudgesOnce(Isolated):
    """fixes3 review, items 4 and 8: the quota judged the schedule and the replays by a name that is no user ("schedule",
    "twinax": never judged); a start still under way was not counted (two single starts a second apart both passed); a
    replay was all-or-nothing per lab; a move's or a reset's start re-judged what had just run."""
    def setUp(self):
        for d in (getattr(live, "_claims", {}), getattr(live, "_holds", {})):
            d.clear()
            self.addCleanup(d.clear)

    def power(self, pol, nodes, user, wrapper=None, finished=True, **kw):
        lab, wrapped = Lab(len(nodes)), []
        fake_auto = types.ModuleType("auto")
        fake_auto.wrapper = wrapper or (lambda *a, **k: wrapped.append(a) or True)
        mods = {"policy": pol, "auto": fake_auto, "live": live}
        with patch.dict(sys.modules, mods), patch.object(live, "remote_running", lambda *a, **k: set()), \
                patch.object(live, "resolve_note"), patch.object(live, "admit", lambda lab, nodes, t, **k: ({}, {})), \
                patch.object(live, "_want", lambda *a, **k: None), \
                patch.object(live, "refresh_cluster"), patch.object(live, "_cluster", OnAgent), \
                patch.object(live, "_order_conf", lambda: {"enabled": False}), patch.object(live.time, "sleep", lambda s: None), \
                patch.object(live, "pod_owner", lambda pod: "moh"), patch.object(live.core, "sql", lambda q: [], create=True):
            try:
                live.power("start", "running")(lab, {"nodes": list(nodes)}, {"tenant": 1, "lab": "/q.yaml", **user}, None, **kw)
                raised = None
            except Exception as e:
                raised = e
            if raised is None and finished:
                lab.finished.wait(5)
        return raised, wrapped, lab.events

    def test_the_refusal_names_the_devices(self):
        """Duet C:13: "this needs 1024 MB more" did not say which device; it names them (a nameless node keeps "this")."""
        labs = {"/q.yaml": {"3": {"ram": "1024", "type": "qemu", "name": "R1"}, "4": {"ram": "1024", "type": "qemu", "name": "R2"}}}
        pol = real_policy(labs, 256)
        self.assertEqual(pol.quota_for({"ram_mb": 256}, 1, "/q.yaml", [3]),
                         (False, "RAM quota: 0 MB in use, R1 needs 1024 MB more, the limit is 256 MB"))
        self.assertEqual(pol.quota_for({"ram_mb": 256}, 1, "/q.yaml", [3, 4]),
                         (False, "RAM quota: 0 MB in use, R1, R2 need 2048 MB more, the limit is 256 MB"))
        self.assertEqual(pol.start_split("moh", 1, "/q.yaml", [3]), {3: "RAM quota: 0 MB in use, R1 needs 1024 MB more, the limit is 256 MB"})

    def test_a_device_without_its_image_takes_no_room_of_the_quota(self):
        """Review of 12-20: one device without its image, 8 GB, and the whole Start all was refused for the quota. Asked by a person, by
        the schedule, and by a reset."""
        labs = {"/q.yaml": {"3": {"ram": "1024", "type": "qemu"}, "4": {"ram": "8192", "type": "qemu"}, "5": {"ram": "1024", "type": "qemu"}}}
        pol, why = real_policy(labs, 2048), "its image x is missing on this server"
        with patch.object(live, "without_image", lambda lab, nodes: {n: why for n in nodes if n == 4}):
            for user in ({"username": "moh"}, {"username": "moh", "service": True}):
                live._claims.clear()
                raised, wrapped, events = self.power(pol, [4, 3, 5], user)
                self.assertIsNone(raised)
                self.assertEqual(sorted(a[3] for a in wrapped), [3, 5])
                self.assertEqual([e["reason"] for e in events if e.get("state") == "failed"], [f"not started: {why}"])
                self.assertNotIn(("lab-id", 4), live.claimed(1))
            live._claims.clear()
            with patch.dict(sys.modules, {"policy": pol}), patch.object(live, "remote_running", lambda *a, **k: set()):
                said, token = live.judge_and_hold(Lab(3), [3, 4, 5], {"tenant": 1, "lab": "/q.yaml", "username": "moh"})
            self.assertEqual((said, live._holds[token]["keys"]), ("", {("lab-id", 3), ("lab-id", 5)}))

    def test_a_device_without_its_image_does_not_wait_for_a_silent_machine(self):
        """Review of 12-20: it read "the machine it runs on does not answer" and was tried again when that machine came back."""
        class Away(OnAgent):
            def __init__(self):
                super().__init__()
                self.CTL.waits_for = lambda lab_id, n: "sat1 does not answer"
        lab = Lab(1)
        with patch.object(live, "without_image", lambda lab, nodes: {n: "its image x is missing on this server" for n in nodes}), \
                patch.object(live, "remote_running", lambda *a, **k: set()), patch.object(live, "admit", lambda *a, **k: ({}, {})), \
                patch.object(live, "_cluster", Away), patch.object(live, "refresh_cluster"):
            live.power("start", "running")(lab, {"nodes": [3]}, {"tenant": 1, "lab": "/q.yaml", "username": "moh"}, None)
        self.assertEqual([(e["state"], e["reason"]) for e in lab.events if "node" in e], [("failed", "not started: its image x is missing on this server")])

    def test_a_start_still_under_way_counts_as_used(self):
        labs = {"/q.yaml": {"3": {"ram": "1024", "type": "qemu"}, "4": {"ram": "1024", "type": "qemu"}}}
        pol, release, began = real_policy(labs, 1536), threading.Event(), threading.Event()

        def slow(*a, **k):                                  # the first start is being made (EVE's wrapper still at it)
            began.set()
            release.wait(5)
            return True
        first = threading.Thread(target=self.power, args=(pol, [3], {"username": "moh"}, slow))
        first.start()
        self.assertTrue(began.wait(5))
        try:
            raised, wrapped, _ = self.power(pol, [4], {"username": "moh"})
            self.assertIsInstance(raised, live.Fail)
            self.assertEqual(raised.args, (403, "RAM quota: 1024 MB in use, this needs 1024 MB more, the limit is 1536 MB"))
            self.assertEqual(wrapped, [])
        finally:
            release.set()
            first.join(5)
        self.assertEqual(live.claimed(1), {("lab-id", 3)})                 # it runs: kept a moment (reports can lag)
        live._unclaim("lab-id", 3, live._claims[("lab-id", 3)][1])
        self.assertIsNone(self.power(pol, [4], {"username": "moh"})[0])   # once it is counted as running instead: room again

    def test_a_start_no_machine_takes_is_refused_and_gives_its_claim_back_at_once(self):
        """Merge review of part 7, item c: a refusal at the start's turn sits inside the quota's claim (judged, then
        claimed, then refused): it must end through finish(), so the claim goes at once and no builder is called."""
        labs = {"/q.yaml": {"3": {"ram": "1024", "type": "qemu"}}}
        pol = real_policy(labs, 1536)
        with patch.object(OnAgent, "member_of", lambda self, lab_id, n: None), patch.object(live, "master_runtime", lambda *a: None), \
                patch.object(live, "agent_kept", lambda *a, **k: None), \
                patch.object(live, "no_builder", lambda lab, n, cl: "dns1 is a DNS server: only twinax's builder runs it"):
            raised, wrapped, events = self.power(pol, [3], {"username": "moh"})
        self.assertIsNone(raised)
        self.assertEqual(wrapped, [])
        last = [e for e in events if e.get("node") == 3][-1]
        self.assertEqual((last.get("state"), last.get("reason")), ("failed", "dns1 is a DNS server: only twinax's builder runs it"))
        self.assertEqual(live.claimed(1), set())                           # refused: not counted against the quota a moment more

    def test_a_stopped_device_gives_its_room_back_at_once(self):
        """fixes5 review, item 2: CLAIM_AFTER_S kept a finished start's claim 15 s even after the device was stopped or
        crashed: the user's next start was refused with nothing running."""
        labs = {"/q.yaml": {"3": {"ram": "1024", "type": "qemu"}, "4": {"ram": "1024", "type": "qemu"}}}
        pol = real_policy(labs, 1536)
        self.assertIsNone(self.power(pol, [3], {"username": "moh"})[0])
        Power().run_power("stop", [3], lambda *a, **k: True)                           # stopped through twinax
        self.assertIsNone(self.power(pol, [4], {"username": "moh"})[0])                 # room again at once

    def test_a_device_that_crashed_on_its_member_gives_its_room_back_at_once(self):
        """Part 8: only the removed local crash path dropped a dead device's claim; a crash on an agent (now every crash)
        kept the user's next start refused for CLAIM_AFTER_S."""
        labs = {"/q.yaml": {"3": {"ram": "1024", "type": "qemu"}, "4": {"ram": "1024", "type": "qemu"}}}
        pol = real_policy(labs, 1536)
        self.assertIsNone(self.power(pol, [4], {"username": "moh"})[0])
        with patch.object(live.core, "lab_paths", lambda ids: {}, create=True), patch.object(live, "_order_gone", lambda *a: None):
            live.remote_gone("lab-id", 4, "the device stopped on its own")             # crashed
        raised, wrapped, _ = self.power(pol, [3], {"username": "moh"})
        self.assertIsNone(raised)
        self.assertEqual([a[3] for a in wrapped], [3])

    def test_a_start_asked_during_a_stop_keeps_its_claim(self):
        """fixes5 review 2, item 2: the stop's end dropped the node's claim whatever its number; a start asked while the
        stop was being carried out (held, run again after it with its own number, never claimed again) then counted for
        nothing, and a start of another node passed over the quota."""
        labs = {"/q.yaml": {"7": {"ram": "1024", "type": "qemu"}, "8": {"ram": "1024", "type": "qemu"}}}
        pol = real_policy(labs, 1536)
        release, stopping, running = threading.Event(), threading.Event(), {7}

        def wrapper(action, tenant, lab, node, **k):
            if action == "stop":
                stopping.set()
                release.wait(3)
                running.discard(node)
            else:
                release.wait(3)                         # the held start is still being made when another start comes
                running.add(node)
            return True
        lab, fake_auto = Lab(1), types.ModuleType("auto")
        fake_auto.wrapper = wrapper
        user = {"tenant": 1, "lab": "/q.yaml", "username": "moh"}
        with patch.dict(sys.modules, {"auto": fake_auto, "policy": pol, "live": live}), \
                patch.object(live, "remote_running", lambda *a, **k: set(running)), \
                patch.object(live, "refresh_cluster"), patch.object(live, "resolve_note"), \
                patch.object(live, "_cluster", OnAgent), patch.object(live, "_order_conf", lambda: {"enabled": False}), \
                patch.object(live, "admit", lambda lab, nodes, t, **k: ({}, {})), patch.object(live, "_want", lambda *a, **k: None):
            live.power("stop", "stopped")(lab, {"nodes": [7]}, user, None)
            self.assertTrue(stopping.wait(3))
            live.power("start", "running")(lab, {"nodes": [7]}, user, None)      # held behind the stop
            running.discard(7)                                                    # (shown stopped from here on)
            release.set()
            end = live.time.time() + 3
            while not any(e.get("state") == "stopped" for e in lab.events) and live.time.time() < end:
                live.time.sleep(0.02)
            live.time.sleep(0.05)
            self.assertIn(("lab-id", 7), live.claimed(1))                         # the start after the stop still counts
            with self.assertRaises(live.Fail):
                live.power("start", "running")(Lab(1), {"nodes": [8]}, user, None)
            end = live.time.time() + 3
            while 7 not in running and live.time.time() < end:
                live.time.sleep(0.02)

    def test_a_resets_or_moves_room_is_kept_from_its_stop_to_its_start(self):
        """fixes5 review, item 6: the reset's start (judged before its stop) and a move's start are not judged again; the
        room their stop freed could be taken meanwhile by another start, and the user ended over the quota."""
        labs = {"/q.yaml": {"3": {"ram": "1024", "type": "qemu"}, "4": {"ram": "1024", "type": "qemu"}}}
        pol = real_policy(labs, 1536)
        with patch.dict(sys.modules, {"policy": pol, "live": live}), patch.object(live, "remote_running", lambda *a, **k: set()):
            why, token = live.judge_and_hold(Lab(1), [3], {"tenant": 1, "lab": "/q.yaml", "username": "moh"})
        self.assertEqual(why, "")
        Power().run_power("stop", [3], lambda *a, **k: True)                           # the reset's stop: the hold stays
        raised, wrapped, _ = self.power(pol, [4], {"username": "moh"})
        self.assertIsInstance(raised, live.Fail)                                          # its room is the reset's
        live.release_room(token)
        self.assertIsNone(self.power(pol, [4], {"username": "moh"})[0])
        import placement
        held, freed, up = [], [], {12}
        fake = types.SimpleNamespace(hold_room=lambda lab, nodes, t: held.append((lab, nodes, t)) or "tok", release_room=freed.append,
                                     RUNTIME={"start": lambda *a, **k: up.add(12), "stop": lambda *a, **k: up.clear()},
                                     remote_running=lambda lab, wanted_only=False: set(up), last_result=lambda *a: None)
        ops = placement.LabOps(None, fake, types.SimpleNamespace(reports={}), object(), "lab-1", {"tenant": 1}, "c", sleep=lambda s: None)
        ops.STOP_WAIT_S = ops.START_WAIT_S = 0.05
        ops.stop(12)
        self.assertEqual((held, freed), ([("lab-1", [12], 1)], []))
        ops.start(12)
        self.assertEqual(freed, ["tok"])

    def test_a_moves_room_never_outlives_the_move(self):
        """fixes5 review 2, item 1: the room a move's stop held was given back only by its start; a stop that failed (the
        move ends there) or a move that ended before its start kept it for 15 min."""
        import placement
        held, freed, up = [], [], {12}
        fake = types.SimpleNamespace(hold_room=lambda lab, nodes, t: held.append(nodes) or f"tok{len(held)}", release_room=freed.append,
                                     RUNTIME={"start": lambda *a, **k: None, "stop": lambda *a, **k: None},
                                     remote_running=lambda lab, wanted_only=False: set(up),
                                     last_result=lambda *a: None, refresh_cluster=lambda *a: None, announce_placement=lambda *a: None)
        ops = placement.LabOps(None, fake, types.SimpleNamespace(reports={}), object(), "lab-1", {"tenant": 1, "username": "moh"}, "c",
                               sleep=lambda s: None)
        ops._node, ops.STOP_WAIT_S = 12, 0.05
        self.assertEqual(ops.stop(12)[0], False)                    # it did not go down (yet: the rollback may still start it)
        self.assertEqual(freed, [])                                 # review 3, item 3: held until the move ends, not at once
        ops.finish()
        self.assertEqual(freed, ["tok1"])
        up.clear()
        self.assertEqual(ops.stop(12)[0], True)                     # (up -> held, then down)
        ops.finish()                                                # the move ended with no start
        self.assertEqual(freed, ["tok1"])                           # nothing held: it was down when asked
        up.add(12)
        fake.RUNTIME["stop"] = lambda *a, **k: up.clear()
        self.assertEqual(ops.stop(12)[0], True)
        ops.finish()
        self.assertEqual(freed, ["tok1", "tok2"])

    def test_a_stop_that_answered_late_is_seen_down(self):
        import placement
        up = {12}
        fake = types.SimpleNamespace(remote_running=lambda lab, wanted_only=False: set(up), last_result=lambda *a: None)
        ops = placement.LabOps(None, fake, types.SimpleNamespace(reports={}), object(), "lab-1", {"tenant": 1}, "c",
                               sleep=lambda s: up.clear())
        self.assertTrue(ops.stopped_after(12, wait_s=5))            # down a second after its wait ran out
        fake.last_result = lambda *a: {"action": "stop", "ok": True, "at": 9e12}
        up.add(12)
        self.assertTrue(ops.stopped_after(12, wait_s=5))            # its own answer says done: down, whatever the report says yet

        def ops_with(remote, wanted, sleep=lambda s: None):
            return placement.LabOps(None, types.SimpleNamespace(
                last_result=lambda *a: {"action": "stop", "ok": False, "at": 9e12},
                remote_running=lambda lab, wanted_only=False: set(wanted if wanted_only else remote)),
                types.SimpleNamespace(reports={}), object(), "lab-1", {"tenant": 1}, "c", sleep=sleep)
        # fixes5 review 3, item 1: "failed" can be the master giving up (30 s) while the member's agent still stops it
        self.assertFalse(ops_with({12}, {12}).stopped_after(12, wait_s=0.05))               # failed and still wanted up: runs on
        polls = []
        late = ops_with({12}, {12}, sleep=lambda s: polls.append(1))
        late.live.remote_running = lambda lab, wanted_only=False: set() if len(polls) >= 5 else {12}
        self.assertTrue(late.stopped_after(12, wait_s=30))          # result "failed", down 5 polls later: started again
        self.assertTrue(ops_with({12}, set()).stopped_after(12, wait_s=0.05))               # off its wanted list, still reported

    def test_a_failed_start_gives_its_room_back(self):
        labs = {"/q.yaml": {"3": {"ram": "1024", "type": "qemu"}}}
        self.power(real_policy(labs, 1536), [3], {"username": "moh"}, wrapper=lambda *a, **k: False)
        self.assertEqual(live.claimed(1), set())

    def test_a_start_nobody_signed_in_made_is_judged_by_the_pod_owners_rule(self):
        asked = []
        pol = types.ModuleType("policy")
        pol.rule = lambda u: {"ram_mb": 1} if u == "moh" else None
        pol.start_allowed = lambda u, t, lab, want: asked.append(u) or (True, "")
        pol.start_split = lambda u, t, lab, want: asked.append(u) or {}
        for user in ({"username": "schedule", "service": True}, {"username": "twinax", "service": True}, {"username": "moh"}):
            self.power(pol, [3], user)
            getattr(live, "_claims", {}).clear()            # each start of node 3 judged on its own
        self.assertEqual(asked, ["moh", "moh", "moh"])
        with patch.object(live.core, "sql", lambda q: [["ali"]], create=True):     # a real user without a rule: as that user
            self.assertEqual(live.quota_name({"tenant": 1, "username": "ali", "service": True}), "ali")

    def test_the_supervisors_and_the_schedules_verbs_say_nobody_signed_in(self):
        seen = []
        with patch.dict(live.RUNTIME, {"start": lambda lab, op, user, cookie: seen.append(user)}), \
                patch.object(live.core, "lab_paths", lambda ids: {"lab-id": "/q.yaml"}, create=True), \
                patch.object(live.core, "LABS", "/labs", create=True), patch.object(live.engine, "get", lambda p: Lab(1)):
            live.verb_as("start", "lab-id", [3], "schedule", 1)
        self.assertEqual((seen[0]["username"], seen[0]["service"]), ("schedule", True))

    def test_a_replay_is_judged_device_by_device_and_each_refused_one_says_why(self):
        labs = {"/q.yaml": {"3": {"ram": "1024", "type": "qemu"}, "4": {"ram": "1024", "type": "qemu"}}}
        raised, wrapped, events = self.power(real_policy(labs, 1536), [3, 4], {"username": "moh", "service": True})
        self.assertIsNone(raised)                                           # the rest of the lab starts
        self.assertEqual([a[3] for a in wrapped], [3])
        why = "not started: RAM quota: 1024 MB in use, this needs 1024 MB more, the limit is 1536 MB"
        self.assertEqual([(e.get("node"), e.get("reason")) for e in events if e.get("state") == "failed"], [(4, why)])
        self.assertEqual(live.last_result("lab-id", 4)["reason"], why)

    def test_a_start_of_what_just_ran_is_not_judged_again(self):
        pol = types.ModuleType("policy")
        pol.start_allowed = lambda *a: (False, "RAM quota: no room")
        raised, wrapped, _ = self.power(pol, [3], {"username": "moh"}, _quota=False)
        self.assertIsNone(raised)
        self.assertEqual([a[3] for a in wrapped], [3])


class WiringCoalesced(Isolated):
    """wire_soon: asks made while a lab's wiring pass runs make one more pass, never one each."""
    def test_asks_during_a_pass_make_exactly_one_more(self):
        lab, passes = Lab(2), []
        lab.path = "/labs/t-coalesced.yaml"

        def refresh(l, tenant, cookie=None):
            passes.append(l)
            if len(passes) == 1:                                           # two starts ask while the first pass runs
                live.wire_soon(lab, 1)
                live.wire_soon(lab, 1)
        with patch.object(live, "refresh_cluster", refresh):
            live.wire_soon(lab, 1)
            end = live.time.time() + 3
            while lab.path in live._wiring and live.time.time() < end:
                live.time.sleep(0.01)
        self.assertEqual(passes, [lab, lab])
        self.assertNotIn(lab.path, live._wiring)

    def test_a_wiring_thread_that_cannot_start_leaves_no_mark(self):
        lab = Lab(1)
        lab.path = "/labs/no-thread.yaml"

        def no_thread(*a, **k):
            raise RuntimeError("can't start new thread")
        with patch.object(live.threading, "Thread", no_thread), self.assertLogs(level="ERROR"):
            live.wire_soon(lab, 1)
        self.assertNotIn(lab.path, live._wiring)



class ReloadRefusedBeforeItsStop(Isolated):
    """Review of the C3 fix, item 2: a reload a newer check refuses before its stop leaves the device running, but the
    result went out as state "failed" (enginestate: stopped; the app: running.delete), with "It was not stopped" beside it."""
    def test_the_device_is_said_to_run_on_with_the_refusal(self):
        def request(mid, lab, n, action, spec=None, cancelled=None, **k):
            return {"ok": False, "state": "failed", "reason": "R2 boots with UEFI and sat1 has no UEFI firmware. It was not stopped",
                    "kept": True}
        ctl = types.SimpleNamespace(has_usable_satellite=lambda: False, fence=lambda *a, **k: {"ok": True}, request=request,
                                    placement=types.SimpleNamespace(pins=lambda lab: {}, drop_auto=lambda *a: None),
                                    sync=types.SimpleNamespace(forget=lambda *a: None))
        cl = types.SimpleNamespace(CTL=ctl, member_of=lambda lab, n: "sat1")
        user, lab = {"tenant": 1, "lab": "/t.yaml", "username": "x"}, Lab(1)
        with patch.dict(sys.modules, {"auto": types.ModuleType("auto")}), patch.object(live, "_cluster", lambda: cl), \
                patch.object(live, "remote_running", lambda *a, **k: {6}), patch.object(live, "refresh_cluster"), patch.object(live, "resolve_note"), \
                patch.object(live, "_learn_refusal"), patch.object(live, "announce_placement"), patch.object(live, "_remote_spec"):
            live.power("reload", "running")(lab, {"nodes": [6]}, user, None)
            self.assertTrue(lab.finished.wait(5))
        end = [e for e in lab.events if e.get("node") == 6 and e.get("action") == "reload" and "done" in e][-1]
        self.assertEqual(end["state"], "running")
        self.assertTrue(end.get("kept"))
        self.assertIn("It was not stopped", end["reason"])


class BootDelay(unittest.TestCase):
    """Audit 12-08, M13 (owner: honour it): a node's boot delay was stored and shown, and never read."""

    def setUp(self):
        import tempfile
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.kept = os.path.join(d.name, "boot-delays.json")
        for p in (patch.object(live, "_pending_path", lambda: self.kept), patch.dict(live._pending, {}, clear=True)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_wait_a_restart_cut_is_waited_out_after_it_as_the_user_who_asked(self):
        """Audit 12-13, A1-05: the wait was an in-memory timer only; a restart inside it and the device never started."""
        import json
        lab, said = self.lab({1: 0, 2: 120})
        made, fired = [], []
        mk = lambda secs, fn: made.append((secs, fn)) or types.SimpleNamespace(start=lambda: None, cancel=lambda: None, daemon=True)
        with patch.dict(live._delayed, {}, clear=True):
            live._boot_delays(lab, "L", [1, 2], {"username": "amal", "tenant": 3, "role": "user"}, None, None, timer=mk)
        with open(self.kept) as f:
            row, = json.load(f)
        self.assertEqual((row["lab"], row["node"], row["user"], row["tenant"]), ("L", 2, "amal", 3))
        live._pending.clear()                                              # the service restarts: memory is gone
        made.clear()
        with patch.dict(live._delayed, {}, clear=True), patch.dict(live.RUNTIME, {"start": lambda lab, op, user, c: fired.append((op["nodes"], user["username"]))}), \
                patch.object(live.core, "lab_paths", lambda ids: {"L": "/a.yaml"}, create=True), patch.object(live.core, "LABS", "/x", create=True), patch.object(live.engine, "get", lambda p: lab):
            self.assertEqual(live.resume_delayed(timer=mk), [("L", 2)])
            self.assertTrue(100 <= made[0][0] <= 120)                       # what was left of its wait
            made[0][1]()
        self.assertEqual(fired, [([2], "amal")])
        with open(self.kept) as f:
            self.assertEqual(json.load(f), [])                             # started: no longer kept

    def lab(self, delays):
        import xml.etree.ElementTree as ET
        root = ET.fromstring("<lab id='L'><topology><nodes>" + "".join(
            f"<node id='{n}' name='R{n}'" + (f" delay='{d}'" if d is not None else "") + "/>" for n, d in delays.items()) + "</nodes></topology></lab>")
        said = []
        return types.SimpleNamespace(tree=types.SimpleNamespace(getroot=lambda: root), path=__file__, emit=lambda op, by: said.append(op) if op.get("op") == "boot_delay" else None), said

    def run_(self, delays, nodes):
        lab, said = self.lab(delays)
        timers, started = [], []

        class Timer:
            def __init__(self, secs, fn):
                self.secs, self.fn, self.cancelled = secs, fn, False
                timers.append(self)

            def start(self):
                pass

            def cancel(self):
                self.cancelled = True
        with patch.dict(live._delayed, {}, clear=True), \
                patch.object(live.engine, "get", lambda p: lab), \
                patch.dict(live.RUNTIME, {"start": lambda lab, op, user, cookie, _done=None: started.append(op["nodes"])}):
            now = live._boot_delays(lab, "L", nodes, {"username": "amal"}, None, None, timer=Timer)
            pending = dict(live._delayed)
            for t in timers:
                t.fn()
            left = dict(live._delayed)
        return now, {t.secs for t in timers}, started, said, pending, left

    def test_a_wait_whose_timer_cannot_start_starts_now_and_leaves_nothing_waiting(self):
        """Codex r2 N-08: Timer.start() raising (a thread limit) aborted the whole start and left the wait for ever."""
        lab, said = self.lab({1: 0, 2: 120, 3: 60})
        made = []

        class Timer:
            def __init__(self, secs, fn):
                self.secs = secs
                made.append(self)

            def start(self):
                if self.secs == 120:
                    raise RuntimeError("can't start new thread")

            def cancel(self):
                pass
        with patch.dict(live._delayed, {}, clear=True), self.assertLogs(level="WARNING") as logs:
            now = live._boot_delays(lab, "L", [1, 2, 3], {"username": "amal"}, None, None, timer=Timer)
            self.assertEqual(sorted(now), [1, 2])                     # 2 starts now; 3 still waits its 60 s
            self.assertEqual(list(live._delayed), [("L", 3)])
        self.assertIn("starts without its 120 s boot delay", logs.output[0])
        self.assertEqual([o["node"] for o in said if o.get("op") == "boot_delay"], [3])

    def test_the_others_start_now_and_that_one_after_its_delay(self):
        now, secs, started, said, pending, left = self.run_({1: 0, 2: 120, 3: None}, [1, 2, 3])
        self.assertEqual(now, [1, 3])
        self.assertEqual(secs, {120})
        self.assertEqual(started, [[2]])                                   # when its time came, as a start of its own
        self.assertEqual(said, [{"op": "boot_delay", "node": 2, "seconds": 120}])
        self.assertEqual((list(pending), left), ([("L", 2)], {}))

    def test_a_caller_that_waits_for_every_device_hears_of_the_delayed_one_at_once(self):
        """Second pass, P-42: Reset lab waited two minutes for a device with a long boot delay and said its start failed."""
        lab, said = self.lab({1: 0, 2: 180})
        heard = []
        with patch.dict(live._delayed, {}, clear=True):
            now = live._boot_delays(lab, "L", [1, 2], {"username": "amal"}, None, lambda n, ok, state: heard.append((n, ok, state)),
                                    timer=lambda secs, fn: types.SimpleNamespace(start=lambda: None, cancel=lambda: None, daemon=True))
        self.assertEqual((now, heard), ([1], [(2, True, "delayed")]))

    def test_when_every_one_waits_the_shortest_wait_is_nobodys(self):
        now, secs, started, said, _, _ = self.run_({1: 30, 2: 90}, [1, 2])
        self.assertEqual((now, secs), ([1], {60}))                         # the order and the gap are kept, the idle wait is not

    def test_an_older_wait_never_starts_the_device_that_took_its_number(self):
        """Codex part 3, A15: a node deleted while its boot delay counted down, and another added at its number: the old
        timer started the new device, which nobody had asked to start."""
        lab, said = self.lab({1: 0, 2: 120})
        fired, made = [], []
        mk = lambda secs, fn: made.append(fn) or types.SimpleNamespace(start=lambda: None, cancel=lambda: None, daemon=True)
        with patch.dict(live._delayed, {}, clear=True), patch.object(live.engine, "get", lambda p: lab), \
                patch.dict(live.RUNTIME, {"start": lambda *a, **k: fired.append(a[1]["nodes"])}):
            live._boot_delays(lab, "L", [1, 2], {"username": "amal"}, None, None, timer=mk)
            live._boot_delays(lab, "L", [1, 2], {"username": "amal"}, None, None, timer=mk)   # a newer wait for the same number
            made[0]()                                                      # the older timer goes off: not its wait any more
            self.assertEqual(fired, [])
            made[1]()
            self.assertEqual(fired, [[2]])

    def test_a_later_verb_on_the_device_ends_its_wait(self):
        lab, said = self.lab({1: 0, 2: 120})
        fired = []
        with patch.dict(live._delayed, {}, clear=True), patch.dict(live.RUNTIME, {"start": lambda *a, **k: fired.append(a)}):
            made = []
            live._boot_delays(lab, "L", [1, 2], {"username": "amal"}, None, None,
                              timer=lambda secs, fn: made.append(fn) or types.SimpleNamespace(start=lambda: None, cancel=lambda: None, daemon=True))
            live._end_wait("L", 2).cancel()                                # what any power verb does first for its nodes
            made[0]()                                                      # even if the timer had already gone off
        self.assertEqual(fired, [])

    def test_the_timer_and_a_verb_never_both_take_the_wait(self):
        """Helper item 16: the timer's "still mine" check and its take were two steps; a Stop between them was not seen."""
        lab, said = self.lab({1: 0, 2: 120})
        fired, made = [], []
        with patch.dict(live._delayed, {}, clear=True), patch.dict(live.RUNTIME, {"start": lambda *a, **k: fired.append(a)}):
            live._boot_delays(lab, "L", [1, 2], {"username": "amal"}, None, None,
                              timer=lambda secs, fn: made.append(fn) or types.SimpleNamespace(start=lambda: None, cancel=lambda: None, daemon=True))
            real = live._end_wait
            def stop_comes_in_between(lab_id, n, only=None):              # a Stop takes the wait inside the timer's own call
                if only is not None:
                    real(lab_id, n)
                return real(lab_id, n, only)
            with patch.object(live, "_end_wait", stop_comes_in_between):
                made[0]()
        self.assertEqual(fired, [])

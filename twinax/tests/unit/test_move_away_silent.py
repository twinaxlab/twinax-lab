"""Audit M-28 (decision D-3, 2026-12-04): a move away from a silent member was offered after 30 s while its agent kept the
devices 10 minutes: two copies with the same MAC addresses ran. It is offered once the member has stopped them itself."""
import os, sys, types, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
import placement  # noqa: E402


class StopsIn(unittest.TestCase):
    def m(self, state, quiet):
        return types.SimpleNamespace(state=state, last_seen=1000.0 - quiet)

    def test_a_silent_member_is_waited_for_until_its_agent_parked_its_devices(self):
        now = lambda: 1000.0
        self.assertGreater(placement.stops_in(self.m("unreachable", 40), now), 500)
        self.assertEqual(placement.stops_in(self.m("offline", placement.AGENT_SILENT_S + 31), now), 0)
        self.assertGreater(placement.stops_in(self.m("sleeping", placement.AGENT_SILENT_S + 31), now), 0)   # frozen: longer
        self.assertEqual(placement.stops_in(self.m("powered_off", 5), now), 0)                              # it said so itself

    def test_this_servers_own_agent_never_parks(self):
        """Duet's round 3, T-04: it is down (its unit ends only itself), and its devices run on: after 630 s they read as
        stopped, and a restore swapped a running container's layer. Once the machine itself was started again, they are."""
        import time
        from unittest.mock import patch
        own = types.SimpleNamespace(state="offline", last_seen=time.time() - 5, caps={"agent_port": 8492})
        with patch.object(placement, "booted_at", lambda now=None: time.time() - 86400, create=True):     # up for a day
            self.assertGreater(placement.stops_in(own, lambda: time.time() + placement.AGENT_FROZEN_S + 60), 0)
        own.last_seen = placement.booted_at() - 60
        self.assertEqual(placement.stops_in(own), 0)
        own.state, own.last_seen = "powered_off", time.time()
        self.assertEqual(placement.stops_in(own), 0)

    def test_a_clock_put_forward_does_not_read_as_a_restart(self):
        """G6-N1: its agent down, the clock set a day ahead: its devices still run. A new boot id: they do not."""
        import supervisor, time
        from unittest.mock import patch
        own = types.SimpleNamespace(state="offline", last_seen=time.time() - 5, caps={"agent_port": 8492}, host_boot="boot-1")
        ahead = lambda: time.time() + 10 * 86400
        with patch.object(supervisor, "boot_id", lambda: "boot-1"), patch.object(placement, "booted_at", lambda now=None: time.time() + 9 * 86400):
            self.assertGreater(placement.stops_in(own, ahead), 0)
        with patch.object(supervisor, "boot_id", lambda: "boot-2"):
            self.assertEqual(placement.stops_in(own), 0)

    def test_the_numbers_are_the_agents_own(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "..", "agent", "twinax_agent.py")).read()
        self.assertIn(f"SILENT_STOP_S, FROZEN_STOP_S = {placement.AGENT_SILENT_S}, {placement.AGENT_FROZEN_S}", src)


if __name__ == "__main__":
    unittest.main()


class MoveNow(unittest.TestCase):
    """Owner 12-04: moving away from a silent machine is said first (the copy's time, what stays there) with a Move now."""
    def test_said_first_then_moved_on_the_users_word(self):
        import time as _t
        from unittest.mock import patch
        sys.path.insert(0, os.path.join(os.path.dirname(__file__)))
        import unl
        tree = unl.load(open(os.path.join(os.path.dirname(__file__), "fixtures", "sample.unl")).read())
        lab = types.SimpleNamespace(tree=tree)
        m = types.SimpleNamespace(id="sat1", name="evepro", state="unreachable", last_seen=_t.time() - 60)
        m2 = types.SimpleNamespace(id="sat2", name="other", state="online", last_seen=_t.time())     # where it moves (Part 8:
        assigned = []                                                                               # never this server itself)
        ctl = types.SimpleNamespace(
            placement=types.SimpleNamespace(member_of=lambda l, n: "sat1", drop_auto=lambda *a: None, pins=lambda l: {}),
            store=types.SimpleNamespace(get=lambda mid: {"sat1": m, "sat2": m2}.get(mid), all=lambda: [m, m2]),
            _unusable=lambda mm, start: "evepro is unreachable" if mm is m else "", is_running_remote=lambda *a: False,
            pin_conflict=lambda *a: None, release=lambda *a: None, _name=lambda mid: "evepro",
            sync=types.SimpleNamespace(as_of=lambda *a, **k: 1733300000.0, mark_seed=lambda *a: None))
        class Fail(Exception):
            def __init__(self, code, msg):
                super().__init__(msg); self.code, self.msg = code, msg
        core = types.SimpleNamespace(EXTRA_ROUTES={}, Fail=Fail)
        live = types.SimpleNamespace(can_edit=lambda u: None, lab_file=lambda u: "/x.yaml", outside_table=lambda lab_id: {},
                                     announce_placement=lambda *a, **k: None)
        with patch.dict(sys.modules, {"live": live, "engine": types.SimpleNamespace(get=lambda p: lab)}), \
                patch.object(placement, "assign", lambda store, l, n, member, *a, **k: (assigned.append(member), member)[1]):
            placement.register(core, lambda: ctl)
            move = core.EXTRA_ROUTES[("POST", "/lab/placement/move")]
            c = lambda **b: types.SimpleNamespace(user={"tenant": 1, "username": "u"}, body={"node": 1, "member": "sat2", **b})
            r = move(c())
            self.assertTrue(r["needs_now"])
            self.assertIn("synced at", r["message"])
            self.assertEqual(assigned, [])                                       # nothing moved yet
            m.caps = {"agent_port": 8492}                                        # this server's own agent: no such time is said
            r = move(c())
            self.assertEqual((r["needs_now"], r["wait_s"], assigned), (True, None, []))
            self.assertIn("until its agent is started again", r["message"])
            m.caps = {}
            r = move(c(now=True))
            self.assertEqual(assigned, ["sat2"])                                 # moved on the user's word

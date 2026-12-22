"""The supervisor (engine step 5a): after a reboot what was wanted running runs again; after a restart of the service the
verbs it was carrying out are carried out to the end; a start that waited for a silent machine goes when it answers."""
import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import supervisor, wanted

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
LAB2 = "11111111-4628-4df5-a179-9106e3c27500"


class Replay(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.w = wanted.Store(os.path.join(self.d, "wanted"))
        self.boot, self.up, self.started, self.member = ["boot-1"], {}, [], set()
        self.s = self.make()

    def make(self):
        return supervisor.Supervisor(self.w, os.path.join(self.d, "state"), lambda lab: self.up.get(lab, set()),
                                     lambda lab, node: (lab, node) not in self.member,
                                     lambda lab, nodes, by, tenant: self.started.append((lab, list(nodes), by, tenant)), boot=lambda: self.boot[0])

    def want(self, lab, node, run=True, tenant=1, by="moh"):
        self.w.done(lab, node, self.w.set(lab, node, run, "start" if run else "stop", by, tenant=tenant))

    def test_the_first_run_and_a_restart_of_the_service_start_nothing(self):
        self.want(LAB, 1)
        self.assertEqual(self.s.replay(), {})                          # no boot id on record yet: not a reboot
        self.assertEqual(self.make().replay(), {})                     # the service restarted on the same boot
        self.assertEqual(self.started, [])

    def test_after_a_reboot_what_was_wanted_running_is_started_again_and_only_that(self):
        self.s.replay()
        self.want(LAB, 1); self.want(LAB, 2); self.want(LAB, 3, run=False); self.want(LAB, 4); self.want(LAB2, 1, tenant=2, by="admin")
        self.up[LAB] = {4}                                             # node 4 is running already (an agent brought it back)
        self.member.add((LAB, 2))                                      # node 2 is a member's to start, not ours
        self.boot[0] = "boot-2"
        plan = self.make().replay()
        self.assertEqual(plan, {(LAB, 1, "moh"): {"nodes": [1], "by": "moh", "tenant": 1}, (LAB2, 2, "admin"): {"nodes": [1], "by": "admin", "tenant": 2}})
        self.assertEqual(sorted(self.started), sorted([(LAB, [1], "moh", 1), (LAB2, [1], "admin", 2)]))
        self.assertEqual([p["node"] for p in self.w.pending(LAB)], [1])      # in flight: a read cannot turn the wish into "stopped"
        self.assertFalse(self.w.observe(LAB, 1, False))
        self.assertEqual(self.make().replay(), {})                     # once per boot

    def test_each_device_is_replayed_as_the_user_who_asked_for_it(self):
        """fixes5 review, item 4: one group per lab and pod carried the first device's user to all; that user's quota then
        judged the others' starts."""
        self.s.replay()
        self.want(LAB, 1, by="moh"); self.want(LAB, 2, by="ali"); self.want(LAB, 3, by="moh")
        self.boot[0] = "boot-2"
        self.make().replay()
        self.assertEqual(sorted(self.started), [(LAB, [1, 3], "moh", 1), (LAB, [2], "ali", 1)])

    def test_a_device_whose_owner_is_not_known_or_whose_state_cannot_be_read_is_never_started_on_a_guess(self):
        self.s.replay()
        self.w.done(LAB, 1, self.w.set(LAB, 1, True, "start", "moh"))  # recorded before owners were kept
        self.want(LAB2, 1)
        def running(lab):
            if lab == LAB2:
                raise OSError("cannot look")
            return set()
        self.boot[0] = "boot-2"
        s = supervisor.Supervisor(self.w, os.path.join(self.d, "state"), running, lambda lab, node: True,
                                  lambda *a: self.started.append(a), boot=lambda: self.boot[0])
        self.assertEqual(s.replay(), {})
        self.assertEqual(self.started, [])

    def test_a_lab_that_could_not_be_read_at_boot_is_replayed_once_it_can_and_a_new_service_start_tries_again(self):
        """Audit M-45: the boot id was written before the replay; a lab whose state could not be read yet (a slow boot)
        was never started again, by this run or the next."""
        self.s.replay()
        self.want(LAB, 1); self.want(LAB2, 1)
        blind = {LAB2}

        def running(lab):
            if lab in blind:
                raise OSError("cannot look yet")
            return set()
        mk = lambda: supervisor.Supervisor(self.w, os.path.join(self.d, "state"), running, lambda lab, node: True,
                                           lambda lab, nodes, by, tenant: self.started.append((lab, list(nodes))), boot=lambda: self.boot[0])
        self.boot[0] = "boot-2"
        s = mk()
        said = []
        s.on_unjudged = said.append                                    # published the moment it is marked (r3, item 3)
        s.start_up({})
        self.assertEqual(said, [LAB2])
        self.assertEqual(self.started, [(LAB, [1])])
        self.assertTrue(mk().rebooted())                               # not marked: a service restart now would try again
        self.assertEqual(s.replay_rest(), {})                          # still unreadable: nothing on a guess
        blind.clear()
        s.replay_rest()
        self.assertEqual(self.started, [(LAB, [1]), (LAB2, [1])])       # LAB2 now, LAB not twice
        self.assertFalse(mk().rebooted())                              # every lab judged: once per boot again

    def test_a_start_path_that_fails_leaves_no_wish_stuck_in_flight(self):
        self.s.replay()
        self.want(LAB, 1)
        self.boot[0] = "boot-2"
        def boom(*a):
            raise RuntimeError("no such lab file")
        s = supervisor.Supervisor(self.w, os.path.join(self.d, "state"), lambda lab: set(), lambda lab, node: True, boom, boot=lambda: self.boot[0])
        s.replay()
        self.assertEqual(self.w.pending(LAB), [])

    def test_the_owner_survives_later_verbs_and_what_is_seen(self):
        self.want(LAB, 1, tenant=3)
        self.w.done(LAB, 1, self.w.set(LAB, 1, False, "stop", "moh"))  # a verb that does not say whose
        self.assertEqual(self.w.get(LAB)[1]["tenant"], 3)
        self.w.observe(LAB, 1, True)                                   # started behind twinax's back
        self.assertEqual((self.w.get(LAB)[1]["tenant"], self.w.get(LAB)[1]["run"]), (3, True))


class Resume(unittest.TestCase):
    """Review focus 5: the service restarts while verbs are being carried out. Before: the wanted file kept what they asked,
    but nothing carried them out (a start in flight never happened, a stop in flight left the device running)."""
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.w = wanted.Store(os.path.join(self.d, "wanted"))
        self.up, self.member, self.gone, self.busy, self.calls = {}, set(), set(), set(), []
        self.boot = ["boot-1"]

    def make(self):
        return supervisor.Supervisor(self.w, os.path.join(self.d, "state"), lambda lab: self.up.get(lab, set()),
                                     lambda lab, node: (lab, node) not in self.member,
                                     lambda lab, nodes, by, tenant: self.calls.append(("start", lab, list(nodes), by, tenant)),
                                     boot=lambda: self.boot[0], verb=lambda v, lab, nodes, by, tenant: self.calls.append((v, lab, list(nodes), by, tenant)),
                                     exists=lambda lab, node: (lab, node) not in self.gone, busy=lambda lab: self.busy)

    def asked(self, node, run, verb, lab=LAB):
        self.w.set(lab, node, run, verb, "moh", tenant=1)                 # in flight when the service stopped

    def restart(self):
        cut = self.w.interrupted()
        self.w.drop_pending()
        return cut

    def test_each_interrupted_verb_is_carried_out_unless_it_is_already_true(self):
        self.make().rebooted()                                         # this boot is on record: what follows is a restart
        self.asked(1, True, "start"); self.asked(2, True, "start"); self.asked(3, False, "stop"); self.asked(4, False, "stop")
        self.asked(5, False, "wipe"); self.asked(6, True, "reload")
        self.member.add((LAB, 4))                                      # a member's device: its stop goes through the normal path too
        self.up[LAB] = {2, 3}                                          # node 2 got that far; node 3 still runs
        got = self.make().start_up(self.restart())
        self.assertEqual(got["replayed"], {})
        self.assertEqual(sorted(self.calls), sorted([("start", LAB, [1, 6], "moh", 1), ("stop", LAB, [3, 4], "moh", 1), ("wipe", LAB, [5], "moh", 1)]))
        self.assertEqual(sorted(p["node"] for p in self.w.pending(LAB)), [1, 3, 4, 5, 6])       # in flight again until each result

    def test_a_local_stop_of_a_device_that_no_longer_runs_is_done_already(self):
        self.make().rebooted()
        self.asked(3, False, "stop")
        self.make().start_up(self.restart())
        self.assertEqual(self.calls, [])

    def test_a_later_verb_a_deleted_node_a_verb_busy_here_or_an_unknown_owner_is_left_alone(self):
        self.make().rebooted()
        self.asked(1, True, "start"); self.asked(2, True, "start"); self.asked(3, True, "start")
        self.w.set(LAB, 4, True, "start", "moh")                       # recorded before owners were kept
        cut = self.restart()
        self.w.done(LAB, 1, self.w.set(LAB, 1, False, "stop", "moh"))  # the user asked again in the meantime
        self.gone.add((LAB, 2))
        self.busy.add(3)
        self.make().start_up(cut)
        self.assertEqual(self.calls, [])

    def test_after_a_reboot_the_replay_and_the_interrupted_verbs_never_start_a_device_twice(self):
        self.make().rebooted()
        self.w.done(LAB, 1, self.w.set(LAB, 1, True, "start", "moh", tenant=1))
        self.asked(2, True, "start")
        self.member.add((LAB, 3)); self.asked(3, False, "stop")
        self.boot[0] = "boot-2"
        got = self.make().start_up(self.restart())
        self.assertEqual(got["replayed"], {(LAB, 1, "moh"): {"nodes": [1, 2], "by": "moh", "tenant": 1}})
        self.assertEqual(sorted(self.calls), sorted([("start", LAB, [1, 2], "moh", 1), ("stop", LAB, [3], "moh", 1)]))

    def test_a_start_that_waited_for_its_silent_machine_goes_when_it_answers_and_a_stop_cancels_it(self):
        for n in (1, 2, 3, 4):
            self.asked(n, True, "start")                               # each found its machine silent: still pending
        self.member.update({(LAB, 1), (LAB, 2), (LAB, 3)})
        self.w.done(LAB, 2, self.w.set(LAB, 2, False, "stop", "moh"))  # the user cancelled it
        self.up[LAB] = {3}                                             # its agent brought it back by itself
        on = lambda lab, node: (lab, node) in self.member              # node 4 is on another machine
        self.assertEqual(self.make().carry_out_waiting(on), {LAB: [1]})
        self.assertEqual(self.calls, [("start", LAB, [1], "moh", 1)])


if __name__ == "__main__":
    unittest.main()


class ReadsWaitForTheReplay(unittest.TestCase):
    def test_a_lab_the_replay_could_not_judge_is_never_read_as_stopped_until_it_is(self):
        """Review 6 round 2, item 6: a browser polling a lab the replay could not read yet wrote "not running" into its
        wanted state; the retry 15 s later found nothing wanted and its devices were never started again."""
        import time as _time
        from unittest.mock import patch
        with patch("os.makedirs"):
            import enginev1
        was = (list(enginev1.REPLAYED), dict(enginev1.UNJUDGED))
        try:
            enginev1.REPLAYED[:] = [True, _time.time()]
            enginev1.UNJUDGED.update(labs={"L2"}, until=_time.time() + 600)
            self.assertFalse(enginev1.observing("L2"))                   # unjudged: its wanted state is left as it is
            self.assertTrue(enginev1.observing("L1"))
            enginev1.UNJUDGED["labs"] = set()                             # judged by the retry
            self.assertTrue(enginev1.observing("L2"))
            enginev1.UNJUDGED.update(labs={"L2"}, until=_time.time() - 1)  # 10 minutes over: reads follow what is seen
            self.assertTrue(enginev1.observing("L2"))
        finally:
            enginev1.REPLAYED[:] = was[0]
            enginev1.UNJUDGED.clear(); enginev1.UNJUDGED.update(was[1])

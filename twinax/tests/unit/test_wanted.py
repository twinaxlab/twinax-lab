import json, os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import wanted

LAB = "9858adcd-0000-4000-8000-000000000001"


class Store(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.t = [100.0]
        self.s = wanted.Store(self.dir, now=lambda: self.t[0])

    def test_a_verb_records_what_is_wanted_and_is_pending_until_done(self):
        i = self.s.set(LAB, 3, True, "start", "moh")
        self.assertEqual(self.s.get(LAB), {3: {"run": True, "verb": "start", "at": 100.0, "by": "moh", "intent": i}})
        self.assertEqual(self.s.pending(LAB), [{"node": 3, "verb": "start", "since": 100.0}])
        self.assertTrue(self.s.done(LAB, 3, i))
        self.assertEqual(self.s.pending(LAB), [])
        self.assertEqual((self.s.get(LAB)[3]["run"], self.s.get(LAB)[3]["verb"]), (True, None))        # still wanted running: only the verb is finished

    def test_the_last_verb_wins_and_an_older_one_finishing_changes_nothing(self):
        a = self.s.set(LAB, 3, True, "start", "moh")
        self.t[0] = 100.01
        b = self.s.set(LAB, 3, False, "stop", "moh")
        self.assertNotEqual(a, b)
        self.assertFalse(self.s.done(LAB, 3, a))                                                        # the start was overtaken
        self.assertEqual(self.s.pending(LAB), [{"node": 3, "verb": "stop", "since": 100.01}])
        self.assertTrue(self.s.done(LAB, 3, b))
        self.assertEqual(self.s.get(LAB)[3]["run"], False)

    def test_it_survives_a_restart_whole_file_or_nothing(self):
        i = self.s.set(LAB, 3, True, "start", "moh")
        self.s.set(LAB, 4, False, "wipe", "moh")
        again = wanted.Store(self.dir)
        self.assertEqual(again.get(LAB)[3]["intent"], i)
        self.assertEqual([p["node"] for p in again.pending(LAB)], [3, 4])
        self.assertGreater(again.set(LAB, 5, True, "start", "x"), i)                                    # intents never repeat after a restart
        self.assertEqual([f for f in os.listdir(self.dir) if f.startswith(".tmp-")], [])
        with open(os.path.join(self.dir, f"{LAB}.json")) as f:
            json.load(f)

    def test_what_is_observed_is_what_is_wanted_unless_a_verb_is_in_flight(self):
        self.assertTrue(self.s.observe(LAB, 7, True))                                                   # started from EVE's own UI
        self.assertEqual((self.s.get(LAB)[7]["run"], self.s.get(LAB)[7]["verb"], self.s.get(LAB)[7]["by"]), (True, None, ""))
        self.assertFalse(self.s.observe(LAB, 7, True))                                                  # nothing new: nothing written
        i = self.s.set(LAB, 7, False, "stop", "moh")
        self.assertFalse(self.s.observe(LAB, 7, True))                                                  # still running while its stop is in flight
        self.assertEqual(self.s.get(LAB)[7]["run"], False)
        self.s.done(LAB, 7, i)
        self.assertTrue(self.s.observe(LAB, 7, True))                                                   # someone started it again behind twinax's back

    def test_a_restart_of_the_service_leaves_nothing_pending_but_keeps_what_was_asked(self):
        self.s.set(LAB, 3, True, "start", "moh"); self.s.set(LAB, 4, False, "stop", "moh")
        again = wanted.Store(self.dir)
        self.assertEqual(again.drop_pending(), 2)
        self.assertEqual(again.pending(LAB), [])
        self.assertEqual((again.get(LAB)[3]["run"], again.get(LAB)[4]["run"]), (True, False))
        self.assertEqual(wanted.Store(self.dir).drop_pending(), 0)

    def test_what_a_restart_interrupted_is_read_before_the_marks_go(self):
        a = self.s.set(LAB, 1, True, "start", "moh", tenant=2)
        self.s.done(LAB, 2, self.s.set(LAB, 2, True, "start", "moh"))
        cut = wanted.Store(self.dir).interrupted()
        self.assertEqual(list(cut), [LAB])
        self.assertEqual((list(cut[LAB]), cut[LAB][1]["intent"], cut[LAB][1]["verb"], cut[LAB][1]["tenant"]), ([1], a, "start", 2))
        s2 = wanted.Store(self.dir)
        s2.drop_pending()
        self.assertEqual(s2.interrupted(), {})

    def test_forget_a_node_and_a_lab(self):
        self.s.set(LAB, 3, True, "start", "moh"); self.s.set(LAB, 4, True, "start", "moh")
        self.s.forget(LAB, 3)
        self.assertEqual(sorted(self.s.get(LAB)), [4])
        self.s.forget(LAB)
        self.assertEqual(self.s.get(LAB), {})
        self.assertFalse(os.path.exists(os.path.join(self.dir, f"{LAB}.json")))

    def test_labs_lists_what_has_something_wanted_running(self):
        other = "9858adcd-0000-4000-8000-000000000002"
        self.s.set(LAB, 3, True, "start", "moh"); self.s.set(other, 1, False, "stop", "moh")
        self.assertEqual(wanted.Store(self.dir).labs(), sorted([LAB, other]))


if __name__ == "__main__":
    unittest.main()

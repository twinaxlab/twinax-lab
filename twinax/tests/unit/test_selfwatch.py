"""A twinax process that keeps a core busy says so, with its stacks (the server's 4-hour spin of 2026-11-25 said nothing)."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "agent"))
import selfwatch


class Spin(unittest.TestCase):
    def watch(self):
        self.t, self.c, self.said, self.dumps = [0.0], [0.0], [], [0]
        return selfwatch.Watch("twinax-test", clock=lambda: self.t[0], cpu=lambda: self.c[0],
                               dump=lambda: self.dumps.__setitem__(0, self.dumps[0] + 1), say=self.said.append)

    def step(self, w, cpu_pct):
        self.t[0] += selfwatch.EVERY_S
        self.c[0] += selfwatch.EVERY_S * cpu_pct / 100.0
        return w.look()

    def test_a_core_kept_busy_for_two_minutes_is_said_once_with_the_stacks(self):
        w = self.watch()
        self.assertEqual([self.step(w, 100) for _ in range(selfwatch.LOOKS)], [False] * (selfwatch.LOOKS - 1) + [True])
        self.assertEqual(self.dumps[0], 1)
        self.assertIn("100 % of a core for 120 s", self.said[0])
        self.assertFalse(self.step(w, 100))                       # still spinning: not said again for half an hour
        for _ in range(int(selfwatch.AGAIN_S / selfwatch.EVERY_S)):
            self.step(w, 100)
        self.assertEqual(self.dumps[0], 2)

    def test_real_work_in_bursts_is_never_said(self):
        w = self.watch()
        for pct in (100, 100, 100, 5, 100, 100, 100, 5, 30, 30, 30, 30, 30):
            self.assertFalse(self.step(w, pct))
        self.assertEqual(self.dumps[0], 0)

    def test_the_real_dump_writes_stacks(self):
        w = selfwatch.Watch("twinax-test", say=lambda t: None)
        w.busy, w.at = selfwatch.LOOKS, w.at - 1.0
        w.cpu = lambda: w.used + 1.0
        self.assertTrue(w.look())                                 # faulthandler runs for real and does not raise


if __name__ == "__main__":
    unittest.main()

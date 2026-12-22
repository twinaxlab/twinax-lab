"""A start failed on 12-02 (part 8 proof p8b, after a rollback): cluster.running_remote looped over Controller.reports while a
member's report thread added an entry: "dictionary changed size during iteration", and the device was marked failed. Every
loop over the shared reports dict must take a snapshot first."""
import os, re, unittest

SRC = open(os.path.join(os.path.dirname(__file__), "..", "..", "cluster.py")).read()


class ReportsLoopsTakeASnapshot(unittest.TestCase):
    def test_no_loop_runs_over_the_live_dict(self):
        bad = [m.group(0) for m in re.finditer(r"in self\.reports(\.(items|values|keys)\(\))?(?=[\s)\]}:])", SRC)
               if not m.group(0).startswith("in list(")]
        self.assertEqual(bad, [])

    def test_refusals_too(self):
        self.assertNotRegex(SRC, r"in self\._refused\.items\(\)")

    def test_the_snapshot_form_is_used(self):
        self.assertIn("in list(self.reports.items())", SRC)


if __name__ == "__main__":
    unittest.main()

import os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import reapply


class FakeMover:
    def __init__(self, fail=None):
        self.fail, self.calls = fail, []

    def _carry_apply(self, j, ops, node, src, dst, cfg):
        self.calls.append((node, src, dst, cfg))
        if self.fail:
            raise self.fail
        return cfg["running"]


class Reapply(unittest.TestCase):
    def setUp(self):
        reapply._kept.clear()
        reapply._file[0] = None

    def test_nothing_kept(self):
        with self.assertRaises(LookupError):
            reapply.run(FakeMover(), None, "lab", 1, "m1")

    def test_applies_and_drops(self):
        m, cfg = FakeMover(), {"running": "hostname R1", "saved": ""}
        reapply.keep("lab", 1, cfg)
        self.assertEqual(reapply.run(m, None, "lab", 1, "m1"), "The settings were applied again.")
        self.assertEqual(m.calls, [(1, "m1", "m1", cfg)])
        self.assertIsNone(reapply.kept("lab", 1))                 # one click, then it is gone

    def test_failure_keeps_it_for_another_click(self):
        reapply.keep("lab", 2, {"running": "x", "saved": ""})
        with self.assertRaises(RuntimeError) as e:
            reapply.run(FakeMover(RuntimeError("The settings that were not saved did not come out the same on the other machine. The device stays where it was.")), None, "lab", 2, "m1")
        self.assertNotIn("stays where it was", str(e.exception))
        self.assertIsNotNone(reapply.kept("lab", 2))

    def test_expires(self):
        reapply.keep("lab", 3, {"running": "x"}, now=lambda: 0)
        self.assertIsNone(reapply.kept("lab", 3, now=lambda: reapply.KEEP_S + 1))

    def test_survives_a_server_restart(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "reapply.json")
            reapply.load(p)
            reapply.keep("lab", 4, {"running": "hostname R4", "saved": ""})
            self.assertEqual(oct(os.stat(p).st_mode & 0o777), "0o600")       # device configs: root only
            reapply._kept.clear()                                               # the restart
            reapply.load(p)
            self.assertEqual(reapply.kept("lab", 4)["running"], "hostname R4")
            reapply.drop("lab", 4)
            reapply._kept.clear()
            reapply.load(p)
            self.assertIsNone(reapply.kept("lab", 4))


if __name__ == "__main__":
    unittest.main()

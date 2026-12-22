import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import firstrun


class FirstRun(unittest.TestCase):
    def test_it_names_the_fresh_install_account_and_reads_no_database(self):
        """Audit 12-08, M37: its old database read (`state`) was dead; the account store answers (core.firstrun)."""
        self.assertEqual((firstrun.USER, firstrun.PASSWORD), ("admin", "twinax"))
        self.assertFalse(hasattr(firstrun, "state"))


if __name__ == "__main__":
    unittest.main()

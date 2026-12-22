"""Audit R-12 / F-P23: an unexpected failure's reply carried the exception's text (paths, names, internal state) to the
browser, a WebSocket client or a member. Now the reply holds a short id and the journal the whole exception."""
import importlib.util, os, re, sys, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, ROOT)


def load_core():
    spec = importlib.util.spec_from_file_location("core_errors_test", os.path.join(ROOT, "core.py"))
    mod = importlib.util.module_from_spec(spec)
    with patch("os.makedirs"):
        spec.loader.exec_module(mod)
    return mod


class Replies(unittest.TestCase):
    def test_the_reply_has_an_id_and_the_journal_has_the_exception(self):
        core = load_core()
        try:
            raise KeyError("/var/lib/twinax/data/secret-path.json")
        except KeyError as e:
            with self.assertLogs("twinax", level="ERROR") as logs:
                msg = core.server_error(e)
        self.assertNotIn("secret-path", msg)
        self.assertNotIn("KeyError", msg)
        eid = re.search(r"error ([0-9a-f]{8})", msg).group(1)
        self.assertTrue(any(eid in line and "secret-path" in line for line in logs.output))

    def test_no_handler_replies_with_the_exception_text(self):
        bad = []
        for f in ("core.py", "live.py", "cluster.py"):
            with open(os.path.join(ROOT, f), encoding="utf-8") as fh:
                bad += [f"{f}:{i}" for i, line in enumerate(fh, 1)
                        if re.search(r"(reply|send)\(.*(500|\"code\": 500).*type\(e\)\.__name__", line)]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()

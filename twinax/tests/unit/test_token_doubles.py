"""App audit fault 12: two API tokens of one name (Create pressed twice with the name empty) are told apart, so the page can
list both and revoke each alone; revoking by name alone still removes every token of that name."""
import os, sys, tempfile, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import accounts


class Doubles(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp(prefix="tokd-test-")
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        p = patch.multiple(accounts, PATH=os.path.join(d, "accounts.json"), SESSIONS=os.path.join(d, "sessions.json"),
                           SHARED=os.path.join(d, "shared_pods.json"))
        p.start()
        self.addCleanup(p.stop)
        accounts.forget()
        self.addCleanup(accounts.forget)
        accounts.add("a", "pw")
        accounts.add("b", "pw")

    def test_two_tokens_of_one_name_are_listed_apart(self):
        accounts.token_new("a", "token")
        accounts.token_new("a", "token")
        got = accounts.tokens_of("a")
        self.assertEqual(len(got), 2)
        self.assertEqual(len({t["id"] for t in got}), 2, got)
        self.assertEqual({t["name"] for t in got}, {"token"})

    def test_one_of_two_is_revoked_alone(self):
        t1, t2 = accounts.token_new("a", "token"), accounts.token_new("a", "token")
        first = next(t["id"] for t in accounts.tokens_of("a"))
        gone = accounts.token_revoke("a", "token", first)
        self.assertEqual(len(gone), 1)
        self.assertEqual(len(accounts.tokens_of("a")), 1)
        self.assertEqual(sum(1 for t in (t1, t2) if accounts.token_user(t)), 1)

    def test_an_id_of_another_account_or_of_another_name_revokes_nothing(self):
        accounts.token_new("a", "one")
        accounts.token_new("b", "one")
        mine = accounts.tokens_of("a")[0]["id"]
        self.assertEqual(accounts.token_revoke("b", "one", mine), [])
        self.assertEqual(accounts.token_revoke("a", "other", mine), [])
        self.assertEqual(len(accounts.tokens_of("a")), 1)
        self.assertEqual(len(accounts.tokens_of("b")), 1)

    def test_by_name_alone_still_removes_every_token_of_that_name(self):
        accounts.token_new("a", "token")
        accounts.token_new("a", "token")
        self.assertEqual(len(accounts.token_revoke("a", "token")), 2)
        self.assertEqual(accounts.tokens_of("a"), [])


if __name__ == "__main__":
    unittest.main()

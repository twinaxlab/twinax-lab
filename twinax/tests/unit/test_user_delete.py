"""Audit CB-36: twinax had no account deletion, and an account deleted on EVE-NG's side left its role, folder lock, limits
and API tokens behind: a name created again later inherited them. The admin's Delete account takes all of it away."""
import importlib.util, json, os, sys, tempfile, threading, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


fake = types.ModuleType("core")
fake.DATA, fake.EXTRA_ROUTES, fake.TICKS, fake.Fail = tempfile.mkdtemp(), {}, [], Fail
with patch.dict(sys.modules, {"core": fake}):
    spec = importlib.util.spec_from_file_location("policy_delete_test", os.path.join(HERE, "..", "..", "policy.py"))
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)


class Delete(unittest.TestCase):
    def setUp(self):
        self.accounts = ["root", "alice", "bob"]
        self.deleted = []
        fake.sql = lambda q: [[u] for u in self.accounts if "where" not in q or f"'{u}'" in q]
        fake.eve = lambda path, cookie, method="GET", body=None: (self.deleted.append((path, method)), {"status": "success"})[1]
        fake.need_admin = lambda user: None if user.get("role") == "admin" else (_ for _ in ()).throw(Fail(403, "admin only"))
        fake.lock, fake.save_state = threading.RLock(), lambda: None
        fake.tokens = {"h1": {"user": "alice", "name": "ci"}, "h2": {"user": "bob", "name": "x"}}
        policy.POLICY = os.path.join(fake.DATA, "policy.json")
        policy._cache.update(at=0, mtime=None, data={"users": {}})
        with open(policy.POLICY, "w") as f:
            json.dump({"users": {"alice": {"role": "editor", "folder_lock": True, "home": "/alice"}, "bob": {"role": "user"}}}, f)

    def call(self, who, user):
        return policy.users_delete(types.SimpleNamespace(user={"username": who, "role": "admin"}, cookie="c", body={"user": user}))

    def test_a_torn_rights_file_is_left_as_it_is_and_the_tokens_still_go(self):
        """Review 12-11 round 10, item 1: an unreadable policy.json is never rewritten (from an empty start it dropped
        every entry); the delete still takes the account's tokens away, and says the role was not removed."""
        with open(policy.POLICY, "w") as f:
            f.write('{"users": {"alice": {"ro')
        with self.assertLogs("twinax.policy", "ERROR"):
            self.assertEqual(self.call("root", "alice"), {"deleted": "alice"})
        self.assertEqual(open(policy.POLICY).read(), '{"users": {"alice": {"ro')
        self.assertEqual([t["user"] for t in fake.tokens.values()], ["bob"])

    def test_the_account_its_rule_and_its_tokens_go(self):
        self.assertEqual(self.call("root", "alice"), {"deleted": "alice"})
        self.assertEqual(self.deleted, [("/api/users/alice", "DELETE")])          # through EVE-NG's own API
        with open(policy.POLICY) as f:
            self.assertNotIn("alice", json.load(f)["users"])
        self.assertEqual([t["user"] for t in fake.tokens.values()], ["bob"])

    def test_never_ones_own_account(self):
        with self.assertRaises(Fail) as e:
            self.call("root", "root")
        self.assertIn("your own", e.exception.msg)
        self.assertEqual(self.deleted, [])

    def test_its_captures_become_admin_only_and_its_share_pins_go(self):
        """Review 6 r3, item 7: a name created again got the old captures back; the share pins stayed."""
        fake.captures = {"c1": {"user": "alice", "file": "/x"}, "c2": {"user": "bob", "file": "/y"}}
        with open(os.path.join(fake.DATA, "shared_pods.json"), "w") as f:
            json.dump({"alice": 5, "carol": 7, "dave": 7, "bob": 9}, f)
        sql = fake.sql
        fake.sql = lambda q: [[7]] if q.startswith("select id from pods") else sql(q)
        try:
            self.call("root", "alice")
        finally:
            fake.sql = sql
        self.assertEqual([c["user"] for c in fake.captures.values()], ["", "bob"])
        with open(os.path.join(fake.DATA, "shared_pods.json")) as f:
            self.assertEqual(json.load(f), {"bob": 9})                   # its own pin, and the pins onto its pod (7)

    def test_a_name_that_does_not_exist_or_is_not_a_plain_name_is_refused(self):
        for bad in ("ghost", "alice' or '1'='1"):
            with self.assertRaises(Fail):
                self.call("root", bad)
        self.assertEqual(self.deleted, [])



class DefaultPasswordGate(unittest.TestCase):
    """Audit CB-08 part 1 (owner decision D20): the fresh install keeps admin / twinax, but the server forces the change:
    until it is made, that account can do nothing on twinax's API or EVE-NG's but change its own password."""
    def setUp(self):
        self.state = {"default": True, "user": "admin"}
        fake.firstrun = lambda: self.state
        fake.FIRSTRUN_SAY = "Choose your own password first: the default one must not stay."

    def tearDown(self):
        del fake.firstrun

    def test_eve_api_only_takes_the_password_change(self):
        self.assertFalse(policy.decide("admin", "/", "0", "GET", "/api/labs/x.unl", None)[0])
        self.assertFalse(policy.decide("admin", "/", "0", "POST", "/api/users", None)[0])
        self.assertFalse(policy.decide("admin", "/", "0", "PUT", "/api/users/bob", None)[0])
        self.assertTrue(policy.decide("admin", "/", "0", "PUT", "/api/users/admin", None)[0])
        self.state["default"] = False                                  # changed: back to the normal rules
        self.assertTrue(policy.decide("admin", "/", "0", "GET", "/api/labs/x.unl", None)[0])

    def test_twinax_api_too(self):
        import importlib.util as iu
        spec = iu.spec_from_file_location("core_gate_test", os.path.join(HERE, "..", "..", "core.py"))
        core = iu.module_from_spec(spec)
        with patch("os.makedirs"):
            spec.loader.exec_module(core)
        core.firstrun = lambda: self.state
        admin = {"username": "admin", "role": "admin"}
        core.firstrun_gate(admin, "GET", "/status")                     # the app needs it to show the popup
        core.firstrun_gate(admin, "GET", "/admin/backups")              # a move restores its backup instead (cutover 12-10)
        core.firstrun_gate(admin, "POST", "/admin/backups/restore")
        core.firstrun_gate(admin, "POST", "/manage/backups/restore")    # the app's name for the same route
        for m, p in (("GET", "/lab"), ("POST", "/token"), ("POST", "/manage/users/delete"), ("POST", "/admin/backups/create"),
                     ("POST", "/manage/backups/delete"), ("GET", "/manage/users")):
            with self.assertRaises(core.Fail) as e:
                core.firstrun_gate(admin, m, p)
            self.assertEqual(e.exception.code, 403)
        core.firstrun_gate({"username": "bob", "role": "admin"}, "GET", "/lab")    # another account: untouched
        self.state["default"] = False
        core.firstrun_gate(admin, "GET", "/lab")


if __name__ == "__main__":
    unittest.main()

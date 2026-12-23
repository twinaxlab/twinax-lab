"""F32, rights per lab (release order G step 2): a lab's own list of who may look at it, run it, change it and choose who
uses it. No list: every account as its role and folder lock allow, as before. The role stays the ceiling."""
import importlib.util, json, os, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
fake = types.ModuleType("core")
fake.DATA, fake.EXTRA_ROUTES, fake.TICKS = tempfile.mkdtemp(), {}, []
fake.Fail = type("Fail", (Exception,), {"__init__": lambda self, code, msg: (setattr(self, "code", code), setattr(self, "msg", msg), None)[2]})
IDS = {"/class/net.yaml": "a" * 32, "/class/free.yaml": "b" * 32}
fake._file_lab_id = lambda lab: IDS.get(lab)
fake.sql = lambda q: [(u,) for u in ("admin", "teacher", "alice", "bob", "carol")]
fake.need_lab = lambda user: user["lab"]
with patch.dict(sys.modules, {"core": fake}):
    spec = importlib.util.spec_from_file_location("policy_rights_test", os.path.join(HERE, "..", "..", "policy.py"))
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)

ROLES = {"admin": "admin", "teacher": "editor", "alice": "editor", "bob": "user", "carol": "editor"}


class Rights(unittest.TestCase):
    def setUp(self):
        if os.path.exists(policy.POLICY):
            os.remove(policy.POLICY)
        policy._cache.update(mtime=None, data={"users": {}})
        policy.save({"users": {u: {"role": r} for u, r in ROLES.items()}, "entries_written": True})

    def as_(self, who, body=None, lab="/class/net.yaml"):
        return types.SimpleNamespace(user={"username": who, "role": ROLES[who], "lab": lab}, body=body or {}, q={})

    def set_(self, who, body, lab="/class/net.yaml"):
        return policy.rights_set(self.as_(who, body, lab))

    def refused(self, who, method, path):
        ok, why = policy.decide(who, "/", "1", method, path, None)
        return None if ok else why

    def test_a_lab_with_no_list_is_used_as_before(self):
        for who in ROLES:
            self.assertIsNone(policy.lab_level(who, "/class/net.yaml"))
            self.assertTrue(policy.folder_ok(who, "/", "/class/net.yaml")[0])
        self.assertIsNone(self.refused("alice", "PUT", "/api/labs/class/net.yaml/nodes/1"))

    def test_the_first_list_makes_its_maker_the_owner_and_each_level_holds(self):
        got = self.set_("teacher", {"everyone": "none", "users": {"alice": "run", "carol": "view", "bob": "edit"}})
        self.assertEqual((got["owner"], got["level"], got["manage"]), ("teacher", "admin", True))
        lab = "/api/labs/class/net.yaml"
        # alice runs it, never changes it
        self.assertIsNone(self.refused("alice", "GET", lab + "/topology"))
        self.assertIsNone(self.refused("alice", "GET", lab + "/nodes/1/start"))
        self.assertIsNone(self.refused("alice", "POST", lab + "/nodes/start"))
        self.assertEqual(self.refused("alice", "PUT", lab + "/nodes/1"), "you can run this lab, not change it")
        self.assertEqual(self.refused("alice", "POST", lab), "you can run this lab, not change it")   # rename, move, trash
        # carol looks only
        self.assertIsNone(self.refused("carol", "GET", lab + "/topology"))
        self.assertEqual(self.refused("carol", "POST", lab + "/nodes/2/start"), "you can only look at this lab")
        self.assertEqual(self.refused("carol", "GET", lab + "/nodes/start"), "you can only look at this lab")   # the API's start is a GET
        # the role is the ceiling: "edit" never lets a "user" change it
        self.assertEqual(self.refused("bob", "PUT", lab + "/nodes/1"), "your role can run labs but not change them")
        # an account not on it: not shared, not listed, not opened
        policy.save(dict(policy.load(), users={**policy.load()["users"], "dave": {"role": "editor"}}))
        self.assertEqual(policy.folder_ok("dave", "/", "/class/net.yaml"), (False, "this lab is not shared with you"))
        self.assertEqual(self.refused("dave", "GET", lab + "/topology"), "this lab is not shared with you")
        self.assertTrue(policy.folder_ok("dave", "/", "/class/free.yaml")[0])               # another lab: as before
        self.assertTrue(policy.folder_ok("dave", "/", "/class")[0])                         # its folder: as before
        # an administrator is never limited
        self.assertIsNone(policy.lab_level("admin", "/class/net.yaml"))
        self.assertIsNone(self.refused("admin", "DELETE", lab))

    def test_a_dotted_or_doubled_path_is_the_same_lab(self):
        self.set_("teacher", {"everyone": "none", "users": {}})
        for p in ("/api/labs/class/../class/net.yaml/topology", "/api/labs//class/net.yaml/nodes"):
            self.assertEqual(self.refused("alice", "GET", p), "this lab is not shared with you", p)

    def test_who_may_change_the_list(self):
        self.set_("teacher", {"everyone": "view", "users": {"alice": "admin", "carol": "edit"}})
        with self.assertRaises(fake.Fail) as e:
            self.set_("carol", {"everyone": "run", "users": {}})                           # edit is not admin
        self.assertEqual(e.exception.msg, "only this lab's owner and its admins choose who uses it")
        with self.assertRaises(fake.Fail) as e:
            self.set_("alice", {"everyone": "run", "users": {"carol": "edit"}})             # alice would lock herself out
        self.assertIn("keep yourself as an admin", e.exception.msg)
        got = self.set_("alice", {"everyone": "run", "users": {"alice": "admin", "teacher": "none"}})
        self.assertEqual((got["owner"], got["users"]), ("teacher", {"alice": "admin"}))  # the owner stays; never listed under itself
        self.assertEqual(policy.lab_level("teacher", "/class/net.yaml"), "admin")
        self.assertFalse(self.set_("admin", {"clear": True})["listed"])                    # an administrator takes it away
        self.assertIsNone(policy.lab_level("carol", "/class/net.yaml"))

    def test_a_user_role_never_manages_and_bad_input_is_said(self):
        with self.assertRaises(fake.Fail):
            self.set_("bob", {"everyone": "none"})
        for body, said in (({"everyone": "admin"}, "everyone must be"), ({"users": {"zed": "run"}}, "there is no account zed"),
                           ({"users": {"alice": "boss"}}, "the level of alice must be")):
            with self.assertRaises(fake.Fail) as e:
                self.set_("teacher", body)
            self.assertIn(said, e.exception.msg)
        self.assertNotIn("labs", policy.load())                                           # nothing half written

    def test_a_deleted_account_leaves_every_list(self):
        self.set_("teacher", {"everyone": "none", "users": {"alice": "run"}})
        import threading
        with patch.object(fake, "lock", threading.Lock(), create=True), patch.object(fake, "tokens", {}, create=True), \
                patch.object(fake, "save_state", lambda: None, create=True), patch.object(fake, "captures", {}, create=True):
            policy.forget_account("alice")
        self.assertEqual(policy.lab_rights("a" * 32)["users"], {})
        with patch.object(fake, "lock", threading.Lock(), create=True), patch.object(fake, "tokens", {}, create=True), \
                patch.object(fake, "save_state", lambda: None, create=True), patch.object(fake, "captures", {}, create=True):
            policy.forget_account("teacher")                   # the owner deleted: a name made again owns nothing
        self.assertIsNone(policy.lab_rights("a" * 32)["owner"])
        self.assertEqual(policy.lab_level("teacher", "/class/net.yaml"), "none")

    def test_a_lab_named_in_the_body_is_judged_too(self):
        """Review of step 2, item 8: a clone or export names its lab in the body, not the path."""
        self.set_("teacher", {"everyone": "none", "users": {"alice": "view"}})
        self.assertEqual(policy.decide("carol", "/", "1", "POST", "/api/labs", ["/class/net.yaml", "/mine/copy.yaml"]),
                         (False, "this lab is not shared with you"))
        self.assertTrue(policy.decide("alice", "/", "1", "POST", "/api/labs", ["/class/net.yaml", "/mine/copy.yaml"])[0])
        self.assertTrue(policy.decide("carol", "/", "1", "POST", "/api/labs", ["/class/free.yaml", "/folder"])[0])

    def test_the_list_follows_the_lab_by_its_id(self):
        self.set_("teacher", {"everyone": "none", "users": {}})
        IDS["/elsewhere/renamed.yaml"] = "a" * 32
        try:
            self.assertEqual(policy.lab_level("alice", "/elsewhere/renamed.yaml"), "none")
        finally:
            del IDS["/elsewhere/renamed.yaml"]

    def test_a_damaged_labs_part_is_no_list_and_is_written_again(self):
        d = policy.load()
        d["labs"] = ["not", "a", "map"]
        policy.save(d)
        self.assertIsNone(policy.lab_level("alice", "/class/net.yaml"))
        self.assertTrue(policy.folder_ok("alice", "/", "/class/net.yaml")[0])
        self.assertEqual(self.set_("teacher", {"everyone": "none", "users": {}})["owner"], "teacher")
        self.assertEqual(policy.lab_level("alice", "/class/net.yaml"), "none")

    def test_a_damaged_entry_never_lets_more_through(self):
        d = policy.load()
        d["labs"] = {"a" * 32: {"owner": "teacher", "everyone": "everything", "users": ["alice"]}}
        policy.save(d)
        self.assertEqual(policy.lab_level("alice", "/class/net.yaml"), "none")


class OpenLab(unittest.TestCase):
    """The dispatcher's part: the open lab's level reaches need_lab and the edit check; a route about another lab or a
    folder (labs.may_change) judges its own lab instead."""
    def test_need_lab_and_can_edit(self):
        spec = importlib.util.spec_from_file_location("rights_core", os.path.join(HERE, "..", "..", "core.py"))
        core = importlib.util.module_from_spec(spec)
        with patch("os.makedirs"):
            spec.loader.exec_module(core)
        viewer = {"username": "carol", "role": "editor", "lab": "/x.yaml", "lab_level": "view", "lab_say": "you can only look at this lab",
                  "lab_look_only": True}
        with self.assertRaises(core.Fail):
            core.need_lab(viewer)
        self.assertEqual(core.need_lab(dict(viewer, lab_look_only=None)), "/x.yaml")
        with open(os.path.join(HERE, "..", "..", "live.py"), encoding="utf-8") as f:
            live_src = f.read()
        start = live_src.index("def can_edit(user):")
        ns = {"Fail": core.Fail}
        exec(live_src[start:live_src.index("\n\n\n", start)], ns)
        with self.assertRaises(core.Fail) as e:
            ns["can_edit"](dict(viewer, lab_level="run", lab_say="you can run this lab, not change it"))
        self.assertEqual(e.exception.msg, "you can run this lab, not change it")
        ns["can_edit"](dict(viewer, lab_level=None))                     # labs.may_change: the role's rule alone
        runner = dict(viewer, lab_level="run", lab_say="you can run this lab, not change it", lab_look_only=None)
        with self.assertRaises(core.Fail):
            core.open_lab_gate("POST", "/configs/save", runner)            # the open lab's own change
        core.open_lab_gate("POST", "/topology/import", runner)              # a lab made elsewhere: judged on its own list
        core.open_lab_gate("GET", "/configs/save", runner)
        core.open_lab_gate("POST", "/configs/save", dict(runner, lab_level=None))


if __name__ == "__main__":
    unittest.main()

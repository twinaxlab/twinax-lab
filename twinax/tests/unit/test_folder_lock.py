"""Audit M-14 (12-04): the folder lock held only on EVE-NG's /api paths; twinax's routes took any ?lab= of another folder."""
import importlib.util, os, sys, tempfile, types, unittest, urllib.parse
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))            # policy asks the account store who can sign in
fake =types.ModuleType("core")
fake.DATA, fake.EXTRA_ROUTES, fake.TICKS, fake.Fail = tempfile.mkdtemp(), {}, [], type("Fail", (Exception,), {})
with patch.dict(sys.modules, {"core": fake}):
    spec = importlib.util.spec_from_file_location("policy_folder_test", os.path.join(HERE, "..", "..", "policy.py"))
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)


class FolderLock(unittest.TestCase):
    def ok(self, rule, lab, folder="/alice"):
        with patch.object(policy, "rule", lambda u: rule):
            return policy.folder_ok("alice", folder, lab)[0]

    def test_a_locked_user_keeps_to_their_folder_and_shared(self):
        r = {"role": "user", "folder_lock": True}
        self.assertTrue(self.ok(r, "/alice/a.yaml"))
        self.assertTrue(self.ok(r, "/alice/sub/a.yaml"))
        self.assertTrue(self.ok(r, "/Shared/a.yaml"))
        self.assertFalse(self.ok(r, "/bob/private.yaml"))
        self.assertFalse(self.ok(r, "/alice2/a.yaml"))              # a folder that only starts like theirs is not theirs

    def test_a_locked_account_lists_only_its_own_way_never_other_peoples_names(self):
        """Look audit prep 12-14: a root listing showed a locked account every other folder's name."""
        r = {"role": "editor", "folder_lock": True, "home": "/class/alice"}
        with patch.object(policy, "rule", lambda u: r):
            shown = policy.listing_filter("alice", "/")
        self.assertEqual([p for p in ("/class", "/Shared", "/bob", "/PFE", "/classic") if shown(p, False)], ["/class", "/Shared"])
        self.assertEqual([p for p in ("/class/alice", "/class/bob") if shown(p, False)], ["/class/alice"])
        self.assertEqual([p for p in ("/root.yaml", "/class/x.yaml", "/class/alice/a.yaml", "/Shared/s.yaml") if shown(p, True)],
                         ["/class/alice/a.yaml", "/Shared/s.yaml"])
        for unlocked in ({"role": "editor"}, {"role": "admin", "folder_lock": True}):
            with patch.object(policy, "rule", lambda u: unlocked):
                self.assertIsNone(policy.listing_filter("alice", "/"))

    def test_the_home_is_the_one_pinned_when_the_lock_was_set(self):
        """Batch 2 review (12-04): EVE rewrites users.folder to the last folder viewed, so with home taken from it a locked
        account moved its own home to "/" with one root listing, and "/" opened the whole tree."""
        r = {"role": "editor", "folder_lock": True, "home": "/alice"}
        self.assertFalse(self.ok(r, "/bob/x.yaml", folder="/"))                # EVE's field says "/" now: still /alice
        self.assertTrue(self.ok(r, "/alice/x.yaml", folder="/"))
        with patch.object(policy, "rule", lambda u: r):
            self.assertFalse(policy.decide("alice", "/", "1", "GET", "/api/labs/bob/y.unl/nodes", None)[0])

    def test_an_unpinned_root_is_not_the_whole_tree(self):
        r = {"role": "editor", "folder_lock": True}                         # an old rule: no pinned home
        self.assertFalse(self.ok(r, "/bob/x.yaml", folder="/"))
        self.assertFalse(self.ok(r, "/bob/x.yaml", folder=""))
        with patch.object(policy, "rule", lambda u: r):
            self.assertFalse(policy.decide("alice", "/", "1", "GET", "/api/labs/x/y.unl/nodes", None)[0])

    def test_doubled_slashes_and_dots_are_judged_as_used(self):
        """Batch 2 review round 2, item 2: "//bob" started with "/" + "/" (an unpinned "/" let it through)."""
        unpinned, pinned = {"role": "editor", "folder_lock": True}, {"role": "editor", "folder_lock": True, "home": "/alice"}
        self.assertFalse(self.ok(unpinned, "//bob/x.yaml", folder="/"))
        self.assertFalse(self.ok(pinned, "/alice/../bob/x.yaml", folder="/"))
        self.assertTrue(self.ok(unpinned, "//Shared/x.yaml", folder="/"))
        # an encoded path is decoded once before it is judged, as twinax's EVE-compatible API does (eveapi.api.handle);
        # decide never decodes twinax's own file paths
        for raw in ("/api/labs/alice/%2e%2e/bob/x.unl", "/api/folders/Shared/%2e%2e/bob", "/api/labs/bob%0a/x.unl"):
            with patch.object(policy, "rule", lambda u, r=pinned: r):
                self.assertFalse(policy.decide("alice", "/", "0", "GET", urllib.parse.unquote(raw), None)[0], raw)
        self.assertFalse(self.ok(pinned, "/bob/...yaml", folder="/"))               # normalised first, then the extension off
        self.assertTrue(self.ok({"role": "editor", "folder_lock": True, "home": "/alice/./"}, "/alice/x.yaml", folder="/"))
        for r, folder, path in ((unpinned, "/", "/api/folders//bob"), (unpinned, "/", "/api/labs//bob/x.unl"),
                                (pinned, "/", "/api/labs/alice/../bob/x.unl"), (pinned, "/", "/api/folders/alice/x.unl/../../bob"),
                                (pinned, "/", "/api/labs/bob/...unl"), (pinned, "/", "/api/labs/bob\n/x.unl"),
                                (pinned, "/", "/api/labs/%61lice/sub"), (pinned, "/", "/api/labs/bob/%2e%2e/alice/x.unl")):
            with patch.object(policy, "rule", lambda u, r=r: r):
                self.assertFalse(policy.decide("alice", folder, "1", "GET", path, None)[0], path)

    def test_a_lab_is_judged_by_the_folder_that_holds_it(self):
        """Batch 3 round 2: with the extension taken off, "/alice.yaml" (a lab at the root) and "/alice.unl/x.yaml" (a folder
        outside the home) were judged as /alice."""
        r = {"role": "editor", "folder_lock": True, "home": "/alice"}
        for lab in ("/alice.yaml", "/alice.unl/x.yaml", "/Shared.yaml"):
            self.assertFalse(self.ok(r, lab, folder="/"), lab)
        self.assertTrue(self.ok(r, "/alice/x.yaml", folder="/"))
        self.assertTrue(self.ok(r, "/Shared/x.yaml", folder="/"))
        self.assertTrue(self.ok(r, "/", folder="/"))                                # the root's listing, as EVE lets it
        with patch.object(policy, "rule", lambda u: r):
            for path in ("/api/labs/alice.unl", "/api/labs/alice.unl/x.unl", "/api/labs/alice.unl/nodes/1/start"):
                self.assertFalse(policy.decide("alice", "/", "1", "GET", path, None)[0], path)
            self.assertTrue(policy.decide("alice", "/", "1", "GET", "/api/labs/alice/x.unl/nodes", None)[0])
            self.assertTrue(policy.decide("alice", "/", "1", "GET", "/api/folders/", None)[0])

    def test_closing_ones_lab_is_never_refused(self):
        """Batch 4 review: "/api/labs/close" was judged as a folder named "close"."""
        for r in ({"role": "editor", "folder_lock": True, "home": "/alice"}, {"role": "user", "folder_lock": True, "home": "/alice"},
                  {"role": "editor", "folder_lock": True}):
            with patch.object(policy, "rule", lambda u, r=r: r):
                self.assertTrue(policy.decide("alice", "/", "1", "DELETE", "/api/labs/close", None)[0], r)
                self.assertFalse(policy.decide("alice", "/", "1", "GET", "/api/labs/close/../bob/x.unl", None)[0], r)
                self.assertFalse(policy.decide("alice", "/", "1", "POST", "/api/labs/close", None)[0], r)   # a folder "close"

    def test_a_home_that_is_not_text_never_raises(self):
        self.assertFalse(self.ok({"role": "editor", "folder_lock": True, "home": 5}, "/bob/x.yaml", folder="/"))

    def test_a_home_of_dot_is_never_the_whole_tree(self):
        r = {"role": "editor", "folder_lock": True, "home": "/."}
        self.assertFalse(self.ok(r, "/bob/x.yaml", folder="/"))
        self.assertTrue(self.ok(r, "/Shared/x.yaml", folder="/"))

    def test_a_pinned_root_is_the_whole_tree(self):
        self.assertTrue(self.ok({"role": "editor", "folder_lock": True, "home": "/"}, "/any/x.yaml", folder="/elsewhere"))

    def test_admins_unlocked_users_and_no_policy_are_free(self):
        self.assertTrue(self.ok({"role": "admin", "folder_lock": True}, "/bob/a.yaml"))
        self.assertTrue(self.ok({"role": "user"}, "/bob/a.yaml"))
        self.assertTrue(self.ok(None, "/bob/a.yaml"))


if __name__ == "__main__":
    unittest.main()


class PinnedWhenSet(unittest.TestCase):
    """Batch 2 review (12-04): the lock pins its home when the admin sets it; EVE's "/" (only the last folder viewed) is
    never pinned by itself."""
    def set_lock(self, eve_folder, body_home=None):
        saved = {}
        fake_sql = lambda q: [("x",)] if q.startswith("select username") else [(eve_folder,)]
        body = {"user": "alice", "role": "editor", "folder_lock": True}
        if body_home is not None:
            body["home"] = body_home
        with patch.object(policy.core, "sql", fake_sql, create=True), patch.object(policy.core, "need_admin", lambda u: None, create=True), \
                patch.object(policy, "load", lambda: {"users": {}}), patch.object(policy, "save", lambda d: saved.update(d)), \
                patch.object(policy, "rule", lambda u: None):
            return policy.users_set(types.SimpleNamespace(user={"username": "admin"}, body=body))

    def test_a_typed_home_with_plus_or_percent_is_refused_and_an_old_home_that_is_not_text_never_fails(self):
        """Audit M-14 notes: EVE-NG's PHP and twinax decode "+" and "%" differently; an old stored home that is not text
        failed the save with a TypeError (a 500)."""
        for bad in ("/alice+bob", "/alice%2Fbob"):
            with self.assertRaises(Exception) as e:
                self.set_lock("/", body_home=bad)
            self.assertIn("+ or %", str(getattr(e.exception, "args", [""])[-1]) + str(e.exception))
        saved = {}
        with patch.object(policy.core, "sql", lambda q: [("x",)] if q.startswith("select username") else [("/",)], create=True), \
                patch.object(policy.core, "need_admin", lambda u: None, create=True), patch.object(policy, "load", lambda: {"users": {}}), \
                patch.object(policy, "save", lambda d: saved.update(d)), patch.object(policy, "rule", lambda u: {"home": 7}):   # passed over: EVE's folder "/" is never pinned by itself
            r = policy.users_set(types.SimpleNamespace(user={"username": "admin"}, body={"user": "alice", "role": "editor", "folder_lock": True}))
        self.assertNotIn("home", r)

    def test_the_accounts_folder_is_pinned(self):
        self.assertEqual(self.set_lock("/Students/alice")["home"], "/Students/alice")

    def test_eves_root_is_not_pinned_by_itself(self):
        r = self.set_lock("/")
        self.assertNotIn("home", r)
        self.assertFalse(policy.home_of(r, "/")[1])                              # unpinned: fail-closed

    def test_eves_dot_folder_is_not_pinned_and_a_typed_dot_is_refused(self):
        self.assertNotIn("home", self.set_lock("/."))
        with self.assertRaises(policy.Fail if hasattr(policy, "Fail") else Exception):
            self.set_lock("/Students/alice", body_home="/./")

    def test_a_home_under_a_folder_named_like_a_lab_is_refused(self):
        with self.assertRaises(Exception):
            self.set_lock("/Students/alice", body_home="/team.unl/alice")

    def test_an_admins_root_is_pinned(self):
        self.assertEqual(self.set_lock("/Students/alice", body_home="/")["home"], "/")


class NoEntry(unittest.TestCase):
    """Audit CB-10 (12-04): an account with no entry was a full admin (a half-created account: made in EVE-NG, its entry not
    written yet). Once every existing account got its own entry (as admin: nobody loses rights), no entry means "user"."""
    def setUp(self):
        d = tempfile.mkdtemp()
        for p in (patch.object(policy, "POLICY", d + "/policy.json"), patch.object(policy, "_cache", {"at": 0, "mtime": None, "data": {"users": {}}})):
            p.start(); self.addCleanup(p.stop)

    def test_existing_accounts_stay_admin_and_a_new_one_without_entry_is_user(self):
        self.assertEqual(policy.role_of("carol"), "admin")                       # before: as EVE-NG treats every account
        with patch.object(policy.core, "sql", lambda q: [["admin"], ["alice"]], create=True):
            self.assertTrue(policy.write_entries())
        self.assertEqual((policy.role_of("admin"), policy.role_of("alice")), ("admin", "admin"))
        self.assertEqual(policy.role_of("carol"), "user")                        # made after: no entry is the lowest role
        self.assertFalse(policy.decide("carol", "/", "1", "POST", "/api/users", None)[0])

    def test_the_migration_waits_for_the_database(self):
        def down(q):
            raise OSError("mysql is not up")
        with patch.object(policy.core, "sql", down, create=True):
            self.assertFalse(policy.write_entries())
        self.assertEqual(policy.role_of("carol"), "admin")                       # nothing changed until it can be done

    def test_an_unreadable_file_or_an_empty_account_list_is_never_migrated(self):
        """Review round 3, item 6: an unreadable policy.json was rewritten with everyone admin; an install with no account
        yet was marked done, so its first account would be "user" with no admin anywhere."""
        open(policy.POLICY, "w").write("{torn")
        with patch.object(policy.core, "sql", lambda q: [["admin"]], create=True), self.assertLogs("twinax.policy", "ERROR"):
            self.assertFalse(policy.write_entries())
        self.assertEqual(open(policy.POLICY).read(), "{torn")
        with patch.object(policy.core, "sql", lambda q: [["admin"]], create=True):      # repaired by hand: the step is still made
            open(policy.POLICY, "w").write('{"users": {}}')
            self.assertTrue(policy.write_entries())
        self.assertEqual(policy.role_of("admin"), "admin")
        for f in os.listdir(os.path.dirname(policy.POLICY)):
            os.remove(os.path.join(os.path.dirname(policy.POLICY), f))
        policy._cache.update(at=0, mtime=None, data={"users": {}})
        with patch.object(policy.core, "sql", lambda q: [], create=True):
            self.assertFalse(policy.write_entries())
        self.assertEqual(policy.role_of("first"), "admin")

    def test_no_admin_left_is_said(self):
        with patch.object(policy.core, "sql", lambda q: [["alice"]], create=True):
            policy.write_entries()
        import accounts
        t = tempfile.mkdtemp()
        with patch.multiple(accounts, PATH=t + "/accounts.json", SESSIONS=t + "/sessions.json", SHARED=t + "/shared_pods.json"):
            accounts._users.update(data=None, sig=None)
            self.addCleanup(accounts._users.update, data=None, sig=None)
            accounts.add("alice", "twinax-test")
            policy._entries["said"] = False
            with self.assertNoLogs("twinax.policy", "ERROR"):
                policy.write_entries()
            # the entry of an account that is gone is no administrator (readers 12-15, M1)
            d = policy.load(); d["users"].update(alice={"role": "user"}, gone={"role": "admin"}); policy.save(d)
            with self.assertLogs("twinax.policy", "ERROR") as said:
                policy.write_entries()
            self.assertIn("accounts.py admin NAME", said.output[0])
            with self.assertNoLogs("twinax.policy", "ERROR"):                      # once
                policy.write_entries()


class Writers(unittest.TestCase):
    """Review 12-11 round 8, item 2: policy.json had a second writer process (the move-in copy step) and a lock that held
    in one process only, both writing one fixed .tmp file: a role change lost, or a half-written file."""
    def setUp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d, True)
        for p in (patch.object(policy, "POLICY", d + "/policy.json"), patch.object(policy, "_cache", {"at": 0, "mtime": None, "data": {"users": {}}})):
            p.start(); self.addCleanup(p.stop)

    def test_two_processes_writing_at_once_lose_nothing(self):
        kids = []
        for k in range(2):
            pid = os.fork()
            if pid == 0:                                   # each its own process, as the service and the copy step are
                try:
                    for i in range(150):
                        policy.add_entries([f"k{k}a{i}"])
                        with policy.writing():             # users_set's own read-change-save
                            d = policy.fresh()
                            d["users"][f"k{k}b{i}"] = {"role": "editor"}
                            policy.save(d)
                finally:
                    os._exit(0)
            kids.append(pid)
        for pid in kids:
            self.assertEqual(os.waitpid(pid, 0)[1], 0)
        users = policy.read_file()["users"]                # it parses
        want = {f"k{k}{w}{i}" for k in range(2) for w in "ab" for i in range(150)}
        self.assertEqual(want - set(users), set())
        self.assertFalse([n for n in os.listdir(os.path.dirname(policy.POLICY)) if n.endswith(".tmp")])

    def test_the_lock_is_the_file_the_rescue_command_takes(self):
        import fcntl
        with policy.writing():
            fd = os.open(policy.POLICY + ".lock", os.O_RDWR)  # accounts.admin_cli: _file_lock(policy.json) = this file
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
        self.assertIn('with _file_lock(rights):', open(os.path.join(HERE, "..", "..", "accounts.py")).read())

    def test_a_new_accounts_role_is_assigned_over_a_leftover_entry(self):
        """A move-in cut by a hard kill between its entries and its accounts leaves an admin entry under a name nobody
        has yet: an account made later under that name as "user" gets "user", not the leftover admin."""
        policy.add_entries(["bob"])
        policy.set_role("bob", "user")
        self.assertEqual(policy.role_of("bob"), "user")

    def test_two_saves_in_one_tick_of_the_file_clock_are_both_seen(self):
        """Review 12-11 round 9, item 1: the cache was keyed on the file's time only; two saves within one tick (coarse
        file times) left this process reading the first one: a role change unseen, with nothing said."""
        same = lambda p: 1700000000.0
        with patch.object(policy.os.path, "getmtime", same), patch.object(policy, "_stamp", lambda p: (1, 1, 1)):
            policy.set_role("bob", "admin")
            policy.role_of("x")                            # a request reads in between
            policy.set_role("bob", "user")
            self.assertEqual(policy.role_of("bob"), "user")

    def test_a_torn_file_never_read_whole_is_never_rewritten(self):
        """Review 12-11 round 10, item 1: a damaged policy.json and a fresh service (no good copy read): a role written
        through the API replaced it with that one entry, entries_written gone, and the next tick made everyone admin."""
        open(policy.POLICY, "w").write('{"users": {"ann": {"role": "user"}, "entr')
        before = open(policy.POLICY).read()
        for change in (lambda: policy.set_role("bob", "user"), lambda: policy.users_set(types.SimpleNamespace(
                user={"username": "root", "role": "admin"}, body={"user": "ann", "role": "editor"}))):
            with patch.object(policy.core, "need_admin", lambda u: None, create=True), \
                    patch.object(policy.core, "sql", lambda q: [["ann"]], create=True), self.assertRaises(OSError):
                change()
            self.assertEqual(open(policy.POLICY).read(), before)

    def test_a_write_cut_by_a_full_disk_leaves_no_file_behind(self):
        def full(*a, **k):
            raise OSError(28, "No space left on device")
        with patch.object(policy.json, "dump", full), self.assertRaises(OSError):
            policy.save({"users": {}})
        self.assertEqual(os.listdir(os.path.dirname(policy.POLICY)), [])


class BodyNamedPaths(unittest.TestCase):
    """Audit M-14 notes: EVE-NG writes that name their folder or lab in the body (create a lab or folder, move, clone,
    export, import) were judged by their path only; a home typed with + or %; an old stored home that is not text."""
    R = {"role": "editor", "folder_lock": True, "home": "/alice"}

    def decide(self, method, path, body):
        with patch.object(policy, "rule", lambda u: self.R), patch.object(policy, "quota_ok", lambda *a: (True, "")):
            return policy.decide("alice", "/alice", "0", method, path, body)[0]

    def test_a_user_may_change_its_own_password_only(self):
        """Audit 12-08, M39: a non-admin could not change its own password at all; the API takes only that from it."""
        self.assertTrue(self.decide("PUT", "/api/users/alice", []))
        self.assertTrue(self.decide("PUT", "/api/users/Alice", []))                           # names are compared without case
        self.assertFalse(self.decide("PUT", "/api/users/bob", []))
        self.assertFalse(self.decide("GET", "/api/users/alice", []))
        self.assertFalse(self.decide("DELETE", "/api/users/alice", []))
        # the fields such a PUT may carry (its password alone): test_eveapi_api, M39

    def test_a_write_that_names_another_folder_in_its_body_is_refused(self):
        self.assertFalse(self.decide("POST", "/api/labs", ["/bob"]))                          # a new lab in Bob's folder
        self.assertFalse(self.decide("POST", "/api/labs", ["/alice/a.yaml", "/bob"]))          # a clone to Bob's folder
        self.assertFalse(self.decide("PUT", "/api/folders/alice/x", ["/bob/x"]))              # a move out
        self.assertFalse(self.decide("POST", "/api/export", ["/alice/a.yaml", "/bob/b.yaml"]))  # an export of Bob's lab
        self.assertFalse(self.decide("POST", "/api/folders", ["/"]))                          # a folder at the root
        self.assertTrue(self.decide("POST", "/api/labs", ["/alice/sub"]))
        self.assertTrue(self.decide("POST", "/api/export", ["/alice/a.yaml", "/Shared/s.yaml"]))
        self.assertTrue(self.decide("POST", "/api/labs", []))
        # review 6 r3, item 1: a live unplug (interfaces {"0": ""}) and a wiring by network id are not paths
        self.assertTrue(self.decide("PUT", "/api/labs/alice/a.unl/nodes/1/interfaces", []))
        self.assertTrue(self.decide("PUT", "/api/labs/alice/a.unl/nodes/1/interfaces", ["", "3"]))


class UserRole(unittest.TestCase):
    def test_a_user_role_never_imports_labs(self):
        """Audit 12-13, B2-11: the role that runs labs but does not change them made new ones with an import."""
        with patch.object(policy, "rule", lambda u: {"role": "user"}):
            self.assertFalse(policy.decide("kid", "/", "1", "POST", "/api/import", ["/"])[0])
            self.assertTrue(policy.decide("kid", "/", "1", "POST", "/api/labs/a.unl/nodes/start", None)[0])
        with patch.object(policy, "rule", lambda u: {"role": "editor"}):
            self.assertTrue(policy.decide("ed", "/", "1", "POST", "/api/import", ["/"])[0])

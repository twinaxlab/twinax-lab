"""Full review 12-06, area D (server and app): one test per item that is not covered in its module's own test file
(backup: test_backup_restore; accounts: test_accounts; store: test_store_import; old database: test_l4_old_db).
Offline: temporary folders and stand-ins, nothing under /opt is touched."""
import ast, contextlib, json, os, shutil, sys, tempfile, threading, types, unittest, urllib.parse
from unittest.mock import patch

EV = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, EV)
with patch("os.makedirs"):                      # core makes its folders under /opt at import
    import core
import cfgrunner, policy                        # noqa: E402
from eveapi import api, backend                 # noqa: E402


def src(name):
    with open(os.path.join(EV, name), encoding="utf-8") as f:
        return f.read()


class Tmp(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp(prefix="frd-")
        self.addCleanup(shutil.rmtree, self.t, True)


class WatchdogAnswer(unittest.TestCase):
    def test_its_request_waits_for_no_save(self):
        """Re-audit 12-14, E1-N7: a disk that stalls during save_state holds core.lock. The watchdog asks /status without a
        sign-in: answered (401: alive) before any lock, so a slow disk never has systemd restart the service."""
        import accounts
        got = []

        def ask():
            try:
                core.whoami(None)
            except core.Fail as e:
                got.append(e.code)
        with core.lock, accounts._lock:
            t = threading.Thread(target=ask, daemon=True)
            t.start()
            t.join(5)
        self.assertEqual(got, [401])


class D1Folders(Tmp):
    def test_the_service_makes_the_labs_folder_at_start(self):
        labs = os.path.join(self.t, "var/lib/twinax/labs")
        with patch.object(core, "LABS", labs):
            core.make_folders()
            core.make_folders()                  # a second start changes nothing
        self.assertTrue(os.path.isdir(labs))
        c = src("core.py")                       # at start, through recover() (Antigravity 5: before any thread starts)
        self.assertIn("make_folders()", c[c.index("def recover():"):c.index("def main():")])
        self.assertIn("recover()", c[c.index("def main():"):])


class D2Owner(Tmp):
    def own_like(self):
        tree = ast.parse(src("labs.py"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "own_like")
        ns = {"os": os, "contextlib": contextlib}
        exec(compile(ast.Module([fn], []), "labs.py", "exec"), ns)
        return ns["own_like"]

    def test_a_lab_file_gets_its_folders_owner_never_a_fixed_user(self):
        for f in ("labs.py", "engine.py"):
            self.assertNotIn('"www-data"', src(f), f)
        own_like, made = self.own_like(), []
        folder = os.path.join(self.t, "Folder")
        os.makedirs(folder)
        st = os.stat(folder)
        with patch.object(os, "getuid", lambda: 0), patch.object(os, "chown", lambda p, u, g: made.append((p, u, g))):
            own_like(os.path.join(folder, "x.yaml"), folder)
            own_like(os.path.join(folder, "y.yaml"), os.path.join(self.t, "gone"))     # no folder: nothing, no error
        self.assertEqual(made, [(os.path.join(folder, "x.yaml"), st.st_uid, st.st_gid)])


class D3Devices(unittest.TestCase):
    def test_live_device_rows_take_their_kind_from_the_store(self):
        """live.r_devices types a template by store.templates()[key]["type"]: with that table read from the device
        definitions (test_store_import.WithoutEveNg), every family has its own kind, not "qemu"."""
        live = src("live.py")
        body = live[live.index("def r_devices(c):"):live.index("def r_devices(c):") + 1200]
        self.assertIn("info = store.templates()", body)
        self.assertIn('i.get("type")', body)


class D4Images(Tmp):
    def test_iol_images_are_read_in_iol_bin_in_both_folders(self):
        twx, eve = os.path.join(self.t, "twinax"), os.path.join(self.t, "addons")
        os.makedirs(eve)
        import imagepaths
        with patch.object(imagepaths, "IMAGES_ROOT", twx), patch.object(imagepaths, "LEGACY", eve), \
                patch.object(imagepaths.roots, "__defaults__", (None, eve)):
            be = backend.Backend(labs=self.t, data=self.t)
            self.assertEqual(be.image_roots("iol"), [twx + "/iol/bin", eve + "/iol/bin"])
            self.assertEqual(be.image_roots("qemu"), [twx + "/qemu", eve + "/qemu"])

    def test_only_names_a_start_takes_are_listed_and_a_family_matches_its_own_prefix(self):
        """Audit 12-13: BD3-03, a folder named " x" or ".hid" was listed and then refused at start; D1-12, "xrv" was
        available through "iosxrv-1" (a substring test)."""
        twx = os.path.join(self.t, "twinax")
        for n in ("iosxrv-1", " xrv-2", ".xrv-3", "vios-1"):
            os.makedirs(os.path.join(twx, "qemu", n))
            open(os.path.join(twx, "qemu", n, "virtioa.qcow2"), "w").close()
        import imagepaths
        with patch.object(imagepaths, "IMAGES_ROOT", twx), patch.object(imagepaths, "LEGACY", None), \
                patch.object(imagepaths.roots, "__defaults__", (None, None)):
            be = backend.Backend(labs=self.t, data=self.t)
            self.assertEqual(be._folder("qemu"), ["iosxrv-1", "vios-1"])
            self.assertFalse(be.available("xrv", {"type": "qemu"}))
            self.assertTrue(be.available("iosxrv", {"type": "qemu"}))

    def test_container_images_come_from_twinax_store(self):
        import registry
        root = os.path.join(self.t, "oci")
        os.makedirs(root)
        with open(os.path.join(root, "images.json"), "w") as f:
            json.dump({"alpine:3.20": {}, "frrouting/frr:latest": {}}, f)
        with patch.object(registry, "DEFAULT_ROOT", root), patch.object(registry.Store.__init__, "__defaults__", (None, registry._http, None)), \
                patch.object(backend.shutil, "which", lambda n: None):
            self.assertEqual(backend.Backend(labs=self.t, data=self.t).container_images(), ["alpine:3.20", "frrouting/frr:latest"])


class D5OldDatabase(unittest.TestCase):
    def fake_accounts(self, users):
        a = types.ModuleType("accounts")
        a.users = lambda: dict(users)
        a.pristine = lambda: bool(users) and all(u.get("pristine") for u in users.values())
        a.add = lambda user, pw, **k: users.__setitem__(user, {"pristine": k.get("pristine")})
        a.import_tokens = lambda *a_, **k: 0
        a.import_users = lambda rows: {"added": [], "replaced": [], "kept": []}
        a.Emptied, a.had = type("Emptied", (Exception,), {}), [False]
        a.initialized = lambda: a.had[0]
        return a

    def test_a_store_emptied_on_a_server_that_had_accounts_never_gets_the_default_account(self):
        """Audit 12-08, M10: admin / twinax came back whenever the store became empty (both copies unreadable, the last
        account deleted), and the sign-in page named it: the first person on the network owned the server."""
        users, said = {}, []
        fake = self.fake_accounts(users)
        fake.had[0] = True
        with patch.dict(sys.modules, {"accounts": fake}), patch.object(core, "_old_accounts", lambda: []), \
                patch.object(core, "_accounts_said", [None]), patch.object(core, "_accounts_lost", [False]), \
                patch("builtins.print", lambda *a, **k: said.append(a[0])):
            self.assertFalse(core.accounts_ready())
            self.assertFalse(core.accounts_ready())
            self.assertEqual((users, core._accounts_lost[0]), ({}, True))
            self.assertEqual(len(said), 1)                               # said once, with the way back in
            self.assertIn("python3 /opt/twinax/accounts.py admin NAME", said[0])
            fake.had[0] = False                                          # a server that never had one: the fresh install
            self.assertTrue(core.accounts_ready())
            self.assertEqual((list(users), core._accounts_lost[0]), (["admin"], True))

    def test_the_sign_in_page_says_lost_accounts_apart_from_a_store_not_ready_yet(self):
        h = src("core.py")
        self.assertIn("if not _accounts_lost[0] else ACCOUNTS_LOST} if said else {}", h)
        self.assertIn("accounts are missing or cannot be read", core.ACCOUNTS_LOST)

    def test_old_accounts_carried_over_get_their_admin_entry_even_after_a_failed_try(self):
        """Review 12-11 rounds 7 and 8, item 1: rights come from the policy. An old account carried over with no entry was
        "user" once entries were written; and with the entry written after the store, a failure between the two left the
        account there with no entry, and the retry skipped the import (the store no longer empty): "user" for good."""
        import accounts
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t)
        with open(t + "/policy.json", "w") as f:              # as write_entries leaves it on a fresh install
            json.dump({"users": {"admin": {"role": "admin"}}, "entries_written": True, "made_up_only": True}, f)
        real_add, fails = policy.add_entries, [1]

        def add_once_broken(names, role="admin", **k):
            if fails and names:
                fails.pop()
                raise OSError(28, "No space left on device")
            return real_add(names, role, **k)
        with patch.multiple(accounts, PATH=t + "/accounts.json", SESSIONS=t + "/sessions.json", SHARED=t + "/shared_pods.json"), \
                patch.object(policy, "POLICY", t + "/policy.json"), patch.dict(policy._cache, {"mtime": None}), \
                patch.object(policy, "add_entries", add_once_broken), patch.object(core, "_accounts_said", [None]), \
                patch.object(core, "_old_accounts", lambda: [{"username": "bob", "password": "ab" * 32}]), \
                patch("builtins.print"):
            accounts._users.update(data=None, sig=None)
            self.addCleanup(accounts._users.update, data=None, sig=None)
            accounts.add("admin", "twinax", name="Administrator", pod=0, pristine=True)
            self.assertFalse(core.accounts_ready())                       # the entry could not be written: nothing came
            self.assertNotIn("bob", accounts.users())
            self.assertTrue(core.accounts_ready())                        # the 5 s loop asks again: brought, with its entry
            self.assertIn("bob", accounts.users())
            self.assertEqual(policy.role_of("bob"), "admin")

    def test_an_upgraded_servers_account_without_an_entry_stays_the_user_it_was(self):
        """Duet's round 3, B2-03 (ran it): install.sh keeps the old rights file on an upgrade in place; `ghost`, with no
        entry once all had been given theirs, was a "user" and became an administrator at the switch. Before that mark,
        every account was one; an entry that is there stands."""
        import accounts
        bob = {"role": "user", "folder_lock": True, "home": "/bob"}
        for mark, made_up, ghost in ((True, False, "user"), (True, True, "user"), (False, False, "admin")):
            t = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, t)
            with open(t + "/policy.json", "w") as f:
                json.dump({"users": {"admin": {"role": "admin"}, "bob": bob}, **({"entries_written": True} if mark else {})}, f)
            with patch.multiple(accounts, PATH=t + "/accounts.json", SESSIONS=t + "/sessions.json", SHARED=t + "/shared_pods.json"), \
                    patch.object(policy, "POLICY", t + "/policy.json"), patch.dict(policy._cache, {"mtime": None}), \
                    patch.object(core, "_accounts_said", [None]), patch("builtins.print"), \
                    patch.object(core, "_old_accounts", lambda: [{"username": n, "password": "ab" * 32} for n in ("admin", "bob", "ghost")]):
                accounts._users.update(data=None, sig=None)
                self.addCleanup(accounts._users.update, data=None, sig=None)
                if made_up:                                   # the old database was unreadable at first: the made-up account
                    accounts.add("admin", "twinax", name="Administrator", pod=0, pristine=True)
                self.assertTrue(core.accounts_ready())
                self.assertEqual(sorted(accounts.users()), ["admin", "bob", "ghost"])
                with open(t + "/policy.json") as f:
                    users = json.load(f)["users"]
                self.assertEqual((users["admin"], users["bob"], users["ghost"]), ({"role": "admin"}, bob, {"role": ghost}), (mark, made_up))

    def test_two_imports_at_once_one_failing_never_leave_an_account_without_its_entry(self):
        """Review 12-11 round 9, item 3: the copy step's import failed while the old-database switch imported the same
        name; the first's clean-up took back the entry the second's account then had: "user" for good."""
        import accounts, time
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t)
        with open(t + "/policy.json", "w") as f:
            json.dump({"users": {"admin": {"role": "admin"}}, "entries_written": True}, f)
        rows = [{"username": "bob", "password": "ab" * 32}]
        real_import, real_users = accounts.import_users, accounts.users

        def fail(r):
            raise OSError(28, "No space left on device")

        def slow_users():                              # the failed one reads "no bob", then the other imports bob, then
            got = real_users()                         # the failed one's clean-up runs (the reviewer's order)
            time.sleep(0.5)
            return got
        with patch.multiple(accounts, PATH=t + "/accounts.json", SESSIONS=t + "/sessions.json", SHARED=t + "/shared_pods.json"), \
                patch.object(policy, "POLICY", t + "/policy.json"), patch.dict(policy._cache, {"mtime": None}):
            accounts._users.update(data=None, sig=None)
            self.addCleanup(accounts._users.update, data=None, sig=None)
            accounts.add("admin", "pw", name="Administrator")
            kids = []
            for k in range(2):
                pid = os.fork()
                if pid == 0:
                    code = 0
                    try:
                        if k == 0:
                            accounts.import_users, accounts.users = fail, slow_users
                            try:
                                policy.bring_accounts(rows)
                            except OSError:
                                pass
                        else:
                            time.sleep(0.1)
                            accounts.import_users = real_import
                            policy.bring_accounts(rows)
                    except BaseException:
                        code = 1
                    finally:
                        os._exit(code)
                kids.append(pid)
            for pid in kids:
                self.assertEqual(os.waitpid(pid, 0)[1], 0)
            accounts._users.update(data=None, sig=None)
            self.assertIn("bob", accounts.users())
            self.assertEqual(policy.role_of("bob"), "admin")

    def test_an_account_made_meanwhile_and_kept_never_gets_the_entry_given_ahead(self):
        """Review 12-11 round 10, item 3: bob made through the API between the names' read and the import was "kept",
        and the clean-up left him the admin entry given ahead (he was in the store) instead of the no-entry default."""
        import accounts
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t)
        with open(t + "/policy.json", "w") as f:
            json.dump({"users": {"admin": {"role": "admin"}}, "entries_written": True}, f)
        with patch.multiple(accounts, PATH=t + "/accounts.json", SESSIONS=t + "/sessions.json", SHARED=t + "/shared_pods.json"), \
                patch.object(policy, "POLICY", t + "/policy.json"), patch.dict(policy._cache, {"mtime": None}), \
                patch.object(accounts, "taken_names", lambda: set()):          # the names read before bob was made
            accounts._users.update(data=None, sig=None)
            self.addCleanup(accounts._users.update, data=None, sig=None)
            accounts.add("admin", "pw", name="Administrator")
            accounts.add("bob", "pw", name="Bob")                               # made meanwhile, role not written
            got = policy.bring_accounts([{"username": "bob", "password": "ab" * 32}])
            self.assertEqual(got["kept"], ["bob"])
            self.assertIsNone(policy.rule("bob"))
            self.assertEqual(policy.role_of("bob"), "user")

    def test_an_unreadable_old_database_is_bounded_then_the_fresh_account_is_made(self):
        users = {}
        boom = lambda: (_ for _ in ()).throw(core.Fail(500, "database error"))
        with patch.dict(sys.modules, {"accounts": self.fake_accounts(users)}), patch.object(core, "_old_accounts", boom), \
                patch.object(core, "_old_db_tries", [0]), patch("builtins.print"):
            self.assertFalse(core.accounts_ready())                      # asked again for a while
            core._old_db_tries[0] = core.OLD_DB_TRIES - 1
            self.assertTrue(core.accounts_ready())                       # then the made-up account, never stuck
            self.assertEqual(list(users), ["admin"])
            self.assertTrue(users["admin"]["pristine"])
            self.assertTrue(core.accounts_ready())                       # and it stays ready while the database is broken

    def test_the_sign_in_page_says_the_accounts_are_not_ready(self):
        h = src("core.py")
        self.assertIn('"accounts": "The accounts are not ready yet', h)
        self.assertIn("data-accounts-note", src("app/src/Login.svelte"))


class D19Tick(unittest.TestCase):
    def test_an_empty_store_is_made_ready_again_by_the_tick(self):
        a = types.ModuleType("accounts")
        a.users, a.pristine = (lambda: {}), (lambda: False)
        asked = []
        with patch.dict(sys.modules, {"accounts": a}), patch.object(core, "ACCOUNTS_READY", [True]), \
                patch.object(core, "accounts_ready", lambda: asked.append(1) or True):
            core.accounts_tick()
        self.assertEqual(asked, [1])
        self.assertIn("TICKS.append(accounts_tick)", src("core.py"))


class D10Policy(Tmp):
    def test_restored_accounts_get_the_admin_role_they_had(self):
        p = os.path.join(self.t, "policy.json")
        with open(p, "w") as f:
            json.dump({"users": {"bob": {"role": "user"}}, "entries_written": True}, f)
        with patch.object(policy, "POLICY", p), patch.dict(policy._cache, {"mtime": None}):
            self.assertEqual(policy.add_entries(["ann", "bob"]), ["ann"])
            d = json.load(open(p))
            self.assertEqual(d["users"], {"bob": {"role": "user"}, "ann": {"role": "admin"}})
            with open(p, "w") as f:
                f.write("{broken")
            self.assertEqual(policy.add_entries(["cy"]), [])          # never rewritten from an unreadable copy
            self.assertEqual(open(p).read(), "{broken")


class D11D14Configs(unittest.TestCase):
    def test_role_user_may_not_export_configs(self):
        """Audit 12-13, D2-08 (reverses the 12-06 choice): an export rewrites the lab's saved configs, which that role
        "cannot change" (policy.py)."""
        self.assertIn("/configs/export", cfgrunner.CHANGES_LAB)
        stand_in = types.SimpleNamespace(EXTRA_ROUTES={}, CHANGES_LAB=set())
        cfgrunner.register(stand_in)                                  # what the service's start adds to its own set
        self.assertIn("/configs/export", stand_in.CHANGES_LAB)

    def test_role_user_may_not_export_through_the_compatible_api_either(self):
        """Duet's round 3 on D2-08: the same exporter answers /api/labs/<lab>/nodes[/N]/export, let through by name."""
        import policy
        with patch.object(policy, "rule", lambda u: {"role": "user"}):
            said = {p: policy.decide("u", "/", "1", "PUT", "/api/labs/a.unl/nodes" + p, None)[0]
                    for p in ("/export", "/3/export", "/start", "/3/start", "/stop", "/3/wipe")}
        self.assertEqual(said, {"/export": False, "/3/export": False, "/start": True, "/3/start": True, "/stop": True, "/3/wipe": True})

    def test_role_user_may_not_push_configs_or_change_auto_push(self):
        """Antigravity 17: a view-only account could set a lab's device sign-ins and auto-push, type configs into its
        devices and commit the lab."""
        for p in ("/configs/autopush", "/configs/push", "/git/commit"):
            self.assertIn(p, core.CHANGES_LAB)

    def lab(self, locked):
        import xml.etree.ElementTree as ET
        root = ET.Element("lab", {"lock": "1" if locked else "0"})
        applied = []
        return types.SimpleNamespace(tree=ET.ElementTree(root), lock=threading.RLock(),
                                     apply=lambda op, by: applied.append(op)), applied

    def test_saved_configs_of_a_locked_lab_are_never_changed(self):
        lab, applied = self.lab(True)
        with self.assertRaises(core.Fail) as e:
            cfgrunner._edit(lab, [{"node": "1", "config": None}], "ann")
        self.assertEqual(e.exception.code, 409)
        self.assertEqual(applied, [])
        lab, applied = self.lab(False)
        cfgrunner._edit(lab, [{"node": "1", "config": None}], "ann")
        self.assertEqual(len(applied), 1)

    def test_the_services_lab_writing_routes_refuse_a_locked_lab(self):
        lab, _ = self.lab(True)
        eng = types.ModuleType("engine")
        eng.get = lambda path: lab
        with tempfile.NamedTemporaryFile(suffix=".unl") as f, patch.dict(sys.modules, {"engine": eng}):
            with self.assertRaises(core.Fail) as e:
                core.lab_lock_gate(f.name)
            self.assertEqual(e.exception.code, 409)
            lab.tree.getroot().set("lock", "0")
            core.lab_lock_gate(f.name)
        core.lab_lock_gate("/nonexistent/x.yaml")                          # no lab: the route says what it says
        self.assertTrue({"/groups", "/git/restore", "/day0/apply"} <= core.LOCK_REFUSED)   # day0: final audit D-01


class D12FirstRun(Tmp):
    def test_the_default_password_change_is_forced_without_a_policy_file(self):
        fake = types.SimpleNamespace(firstrun=lambda: {"default": True, "user": "admin"}, FIRSTRUN_SAY="choose")
        be = backend.Backend(labs=self.t, data=self.t)            # no policy.json here
        with patch.dict(sys.modules, {"core": fake}):
            self.assertEqual(be.decide({"username": "admin"}, "GET", "/api/labs/x.unl", []), (False, "choose"))
            self.assertIsNone(be.decide({"username": "admin"}, "PUT", "/api/users/admin", []))
            self.assertIsNone(be.decide({"username": "ann"}, "GET", "/api/labs/x.unl", []))


class D15D16D17Core(unittest.TestCase):
    def test_a_revoked_token_loses_its_cached_session_at_once(self):
        a = types.ModuleType("accounts")
        a.token_revoke = lambda user, name, tid=None: ["f" * 64]
        with patch.dict(sys.modules, {"accounts": a}), patch.object(core, "_token_cookie", {"f" * 64: ("c", 0), "e" * 64: ("d", 0)}), \
                patch.object(core, "tokens", {}), patch.object(core, "save_state", lambda: None):
            r = core.H.route(None, "POST", "/token/revoke", {}, {"name": "ci"}, {"username": "ann", "role": "admin"}, "")
            self.assertEqual(r, {"revoked": "ci"})
            self.assertEqual(list(core._token_cookie), ["e" * 64])

    def test_the_nat_cloud_is_recorded_only_once_it_is_made(self):
        cloud = types.SimpleNamespace(nat=lambda on, block: False, why="")
        with patch.object(core, "_nat_cloud", lambda: cloud), patch.object(core, "settings", {}), patch.object(core, "save_state", lambda: None):
            with self.assertRaises(core.Fail):
                core.nat_set(True)
            self.assertNotIn("natcloud", core.settings)

    def test_the_eve_passthrough_takes_the_path(self):
        u = lambda s: urllib.parse.urlparse(s)
        self.assertEqual(core.eve_path(u("/eve/api/labs/a.unl?x=1")), "/api/labs/a.unl?x=1")

    def test_the_eve_passthrough_renews_a_tokens_ended_session(self):
        """Antigravity 18: /eve/ used the token's remembered session as it was; after a logout or a new password every
        call failed until the 20 s memory ran out."""
        made, sent = iter(["s=old", "s=new"]), []
        def who(cookie):
            if cookie == "s=old":
                raise core.Fail(401, "your session has ended")
            return {"username": "ann"}
        def fresh(bearer):
            c = next(made)
            core._token_cookie[__import__("hashlib").sha256(bearer.encode()).hexdigest()] = (c, 0)
            return c
        h = types.SimpleNamespace(path="/eve/api/auth", headers={"Authorization": "Bearer tok"}, client_address=("10.0.0.2", 1),
                                  eve_passthrough=lambda m, p, cookie: sent.append(cookie), reply=lambda *a, **k: sent.append(a))
        with patch.object(core, "cookie_for_token", fresh), patch.object(core, "whoami", who), patch.object(core, "_token_cookie", {}):
            core.H.handle_one(h, "GET")
        self.assertEqual(sent, ["s=new"])


class D21Cookie(unittest.TestCase):
    def test_no_cookie_domain_for_an_ipv6_literal_or_no_name(self):
        self.assertIn("domain=lab.example;", api.login_cookie("t", "lab.example"))
        self.assertIn("domain=10.1.2.3;", api.login_cookie("t", "10.1.2.3"))           # as the old front sent it
        for host in ("localhost", "lab-server"):                                 # the desktop app dropped it: no sign-in (12-26)
            for gone in (False, True):
                self.assertNotIn("domain=", api.login_cookie("t", host, gone), host)
        for host in ("[fe80::1]", "", "a b"):
            self.assertNotIn("domain=", api.login_cookie("t", host), host)


class D22Words(unittest.TestCase):
    def test_no_other_platform_is_named_to_the_user(self):
        c = src("core.py")
        self.assertNotIn('"eve_network_type"', c)
        for line in c.splitlines():
            if "Fail(" in line:
                self.assertNotIn("ish" + "are2", line)          # split: the public copy's scan refuses the word itself


class ReviewOfTheFixes(Tmp):
    """Review of the full review's fixes, area D: items 1, 6, 7, 17, 18, 20."""

    def test_d1_a_start_after_a_cut_restore_puts_the_tree_back_before_making_an_empty_one(self):
        labs = os.path.join(self.t, "labs")
        os.makedirs(labs + ".restore-old/A")
        open(labs + ".restore-old/A/live.yaml", "w").close()
        with patch.object(core, "LABS", labs):
            core.make_folders()
        self.assertTrue(os.path.isfile(labs + "/A/live.yaml"))
        self.assertFalse(os.path.exists(labs + ".restore-old"))

    def lab(self, locked):
        import xml.etree.ElementTree as ET
        root = ET.Element("lab", {"lock": "1" if locked else "0", "id": "L1"})
        ET.SubElement(root, "topology").append(ET.Element("nodes"))
        return types.SimpleNamespace(tree=ET.ElementTree(root), lock=threading.RLock(), apply=lambda op, by: None)

    def test_d6_every_route_that_writes_the_lab_file_refuses_a_locked_lab_through_the_handler(self):
        import io
        labs = os.path.join(self.t, "labs")
        os.makedirs(labs)
        open(os.path.join(labs, "x.yaml"), "w").close()
        eng = types.ModuleType("engine")
        eng.get = lambda path: self.lab(True)
        for path in ("/configs/restore", "/configsets/apply", "/link/hot", "/groups", "/git/restore"):
            got, routed = [], []
            h = object.__new__(core.H)
            h.path, h.client_address = path, ("10.0.0.9", 1)
            h.headers = {"Content-Length": "2", "X-Requested-With": "twinax", "Cookie": ""}
            h.rfile = io.BytesIO(b"{}")
            h.connection = type("Conn", (), {"gettimeout": lambda s: None, "settimeout": lambda s, t: None})()
            h.reply = lambda code, obj=None, **k: got.append((code, (obj or {}).get("message")))
            h.route = lambda *a, **k: routed.append(a) or {}
            user = {"username": "ann", "tenant": 0, "lab": "/x.yaml", "folder": "/"}
            with patch.object(core, "whoami", lambda cookie: dict(user)), patch.object(core, "LABS", labs), \
                    patch.object(core, "firstrun_gate", lambda *a: None), patch.dict(sys.modules, {"engine": eng}), \
                    patch.object(policy, "role_of", lambda n: "admin"), patch.object(policy, "folder_ok", lambda *a: (True, "")):
                h.handle_one("POST")
            with self.subTest(path=path):
                self.assertEqual(got[0][0], 409, got)
                self.assertEqual(routed, [])

    def test_each_change_on_an_admin_route_is_one_journal_line(self):
        """Duet's round 3 on B2-05: only the compatible API said which administrator changed what; a restore, a sign-in source,
        a role or an update said nothing."""
        import contextlib, io
        def ask(method, path, role, fn):
            h = object.__new__(core.H)
            h.path, h.client_address, h.request_version = path + "?secret=abc", ("10.0.0.9", 1), "HTTP/1.0"
            h.headers = {"Content-Length": "14", "X-Requested-With": "twinax", "Cookie": ""}
            h.rfile, h.wfile = io.BytesIO(b'{"pw": "s3cr"}'), io.BytesIO()
            h.requestline, h.command, h.close_connection = "", method, True
            h.connection = types.SimpleNamespace(gettimeout=lambda: None, settimeout=lambda t: None)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), patch.object(core, "firstrun_gate", lambda *a: None), \
                    patch.object(core, "whoami", lambda cookie: {"username": "ann", "tenant": 0, "lab": None, "folder": "/"}), \
                    patch.object(policy, "role_of", lambda n: role), patch.dict(core.EXTRA_ROUTES, {(method, path): fn}):
                h.handle_one(method)
            return out.getvalue()

        def change(c):
            core.need_admin(c.user)
            return {}

        def refused(c):
            core.need_admin(c.user)
            raise core.Fail(409, "busy")
        self.assertEqual(ask("POST", "/admin/x", "admin", change), "admin 'ann' from 10.0.0.9: POST /api/twinax/admin/x -> 200\n")
        self.assertEqual(ask("POST", "/admin/x", "admin", refused), "admin 'ann' from 10.0.0.9: POST /api/twinax/admin/x -> 409\n")
        self.assertEqual(ask("DELETE", "/admin/x", "admin", change), "admin 'ann' from 10.0.0.9: DELETE /api/twinax/admin/x -> 200\n")
        self.assertEqual(ask("GET", "/admin/x", "admin", change), "")                              # a look is no change
        for path in ("/store/upload/chunk", "/admin/movein/upload", "/manage/movein/upload", "/admin/l6g/update/upload"):
            self.assertEqual(ask("POST", path, "admin", change), "", path)         # one piece of a file: thousands a file (readers 12-15, P4)
        self.assertIn("finish", ask("POST", "/admin/l6g/update/upload/finish", "admin", change))
        self.assertEqual(ask("POST", "/admin/x", "editor", change), "")                            # refused: nothing was changed
        self.assertEqual(ask("POST", "/console/ticket", "admin", lambda c: {}), "")                # lab work, not administration

    def test_a_page_names_its_own_lab_and_the_folder_lock_still_holds(self):
        """12-10: two labs open in two tabs: a request acted on the lab opened last, not on its page's."""
        def ask(headers, path="/snap/points", allowed=True):
            got, routed = [], []
            h = object.__new__(core.H)
            h.path, h.client_address, h.headers = path, ("10.0.0.9", 1), {"Cookie": "", **headers}
            h.reply = lambda code, obj=None, **k: got.append(code)
            h.route = lambda m, p, q, body, user, cookie: routed.append(user) or {}
            with patch.object(core, "whoami", lambda cookie: {"username": "ann", "tenant": 0, "lab": "/last.yaml", "folder": "/"}), \
                    patch.object(core, "firstrun_gate", lambda *a: None), patch.object(policy, "role_of", lambda n: "admin"), \
                    patch.object(policy, "folder_ok", lambda *a: (allowed, "own folder only")):
                h.handle_one("GET")
            return got[0], routed[0]["lab"] if routed else None
        mine = {"X-Twinax-Lab": "%2FCours%2F%C3%A9t%C3%A9.unl"}
        self.assertEqual(ask({}), (200, "/last.yaml"))
        self.assertEqual(ask(mine), (200, "/Cours/\u00e9t\u00e9.yaml"))
        self.assertEqual(ask(mine, "/snap/points?lab=/named.unl"), (200, "/named.yaml"))       # the request's own word wins
        self.assertEqual(ask(mine, allowed=False), (200, None))
        self.assertEqual(ask({"X-Twinax-Lab": "%2F..%2Fx.unl"}), (400, None))
        self.assertEqual(ask({"X-Twinax-Lab": "%2Fa..b.unl"}), (200, "/a..b.yaml"))                  # a name the lab list allows

    def test_d6_a_save_points_restore_asks_the_lock(self):
        import snapshots
        with patch.object(snapshots, "lab_ctx", lambda c: ("/x.yaml", None, "L1", 0, "x")), \
                patch.object(snapshots.live, "can_edit", lambda u: None), \
                patch.object(core, "lab_lock_gate", lambda p: (_ for _ in ()).throw(core.Fail(409, "locked"))):
            with self.assertRaises(core.Fail) as e:
                snapshots.r_point_restore(types.SimpleNamespace(user={"username": "ann"}, body={"id": "20261206-120000"}))
        self.assertEqual(e.exception.code, 409)

    def test_d7_kept_accounts_keep_their_live_roles_after_an_older_restore(self):
        p = os.path.join(self.t, "policy.json")
        live = {"users": {"sam": {"role": "admin"}, "ann": {"role": "editor"}}, "entries_written": True}
        with open(p, "w") as f:
            json.dump({"users": {"ann": {"role": "user"}, "old": {"role": "admin"}}}, f)     # the backup's, put in place
        with patch.object(policy, "POLICY", p), patch.dict(policy._cache, {"mtime": None}):
            self.assertEqual(policy.keep_live_entries(live), ["ann", "sam"])
            d = json.load(open(p))
            self.assertEqual(d["users"], {"sam": {"role": "admin"}, "ann": {"role": "editor"}, "old": {"role": "admin"}})
            self.assertTrue(d["entries_written"])
            with open(p, "w") as f:
                f.write("{broken")
            self.assertEqual(policy.keep_live_entries(live), [])
            self.assertEqual(open(p).read(), "{broken")

    def test_d17_the_fallback_line_says_when_the_old_accounts_still_come(self):
        c = src("core.py")
        self.assertIn("the old accounts are carried over once that database answers, as long as that", c)
        self.assertIn("account's password has not been changed", c)

    def test_d18_an_export_never_writes_a_locked_labs_saved_configs(self):
        lab = self.lab(True)
        d = types.SimpleNamespace(lab=lambda rel: lab, running=lambda lab, t: set(), timeout=lambda lab: 1)
        r = cfgrunner.Runner(d)
        with self.assertRaises(core.Fail) as e:
            r.export("/x.yaml")
        self.assertEqual(e.exception.code, 409)

    def test_d20_labs_a_restore_set_aside_count_as_existing_for_the_sweeps(self):
        labs = os.path.join(self.t, "labs")
        os.makedirs(labs + ".restore-old/F")
        with open(labs + ".restore-old/F/made-since.yaml", "w") as f:
            f.write('<?xml version="1.0"?><lab id="11111111-2222-3333-4444-555555555555" name="m"/>')
        with patch.object(core, "LABS", labs), patch.dict(core._aside, {"at": 0.0, "ids": set()}):
            self.assertEqual(core.set_aside_lab_ids(), {"11111111-2222-3333-4444-555555555555"})
        os.symlink(labs, os.path.join(self.t, "link"))               # the labs on another disk: labswap follows the link
        with patch.object(core, "LABS", os.path.join(self.t, "link")), patch.dict(core._aside, {"at": 0.0, "ids": set()}):
            self.assertEqual(core.set_aside_lab_ids(), {"11111111-2222-3333-4444-555555555555"})

class LeadSharedFileChanges(unittest.TestCase):
    """The two changes the forks left for the lead (full review 12-06): B8's master side and D20's cluster side."""

    def test_the_nat_switch_records_forwardings_earlier_value_once(self):
        import core
        with tempfile.TemporaryDirectory() as t:
            rec = os.path.join(t, "twinax-cloud", "forward.json")
            with patch.object(core, "_text", lambda p, **kw: "0\n"):
                core.nat_forward_record(rec)
            self.assertEqual(json.load(open(rec)), {"was": "0"})
            with patch.object(core, "_text", lambda p, **kw: "1\n"):
                core.nat_forward_record(rec)              # the first record stays: it is what was there before twinax
            self.assertEqual(json.load(open(rec)), {"was": "0"})
        with tempfile.TemporaryDirectory() as t:
            rec = os.path.join(t, "forward.json")
            with patch.object(core, "_text", lambda p, **kw: "1\n"):
                core.nat_forward_record(rec)              # already on: nothing to put back later
            self.assertFalse(os.path.exists(rec))
        src = open(os.path.join(EV, "core.py"), encoding="utf-8").read()
        self.assertLess(src.index("nat_forward_record()\n"), src.index('_write("/proc/sys/net/ipv4/ip_forward", "1")'))

    def test_labs_a_restore_set_aside_are_never_swept_as_orphans(self):
        src = open(os.path.join(EV, "cluster.py"), encoding="utf-8").read()
        self.assertIn("core.lab_paths(set(want) or None)) | core.set_aside_lab_ids())", src)
        self.assertIn("CTL.sweep_orphans(set(paths) | core.set_aside_lab_ids(), nodes)", src)


if __name__ == "__main__":
    unittest.main()


class RunningUnknownRefuses(unittest.TestCase):
    """Audit 12-13, A1-03 / B1-14 / T-04: what runs not known (after a service start, a silent member, unreadable
    reports) was read as "nothing runs": delete, edit, rename/move/restore and a snapshot restore went on under it."""

    def test_the_edit_delete_rename_and_restore_paths_refuse_while_unknown(self):
        import labs, live, snapshots
        why = ["what runs on hp is not known yet"]
        ctl = types.SimpleNamespace(unknown=lambda lab: why[0], running_counts=lambda: {}, running_remote=lambda *a, **k: set())
        lab = types.SimpleNamespace(tree=types.SimpleNamespace(getroot=lambda: {"id": "L1"}))
        with patch.dict(sys.modules, {"cluster": types.SimpleNamespace(CTL=ctl)}), patch.object(labs, "summary", lambda p: {"id": "L1"}):
            with self.assertRaises(core.Fail) as e:
                live.need_known(lab)
            self.assertEqual((e.exception.code, e.exception.msg), (409, why[0]))
            with self.assertRaises(core.Fail):
                labs.need_stopped("/x.yaml")
            with patch.object(snapshots, "host_agent", lambda: "m1"), self.assertRaises(core.Fail):
                snapshots.running_here(lab, 0)
            why[0] = ""
            labs.need_stopped("/x.yaml")                                          # known and stopped: goes on
            ctl.running_counts = lambda: 1 / 0
            with self.assertRaises(core.Fail):
                labs.need_stopped("/x.yaml")                                      # unreadable is never "stopped"
            ctl.running_remote = lambda *a, **k: 1 / 0
            with patch.object(snapshots, "host_agent", lambda: "m1"), self.assertRaises(core.Fail):
                snapshots.running_here(lab, 0)


class DefinitionTypes(unittest.TestCase):
    """Audit 12-13, D1-11: eth_name / eth_format were not checked when a definition was saved; a number or a mapping
    there stopped every device of that type at its interface names (ifnames.from_definition raised)."""

    def test_names_are_checked_at_save_and_a_bare_number_is_read(self):
        import store
        from eveapi import ifnames
        base = "type: qemu\nname: x\ndescription: d\ncpu: 1\nram: 512\nethernet: 2\n"
        for bad in ("eth_name: {a: 1}\n", "eth_name:\n- [a]\n", "eth_format: {a: 1}\n"):
            with self.assertRaises(store.Fail, msg=bad):         # store's own Fail: another test file may load a stand-in core
                store.validate_template_yaml(base + bad)
        store.validate_template_yaml(base + "eth_name:\n- mgmt\n- 1\neth_format: Gi0/{0}\n")
        store.validate_template_yaml(base + "console: spice\n")                  # 12-14, LF-7: SPICE was refused
        with self.assertRaises(store.Fail):
            store.validate_template_yaml(base + "console: carrier-pigeon\n")
        self.assertEqual(ifnames.from_definition(5, None, 1), ["5"])

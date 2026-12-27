"""twinax's own accounts (EVE removal, contract C3): the user store, passwords, pods, sessions, tokens.

The store is a file; EVE-NG's unsalted sha256 hashes are accepted once and rewritten salted at that sign-in; pods keep
EVE's numbers; sessions slide one hour; nothing here needs Apache, PHP or MySQL."""
import hashlib, json, os, stat, subprocess, sys, tempfile, threading, time, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import accounts


def eve_row(username, password, **kw):
    """A row as EVE-NG's `users` table holds it (joined with its pod)."""
    return {"username": username, "password": hashlib.sha256(password.encode()).hexdigest(), "email": "", "name": username,
            "expiration": -1, "role": "admin", "folder": None, "html5": 0, "cookie": None, "session": None, "ip": None,
            "pod": None, "pexpiration": -1, "lab": None, **kw}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="acc-test-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        p = patch.multiple(accounts, PATH=os.path.join(self.dir, "accounts.json"), SESSIONS=os.path.join(self.dir, "sessions.json"),
                           SHARED=os.path.join(self.dir, "shared_pods.json"))
        p.start()
        self.addCleanup(p.stop)
        accounts.forget()
        self.addCleanup(accounts.forget)

    def stored(self):
        with open(accounts.PATH) as f:
            return json.load(f)

    def text(self, path):
        with open(path) as f:
            return f.read()


class MissingStore(Base):
    """Final audit B-003: accounts.json gone, its last good copy beside it: everyone was locked out."""
    def fill(self):
        for n in ("alice", "bob"):
            accounts.import_users([eve_row(n, "pw")])

    def test_a_missing_store_starts_again_from_its_last_good_copy(self):
        self.fill()
        os.remove(accounts.PATH)
        accounts.forget()                                      # a restart: nothing held in memory
        with patch("builtins.print") as said:
            self.assertIn("alice", accounts._load()["users"])
        self.assertIn("missing", said.call_args[0][0])
        self.assertIn("alice", self.stored()["users"])         # written back
        accounts.import_users([eve_row("carol", "pw")])        # and it works on
        self.assertIn("carol", self.stored()["users"])

    def test_removed_under_a_running_service_nobody_is_lost(self):
        self.fill()
        os.remove(accounts.PATH)
        with patch("builtins.print"):
            self.assertEqual(sorted(accounts._load()["users"]), ["alice", "bob"])

    def test_no_copy_or_a_damaged_one_stays_empty_and_is_not_a_fresh_install(self):
        for bad in (None, "{bad"):
            self.fill()
            os.remove(accounts.PATH)
            os.remove(accounts.PATH + ".prev")
            if bad:
                with open(accounts.PATH + ".prev", "w") as f:
                    f.write(bad)
            accounts.forget()
            with patch("builtins.print"):
                self.assertEqual(accounts._load()["users"], {})
            self.assertTrue(accounts.initialized())
            self.assertFalse(os.path.exists(accounts.PATH))
            for f in os.listdir(self.dir):
                os.remove(os.path.join(self.dir, f))
            accounts.forget()

    def test_a_fresh_install_is_still_empty(self):
        self.assertEqual(accounts._load()["users"], {})


class Passwords(Base):
    def test_an_old_rows_hash_of_any_other_form_comes_as_no_password(self):
        """Review 12-11 round 6, item 1: a "scheme:..." value in an old row (a restored backup's dump, the old-database
        switch, a move-in) was stored as it was and its cost trusted: pbkdf2 with 10^12 rounds held every sign-in."""
        bad = ["pbkdf2:1000000000000:QUFB:QUFB", "scrypt:1048576:8:1:QUFB:QUFB", "sha256:" + "a" * 64, "$2y$10$x"]
        accounts.import_users([{"username": f"u{i}", "password": b} for i, b in enumerate(bad)])
        for i, b in enumerate(bad):
            self.assertEqual(self.stored()["users"][f"u{i}"]["password"], "none:", b)   # checked before any verify
        for i in range(len(bad)):
            self.assertIsNone(accounts.verify(f"u{i}", "anything"))

    def test_old_eve_password_signs_in_and_the_hash_is_upgraded(self):
        accounts.import_users([eve_row("alice", "s3cret")])
        self.assertTrue(self.stored()["users"]["alice"]["password"].startswith("sha256:"))
        u = accounts.verify("alice", "s3cret")
        self.assertEqual(u["username"], "alice")
        new = self.stored()["users"]["alice"]["password"]
        self.assertFalse(new.startswith("sha256:"))
        self.assertNotIn(hashlib.sha256(b"s3cret").hexdigest(), json.dumps(self.stored()))
        self.assertEqual(accounts.verify("alice", "s3cret")["username"], "alice")       # again, with the same password
        self.assertEqual(self.stored()["users"]["alice"]["password"], new)              # and no second rewrite

    def test_a_wrong_password_never_upgrades(self):
        accounts.import_users([eve_row("alice", "s3cret")])
        before = self.stored()["users"]["alice"]["password"]
        self.assertIsNone(accounts.verify("alice", "wrong"))
        self.assertIsNone(accounts.verify("alice", ""))
        self.assertEqual(self.stored()["users"]["alice"]["password"], before)
        self.assertEqual(accounts.verify("alice", "s3cret")["username"], "alice")

    def test_two_accounts_with_one_password_get_different_hashes(self):
        accounts.add("a", "same")
        accounts.add("b", "same")
        s = self.stored()["users"]
        self.assertNotEqual(s["a"]["password"], s["b"]["password"])
        self.assertNotIn("same", json.dumps(s))

    def test_unknown_user_and_a_stored_hash_typed_as_password_fail(self):
        accounts.import_users([eve_row("alice", "s3cret")])
        self.assertIsNone(accounts.verify("nobody", "s3cret"))
        self.assertIsNone(accounts.verify("alice", hashlib.sha256(b"s3cret").hexdigest()))

    def test_set_password_and_default_state(self):
        accounts.add("admin", "twinax")
        self.assertTrue(accounts.has_password("admin", "twinax"))
        accounts.set_password("admin", "better")
        self.assertFalse(accounts.has_password("admin", "twinax"))
        self.assertIsNone(accounts.verify("admin", "twinax"))
        self.assertIsNotNone(accounts.verify("admin", "better"))

    def test_a_fallback_kdf_hash_still_verifies(self):
        with patch.object(accounts, "_scrypt_ok", False):
            accounts.add("p", "pw")
        self.assertTrue(self.stored()["users"]["p"]["password"].startswith("pbkdf2:"))
        self.assertIsNotNone(accounts.verify("p", "pw"))                                # and is moved to scrypt where it exists
        self.assertTrue(self.stored()["users"]["p"]["password"].startswith("scrypt:"))

    def test_names_match_as_eve_matched_them(self):
        accounts.add("Alice", "pw")
        self.assertEqual(accounts.verify("alice", "pw")["username"], "Alice")           # MySQL compared without case
        with self.assertRaises(accounts.Exists):
            accounts.add("ALICE", "x")

    def test_file_is_private_and_written_whole(self):
        accounts.add("a", "pw")
        self.assertEqual(stat.S_IMODE(os.stat(accounts.PATH).st_mode), 0o600)
        self.assertEqual([f for f in os.listdir(self.dir) if f.endswith(".tmp")], [])
        accounts.forget()                                                               # a restart reads the same store
        self.assertEqual(accounts.user("a")["username"], "a")

    def aside(self, name):
        return [os.path.join(self.dir, f) for f in os.listdir(self.dir) if f.startswith(name + ".broken-")]

    def test_a_broken_file_is_never_overwritten_but_kept_aside(self):
        with open(accounts.PATH, "w") as f:
            f.write("{not json")
        with patch("builtins.print") as said:
            accounts.add("a", "pw")                                                     # the service goes on (review 12-05)
        [kept] = self.aside("accounts.json")
        self.assertEqual(self.text(kept), "{not json")                                  # byte for byte, for an admin to look at
        self.assertIn("STORE BROKEN", said.call_args[0][0])
        self.assertEqual(list(self.stored()["users"]), ["a"])

    def test_a_broken_file_is_started_again_from_its_last_good_copy(self):
        accounts.add("alice", "pw", pod=1)
        accounts.add("bob", "pw", pod=2)
        accounts.delete("alice")                       # the copy is the store as last written (audit 12-08, M30: it was the
        with open(accounts.PATH, "w") as f:            # one before, so a deleted account or an old password came back)
            f.write("\0\0\0")
        accounts.forget()                                                               # a restart: nothing held in memory
        with patch("builtins.print"):
            self.assertEqual(sorted(accounts.users()), ["bob"])
        self.assertIsNotNone(accounts.verify("bob", "pw"))
        self.assertEqual(self.text(self.aside("accounts.json")[0]), "\0\0\0")

    def test_the_last_good_copy_is_a_file_of_its_own(self):
        accounts.add("alice", "pw", pod=1)
        a, b = os.stat(accounts.PATH), os.stat(accounts.PATH + ".prev")
        self.assertNotEqual(a.st_ino, b.st_ino)                 # damage to the store's own blocks never reaches the copy
        self.assertEqual((self.text(accounts.PATH), stat.S_IMODE(b.st_mode)), (self.text(accounts.PATH + ".prev"), 0o600))

    def test_a_store_that_held_an_account_is_marked_for_good(self):
        self.assertFalse(accounts.initialized())
        self.assertEqual(accounts.users(), {})
        self.assertFalse(accounts.initialized())               # reading an empty store marks nothing
        accounts.add("alice", "pw", pod=1)
        self.assertTrue(accounts.initialized())
        accounts.delete("alice")
        for f in (accounts.PATH, accounts.PATH + ".prev"):     # the store and its copy both unreadable at a start
            with open(f, "w") as h:
                h.write("\0")
        accounts.forget()
        with patch("builtins.print"):
            self.assertEqual(accounts.users(), {})
        self.assertTrue(accounts.initialized())                # still a server that had accounts

    def test_an_older_store_is_marked_at_its_first_read(self):
        accounts.add("alice", "pw", pod=1)
        os.remove(accounts.PATH + ".made")                     # a store written before the mark existed
        accounts.forget()
        accounts.users()
        self.assertTrue(accounts.initialized())

    def test_a_restore_ends_the_sessions_of_the_accounts_it_changed(self):
        """Audit 12-08, M51: the files were replaced and the open sessions kept, so a session of today's "bob" was signed
        in as the backup's bob, another account under the same name."""
        accounts.add("alice", "pw", pod=1)
        accounts.add("bob", "old", pod=2)
        backup = self.text(accounts.PATH)                      # the backup: alice as she is, the earlier bob
        accounts.delete("bob")
        accounts.add("bob", "new", pod=2)                      # the name used again
        accounts.add("carol", "pw", pod=3)                     # not in the backup
        a, b, c = (accounts.session_new(n, "10.0.0.1") for n in ("alice", "bob", "carol"))
        with accounts.replaced():
            with open(accounts.PATH, "w") as f:
                f.write(backup)
        self.assertEqual(accounts.session_user(a)["username"], "alice")      # unchanged: she stays signed in
        self.assertIsNone(accounts.session_user(b))
        self.assertIsNone(accounts.session_user(c))
        self.assertIsNotNone(accounts.verify("bob", "old"))
        with open(accounts.SESSIONS) as f:
            self.assertEqual(len(json.load(f)["sessions"]), 1)               # and they are gone from the file too

    def test_a_password_reset_by_another_process_ends_the_sessions_this_one_holds(self):
        """Audit 12-08, M104: the command line on the server resets a password in its own process; the service kept the
        account's sessions in memory, went on accepting them and wrote them back."""
        accounts.add("bob", "pw", pod=2)
        accounts.add("alice", "pw", pod=3)
        b, a = accounts.session_new("bob", "10.0.0.1"), accounts.session_new("alice", "10.0.0.1")
        self.assertEqual(accounts.session_user(b)["username"], "bob")
        src = f"import sys; sys.path.insert(0, {os.path.dirname(accounts.__file__)!r}); import accounts\n" \
              f"accounts.PATH, accounts.SESSIONS, accounts.SHARED = {accounts.PATH!r}, {accounts.SESSIONS!r}, {accounts.SHARED!r}\n" \
              "print(accounts.admin_cli(['admin', 'bob'], lambda prompt: 'n3w'))\n"
        out = subprocess.run([sys.executable, "-c", src], capture_output=True, text=True, timeout=60)
        self.assertIn("bob can sign in as an admin", out.stdout, out.stderr)
        self.assertIsNone(accounts.session_user(b))                          # the service's own copy of it is no pass
        self.assertEqual(accounts.session_user(a)["username"], "alice")      # nobody else is signed out
        accounts.flush(force=True)
        with open(accounts.SESSIONS) as f:
            self.assertEqual([v["user"] for v in json.load(f)["sessions"].values()], ["alice"])    # and never written back
        mine = accounts.session_new("bob", "10.0.0.2")                       # a change through the service keeps the caller's
        accounts.set_password("bob", "third", keep=[mine])
        self.assertEqual(accounts.session_user(mine)["username"], "bob")

    def test_a_name_the_rest_cannot_address_is_refused_with_a_sentence(self):
        """Audit 12-08, M15: "jean dupont", "o'brien" and "josé" were made, and could then be neither managed nor deleted."""
        for name in ("jean dupont", "o'brien", "jos\u00e9"):
            with self.assertRaises(accounts.AccountError) as c:
                accounts.add(name, "pw")
            self.assertIn("letters, digits and . _ @ -", str(c.exception))
            self.assertIsNone(accounts.user(name))
        self.assertIsNotNone(accounts.add("jean.dupont@lab-1", "pw"))

    def test_the_way_back_in_makes_or_repairs_an_admin(self):
        rights = os.path.join(self.dir, "policy.json")
        typed = lambda *answers: (lambda it: lambda prompt: next(it))(iter(answers))
        self.assertEqual(accounts.admin_cli(["admin", "root2"], typed("s3cret", "s3cret")), "root2 can sign in as an admin")
        self.assertIsNotNone(accounts.verify("root2", "s3cret"))
        self.assertFalse(os.path.exists(rights))               # no rights file yet: every account is an admin
        accounts.add("bob", "pw", pod=2)
        with open(rights, "w") as f:
            json.dump({"entries_written": True, "users": {"bob": {"role": "user", "folder": "/bob"}, "eve": {"role": "admin"}}}, f)
        accounts.admin_cli(["admin", "bob"], typed("n3w", "n3w"))
        self.assertIsNotNone(accounts.verify("bob", "n3w"))
        with open(rights) as f:
            d = json.load(f)
        self.assertEqual((d["users"]["bob"], d["users"]["eve"], d["entries_written"]),
                         ({"role": "admin", "folder": "/bob"}, {"role": "admin"}, True))
        accounts.edit("bob", expiration=1000)                  # his time is over, here and in the rights file: the way back in
        d["users"]["bob"].update(valid_from=1, valid_to=1000)  # said "can sign in", and he could not (readers 12-15, R2)
        with open(rights, "w") as f:
            json.dump(d, f)
        accounts.admin_cli(["admin", "bob"], typed("n3w", "n3w"))
        self.assertTrue(accounts.account_valid("bob"))
        with open(rights) as f:
            self.assertEqual(json.load(f)["users"]["bob"], {"role": "admin", "folder": "/bob"})
        for argv, answers in ((["admin", "bob"], ("a", "b")), (["admin", "bob"], ("", "")), (["nope"], ())):
            with self.assertRaises(SystemExit):
                accounts.admin_cli(argv, typed(*answers))
        self.assertIsNotNone(accounts.verify("bob", "n3w"))    # nothing changed by a refused call

    def test_the_way_back_in_acts_on_the_account_that_exists_and_changes_nothing_it_cannot_finish(self):
        """Audit 13: `admin Bob` for the account `bob` changed its password, wrote the role under "Bob" (no effect) and said
        "Bob can sign in as an admin"; with a damaged rights file the password was already changed when it failed."""
        rights = os.path.join(self.dir, "policy.json")
        typed = lambda *answers: (lambda it: lambda prompt: next(it))(iter(answers))
        accounts.add("bob", "pw", pod=2)
        with open(rights, "w") as f:
            json.dump({"entries_written": True, "users": {"bob": {"role": "user", "folder": "/bob"}}}, f)
        self.assertEqual(accounts.admin_cli(["admin", "Bob"], typed("n3w", "n3w")), "bob can sign in as an admin")
        self.assertIsNotNone(accounts.verify("bob", "n3w"))
        with open(rights) as f:
            self.assertEqual(json.load(f)["users"], {"bob": {"role": "admin", "folder": "/bob"}})
        for broken in ("{not json", "[]", '{"users": []}'):    # a rights file that cannot be read whole: nothing is changed
            with open(rights, "w") as f:
                f.write(broken)
            for who in ("bob", "newone"):
                with self.assertRaises(SystemExit) as c:
                    accounts.admin_cli(["admin", who], typed("zzz", "zzz"))
                self.assertIn("nothing changed", str(c.exception))
            self.assertIsNotNone(accounts.verify("bob", "n3w"))
            self.assertIsNone(accounts.verify("bob", "zzz"))
            self.assertIsNone(accounts.user("newone"))
            with open(rights) as f:
                self.assertEqual(f.read(), broken)

    def test_a_file_broken_under_a_running_service_keeps_what_it_held(self):
        accounts.add("alice", "pw", pod=1)
        accounts.add("bob", "pw", pod=2)
        accounts.users()
        with open(accounts.PATH, "w") as f:
            f.write("[]")
        os.utime(accounts.PATH, (time.time() + 2, time.time() + 2))
        with patch("builtins.print"):
            self.assertEqual(sorted(accounts.users()), ["alice", "bob"])
        self.assertEqual(sorted(self.stored()["users"]), ["alice", "bob"])
        self.assertEqual(self.text(self.aside("accounts.json")[0]), "[]")

    def test_an_unreadable_sessions_file_is_set_aside_and_started_empty(self):
        accounts.add("a", "pw", pod=0)
        t = accounts.session_new("a", "ip")
        with open(accounts.SESSIONS, "w") as f:
            f.write("{broken")
        accounts.forget()
        with patch("builtins.print") as said:
            self.assertIsNone(accounts.session_user(t))                                 # that session is gone, nothing else
            self.assertIsNotNone(accounts.verify("a", "pw"))
            t2 = accounts.session_new("a", "ip")
        self.assertIn("SESSIONS BROKEN", said.call_args_list[0][0][0])
        self.assertEqual(self.text(self.aside("sessions.json")[0]), "{broken")
        self.assertEqual(accounts.session_user(t2)["username"], "a")

    def test_a_change_made_by_another_process_is_seen(self):
        accounts.add("a", "pw")
        d = self.stored()
        d["users"]["a"]["email"] = "a@x"
        time.sleep(0.01)
        with open(accounts.PATH, "w") as f:
            json.dump(d, f)
        os.utime(accounts.PATH, (time.time() + 2, time.time() + 2))
        self.assertEqual(accounts.user("a")["email"], "a@x")

    def test_users_listing_has_eves_fields(self):
        accounts.add("a", "pw", name="A", email="a@x", pod=3)
        u = accounts.users()["a"]
        self.assertEqual({k: u[k] for k in ("username", "email", "expiration", "name", "role", "pod", "pexpiration", "folder", "lab")},
                         {"username": "a", "email": "a@x", "expiration": -1, "name": "A", "role": "admin", "pod": 3,
                          "pexpiration": -1, "folder": None, "lab": None})
        self.assertNotIn("password", u)

    def test_edit_and_delete(self):
        accounts.add("a", "pw")
        accounts.edit("a", name="New", email="n@x", expiration=5, pod=7, pexpiration=9)
        u = accounts.user("a")
        self.assertEqual((u["name"], u["email"], u["expiration"], u["pod"], u["pexpiration"]), ("New", "n@x", 5, 7, 9))
        accounts.edit("a", pod="")                          # EVE: an empty pod takes the pod away
        self.assertEqual(accounts.user("a")["pod"], -1)
        t = accounts.session_new("a", "1.1.1.1")
        tok = accounts.token_new("a", "ci")
        accounts.delete("a")
        self.assertIsNone(accounts.user("a"))
        self.assertIsNone(accounts.session_user(t))
        self.assertIsNone(accounts.token_user(tok))

    def test_an_imported_name_twinax_cannot_manage_is_not_brought_over(self):
        """Helper, part 3 (M15's import side): a name with a space or an accent could be neither managed nor deleted."""
        got = accounts.import_users([eve_row("bob smith", "pw"), eve_row("josé", "pw"), eve_row("ann", "pw")])
        self.assertEqual((got["added"], got["refused"]), (["ann"], ["bob smith", "josé"]))
        self.assertIsNone(accounts.user("bob smith"))

    def test_import_keeps_pods_sessions_and_never_replaces_an_account(self):
        now = int(time.time())
        rows = [eve_row("admin", "eve", pod=0, lab="/a.yaml", folder="/x", cookie="c-admin", session=now + 900, ip="10.0.0.9"),
                eve_row("bob", "pw", pod=4, pexpiration=now + 50000), eve_row("old", "pw", cookie="c-old", session=now - 5)]
        self.assertEqual(accounts.import_users(rows), {"added": ["admin", "bob", "old"], "kept": [], "replaced": [], "refused": []})
        self.assertEqual((accounts.pod_of("admin"), accounts.pod_of("bob"), accounts.pod_of("old")), (0, 4, -1))
        me = accounts.session_user("c-admin")
        self.assertEqual((me["username"], me["tenant"], me["lab"], me["folder"]), ("admin", 0, "/a.yaml", "/x"))
        self.assertIsNone(accounts.session_user("c-old"))                               # it had ended on EVE
        accounts.set_password("bob", "changed")
        self.assertEqual(accounts.import_users(rows), {"added": [], "kept": ["admin", "bob", "old"], "replaced": [], "refused": []})
        self.assertIsNotNone(accounts.verify("bob", "changed"))
        self.assertNotIn("c-admin", self.text(accounts.SESSIONS))                     # a cookie is kept as its hash


class Pods(Base):
    def test_new_users_get_the_next_free_pod_at_sign_in(self):
        accounts.import_users([eve_row("admin", "eve", pod=0), eve_row("b", "pw", pod=2)])
        accounts.add("c", "pw")
        self.assertEqual(accounts.pod_of("c"), -1)
        self.assertEqual(accounts.ensure_pod("c"), 1)
        accounts.add("d", "pw")
        self.assertEqual(accounts.ensure_pod("d"), 3)
        self.assertEqual(accounts.ensure_pod("b"), 2)

    def test_a_taken_pod_is_refused_and_nothing_changes(self):
        accounts.add("a", "pw", pod=1)
        with self.assertRaises(accounts.PodTaken):
            accounts.add("b", "pw", pod=1)
        self.assertIsNone(accounts.user("b"))
        accounts.add("b", "pw", pod=2)
        with self.assertRaises(accounts.PodTaken):
            accounts.edit("b", pod=1)
        self.assertEqual(accounts.pod_of("b"), 2)

    def test_no_pod_left(self):
        accounts.import_users([eve_row(f"u{i}", "pw", pod=i) for i in range(256)])
        accounts.add("late", "pw")
        with self.assertRaises(accounts.NoPod):
            accounts.ensure_pod("late")

    def test_pod_owner_and_open_lab(self):
        accounts.add("a", "pw", pod=5)
        self.assertEqual(accounts.pod_owner(5), "a")
        self.assertIsNone(accounts.pod_owner(6))
        accounts.set_pod_lab(5, "/x.yaml")
        self.assertEqual(accounts.user("a")["lab"], "/x.yaml")
        accounts.set_pod_lab(5, None)
        self.assertIsNone(accounts.user("a")["lab"])


class Sessions(Base):
    def test_session_gives_eves_auth_dict(self):
        accounts.add("a", "pw", name="A", email="a@x", pod=3)
        t = accounts.session_new("a", "10.1.1.1")
        self.assertEqual(accounts.session_user(t), {"email": "a@x", "folder": None, "lab": None, "lang": "en", "name": "A",
                                                    "role": "admin", "tenant": 3, "html5": None, "username": "a"})
        self.assertEqual(accounts.user("a")["ip"], "10.1.1.1")

    def test_expiry_and_sliding(self):
        accounts.add("a", "pw", pod=0)
        t = accounts.session_new("a", "ip")
        now = time.time()
        with patch.object(accounts.time, "time", lambda: now + accounts.SESSION_S - 5):
            self.assertIsNotNone(accounts.session_user(t))                              # used: one more hour from here
        with patch.object(accounts.time, "time", lambda: now + 2 * accounts.SESSION_S - 10):
            self.assertIsNotNone(accounts.session_user(t))
        with patch.object(accounts.time, "time", lambda: now + 4 * accounts.SESSION_S):
            self.assertIsNone(accounts.session_user(t))                                 # left alone for over an hour: ended
        self.assertIsNone(accounts.session_user(t))                                     # and it stays ended

    def test_end_and_unknown(self):
        accounts.add("a", "pw", pod=0)
        t = accounts.session_new("a", "ip")
        accounts.session_end(t)
        self.assertIsNone(accounts.session_user(t))
        self.assertIsNone(accounts.session_user(""))
        self.assertIsNone(accounts.session_user(None))
        accounts.session_end("never-existed")

    def test_two_browsers_stay_signed_in(self):
        accounts.add("a", "pw", pod=0)
        t1, t2 = accounts.session_new("a", "ip1"), accounts.session_new("a", "ip2")
        self.assertNotEqual(t1, t2)
        self.assertIsNotNone(accounts.session_user(t1))
        self.assertIsNotNone(accounts.session_user(t2))
        accounts.session_end(t1)
        self.assertIsNotNone(accounts.session_user(t2))

    def test_expired_account_and_expired_pod_end_the_session(self):
        now = int(time.time())
        accounts.add("a", "pw", pod=0)
        t = accounts.session_new("a", "ip")
        accounts.edit("a", expiration=now - 1)
        self.assertIsNone(accounts.session_user(t))
        accounts.edit("a", expiration=-1, pod=0, pexpiration=now - 1)
        self.assertIsNone(accounts.session_user(t))
        accounts.edit("a", pod=0, pexpiration=-1)
        self.assertIsNotNone(accounts.session_user(t))
        self.assertFalse(accounts.account_valid("nobody"))

    def test_sessions_survive_a_restart(self):
        accounts.add("a", "pw", pod=0)
        t = accounts.session_new("a", "ip")
        accounts.forget()
        self.assertEqual(accounts.session_user(t)["username"], "a")
        self.assertEqual(stat.S_IMODE(os.stat(accounts.SESSIONS).st_mode), 0o600)
        self.assertNotIn(t, self.text(accounts.SESSIONS))

    def test_cookie_header_both_names(self):
        self.assertEqual(accounts.cookie_token("a=1; unetlab_session=abc; b=2"), "abc")
        self.assertEqual(accounts.cookie_token("twinax_session=xyz"), "xyz")
        self.assertEqual(accounts.cookie_token("twinax_session=xyz; unetlab_session=abc"), "abc")    # the one the sign-in sets
        self.assertIsNone(accounts.cookie_token("other=1"))
        self.assertIsNone(accounts.cookie_token(""))
        self.assertIsNone(accounts.cookie_token(None))

    def test_a_cookie_a_devices_page_planted_never_hides_the_real_session(self):
        """Duet's round 3, B2-N4: a page on another port of the same host can set both names; only the first value of a
        name was tried, and the name the server never sets came first."""
        accounts.add("a", "pw", pod=1)
        accounts.add("other", "pw", pod=2)
        mine, theirs = accounts.session_new("a", None), accounts.session_new("other", None)
        for header in (f"unetlab_session=junk; unetlab_session={mine}", f"twinax_session=junk; unetlab_session=junk2; unetlab_session={mine}",
                       f"twinax_session={theirs}; unetlab_session={mine}"):
            self.assertEqual((accounts.whoami(header) or {}).get("username"), "a", header.replace(mine, "MINE").replace(theirs, "THEIRS"))
        self.assertIsNone(accounts.whoami("unetlab_session=junk; twinax_session=junk"))

    def test_shared_pods(self):
        accounts.add("owner", "pw", pod=0)
        accounts.add("guest", "pw", pod=1)
        accounts.set_pod_lab(0, "/owner.yaml")
        accounts.set_pod_lab(1, "/guest.yaml")
        t = accounts.session_new("guest", "ip")
        with open(accounts.SHARED, "w") as f:
            json.dump({"guest": 0}, f)
        me = accounts.session_user(t)
        self.assertEqual((me["tenant"], me["lab"]), (0, "/owner.yaml"))                  # fixed: the owner's pod and open lab
        with open(accounts.SHARED, "w") as f:
            json.dump({"guest": {"pod": 0, "lab": "/joined.yaml"}}, f)
        os.utime(accounts.SHARED, (time.time() + 3, time.time() + 3))
        me = accounts.session_user(t)
        self.assertEqual((me["tenant"], me["lab"]), (0, "/joined.yaml"))                 # joined: that pod, its own open lab

    def test_concurrent_sign_ins(self):
        accounts.import_users([eve_row(f"u{i}", "pw") for i in range(8)])
        out, errs = {}, []
        def one(i):
            try:
                u = accounts.verify(f"u{i}", "pw")
                pod = accounts.ensure_pod(u["username"])
                out[i] = (pod, accounts.session_new(u["username"], f"ip{i}"))
            except Exception as e:
                errs.append(e)
        ts = [threading.Thread(target=one, args=(i,)) for i in range(8) for _ in range(3)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errs, [])
        self.assertEqual(sorted(accounts.pod_of(f"u{i}") for i in range(8)), list(range(8)))   # eight accounts, eight pods
        for i in range(8):
            self.assertEqual(accounts.session_user(out[i][1])["tenant"], accounts.pod_of(f"u{i}"))
            self.assertFalse(self.stored()["users"][f"u{i}"]["password"].startswith("sha256:"))


class Tokens(Base):
    def test_token_round_trip_hashed_at_rest(self):
        accounts.add("a", "pw")
        tok = accounts.token_new("a", "ci")
        self.assertTrue(tok.startswith("evp_"))
        self.assertEqual(accounts.token_user(tok), "a")
        self.assertNotIn(tok, self.text(accounts.PATH))
        self.assertEqual([t["name"] for t in accounts.tokens_of("a")], ["ci"])
        accounts.token_revoke("a", "ci")
        self.assertIsNone(accounts.token_user(tok))

    def test_tokens_made_before_the_switch_keep_working(self):
        accounts.add("a", "pw")
        old = "evp_" + "x" * 43
        accounts.import_tokens({hashlib.sha256(old.encode()).hexdigest(): {"user": "a", "name": "old", "created": 5}})
        self.assertEqual(accounts.token_user(old), "a")
        self.assertIsNone(accounts.token_user("evp_unknown"))

    def test_a_carry_over_happens_once_and_only_for_accounts_that_exist(self):
        accounts.add("a", "pw")
        mine, gone = "evp_" + "m" * 43, "evp_" + "g" * 43
        legacy = {hashlib.sha256(mine.encode()).hexdigest(): {"user": "a", "name": "ci", "created": 5},
                  hashlib.sha256(gone.encode()).hexdigest(): {"user": "deleted-long-ago", "name": "x", "created": 5}}
        self.assertEqual(accounts.import_tokens(legacy, once="state.json"), 1)
        self.assertIsNone(accounts.token_user(gone))
        accounts.token_revoke("a", "ci")
        accounts.add("deleted-long-ago", "pw")                  # the name is made again: its old token never comes back
        self.assertEqual(accounts.import_tokens(legacy, once="state.json"), 0)
        self.assertIsNone(accounts.token_user(mine))
        self.assertIsNone(accounts.token_user(gone))


class SqlDoor(Base):
    """Every query twinax's other modules send to EVE-NG's database today, answered from the store in the same shape
    (rows of text, NULL as "NULL"), so those modules need no change at the switch."""
    def setUp(self):
        super().setUp()
        accounts.add("admin", "pw", name="Admin", email="a@x", pod=0)
        accounts.add("bob", "pw", pod=2)
        accounts.add("nopod", "pw")

    def test_reads(self):
        q = accounts.sql
        self.assertEqual(q("select username from users where username='bob'"), [["bob"]])
        self.assertEqual(q("select username from users where username='zed'"), [])
        self.assertEqual(q("select username from users order by username"), [["admin"], ["bob"], ["nopod"]])
        self.assertEqual(q("select username from users"), [["admin"], ["bob"], ["nopod"]])
        self.assertEqual(sorted(q("select id, username from pods")), [["0", "admin"], ["2", "bob"]])
        self.assertEqual(q("select id from pods where username='bob'"), [["2"]])
        self.assertEqual(q("select id from pods where username='nopod'"), [])
        self.assertEqual(q("select username from pods where id=2"), [["bob"]])
        self.assertEqual(q("select username from pods where id=9"), [])
        self.assertEqual(q("select folder from users where username='bob'"), [["NULL"]])
        self.assertEqual(q("select username, folder, email, name from users order by username")[0], ["admin", "NULL", "a@x", "Admin"])

    def test_anything_else_is_refused_loudly(self):
        for q in ("select password from users where username='admin'", "drop table users", "select * from users",
                  "update users set role='admin'"):
            with self.assertRaises(accounts.NoSuchQuery):
                accounts.sql(q)

    def test_every_query_in_the_tree_is_answered(self):
        """The ratchet: a new `sql(...)` call somewhere in twinax must be one this door answers."""
        import re
        root = os.path.join(os.path.dirname(__file__), "..", "..")
        seen = []
        for name in sorted(os.listdir(root)):
            if not name.endswith(".py") or name in ("accounts.py", "core.py", "firstrun.py"):
                continue                                    # core's own two (the token's session) and firstrun's go at the switch
            with open(os.path.join(root, name)) as f:
                src = f.read()
            for m in re.finditer(r"""\bsql\(\s*f?(["'])((?:(?!\1).)*)\1""", src):
                seen.append((name, m.group(2)))
        self.assertGreaterEqual(len(seen), 12)
        for name, q in seen:
            q = re.sub(r"\{re\.sub\([^}]*\)\}|\{[^}]*\}", "bob", q)                     # the name a call puts in
            q = q.replace("id=bob", "id=2")
            if q.startswith("insert into users"):
                continue                                    # the statement continues on the next source line: tested above
            try:
                accounts.sql(q)
            except accounts.NoSuchQuery:
                self.fail(f"{name}: no answer for {q!r}")



class ReviewFixes(Base):
    """The accounts/API review of 12-05: a full disk or a damaged file never locks everyone out, a new password ends the
    other sessions, the fresh install's made-up account gives way to an imported one, key derivations are capped."""

    def full_disk(self, *names):
        real = accounts._write
        def write(path, d, keep=None):
            if os.path.basename(path) in names:
                raise OSError(28, "No space left on device")
            return real(path, d, keep)
        return patch.object(accounts, "_write", write)

    def test_a_full_disk_never_stops_a_sign_in(self):
        accounts.import_users([eve_row("alice", "pw")])                                # an old hash, no pod yet
        with self.full_disk("accounts.json", "sessions.json"), patch("builtins.print") as said:
            u = accounts.verify("alice", "pw")                                           # the hash upgrade is refused by the disk
            self.assertEqual(u["username"], "alice")
            pod = accounts.ensure_pod("alice")                                           # so is the first pod
            t = accounts.session_new("alice", "ip")                                      # and the session
            self.assertEqual(accounts.session_user(t)["tenant"], pod)
            accounts.set_folder("alice", "/x")
            accounts.set_pod_lab(pod, "/x/a.yaml")
            accounts.remember("alice", html5=1)
            accounts.flush(force=True)                                                   # still full: said once, still held
        texts = [c[0][0] for c in said.call_args_list]
        self.assertEqual(sum("accounts.json not written" in x for x in texts), 1)
        self.assertEqual(sum("sessions.json not written" in x for x in texts), 1)
        self.assertEqual(accounts.session_user(t)["lab"], "/x/a.yaml")
        self.assertTrue(self.stored()["users"]["alice"]["password"].startswith("sha256:"))
        accounts.flush()                                                                 # the disk has room again
        stored = self.stored()["users"]["alice"]
        self.assertEqual((stored["folder"], stored["lab"], stored["pod"], stored["html5"]), ("/x", "/x/a.yaml", pod, 1))
        self.assertFalse(stored["password"].startswith("sha256:"))
        accounts.forget()
        self.assertEqual(accounts.session_user(t)["username"], "alice")                # the session reached the disk too

    def test_flush_keeps_its_pace_and_the_stop_forces_it(self):
        accounts.add("a", "pw", pod=0)
        t = accounts.session_new("a", "ip")
        before = os.stat(accounts.SESSIONS).st_mtime_ns
        time.sleep(0.01)
        accounts.session_user(t)                                                         # renewed: due within a minute
        accounts.flush()
        self.assertEqual(os.stat(accounts.SESSIONS).st_mtime_ns, before)               # the 5 s loop does not write it yet
        accounts.flush(force=True)
        self.assertNotEqual(os.stat(accounts.SESSIONS).st_mtime_ns, before)            # the stop does
        before = os.stat(accounts.SESSIONS).st_mtime_ns
        accounts.session_user(t)
        later = time.time() + accounts.SAVE_EVERY_S + 1
        with patch.object(accounts.time, "time", lambda: later):
            accounts.flush()
        self.assertNotEqual(os.stat(accounts.SESSIONS).st_mtime_ns, before)

    def test_a_session_write_never_holds_the_lock(self):
        accounts.add("a", "pw", pod=0)
        t = accounts.session_new("a", "ip")
        inside, go = threading.Event(), threading.Event()
        real = accounts._write
        def slow(path, d, keep=None):
            if path == accounts.SESSIONS:
                inside.set()
                go.wait(5)
            return real(path, d, keep)
        with patch.object(accounts, "_write", slow):
            w = threading.Thread(target=accounts.flush, kwargs={"force": True})
            accounts.session_user(t)
            w.start()
            self.assertTrue(inside.wait(5))
            started = time.monotonic()
            self.assertEqual(accounts.session_user(t)["username"], "a")                 # answered while the disk is slow
            self.assertLess(time.monotonic() - started, 1)
            go.set()
            w.join(5)

    def test_a_new_password_ends_every_other_session(self):
        """The fresh-install stranger: someone typed the default password first; the owner signs in and changes it."""
        accounts.add("admin", "twinax", pod=0, pristine=True)
        stranger = accounts.session_new("admin", "10.0.0.66")
        owner = accounts.session_new("admin", "10.0.0.2")
        accounts.set_password("admin", "mine-now", keep=[owner])
        self.assertIsNone(accounts.session_user(stranger))
        self.assertEqual(accounts.session_user(owner)["username"], "admin")
        accounts.forget()
        self.assertIsNone(accounts.session_user(stranger))                              # also after a restart
        accounts.set_password("admin", "again")                                         # an admin's change for another account
        self.assertIsNone(accounts.session_user(owner))

    def test_a_made_up_account_gives_way_to_an_imported_one(self):
        accounts.add("admin", "twinax", name="Administrator", pod=0, pristine=True)
        self.assertTrue(accounts.pristine())
        squatter = accounts.session_new("admin", "10.0.0.66")
        got = accounts.import_users([eve_row("admin", "real-one", pod=0, folder="/mine"), eve_row("bob", "pw", pod=1)])
        self.assertEqual(got, {"added": ["admin", "bob"], "kept": [], "replaced": ["admin"], "refused": []})
        self.assertIsNone(accounts.verify("admin", "twinax"))
        self.assertEqual(accounts.verify("admin", "real-one")["folder"], "/mine")
        self.assertIsNone(accounts.session_user(squatter))
        self.assertFalse(accounts.pristine())
        self.assertNotIn("pristine", json.dumps(accounts.users()))

    def test_a_changed_made_up_account_is_never_replaced(self):
        for change in (lambda: accounts.set_password("admin", "mine"), lambda: accounts.edit("admin", email="me@x"),
                       lambda: accounts.token_new("admin", "ci")):
            accounts.delete("admin")
            accounts.add("admin", "twinax", pod=0, pristine=True)
            change()
            self.assertFalse(accounts.pristine())
            self.assertEqual(accounts.import_users([eve_row("admin", "eve")])["kept"], ["admin"])
            self.assertIsNone(accounts.verify("admin", "eve"))

    def test_tokens_wait_for_the_pass_that_carries_their_accounts(self):
        accounts.add("admin", "twinax", pod=0, pristine=True)
        tok = "evp_" + "t" * 43
        legacy = {hashlib.sha256(tok.encode()).hexdigest(): {"user": "carol", "name": "ci", "created": 5}}
        self.assertEqual(accounts.import_tokens(legacy, once="state.json", record=False), 0)   # no account carried over yet
        accounts.import_users([eve_row("carol", "pw")])
        self.assertEqual(accounts.import_tokens(legacy, once="state.json", record=True), 1)
        self.assertEqual(accounts.token_user(tok), "carol")
        self.assertEqual(accounts.import_tokens(legacy, once="state.json"), 0)

    def test_key_derivations_are_capped(self):
        accounts.add("a", "pw")
        busy, top, guard = [0], [0], threading.Lock()
        real = accounts.hashlib.scrypt
        def counted(*a, **kw):
            with guard:
                busy[0] += 1
                top[0] = max(top[0], busy[0])
            time.sleep(0.05)
            try:
                return real(*a, **kw)
            finally:
                with guard:
                    busy[0] -= 1
        with patch.object(accounts.hashlib, "scrypt", counted):
            ts = [threading.Thread(target=f) for i in range(12) for f in (lambda: accounts.verify("a", "pw"),
                                                                           lambda: accounts.verify("nobody", "x"),
                                                                           lambda: accounts.has_password("a", f"x{i}"))]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(top[0], accounts.KDF_AT_ONCE)

    def test_the_default_password_check_is_kept_while_the_hash_is_the_same(self):
        accounts.add("admin", "twinax")
        with patch.object(accounts, "_check", wraps=accounts._check) as checked:
            for _ in range(5):
                self.assertTrue(accounts.has_password("admin", "twinax"))
            self.assertEqual(checked.call_count, 1)
            accounts.set_password("admin", "better")
            self.assertFalse(accounts.has_password("admin", "twinax"))
            self.assertEqual(checked.call_count, 2)

    def test_a_failed_old_password_costs_as_much_as_any_other(self):
        accounts.import_users([eve_row("alice", "s3cret"), {"username": "no-password", "password": ""}])
        accounts.verify("nobody", "warm-up")
        with patch.object(accounts, "_burn") as burnt:
            self.assertIsNone(accounts.verify("alice", "wrong"))
            self.assertIsNone(accounts.verify("no-password", "wrong"))
            self.assertEqual(burnt.call_count, 2)
            accounts.verify("alice", "s3cret")
            self.assertEqual(burnt.call_count, 2)

class FullReviewD(Base):
    """Full review 12-06, items D9 (a deleted account's tokens came back for a new account of its name), D15 (a revoked
    token still worked from the service's cache), D18 (a restore swapped accounts.json under no lock)."""
    def test_revoke_answers_the_hashes_it_removed(self):
        accounts.add("a", "pw")
        tok = accounts.token_new("a", "ci")
        self.assertEqual(accounts.token_revoke("a", "ci"), [hashlib.sha256(tok.encode()).hexdigest()])
        self.assertEqual(accounts.token_revoke("a", "ci"), [])

    def test_an_old_token_never_comes_back_for_a_new_account_of_a_deleted_name(self):
        accounts.add("bob", "pw")
        legacy = {"b" * 64: {"user": "bob", "name": "old", "created": 1}}
        self.assertEqual(accounts.import_tokens(legacy), 1)
        accounts.delete("bob")
        accounts.add("bob", "other")                       # another person, same name
        self.assertEqual(accounts.import_tokens(legacy), 0)
        self.assertIsNone(accounts.token_user("x"))
        accounts.import_users([eve_row("carl", "pw")])     # the old account itself, imported: its own tokens may come
        accounts.delete("carl")
        accounts.import_users([eve_row("carl", "pw")])
        self.assertEqual(accounts.import_tokens({"c" * 64: {"user": "carl", "name": "t", "created": 1}}), 1)

    def test_only_names_the_accounts_whose_tokens_may_come(self):
        accounts.add("a", "pw"); accounts.add("b", "pw")
        got = accounts.import_tokens({"a" * 64: {"user": "a"}, "b" * 64: {"user": "b"}}, only={"a"})
        self.assertEqual(got, 1)
        self.assertEqual(sorted(t["user"] for t in self.stored()["tokens"].values()), ["a"])

    def test_delete_drops_the_services_copy_of_the_tokens(self):
        import types
        fake = types.SimpleNamespace(tokens={"1" * 64: {"user": "Bob"}, "2" * 64: {"user": "ann"}}, lock=threading.Lock(),
                                     _token_cookie={"1" * 64: ("c", 0)}, saved=[])
        fake.save_state = lambda: fake.saved.append(dict(fake.tokens))
        accounts.add("bob", "pw")
        with patch.dict(sys.modules, {"core": fake}):
            accounts.delete("bob")
        self.assertEqual(list(fake.tokens), ["2" * 64])
        self.assertEqual(fake._token_cookie, {})
        self.assertEqual(len(fake.saved), 1)

    def test_a_replaced_store_is_read_again_and_no_change_lands_in_between(self):
        accounts.add("a", "pw")
        other = {"version": 1, "users": {"z": {"username": "z", "password": "none:", "role": "admin"}}, "tokens": {}}
        blocked = []
        with accounts.replaced():
            t = threading.Thread(target=lambda: blocked.append(accounts.add("late", "pw")))
            t.start()
            t.join(0.3)
            self.assertTrue(t.is_alive())                  # a change waits for the swap
            with open(accounts.PATH, "w") as f:
                json.dump(other, f)
        t.join(5)
        self.assertEqual(sorted(accounts.users()), ["late", "z"])     # the new file, then the change on top of it


class ReviewOfTheFixesD(Base):
    """Review of the full review's fixes, D2: replaced() took `_lock` and then flushed the sessions (`_sess_io`), the
    reverse of every other path; a sessions write in flight then hung every request and the 5 s loop for good."""
    def test_a_restore_never_deadlocks_against_a_sessions_write(self):
        # in a child process with a time limit: a deadlock holds `_lock` for good, and this test's own cleanup would hang
        # on it (and the suite with it) instead of failing
        prog = r"""
import os, sys, threading, time
sys.path.insert(0, sys.argv[1])
import accounts
d = sys.argv[2]
accounts.PATH, accounts.SESSIONS, accounts.SHARED = d + "/accounts.json", d + "/sessions.json", d + "/shared_pods.json"
accounts.add("a", "pw")
accounts.session_new("a", "10.0.0.1")
in_write, go, real = threading.Event(), threading.Event(), accounts._write
def slow(path, dd, keep=None):
    if path == accounts.SESSIONS and threading.current_thread().name == "writer":
        in_write.set()                         # holds _sess_io, not _lock: a write's fsync on a slow disk
        go.wait(5)
    return real(path, dd, keep=keep)
accounts._write = slow
done = []
def restore():
    with accounts.replaced():
        done.append(1)
with accounts._lock:
    accounts._sess["dirty"] = True
w = threading.Thread(target=accounts._save_sessions, name="writer", daemon=True)
w.start()
assert in_write.wait(5)
with accounts._lock:
    accounts._sess["dirty"] = True             # a sign-in renewed meanwhile: the restore's flush has work
r = threading.Thread(target=restore, daemon=True)
r.start()
time.sleep(0.3)
go.set()
w.join(5); r.join(5)
print("DEADLOCK" if (w.is_alive() or r.is_alive()) else ("DONE" if done == [1] and accounts.verify("a", "pw") else "WRONG"), flush=True)
os._exit(0)
"""
        import subprocess
        here = os.path.join(os.path.dirname(__file__), "..", "..")
        try:
            out = subprocess.run([sys.executable, "-c", prog, os.path.abspath(here), self.dir], capture_output=True,
                                 text=True, timeout=60).stdout
        except subprocess.TimeoutExpired:
            out = "HUNG"
        self.assertEqual(out.strip().splitlines()[-1:], ["DONE"], "deadlock between replaced() and a sessions write")

"""Rights that travel with accounts, on the real account store and the real rights file (policy.json): an old server's
accounts brought in (policy.bring_accounts) and an older backup put back (backup._data_phase). The restore's own tests
use stand-ins for both, so what they did to each other was never run (independent read of 12-15, rows 1, 4, 9, 13, 15,
16, 22). Offline: temporary folders only."""
import importlib.util, inspect, json, os, shutil, sys, tempfile, unittest
from unittest.mock import patch

EV = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, EV)
with patch("os.makedirs"):                      # core makes its folders under /opt at import
    import core
import accounts, policy                         # noqa: E402

HASH = "ab" * 32
ADMIN, USER = {"role": "admin"}, {"role": "user"}


def real_backup():
    """backup.py over the real core: another test file keeps one over a stand-in under the usual name."""
    spec = importlib.util.spec_from_file_location("backup_over_core", os.path.join(EV, "backup.py"))
    m = importlib.util.module_from_spec(spec)
    with patch.dict(core.EXTRA_ROUTES), patch.object(core, "TICKS", []), patch("os.makedirs"), patch.dict(sys.modules, {"core": core}):
        spec.loader.exec_module(m)
    return m


def late_database(rows):
    """The switch from the old server's own database, as core.py's loop makes it (before 12-15 it had no word to say so:
    the two tests below then show what it did with the accounts, not a missing argument)."""
    own = {"own": True} if "own" in inspect.signature(policy.bring_accounts).parameters else {}
    return policy.bring_accounts(rows, **own)


class Stores(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp(prefix="rights-")
        self.addCleanup(shutil.rmtree, self.t, True)
        self.data = os.path.join(self.t, "data")
        os.mkdir(self.data)
        at = lambda n: os.path.join(self.data, n)
        for p in (patch.multiple(accounts, PATH=at("accounts.json"), SESSIONS=at("sessions.json"), SHARED=at("shared_pods.json")),
                  patch.object(policy, "POLICY", at("policy.json")), patch.dict(policy._cache, {"mtime": None, "data": {"users": {}}}),
                  patch.object(core, "DATA", self.data)):
            p.start()
            self.addCleanup(p.stop)
        self.forget()
        self.addCleanup(self.forget)

    def forget(self):
        accounts._users.update(data=None, sig=None)

    def stores(self):
        """The files of a server to start anew, their last good copies too: a store that is missing comes back from its own."""
        return [p for f in (accounts.PATH, policy.POLICY) for p in (f, f + ".prev") if os.path.exists(p)]

    def rights(self, d=None):
        if d is not None:
            with open(policy.POLICY, "w") as f:
                f.write(d if isinstance(d, str) else json.dumps(d))
            policy._cache["mtime"] = None
        with open(policy.POLICY) as f:
            return json.load(f)

    def fresh_server(self):
        """A server just installed: the account the service made up, and the rights file its first ticks wrote."""
        accounts.add("admin", "twinax-test", name="Administrator", pod=0, pristine=True)
        with patch.object(core, "sql", lambda q: [["admin"]]):
            self.assertTrue(policy.write_entries())

    def row(self, name, **more):
        return {"username": name, "password": HASH, **more}


class Brought(Stores):
    def test_an_import_that_fails_leaves_a_fresh_server_its_administrator(self):
        """Row 1: the made-up admin is in the store before and after a failed import; it was counted as brought and kept
        the old server's "user" entry: no administrator was left."""
        self.fresh_server()
        rows = [self.row("admin", rights={"role": "user", "folder_lock": True, "home": "/a"}), self.row("bob")]
        with patch.object(accounts, "import_users", lambda r: (_ for _ in ()).throw(OSError(28, "No space left on device"))):
            with self.assertRaises(OSError):
                policy.bring_accounts(rows)
        self.assertEqual(policy.role_of("admin"), "admin")
        self.assertEqual(self.rights()["users"], {"admin": ADMIN})
        self.assertNotIn("bringing", self.rights())

    def test_an_import_that_is_killed_leaves_a_fresh_server_its_administrator(self):
        """Row 1, the kill: nothing of the import's own clean-up runs. The next tick, or the next import, puts it right."""
        self.fresh_server()
        rows = [self.row("admin", rights=USER), self.row("bob")]
        pid = os.fork()
        if pid == 0:
            accounts.import_users = lambda r: os._exit(9)
            try:
                policy.bring_accounts(rows)
            finally:
                os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 9)
        policy._cache["mtime"] = None
        policy._entries_tick()
        self.assertEqual(policy.role_of("admin"), "admin")
        self.assertEqual(self.rights()["users"], {"admin": ADMIN})
        got = policy.bring_accounts(rows)                           # and the same import again brings them as they were
        self.assertEqual((sorted({*got["added"], *got["replaced"]}), policy.role_of("admin")), (["admin", "bob"], "user"))

    def test_a_kill_after_the_accounts_came_keeps_the_rights_they_brought(self):
        self.fresh_server()
        real = accounts.import_users
        pid = os.fork()
        if pid == 0:
            accounts.import_users = lambda r: (real(r), os._exit(9))
            try:
                policy.bring_accounts([self.row("bob", rights={"role": "user", "home": "/bob"})])
            finally:
                os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 9)
        policy._cache["mtime"] = None
        self.forget()
        policy._entries_tick()
        self.assertIn("bob", accounts.users())
        self.assertEqual(self.rights()["users"], {"admin": ADMIN, "bob": {"role": "user", "home": "/bob"}})
        self.assertNotIn("bringing", self.rights())

    def test_accounts_that_came_are_said_to_have_come_when_only_the_note_stays(self):
        """The note's removal fails (a disk full by then): the accounts are here, so the import answers; the tick drops it."""
        self.fresh_server()
        real, imported = policy.save, []
        def save(d):
            if imported and "bringing" not in d:
                raise OSError(28, "No space left on device")
            real(d)
        real_import = accounts.import_users
        with patch.object(policy, "save", save), \
                patch.object(accounts, "import_users", lambda r: (imported.append(1), real_import(r))[1]):
            got = policy.bring_accounts([self.row("bob")])
        self.assertEqual(got["added"], ["bob"])
        self.assertIn("bringing", self.rights())
        policy._cache["mtime"] = None
        policy._entries_tick()
        self.assertEqual(self.rights()["users"], {"admin": ADMIN, "bob": ADMIN})
        self.assertNotIn("bringing", self.rights())

    def test_a_server_left_with_no_administrator_is_said(self):
        """Row 9: every account brought was a "user" there, the made-up administrator's place taken: exit 0, nobody can
        manage the server."""
        self.fresh_server()
        self.assertTrue(policy.bring_accounts([self.row("admin", rights=USER), self.row("bob", rights=USER)]).get("no_admin"))
        self.assertFalse(policy.bring_accounts([self.row("eve")]).get("no_admin"))

    def test_an_administrator_who_cannot_sign_in_is_none(self):
        """Readers 12-15, M4: the only administrator brought had ended there, or came without a usable password: exit 0, and
        nobody can manage the server."""
        for why, row in (("his time in the rights file is over", self.row("admin", rights={"role": "admin", "valid_to": 1000})),
                         ("the account has ended", self.row("admin", expiration=1000)),
                         ("no password twinax can check", {**self.row("admin"), "password": None})):
            with self.subTest(why):
                for p in self.stores():
                    if os.path.exists(p):
                        os.remove(p)
                self.forget()
                policy._cache["mtime"] = None
                self.fresh_server()
                self.assertTrue(policy.bring_accounts([row, self.row("bob", rights=USER)])["no_admin"])

    def test_an_entry_that_cannot_be_judged_is_no_administrator_and_stops_nothing(self):
        """Readers 12-15, R5: one malformed entry ended a restore or an import that was done with an error."""
        self.fresh_server()
        for bad in ({"role": "admin", "valid_to": "2027-01-01"}, "admin", ["admin"]):
            with policy.writing():
                d = policy.fresh()
                d["users"]["admin"] = bad
                policy.save(d)
            self.assertEqual(policy.managers(), [], bad)

    def test_an_upgraded_server_whose_rights_file_names_only_a_locked_user_keeps_its_administrators(self):
        """Readers 12-15, M5: a file without the mark gave an account with no entry the administrator's role. Its database
        answered late: the mark was written for the made-up account, and the file's one entry made it cover them all."""
        locked = {"role": "user", "folder_lock": True, "home": "/bob"}
        self.rights({"users": {"bob": locked}})
        accounts.add("admin", "twinax-test", name="Administrator", pod=0, pristine=True)
        with patch.object(core, "sql", lambda q: [["admin"]]):
            self.assertTrue(policy.write_entries())
        policy.bring_accounts([self.row("boss"), self.row("bob")], own=True)
        self.assertEqual((policy.role_of("boss"), self.rights()["users"]["bob"]), ("admin", locked))

    def test_the_made_up_accounts_entry_is_never_the_old_accounts_of_its_name(self):
        """Readers 12-15, M6: the old "admin" was a "user" there; the made-up one's entry made it an administrator. One that
        server's own file had stands."""
        self.fresh_server()
        policy.bring_accounts([self.row("admin", role="user"), self.row("boss")], own=True)
        self.assertEqual((policy.role_of("admin"), policy.role_of("boss")), ("user", "admin"))
        for p in self.stores():
            os.remove(p)
        self.forget()
        own = {"role": "admin", "max_nodes": 5}
        self.rights({"users": {"admin": own}})
        self.fresh_server()
        policy.bring_accounts([self.row("admin", role="user")], own=True)
        self.assertEqual(self.rights()["users"]["admin"], own)

    def test_an_upgraded_server_whose_database_answers_late_gives_no_account_more(self):
        """Row 16: the old server's own rights file, its mark set, names only admin; its database answers after the
        made-up account was made: the others were "user" there and came as administrators."""
        self.rights({"users": {"admin": ADMIN}, "entries_written": True})        # kept by the upgrade
        accounts.add("admin", "twinax-test", name="Administrator", pod=0, pristine=True)
        policy._entries_tick()
        late_database([self.row("admin"), self.row("bob")])
        self.assertEqual((policy.role_of("admin"), policy.role_of("bob")), ("admin", "user"))

    def test_a_fresh_server_whose_old_database_answers_late_still_brings_administrators(self):
        self.fresh_server()
        late_database([self.row("admin"), self.row("bob"), self.row("eve", role="user")])
        self.assertEqual([policy.role_of(n) for n in ("admin", "bob", "eve")], ["admin", "admin", "user"])

    def test_an_old_entry_that_names_no_role_was_an_administrators(self):
        """Row 22: role_of reads such an entry as "admin"; the import wrote "user" into it."""
        self.fresh_server()
        policy.bring_accounts([self.row("bob", rights={"max_nodes": 5}), self.row("eve", rights={"role": "root"})])
        self.assertEqual(self.rights()["users"]["bob"], {"max_nodes": 5, "role": "admin"})
        self.assertEqual(self.rights()["users"]["eve"], USER)


class Restored(Stores):
    """An older backup (its accounts in a database dump): the accounts here stay, the missing ones come with the role they
    had there."""

    @classmethod
    def setUpClass(cls):
        cls.backup = real_backup()

    def older(self, users, rights=None):
        """The staged backup: `users` {name: role column or None}, `rights` its policy.json (None: it has none)."""
        tmp = os.path.join(self.t, "staged")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp + "/twinax-data")
        rows = ",".join(f"('{n}','{HASH}','','{n}',-1,'/',1,NULL,NULL,NULL,{repr(r) if r else 'NULL'})" for n, r in users.items())
        with open(tmp + "/eve_ng_db.sql", "w") as f:
            f.write("CREATE TABLE `users` (\n  `username` varchar(255) NOT NULL\n);\nINSERT INTO `users` (`username`, `password`, "
                    f"`email`, `name`, `expiration`, `folder`, `html5`, `cookie`, `session`, `ip`, `role`) VALUES {rows};\n")
        if rights is not None:
            with open(tmp + "/twinax-data/policy.json", "w") as f:
                f.write(rights if isinstance(rights, str) else json.dumps(rights))
        return tmp

    def journal(self):
        return {"has_sql": True, "has_accounts": False, "live_policy": policy.read_file(), "tokens": {},
                "live_accounts": sorted(accounts.taken_names())}

    def put_back(self, tmp, j=None):
        b = self.backup
        with patch.object(b.imagepaths, "IMAGES_ROOT", self.t + "/images"), patch.object(b, "_journal_write", lambda labs, j: None), \
                patch.object(b.imagepaths, "oci_root", lambda: self.t + "/oci"):
            note = b._data_phase(tmp, j or self.journal())
        policy._cache["mtime"] = None
        return note

    def test_only_an_account_that_is_here_keeps_its_live_rights(self):
        """Row 4: the entries of the made-up admin and of a deleted account were kept over the backup's: its locked "user"s
        came back as administrators."""
        self.fresh_server()
        accounts.add("sam", "twinax-test", name="Sam", pod=4)
        self.rights({"users": {"admin": ADMIN, "carl": ADMIN, "sam": {"role": "editor"}}, "entries_written": True})
        locked = {"role": "user", "folder_lock": True, "home": "/x"}
        tmp = self.older({"admin": None, "carl": None, "sam": None},
                         {"users": {"admin": locked, "carl": locked, "sam": USER}, "entries_written": True})
        self.put_back(tmp)
        self.assertEqual(sorted(accounts.users()), ["admin", "carl", "sam"])
        self.assertEqual(self.rights()["users"], {"admin": locked, "carl": locked, "sam": {"role": "editor"}})

    def test_a_restore_cut_once_its_accounts_are_in_gives_the_same_rights_when_it_is_finished(self):
        self.fresh_server()
        self.rights({"users": {"admin": ADMIN, "carl": ADMIN}, "entries_written": True})
        there = {"users": {"admin": USER, "carl": USER}, "entries_written": True}
        tmp, j = self.older({"admin": None, "carl": None}, there), self.journal()
        with patch.object(policy, "add_entries", lambda *a, **k: (_ for _ in ()).throw(SystemExit(143))):
            with self.assertRaises(SystemExit):
                self.put_back(tmp, j)
        self.assertIn("carl", accounts.users())
        policy._cache["mtime"] = None
        self.put_back(tmp, j)
        self.assertEqual(self.rights()["users"], there["users"])

    def test_the_made_up_accounts_place_is_taken_the_same_when_the_restore_was_cut(self):
        """Readers 12-15, M3: no rights file in the backup, `admin` a "user" there. Cut once the accounts were in, then
        finished: `admin` was not known as one this restore adds and kept the made-up one's administrator entry."""
        for rights in (None, "{broken"):
            for cut in (False, True):
                with self.subTest(rights=rights, cut=cut):
                    for p in self.stores():
                        if os.path.exists(p):
                            os.remove(p)
                    self.forget()
                    self.fresh_server()
                    tmp, j = self.older({"admin": "user", "ann": "admin"}, rights), self.journal()
                    if cut:
                        with patch.object(policy, "add_entries", lambda *a, **k: (_ for _ in ()).throw(SystemExit(143))), \
                                self.assertRaises(SystemExit):
                            self.put_back(tmp, j)
                        policy._cache["mtime"] = None
                    self.put_back(tmp, j)
                    self.assertEqual((policy.role_of("admin"), policy.role_of("ann")), ("user", "user" if rights else "admin"))

    def test_a_restore_that_leaves_no_administrator_says_so(self):
        """Readers 12-15, M1: everyone in the backup was, or could only come as, a "user", and the made-up administrator's
        place was taken: the note said nothing and nobody could manage the server. Both kinds of backup."""
        self.fresh_server()
        note = self.put_back(self.older({"admin": None, "bob": None}, {"users": {"admin": USER, "bob": USER}, "entries_written": True}))
        self.assertIn("accounts.py admin NAME", note)
        for p in self.stores():
            os.remove(p)
        self.forget()
        accounts.add("boss", "twinax-test")                                    # today's kind: its own account store, its rights
        with open(accounts.PATH) as f:                                         # file damaged
            theirs = f.read()
        os.remove(accounts.PATH)
        self.forget()
        self.fresh_server()
        tmp = os.path.join(self.t, "staged")
        shutil.rmtree(tmp)
        os.makedirs(tmp + "/twinax-data")
        for name, text in (("accounts.json", theirs), ("policy.json", "{broken")):
            with open(f"{tmp}/twinax-data/{name}", "w") as f:
                f.write(text)
        j = {**self.journal(), "has_sql": False, "has_accounts": True}
        self.assertIn("accounts.py admin NAME", self.put_back(tmp, j))
        self.rights({"users": {"boss": ADMIN}, "entries_written": True})       # with one, nothing is said
        os.remove(f"{tmp}/twinax-data/policy.json")
        self.assertNotIn("accounts.py admin NAME", self.put_back(tmp, j))

    def test_a_damaged_rights_file_never_takes_the_live_ones_place(self):
        """Row 13: it replaced the live file; the next start read no entry at all and made everyone an administrator."""
        for text in ("{broken", "[]", '{"users": []}'):
            with self.subTest(text):
                for p in self.stores():
                    if os.path.exists(p):
                        os.remove(p)
                self.forget()
                accounts.add("sam", "twinax-test", name="Sam", pod=4)
                self.rights({"users": {"sam": USER}, "entries_written": True})
                note = self.put_back(self.older({"ann": None}, text))
                self.assertEqual(self.rights(), {"users": {"sam": USER, "ann": USER}, "entries_written": True})
                self.assertIn("policy.json) is damaged", note)

    def test_an_account_that_was_no_administrator_there_is_none_here(self):
        """Row 15, on the restore's side: the dump's own role column; and an entry a deleted account left here is never
        the returning one's."""
        self.fresh_server()
        self.rights({"users": {"admin": ADMIN, "bob": ADMIN}, "entries_written": True})
        note = self.put_back(self.older({"ann": "admin", "bob": "user", "eve": None}))
        self.assertEqual([policy.role_of(n) for n in ("ann", "bob", "eve")], ["admin", "user", "admin"])
        self.assertIn("not administrators there, nor here: bob", note)


if __name__ == "__main__":
    unittest.main()

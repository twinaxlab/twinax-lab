"""The move-in's copy step (movein/copystep.py, audit 12-08, M2), on the EVE fixture disk: images and device disks land
where twinax runs them, each verified; a second run (the cut-over's top-up) copies nothing unchanged, never overwrites a
file changed here since, and still brings what changed on the old server; several users' copies of one device: the
newest is used, the others kept and named; the old Clouds' cards are fixed in the master's table."""
import hashlib, io, json, os, re, shutil, struct, subprocess, sys, tarfile, tempfile, time, types, unittest, unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
sys.path.insert(0, HERE)                             # movein_lock, when this file is run alone
import labstore, registry
from movein import common, containerd, copystep
import movein_lock  # noqa: F401  (the copy step's rawdb.clean takes the machine-wide lock: a test's own)

FIX = os.path.join(HERE, "..", "movein-fixtures", "eve")
L1 = "8f2c1d4e-1111-4a5b-9c0d-0123456789ab"


def sha(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def leaf(tree):
    """A bbolt leaf page of {key: bytes | {a bucket}}, its buckets inside their values."""
    rows = [(k.encode(), struct.pack("<QQ", 0, 0) + leaf(v) if isinstance(v, dict) else v, isinstance(v, dict)) for k, v in sorted(tree.items())]
    heads, body, at = b"", b"", 16 * len(rows)
    for i, (k, v, b) in enumerate(rows):
        heads += struct.pack("<IIII", int(b), at + len(body) - 16 * i, len(k), len(v))
        body += k + v
    return struct.pack("<QHHI", 0, 2, len(rows), 0) + heads + body


def bolt(path, tree=None, page=None):
    """A bbolt file: two meta pages (the second newer), then a branch page over the root's leaf."""
    def meta(n, root):
        m = struct.pack("<IIIIQQQQQ", 0xED0CDAED, 2, 4096, 0, root, 0, 0, 9, n)
        h = 0xcbf29ce484222325
        for b in m:
            h = (h ^ b) * 0x100000001b3 & 0xffffffffffffffff
        return (struct.pack("<QHHI", n, 4, 0, 0) + m + struct.pack("<Q", h)).ljust(4096, b"\0")
    branch = page or struct.pack("<QHHI", 2, 1, 1, 0) + struct.pack("<IIQ", 16, 0, 3)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(meta(0, 99) + meta(1, 2) + branch.ljust(4096, b"\0") + leaf(tree or {}).ljust(4096, b"\0"))


class Base(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.src = os.path.join(self.t, "old")
        shutil.copytree(FIX, self.src, symlinks=True)
        self.images, self.labs, self.data = (os.path.join(self.t, x) for x in ("images", "labs", "data"))
        self.rebased = []

    def tearDown(self):
        shutil.rmtree(self.t, ignore_errors=True)

    def go(self, do, rebase=None, cards=("eth1",)):
        src = common.Source(self.src)
        c = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda paths: {},
                            rebase=rebase or (lambda old, new, where, dry_run: self.rebased.append((old, new, where)) or []),
                            card_here=lambda c: c in cards)
        return c.run(do, say=lambda _: None)


class Accounts(Base):
    """12-11: a disk move listed the old accounts and never wrote them. Now --do brings them through import_users (an
    account already here stays); the listing only names them; a password twinax cannot check comes without one, named."""

    def copier(self, got):
        src = common.Source(self.src)
        return copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {},
                               rebase=lambda *a, **k: [], import_users=lambda rows: got.extend(rows) or
                               {"added": [r["username"] for r in rows], "kept": [], "replaced": [], "refused": []})

    def all_admins(self):
        """Every account an administrator in the old database's own role column, as that platform makes them: what is
        tested then is the rights file alone."""
        dump = os.path.join(self.src, "root", "eve_ng_db.sql")
        with open(dump, encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(text.count("'user','/Bob'"), 1)
        with open(dump, "w", encoding="utf-8") as f:
            f.write(text.replace("'user','/Bob'", "'admin','/Bob'"))

    def test_listing_names_them_and_writes_nothing(self):
        got = []
        rep = self.copier(got).run(False, lambda _: None)
        self.assertEqual(got, [])
        self.assertEqual(rep["accounts"]["listed"], ["admin", "bob"])

    def test_copy_brings_them_with_their_pod_and_password(self):
        got, said = [], []
        rep = self.copier(got).run(True, said.append)
        rows = {r["username"]: r for r in got}
        self.assertEqual(sorted(rows), ["admin", "bob"])
        self.assertEqual(rows["admin"]["password"], "85262adf74518bbb70c7cb94cd6159d91669e5a81edf1efebd543eadbda9fa2b")
        self.assertEqual(rows["admin"]["cookie"], "cookie-a")
        self.assertIsNotNone(rows["admin"]["pod"])
        self.assertEqual(rep["accounts"]["added"], ["admin", "bob"])
        self.assertEqual(rep["accounts"]["no_password"], [])
        self.assertTrue([s for s in said if s.startswith("accounts: 2 brought")])

    def test_a_hash_twinax_cannot_check_is_named(self):
        got = []
        c = self.copier(got)
        for it in c.plan.accounts:
            if it.name == "bob":
                it.info["hash_kind"] = "bcrypt"
        rep = c.run(True, lambda _: None)
        self.assertEqual(rep["accounts"]["no_password"], ["bob"])

    def test_switched_off_stays_behind_and_a_lesser_role_is_named(self):
        """Review 12-11 item 1: every twinax account is an administrator; a PNETLab account switched off there signed
        in here with full rights."""
        got = []
        c = self.copier(got)
        for it in c.plan.accounts:
            if it.name == "bob":
                it.info["active"] = False                  # PNETLab's user_status 0
            if it.name == "admin":
                it.info["role"] = "student"
        said = []
        rep = c.run(True, said.append)
        self.assertEqual([r["username"] for r in got], ["admin"])
        self.assertFalse([r for r in got if {"active", "role", "hash_kind"} & set(r)])   # import_users' own row shape
        self.assertEqual(rep["accounts"]["inactive"], ["bob"])
        self.assertEqual(rep["accounts"]["role_was"], ["admin (student)"])
        self.assertTrue([s for s in said if "switched off there, not brought: bob" in s and "admin (student)" in s])

    def test_a_refusing_store_stops_nothing_else(self):
        """Review 12-11 item 2: the accounts ran before the ledger, the Clouds and the overlays; an error there left
        every device on its old image folder."""
        src = common.Source(self.src)
        rebased = []

        def refuse(rows):
            raise OSError(28, "No space left on device")
        rep = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {},
                              rebase=lambda old, new, where, dry_run: rebased.append(where) or [],
                              card_here=lambda c: True, import_users=refuse).run(True, lambda _: None)
        self.assertIn("No space left", rep["accounts"]["failed"])
        self.assertTrue(rebased)                                          # the overlays were pointed first
        self.assertTrue(os.path.isfile(os.path.join(self.data, "movein", "copied.json")))
        self.assertTrue([n for n in rep["notes"] if n.startswith("accounts: not brought")])
        with unittest.mock.patch.object(copystep, "copy", return_value=rep):
            self.assertEqual(copystep.main([self.src, "--do"]), 1)

    def test_into_the_real_store(self):
        """Through accounts.import_users itself, on a store of the test's own: both come, admin signs in with its old
        password (the fixture's sha256 of "eve")."""
        import accounts
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with unittest.mock.patch.multiple(accounts, PATH=d + "/accounts.json", SESSIONS=d + "/sessions.json",
                                          SHARED=d + "/shared_pods.json"):
            accounts._users.update(data=None, sig=None)
            self.addCleanup(accounts._users.update, data=None, sig=None)
            src = common.Source(self.src)
            rep = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {},
                                  rebase=lambda *a, **k: [], import_users=accounts.import_users).run(True, lambda _: None)
            self.assertEqual(sorted(rep["accounts"]["added"]), ["admin", "bob"])
            self.assertEqual(sorted(accounts.users()), ["admin", "bob"])
            self.assertIsNotNone(accounts.verify("admin", "eve"))
            self.assertIsNone(accounts.verify("admin", "wrong"))

    def test_the_accounts_brought_are_admins_on_a_server_with_written_entries(self):
        """Review 12-11 round 7, item 1: rights come from the policy; on a running server (entries written) an account
        brought with no entry was "user" while the run called it an administrator."""
        import accounts
        with unittest.mock.patch("os.makedirs"):          # core (under policy) makes its folders under /opt at import
            import policy
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with open(d + "/policy.json", "w") as f:
            json.dump({"users": {"admin": {"role": "admin"}}, "entries_written": True}, f)
        with unittest.mock.patch.multiple(accounts, PATH=d + "/accounts.json", SESSIONS=d + "/sessions.json",
                                          SHARED=d + "/shared_pods.json"), \
                unittest.mock.patch.object(policy, "POLICY", d + "/policy.json"), \
                unittest.mock.patch.dict(policy._cache, {"mtime": None}):
            accounts._users.update(data=None, sig=None)
            self.addCleanup(accounts._users.update, data=None, sig=None)
            self.assertEqual(policy.role_of("bob"), "user")             # before: what the gap gave
            self.all_admins()
            src = common.Source(self.src)
            rep = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {},
                                  rebase=lambda *a, **k: [], import_users=copystep._import_users).run(True, lambda _: None)
            self.assertIn("bob", rep["accounts"]["added"])
            self.assertEqual(policy.role_of("bob"), "admin")

    def bring(self, src, live, before=(), **more):
        """The copy of the disk `src` into a real store whose rights file holds `live` -> (report, rights file after it)."""
        import accounts
        with unittest.mock.patch("os.makedirs"):
            import policy
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with open(d + "/policy.json", "w") as f:
            json.dump(live, f)
        with unittest.mock.patch.multiple(accounts, PATH=d + "/accounts.json", SESSIONS=d + "/sessions.json",
                                          SHARED=d + "/shared_pods.json"), \
                unittest.mock.patch.object(policy, "POLICY", d + "/policy.json"), \
                unittest.mock.patch.dict(policy._cache, {"mtime": None}):
            accounts._users.update(data=None, sig=None)
            self.addCleanup(accounts._users.update, data=None, sig=None)
            for name, made_up in before:
                accounts.add(name, "twinax-test", name=name, pod=0 if name == "admin" else 3, pristine=made_up)
            s = common.Source(src)
            rep = copystep.Copier(s, common.scan(s), self.images, self.labs, self.data, held=lambda p: {}, rebase=lambda *a, **k: [],
                                  import_users=copystep._import_users, **more).run(True, lambda _: None)
            self.names = sorted(accounts.users())
            with open(d + "/policy.json") as f:
                return rep, json.load(f)["users"]

    def old_policy(self, text, rel="var/lib/twinax/data/policy.json"):
        p = os.path.join(self.src, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text if isinstance(text, str) else json.dumps(text))

    def test_an_account_the_old_rights_file_gave_no_entry_is_the_user_it_was_there(self):
        """Duet's round 3, E3-N2: once every account had been given its entry there, one without was a "user"; it came
        as an administrator. Before that mark, every account was one."""
        self.old_policy({"users": {"admin": {"role": "admin"}}})       # what that platform itself called a "user" is none
        self.assertEqual(self.bring(self.src, {"users": {}, "entries_written": True})[1]["bob"], {"role": "user"})   # here (row 15)
        self.all_admins()
        fresh = {"users": {"admin": {"role": "admin"}}, "entries_written": True}
        self.old_policy({"users": {"admin": {"role": "admin"}}, "entries_written": True})
        self.assertEqual(self.bring(self.src, fresh)[1]["bob"], {"role": "user"})
        self.old_policy({"users": {"admin": {"role": "admin"}}})
        self.assertEqual(self.bring(self.src, fresh)[1]["bob"], {"role": "admin"})

    def test_an_entry_left_here_under_a_brought_name_never_wins(self):
        """Duet's round 3, E3-N3: a deleted account's admin entry, or the made-up account's, was kept for the locked
        "user" of the same name. An account really here keeps its own, and is not said to have got the old one."""
        bob, adm = {"role": "user", "folder_lock": True, "home": "/bob"}, {"role": "user", "folder_lock": True, "home": "/a"}
        self.old_policy({"users": {"bob": bob, "admin": adm}, "entries_written": True})
        live = {"users": {"admin": {"role": "admin"}, "bob": {"role": "admin"}}, "entries_written": True}
        rep, users = self.bring(self.src, live, before=[("admin", True)])
        self.assertEqual((users["bob"], users["admin"]), (bob, adm))
        self.assertEqual(rep["accounts"]["rights_brought"], ["admin", "bob"])
        rep, users = self.bring(self.src, live, before=[("admin", False), ("bob", False)])
        self.assertEqual((users["bob"], users["admin"]), ({"role": "admin"}, {"role": "admin"}))
        self.assertEqual(rep["accounts"]["rights_brought"], [])

    def test_an_entry_under_another_case_never_gives_more_than_no_entry_did(self):
        """12-15 read, row 10: there, `bob` had no entry of his own (names are exact), so once the mark was set he was a
        "user"; here "Bob"'s administrator entry was taken for his. A near entry that gives less is kept to."""
        self.all_admins()
        live = {"users": {}, "entries_written": True}
        self.old_policy({"users": {"Bob": {"role": "admin"}, "admin": {"role": "admin"}}, "entries_written": True})
        self.assertEqual(self.bring(self.src, live)[1]["bob"], {"role": "user"})
        self.old_policy({"users": {"Bob": {"role": "user", "home": "/b"}, "admin": {"role": "admin"}}, "entries_written": True})
        self.assertEqual(self.bring(self.src, live)[1]["bob"], {"role": "user", "home": "/b"})

    def test_old_entries_that_differ_in_case_only_never_give_the_wrong_ones_rights(self):
        """Duet's round 3, E3-N3: "Bob" (admin) and "BOB" (user) were one entry, the last one read."""
        live = {"users": {}, "entries_written": True}
        self.old_policy({"users": {"Bob": {"role": "admin"}, "bob": {"role": "user", "home": "/b"}}})
        self.assertEqual(self.bring(self.src, live)[1]["bob"], {"role": "user", "home": "/b"})
        self.old_policy({"users": {"Bob": {"role": "admin"}, "BOB": {"role": "admin"}}})      # neither is his for sure
        self.assertEqual(self.bring(self.src, live)[1]["bob"], {"role": "user"})

    def test_an_extracted_backups_rights_file_is_read_where_twinax_packs_it(self):
        """Duet's round 3, E3-N4: a backup holds it under twinax-data/; it was looked for under data/ only, and every
        account came as an administrator."""
        box = os.path.join(self.t, "backup")
        os.makedirs(box)
        for name, at in (("labs", "opt/unetlab/labs"), ("addons", "opt/unetlab/addons"), ("eve_ng_db.sql", "root/eve_ng_db.sql")):
            shutil.move(os.path.join(self.src, at), os.path.join(box, name))
        self.src = box
        bob = {"role": "user", "folder_lock": True, "home": "/bob"}
        self.old_policy({"users": {"bob": bob, "admin": {"role": "admin"}}, "entries_written": True}, "twinax-data/policy.json")
        rep, users = self.bring(box, {"users": {}, "entries_written": True})
        self.assertIn("bob", rep["accounts"]["added"])
        self.assertEqual(users["bob"], bob)

    def test_a_backup_unpacked_without_its_data_folder_brings_no_account(self):
        """Final list 4: backup.json says it is twinax's own backup: its accounts had rights, and they are not here."""
        self.all_admins()
        box = os.path.join(self.t, "backup")
        os.makedirs(box)
        for name, at in (("labs", "opt/unetlab/labs"), ("addons", "opt/unetlab/addons"), ("eve_ng_db.sql", "root/eve_ng_db.sql")):
            shutil.move(os.path.join(self.src, at), os.path.join(box, name))
        self.src, live = box, {"users": {}, "entries_written": True}
        self.assertEqual(self.bring(box, live)[1]["bob"], {"role": "admin"})               # the old platform's own backup: as there
        with open(box + "/backup.json", "w") as f:
            f.write('{"created": 1}')
        for other in (False, True):                                                        # beside a data/ that is not twinax's too
            if other:
                os.makedirs(box + "/data")
                with open(box + "/data/x", "w") as f:
                    f.write("x")
            rep, _ = self.bring(box, live)
            self.assertEqual((self.names, "policy.json" in rep["accounts"].get("failed", "")), ([], True))
        os.makedirs(box + "/twinax-data")                                                 # all of it there, and no rights file:
        with open(box + "/twinax-data/state.json", "w") as f:                             # an early twinax, all administrators
            f.write("{}")
        self.assertEqual(self.bring(box, live)[1].get("bob"), {"role": "admin"})

    def test_an_entry_that_cannot_be_written_brings_no_account_and_the_rerun_brings_it_as_admin(self):
        """Review 12-11 round 8, item 1: the entry was written after the store; a full disk (or a signal) between the two
        left bob "kept" on every rerun with no entry, "user" for good, while the run said "administrators here"."""
        import accounts
        with unittest.mock.patch("os.makedirs"):
            import policy
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with open(d + "/policy.json", "w") as f:
            json.dump({"users": {"admin": {"role": "admin"}}, "entries_written": True}, f)
        self.all_admins()
        cut = [OSError(28, "No space left on device"), SystemExit(143)]     # a full disk, then a signal mid-import

        def run():
            src = common.Source(self.src)
            return copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {},
                                   rebase=lambda *a, **k: [], import_users=copystep._import_users).run(True, lambda _: None)
        with unittest.mock.patch.multiple(accounts, PATH=d + "/accounts.json", SESSIONS=d + "/sessions.json",
                                          SHARED=d + "/shared_pods.json"), \
                unittest.mock.patch.object(policy, "POLICY", d + "/policy.json"), \
                unittest.mock.patch.dict(policy._cache, {"mtime": None}):
            accounts._users.update(data=None, sig=None)
            self.addCleanup(accounts._users.update, data=None, sig=None)
            with unittest.mock.patch.object(policy, "save", lambda x: (_ for _ in ()).throw(cut[0])):
                rep = run()
            self.assertIn("failed", rep["accounts"])
            self.assertNotIn("bob", accounts.users())
            real_import = accounts.import_users
            with unittest.mock.patch.object(accounts, "import_users", lambda rows: (_ for _ in ()).throw(cut[1])):
                with self.assertRaises(SystemExit):
                    run()
            self.assertIsNone(policy.rule("bob"))                    # the entry given ahead went back with the cut run
            self.assertIs(accounts.import_users, real_import)
            rep = run()
            self.assertIn("bob", rep["accounts"]["added"])
            self.assertEqual(policy.role_of("bob"), "admin")

    def test_a_name_twinax_does_not_take_is_said(self):
        """Review 12-11 round 7, item 2: refused names were only inside the report's JSON."""
        src, said = common.Source(self.src), []
        rep = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {},
                              rebase=lambda *a, **k: [],
                              import_users=lambda rows: {"added": [], "kept": [], "replaced": [], "refused": ["bad name"]}
                              ).run(True, said.append)
        self.assertEqual(rep["accounts"]["refused"], ["bad name"])
        self.assertTrue([s for s in said if "not brought: bad name" in s])

    def test_a_hash_twinax_cannot_check_comes_as_no_password(self):
        """Review 12-11 round 5, item 1: a "scheme:..." value from the old disk was stored as it was, its cost trusted at
        sign-in (pbkdf2 with 10^12 rounds hung every sign-in); now it comes as "none:" and signs in with nothing."""
        import accounts
        dump = os.path.join(self.src, "root", "eve_ng_db.sql")
        text = open(dump, encoding="utf-8").read()
        with open(dump, "w", encoding="utf-8") as f:
            f.write(text.replace("81b637d8fcd2c6da6359e6963113a1170de795e4b725b84d1e0b4cfd9ec58ce9", "pbkdf2:1000000000000:QUFB:QUFB"))
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with unittest.mock.patch.multiple(accounts, PATH=d + "/accounts.json", SESSIONS=d + "/sessions.json",
                                          SHARED=d + "/shared_pods.json"):
            accounts._users.update(data=None, sig=None)
            self.addCleanup(accounts._users.update, data=None, sig=None)
            src = common.Source(self.src)
            rep = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {},
                                  rebase=lambda *a, **k: [], import_users=accounts.import_users).run(True, lambda _: None)
            self.assertEqual(rep["accounts"]["no_password"], ["bob"])
            with open(d + "/accounts.json") as f:
                stored = json.load(f)["users"]["bob"]["password"]
            self.assertEqual(stored, "none:")                    # checked before verify: the old value would hang it
            self.assertIsNone(accounts.verify("bob", "anything"))
            self.assertIsNotNone(accounts.verify("admin", "eve"))


class CopyWiring(Base):
    """Review 12-11 items 4 and 7: copy(--do) hands the scan its private database server (work folder and image store
    under <data>/movein), clears what a cut run left, and refuses a second copy at the same time."""

    def raw_tree(self):
        os.remove(os.path.join(self.src, "root", "eve_ng_db.sql"))
        db = os.path.join(self.src, "var", "lib", "mysql", "eve_ng_db")
        os.makedirs(db)
        with open(os.path.join(db, "users.ibd"), "wb") as f:
            f.write(b"\0" * 64)

    def test_the_hook_is_given_on_do_only(self):
        from movein import rawdb
        self.raw_tree()
        asked = []
        dump = ("CREATE TABLE `users` (\n  `username` varchar(64),\n  `password` varchar(64)\n);\n"
                "INSERT INTO `users` VALUES ('carol','" + "a" * 64 + "');\n")

        def fake(datadir, db, work, ctr_root, store=None, run=None, say=None):
            asked.append((datadir, db, work, ctr_root, store.root))
            return dump
        left = os.path.join(self.data, "movein", rawdb.NAME, "data")
        os.makedirs(left)                                           # a cut run's copy of an old database
        with unittest.mock.patch.object(rawdb, "dump", fake), unittest.mock.patch.object(rawdb, "_stop") as stop:
            rep = copystep.copy(self.src, do=False, images=self.images, agent_labs=self.labs, data=self.data)
            self.assertEqual(asked, [])
            self.assertEqual(rep["accounts"]["listed"], [])
            stop.assert_not_called()
            rep = copystep.copy(self.src, do=True, images=self.images, agent_labs=self.labs, data=self.data, say=lambda _: None)
        data = os.path.realpath(self.data)
        self.assertEqual(asked, [(os.path.join(os.path.realpath(self.src), "var/lib/mysql"), "eve_ng_db",
                                  os.path.join(data, "movein"), os.path.join(data, "movein", "db-server", "ctr"),
                                  os.path.join(data, "movein", "db-server", "oci"))])
        stop.assert_called_once_with(os.path.join(data, "movein", rawdb.NAME), rawdb._run)
        self.assertEqual(rep["accounts"]["listed"], ["carol"])
        self.assertFalse(os.path.exists(os.path.join(data, "movein", "db-server")))   # its image: gone after the run

    def test_an_unreadable_old_database_ends_the_run_in_error(self):
        """Review 12-11 round 2, item 1: no image to be had (an offline lab) -> no account came, and --do still exited 0."""
        from movein import rawdb
        self.raw_tree()

        def fail(*a, **k):
            raise rawdb.RawDbError("no mysql 8.0.46 server could be had (mysql:8.0: no route)")
        said = []
        with unittest.mock.patch.object(rawdb, "dump", fail):
            rep = copystep.copy(self.src, do=True, images=self.images, agent_labs=self.labs, data=self.data, say=said.append)
        self.assertIn("no mysql 8.0.46 server could be had", rep["accounts"]["failed"])
        self.assertTrue([s for s in said if s.startswith("failed accounts:")])
        with unittest.mock.patch.object(copystep, "copy", return_value=rep):
            self.assertEqual(copystep.main([self.src, "--do"]), 1)

    def test_newer_files_unread_keep_the_older_dumps_accounts_and_end_in_error(self):
        """Review 12-11 round 4, item 3: the older dump's accounts still come, the note says only the files failed, rc 1."""
        from movein import rawdb
        os.utime(os.path.join(self.src, "root", "eve_ng_db.sql"), (1_700_000_000, 1_700_000_000))
        db = os.path.join(self.src, "var", "lib", "mysql", "eve_ng_db")
        os.makedirs(db)
        with open(os.path.join(db, "users.ibd"), "wb") as f:
            f.write(b"\0" * 64)

        def fail(*a, **k):
            raise rawdb.RawDbError("no mysql 8.0.46 server could be had")
        with unittest.mock.patch.object(rawdb, "dump", fail):
            rep = copystep.copy(self.src, do=True, images=self.images, agent_labs=self.labs, data=self.data, say=lambda _: None)
        self.assertTrue(rep["accounts"]["listed"])
        self.assertTrue([n for n in rep["notes"] if n.startswith("accounts: the old database's own files could not be read")])
        with unittest.mock.patch.object(copystep, "copy", return_value=rep):
            self.assertEqual(copystep.main([self.src, "--do"]), 1)

    def test_a_second_copy_at_once_is_refused(self):
        import fcntl
        os.makedirs(os.path.join(self.data, "movein"))
        with open(os.path.join(self.data, "movein", ".lock"), "a") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            with self.assertRaisesRegex(RuntimeError, "another copy of the old server is running"):
                copystep.copy(self.src, do=True, images=self.images, agent_labs=self.labs, data=self.data, say=lambda _: None)


class Copy(Base):
    @staticmethod
    def header_rebase(old, new, where, dry_run):
        """As qemu-img rebase -u does: the overlay's header changes, once (an overlay already pointed at `new` is left); a
        dry run only says what would change, as imagepaths.rebase_overlays does."""
        rows = []
        for node in where:
            o = os.path.join(node, "virtioa.qcow2")
            if os.path.isfile(o) and not open(o, "rb").read().endswith(b"|based on new"):
                if not dry_run:
                    with open(o, "ab") as f:
                        f.write(b"|based on new")
                rows.append({"overlay": o, "state": "would" if dry_run else "done"})
        return rows

    def test_the_list_writes_nothing(self):
        rep = self.go(False)
        self.assertGreater(rep["counts"]["copy"], 5)
        self.assertFalse(any(os.path.exists(p) for p in (self.images, self.labs, self.data)))

    def test_images_and_disks_land_where_twinax_runs_them_and_a_top_up_copies_nothing_new(self):
        rep = self.go(True)
        self.assertEqual(rep["failed"], [])
        old = os.path.join(self.src, "opt/unetlab")
        for here, there in ((f"{self.images}/qemu/vios-15.6/virtioa.qcow2", "addons/qemu/vios-15.6/virtioa.qcow2"),
                            (f"{self.images}/iol/bin/iourc", "addons/iol/bin/iourc"),
                            (f"{self.labs}/{L1}/1/virtioa.qcow2", f"tmp/0/{L1}/1/virtioa.qcow2"),
                            (f"{self.labs}/{L1}/2/nvram_00002", f"tmp/0/{L1}/2/nvram_00002"),
                            (f"{self.labs}/{L1}/4/c7200_i4_nvram", f"tmp/0/{L1}/4/c7200_i4_nvram")):
            self.assertEqual(sha(here), sha(os.path.join(old, there)), here)
        self.assertIn(("/opt/unetlab/addons", self.images, [f"{self.labs}/{L1}/1"]), self.rebased)
        with open(os.path.join(self.data, "engine", "clouds.json")) as f:
            self.assertEqual(json.load(f)["pnet1"], "card:eth1")
        self.assertTrue(any("get it again by its name" in n for n in rep["notes"]))     # the older store: named, nothing is
                                                                                    # got at a device's start (cutover 12-10)
        again = self.go(True)
        self.assertEqual(set(again["counts"]), {"same"})

    def test_a_cloud_on_a_card_this_machine_lacks_stays_private_and_is_named(self):
        """Live proof 12-09: EVE writes bridge_ports eth1..eth8 on every install; server-1 has none of them."""
        rep = self.go(True, cards=())
        # written as private: left out, the first start fixed Cloud1 to this machine's card 1 (final review 12-09, C18)
        self.assertEqual(rep["clouds"]["pnet1"], "private:1")
        with open(os.path.join(self.data, "engine", "clouds.json")) as f:
            self.assertEqual(json.load(f)["pnet1"], "private:1")
        self.assertTrue(any(n.startswith("Cloud1 sat on eth1") for n in rep["notes"]))

    def test_a_file_changed_here_is_kept_and_a_file_changed_there_comes(self):
        self.go(True)
        mine = f"{self.labs}/{L1}/2/nvram_00002"
        with open(mine, "ab") as f:
            f.write(b"saved on twinax since")
        theirs = os.path.join(self.src, f"opt/unetlab/tmp/0/{L1}/4/c7200_i4_nvram")
        with open(theirs, "ab") as f:
            f.write(b"saved on the old server since")
        rep = self.go(True)
        self.assertTrue(open(mine, "rb").read().endswith(b"saved on twinax since"))
        self.assertEqual(rep["kept"], [])                                # nothing new there: no copy of it is kept (Duet E-202)
        self.assertFalse(os.path.exists(os.path.join(self.data, "movein", "kept")))
        with open(os.path.join(self.src, f"opt/unetlab/tmp/0/{L1}/2/nvram_00002"), "ab") as f:
            f.write(b"and there too")
        rep = self.go(True)
        self.assertTrue(open(mine, "rb").read().endswith(b"saved on twinax since"))
        kept = [r for r in rep["kept"] if r["to"] == mine]
        self.assertEqual(len(kept), 1)
        self.assertEqual(sha(kept[0]["kept_as"]), sha(os.path.join(self.src, f"opt/unetlab/tmp/0/{L1}/2/nvram_00002")))
        self.assertEqual(sha(f"{self.labs}/{L1}/4/c7200_i4_nvram"), sha(theirs))

    def test_a_run_cut_after_its_files_still_lets_the_top_up_bring_newer_ones(self):
        """Audit 12-13, E3-03: the ledger was written once, after every copy. A run killed after its files left them
        unrecorded; the rerun found them "same" and recorded nothing, and every later top-up set a file changed on the
        old server aside under kept/ while the device kept the first copy."""
        with unittest.mock.patch.object(copystep.Copier, "container_images", side_effect=KeyboardInterrupt):   # cut
            with self.assertRaises(KeyboardInterrupt):
                self.go(True)
        self.assertFalse(os.path.exists(os.path.join(self.data, "movein", "copied.json")))
        again = self.go(True)
        self.assertEqual(set(again["counts"]), {"same"})
        theirs = os.path.join(self.src, f"opt/unetlab/tmp/0/{L1}/4/c7200_i4_nvram")
        with open(theirs, "ab") as f:
            f.write(b"saved on the old server since")
        top = self.go(True)
        mine = f"{self.labs}/{L1}/4/c7200_i4_nvram"
        self.assertEqual(sha(mine), sha(theirs))                         # the newer copy is the device's, not set aside
        self.assertFalse([r for r in top["kept"] if r["to"] == mine])
        self.assertFalse(os.path.exists(os.path.join(self.data, "movein", "copied.json.journal")))

    def test_a_copy_cut_mid_file_is_copied_again_not_kept(self):
        self.go(True)
        mine = f"{self.labs}/{L1}/2/nvram_00002"
        theirs, first = os.path.join(self.src, f"opt/unetlab/tmp/0/{L1}/2/nvram_00002"), sha(mine)
        with open(os.path.join(self.data, "movein", "copied.json")) as f:
            entry = json.load(f)[mine]
        # killed before the copy took its place (what was there stays whole: it is written beside it, as .part), then just
        # after (its own bytes are there, not yet noted)
        for i, cut in enumerate(({"pre": first, "was": entry}, {"pre": "x", "was": None})):
            if i:
                cut.update(source=first, here=first)
            with open(theirs, "ab") as f:
                f.write(b"saved on the old server since")
            with open(os.path.join(self.data, "movein", "copied.json.journal"), "a") as f:
                f.write(json.dumps({"to": mine, "pending": True, **cut}) + "\n" + '{"to": "/half a line')
            rep = self.go(True)
            self.assertEqual(sha(mine), sha(theirs), i)
            self.assertFalse([r for r in rep["kept"] if r["to"] == mine])
            first = sha(mine)

    def test_a_failed_copy_never_lets_the_next_run_take_the_users_own_file(self):
        """Duet's round 3, E3-N1 (ran it): the mark of a started copy stayed when the copy failed; the next run took any
        file there for its own cut copy and wrote the old server's over what the device had saved here."""
        real = copystep._write

        def fails(src, path, dest, *a):
            if dest.endswith("nvram_00002"):
                raise OSError("it changed on the source while it was copied")
            return real(src, path, dest, *a)
        mine, saved = f"{self.labs}/{L1}/2/nvram_00002", b"what the device saved here"
        with unittest.mock.patch.object(copystep, "_write", fails):
            self.assertEqual([r["to"] for r in self.go(True)["failed"]], [mine])
        os.makedirs(os.path.dirname(mine), exist_ok=True)
        with open(mine, "wb") as f:
            f.write(saved)
        rep = self.go(True)
        with open(mine, "rb") as f:
            self.assertEqual(f.read(), saved)
        self.assertIn(mine, [r["to"] for r in rep["kept"]])
        with open(os.path.join(self.data, "movein", "copied.json.journal"), "a") as f:
            f.write(json.dumps({"to": mine, "pending": True}) + "\n")    # an older version's bare mark: nobody can tell
        self.go(True)
        with open(mine, "rb") as f:
            self.assertEqual(f.read(), saved)

    def test_a_run_cut_between_a_new_header_and_its_note_still_knows_its_overlay(self):
        """Duet's round 3, E3-N5: every later run kept that overlay aside, exit 0, without a word."""
        mine, cut = f"{self.labs}/{L1}/1/virtioa.qcow2", [True]
        theirs = os.path.join(self.src, f"opt/unetlab/tmp/0/{L1}/1/virtioa.qcow2")
        with open(theirs, "wb") as f:                                    # a whole first cluster, then the guest's data
            f.write(b"QFI\xfb" + bytes(16) + (16).to_bytes(4, "big") + bytes(65536 - 24) + b"guest data")

        def rebase(old, new, where, dry_run):
            if os.path.dirname(mine) not in where:
                return []
            if not dry_run:
                with open(mine, "r+b") as f:
                    f.seek(500)
                    f.write(b"new base")
                if cut and cut.pop():
                    raise KeyboardInterrupt
            return [{"overlay": mine, "old": "x", "new": "y", "state": "would" if dry_run else "done"}]
        with self.assertRaises(KeyboardInterrupt):
            self.go(True, rebase)
        rep = self.go(True, rebase)
        self.assertFalse([r for r in rep["kept"] if r["to"] == mine])
        with open(theirs, "ab") as f:
            f.write(b", and more of it")
        self.go(True, rebase)
        with open(mine, "rb") as f:
            self.assertTrue(f.read().endswith(b"more of it"))            # the top-up still brings the newer state

    def test_a_containers_layer_changed_here_or_in_use_is_never_replaced(self):
        """Final review 12-09, C1: a tree was "unchanged" by name, size and whole-second time (a chmod, or a same-size
        write in the copy's second, passed), and a container running here had its layer removed and replaced under it."""
        self.go(True)
        mine = f"{self.labs}/{L1}/3/upper"
        f = next(os.path.join(r, x) for r, _, fs in os.walk(mine) for x in fs)
        theirs = os.path.join(self.src, "var/lib/docker/overlay2/9cefa5da147c2177277c/diff", os.path.relpath(f, mine))
        with open(theirs, "a") as g:
            g.write("changed on the old server since")              # the top-up has something new to bring
        os.chmod(f, 0o600)                                           # changed here: only its mode
        rep = self.go(True)
        self.assertEqual([r["to"] for r in rep["kept"] if r["to"] == mine], [mine])     # the old server's goes under kept/
        self.assertEqual(os.stat(f).st_mode & 0o777, 0o600)
        mi = os.path.join(self.t, "mountinfo")
        with open(mi, "w") as g:
            g.write(f"1 2 0:1 / /run/x rw - overlay overlay rw,lowerdir=/a,upperdir={os.path.realpath(mine)},workdir=/w\n")
        orig = copystep.upper_in_use
        copystep.upper_in_use = lambda p: orig(p, mi)
        try:
            rep = self.go(True)
        finally:
            copystep.upper_in_use = orig
        self.assertEqual([r["to"] for r in rep["busy"]], [mine])

    def test_a_device_is_never_pointed_at_an_image_here_that_is_not_the_old_servers(self):
        """Final review 12-09, C8: an image of the same name uploaded here before (other bytes) is kept, and the device's
        overlay was still rebased onto it: the moved device read the wrong base, silently."""
        img = f"{self.images}/qemu/vios-15.6/virtioa.qcow2"
        os.makedirs(os.path.dirname(img))
        with open(img, "wb") as f:
            f.write(b"another image of that name")
        real = []
        def rebase(old, new, where, dry_run):
            if not dry_run:
                real.append(where)
            return [{"overlay": os.path.join(w, "virtioa.qcow2"), "new": img, "state": "would" if dry_run else "done"}
                    for w in where if w.endswith(f"{L1}/1")]
        rep = self.go(True, rebase)
        self.assertIn(img, [r["to"] for r in rep["kept"]])
        self.assertNotIn([f"{self.labs}/{L1}/1"], real)                          # never rebased onto the wrong bytes
        self.assertEqual([r["state"] for r in rep["not_repointed"]], ["refused"])   # named, and the run exits 1 (C6)

    def test_an_overlay_pointed_at_its_new_image_is_still_ours_at_the_top_up(self):
        """Live proof 12-09: the rebase changes the overlay's bytes; the top-up must neither keep it aside as "changed
        here" nor copy it again, and must still bring a newer copy from the old server."""
        overlay, theirs = f"{self.labs}/{L1}/1/virtioa.qcow2", os.path.join(self.src, f"opt/unetlab/tmp/0/{L1}/1/virtioa.qcow2")
        self.go(True, self.header_rebase)
        self.assertTrue(open(overlay, "rb").read().endswith(b"|based on new"))
        again = self.go(True, self.header_rebase)
        self.assertEqual(set(again["counts"]), {"same"})
        with open(theirs, "ab") as f:
            f.write(b"written on the old server since")
        rep = self.go(True, self.header_rebase)
        self.assertEqual(rep["kept"], [])
        self.assertEqual(open(overlay, "rb").read(), open(theirs, "rb").read() + b"|based on new")

    def test_of_several_users_copies_the_newest_runs_and_the_others_are_kept(self):
        other = os.path.join(self.src, f"opt/unetlab/tmp/3/{L1}/2")
        os.makedirs(other)
        with open(os.path.join(other, "nvram_00002"), "wb") as f:
            f.write(b"pod 3 saved last")
        old = time.time() - 3600
        os.utime(os.path.join(self.src, f"opt/unetlab/tmp/0/{L1}/2/nvram_00002"), (old, old))
        rep = self.go(True)
        self.assertEqual(open(f"{self.labs}/{L1}/2/nvram_00002", "rb").read(), b"pod 3 saved last")
        self.assertIn(os.path.join(self.data, "movein", "other-pods", "pod0", L1, "2", "nvram_00002"),
                      [r["to"] for r in rep["other_pods"]])

    def test_a_vpcs_devices_saved_settings_come_and_an_image_over_an_image_is_repointed(self):
        """Antigravity 1 and 4: startup.vpc (a VPCS device's only saved state) was never copied, and an image that is an
        overlay of another image kept the old server's folder in its header."""
        self.go(True)
        vpc = os.path.join(self.src, f"opt/unetlab/tmp/0/{L1}/5/startup.vpc")
        self.assertEqual(sha(f"{self.labs}/{L1}/5/startup.vpc"), sha(vpc))
        self.assertFalse(os.path.exists(f"{self.labs}/{L1}/2/startup-config"))       # EVE's generated ones stay behind
        self.assertIn(("/opt/unetlab/addons", self.images, [f"{self.images}/qemu/vios-15.6"]), self.rebased)

    def fake(self, items, hostnet=()):
        import types
        plan = types.SimpleNamespace(images=[], licences=[], device_disks=[], configs=[], containers=items, hostnet=list(hostnet),
                                     console_records=[], captures=[], owner_files=[])
        times = {it.info["writable_layer"] + "/f": t for it, t in items} if items and isinstance(items[0], tuple) else {}
        src = types.SimpleNamespace(stat=lambda p: types.SimpleNamespace(st_mtime=times.get(p, 0)),
                                    walk=lambda d: [d + "/f"])
        plan.containers = [it for it, _ in items] if times else items
        return copystep.Copier(src, plan, self.images + "/", self.labs + "/", self.data, held=lambda p: {}, rebase=lambda *a, **k: [])

    def test_one_container_in_two_pods_the_newest_layer_is_the_device_the_other_kept(self):
        """Antigravity 3: both pods' layers went to the same upper/, the last one copied won, whichever was newer."""
        import types
        mk = lambda pod: types.SimpleNamespace(kind="container", name=f"c{pod}", path=f"/d/{pod}",
                                               info={"lab_id": L1, "node": 3, "pod": pod, "writable_layer": f"/d/{pod}"})
        jobs = self.fake([(mk(0), 100), (mk(1), 50)]).jobs()
        self.assertEqual(sorted((it.info["pod"], dest) for it, dest, _ in jobs),
                         [(0, f"{self.labs}/{L1}/3/upper"), (1, os.path.join(self.data, "movein", "other-pods", "pod1", L1, "3", "upper"))])

    def test_a_lab_several_users_ran_comes_as_one_users_copy_whole(self):
        """Audit 12-13, E3-04 (Duet ran it): alice's R1 was newer, bob's R2 NVRAM newer: the lab got alice's R1 and bob's
        R2, a state nobody had, and said nothing. Now the newest run is the lab whole; the other is kept aside and named;
        the old builder's own folder ("twinax", no pod) joins it device by device."""
        import types
        mk = lambda run, node, path, user: types.SimpleNamespace(kind="nvram", name=os.path.basename(path), path=path, info={
            "lab_id": L1, "node": node, "folder": os.path.dirname(path), "user": user,
            **({"run": "twinax"} if run == "twinax" else {"pod": run})})
        files = {(0, 1): 300, (0, 2): 100, (1, 1): 50, (1, 2): 200, ("twinax", 3): 10}       # alice pod 0, bob pod 1
        items = [mk(run, node, f"/d/{run}/{node}/nvram_0000{node}", {0: "alice", 1: "bob"}.get(run)) for run, node in files]
        plan = types.SimpleNamespace(images=[], licences=[], device_disks=items, configs=[], containers=[], hostnet=[],
                                     console_records=[], captures=[], owner_files=[])
        src = types.SimpleNamespace(stat=lambda p: types.SimpleNamespace(st_mtime=next(t for (r, n), t in files.items()
                                                                                       if p == f"/d/{r}/{n}/nvram_0000{n}")))
        c = copystep.Copier(src, plan, self.images + "/", self.labs + "/", self.data, held=lambda p: {}, rebase=lambda *a, **k: [])
        got = {(it.info.get("pod", "twinax"), it.info["node"]): dest for it, dest, _ in c.jobs()}
        lab = lambda n: f"{self.labs}/{L1}/{n}/nvram_0000{n}"
        self.assertEqual(got[(0, 1)], lab(1))                                     # alice's run is the newest: all of it
        self.assertEqual(got[(0, 2)], lab(2))                                     # (bob's newer R2 is not mixed in)
        self.assertEqual(got[("twinax", 3)], lab(3))                                # the old builder's device joins it
        self.assertIn("/movein/other-pods/pod1/", got[(1, 1)])
        self.assertIn("/movein/other-pods/pod1/", got[(1, 2)])
        self.assertEqual(c.parked, [L1])
        self.assertTrue(any("alice's (pod0) became the lab" in n and "bob's (pod1)" in n for n in c.notes), c.notes)

    def test_the_old_servers_own_builder_disks_and_console_records_come(self):
        """Audit 12-13, E3-12 (Duet ran it): the old server ran FRR, Linux hosts and gated vIOS with its own builder under
        /var/lib/twinax-agent/labs/<lab>/<node>/; nothing read them: they booted blank, exit 0. Runtime files stay behind."""
        base = os.path.join(self.src, "var", "lib", "twinax-agent", "labs", L1)
        made = {"7/nvram_00007": b"router", "7/.day0-done": b"", "8/upper/etc/frr/frr.conf": b"hostname r8",
                "8/rootfs/.keep": b"", "8/console.sock": b"", "8/work/x": b""}
        for rel, data in made.items():
            os.makedirs(os.path.dirname(os.path.join(base, rel)), exist_ok=True)
            with open(os.path.join(base, rel), "wb") as f:
                f.write(data)
        os.mkfifo(os.path.join(base, "7", "go"))        # Duet VM check on the real disk: the agent's pipe failed the run
        os.symlink("/nowhere/disk2/hda.qcow2", os.path.join(base, "7", "hda.qcow2"))   # its disk not mounted (review 12-14, 3)
        gone = [u for u in common.scan(common.Source(self.src)).unknown if u["path"].endswith("7/hda.qcow2")]
        self.assertEqual([u["reason"] for u in gone], [common.LINK_REASON])           # named, never "nothing to carry"
        rec = os.path.join(self.src, "var", "lib", "twinax-console", L1, "7.log")
        os.makedirs(os.path.dirname(rec))
        with open(rec, "w") as f:
            f.write("R7#")
        console = os.path.join(self.t, "console")
        src = common.Source(self.src)
        rep = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {},
                              rebase=lambda *a, **k: [], card_here=lambda c: True, console=console).run(True, lambda _: None)
        self.assertEqual(rep["failed"], [])
        here = os.path.join(self.labs, L1)
        with open(os.path.join(here, "7", "nvram_00007"), "rb") as f:
            self.assertEqual(f.read(), b"router")
        self.assertTrue(os.path.exists(os.path.join(here, "7", ".day0-done")))   # day-0 is not given a second time
        with open(os.path.join(here, "8", "upper", "etc", "frr", "frr.conf"), "rb") as f:
            self.assertEqual(f.read(), b"hostname r8")
        for left in ("8/rootfs", "8/console.sock", "8/work", "7/go"):
            self.assertFalse(os.path.exists(os.path.join(here, left)), left)
        with open(os.path.join(console, L1, "7.log")) as f:
            self.assertEqual(f.read(), "R7#")

    def test_the_labs_come_too_and_a_lab_changed_here_is_kept(self):
        """PNETLab proof 12-11: a server's disk has no twinax backup; its device states came and their lab did not."""
        unl = os.path.join(self.t, "unl")
        src = common.Source(self.src)
        go = lambda: copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {},
                                     rebase=lambda *a, **k: [], card_here=lambda c: True, lab_root=unl).run(True, lambda _: None)
        rep = go()
        self.assertEqual(rep["failed"], [])
        old = os.path.join(self.src, "opt/unetlab/labs")
        for rel in ("broken.unl", "Owner/notes.txt"):                             # what is no lab, as it is
            self.assertEqual(sha(os.path.join(unl, rel)), sha(os.path.join(old, rel)), rel)
        for rel in ("second", "copy-of-second", "Owner/router-lab"):                # a lab, whole, in twinax's own format
            self.assertFalse(os.path.exists(os.path.join(unl, rel + ".unl")))
            self.assertEqual(labstore.lost_between(labstore.tree(os.path.join(old, rel + ".unl")), labstore.tree(os.path.join(unl, rel + ".yaml"))),
                             ["/lab@id"] if rel == "second" else [], rel)          # it had copy-of-second's id: Duet E-201
        self.assertEqual(go()["kept"], [])                                          # a second run knows its own copies
        with open(os.path.join(unl, "second.yaml"), "a") as f:
            f.write("# edited here\n")
        mine = sha(os.path.join(unl, "second.yaml"))
        self.assertEqual(go()["kept"], [])                                          # nothing new on the old server (Duet E-202)
        with open(os.path.join(old, "second.unl"), encoding="utf-8") as f:
            there = f.read()
        now = __import__("re").sub(r'(<node\b[^>]*? name=")', r"\1x", there, count=1)
        self.assertNotEqual(now, there)
        with open(os.path.join(old, "second.unl"), "w", encoding="utf-8") as f:
            f.write(now)
        again = go()
        self.assertEqual(sha(os.path.join(unl, "second.yaml")), mine)                # never overwritten
        self.assertTrue(any(r["what"].endswith("/labs/second.unl") for r in again["kept"]))

    def test_a_lab_renamed_here_never_comes_back_as_a_second_one_of_its_id(self):
        """Duet E-201: the copy run again brought the lab back at its old place: two labs that run the same devices, and a
        device that only one of the files had was stopped and its disk deleted. Two old files of one id did the same."""
        unl = os.path.join(self.t, "unl")
        src = common.Source(self.src)
        go = lambda: copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {},
                                     rebase=lambda *a, **k: [], card_here=lambda c: True, lab_root=unl).run(True, lambda _: None)
        def ids():
            out = {}
            for d, _, files in os.walk(unl):
                for f in files:
                    if f.endswith(".yaml"):
                        out[os.path.relpath(os.path.join(d, f), unl)] = labstore.id_of(os.path.join(d, f))
            return out
        rep, was = go(), ids()
        self.assertEqual(len(set(was.values())), len(was), was)                     # copy-of-second and second: two ids
        self.assertEqual(len([n for n in rep["notes"] if "comes as a lab of its own" in n]), 1)
        os.makedirs(os.path.join(unl, "Trash"))
        for a, b in (("Owner/router-lab.yaml", "exam.yaml"), ("second.yaml", "Trash/second.yaml")):    # renamed; put in the Trash
            os.rename(os.path.join(unl, a), os.path.join(unl, b))
        rep, now = go(), ids()
        self.assertEqual(sorted(now), ["Trash/second.yaml", "copy-of-second.yaml", "exam.yaml"])
        self.assertEqual(sorted(now.values()), sorted(was.values()))
        self.assertTrue(any("is here already as exam.yaml" in n for n in rep["notes"]), rep["notes"])
        self.assertEqual({r["action"] for r in rep["rows"] if r["to"].startswith(self.labs + "/")} if "rows" in rep else {"same"}, {"same"})   # its disks still top up
        self.assertEqual(rep["failed"], [])

    def test_a_kept_labs_device_disks_are_kept_beside_it_never_left_for_the_sweep(self):
        """Audit 12-13, E3-06: the lab went to kept/, its devices' disks to the agent's folder under an id no lab file
        carried: the agent swept them as a lab that is gone."""
        unl = os.path.join(self.t, "unl")
        os.makedirs(os.path.join(unl, "Owner"))
        with open(os.path.join(unl, "Owner", "router-lab.yaml"), "w") as f:      # made here before: another lab, same path
            f.write('<?xml version="1.0"?><lab name="mine" id="0e0e0e0e-0000-4000-8000-000000000000"></lab>')
        src = common.Source(self.src)
        rep = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {},
                              rebase=lambda *a, **k: [], card_here=lambda c: True, lab_root=unl).run(True, lambda _: None)
        lost, kept_lab = "8f2c1d4e-1111-4a5b-9c0d-0123456789ab", "8f2c1d4e-2222-4a5b-9c0d-0123456789ab"
        self.assertFalse(os.path.exists(os.path.join(self.labs, lost)))                   # nothing for the sweep
        kept = os.path.join(self.data, "movein", "kept", self.labs.lstrip("/"), lost)
        self.assertTrue(os.path.isdir(kept) and os.listdir(kept))
        self.assertTrue(os.path.isdir(os.path.join(self.labs, kept_lab)))                 # a lab placed here keeps its disks
        said = [n for n in rep["notes"] if n.startswith(f"lab {lost}: its file is not placed here")]
        self.assertEqual(len(said), 1)
        self.assertIn("then run the copy again", said[0])            # the disks are pointed at their images then (re-audit, E3-N11)
        self.assertEqual(rep["failed"], [])

    def test_a_disk_without_the_room_is_refused_before_any_write(self):
        """Audit 12-13, E3-09: the copy ran the target's disk full; the rest failed, then the server's own writes."""
        src = common.Source(self.src)
        c = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {},
                            rebase=lambda *a, **k: [], card_here=lambda c: True, lab_root=os.path.join(self.t, "unl"))
        with unittest.mock.patch.object(copystep, "ROOM_SPARE", 1 << 60), \
                self.assertRaisesRegex(copystep.NoRoom, r"MB to copy to the disk of .* MB free there"):
            c.run(True, lambda _: None)
        for d in (self.images, self.labs, os.path.join(self.t, "unl")):
            self.assertFalse(os.path.exists(d) and os.listdir(d), d)                # nothing written
        self.assertEqual(c.run(False, lambda _: None)["failed"], [])                 # the listing still lists

    def test_copies_recorded_under_the_older_labs_folder_are_known_at_the_new_one(self):
        """Review of Part 8 step 3, item 5: copied.json is keyed by the destination path; after the labs moved, a top-up
        found none of the labs it had copied and kept a lab changed on the old server instead of bringing it."""
        unl = os.path.join(self.t, "unl")
        os.makedirs(os.path.join(self.data, "movein"), exist_ok=True)
        with open(os.path.join(self.data, "movein", "copied.json"), "w") as f:
            json.dump({copystep.OLD_LAB_ROOT + "/a.unl": {"source": "s", "here": "h"}, self.images + "/x": {"source": "i"},
                       copystep.OLD_LAB_ROOT + "/b.unl": {"source": "old"}, unl + "/b.unl": {"source": "new"}}, f)
        c = copystep.Copier(common.Source(self.src), [], self.images, self.labs, self.data, lab_root=unl)
        self.assertEqual(c.ledger, {unl + "/a.unl": {"source": "s", "here": "h"}, self.images + "/x": {"source": "i"},
                                    unl + "/b.unl": {"source": "new"}})             # one written at the new path wins

    def test_a_copied_lab_and_the_folders_made_for_it_belong_to_the_lab_folders_owner(self):
        """Review 12-11: a lab file belongs to its folder's owner (labs.own_like): EVE's web user where EVE made the tree."""
        unl, owned = os.path.join(self.t, "unl"), []
        os.makedirs(unl)
        src = common.Source(self.src)
        with unittest.mock.patch("os.getuid", return_value=0), unittest.mock.patch("os.chown", side_effect=lambda p, u, g: owned.append((p, u, g))):
            copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {}, rebase=lambda *a, **k: [],
                            card_here=lambda c: True, lab_root=unl).run(True, lambda _: None)
        st = os.stat(unl)
        mine = {p for p, u, g in owned if (u, g) == (st.st_uid, st.st_gid)}
        self.assertIn(os.path.join(unl, "Owner", "router-lab.yaml"), mine)
        self.assertIn(os.path.join(unl, "Owner"), mine)                              # the folder the copy made
        self.assertTrue(all(p.startswith(unl + "/") for p, _, _ in owned))           # nothing outside the labs is touched

    def test_a_pnetlab_disk_lands_in_its_node_folder_never_on_the_old_platforms_path(self):
        """Antigravity 2: PNETLab's tmp/<lab session>/<node session>/ is not EVE's tmp/<pod>/<lab>/<node>/; the file's
        absolute path became the destination."""
        import types
        info = {"lab_session": 42, "node_session": 109, "lab_id": L1, "node": 1, "pod": 0}
        it = types.SimpleNamespace(path="/opt/unetlab/tmp/42/109/nvram_00001", info={**info, "folder": "/opt/unetlab/tmp/42/109"})
        self.assertEqual(copystep.Copier._rel(it), "nvram_00001")
        it.info = info                                                             # no folder known: its name, never its path
        self.assertEqual(copystep.Copier._rel(it), "nvram_00001")
        it.info = {**info, "folder": "/elsewhere"}
        self.assertIsNone(copystep.Copier._rel(it))                                # outside its folder: not copied
        # PNETLab's own IOL number names the NVRAM (proof 12-11: R1 node 2, IOL 1, nvram_00001, started blank)
        it.path, it.info = "/opt/unetlab/tmp/42/109/nvram_00001", {**info, "node": 2, "iol_id": 1, "folder": "/opt/unetlab/tmp/42/109"}
        self.assertEqual(copystep.Copier._rel(it), "nvram_00002")
        it.path = "/opt/unetlab/tmp/42/109/vlan.dat-00001"
        self.assertEqual(copystep.Copier._rel(it), "vlan.dat-00002")
        it.path = "/opt/unetlab/tmp/42/109/nvram_00007"                           # another device's number: never renamed
        self.assertEqual(copystep.Copier._rel(it), "nvram_00007")
        self.assertEqual(copystep.Copier._run_of(info), "pod0-session42")

    def test_a_bridge_with_several_addresses_keeps_its_network(self):
        import types
        br = types.SimpleNamespace(kind="bridge", name="pnet2", info={"cards": ["eth9"], "address": "fd00::5/64,192.168.10.5/24"})
        c = self.fake([], [br])
        c.card_here = lambda card: False
        self.assertNotIn("private", c.cloud_table()["pnet2"])                       # its LAN, not "no network" (agy 4)

    def test_a_gns3_project_is_not_read_here(self):
        with self.assertRaises(ValueError):
            copystep.copy(os.path.join(HERE, "..", "movein-fixtures", "gns3"), images=self.images, agent_labs=self.labs, data=self.data)


    # ---- 12-15 read: a file's fate is decided hours before it is copied, and a lost or odd ledger
    NV = f"opt/unetlab/tmp/0/{L1}/2/nvram_00002"
    DIFF = "var/lib/docker/overlay2/9cefa5da147c2177277c/diff"

    def add(self, rel, text=b" NEWER"):
        with open(os.path.join(self.src, rel), "ab") as f:
            f.write(text)

    def while_copying(self, then):
        """A run where `then` happens while the first file of it is being copied, every fate already decided."""
        real, done = copystep._write, []
        def w(src, path, dest, *a):
            if not done:
                done.append(1)
                then()
            return real(src, path, dest, *a)
        with unittest.mock.patch.object(copystep, "_write", w):
            return self.go(True)

    def test_a_file_written_here_while_the_copy_runs_is_never_overwritten(self):
        """Row 5: the device saved after the decision and before its own file's turn: lost."""
        self.go(True)
        mine, new = f"{self.labs}/{L1}/2/nvram_00002", f"{self.labs}/{L1}/4/c7200_i4_nvram"
        for rel in (self.NV, f"opt/unetlab/tmp/0/{L1}/4/c7200_i4_nvram", f"opt/unetlab/tmp/0/{L1}/1/virtioa.qcow2"):
            self.add(rel)
        def saved():
            with open(mine, "wb") as f:
                f.write(b"SAVED HERE")
            os.remove(new)                                    # and one that is gone meanwhile is free: it comes
        rep = self.while_copying(saved)
        with open(mine, "rb") as f:
            self.assertEqual(f.read(), b"SAVED HERE")
        kept = [r for r in rep["kept"] if r["to"] == mine]
        self.assertEqual([sha(r["kept_as"]) for r in kept], [sha(os.path.join(self.src, self.NV))])
        self.assertIn("while the copy ran", kept[0]["why"])
        self.assertEqual(sha(new), sha(os.path.join(self.src, f"opt/unetlab/tmp/0/{L1}/4/c7200_i4_nvram")))
        self.assertFalse([r for r in rep["failed"] + rep["busy"]])
        self.assertEqual({r["to"] for r in self.go(True)["kept"]}, {mine})          # the next run says the same

    def test_a_file_that_appears_while_the_copy_runs_is_never_overwritten(self):
        mine = f"{self.labs}/{L1}/2/nvram_00002"
        def made():
            os.makedirs(os.path.dirname(mine), exist_ok=True)
            with open(mine, "wb") as f:
                f.write(b"SAVED HERE")
        rep = self.while_copying(made)
        with open(mine, "rb") as f:
            self.assertEqual(f.read(), b"SAVED HERE")
        self.assertEqual([r["to"] for r in rep["kept"]], [mine])

    def test_a_device_started_while_the_copy_runs_keeps_its_disk_and_its_layer(self):
        self.go(True)
        nv, up = f"{self.labs}/{L1}/2/nvram_00002", f"{self.labs}/{L1}/3/upper"
        before = {p: sha(p) for p in (nv, *(os.path.join(d, f) for d, _, fs in os.walk(up) for f in fs))}
        for rel in (self.NV, f"opt/unetlab/tmp/0/{L1}/1/virtioa.qcow2",
                    self.DIFF + "/" + os.path.relpath([p for p in before if p != nv][0], up)):
            self.add(rel)
        started = []
        held = lambda paths: {p: 1 for p in paths if started and p == nv}
        real = copystep.upper_in_use
        src = common.Source(self.src)
        with unittest.mock.patch.object(copystep, "upper_in_use", lambda p, *a: bool(started and p == up)):
            c = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=held, rebase=lambda *a, **k: [])
            write = copystep._write
            with unittest.mock.patch.object(copystep, "_write", lambda *a: (started.append(1), write(*a))[1]):
                rep = c.run(True, lambda _: None)
        self.assertIsNotNone(real)
        self.assertEqual({r["to"] for r in rep["busy"]}, {nv, up})
        self.assertEqual({p: sha(p) for p in before}, before)
        self.assertEqual([d for d in os.listdir(os.path.dirname(up)) if d != "upper"], [])     # no half-made layer beside it

    def test_a_file_something_keeps_writing_is_busy_never_a_run_without_end(self):
        self.go(True)
        mine = f"{self.labs}/{L1}/2/nvram_00002"
        self.add(self.NV)
        real = copystep.Copier._stat_of
        n = []
        def stat_of(p):
            n.append(1)
            return (real(p) or (0,)) + ((len(n),) if p == mine else ())
        with unittest.mock.patch.object(copystep.Copier, "_stat_of", staticmethod(stat_of)):
            rep = self.go(True)
        self.assertEqual([r["to"] for r in rep["busy"]], [mine])

    def test_our_own_copy_whose_ledger_is_lost_still_takes_what_is_newer_there(self):
        """Row 6: "same" wrote no entry, so the next newer source was set aside, for good."""
        self.go(True, self.header_rebase)
        up = f"{self.labs}/{L1}/3/upper"
        os.remove(os.path.join(self.data, "movein", "copied.json"))
        self.assertEqual(set(self.go(True)["counts"]) - {"kept"}, {"same"})        # (kept: the overlay's stand-in header)
        self.add(self.NV)
        f = next(os.path.relpath(os.path.join(d, x), up) for d, _, fs in os.walk(up) for x in fs)
        self.add(self.DIFF + "/" + f)
        rep = self.go(True)
        self.assertEqual({r["to"] for r in rep["kept"]}, {f"{self.labs}/{L1}/1/virtioa.qcow2", f"{self.images}/qemu/vios-15.6/virtioa.qcow2"})
        self.assertEqual(sha(f"{self.labs}/{L1}/2/nvram_00002"), sha(os.path.join(self.src, self.NV)))
        self.assertEqual(sha(os.path.join(up, f)), sha(os.path.join(self.src, self.DIFF, f)))

    def test_a_disk_put_in_place_by_hand_with_only_another_header_is_ours(self):
        """Row 6, the note's own advice (move the kept disks into place and run again): once repointed, they were
        "changed here" at the next run."""
        head = b"QFI\xfb" + bytes(16) + (16).to_bytes(4, "big") + bytes(65536 - 24)
        rel, mine = f"opt/unetlab/tmp/0/{L1}/1/virtioa.qcow2", f"{self.labs}/{L1}/1/virtioa.qcow2"
        with open(os.path.join(self.src, rel), "wb") as f:
            f.write(head + b"guest data")
        os.makedirs(os.path.dirname(mine))
        with open(mine, "wb") as f:
            f.write(head[:500] + b"new base" + head[508:] + b"guest data")
        self.assertNotIn(mine, [r["to"] for r in self.go(True)["kept"]])
        self.add(rel)
        self.assertEqual(self.go(True)["kept"], [])
        self.assertEqual(sha(mine), sha(os.path.join(self.src, rel)))
        with open(mine, "ab") as f:
            f.write(b"a device wrote here")
        os.remove(os.path.join(self.data, "movein", "copied.json"))
        self.assertEqual([r["to"] for r in self.go(True)["kept"]], [mine])           # its data differs: never ours

    def test_a_deletion_a_link_or_a_mode_alone_in_a_containers_layer_comes(self):
        """Row 14: the layer was known by its files' names, sizes and bytes; a deleted file is a mark beside them."""
        self.go(True)
        up, there = f"{self.labs}/{L1}/3/upper", os.path.join(self.src, self.DIFF)
        for what in ("mark", "link", "mode", "link changed"):
            if what == "mark":                                # (a pipe stands in for the 0/0 device, which needs root)
                os.mkfifo(os.path.join(there, "deleted"))
            elif what == "link":
                os.symlink("/a", os.path.join(there, "l"))
            elif what == "mode":
                os.chmod(os.path.join(there, "root"), 0o700)
            else:
                os.remove(os.path.join(there, "l"))
                os.symlink("/b", os.path.join(there, "l"))
            self.assertEqual([r["to"] for r in self.go(True)["kept"]], [])
            self.assertTrue(os.path.lexists(os.path.join(up, "deleted")), what)
            if what != "mark":
                self.assertEqual(os.path.lexists(os.path.join(up, "l")), True)
            self.assertEqual(set(self.go(True)["counts"]), {"same"}, what)
        self.assertEqual((os.stat(os.path.join(up, "root")).st_mode & 0o777, os.readlink(os.path.join(up, "l"))), (0o700, "/b"))

    def test_the_layer_before_the_last_one_never_stays_beside_it(self):
        """Row 20: a run killed between the new layer's rename and the old one's removal left upper.old for good."""
        self.go(True)
        old = f"{self.labs}/{L1}/3/upper.old"
        os.makedirs(old + "/root")
        self.go(False)
        self.assertTrue(os.path.isdir(old))                                          # the listing writes nothing
        self.go(True)
        self.assertFalse(os.path.exists(old))

    def test_a_finished_empty_copy_is_never_undone_by_what_is_left_of_the_old_layer(self):
        """Readers 12-15, R4: the device was wiped on the old server; the run was cut while it removed .old. What was left of
        that came back as the device's layer, on every later run too."""
        self.go(True)
        up, real = f"{self.labs}/{L1}/3/upper", shutil.rmtree
        d = os.path.join(self.src, self.DIFF)
        real(d)
        os.makedirs(d)

        def cut(p, *a, **k):
            if str(p).endswith("upper.old") and os.path.isdir(p) and not os.listdir(up):
                os.remove(next(os.path.join(r, x) for r, _, fs in os.walk(p) for x in fs))
                raise KeyboardInterrupt
            return real(p, *a, **k)
        with unittest.mock.patch.object(copystep.shutil, "rmtree", cut), self.assertRaises(KeyboardInterrupt):
            self.go(True)
        self.assertEqual((os.listdir(up), os.path.isdir(up + ".old")), ([], True))
        self.go(True)
        self.assertEqual((os.listdir(up), os.path.exists(up + ".old")), ([], False))

    def test_the_layer_kept_by_a_cut_run_stays_until_a_copy_is_in_place(self):
        """Readers 12-15, R7: the device was started after the kill; the next run deleted .old and had no copy to give."""
        self.go(True)
        up = f"{self.labs}/{L1}/3/upper"
        f = next(os.path.relpath(os.path.join(d, x), up) for d, _, fs in os.walk(up) for x in fs)
        for what in ("running", "the source fails"):
            shutil.copytree(up, up + ".old", symlinks=True)
            self.add(self.DIFF + "/" + f)
            run = subprocess.run
            fail = lambda c, *a, **k: subprocess.CompletedProcess(c, 1, "", "Input/output error") if c[0] == "cp" else run(c, *a, **k)
            with unittest.mock.patch.object(copystep, "upper_in_use", lambda p: what == "running"), \
                    unittest.mock.patch.object(copystep.subprocess, "run", fail):
                self.go(True)
            self.assertTrue(os.path.exists(os.path.join(up + ".old", f)), what)
            shutil.rmtree(up + ".old")
            self.assertTrue(os.path.exists(os.path.join(up, f)), what)

    def test_a_run_killed_between_the_two_renames_loses_no_layer(self):
        """Readers 12-15, M7: the layer here was .old and nothing stood in its place; the next run deleted it before it had a
        new one, and the source then failed: the device had no layer at all."""
        self.go(True)
        up = f"{self.labs}/{L1}/3/upper"
        f = next(os.path.relpath(os.path.join(d, x), up) for d, _, fs in os.walk(up) for x in fs)
        before = sha(os.path.join(up, f))
        self.add(self.DIFF + "/" + f)
        pid, real = os.fork(), os.replace
        if pid == 0:
            def replace(a, b):
                if str(a).endswith("upper" + copystep.PART):
                    os._exit(9)
                return real(a, b)
            copystep.os.replace = replace
            try:
                self.go(True)
            finally:
                os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 9)
        self.assertEqual(sorted(os.listdir(os.path.dirname(up))), ["upper.old", "upper" + copystep.PART])
        self.go(False)
        self.assertFalse(os.path.exists(up))                                         # the listing writes nothing
        run = subprocess.run
        fail = lambda c, *a, **k: subprocess.CompletedProcess(c, 1, "", "Input/output error") if c[0] == "cp" else run(c, *a, **k)
        for _ in range(2):
            with unittest.mock.patch.object(copystep.subprocess, "run", fail):
                rep = self.go(True)
            self.assertEqual([r["to"] for r in rep["failed"]], [up])
            self.assertEqual(sha(os.path.join(up, f)), before)
        self.assertEqual(self.go(True)["kept"], [])                                  # and it is still ours: the new one comes
        self.assertEqual(sha(os.path.join(up, f)), sha(os.path.join(self.src, self.DIFF, f)))
        self.assertEqual(os.listdir(os.path.dirname(up)), ["upper"])

    def test_the_empty_layer_of_a_running_container_is_never_replaced(self):
        """Readers 12-15, M8: a container that had written nothing yet: its folder was replaced under it, and what it wrote
        next went into a deleted one. Asked again just before the swap: one started while the copy ran."""
        up = f"{self.labs}/{L1}/3/upper"
        os.makedirs(up)
        node, asked = os.stat(up).st_ino, []
        for late in (False, True):
            def used(p, *a):
                asked.append(p)
                return p == up and (not late or asked.count(up) > 1)
            asked.clear()
            with unittest.mock.patch.object(copystep, "upper_in_use", used):
                rep = self.go(True)
            self.assertEqual([r["to"] for r in rep["busy"]], [up], late)
            self.assertEqual((os.stat(up).st_ino, os.listdir(up)), (node, []))
        self.assertEqual(self.go(True)["busy"], [])
        self.assertTrue(os.listdir(up))

    def test_a_layer_whose_swap_fails_is_back_in_its_place(self):
        self.go(True)
        up = f"{self.labs}/{L1}/3/upper"
        f = next(os.path.relpath(os.path.join(d, x), up) for d, _, fs in os.walk(up) for x in fs)
        before = sha(os.path.join(up, f))
        self.add(self.DIFF + "/" + f)
        real = os.replace
        def replace(a, b):
            if str(a).endswith("upper" + copystep.PART):
                raise OSError(5, "Input/output error")
            return real(a, b)
        with unittest.mock.patch.object(copystep.os, "replace", replace):
            rep = self.go(True)
        self.assertEqual([r["to"] for r in rep["failed"]], [up])
        self.assertEqual(sha(os.path.join(up, f)), before)
        self.assertEqual(os.listdir(os.path.dirname(up)), ["upper"])
        self.assertEqual(self.go(True)["kept"], [])
        self.assertEqual(sha(os.path.join(up, f)), sha(os.path.join(self.src, self.DIFF, f)))

    def test_one_disk_that_cannot_be_read_stops_only_its_own_device(self):
        """Row 17: the read added before a repoint ended the whole run: no Clouds, no ledger, no accounts."""
        with unittest.mock.patch.object(copystep, "_past_header", side_effect=OSError(5, "Input/output error")):
            rep = self.go(True, self.header_rebase)
        self.assertEqual({(r["overlay"], r["state"]) for r in rep["not_repointed"]},
                         {(f"{self.labs}/{L1}/1", "failed"), (f"{self.images}/qemu/vios-15.6", "failed")})
        self.assertEqual(rep["accounts"]["listed"], ["admin", "bob"])
        self.assertTrue(os.path.isfile(os.path.join(self.data, "engine", "clouds.json")))
        rep = self.go(True, self.header_rebase)                                      # and the next run points it
        self.assertEqual((rep["not_repointed"], rep["kept"]), ([], []))
        with open(f"{self.labs}/{L1}/1/virtioa.qcow2", "rb") as f:
            self.assertTrue(f.read().endswith(b"|based on new"))

    def test_a_ledger_of_the_wrong_type_is_read_as_none(self):
        """Row 21: a traceback; what is here and not known to be ours is kept."""
        self.go(True)
        mine, led = f"{self.labs}/{L1}/2/nvram_00002", os.path.join(self.data, "movein", "copied.json")
        with open(led) as f:
            good = json.load(f)
        self.add(self.NV)
        for bad in ([], "x", 5, {mine: "text"}, {mine: [1]}, {mine: None}, {mine: {"pending": True, "was": "text", "pre": sha(mine)}},
                    {mine: {"pending": True, "was": "text", "rest": None, "pre": 1}}):
            with open(led, "w") as f:
                json.dump({**good, **bad} if isinstance(bad, dict) else bad, f)
            rep = self.go(False)
            self.assertIn(mine, [r["to"] for r in rep["kept"]], bad)


class TornAndWrongDisks(Base):
    def test_a_containers_layer_changing_while_copied_is_failed_never_recorded(self):
        """Audit 12-13, E3-10: a container's layer was copied with cp -a and recorded as copied, unchecked; one still
        running on the old server gave a torn copy without a word."""
        real = copystep.subprocess.run
        def cp_then_change(cmd, *a, **k):
            r = real(cmd, *a, **k)
            if cmd[:1] == ["cp"]:                                 # the device writes on while the copy ends
                f = next(os.path.join(d, x) for d, _, fs in os.walk(cmd[-2]) for x in fs)
                with open(f, "a") as g:
                    g.write("written during the copy")
            return r
        with unittest.mock.patch.object(copystep.subprocess, "run", cp_then_change):
            rep = self.go(True)
        torn = [r for r in rep["failed"] if r["to"].endswith("/upper")]
        self.assertTrue(torn)
        self.assertIn("changed on the source while it was copied", torn[0]["why"])
        self.assertFalse(any(os.path.exists(r["to"] + copystep.PART) for r in torn))
        self.assertEqual(set(self.go(True)["counts"]) - {"same"}, {"copy"})   # the next run copies it again

    def test_a_part_left_by_a_killed_copy_goes_at_the_next_run(self):
        """Final list 55: a copy killed in the middle left its half (copystep.PART) beside the file for good when the next run found the
        file already the same (or kept it): only a copy over it removed it. A file of the old server called so is never touched."""
        self.go(True)
        disk = f"{self.labs}/{L1}/1/virtioa.qcow2"
        with open(disk + copystep.PART, "wb") as f:                          # what a kill in the middle of _write leaves
            f.write(b"half")
        self.assertEqual(set(self.go(True)["counts"]), {"same"})
        self.assertFalse(os.path.exists(disk + copystep.PART))
        base = os.path.join(self.src, "var", "lib", "twinax-agent", "labs", L1, "7", "cfg")   # the old server's own pair: a folder of
        os.makedirs(base)                                                                    # its builder is taken whole
        for name, data in (("a", b"one"), ("a.part", b"its own")):
            with open(os.path.join(base, name), "wb") as f:
                f.write(data)
        for _ in range(2):
            self.go(True)
            with open(f"{self.labs}/{L1}/7/cfg/a.part", "rb") as f:
                self.assertEqual(f.read(), b"its own")

    def test_the_half_copy_of_an_older_version_goes(self):
        """Duet V-25: its name was plain .part, which no run of this version removed (up to a whole disk)."""
        self.go(True)
        disk = f"{self.labs}/{L1}/1/virtioa.qcow2"
        with open(disk, "rb") as f:
            here = hashlib.sha256(f.read()).hexdigest()
        for cut in (True, False):
            with open(disk + ".part", "wb") as f:
                f.write(b"half")
            if cut:                                          # what the run that was killed had written down
                with open(os.path.join(self.data, "movein", "copied.json.journal"), "a", encoding="utf-8") as f:
                    f.write(json.dumps({"to": disk, "pending": True, "pre": here, "was": {"source": here, "here": here}}) + "\n")
            self.go(True)
            self.assertEqual(os.path.exists(disk + ".part"), not cut)          # a file nobody noted down is not ours to remove

    def test_a_file_of_the_old_server_called_part_survives_a_copy_of_its_neighbour(self):
        """`a` was copied through `a.part`, which is the old server's own file, already in place when `a` changed there."""
        base = os.path.join(self.src, "var", "lib", "twinax-agent", "labs", L1, "7", "cfg")
        os.makedirs(base)
        for name, data in (("a.part", b"its own"), ("a", b"one")):
            with open(os.path.join(base, name), "wb") as f:
                f.write(data)
        self.go(True)
        here = f"{self.labs}/{L1}/7/cfg/"
        with unittest.mock.patch.object(copystep.os, "replace", side_effect=OSError("cut")):
            with self.assertRaises(OSError):
                copystep._write(types.SimpleNamespace(stat=lambda p: os.stat(here + "a")), "a", here + "a", data=b"two")
        with open(here + "a.part", "rb") as f:
            self.assertEqual(f.read(), b"its own")

    def test_a_gns3_machines_disk_is_named_with_the_command_to_use(self):
        """E3-15 (a): the copy step pointed at a GNS3 VM's disk ended in a traceback naming no command."""
        with unittest.mock.patch.object(copystep, "scan", lambda src, raw_db=None: common.Plan("gns3", src.root)):
            with self.assertRaises(SystemExit) as e:
                copystep.main([self.src])
        self.assertIn("python3 -m movein.gns3lab", str(e.exception.code))
        empty = os.path.join(self.t, "nothing-here")             # no setup at all: not told to import GNS3 projects (E3-N9)
        os.makedirs(empty)
        with self.assertRaises(SystemExit) as e:
            copystep.main([empty])
        self.assertIn("setup found here", str(e.exception.code))
        self.assertNotIn("gns3lab", str(e.exception.code))


class NothingLeftInSilence(Base):
    """Audit 12-13 (Duet ran them): D1-03, the old server's own templates were listed and never brought (their devices
    came as an unknown type, started without options); E3-02, an earlier twinax's data, captures and backups were listed
    and neither copied nor named, exit 0; E3-05, a link hiding labs left them out without a word, exit 0."""

    def test_every_folder_a_reader_starts_from_is_missed_when_its_disk_is(self):
        """12-15 read, row 11: containers' and images' own folders, the old backups, the database, an empty mount point."""
        for at in ("opt/unetlab/addons", "opt/unetlab/labs", "opt/unetlab/tmp", "var/lib/docker", "var/lib/docker/overlay2",
                   "var/lib/docker/containers", "var/lib/containerd", "var/lib/mysql/eve_ng_db",
                   "var/lib/twinax-console", "var/lib/twinax-agent/labs"):
            p = os.path.join(self.src, at)
            there = os.path.exists(p)
            if there:
                os.rename(p, self.t + "/away")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            os.makedirs(os.path.join(self.src, "mnt/disk2"), exist_ok=True)
            for to in ("/data9/not-mounted", "/mnt/disk2"):                         # nothing there; its mount point, empty
                os.symlink(to, p)
                self.assertEqual(self.blind(), ["/" + at], to)
                os.remove(p)
            os.mkdir(p)                                                              # mounted at the folder itself
            self.put("etc/fstab", f"UUID=1 / ext4 defaults 0 1\n# UUID=3 /opt/unetlab xfs x 0 0\nUUID=2 /{at}/ ext4 defaults 0 2\n")
            self.assertEqual(self.blind(), ["/" + at])
            self.put("etc/fstab", f"tmpfs /{at} tmpfs defaults 0 0\n\nbroken\n")
            self.assertEqual(self.blind(), [])                                       # in memory there: empty on any disk
            os.rmdir(p)
            if there:
                os.rename(self.t + "/away", p)
            os.remove(os.path.join(self.src, "etc/fstab"))

    def test_a_link_that_works_is_read_through_and_nothing_is_asked(self):
        """12-15 read, row 7: the whole platform's folder, a link to another place of the same
        disk: every file came, and the run ended in error asking for what it had read."""
        whole = self.go(False)["counts"]
        for at in ("opt/unetlab", "opt/unetlab/addons", "var/lib/docker", "opt"):
            p, to = os.path.join(self.src, at), os.path.join(self.src, "data", at)
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.move(p, to)
            os.symlink("/data/" + at, p)
            self.assertEqual((self.blind(), self.go(False)["counts"], self.main("--without-twinax-data")[0]), ([], whole, 0), at)
            os.remove(p)
            shutil.move(to, p)
            shutil.rmtree(os.path.join(self.src, "data"))

    def put(self, rel, text):
        p = os.path.join(self.src, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)

    def main(self, *flags):
        src = common.Source(self.src)
        c = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {},
                            rebase=lambda *a, **k: [], card_here=lambda c: True)
        with unittest.mock.patch.object(copystep, "copy", lambda *a, **k: c.run(False, lambda _: None)), \
                unittest.mock.patch("sys.stdout", io.StringIO()) as out:
            return copystep.main([self.src, "--accept-one-copy", *flags]), out.getvalue()   # (the fixture's pods: E3-04)

    def test_custom_templates_come_as_the_admins_definitions_on_a_master_without_pyyaml(self):
        # a real EVE-NG template: a comment first, options folded over two lines, the end line `...`
        self.put("opt/unetlab/html/templates/intel/mycustom.yml", "# Copyright\n---\ntype: qemu\nname: My box\n"
                 "description: My appliance\ncpu: 2\nram: 2048\nqemu_options: -machine type=pc,accel=kvm\n  -nographic\n...\n")
        self.put("opt/unetlab/html/templates/amd/mycustom.yml", "---\ntype: qemu\nname: My box\ndescription: My appliance\n"
                 "cpu: 2\nram: 4096\nqemu_options: -machine type=pc,accel=kvm\n  -nographic\n...\n")
        with unittest.mock.patch.dict(sys.modules, {"yaml": None}):          # a master: no PyYAML
            rep = self.go(True)
        self.assertEqual(rep["failed"], [])
        import devdefs
        with unittest.mock.patch.object(devdefs, "CUSTOM", devdefs.Path(self.data, "devices")):
            intel, amd = devdefs.get("mycustom", "GenuineIntel"), devdefs.get("mycustom", "AuthenticAMD")
        self.assertEqual((intel["type"], intel["name"], intel["description"], intel["cpu"]), ("qemu", "My box", "My appliance", 2))
        self.assertEqual((intel["ram"], amd["ram"]), (2048, 4096))           # what differs stays per CPU maker
        self.assertEqual(intel["qemu_options"], "-machine type=pc,accel=kvm -nographic")
        self.assertFalse(os.path.exists(os.path.join(self.data, "devices", "vios.yaml")))   # twinax's own replaces stock ones
        self.assertIn("the old platform's templates", [n["what"] for n in rep["not_brought"]])
        self.assertEqual(set(self.go(True)["counts"]), {"same"})                # the top-up: nothing new

    def test_a_definition_changed_here_is_kept_and_a_broken_template_is_named(self):
        old = "---\ntype: qemu\nname: My box\ndescription: My appliance\ncpu: 2\nram: 2048\n...\n"
        self.put("opt/unetlab/html/templates/intel/mycustom.yml", old)
        self.go(True)
        mine = os.path.join(self.data, "devices", "mycustom.yaml")
        with open(mine, "a") as f:
            f.write("# the admin's own change\n")
        before = sha(mine)
        self.assertEqual(self.go(True)["kept"], [])                                 # nothing new there (Duet E-202)
        self.put("opt/unetlab/html/templates/intel/mycustom.yml", old.replace("ram: 2048", "ram: 4096"))
        rep = self.go(True)
        self.assertEqual(sha(mine), before)
        self.assertEqual([r["to"] for r in rep["kept"]], [mine])
        self.put("opt/unetlab/html/templates/intel/mycustom.yml", "---\ntype: [qemu\n")
        rep = self.go(True)
        self.assertEqual(len(rep["failed"]), 1)
        self.assertIn("mycustom.yml", rep["failed"][0]["what"])

    def test_an_old_disks_newer_twinax_folder_is_named_and_ends_in_error(self):
        """Final list 6: /var/lib/twinax (labs, images, data, backups) of an old server that already had it was neither
        copied nor named, exit 0."""
        new = lambda: [(n["paths"], n["unless"]) for n in self.go(False)["not_brought"] if "/var/lib/twinax" in n["what"]]
        self.assertEqual(new(), [])
        os.makedirs(os.path.join(self.src, "var/lib/twinax/labs"))
        self.assertEqual(new(), [])                                              # made and never used: nothing to bring
        self.put("var/lib/twinax/labs/Course/mine.unl", "<lab id='7'/>")
        self.put("var/lib/twinax/images/qemu/mine-1/hda.qcow2", "I")
        self.assertEqual(new(), [(["/var/lib/twinax/images", "/var/lib/twinax/labs"], "--without-twinax-data")])
        rc, out = self.main()
        self.assertEqual((rc, "/var/lib/twinax" in out), (1, True))
        self.put("var/lib/twinax/data/policy.json", '{"users": {}}')    # its rights (A7: no older folder speaks for them)
        self.assertEqual(self.main("--without-twinax-data")[0], 0)
        shutil.rmtree(os.path.join(self.src, "var/lib/twinax"))
        os.symlink("/data9/not-mounted", os.path.join(self.src, "var/lib/twinax"))
        self.assertEqual(new(), [(["/var/lib/twinax"], "--without-twinax-data")])

    def test_a_top_folder_on_a_disk_that_is_not_mounted_is_named(self):
        """Duet's round 3, E3-N6: labs/ itself (or a folder above it) a link to a missing disk: an empty list, exit 0."""
        for top in ("opt/unetlab/labs", "opt/unetlab/addons", "var/lib/docker"):
            p = os.path.join(self.src, top)
            os.rename(p, p + "-away")
            os.symlink("/data9/not-mounted", p)
            blind = [n for n in self.go(False)["not_brought"] if n["what"] == "links and folders not read"]
            self.assertEqual([n["paths"] for n in blind], [["/" + top]])
            os.remove(p)
            os.rename(p + "-away", p)
        self.assertEqual([n for n in self.go(False)["not_brought"] if n["what"] == "links and folders not read"], [])

    def blind(self):
        return [p for n in self.go(False)["not_brought"] if n["what"] == "links and folders not read" for p in n["paths"]]

    def test_a_folder_linked_to_a_disk_whose_mount_point_is_empty_is_missed_too(self):
        p = os.path.join(self.src, "opt/unetlab/labs")
        shutil.rmtree(p)
        os.makedirs(os.path.join(self.src, "mnt/disk2/labs"))
        os.symlink("/mnt/disk2/labs", p)
        self.put("etc/fstab", "UUID=2 /mnt/disk2/labs ext4 defaults 0 2\n")
        self.assertIn("/opt/unetlab/labs", self.blind())

    def test_an_unpacked_backup_is_told_to_be_restored_and_known_once_it_is(self):
        """12-15 read, row 18: the advice was to make a backup on the old server; and after that very backup had been
        restored the question stayed, its folder having another name."""
        box = os.path.join(self.t, "anything")
        os.makedirs(box)
        for name, at in (("labs", "opt/unetlab/labs"), ("addons", "opt/unetlab/addons"), ("eve_ng_db.sql", "root/eve_ng_db.sql")):
            shutil.move(os.path.join(self.src, at), os.path.join(box, name))
        self.src = box
        self.put("twinax-data/state.json", "{}")
        self.put("backup.json", '{"created": 1}')
        left = lambda: [n for n in self.go(False)["not_brought"] if n["what"] == "an earlier twinax's data"]
        self.assertIn("the one this folder was unpacked from", left()[0]["why"])
        self.assertNotIn("on the old server first", left()[0]["why"])
        os.makedirs(self.data, exist_ok=True)
        for text, asked in (('["eve-backup-20250101-000000.tar.gz"]', True),                   # another server's
                            (json.dumps(["sha256:" + hashlib.sha256(b'{"created": 1}').hexdigest()]), False),
                            ('["anything.tar.gz"]', False)):
            with open(os.path.join(self.data, "restored-backups.json"), "w") as f:
                f.write(text)
            self.assertEqual(bool(left()), asked, text)

    def test_a_link_hiding_labs_is_named_and_ends_in_error_until_accepted(self):
        os.makedirs(os.path.join(self.src, "data2", "shared-labs"))               # a second disk, mounted there
        os.symlink("/data2/shared-labs", os.path.join(self.src, "opt/unetlab/labs/Shared"))
        os.symlink("/data3/not-mounted", os.path.join(self.src, "opt/unetlab/labs/Gone"))
        rep = self.go(False)
        blind = next(n for n in rep["not_brought"] if n["what"] == "links and folders not read")
        self.assertEqual((blind["paths"], blind["unless"]), (["/opt/unetlab/labs/Gone", "/opt/unetlab/labs/Shared"], "--accept-unread"))
        self.assertEqual(self.main("--without-twinax-data")[0], 1)
        print("DBG", self.main("--without-twinax-data", "--accept-unread"))
        self.assertEqual(self.main("--without-twinax-data", "--accept-unread")[0], 0)


class Containerd(Base):
    """Cutover 12-10: the EVE disk's Docker kept its images in containerd's store; the move-in listed none, in silence."""
    def blob(self, data):
        d = hashlib.sha256(data).hexdigest()
        p = os.path.join(self.src, "var/lib/containerd", containerd.CONTENT, d)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
        return {"digest": "sha256:" + d, "size": len(data)}

    def image(self, text):
        t = io.BytesIO()
        with tarfile.open(fileobj=t, mode="w") as tar:
            i = tarfile.TarInfo("hello")
            i.size = len(text)
            tar.addfile(i, io.BytesIO(text))
        layer = {**self.blob(t.getvalue()), "mediaType": "application/vnd.oci.image.layer.v1.tar"}
        cfg = self.blob(json.dumps({"os": "linux", "architecture": "amd64", "config": {"Cmd": ["/hello"]}, "x": text.decode()}).encode())
        m = self.blob(json.dumps({"schemaVersion": 2, "config": cfg, "layers": [layer]}).encode())
        arch = registry.platform_of()["architecture"]
        top = self.blob(json.dumps({"schemaVersion": 2, "manifests": [{**m, "platform": {"os": "linux", "architecture": arch}}]}).encode())
        return top["digest"], layer["digest"]

    def setUp(self):
        super().setUp()
        self.lab, _ = self.image(b"lab")
        svc, _ = self.image(b"service")
        cut, gone = self.image(b"cut")
        os.remove(os.path.join(self.src, "var/lib/containerd", containerd.CONTENT, gone[7:]))
        self.svc_id = "ab" * 32
        self.dev_id = "cd" * 32
        self.names = {"docker.io/library/tool:1": self.lab, "docker.io/me/office:old": svc, "docker.io/library/cut:1": cut}
        self.store({**self.names, "moby-dangling@" + svc: svc})
        bolt(os.path.join(self.src, "var/lib/containerd", containerd.SNAPS, "metadata.db"),
             {"v1": {"snapshots": {"moby/7/dev": {"id": b"\xac\x02"}}}})                              # varint 300
        up = os.path.join(self.src, "var/lib/containerd", containerd.SNAPS, "snapshots/300/fs/etc")
        os.makedirs(up)
        with open(up + "/mine", "w") as f:
            f.write("kept")
        for cid, name, img in ((self.svc_id, "office-1", "me/office:new"), (self.dev_id, f"{L1}-0-77", "tool:1")):
            d = os.path.join(self.src, "var/lib/docker/containers", cid)
            os.makedirs(d)
            with open(d + "/config.v2.json", "w") as f:
                json.dump({"Name": "/" + name, "Config": {"Image": img}}, f)

    def store(self, names):
        bolt(os.path.join(self.src, "var/lib/containerd", containerd.META), {"v1": {"moby": {
            "images": {n: {"target": {"digest": d.encode()}} for n, d in names.items()},
            "snapshots": {"overlayfs": {self.dev_id: {"name": b"moby/7/dev"}}}}}})

    def test_images_come_with_their_names_and_the_servers_own_services_are_named(self):
        self.go(False)
        self.assertFalse(os.path.exists(self.data))                          # the list writes nothing
        rep = self.go(True)
        here = registry.Store(os.path.join(self.data, "engine", "oci"))
        self.assertEqual(here.inspect("tool:1")["Id"], self.lab)
        out = os.path.join(self.t, "out.tar")
        here.export("tool:1", out)
        with tarfile.open(out) as t:
            self.assertEqual(t.extractfile("hello").read(), b"lab")
        self.assertIsNone(here.inspect("me/office:old"))
        self.assertTrue(any("me/office:old: not copied: a service" in n for n in rep["notes"]), rep["notes"])
        self.assertEqual([r["what"] for r in rep["failed"]], ["container image cut:1"])      # said, never half there
        self.assertIsNone(here.inspect("cut:1"))
        self.assertEqual(self.go(True)["counts"], {"failed": 1, "same": rep["counts"]["copy"]})    # the top-up

    def test_a_container_image_the_disk_has_no_room_for_is_failed_before_it_is_pulled(self):
        """Duet's round 3, E3-N8: only the files' room was checked; the images then ran the server's disk full."""
        src = common.Source(self.src)
        c = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {}, rebase=lambda *a, **k: [])
        with unittest.mock.patch.object(copystep, "ROOM_SPARE", 1 << 60):
            c.container_images(True, lambda _: None)
        row = next(r for r in c.rows if r["what"].endswith("tool:1"))
        self.assertEqual(row["action"], "failed")
        self.assertIn("make room", row["why"])
        self.assertIsNone(registry.Store(os.path.join(self.data, "engine", "oci")).inspect("tool:1"))

    def test_an_image_a_lab_uses_comes_even_when_a_service_runs_it(self):
        src = common.Source(self.src)
        plan = common.scan(src)
        plan.lab_images.add("me/office:old")
        copystep.Copier(src, plan, self.images, self.labs, self.data, held=lambda p: {}, rebase=lambda *a, **k: [], card_here=lambda c: True).run(True, lambda _: None)
        self.assertIsNotNone(registry.Store(os.path.join(self.data, "engine", "oci")).inspect("me/office:old"))

    def test_this_servers_own_image_of_that_name_stays(self):
        self.go(True)
        new, _ = self.image(b"newer")
        self.store({"docker.io/library/tool:1": new})
        self.go(True)
        here = registry.Store(os.path.join(self.data, "engine", "oci"))
        self.assertEqual(here.inspect("tool:1")["Id"], new)                  # ours from the first run: topped up
        here._change(lambda t: t["tool:1"].update(id="sha256:" + "0" * 64))     # pulled here since
        rep = self.go(True)
        self.assertEqual(here.inspect("tool:1")["Id"], "sha256:" + "0" * 64)
        self.assertTrue(any("its own image under that name" in n for n in rep["notes"]))

    def test_a_devices_writable_layer_is_found_there_too(self):
        self.go(True)
        with open(f"{self.labs}/{L1}/77/upper/etc/mine") as f:
            self.assertEqual(f.read(), "kept")

    def test_an_image_pulled_by_digest_comes_and_a_name_twinax_cannot_use_is_said(self):
        """Recheck 5, F6: every name with an @ was taken for Docker's untagged leftovers."""
        by = "docker.io/library/tool@" + self.lab
        self.store({by: self.lab, "docker.io/library/BAD NAME:1": self.lab, "moby-dangling@" + self.lab: self.lab})
        rep = self.go(True)
        self.assertIsNotNone(registry.Store(os.path.join(self.data, "engine", "oci")).inspect("tool@" + self.lab))
        self.assertTrue(any("BAD NAME" in n and "cannot use that name" in n for n in rep["notes"]), rep["notes"])
        self.assertFalse(any("dangling" in x for x in rep["notes"] + [r["what"] for r in rep["failed"]]))

    def test_entries_that_overlap_are_refused_before_they_fill_the_memory(self):
        """Recheck 5, F4: 65535 keys, each a long slice of the same bytes: terabytes from a 5 MB file."""
        p = os.path.join(self.src, "var/lib/containerd", containerd.META)
        n, size = 65535, 5 << 20
        heads = b"".join(struct.pack("<IIII", 1, 16 * (n - i), 1 << 20, 16) for i in range(n))
        bolt(p, page=(struct.pack("<QHHI", 2, 2, n, 0) + heads).ljust(size, b"\0"))
        with open(p, "rb") as f:
            db = containerd.Bolt(f)
            with self.assertRaises(ValueError):
                for _ in db.items():
                    pass
            self.assertLess(db.left, 0)
            db.close()

    def test_a_damaged_store_is_said_and_never_loops(self):
        p = os.path.join(self.src, "var/lib/containerd", containerd.META)
        loop = struct.pack("<QHHI", 2, 1, 1, 0) + struct.pack("<IIQ", 16, 0, 2)
        far = struct.pack("<QHHI", 2, 1, 1, 0) + struct.pack("<IIQ", 16, 0, 1 << 60)
        for make in (lambda: bolt(p, page=loop), lambda: bolt(p, page=far), lambda: open(p, "wb").close(), lambda: open(p, "wb").write(b"x" * 9000)):
            make()
            plan = common.scan(common.Source(self.src))
            self.assertTrue(any("could not be read" in w and "containerd" in w for w in plan.warnings), plan.warnings)


class Licence(Base):
    def test_no_licence_line_for_this_machine_is_said(self):
        """Cutover 12-10: the old server's name had the key, this one's had none, and every IOL device stopped at its start."""
        with open(os.path.join(self.src, "opt/unetlab/addons/iol/bin/iourc"), "w") as f:
            f.write("[license]\nold-box = 0123456789abcdef;\n")
        src = common.Source(self.src)
        for host, said in (("new-box", True), ("old-box", False)):
            rep = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {}, rebase=lambda *a, **k: [],
                                  card_here=lambda c: True, host=host).run(False)
            self.assertEqual(any("no key for this machine" in n for n in rep["notes"]), said)
            self.assertNotIn("0123456789abcdef", json.dumps(rep, default=str))

    def test_this_servers_own_file_is_the_one_judged_when_it_stays(self):
        with open(os.path.join(self.src, "opt/unetlab/addons/iol/bin/iourc"), "w") as f:
            f.write("[license]\nold-box = 0123456789abcdef;\n")
        os.makedirs(os.path.join(self.images, "iol/bin"))
        with open(os.path.join(self.images, "iol/bin/iourc"), "w") as f:
            f.write("[license]\nnew-box = fedcba9876543210;\n")
        src = common.Source(self.src)
        for host, said in (("new-box", False), ("old-box", True)):
            rep = copystep.Copier(src, common.scan(src), self.images, self.labs, self.data, held=lambda p: {}, rebase=lambda *a, **k: [],
                                  card_here=lambda c: True, host=host).run(False)
            self.assertEqual(any("no key for this machine" in n for n in rep["notes"]), said, host)


if __name__ == "__main__":
    unittest.main()

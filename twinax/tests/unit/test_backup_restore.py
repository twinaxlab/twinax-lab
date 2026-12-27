"""A restore must never break the cluster's trust (2026-11-29 21:40: a cluster thread found ca.pem gone in the middle of a
restore, made a new CA, and every agent was cut off with CERTIFICATE_UNKNOWN)."""
import contextlib, fcntl, glob, hashlib, json, os, shutil, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch


def fake_stores(log=None, added=None, present=()):
    """Stand-ins for the account store and the policy, as a restore asks them (no file of the real ones is touched)."""
    log = [] if log is None else log
    acc, pol = types.ModuleType("accounts"), types.ModuleType("policy")
    import accounts as real
    acc._read = real._read                           # what an account file must look like: the store's own rule
    acc.forget = lambda: log.append("forget")
    acc.users = lambda: {n: {} for n in present}     # accounts already on the server
    acc.taken_names = lambda: {n.rstrip(" ").casefold() for n in present}
    acc.replaced = lambda: (log.append("replaced"), contextlib.nullcontext())[1]
    acc.import_users = lambda rows: log.append(rows) or {"added": [r["username"] for r in rows] if added is None else added,
                                                        "kept": [], "replaced": []}
    acc.import_tokens = lambda toks, only=None: log.append(("tokens", dict(toks or {}), set(only or ()))) or 0
    pol.add_entries = lambda names, role="admin", rights=None, over=False: log.extend([("policy", list(names)), ("role", role)]) or list(names)
    pol.read_file = lambda: None                    # no live policy.json: nothing to keep (ReviewOfTheFixes gives one)
    pol.keep_live_entries = lambda live, names=None: log.append(("keep", live)) or []
    pol.writing = contextlib.nullcontext
    pol.managers = lambda: ["admin"]                # an administrator is here (test_rights_carried runs the real one)
    return {"accounts": acc, "policy": pol}

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.LABS = "/unused-labs"
fake_core.EXTRA_ROUTES = {}
fake_core.TICKS = []
fake_core.need_admin = lambda user: None
fake_core.db_cnf = lambda: "--defaults-extra-file=/unused/.eve-db.cnf"
fake_core.Fail = type("Fail", (Exception,), {})
fake_core._old_db = lambda: True                      # the old platform's database is here (the classes below say otherwise)
fake_core.lock = threading.Lock()                     # core.save_state's lock (review D11)
with patch.dict(sys.modules, {"core": fake_core}), patch("os.makedirs"):
    import backup
import pki


def pki_set(d):
    pki.ensure_ca(d)
    pki.server_files(d)


def read(d):
    return {f: open(os.path.join(d, f), "rb").read() for f in pki.PKI_FILES}



def setUpModule():
    """The container image store is the server's real one by default (registry.DEFAULT_ROOT): on a machine where twinax is
    installed a backup packed its gigabytes into this run's folder until the memory cap ended the run (server-1, 12-23). Here
    it is a folder that does not exist, as on a machine without twinax; a test that wants a store patches its own on top."""
    p = patch.object(backup.imagepaths, "oci_root", lambda: os.path.join(tempfile.gettempdir(), "no-oci-store"))
    p.start()
    unittest.addModuleCleanup(p.stop)

class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.live, self.staged = os.path.join(self.tmp, "live"), os.path.join(self.tmp, "staged")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class PkiSet(Base):
    def test_a_made_set_matches(self):
        pki_set(self.live)
        self.assertTrue(pki.matching_set(self.live))

    def test_ca_pem_of_another_ca_does_not_match(self):
        pki_set(self.live); pki_set(self.staged)
        shutil.copy(os.path.join(self.staged, "ca.pem"), os.path.join(self.live, "ca.pem"))
        self.assertFalse(pki.matching_set(self.live))

    def test_lone_certificate_is_refused_not_replaced(self):
        pki_set(self.live)
        before = open(os.path.join(self.live, "ca.pem"), "rb").read()
        os.remove(os.path.join(self.live, "ca.key"))
        with self.assertRaises(RuntimeError):
            pki.ensure_ca(self.live)
        self.assertEqual(open(os.path.join(self.live, "ca.pem"), "rb").read(), before)
        self.assertFalse(os.path.exists(os.path.join(self.live, "ca.key")))

    def test_lone_key_gets_its_certificate_back(self):
        pki_set(self.live)
        os.remove(os.path.join(self.live, "ca.pem"))
        pki.ensure_ca(self.live)
        self.assertTrue(pki.matching_set(self.live), "the re-made ca.pem must belong to the live key and sign server.pem")


class Restore(Base):
    def test_mismatched_backup_keeps_the_live_trust(self):
        pki_set(self.live); pki_set(self.staged)
        other = os.path.join(self.tmp, "other"); pki_set(other)
        shutil.copy(os.path.join(other, "ca.pem"), os.path.join(self.staged, "ca.pem"))
        live = read(self.live)
        note = backup._cluster_pki(self.staged, self.live)
        backup._put(self.staged, self.live)
        self.assertEqual(read(self.live), live)
        self.assertIn("live ones were kept", note)

    def test_backup_without_pki_keeps_the_live_trust(self):
        pki_set(self.live); os.makedirs(self.staged)
        open(os.path.join(self.staged, "members.db"), "w").write("x")
        live = read(self.live)
        backup._cluster_pki(self.staged, self.live)
        backup._put(self.staged, self.live)
        self.assertEqual(read(self.live), live)

    def test_matching_backup_set_comes_back_and_says_so(self):
        pki_set(self.live); pki_set(self.staged)
        staged = read(self.staged)
        note = backup._cluster_pki(self.staged, self.live)
        backup._put(self.staged, self.live)
        self.assertEqual(read(self.live), staged)
        self.assertIn("added again", note)
        self.assertEqual(backup._cluster_pki(self.staged, self.live), "")

    def test_no_file_is_ever_missing_while_replaced(self):
        """The old restore removed data/cluster and copied it back: a reader in between saw no CA."""
        pki_set(self.live); pki_set(self.staged)
        open(os.path.join(self.live, "gone.json"), "w").write("{}")
        seen, real = [], shutil.copy2
        def copy2(src, dst, **kw):
            seen.append(sorted(f for f in pki.PKI_FILES if not os.path.exists(os.path.join(self.live, f))))
            return real(src, dst, **kw)
        with patch.object(backup.shutil, "copy2", copy2):
            backup._put(self.staged, self.live)
        self.assertTrue(seen and all(m == [] for m in seen), seen)
        self.assertFalse(os.path.exists(os.path.join(self.live, "gone.json")), "a file the backup lacks goes")
        self.assertEqual(read(self.live), read(self.staged))

    def test_cluster_thread_during_restore_makes_no_new_ca(self):
        """A thread calling server_files over and over while the restore runs never makes a CA."""
        pki_set(self.live); pki_set(self.staged)
        stop, made = threading.Event(), []
        real = pki._run
        def run(*a):
            if a[0] == "ecparam" or (a[0] == "req" and "-x509" in a):       # a new key or a new CA certificate
                made.append(a[0])
            return real(*a)
        def reader():
            while not stop.is_set():
                pki.server_files(self.live)
        with patch.object(pki, "_run", run):
            t = threading.Thread(target=reader); t.start()
            try:
                for _ in range(20):
                    with pki.LOCK:
                        backup._put(self.staged, self.live)
            finally:
                stop.set(); t.join()
        self.assertEqual(made, [])
        self.assertTrue(pki.matching_set(self.live))


class Review(Base):
    """Fable's review of the night fixes (2026-11-29), items 2 to 4."""

    def test_the_restores_result_outlives_its_restart(self):
        p = os.path.join(self.tmp, ".last-restore.json")
        open(p, "w").write('{"ok": true, "message": "restore: restored x; the backup\'s cluster certificates did not belong '
                           'together, so the live ones were kept"}')
        backup.state.update(ok=None, message="")
        backup._load_last(p)
        self.assertTrue(backup.state["ok"])
        self.assertIn("live ones were kept", backup.state["message"])
        self.assertFalse(os.path.exists(p), "read once")
        backup._load_last(p)                                  # none there: nothing changes, nothing raised
        self.assertIn("live ones were kept", backup.state["message"])

    def test_the_listener_comes_up_without_the_ca_key(self):
        """It needs only ca.pem to trust members; a missing key used to kill the listener thread for good."""
        os.environ["TWINAX_CLUSTER_TEST"] = "1"
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
        import cluster
        pki_set(self.live)
        os.remove(os.path.join(self.live, "ca.key"))
        srv = cluster.make_server(types.SimpleNamespace(dir=self.live), "127.0.0.1", port=0)
        try:
            self.assertTrue(srv.socket.getsockname()[1])
        finally:
            srv.server_close()

    def test_a_failed_write_leaves_no_empty_certificate(self):
        """A full disk at the listener's issue: the error reaches _made, nothing is renamed into place."""
        pki.ensure_ca(self.live)
        def full(fd):
            raise OSError(28, "No space left on device")
        with patch.object(pki.os, "fsync", full):
            with self.assertRaises(OSError):
                pki.server_files(self.live)
        self.assertFalse(os.path.exists(os.path.join(self.live, "server.key")))
        self.assertFalse(os.path.exists(os.path.join(self.live, "server.pem")))
        pki.server_files(self.live)                           # and the next try makes them
        self.assertTrue(pki.matching_set(self.live))



if __name__ == "__main__":
    unittest.main()


class SharesOfAnOlderBackup(unittest.TestCase):
    def test_the_accounts_an_older_backup_adds_get_their_shared_pod_back(self):
        """Audit 12-08, M32: an older backup's accounts came back without their shared-pod settings."""
        import contextlib
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        staged = os.path.join(t, "staged.json")
        with open(staged, "w") as f:
            json.dump({"ann": 3, "bo": {"pod": 4, "lab": "x"}, "cy": 9}, f)
        os.makedirs(os.path.join(t, "data"))
        with open(os.path.join(t, "data", "shared_pods.json"), "w") as f:
            json.dump({"bo": 7}, f)                                              # bo is here already: keeps its own
        acc = types.SimpleNamespace(replaced=contextlib.nullcontext)
        with patch.object(backup.core, "DATA", os.path.join(t, "data"), create=True), patch.dict(sys.modules, {"accounts": acc}):
            self.assertEqual(backup._shares_back(staged, {"ann", "bo"}), 1)       # cy was not added by this restore
            self.assertEqual(backup._shares_back(os.path.join(t, "none.json"), {"ann"}), 0)
        with open(os.path.join(t, "data", "shared_pods.json")) as f:
            self.assertEqual(json.load(f), {"bo": 7, "ann": 3})


class PackedWhileWritten(unittest.TestCase):
    """2026-12-02 regression: the before-restore backup packed the data folder while a stop rewrote a device's state file
    through a temp copy; the vanished temp failed the backup, the restore with it, and the half-written backup stayed."""
    def test_temp_files_never_packed_and_a_vanished_file_left_out(self):
        import tarfile
        src = tempfile.mkdtemp()
        os.makedirs(os.path.join(src, "engine"))
        for f in ("a.json", ".tmp-x1y2", "b.tmp", "c.part", "gone.json"):
            open(os.path.join(src, "engine", f), "w").write("{}")
        out = os.path.join(tempfile.mkdtemp(), "t.tar.gz")
        real = tarfile.TarFile.add
        def add(self, name, arcname=None, recursive=True, **kw):
            if name.endswith("gone.json"):
                raise FileNotFoundError(name)              # removed between the listing and its read
            return real(self, name, arcname, recursive=recursive, **kw)
        with tarfile.open(out, "w:gz") as t, patch.object(tarfile.TarFile, "add", add):
            backup.add_tree(t, src, "twinax-data")
        with tarfile.open(out) as t:
            names = sorted(t.getnames())
        self.assertEqual(names, ["twinax-data", "twinax-data/engine", "twinax-data/engine/a.json"])

    @staticmethod
    def wal_db(path, name):
        """A database in WAL mode whose last row is still only in its log (a connection kept open: no checkpoint)."""
        import sqlite3
        c = sqlite3.connect(path)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA wal_autocheckpoint=0")
        c.execute("CREATE TABLE IF NOT EXISTS m (name TEXT)")
        c.execute("DELETE FROM m")
        c.execute("INSERT INTO m VALUES (?)", (name,))
        c.commit()
        return c

    def test_a_database_is_packed_with_its_log_and_restored_under_its_live_log(self):
        """Antigravity 6: a database was packed as a file (its log's rows missed or packed apart) and restored as a file
        while the service's threads had it open in WAL mode: the live log's rows came back over the backup's."""
        import sqlite3, tarfile
        src, out = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, src, True)
        self.addCleanup(shutil.rmtree, out, True)
        keep = self.wal_db(os.path.join(src, "members.db"), "m_backup")
        self.addCleanup(keep.close)
        self.assertTrue(os.path.getsize(os.path.join(src, "members.db-wal")))
        with tarfile.open(os.path.join(out, "t.tar"), "w") as t:
            backup.add_tree(t, src, "d")
        with tarfile.open(os.path.join(out, "t.tar")) as t:
            self.assertEqual(sorted(t.getnames()), ["d", "d/members.db"])         # no log packed apart
            t.extractall(os.path.join(out, "staged"), filter="data")
        live = os.path.join(out, "live")
        os.makedirs(live)
        busy = self.wal_db(os.path.join(live, "members.db"), "m_live")             # a thread of the service holds it
        self.addCleanup(busy.close)
        backup._put(os.path.join(out, "staged", "d"), live)
        with contextlib.closing(sqlite3.connect(os.path.join(live, "members.db"))) as c:
            self.assertEqual(c.execute("SELECT name FROM m").fetchall(), [("m_backup",)])
        self.assertEqual(busy.execute("SELECT name FROM m").fetchall(), [("m_backup",)])   # the open one sees it too

    def test_a_database_sqlite_cannot_read_in_is_kept_never_swapped_under_its_open_log(self):
        """Recheck low note (agy 6): the fallback swapped the file and removed the live -wal/-shm while the service held
        the database open: SQLite says that can corrupt it. The live one now stays, and the restore says so."""
        import sqlite3
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        staged, live = os.path.join(out, "staged"), os.path.join(out, "live")
        os.makedirs(staged); os.makedirs(live)
        self.wal_db(os.path.join(staged, "members.db"), "m_backup").close()
        busy = self.wal_db(os.path.join(live, "members.db"), "m_live")
        self.addCleanup(busy.close)
        del backup.DB_KEPT[:]
        with patch.object(backup, "_sqlite_copy", lambda a, b: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked"))):
            backup._put(staged, live)
        self.assertEqual(busy.execute("SELECT name FROM m").fetchall(), [("m_live",)])
        self.assertTrue(os.path.exists(os.path.join(live, "members.db-wal")))
        self.assertEqual(backup.DB_KEPT, ["members.db"])

    def test_a_folder_the_backup_lacks_goes_but_what_a_restore_never_touches_inside_it_stays(self):
        """Recheck F5, low: a backup made before the lab browser was first used has no engine/browser; the restore removed
        the live one whole, its image (never packed, never replaced) included, under a running browser."""
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        staged, live = os.path.join(out, "staged"), os.path.join(out, "live")
        for f in (staged + "/engine/x.json", live + "/engine/browser/image/chromium/layer", live + "/engine/browser/run.json"):
            os.makedirs(os.path.dirname(f), exist_ok=True)
            open(f, "w").close()
        backup._put(staged, live, keep={live + "/engine/browser/image"})
        self.assertTrue(os.path.isfile(live + "/engine/browser/image/chromium/layer"))
        self.assertFalse(os.path.exists(live + "/engine/browser/run.json"))
        self.assertTrue(os.path.isfile(live + "/engine/x.json"))

    def test_images_are_twinax_folder_and_eves_while_it_is_there(self):
        """DEC-A item 3: a backup with images packs twinax's image folder (images/) and EVE's (addons/) while it exists."""
        d, t = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.addCleanup(shutil.rmtree, t, True)
        new, old = os.path.join(t, "twinax"), os.path.join(t, "addons")
        os.makedirs(new)
        for eve, want in ((False, [("images", new)]), (True, [("images", new), ("addons", old)])):
            if eve:
                os.makedirs(old)
            packed = []
            with patch.object(backup, "DIR", d), patch.object(backup.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout="")), \
                    patch.object(backup.core, "LABS", tempfile.mkdtemp(dir=t), create=True), patch.object(backup.core, "DATA", tempfile.mkdtemp(dir=t), create=True), \
                    patch.object(backup, "add_tree", lambda tf, src, arc, skip=None: packed.append((arc, src))), \
                    patch.object(backup.imagepaths, "IMAGES_ROOT", new), patch.object(backup.imagepaths, "LEGACY", old):
                backup.create(True)
            self.assertEqual(packed[2:], want)

    def test_a_backup_that_fails_leaves_no_partial_file(self):
        d = tempfile.mkdtemp()
        with patch.object(backup, "DIR", d), patch.object(backup.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout="")), \
             patch.object(backup.core, "LABS", tempfile.mkdtemp(), create=True), patch.object(backup.core, "DATA", tempfile.mkdtemp(), create=True), \
             patch.object(backup, "add_tree", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                backup.create(False, "before-restore")
        self.assertEqual(os.listdir(d), [])


class Staged(unittest.TestCase):
    """Audit M-10 (12-04): a restore changed the database, then the lab tree, then the data, with no way back from a step
    that failed half-way. Now staged beside the tree, checked, then the database (put back on failure), then two renames."""
    def setUp(self):
        import tarfile
        self.t = tempfile.mkdtemp()
        self.labs = os.path.join(self.t, "labs")
        os.makedirs(self.labs + "/A")
        open(self.labs + "/A/live.unl", "w").write("live")
        self.dir = os.path.join(self.t, "backups")
        os.makedirs(self.dir)
        def tar(name, files):
            with tarfile.open(os.path.join(self.dir, name), "w:gz") as tf:
                for arc, text in files.items():
                    p = os.path.join(self.t, "src-" + arc.replace("/", "_"))
                    open(p, "w").write(text)
                    tf.add(p, arc)
        tar("good.tar.gz", {"eve_ng_db.sql": OLD_DUMP, "labs/B/restored.unl": "restored"})
        tar("safety.tar.gz", {"eve_ng_db.sql": OLD_DUMP, "labs/A/live.unl": "live"})
        open(os.path.join(self.dir, "torn.tar.gz"), "wb").write(open(os.path.join(self.dir, "good.tar.gz"), "rb").read()[:60])
        self.mysql, self.mysql_ok, self.restart_rc = [], [True], 0
        def run(cmd, **k):
            if cmd[0] == "mysql":
                self.mysql.append(k.get("input"))
                return types.SimpleNamespace(returncode=0 if self.mysql_ok.pop(0) else 1, stdout="", stderr="")
            if cmd[0] == "systemd-run":
                return types.SimpleNamespace(returncode=self.restart_rc, stdout="", stderr="no bus")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        self.p = [patch.object(backup.core, "LABS", self.labs), patch.object(backup, "DIR", self.dir),
                  patch.object(backup, "LAST", os.path.join(self.dir, ".last")), patch.object(backup.subprocess, "run", run),
                  patch.object(backup, "create", lambda images=False, reason="": "safety.tar.gz"),
                  patch.object(backup, "DB", [], create=True),
                  patch.dict(sys.modules, {"engine": types.SimpleNamespace(flush_all=lambda: True, forget_all=lambda: None)})]
        backup.core.running_rows = lambda strict=False: []
        backup.core._old_db = lambda: True
        backup.core.DATA = os.path.join(self.t, "data")
        self.stores = []
        self.p.append(patch.dict(sys.modules, fake_stores(self.stores)))
        for x in self.p:
            x.start()

    def tearDown(self):
        fake = sys.modules["engine"]
        for x in reversed(self.p):               # two patch.dict on sys.modules: stopped in start order, the second put
            x.stop()                             # its snapshot (with the fake engine) back for every later test (12-09)
        shutil.rmtree(self.t, ignore_errors=True)
        self.assertIsNot(sys.modules.get("engine"), fake)

    def tree(self, d=None):
        d = d or self.labs
        return sorted(os.path.relpath(os.path.join(r, f), d) for r, _, fs in os.walk(d) for f in fs)

    def cut(self, where):
        """A restore the process dies in: nothing of its own clean-up runs after `where`."""
        class Cut(BaseException):
            pass

        def die(*a, **k):
            raise Cut()
        keep = [patch.object(backup, "_journal_drop", lambda labs: None), patch.object(backup.shutil, "rmtree", lambda *a, **k: None)]
        with where(die):
            for x in keep:
                x.start()
            try:
                with self.assertRaises(Cut):
                    backup.restore("good.tar.gz")
            finally:
                for x in keep:
                    x.stop()

    def _tar(self, name, files):
        import tarfile
        with tarfile.open(os.path.join(self.dir, name), "w:gz") as tf:
            for arc, text in files.items():
                p = os.path.join(self.t, "src2-" + arc.replace("/", "_"))
                open(p, "w").write(text)
                tf.add(p, arc)

    def test_a_backup_whose_accounts_cannot_be_read_changes_nothing(self):
        """Final review 12-09, C3: a torn accounts.json passed on being there; the store then came back from its previous
        copy (the live accounts) under the backup's labs, and the restore said "restored"."""
        self._tar("torn-acc.tar.gz", {"twinax-data/accounts.json": '{"users": {"ann": ', "labs/B/restored.unl": "restored"})
        with self.assertRaises(backup.Fail) as e:
            backup.restore("torn-acc.tar.gz")
        self.assertIn("accounts cannot be read", str(e.exception.msg if hasattr(e.exception, "msg") else e.exception))
        self.assertEqual(self.tree(), ["A/live.unl"])

    def test_a_backup_with_one_account_of_another_shape_changes_nothing(self):
        """Final audit B-009: it passed, replaced the working accounts, and every sign-in failed from then on."""
        for i, bad in enumerate(('{"users": {"admin": null}}', '{"users": {"admin": {}}, "tokens": {"x": 1}}')):
            self._tar(f"odd-acc{i}.tar.gz", {"twinax-data/accounts.json": bad, "labs/B/restored.unl": "restored"})
            with self.assertRaises(backup.Fail) as e:
                backup.restore(f"odd-acc{i}.tar.gz")
            self.assertIn("accounts cannot be read", str(e.exception.msg if hasattr(e.exception, "msg") else e.exception))
            self.assertEqual(self.tree(), ["A/live.unl"])

    def test_a_dump_cut_inside_the_users_table_changes_nothing(self):
        """C5: only the rows before the cut came back, the rest gone in silence."""
        cut = OLD_DUMP[:OLD_DUMP.index("('bo'") + 12]
        self._tar("cut.tar.gz", {"eve_ng_db.sql": cut, "labs/B/restored.unl": "restored"})
        with self.assertRaises(backup.Fail):
            backup.restore("cut.tar.gz")
        self.assertEqual(self.tree(), ["A/live.unl"])
        with self.assertRaises(ValueError):
            backup.old_rows(os.path.join(self.t, "src2-eve_ng_db.sql"))

    def test_a_resumed_restore_still_gives_its_added_accounts_their_role(self):
        """Final review 12-09, C2: cut after the account store was written, the resumed restore found the added accounts
        "kept": no role, no token, no shared pod, and "restored". The journal now names them before the store is written."""
        tmp = os.path.join(self.t, "staged-c2")
        os.makedirs(tmp)
        open(tmp + "/eve_ng_db.sql", "w").write(OLD_DUMP)
        j = {"has_sql": True, "has_accounts": False, "tokens": None}
        log = []
        with patch.dict(sys.modules, fake_stores(log)):
            backup._data_phase(tmp, j)                                   # the first run writes who it adds
        self.assertEqual(j["adding"], ["ann", "bo"])
        self.assertEqual(json.load(open(backup._journal(self.labs)))["adding"], ["ann", "bo"])
        log.clear()
        with patch.dict(sys.modules, fake_stores(log, added=[])):        # resumed: the store has them, "kept"
            said = backup._data_phase(tmp, j)
        self.assertIn(("policy", ["ann", "bo"]), log)
        self.assertNotIn("were kept as they are", said)
        self.assertIn("a backup made on the old platform holds no device disks", said)      # read on the Backups page: no other product's name
        self.assertNotIn("EVE", said)

    def test_a_restores_note_names_the_accounts_that_were_here(self):
        """Read by a restore finished at the next start, when the backup's accounts may be in the store already
        (test_rights_carried: which entries it then keeps)."""
        self._tar("older.tar.gz", {"eve_ng_db.sql": OLD_DUMP, "labs/B/restored.unl": "restored"})
        notes, real = [], backup._journal_write
        with patch.dict(sys.modules, fake_stores([], present=("Sam ",))), \
                patch.object(backup, "_journal_write", lambda labs, j: (notes.append(dict(j)), real(labs, j))[1]):
            backup.restore("older.tar.gz")
        self.assertEqual(notes[0].get("live_accounts"), ["sam"])

    def test_an_account_here_under_another_case_is_kept_never_added(self):
        """Recheck F1 (12-09): the store finds `Bo` as `bo` (exact, else without case), but "adding" compared exactly:
        `Bo` was said added (the kept warning lost) and given an admin entry under a name no account has."""
        tmp = os.path.join(self.t, "staged-f1")
        os.makedirs(tmp)
        open(tmp + "/eve_ng_db.sql", "w").write(OLD_DUMP)
        j = {"has_sql": True, "has_accounts": False, "tokens": None}
        with patch.dict(sys.modules, fake_stores([], present=("BO ",))):
            backup._data_phase(tmp, j)
        self.assertEqual(j["adding"], ["ann"])

    def test_a_restore_cut_after_the_labs_is_finished_at_the_next_start(self):
        """Audit 12-08, M102: cut between the lab tree and the accounts, the backup's labs stayed with the accounts from
        before, and nothing remembered it."""
        self.cut(lambda die: patch.object(backup, "_data_phase", die))
        self.assertEqual(self.tree(), ["B/restored.unl"])               # the backup's labs are in place
        self.assertNotIn("forget", self.stores)                         # and nothing of its accounts yet
        self.assertEqual(os.stat(self.labs + ".restore-journal").st_mode & 0o777, 0o600)
        import labswap
        labswap.put_back(self.labs, say=lambda t: None)                 # the service's start, in its order
        said = backup.resume()
        self.assertIn("finished at this start", said)
        self.assertIn("forget", self.stores)                            # the accounts step ran
        self.assertEqual(self.tree(), ["B/restored.unl"])
        self.assertFalse(os.path.exists(self.labs + ".restore-journal"))
        self.assertEqual([f for f in os.listdir(self.t) if f.startswith(".twinax-restore-")], [])
        # what the backups page shows: the file is read at import, before resume wrote it (Antigravity 5)
        self.assertEqual((backup.state["ok"], backup.state["message"][:18]), (True, "restore: restored "))
        self.assertIsNone(backup.resume())                              # once

    def test_a_restore_cut_before_the_labs_changes_nothing(self):
        real = backup.durable._rename       # not os.rename: that is durable.replace, which calls the stand-in again, for ever

        def second(die):
            return patch.object(backup.durable, "_rename", lambda a, b, **k: die() if a.endswith("/labs") and ".twinax-restore-" in a else real(a, b))
        self.cut(second)
        self.assertFalse(os.path.exists(self.labs))                     # moved aside, the backup's not yet in place
        import labswap
        labswap.put_back(self.labs, say=lambda t: None)
        self.assertIn("everything is as it was", backup.resume())
        self.assertIs(backup.state["ok"], False)                        # nothing was restored: never a success (recheck 6)
        self.assertEqual(self.tree(), ["A/live.unl"])
        self.assertEqual(self.stores, [])
        self.assertFalse(os.path.exists(self.labs + ".restore-journal"))

    def test_an_older_backup_whose_accounts_cannot_be_read_touches_nothing(self):
        """Audit 12-08, M57: the dump's presence was enough; the labs were swapped in and whatever accounts could be read
        of a damaged dump (possibly none) were taken."""
        import tarfile
        with tarfile.open(os.path.join(self.dir, "damaged.tar.gz"), "w:gz") as tf:
            for arc, text in (("eve_ng_db.sql", "-- a dump cut short"), ("labs/B/restored.unl", "restored")):
                p = os.path.join(self.t, "dmg-" + arc.replace("/", "_"))
                open(p, "w").write(text)
                tf.add(p, arc)
        with self.assertRaises(Exception) as c:
            backup.restore("damaged.tar.gz")
        self.assertIn("accounts cannot be read", str(c.exception))
        self.assertEqual(self.tree(), ["A/live.unl"])
        self.assertEqual(self.stores, [])
        self.assertFalse(os.path.exists(self.labs + ".restore-journal"))

    def test_accounts_a_restore_kept_as_they_are_are_named(self):
        """Audit 12-08, M58: an account that is here already keeps its password, expiry and folder; that was not said."""
        acc = sys.modules["accounts"]
        acc.import_users = lambda rows: {"added": [], "kept": ["bob", "alice"], "replaced": []}
        said = backup.restore("good.tar.gz")
        self.assertIn("2 accounts of the backup are here already and were kept as they are now", said)
        self.assertIn("alice, bob", said)

    def test_accounts_whose_name_twinax_does_not_take_are_named_by_the_restore(self):
        """Audit 12-13, B2-07: decided, they are not carried (they could be neither managed nor deleted here); the restore
        names each one and says what to do."""
        sys.modules["accounts"].import_users = lambda rows: {"added": ["ann"], "kept": [], "replaced": [], "refused": ["josé", "bob smith"]}
        said = backup.restore("good.tar.gz")
        self.assertIn("2 accounts of the backup have a name twinax does not take", said)
        self.assertIn("were not brought over: bob smith, josé: rename them", said)
        self.assertNotIn("josé", str([x for x in self.stores if x[0] == "policy"]))       # and get no rights entry

    def test_a_restore_that_ends_by_itself_leaves_no_note(self):
        backup.restore("good.tar.gz")
        self.assertFalse(os.path.exists(self.labs + ".restore-journal"))
        with self.assertRaises(Exception):
            backup.restore("torn.tar.gz")
        self.assertFalse(os.path.exists(self.labs + ".restore-journal"))
        self.assertIsNone(backup.resume())
        with open(os.path.join(backup.core.DATA, backup.RESTORED)) as f:      # what the move-in asks (E3-N7): the one that ended
            self.assertEqual(json.load(f), ["good.tar.gz"])

    def test_what_was_restored_is_noted_over_a_damaged_list_and_by_what_the_backup_says_of_itself(self):
        """12-15 read, rows 18 and 19: a damaged list was never repaired (no restore was ever noted again), and a backup
        unpacked by hand under another name was asked for after it had been restored."""
        p, tmp = os.path.join(backup.core.DATA, backup.RESTORED), os.path.join(self.t, "unpacked")
        os.makedirs(tmp + "/twinax-data")
        for text, left in ((None, []), ("{broken", []), ("5", []), ('{"a": 1}', []), ('[1, "x"]', ["x"])):
            if text is not None:
                with open(os.path.join(tmp, "twinax-data", backup.RESTORED), "w") as f:
                    f.write(text)
            backup._mark_restored("good.tar.gz", tmp)
            with open(p) as f:
                self.assertEqual(json.load(f), sorted(["good.tar.gz", *left]), text)
        with open(os.path.join(tmp, "backup.json"), "w") as f:
            f.write('{"created": 1}')
        backup._mark_restored("good.tar.gz", tmp)
        with open(p) as f:
            self.assertIn("sha256:" + hashlib.sha256(b'{"created": 1}').hexdigest(), json.load(f))

    def test_the_mark_of_a_restore_goes_with_its_undo_and_comes_back_with_its_redo(self):
        """Readers 12-15, R6: undone by the before-restore backup, the old server's restore still counted as done, and the
        move-in no longer named that server's data, which was gone again."""
        def marks():
            try:
                with open(os.path.join(backup.core.DATA, backup.RESTORED)) as f:
                    return [n for n in json.load(f) if not n.startswith("sha256:")]
            except FileNotFoundError:
                return []
        made = []

        def create(images=False, reason=""):                                # as the real one: the data folder in it
            import tarfile
            made.append(f"before-{len(made)}.tar.gz")
            with tarfile.open(os.path.join(self.dir, made[-1]), "w:gz") as tf:
                tf.add(os.path.join(self.t, "src-eve_ng_db.sql"), "eve_ng_db.sql")
                tf.add(self.labs, "labs")
                tf.add(backup.core.DATA, "twinax-data")
            return made[-1]
        os.makedirs(backup.core.DATA, exist_ok=True)
        with patch.object(backup, "create", create):
            backup.restore("good.tar.gz")
            self.assertEqual(marks(), ["good.tar.gz"])
            backup.restore("before-0.tar.gz")
            self.assertNotIn("good.tar.gz", marks())                        # undone: that server's data is not here
            backup.restore("before-1.tar.gz")
            self.assertIn("good.tar.gz", marks())                           # and the undo undone: here again

    def test_a_torn_backup_touches_nothing(self):
        with self.assertRaises(Exception):
            backup.restore("torn.tar.gz")
        self.assertEqual(self.tree(), ["A/live.unl"])
        self.assertEqual(self.mysql, [])
        self.assertEqual([f for f in os.listdir(self.t) if f.startswith(".twinax-restore-")], [])

    def test_a_backups_dump_is_never_loaded_into_a_database(self):
        """Full review 12-06, D6: with the old database here, a restore loaded the dump and skipped import_users (the
        accounts never reached twinax's store, a stale dump re-added deleted ones). The dump goes through import_users only."""
        backup.restore("good.tar.gz")
        self.assertEqual(self.mysql, [])
        self.assertIn("forget", self.stores)
        self.assertEqual(self.tree(), ["B/restored.unl"])

    def test_a_restore_swaps_the_tree_and_keeps_the_old_one(self):
        said = backup.restore("good.tar.gz")
        self.assertEqual(self.tree(), ["B/restored.unl"])
        self.assertEqual(self.tree(self.labs + ".restore-old"), ["A/live.unl"])
        self.mysql_ok = [True]
        backup.restore("good.tar.gz")                                   # the second keeps the first's result as old
        self.assertEqual(self.tree(self.labs + ".restore-old"), ["B/restored.unl"])
        self.assertFalse(os.path.exists(self.labs + ".restore-old.gone"))
        self.assertNotIn("could not be restarted", said)

    def test_a_failed_restart_is_said(self):
        self.restart_rc = 1
        self.assertIn("could not be restarted", backup.restore("good.tar.gz"))

    def test_the_staging_folder_is_beside_the_tree(self):
        made = []
        real = tempfile.mkdtemp
        with patch.object(backup.tempfile, "mkdtemp", lambda **k: made.append(k.get("dir")) or real(**k)):
            backup.restore("good.tar.gz")
        self.assertEqual(made[0], self.t)

    def test_a_failed_second_rename_puts_the_tree_back(self):
        """Batch 2 review items 2 and 5: the swap undone."""
        backup.restore("good.tar.gz")                                   # a first restore: .restore-old exists
        real = backup.durable._rename       # not os.rename: that is durable.replace, which calls the stand-in again, for ever
        def rename(a, b, **k):
            if b == self.labs and a.endswith("/labs"):
                raise OSError(16, "Device or resource busy")
            return real(a, b)
        with patch.object(backup.durable, "_rename", rename), self.assertRaises(Exception) as e:
            backup.restore("good.tar.gz")
        self.assertIn("the labs are as they were", str(e.exception))
        self.assertEqual(self.mysql, [])
        self.assertEqual(self.tree(), ["B/restored.unl"])                  # the live tree as it was
        self.assertEqual(self.tree(self.labs + ".restore-old"), ["A/live.unl"])   # the previous old one kept
        self.assertFalse(os.path.exists(self.labs + ".restore-old.gone"))

    def test_nothing_is_synced_file_by_file_while_there_are_no_labs(self):
        """Re-audit 12-14, E1-N8: the restored tree was synced file by file between the swap's two renames, when there are
        no labs at all; E1-N6: a disk error on the folder after a rename that happened answered "the labs are as they were"."""
        import errno, stat
        for fault in (False, True):
            real, files = os.fsync, {True: 0, False: 0}

            def fsync(fd):
                there = os.path.lexists(self.labs)
                if not stat.S_ISDIR(os.fstat(fd).st_mode):
                    files[there] += 1
                elif fault and os.readlink(f"/proc/self/fd/{fd}") == self.t and not there:
                    raise OSError(errno.EIO, "Input/output error")
                return real(fd)
            with patch.object(backup.durable.os, "fsync", fsync):
                backup.restore("good.tar.gz")
            self.assertGreater(files[True], 0)                         # the restored labs: on the disk before the swap
            self.assertEqual(files[False], 0)
            self.assertEqual(self.tree(), ["B/restored.unl"])
            self.assertFalse(os.path.exists(self.labs + ".restore-swapping"))

    def test_restored_labs_that_cannot_be_written_change_nothing(self):
        with patch.object(backup.durable, "_sync_tree", side_effect=OSError(5, "Input/output error")), self.assertRaises(Exception) as e:
            backup.restore("good.tar.gz")
        self.assertIn("nothing was changed", str(getattr(e.exception, "msg", e.exception)))
        self.assertEqual(self.tree(), ["A/live.unl"])
        self.assertFalse(os.path.exists(self.labs + ".restore-journal"))

    def test_a_stale_gone_folder_and_staging_are_cleared_first(self):
        os.makedirs(self.labs + ".restore-old.gone/x")
        open(self.labs + ".restore-old.gone/x/f", "w").write("half removed")
        os.makedirs(os.path.join(self.t, ".twinax-restore-stale/labs"))
        backup.restore("good.tar.gz")
        self.assertFalse(os.path.exists(self.labs + ".restore-old.gone"))
        self.assertFalse(os.path.exists(os.path.join(self.t, ".twinax-restore-stale")))
        self.assertEqual(self.tree(), ["B/restored.unl"])

    def test_a_restore_cut_while_it_unpacks_leaves_no_folder_in_the_way_of_the_next(self):
        """Audit 15: the unpacked folder of a restore killed while it unpacks is as big as the backup; the next restore made
        its safety backup before removing it and was refused for room. It goes first, and at the service's start."""
        stale = os.path.join(self.t, ".twinax-restore-cut")
        os.makedirs(stale + "/images")
        seen = []
        with patch.object(backup, "create", lambda images=False, reason="": seen.append(os.path.exists(stale)) or "safety.tar.gz"):
            backup.restore("good.tar.gz")
        self.assertEqual(seen, [False])                              # gone before the safety backup asks for room
        os.makedirs(stale + "/images")                               # the service's start: nothing is changed, said once
        with self.assertLogs(level="WARNING") as said:
            self.assertIsNone(backup.resume())
        self.assertFalse(os.path.exists(stale))
        self.assertIn(".twinax-restore-cut", "\n".join(said.output))

    def test_the_folder_a_running_restore_is_using_is_never_taken_for_a_stale_one(self):
        stale, seen, real = os.path.join(self.t, ".twinax-restore-cut"), [], backup._data_phase
        def meanwhile(tmp, journal):                                 # another look for stale ones while this restore runs
            os.makedirs(stale)
            backup._drop_stale(self.labs)
            seen.append((os.path.isdir(tmp), os.path.isdir(stale)))
            return real(tmp, journal)
        with patch.object(backup, "_data_phase", meanwhile):
            backup.restore("good.tar.gz")
        self.assertEqual(seen, [(True, False)])
        self.assertEqual([f for f in os.listdir(self.t) if f.startswith(".twinax-restore-")], [])

    def test_a_server_with_no_lab_tree_yet_restores_into_an_empty_one(self):
        """Full review 12-06, D1: a server that never had EVE-NG has no lab tree; the restore failed on its rename."""
        shutil.rmtree(self.labs)
        backup.restore("good.tar.gz")
        self.assertEqual(self.tree(), ["B/restored.unl"])
        self.assertFalse(os.path.exists(self.labs + ".restore-old"))

    def test_a_link_out_of_the_archive_is_never_written(self):
        """Full review 12-06, D20: a member that is a link pointing out of the extraction folder is never made (review of
        the fixes, D5: left out and said, not a refused restore); a device file or a member named outside is refused."""
        import tarfile
        for name, kind, target in (("evil-sym.tar.gz", tarfile.SYMTYPE, "../../etc"), ("evil-abs.tar.gz", tarfile.SYMTYPE, "/etc/passwd"),
                                   ("evil-hard.tar.gz", tarfile.LNKTYPE, "../outside")):
            with tarfile.open(os.path.join(self.dir, name), "w:gz") as tf:
                m = tarfile.TarInfo("labs/x")
                m.type, m.linkname = kind, target
                tf.addfile(m)
            with tarfile.open(os.path.join(self.dir, name)) as tf:
                keep, left = backup._members_safe(tf)
            self.assertEqual((keep, left), ([], ["labs/x"]), name)
        for name, member, kind in (("evil-dev.tar.gz", "labs/x", tarfile.CHRTYPE), ("evil-up.tar.gz", "../x", tarfile.REGTYPE)):
            with tarfile.open(os.path.join(self.dir, name), "w:gz") as tf:
                m = tarfile.TarInfo(member)
                m.type = kind
                tf.addfile(m)
            with self.subTest(name=name), self.assertRaises(Exception) as e:
                backup.restore(name)
            self.assertIn("unsafe", str(e.exception))
            self.assertEqual(self.tree(), ["A/live.unl"])

    def test_a_cut_between_the_renames_is_put_right_at_the_next_restore(self):
        """Batch 2 round 2, item 4a: the tree only as .restore-old made every later restore fail."""
        os.rename(self.labs, self.labs + ".restore-old")
        with self.assertLogs(level="ERROR"):
            backup.restore("good.tar.gz")
        self.assertEqual(self.tree(), ["B/restored.unl"])
        self.assertEqual(self.tree(self.labs + ".restore-old"), ["A/live.unl"])

    def test_the_safety_backup_is_made_after_a_missing_tree_is_put_back(self):
        """Batch 2 round 3, item 4: made before, it held no labs and could not be restored."""
        os.rename(self.labs, self.labs + ".restore-old")
        seen = []
        with patch.object(backup, "create", lambda images=False, reason="": seen.append(os.path.isdir(self.labs)) or "safety.tar.gz"), \
                self.assertLogs(level="ERROR"):
            backup.restore("good.tar.gz")
        self.assertEqual(seen, [True])

    def test_images_come_back_into_twinax_folder_only(self):
        """DEC-A item 3: a backup's images (an older backup's addons/ too) are restored into twinax's own image folder, EVE's
        never written; twinax's own copy goes last, so it wins over an EVE copy of the same file."""
        import tarfile
        src = os.path.join(self.t, "bk")
        for rel, text in (("eve_ng_db.sql", OLD_DUMP), ("labs/B/restored.unl", "restored"),
                          ("addons/qemu/vios-1/hda.qcow2", "eve copy"), ("addons/iol/bin/i86.bin", "iol"),
                          ("images/qemu/vios-1/hda.qcow2", "twinax copy")):
            os.makedirs(os.path.dirname(os.path.join(src, rel)), exist_ok=True)
            open(os.path.join(src, rel), "w").write(text)
        with tarfile.open(os.path.join(self.dir, "img.tar.gz"), "w:gz") as tf:
            for rel in os.listdir(src):
                tf.add(os.path.join(src, rel), rel)
        new, ran, fake = os.path.join(self.t, "twinax-images"), [], backup.subprocess.run

        def run(cmd, **k):
            # `cp -a SRC/. DST/` done here with shutil: calling subprocess.run from inside a stand-in for subprocess.run
            # calls the stand-in again, without end (12-05: it took the whole RAM of the workstation)
            ran.append(cmd)
            if cmd[0] == "cp":
                shutil.copytree(cmd[-2].rstrip("/.") or cmd[-2], cmd[-1], dirs_exist_ok=True)
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            return fake(cmd, **k)
        with patch.object(backup, "_cluster_pki", lambda a, b: ""), patch.object(backup.subprocess, "run", run), \
                patch.object(backup.imagepaths, "IMAGES_ROOT", new):
            said = backup.restore("img.tar.gz")
        self.assertIn("holds no device disks", said)                  # an EVE backup says what it lacks (audit 12-08, M2)
        self.assertEqual(open(os.path.join(new, "qemu/vios-1/hda.qcow2")).read(), "twinax copy")
        self.assertEqual(open(os.path.join(new, "iol/bin/i86.bin")).read(), "iol")
        self.assertFalse([c for c in ran if c[0] == "cp"])            # merged file by file, nothing replaced (review D21)
        self.assertFalse([c for c in ran if any("/opt/unetlab" in str(a) for a in c)])

    def test_a_restore_never_brings_back_run_state(self):
        """Audit M-27 (12-04, D-4): a week-old backup started every device that ran a week ago, and replaced newer synced
        disk copies. Settings come back; what runs, is wanted or was synced stays as it is now."""
        import tarfile
        data = backup.core.DATA
        for rel, text in (("engine/boot.json", "live boot"), ("engine/wanted/lab-y.json", "live wish"),
                          ("cluster/sync/L/1/hda.qcow2", "live copy"), ("settings.json", "live settings")):
            os.makedirs(os.path.dirname(os.path.join(data, rel)), exist_ok=True)
            open(os.path.join(data, rel), "w").write(text)
        src = os.path.join(self.t, "bk")
        for rel, text in (("eve_ng_db.sql", OLD_DUMP), ("labs/B/restored.unl", "restored"),
                          ("twinax-data/engine/boot.json", "old boot"), ("twinax-data/engine/wanted/lab-x.json", "old wish"),
                          ("twinax-data/cluster/desired.json", "{}"), ("twinax-data/cluster/labs-seen.json", "{}"),
                          ("twinax-data/settings.json", "old settings")):
            os.makedirs(os.path.dirname(os.path.join(src, rel)), exist_ok=True)
            open(os.path.join(src, rel), "w").write(text)
        with tarfile.open(os.path.join(self.dir, "withdata.tar.gz"), "w:gz") as tf:
            for rel in os.listdir(src):
                tf.add(os.path.join(src, rel), rel)
        with patch.object(backup, "_cluster_pki", lambda a, b: ""):
            backup.restore("withdata.tar.gz")
        rd = lambda rel: open(os.path.join(data, rel)).read()
        self.assertEqual(rd("engine/boot.json"), "live boot")
        self.assertEqual(sorted(os.listdir(os.path.join(data, "engine/wanted"))), ["lab-y.json"])
        self.assertEqual(rd("cluster/sync/L/1/hda.qcow2"), "live copy")
        self.assertFalse(os.path.exists(os.path.join(data, "cluster/desired.json")))
        # a wipe owed when the backup was made and done since came back with it: the next start deleted the device's disk
        self.assertFalse(os.path.exists(os.path.join(data, "cluster/labs-seen.json")))
        self.assertEqual(rd("settings.json"), "old settings")


class Daily(unittest.TestCase):
    """Audit M-24 (12-04): the day was marked done before its backup ran, so a failed backup waited until tomorrow."""
    def test_a_failed_daily_backup_is_tried_again_and_the_day_marked_only_when_written(self):
        import json as _j
        t = tempfile.mkdtemp()
        sched = os.path.join(t, "s.json")
        _j.dump({"daily_at": "00:00", "last": 0, "keep": 7}, open(sched, "w"))
        calls, ok = [], [False]
        def create(images=False, reason=""):
            calls.append(reason)
            if not ok[0]:
                raise OSError("No space left on device")
            return "eve-backup-x.tar.gz"
        runs = []
        def run_job(fn, label):
            try:
                fn()
            except Exception:
                pass
            runs.append(label)
        with patch.object(backup, "SCHED", sched), patch.object(backup, "create", create), patch.object(backup, "run_job", run_job), \
                patch.object(backup, "listing", lambda: []), patch.object(backup, "schedule", lambda: _j.load(open(sched))):
            backup._retry.update(at=0, wait=0, tries=0, due=0)
            backup.tick()
            self.assertEqual(_j.load(open(sched))["last"], 0)              # not marked: it failed
            self.assertGreater(backup._retry["at"], 0)
            backup._retry["at"] = 0                                         # the retry time has come
            ok[0] = True
            backup.tick()
            self.assertGreater(_j.load(open(sched))["last"], 0)
        self.assertEqual(calls, ["daily", "daily"])

    def run_days(self, sched, create, edit=None):
        import json as _j
        def run_job(fn, label):
            try:
                fn()
            except Exception:
                pass
        with patch.object(backup, "SCHED", sched), patch.object(backup, "create", create), patch.object(backup, "run_job", run_job), \
                patch.object(backup, "listing", lambda: []), patch.object(backup, "schedule", lambda: _j.load(open(sched))):
            backup._retry.update(at=0, wait=0, tries=0, due=0)
            for _ in range(20):
                backup._retry["at"] = 0
                backup.tick()

    def test_a_backup_that_keeps_failing_is_tried_a_few_times_a_day_only(self):
        """Review: each try may fill the backup disk before it gives up; a full disk was retried every hour without end."""
        import json as _j
        sched = os.path.join(tempfile.mkdtemp(), "s.json")
        _j.dump({"daily_at": "00:00", "last": 0, "keep": 7}, open(sched, "w"))
        calls = []
        self.run_days(sched, lambda images=False, reason="": calls.append(1) or (_ for _ in ()).throw(OSError("full")))
        self.assertEqual(len(calls), backup.TRIES_A_DAY)

    def test_a_schedule_changed_during_the_backup_is_kept(self):
        import json as _j
        sched = os.path.join(tempfile.mkdtemp(), "s.json")
        _j.dump({"daily_at": "00:00", "last": 0, "keep": 7}, open(sched, "w"))
        def create(images=False, reason=""):
            _j.dump({"daily_at": "00:00", "last": 0, "keep": 3, "images": True}, open(sched, "w"))   # the admin saved a new one
            return "x"
        self.run_days(sched, create)
        got = _j.load(open(sched))
        self.assertEqual((got["keep"], got["images"]), (3, True))
        self.assertGreater(got["last"], 0)


class Secrets(unittest.TestCase):
    """Audit CB-11, CB-31 (12-04): every backup held the accounts' live sign-ins (cookie, session, ip) and was readable by
    any local account (0644 in a 0755 folder) with the cluster's keys inside."""
    def test_the_dump_asks_for_column_names_and_backups_are_root_only(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "..", "backup.py")).read()
        self.assertNotIn("mysqldump", src)                 # the old database is never dumped (D6)
        self.assertIn("os.chmod(part, 0o600)", src)
        self.assertIn("os.chmod(DIR, 0o700)", src)


class DatabaseAccount(unittest.TestCase):
    def test_the_database_password_and_queries_are_never_on_a_command_line(self):
        """Audit CB-38: `mysql -peve-ng ... -e <query>` showed the password and every query (session cookies in them) to any
        local account in `ps`. The account is in a 0600 file (core.db_cnf) and the query goes on stdin."""
        root = os.path.join(os.path.dirname(__file__), "..", "..")
        bad = []
        for d in (root, os.path.join(root, "agent")):
            for f in sorted(os.listdir(d)):
                if f.endswith((".py", ".sh")):
                    with open(os.path.join(d, f), encoding="utf-8") as fh:
                        bad += [f"{f}:{i}" for i, l in enumerate(fh, 1) if "-peve-ng" in l]
        self.assertEqual(bad, [])
        with open(os.path.join(root, "core.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('["mysql", db_cnf(), "-N", "-B", "eve_ng_db"], input=query', src)
        self.assertIn("0o600", src[src.index("def db_cnf"):src.index("def sql(")])


REC = {"config": "sha256:" + "c" * 64, "layers": [{"digest": "sha256:" + "d" * 64, "size": 1}]}   # a whole image record
OLD_DUMP = """CREATE TABLE `users` (
  `username` varchar(255) NOT NULL,
  `password` varchar(255) DEFAULT NULL
);
INSERT INTO `users` (`username`, `password`, `email`, `name`, `expiration`, `folder`, `html5`, `cookie`, `session`, `ip`) VALUES ('ann','%s','ann@lab','Ann',-1,'/',1,NULL,NULL,NULL),('bo','%s','','Bo',-1,'/',1,NULL,NULL,NULL);
CREATE TABLE `pods` (
  `id` int(11) NOT NULL
);
INSERT INTO `pods` (`id`, `username`, `expiration`, `lab_id`) VALUES (3,'ann',-1,NULL);
""" % ("a" * 64, "b" * 64)


class WithoutTheOldDatabase(unittest.TestCase):
    """Integration review 12-06, item 3: a server without EVE-NG's database had no backup at all (mysqldump unguarded),
    and a restore loaded users into a database twinax no longer reads. Now twinax's accounts travel in its data folder;
    an older backup's accounts are added from its dump; live sign-ins never leave in a backup nor come back from one."""
    def setUp(self):
        import tarfile
        self.tarfile = tarfile
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self.labs, self.data, self.dir = (os.path.join(self.t, n) for n in ("labs", "data", "backups"))
        for d in (self.labs + "/A", self.data, self.dir):
            os.makedirs(d)
        self.write(self.labs + "/A/live.unl", "live")
        self.write(self.data + "/accounts.json", '{"live": 1}')
        self.write(self.data + "/sessions.json", '{"live-session": 1}')
        self.ran = []
        def run(cmd, **k):
            self.ran.append(cmd[0])
            if cmd[0] in ("mysql", "mysqldump"):
                raise FileNotFoundError(2, "No such file or directory", cmd[0])
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        for x in (patch.object(backup.core, "LABS", self.labs), patch.object(backup.core, "DATA", self.data),
                  patch.object(backup.core, "_old_db", lambda: False), patch.object(backup.core, "running_rows", lambda strict=False: [], create=True),
                  patch.object(backup, "DIR", self.dir), patch.object(backup, "LAST", os.path.join(self.dir, ".last")),
                  patch.object(backup.subprocess, "run", run),
                  patch.dict(sys.modules, {"engine": types.SimpleNamespace(flush_all=lambda: True, forget_all=lambda: None)})):
            x.start()
            self.addCleanup(x.stop)

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def read(self, path):
        with open(path) as f:
            return f.read()

    def tar(self, name, files):
        with self.tarfile.open(os.path.join(self.dir, name), "w:gz") as tf:
            for arc, text in files.items():
                p = os.path.join(self.t, "src-" + arc.replace("/", "_"))
                self.write(p, text)
                tf.add(p, arc)

    def test_the_devices_disk_copies_are_never_packed(self):
        """Second pass 12-08, P-21: every backup carried the server's copies of the devices' disks, which no restore uses."""
        self.write(self.data + "/cluster/sync/LAB/2/hda.qcow2/overlay.qcow2", "x" * 1000)
        name = backup.create(False)
        with self.tarfile.open(os.path.join(self.dir, name)) as tf:
            names = tf.getnames()
        self.assertFalse([n for n in names if "cluster/sync" in n], names)
        self.assertIn(os.path.join(self.data, "cluster", "sync"), backup.never_packed())

    def test_a_damaged_database_is_packed_as_it_is_never_the_end_of_the_backup(self):
        """Audit 12-13, BD3-02: a file with SQLite's header and garbage after it ended every backup in an error."""
        self.write(self.data + "/cluster/broken.db", "SQLite format 3\x00" + "garbage" * 200)
        self.write(self.data + "/cluster/broken.db-wal", "log")
        name = backup.create(False)
        with self.tarfile.open(os.path.join(self.dir, name)) as tf:
            names = tf.getnames()
        self.assertIn("twinax-data/cluster/broken.db", names)
        self.assertIn("twinax-data/cluster/broken.db-wal", names)
        self.assertTrue(os.path.exists(self.data + "/cluster/broken.db-wal"))    # a read-write open would have deleted it

    def test_the_container_image_exports_are_never_packed(self):
        """12-09, live on a test master: 4 of a backup's 6 GB were image exports (engine/ctr, the lab browser's unpacked
        image), remade from the image store at the next start; the backup outlasted its check."""
        self.write(self.data + "/engine/ctr/alpine_3.20-x/rootfs.tar", "x" * 1000)
        self.write(self.data + "/engine/browser/image/chromium-x/layer", "x" * 1000)
        self.write(self.data + "/engine/boot.json", "{}")
        self.write(self.data + "/movein/db-server/oci/blobs/x", "x" * 1000)    # the move-in's database server (12-11)
        self.write(self.data + "/movein/twinax-movein-db/data/ibdata1", "hashes")  # a cut run's copy (review 12-11 item 4)
        self.write(self.data + "/movein/kept/a.qcow2", "k")
        for lock in ("policy.json.lock", "accounts.json.lock", "sessions.json.lock", "movein/.lock",   # rounds 9, 10
                     "engine/clouds.json.lock"):                                                       # item 2
            self.write(self.data + "/" + lock, "")
        self.write(self.labs + "/A/Cargo.lock", "a user's own file")         # a lab's *.lock still travels
        name = backup.create(False)
        with self.tarfile.open(os.path.join(self.dir, name)) as tf:
            names = tf.getnames()
        self.assertFalse([n for n in names if "engine/ctr" in n or "engine/browser/image" in n or "db-server" in n
                          or "twinax-movein-db" in n or (n.startswith("twinax-data/") and n.endswith(".lock"))], names)
        self.assertIn("labs/A/Cargo.lock", names)
        self.assertIn("twinax-data/engine/boot.json", names)       # the rest of engine/ still travels
        self.assertIn("twinax-data/movein/kept/a.qcow2", names)    # and what the move-in kept aside

    def test_what_the_move_set_aside_is_sized_on_the_page_and_can_be_deleted_there(self):
        """Duet's round 3, E3-08: whole disks of the old server went into every backup; the page gave no size and no way
        to remove them."""
        seen = patch.object(backup, "_aside_seen", {"at": 0, "bytes": 0}, create=True)
        seen.start()
        self.addCleanup(seen.stop)
        c, size = types.SimpleNamespace(user={}, body={}), 3 << 20
        self.write(self.data + "/movein/copied.json", "{}")
        self.write(self.data + "/movein/kept/a/b.qcow2", "k" * size)
        self.write(self.data + "/movein/other-pods/pod0/nvram", "n" * size)
        self.write(self.t + "/outside", "mine")
        os.symlink(self.t + "/outside", self.data + "/movein/kept/link")
        self.assertGreaterEqual(backup.b_list(c).get("aside_bytes", 0), 2 * size, "the page gives no size")
        delete = backup.EXTRA_ROUTES[("POST", "/admin/backups/delete-aside")]
        with open(self.data + "/movein/.lock", "a") as lk:                        # a copy is running: it writes there
            fcntl.flock(lk, fcntl.LOCK_EX)
            with self.assertRaises(backup.Fail) as e:
                backup._drop_aside()
        self.assertEqual(e.exception.args[0], 409)
        self.assertTrue(os.path.exists(self.data + "/movein/kept/a/b.qcow2"))
        real = shutil.rmtree
        def cut(p, *a, **k):                                                      # it fails at the second folder
            if p.endswith("other-pods"):
                raise OSError(5, "Input/output error")
            real(p, *a, **k)
        with patch.object(backup.shutil, "rmtree", cut), self.assertRaises(OSError):
            backup._drop_aside()
        self.assertGreaterEqual(backup.b_list(c)["aside_bytes"], size)            # what is left is still shown, and goes next
        with patch.object(backup.threading, "Thread", lambda target, daemon: types.SimpleNamespace(start=target)):
            delete(c)
        self.assertEqual((backup.state["ok"], backup.state["job"]), (True, None))
        self.assertRegex(backup.state["message"], r"[1-9][0-9.]* MB removed")
        self.assertEqual(sorted(os.listdir(self.data + "/movein")), [".lock", "copied.json"])
        self.assertEqual((backup.b_list(c)["aside_bytes"], self.read(self.t + "/outside")), (0, "mine"))
        self.assertEqual(backup._drop_aside(), "0.0 MB removed")                  # asked again: nothing left, no error

    def test_two_backups_in_one_second_are_two_files(self):
        """Audit 12-08, M101: both got the same name and the second replaced the first."""
        with patch.object(backup.time, "strftime", lambda fmt, *a: "20261208-120000"):
            one, two, three = backup.create(False), backup.create(False), backup.create(False, "before-restore")
        self.assertEqual(len({one, two, three}), 3)
        self.assertTrue(two.endswith("-2.tar.gz"), two)
        for n in (one, two, three):
            self.assertTrue(os.path.isfile(os.path.join(self.dir, n)), n)

    def test_a_backup_named_with_a_number_is_listed_and_can_be_restored(self):
        """Audit 12-13, BD3-08: the name check took letters only after the time, so create's own "-2" (and a copy of a
        backup renamed so) was never listed and refused at restore."""
        with patch.object(backup.time, "strftime", lambda fmt, *a: "20261208-120000"):
            one, two = backup.create(False), backup.create(False)
        self.assertEqual(sorted(b["name"] for b in backup.listing()), sorted([one, two]))
        self.assertEqual(backup.check_name(two), two)

    def test_no_room_means_no_backup_no_restore_and_no_part_file(self):
        """Audit 12-13, BD3-15: no free-space test before a backup or a restore; a disk filled half-way left a half
        restore, and a copy cut by it left its .part file."""
        self.write(self.labs + "/A/disk.img", "x" * 5000)
        room = lambda p: types.SimpleNamespace(free=100, total=10 ** 9, used=0)
        with patch.object(backup.shutil, "disk_usage", room), self.assertRaises(backup.Fail) as e:
            backup.create(False)
        self.assertEqual(e.exception.args[0], 507)
        self.assertEqual(os.listdir(self.dir), [])                       # not even a hidden part
        self.tar("big.tar.gz", {"backup.json": "{}", "labs/B/b.unl": "x" * 5000, "twinax-data/accounts.json": "{}"})
        with patch.object(backup.shutil, "disk_usage", room), patch.object(backup, "create", lambda *a, **k: "safety"), \
                patch.dict(sys.modules, fake_stores()), self.assertRaises(backup.Fail) as e:
            backup.restore("big.tar.gz")
        self.assertEqual(e.exception.args[0], 507)
        self.assertEqual(self.read(self.labs + "/A/live.unl"), "live")
        self.assertFalse(os.path.exists(self.labs + "/B"))
        self.assertFalse([n for n in os.listdir(self.t) if n.startswith(".twinax-restore-")])
        def full(src, dst, **k):                                         # the disk fills during a copy
            with open(dst, "w") as f:
                f.write("half")
            raise OSError(28, "No space left on device")
        self.write(self.t + "/src.json", "{}")
        with patch.object(backup.shutil, "copy2", full), self.assertRaises(OSError):
            backup._put(self.t + "/src.json", self.data + "/x.json")
        self.assertFalse(os.path.exists(self.data + "/x.json.restore.part"))

    def test_the_restore_popup_says_an_older_backup_adds_accounts(self):
        """Audit 12-13, BD3-07: an older backup's accounts are added to the ones here, none removed (an account made
        since may be the admin restoring), while the popup said every account goes back to that moment. Said for both kinds
        of backup without naming the old server (look row 90)."""
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "app", "src", "admin", "Backups.svelte")).read()
        self.assertIn("The accounts in it come back, and one made since may be gone.", src)
        self.assertNotRegex(src, r"(?i)every (lab and )?account goes back")

    def test_a_backup_holds_twinax_accounts_and_no_live_sign_in(self):
        name = backup.create(False)
        with self.tarfile.open(os.path.join(self.dir, name)) as tf:
            names = tf.getnames()
        self.assertNotIn("mysqldump", self.ran)
        self.assertNotIn("eve_ng_db.sql", names)
        self.assertIn("twinax-data/accounts.json", names)
        self.assertNotIn("twinax-data/sessions.json", names)
        self.assertIn("labs/A/live.unl", names)

    def test_a_twinax_backup_brings_its_accounts_back_and_keeps_live_sign_ins(self):
        self.tar("new.tar.gz", {"backup.json": "{}", "labs/B/b.unl": "restored", "twinax-data/accounts.json": '{"backup": 1}'})
        log = []
        with patch.dict(sys.modules, fake_stores(log)):
            backup.restore("new.tar.gz")
        self.assertEqual(log, ["replaced"])                 # swapped under the store's own lock (D18), no import
        self.assertNotIn("mysql", self.ran)
        self.assertEqual(self.read(self.data + "/accounts.json"), '{"backup": 1}')
        self.assertEqual(self.read(self.data + "/sessions.json"), '{"live-session": 1}')
        self.assertTrue(os.path.exists(self.labs + "/B/b.unl"))

    def test_after_a_restore_nothing_of_the_old_state_is_written_and_old_share_pins_go(self):
        """Antigravity 7: in the 2 s before the restart, the old process's timers, settings and tokens (save_state) and
        its labs' delayed edits could be written over the restored files; a backup with accounts and no share pins left
        the live pins, which named other accounts."""
        self.tar("new.tar.gz", {"backup.json": "{}", "labs/B/b.unl": "restored", "twinax-data/accounts.json": '{"backup": 1}'})
        self.write(self.data + "/shared_pods.json", '{"cy": 3}')
        calls, frozen = [], [False]
        eng = types.SimpleNamespace(flush_all=lambda: calls.append("flush"), forget_all=lambda: calls.append("forget"))
        with patch.dict(sys.modules, {**fake_stores([]), "engine": eng}), patch.object(backup.core, "FROZEN", frozen, create=True):
            backup.restore("new.tar.gz")
        self.assertEqual((calls, frozen), (["flush", "forget"], [True]))   # edits saved before the swap, none after
        self.assertFalse(os.path.exists(self.data + "/shared_pods.json"))
        frozen[0] = False                                   # recheck, agy 7: any failure, not only a disk's, unfreezes
        with patch.dict(sys.modules, {**fake_stores([]), "engine": eng}), patch.object(backup.core, "FROZEN", frozen, create=True), \
                patch.object(backup, "_data_phase", lambda *a: (_ for _ in ()).throw(KeyError("users"))):
            with self.assertRaises(KeyError):
                backup.restore("new.tar.gz")
        self.assertEqual(frozen, [False])

    def test_the_service_finishes_a_cut_restore_before_any_module_starts_a_thread(self):
        """Antigravity 5: the cluster's server and ticker and the type builder started on import, before core.main()
        finished a cut restore under them (old certificates, databases replaced while open)."""
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "twinax.py")).read()
        self.assertLess(src.index("core.recover()"), src.index("import watchdog"))
        self.assertLess(src.index("core.recover()"), src.index('"cluster"'))

    def test_an_older_backup_adds_its_accounts_from_its_dump(self):
        self.tar("old.tar.gz", {"eve_ng_db.sql": OLD_DUMP, "labs/B/b.unl": "restored", "twinax-data/engine/x.json": "{}"})
        got = []
        with patch.dict(sys.modules, fake_stores(got)):
            said = backup.restore("old.tar.gz")
        self.assertNotIn("mysql", self.ran)
        self.assertEqual(got[0], "forget")
        rows = {r["username"]: r for r in got[1]}
        self.assertEqual(sorted(rows), ["ann", "bo"])
        self.assertEqual((rows["ann"]["password"], rows["ann"]["email"], rows["ann"]["pod"]), ("a" * 64, "ann@lab", 3))
        self.assertIsNone(rows["bo"]["pod"])
        self.assertIn("2 accounts of the backup were added", said)
        self.assertEqual(self.read(self.data + "/accounts.json"), '{"live": 1}')   # the archive has none: the live one stays
        self.assertEqual(self.read(self.data + "/sessions.json"), '{"live-session": 1}')

    def test_a_file_with_neither_accounts_nor_dump_is_refused(self):
        self.tar("odd.tar.gz", {"labs/B/b.unl": "x"})
        with self.assertRaises(Exception) as e:
            backup.restore("odd.tar.gz")
        self.assertIn("not a backup", str(e.exception))
        self.assertTrue(os.path.exists(self.labs + "/A/live.unl"))


class FullReviewD(WithoutTheOldDatabase):
    """Full review 12-06, items D7 (the container image store packed in every backup), D9 (an older backup's API tokens
    came back for accounts it did not add), D10 (accounts it added got the role "user")."""
    def setUp(self):
        super().setUp()
        self.oci = os.path.join(self.data, "engine", "oci")
        self.write(self.oci + "/images.json", json.dumps({"alpine:3.20": REC}))   # a whole record: its files are here (C19)
        self.write(self.oci + "/blobs/sha256/aa", "layer")
        for d in (REC["config"], REC["layers"][0]["digest"]):
            self.write(self.oci + "/blobs/sha256/" + d.split(":")[1], "x")
        x = patch.object(backup.imagepaths, "oci_root", lambda: os.path.realpath(self.oci))
        x.start()
        self.addCleanup(x.stop)

    def test_a_backup_without_images_leaves_the_container_store_out(self):
        img = os.path.join(self.t, "img")
        os.makedirs(img + "/qemu/linux-a")
        self.write(img + "/.twinax-upload/x.part", "half")
        with patch.object(backup.imagepaths, "IMAGES_ROOT", img), patch.object(backup.imagepaths, "LEGACY", os.path.join(self.t, "none")):
            plain = backup.create(False)
            full = backup.create(True, "with-images")
        with self.tarfile.open(os.path.join(self.dir, plain)) as tf:
            names = tf.getnames()
        # the images themselves stay out; the small table of their names comes along (audit 12-08, M106: undoing a restore
        # could not put a name back on the image it pointed at before)
        self.assertEqual([n for n in names if "/oci" in n or n.startswith("oci")], ["oci/images.json"])
        self.write(self.oci + "/images.json", '{"alpine:3.20": {"moved": "by a restore"}}')
        with patch.dict(sys.modules, fake_stores()):
            backup.restore(plain)                                      # going back: the name points where it did
        import json
        self.assertEqual(json.loads(self.read(self.oci + "/images.json")), {"alpine:3.20": REC})
        self.assertEqual(self.read(self.oci + "/blobs/sha256/aa"), "layer")
        with self.tarfile.open(os.path.join(self.dir, full)) as tf:
            names = tf.getnames()
        self.assertIn("oci/blobs/sha256/aa", names)
        self.assertFalse([n for n in names if n.startswith("twinax-data/engine/oci")])
        self.assertFalse([n for n in names if ".twinax-upload" in n])

    def test_a_backup_with_images_carries_the_container_exports_and_a_restore_adds_the_missing_ones(self):
        """Recheck F5 (12-09): an image exported from an engine that is gone (EVE's Docker after the cutover) lives only
        in engine/ctr; once left out of every backup, even one made with images could not bring that device back."""
        ctr = os.path.join(self.data, "engine", "ctr")
        self.write(ctr + "/built_here-1/rootfs.tar", "only copy")
        self.write(ctr + "/kept-2/rootfs.tar", "live")
        img = os.path.join(self.t, "img")
        os.makedirs(img)
        with patch.object(backup.imagepaths, "IMAGES_ROOT", img), patch.object(backup.imagepaths, "LEGACY", os.path.join(self.t, "none")):
            plain, full = backup.create(False), backup.create(True, "with-images")
        for name, want in ((plain, []), (full, ["ctr/built_here-1/rootfs.tar", "ctr/kept-2/rootfs.tar"])):
            with self.tarfile.open(os.path.join(self.dir, name)) as tf:
                self.assertEqual(sorted(n for n in tf.getnames() if n.startswith("ctr/") and tf.getmember(n).isfile()), want)
        shutil.rmtree(ctr + "/built_here-1")
        self.write(ctr + "/kept-2/rootfs.tar", "newer live")
        with patch.object(backup.imagepaths, "IMAGES_ROOT", img), patch.dict(sys.modules, fake_stores()):
            backup.restore(full)
        self.assertEqual((self.read(ctr + "/built_here-1/rootfs.tar"), self.read(ctr + "/kept-2/rootfs.tar")), ("only copy", "newer live"))

    def test_a_restore_keeps_the_live_container_store_unless_the_backup_carries_one(self):
        self.tar("new.tar.gz", {"backup.json": "{}", "labs/B/b.unl": "x", "twinax-data/accounts.json": "{}",
                                "twinax-data/engine/x.json": "{}"})
        with patch.dict(sys.modules, fake_stores()):
            backup.restore("new.tar.gz")
        self.assertEqual(self.read(self.oci + "/blobs/sha256/aa"), "layer")
        self.tar("withoci.tar.gz", {"backup.json": "{}", "labs/B/b.unl": "x", "twinax-data/accounts.json": "{}",
                                    "oci/images.json": json.dumps({"frr:latest": REC})})
        with patch.dict(sys.modules, fake_stores()):
            backup.restore("withoci.tar.gz")
        # merged (review D4): the backup's names join the live ones, and no live image is removed
        self.assertEqual(json.loads(self.read(self.oci + "/images.json")), {"alpine:3.20": REC, "frr:latest": REC})
        self.assertEqual(self.read(self.oci + "/blobs/sha256/aa"), "layer")

    def test_a_record_without_its_digests_never_replaces_a_working_tag(self):
        """Final review 12-09, C19: `{}` (or a record with no layers or no config) counted as whole: it replaced a working tag."""
        src = os.path.join(self.t, "staged-oci-c19")
        os.makedirs(src)
        self.write(src + "/images.json", json.dumps({"alpine:3.20": {}, "x:1": {"config": REC["config"]}, "y:1": {"layers": REC["layers"]}}))
        changed, left = backup._merge_oci(src, self.oci)
        self.assertEqual((changed, sorted(left)), ([], ["alpine:3.20", "x:1", "y:1"]))
        self.assertEqual(json.loads(self.read(self.oci + "/images.json")), {"alpine:3.20": REC})

    def test_a_damaged_image_file_of_a_backup_never_replaces_the_sound_one_here(self):
        """BD3-N4: a container image's file with another size or time was replaced by the backup's, whatever it held; one
        missing here and damaged there counted as whole, and the name moved onto an image that cannot start."""
        at = lambda root, text: f"{root}/blobs/sha256/{hashlib.sha256(text.encode()).hexdigest()}"
        src = os.path.join(self.t, "staged-oci-n4")
        self.write(at(self.oci, "good here"), "good here")
        self.write(at(src, "good here"), "cut")
        self.write(at(self.oci, "good there"), "bad")
        self.write(at(src, "good there"), "good there")
        self.write(at(self.oci, "same size"), "same SIZE")                    # damaged in place: its size and date are right
        self.write(at(src, "same size"), "same size")                         # (final audit B-008)
        for root in (self.oci, src):
            os.utime(at(root, "same size"), (1e9, 1e9))
        self.write(at(src, "only there"), "cut")
        self.write(at(src, "a config"), "a config")
        name = lambda text: "sha256:" + hashlib.sha256(text.encode()).hexdigest()
        rec = {"config": name("a config"), "layers": [{"digest": name("only there"), "size": 1}]}
        self.write(src + "/images.json", json.dumps({"alpine:3.20": rec}))
        _, left = backup._merge_oci(src, self.oci)
        self.assertEqual(self.read(at(self.oci, "good here")), "good here")
        self.assertEqual(self.read(at(self.oci, "good there")), "good there")
        self.assertEqual(self.read(at(self.oci, "same size")), "same size")
        self.assertEqual(left, ["alpine:3.20"])
        self.assertFalse(os.path.exists(at(self.oci, "only there")))

    def test_a_name_never_moves_onto_an_image_whose_files_are_gone(self):
        """Second pass, P-41 (against M106): a backup without images carries the names alone; restored after an image was
        removed and got again, it moved the name onto the removed image: listed as installed, and no device could start."""
        import json, registry
        st = registry.Store(self.oci)
        mk = lambda tag: {"id": tag, "config": "sha256:" + tag[0] * 64, "manifest": "sha256:" + tag[1] * 64, "layers": [{"digest": "sha256:" + tag[2] * 64, "size": 1}]}
        monday, tuesday = mk("abc"), mk("def")
        for e in (tuesday,):                                           # only Tuesday's image has its files here
            for d in (e["config"], e["manifest"], e["layers"][0]["digest"]):
                os.makedirs(os.path.dirname(st._blob(d)), exist_ok=True)
                open(st._blob(d), "w").close()
        self.write(self.oci + "/images.json", json.dumps({"alpine:3.20": tuesday}))
        src = os.path.join(self.t, "staged-oci")
        os.makedirs(src)
        self.write(src + "/images.json", json.dumps({"alpine:3.20": monday, "frr:latest": tuesday}))
        changed, left = backup._merge_oci(src, self.oci)
        self.assertEqual((changed, left), (["frr:latest"], ["alpine:3.20"]))
        self.assertEqual(json.loads(self.read(self.oci + "/images.json"))["alpine:3.20"], tuesday)   # still the one that is here

    def test_an_older_backup_brings_tokens_and_roles_of_its_added_accounts_only(self):
        h1, h2 = "1" * 64, "2" * 64
        self.write(self.data + "/state.json", '{"timers": {}, "settings": {}, "tokens": {"%s": {"user": "admin"}}}' % ("9" * 64))
        import json
        self.tar("old.tar.gz", {"eve_ng_db.sql": OLD_DUMP, "labs/B/b.unl": "x", "twinax-data/state.json": json.dumps(
            {"timers": {"t": 1}, "settings": {"s": 1}, "tokens": {h1: {"user": "ann", "name": "a"}, h2: {"user": "admin", "name": "b"}}})})
        log = []
        with patch.dict(sys.modules, fake_stores(log, added=["ann"], present=["bo"])), patch.object(backup.core, "tokens", {"9" * 64: {"user": "admin"}}, create=True):
            said = backup.restore("old.tar.gz")
        self.assertIn(("policy", ["ann"]), log)
        self.assertIn("admin role", said)
        tok = [e for e in log if isinstance(e, tuple) and e[0] == "tokens"][0]
        self.assertEqual(tok[2], {"ann"})                     # only the added account's tokens may come
        st = json.loads(self.read(self.data + "/state.json"))
        self.assertEqual(st["tokens"], {"9" * 64: {"user": "admin"}})     # the backup's tokens never come back through it
        self.assertEqual((st["timers"], st["settings"]), ({"t": 1}, {"s": 1}))


class ReviewOfTheFixes(WithoutTheOldDatabase):
    """Review of the full review's fixes, area D: what a restore may never remove or lose."""

    def tar_entries(self, name, entries):
        """entries: (arcname, kind, payload): kind "file" (text), "dir" (mode), "sym" (link target)."""
        import io
        with self.tarfile.open(os.path.join(self.dir, name), "w:gz") as tf:
            for arc, kind, payload in entries:
                ti = self.tarfile.TarInfo(arc)
                if kind == "file":
                    data = payload.encode()
                    ti.size, ti.mode = len(data), 0o644
                    tf.addfile(ti, io.BytesIO(data))
                elif kind == "dir":
                    ti.type, ti.mode = self.tarfile.DIRTYPE, payload
                    tf.addfile(ti)
                else:
                    ti.type, ti.linkname = self.tarfile.SYMTYPE, payload
                    tf.addfile(ti)

    def new_backup(self, name="new.tar.gz", extra=()):
        self.tar_entries(name, [("backup.json", "file", "{}"), ("labs/B/b.unl", "file", "restored"),
                                ("twinax-data/accounts.json", "file", "{}")] + list(extra))
        return name

    # D1 ------------------------------------------------------------------------------------------------------------
    def test_a_cut_restore_then_a_start_then_a_restore_never_deletes_the_labs(self):
        import labswap
        old = self.labs + ".restore-old"
        os.rename(self.labs, old)                            # the cut: between the two renames, the swap's mark left
        self.write(labswap.mark_of(self.labs), "1")
        os.makedirs(self.labs)                               # a start of a release before the fix made an empty tree
        with patch.dict(sys.modules, fake_stores()):
            backup.restore(self.new_backup())
        self.assertEqual(self.read(old + "/A/live.unl"), "live")       # the real tree is the one set aside, never deleted
        self.assertEqual(self.read(self.labs + "/B/b.unl"), "restored")
        self.assertFalse(os.path.exists(labswap.mark_of(self.labs)))

    def test_the_start_puts_a_cut_restores_tree_back_before_making_an_empty_one(self):
        import labswap
        old = self.labs + ".restore-old"
        os.rename(self.labs, old)
        self.write(labswap.mark_of(self.labs), "1")
        self.assertTrue(labswap.put_back(self.labs, say=lambda t: None))
        self.assertEqual(self.read(self.labs + "/A/live.unl"), "live")
        self.assertFalse(os.path.exists(old) or os.path.exists(labswap.mark_of(self.labs)))
        # a restore of a backup with no labs is not undone at the next start: no mark, an empty tree stays
        os.rename(self.labs, old)
        os.makedirs(self.labs)
        self.assertFalse(labswap.put_back(self.labs, say=lambda t: None))
        self.assertEqual(os.listdir(self.labs), [])

    def test_a_finished_swap_of_an_empty_backup_tree_is_never_undone(self):
        """Final review 12-09, C7: cut after the second rename but before the mark went, for a backup with no labs:
        "mark + empty tree + full .restore-old" read as a cut first rename, the old tree came back and the resumed restore
        then put the backup's data over it. The mark names the staged tree; that tree gone = the swap finished."""
        import labswap
        old = self.labs + ".restore-old"
        os.rename(self.labs, old)
        os.makedirs(self.labs)                                      # the backup's (empty) tree, renamed into place
        self.write(labswap.mark_of(self.labs), os.path.join(self.t, ".twinax-restore-x", "labs"))   # staged tree: gone now
        self.assertFalse(labswap.put_back(self.labs, say=lambda t: None))
        self.assertEqual(os.listdir(self.labs), [])
        self.assertEqual(self.read(old + "/A/live.unl"), "live")
        self.assertFalse(os.path.exists(labswap.mark_of(self.labs)))
        # still cut between the renames (the staged tree is there): put back as before
        st = os.path.join(self.t, ".twinax-restore-y", "labs")
        os.makedirs(st)
        os.rmdir(self.labs)
        self.write(labswap.mark_of(self.labs), st)
        self.assertTrue(labswap.put_back(self.labs, say=lambda t: None))
        self.assertEqual(self.read(self.labs + "/A/live.unl"), "live")

    # D3 ------------------------------------------------------------------------------------------------------------
    def test_a_restore_keeps_live_captures_and_the_off_server_key(self):
        self.write(self.data + "/captures/now.pcap", "live capture")
        self.write(self.data + "/offsite/id_ed25519", "KEY")
        self.write(self.data + "/offsite/id_ed25519.pub", "PUB")
        self.write(self.data + "/offsite/config.json", '{"live": 1}')
        name = backup.create(False)
        with self.tarfile.open(os.path.join(self.dir, name)) as tf:
            names = tf.getnames()
        self.assertFalse([n for n in names if "captures" in n or "id_ed25519" in n])     # not packed, not even the folder
        self.write(self.data + "/captures/later.pcap", "made after")
        with patch.dict(sys.modules, fake_stores()):
            backup.restore(self.new_backup(extra=[("twinax-data/captures", "dir", 0o755),
                                                  ("twinax-data/offsite/config.json", "file", '{"backup": 1}')]))
        self.assertEqual(self.read(self.data + "/captures/now.pcap"), "live capture")
        self.assertEqual(self.read(self.data + "/captures/later.pcap"), "made after")
        self.assertEqual(self.read(self.data + "/offsite/id_ed25519"), "KEY")
        self.assertEqual(self.read(self.data + "/offsite/id_ed25519.pub"), "PUB")
        self.assertEqual(self.read(self.data + "/offsite/config.json"), '{"backup": 1}')

    # D5, D9 --------------------------------------------------------------------------------------------------------
    def test_a_link_to_another_disk_is_left_out_and_said_never_a_refused_restore(self):
        with patch.dict(sys.modules, fake_stores()):
            said = backup.restore(self.new_backup(extra=[("labs/B/big.qcow2", "sym", "/mnt/nas/win10.qcow2"),
                                                         ("labs/B/up", "sym", "../../../outside")]))
        self.assertEqual(self.read(self.labs + "/B/b.unl"), "restored")
        self.assertIn("2 links to files outside the backup were left out", said)
        self.assertFalse(os.path.lexists(self.labs + "/B/big.qcow2"))

    def test_a_member_written_through_a_link_is_refused_on_every_python(self):
        self.tar_entries("chain.tar.gz", [("labs/l2", "sym", "."), ("labs/l1", "sym", "l2/l2/../.."), ("labs/l1/x", "file", "out")])
        with self.tarfile.open(os.path.join(self.dir, "chain.tar.gz")) as tf:
            with self.assertRaises(fake_core.Fail) as e:
                backup._members_safe(tf)
        self.assertIn("through a link", str(e.exception))

    # D8 ------------------------------------------------------------------------------------------------------------
    def test_a_root_only_folder_stays_root_only_and_staged_labs_get_the_live_owner(self):
        os.makedirs(self.data + "/cluster", mode=0o700)
        os.chmod(self.data + "/cluster", 0o700)
        with patch.dict(sys.modules, fake_stores()):
            backup.restore(self.new_backup(extra=[("twinax-data/cluster", "dir", 0o700),
                                                  ("twinax-data/cluster/x.json", "file", "{}")]))
        self.assertEqual(os.stat(self.data + "/cluster").st_mode & 0o777, 0o700)
        made = []
        with patch.object(backup.os, "getuid", lambda: 0), patch.object(backup.os, "lchown", lambda p, u, g: made.append(p)):
            backup._own_tree(self.labs, self.labs)
        self.assertIn(self.labs + "/B/b.unl", made)

    # Duet's re-audit, the backup's low faults ----------------------------------------------------------------------
    def test_the_same_backup_restored_again_makes_no_second_copy_of_its_images(self):
        """BD3-N2: each restore put the backup's copy of every image that differs in a new dated folder nobody counted:
        twice a 30 GB backup was 60 GB."""
        img = os.path.join(self.t, "img")
        self.write(img + "/qemu/linux-a/virtioa.qcow2", "now here")
        self.new_backup(extra=[("images/qemu/linux-a/virtioa.qcow2", "file", "the backup's base")])
        for again in range(2):
            with patch.object(backup.imagepaths, "IMAGES_ROOT", img), patch.dict(sys.modules, fake_stores()):
                said = backup.restore("new.tar.gz")
            time.sleep(1.1 - again)                                     # the old folder was named by the second
        copies = [os.path.join(r, f) for r, _, fs in os.walk(self.t + "/images-from-backup") for f in fs]
        self.assertEqual([self.read(p) for p in copies], ["the backup's base"], copies)
        self.assertIn("or to delete", said)

    def test_a_restore_counts_the_copies_it_makes_after_the_swap(self):
        """BD3-15 reopened: the staged files alone were counted; the images copied out of them afterwards filled the disk
        once the labs and the accounts were already swapped."""
        img = os.path.join(self.t, "img")
        os.makedirs(img)
        self.new_backup(extra=[("images/qemu/linux-a/hda.qcow2", "file", "i" * 5000)])
        room = lambda p: types.SimpleNamespace(free=8000, total=10 ** 9, used=0)         # the 5 kB once, not twice
        with patch.object(backup.imagepaths, "IMAGES_ROOT", img), patch.object(backup.shutil, "disk_usage", room), \
                patch.object(backup, "create", lambda *a, **k: "safety"), patch.dict(sys.modules, fake_stores()):
            with self.assertRaises(backup.Fail) as e:
                backup.restore("new.tar.gz")
            self.assertEqual(e.exception.args[0], 507)
            self.assertEqual(self.read(self.labs + "/A/live.unl"), "live")               # nothing was changed
            self.write(img + "/qemu/linux-a/hda.qcow2", "i" * 5000)
            os.utime(img + "/qemu/linux-a/hda.qcow2", (0, 0))
            backup.restore("new.tar.gz")                                # the same image is here: it is not copied again
        self.assertEqual(self.read(self.labs + "/B/b.unl"), "restored")

    def test_a_backup_asks_for_the_room_its_archive_takes_and_stops_before_the_disk_is_full(self):
        """BD3-N3: 1.2 times the raw size was asked for an archive that is compressed: a backup that had room was refused,
        and with it every restore (its safety backup comes first)."""
        def room(*free):
            left = list(free)
            return lambda p: types.SimpleNamespace(free=left.pop(0) if len(left) > 1 else left[0], total=10 ** 9, used=0)
        self.write(self.labs + "/A/big.txt", "x" * 50000)
        with patch.object(backup.shutil, "disk_usage", room(50000)):
            first = backup.create(False)
        os.remove(os.path.join(self.dir, first))
        self.write(self.labs + "/A/big.txt", os.urandom(25000).hex())                    # an archive of about 28 kB
        second = backup.create(False)
        with patch.object(backup.shutil, "disk_usage", room(20000)), self.assertRaises(backup.Fail) as e:
            backup.create(False)                                        # as the last one took, not as a guess says
        self.assertEqual(e.exception.args[0], 507)
        with patch.object(backup.shutil, "disk_usage", room(10 ** 9, 1000)), patch.object(backup._Archive, "seen", 64 << 20), \
                self.assertRaises(backup.Fail) as e:
            backup.create(False)                                        # the guess was wrong: stopped while it is written
        self.assertEqual(e.exception.args[0], 507)
        self.assertEqual(os.listdir(self.dir), [second])

    def test_a_save_in_flight_is_never_packed_nor_put_back(self):
        """BD3-N5: durable.write's temporary file (<name>.part<process>-<thread>) was packed and put back for good."""
        half = "users.json.part1234-139872345678912"
        self.write(self.data + "/" + half, "{")
        self.write(self.labs + "/A/notes.part1-2", "mine")                               # a user's own file travels
        with self.tarfile.open(os.path.join(self.dir, backup.create(False))) as tf:
            names = tf.getnames()
        self.assertNotIn("twinax-data/" + half, names)
        self.assertIn("labs/A/notes.part1-2", names)
        os.remove(self.data + "/" + half)
        with patch.dict(sys.modules, fake_stores()):
            backup.restore(self.new_backup(extra=[("twinax-data/" + half, "file", "{"), ("twinax-data/kept.json", "file", "{}")]))
        self.assertEqual((os.path.exists(self.data + "/kept.json"), os.path.exists(self.data + "/" + half)), (True, False))

    def test_a_lab_folder_kept_on_another_disk_is_said_by_the_restore(self):
        """BD3-11 reopened: a folder that is a link was in no backup at all, so the restore lost it and said nothing."""
        self.write(self.t + "/nas/Big/b.unl", "on the other disk")
        os.symlink(self.t + "/nas/Big", self.labs + "/Big")
        os.symlink("A", self.labs + "/Same")                                             # inside the labs: it comes back
        name = backup.create(False)
        with patch.dict(sys.modules, fake_stores()):
            said = backup.restore(name)
        self.assertIn("1 links to files outside the backup were left out: labs/Big", said)
        self.assertEqual(os.readlink(self.labs + "/Same"), "A")
        self.assertEqual(self.read(self.t + "/nas/Big/b.unl"), "on the other disk")

    # D4, BD3-09 (replaces D21's "kept") ----------------------------------------------------------------------------
    def test_an_image_file_that_differs_stays_and_the_backups_copy_is_set_aside_and_said(self):
        """Audit 12-13, BD3-09: a damaged image had no way back after "restore with images". Review of the fixes, item 2:
        replacing it put devices' disks (on the agents, never restored) over another base: it stays, the backup's copy
        is set aside beside the image folder and named. One the same stays as it is."""
        img = os.path.join(self.t, "img")
        self.write(img + "/qemu/linux-a/virtioa.qcow2", "now here")
        self.write(img + "/qemu/linux-c/hda.qcow2", "same")
        os.utime(img + "/qemu/linux-c/hda.qcow2", (0, 0))                  # the archive's entries are dated 0
        ino = os.stat(img + "/qemu/linux-c/hda.qcow2").st_ino
        with patch.object(backup.imagepaths, "IMAGES_ROOT", img), patch.dict(sys.modules, fake_stores()):
            said = backup.restore(self.new_backup(extra=[("images/qemu/linux-a/virtioa.qcow2", "file", "the backup's base"),
                                                         ("images/qemu/linux-b/virtioa.qcow2", "file", "only in the backup"),
                                                         ("images/qemu/linux-c/hda.qcow2", "file", "same")]))
        self.assertEqual(self.read(img + "/qemu/linux-a/virtioa.qcow2"), "now here")
        aside = glob.glob(os.path.join(self.t, "images-from-backup", "*", "qemu/linux-a/virtioa.qcow2"))
        self.assertEqual([self.read(p) for p in aside], ["the backup's base"])
        self.assertEqual(self.read(img + "/qemu/linux-b/virtioa.qcow2"), "only in the backup")
        self.assertEqual(os.stat(img + "/qemu/linux-c/hda.qcow2").st_ino, ino)          # the same file is not copied again
        self.assertIn("1 image files here differ from the backup's and were kept", said)
        self.assertIn(os.path.join(self.t, "images-from-backup"), said)
        self.assertFalse([f for _, _, fs in os.walk(self.t) for f in fs if f.endswith(".part")])

    def test_added_accounts_get_the_role_an_entry_less_account_had_on_the_backups_server(self):
        """Audit 12-13, B2-03: every added account became an admin, though the backup's rights file had entries_written
        (an account without an entry was a "user" there)."""
        for name, rights, want in (("ew.tar.gz", '{"users": {}, "entries_written": true}', "user"),
                                   ("old.tar.gz", '{"users": {}}', "admin")):
            log = []
            self.tar(name, {"eve_ng_db.sql": OLD_DUMP, "labs/B/b.unl": "x", "twinax-data/policy.json": rights})
            with patch.dict(sys.modules, fake_stores(log)):
                said = backup.restore(name)
            self.assertIn(("role", want), log, name)
            self.assertIn(f"each was given the {want} role it had", said)

    # D7, D12 -------------------------------------------------------------------------------------------------------
    def test_an_older_backup_keeps_the_live_roles_and_the_account_lock_covers_its_files_only(self):
        log, inside, held = [], [], [False]
        stores = fake_stores(log)
        stores["policy"].read_file = lambda: {"users": {"sam": {"role": "admin"}}, "entries_written": True}

        @contextlib.contextmanager
        def replaced():
            held[0] = True
            yield
            held[0] = False
        stores["accounts"].replaced = replaced
        rights_held, under_rights = [False], []         # round 9, item 2: the rights file is swapped under its own lock

        @contextlib.contextmanager
        def writing():
            rights_held[0] = True
            yield
            rights_held[0] = False
        stores["policy"].writing = writing
        real_put = backup._put
        def put(s, d, keep=()):
            inside.append((os.path.basename(d), held[0]))
            if rights_held[0]:
                under_rights.append(os.path.basename(d))
            return real_put(s, d, keep)
        self.tar("old.tar.gz", {"eve_ng_db.sql": OLD_DUMP, "labs/B/b.unl": "x", "twinax-data/policy.json": '{"users": {}}',
                                "twinax-data/policy.json.lock": ""})
        with patch.dict(sys.modules, stores), patch.object(backup, "_put", put):
            backup.restore("old.tar.gz")
        self.assertIn(("keep", {"users": {"sam": {"role": "admin"}}, "entries_written": True}), log)
        self.assertEqual(inside, [("policy.json", False)])                  # the lock file of an older backup: never put
        self.assertEqual(under_rights, ["policy.json"])
        self.tar_entries("new2.tar.gz", [("backup.json", "file", "{}"), ("labs/B/b.unl", "file", "x"),
                                         ("twinax-data/accounts.json", "file", "{}"), ("twinax-data/engine/e.json", "file", "{}")])
        inside.clear()
        with patch.dict(sys.modules, stores), patch.object(backup, "_put", put):
            backup.restore("new2.tar.gz")
        self.assertEqual(sorted(inside), [("accounts.json", True), ("e.json", False), ("engine", False)])

    def test_the_live_roles_kept_are_those_of_the_swap_not_of_the_restores_start(self):
        """Review 12-11 round 10, item 4: an older backup's restore kept the live entries read when it began; a move-in's
        admins given between that and the swap were lost ("user")."""
        log, reads = [], [{"users": {"sam": {"role": "admin"}}, "entries_written": True},
                          {"users": {"sam": {"role": "admin"}, "mia": {"role": "admin"}}, "entries_written": True}]
        stores = fake_stores(log)
        stores["policy"].read_file = lambda: reads.pop(0) if len(reads) > 1 else reads[0]
        self.write(self.data + "/policy.json", '{"users": {"sam": {"role": "admin"}, "mia": {"role": "admin"}}}')
        self.tar("old3.tar.gz", {"eve_ng_db.sql": OLD_DUMP, "labs/B/b.unl": "x", "twinax-data/policy.json": '{"users": {}}'})
        with patch.dict(sys.modules, stores):
            backup.restore("old3.tar.gz")
        self.assertIn(("keep", {"users": {"sam": {"role": "admin"}, "mia": {"role": "admin"}}, "entries_written": True}), log)

    def test_an_older_backup_without_rights_never_puts_the_start_snapshot_back(self):
        """Review 12-11 round 11, item 2: with no policy.json in the backup the live one is never touched, yet the entries
        read when the restore began were put back over it: a role changed or an account deleted meanwhile came back."""
        log = []
        stores = fake_stores(log)
        stores["policy"].read_file = lambda: {"users": {"carl": {"role": "admin"}}, "entries_written": True}
        self.tar("old4.tar.gz", {"eve_ng_db.sql": OLD_DUMP, "labs/B/b.unl": "x", "twinax-data/engine/e.json": "{}"})
        with patch.dict(sys.modules, stores):
            backup.restore("old4.tar.gz")
        self.assertFalse([e for e in log if isinstance(e, tuple) and e[0] == "keep"], log)

    def test_a_live_lock_file_is_never_swapped_packed_or_removed(self):
        """Review 12-11 rounds 9 and 10, item 2: a restore swapped a lock file (a new inode) under its holder, or removed
        it with a folder the backup lacks: a second copy step got in beside a running one."""
        self.write(self.data + "/movein/.lock", "")
        self.write(self.data + "/movein/gone/.lock", "")             # a live folder the backup does not have
        self.write(self.data + "/movein/gone/other", "x")
        ino = os.stat(self.data + "/movein/.lock").st_ino
        self.tar_entries("new3.tar.gz", [("backup.json", "file", "{}"), ("labs/B/b.unl", "file", "x"),
                                         ("twinax-data/accounts.json", "file", "{}"),
                                         ("twinax-data/movein/.lock", "file", "stale"), ("twinax-data/movein/k", "file", "b")])
        with patch.dict(sys.modules, fake_stores()):
            backup.restore("new3.tar.gz")
        self.assertEqual(os.stat(self.data + "/movein/.lock").st_ino, ino)
        self.assertEqual(self.read(self.data + "/movein/.lock"), "")
        self.assertTrue(os.path.exists(self.data + "/movein/gone/.lock"))
        self.assertFalse(os.path.exists(self.data + "/movein/gone/other"))    # the rest of that folder goes as before

    # D11 -----------------------------------------------------------------------------------------------------------
    def test_the_kept_tokens_are_written_under_the_services_state_lock(self):
        self.write(self.data + "/state.json", '{"tokens": {}}')
        seen = []
        class Lock:
            def __enter__(s):
                seen.append("in")
            def __exit__(s, *a):
                seen.append("out")
        with patch.object(backup.core, "lock", Lock()), patch.object(backup.core, "tokens", {"t": 1}, create=True), \
                patch.object(backup.os, "replace", lambda a, b: seen.append("replace") or os.rename(a, b)):
            backup._live_tokens_kept(self.data + "/state.json")
        self.assertEqual(seen, ["in", "replace", "out"])

    # D16 -----------------------------------------------------------------------------------------------------------
    def test_backups_carry_twinax_name_and_older_ones_stay_listed(self):
        self.write(self.dir + "/eve-backup-20261201-000000.tar.gz", "x")
        name = backup.create(False)
        self.assertTrue(name.startswith("twinax-backup-"))
        names = [b["name"] for b in backup.listing()]
        self.assertEqual(names, [name, "eve-backup-20261201-000000.tar.gz"])      # newest first, either name
        self.assertEqual(backup.check_name("eve-backup-20261201-000000.tar.gz"), "eve-backup-20261201-000000.tar.gz")

    # D13 -----------------------------------------------------------------------------------------------------------
    def test_a_backup_with_images_leaves_every_staged_file_out(self):
        img = os.path.join(self.t, "img")
        for rel in ("qemu/linux-a/virtioa.qcow2", "qemu/.twinax-upload-abc/hda.qcow2", "qemu/linux-a/virtioa.qcow2.twinax-backup-abc",
                    "iol/bin/x.bin.twinax-copy", ".twinax-upload/abc.part", ".gns3-in-abc/images/QEMU/r.qcow2",
                    ".import-1/qemu/a/hda.qcow2", ".import-1/iol/bin/x.bin"):        # a move-in still staging (movein.gns3lab)
            self.write(os.path.join(img, rel), "x")
        with patch.object(backup.imagepaths, "IMAGES_ROOT", img), patch.object(backup.imagepaths, "LEGACY", os.path.join(self.t, "none")):
            name = backup.create(True, "with-images")
        with self.tarfile.open(os.path.join(self.dir, name)) as tf:
            got = sorted(n for n in tf.getnames() if n.startswith("images/") and tf.getmember(n).isfile())
        self.assertEqual(got, ["images/qemu/linux-a/virtioa.qcow2"])

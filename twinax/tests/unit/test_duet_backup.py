"""Final audit, Duet's backup and account findings B-102, B-104 to B-108, B-112, B-113: each on the fault itself."""
import gzip, io, json, os, sys, tarfile, time, types, unittest  # noqa: E401  (gzip: one copy of it, backup is imported apart)
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..")]
import test_backup_restore as tbr  # noqa: E402  (first: it imports backup with a stand-in core)
import test_offsite as toff  # noqa: E402
import accounts  # noqa: E402

backup = tbr.backup


class Restore(unittest.TestCase):
    setUp, tearDown, tree = tbr.Staged.setUp, tbr.Staged.tearDown, tbr.Staged.tree
    setUpClass = classmethod(lambda cls: None)

    def test_one_cut_backup_file_takes_nothing_else_away(self):
        """B-106: EOFError of one half-copied file ended the list, every new backup and every restore."""
        good = os.path.join(self.dir, "good.tar.gz")
        part, whole = (os.path.join(self.dir, f"twinax-backup-2026010{i}-030000.tar.gz") for i in (1, 2))
        with tarfile.open(whole, "w:gz") as t:
            t.add(good, "x")
            ti = tarfile.TarInfo("backup.json")
            body = os.urandom(200000)
            ti.size = len(body)
            t.addfile(ti, io.BytesIO(body))
        data = open(whole, "rb").read()
        for n in (30, len(data) // 2, len(data) - 5):
            open(part, "wb").write(data[:n])
            backup._meta.clear()
            self.assertEqual(len(backup.listing()), 2)

    def test_a_backup_shows_the_day_it_was_made_not_copied(self):
        for name, meta, want in (("twinax-backup-20260301-030000.tar.gz", {"created": 1750000000}, 1750000000),
                                 ("twinax-backup-20260302-030000.tar.gz", {}, int(time.mktime((2026, 3, 2, 3, 0, 0, 0, 0, -1))))):
            with tarfile.open(os.path.join(self.dir, name), "w:gz") as t:
                b = json.dumps(meta).encode()
                ti = tarfile.TarInfo("backup.json")
                ti.size = len(b)
                t.addfile(ti, io.BytesIO(b))
            self.assertEqual({r["name"]: r["created"] for r in backup.listing()}[name], want)

    def test_a_damaged_backup_is_refused_before_anything_is_touched(self):
        """B-107: the tar format has a checksum for its headers only; wrong text came back as "restored"."""
        p = os.path.join(self.dir, "good.tar.gz")
        data = bytearray(open(p, "rb").read())
        data[-8] ^= 1                                                     # the stream's own checksum no longer fits
        open(p, "wb").write(data)
        with self.assertRaises(backup.Fail) as e:
            backup.restore("good.tar.gz")
        self.assertIn("damaged", str(e.exception))
        self.assertEqual(self.tree(), ["A/live.unl"])

    def test_a_device_started_while_it_unpacks_ends_the_restore_before_the_labs_change(self):
        up, real = [], backup._extract

        def slow(*a):
            r = real(*a)
            up.append({"lab_id": "B", "node": 1})
            return r
        with patch.object(backup, "_extract", slow), patch.object(backup.core, "running_rows", lambda strict=False: list(up)):
            with self.assertRaises(backup.Fail) as e:
                backup.restore("good.tar.gz")
        self.assertIn("started meanwhile", str(e.exception))
        self.assertEqual(self.tree(), ["A/live.unl"])
        self.assertFalse(os.path.exists(self.labs + ".restore-journal"))

    def test_a_folder_that_is_a_link_to_another_disk_is_packed_and_restored(self):
        """B-102: it went in as a link, and the restore refused all that was "written through" it."""
        disk = os.path.join(self.t, "disk")
        os.rename(self.labs, disk)
        os.symlink(disk, self.labs)
        out = os.path.join(self.dir, "linked.tar.gz")
        with tarfile.open(out, "w:gz") as t:
            t.add(os.path.join(self.t, "src-eve_ng_db.sql"), "eve_ng_db.sql")
            backup.add_tree(t, self.labs, "labs")
        with tarfile.open(out) as t:
            self.assertTrue(t.getmember("labs").isdir())
        open(disk + "/A/new.unl", "w").write("new")
        for _ in range(3):                                                 # and again: the tree set aside is no link either
            backup.restore("linked.tar.gz")
            backup.core.FROZEN = [False]
            self.assertEqual(self.tree(), ["A/live.unl"])
            self.assertTrue(os.path.islink(self.labs))

    def test_a_backup_made_with_the_link_inside_comes_back_too(self):
        out = os.path.join(self.dir, "old.tar.gz")
        with tarfile.open(out, "w:gz") as t:
            t.add(os.path.join(self.t, "src-eve_ng_db.sql"), "eve_ng_db.sql")
            ti = tarfile.TarInfo("labs")
            ti.type, ti.linkname = tarfile.SYMTYPE, "/mnt/big/labs"
            t.addfile(ti)
            t.add(os.path.join(self.t, "src-labs_B_restored.unl"), "labs/B/restored.unl")
        backup.restore("old.tar.gz")
        self.assertEqual(self.tree(), ["B/restored.unl"])
        self.assertFalse(os.path.islink(self.labs))

    def test_a_labs_folder_that_is_a_mount_point_is_said_first(self):
        table = os.path.join(self.t, "mountinfo")
        open(table, "w").write(f"36 25 8:1 / {self.labs.replace(' ', chr(92) + '040')} rw - ext4 /dev/sdb1 rw\n")
        self.assertTrue(backup._mounted(self.labs, table))
        self.assertFalse(backup._mounted(self.t, table))
        with patch.object(backup, "_mounted", lambda p: True), self.assertRaises(backup.Fail) as e:
            backup.restore("good.tar.gz")
        self.assertIn("a disk of its own", str(e.exception))


class Starts(unittest.TestCase):
    def test_no_device_starts_while_a_restore_runs(self):
        with patch("os.makedirs"):
            import live
        lab = types.SimpleNamespace(tree=types.SimpleNamespace(getroot=lambda: {"id": "L"}))
        with patch.object(live, "targets", lambda lab, op: [1]), patch.object(live, "need_lab", lambda u: "/x.yaml"), \
                patch.dict(sys.modules, {"backup": backup}), patch.dict(backup.state, job="restore"):
            for verb in ("start", "reload"):
                with self.assertRaises(Exception) as e:
                    live.power(verb, "running")(lab, {"op": verb, "nodes": [1]}, {"tenant": 1, "username": "a"}, "")
                self.assertIn("being restored", str(getattr(e.exception, "msg", e.exception)))
        self.assertFalse(backup.restoring())


class OffServerCopy(unittest.TestCase):
    def test_what_runs_and_is_wanted_never_travels(self):
        """B-104: brought back, engine/wanted and the old boot.json started every device of the day of the copy."""
        src = open(toff.offsite.__file__, encoding="utf-8").read()
        self.assertIn('*("/" + p for p in backup.RUN_STATE)', src)
        self.assertIn("engine/wanted", toff.offsite.backup.RUN_STATE)


class AccountEnds(unittest.TestCase):
    def test_after_its_day_nothing_opens(self):
        """B-108: only the old API's calls asked it; sign-in, labs and starts went on."""
        with patch.dict(sys.modules):
            for m in ("core", "policy"):
                sys.modules.pop(m, None)
            was = accounts.CLOSED
            with patch("os.makedirs"):
                import core  # noqa: F401
            import policy
            hook = accounts.CLOSED[0]
            accounts.CLOSED = was
        self.assertIs(hook, policy._closed)
        now = time.time()
        rules = {"s1": {"role": "user", "valid_to": now - 5}, "s2": {"role": "user", "valid_from": now + 500}, "s3": {"role": "editor"},
                 "boss": {"role": "admin", "valid_to": now - 5}, "boss2": {"role": "admin"}}
        there = dict.fromkeys(rules, {})
        with patch.object(policy, "rule", rules.get), patch.dict(sys.modules, {"accounts": types.SimpleNamespace(users=lambda: there)}):
            self.assertEqual({n for n in rules if policy._closed(n)}, {"s1", "s2", "boss"})
            del there["boss2"]
            self.assertFalse(policy._closed("boss"))                      # the last administrator is never shut out


class Sessions(unittest.TestCase):
    def setUp(self):
        import tempfile, shutil
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        for k, f in (("PATH", "accounts.json"), ("SESSIONS", "sessions.json"), ("SHARED", "shared_pods.json")):
            p = patch.object(accounts, k, os.path.join(d, f))
            p.start()
            self.addCleanup(p.stop)
        accounts.forget()
        self.addCleanup(accounts.forget)

    def test_the_session_and_the_sign_in_ask_it(self):
        accounts.add("a", "pw", pod=0)
        t = accounts.session_new("a", "ip")
        shut = []
        with patch.object(accounts, "CLOSED", [lambda n: bool(shut)], create=True):
            self.assertTrue(accounts.session_user(t) and accounts.account_valid("a"))
            shut.append(1)
            self.assertFalse(accounts.session_user(t) or accounts.account_valid("a"))


if __name__ == "__main__":
    unittest.main()

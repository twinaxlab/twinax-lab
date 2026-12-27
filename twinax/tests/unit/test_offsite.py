import os, shutil, stat, subprocess, sys, tempfile, time, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.LABS = "/unused-labs"
fake_core.EXTRA_ROUTES = {}
fake_core.TICKS = []
fake_core.missing = lambda name, what: None
fake_core.need_admin = lambda user: None
fake_core.db_cnf = lambda: "--defaults-extra-file=/unused/.eve-db.cnf"
fake_core._old_db = lambda: True                      # the old platform's database is here (as on the EVE disk)



def setUpModule():
    """The container image store defaults to the server's real one: on a machine with twinax installed it was copied too.
    Here it is a folder that does not exist, as on a machine without twinax (server-1, 12-23)."""
    p = patch.object(offsite.imagepaths, "oci_root", lambda: os.path.join(tempfile.gettempdir(), "no-oci-store"))
    p.start()
    unittest.addModuleCleanup(p.stop)



class Fail(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status, self.msg = status, msg


fake_core.Fail = Fail
with patch.dict(sys.modules, {"core": fake_core}):
    import offsite


class Done:
    def __init__(self, out="", err="", code=0):
        self.stdout, self.stderr, self.returncode = out, err, code


class Validation(unittest.TestCase):
    def test_good_target(self):
        self.assertEqual(offsite.parse_target("bob@nas.lan:/backups//twinax/"), ("bob", "nas.lan", "/backups/twinax"))

    def test_injection_refused(self):
        for bad in ["bob@host:/p; rm -rf /", "bob@host:/p$(id)", "bob@host:/p`id`", "-oProxyCommand=x@host:/p", "bob@-oProxy:/p",
                    "bob@host:/a/../b", "bob@host:relative", "bob@host:/", "bob@ho st:/p", "bob@host:/p|x", "a@b@c:/p",
                    "bob@host:/p\nx", "", None, "bob@host", "bo b@host:/p", "bob@host:/p&x", "bob@..:/p"]:
            with self.assertRaises(Fail, msg=bad):
                offsite.parse_target(bad)


class Commands(unittest.TestCase):
    def test_ssh_is_strict_argument_list(self):
        cmd = offsite.ssh_cmd("bob", "nas", "ls")
        self.assertIsInstance(cmd, list)
        for opt in ("BatchMode=yes", "StrictHostKeyChecking=accept-new", "UserKnownHostsFile=" + offsite.KNOWN):
            self.assertIn(opt, cmd)
        self.assertEqual(cmd[-2:], ["bob@nas", "ls"])

    def test_rsync_link_dest_and_excludes(self):
        cmd = offsite.rsync_cmd("bob", "nas", "/var/lib/twinax/data", "/b/.x.partial/data", ("/offsite/", "captures/"), "../../2026-01-01_0300/data")
        self.assertEqual(cmd[:3], ["rsync", "-a", "--delete"])
        self.assertIn("--link-dest=../../2026-01-01_0300/data", cmd)
        self.assertIn("--exclude=/offsite/", cmd)
        self.assertEqual(cmd[-2:], ["/var/lib/twinax/data/", "bob@nas:/b/.x.partial/data/"])

    def test_run_uses_previous_snapshot_and_prunes_oldest(self):
        calls = []

        def fake(args, timeout=60, **kw):
            calls.append(args)
            if args[0] == "ssh" and args[-1].startswith("ls"):
                return Done("2026-01-01_0300\n2026-01-02_0300\n2026-01-03_0300\n.junk\n")
            if args[0] == "mysqldump":
                return Done("-- sql")
            if args[0] == "rsync":
                return Done("Total transferred file size: 1,234 bytes\n")
            return Done()

        with patch.object(offsite, "run", fake), patch.object(offsite, "ensure_key"), \
                patch.object(fake_core, "LABS", tempfile.gettempdir(), create=True), patch.object(fake_core, "DATA", tempfile.gettempdir()):
            r = offsite.backup_run({"target": "bob@nas:/b", "keep": 2, "images": False})
        self.assertEqual(r["moved"], 2 * 1234)                  # labs and data: no database part (review D13)
        rsyncs = [c for c in calls if c[0] == "rsync"]
        self.assertEqual(len(rsyncs), 2)
        self.assertTrue(all(any(a == "--link-dest=../../2026-01-03_0300/" + c[-1].split("/")[-2] for a in c) for c in rsyncs))
        removed = [c[-1] for c in calls if c[0] == "ssh" and c[-1].startswith("rm -rf") and ".partial" not in c[-1]]
        self.assertEqual(removed[0], "rm -rf -- /b/2026-01-01_0300")

    def test_the_half_copies_of_earlier_runs_are_removed_and_nothing_else(self):
        """Final audit B-12: each copy that was cut left its folder on the target for good. The real command, in a real shell."""
        with tempfile.TemporaryDirectory() as d:
            for n in (".2026-01-01_0300.partial", ".2026-01-02_0300.partial", "2026-01-03_0300", ".mine", "x.partial"):
                os.makedirs(f"{d}/my copies/{n}/labs")
            def fake(args, timeout=60, **kw):
                if args[0] == "ssh":
                    return subprocess.run(["sh", "-c", args[-1]], capture_output=True, text=True)
                return Done("Total transferred file size: 1 bytes\n")
            with patch.object(offsite, "run", fake), patch.object(offsite, "ensure_key"), patch.object(offsite, "parse_target", lambda t: ("bob", "nas", d + "/my copies")), \
                    patch.object(fake_core, "LABS", d, create=True), patch.object(fake_core, "DATA", d):
                r = offsite.backup_run({"target": "bob@nas:/b", "keep": 9, "images": False})
            self.assertEqual(sorted(os.listdir(d + "/my copies")), sorted([".mine", "x.partial", "2026-01-03_0300", r["snapshot"]]))

    def test_a_file_that_vanished_during_the_copy_is_not_a_failed_copy(self):
        """Audit BD3-13 (live check BD3:7): rsync's code 24 (a file deleted while it was copied, as a device's scratch file
        at its stop) failed the whole copy, tried again 3 times, maybe every busy night. Any other error still fails."""
        for code, ok in ((24, True), (23, False), (12, False)):
            def fake(args, timeout=60, **kw):
                if args[0] == "ssh" and args[-1].startswith("ls"):
                    return Done("2026-01-03_0300\n")
                if args[0] == "rsync":
                    return Done("Total transferred file size: 10 bytes\n", "file has vanished: \"/x/a.qcow2\"\nrsync warning: some files vanished before they could be transferred (code 24)\n", code)
                return Done()
            with patch.object(offsite, "run", fake), patch.object(offsite, "ensure_key"), \
                    patch.object(fake_core, "LABS", tempfile.gettempdir(), create=True), patch.object(fake_core, "DATA", tempfile.gettempdir()):
                if ok:
                    r = offsite.backup_run({"target": "bob@nas:/b", "keep": 2, "images": False})
                    self.assertEqual((r["moved"], r["vanished"]), (20, 2))
                else:
                    with self.assertRaises(Exception):
                        offsite.backup_run({"target": "bob@nas:/b", "keep": 2, "images": False})

    def test_images_are_twinax_folder_and_eves_while_it_is_there(self):
        """DEC-A item 3: with images on, twinax's image folder is copied (images/) and EVE's (addons/) only while it exists."""
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        new, old = os.path.join(t, "twinax"), os.path.join(t, "addons")
        os.makedirs(new)
        for eve, want in ((False, [("images", new)]), (True, [("images", new), ("addons", old)])):
            if eve:
                os.makedirs(old)
            calls = []

            def fake(args, timeout=60, **kw):
                calls.append(args)
                return Done("-- sql") if args[0] == "mysqldump" else Done("Total transferred file size: 1 bytes\n")
            with patch.object(offsite, "run", fake), patch.object(offsite, "ensure_key"), patch.object(offsite, "list_snapshots", lambda *a: []), \
                    patch.object(fake_core, "LABS", t, create=True), patch.object(fake_core, "DATA", t), \
                    patch.object(offsite.imagepaths, "IMAGES_ROOT", new), patch.object(offsite.imagepaths, "LEGACY", old):
                offsite.backup_run({"target": "bob@nas:/b", "keep": 2, "images": True})
            got = [(c[-1].rstrip("/").split("/")[-1], c[-2].rstrip("/")) for c in calls if c[0] == "rsync"]
            self.assertEqual(got[2:], want)                     # after labs and data
            self.assertFalse([c for c in calls if any("/opt/unetlab" in str(a) for a in c)])

    def test_without_the_old_database_no_dump_and_no_live_sign_in_leaves(self):
        """Integration review 12-06, item 3: mysqldump ran unguarded, so a server without EVE's database had no offsite
        backup at all. Now the accounts travel in data/ (accounts.json) and sessions.json stays home."""
        calls = []

        def fake(args, timeout=60, **kw):
            calls.append(args)
            if args[0] == "mysqldump":
                raise FileNotFoundError(2, "No such file or directory", "mysqldump")
            return Done("Total transferred file size: 1 bytes\n")
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        with patch.object(offsite, "run", fake), patch.object(offsite, "ensure_key"), patch.object(offsite, "list_snapshots", lambda *a: []), \
                patch.object(fake_core, "_old_db", lambda: False), patch.object(fake_core, "LABS", t, create=True), patch.object(fake_core, "DATA", t):
            offsite.backup_run({"target": "bob@nas:/b", "keep": 2, "images": False})
        self.assertFalse([c for c in calls if c[0] == "mysqldump"])
        data = next(c for c in calls if c[0] == "rsync" and c[-1].rstrip("/").endswith("/data"))
        self.assertIn("--exclude=/sessions.json", data)
        self.assertIn("--exclude=/cluster/sync", data)                 # the devices' disk copies stay home (P-21)

    def test_the_container_store_goes_only_with_the_images_and_no_dump_ever(self):
        """Full review 12-06, D5/D6/D7/D8: the old database was dumped wherever its folder was (a stale dump re-added
        deleted accounts); the container image store was copied with the data every time; a staged upload with the images."""
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        oci, img = os.path.join(t, "engine", "oci"), os.path.join(t, "img")
        os.makedirs(oci); os.makedirs(img)
        for images in (False, True):
            calls = []
            fake = lambda args, timeout=60, **kw: calls.append(args) or Done("Total transferred file size: 1 bytes\n")
            with patch.object(offsite, "run", fake), patch.object(offsite, "ensure_key"), patch.object(offsite, "list_snapshots", lambda *a: []), \
                    patch.object(fake_core, "_old_db", lambda: True), patch.object(fake_core, "LABS", t, create=True), patch.object(fake_core, "DATA", t), \
                    patch.object(offsite.imagepaths, "oci_root", lambda: os.path.realpath(oci)), \
                    patch.object(offsite.imagepaths, "IMAGES_ROOT", img), patch.object(offsite.imagepaths, "LEGACY", os.path.join(t, "none")):
                offsite.backup_run({"target": "bob@nas:/b", "keep": 2, "images": images})
            self.assertFalse([c for c in calls if c[0] == "mysqldump"])
            rs = {c[-1].rstrip("/").split("/")[-1]: c for c in calls if c[0] == "rsync"}
            self.assertIn("--exclude=/engine/oci", rs["data"])
            self.assertEqual("oci" in rs, images)
            if images:
                self.assertIn("--exclude=/.twinax-upload/", rs["images"])
                for pat in (".twinax-upload-*", "*.twinax-backup-*", "*.twinax-copy", ".gns3-in-*", ".import-*"):     # a conversion's or a move-in's staging
                    self.assertIn("--exclude=" + pat, rs["images"])
            self.assertNotIn("db", rs)                                              # no database part at all (review D13)
            self.assertFalse([c for c in calls if c[0] == "ssh" and "/db" in c[-1]])
        self.assertFalse(hasattr(offsite, "DB"))

    def test_the_copy_leaves_out_what_the_backup_leaves_out(self):
        """Audit 12-13, BD3-14: the off-server copy carried the caches and copies the backup never packs."""
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        calls = []
        fake = lambda args, timeout=60, **kw: calls.append(args) or Done("Total transferred file size: 1 bytes\n")
        with patch.object(offsite, "run", fake), patch.object(offsite, "ensure_key"), patch.object(offsite, "list_snapshots", lambda *a: []), \
                patch.object(fake_core, "LABS", t, create=True), patch.object(fake_core, "DATA", t):
            offsite.backup_run({"target": "bob@nas:/b", "keep": 2, "images": False})
        data = next(c for c in calls if c[0] == "rsync" and c[-1].rstrip("/").endswith("/data"))
        for rel in ("engine/ctr", "engine/browser/image", "movein/db-server", "movein/twinax-movein-db", "sessions.json"):
            self.assertIn("--exclude=/" + rel, data)
        self.assertIn("--exclude=*.lock", data)

    @unittest.skipUnless(shutil.which("rsync"), "rsync is not installed")
    def test_a_save_in_flight_is_not_copied(self):
        """BD3-N5: durable.write's temporary file was copied off the server. The real rsync, with the copy's own words."""
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        half, kept = ("users.json.part12-139872345678912", ".tmpab", "x.swp"), ("users.json", "notes.part1-2")
        for n in half + kept:
            os.makedirs(os.path.join(t, "src"), exist_ok=True)
            open(os.path.join(t, "src", n), "w").close()
        calls = []
        fake = lambda args, timeout=60, **kw: calls.append(args) or Done("Total transferred file size: 1 bytes\n")
        with patch.object(offsite, "run", fake), patch.object(offsite, "ensure_key"), patch.object(offsite, "list_snapshots", lambda *a: []), \
                patch.object(fake_core, "LABS", t, create=True), patch.object(fake_core, "DATA", t):
            offsite.backup_run({"target": "bob@nas:/b", "keep": 2, "images": False})
        for c in [c for c in calls if c[0] == "rsync"]:
            out = os.path.join(t, "out-" + c[-1].rstrip("/").split("/")[-1])
            subprocess.run(["rsync", "-a", *[a for a in c if a.startswith(("--exclude=", "--include="))], t + "/src/", out + "/"], check=True)
            self.assertEqual(sorted(os.listdir(out)), sorted(kept), out)

    @unittest.skipUnless(shutil.which("rsync"), "rsync is not installed")
    def test_only_our_unfinished_files_and_the_data_folders_captures_are_left_out(self):
        """Audit 30: a lab FOLDER called "Old.tmp" or "Week 3.part" was in the backup, not in the copy. Audit 54: the captures
        the move-in set aside (movein/kept/.../captures/) were in the backup, not in the copy. The real rsync, the copy's words."""
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        labs, data = [os.path.join(t, "labs"), os.path.join(t, "data")]
        for p in ("ok/a.unl", "Old.tmp/b.unl", "Week 3.part/c.unl", ".tmpx/d.unl", "ok/.tmp1", "ok/x.swp", "ok/n.part12-123456789"):
            os.makedirs(os.path.dirname(os.path.join(labs, p)), exist_ok=True)
            open(os.path.join(labs, p), "w").close()
        for p in ("captures/now.pcap", "movein/kept/var/lib/twinax/data/captures/old.pcap", "accounts.json", "x/y.tmp"):
            os.makedirs(os.path.dirname(os.path.join(data, p)), exist_ok=True)
            open(os.path.join(data, p), "w").close()
        calls = []
        fake = lambda args, timeout=60, **kw: calls.append(args) or Done("Total transferred file size: 1 bytes\n")
        with patch.object(offsite, "run", fake), patch.object(offsite, "ensure_key"), patch.object(offsite, "list_snapshots", lambda *a: []), \
                patch.object(fake_core, "LABS", labs, create=True), patch.object(fake_core, "DATA", data):
            offsite.backup_run({"target": "bob@nas:/b", "keep": 2, "images": False})
        got = {}
        for c in [c for c in calls if c[0] == "rsync"]:
            name = c[-1].rstrip("/").split("/")[-1]
            out = os.path.join(t, "out-" + name)
            subprocess.run(["rsync", "-a", *[a for a in c if a.startswith(("--exclude=", "--include="))], c[-2], out + "/"], check=True)
            got[name] = sorted(os.path.relpath(os.path.join(d, f), out) for d, _, fs in os.walk(out) for f in fs)
        self.assertEqual(got["labs"], sorted(["Old.tmp/b.unl", "Week 3.part/c.unl", ".tmpx/d.unl", "ok/a.unl"]))
        self.assertEqual(got["data"], ["accounts.json", "movein/kept/var/lib/twinax/data/captures/old.pcap"])

    def test_a_failed_daily_copy_is_tried_again_and_the_day_is_done_only_once_it_worked(self):
        """Audit 12-13, BD3-13: the day was marked done before the copy ran, so a failed one waited for the next day."""
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        now = [time.mktime(time.localtime()[:3] + (3, 10, 0, 0, 0, -1))]          # 03:10 today, the copy is due 03:00
        ran, works = [], [False]

        def copy(c):
            ran.append(now[0])
            if not works[0]:
                raise Fail(502, "copy failed: the target cannot be reached")
            return {"snapshot": "x", "moved": 0, "seconds": 0, "pruned": 0}

        class Now:                                                                 # the job's thread, run in place
            def __init__(self, target, daemon=None):
                self.target = target

            def start(self):
                self.target()
        with patch.object(offsite, "DIR", t), patch.object(offsite, "CONF", t + "/config.json"), \
                patch.object(offsite, "backup_run", copy), patch.object(offsite.threading, "Thread", Now), \
                patch.object(offsite, "time", types.SimpleNamespace(time=lambda: now[0], localtime=lambda: time.localtime(now[0]),
                                                                    mktime=time.mktime, strftime=time.strftime)):
            offsite.save({**offsite.config(), "target": "bob@nas:/b", "daily_at": "03:00"})
            offsite.tick()
            st = offsite.config()["status"]
            self.assertEqual((len(ran), st["ok"], st["retry_at"]), (1, False, int(now[0]) + offsite.RETRY_S))
            offsite.tick()                                                         # not before its retry time
            self.assertEqual(len(ran), 1)
            for _ in range(offsite.RETRIES):
                now[0] += offsite.RETRY_S + 1
                offsite.tick()
            self.assertEqual(len(ran), 1 + offsite.RETRIES)
            self.assertNotIn("retry_at", offsite.config()["status"])               # given up until tomorrow: said
            now[0] += offsite.RETRY_S + 1
            offsite.tick()
            self.assertEqual(len(ran), 1 + offsite.RETRIES)
            now[0] += 86400                                                        # the next day: tried, and it works
            works[0] = True
            offsite.tick()
            offsite.tick()
            self.assertEqual(len(ran), 2 + offsite.RETRIES)
            c = offsite.config()
            self.assertTrue(c["status"]["ok"])
            self.assertGreaterEqual(c["last"], now[0] - 1)
            self.assertNotIn("retry", c)

    def test_prune_order(self):
        names = ["2026-01-03_0300", "2026-01-01_0300", "2026-01-02_0300", "2026-01-04_0300"]
        self.assertEqual(offsite.to_prune(names, 2), ["2026-01-01_0300", "2026-01-02_0300"])
        self.assertEqual(offsite.to_prune(names, 14), [])
        self.assertEqual(offsite.to_prune(names, 0), names[1:2] + ["2026-01-02_0300", "2026-01-03_0300"])

    def test_plain_error(self):
        self.assertIn("authorized_keys", offsite.plain_error("bob@x: Permission denied (publickey)."))


@unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen missing")
class Key(unittest.TestCase):
    def test_key_is_private(self):
        tmp = tempfile.mkdtemp()
        try:
            with patch.object(offsite, "DIR", tmp + "/offsite"), patch.object(offsite, "KEY", tmp + "/offsite/id_ed25519"):
                pub = offsite.ensure_key()
                self.assertTrue(pub.startswith("ssh-ed25519 "))
                self.assertEqual(stat.S_IMODE(os.stat(offsite.KEY).st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(os.stat(offsite.DIR).st_mode), 0o700)
                self.assertEqual(offsite.ensure_key(), pub)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

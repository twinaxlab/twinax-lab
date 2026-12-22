"""Move your labs here (movein_routes): the page's words turned into the importer's arguments (the password never in them),
the run as its own process (its progress, its result, its error, a stop), the file sent from the browser, admin only."""
import base64, json, os, subprocess, sys, tempfile, time, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
with patch("os.makedirs"):
    import core
import imagepaths
import movein_routes as M
from core import Fail

REAL_POPEN = subprocess.Popen


def ctx(role="admin", body=None):
    return core.Ctx({"username": "u1", "role": role, "tenant": 0, "lab": "/l.unl"}, "", {}, body or {}, None)


def fake(script):
    """Popen that runs `script` in place of the importer, with the same pipes and environment; the argv it was given is kept."""
    seen = {}
    def popen(argv, **kw):
        seen["argv"], seen["env"] = argv, kw.get("env")
        return REAL_POPEN([sys.executable, "-c", script], **kw)
    return popen, seen


def wait():
    end = time.time() + 20
    while M.state()["running"] and time.time() < end:
        time.sleep(0.05)
    return M.state()


class Words(unittest.TestCase):
    def test_a_server_with_its_password_given_in_the_environment_never_in_argv(self):
        args, env = M.argv_of({"server": "http://10.0.0.5:3080/", "user": "admin", "password": "s3cret", "project": "lab one"})
        self.assertEqual(args, ["--server", "http://10.0.0.5:3080", "--user", "admin", "--project", "lab one"])
        self.assertEqual(env, {"GNS3_PASSWORD": "s3cret"})
        self.assertNotIn("s3cret", " ".join(args))

    def test_bad_words_are_refused_with_a_sentence(self):
        for src, code in (({"server": "file:///etc/passwd"}, 400), ({"server": "http://h:3080", "user": "a\nb"}, 400),
                          ({"path": "relative/dir"}, 400), ({"path": "/no/such/project"}, 404), ({}, 400), ("x", 400),
                          ({"upload": "../../etc"}, 400), ({"upload": "0" * 32}, 404)):
            with self.subTest(src=src), self.assertRaises(Fail) as e:
                M.argv_of(src)
            self.assertEqual(e.exception.code, code)

    def test_bring_names_the_project_and_the_lab(self):
        with self.assertRaises(Fail):
            M.argv_of({"server": "http://h:3080"}, bring=True)                  # a server's project must be chosen
        args, _ = M.argv_of({"path": "/", "name": "Moved lab 1"}, bring=True)
        self.assertEqual(args, ["/", "--name", "Moved lab 1", "--do"])
        with self.assertRaises(Fail):
            M.argv_of({"path": "/", "name": "../x"}, bring=True)


class Run(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        for p in (patch.object(imagepaths, "IMAGES_ROOT", self.t.name), patch.object(core, "DATA", self.t.name)):
            p.start()                                                        # never the server's real run mark
            self.addCleanup(p.stop)
        self.addCleanup(lambda: (M.stop(), wait()))

    def test_a_list_gives_its_progress_and_its_result(self):
        popen, seen = fake("import sys,json; print('reading the project', file=sys.stderr); print(json.dumps({'devices': ['R1: iol x']}))")
        with patch.object(M.subprocess, "Popen", popen):
            M.start("list", {"server": "http://h:3080", "user": "admin", "password": "pw", "project": "p"})
            st = wait()
        self.assertEqual(st["result"], {"devices": ["R1: iol x"]})
        self.assertIn("reading the project", st["lines"])
        self.assertEqual(st["error"], "")
        self.assertEqual(seen["argv"][1:3], ["-m", "movein.gns3lab"])
        self.assertEqual(seen["env"]["GNS3_PASSWORD"], "pw")
        self.assertNotIn("pw", seen["argv"])

    def test_a_refusal_is_its_own_sentence_and_one_run_at_a_time(self):
        popen, _ = fake("import sys,time; time.sleep(0.5); print('not imported: another import is running', file=sys.stderr); sys.exit(1)")
        with patch.object(M.subprocess, "Popen", popen):
            M.start("list", {"path": "/"})
            with self.assertRaises(Fail) as e:
                M.start("list", {"path": "/"})
            self.assertEqual(e.exception.code, 409)
            st = wait()
        self.assertEqual(st["error"], "another import is running")
        self.assertIsNone(st["result"])

    def test_a_stop_ends_the_run_and_says_so(self):
        popen, _ = fake("import time; time.sleep(30)")
        with patch.object(M.subprocess, "Popen", popen):
            M.start("bring", {"path": "/"})
            M.stop()
            st = wait()
        self.assertFalse(st["running"])
        self.assertIn("stopped", st["error"])

    def test_a_file_sent_in_pieces_is_brought_then_removed_and_a_lab_path_is_given_to_open(self):
        data = os.urandom(3000)
        r = M.upload({"offset": 0, "data": base64.b64encode(data[:1000]).decode()})
        uid = r["id"]
        with self.assertRaises(Fail) as e:                                       # a piece out of order
            M.upload({"id": uid, "offset": 5, "data": base64.b64encode(b"x").decode()})
        self.assertEqual(e.exception.code, 409)
        r = M.upload({"id": uid, "offset": 1000, "data": base64.b64encode(data[1000:]).decode()})
        self.assertEqual(r["received"], 3000)
        with open(M._upload_file(uid), "rb") as f:
            self.assertEqual(f.read(), data)
        popen, seen = fake("import json; print(json.dumps({'lab': '/var/lib/twinax/labs/moved.unl'}))")     # core.LABS
        with patch.object(M.subprocess, "Popen", popen):
            M.start("bring", {"upload": uid})
            st = wait()
        self.assertEqual(seen["argv"][3:], [M._upload_file(uid), "--do"])
        self.assertEqual(st["result"]["open"], "/moved.unl")
        self.assertFalse(os.path.exists(M._upload_dir(uid)))

    def test_an_upload_never_fills_the_image_disk(self):
        r = M.upload({"offset": 0, "data": base64.b64encode(b"x").decode()})
        full = type("U", (), {"free": M.KEEP_FREE})()
        with patch.object(M.shutil, "disk_usage", lambda p: full), self.assertRaises(Fail) as e:
            M.upload({"id": r["id"], "offset": 1, "data": base64.b64encode(b"y").decode()})
        self.assertEqual(e.exception.code, 507)
        self.assertFalse(os.path.exists(M._upload_dir(r["id"])))

    def test_an_old_upload_nobody_brought_goes_a_day_later(self):
        old = M.upload({"offset": 0, "data": "eA=="})["id"]
        os.utime(M._upload_dir(old), (time.time() - M.UPLOAD_AGE - 5,) * 2)
        M.upload({"offset": 0, "data": "eA=="})
        self.assertFalse(os.path.exists(M._upload_dir(old)))

    def test_an_old_upload_goes_when_a_run_starts_but_never_the_one_it_reads(self):
        old, read = (M.upload({"offset": 0, "data": "eA=="})["id"] for _ in range(2))
        for u in (old, read):
            os.utime(M._upload_dir(u), (time.time() - M.UPLOAD_AGE - 5,) * 2)
        popen, _ = fake("pass")
        with patch.object(M.subprocess, "Popen", popen):
            M.start("list", {"upload": read})
            wait()
        self.assertFalse(os.path.exists(M._upload_dir(old)))
        self.assertTrue(os.path.exists(M._upload_dir(read)))

    def test_no_importer_sweep_takes_a_file_being_sent(self):
        from movein import gns3lab
        uid = M.upload({"offset": 0, "data": "eA=="})["id"]
        labs = os.path.join(self.t.name, "labs")
        os.makedirs(os.path.join(labs, ".import-x"))
        os.makedirs(os.path.join(self.t.name, ".import-y"))
        gns3lab.unimport(self.t.name, labs)                                  # a bring's own sweep, as it runs
        gns3lab.leftovers(self.t.name, labs)
        with patch.object(gns3lab.time, "time", lambda: time.time() + 7 * 3600):
            gns3lab.unstage(self.t.name)
        self.assertTrue(os.path.isfile(M._upload_file(uid)))
        self.assertFalse(os.path.exists(os.path.join(labs, ".import-x")) or os.path.exists(os.path.join(self.t.name, ".import-y")))
        with patch("os.makedirs"):
            import backup
        self.assertTrue(backup.staging(M._upload_file(uid)))                 # and never in a backup

    def test_bad_pieces_are_refused_with_a_sentence(self):
        for body in ({"offset": None, "data": "eA=="}, {"offset": 0, "data": 5}, "x", None, [1]):
            with self.subTest(body=body), self.assertRaises(Fail) as e:
                M.upload(body)
            self.assertEqual(e.exception.code, 400)
        with self.assertRaises(Fail):
            M.upload_cancel("x")

    def test_the_run_keeps_its_source_but_never_the_password(self):
        popen, _ = fake("pass")
        with patch.object(M.subprocess, "Popen", popen):
            M.start("list", {"server": "http://h:3080", "user": "admin", "password": "s3cret", "project": "p"})
            st = wait()
        self.assertEqual(st["source"], {"server": "http://h:3080", "user": "admin", "project": "p"})
        self.assertNotIn("s3cret", repr(st))

    def test_a_kill_that_is_not_our_stop_is_not_called_a_stop(self):
        popen, _ = fake("import os,signal; os.kill(os.getpid(), signal.SIGKILL)")
        with patch.object(M.subprocess, "Popen", popen):
            M.start("bring", {"path": "/"})
            st = wait()
        self.assertIn("killed (signal 9)", st["error"])
        self.assertNotIn("stopped", st["error"])

    def test_a_watcher_that_fails_never_blocks_the_next_run(self):
        popen, _ = fake("pass")
        with patch.object(M.subprocess, "Popen", popen), patch.object(M, "_ended", side_effect=RuntimeError("boom")):
            M.start("list", {"path": "/"})
            st = wait()
        self.assertFalse(st["running"])
        self.assertIn("run it again", st["error"])
        with patch.object(M.subprocess, "Popen", popen):
            M.start("list", {"path": "/"})                                     # not 409
            self.assertEqual(wait()["error"], "")


class Restart(unittest.TestCase):
    """A service restart: the importer is stopped and waited for; a run the stop cut is said at the next start, and what
    it left is swept."""
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.labs = os.path.join(self.t.name, "labs")
        os.makedirs(self.labs)
        for p in (patch.object(imagepaths, "IMAGES_ROOT", self.t.name), patch.object(imagepaths, "AGENT_LABS", self.labs),
                  patch.object(core, "DATA", self.t.name)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: (M.stop(), wait()))

    def test_a_stop_of_the_service_stops_the_importer_and_waits_for_it(self):
        popen, _ = fake("import signal,sys,time\nsignal.signal(signal.SIGTERM, lambda *a: sys.exit('not imported: it was stopped'))\ntime.sleep(30)")
        with patch.object(M.subprocess, "Popen", popen):
            M.start("bring", {"path": "/"})
            self.assertTrue(os.path.isfile(M._mark()))
            time.sleep(0.3)
            t0 = time.time()
            M.stop_for_exit()
            self.assertLess(time.time() - t0, 5)
            st = wait()
        self.assertEqual(st["error"], "it was stopped")
        self.assertFalse(os.path.exists(M._mark()))                           # ended in time: its watcher took the mark away

    def test_a_run_cut_by_a_restart_is_said_and_its_leftovers_go(self):
        dead = REAL_POPEN([sys.executable, "-c", "pass"])
        dead.wait()
        with open(M._mark(), "w") as f:
            json.dump({"kind": "bring", "started": 1, "pid": dead.pid}, f)
        staged, half = os.path.join(self.t.name, ".gns3-in-abc"), os.path.join(self.labs, ".import-lab")
        for d in (staged, half):
            os.makedirs(d)
        open(os.path.join(staged, ".lock"), "w").close()
        os.utime(staged, (time.time() - 120,) * 2)
        M.after_restart(delay=0)
        st = M.state()
        self.assertEqual((st["error"], st["kind"]), (M.CUT, "bring"))
        self.assertFalse(os.path.exists(staged) or os.path.exists(half))
        self.assertFalse(os.path.exists(M._mark()))
        M.after_restart(delay=0)                                              # no mark: nothing said again, nothing done
        self.assertEqual(M.state()["error"], M.CUT)

    def test_leftovers_of_a_running_import_stay(self):
        import fcntl
        from movein import gns3lab
        half = os.path.join(self.labs, ".import-lab")
        os.makedirs(half)
        with open(os.path.join(self.labs, ".import.lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            gns3lab.leftovers(self.t.name, self.labs)
            self.assertTrue(os.path.isdir(half))


class Load(unittest.TestCase):
    def test_loading_the_module_touches_no_run(self):
        """Only the service's start checks for a cut run (twinax.py): a test run on the server never stops a live import."""
        src = open(M.__file__).read()
        tail = src[src.rindex("R = core.EXTRA_ROUTES"):]
        self.assertNotIn("after_restart(", tail)
        self.assertNotIn("_sweep(", tail)
        here = open(os.path.join(os.path.dirname(M.__file__), "twinax.py")).read()
        self.assertIn("movein_routes.after_restart()", here)


class Admin(unittest.TestCase):
    def test_every_route_is_for_an_administrator(self):
        for (method, path), fn in core.EXTRA_ROUTES.items():
            if path.startswith("/admin/movein"):
                with self.subTest(path=path), self.assertRaises(Fail) as e:
                    fn(ctx(role="user"))
                self.assertEqual(e.exception.code, 403)


if __name__ == "__main__":
    unittest.main()

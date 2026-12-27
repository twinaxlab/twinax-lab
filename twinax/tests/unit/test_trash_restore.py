"""The Trash's Restore puts a lab back where it came from (folder and name), and the Home page reads everything it shows
from one deep overview (every folder, the Trash's size): one request per refresh instead of three."""
import contextlib, importlib.util, json, os, re, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
UNL = '<?xml version="1.0" encoding="UTF-8"?>\n<lab name="{n}" id="{i}"><topology><nodes/><networks/></topology></lab>\n'


class Restore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, "labs")
        self.data = os.path.join(self.tmp.name, "data")
        os.makedirs(self.dir)

        class Fail(Exception):
            def __init__(s, code, msg):
                super().__init__(msg)
                s.code = code

        core = types.ModuleType("core")
        core.EXTRA_ROUTES, core.Fail, core.LABS, core.DATA, core._labids = {}, Fail, self.dir, self.data, {"at": 99, "map": {}}
        core.eve = lambda path, cookie, method="GET": (os.remove(self.dir + path[len("/api/labs"):]), {"status": "success"})[1]
        live = types.SimpleNamespace(can_edit=lambda u: None, _cluster=lambda: None, clients_lock=threading.Lock(), clients={},
                                     verb_and_wait=lambda *a, **k: {}, need_known=lambda lab: None, end_starts=lambda *a: None)
        fakes = {"core": core, "live": live, "engine": types.SimpleNamespace(forget=lambda p: None, moving=contextlib.nullcontext, get=lambda p: types.SimpleNamespace(path=p)),
                 "store": types.ModuleType("store")}
        self.patch = patch.dict(sys.modules, fakes)
        self.patch.start()
        spec = importlib.util.spec_from_file_location("labs_restore_test", os.path.join(HERE, "..", "..", "labs.py"))
        self.labs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.labs)
        self.Fail = Fail

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def lab(self, path, lab_id):
        f = self.dir + path
        os.makedirs(os.path.dirname(f), exist_ok=True)
        open(f, "w").write(UNL.format(n=os.path.basename(path)[:-5], i=lab_id))

    def c(self, **body):
        return types.SimpleNamespace(user={}, body=body, cookie="x")

    def locked(self, home="/alice"):
        """The real policy, with one account locked to `home`."""
        spec = importlib.util.spec_from_file_location("policy", os.path.join(HERE, "..", "..", "policy.py"))
        m = types.ModuleType("core")
        m.DATA, m.EXTRA_ROUTES, m.TICKS, m.Fail = self.data, {}, [], self.Fail
        policy = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"core": m}):
            spec.loader.exec_module(policy)
        policy.rule = lambda u: {"role": "editor", "folder_lock": True, "home": home}
        return patch.dict(sys.modules, {"policy": policy})

    def ask(self, **q):
        return self.labs.r_overview(types.SimpleNamespace(user={"username": "alice", "folder": "/"}, q=q))

    def test_a_locked_account_opens_the_trash_and_sees_only_its_own_labs(self):
        """Look list rows 6 and 8: the Trash answered 403, and the list of labs opened one folder above the account's labs."""
        for p, i in (("/alice/a.yaml", "1"), ("/alice/stay.yaml", "2"), ("/bob/b.yaml", "3"), ("/Trash/old.yaml", "4")):
            self.lab(p, i)
        for p in ("/alice/a.yaml", "/bob/b.yaml"):
            self.labs.r_trash(self.c(path=p))
        with self.locked():
            got = self.ask(folder="/Trash")
            self.assertEqual([(x["path"], x["from"]) for x in got["labs"]], [("/Trash/a.yaml", "/alice/a.yaml")])
            self.assertTrue(got["partly"])
            top = self.ask(folder="/", deep="1")
            self.assertEqual((top["home"], top["trash"], [x["path"] for x in top["labs"]]), ("/alice", 1, ["/alice/stay.yaml"]))
            with self.assertRaises(self.Fail) as e:
                self.ask(folder="/bob")
            self.assertEqual(e.exception.code, 403)
            with self.assertRaises(self.Fail) as e:             # never half of it: nothing stopped, nothing deleted
                self.labs.r_empty_trash(types.SimpleNamespace(user={"username": "alice", "folder": "/"}, body={}, cookie="x"))
            self.assertEqual(e.exception.code, 403)
        self.assertEqual(len(os.listdir(self.dir + "/Trash")), 3)

    def test_the_whole_trash_for_everyone_else(self):
        self.lab("/bob/b.yaml", "3")
        self.labs.r_trash(self.c(path="/bob/b.yaml"))
        with self.locked(home="/"):                             # pinned to the whole tree
            got = self.ask(folder="/Trash")
        self.assertEqual((len(got["labs"]), "partly" in got), (1, False))

    def test_restore_returns_the_lab_to_its_folder_and_name(self):
        self.lab("/PFE/My lab.yaml", "id-1")
        self.lab("/Trash/My lab.yaml", "id-0")                 # the trash already holds a lab of that name
        t = self.labs.r_trash(self.c(path="/PFE/My lab.yaml"))["path"]
        self.assertEqual(t, "/Trash/My lab-2.yaml")
        trash = self.labs.overview("/Trash")["labs"]
        self.assertEqual({l["path"]: l["from"] for l in trash}, {"/Trash/My lab.yaml": None, "/Trash/My lab-2.yaml": "/PFE/My lab.yaml"})
        self.assertEqual(self.labs.r_restore(self.c(path=t)), {"path": "/PFE/My lab.yaml"})
        self.assertTrue(os.path.isfile(self.dir + "/PFE/My lab.yaml"))
        self.assertNotIn("id-1", self.labs.origins())       # remembered only while it is in the trash

    def test_restore_makes_the_folder_again_and_never_overwrites(self):
        self.lab("/A/B/x.yaml", "id-1")
        t = self.labs.r_trash(self.c(path="/A/B/x.yaml"))["path"]
        os.rmdir(self.dir + "/A/B")                            # the folder was removed after the lab went to the trash
        self.lab("/A/y.yaml", "id-2")
        self.assertEqual(self.labs.r_restore(self.c(path=t)), {"path": "/A/B/x.yaml"})
        self.lab("/A/y2.yaml", "id-3")
        t2 = self.labs.r_trash(self.c(path="/A/y.yaml"))["path"]
        self.lab("/A/y.yaml", "id-4")                           # a new lab took the old name meanwhile
        self.assertEqual(self.labs.r_restore(self.c(path=t2)), {"path": "/A/y-2.yaml"})
        self.assertTrue(os.path.isfile(self.dir + "/A/y.yaml"))

    def test_a_lab_trashed_before_origins_were_kept_goes_to_the_top(self):
        self.lab("/Trash/old.yaml", "id-9")
        self.assertEqual(self.labs.r_restore(self.c(path="/Trash/old.yaml")), {"path": "/old.yaml"})

    def test_a_lab_that_stays_in_the_older_format_goes_back_where_it_was(self):
        """Duet V-18: its way back was kept under a .yaml name it does not have: Restore put it in the top folder."""
        import labconvert
        for restore in (True, False):
            os.makedirs(self.dir + "/PFE", exist_ok=True)
            with open(self.dir + "/PFE/old.unl", "w") as f:
                f.write("not a lab")
            with patch.object(labconvert, "left", lambda p=None: "it is damaged" if p else {}), patch.object(self.labs, "known_id", lambda p: None):
                got = self.labs.r_trash(self.c(path="/PFE/old.unl"))["path"]
                self.assertEqual([x.get("from") for x in self.ask(folder="/Trash")["labs"]], ["/PFE/old.unl"])
                if restore:
                    self.assertEqual(self.labs.r_restore(self.c(path=got))["path"], "/PFE/old.unl")
                else:
                    self.labs.r_empty_trash(self.c())
            self.assertEqual(self.labs.origins(), {})

    def test_restore_refuses_a_lab_outside_the_trash(self):
        self.lab("/x.yaml", "id-1")
        with self.assertRaises(self.Fail):
            self.labs.r_restore(self.c(path="/x.yaml"))
        self.assertTrue(os.path.isfile(self.dir + "/x.yaml"))

    def test_emptying_the_trash_forgets_origins(self):
        self.lab("/a.yaml", "id-1")
        self.labs.r_trash(self.c(path="/a.yaml"))
        self.assertIn("/Trash/a.yaml", self.labs.origins())
        self.labs.r_empty_trash(self.c())
        self.assertEqual(self.labs.origins(), {})

    def slow(self, name, delay=0.05):
        """Widens the window in which two requests could interleave (the bug needed exactly this)."""
        real = getattr(self.labs, name) if hasattr(self.labs, name) else None
        def wait(*a, **k):
            time.sleep(delay)
            return real(*a, **k)
        setattr(self.labs, name, wait)

    def together(self, *calls):
        out, gate = [None] * len(calls), threading.Barrier(len(calls))
        def run(i, fn):
            gate.wait()
            try:
                out[i] = fn()
            except Exception as e:
                out[i] = e
        ts = [threading.Thread(target=run, args=(i, fn)) for i, fn in enumerate(calls)]
        [t.start() for t in ts]
        [t.join(10) for t in ts]
        return out

    def test_two_restores_at_once_keep_both_labs(self):
        """Audit 12-02 (critical): two trashed labs from the same path restored at once must end as two labs; they used
        to pick the same free name and the second overwrote the first, both trash files gone."""
        self.lab("/A/lab.yaml", "id-1")
        t1 = self.labs.r_trash(self.c(path="/A/lab.yaml"))["path"]
        self.lab("/A/lab.yaml", "id-2")
        t2 = self.labs.r_trash(self.c(path="/A/lab.yaml"))["path"]
        real = self.labs.labstore.text
        self.labs.labstore = types.SimpleNamespace(**{**vars(self.labs.labstore), "text": lambda t: (time.sleep(0.05), real(t))[1]})
        r = self.together(lambda: self.labs.r_restore(self.c(path=t1)), lambda: self.labs.r_restore(self.c(path=t2)))
        self.assertTrue(all(isinstance(x, dict) for x in r), r)
        self.assertEqual(sorted(x["path"] for x in r), ["/A/lab-2.yaml", "/A/lab.yaml"])
        ids = sorted(self.labs.labstore.tree(self.dir + x["path"]).getroot().get("id") for x in r)
        self.assertEqual(ids, ["id-1", "id-2"])                       # both labs, neither overwritten

    def test_two_trash_operations_at_once_keep_both_origins(self):
        """Audit 12-02: the origins file was read, changed and written without a lock; one of two trashes lost its way back."""
        self.lab("/A/one.yaml", "id-1")
        self.lab("/B/two.yaml", "id-2")
        self.slow("save_origins")
        r = self.together(lambda: self.labs.r_trash(self.c(path="/A/one.yaml")), lambda: self.labs.r_trash(self.c(path="/B/two.yaml")))
        self.assertTrue(all(isinstance(x, dict) for x in r), r)
        self.assertEqual(sorted(v["path"] for v in self.labs.origins().values()), ["/A/one.yaml", "/B/two.yaml"])
        self.assertEqual(self.labs.r_restore(self.c(path="/Trash/one.yaml")), {"path": "/A/one.yaml"})

    def test_a_failed_record_leaves_the_lab_where_it_was(self):
        self.lab("/A/x.yaml", "id-1")
        def broken(d):
            raise OSError("disk full")
        self.labs.save_origins = broken
        with self.assertRaises(OSError):
            self.labs.r_trash(self.c(path="/A/x.yaml"))
        self.assertTrue(os.path.isfile(self.dir + "/A/x.yaml"))
        self.assertFalse(os.path.exists(self.dir + "/Trash/x.yaml"))

    def test_restore_respects_the_folder_lock(self):
        """Audit 12-02: a Trash entry belongs to the folder it came from; a user locked to /alice cannot restore a lab
        of /bob, and nothing is read or moved."""
        self.lab("/bob/x.yaml", "id-1")
        t = self.labs.r_trash(self.c(path="/bob/x.yaml"))["path"]
        self.lab("/alice/y.yaml", "id-2")
        ty = self.labs.r_trash(self.c(path="/alice/y.yaml"))["path"]
        policy = types.SimpleNamespace(decide=lambda user, folder, tenant, method, path, body:
                                       (path.startswith("/api/labs/alice/"), "you can only use your own folder (/alice)"))
        alice = types.SimpleNamespace(user={"username": "alice", "folder": "/alice", "tenant": 2}, body={"path": t}, cookie="x")
        with patch.dict(sys.modules, {"policy": policy}):
            with self.assertRaises(self.Fail) as e:
                self.labs.r_restore(alice)
            self.assertEqual(e.exception.code, 403)
            self.assertTrue(os.path.isfile(self.dir + t))
            alice.body = {"path": ty}
            self.assertEqual(self.labs.r_restore(alice), {"path": "/alice/y.yaml"})

    def test_the_lab_file_routes_respect_the_folder_lock(self):
        """Review of audit M-14 (12-04): rename, move, clone and trash took any path; a user locked to /alice could move
        /bob's lab into their own folder. Each is refused and nothing moves."""
        self.lab("/bob/x.yaml", "id-1")
        policy = types.SimpleNamespace(decide=lambda user, folder, tenant, method, path, body:
                                       (path.startswith("/api/labs/alice/"), "you can only use your own folder (/alice)"))
        user = {"username": "alice", "folder": "/alice", "tenant": 2}
        calls = ((self.labs.r_move, {"path": "/bob/x.yaml", "folder": "/alice"}), (self.labs.r_rename, {"path": "/bob/x.yaml", "name": "y"}),
                 (self.labs.r_clone, {"path": "/bob/x.yaml"}), (self.labs.r_trash, {"path": "/bob/x.yaml"}))
        with patch.dict(sys.modules, {"policy": policy}):
            for fn, body in calls:
                with self.assertRaises(self.Fail) as e:
                    fn(types.SimpleNamespace(user=user, body=body, cookie="x"))
                self.assertEqual(e.exception.code, 403, fn.__name__)
        self.assertEqual(sorted(os.listdir(self.dir + "/bob")), ["x.yaml"])
        self.assertFalse(os.path.exists(self.dir + "/alice/x.yaml"))

    def test_a_path_with_dots_is_checked_as_it_is_used(self):
        """Round 2, item 3: "/alice/../bob" passed the check as a path under /alice and was then used as /bob."""
        self.lab("/alice/a.yaml", "id-3")
        os.makedirs(self.dir + "/bob", exist_ok=True)
        policy = types.SimpleNamespace(
            decide=lambda user, folder, tenant, method, path, body: (path.startswith("/api/labs/alice/"), "own folder only"),
            folder_ok=lambda user, folder, p: (p == "" or p == "/" or p.startswith("/alice"), "own folder only"),
            listing_filter=lambda user, folder: None)            # folder_ok alone judges here (the Home page asks both, ar20)
        user = {"username": "alice", "folder": "/alice", "tenant": 2}
        with patch.dict(sys.modules, {"policy": policy}):
            with self.assertRaises(self.Fail) as e:
                self.labs.r_move(types.SimpleNamespace(user=user, body={"path": "/alice/a.yaml", "folder": "/alice/../bob"}, cookie="x"))
            self.assertEqual(e.exception.code, 403)
            with self.assertRaises(self.Fail) as e:
                self.labs.r_overview(types.SimpleNamespace(user=user, q={"folder": "/alice/../bob"}, cookie="x"))
            self.assertEqual(e.exception.code, 403)
        self.assertTrue(os.path.isfile(self.dir + "/alice/a.yaml"))

    def eve_delete(self):
        """EVE-NG's delete: removes the file, or fails when it is not there (as EVE answers for a missing lab)."""
        def eve(path, cookie, method="GET"):
            f = self.dir + path[len("/api/labs"):]
            if not os.path.isfile(f):
                return {"status": "fail", "message": "lab not found"}
            time.sleep(0.02)
            os.remove(f)
            return {"status": "success"}
        self.labs.core.eve = eve
        self.forgot = []
        self.labs.forget_lab = lambda lab_id: self.forgot.append(lab_id)

    def test_a_restore_during_empty_trash_is_never_forgotten(self):
        """Review round 2: the other tab restores the lab right after Empty trash read it. EVE's delete then fails on a
        missing file, which used to count as deleted: the restored lab was forgotten (members drop it, wanted state and
        link values gone)."""
        self.eve_delete()
        self.lab("/A/x.yaml", "id-1")
        t = self.labs.r_trash(self.c(path="/A/x.yaml"))["path"]
        engine, done = self.labs.engine, []
        def forget_then_restore(p):                            # the other tab restores between the read and EVE's delete
            if p.endswith(t) and not done:
                done.append(1)
                self.labs.r_restore(self.c(path=t))
        self.labs.engine = types.SimpleNamespace(forget=forget_then_restore, moving=contextlib.nullcontext, get=engine.get)
        self.assertEqual(self.labs.r_empty_trash(self.c()), {"deleted": []})
        self.assertEqual(self.forgot, [])
        self.assertTrue(os.path.isfile(self.dir + "/A/x.yaml"))

    def test_empty_trash_and_restore_at_once_keep_the_restored_lab_whole(self):
        self.eve_delete()
        for i in range(4):
            self.lab(f"/A/l{i}.yaml", f"id-{i}")
            self.labs.r_trash(self.c(path=f"/A/l{i}.yaml"))
        restores = [lambda i=i: self.labs.r_restore(self.c(path=f"/Trash/l{i}.yaml")) for i in range(4)]
        r = self.together(lambda: self.labs.r_empty_trash(self.c()), *restores)
        deleted = set(r[0]["deleted"])
        for i, x in enumerate(r[1:]):
            if isinstance(x, dict):                            # restored: whole, and never forgotten
                self.assertTrue(os.path.isfile(self.dir + x["path"]), x)
                self.assertNotIn(f"id-{i}", self.forgot)
                self.assertNotIn(f"l{i}.yaml", deleted)
            else:                                              # deleted first: the restore says so, nothing half-done
                self.assertIn(f"l{i}.yaml", deleted)
                self.assertIn(f"id-{i}", self.forgot)
        self.assertEqual(sorted(self.forgot), sorted(f"id-{f[1]}" for f in deleted))

    def test_a_fresh_install_has_an_empty_trash(self):
        """Audit 12-02: no /Trash folder yet: the Trash view is empty, not "The labs could not be read"."""
        self.assertEqual(self.labs.overview("/Trash"), {"folder": "/Trash", "folders": [], "labs": []})
        with self.assertRaises(self.Fail):
            self.labs.overview("/nope")

    def test_one_odd_lab_never_empties_the_lab_list(self):
        """Final list 10: one lab whose network had visibility="true" (the import takes it): the list failed for everyone, and
        Trash, which reads the same summary, could not remove it."""
        self.lab("/good.yaml", "id-1")
        bad = ('<lab name="b" id="id-2"><topology><nodes><node id="1" name="R" type="qemu"><interface id="0" name="e0" type="ethernet" '
               'network_id="1"/><interface id="1" name="e1" type="ethernet" network_id="1"/></node></nodes>'
               '<networks><network id="1" type="bridge" name="n" visibility="%s"/></networks></topology></lab>')
        for odd, shown in (("true", True), ("", False), ("1.0", True), ("0.0", False), (" 0", False), ("9" * 5000, True), ("nan", True), ("0", False)):
            with self.subTest(odd=odd[:9]):
                with open(self.dir + "/b.yaml", "w") as f:
                    f.write(bad % odd)
                self.labs._thumbs.clear()
                got = {l["path"]: l for l in self.labs.overview("/", True)["labs"]}
                self.assertEqual((sorted(got), got["/b.yaml"]["id"], got["/b.yaml"]["nodes"]), (["/b.yaml", "/good.yaml"], "id-2", 1))
                self.assertEqual(bool(got["/b.yaml"]["thumb"]["nets"]), shown)                  # as the canvas draws it
                self.assertEqual(self.labs.r_trash(self.c(path="/b.yaml")), {"path": "/Trash/b.yaml"})
                os.remove(self.dir + "/Trash/b.yaml")

    def test_deep_overview_fills_home_in_one_answer(self):
        for p, i in (("/a.yaml", "1"), ("/F/b.yaml", "2"), ("/F/G H/c.yaml", "3"), ("/Trash/d.yaml", "4"), ("/Trashy/e.yaml", "5")):
            self.lab(p, i)
        os.makedirs(self.dir + "/.hidden")
        o = self.labs.overview("/", deep=True)
        self.assertEqual(sorted(l["path"] for l in o["labs"]), ["/F/G H/c.yaml", "/F/b.yaml", "/Trashy/e.yaml", "/a.yaml"])
        self.assertEqual(sorted(o["tree"]), ["/F", "/F/G H", "/Trashy"])   # every folder, never the Trash or a hidden one
        self.assertEqual(o["trash"], 1)
        self.assertNotIn("tree", self.labs.overview("/"))                   # the plain listing is unchanged


if __name__ == "__main__":
    unittest.main()

"""One writer per name (audit 12-08): the check "is the name free?" and the write are one critical section. Two requests
for one free lab name, a name taken between a call's look and its write, a ZIP that names a lab that is there, the first
open of a lab without an id, a rename under the live engine: nothing that is there is ever replaced, and no call is told
"done" for a lab another call owns."""
import io, os, shutil, sys, tempfile, threading, time, unittest, zipfile
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import engine, labstore, onewriter, unl
from test_eveapi_api import Base, api
import test_trash_restore as tr
UNL = tr.UNL

A, B = "11111111-2222-4333-8444-555555555555", "99999999-2222-4333-8444-555555555555"


def text_of(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class Helper(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.f = lambda n: os.path.join(self.dir, n)
        for n, t in (("tmp", "new"), ("there", "old")):
            with open(self.f(n), "w") as h:
                h.write(t)

    def test_a_new_name_is_never_taken_from_a_file_that_is_there(self):
        with self.assertRaises(FileExistsError):
            onewriter.publish(self.f("tmp"), self.f("there"), new=True)
        self.assertEqual((text_of(self.f("there")), os.path.exists(self.f("tmp"))), ("old", False))

    def test_publish_replaces_or_creates(self):
        onewriter.publish(self.f("tmp"), self.f("there"))
        self.assertEqual((text_of(self.f("there")), os.listdir(self.dir)), ("new", ["there"]))
        with open(self.f("t2"), "w") as h:
            h.write("x")
        onewriter.publish(self.f("t2"), self.f("fresh"), new=True)
        self.assertEqual(sorted(os.listdir(self.dir)), ["fresh", "there"])

    def test_rename_never_replaces(self):
        with self.assertRaises(FileExistsError):
            onewriter.rename_new(self.f("tmp"), self.f("there"))
        self.assertEqual((text_of(self.f("there")), text_of(self.f("tmp"))), ("old", "new"))
        onewriter.rename_new(self.f("tmp"), self.f("moved"))
        self.assertEqual(sorted(os.listdir(self.dir)), ["moved", "there"])
        self.assertEqual(os.stat(self.f("moved")).st_nlink, 1)      # one step in the kernel: never under two names (helper, part 3)
        self.assertIsNotNone(onewriter._renameat2)                  # glibc 2.28+ on every machine twinax runs on

    def test_many_writers_one_name_one_winner(self):
        won, gate = [], threading.Barrier(8)

        def writer(i):
            tmp = self.f(f"w{i}")
            with open(tmp, "w") as h:
                h.write(str(i))
            gate.wait()
            try:
                onewriter.publish(tmp, self.f("one"), new=True)
                won.append(i)
            except FileExistsError:
                pass
        ts = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(won), 1)
        self.assertEqual(text_of(self.f("one")), str(won[0]))
        self.assertEqual(sorted(os.listdir(self.dir)), ["one", "there", "tmp"])


class Api(Base):
    def setUp(self):
        super().setUp()
        self.admin()
        self.file = lambda n: os.path.join(self.labs, n)

    def blind_once(self, name):
        """The API's look "is `name` there?" answers no once: what a call sees when another call takes the name just after."""
        real, seen = self.be.store.exists, []

        def exists(rel):
            if rel == name and not seen:
                seen.append(1)
                return False
            return real(rel)
        p = patch.object(self.be.store, "exists", exists)
        p.start()
        self.addCleanup(p.stop)

    def test_two_creations_of_one_name_at_once_one_is_refused(self):
        out, gate = [], threading.Barrier(6)

        def go():
            gate.wait()
            out.append(self.ask("POST", "/api/labs", {"path": "/", "name": "same", "version": "1"})[0])
        ts = [threading.Thread(target=go) for _ in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(out), [200] + [400] * 5)
        self.assertEqual(os.listdir(self.labs), ["same.yaml"])

    def test_create_onto_a_name_taken_since_its_look_keeps_the_first_lab(self):
        self.lab("a", UNL.format(n="a", i=A))
        self.blind_once("/a.unl")
        st, d, _ = self.ask("POST", "/api/labs", {"path": "/", "name": "a"})
        self.assertEqual((st, d["message"]), (400, "Lab already exists (60016)."))
        self.assertIn(A, text_of(self.file("a.yaml")))
        self.assertEqual(os.listdir(self.labs), ["a.yaml"])

    def test_clone_onto_a_name_taken_since_its_look_keeps_that_lab(self):
        self.lab("src", UNL.format(n="src", i=A))
        self.lab("copy", UNL.format(n="copy", i=B))
        self.blind_once("/copy.unl")
        st, d, _ = self.ask("POST", "/api/labs", {"source": "/src.unl", "name": "copy"})
        self.assertEqual((st, d["message"]), (400, "Failed to clone the lab (60037)."))
        self.assertIn(B, text_of(self.file("copy.yaml")))

    def test_rename_and_move_never_replace_a_lab(self):
        os.makedirs(self.file("f"))
        for n, i in (("a", A), ("b", B), ("f/a", B)):
            self.lab(n, UNL.format(n=os.path.basename(n), i=i))
        for look in (False, True):                      # refused at the look, and when the name is taken just after it
            if look:
                self.blind_once("/b.unl")
            self.assertEqual(self.ask("PUT", "/api/labs/a.unl", {"name": "b"})[1]["message"], "Lab already exists (20039).")
            self.assertEqual((A in text_of(self.file("a.yaml")), B in text_of(self.file("b.yaml"))), (True, True))
            self.assertIn('name="a"', text_of(self.file("a.yaml")))          # and the lab kept its own name inside
        self.blind_once("/f/a.unl")
        self.assertEqual(self.ask("PUT", "/api/labs/a.unl/move", {"path": "/f"})[1]["message"], "Lab already exists (60016).")
        self.assertEqual((A in text_of(self.file("a.yaml")), B in text_of(self.file("f/a.yaml"))), (True, True))
        self.assertEqual(self.ask("PUT", "/api/labs/a.unl/move", {"path": "/"})[1]["message"], "Lab already exists (60016).")

    def test_rename_and_move_still_work(self):
        os.makedirs(self.file("f"))
        self.lab("a", UNL.format(n="a", i=A))
        self.assertEqual(self.ask("PUT", "/api/labs/a.unl", {"name": "b", "author": "me"})[0], 200)
        self.assertEqual(os.listdir(self.labs).count("b.yaml"), 1)
        t = text_of(self.file("b.yaml"))
        self.assertTrue(A in t and "name: b\n" in t and "author: me\n" in t)
        self.assertEqual(self.ask("PUT", "/api/labs/b.unl/move", {"path": "/f"})[0], 200)
        self.assertEqual((sorted(os.listdir(self.labs)), os.listdir(self.file("f"))), (["f"], ["b.yaml"]))

    def upload(self, members, path="/"):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, text in members:
                z.writestr(name, text)
        b = "xxBOUNDxx"
        raw = (f'--{b}\r\nContent-Disposition: form-data; name="path"\r\n\r\n{path}\r\n--{b}\r\nContent-Disposition: form-data; name="file"; '
               f'filename="l.zip"\r\nContent-Type: application/zip\r\n\r\n').encode() + buf.getvalue() + f"\r\n--{b}--\r\n".encode()
        return self.ask("POST", "/api/import", raw=raw, headers={"content-type": f"multipart/form-data; boundary={b}"})

    def test_import_never_replaces_a_lab_that_is_there(self):
        self.lab("a", UNL.format(n="a", i=A))
        before = text_of(self.file("a.yaml"))
        node = '<lab name="a" id="{i}"><topology><nodes><node id="1" name="R" type="qemu" template="vios" uuid="{i}"/></nodes></topology></lab>'
        self.assertEqual(self.upload([("a.unl", node.format(i=A)), ("new.unl", UNL.format(n="new", i=B))])[0], 200)
        self.assertEqual(sorted(os.listdir(self.labs)), ["a-2.yaml", "a.yaml", "new.yaml"])
        self.assertEqual(text_of(self.file("a.yaml")), before)
        second = labstore.tree(self.file("a-2.yaml")).getroot()
        self.assertEqual(second.get("name"), "a-2")
        self.assertNotIn(A, (second.get("id"), second.find(".//node").get("uuid")))     # a lab of its own, not a twin
        self.assertIn(B, text_of(self.file("new.yaml")))                                  # one whose name was free is as sent

    def test_import_with_one_name_twice_is_refused_whole(self):
        st, d, _ = self.upload([("x.unl", UNL.format(n="x", i=A)), ("x.unl", UNL.format(n="x", i=B)), ("y.unl", UNL.format(n="y", i=B))])
        self.assertEqual((st, d["message"], os.listdir(self.labs)), (400, "Cannot import UNeTLab file (80079).", []))

    def test_import_that_fails_half_way_leaves_nothing_of_itself(self):
        self.lab("keep", UNL.format(n="keep", i=A))
        real, n = self.be.store.add, []

        def add(rel, tree):
            n.append(rel)
            if len(n) == 2:
                raise OSError("disk full")
            return real(rel, tree)
        with patch.object(self.be.store, "add", add):
            st, _, _ = self.upload([("one.unl", UNL.format(n="one", i=B)), ("two.unl", UNL.format(n="two", i=B))])
        self.assertEqual((st, os.listdir(self.labs)), (400, ["keep.yaml"]))

    def test_first_open_gives_the_id_to_the_file_as_it_is_under_the_hold(self):
        """Two openers of a lab without an id: the second one's write was its older copy (audit B03), which undid an edit
        made in between and changed the id again."""
        self.lab("a", '<lab name="a" version="1"></lab>')
        real = self.be.store.writing
        import contextlib

        @contextlib.contextmanager
        def writing(rel, *a, **k):
            with real(rel, *a, **k) as free:               # the first opener got there first: its id, and an edit after it
                with open(self.file("a.yaml"), "w") as f:
                    f.write(f'<lab name="a" id="{A}" version="1" author="edited"></lab>')
                yield free
        with patch.object(self.be.store, "writing", writing):
            st, d, _ = self.ask("GET", "/api/labs/a.unl")
        t = text_of(self.file("a.yaml"))
        self.assertEqual((st, d["data"]["id"], d["data"]["author"]), (200, A, "edited"))
        self.assertTrue(A in t and 'author="edited"' in t)

    def test_first_open_still_gives_an_id_once(self):
        self.lab("a", '<lab name="a" version="1"></lab>')
        first = self.ask("GET", "/api/labs/a.unl")[1]["data"]["id"]
        self.assertEqual(self.ask("GET", "/api/labs/a.unl")[1]["data"]["id"], first)
        self.assertIn(first, text_of(self.file("a.yaml")))


class AppRoutes(unittest.TestCase):
    """The app's own routes (labs.py): a move, a clone and a folder delete."""
    setUp, tearDown, lab, c = tr.Restore.setUp, tr.Restore.tearDown, tr.Restore.lab, tr.Restore.c

    def test_move_onto_a_name_taken_since_its_look_is_refused(self):
        self.lab("/a.yaml", A)
        self.lab("/f/a.yaml", B)
        dst, real, seen = self.dir + "/f/a.yaml", os.path.exists, []

        def exists(p):
            if p == dst and not seen:
                seen.append(1)
                return False
            return real(p)
        with patch.object(self.labs.os.path, "exists", exists), patch.object(self.labs, "need_stopped", lambda p: None):
            with self.assertRaises(self.Fail) as e:
                self.labs.move_to(self.dir + "/a.yaml", "/f", "a")
        self.assertEqual(e.exception.code, 409)
        self.assertEqual((A in text_of(self.dir + "/a.yaml"), B in text_of(dst)), (True, True))
        self.assertEqual(sorted(os.listdir(self.dir + "/f")), ["a.yaml"])            # no temporary file left behind

    def test_move_and_rename_in_place_still_work(self):
        self.lab("/a.yaml", A)
        os.makedirs(self.dir + "/f")
        with patch.object(self.labs, "need_stopped", lambda p: None):
            self.assertEqual(self.labs.move_to(self.dir + "/a.yaml", "/f", "b"), "/f/b.yaml")
            self.assertEqual(self.labs.move_to(self.dir + "/f/b.yaml", "/f", "b"), "/f/b.yaml")
        self.assertEqual((os.listdir(self.dir), os.listdir(self.dir + "/f")), (["f"], ["b.yaml"]))
        self.assertIn("name: b\n", text_of(self.dir + "/f/b.yaml"))

    def test_an_edit_beside_a_rename_a_move_a_trash_or_a_restore_never_brings_the_old_file_back(self):
        """Final list 7: an edit of another tab between the lab's last save and its file's removal opened the lab again: 50 ms
        later it was saved back under its old name, two labs with one id, and the renamed one lacked the edit."""
        self.labs.engine = engine
        self.addCleanup(engine.forget_all)
        move = lambda p: self.labs.move_to(p, "/", "new")
        trash = lambda p: self.labs.r_trash(self.c(path=p[len(self.dir):]))["path"]
        back = lambda p: self.labs.r_restore(self.c(path=p[len(self.dir):]))["path"]
        for what, at, go in (("rename", "/a.yaml", move), ("trash", "/b.yaml", trash), ("restore", "/Trash/c.yaml", back)):
            for open_before in (True, False):
                with self.subTest(what=what, open_before=open_before), patch.object(self.labs, "need_stopped", lambda p: None), \
                     patch.object(self.labs, "allowed", lambda *a: None), patch.object(self.labs, "stop_devices", lambda p: None):
                    engine.forget_all()
                    shutil.rmtree(self.dir)
                    self.lab(at, A)
                    p, said = self.dir + at, []
                    lab = engine.get(p) if open_before else None

                    def edit():
                        try:
                            (lab or engine.get(p)).apply({"op": "add_network", "type": "bridge", "name": "late", "left": 1, "top": 1}, "bob")
                            said.append("accepted")
                        except (unl.OpError, FileNotFoundError):
                            said.append("refused")
                    tab = threading.Thread(target=edit)
                    real = self.labs.install_new if what != "rename" else self.labs.write_lab

                    def slow(*a, **k):                        # the edit comes when the new file is about to be written
                        tab.start()
                        tab.join(0.3)
                        return real(*a, **k)
                    with patch.object(self.labs, real.__name__, slow):
                        new = go(p)
                    tab.join(10)
                    engine.flush_all()
                    found = [os.path.join(d, f) for d, _, fs in os.walk(self.dir) for f in fs if f.endswith(".yaml")]
                    self.assertEqual(found, [self.dir + new])
                    self.assertEqual("late" in text_of(self.dir + new), said == ["accepted"], said)

    def test_a_move_takes_the_edits_not_saved_yet_with_it(self):
        self.labs.engine = engine
        self.addCleanup(engine.forget_all)
        self.lab("/a.yaml", A)
        engine.get(self.dir + "/a.yaml").apply({"op": "add_network", "type": "bridge", "name": "just-now", "left": 1, "top": 1}, "bob")
        with patch.object(self.labs, "need_stopped", lambda p: None):
            self.labs.move_to(self.dir + "/a.yaml", "/", "b")
            self.assertIn("just-now", text_of(self.dir + "/b.yaml"))
            lab = engine.get(self.dir + "/b.yaml")                  # in place: still the same open lab, edited further
            self.labs.move_to(self.dir + "/b.yaml", "/", "b")
            self.assertIs(engine.get(self.dir + "/b.yaml"), lab)
            lab.apply({"op": "add_network", "type": "bridge", "name": "after", "left": 1, "top": 1}, "bob")
            engine.flush_all()
        self.assertIn("after", text_of(self.dir + "/b.yaml"))
        self.assertEqual(os.listdir(self.dir), ["b.yaml"])

    def test_clone_onto_a_name_taken_since_its_look_takes_the_next(self):
        self.lab("/a.yaml", A)
        self.lab("/a-copy.yaml", B)
        with patch.object(self.labs, "free_name", lambda folder, base: base), \
             patch.object(self.labs, "allowed", lambda *a: None), patch.object(self.labs, "_day0_follow", lambda *a: {}):
            self.labs.engine.get = lambda p: __import__("types").SimpleNamespace(flush=lambda: None)
            beside = __import__("types").SimpleNamespace(beside=lambda *a: {}, put=lambda *a: {})       # test_labfile.py
            with patch.dict(sys.modules, {"labfile": beside}):
                out = self.labs.r_clone(self.c(path="/a.yaml"))
        self.assertEqual(out["path"], "/a-copy-2.yaml")
        self.assertIn(B, text_of(self.dir + "/a-copy.yaml"))
        self.assertIn("name: a-copy-2\n", text_of(self.dir + "/a-copy-2.yaml"))

    def test_the_apps_names_follow_the_lab_apis_rule(self):
        """Duet's round 3, B1-10's sibling: the app's own routes made ".x" (never listed) and a folder " x "."""
        with patch.object(self.labs, "allowed", lambda *a: None):
            for bad in (".x", "..", ".", " "):
                with self.assertRaises(self.Fail):
                    self.labs.check_name(bad)
                with self.assertRaises(self.Fail):
                    self.labs.r_folder(self.c(path="/" + bad))
            self.assertEqual(self.labs.r_folder(self.c(path="/ x ")), {"path": "/x"})
            self.assertEqual(self.labs.r_folder(self.c(path="/x/v1.2/")), {"path": "/x/v1.2"})
        self.assertEqual((os.listdir(self.dir), os.listdir(self.dir + "/x")), (["x"], ["v1.2"]))

    def test_a_folder_with_a_yaml_lab_is_not_deleted(self):
        os.makedirs(self.dir + "/f/sub")
        with open(self.dir + "/f/sub/lab.yaml", "w") as f:
            f.write("# twinax lab\n")
        with patch.object(self.labs, "allowed", lambda *a: None):
            with self.assertRaises(self.Fail) as e:
                self.labs.r_folder_delete(self.c(path="/f"))
            self.assertEqual((e.exception.code, os.path.isfile(self.dir + "/f/sub/lab.yaml")), (409, True))
            os.remove(self.dir + "/f/sub/lab.yaml")
            self.assertEqual(self.labs.r_folder_delete(self.c(path="/f")), {"deleted": "/f"})

    def test_a_lab_made_while_a_folder_is_deleted_or_a_part_it_cannot_read_keeps_the_folder(self):
        """Final review 12-09, C23: "is it empty" then rmtree, two steps: a lab created in between went with the folder,
        and a subfolder the walk could not read was skipped. Now set aside first, then looked at, then removed."""
        import labswap
        os.makedirs(self.dir + "/g/sub")
        with patch.object(self.labs, "allowed", lambda *a: None):
            if os.geteuid() != 0:                           # root reads a mode-000 folder: that case needs a plain user
                os.chmod(self.dir + "/g/sub", 0)
                try:
                    with self.assertRaises(self.Fail) as e:
                        self.labs.r_folder_delete(self.c(path="/g"))
                    self.assertEqual(e.exception.code, 409)
                finally:
                    os.chmod(self.dir + "/g/sub", 0o755)
            self.assertTrue(os.path.isdir(self.dir + "/g/sub"))                     # put back as it was
            self.assertEqual([x for x in os.listdir(self.dir) if ".deleting-" in x], [])
            # set aside: a create into the old name now makes a new folder, never a file inside the one being removed
            orig = labswap.os.rename
            def rename(a, b):
                orig(a, b)
                if ".deleting-" in b:
                    os.makedirs(self.dir + "/g")
                    open(self.dir + "/g/new.yaml", "w").close()
            with patch.object(labswap.os, "rename", rename):
                self.assertEqual(self.labs.r_folder_delete(self.c(path="/g")), {"deleted": "/g"})
            self.assertTrue(os.path.isfile(self.dir + "/g/new.yaml"))

    def test_a_folder_with_labs_is_refused_untouched_and_a_refused_delete_never_hides_its_labs(self):
        """Recheck F3 (12-09): the folder was renamed aside before it was known to hold labs: a lab's delayed save found
        its folder gone and dropped its edits; and when the name was taken meanwhile, the rename back failed and the labs
        stayed in the hidden folder the lab list skips."""
        import labswap
        os.makedirs(self.dir + "/h")
        open(self.dir + "/h/a.yaml", "w").close()
        renames = []
        orig = labswap.os.rename
        with patch.object(labswap.os, "rename", lambda a, b: (renames.append(b), orig(a, b))):
            self.assertIn("it still has labs (a)", labswap.remove_folder(self.dir + "/h"))
        self.assertEqual((renames, os.path.isfile(self.dir + "/h/a.yaml")), ([], True))          # never moved
        os.remove(self.dir + "/h/a.yaml")
        def rename(a, b):                                    # a lab made in it, and its name taken, while it is set aside
            orig(a, b)
            if ".deleting-" in b:
                open(b + "/b.yaml", "w").close()
                os.makedirs(self.dir + "/h")
                open(self.dir + "/h/c.yaml", "w").close()
        with patch.object(labswap.os, "rename", rename):
            self.assertIn("it still has labs (b)", labswap.remove_folder(self.dir + "/h"))
        self.assertEqual(sorted(os.listdir(self.dir + "/h")), ["b.yaml", "c.yaml"])              # both labs in the folder
        self.assertEqual([x for x in os.listdir(self.dir) if x.startswith(".h.")], [])


class Converter(unittest.TestCase):
    def test_a_yaml_lab_is_never_written_over_one_made_meanwhile(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        src, dst = os.path.join(d, "a.unl"), os.path.join(d, "a.yaml")
        with open(src, "w") as f:
            f.write(UNL.format(n="a", i=A))
        with open(dst, "w") as f:
            f.write("someone else's lab\n")
        with patch.object(labstore.os.path, "exists", lambda p: False):          # its look says free; the write decides
            with self.assertRaises(FileExistsError):
                labstore.convert_unl(src, dst)
        self.assertEqual((text_of(dst), sorted(os.listdir(d))), ("someone else's lab\n", ["a.unl", "a.yaml"]))
        os.remove(dst)
        self.assertEqual(labstore.convert_unl(src, dst), [])


class Engine(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "lab.yaml")
        shutil.copy(os.path.join(HERE, "fixtures", "sample.unl"), self.path)
        engine.forget_all()
        self.addCleanup(engine.forget_all)
        self.lab = engine.get(self.path)

    def test_a_lab_renamed_by_an_api_write_is_never_saved_back_under_its_old_name(self):
        """Audit M18: the lab's unsaved edit was saved after the rename, which made the old file again, same id."""
        new = os.path.join(self.dir, "new.yaml")
        with engine.eve_writing(self.path):
            self.lab.apply({"op": "move", "node": 1, "left": 777, "top": 1}, "admin")     # an edit in that very instant
            os.rename(self.path, new)
        engine.flush_all()
        with self.assertRaises(unl.OpError):                  # an edit that held the lab since before the rename (final list 7)
            self.lab.apply({"op": "move", "node": 1, "left": 779, "top": 1}, "admin")
        engine.flush_all()
        self.lab.flush()
        self.assertEqual(os.listdir(self.dir), ["new.yaml"])
        self.assertIsNot(engine.get(new), self.lab)
        self.assertNotIn(self.path, engine._labs)

    def test_a_lab_let_go_takes_no_edit_and_saves_nothing(self):
        """Final list 7, the API's renames: they let the lab go first; an edit that held it then came back under the old name."""
        engine.forget(self.path)
        os.remove(self.path)
        with self.assertRaises(unl.OpError):
            self.lab.apply({"op": "move", "node": 1, "left": 5, "top": 1}, "admin")
        self.lab.flush()
        self.assertEqual(os.listdir(self.dir), [])

    def test_a_move_waits_for_an_api_write_of_the_same_lab(self):
        api = engine.eve_writing(self.path)
        api.__enter__()
        t = threading.Timer(0.3, api.__exit__, (None, None, None))
        t.start()
        with engine.moving(self.path):
            self.assertFalse(engine._eve_busy.get(self.path))
            later = threading.Thread(target=lambda: engine.eve_writing(self.path).__enter__())
            later.start()
            later.join(0.2)
            self.assertFalse(engine._eve_busy.get(self.path))      # and one that comes meanwhile waits for the move
        later.join(5)
        engine._eve_over(self.path)

    def test_a_lab_that_cannot_be_saved_is_not_moved_and_stays_open(self):
        self.lab.apply({"op": "move", "node": 1, "left": 780, "top": 1}, "admin")
        t = time.monotonic()
        with patch.object(engine.os, "replace", side_effect=OSError(28, "No space left on device")), self.assertRaises(OSError):
            with engine.moving(self.path):
                self.fail("moved without its edit")
        self.assertLess(time.monotonic() - t, 5)                   # said at once, not after a wait
        self.assertIs(engine.get(self.path), self.lab)
        self.lab.flush()
        self.assertEqual(unl.view(labstore.tree(self.path))["nodes"][1]["left"], 780)

    def test_an_api_write_of_a_lab_not_open_is_counted_in_the_step_that_looks(self):
        """A move that opens the lab just after that look must see the write, or both go on at once."""
        engine.forget_all()
        real, seen = engine._mod_lock, []

        class Looked:
            def __enter__(s):
                real.acquire()

            def __exit__(s, *a):
                seen.append(engine._eve_busy.get(self.path))
                real.release()
        with patch.object(engine, "_mod_lock", Looked()), engine.eve_writing(self.path):
            pass
        self.assertEqual((seen[0], engine._eve_busy.get(self.path)), (1, None))

    def test_an_api_write_in_place_still_keeps_the_edit_made_meanwhile(self):
        with engine.eve_writing(self.path):
            self.lab.apply({"op": "move", "node": 1, "left": 778, "top": 1}, "admin")
        engine.flush_all()
        self.assertEqual(unl.view(labstore.tree(self.path))["nodes"][1]["left"], 778)


if __name__ == "__main__":
    unittest.main()

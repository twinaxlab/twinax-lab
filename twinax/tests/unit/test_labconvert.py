"""Labs of the older format become YAML with nothing lost, whatever cuts the run; the undo brings them back whole."""
import json, os, pathlib, shutil, sys, tempfile, unittest
from unittest.mock import patch

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parent)]
import labconvert, labcorpus, labpath, labstore


class Killed(BaseException):
    pass


class Convert(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root, self.kept = t.name + "/labs", t.name + "/data/labs-unl"
        os.makedirs(self.root + "/a/b")
        labconvert._left.clear()
        self.case = max(labcorpus.cases(), key=lambda p: p.stat().st_size)

    def put(self, rel="/a/b/one.unl", src=None):
        shutil.copy2(src or self.case, self.root + rel)
        os.utime(self.root + rel, (1_700_000_000, 1_700_000_000))
        return self.root + rel

    def files(self, top):
        return sorted(os.path.relpath(os.path.join(d, f), top) for d, _, fs in os.walk(top) for f in fs)

    def whole(self, yaml, src):
        self.assertEqual([], labstore.lost_between(labstore.tree(src), labstore.tree(yaml)))

    def test_every_lab_of_the_corpus_is_carried_whole_and_its_older_file_kept(self):
        for i, c in enumerate(labcorpus.cases()):
            self.put(f"/a/{i}.unl", c)
        made = labconvert.sweep(self.root, self.kept)
        self.assertEqual(len(labcorpus.cases()), len(made), labconvert.left())
        for i, c in enumerate(labcorpus.cases()):
            self.whole(f"{self.root}/a/{i}.yaml", c)
            self.assertEqual(c.read_bytes(), pathlib.Path(f"{self.kept}/a/{i}.unl").read_bytes())
            self.assertEqual(1_700_000_000, int(os.path.getmtime(f"{self.root}/a/{i}.yaml")), "its date is the lab's own")
        self.assertEqual([], [f for f in self.files(self.root) if not f.endswith(".yaml")])
        self.assertEqual([], labconvert.sweep(self.root, self.kept), "a second run has nothing to do")

    def test_a_run_cut_at_any_point_is_finished_by_the_next(self):
        cuts = [(labstore, "convert_unl"), (labstore, "lost_between"), (labconvert, "_own_like"), (labconvert.os, "utime"),
                (labconvert.durable, "_named"), (labconvert.shutil, "copy2"), (labconvert.os, "link"), (labconvert.os, "remove")]
        for mod, fn in cuts:
            for before in (True, False):
                with self.subTest(cut=fn, before=before):
                    shutil.rmtree(self.root), shutil.rmtree(self.kept, ignore_errors=True)
                    os.makedirs(self.root + "/a/b")
                    self.put()
                    real = getattr(mod, fn)

                    def cut(*a, **k):
                        if not before:
                            real(*a, **k)
                        raise Killed()
                    with patch.object(mod, fn, cut):
                        try:
                            labconvert.sweep(self.root, self.kept)
                        except Killed:
                            pass
                    labconvert._left.clear()
                    labconvert.sweep(self.root, self.kept)
                    self.assertEqual(["a/b/one.yaml"], [f for f in self.files(self.root) if not os.path.basename(f).startswith(".")])
                    self.whole(self.root + "/a/b/one.yaml", self.case)
                    self.assertEqual(self.case.read_bytes(), pathlib.Path(self.kept + "/a/b/one.unl").read_bytes())

    def test_an_edit_made_since_is_the_lab_and_the_older_file_is_kept(self):
        src = self.put()
        labconvert.sweep(self.root, self.kept)
        now = self.root + "/a/b/one.yaml"
        lab = labstore.read(now)
        lab.tree.getroot().set("author", "someone since")
        labstore.write(lab, now)
        shutil.copy2(self.case, src)                              # the same lab's older file put there again
        labconvert.sweep(self.root, self.kept)
        self.assertEqual("someone since", labstore.tree(now).getroot().get("author"))
        self.assertFalse(os.path.exists(src))

    def test_what_cannot_be_carried_stays_and_is_named(self):
        bad, beside = self.root + "/a/bad.unl", self.put("/a/two.unl")
        open(bad, "w").write("<lab name='x'")
        open(self.root + "/a/two.yaml", "w").write("services:\n  web: {}\n")
        good = self.put("/a/good.unl")
        labconvert.sweep(self.root, self.kept)
        self.assertTrue(os.path.exists(bad) and os.path.exists(beside) and not os.path.exists(good))
        self.assertIn("cannot be read", labconvert.left(bad))
        self.assertIn("two.yaml is beside it", labconvert.left(beside))
        self.assertEqual("services:\n  web: {}\n", open(self.root + "/a/two.yaml").read())
        shutil.copy2(self.case, bad)                              # put right by hand: taken at the next look
        labconvert.sweep(self.root, self.kept)
        self.assertIsNone(labconvert.left(bad))
        self.assertTrue(os.path.exists(self.root + "/a/bad.yaml"))

    def test_a_write_that_fails_loses_nothing(self):
        src = self.put()
        with patch.object(labstore, "convert_unl", side_effect=OSError(28, "No space left on device")), self.assertLogs("engine", "ERROR"):
            self.assertEqual([], labconvert.sweep(self.root, self.kept))
            with self.assertNoLogs("engine", "ERROR"):                # every listing looks again: said once
                labconvert.sweep(self.root, self.kept)
            self.assertEqual("No space left on device", labconvert.left(src), "named: a lab nobody knows has its devices stopped")
        self.assertTrue(os.path.exists(src))
        self.assertEqual(1, len(labconvert.sweep(self.root, self.kept)), "tried again once there is room")
        self.assertIsNone(labconvert.left(src))

    def test_an_older_file_that_cannot_be_moved_out_never_comes_back_as_a_second_lab(self):
        src = self.put()
        real = shutil.copy2
        with patch.object(labconvert.shutil, "copy2", side_effect=lambda a, b: (real(a, b), (_ for _ in ()).throw(OSError(28, "full")))):
            self.assertEqual(1, len(labconvert.sweep(self.root, self.kept)))
        self.assertEqual([], self.files(self.kept), "no temporary copy left on a full disk")
        self.assertFalse(os.path.exists(src))
        self.assertIsNone(labconvert.left(src))
        aside = [f for f in self.files(self.root) if f.startswith("a/b/.one.unl.kept-")]
        self.assertEqual(self.case.read_bytes(), pathlib.Path(self.root, aside[0]).read_bytes())
        os.rename(self.root + "/a/b/one.yaml", self.root + "/a/new.yaml")          # the lab renamed
        self.assertEqual([], labconvert.sweep(self.root, self.kept))

    def test_a_lab_refused_for_its_neighbour_is_taken_once_that_one_is_away(self):
        self.put("/a/two.unl")
        open(self.root + "/a/two.yaml", "w").write("services: {}\n")
        self.assertEqual([], labconvert.sweep(self.root, self.kept))
        os.rename(self.root + "/a/two.yaml", self.root + "/a/compose.yaml")
        self.assertEqual([self.root + "/a/two.yaml"], labconvert.sweep(self.root, self.kept))

    def test_the_undo_gives_back_every_lab_as_it_is_now(self):
        self.put()
        labconvert.sweep(self.root, self.kept)
        y = self.root + "/a/b/one.yaml"
        lab = labstore.read(y)
        lab.tree.getroot().set("author", "since")
        labstore.write(lab, y)
        open(self.root + "/compose.yaml", "w").write("services: {}\n")
        for _ in range(2):
            labconvert.back(self.root)
            self.assertEqual(["a/b/one.unl", "compose.yaml"], self.files(self.root))
        self.assertEqual("since", labstore.tree(self.root + "/a/b/one.unl").getroot().get("author"))
        self.assertEqual(["a/b/one.yaml"], self.files(self.root + ".yaml-kept"))


    def test_one_lab_that_cannot_go_back_stops_no_other(self):
        y = self.root + "/a/ok.yaml"
        self.put("/a/ok.unl")
        labconvert.sweep(self.root, self.kept)
        shutil.copy2(y, self.root + "/a/b/two.yaml")
        self.put("/a/b/two.unl", min(labcorpus.cases(), key=lambda p: p.stat().st_size))     # another lab under the older name
        open(self.root + "/a/a-torn.yaml", "w").write("version: 1\nnodes: [")
        n, stay = labconvert.back(self.root)
        self.assertEqual((1, 2), (n, len(stay)), stay)
        self.assertEqual(["a/a-torn.yaml", "a/b/two.unl", "a/b/two.yaml", "a/ok.unl"], self.files(self.root))

    def test_a_full_disk_or_any_other_fault_stops_no_other_lab_of_the_undo(self):
        for n in ("a", "b", "c"):
            self.put(f"/{n}.unl")
        labconvert.sweep(self.root, self.kept)
        for mod, fn in ((labstore, "export_unl"),):
            for fault in (OSError(28, "full"), RecursionError()):
                real, hit = getattr(mod, fn), []
                def first(*a, **k):
                    hit.append(1)
                    if len(hit) == 1:
                        raise fault
                    return real(*a, **k)
                with patch.object(mod, fn, first):
                    n, stay = labconvert.back(self.root)
                self.assertEqual((2, 1), (n, len(stay)), stay)
                self.assertEqual((1, []), labconvert.back(self.root), "run again, it finishes")
                labconvert.sweep(self.root, self.kept)

    def edited(self, p, who, later):
        """The lab file p, edited `later` seconds after the date it has."""
        when, lab = os.stat(p).st_mtime_ns, labstore.read(p)
        lab.tree.getroot().set("author", who)
        (labstore.export_unl if p.endswith(".unl") else labstore.write)(lab, p)
        os.utime(p, ns=(when + later * 10**9,) * 2)

    def test_a_way_back_that_could_not_move_the_yaml_never_brings_it_back_later(self):
        """Reviewer, ar28: both files stayed; the next update took the old YAML for the lab, over what was done since, and
        made a lab deleted or renamed meanwhile appear again."""
        for then in ("edited", "renamed", "deleted"):
            with self.subTest(then):
                self.put("/one.unl")
                labconvert.sweep(self.root, self.kept)
                with patch.object(labconvert, "_aside", side_effect=OSError(28, "full")):
                    self.assertEqual((1, []), labconvert.back(self.root, os.path.dirname(self.kept)))
                old = self.root + "/one.unl"
                self.assertFalse(os.path.exists(self.root + "/one.yaml"))
                if then == "edited":
                    self.edited(old, "since", 60)
                elif then == "renamed":
                    os.rename(old, self.root + "/two.unl")
                else:
                    os.remove(old)
                labconvert.sweep(self.root, self.kept)
                seen = [f for f in os.listdir(self.root) if f.endswith(".yaml") and not f.startswith(".")]
                self.assertEqual({"edited": ["one.yaml"], "renamed": ["two.yaml"], "deleted": []}[then], seen)
                if then == "edited":
                    self.assertEqual("since", labstore.tree(self.root + "/one.yaml").getroot().get("author"))
                for f in seen:
                    os.remove(self.root + "/" + f)

    def test_a_way_back_cut_between_its_two_files_keeps_what_was_edited_last(self):
        for last, want in ((".unl", "under the older one"), (".yaml", "in the new one")):
            with self.subTest(last):
                self.put("/one.unl")
                labconvert.sweep(self.root, self.kept)
                y = self.root + "/one.yaml"
                with patch.object(labconvert, "_aside", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    labconvert.back(self.root)
                self.assertTrue(os.path.exists(y) and os.path.exists(self.root + "/one.unl"), "killed between the two")
                self.edited(self.root + "/one" + last, want, 60)
                labconvert.sweep(self.root, self.kept)
                self.assertEqual(["one.yaml"], [f for f in os.listdir(self.root) if f.startswith("one")])
                self.assertEqual(want, labstore.tree(y).getroot().get("author"))
                os.remove(y)
        self.assertTrue([f for f in self.files(self.kept) if f.endswith(".yaml")], "the other one is kept")

    def test_a_note_that_cannot_be_written_stops_neither_labs_nor_save_points(self):
        data = os.path.dirname(self.kept)
        self.put("/one.unl")
        labconvert.sweep(self.root, self.kept)
        pt = data + "/snapshots/L/points/1"
        os.makedirs(pt)
        shutil.copy2(self.root + "/one.yaml", pt + "/lab.yaml")
        open(data + "/accounts.json", "w").write('{"a": {"lab": "/one.yaml"}}')
        with patch.object(labconvert.durable, "write", side_effect=OSError(28, "No space left")):
            n, stay = labconvert.back(self.root, data)
        self.assertEqual(1, n)
        self.assertEqual(1, len(stay), stay)
        self.assertIn("accounts.json", stay[0])
        self.assertTrue(os.path.exists(pt + "/lab.unl"))

    def test_a_text_the_older_format_writes_another_way_still_goes_back(self):
        self.put("/one.unl")
        labconvert.sweep(self.root, self.kept)
        y = self.root + "/one.yaml"
        lab = labstore.read(y)
        d = lab.tree.getroot().find("description")
        if d is None:
            d = labstore.ET.SubElement(lab.tree.getroot(), "description")
        d.text = "two\r\nlines \x0b here"
        labstore.write(lab, y)
        self.assertEqual((1, []), labconvert.back(self.root))
        self.assertEqual("two\nlines \ufffd here", labstore.tree(self.root + "/one.unl").findtext("description"))

    def test_the_undo_gives_each_save_point_its_lab_as_the_older_twinax_reads_it(self):
        data = os.path.dirname(self.kept)
        new, old = data + "/snapshots/L/points/20261220-100000", data + "/snapshots/L/points/20261201-100000"
        os.makedirs(new), os.makedirs(old)
        shutil.copy2(self.case, old + "/lab.unl")
        labstore.convert_unl(self.case, new + "/lab.yaml")
        self.assertEqual((0, []), labconvert.back(self.root, data))
        self.assertEqual(["lab.unl", "lab.yaml"], sorted(os.listdir(new)))
        self.assertEqual([], labstore.lost_between(labstore.tree(self.case), labstore.tree(new + "/lab.unl")))
        self.assertEqual(["lab.unl"], os.listdir(old))

    def test_the_undo_puts_the_old_names_back_in_what_was_noted(self):
        self.put()
        labconvert.sweep(self.root, self.kept)
        data = os.path.dirname(self.kept)
        os.makedirs(data + "/labs")
        notes = {"accounts.json": {"users": {"ann": {"lab": "/a/b/one.yaml", "name": "/else.yaml"}}},
                 "trash-origins.json": {"/a/b/one.yaml": {"path": "/gone.yaml"}}, "labs/x.json": {"lab": "/a/b/one.yaml", "n": [1, None]}}
        for f, d in notes.items():
            json.dump(d, open(f"{data}/{f}", "w"))
        open(data + "/torn.json", "w").write("{")
        with patch.object(labconvert.durable, "write", side_effect=Killed), self.assertRaises(Killed):
            labconvert.back(self.root, data)                     # cut after the labs, before the notes: run again
        for _ in range(2):
            labconvert.back(self.root, data)
            got = {f: json.load(open(f"{data}/{f}")) for f in notes}
            self.assertEqual({"lab": "/a/b/one.unl", "name": "/else.yaml"}, got["accounts.json"]["users"]["ann"], "only what is a lab")
            self.assertEqual({"/a/b/one.unl": {"path": "/gone.unl"}}, got["trash-origins.json"])
            self.assertEqual({"lab": "/a/b/one.unl", "n": [1, None]}, got["labs/x.json"])


class Paths(unittest.TestCase):
    def test_one_lab_two_endings(self):
        self.assertEqual("/a/x.yaml", labpath.address("/a/x.unl"))
        self.assertEqual("/a/x.yaml", labpath.address("/a/x.yaml"))
        self.assertEqual("/a/x.unl", labpath.api("/a/x.yaml"))
        self.assertIsNone(labpath.address(None))
        self.assertEqual("v1.2", labpath.name("/a/v1.2.yaml"))
        for n in (".yaml", ".x.yaml", "x.yml", "x.unl"):
            self.assertFalse(labpath.is_lab(n), n)

    def test_another_programs_yaml_is_no_lab(self):
        self.assertTrue(labpath.foreign_text(b"services:\n  a: 1\n"))
        self.assertTrue(labpath.foreign_text(b'version: "3"\nservices: {}\n'))
        for mine in (b"# c\nversion: 1\nid: x\n", b"", b"<lab", b"version: 1\r\nname: a\r\n"):
            self.assertFalse(labpath.foreign_text(mine), mine)


if __name__ == "__main__":
    unittest.main()

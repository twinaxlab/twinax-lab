"""Trash stops a lab's devices (on every machine) and keeps its files; emptying the Trash drops them for good."""
import contextlib, importlib.util, os, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
LAB = "9858adcd-4628-4df5-a179-9106e3c27500"


class Ctl:
    def __init__(self):
        self.calls = []

    def stop_lab(self, lab):
        self.calls.append(("stop", lab))
        return {"stopped": [("sat1", 1)], "failed": []}

    def lab_deleted(self, lab):
        self.calls.append(("deleted", lab))


class Delete(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.ctl = Ctl()

        class Fail(Exception):
            def __init__(s, code, msg):
                super().__init__(msg)

        def eve(path, cookie, method="GET"):
            os.remove(self.dir + path[len("/api/labs"):])
            return {"status": "success"}

        core = types.ModuleType("core")
        core.EXTRA_ROUTES, core.Fail, core.LABS, core._labids = {}, Fail, self.dir, {"at": 99, "map": {}}
        core.eve, core.DATA = eve, self.dir
        live = types.SimpleNamespace(can_edit=lambda u: None, _cluster=lambda: types.SimpleNamespace(CTL=self.ctl), need_known=lambda lab: None, end_starts=lambda *a: [])
        fakes = {"core": core, "live": live, "engine": types.SimpleNamespace(forget=lambda p: None, moving=contextlib.nullcontext, get=lambda p: types.SimpleNamespace(path=p)),
                 "store": types.ModuleType("store")}
        # the engine's wanted and state stores and the day-0 store a delete clears: this test's, never the ones the real
        # modules (loaded by other tests) keep under /var/lib/twinax/data (step evaluation 3, 12-11)
        import day0files, enginestate, wanted
        ev = fakes["enginev1"] = types.ModuleType("enginev1")
        ev.WANTED, ev.SINCE = wanted.Store(os.path.join(self.dir, "engine", "wanted")), enginestate.Since(os.path.join(self.dir, "engine", "state"))
        d0 = patch.object(day0files, "_store", day0files.Store(os.path.join(self.dir, "engine", "day0")))
        d0.start()
        self.addCleanup(d0.stop)
        self.patch = patch.dict(sys.modules, fakes)
        self.patch.start()
        spec = importlib.util.spec_from_file_location("labs_delete_test", os.path.join(HERE, "..", "..", "labs.py"))
        self.labs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.labs)
        self.labs.summary = lambda p: {"id": LAB}
        self.live, self.core = live, core
        open(os.path.join(self.dir, "t.yaml"), "w").write("<lab/>")

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def c(self, **body):
        return types.SimpleNamespace(user={}, body=body, cookie="x")

    def test_the_lab_lists_running_count_is_every_agents(self):
        """A device an agent runs (its report; this server's own agent included) counts in the lab list."""
        self.ctl.running_counts = lambda: {LAB: 2, "other": 1}
        cl = types.ModuleType("cluster")
        cl.CTL = self.ctl
        with patch.dict(sys.modules, {"cluster": cl}):
            self.assertEqual(self.labs.running_by_lab(), {LAB: 2, "other": 1})

    def test_a_deleted_lab_leaves_no_day0_file_behind(self):
        """Step 7, Task 5: a lab's removal forgets its devices' day-0 files (data/engine/day0/<lab>/), and only that lab's."""
        import day0files
        other = "11111111-4628-4df5-a179-9106e3c27500"
        st = day0files.Store(os.path.join(self.dir, "engine", "day0"))
        t = {"day0": {"files": [{"name": "cfg", "how": "file"}]}}
        st.put(LAB, 1, t, "cfg", "x"); st.put(other, 1, t, "cfg", "y")
        with patch.object(day0files, "_store", st):
            self.labs.forget_lab(LAB)
        self.assertEqual(st.labs(), [other])

    def test_a_deleted_lab_leaves_no_settings_file_with_its_sign_ins(self):
        """Audit 12-08, M38: data/labs/<lab>.json (device sign-ins, enable secrets, licence text) outlived its lab. Never
        while another lab file still carries that id (a lab imported twice)."""
        os.makedirs(os.path.join(self.dir, "labs"), exist_ok=True)
        f = os.path.join(self.dir, "labs", f"{LAB}.json")
        open(f, "w").write('{"push": {"1": {"password": "x"}}}')
        self.core.lab_paths = lambda ids=None: {LAB: "/twice.yaml"}
        self.labs.forget_lab(LAB)
        self.assertTrue(os.path.exists(f))                                  # another file has that id: kept
        self.core.lab_paths = lambda ids=None: {}
        self.labs.forget_lab(LAB)
        self.assertFalse(os.path.exists(f))
        self.labs.forget_lab(LAB)                                           # already gone: nothing to say

    def test_a_deleted_lab_leaves_no_checks_or_experiments_behind(self):
        """12-21: an imported lab brings its workbook, so each one deleted left two files that nothing reads."""
        self.core.lab_paths = lambda ids=None: {}
        fs = [os.path.join(self.dir, k, f"{i}.json") for k in ("checks", "experiments") for i in (LAB, "other")]
        for f in fs:                                                        # no settings file at all: the others go all the same
            os.makedirs(os.path.dirname(f), exist_ok=True)
            open(f, "w").write("{}")
        self.labs.forget_lab(LAB)
        self.assertEqual([False, True, False, True], [os.path.exists(f) for f in fs])

    def test_a_checks_file_that_cannot_be_removed_never_keeps_the_sign_ins(self):
        self.core.lab_paths = lambda ids=None: {}
        for k in ("checks", "experiments", "labs"):
            os.makedirs(os.path.join(self.dir, k), exist_ok=True)
        os.mkdir(os.path.join(self.dir, "checks", f"{LAB}.json"))           # not a file: its removal fails
        fs = [os.path.join(self.dir, k, f"{LAB}.json") for k in ("labs", "experiments")]
        for f in fs:
            open(f, "w").write("{}")
        with self.assertLogs(level="ERROR"):
            self.labs.forget_lab(LAB)
        self.assertEqual([False, False], [os.path.exists(f) for f in fs])

    def day0_lab(self):
        import day0files, shutil
        st = day0files.Store(os.path.join(self.dir, "engine", "day0"))
        t = {"day0": {"files": [{"name": "dnsmasq.conf", "how": "file"}]}}
        st.put(LAB, 1, t, "dnsmasq.conf", "address=/r1.lab/10.0.0.1\n")
        shutil.copy(os.path.join(HERE, "fixtures", "sample.unl"), os.path.join(self.dir, "s.yaml"))
        txt = open(os.path.join(self.dir, "s.yaml")).read().replace('id="8389f4fd-5044-466e-bccc-9cb9c2bfee39"', f'id="{LAB}"')
        open(os.path.join(self.dir, "s.yaml"), "w").write(txt)
        return st

    def test_a_clone_keeps_the_users_day0_texts(self):
        """Review 1, item 2: the clone's devices boot with what the user wrote, not their types' templates."""
        import day0files
        st = self.day0_lab()
        with patch.object(day0files, "_store", st), patch.dict(sys.modules["engine"].__dict__, {"get": lambda p: types.SimpleNamespace(flush=lambda: None)}), \
                patch.dict(sys.modules, {"labfile": types.SimpleNamespace(beside=lambda *a: {}, put=lambda *a: {})}):      # cable looks: test_labfile.py
            r = self.labs.r_clone(self.c(path="/s.yaml", name="s-copy"))
        self.assertEqual(r["day0"], {"copied": 1})                        # said in the answer (review 2, item 4)
        new = self.labs.labstore.tree(os.path.join(self.dir, "s-copy.yaml")).getroot().get("id")
        self.assertNotEqual(new, LAB)
        self.assertEqual(st._load(new, 1)["altered"], {"dnsmasq.conf": "address=/r1.lab/10.0.0.1\n"})
        self.assertEqual(st._load(LAB, 1)["altered"], {"dnsmasq.conf": "address=/r1.lab/10.0.0.1\n"})     # the original keeps its own

    def test_export_empty_the_trash_import_brings_each_devices_own_texts_back(self):
        """Review 2, item 1: two devices of one name with different texts: each gets its own back (by position)."""
        import day0files, devtypes
        st = self.day0_lab()
        dns = devtypes.Store(tempfile.mkdtemp(), shipped_dir=os.path.join(HERE, "..", "..", "devtypes")).get("svc-dns")
        st.put(LAB, 2, dns, "dnsmasq.conf", "address=/r2.lab/10.0.0.2\n")
        st.put(LAB, 1, dns, "env", "MODE=one\n")
        nodes = [{"name": "svc-dns", "template": "svc-dns"}, {"name": "svc-dns", "template": "svc-dns"}, {"name": "R3"}]
        self.assertEqual(day0files.export_nodes(st, LAB, nodes, [1, 2, 3]), 3)       # each entry carries its own texts
        self.assertEqual(nodes[0]["day0"], {"dnsmasq.conf": "address=/r1.lab/10.0.0.1\n", "env": "MODE=one\n"})
        self.assertEqual(nodes[1]["day0"], {"dnsmasq.conf": "address=/r2.lab/10.0.0.2\n"})
        self.assertNotIn("day0", nodes[2])
        with patch.object(day0files, "_store", st):
            self.labs.forget_lab(LAB)                                     # the trash emptied: the folder is gone
        self.assertEqual(st.labs(), [])
        other = "22222222-4628-4df5-a179-9106e3c27500"
        made = [{"id": 7, "name": "svc-dns"}, {"id": 8, "name": "svc-dns"}, {"id": 9, "name": "R3"}]   # new numbers, same order
        got = day0files.import_nodes(st, other, nodes, made, lambda n: dns)
        self.assertEqual(got, {"restored": 3, "refused": []})
        self.assertEqual(st._load(other, 7)["altered"], {"dnsmasq.conf": "address=/r1.lab/10.0.0.1\n", "env": "MODE=one\n"})
        self.assertEqual(st._load(other, 8)["altered"], {"dnsmasq.conf": "address=/r2.lab/10.0.0.2\n"})

    def test_an_imported_text_is_checked_against_its_new_type_and_the_refused_are_named(self):
        """Review 2, item 4: a hand-edited export cannot bypass the limits a save enforces."""
        import day0files, devtypes
        dns = devtypes.Store(tempfile.mkdtemp(), shipped_dir=os.path.join(HERE, "..", "..", "devtypes")).get("svc-dns")
        st = day0files.Store(os.path.join(self.dir, "engine", "day0"))
        nodes = [{"name": "dns1", "day0": {"env": "not a pair\n", "dnsmasq.conf": "x" * (300 * 1024), "nonesuch": "x"}},
                 {"name": "dns2", "day0": {"dnsmasq.conf": "domain=lab\n"}}]
        got = day0files.import_nodes(st, LAB, nodes, [{"id": 1, "name": "dns1"}, {"id": 2, "name": "dns2"}], lambda n: dns)
        self.assertEqual(got["restored"], 1)
        self.assertEqual(sorted(r["file"] for r in got["refused"]), ["dnsmasq.conf", "env", "nonesuch"])
        self.assertTrue(all(r["node"] == "dns1" and r["why"] for r in got["refused"]))
        self.assertEqual(st._load(LAB, 1)["altered"], {})

    def test_an_imported_lab_file_takes_only_the_texts_of_devices_that_are_still_the_same(self):
        """Review 2, item 5: node 2 was deleted after the file was saved and a new device took its number: not copied."""
        import day0files
        st = self.day0_lab()
        st.put(LAB, 2, {"day0": {"files": [{"name": "dnsmasq.conf", "how": "file"}]}}, "dnsmasq.conf", "the new device's\n")
        saved = open(os.path.join(self.dir, "s.yaml")).read()
        open(os.path.join(self.dir, "s.yaml"), "w").write(saved.replace('name="PC2"', 'name="NEW2"'))   # node 2 is another device now
        self.core.lab_paths = lambda ids: {LAB: "/s.yaml"} if LAB in ids else {}
        with patch.object(day0files, "_store", st):
            path = self.labs.add_lab(self.dir, "s.yaml", saved)
        new = self.labs.labstore.tree(os.path.join(self.dir, path.lstrip("/"))).getroot().get("id")
        self.assertEqual(st._load(new, 1)["altered"], {"dnsmasq.conf": "address=/r1.lab/10.0.0.1\n"})
        self.assertEqual(st._load(new, 2)["altered"], {})

    def test_an_imported_lab_file_of_this_server_keeps_its_texts(self):
        import day0files
        st = self.day0_lab()
        self.core.lab_paths = lambda ids: {LAB: "/s.yaml"} if LAB in ids else {}
        with patch.object(day0files, "_store", st):
            path = self.labs.add_lab(self.dir, "s.yaml", open(os.path.join(self.dir, "s.yaml")).read())
        new = self.labs.labstore.tree(os.path.join(self.dir, path.lstrip("/"))).getroot().get("id")
        self.assertEqual(st._load(new, 1)["altered"], {"dnsmasq.conf": "address=/r1.lab/10.0.0.1\n"})

    def test_trash_stops_the_devices_on_every_machine_and_keeps_the_file(self):
        r = self.labs.r_trash(self.c(path="/t.yaml"))
        self.assertEqual(self.ctl.calls, [("stop", LAB)])                         # the agents stop them; nothing is dropped
        self.assertTrue(os.path.exists(os.path.join(self.dir, "Trash", "t.yaml")))
        self.assertEqual(r, {"path": "/Trash/t.yaml"})

    def test_emptying_the_trash_stops_then_drops_the_lab(self):
        self.labs.r_trash(self.c(path="/t.yaml"))
        self.ctl.calls.clear()
        self.assertEqual(self.labs.r_empty_trash(self.c()), {"deleted": ["t.yaml"]})
        self.assertEqual(self.ctl.calls, [("stop", LAB), ("deleted", LAB)])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "Trash", "t.yaml")))
        self.assertEqual(self.core._labids["at"], 0)                              # the id list is rescanned

    def test_a_copy_sharing_the_labs_id_keeps_its_devices_and_records(self):
        """Antigravity 11: two files of one imported lab share its id; trashing and emptying one stopped the other's
        devices and dropped its cluster state, links and day-0 files."""
        import shutil
        os.makedirs(os.path.join(self.dir, "B"))
        shutil.copy(os.path.join(self.dir, "t.yaml"), os.path.join(self.dir, "B", "live.yaml"))
        self.labs.r_trash(self.c(path="/t.yaml"))
        self.assertEqual(self.ctl.calls, [])
        self.assertEqual(self.labs.r_empty_trash(self.c()), {"deleted": ["t.yaml"]})
        self.assertEqual(self.ctl.calls, [])                                        # nothing of the copy is touched
        self.assertTrue(os.path.exists(os.path.join(self.dir, "B", "live.yaml")))

    def test_a_failed_delete_keeps_the_lab_known(self):
        self.labs.r_trash(self.c(path="/t.yaml"))
        self.ctl.calls.clear()
        self.core.eve = lambda *a, **k: {"status": "fail", "message": "no"}
        with self.assertRaises(self.core.Fail):
            self.labs.r_empty_trash(self.c())
        self.assertNotIn(("deleted", LAB), self.ctl.calls)

    def test_without_a_cluster_nothing_runs_and_the_trash_still_takes_it(self):
        self.live._cluster = lambda: None
        self.assertEqual(self.labs.r_trash(self.c(path="/t.yaml")), {"path": "/Trash/t.yaml"})
        self.assertEqual(self.ctl.calls, [])


if __name__ == "__main__":
    unittest.main()


class EncodedNotes(Delete):
    def test_a_note_saved_percent_encoded_is_text_in_the_imported_lab(self):
        """The labfabric example labs, 12-20: their notes were percent-encoded under the base64 and were drawn as %3Cdiv%20…"""
        import base64, urllib.parse
        html = '<div style="left:1px"><p>Área 0, 100 % &amp; up</p></div>'
        b = lambda t: base64.b64encode(t.encode() if isinstance(t, str) else t).decode()
        plain = '<p>a link to /x%20y stays</p>'
        data = [b(urllib.parse.quote(html)), b(plain), "not base64!", b(b"%3C%FF broken")]
        lab = '<lab name="n"><topology/><objects><textobjects>' + "".join(f'<textobject id="{i}"><data>{d}</data></textobject>' for i, d in enumerate(data, 1)) + "</textobjects></objects></lab>"
        path = self.labs.add_lab(self.dir, "n.unl", lab)
        with open(os.path.join(self.dir, path.lstrip("/")), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("Área 0, 100 %", text)
        self.assertNotIn("%3Cdiv", text)
        self.assertIn("/x%20y stays", text)
        self.assertIn("not base64!", text)
        got = [d.text for d in self.labs.labstore.parse(text, path).tree.getroot().iterfind("objects/textobjects/textobject/data")]
        self.assertEqual(got, [b(html)] + data[1:])


class ThroughThePassthrough(Delete):
    """A lab deleted with EVE's own API call carried by twinax (/eve/api/labs/x.yaml, DELETE: what scripts and the bench use)
    is a delete twinax knows of. It was not: the members kept the lab's folders for the 10 minutes a merely unlisted lab is
    given, and 8 of 50 were "left" 90 s after their labs were deleted (first-start loop, 2026-11-27)."""
    def test_only_a_delete_of_a_lab_that_exists_is_named(self):
        d, named = self.dir, self.labs.deleted_lab
        os.makedirs(d + "/Folder A")
        open(d + "/Folder A/x.yaml", "w").close()
        self.assertEqual(named("DELETE", "/api/labs/Folder%20A/x.yaml"), (d + "/Folder A/x.yaml", LAB))
        self.assertIsNone(named("GET", "/api/labs/Folder%20A/x.yaml"))
        self.assertIsNone(named("DELETE", "/api/labs/Folder%20A/gone.yaml"))             # nothing there: nothing to tell
        self.assertIsNone(named("DELETE", "/api/labs/Folder%20A/x.yaml/nodes/3"))        # a node of it, not the lab
        self.assertIsNone(named("DELETE", "/api/labs/../x.yaml"))                        # never a file outside the labs
        self.assertIsNone(named("DELETE", "/api/folders/Folder%20A"))

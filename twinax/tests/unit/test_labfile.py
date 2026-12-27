"""A lab as one file (A6): what is exported comes back whole, with what twinax keeps beside the lab's own file."""
import os, pathlib, re, shutil, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parent)]
import labstore
XML = """<lab name="one" id="11111111-1111-4111-8111-111111111111" version="1" scripttimeout="300" lock="0"><topology><nodes>
<node id="1" name="R1" type="qemu" template="vios" image="vios-x" ethernet="2" left="1" top="1"><interface id="0" name="e0" type="ethernet" network_id="1"/></node>
<node id="2" name="R2" type="qemu" template="vios" image="vios-x" ethernet="2" left="9" top="1"><interface id="0" name="e0" type="ethernet" network_id="1"/></node>
</nodes><networks><network id="1" type="bridge" name="n" left="0" top="0" visibility="0"/></networks></topology>
<objects><configs><config id="1">aG9zdG5hbWUgUjEK</config></configs></objects></lab>"""
OLD, NEW = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


class OneFile(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        import day0files, links
        core = types.ModuleType("core")
        core.DATA, core.LABS, core.EXTRA_ROUTES = t.name, t.name + "/labs", {}
        core.SETDIR, core.NAME_OK = t.name + "/configsets", re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.\-]{0,59}")    # (core's own)
        core.Fail = type("Fail", (Exception,), {"__init__": lambda s, c, m: (Exception.__init__(s, m), setattr(s, "code", c))[0]})
        import json
        core.TICKS, core.tool = [], lambda *a, **k: types.SimpleNamespace(returncode=1, stdout="", stderr="")
        for n in ("eve", "need_lab", "lab_uuid", "lab_nodes", "lab_paths", "console_io"):
            setattr(core, n, lambda *a, **k: None)
        os.makedirs(core.LABS)
        kept = {n: sys.modules.pop(n, None) for n in ("auto", "checks", "experiments", "impairments")}      # the real ones, on this core
        self.addCleanup(lambda: [sys.modules.pop(n, None) if m is None else sys.modules.__setitem__(n, m) for n, m in kept.items()])
        with patch.dict(sys.modules, {"core": core}):
            import auto, checks, experiments, impairments
        self.checks, self.exps = checks, experiments
        real = {"auto": auto, "checks": checks, "experiments": experiments, "impairments": impairments}
        self.links, self.day0 = links.Store(t.name + "/links"), day0files.Store(t.name + "/day0")
        engine = types.SimpleNamespace(get=lambda p: types.SimpleNamespace(flush=lambda: None))
        for p in (patch.dict(sys.modules, {"core": core, "engine": engine, **real}), patch.object(links, "store", lambda: self.links),
                  patch.object(day0files, "store", lambda: self.day0)):
            p.start()
            self.addCleanup(p.stop)
        sys.modules.pop("labfile", None)
        self.addCleanup(sys.modules.pop, "labfile", None)
        import labfile
        self.lf, self.auto, self.json, self.core = labfile, auto, json, core
        self.path = core.LABS + "/one.yaml"
        labstore.write(labstore.parse(XML.encode()), self.path)
        json.dump({"link_styles": {"network1": {"color": "#ff0000", "width": 3, "dash": "", "shape": "", "bend": 0, "label": "up"}},
                   "git": {"remote": "a-secret-place"}}, open(auto.LABDIR + f"/{OLD}.json", "w"))
        self.table = {"l1-0": {"a": {"node": 1, "iface": 0}, "b": {"node": 2, "iface": 0}, "network": 1}}
        self.links.set(OLD, "l1-0", self.table["l1-0"], lambda r: {**r, "stopped": True,
                       "conditioning": {"a": {"on": True, "delay_ms": 10, "loss_pct": 0.5}, "b": None}})

    def back(self, text):
        lab = labstore.parse(text.encode())
        root = lab.tree.getroot()
        root.set("id", NEW)
        return self.lf.put(NEW, root, lab.beside), lab

    def test_what_goes_out_comes_back(self):
        text = self.lf.text(self.path)
        self.assertNotIn("a-secret-place", text)
        self.assertIn("hostname R1", text, "the saved config, readable")
        got, lab = self.back(text)
        self.assertEqual({}, got)
        self.assertEqual("up", self.auto.load(self.auto.LABDIR + f"/{NEW}.json")["link_styles"]["network1"]["label"])
        rec = self.links.all(NEW, self.table)["l1-0"]
        self.assertTrue(rec["stopped"])
        self.assertEqual((10, 0.5, True), tuple(rec["conditioning"]["a"][k] for k in ("delay_ms", "loss_pct", "on")))
        self.assertIsNone(rec["conditioning"]["b"])
        again = labstore.read(self.path)
        again.tree.getroot().set("id", NEW)
        self.assertEqual([], labstore.lost_between(again.tree, lab.tree))

    def test_pictures_and_groups_go_with_the_lab(self):
        """Duet B-410: a copied or exported lab lost its topology pictures and its device groups without a word."""
        import base64
        sys.modules.pop("topomaps", None)
        self.addCleanup(sys.modules.pop, "topomaps", None)
        import topomaps
        png = b"\x89PNG\r\n\x1a\n" + bytes(range(256))
        area = {"x": 1.25, "y": 2, "w": 30.5, "h": 9.0, "node": 1, "shape": "ellipse", "label": "12.5"}
        line = {"points": [[0.5, 1.0], [99.9, 3.0]], "net": 1}
        for _ in range(2):                                                # two of one name
            topomaps.add(os.path.join(topomaps.ROOT, OLD), "Rack: A", base64.b64encode(png).decode(), [area], [line])
        side = self.auto.LABDIR + f"/{OLD}.json"
        d = self.auto.load(side)
        d["groups"] = {"core": [1, 2]}
        self.json.dump(d, open(side, "w"))
        got, _ = self.back(self.lf.text(self.path))
        self.assertEqual({}, got)
        self.assertEqual({"core": [1, 2]}, self.auto.load(self.auto.LABDIR + f"/{NEW}.json")["groups"])
        there = os.path.join(topomaps.ROOT, NEW)
        maps = topomaps.read_maps(there)
        self.assertEqual(["Rack: A", "Rack: A 2"], [m["name"] for m in maps])
        for m in maps:
            self.assertEqual(([area], [line]), (m["areas"], m["links"]))
            with open(topomaps.image_path(there, m), "rb") as f:
                self.assertEqual(png, f.read())

    BOOK = {"tasks": [{"id": "t1", "title": "Reach R2: from R1", "text": "Give both an address.\n\n- one /30\n- no: quotes 'here'",
                       "checks": [{"node": 1, "command": "show ip route", "expect": r"O\s+10\.0", "wait_s": 5}, {"node": "R2", "command": "yes"}]},
                      {"id": "t2", "title": "Read only", "text": "", "checks": []}],
            "checks": [{"id": "c1", "kind": "ping", "node": 1, "expect": "pass", "name": "R1 to R2", "target": "10.0.0.2", "count": 4, "min_replies": 3},
                       {"id": "c2", "kind": "command", "node": 2, "expect": "fail", "name": "", "command": "show ip ospf neighbor", "match": "FULL.*\\d"}],
            "experiments": [{"id": "e1", "name": "Pull it", "probes": [{"id": "p1", "kind": "ping", "node": 1, "target": "10.0.0.2", "count": 10}],
                             "fault": {"kind": "suspend_link", "links": [{"node": 1, "iface": 0}]}},
                            {"id": "e2", "name": "No fault", "probes": [{"id": "p1", "kind": "checks"}], "fault": None}]}

    def book(self, lab_id):
        return {"tasks": self.auto.tasks_of(self.auto.load(self.auto.LABDIR + f"/{lab_id}.json"))["tasks"],
                "checks": self.checks.load(lab_id)["checks"], "experiments": self.exps.load(lab_id)["experiments"]}

    def give_it_a_workbook(self):
        side = self.auto.LABDIR + f"/{OLD}.json"
        self.auto.save(side, {**self.auto.load(side), "workbook": {"tasks": self.BOOK["tasks"]}})
        self.checks.store(OLD, {"checks": self.BOOK["checks"], "results": {"c1": {"pass": True, "evidence": "an-old-answer"}}, "runs": [{"passed": 1}]})
        self.exps.store(OLD, {"experiments": self.BOOK["experiments"], "results": {"e1": [{"id": "r1", "note": "an-old-answer"}]}})

    def test_the_workbook_goes_with_the_lab_and_its_past_results_stay(self):
        self.give_it_a_workbook()
        text = self.lf.text(self.path)
        self.assertNotIn("an-old-answer", text)
        self.assertNotIn("a-secret-place", text)
        got, _ = self.back(text)
        self.assertEqual({}, got)
        self.assertEqual(self.BOOK, self.book(NEW))
        self.assertEqual({}, self.checks.load(NEW)["results"])
        self.assertEqual("up", self.auto.load(self.auto.LABDIR + f"/{NEW}.json")["link_styles"]["network1"]["label"], "the look is still there")
        self.assertEqual(self.lf._workbook(OLD), self.lf._workbook(NEW), "exported again it is the same")

    def test_a_workbook_item_that_does_not_pass_is_left_out_and_named_the_rest_is_kept(self):
        ok, exp = self.BOOK["checks"][0], self.BOOK["experiments"][0]
        with self.assertLogs(level="WARNING"):
            got = self.lf.put(NEW, labstore.parse(XML.encode()).tree.getroot(), {"workbook": {
                "tasks": [{"title": ""}, "junk", {"title": "Good", "checks": [{"node": 1, "command": "show ver", "x": {"deep": []}}]},
                          {"title": "Bad", "checks": ["junk"]}, {"title": "Worse", "checks": 7}, {"title": "Twin", "id": "t1"}],
                "checks": [ok, ok, {**ok, "id": "c3", "target": "x; reload"}, {**ok, "count": "many"}, {"kind": "command", "node": 1, "command": "reload"}, 7],
                "experiments": [exp, {**exp, "id": "e9", "name": "No such device", "probes": [{"kind": "ping", "node": 77, "target": "10.0.0.2"}]}]}})
        self.assertEqual(9, len(got["left_out"]), got)
        self.assertTrue(any("No such device" in x and "77" in x for x in got["left_out"]), got)
        b = self.book(NEW)
        self.assertEqual(["Good", "Twin"], [t["title"] for t in b["tasks"]])
        self.assertEqual([{"node": 1, "command": "show ver"}], b["tasks"][0]["checks"])
        self.assertEqual(2, len(b["checks"]))
        for k in b.values():
            self.assertEqual(len(k), len({x["id"] for x in k}), "the app's lists are keyed by id")
        self.assertEqual(["Pull it"], [e["name"] for e in b["experiments"]])

    def test_words_that_look_like_numbers_stay_words(self):
        """Review 12-21: an expected VLAN "100" came back as the number 100 (its check failed for ever), "0" as nothing (it passed on anything)."""
        cond = {"a": {"delay_ms": 10}, "b": {}}
        sys.modules["impairments"].find = lambda name: cond if name == "100" else self.fail(repr(name))
        self.BOOK = {"tasks": [{"id": "1", "title": "10", "text": "0", "checks": [
                        {"name": "7", "node": 1, "command": "show vlan", "expect": "100", "wait_s": 5}, {"node": 1, "command": "show ver", "expect": "0"},
                        {"node": 1, "command": "show ver", "expect": "-5"}, {"node": 1, "command": "show ver", "expect": "007"}]}],
                     "checks": [{"id": "2", "kind": "command", "node": 2, "expect": "pass", "name": "12", "command": "show vlan", "match": "0"}],
                     "experiments": [{"id": "3", "name": "0", "probes": [{"id": "4", "kind": "checks"}],
                                      "fault": {"kind": "impairment", "profile": "100", "links": [{"node": 1, "iface": 0}]}}]}
        self.give_it_a_workbook()
        side = self.auto.LABDIR + f"/{OLD}.json"
        d = self.auto.load(side)
        d["link_styles"]["network1"]["label"] = "100"
        self.auto.save(side, d)
        got, _ = self.back(self.lf.text(self.path))
        self.assertEqual({}, got)
        self.assertEqual(self.json.dumps(self.BOOK, sort_keys=True), self.json.dumps(self.book(NEW), sort_keys=True))
        self.assertEqual("100", self.auto.load(self.auto.LABDIR + f"/{NEW}.json")["link_styles"]["network1"]["label"])

    def test_a_pattern_no_search_can_hold_is_kept_as_text_not_a_crash(self):       # (searched as it stands: core.holds, Duet C-406)
        k = {"kind": "command", "node": 1, "command": "show ver", "match": "a{99999999999999999999}"}
        got = self.lf.put(NEW, labstore.parse(XML.encode()).tree.getroot(), {"workbook": {"checks": [k, {**k, "match": "a"}]}})
        self.assertNotIn("left_out", got)
        self.assertEqual([k["match"], "a"], [c["match"] for c in self.book(NEW)["checks"]])

    def test_a_run_that_ends_after_its_lab_is_deleted_makes_no_file_again(self):
        self.give_it_a_workbook()
        def gone(*a):
            self.checks.forget(OLD)
            return {"pass": True}
        with patch.object(self.checks, "run_check", gone):
            self.checks.run_all(OLD, 0, {}, None, lambda s: self.fail("a deleted lab has no summary"))({})
        self.assertFalse(os.path.exists(self.checks._path(OLD)))
        self.exps.forget(OLD)
        self.exps.save_result(OLD, {"exp": "e1", "id": "r1"})
        self.assertFalse(os.path.exists(self.exps._path(OLD)))

    def test_a_workbook_of_the_wrong_shape_changes_nothing(self):
        for w in ({"tasks": 5, "checks": {"a": 1}, "experiments": "x"}, {"other": 1}, {"tasks": None}):
            self.assertEqual({}, self.lf.put(NEW, labstore.parse(XML.encode()).tree.getroot(), {"workbook": w}), w)
        self.assertEqual({"tasks": [], "checks": [], "experiments": []}, self.book(NEW))

    def test_a_full_disk_leaves_the_workbook_out_and_says_so(self):
        self.give_it_a_workbook()
        text, full = self.lf.text(self.path), OSError(28, "No space left on device")
        with patch.object(self.auto, "save", side_effect=full), patch.object(self.checks, "store", side_effect=full), \
                patch.object(self.exps, "store", side_effect=full), self.assertLogs(level="WARNING"):
            got, _ = self.back(text)
        self.assertEqual(3, len(got["left_out"]), got)

    def test_a_duplicate_keeps_its_cables_looks_and_quality_and_its_workbook(self):
        self.give_it_a_workbook()
        new = self.clone()
        self.assertEqual("up", self.auto.load(self.auto.LABDIR + f"/{new}.json")["link_styles"]["network1"]["label"])
        self.assertNotIn("git", self.auto.load(self.auto.LABDIR + f"/{new}.json"))
        self.assertEqual(10, self.links.all(new, self.table)["l1-0"]["conditioning"]["a"]["delay_ms"])
        self.assertEqual(self.BOOK, self.book(new))

    def clone(self):
        import importlib.util
        sys.modules["core"]._labids = {"at": 0, "map": {}}
        live = types.SimpleNamespace(can_edit=lambda u: None)
        with patch.dict(sys.modules, {"live": live, "store": types.ModuleType("store")}):
            spec = importlib.util.spec_from_file_location("labs_for_copy", os.path.join(HERE.parents[1], "labs.py"))
            labs = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(labs)
            with patch.object(labs, "allowed", lambda *a: None):
                got = labs.r_clone(types.SimpleNamespace(user={}, body={"path": "/one.yaml"}, cookie=""))
        self.assertEqual("/one-copy.yaml", got["path"])
        new = labstore.id_of(sys.modules["core"].LABS + got["path"])
        self.assertNotEqual(OLD, new)
        return new

    START = {"name": "start", "created": 1766400000, "by": "teacher",
             "nodes": {"1": {"name": "R1", "data": "hostname R1\ninterface e0/0\n ip address 10.0.0.1 255.255.255.252\n"},
                       "2": {"name": "R2", "data": ""}}, "twinax_configset": 1}      # without it the page offers no Apply (agy F-05)

    def sets_of(self, lab_id):
        d = self.core.SETDIR + "/" + lab_id
        return {f: self.json.load(open(d + "/" + f)) for f in sorted(os.listdir(d))} if os.path.isdir(d) else {}

    def give_it_sets(self):
        os.makedirs(self.core.SETDIR + "/" + OLD)
        self.json.dump(self.START, open(self.core.SETDIR + f"/{OLD}/start.json", "w"))
        self.json.dump({**self.START, "name": "100", "nodes": {"1": self.START["nodes"]["1"], "7": {"name": "gone", "data": "x"}}},
                       open(self.core.SETDIR + f"/{OLD}/100.json", "w"))
        open(self.core.SETDIR + f"/{OLD}/.start.json.tmp", "w").write('{"name": "half')     # a save a cut left half done

    def test_the_config_sets_go_with_the_lab(self):
        """A35 (12-21): an exported lab left its config sets behind, without a word."""
        self.give_it_sets()
        text = self.lf.text(self.path)
        self.assertIn("ip address 10.0.0.1", text)
        got, _ = self.back(text)
        self.assertEqual({}, got)
        sets = self.sets_of(NEW)
        self.assertEqual(["100.json", "start.json"], sorted(sets))
        self.assertEqual(self.START, sets["start.json"])
        self.assertEqual(["1"], list(sets["100.json"]["nodes"]), "a device the lab no longer has is dropped")
        self.assertEqual("100", sets["100.json"]["name"])

    def test_a_duplicate_keeps_its_config_sets(self):
        self.give_it_sets()
        new = self.clone()
        self.assertEqual(self.START, self.sets_of(new)["start.json"])

    def test_a_hostile_config_set_is_left_out_and_named(self):
        with self.assertLogs(level="WARNING"):
            got = self.lf.put(NEW, labstore.parse(XML.encode()).tree.getroot(), {"config_sets": {
                "../../etc/x": self.START, "fine": self.START, "flat": {"nodes": "x"}, "odd": {"nodes": {"1": {"data": 5}}}}})
        self.assertEqual(3, len(got["left_out"]), got)
        self.assertEqual(["fine.json"], list(self.sets_of(NEW)))
        self.assertFalse(os.path.exists(self.core.DATA + "/etc"))

    def test_a_full_disk_leaves_the_config_sets_out_and_says_so(self):
        self.give_it_sets()
        text = self.lf.text(self.path)
        with patch.object(self.lf.durable, "write", side_effect=OSError(28, "No space left on device")), self.assertLogs(level="WARNING"):
            got, _ = self.back(text)
        self.assertEqual(2, len(got["left_out"]), got)
        self.assertIn("No space left", got["left_out"][0])

    def test_a_lab_with_nothing_beside_it_is_its_own_file(self):
        self.links.forget(OLD)
        os.remove(self.auto.LABDIR + f"/{OLD}.json")
        self.assertEqual(open(self.path).read(), self.lf.text(self.path))

    def test_the_older_format_holds_the_lab_without_what_it_has_no_place_for(self):
        x = self.lf.text(self.path, older=True)
        self.assertTrue(x.lstrip().startswith("<?xml"))
        self.assertEqual([], labstore.lost_between(labstore.tree(self.path), labstore.parse(x.encode()).tree))

    def test_a_hostile_or_broken_part_is_left_out_and_named_never_kept(self):
        with self.assertLogs(level="WARNING"):
            got = self.lf.put(NEW, labstore.parse(XML.encode()).tree.getroot(), {
                "cables": {"../../x": {"color": "#000000"}, "network1": {"color": "url(x)"}, "lab": "no"}, "quality": {"l9-9": {}, "l1-0": {
                    "toward": {"a": {"delay_ms": -5}}}}, "day0": ["not a map"], "surprise": 1})
        self.assertEqual(5, len(got["left_out"]), got)
        self.assertFalse(os.path.exists(self.auto.LABDIR + f"/{NEW}.json"))
        self.assertFalse(self.links.has(NEW))

    def test_a_full_disk_leaves_parts_out_and_says_so_never_an_error_after_the_lab_is_made(self):
        text = self.lf.text(self.path)
        full = OSError(28, "No space left on device")
        with patch.object(self.lf.sys.modules["linkstyle"], "_save", side_effect=full), patch.object(self.links, "set", side_effect=full):
            got, _ = self.back(text)
        self.assertEqual(2, len(got["left_out"]), got)
        self.assertTrue(all("No space left" in x for x in got["left_out"]))

    def test_a_few_aliases_are_read_a_bomb_is_not_taken(self):
        """Final audit E-06: a few aliases can stand for billions of values; its second reader (12): a file with a few is read.
        With PyYAML and without it (no package brings it)."""
        bomb = "a: &a [1, 1, 1, 1, 1, 1, 1, 1, 1, 1]\n" + "".join(f"{chr(98 + i)}: &{chr(98 + i)} [{', '.join(['*' + chr(97 + i)] * 10)}]\n" for i in range(9))
        merges = "a: &a\n  k0: 1\n" + "".join(f"m{i}: &m{i}\n  k{i}: {{x: 1}}\n  l: *{'a' if i == 0 else f'm{i-1}'}\n  r: *{'a' if i == 0 else f'm{i-1}'}\n" for i in range(40))
        few = ("defaults: &d\n  device: iosv\n  memory: 1024\nlist: &l [a, b]\nnodes:\n  r1:\n    <<: *d\n    memory: 2048\n  r2: *d\n"
               "links:\n- &one\n  r1: 10.0.0.1/24\n- *one\nboth: [*l, c]\ntext: &t |\n  one\n  two\nagain: *t  # the same\n")
        want = {"defaults": {"device": "iosv", "memory": 1024}, "list": ["a", "b"], "nodes": {"r1": {"device": "iosv", "memory": 2048}, "r2": {"device": "iosv", "memory": 1024}},
                "links": [{"r1": "10.0.0.1/24"}] * 2, "both": [["a", "b"], "c"], "text": "one\ntwo\n", "again": "one\ntwo\n"}
        for without in (False, True):
            with patch.dict(sys.modules, {"yaml": None} if without else {}):
                got = self.lf._other_yaml(few)
                self.assertEqual(got, want, without)
                self.assertIsNot(got["nodes"]["r2"], got["defaults"])
                for bad in (bomb, merges, "a: &a [*a]\nb: *a\n" if without else "a: &a\n- *a\n", "a: *nope\n"):
                    self.assertIsNone(self.lf._other_yaml(bad), without)
                self.assertEqual(self.lf._other_yaml("r1: {image: &img frr:10}\nl: [&x 5, *x]\nr2: {image: *img}\n"),
                                 {"r1": {"image": "frr:10"}, "l": [5, 5], "r2": {"image": "frr:10"}}, without)
                self.assertEqual(self.lf._other_yaml("r1: {image: &img \"frr:10\"}\nl: [&x 'it''s', *x, &n \"5\"]\nr2: {image: *img, n: *n}\n"),
                                 {"r1": {"image": "frr:10"}, "l": ["it's", "it's", "5"], "r2": {"image": "frr:10", "n": "5"}}, without)
        from labyaml.yamlsub import YamlError, loads
        with self.assertRaises(YamlError):
            loads("a: &a 1\nb: *a\n")                          # a lab file of twinax's own: still refused
        self.assertEqual(self.lf._other_yaml("a: [1, 1]\n"), {"a": [1, 1]})

    def test_a_file_that_is_no_lab_is_said_in_a_sentence(self):
        for t in ("services: {}\n", "", "\x00", "<html/>"):
            with self.assertRaises(self.lf.Fail) as e:
                self.lf.read(t)
            self.assertEqual(400, e.exception.code)


if __name__ == "__main__":
    unittest.main()

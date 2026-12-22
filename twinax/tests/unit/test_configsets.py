import importlib.util, json, os, sys, tempfile, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.EXTRA_ROUTES = {}
fake_core.SENT = object()
fake_core.need_lab = lambda user: user["lab"]
fake_core.lab_uuid = lambda lab, cookie: lab


class FakeFail(Exception):
    def __init__(self, code, message):
        self.code, self.msg = code, message


fake_core.Fail = FakeFail
with patch.dict(sys.modules, {"core": fake_core}):
    import configsets


class ConfigSets(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = patch.object(configsets, "ROOT", self.temp.name)
        root.start()
        self.addCleanup(root.stop)
        self.lab = "12345678-1234-1234-1234-123456789abc"
        self.ctx = types.SimpleNamespace(user={"lab": self.lab, "username": "editor", "role": "editor"},
                                         cookie="", q={}, body={})
        self.configs = {"1": "hostname one\n", "2": ""}
        self.writes = []
        eve = patch.object(fake_core, "eve", self.eve, create=True)
        eve.start()
        self.addCleanup(eve.stop)

    def eve(self, path, cookie, method="GET", body=None):
        if path.endswith("/configs"):
            return {"status": "success", "data": {n: {"name": "Node " + n} for n in self.configs}}
        if path.endswith("/nodes"):
            return {"status": "success", "data": {n: {} for n in self.configs}}
        node = path.rsplit("/", 1)[-1]
        if "/configs/" in path:
            if method == "PUT":
                self.writes.append((node, body["data"]))
                self.configs[node] = body["data"]
                return {"status": "success"}
            return {"status": "success", "data": {"data": self.configs[node]}}
        if "/nodes/" in path and method == "PUT":
            return {"status": "success"}
        raise AssertionError(path)

    def save(self, name):
        self.ctx.body = {"name": name}
        return configsets.save(self.ctx)

    def test_round_trip_diff_rename_apply_and_delete(self):
        self.save("baseline")
        self.configs["1"] = "hostname changed\n"
        self.save("attacked")
        self.ctx.q = {"a": "baseline", "b": "attacked"}
        diff = configsets.diff(self.ctx)
        self.assertIn("-hostname one", diff["nodes"][0]["diff"])
        self.assertIn("+hostname changed", diff["nodes"][0]["diff"])
        self.ctx.body = {"name": "baseline", "new_name": "original"}
        configsets.rename(self.ctx)
        self.assertEqual([s["name"] for s in configsets.list_sets(self.ctx)["sets"]], ["attacked", "original"])
        self.ctx.body = {"name": "original"}
        configsets.apply(self.ctx)
        self.assertEqual(self.configs["1"], "hostname one\n")
        self.assertIn(("2", ""), self.writes)
        configsets.delete(self.ctx)
        self.assertEqual([s["name"] for s in configsets.list_sets(self.ctx)["sets"]], ["attacked"])

    def test_existing_format_is_compatible_and_labs_are_isolated(self):
        self.save("baseline")
        path = os.path.join(self.temp.name, self.lab, "baseline.json")
        with open(path) as f:
            saved = json.load(f)
        self.assertEqual(saved["nodes"]["1"], {"name": "Node 1", "data": "hostname one\n"})
        self.ctx.user["lab"] = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        self.assertEqual(configsets.list_sets(self.ctx)["sets"], [])
        self.ctx.body = {"name": "baseline"}
        with self.assertRaises(FakeFail) as exc:
            configsets.apply(self.ctx)
        self.assertEqual(exc.exception.code, 404)

    def test_bad_names_ids_duplicates_and_symlinks_are_rejected(self):
        for name in ("../escape", "/absolute", "", "a/b", None, 123):
            with self.subTest(name=name), self.assertRaises(FakeFail):
                self.save(name)
        self.save("baseline")
        with self.assertRaises(FakeFail) as exc:
            self.save("baseline")
        self.assertEqual(exc.exception.code, 409)
        self.ctx.user["lab"] = "../escape"
        with self.assertRaises(FakeFail):
            configsets.list_sets(self.ctx)
        self.ctx.user["lab"] = self.lab
        os.symlink(os.path.join(self.temp.name, "outside"), os.path.join(self.temp.name, self.lab, "link.json"))
        self.ctx.body = {"name": "link"}
        with self.assertRaises(FakeFail):
            configsets.delete(self.ctx)

    def test_upstream_failure_does_not_save_empty_snapshot(self):
        with patch.object(fake_core, "eve", return_value={"status": "fail", "message": "denied"}):
            with self.assertRaises(FakeFail):
                self.save("failed")
        self.assertEqual(configsets.list_sets(self.ctx)["sets"], [])

    def test_empty_config_returned_as_null_is_saved(self):
        original = self.eve
        def eve(path, cookie, method="GET", body=None):
            if path.endswith("/configs/2") and method == "GET":
                return {"status": "success", "data": {"data": None}}
            return original(path, cookie, method, body)
        with patch.object(fake_core, "eve", eve):
            self.save("empty")
        self.ctx.body = {"name": "empty"}
        configsets.apply(self.ctx)
        self.assertIn(("2", ""), self.writes)

    def test_diff_distinguishes_last_line_without_newline(self):
        self.configs["1"] = "hostname one"
        self.save("before")
        self.configs["1"] = "hostname two"
        self.save("after")
        self.ctx.q = {"a": "before", "b": "after"}
        text = configsets.diff(self.ctx)["nodes"][0]["diff"]
        self.assertIn("-hostname one\n\\ No newline at end of file\n", text)
        self.assertIn("+hostname two\n\\ No newline at end of file\n", text)

    def test_apply_reports_failure_without_claiming_success(self):
        self.save("baseline")
        original = self.eve
        def eve(path, cookie, method="GET", body=None):
            if path.endswith("/configs/2") and method == "PUT":
                return {"status": "fail"}
            return original(path, cookie, method, body)
        self.ctx.body = {"name": "baseline"}
        with patch.object(fake_core, "eve", eve), self.assertRaises(FakeFail) as exc:
            configsets.apply(self.ctx)
        self.assertIn("1 device", exc.exception.msg)

    def test_rename_collision_and_missing_sets_do_not_destroy_data(self):
        self.save("one")
        self.save("two")
        self.ctx.body = {"name": "one", "new_name": "two"}
        with self.assertRaises(FakeFail) as exc:
            configsets.rename(self.ctx)
        self.assertEqual(exc.exception.code, 409)
        self.assertEqual(len(configsets.list_sets(self.ctx)["sets"]), 2)
        self.ctx.body = {"name": "missing"}
        with self.assertRaises(FakeFail) as exc:
            configsets.delete(self.ctx)
        self.assertEqual(exc.exception.code, 404)

    def test_invalid_body_and_user_cannot_change(self):
        for handler in (configsets.save, configsets.apply, configsets.rename, configsets.delete):
            self.ctx.body = []
            with self.subTest(handler=handler.__name__), self.assertRaises(FakeFail) as exc:
                handler(self.ctx)
            self.assertEqual(exc.exception.code, 400)
            self.ctx.body = {"name": "x"}
            self.ctx.user["role"] = "user"
            with self.assertRaises(FakeFail) as exc:
                handler(self.ctx)
            self.assertEqual(exc.exception.code, 403)
            self.ctx.user["role"] = "editor"

    def test_listing_skips_corruption_and_reuses_unchanged_metadata(self):
        self.save("good")
        path = os.path.join(self.temp.name, self.lab)
        for name, content in (("bad.json", "{"), ("missing.json", '{"name":"missing","nodes":{}}'),
                              ("invalid.json", '{"name":"invalid","created":1,"nodes":{"x":{"data":""}}}'),
                              ("date.json", '{"name":"date","created":' + "9" * 400 + ',"nodes":{}}')):
            with open(os.path.join(path, name), "w") as f:
                f.write(content)
        first = configsets.list_sets(self.ctx)
        self.assertEqual([s["name"] for s in first["sets"]], ["good"])
        self.assertEqual(first["skipped"], ["bad", "date", "invalid", "missing"])
        with patch.object(configsets, "read_set", wraps=configsets.read_set) as read:
            self.assertEqual(configsets.list_sets(self.ctx), first)
            self.assertEqual(read.call_count, 0)
            with open(os.path.join(path, "bad.json"), "w") as f:
                json.dump({"name": "bad", "created": 1, "nodes": {}}, f)
            updated = configsets.list_sets(self.ctx)
            self.assertEqual([s["name"] for s in updated["sets"]], ["bad", "good"])
            self.assertEqual(updated["skipped"], ["date", "invalid", "missing"])
            self.assertEqual(read.call_count, 1)

    def test_download_returns_saved_json_and_rejects_bad_names(self):
        self.save("baseline")
        calls = []
        self.ctx.handler = types.SimpleNamespace(reply=lambda *a, **kw: calls.append((a, kw)))
        self.ctx.q = {"name": "baseline"}
        self.assertIs(configsets.download(self.ctx), fake_core.SENT)
        self.assertEqual(json.loads(calls[0][1]["raw"])["nodes"]["1"]["data"], "hostname one\n")
        self.assertIn('filename="baseline.json"', calls[0][1]["extra"]["Content-Disposition"])
        for name in ("../escape", "missing"):
            self.ctx.q = {"name": name}
            with self.assertRaises(FakeFail):
                configsets.download(self.ctx)

    def test_export_first_checks_failure_before_saving(self):
        original = self.eve
        calls = []
        def eve(path, cookie, method="GET", body=None):
            calls.append((path, method))
            if path.endswith("/nodes/export"):
                return {"status": "success"}
            return original(path, cookie, method, body)
        self.ctx.body = {"name": "exported", "export": True}
        with patch.object(fake_core, "eve", eve):
            configsets.save(self.ctx)
        self.assertTrue(calls[0][0].endswith("/nodes/export"))
        self.assertEqual(calls[0][1], "PUT")
        self.ctx.body["name"] = "failed"
        with patch.object(fake_core, "eve", return_value={"status": "fail"}), self.assertRaises(FakeFail):
            configsets.save(self.ctx)
        self.assertFalse(os.path.exists(os.path.join(self.temp.name, self.lab, "failed.json")))

    def test_older_sets_are_listed_and_both_formats_reset(self):
        self.save("new")
        lab_dir = os.path.join(self.temp.name, self.lab)
        with open(os.path.join(lab_dir, "older.json"), "w") as f:
            json.dump({"name": "older", "lab": self.lab, "created": 1, "by": "editor",
                       "nodes": {"1": {"name": "Node 1", "data": "older config"}}}, f)
        result = {s["name"]: s for s in configsets.list_sets(self.ctx)["sets"]}
        self.assertFalse(result["new"]["older"])
        self.assertTrue(result["older"]["older"])
        spec = importlib.util.spec_from_file_location("configsets_test_core", os.path.join(
            os.path.dirname(__file__), "..", "..", "core.py"))
        real_core = importlib.util.module_from_spec(spec)
        with patch("os.makedirs"):
            spec.loader.exec_module(real_core)
        fake_live, fake_engine = types.ModuleType("live"), types.ModuleType("engine")      # the reset's stop and wipe: the engine's
        fake_live.verb_and_wait = lambda lab, verb, nodes, user, cookie=None: {n: (True, verb) for n in nodes}
        fake_live.inflight, fake_live.last_result = (lambda lab_id: {}), (lambda lab_id, n: None)
        fake_engine.get = lambda path: types.SimpleNamespace(tree=types.SimpleNamespace(getroot=lambda: {"id": self.lab}))
        with patch.object(real_core, "SETDIR", self.temp.name), \
             patch.object(real_core, "lab_uuid", return_value=self.lab), \
             patch.object(real_core, "lab_nodes", lambda lab: {"1": {}}), \
             patch.dict(sys.modules, {"live": fake_live, "engine": fake_engine}), \
             patch.object(real_core, "eve", side_effect=self.eve):
            for name in ("new", "older"):
                self.configs["1"] = "changed"
                real_core.lab_reset(self.ctx.user, "", {"config_set": name, "start": False})
                self.assertEqual(self.configs["1"], "hostname one\n" if name == "new" else "older config")


if __name__ == "__main__":
    unittest.main()

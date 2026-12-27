"""The engine API's day-0 routes and the palette read (engine step 7): GET fills the device's popup with every file, PUT
keeps the user's text (the lab's own startup config through EVE-NG, as its own editor does), DELETE gives a file back to
its type, sizes are refused with the limit named; the palette lists installed templates and the shipped light types."""
import importlib.util, os, shutil, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import day0files, devtypes, unl

LAB = "8389f4fd-5044-466e-bccc-9cb9c2bfee39"          # the id of the real old lab file in fixtures/sample.unl


class Fail(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status, self.msg = status, msg


class Ctx:
    def __init__(self, user, cookie, q, body, handler):
        self.user, self.cookie, self.q, self.body, self.handler = user, cookie, q, body, handler


class Routes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        with open(os.path.join(HERE, "fixtures", "sample.unl")) as f:
            self.tree = unl.load(f.read())
        self.eve_calls, self.events = [], []
        core = types.ModuleType("core")
        core.DATA, core.LABS, core.Fail, core.Ctx = self.tmp, "/labs", Fail, Ctx
        core.PATTERN_ROUTES, core.EXTRA_ROUTES = [], {}
        core.lab_paths = lambda ids: {LAB: "/x.yaml"} if LAB in ids else {}
        core.need_admin = lambda user: None

        def eve(path, cookie, method="GET", body=None):
            self.eve_calls.append((method, path, body))
            if method == "PUT" and "/configs/" in path:             # EVE-NG keeps it in the lab file, base64
                import base64
                nid = path.rsplit("/", 1)[1]
                obj = self.tree.getroot().find("objects")
                cfgs = obj.find("configs")
                for c in cfgs.findall(f"config[@id='{nid}']"):
                    cfgs.remove(c)
                if body["data"]:
                    import xml.etree.ElementTree as ET
                    e = ET.SubElement(cfgs, "config", id=nid)
                    e.text = base64.b64encode(body["data"].encode()).decode()
            return {"status": "success"}
        core.eve = eve
        self.lab = types.SimpleNamespace(version=1, path="/labs/x.yaml", tree=self.tree, reload_if_changed=lambda: None,
                                         emit=lambda payload, by, prev=None: self.events.append(payload))
        engine = types.ModuleType("engine")
        engine.get = lambda path: self.lab
        enginetypes = types.ModuleType("enginetypes")
        enginetypes.STORE = devtypes.Store(self.tmp, shipped_dir=os.path.join(HERE, "..", "..", "devtypes"))
        self.p = patch.dict(sys.modules, {"core": core, "conrecm": types.ModuleType("conrecm"), "enginetypes": enginetypes, "engine": engine})
        self.p.start()
        self.addCleanup(self.p.stop)
        day0files._store = None
        self.addCleanup(setattr, day0files, "_store", None)
        spec = importlib.util.spec_from_file_location("enginev1_day0_test", os.path.join(HERE, "..", "..", "enginev1.py"))
        self.v1 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.v1)
        self.core = core
        self.disk = {}
        p = patch.object(self.v1, "facts", lambda lab, user: {"has_disk": dict(self.disk)})
        p.start()
        self.addCleanup(p.stop)
        # node 1 of the old lab is a VPCS; for these routes it is an IOL (a type whose startup config is the lab's)
        self.tree.getroot().find("topology/nodes/node[@id='1']").set("template", "iol")

    def call(self, method, path, body=None, role="admin"):
        for m, rx, fn in self.core.PATTERN_ROUTES:
            hit = rx.fullmatch(path) if m == method else None
            if hit:
                c = Ctx({"role": role, "lab": "/x.yaml", "username": "moh", "tenant": 0}, "ck", {}, body or {}, None)
                c.m = hit
                return fn(c)
        raise AssertionError(f"no route for {method} {path}")

    def test_the_popup_opens_filled_with_the_saved_startup_config_marked_as_yours(self):
        r = self.call("GET", f"/v1/labs/{LAB}/nodes/1/day0")
        self.assertEqual(r["type"], "iol")
        f = r["files"][0]
        self.assertEqual((f["name"], f["text"], f["altered"], f["source"]), ("startup-config", "hostname PC1", True, "lab"))
        self.assertFalse(r["booted"])
        self.assertFalse(r["config_on"])                     # the old lab's node boots without it (config="0"), as before
        self.disk["1"] = True
        self.assertIn("next first boot", self.call("GET", f"/v1/labs/{LAB}/nodes/1/day0")["note"])

    def test_a_put_keeps_the_users_text_in_the_lab_file_and_a_delete_gives_it_back_to_the_type(self):
        self.tree.getroot().find("topology/nodes/node[@id='2']").set("template", "iol")
        r = self.call("PUT", f"/v1/labs/{LAB}/nodes/2/day0/startup-config", {"text": "hostname SW2\n"})
        self.assertIn(("PUT", "/api/labs/x.yaml/configs/2", {"data": "hostname SW2\n", "boot": True}), self.eve_calls)
        r = self.call("GET", f"/v1/labs/{LAB}/nodes/2/day0")
        self.assertEqual((r["files"][0]["text"], r["files"][0]["altered"]), ("hostname SW2\n", True))
        self.assertEqual(self.events[-1]["op"], "day0_files")
        puts = len([c for c in self.eve_calls if c[0] == "PUT"])
        with self.assertRaises(Fail) as e:                   # review 1, item 3: IOL's type has no text of its own: never
            self.call("DELETE", f"/v1/labs/{LAB}/nodes/2/day0/startup-config")   # a saved config replaced by nothing
        self.assertEqual(e.exception.status, 409)
        self.assertEqual(len([c for c in self.eve_calls if c[0] == "PUT"]), puts)
        self.assertEqual(unl.startup_config(self.tree, 2), "hostname SW2\n")
        self.assertFalse(self.call("GET", f"/v1/labs/{LAB}/nodes/2/day0")["files"][0]["reset"])

    def test_a_reset_that_is_offered_keeps_the_old_text_first(self):
        t = {"day0": {"files": [{"name": "startup-config", "how": "file", "lab_config": True, "template": "hostname {hostname}\n"}]}}
        with patch.object(sys.modules["enginetypes"].STORE, "get", lambda tid: {"id": tid, **t}):
            r = self.call("DELETE", f"/v1/labs/{LAB}/nodes/1/day0/startup-config")
        self.assertEqual(self.eve_calls[-1], ("PUT", "/api/labs/x.yaml/configs/1", {"data": "hostname PC1\n", "boot": True}))
        kept = os.path.join(self.tmp, r["kept"])
        self.assertEqual(open(kept).read(), "hostname PC1")                       # the saved config, kept before it went
        self.assertEqual(r["files"][0]["source"], "generator")                   # it follows the type now

    def test_a_text_its_type_no_longer_takes_can_go_and_is_kept_first(self):
        """Review 2, item 3: an orphan file is never stuck (it followed every clone and export)."""
        st = day0files.store()
        st.put(LAB, 1, {"day0": {"files": [{"name": "old.conf", "how": "file"}]}}, "old.conf", "kept text\n")
        f = next(x for x in self.call("GET", f"/v1/labs/{LAB}/nodes/1/day0")["files"] if x["name"] == "old.conf")
        self.assertTrue(f["orphan"] and f["reset"])
        r = self.call("DELETE", f"/v1/labs/{LAB}/nodes/1/day0/old.conf")
        self.assertFalse(any(x["name"] == "old.conf" for x in r["files"]))
        self.assertEqual(open(os.path.join(self.tmp, r["kept"])).read(), "kept text\n")

    def test_the_lab_file_is_the_only_keeper_of_its_startup_config(self):
        """Review 1, item 4: a config removed from the lab (EVE's editor, a restored save point) never comes back from twinax."""
        self.tree.getroot().find("topology/nodes/node[@id='2']").set("template", "iol")
        self.call("PUT", f"/v1/labs/{LAB}/nodes/2/day0/startup-config", {"text": "hostname SW2\n"})
        day0files.store().generated(LAB, 2, "startup-config", "hostname GEN\n")
        cfgs = self.tree.getroot().find("objects/configs")
        for c in cfgs.findall("config[@id='2']"):
            cfgs.remove(c)                                    # cleared in EVE's own editor
        r = self.call("GET", f"/v1/labs/{LAB}/nodes/2/day0")
        self.assertEqual((r["files"][0]["text"], r["files"][0]["source"]), ("", "none"))
        st, t = day0files.store(), sys.modules["enginetypes"].STORE.get("iol")
        self.assertIsNone(st.delivery(LAB, 2, t, "SW2", None, config_on=True))   # nothing reaches the device
        self.assertNotIn("startup-config", st._load(LAB, 2)["altered"])

    def test_bytes_that_are_not_text_are_kept_as_bytes(self):
        import base64
        cfgs = self.tree.getroot().find("objects/configs")
        import xml.etree.ElementTree as ET
        ET.SubElement(cfgs, "config", id="3").text = base64.b64encode(b"hostname R\xe93\n").decode()
        self.assertEqual(unl.startup_config(self.tree, 3), b"hostname R\xe93\n")
        self.tree.getroot().find("topology/nodes/node[@id='3']").set("template", "iol")
        r = self.call("GET", f"/v1/labs/{LAB}/nodes/3/day0")
        f = r["files"][0]
        self.assertTrue(f["binary"] and not f["editable"])
        self.assertEqual(base64.b64decode(f["b64"]), b"hostname R\xe93\n")
        with self.assertRaises(Fail) as e:
            self.call("PUT", f"/v1/labs/{LAB}/nodes/3/day0/startup-config", {"text": "hostname R3\n"})
        self.assertIn(e.exception.status, (400, 409))
        d = day0files.store().delivery(LAB, 3, sys.modules["enginetypes"].STORE.get("iol"), "R3", unl.startup_config(self.tree, 3))
        self.assertEqual(base64.b64decode(d["files"][0]["b64"]), b"hostname R\xe93\n")

    def test_a_file_too_big_is_refused_and_nothing_is_written(self):
        with self.assertRaises(Fail) as e:
            self.call("PUT", f"/v1/labs/{LAB}/nodes/1/day0/startup-config", {"text": "x" * (256 * 1024 + 1)})
        self.assertEqual(e.exception.status, 400)
        self.assertIn("at most", e.exception.msg)
        self.assertFalse(any(m == "PUT" for m, _, _ in self.eve_calls))
        with self.assertRaises(Fail) as e:
            self.call("PUT", f"/v1/labs/{LAB}/nodes/1/day0/nonesuch", {"text": "x"})
        self.assertEqual(e.exception.status, 404)

    def test_the_route_table_names_them(self):
        api = self.v1.openapi()
        for p in ("/api/twinax/v1/labs/{lab}/nodes/{id}/day0", "/api/twinax/v1/labs/{lab}/nodes/{id}/day0/{file}", "/api/twinax/v1/palette",
                  "/api/twinax/v1/types/{type}/image"):
            self.assertIn(p, api["paths"])

    def test_palette_entries_installed_templates_and_shipped_light_types(self):
        st = devtypes.Store(tempfile.mkdtemp(), shipped_dir=os.path.join(HERE, "..", "..", "devtypes"))
        listed = {"iol": "Cisco IOL", "viosl2": "Cisco vIOS Switch", "csr1000v": "Cisco CSR1000v.missing", "mylinux": "My Linux"}
        info = {"mylinux": {"icon": "Server.png", "category": "Servers"}}
        rows = {"iol": {"ready_s": 7.2, "ram_mb": 180}}
        e = self.v1.palette_entries(listed, info, {"mylinux"}, st, rows.get, lambda t: (t.get("get") or {}).get("recipe") == "svc-dns")
        ids = {x["id"]: x for x in e}
        self.assertNotIn("csr1000v", ids)                    # an EVE template with no image: left out, as the device list did
        self.assertTrue(ids["iol"]["measured"] and ids["iol"]["ready_s"] == 7.2)
        self.assertTrue(ids["mylinux"]["custom"])
        for tid in ("frr", "linux-host", "svc-dns", "svc-radius", "svc-syslog", "vyos"):
            self.assertTrue(ids[tid]["light"], tid)
        self.assertTrue(ids["svc-dns"]["installed"])
        self.assertEqual(ids["frr"]["get"], "pull")
        self.assertEqual(ids["svc-radius"]["kind"], "service")

    def test_the_image_route_starts_a_get_and_says_how_it_goes(self):
        import getimage
        with patch.object(getimage, "start", lambda tid, t: {"state": "running", "how": t["get"]["how"]}), \
                patch.object(getimage, "installed", lambda t: False):
            self.assertEqual(self.call("POST", "/v1/types/svc-dns/image")["how"], "build")
            self.assertFalse(self.call("GET", "/v1/types/svc-dns/image")["installed"])
        with self.assertRaises(Fail):
            self.call("POST", "/v1/types/viosl2/image")       # not a shipped light type: nothing to get


class Review3(Routes):
    """Review of the rebased part 7 (12-02): items 4, 6, 9, 10."""
    def test_a_guide_type_says_where_on_the_get_the_tile_reads(self):
        import getimage
        with patch.object(getimage, "installed", lambda t: False):
            r = self.call("GET", "/v1/types/vyos/image")
        self.assertTrue(r["guide"]["url"].startswith("https://"))
        self.assertTrue(r["guide"]["text"])
        with patch.object(getimage, "installed", lambda t: False):
            self.assertNotIn("guide", self.call("GET", "/v1/types/svc-dns/image"))

    def test_the_role_user_cannot_write_or_reset_a_day0_file(self):
        self.tree.getroot().find("topology/nodes/node[@id='2']").set("template", "iol")
        for method, body in (("PUT", {"text": "hostname X\n"}), ("DELETE", None)):
            with self.assertRaises(Fail) as e:
                self.call(method, f"/v1/labs/{LAB}/nodes/2/day0/startup-config", body, role="user")
            self.assertEqual(e.exception.status, 403)
        self.assertEqual(self.eve_calls, [])

    def test_a_failed_template_list_never_becomes_a_palette_of_six(self):
        self.core.eve = lambda path, cookie, method="GET", body=None: {"status": "fail", "message": "Session timed out"}
        with self.assertRaises(Fail) as e:
            self.call("GET", "/v1/palette")
        self.assertEqual(e.exception.status, 502)

    def test_loading_getimage_removes_nothing(self):
        import importlib, getimage
        with patch.object(getimage, "sweep", side_effect=AssertionError("swept at import")):
            src = open(getimage.__file__).read()
        self.assertNotRegex(src, r"(?m)^sweep\(")


if __name__ == "__main__":
    unittest.main()

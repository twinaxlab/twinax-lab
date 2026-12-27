"""day0files: several named day-0 files per device and the altered mark (engine step 7, Task 1; proof X4).
A file the user changed is never overwritten by a type update, a generator run or an upgrade; one the user did not
change follows them; "back to the type's" is one action. An existing lab's saved startup config keeps working."""
import json, os, shutil, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import day0files, devtypes, unl

LAB = "9858adcd-0000-4000-8000-000000000001"
CLOUD = {"id": "linux-host", "day0": {"files": [{"name": "user-data", "how": "disk", "template": "#cloud-config\nhostname: {hostname}\n"},
                                                  {"name": "meta-data", "how": "disk", "template": "instance-id: {instance}\n"}],
                                       "disk": {"label": "cidata", "format": "vfat"}}}
IOL = {"id": "iol", "day0": {"files": [{"name": "startup-config", "how": "file", "path": "startup-config", "lab_config": True,
                                         "generator": True, "argv": ["-c", "{file}"]}]}}


def _read(path):
    with open(path) as f:
        return f.read()


def text_of(files, name):
    return next(f for f in files if f["name"] == name)


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.st = day0files.Store(self.root)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)


class Altered(Base):
    def test_two_files_for_one_device_from_its_type(self):
        fs = self.st.files(LAB, 3, CLOUD, "web-1")
        self.assertEqual([f["name"] for f in fs], ["user-data", "meta-data"])
        self.assertEqual(text_of(fs, "user-data")["text"], "#cloud-config\nhostname: web-1\n")
        self.assertEqual(text_of(fs, "meta-data")["text"], "instance-id: twinax-9858adcd-3\n")
        self.assertTrue(all(not f["altered"] and f["source"] == "type" for f in fs))

    def test_x4_untouched_files_follow_the_generator_and_the_type_the_edited_one_stays(self):
        gen = {"how": "file", "name": "cfg", "generator": True, "template": "! type v1 {hostname}\n"}
        t1 = {"id": "x", "day0": {"files": [gen]}}
        self.st.plan(LAB, {n: {"cfg": f"plan A for {n}\n"} for n in range(1, 7)})
        self.st.put(LAB, 4, t1, "cfg", "my own config\n")                       # one file edited by hand
        kept = self.st.plan(LAB, {n: {"cfg": f"plan B for {n}\n"} for n in range(1, 7)})   # the generator re-run
        self.assertEqual(kept, {4: ["cfg"]})
        t2 = {"id": "x", "day0": {"files": [{**gen, "template": "! type v2 {hostname}\n"}]}}   # a deploy with a new type default
        for n in range(1, 7):
            f = text_of(self.st.files(LAB, n, t2, f"r{n}"), "cfg")
            if n == 4:
                self.assertEqual((f["text"], f["altered"], f["source"]), ("my own config\n", True, "yours"))
            else:
                self.assertEqual((f["text"], f["altered"]), (f"plan B for {n}\n", False))
        self.assertTrue(self.st.reset(LAB, 4, "cfg"))                            # back to the type's (the generator's)
        self.assertEqual(text_of(self.st.files(LAB, 4, t2, "r4"), "cfg")["text"], "plan B for 4\n")

    def test_a_file_never_planned_follows_the_type_when_the_type_changes(self):
        t2 = {"id": "linux-host", "day0": {"files": [{**CLOUD["day0"]["files"][0], "template": "#cloud-config\nfqdn: {hostname}.lab\n"},
                                                      CLOUD["day0"]["files"][1]]}}
        self.st.put(LAB, 3, CLOUD, "meta-data", "instance-id: mine\n")
        fs = self.st.files(LAB, 3, t2, "web-1")
        self.assertEqual(text_of(fs, "user-data")["text"], "#cloud-config\nfqdn: web-1.lab\n")
        self.assertEqual(text_of(fs, "meta-data")["text"], "instance-id: mine\n")

    def test_a_file_the_type_no_longer_names_is_still_listed(self):
        self.st.put(LAB, 3, CLOUD, "user-data", "#cloud-config\n")
        fs = self.st.files(LAB, 3, {"id": "linux-host", "day0": {"files": []}}, "web-1")
        self.assertEqual(fs[0]["name"], "user-data")
        self.assertTrue(fs[0]["orphan"] and fs[0]["altered"])

    def test_lab_delete_forgets_and_node_delete_sets_aside(self):
        self.st.put(LAB, 3, CLOUD, "user-data", "#cloud-config\n")
        self.st.put(LAB, 4, CLOUD, "user-data", "#cloud-config\n")
        self.assertTrue(self.st.set_aside(LAB, 3))
        self.assertFalse(text_of(self.st.files(LAB, 3, CLOUD, "new"), "user-data")["altered"])   # a new device 3 starts clean
        self.assertEqual(len(os.listdir(os.path.join(self.root, LAB, "deleted"))), 1)           # and the text is kept aside
        self.st.forget(LAB)
        self.assertFalse(os.path.exists(os.path.join(self.root, LAB)))
        self.assertEqual(self.st.labs(), [])


class Limits(Base):
    def test_a_file_too_big_for_its_way_is_refused_with_the_limit_never_cut(self):
        with self.assertRaises(day0files.Refused) as e:
            self.st.put(LAB, 3, CLOUD, "user-data", "x" * (64 * 1024 + 1))
        self.assertIn("65536 bytes", str(e.exception))
        self.assertFalse(text_of(self.st.files(LAB, 3, CLOUD, "w"), "user-data")["altered"])

    def test_a_type_may_lower_the_limit(self):
        t = {"day0": {"files": [{"name": "f", "how": "file", "max_bytes": 10}]}}
        with self.assertRaises(day0files.Refused) as e:
            self.st.put(LAB, 3, t, "f", "12345678901")
        self.assertIn("at most 10 bytes", str(e.exception))

    def test_characters_per_way(self):
        con = {"name": "c", "how": "console", "max_bytes": 100}
        env = {"name": "e", "how": "env", "max_bytes": 100}
        for f, text in ((day0files.declared({"day0": {"files": [con]}})[0], "hostname é\n"),
                        (day0files.declared({"day0": {"files": [env]}})[0], "not a pair\n"),
                        (day0files.declared({"day0": {"files": [{"name": "d", "how": "disk"}]}})[0], "a\x00b")):
            with self.assertRaises(day0files.Refused):
                day0files.check(f, text)
        day0files.check(day0files.declared({"day0": {"files": [env]}})[0], "# comment\nA=1\n\nB_2=x y\n")

    def test_a_file_that_is_not_editable_is_refused(self):
        t = {"day0": {"files": [{"name": "meta", "how": "disk", "editable": False}]}}
        with self.assertRaises(day0files.Refused):
            self.st.put(LAB, 3, t, "meta", "x")

    def test_bad_names_and_ways_are_left_out_of_a_type(self):
        t = {"day0": {"files": [{"name": "../x", "how": "file"}, {"name": "ok", "how": "telepathy"}, {"name": "ok", "how": "file"},
                                {"name": "ok", "how": "disk"}]}}
        self.assertEqual([(f["name"], f["how"]) for f in day0files.declared(t)], [("ok", "file")])

    def test_the_template_fills_only_its_own_fields(self):
        self.assertEqual(day0files.render("{hostname} {password} {node}", day0files.context(LAB, 5, "R 1")), "R-1 {password} 5")


class OldLab(Base):
    """A real lab file from before step 7 (tests/unit/fixtures/sample.unl): its node 1 keeps a startup config."""
    def setUp(self):
        super().setUp()
        with open(os.path.join(HERE, "fixtures", "sample.unl")) as f:
            self.raw = f.read()
        self.tree = unl.load(self.raw)

    def test_the_saved_startup_config_is_the_users_and_reaches_the_device(self):
        cfg = unl.startup_config(self.tree, 1)
        self.assertEqual(cfg, "hostname PC1")
        f = text_of(self.st.files(LAB, 1, IOL, "PC1", cfg), "startup-config")
        self.assertEqual((f["text"], f["altered"], f["source"]), ("hostname PC1", True, "lab"))
        self.assertIsNone(unl.startup_config(self.tree, 2))
        d = self.st.delivery(LAB, 1, IOL, "PC1", cfg, config_on=True)
        self.assertEqual(d["files"][0]["text"], "hostname PC1")
        self.assertIsNone(self.st.delivery(LAB, 1, IOL, "PC1", cfg, config_on=False))    # EVE's rule: config="0" boots without it

    def test_a_new_plan_never_changes_the_saved_config_and_the_lab_file_is_never_written(self):
        cfg = unl.startup_config(self.tree, 1)
        self.st.plan(LAB, {1: {"startup-config": "hostname GENERATED\n"}})
        f = text_of(self.st.files(LAB, 1, IOL, "PC1", cfg), "startup-config")
        self.assertEqual(f["text"], "hostname PC1")
        self.assertEqual(unl.dump(self.tree).count("aG9zdG5hbWUgUEMx"), 1)                   # the lab's own text, as it was

    def test_a_config_the_generator_wrote_follows_it_until_someone_edits_it(self):
        self.st.generated(LAB, 2, "startup-config", "hostname PC2\n")
        f = text_of(self.st.files(LAB, 2, IOL, "PC2", "hostname PC2\n"), "startup-config")
        self.assertEqual((f["altered"], f["source"]), (False, "generator"))
        f = text_of(self.st.files(LAB, 2, IOL, "PC2", "hostname PC2\nip routing\n"), "startup-config")   # EVE's editor changed it
        self.assertEqual((f["altered"], f["source"]), (True, "lab"))
        self.assertTrue(self.st.is_generated(LAB, 2, "startup-config", "hostname PC2\n"))
        self.assertFalse(self.st.is_generated(LAB, 2, "startup-config", None))

    def test_a_type_with_no_day0_block_gives_nothing(self):
        self.assertEqual(self.st.files(LAB, 1, {"id": "vpcs"}, "PC1", "hostname PC1"), [])
        self.assertIsNone(self.st.delivery(LAB, 1, {"id": "vpcs"}, "PC1", "hostname PC1"))


class Delivery(Base):
    def test_the_spec_carries_every_file_and_the_disk(self):
        d = self.st.delivery(LAB, 3, CLOUD, "web-1")
        self.assertEqual([f["name"] for f in d["files"]], ["user-data", "meta-data"])
        self.assertEqual(d["disk"], {"label": "cidata", "format": "vfat", "bus": None})

    def test_resolve_carries_day0_to_twinax_builder_only(self):
        view = {"nodes": {1: {"id": 1, "name": "R1", "type": "vpcs", "template": "vpcs", "interfaces": {}}}, "networks": {}}
        st = devtypes.Store(tempfile.mkdtemp(), shipped_dir=os.path.join(HERE, "..", "..", "devtypes"))
        d0 = {"files": [{"name": "x", "how": "file", "path": "x", "text": "y", "argv": []}]}
        master = devtypes.resolve(st, LAB, view, 1, 0, {}, 32769, {}, lambda m: "", lambda k, i: [], day0=d0)
        self.assertNotIn("day0", master)                                              # EVE's builder takes the lab's config itself
        member = devtypes.resolve(st, LAB, view, 1, 0, {}, 32769, {"1": "m1"}, lambda m: "10.0.0.2", lambda k, i: [], day0=d0)
        self.assertEqual(member["day0"], d0)


class Shipped(unittest.TestCase):
    """twinax's own type files for the light types (Task 4): well formed, nothing from Cisco, no password anywhere."""
    def setUp(self):
        self.st = devtypes.Store(tempfile.mkdtemp(), shipped_dir=os.path.join(HERE, "..", "..", "devtypes"))

    def test_every_light_type_is_there_with_how_its_image_is_got(self):
        for tid, how in (("frr", "pull"), ("vyos", "guide"), ("linux-host", "download"), ("svc-dns", "build"),
                         ("svc-radius", "build"), ("svc-syslog", "build")):
            t = self.st.get(tid)
            self.assertEqual(t["get"]["how"], how, tid)
            self.assertIn(t["kind"], devtypes.KINDS, tid)
            self.assertTrue(t.get("light"), tid)
            self.assertTrue(day0files.declared(t), tid)
            if how == "build":
                self.assertTrue(os.path.isfile(os.path.join(HERE, "..", "..", "devtypes", "recipes", t["get"]["recipe"], "Dockerfile")))

    def test_a25_the_linux_host_offers_a_network_config_that_changes_nothing_until_edited(self):
        # live 12-22 on Debian 12 20261117-2665: no file and no DHCP server = 127 s to ready; comments only = DHCP as before;
        # the example below with its # taken off = 10.99.0.5 set, ready in 20 s
        from labyaml.yamlsub import loads
        f = next(f for f in day0files.declared(self.st.get("linux-host")) if f["name"] == "network-config")
        self.assertEqual(f["how"], "disk")
        text = day0files.render(f["template"], {"hostname": "h", "instance": "i"})
        self.assertEqual(text, f["template"])                              # no field of the device in it
        self.assertTrue(all(not l.strip() or l.lstrip().startswith("#") for l in text.splitlines()))
        cfg = loads("\n".join(l[1:] for l in text[text.index("#version:"):].splitlines()))     # the example, its # taken off
        self.assertEqual(cfg["version"], 2)
        self.assertEqual(cfg["ethernets"]["lan"]["addresses"], ["10.0.0.5/24"])

    def test_no_shipped_template_or_recipe_holds_a_password(self):
        import re
        bad = re.compile(r"(?im)^\s*[^#\n]*\b(password|passwd|secret|testing123)\b\s*[=:]?\s*\S")
        root = os.path.join(HERE, "..", "..", "devtypes")
        for tid in self.st.ids():
            for f in day0files.declared(self.st.get(tid) or {}):
                self.assertIsNone(bad.search(f["template"]), (tid, f["name"]))
        for d, _, files in os.walk(os.path.join(root, "recipes")):
            for n in files:
                self.assertIsNone(bad.search(_read(os.path.join(d, n))), n)

    def test_service_types_say_ready_from_a_line_their_recipe_prints_after_the_service_started(self):
        for sid in ("dns", "radius", "syslog"):
            t = self.st.get(f"svc-{sid}")
            start = _read(os.path.join(HERE, "..", "..", "devtypes", "recipes", f"svc-{sid}", "start.sh"))
            self.assertIn(f"twinax service ready: {sid}", start)
            self.assertEqual(t["readiness"]["pattern"], f"twinax service ready: {sid}")
            self.assertNotIn("sleep", start)                                       # never a timer


class HalfCopy(Base):
    def test_a_copy_that_fails_leaves_nothing_behind(self):
        """Final audit D-05: half of it stayed, and a later copy saw a folder and did nothing."""
        from unittest.mock import patch
        new = LAB[:-1] + "2"
        for n in (1, 2):
            self.st.plan(LAB, {n: {"startup-config": "x\n"}})
        with patch.object(day0files.shutil, "copy2", side_effect=OSError(28, "No space left on device")), self.assertRaises(OSError):
            self.st.copy(LAB, new)
        self.assertEqual(self.st.copy(LAB, new), [1, 2])


if __name__ == "__main__":
    unittest.main()

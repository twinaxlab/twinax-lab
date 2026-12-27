"""Final audit, 12-26: what lost work or locked people out (B-04, B-05, B-14, B-17, B-19, B-30, E-06, A-08)."""
import importlib.util, io, json, os, sys, tarfile, tempfile, types, unittest, xml.etree.ElementTree as ET
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path[:0] = [os.path.join(HERE, "..", ".."), os.path.join(HERE, "..", "..", "agent")]
from test_remote_capture import LAB, load_core
from test_experiments import FakeBE, PING, experiments
import test_snapshot_restore as snap
from test_store_import import store


class Policy(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.file = t.name + "/policy.json"
        self.core = types.ModuleType("core")
        self.core.DATA, self.core.EXTRA_ROUTES = t.name, {}
        self.core.Fail = type("Fail", (Exception,), {"__init__": lambda s, code, msg: (Exception.__init__(s, msg), setattr(s, "code", code))[0]})
        self.core.need_admin, self.core.sql = lambda u: None, lambda q: [["/"]]

    def start(self):
        """The service starts: nothing read yet."""
        spec = importlib.util.spec_from_file_location("policy_final_audit", os.path.join(HERE, "..", "..", "policy.py"))
        p = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"core": self.core}):
            spec.loader.exec_module(p)
        return p

    def write(self, text):
        with open(self.file, "w") as f:
            f.write(text)

    def test_a_damaged_file_makes_nobody_an_administrator(self):
        self.write("{")
        p = self.start()
        self.assertEqual((p.role_of("student"), p.role_of("admin")), ("user", "user"))
        with self.assertRaises(OSError):
            p.fresh()                                                       # and it is never written over

    def test_the_copy_beside_it_is_used_and_the_next_change_repairs_the_file(self):
        p = self.start()
        with p.writing():
            p.save({"users": {"boss": {"role": "admin"}, "stu": {"role": "user"}}, "entries_written": True})
        p = self.start()
        self.assertEqual(p.role_of("boss"), "admin")                        # a good read leaves the copy
        for bad in ("{", "[]", '{"users": 3}'):
            self.write(bad)
            p = self.start()
            with self.assertLogs("twinax.policy", "ERROR"):
                self.assertEqual((p.role_of("boss"), p.role_of("stu"), p.role_of("new")), ("admin", "user", "user"), bad)
        with p.writing():
            d = p.fresh()
            d["users"]["stu"]["role"] = "editor"
            p.save(d)
        self.assertEqual((self.start().role_of("stu"), json.load(open(self.file + ".prev"))["users"]["stu"]["role"]), ("editor", "user"))

    def test_a_first_start_with_no_file_is_as_before(self):
        self.assertEqual(self.start().role_of("admin"), "admin")

    def test_an_administrator_cannot_end_their_own_account(self):
        p = self.start()
        c = lambda **b: types.SimpleNamespace(user={"username": "boss", "role": "admin"}, body={"role": "admin", **b})
        with self.assertRaises(self.core.Fail) as e:
            p.users_set(c(user="boss", valid_to=5))
        self.assertEqual(e.exception.code, 400)
        self.assertEqual(p.users_set(c(user="stu", valid_to=5))["valid_to"], 5)
        self.assertEqual(p.users_set(c(user="boss", ram_mb=9))["ram_mb"], 9)


class Reset(unittest.TestCase):
    def test_a_config_set_that_cannot_be_used_stops_the_reset_before_the_wipe(self):
        core, did, locked = load_core(), [], [False]
        with tempfile.TemporaryDirectory() as d:
            open(d + "/base", "w").close()
            def refuse(lab):
                if locked[0]:
                    raise core.Fail(409, "the lab is locked")
            live = types.SimpleNamespace(verb_and_wait=lambda *a, **k: did.append(a[1]) or {1: (True, "")}, inflight=lambda l: ())
            mods = {"live": live, "engine": types.SimpleNamespace(get=lambda p: types.SimpleNamespace(tree=ET.ElementTree(ET.Element("lab", id=LAB)))),
                    "cfgrunner": types.SimpleNamespace(_refuse_locked=refuse)}
            with patch.dict(sys.modules, mods), patch.object(core, "need_lab", lambda u: "/x.yaml"), patch.object(core, "lab_nodes", lambda l: {"1": {}}), \
                    patch.object(core, "set_path", lambda lab, cookie, name: f"{d}/{name}"), patch.object(core, "configs_restore", lambda *a: {"restored_nodes": [1], "refused": []}):
                for name, locked[0], code in (("basline", False, 404), ("base", True, 409)):
                    with self.assertRaises(core.Fail) as e:
                        core.lab_reset({}, "", {"config_set": name})
                    self.assertEqual((e.exception.code, did), (code, []))
                locked[0] = False
                core.lab_reset({}, "", {"config_set": "base"})
                self.assertEqual(did, ["stop", "wipe"])


class Experiments(unittest.TestCase):
    """The server is restarted while a fault is in place: the next start puts back what the run changed."""

    def cut(self, fault):
        be, kept = FakeBE([]), []
        class Power(BaseException):
            pass
        def save(res):
            kept.append(json.loads(json.dumps(res)))
            if res.get("undo"):                                                  # the power goes right after the change is noted
                raise Power
        be.user = {"username": "moh", "tenant": 3}
        with patch.object(FakeBE, "set_quality", lambda *a: None), patch.object(FakeBE, "set_up", lambda *a: None), self.assertRaises(Power):
            experiments.run_experiment({"id": "e1", "name": "x", "probes": [PING], "fault": fault}, be, {}, save, lambda *a: None)
        return next(r for r in kept if r.get("undo"))

    def test_each_fault_is_put_back_and_the_run_says_why_it_ended(self):
        link = {"node": 1, "iface": 0}
        for fault, broken, whole in (
                ({"kind": "impairment", "profile": "dsl", "links": [link]}, lambda b: b.quality.update({"1:0": {"delay_ms": 50}}), lambda b: b.quality["1:0"] == {"delay_ms": 0}),
                ({"kind": "suspend_link", "links": [link]}, lambda b: b.up.update({"1:0": False}), lambda b: b.up["1:0"] is True),
                ({"kind": "stop_device", "node": 2}, lambda b: b.on.discard(2), lambda b: 2 in b.on)):
            res = self.cut(fault)
            self.assertEqual((res["status"], res["by"]), ("running", {"username": "moh", "tenant": 3}))
            be = FakeBE([])
            broken(be)
            with tempfile.TemporaryDirectory() as d, patch.object(experiments.core, "DATA", d, create=True):
                experiments.store("lab", {"experiments": [], "results": {"e1": [res]}})
                asked = []
                experiments.put_back("lab", lambda by: asked.append(by) or be)
                [r] = experiments.load("lab")["results"]["e1"]
                self.assertTrue(whole(be), fault)
                self.assertEqual((r["status"], r["restored"], "undo" in r, asked[0]["tenant"]), ("failed", True, False, 3))
                experiments.put_back("lab", lambda by: self.fail("done twice"))

    def test_a_run_whose_lab_is_busy_is_put_back_later(self):
        """Second reader 12-26, 7: it was tried once, and another experiment started meanwhile left the fault in place for good."""
        res, done, busy = {**self.cut({"kind": "stop_device", "node": 2}), "ts": 1}, [], [True]
        with tempfile.TemporaryDirectory() as d, patch.object(experiments.core, "DATA", d, create=True), \
                patch.object(experiments.core, "lab_paths", lambda ids: {i: "/x.yaml" for i in ids}, create=True), \
                patch.dict(sys.modules, {"events": types.SimpleNamespace(record=lambda *a: None)}), \
                patch.object(experiments.JOBS, "state", lambda lab: {"running": busy[0]}), patch.object(experiments, "put_back", side_effect=lambda lab, *a: done.append(lab)):
            experiments.store("lab", {"experiments": [], "results": {"e1": [res]}})
            self.assertTrue(experiments.put_back_all())
            experiments.store("lab", {"experiments": [], "results": {"e1": [{**res, "status": "failed"}, {**res, "ts": experiments._started["at"] + 9}]}})
            self.assertFalse(experiments.put_back_all())                          # only a new run is left: not ours
        self.assertEqual(done, ["lab"])

    def test_a_run_that_ends_keeps_no_undo_list(self):
        be, kept = FakeBE([]), []
        experiments.run_experiment({"id": "e1", "name": "x", "probes": [PING], "fault": {"kind": "stop_device", "node": 2}}, be, {}, lambda r: kept.append(json.loads(json.dumps(r))), lambda *a: None)
        self.assertNotIn("undo", kept[-1])
        self.assertIn(2, be.on)


class SavePoint(snap.Restore):
    def test_one_device_that_fails_is_named_and_the_others_are_restored(self):
        lab, path, _ = self.lab()
        last = []
        self.s.monitor = lambda t, n, cmd, timeout=600, **k: (last.append(cmd.split()[1]) or "") if cmd.startswith("savevm") \
            else f"ID TAG VM SIZE\n1 {last[-1]} 10 MiB" if cmd.startswith("info") else ""
        m = self.s.take_point(lab, path, snap.LAB, 1, "/t.yaml", "sp", "moh")
        nodes, did = sorted(map(int, m["nodes"])), []
        def one(lab, lab_id, tenant, name, nid, *a):
            did.append(nid)
            if nid == nodes[0]:
                raise snap.Fail(409, f"node {nid} was not stopped (it failed): nothing was restored")
            return {}
        with patch.object(self.s, "restore_node", one):
            said = self.s.restore_point(lab, path, snap.LAB, 1, "/t.yaml", m["id"], "moh")
        self.assertGreater(len(did), 1)
        self.assertIn(f"(node {nodes[0]}) was NOT restored: node {nodes[0]} was not stopped (it failed)", said)
        self.assertNotIn("nothing was restored", said)


for _n in [n for n in dir(SavePoint) if n.startswith("test_") and n not in SavePoint.__dict__]:
    setattr(SavePoint, _n, None)                                             # the parent's own tests run in its file


class Archives(unittest.TestCase):
    def test_an_archive_that_unpacks_past_the_limit_is_refused_before_its_list_is_read(self):
        b = io.BytesIO()
        with tarfile.open(fileobj=b, mode="w:gz") as t:
            i = tarfile.TarInfo("a.unl")
            i.size = 5
            t.addfile(i, io.BytesIO(b"id: x"))
        self.assertEqual(store.extract_labs(b.getvalue()), [("a.unl", b"id: x")])
        with patch.object(store, "TAR_HEADERS", 0, create=True), patch.object(store.tarfile, "open", lambda *a, **k: self.fail("its members were read")), self.assertRaises(store.Fail) as e:
            store.extract_labs(b.getvalue(), cap=1000)
        self.assertEqual(e.exception.code, 413)


class Consoles(unittest.TestCase):
    """C-04: device 1 of two labs, and one console open in two tabs."""

    def setUp(self):
        from test_console_links import Hub, term
        self.term, self.hub = term, Hub()
        for name, new in (("hub", self.hub), ("SESSIONS", {}), ("need_lab", lambda u: u["lab"]), ("lab_uuid", lambda lab, cookie: "id-of-" + lab)):
            p = patch.object(term, name, new)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(term.core, "sql", lambda q: [["ana"], ["bob"]], create=True)
        p.start()
        self.addCleanup(p.stop)

    def share(self, lab):
        c = types.SimpleNamespace(user={"username": "ana", "lab": lab}, cookie="", body={"node": 1, "to": "bob", "minutes": 5})
        return self.hub.shares[self.term.share_post(c)["id"]]

    def test_a_share_is_of_its_own_labs_console(self):
        a, b = self.term.Session(None), self.term.Session(None)
        ka, kb = ("ana", "id-of-A", 1, "console"), ("ana", "id-of-B", 1, "console")
        self.term.listed(ka, a)
        self.term.listed(kb, b)                                              # opened later: it was the one a share in A showed
        s = self.share("A")
        self.assertIs(self.term.newest(s["owner"], s["lab_id"], s["node"], s["mode"]), a)
        self.term.unlisted(kb, b)
        self.assertEqual(s["state"], "pending")                              # closing lab B's console ends nothing of A's

    def test_a_second_tab_that_closes_leaves_the_first_one_shared(self):
        key, one, two = ("ana", "id-of-A", 1, "console"), self.term.Session(None), self.term.Session(None)
        self.term.listed(key, one)
        self.term.listed(key, two)
        s = self.share("A")
        self.term.unlisted(key, two)
        self.assertEqual((s["state"], self.term.newest("ana", "id-of-A", 1, "console")), ("pending", one))
        self.term.unlisted(key, one)
        self.assertEqual((s["state"], self.term.SESSIONS), ("ended", {}))


class DataFiles(unittest.TestCase):
    def test_a_damaged_file_of_checks_or_experiments_is_kept_beside_the_new_one(self):
        for mod, what in ((experiments.checks, "checks"), (experiments, "experiments")):
            for bad in ("{", "[]"):
                with tempfile.TemporaryDirectory() as d, patch.object(experiments.core, "DATA", d, create=True):
                    os.makedirs(f"{d}/{what}")
                    with open(f"{d}/{what}/lab.json", "w") as f:
                        f.write(bad)
                    self.assertEqual(mod.load("lab")[what], [])
                    with self.assertLogs(level="ERROR"):
                        mod.store("lab", {what: [1]})
                    mod.store("lab", {what: [2]})                            # a good one is simply replaced
                    self.assertEqual((open(f"{d}/{what}/lab.json.damaged").read(), mod.load("lab")[what]), (bad, [2]))


class Quota(Policy):
    def test_running_vpcs_devices_use_no_cpu_of_the_quota(self):
        """agy B-02: free when they start, one CPU each once they ran, so the router after them was refused."""
        p = self.start()
        nodes = {"1": {"type": "vpcs", "name": "PC1"}, "2": {"type": "qemu", "name": "R1", "cpu": "1"}}
        self.core.lab_nodes, self.core.lab_paths = lambda lab: nodes, lambda ids: {i: "/x.yaml" for i in ids}
        self.core.running_pairs = lambda tenant: {("L", 1)}
        self.assertEqual(p.quota_for({"cpus": 1}, 1, "/x.yaml", ["2"]), (True, ""))


class Proxy(unittest.TestCase):
    def test_an_ipv6_proxy_is_shown_as_it_can_be_saved(self):
        import l6g_proxy
        with patch.object(l6g_proxy, "get", lambda root=None: {"url": "http://user:secret@[fd00::1]:3128", "no_proxy": ""}):
            self.assertEqual(l6g_proxy.public()["url"], "http://[fd00::1]:3128")


class Exports(unittest.TestCase):
    def test_a_config_set_with_configs_that_were_not_read_is_not_saved(self):
        core = load_core()
        with tempfile.TemporaryDirectory() as d, patch.object(core, "need_lab", lambda u: "/x.yaml"), patch.object(core, "set_path", lambda *a: d + "/s"), \
                patch.object(core, "read_running", lambda *a: (_ for _ in ()).throw(core.Fail(409, "the lab is locked"))):
            with self.assertRaises(core.Fail) as e:             # one device not read is in the answer since (Duet B-308): test_duet_configs
                core.configs_save({"username": "x"}, "", {"name": "s", "export": True})
            self.assertEqual((e.exception.code, os.listdir(d)), (409, []))

    def test_a_set_saved_by_a_command_is_a_full_one_and_never_written_over(self):
        """agy F-09: the page called it "From an older version", with no Apply, and a second save took the first one's place."""
        core = load_core()
        with patch("os.makedirs"):
            import configsets                            # it imports the server's core, which makes its data folder
        with tempfile.TemporaryDirectory() as d, patch.object(core, "need_lab", lambda u: "/x.yaml"), patch.object(core, "set_path", lambda *a: d + "/s"), \
                patch.object(core, "lab_uuid", lambda *a: "L"), patch.object(configsets, "templates", lambda *a: {}), patch.object(core, "eve", lambda *a: {"status": "success", "data": {}}):
            core.configs_save({"username": "x"}, "", {"name": "s"})
            self.assertEqual(json.load(open(d + "/s"))["twinax_configset"], 1)
            with self.assertRaises(core.Fail) as e:
                core.configs_save({"username": "x"}, "", {"name": "s"})
            self.assertEqual(e.exception.code, 409)


if __name__ == "__main__":
    unittest.main()

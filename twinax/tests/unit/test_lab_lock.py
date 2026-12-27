"""The folder lock on twinax's own routes (audit M-14 and batch 2 review, 12-04): the dispatcher clears a refused lab and
marks why; a route that uses a lab answers 403 with that reason (need_lab, enginev1.lab_of); /lab/open checks the lab
it is given itself, before looking at it or joining anyone's running copy."""
import importlib.util, os, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


class NeedLab(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("core_lab_lock_test", os.path.join(HERE, "..", "..", "core.py"))
        self.core = importlib.util.module_from_spec(spec)
        with patch("os.makedirs"):
            spec.loader.exec_module(self.core)

    def test_a_refused_lab_is_403_with_its_reason_and_no_lab_is_409(self):
        with self.assertRaises(self.core.Fail) as e:
            self.core.need_lab({"lab": None, "lab_refused": "you can only use your own folder (/alice)"})
        self.assertEqual((e.exception.code, e.exception.msg), (403, "you can only use your own folder (/alice)"))
        with self.assertRaises(self.core.Fail) as e:
            self.core.need_lab({"lab": None})
        self.assertEqual(e.exception.code, 409)
        self.assertEqual(self.core.need_lab({"lab": "/alice/a.yaml"}), "/alice/a.yaml")


class EngineV1(unittest.TestCase):
    def test_lab_of_refuses_a_locked_non_admin_and_lets_an_admin_through(self):
        core = types.ModuleType("core")
        core.DATA, core.LABS, core.Fail = tempfile.mkdtemp(), "/labs", Fail
        core.PATTERN_ROUTES, core.EXTRA_ROUTES = [], {}
        core.lab_paths = lambda ids: {"L1": "/bob/x.yaml"}
        engine = types.ModuleType("engine")
        enginetypes = types.ModuleType("enginetypes")
        enginetypes.STORE = None
        with patch.dict(sys.modules, {"core": core, "engine": engine, "enginetypes": enginetypes, "conrecm": types.ModuleType("conrecm")}):
            spec = importlib.util.spec_from_file_location("enginev1_lab_lock_test", os.path.join(HERE, "..", "..", "enginev1.py"))
            v1 = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(v1)
        locked = types.SimpleNamespace(user={"role": "editor", "lab": None, "lab_refused": "own folder only"})
        with self.assertRaises(Fail) as e:
            v1.lab_of(locked, "L1")
        self.assertEqual((e.exception.code, e.exception.msg), (403, "own folder only"))
        admin = types.SimpleNamespace(user={"role": "admin", "lab": None})
        self.assertEqual(v1.lab_of(admin, "L1"), "/bob/x.yaml")


class LabOpen(unittest.TestCase):
    def test_a_locked_user_cannot_open_or_join_another_folders_lab(self):
        labs = tempfile.mkdtemp()
        os.makedirs(labs + "/bob")
        open(labs + "/bob/x.yaml", "w").write("<lab/>")
        core = types.ModuleType("core")
        core.DATA, core.LABS, core.EXTRA_ROUTES, core.Fail = tempfile.mkdtemp(), labs, {}, Fail
        core.need_lab = lambda user: user["lab"]
        term = types.ModuleType("term")
        term.ws_handshake = term.ws_send = term.ws_recv = lambda *a: None
        with patch.dict(sys.modules, {"core": core, "term": term}):
            spec = importlib.util.spec_from_file_location("live_lab_lock_test", os.path.join(HERE, "..", "..", "live.py"))
            live = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(live)
        policy = types.SimpleNamespace(folder_ok=lambda user, folder, lab: (lab.startswith("/alice/"), "you can only use your own folder (/alice)"))
        touched = []
        live._share_load = lambda: touched.append("load") or {}
        live._share_save = lambda m: touched.append("save")
        live.engine = types.SimpleNamespace(get=lambda p: touched.append("engine") or None)
        for q_lab in (None, "/alice/a.yaml"):                                    # with and without an allowed ?lab=
            c = types.SimpleNamespace(user={"username": "alice", "folder": "/alice", "lab": q_lab}, body={"lab": "/bob/x.yaml"},
                                      q={"lab": q_lab} if q_lab else {}, cookie="x")
            with patch.dict(sys.modules, {"policy": policy}), self.assertRaises(Fail) as e:
                live.r_lab_open(c)
            self.assertEqual(e.exception.code, 403)
        with patch.dict(sys.modules, {"policy": policy}), self.assertRaises(Fail) as e:   # dots are judged as they are used
            live.r_lab_open(types.SimpleNamespace(user={"username": "alice", "folder": "/alice"}, body={"lab": "/alice/../bob/x.yaml"}, q={}, cookie="x"))
        self.assertEqual(e.exception.code, 403)
        self.assertEqual(touched, [])                                            # never looked at, never joined


class LabOpen(unittest.TestCase):
    """Final audit: B-04 (a full disk kept every lab shut) and A-08 (a router's module ports)."""

    def test_opening_a_lab_writes_nothing_when_nothing_changed(self):
        live = LabClose.live(self, {"status": "success", "code": 200})
        lab = live.core.LABS + "/a.yaml"
        open(lab, "w").close()
        def full(m):
            raise OSError(28, "No space left on device")
        live._share_save, live.own_pod, live.running_pod_of = full, lambda u: 1, lambda i: None
        live.engine = types.SimpleNamespace(get=lambda p: types.SimpleNamespace(tree=types.SimpleNamespace(getroot=lambda: {"id": "x"})))
        c = types.SimpleNamespace(user={"username": "alice", "folder": "/"}, body={"lab": "/a.yaml"}, cookie="x")
        with patch.dict(sys.modules, {"policy": types.SimpleNamespace(folder_ok=lambda *a: (True, ""))}):
            self.assertEqual(live.r_lab_open(c), {"lab": "/a.yaml", "joined": None})
            live._share_load = lambda: {"alice": {"pod": 2, "lab": "/a.yaml"}}                # joined before: a change to write
            with self.assertRaises(OSError):
                live.r_lab_open(c)

    def test_a_module_added_to_a_router_brings_its_ports(self):
        import xml.etree.ElementTree as ET
        live, ports = LabClose.live(self, None), {"0": {"name": "fa0/0"}}
        live.core.eve = lambda *a: {"data": {"ethernet": dict(ports)}}
        root = ET.fromstring('<lab><node id="1" type="dynamips" template="c3725" ethernet="2"/></lab>')
        lab = types.SimpleNamespace(path="/a.yaml", flush=lambda: None, tree=ET.ElementTree(root))
        slots = types.SimpleNamespace(current=lambda el: {1: el.get("slot1")} if el.get("slot1") else {})
        with patch.object(live.unl, "view", lambda t: {"nodes": {1: dict(root[0].attrib)}}), patch.dict(sys.modules, {"decc_routes": slots}):
            self.assertEqual(live.iface_names(lab, 1, {"lab": "/a.yaml"}, ""), {0: "fa0/0"})
            root[0].set("slot1", "NM-1FE-TX")
            ports["16"] = {"name": "fa1/0"}
            self.assertEqual(live.iface_names(lab, 1, {"lab": "/a.yaml"}, ""), {0: "fa0/0", 16: "fa1/0"})


class LabClose(unittest.TestCase):
    """Batch 4 review: a close EVE refused (the lock) was answered "closed" and the lab stayed open."""
    def live(self, answer):
        core = types.ModuleType("core")
        core.DATA, core.LABS, core.EXTRA_ROUTES, core.Fail = tempfile.mkdtemp(), tempfile.mkdtemp(), {}, Fail
        core.need_lab = lambda user: user["lab"]
        core.eve = lambda path, cookie, method="GET", body=None: answer
        term = types.ModuleType("term")
        term.ws_handshake = term.ws_send = term.ws_recv = lambda *a: None
        with patch.dict(sys.modules, {"core": core, "term": term}):
            spec = importlib.util.spec_from_file_location("live_lab_close_test", os.path.join(HERE, "..", "..", "live.py"))
            live = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(live)
        live._share_load = lambda: {}
        live._share_save = lambda m: None
        return live

    def c(self):
        return types.SimpleNamespace(user={"username": "alice"}, body={}, q={}, cookie="x")

    def test_a_refused_close_is_403(self):
        with self.assertRaises(Fail) as e:
            self.live({"code": 403, "status": "fail", "message": "you can only use your own folder"}).r_lab_close(self.c())
        self.assertEqual(e.exception.code, 403)

    def test_any_other_answer_is_closed_as_before(self):
        self.assertEqual(self.live({"code": 400, "status": "fail", "message": "no lab open"}).r_lab_close(self.c()), {"closed": True})
        self.assertEqual(self.live({"code": 200, "status": "success"}).r_lab_close(self.c()), {"closed": True})


if __name__ == "__main__":
    unittest.main()

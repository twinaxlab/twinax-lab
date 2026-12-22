"""core.lab_uuid reads the lab's id from its file (12-03: EVE's API refuses a lab holding a shipped light type, "invalid
node template svc-dns", and every feature keyed on the lab id failed there). EVE is asked only when there is no file."""
import os, sys, tempfile, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
with patch("os.makedirs"):                      # core makes its folders under /opt at import
    import core

LAB = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<lab name="p7" id="7174e9ef-bb27-401f-b60d-a378da18c814" version="1"><topology><nodes>
<node id="1" name="dns1" type="docker" template="svc-dns" image="twinax/svc-dns:1" ethernet="1"/></nodes></topology></lab>
"""


class LabUuidFromFile(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.d, "f"))
        with open(os.path.join(self.d, "f", "p7.yaml"), "w") as f:
            f.write(LAB)
        self.p = patch.object(core, "LABS", self.d)
        self.p.start()
        self.addCleanup(self.p.stop)

    def test_a_lab_with_a_light_type_gets_its_id_from_its_file_and_eve_is_not_asked(self):
        def eve(*a, **k):
            raise AssertionError("EVE's API asked")
        with patch.object(core, "eve", eve):
            self.assertEqual(core.lab_uuid("/f/p7.yaml", "cookie"), "7174e9ef-bb27-401f-b60d-a378da18c814")

    def test_no_file_asks_eve_and_a_missing_lab_is_still_404(self):
        with patch.object(core, "eve", lambda *a, **k: {"data": {"id": "from-eve"}}):
            self.assertEqual(core.lab_uuid("/f/gone.yaml", "c"), "from-eve")
        with patch.object(core, "eve", lambda *a, **k: {"code": 404, "status": "fail"}):
            with self.assertRaises(core.Fail):
                core.lab_uuid("/f/gone.yaml", "c")

    def test_a_path_outside_the_labs_folder_is_never_read(self):
        with open(os.path.join(tempfile.mkdtemp(), "x.yaml"), "w") as f:
            f.write(LAB)
        self.assertIsNone(core._file_lab_id("/../../" + f.name.lstrip("/")))
        self.assertIsNone(core._file_lab_id("/f/p7.txt"))


if __name__ == "__main__":
    unittest.main()


class RewireOnAnAgent(unittest.TestCase):
    def test_a_rewire_of_a_device_an_agent_runs_is_set_in_place(self):
        """Second pass P-18: the Links panel's rewire knew only the old builder's ports and answered "saved; takes
        effect when the node starts" for every device an agent runs (every device now)."""
        import types
        calls = []
        def eve(path, cookie, method="GET", body=None):
            if path.endswith("/interfaces") and method == "GET":
                return {"data": {"ethernet": {"0": {}, "1": {}}}}
            if path.endswith("/networks/3"):
                return {"data": {"name": "LAN", "type": "bridge"}}
            calls.append((method, body))
            return {"status": "success"}
        elab = object()
        refreshed, running = [], {2}
        fake_live = types.SimpleNamespace(remote_running=lambda lab: running,
                                          refresh_cluster=lambda lab, t, c: refreshed.append((lab, t)))
        fake_engine = types.SimpleNamespace(get=lambda p: elab)
        user = {"tenant": 1, "lab": "/f/p7.yaml", "username": "t"}
        with patch.object(core, "eve", eve), patch.object(core, "capture_member", lambda u, c, n: ("m-host", "x")), \
                patch.dict(sys.modules, {"live": fake_live, "engine": fake_engine}):
            out = core.hotlink(user, "c", {"node": 2, "iface": 1, "network": 3})
            self.assertEqual(out, {"live": True, "message": "connected to LAN"})
            self.assertEqual(refreshed, [(elab, 1)])
            running.clear()
            self.assertEqual(core.hotlink(user, "c", {"node": 2, "iface": 1, "network": 0})["live"], False)   # stopped: on start
        self.assertEqual(calls, [("PUT", {"1": 3}), ("PUT", {"1": ""})])

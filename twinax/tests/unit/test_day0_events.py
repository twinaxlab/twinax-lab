"""What became of a device's day-0 files is said (engine step 7, Task 2; proof X3): a member's report carries it and the
master says it once as a `day0` event. And a shipped light type is added to a lab from its base template, with its own
image or not at all."""
import os, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, HERE)
import test_cluster_wiring as W                                # the cluster test harness: a master, sat1 running node 2

LAB, live = W.LAB, W.live


class Reported(W.Cluster):
    def test_a_members_day0_result_reaches_the_hook_with_its_fields_cleaned(self):
        heard = []
        self.ctl.on_day0 = lambda lab, node, mid, d0: heard.append((lab, node, mid, d0))
        row = {"lab": LAB, "node": 2, "state": "running", "reason": "",
               "day0": {"result": "applied", "files": ["user-data", "meta-data"], "boot": 12.5, "junk": "x"}}
        self.run_report("sat1", [row])
        self.run_report("sat1", [{**row, "day0": {"result": "nonsense"}}])        # not a result: never passed on
        self.assertEqual(heard, [(LAB, 2, "sat1", {"result": "applied", "reason": "", "files": ["user-data", "meta-data"], "boot": 12.5})])


class Said(unittest.TestCase):
    def setUp(self):
        self.events = []
        lab = types.SimpleNamespace(emit=lambda payload, by: self.events.append(payload))
        import cfgrunner                                           # what a first boot starts after it is cfgrunner's own test
        for p in (patch.object(live.engine, "get", lambda path: lab), patch.object(live.core, "lab_paths", lambda ids: {LAB: "/x.yaml"}, create=True),
                  patch.object(live.core, "LABS", "/labs", create=True), patch.object(cfgrunner.RUNNER, "booted", lambda *a: None)):
            p.start(); self.addCleanup(p.stop)
        live._day0_said.clear()

    def test_said_once_per_start_not_per_report(self):
        for _ in range(3):
            live.day0_seen(LAB, 2, "sat1", {"result": "applied", "files": ["a"], "boot": 1.0})
        live.day0_seen(LAB, 2, "sat1", {"result": "skipped", "reason": "it booted before", "boot": 2.0})
        self.assertEqual(self.events, [{"op": "day0", "node": 2, "result": "applied", "machine": "sat1", "files": ["a"]},
                                       {"op": "day0", "node": 2, "result": "skipped", "machine": "sat1", "reason": "it booted before"}])


class Capability(unittest.TestCase):
    """Review 1, item 8: an agent that does not say it gives day-0 files never gets a device that has them."""
    def ctl(self, caps):
        return types.SimpleNamespace(CTL=types.SimpleNamespace(pool_members=lambda: [{"id": "m1", "name": "workstation", "caps": caps}]))

    def test_an_old_agent_is_refused_with_a_sentence(self):
        spec = {"name": "web-1", "day0": {"files": [{"how": "disk"}, {"how": "disk"}]}}
        with self.assertRaises(live.clusterspec.SpecError) as e:
            live.day0_check(spec, "m1", self.ctl({"kvm": True}))
        self.assertIn("workstation cannot give them", str(e.exception))
        with self.assertRaises(live.clusterspec.SpecError):
            live.day0_check(spec, "m1", self.ctl({"day0": {"ways": ["file"]}}))     # a way it does not have
        live.day0_check(spec, "m1", self.ctl({"day0": {"ways": ["disk", "file", "env"]}}))

    def test_this_agent_says_it(self):
        sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
        import caps
        self.assertEqual(set(caps.DAY0["ways"]), {"disk", "file", "env"})


class TwinaxTypeNode(unittest.TestCase):
    def setUp(self):
        import devtypes
        store = devtypes.Store(tempfile.mkdtemp(), shipped_dir=os.path.join(HERE, "..", "..", "devtypes"))
        et = types.ModuleType("enginetypes"); et.STORE = store
        p = patch.dict(sys.modules, {"enginetypes": et})
        p.start(); self.addCleanup(p.stop)
        self.tpl = {"type": "docker", "options": {"image": {"list": ["alpine:3.20", "quay.io/frrouting/frr:10.2.1"]}, "icon": {"value": "Docker.png"}}}

    def test_a_light_type_borrows_its_base_template_and_keeps_its_own_image_and_sizes(self):
        with patch.object(live, "template_data", lambda t, cookie: self.tpl if t == "docker" else None):
            tpl, op = live.twinax_type_node("frr", {"template": "frr"}, "ck")
        self.assertEqual(tpl["type"], "docker")
        self.assertEqual((op["image"], op["ram"], op["ethernet"]), ("quay.io/frrouting/frr:10.2.1", 256, 4))
        nodes = live.build_nodes("frr", tpl, op, set(), 0)
        self.assertEqual((nodes[0]["template"], nodes[0]["image"]), ("frr", "quay.io/frrouting/frr:10.2.1"))
        self.assertEqual(nodes[0]["icon"], "Router.png")                       # as its tile shows it, not its base's box (12-21)

    def test_a_linux_host_has_the_text_console_its_type_says(self):
        """Review 12-21: it took the screen of the linux template, where no check can type and its ready line is not read."""
        base = {"type": "qemu", "options": {"image": {"list": ["linux-twinax-debian-12-20261117-2665"]}, "console": {"value": "vnc"}, "ethernet": {"value": 1}}}
        with patch.object(live, "template_data", lambda t, cookie: base if t == "linux" else None):
            tpl, op = live.twinax_type_node("linux-host", {"template": "linux-host"}, "ck")
        self.assertEqual("telnet", live.build_nodes("linux-host", tpl, op, set(), 0)[0]["console"])
        self.assertEqual("vnc", base["options"]["console"]["value"])                      # the template itself stays as it is

    def test_never_another_image_in_its_place(self):
        self.tpl["options"]["image"]["list"] = ["alpine:3.20"]
        with patch.object(live, "template_data", lambda t, cookie: self.tpl if t == "docker" else None):
            with self.assertRaises(live.Fail) as e:
                live.twinax_type_node("frr", {"template": "frr"}, "ck")
        self.assertIn("get it from its tile", str(e.exception.args[-1] if e.exception.args else e.exception))
        with patch.object(live, "template_data", lambda t, cookie: None):
            self.assertIsNone(live.twinax_type_node("viosl2", {"template": "viosl2"}, "ck"))    # an EVE template's own type: not this way


if __name__ == "__main__":
    unittest.main()

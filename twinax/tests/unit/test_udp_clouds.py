"""A UDP tunnel cloud opens a port of the machine: only one an administrator added by an op in that very lab is opened
(re-audit 12-14, E2-04). The op was an administrator's only, and a lab file brought any network type past it."""
import json, os, shutil, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_l9_op_shapes import Fail, live
SpecError = live.clusterspec.SpecError

LAB_ID, TAG = "00000000-0000-0000-0000-000000000009", "udp:20000:192.0.2.9:20001"
LAB = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<lab name="t" id="{LAB_ID}"><topology><nodes>
<node id="1" name="R1" type="qemu" template="vios" image="vios-1" ethernet="4" icon="Router.png" left="1" top="1">
  <interface id="0" name="Gi0/0" type="ethernet" network_id="1"/><interface id="1" name="Gi0/1" type="ethernet" network_id="2"/></node>
</nodes><networks><network id="1" type="%s" name="n" left="0" top="0" visibility="1"/>
<network id="2" type="nat" name="m" left="0" top="0" visibility="1"/></networks></topology></lab>"""
REFRESH = live.refresh_cluster
PORTS = [{"iface": 0, "net_vni": 9, "net_remotes": []}, {"iface": 1, "net_vni": 9, "net_remotes": []}]


class UdpClouds(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        for p in (patch.object(live.core, "DATA", self.dir), patch.object(live, "_cluster", lambda: None),
                  patch.object(live, "refresh_cluster", lambda *a, **k: None), patch.object(live, "outside_table", lambda lab: {})):
            p.start(); self.addCleanup(p.stop)

    def lab(self, kind=TAG):
        self.path = os.path.join(self.dir, "t.unl")
        with open(self.path, "w") as f:
            f.write(LAB % kind)
        return live.unl.view(live.engine.get(self.path).tree)

    def op(self, role="admin", **op):
        return live.do_op(self.path, op, {"username": "u", "role": role, "tenant": 0, "lab": "/t.yaml"}, "")

    def file(self):
        return os.path.join(self.dir, "engine", "udp-clouds.json")

    def start(self):
        """The ports the machine is given for node 1 by a start of it (live._remote_spec)."""
        import devtypes
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(placement=types.SimpleNamespace(lab=lambda lab_id: {"1": "m1"}),
                                                             addr_of=lambda m: "", cpu_mask_of=lambda m: None))
        nothing = lambda *a, **k: None
        with patch.object(live, "run_options", lambda *a, **k: {"options": {}}), patch.object(live, "_cpu_vendor_of", nothing), \
                patch.object(devtypes, "resolve", lambda *a, **k: {"type": "qemu", "ports": [dict(p) for p in PORTS]}), \
                patch.object(live, "day0_delivery", nothing), patch.object(live, "remote_running", lambda lab, **k: set()), \
                patch.object(live, "_also", lambda cl, lab_id: {}), patch.object(live, "_link_wants", nothing), \
                patch.object(live, "dyn_view", lambda lab, view: view), patch.object(live, "screen_check", nothing), \
                patch.object(live, "agent_check", nothing), patch.object(live.l6f_ovs, "check", nothing), \
                patch.dict(sys.modules, {"enginetypes": types.SimpleNamespace(STORE=None),
                                         "conrecm": types.SimpleNamespace(lab_records=lambda lab_id: False)}), \
                patch.object(live.core, "device_port", lambda lab, n, t: 32769, create=True):
            return live._remote_spec(live.engine.get(self.path), LAB_ID, 1, 0, None, cl)["ports"]

    def refresh(self, started):
        """The ports of node 1, running with `started`, after a cable changed (live.refresh_cluster)."""
        entry = {"lab": LAB_ID, "node": 1, "ports": started}
        desired = types.SimpleNamespace(get=lambda mid: {"devices": [dict(entry)]},
                                        change=lambda mid, lab, node, f: entry.update(f(dict(entry))))
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(placement=types.SimpleNamespace(lab=lambda lab_id: {"1": "m1"}),
                                                             addr_of=lambda m: "", desired=desired))
        with patch.object(live, "_cluster", lambda: cl), patch.object(live, "dyn_view", lambda lab, view: view), \
                patch.object(live, "remote_running", lambda lab, **k: set()), patch.object(live, "_also", lambda cl, lab_id: {}), \
                patch.object(live, "_link_wants", lambda *a: None), patch.object(live, "_counted", lambda view: view), \
                patch.object(live, "_keep_links", lambda fresh, old: fresh), \
                patch.object(live.clusterspec, "ports_of", lambda *a: [dict(p) for p in PORTS]):
            REFRESH(live.engine.get(self.path), 0)
        return entry["ports"]

    def test_a_lab_that_came_with_one_starts_no_device_on_it_and_says_who_can(self):
        self.lab()
        with self.assertRaises(SpecError) as e:
            self.start()
        self.assertIn("an administrator has to add that cloud in this lab", str(e.exception))
        self.assertIn(TAG, str(e.exception))

    def test_a_running_devices_port_is_put_on_nothing_and_its_other_ports_stay(self):
        """It was opened before this rule, or its cable moved onto such a cloud while it runs."""
        self.lab()
        for before in (TAG, "private:1"):
            got = self.refresh([{"iface": 0, "outside": before}, {"iface": 1, "outside": "nat"}])
            for _ in range(2):                         # and it stays there: every later refresh starts from what this one left
                self.assertEqual([(p.get("outside"), p["net_vni"]) for p in got], [(None, None), ("nat", None)])     # (T3)
                got = self.refresh(got)
        live.allow_udp(LAB_ID, TAG)                    # an administrator adds it: opened, the device still running
        self.assertEqual([p.get("outside") for p in self.refresh(got)], [TAG, "nat"])

    def test_the_one_an_administrator_adds_is_opened_in_that_lab_alone(self):
        self.lab("bridge")
        self.op(op="add_network", id=7, type=TAG, name="far", left=1, top=1)
        self.op(op="attach", node=1, iface=0, iface_name="Gi0/0", network=7)
        self.assertEqual(self.start()[0]["outside"], TAG)
        self.assertEqual(self.refresh([{"iface": 0, "outside": "nat"}])[0]["outside"], TAG)
        view = live.unl.view(live.engine.get(self.path).tree)
        with self.assertRaises(SpecError):
            live.outside_ports(PORTS, view, 1, "another-lab")
        self.assertEqual(json.load(open(self.file())), {LAB_ID: [TAG]})
        self.op(op="add_network", id=8, type=TAG, name="again", left=1, top=1)
        self.op(op="add_network", id=9, type="bridge", cloud="udp:20002:192.0.2.9:20003", name="two", left=1, top=1)
        self.assertEqual(json.load(open(self.file())), {LAB_ID: [TAG, "udp:20002:192.0.2.9:20003"]})

    def test_anyone_elses_op_is_refused_and_leaves_no_leave(self):
        self.lab("bridge")
        for role in ("user", "editor"):
            for k in ("type", "cloud"):
                with self.assertRaises(Fail) as e:
                    self.op(role, **{"op": "add_network", "id": 7, "name": "far", "left": 1, "top": 1, "type": "bridge", k: TAG})
                self.assertEqual(e.exception.code, 403)
        self.assertFalse(os.path.exists(self.file()))

    def test_a_damaged_list_opens_nothing_and_the_next_op_repairs_it(self):
        view = self.lab()
        os.makedirs(os.path.dirname(self.file()))
        for text in ("{", "[]", '{"%s": "%s"}' % (LAB_ID, TAG), '{"%s": null}' % LAB_ID):
            with open(self.file(), "w") as f:
                f.write(text)
            with self.assertRaises(SpecError, msg=text):
                live.outside_ports(PORTS, view, 1, LAB_ID)
        live.allow_udp(LAB_ID, TAG)
        self.assertEqual(live.outside_ports(PORTS, view, 1, LAB_ID)[0]["outside"], TAG)

    def test_the_two_ways_a_device_gets_its_ports_both_ask(self):
        """A device's start and a running one's refresh: no other way gives a port its outside network."""
        src = open(os.path.join(HERE, "..", "..", "live.py"), encoding="utf-8").read()
        self.assertEqual(src.count("outside.annotate("), 1)
        self.assertEqual(src.count(" outside_ports("), 3)                  # its own definition, a start, a refresh


if __name__ == "__main__":
    unittest.main()

"""Engine step 6 across machines: a link value on an end that a member holds reaches that member in place (the port's
`link` in its desired state, no device restart), and the member's report says back what is true there."""
import os, sys, tempfile, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_cluster_wiring as W                                # the cluster test harness: a master, sat1 running node 2
import engineobj, links

LAB, live = W.LAB, W.live


class MemberEnds(W.Stale):
    def setUp(self):
        super().setUp()
        self.store = links.Store(tempfile.mkdtemp())
        p = patch.object(live.links, "store", lambda: self.store)
        p.start()
        self.addCleanup(p.stop)

    def port(self):
        return self.ctl.get_desired("sat1")["devices"][0]["ports"][0]

    def test_a_stop_on_a_members_end_changes_its_port_in_place(self):
        table = engineobj.link_table(live.unl.view(None))
        self.store.set(LAB, "l2-0", table["l2-0"], lambda r: {**r, "stopped": True})
        v = self.ctl.desired.version("sat1")
        live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.port()["link"]["stopped"], True)
        self.assertGreater(self.ctl.desired.version("sat1"), v)                    # the agent's held request wakes for it
        self.assertEqual(len(self.ctl.get_desired("sat1")["devices"]), 1)          # the same device, not a new start
        v = self.ctl.desired.version("sat1")
        live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.ctl.desired.version("sat1"), v)                      # nothing new: nothing bumped

    def test_a_store_that_cannot_be_read_changes_no_ports_link_values(self):
        """Review 2, finding 4: one exception made every member port lose its `link`, and the agents lifted every stop."""
        table = engineobj.link_table(live.unl.view(None))
        self.store.set(LAB, "l2-0", table["l2-0"], lambda r: {**r, "stopped": True})
        live.refresh_cluster(self.lab, 1)
        self.assertTrue(self.port()["link"]["stopped"])
        v = self.ctl.desired.version("sat1")
        with patch.object(self.store, "has", lambda lab_id: (_ for _ in ()).throw(OSError("disk"))):
            live.refresh_cluster(self.lab, 1)
        self.assertTrue(self.port()["link"]["stopped"])                           # kept as it was
        self.assertEqual(self.ctl.desired.version("sat1"), v)                     # and nothing bumped

    def test_one_bad_entry_never_leaves_the_others_unwired(self):
        """Full review 12-06, C9: one exception in any entry ended the whole refresh: the devices after it kept their
        old ports."""
        table = engineobj.link_table(live.unl.view(None))
        self.store.set(LAB, "l2-0", table["l2-0"], lambda r: {**r, "stopped": True})
        good = self.ctl.get_desired("sat1")["devices"][0]
        bad = {**good, "node": 77}                                                  # first in the list, and its ports raise
        real = live.clusterspec.ports_of
        def ports_of(lab_id, counted, nid, *a, **k):
            if int(nid) == 77:
                raise KeyError("77")
            return real(lab_id, counted, nid, *a, **k)
        view = live.unl.view(None)
        view = {**view, "nodes": {**view["nodes"], 77: {**view["nodes"][2], "id": 77}}}
        with patch.object(self.ctl.desired, "get", lambda mid: {"devices": [bad, good]}), \
                patch.object(live.unl, "view", lambda tree: view), patch.object(live.clusterspec, "ports_of", ports_of), \
                patch.object(self.ctl.placement, "lab", lambda lab_id: {"2": "sat1", "77": "sat1"}), \
                self.assertLogs(level="ERROR"):
            live.refresh_cluster(self.lab, 1)
        self.assertEqual(self.port()["link"]["stopped"], True)                     # the device after the bad one: done

    def test_the_report_carries_what_is_applied_and_a_bad_figure_never_costs_the_device(self):
        self.run_report("sat1", [{"lab": LAB, "node": 2, "state": "running", "reason": "", "links": {"0": "abcd1234", "x": "no"},
                                  "counters": {"0": {"tx": {"bytes": 5, "packets": 1, "drops": 0}, "rx": {"bytes": 7}}, "1": {"tx": {"bytes": "lots"}}}}])
        [row] = self.ctl.reports["sat1"]["running"]
        self.assertEqual(row["state"], "running")
        self.assertEqual(row["links"], {"0": "abcd1234"})
        self.assertEqual(row["counters"], {"0": {"tx": {"bytes": 5, "packets": 1, "drops": 0}, "rx": {"bytes": 7, "packets": 0, "drops": 0}}})


class PortCount(W.Stale):
    def test_resolve_then_refresh_leaves_a_running_devices_ports_as_started(self):
        """Review 1, item 8: the start used the type's default count (8), the refresh recomputed from the raw view (1)
        and the agent's sweep then took the taps of ports 1 and up from under the running device."""
        import types, devtypes, clusterspec
        from test_devtypes import FIX, TPL, FILES
        store = devtypes.Store(tempfile.mkdtemp())
        devtypes.generate(store, [FIX])
        view = {"id": LAB, "nodes": {1: W.node(1, "vpcs", 1), 2: {**W.node(2, "qemu", 1), "template": "viosl2", "ethernet": ""}},
                "networks": W.VIEW["networks"]}
        spec = devtypes.resolve(store, LAB, view, 2, 1, TPL, 32898, {"2": "sat1"}, lambda *a: W.SAT_IP, FILES)
        self.assertEqual(len(spec["ports"]), 8)
        self.ctl.desired.put("sat1", {**W.entry(2), "ports": spec["ports"]})
        with patch.object(live.unl, "view", lambda tree: view), patch.dict(sys.modules, {"enginetypes": types.SimpleNamespace(STORE=store)}):
            live.refresh_cluster(self.lab, 1)
        self.assertEqual(len(self.ctl.get_desired("sat1")["devices"][0]["ports"]), 8)


for _name in dir(W.Stale):
    if _name.startswith("test") and _name not in PortCount.__dict__:
        setattr(PortCount, _name, None)


class Announced(W.Cluster):
    def test_a_member_that_applied_link_values_is_heard_once_so_a_held_wait_wakes(self):
        heard = []
        self.ctl.on_links = lambda lab, node, mid, sigs: heard.append((lab, node, mid, sigs))
        row = {"lab": LAB, "node": 2, "state": "running", "reason": "", "links": {"0": "abcd1234"}}
        self.run_report("sat1", [row])
        self.run_report("sat1", [row])                                             # the same again: nothing new
        self.run_report("sat1", [{**row, "links": {"0": "ffff0000"}}])
        self.assertEqual(heard, [(LAB, 2, "sat1", {"0": "abcd1234"}), (LAB, 2, "sat1", {"0": "ffff0000"})])


    def test_the_lab_hears_it_as_a_link_state_event(self):
        got = []
        lab = type("L", (), {"emit": lambda self, payload, by, prev=None: got.append((payload, by))})()
        with patch.object(live.core, "lab_paths", lambda ids: {LAB: "/x.yaml"}, create=True), \
                patch.object(live.core, "LABS", "/labs", create=True), patch.object(live.engine, "get", lambda path: lab):
            live.links_applied(LAB, 2, "sat1", {"0": "ab"})
        self.assertEqual(got, [({"op": "link_state", "node": 2, "applied": {"0": "ab"}, "machine": "sat1"}, "engine")])


for _name in dir(W.Cluster):
    if _name.startswith("test") and _name not in Announced.__dict__:
        setattr(Announced, _name, None)
for _name in dir(W.Stale):                                     # only this file's tests run here: the harness's own run there
    if _name.startswith("test") and _name not in MemberEnds.__dict__:
        setattr(MemberEnds, _name, None)


if __name__ == "__main__":
    unittest.main()

import os, sys, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from test_cluster_desired import Cluster, LAB, PLab, VIEW, live      # first: it imports cluster with a fake core
import autoplace, cluster
import clusterstate as cs


def master(free, total=None):
    return cs.Member(id="master", name="hp (master)", addr="", state="healthy", caps={"kvm": True, "vpcs": True, "ram_mb": total or free + 1000},
                     res={"ram_free_mb": free}, last_seen=1.0)


class Plan(Cluster):
    def setUp(self):
        super().setUp()
        m = self.ctl.store.get("sat1")
        m.caps, m.res = {"kvm": True, "vpcs": True, "ram_mb": 9000}, {"ram_free_mb": 8000}
        self.ctl.store.upsert(m)
        self.free = 3000
        self.ctl.local = lambda: master(self.free)

    def devs(self, n, ram=1024):
        return [{"node": i, "name": f"R{i}", "type": "qemu", "ram": ram, "image": "viosl2-15.2"} for i in range(1, n + 1)]

    def test_spreads_and_stores_automatic_entries(self):
        got, skipped = self.ctl.plan_start(LAB, self.devs(5), {})
        self.assertEqual(skipped, {})
        self.assertIn("sat1", got.values())
        self.assertEqual(self.ctl.placement.pins(LAB), {})                         # the planner never writes pins
        self.assertEqual({int(n): m for n, m in self.ctl.placement.lab(LAB).items()}, {n: m for n, m in got.items() if m != "master"})

    def test_too_big_is_skipped_and_stores_nothing_for_it(self):
        before = self.ctl.get_desired("sat1")["v"]
        got, skipped = self.ctl.plan_start(LAB, self.devs(3, 20000), {})
        self.assertEqual((got, sorted(skipped)), ({}, [1, 2, 3]))
        self.assertEqual((self.ctl.placement.lab(LAB), self.ctl.get_desired("sat1")["v"]), ({}, before))

    def test_a_start_refused_for_ram_right_after_a_stop_waits_for_that_machines_next_report(self):
        """Lane proof 12-07: a vQFX was refused 4 s after a vMX stopped on the same machine ("needs 5.0 GB; ... has 4.4 GB
        free"): the free RAM was the machine's report from before the stop. The plan waits, bounded, for a fresh report."""
        self.free = 100                                              # only sat1 could take it
        m = self.ctl.store.get("sat1")
        m.res = {"ram_free_mb": 1000}
        self.ctl.store.upsert(m)
        self.ctl.request("sat1", LAB, 9, "start", self.spec(9))
        self.ctl.unwant("sat1", LAB, 9, "stop asked")                # this server just stopped a device there
        slept = []
        def later(s):                                                # the machine's next report: the stopped device's RAM is back
            slept.append(s)
            self.clock.t += 2
            x = self.ctl.store.get("sat1")
            x.res, x.last_seen = {"ram_free_mb": 8000}, self.clock.t
            self.ctl.store.upsert(x)
        self.ctl.sleep = later
        got, skipped = self.ctl.plan_start(LAB, self.devs(1, 5000), {})
        self.assertEqual((got, skipped), ({1: "sat1"}, {}))
        self.assertTrue(slept)

    def test_a_report_made_before_the_stop_was_confirmed_does_not_end_the_wait(self):
        """Review 5 of 12-07, item 1: the stop was stamped when asked; a report sent while the device still held its
        memory (a slow stop) counted as the fresh one, and the second plan read the same figure."""
        self.free = 100
        m = self.ctl.store.get("sat1")
        m.res = {"ram_free_mb": 1000}
        self.ctl.store.upsert(m)
        self.ctl.request("sat1", LAB, 9, "start", self.spec(9))
        t_ask = self.clock.t
        def slow(s):                                                 # the agent needs 5 s to stop it; it reports meanwhile
            if self.clock.t - t_ask < 5:
                self.clock.t += max(s, 1)
                x = self.ctl.store.get("sat1")
                x.last_seen = self.clock.t                           # a heartbeat with the RAM still held
                self.ctl.store.upsert(x)
            else:
                self.agent(s)
        self.ctl.sleep = slow
        self.assertTrue(self.ctl.request("sat1", LAB, 9, "stop")["ok"])
        self.assertGreaterEqual(self.ctl._freed_at["sat1"], t_ask + 5)   # stamped again at the confirmation
        slept = []
        def later(s):
            slept.append(s)
            self.clock.t += 2
            x = self.ctl.store.get("sat1")
            x.res, x.last_seen = {"ram_free_mb": 8000}, self.clock.t
            self.ctl.store.upsert(x)
        self.ctl.sleep = later
        got, skipped = self.ctl.plan_start(LAB, self.devs(1, 5000), {})
        self.assertEqual((got, skipped), ({1: "sat1"}, {}))
        self.assertTrue(slept)

    def test_the_wait_is_for_the_machine_the_device_goes_to_not_the_first_one_to_report(self):
        """Review 5, item 2: Stop all then Start all over two machines: the other machine's report ended the wait."""
        self.free = 100
        self.ctl.store.upsert(cs.Member(id="sat2", name="spare", addr="100.64.0.3", state="healthy",
                                        caps={"kvm": True, "vpcs": True, "ram_mb": 2000}, res={"ram_free_mb": 300},
                                        last_seen=self.clock.t + 5))  # it has reported since its stop
        m = self.ctl.store.get("sat1")
        m.res = {"ram_free_mb": 1000}
        self.ctl.store.upsert(m)
        self.ctl._freed_at = {"sat1": self.clock.t, "sat2": self.clock.t}
        self.ctl.placement.set(LAB, 1, "sat1")
        slept = []
        def later(s):
            slept.append(s)
            self.clock.t += 2
            x = self.ctl.store.get("sat1")
            x.res, x.last_seen = {"ram_free_mb": 8000}, self.clock.t
            self.ctl.store.upsert(x)
        self.ctl.sleep = later
        got, skipped = self.ctl.plan_start(LAB, self.devs(1, 5000), {})
        self.assertEqual((got, skipped), ({1: "sat1"}, {}))
        self.assertTrue(slept)

    def test_what_the_first_plan_placed_and_the_second_does_not_leaves_no_entry(self):
        """Review 5, item 3: the second plan ran on the first one's automatic entries; a device it then skipped kept its
        badge and its place in the wiring."""
        self.free = 100
        m = self.ctl.store.get("sat1")
        m.res = {"ram_free_mb": 3000}
        self.ctl.store.upsert(m)
        self.ctl._freed_at = {"sat1": self.clock.t}
        def taken(s):                                                # during the wait another start takes that machine's RAM
            self.clock.t += 4
            x = self.ctl.store.get("sat1")
            x.res, x.last_seen = {"ram_free_mb": 100}, self.clock.t
            self.ctl.store.upsert(x)
        self.ctl.sleep = taken
        devs = [{"node": 1, "name": "R1", "type": "qemu", "ram": 500, "image": "viosl2-15.2"},
                {"node": 2, "name": "R2", "type": "qemu", "ram": 5000, "image": "viosl2-15.2"}]
        got, skipped = self.ctl.plan_start(LAB, devs, {})
        self.assertEqual((got, sorted(skipped)), ({}, [1, 2]))
        self.assertEqual(self.ctl.placement.lab(LAB), {})

    def test_a_device_given_another_verb_during_the_wait_is_left_to_that_verb(self):
        """Review 6 of 12-07: the wait runs outside every lock; a second Start (or a Stop) of a device during it is not
        seen, and the second plan dropped or rewrote that device's entry: it then ran with no entry, or a wrong one."""
        self.free = 100
        m = self.ctl.store.get("sat1")
        m.res = {"ram_free_mb": 3000}
        self.ctl.store.upsert(m)
        self.ctl._freed_at = {"sat1": self.clock.t}
        def taken(s):                                                # meanwhile node 1's own second start runs: its RAM is counted
            self.clock.t += 4
            x = self.ctl.store.get("sat1")
            x.res, x.last_seen = {"ram_free_mb": 100}, self.clock.t
            self.ctl.store.upsert(x)
        self.ctl.sleep = taken
        devs = [{"node": 1, "name": "R1", "type": "qemu", "ram": 500, "image": "viosl2-15.2"},
                {"node": 2, "name": "R2", "type": "qemu", "ram": 5000, "image": "viosl2-15.2"}]
        got, skipped = self.ctl.plan_start(LAB, devs, {}, still=lambda n: n != 1)
        self.assertEqual(self.ctl.placement.lab(LAB), {"1": "sat1"})       # its entry is the other verb's: untouched
        self.assertNotIn(1, got)
        self.assertNotIn(1, skipped)
        self.assertEqual(sorted(skipped), [2])

    def test_a_ram_refusal_behind_a_serial_links_sentence_gets_the_wait_too(self):
        said = {1: "it has a serial link to a device on evepro and cannot join it there: needs 4.9 GB; evepro has 1.0 GB free"}
        with patch.object(self.ctl, "_plan_start", return_value=({}, said)), \
                patch.object(self.ctl, "_await_freed", return_value=False) as asked:
            self.ctl.plan_start(LAB, self.devs(1, 5000), {})
        asked.assert_called_once()

    def test_a_start_refused_for_ram_with_no_recent_stop_is_refused_at_once(self):
        self.free = 100
        m = self.ctl.store.get("sat1")
        m.res = {"ram_free_mb": 1000}
        self.ctl.store.upsert(m)
        self.ctl.sleep = lambda s: self.fail("nothing was stopped: there is no fresher figure to wait for")
        got, skipped = self.ctl.plan_start(LAB, self.devs(1, 5000), {})
        self.assertEqual(got, {})
        self.assertIn("needs 4.9 GB", skipped[1])

    def test_a_report_that_never_comes_ends_in_the_same_refusal_after_the_bound(self):
        self.free = 100
        m = self.ctl.store.get("sat1")
        m.res = {"ram_free_mb": 1000}
        self.ctl.store.upsert(m)
        self.ctl.request("sat1", LAB, 9, "start", self.spec(9))
        self.ctl.unwant("sat1", LAB, 9, "stop asked")
        waited = []
        self.ctl.sleep = lambda s: (waited.append(s), setattr(self.clock, "t", self.clock.t + s))
        got, skipped = self.ctl.plan_start(LAB, self.devs(1, 5000), {})
        self.assertEqual(got, {})
        self.assertIn("needs 4.9 GB", skipped[1])
        self.assertLessEqual(sum(waited), cluster.Controller.FREED_WAIT_S + 1)

    def test_pin_wins_and_is_kept(self):
        self.ctl.placement.set(LAB, 1, "sat1")
        got = self.ctl.plan_start(LAB, self.devs(2, 500), {})[0]
        self.assertEqual(got[1], "sat1")
        self.assertEqual(self.ctl.placement.pins(LAB), {"1": "sat1"})

    def test_pin_to_unusable_is_skipped(self):
        self.ctl.placement.set(LAB, 1, "sat1")
        self.set_state("offline")
        self.assertIn("evepro", self.ctl.plan_start(LAB, self.devs(1), {})[1][1])

    def test_replan_after_stop_uses_the_then_current_load(self):
        m = self.ctl.store.get("sat1")
        m.res = {"ram_free_mb": 2000}                                               # sat1 busy: some are skipped
        self.ctl.store.upsert(m)
        self.assertTrue(self.ctl.plan_start(LAB, self.devs(5), {})[1])
        self.ctl.placement.drop_auto(LAB, [1, 2, 3, 4, 5])
        m.res = {"ram_free_mb": 8000}                                               # sat1 is empty now
        self.ctl.store.upsert(m)
        got, skipped = self.ctl.plan_start(LAB, self.devs(5), {})
        self.assertEqual((skipped, set(got.values())), ({}, {"sat1"}))

    def test_cached_image_is_read_from_the_report(self):
        self.assertTrue(self.ctl.image_cached("master", "x"))
        self.assertFalse(self.ctl.image_cached("sat1", "viosl2-15.2"))
        self.ctl.report("sat1", {"running": [], "images": {"qemu/viosl2-15.2": {"state": "ready", "done": 1, "total": 1}}})
        self.assertTrue(self.ctl.image_cached("sat1", "viosl2-15.2"))

    def test_device_held_by_a_dead_member_needs_the_explicit_move(self):
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.set_state("offline")
        got, skipped = self.ctl.plan_start(LAB, self.devs(2)[1:], {})
        self.assertIn("move it", skipped[2])
        self.assertEqual(self.ctl.placement.lab(LAB), {"2": "sat1"})                # untouched

    def test_move_releases_dead_member(self):
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertTrue(self.ctl.is_running_remote(LAB, 2))
        self.set_state("offline")
        self.assertIn(2, self.ctl.unavailable(LAB))
        self.assertFalse(self.ctl.fence(LAB, 2)["ok"])                               # a ghost still fences the start
        self.assertEqual(self.ctl.moves(LAB)[2]["from"], "evepro")
        self.assertFalse(self.ctl.moves(LAB)[2]["synced"])                           # plan 4 fills this in
        self.ctl.placement.drop_auto(LAB, [2])
        self.ctl.release(LAB, 2)
        self.assertTrue(self.ctl.fence(LAB, 2)["ok"])
        self.assertEqual(self.ctl.holders(LAB, 2), [])
        self.assertEqual(self.ctl.moves(LAB), {})

    def test_fence_keeps_the_target(self):
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertTrue(self.ctl.fence(LAB, 2, keep="sat1")["ok"])
        self.assertEqual(self.ctl.holders(LAB, 2), ["sat1"])                         # the keep member is left alone
        self.assertTrue(self.ctl.fence(LAB, 2)["ok"])
        self.assertEqual(self.ctl.holders(LAB, 2), [])

    def test_where_is_none_on_a_single_machine(self):
        self.assertEqual(self.ctl.where(LAB), {})
        self.ctl.store.remove("sat1")
        self.assertIsNone(self.ctl.where(LAB))
        self.assertFalse(self.ctl.has_usable_satellite())

    def test_where_names_machines_and_pins(self):
        self.ctl.placement.set(LAB, 1, "sat1")
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
        self.assertEqual(self.ctl.where(LAB), {"1": {"id": "sat1", "name": "evepro", "pinned": True},
                                               "2": {"id": "sat1", "name": "evepro", "pinned": False}})
        # second pass P-34: a device on this server's own agent is "master", as the machine list and the engine say it
        m = self.ctl.store.get("sat1"); m.caps = {**(m.caps or {}), "agent_port": 8492}; self.ctl.store.upsert(m)
        self.assertEqual(self.ctl.where(LAB)["1"], {"id": "master", "name": "master", "pinned": True})


class Admit(Cluster):
    """live.admit: placement in front of the start (what fits starts, the rest says why)."""
    def setUp(self):
        super().setUp()
        m = self.ctl.store.get("sat1")
        m.caps, m.res = {"kvm": True, "vpcs": True, "ram_mb": 9000}, {"ram_free_mb": 8000}
        self.ctl.store.upsert(m)
        self.ctl.local = lambda: master(2000)
        self.prev = cluster.CTL
        cluster.CTL = self.ctl
        self.lab = PLab(1)

    def tearDown(self):
        cluster.CTL = self.prev
        super().tearDown()

    def admit(self, nodes):
        with patch.object(live, "_cluster", lambda: cluster), patch.object(live.unl, "view", lambda tree: VIEW), \
                patch.object(live, "remote_running", lambda lab, **k: set()):
            return live.admit(self.lab, nodes, 1)

    def test_single_machine_no_scoring(self):
        self.ctl.store.remove("sat1")
        with patch.object(self.ctl, "plan_start", side_effect=AssertionError("must not score")):
            self.assertEqual(self.admit([1, 2]), ({}, {}))

    def test_only_offline_satellites_means_no_scoring_too(self):
        self.set_state("offline")
        self.assertEqual(self.admit([1, 2]), ({}, {}))

    def test_places_what_fits_and_never_refuses(self):
        got, skipped = self.admit([1, 2])
        self.assertEqual((sorted(got), skipped), ([1, 2], {}))
        big = {**VIEW, "nodes": {k: {**v, "ram": "50000"} for k, v in VIEW["nodes"].items()}}
        with patch.object(live.unl, "view", lambda tree: big), patch.object(live, "_cluster", lambda: cluster), \
                patch.object(live, "remote_running", lambda lab, **k: set()):
            got, skipped = live.admit(self.lab, [1, 2], 1)
        self.assertEqual((got, sorted(skipped)), ({}, [1, 2]))
        self.assertEqual(self.lab.events, [])                                         # admit itself emits nothing

    def test_a_bundle_device_reaches_the_plan_as_several_vms(self):
        """Third review 12-06, item 8: nothing tested that a start tells the planner a device is made of several VMs, so
        removing that line failed no test (and the plan could put a vMX on an agent that starts only its control VM)."""
        seen = []
        with_bundle = {**VIEW, "nodes": {**VIEW["nodes"], 2: {**VIEW["nodes"][2], "template": "vmxpair"}}}
        with patch.object(self.ctl, "plan_start", lambda lab, devs, *a, **k: seen.extend(devs) or ({}, {})), \
                patch.object(live, "_cluster", lambda: cluster), patch.object(live.unl, "view", lambda tree: with_bundle), \
                patch.object(live, "remote_running", lambda lab, **k: set()):
            live.admit(self.lab, [1, 2], 1)
        self.assertEqual({d["node"]: d["multivm"] for d in seen}, {1: False, 2: True})

    def test_a_start_tells_the_plan_every_need_the_start_checks(self):
        """Fourth review 12-06, follow-up: the plan was not told a device's screen console, day-0 files nor IOL serial
        link, so it could pick an agent whose start then refused it."""
        seen, d0 = [], {"config": 1, "files": [{"how": "disk"}]}
        view = {**VIEW, "nodes": {**VIEW["nodes"], 2: {**VIEW["nodes"][2], "console": "vnc"}}}
        with patch.object(self.ctl, "plan_start", lambda lab, devs, *a, **k: seen.extend(devs) or ({}, {})), \
                patch.object(live, "_cluster", lambda: cluster), patch.object(live.unl, "view", lambda tree: view), \
                patch.object(live, "_day0_need", lambda lab, lab_id, v, n: d0 if n == 1 else None), \
                patch.object(live, "_qemu_need", lambda node, cookie=None: {"uefi": "x86_64", "smbios": False} if node.get("type") == "qemu" else {}), \
                patch.object(live, "serial_pairs", lambda lab: {(1, 2)}), \
                patch.object(live, "remote_running", lambda lab, **k: set()):
            live.admit(self.lab, [1, 2], 1)
        got = {d["node"]: (d["console"], d["day0"], d["serial"]) for d in seen}
        self.assertEqual(got[2][0], "vnc")
        self.assertEqual((got[1][1], got[2][1]), (d0, None))
        self.assertEqual(got[1][2], view["nodes"][1].get("type") == "iol")       # a serial link counts for an IOL device
        qemu = [d for d in seen if view["nodes"][d["node"]].get("type") == "qemu"]
        self.assertTrue(qemu and all(d["uefi"] == "x86_64" for d in qemu))       # full review 12-06, C4

    def test_the_plan_reads_a_qemu_devices_uefi_and_card_line_from_its_definition(self):
        """Full review 12-06, C4/C5: what _qemu_need reads, from the run options the start itself uses."""
        tpl = {"options": {"qemu_arch": {"value": "x86_64"}, "qemu_options": {"value": "-machine q35 -bios OVMF_CODE.fd"},
                           "nokia_type": {"value": "vsr"}}}
        src = open(live.__file__).read()
        body = src[src.index("def _qemu_need("):src.index("def _day0_need(")]
        ns = {"run_options": lambda t, cookie=None: tpl, "clusterspec": live.clusterspec, "logging": live.logging, "_bundle": lambda n: False,
              "_image_files": lambda kind, image: [("virtioa.qcow2", 1), ("megasasb.qcow2", 1)]}
        exec(body, ns)
        self.assertEqual(ns["_qemu_need"]({"type": "qemu", "template": "timos", "id": 1}),
                         {"uefi": "x86_64", "uefi_secure": False, "smbios": True, "disk_bus": ["megasas"]})       # A2-09
        self.assertEqual(ns["_qemu_need"]({"type": "iol", "template": "iol"}), {})

    def test_the_start_check_refuses_a_uefi_guest_or_a_nokia_node_its_agent_cannot_run(self):
        """Full review 12-06, C4/C5: the master's start check (and so a quick move's pre-stop check) asks them too."""
        import types as _t
        cl = _t.SimpleNamespace(CTL=_t.SimpleNamespace(pool_members=lambda: [{"id": "m", "name": "m", "caps": {"kvm": True, "uefi": []}}]))
        spec = {"name": "W", "type": "qemu", "qemu": {"arch": "x86_64", "options": "-bios OVMF_CODE.fd"}}
        with self.assertRaises(live.clusterspec.SpecError) as e:
            live.agent_check(spec, "m", cl)
        self.assertIn("no UEFI firmware for x86_64", str(e.exception))
        with self.assertRaises(live.clusterspec.SpecError):
            live.agent_check({"name": "S", "type": "qemu", "qemu": {"arch": "x86_64", "options": "", "smbios": "TIMOS:x"}}, "m", cl)
        live.agent_check({"name": "P", "type": "qemu", "qemu": {"arch": "x86_64", "options": "-machine pc"}}, "m", cl)   # plain: fine
        sata = {"name": "D", "type": "qemu", "qemu": {"arch": "x86_64", "options": "", "disks": [{"if": "sata", "file": "sataa.qcow2"}]}}
        with self.assertRaises(live.clusterspec.SpecError) as e:                                     # audit 12-13, A2-09
            live.agent_check(sata, "m", cl)
        self.assertIn("sata disk", str(e.exception))
        cl.CTL.pool_members = lambda: [{"id": "m", "name": "m", "caps": {"kvm": True, "disk_controllers": ["sata"]}}]
        live.agent_check(sata, "m", cl)

    def test_running_devices_are_not_planned_again(self):
        with patch.object(live, "_cluster", lambda: cluster), patch.object(live.unl, "view", lambda tree: VIEW), \
                patch.object(live, "remote_running", lambda lab, **k: {1, 2}):
            self.assertEqual(live.admit(self.lab, [1, 2], 1), ({}, {}))


if __name__ == "__main__":
    unittest.main()

"""Move a running device (plan 5), master side: the live/quick decision table, estimates, the quick move with rollback, the live
move against fake agents (happy path, abort, lease, a member lost) and the placement flips."""
import tempfile, os, sys, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from test_cluster_desired import Cluster, FakeAgent, LAB, SAT_IP      # first: it imports cluster with a fake core
import clusterstate as cs
import mover

OPTS = "-machine type=pc,accel=kvm -nographic -cpu host"
CAPS = {"kvm": True, "arch": "x86_64", "qemu_version": "8.2.2", "qemu_machines": ["pc", "pc-i440fx-8.2", "pc-i440fx-7.0"], "agent": "0.7.19",
        "cpu_vendor": "AuthenticAMD", "cpu_flags": ["avx", "sse4_2", "vmx"]}
DEV = {"type": "qemu", "ram": 1024, "qemu": {"options": OPTS, "disks": [{"file": "virtioa.qcow2", "cdrom": False}]}}


def end(**kw):
    return {"master": False, "caps": {**CAPS, **{k: v for k, v in kw.items() if k != "agent"}}, "agent": kw.get("agent", "0.7.19")}


class Decide(unittest.TestCase):
    def d(self, src=None, dst=None, dev=DEV, machine="pc-i440fx-8.2"):
        return mover.decide(src or end(), dst or end(), dev, machine)

    def test_two_new_members_same_cpu_is_live(self):
        self.assertEqual(self.d(), ("live", ""))

    def test_the_masters_ends_are_always_quick(self):
        self.assertEqual(self.d(src={"master": True, "caps": {}, "agent": None})[0], "quick")
        self.assertEqual(self.d(dst={"master": True, "caps": {}, "agent": None})[0], "quick")

    def test_an_old_agent_on_either_end_is_quick(self):
        self.assertEqual(self.d(dst=end(agent="0.3.8"))[0], "quick")
        self.assertEqual(self.d(src=end(agent=None))[0], "quick")

    def test_qemu_versions(self):
        self.assertEqual(self.d(src=end(qemu_version="8.2.2"), dst=end(qemu_version="9.0.0"))[0], "live")        # newer target: fine
        self.assertEqual(self.d(src=end(qemu_version="9.0.0"), dst=end(qemu_version="8.2.2"))[0], "warm")       # older target: no live, restart works
        self.assertEqual(self.d(dst=end(qemu_version=None))[0], "warm")

    def test_arch_and_machine_type(self):
        self.assertEqual(self.d(dst=end(arch="aarch64"))[0], "quick")                        # a different processor family cannot boot the same image
        self.assertEqual(self.d(machine=None)[0], "warm")                                    # not pinned: cannot be trusted live
        self.assertEqual(self.d(machine="pc")[0], "warm")
        self.assertEqual(self.d(machine="pc-i440fx-9.9")[0], "warm")                         # the target does not know it

    def test_cpu_host_needs_same_vendor_and_a_superset_of_flags(self):
        self.assertEqual(self.d(dst=end(cpu_vendor="GenuineIntel"))[0], "warm")              # Intel <-> AMD: a warm move
        self.assertEqual(self.d(dst=end(cpu_flags=["avx", "vmx"]))[0], "warm")              # the target lacks sse4_2
        self.assertEqual(self.d(dst=end(cpu_flags=["avx", "sse4_2", "vmx", "avx2"]))[0], "live")
        named = {**DEV, "qemu": {**DEV["qemu"], "options": "-machine type=pc -cpu qemu64"}}
        self.assertEqual(self.d(dst=end(cpu_vendor="GenuineIntel"), dev=named)[0], "live")   # a named CPU model needs no matching host

    def test_host_only_state_is_quick(self):
        for o in ("-snapshot", "-device vfio-pci,host=01:00.0"):
            dev = {**DEV, "qemu": {**DEV["qemu"], "options": f"-machine type=pc {o}"}}
            self.assertEqual(self.d(dev=dev)[0], "quick", o)

    def test_vpcs_is_quick(self):
        self.assertEqual(self.d(dev={"type": "vpcs"})[0], "quick")

    def test_estimates(self):
        self.assertEqual(mover.estimate("live", 1024, 0, 10 << 20), int(4 + 1024 * 1.15 / 10))
        self.assertGreater(mover.estimate("quick", 1024, 100 << 20, 10 << 20), mover.estimate("quick", 1024, 0, 10 << 20))
        self.assertGreater(mover.estimate("live", 1024, 0, 1 << 20), mover.estimate("live", 1024, 0, 10 << 20))   # a slower path takes longer


class Ops:
    """The lab-side hooks, faked: devices 'run' on a machine; start/stop flip that."""
    def __init__(self, ctl, running_on, fail_start_on=()):
        self.ctl, self.on, self.fail_start_on, self.log, self.captured = ctl, running_on, set(fail_start_on), [], False

    def stop(self, node):
        self.log.append(("stop", self.on))
        self.on = None
        return True, ""

    def start(self, node):
        where = self.ctl.placement.member_of(LAB, node)
        self.log.append(("start", where))
        if where in self.fail_start_on:
            return False, "no room"
        self.on = where
        if where and where != "master":                                          # as the real start: wanted there now
            self.ctl.desired.put(where, {"lab": LAB, "node": node, "type": "qemu", "ports": []})
        return True, ""

    def spec(self, dst):
        return {"lab": LAB, "node": 2, "name": "n2", "type": "qemu", "image": "viosl2-15.2", "cpu": 1, "ram": 1024, "ethernet": 2, "console": "telnet",
                "console_port": 32902, "qemu": {"arch": "x86_64", "options": OPTS, "disks": [{"file": "virtioa.qcow2", "cdrom": False}]},
                "ports": [{"iface": 0, "mac": "50:01:00:02:00:00", "net_vni": 7, "net_remotes": ["100.64.0.9"]}]}

    def finish(self):
        self.log.append(("finish",))


class MigAgent(FakeAgent):
    """A member that also takes part in migrations: `script` = states its migration row goes through."""
    def __init__(self, ctl, clock, mid, script=()):
        super().__init__(ctl, clock, mid)
        self.script, self.mig = list(script), {}

    def __call__(self, secs):
        self.clock.t += secs
        if not self.up:
            return
        m = self.ctl.store.get(self.mid)                               # a running agent heartbeats (every 2 s for real)
        if m:
            m.last_seen = self.clock.t
            self.ctl.store.upsert(m)
        d = self.ctl.get_desired(self.mid)
        keys = {(e["lab"], e["node"]) for e in d["devices"]}
        for k in list(self.states):
            if k not in keys:
                self.log.append(("stopped", k))
                del self.states[k]
        for e in d["devices"]:
            self.states.setdefault((e["lab"], e["node"]), ("running", "", e.get("incoming"), e["ports"][0]["net_vni"] if e["ports"] else None))
        ids = {m["id"] for m in d.get("migrations", [])}
        for m in d.get("migrations", []):
            if m["id"] not in self.mig:
                self.mig[m["id"]] = {"id": m["id"], "role": m["role"], "state": "starting", "pct": 0, "reason": ""}
            row = self.mig[m["id"]]
            if self.script and row["state"] not in ("switched", "failed", "ready", "done"):
                step = self.script.pop(0)
                state, pct, reason = step[:3]
                row.update(state=state, pct=pct, reason=reason, **(step[3] if len(step) > 3 else {}))
            elif m["role"] == "target" and row["state"] == "starting":
                row["state"] = "ready"
        self.mig = {k: v for k, v in self.mig.items() if k in ids or v["state"] in ("switched", "failed", "done")}
        self.ctl.report(self.mid, {"v": d["v"], "images": {}, "migrations": list(self.mig.values()),
                                   "running": [{"lab": k[0], "node": k[1], "state": s[0], "reason": s[1]} for k, s in self.states.items()]})


class Moves(Cluster):
    def setUp(self):
        super().setUp()
        self.ctl.sync.run = lambda cmd: (0, "")
        for mid in ("sat1", "sat2"):
            self.ctl.store.upsert(cs.Member(id=mid, name=mid, addr=SAT_IP if mid == "sat1" else "100.64.0.3", via="100.64.0.1", state="healthy",
                                            caps=dict(CAPS), last_seen=self.clock.t))
        self.a1 = MigAgent(self.ctl, self.clock, "sat1")
        self.a2 = MigAgent(self.ctl, self.clock, "sat2", [("preparing", 0, ""), ("ready", 0, "")])
        self.a_src = MigAgent(self.ctl, self.clock, "sat1", [("copying disk", 5, ""), ("copying memory", 40, ""), ("switching over", 90, ""), ("switched", 100, "")])
        self.agents = {"sat1": self.a_src, "sat2": self.a2}
        self.ctl.sleep = lambda s: [a(s) for a in self.agents.values()]
        self.mv = mover.Mover(self.ctl, now=self.clock, sleep=self.ctl.sleep, threaded=False)
        self.ctl.placement.set(LAB, 2, "sat1")
        self.ctl.request("sat1", LAB, 2, "start", lambda: Ops(self.ctl, None).spec("sat1"))
        self.src_state()

    def src_state(self):
        self.a_src.states[(LAB, 2)] = ("running", "", None, 7)
        self.ctl.reports["sat1"]["running"] = [{"lab": LAB, "node": 2, "state": "running", "reason": "", "machine": "pc-i440fx-8.2"}]

    def targets(self, ops=None):
        return {t["member"]: t for t in self.mv.targets(LAB, 2, Ops(self.ctl, "sat1").spec("sat1"), ops or Ops(self.ctl, "sat1"))}

    def test_popup_lists_each_machine_with_its_kind(self):
        t = self.targets()
        self.assertEqual(set(t), {"sat2"})                              # not the machine it is on, never "the master" itself
        self.assertEqual(t["sat2"]["kind"], "live")
        self.assertGreater(t["sat2"]["est_s"], 0)

    def test_the_master_is_never_a_target_and_a_forced_move_there_never_stops_the_device(self):
        """Full review 12-06, C1/C2: "the master" builds nothing itself; the popup still offered it, and a quick move there
        stopped the device for a start that could never work (or ran it on the server's agent while the placement said
        master, so Stop did nothing)."""
        self.assertNotIn("master", self.targets())
        ops = Ops(self.ctl, "sat1")
        j = self.mv.start(LAB, 2, "master", "quick", ops)
        self.assertEqual(j["state"], "failed")
        self.assertIn("its own agent", j["reason"])
        self.assertEqual([x for x in ops.log if x[0] in ("stop", "start")], [])
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")

    def test_a_forced_move_to_the_master_whose_agent_would_take_it_still_never_stops_it(self):
        """Review of the C1/C2 fix, item 1: "master" was offered unchecked; its start went to this server's agent
        (master_runtime), which refused the device after the move had stopped it."""
        class ToAgent(Ops):                                            # the start's own rule says: this server's agent takes it
            def master_start(self, node):
                return "hostagent"
        class Nowhere(Ops):
            def master_start(self, node):
                return None
        self.assertNotIn("master", self.targets(ToAgent(self.ctl, "sat1")))
        self.assertNotIn("master", self.targets(Nowhere(self.ctl, "sat1")))
        ops = ToAgent(self.ctl, "sat1")                                # forced (an old popup, the API): never stopped for it
        j = self.mv.start(LAB, 2, "master", "quick", ops)
        self.assertEqual(j["state"], "failed")
        self.assertIn("its own agent", j["reason"])
        self.assertEqual([x for x in ops.log if x[0] in ("stop", "start")], [])
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")

    def test_a_move_to_this_server_goes_where_its_start_would(self):
        """Item 1, the job's side: placement.move_target resolves "master" by the start's own rule before the job."""
        import placement
        class Agent(Ops):
            def master_start(self, node):
                return "hostagent"
        class Nothing(Ops):
            def master_start(self, node):
                return None
        self.assertEqual(placement.move_target(self.ctl, "master", Agent(self.ctl, "sat1"), 2), "hostagent")
        self.assertEqual(placement.move_target(self.ctl, "sat2", Nothing(self.ctl, "sat1"), 2), "sat2")
        with self.assertRaises(placement.PlacementError) as e:
            placement.move_target(self.ctl, "master", Nothing(self.ctl, "sat1"), 2)
        self.assertIn("pick another machine", e.exception.msg)

    def test_a_frame_relay_switch_with_a_running_router_is_never_offered_a_move_alone(self):
        """Review of the C16 fix, item 5: a built-in FR/ATM switch keeps its serial links in spec["sw"]["links"]."""
        self.ctl.is_running_remote = lambda lab, n: True
        sw = {**Ops(self.ctl, "sat1").spec("sat1"), "type": "frswitch", "qemu": None,
              "sw": {"kind": "frswitch", "links": [{"iface": 0, "peer": 5, "peer_iface": 16}]}}
        self.ctl.placement.set(LAB, 5, "sat1")
        self.assertEqual(self.mv.serial_held(LAB, 2, sw, "sat1"), [5])
        self.assertEqual(self.mv.targets(LAB, 2, sw, Ops(self.ctl, "sat1")), [])

    def test_a_move_onto_a_machine_that_owes_a_wipe_has_it_done_first(self):
        """Review of ar23, item 1: the deleted lab's disk on the target was wiped at the first start there, weeks after a live
        move had put the device's only good disk in its place."""
        for kind in ("live", "warm"):
            with self.subTest(kind):
                self.ctl._labs["fresh"] = {LAB: {("sat2", 2)}}
                order, put, unwant = [], self.ctl.desired.put, self.ctl.unwant
                with patch.object(self.ctl.desired, "put", side_effect=lambda mid, e: (order.append(("put", mid)), put(mid, e))[1]), \
                        patch.object(self.ctl, "unwant", side_effect=lambda mid, *a, **k: (order.append(("wipe" if k.get("wipe") else "stop", mid)), unwant(mid, *a, **k))[1]):
                    self.mv.start(LAB, 2, "sat2", kind, Ops(self.ctl, "sat1"))
                self.assertEqual([x for x in order if x[1] == "sat2"][:1], [("wipe", "sat2")])
                self.assertFalse(self.ctl._labs["fresh"].get(LAB))

    def test_a_target_that_cannot_delete_the_old_disk_first_gets_no_move(self):
        self.ctl._wipe_before_start = lambda *a: {"reason": "its old disk is still to be deleted"}
        j = self.mv.start(LAB, 2, "sat2", "live", Ops(self.ctl, "sat1"))
        self.assertEqual(j["state"], "failed")
        self.assertIn("The device stays where it was", j["reason"])
        self.assertFalse(self.ctl.desired.has("sat2", LAB, 2))

    def test_a_refused_target_spec_in_a_live_or_warm_move_keeps_its_sentence(self):
        """Item 8: a SpecError at the target ended as "This move is not possible right now"; nothing stopped, only the
        reason was lost."""
        import clusterspec
        class Refused(Ops):
            def spec(self, dst):
                if dst == "sat2":
                    raise clusterspec.SpecError("R2 has day-0 files and the agent on sat2 cannot give them")
                return super().spec(dst)
        with self.assertRaises(mover.Stop) as e:
            mover.Mover._spec_of(Refused(self.ctl, "sat1"), "sat2")
        self.assertEqual(str(e.exception), "R2 has day-0 files and the agent on sat2 cannot give them. It stays where it was.")
        j = self.mv.start(LAB, 2, "sat2", "live", Refused(self.ctl, "sat1"))
        self.assertEqual(j["state"], "failed")
        self.assertIn("cannot give them. It stays where it was.", j["reason"])

    def test_an_iol_device_or_container_is_never_offered_the_master(self):
        """Batch 3 review, item 4: the popup offered moves to the master that always failed (after a thaw and a reapply)."""
        for kind in ("iol", "docker"):
            spec = {**Ops(self.ctl, "sat1").spec("sat1"), "type": kind}
            got = {t["member"] for t in self.mv.targets(LAB, 2, spec, Ops(self.ctl, "sat1"))}
            self.assertNotIn("master", got, kind)

    def test_the_master_is_no_target_for_a_device_on_its_own_host_agent(self):
        m = self.ctl.store.get("sat1")
        m.caps = {**m.caps, "agent_port": 8492}                         # sat1 = the agent beside the master: the same machine
        self.ctl.store.upsert(m)
        self.assertEqual(set(self.targets()), {"sat2"})

    def test_an_old_agent_target_is_quick_and_a_member_without_room_is_not_offered(self):
        m = self.ctl.store.get("sat2")
        m.caps = {**m.caps, "agent": "0.3.8"}
        self.ctl.store.upsert(m)
        self.assertEqual(self.targets()["sat2"]["kind"], "quick")
        m.res = {"ram_free_mb": 100}
        self.ctl.store.upsert(m)
        self.assertNotIn("sat2", self.targets())
        skipped = []                                               # the empty popup says why (lane l6d, 12-07)
        self.mv.targets(LAB, 2, Ops(self.ctl, "sat1").spec("sat1"), Ops(self.ctl, "sat1"), skipped=skipped)
        self.assertTrue(any(m == "sat2" and "MB of RAM free" in s for m, s in skipped), skipped)

    def test_a_device_of_several_vms_is_never_offered_an_agent_that_starts_only_its_control_vm(self):
        """Second review 12-06, item 1: a Move to an old agent stopped the vMX, failed at its start and started it again."""
        spec = {**Ops(self.ctl, "sat1").spec("sat1"), "multivm": {"parts": [{"name": "vfp"}]}}
        skipped = []
        self.assertNotIn("sat2", {t["member"] for t in self.mv.targets(LAB, 2, spec, Ops(self.ctl, "sat1"), skipped=skipped)})
        why = dict(skipped)["sat2"]                                # a sentence a person reads, never the planner's code word (12-07)
        self.assertIn("cannot run a device made of several VMs", why)
        self.assertNotIn(": multivm", why)
        m = self.ctl.store.get("sat2")
        m.caps = {**m.caps, "multivm": True}
        self.ctl.store.upsert(m)
        self.assertIn("sat2", {t["member"] for t in self.mv.targets(LAB, 2, spec, Ops(self.ctl, "sat1"))})

    def test_a_move_is_offered_only_where_the_devices_start_is_taken(self):
        """Third review 12-06, item 3: every type but qemu and dynamips was asked `vpcs`: an IOL router was offered a member
        without IOL, a switch an agent without built-in switches; the move stopped it, failed and restarted it."""
        base = Ops(self.ctl, "sat1").spec("sat1")
        m = self.ctl.store.get("sat2")
        for spec, cap in (({**base, "type": "iol"}, "iol"), ({**base, "type": "ethswitch"}, "swnodes"),
                          ({**base, "ports": [{"iface": 0, "net_vni": 5, "net_ovs": {}}]}, "ovs"),
                          ({**base, "type": "iol", "iol": {"links": [{"iface": 1}]}}, "iol_serial"),
                          # fourth review 12-06, item 2: day-0 files, a screen console, a cable to an outside network
                          ({**base, "day0": {"config": 1, "files": [{"how": "disk"}]}}, "day0"),
                          ({**base, "console": "vnc"}, "display"),
                          ({**base, "ports": [{"iface": 0, "outside": "lan", "net_vni": None, "net_remotes": []}]}, "outside")):
            m.caps = {**dict(CAPS), "iol": True, "swnodes": True, "ovs": True, "iol_serial": True,
                      "day0": {"config": 1, "ways": ["disk"]}, "display": {"kinds": ["vnc"]},
                      "outside": [{"tag": "lan", "usable": True}]}
            had = m.caps.pop(cap)
            self.ctl.store.upsert(m)
            self.assertNotIn("sat2", {t["member"] for t in self.mv.targets(LAB, 2, spec, Ops(self.ctl, "sat1"))}, cap)
            m.caps[cap] = had
            self.ctl.store.upsert(m)
            self.assertIn("sat2", {t["member"] for t in self.mv.targets(LAB, 2, spec, Ops(self.ctl, "sat1"))}, cap)

    def test_the_rate_is_the_slower_members_measured_path(self):
        for mid, bps in (("sat1", 20 << 20), ("sat2", 5 << 20)):
            m = self.ctl.store.get(mid)
            m.caps = {**m.caps, "path_bps": bps}
            self.ctl.store.upsert(m)
        self.assertEqual(self.mv.rate("sat1", "sat2"), 5 << 20)
        self.assertEqual(self.mv.rate("sat1", "master"), 20 << 20)

    def test_the_rate_between_two_members_is_their_own_measured_pair(self):
        a2 = self.ctl.addr_of("sat2", "sat1")
        m = self.ctl.store.get("sat1")
        m.caps = {**m.caps, "path_bps": 50 << 20, "peer_bps": {a2: 3 << 20}}
        self.ctl.store.upsert(m)
        self.assertEqual(self.mv.rate("sat1", "sat2"), 3 << 20)        # not the server's path: the pair's

    def test_heartbeat_keeps_peer_rates_and_report_keeps_the_cpu_mask(self):
        self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 1, "version": "0.4.2", "peer_bps": {"10.0.0.2": 1234, "10.0.0.3": -5, "x": True}, "caps": {"kvm": True}})
        self.assertEqual(self.ctl.store.get("sat1").caps["peer_bps"], {"10.0.0.2": 1234})
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running", "cpu_mask": ["pcid", "smx"]}]})
        self.assertEqual(self.mv.running_mask(LAB, 2, "sat1"), ["pcid", "smx"])

    # ---- live
    def run_live(self, ops=None):
        ops = ops or Ops(self.ctl, "sat1")
        j = self.mv.start(LAB, 2, "sat2", "live", ops)
        return j, ops

    def test_live_happy_path_flips_placement_and_wiring(self):
        j, ops = self.run_live()
        self.assertEqual((j["state"], j["pct"]), ("done", 100))
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat2")
        d1, d2 = self.ctl.get_desired("sat1"), self.ctl.get_desired("sat2")
        self.assertEqual(d1["devices"], [])
        self.assertEqual([w["node"] for w in d1["wipe"]], [2])                 # the source drops its disk
        e = d2["devices"][0]
        self.assertNotIn("incoming", e)                                          # final entry: real ports, no restart
        self.assertEqual(e["ports"][0]["net_vni"], 7)
        self.assertEqual((d1.get("migrations"), d2.get("migrations")), (None, None))
        self.assertIn(("finish",), ops.log)
        self.assertIsNone(self.ctl.sync.as_of(LAB, 2))                           # a new sync session starts on the target

    def test_live_target_waits_with_the_sources_machine_type_and_drops_it_at_the_flip(self):
        self.ctl.reports.setdefault("sat1", {})["running"] = [{"lab": LAB, "node": 2, "state": "running", "machine": "pc-i440fx-10.2"}]
        held = []
        orig = self.ctl.desired.put
        self.ctl.desired.put = lambda mid, e: (held.append((mid, dict(e))), orig(mid, e))[1]
        j, _ = self.run_live()
        self.assertEqual(j["state"], "done")
        self.assertIn(("sat2", "pc-i440fx-10.2"), [(m, e.get("machine")) for m, e in held if e.get("incoming")])
        self.assertNotIn("machine", self.ctl.get_desired("sat2")["devices"][0])
        self.assertIn(("sat2", 0), [(m, e.get("romsize")) for m, e in held if e.get("incoming")])   # unsaid (an older agent): none
        caps = {"arch": "x86_64", "qemu_version": "10.2", "qemu_machines": ["pc-i440fx-10.2"], "cpu_vendor": "GenuineIntel"}
        dev = {"type": "qemu", "qemu": {"options": ""}}                # a source with sized ROMs and a target agent that cannot be told
        self.assertIn("ROM size", mover._not_live(caps, caps, dev, "pc-i440fx-10.2", None, 1 << 20))
        self.assertEqual(mover._not_live(caps, {**caps, "romsize": 1}, dev, "pc-i440fx-10.2", None, 1 << 20), "")
        self.assertEqual(mover._not_live(caps, caps, dev, "pc-i440fx-10.2", None, 0), "")
        self.assertNotIn("romsize", self.ctl.get_desired("sat2")["devices"][0])

    def test_live_target_is_wired_before_the_switch(self):
        seen = []
        ops = Ops(self.ctl, "sat1")
        orig = self.ctl.desired.set_migration
        self.ctl.desired.set_migration = lambda mid, ent: (seen.append((mid, ent["role"], [x for x in self.ctl.desired.get(mid)["devices"]], self.mv.also(LAB), list(ops.log))), orig(mid, ent))[1]
        self.run_live(ops)
        mid, role, devs, also, log = seen[0]
        self.assertEqual((mid, role), ("sat2", "target"))
        self.assertTrue(devs[0]["incoming"])
        self.assertEqual(devs[0]["ports"], ops.spec("sat2")["ports"])           # its real ports while it waits paused: nothing to rewire after the switch
        self.assertEqual(also, {2: "sat2"})                                      # every peer tunnels to the target too ...
        self.assertIn(("finish",), log)                                          # ... and was told so before any copy started

    def test_live_peers_stop_tunnelling_to_the_source_at_the_flip(self):
        ops, during = Ops(self.ctl, "sat1"), []
        orig = self.ctl.desired.remove
        self.ctl.desired.remove = lambda mid, *a, **k: (during.append((mid, self.mv.also(LAB), self.ctl.placement.member_of(LAB, 2), list(ops.log))), orig(mid, *a, **k))[1]
        j, _ = self.run_live(ops)
        self.assertEqual(j["state"], "done")
        mid, also, where, log = during[0]
        self.assertEqual((mid, also, where), ("sat1", {}, "sat2"))               # at the flip: only the target counts, the source's tunnels go
        self.assertEqual(log.count(("finish",)), 2)                              # refreshed when pre-wired and again at the flip, before the source is dropped
        self.assertEqual(self.mv.also(LAB), {})

    def test_live_abort_drops_the_targets_tunnels(self):
        self.a_src.script = [("copying disk", 5, ""), ("failed", 5, "boom")]
        ops, at_remove = Ops(self.ctl, "sat1"), []
        orig = self.ctl.desired.remove
        self.ctl.desired.remove = lambda mid, *a, **k: (at_remove.append((mid, self.mv.also(LAB))), orig(mid, *a, **k))[1]
        j, _ = self.run_live(ops)
        self.assertEqual(j["state"], "failed")
        self.assertEqual(at_remove, [("sat2", {})])                             # no longer counted on the target when its copy goes
        self.assertEqual(ops.log[-1], ("finish",))                               # the refresh that ends the job takes the peers' tunnels to it away
        self.assertEqual(self.ctl.get_desired("sat2")["devices"], [])

    def test_live_flip_keeps_ports_refreshed_during_the_move(self):
        orig = self.ctl.desired.set_migration

        def later(mid, ent):                                                     # a peer started mid-move: the refresh updated the target's entry
            if ent["role"] == "source":
                e = next(x for x in self.ctl.desired.get("sat2")["devices"] if x["node"] == 2)
                self.ctl.desired.put("sat2", {**e, "ports": [{**e["ports"][0], "net_remotes": ["100.64.0.7", "100.64.0.9"]}]})
            return orig(mid, ent)
        self.ctl.desired.set_migration = later
        self.run_live()
        e = self.ctl.get_desired("sat2")["devices"][0]
        self.assertEqual(e["ports"][0]["net_remotes"], ["100.64.0.7", "100.64.0.9"])   # not the ports of the start of the move
        self.assertNotIn("incoming", e)

    def test_quick_never_pre_wires(self):
        seen = []
        orig = self.ctl.desired.put
        self.ctl.desired.put = lambda mid, e: (seen.append(self.mv.also(LAB)), orig(mid, e))[1]
        j, _ = self.run_quick()
        self.assertEqual(j["state"], "done")
        self.assertEqual([a for a in seen if a], [])

    def test_live_entries_carry_disks_ports_peer_and_bandwidth(self):
        j, _ = self.run_live()
        # entries are cleared at the end: rerun and look while they exist
        self.a_src.script = [("copying disk", 5, "")]
        seen = {}
        orig = self.ctl.desired.set_migration
        self.ctl.desired.set_migration = lambda mid, ent: (seen.update({ent["role"]: ent}), orig(mid, ent))[1]
        self.ctl.placement.set(LAB, 2, "sat1")
        self.mv.jobs.clear()
        self.mv.cancel(LAB, 2)
        j = self.mv.start(LAB, 2, "sat2", "live", Ops(self.ctl, "sat1"))
        s = seen["source"]
        self.assertEqual((s["disks"], s["peer_cn"], s["nbd_port"] - s["port"]), (["nd0"], "sat2", 1))
        self.assertEqual(s["peer"], self.ctl.addr_of("sat2", "sat1"))
        self.assertGreater(s["bw"], 0)
        self.assertEqual({k: v for k, v in seen["target"].items() if k != "role"}, {k: v for k, v in s.items() if k != "role"})

    def test_a_failed_live_pair_is_offered_live_again_after_a_while_or_an_agent_upgrade(self):
        """Audit M-53: a failed live copy between two machines was never forgotten, not even after an upgrade fixed it."""
        self.a_src.script = [("copying disk", 5, ""), ("failed", 5, "boom")]
        self.run_live()
        self.src_state()                                                       # it runs on at the source, as reported
        self.assertEqual(self.targets()["sat2"]["kind"], "warm")
        for mid in ("sat1", "sat2"):                                           # both agents were upgraded
            m = self.ctl.store.get(mid)
            m.caps = {**m.caps, "agent": "0.7.20"}
            self.ctl.store.upsert(m)
        self.assertEqual(self.targets()["sat2"]["kind"], "live")
        self.mv.no_live[frozenset(("sat1", "sat2"))] = (self.clock.t, self.mv._versions("sat1", "sat2"))
        self.assertEqual(self.targets()["sat2"]["kind"], "warm")
        self.clock.t += mover.NO_LIVE_S
        self.assertEqual(self.targets()["sat2"]["kind"], "live")                # and after NO_LIVE_S

    def _given_up(self, src_row=None, src_at=+1, dst_row=None, src_state="healthy", **kw):
        """_abort_live with the machines' reports as given: `src_at` = when the source last reported, relative to the
        withdrawal (+1 after it, -1 before it)."""
        flips, gone, unwanted = [], [], []
        self.mv._flip = lambda lab, node, src, dst, e, j, ops: flips.append((src, dst))
        self.mv._abort = lambda *a, **k: gone.append(a)
        self.ctl.unwant = lambda mid, lab, node, why, wipe=False: unwanted.append((mid, wipe))
        m = self.ctl.store.get("sat1"); m.state = src_state; self.ctl.store.upsert(m)
        t0 = self.ctl.now()
        self.ctl.reports["sat1"] = {"at": t0 + src_at, "running": [], "migrations": [dict(src_row, id="m1")] if src_row else []}
        self.ctl.reports["sat2"] = {"at": t0 - 5, "running": [], "migrations": [dict(dst_row, id="m1")] if dst_row else []}
        self.mv.sleep = lambda s: setattr(self.clock, "t", self.clock.t + s)
        done = self.mv._abort_live(LAB, 2, "sat1", "sat2", {"id": "m1", "lab": LAB, "node": 2}, None, {"lab": LAB, "node": 2}, **kw)
        return done, flips, gone, unwanted

    def test_a_move_given_up_after_its_switch_is_completed_never_wiped(self):
        """Audit M-25: an abort (Cancel, a late heartbeat, the lease) right after the agents switched deleted the target's
        running copy, the only one left. The source's answer after the withdrawal, or the target's "done", completes it."""
        self.assertEqual(self._given_up({"state": "switched", "pct": 100})[:3], (True, [("sat1", "sat2")], []))
        self.assertEqual(self._given_up(None, src_at=-1, dst_row={"state": "done", "pct": 100}, src_state="offline")[:3],
                         (True, [("sat1", "sat2")], []))           # the source lost, its old row stale: the target says it has it

    def test_a_move_given_up_before_its_switch_drops_the_target_and_an_unknown_one_keeps_its_disk(self):
        done, flips, gone, unwanted = self._given_up({"state": "failed", "pct": 40})
        self.assertEqual((done, len(gone), unwanted), (False, 1, []))    # the source answered: the target goes, as before
        # review 6, item 4: the source's link drops right after its QEMU switched; its last report (from BEFORE the
        # withdrawal) still says "switching over". That row is never trusted, and nothing is wiped
        done, flips, gone, unwanted = self._given_up({"state": "switching over", "pct": 90}, src_at=-1, src_state="offline",
                                                     wait_s=1, target_wait_s=2)
        self.assertEqual((done, flips, gone, unwanted), (False, [], [], [("sat2", False)]))    # stopped there, its disk kept
        done, flips, gone, unwanted = self._given_up({"state": "switching over", "pct": 90}, src_at=-1, src_state="offline",
                                                     dst_row={"state": "failed", "pct": 0}, wait_s=1, target_wait_s=2)
        self.assertEqual((done, len(gone)), (False, 1))                  # the target dropped its half itself: cleaned up

    def test_a_move_cut_by_a_restart_is_resolved_from_what_the_machines_report(self):
        """Audit M-17 + L-7: move jobs lived in memory only; a master restart in the middle left `incoming` entries,
        migrations, pins and second copies behind. Kept on disk now, each is resolved at start."""
        import json as _j
        self.ctl.dir = tempfile.mkdtemp()
        moves = {"a": {"id": "a", "lab": LAB, "node": 2, "from": "sat1", "to": "sat2", "kind": "live", "was_pin": "sat1"},
                 "b": {"id": "b", "lab": LAB, "node": 3, "from": "sat1", "to": "sat2", "kind": "warm", "was_pin": None}}
        _j.dump({"moves": moves}, open(os.path.join(self.ctl.dir, "moves.json"), "w"))
        self.ctl.desired.put("sat2", {"lab": LAB, "node": 2, "type": "qemu", "incoming": True, "ports": []})
        self.ctl.desired.put("sat2", {"lab": LAB, "node": 3, "type": "qemu", "ports": []})
        where = {("sat2", 2): True, ("sat1", 3): True, ("sat2", 3): True}             # 2 switched; 3 has a second copy
        self.mv.cut = self.mv._load_cut()                                            # as read at the server's start
        heard = {"sat1"}
        got = self.mv.recover(reported=lambda mid, lab, node: where.get((mid, node), False), heard=lambda mid: mid in heard)
        self.assertEqual(got, [])                                                    # sat2 silent since the restart: nothing guessed
        self.assertTrue(any(e.get("incoming") for e in self.ctl.get_desired("sat2")["devices"]))
        with self.assertRaises(ValueError):                                          # and no new move of a device still unsettled
            self.mv.start(LAB, 2, "sat1", "live", None)
        self.mv.threaded = False                                                     # a move of another device started meanwhile
        self.mv._guard = lambda run, j, ops: None
        self.mv.start(LAB, 4, "sat2", "quick", None)
        kept = _j.load(open(os.path.join(self.ctl.dir, "moves.json")))["moves"]
        self.assertTrue({"a", "b"} <= set(kept))                                     # never overwrites the cut ones
        self.mv.jobs.clear()
        heard.add("sat2")
        self.mv.sleep = lambda s: setattr(self.clock, "t", self.clock.t + s)
        t = self.ctl.now()                                                          # live move "a": its source switched (its
        self.ctl.reports["sat1"] = {"at": t + 1, "running": [{"lab": LAB, "node": 2, "state": "running"}],   # QEMU still
                                    "migrations": [{"id": "a", "state": "switched", "pct": 100}]}           # "running")
        self.ctl.reports["sat2"] = {"at": t + 1, "running": [], "migrations": []}
        got = self.mv.recover(reported=lambda mid, lab, node: where.get((mid, node), False), heard=lambda mid: mid in heard)
        self.assertEqual(sorted(got), [(LAB, 2, "completed"), (LAB, 3, "rolled back")])
        e2 = next(e for e in self.ctl.get_desired("sat2")["devices"] if e["node"] == 2)
        self.assertNotIn("incoming", e2)                                             # it runs there now: never "incoming" again
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat2")
        self.assertNotIn(3, [e["node"] for e in self.ctl.get_desired("sat2")["devices"]])   # the warm move's second copy went
        self.assertFalse(os.path.exists(os.path.join(self.ctl.dir, "moves.json")))

    def test_a_cut_quick_move_already_on_the_target_stays_there_and_a_device_running_nowhere_loses_nothing(self):
        """Review 6, item 3: a quick move cut after the target took the device got its old pin back (it ran on one machine
        pinned to another); a live move found running nowhere had its target's copy deleted."""
        import json as _j
        self.ctl.dir = tempfile.mkdtemp()
        moves = {"q": {"id": "q", "lab": LAB, "node": 2, "from": "sat1", "to": "sat2", "kind": "quick", "was_pin": "sat1"},
                 "l": {"id": "l", "lab": LAB, "node": 3, "from": "sat1", "to": "sat2", "kind": "warm", "was_pin": "sat1"}}
        _j.dump({"moves": moves}, open(os.path.join(self.ctl.dir, "moves.json"), "w"))
        self.ctl.desired.put("sat2", {"lab": LAB, "node": 2, "type": "qemu", "ports": []})
        self.ctl.desired.put("sat2", {"lab": LAB, "node": 3, "type": "qemu", "incoming": True, "ports": []})
        self.mv.cut = self.mv._load_cut()
        got = self.mv.recover(reported=lambda mid, lab, node: False, heard=lambda mid: True)
        self.assertEqual(sorted(got), [(LAB, 2, "completed"), (LAB, 3, "rolled back")])
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat2")
        self.assertNotIn(3, [w["node"] for w in self.ctl.get_desired("sat2")["wipe"]])    # nothing deleted

    def test_a_live_move_that_switched_while_the_server_restarted_is_completed_never_wiped(self):
        """Review 6 round 2, item 1: after the switch the source's QEMU still reports "running" until it is let go; read as
        "running on both", the move was rolled back and the target (the only live copy) wiped. The migration rows decide."""
        import json as _j
        self.ctl.dir = tempfile.mkdtemp()
        _j.dump({"moves": {"m": {"id": "m", "lab": LAB, "node": 2, "from": "sat1", "to": "sat2", "kind": "live", "was_pin": "sat1"}}},
                open(os.path.join(self.ctl.dir, "moves.json"), "w"))
        self.ctl.desired.put("sat2", {"lab": LAB, "node": 2, "type": "qemu", "incoming": True, "ports": []})
        self.mv.cut = self.mv._load_cut()
        self.mv.sleep = lambda s: setattr(self.clock, "t", self.clock.t + s)
        self.mv._refresh = lambda ops: None
        t = self.ctl.now()
        self.ctl.reports["sat1"] = {"at": t - 1, "running": [{"lab": LAB, "node": 2, "state": "running"}], "migrations": []}
        self.ctl.reports["sat2"] = {"at": t - 1, "running": [{"lab": LAB, "node": 2, "state": "running"}],
                                    "migrations": [{"id": "m", "state": "done", "pct": 100}]}
        got = self.mv.recover(reported=lambda mid, lab, node: True, heard=lambda mid: True)
        self.assertEqual(got, [(LAB, 2, "completed")])
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat2")
        self.assertEqual(self.ctl.get_desired("sat2")["wipe"], [])
        self.assertNotIn("incoming", self.ctl.get_desired("sat2")["devices"][0])

    def test_a_flip_written_before_the_restart_is_completed_and_its_lab_refreshed(self):
        """Review 6 round 3, items 2 and 8: the server restarted inside the flip; the rows aged out; read as "rolled back",
        the pin went back to the source while the device ran on the target. And the settled lab is wired once."""
        import json as _j
        from unittest.mock import patch
        self.ctl.dir = tempfile.mkdtemp()
        _j.dump({"moves": {"f": {"id": "f", "lab": LAB, "node": 2, "from": "sat1", "to": "sat2", "kind": "live", "was_pin": "sat1",
                                 "path": "/x/lab.yaml", "tenant": 0}}}, open(os.path.join(self.ctl.dir, "moves.json"), "w"))
        self.ctl.placement.set(LAB, 2, "sat2")                                       # the flip had been written
        # ...but nothing after it (review 6 r4, item 2): the source still lists it, both rows, the target "incoming"
        self.ctl.desired.put("sat1", {"lab": LAB, "node": 2, "type": "qemu", "ports": []})
        self.ctl.desired.put("sat2", {"lab": LAB, "node": 2, "type": "qemu", "incoming": True, "ports": []})
        base = {"id": "f", "lab": LAB, "node": 2, "disks": [], "port": 1, "nbd_port": 2, "peer": "x", "bind": "x", "peer_cn": "sat2"}
        self.ctl.desired.set_migration("sat1", {**base, "role": "source"})
        self.ctl.desired.set_migration("sat2", {**base, "role": "target"})
        self.mv.cut = self.mv._load_cut()
        refreshed = []
        with patch.object(mover.Mover, "_refresh_lab", staticmethod(lambda m: refreshed.append((m["path"], m["tenant"])))):
            got = self.mv.recover(reported=lambda mid, lab, node: True, heard=lambda mid: True)
        self.assertEqual(got, [(LAB, 2, "completed")])
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat2")               # the pin stays on the target
        self.assertEqual(refreshed, [("/x/lab.yaml", 0)])
        self.assertFalse(self.ctl.desired.has("sat1", LAB, 2))                       # the source let go
        self.assertNotIn("incoming", self.ctl.get_desired("sat2")["devices"][0])     # never started -incoming again
        self.assertEqual(list(self.ctl.desired.migrations("sat1")) + list(self.ctl.desired.migrations("sat2")), [])

    def test_a_move_noted_before_labs_were_yaml_still_wires_its_lab(self):
        """Reviewer, ar28: the note on disk says ".unl", a file the update has turned into ".yaml"."""
        import types
        from unittest.mock import patch
        got = []
        with patch.dict(sys.modules, {"engine": types.SimpleNamespace(get=lambda p: p),
                                      "live": types.SimpleNamespace(refresh_cluster=lambda lab, t: got.append((lab, t)))}):
            mover.Mover._refresh_lab({"path": "/x/lab.unl", "tenant": 0})
        self.assertEqual(got, [("/x/lab.yaml", 0)])

    def test_a_cut_move_whose_machine_was_removed_is_settled_not_waited_for_for_ever(self):
        """Review 6 round 2, item 7: an end that never reports again (removed) held the device unmovable for ever."""
        import json as _j
        self.ctl.dir = tempfile.mkdtemp()
        _j.dump({"moves": {"w": {"id": "w", "lab": LAB, "node": 2, "from": "sat1", "to": "sat2", "kind": "warm", "was_pin": "sat1"}}},
                open(os.path.join(self.ctl.dir, "moves.json"), "w"))
        self.mv.cut = self.mv._load_cut()
        self.ctl.reports.pop("sat2", None)
        self.ctl.reports["sat1"] = {"at": self.ctl.now(), "running": [{"lab": LAB, "node": 2, "state": "running"}]}
        self.assertEqual(self.mv.recover(), [])                                      # sat2 silent: waited for
        self.ctl.store.remove("sat2")
        self.assertEqual(self.mv.recover(), [(LAB, 2, "rolled back")])               # removed: settled, where it runs
        self.assertEqual(self.mv.cut, {})

    def test_a_failure_on_the_source_stays_put_and_drops_the_target(self):
        self.a_src.script = [("copying disk", 5, ""), ("failed", 5, "the machine could not carry on: boom")]
        j, ops = self.run_live()
        self.assertEqual(j["state"], "failed")
        self.assertEqual(j["reason"], "A live move is not possible between these two machines. The device stays where it was; "
                                      "it can be moved with a restart instead.")                       # one plain sentence: no technical detail
        self.assertEqual(self.targets()["sat2"]["kind"], "warm")                                       # what failed once is not offered as live again
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")
        self.assertEqual(self.ctl.get_desired("sat1")["devices"][0]["node"], 2)
        d2 = self.ctl.get_desired("sat2")
        self.assertEqual(d2["devices"], [])
        self.assertEqual([w["node"] for w in d2["wipe"]], [2])                   # nothing is left on the target
        self.assertNotIn("migrations", self.ctl.get_desired("sat1"))

    def test_a_device_that_cannot_move_live_says_why_and_never_blames_the_machines(self):
        """Second pass 12-08, P-15: its machine declined (the device runs with its config disk): the server said the two
        machines could not move live, and offered only warm moves between them for 6 hours."""
        said = "R1 runs with its config disk (its day-0 files): a live move does not carry it yet. Stop it, then Move it."
        self.a_src.script = [("failed", 0, said, {"declined": True})]
        j, ops = self.run_live()
        self.assertEqual(j["state"], "failed")
        self.assertTrue(j["reason"].startswith(said))
        self.assertNotIn("between these two machines", j["reason"])
        self.assertEqual(self.mv.no_live, {})                                     # the pair is not marked: it still moves live

    def test_cancel_mid_move(self):
        orig = self.ctl.sleep
        calls = []

        def sleeper(s):
            calls.append(1)
            if len(calls) == 6:
                self.mv.cancel(LAB, 2)
            orig(s)
        self.mv.sleep = sleeper
        self.a_src.script = [("copying disk", 5, "")] * 50
        j, _ = self.run_live()
        self.assertEqual((j["state"], j["reason"]), ("failed", "Cancelled. The device stays where it was."))
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")
        self.assertEqual(self.ctl.get_desired("sat2")["devices"], [])

    def test_lease_expiry(self):
        self.a_src.script = [("copying disk", 5, "")] * 5000
        self.mv.sleep = lambda s: (setattr(self.clock, "t", self.clock.t + 20), self.ctl.sleep(s))[1]
        j, _ = self.run_live()
        self.assertEqual(j["state"], "failed")
        self.assertIn("longer than allowed", j["reason"])
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")

    def test_a_member_lost_mid_move_aborts(self):
        orig, calls = self.ctl.sleep, []

        def sleeper(s):
            calls.append(1)
            if len(calls) == 5:
                m = self.ctl.store.get("sat2")
                m.state = "offline"
                self.ctl.store.upsert(m)
            orig(s)
        self.mv.sleep = sleeper
        self.a_src.script = [("copying disk", 5, "")] * 50
        j, _ = self.run_live()
        self.assertEqual(j["state"], "failed")
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")

    def test_one_move_per_device(self):
        self.mv.threaded = True
        self.mv.jobs[(LAB, 2)] = {"state": "running"}
        with self.assertRaises(ValueError):
            self.mv.start(LAB, 2, "sat2", "live", Ops(self.ctl, "sat1"))

    # ---- quick
    def run_quick(self, dst="sat2", **kw):
        ops = Ops(self.ctl, "sat1", **kw)
        return self.mv.start(LAB, 2, dst, "quick", ops), ops

    def test_quick_stops_pins_seeds_and_starts_on_the_target(self):
        self.ctl.placement.set(LAB, 2, "auto")                                       # it was placed automatically, not pinned
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
        self.ctl.receive_sync("sat1", {"lab": LAB, "node": "2", "disk": "virtioa.qcow2", "gen": "g", "seq": "0", "kind": "full"}, self._part())
        j, ops = self.run_quick()
        self.assertEqual(j["state"], "done")
        self.assertEqual([x[0] for x in ops.log], ["stop", "start", "finish"])
        self.assertEqual(ops.log[1], ("start", "sat2"))
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), ["virtioa.qcow2"])        # the start uses the synced copy
        self.assertEqual(self.ctl.placement.pins(LAB), {})                           # the temporary pin is gone: it was automatic
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat2")

    def _part(self):
        p = os.path.join(self.tmp.name, "up.part")
        open(p, "wb").close()
        return p

    def test_a_failure_after_the_quick_moves_start_is_a_notice_and_the_settings_are_kept(self):
        """Antigravity 12: a console error while typing the unsaved settings on the target (not a Stop) reached _guard:
        "failed, the device stays where it was" while it ran on the target, and the settings were not kept."""
        import reapply
        kept = []
        self.ctl.placement.set(LAB, 2, "sat1")
        self.mv.carry_state = lambda ops, node, src: ("carry", {"running": "hostname r2"})
        self.mv._wait_ready = lambda *a: None
        def carry(node, where):
            raise RuntimeError("console port temporarily unreachable")
        with patch.object(reapply, "keep", lambda lab, node, cfg: kept.append((lab, node))):
            ops = Ops(self.ctl, "sat1")
            ops.carry = carry
            j = self.mv.start(LAB, 2, "sat2", "quick", ops)
        self.assertEqual((j["state"], ops.on), ("done", "sat2"))
        self.assertIn("could not be restored", j["notice"])
        self.assertEqual(kept, [(LAB, 2)])

    def test_a_device_that_ends_on_the_target_as_it_starts_fails_the_move_and_runs_again_where_it_was(self):
        """PNETLab proof 12-11: an IOL device moved to a machine whose name its licence does not list started there and
        ended 8 s later; the move said "done" and the device ran nowhere."""
        self.ctl.placement.set(LAB, 2, "sat1")
        ops = Ops(self.ctl, "sat1")
        start = ops.start
        def started(node):
            r = start(node)
            if ops.on == "sat2":                                                     # the target's agent: up, then down
                self.ctl.reports.setdefault("sat2", {})["running"] = [{"lab": LAB, "node": 2, "state": "running", "reason": ""}]
                def died(s):                                                         # as report() + the agent do: the failed
                    self.ctl.sleep(s)                                                # row is gone by the next look, the device
                    self.ctl.reports["sat2"]["running"] = []                         # no longer wanted there, its reason kept
                    self.ctl.died_why[("sat2", LAB, 2)] = "IOL has no licence key for mac"
                    self.ctl.desired.remove("sat2", LAB, 2)
                self.mv.sleep = died
            return r
        ops.start = started
        j = self.mv.start(LAB, 2, "sat2", "quick", ops)
        self.assertEqual(j["state"], "failed")
        self.assertIn("IOL has no licence key for mac", j["reason"])
        self.assertIn("started again where it was", j["reason"])
        self.assertEqual(ops.on, "sat1")
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")

    def test_a_cancel_during_the_settle_is_too_late_and_the_move_finishes(self):
        """Review 12-11: a Cancel while the device already runs on the target rolled it back to the source's placement
        and left it running on the target."""
        self.ctl.placement.set(LAB, 2, "sat1")
        ops = Ops(self.ctl, "sat1")
        start = ops.start
        def started(node):
            r = start(node)
            if ops.on == "sat2":
                self.ctl.reports.setdefault("sat2", {})["running"] = [{"lab": LAB, "node": 2, "state": "running", "reason": ""}]
                self.mv.cancel(LAB, 2)
            return r
        ops.start = started
        j = self.mv.start(LAB, 2, "sat2", "quick", ops)
        self.assertEqual((j["state"], ops.on), ("done", "sat2"))
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat2")

    def test_quick_keeps_the_users_own_pin(self):
        self.ctl.placement.set(LAB, 2, "sat1")
        self.run_quick()
        self.assertEqual(self.ctl.placement.pins(LAB), {"2": "sat2"})

    def test_quick_never_goes_on_from_older_data_when_the_last_copy_did_not_arrive(self):
        """An IOL device or a container is stopped for the move and its own files do not reach the server (the copy ran out
        of time): started on the target it would come up with yesterday's configuration, and the move would say "done"."""
        self.ctl.placement.set(LAB, 2, "auto")
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
        self.ctl.receive_sync("sat1", {"lab": LAB, "node": "2", "disk": "data.tar", "gen": "g", "seq": "0", "kind": "full"}, self._part())    # an older copy exists
        self.ctl.reports["sat1"]["data_failed"] = {(LAB, 2): "out of time"}        # what the agent said with the stop
        j, ops = self.run_quick()
        self.assertEqual(j["state"], "failed")
        self.assertIn("could not be copied from sat1 (out of time)", j["reason"])
        self.assertIn("started again where it was", j["reason"])
        self.assertEqual([x for x in ops.log if x[0] == "start"], [("start", "sat1")])                 # never started on the target
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), [])

    class Real(Ops):                                            # live.work_on's own order: fence, then request
        def start(self, node):
            w = self.ctl.placement.member_of(LAB, node)
            r = self.ctl.fence(LAB, node, keep=w)
            r = r if not r["ok"] else self.ctl.request(w, LAB, node, "start", lambda: Ops.spec(self, w), cancelled=lambda: bool(self.abort and self.abort()))
            return r["ok"], r["reason"]

        def stop(self, node):
            r = self.ctl.request("sat1", LAB, node, "stop")
            return r["ok"], r["reason"]

    def test_a_target_not_heard_for_a_moment_keeps_the_device_it_started(self):
        """12-27, live: this server's own disk stood still and it heard nobody for 12 s. The move said "started again where it
        was" with the device running on the target, and the next two moves stopped it on the machine it was not on."""
        self.ctl.placement.set(LAB, 2, "auto")
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
        self.src_state()
        self.ctl.receive_sync("sat1", {"lab": LAB, "node": "2", "disk": "virtioa.qcow2", "gen": "g", "seq": "0", "kind": "full"}, self._part())
        for silent_at in ("starting", "running"):               # before its start was seen, and while it is watched after it
            with self.subTest(silent_at):
                real, a2, gone = self.ctl.sleep, self.agents["sat2"], []

                def sleep(s):
                    real(s)
                    row = next((e for e in (self.ctl.reports.get("sat2") or {}).get("running", []) if e["node"] == 2), None)
                    if row and not gone:
                        a2.up = False
                        gone.append(self.clock.t)
                        row["state"] = silent_at
                    if gone and self.clock.t - gone[0] > mover.LOST_S + 4:
                        a2.up = True
                self.mv.sleep = self.ctl.sleep = sleep
                try:
                    j = self.mv.start(LAB, 2, "sat2", "quick", self.Real(self.ctl, "sat1"))
                finally:
                    self.mv.sleep = self.ctl.sleep = real
                self.assertTrue(gone)
                self.assertEqual((j["state"], j["reason"]), ("done", ""))
                self.assertEqual((self.ctl.placement.member_of(LAB, 2), self.ctl.holders(LAB, 2)), ("sat2", ["sat2"]))
                self.ctl.request("sat2", LAB, 2, "stop")
                self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
                self.src_state()

    def test_a_target_that_never_came_up_is_not_asked_for_the_device_any_more(self):
        """The same, its start "took too long" while still under way there: it goes off that machine's list before the start back."""
        self.ctl.placement.set(LAB, 2, "sat1")
        ops = Ops(self.ctl, "sat1")
        start = ops.start
        def slow(node):
            r = start(node)
            return (False, "it took too long") if ops.on == "sat2" else (r if not self.ctl.desired.has("sat2", LAB, 2) else (False, "two copies"))
        ops.start = slow
        j = self.mv.start(LAB, 2, "sat2", "quick", ops)
        self.assertEqual((j["state"], j["reason"]), ("failed", "It did not start on sat2: it took too long. It was started again where it was."))
        self.assertFalse(self.ctl.desired.has("sat2", LAB, 2))

    def test_the_start_back_waits_until_the_target_says_it_is_gone_there(self):
        """The second reader, 12-27: its start there given up (off the list already) and in no report yet: it ran on both."""
        for says in (True, False):
            with self.subTest(says=says):
                self.ctl.placement.set(LAB, 2, "sat1")
                ops, a2, real = Ops(self.ctl, "sat1"), self.agents["sat2"], self.ctl.report
                start, back = ops.start, []
                def slow(node):
                    if self.ctl.placement.member_of(LAB, node) == "sat2":
                        self.ctl.desired.put("sat2", {"lab": LAB, "node": node, "type": "qemu", "ports": []})
                        self.ctl.unwant("sat2", LAB, node, "its start was given up", ran=False)
                        self.ctl.report = lambda mid, body, *a, **k: None if mid == "sat2" and not says else real(mid, body, *a, **k)
                        return False, "still starting"
                    r = self.ctl.reports.get("sat2")
                    back.append(bool(r) and r["v"] == self.ctl.desired.version("sat2"))
                    return start(node)
                ops.start = slow
                try:
                    j = self.mv.start(LAB, 2, "sat2", "quick", ops)
                finally:
                    self.ctl.report = real
                self.assertEqual((j["state"], back), ("failed", [True] if says else []))
                self.assertIn("started again where it was." if says else "sat2 may still run it", j["reason"])

    def test_a_target_that_dies_with_the_device_just_started_is_let_go(self):
        """Duet A-601: its last report said "running" for good: the start back was refused, and every start anywhere after it."""
        self.ctl.placement.set(LAB, 2, "auto")
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
        self.src_state()
        self.ctl.receive_sync("sat1", {"lab": LAB, "node": "2", "disk": "virtioa.qcow2", "gen": "g", "seq": "0", "kind": "full"}, self._part())
        real, a2 = self.ctl.sleep, self.agents["sat2"]

        def sleep(s):
            real(s)
            if any(e["node"] == 2 for e in (self.ctl.reports.get("sat2") or {}).get("running", [])):
                a2.up = False
                self.ctl.reports["sat2"]["running"][0]["state"] = "starting"        # its last word
            m = self.ctl.store.get("sat2")
            if not a2.up and self.clock.t - m.last_seen >= cs.UNREACHABLE_S and m.state == "healthy":
                m.state = "unreachable"; self.ctl.store.upsert(m)
        self.mv.sleep = self.ctl.sleep = sleep
        j = self.mv.start(LAB, 2, "sat2", "quick", self.Real(self.ctl, "sat1"))
        self.assertFalse(a2.up)
        self.assertEqual((j["state"], j["reason"]), ("failed", "sat2 stopped answering. It was started again where it was."))
        self.assertEqual((self.ctl.placement.member_of(LAB, 2), self.ctl.holders(LAB, 2)), ("sat1", ["sat1"]))
        self.assertFalse(self.ctl.desired.has("sat2", LAB, 2))                      # stopped there when it is back

    def test_a_start_back_that_fails_is_never_called_where_it_was(self):
        self.ctl.placement.set(LAB, 2, "sat1")
        j, ops = self.run_quick(fail_start_on=["sat1", "sat2"])
        self.assertEqual(j["reason"], "It did not start on sat2: no room. It could not be started again where it was: no room.")

    def test_a_quick_move_cut_before_its_start_runs_again_where_it_was(self):
        """Duet A-604: it stayed off, pinned to the target its user never chose, and nothing said so."""
        import json as _j, types
        self.ctl.dir = tempfile.mkdtemp()
        self.ctl.placement.set(LAB, 2, "sat2")
        _j.dump({"moves": {"q": {"id": "q", "lab": LAB, "node": 2, "from": "sat1", "to": "sat2", "kind": "quick", "was_pin": None, "tenant": 3, "by": "ada"}}},
                open(os.path.join(self.ctl.dir, "moves.json"), "w"))
        self.mv.cut, asked = self.mv._load_cut(), []
        S = types.SimpleNamespace(_carry=lambda *a: asked.append(a))
        with patch.dict(sys.modules, {"live": types.SimpleNamespace(_supervisor=lambda: S)}):
            got = self.mv.recover(reported=lambda mid, lab, node: False, heard=lambda mid: True)
        self.assertEqual(got, [(LAB, 2, "rolled back")])
        self.assertEqual((self.ctl.placement.pins(LAB), self.ctl.placement.member_of(LAB, 2)), ({}, "sat1"))
        self.assertEqual([a[:5] for a in asked], [("start", LAB, [2], "ada", 3)])

    def test_a_warm_move_cut_at_its_switch_leaves_the_cables_with_the_machine_that_runs_it(self):
        """Duet A-605: the automatic placement stayed on the target: cables, console and Stop went to a machine without it."""
        import json as _j
        self.ctl.dir = tempfile.mkdtemp()
        self.ctl.placement.set(LAB, 2, "auto")
        self.ctl.placement.set_auto(LAB, [2], {2: "sat2"})
        self.ctl.desired.put("sat2", Ops(self.ctl, None).spec("sat2"))
        _j.dump({"moves": {"w": {"id": "w", "lab": LAB, "node": 2, "from": "sat1", "to": "sat2", "kind": "warm", "was_pin": None}}},
                open(os.path.join(self.ctl.dir, "moves.json"), "w"))
        self.mv.cut = self.mv._load_cut()
        got = self.mv.recover(reported=lambda mid, lab, node: True, heard=lambda mid: True)
        self.assertEqual(got, [(LAB, 2, "rolled back")])
        self.assertEqual((self.ctl.placement.pins(LAB), self.ctl.placement.member_of(LAB, 2)), ({}, "sat1"))

    def test_a_disk_full_at_the_switch_is_said_and_finished_once_there_is_room(self):
        """Duet A-606: "The device stays where it was" while it ran on the target, and the record to repair it was dropped."""
        import json as _j, placement as pm
        for pinned in (False, True):
            self.setUp()
            self.ctl.dir = tempfile.mkdtemp()
            self.ctl.placement.set(LAB, 2, "sat1" if pinned else "auto")
            self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
            self.src_state()
            flip, full = self.mv._flip, patch.object(pm, "save_json", side_effect=OSError(28, "No space left on device"))

            def full_flip(*a, **k):
                full.start()
                return flip(*a, **k)
            self.mv._flip = full_flip
            try:
                j = self.mv.start(LAB, 2, "sat2", "live", Ops(self.ctl, "sat1"))
            finally:
                full.stop()
            self.mv._flip = flip
            self.assertEqual(j["state"], "failed")
            self.assertIn("It runs on sat2 now", j["reason"])
            self.assertIn(j["id"], _j.load(open(os.path.join(self.ctl.dir, "moves.json")))["moves"])
            with self.assertRaises(ValueError):                                      # not moved again before it is settled
                self.mv.start(LAB, 2, "sat1", "live", Ops(self.ctl, "sat2"))
            self.assertEqual(self.mv.recover(reported=lambda *a: True, heard=lambda m: True), [(LAB, 2, "completed")])
            self.assertEqual((self.ctl.placement.member_of(LAB, 2), self.ctl.placement.pins(LAB)), ("sat2", {"2": "sat2"} if pinned else {}))
            self.assertFalse(self.ctl.desired.has("sat1", LAB, 2))
            on_disk = _j.load(open(self.ctl.desired.path))
            self.assertNotIn("incoming", next(e for e in on_disk["sat2"]["devices"] if e["node"] == 2))
            self.assertEqual((self.mv.cut, os.path.exists(os.path.join(self.ctl.dir, "moves.json"))), ({}, False))

    def test_a_dead_source_leaves_no_newest_disk_on_a_target_that_never_had_the_device(self):
        """Duet A-603: only the target could start it afterwards, "Its newest disk is on sat2", which held nothing."""
        for state, kept in (("ready", []), (None, ["sat2"])):                       # None: it says nothing of the move: as before
            self.src_state()
            self.ctl.desired.put("sat2", {"lab": LAB, "node": 2, "type": "qemu", "incoming": True, "ports": []})
            m = self.ctl.store.get("sat1"); m.state = "unreachable"; self.ctl.store.upsert(m)

            def sleep(s):
                self.clock.t += s
                self.ctl.reports["sat2"] = {"at": self.ctl.now(), "running": [], "migrations": [{"id": "x", "state": state}] if state else []}
            self.mv.sleep = sleep
            self.assertFalse(self.mv._abort_live(LAB, 2, "sat1", "sat2", {"id": "x", "to": "sat2"}, None, {}))
            self.assertEqual([k for k in self.ctl.desired.kept_on(LAB, 2) if k == "sat2"], kept)

    def test_quick_waits_for_a_copy_that_goes_on_after_the_stop(self):
        """Duet A-509: a container's layer of some GB never fits in the stop; the move ended there, and it could not be moved
        at all. Its copy goes on, the move waits with its progress, and a copy that fails in the end still ends it."""
        for ends_well in (True, False):
            self.ctl.placement.set(LAB, 2, "auto")
            self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
            self.ctl.receive_sync("sat1", {"lab": LAB, "node": "2", "disk": "data.tar", "gen": "g", "seq": "0", "kind": "full"}, self._part())
            r = self.ctl.reports["sat1"]
            r["data_failed"], r["data_late"] = {(LAB, 2): "out of time"}, {(LAB, 2): 0}
            seen, sleep = [], self.mv.sleep

            def nap(s):
                late = (self.ctl.reports["sat1"].get("data_late") or {}).get((LAB, 2))
                sleep(s)                                       # its agent reports meanwhile
                if late is not None:
                    seen.append(late)
                    self.ctl.reports["sat1"].update(data_late={(LAB, 2): 50} if late == 0 else {},
                                                    data_failed={} if late and ends_well else {(LAB, 2): "out of time"})
            self.mv.sleep = nap
            j, ops = self.run_quick()
            self.mv.sleep = sleep
            self.assertEqual(seen, [0, 50])
            self.assertEqual(j["state"], "done" if ends_well else "failed", j)
            self.ctl.reports["sat1"]["data_failed"] = {}

    def test_quick_rollback_starts_it_again_where_it_was_and_says_why(self):
        self.ctl.placement.set(LAB, 2, "auto")
        self.ctl.placement.set_auto(LAB, [2], {2: "sat1"})
        self.ctl.receive_sync("sat1", {"lab": LAB, "node": "2", "disk": "virtioa.qcow2", "gen": "g", "seq": "0", "kind": "full"}, self._part())
        j, ops = self.run_quick(fail_start_on=["sat2"])
        self.assertEqual(j["state"], "failed")
        self.assertIn("did not start on sat2", j["reason"])
        self.assertIn("started again where it was", j["reason"])
        self.assertEqual([x for x in ops.log if x[0] == "start"], [("start", "sat2"), ("start", "sat1")])
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")
        self.assertEqual(self.ctl.sync.seed_disks(LAB, 2), [])                       # the synced copy must not seed the old machine

    def test_a_device_with_a_serial_peer_running_beside_it_is_never_offered_a_move_alone(self):
        """Full review 12-06, C16: a serial link is carried on one machine; moving one end left the link dead."""
        base = Ops(self.ctl, "sat1").spec("sat1")
        spec = {**base, "iol": {"links": [{"iface": 16, "peer": 3, "peer_iface": 16}]}}
        self.ctl.placement.set(LAB, 3, "sat1")
        real = self.ctl.is_running_remote
        self.ctl.is_running_remote = lambda lab, n: int(n) == 3 or real(lab, n)
        self.assertEqual(self.mv.serial_held(LAB, 2, spec, "sat1"), [3])
        self.assertEqual(self.mv.targets(LAB, 2, spec, Ops(self.ctl, "sat1")), [])
        self.ctl.placement.set(LAB, 3, "sat2")                              # the peer elsewhere (or stopped): nothing holds it
        self.assertEqual(self.mv.serial_held(LAB, 2, spec, "sat1"), [])
        self.assertNotEqual(self.mv.targets(LAB, 2, base, Ops(self.ctl, "sat1")), [])      # no serial link: offered as before

    def test_a_uefi_guest_or_a_nokia_node_is_offered_only_where_its_start_is_taken(self):
        """Full review 12-06, C4/C5."""
        base = Ops(self.ctl, "sat1").spec("sat1")
        uefi = {**base, "qemu": {**base["qemu"], "options": base["qemu"]["options"] + " -bios OVMF_CODE.fd"}}
        nokia = {**base, "qemu": {**base["qemu"], "smbios": "TIMOS:slot=A chassis=SR-1"}}
        self.assertEqual(mover.cannot_run(uefi, {**dict(CAPS), "uefi": []}), "uefi")
        self.assertEqual(mover.cannot_run(uefi, {**dict(CAPS), "uefi": ["x86_64"]}), "")
        # review of C4 (item 7): the agent's own rule. An agent that rewrites no firmware names (older) is refused; a secure-
        # boot guest needs secure-boot firmware where the agent says which it has; an absolute path is the agent's to judge
        self.assertEqual(mover.cannot_run(uefi, dict(CAPS)), "uefi_old")
        sec = {**base, "qemu": {**base["qemu"], "options": base["qemu"]["options"] + " -drive if=pflash,file=OVMF_CODE.secboot.fd"}}
        self.assertEqual(mover.cannot_run(sec, {**dict(CAPS), "uefi": ["x86_64"], "uefi_secure": []}), "uefi_secure")
        self.assertEqual(mover.cannot_run(sec, {**dict(CAPS), "uefi": ["x86_64"], "uefi_secure": ["x86_64"]}), "")
        self.assertEqual(mover.cannot_run(sec, {**dict(CAPS), "uefi": ["x86_64"]}), "")            # it does not say: its start answers
        own = {**base, "qemu": {**base["qemu"], "options": base["qemu"]["options"] + " -bios /usr/share/OVMF/OVMF_CODE.fd"}}
        self.assertEqual(mover.cannot_run(own, {**dict(CAPS), "uefi": []}), "")
        self.assertEqual(mover.cannot_run(nokia, dict(CAPS)), "smbios")
        self.assertEqual(mover.cannot_run(nokia, {**dict(CAPS), "multivm": True}), "")

    def test_a_quick_move_the_target_would_refuse_never_stops_the_device(self):
        """Fourth review 12-06, item 2: a check the offer missed was met only at the target's start, after the stop: the
        device lost its running state for a start that was refused. Now the target's spec is built before the stop."""
        class Refused(Ops):
            def spec(self, dst):
                raise mover.clusterspec.SpecError("n2 has day-0 files (disk) and the agent on sat2 cannot give them")
        ops = Refused(self.ctl, "sat1")
        j = self.mv.start(LAB, 2, "sat2", "quick", ops)
        self.assertEqual(j["state"], "failed")
        self.assertEqual([x for x in ops.log if x[0] in ("stop", "start")], [])      # never stopped, never started
        self.assertIn("cannot give them. It stays where it was.", j["reason"])

    def test_quick_target_that_stops_heartbeating_aborts_in_seconds_and_goes_back(self):
        test = self

        class SlowOps(Ops):                                             # the real start waits up to 180 s for the device to come up
            def start(self, node):
                where = self.ctl.placement.member_of(LAB, node)
                self.log.append(("start", where))
                if where == "sat1":
                    self.on = where
                    return True, ""
                t0 = test.clock.t
                while test.clock.t - t0 < 180:
                    why = self.abort() if getattr(self, "abort", None) else ""
                    if why:
                        return False, why
                    test.clock.t += 1.0                                 # sat2's agent is dead: no heartbeat moves its last_seen
                return False, "it took too long"
        self.agents.pop("sat2")
        t0 = self.clock.t
        ops = SlowOps(self.ctl, "sat1")
        j = self.mv.start(LAB, 2, "sat2", "quick", ops)
        self.assertEqual(j["state"], "failed")
        self.assertIn("sat2 stopped answering", j["reason"])
        self.assertIn("started again where it was", j["reason"])
        self.assertLess(self.clock.t - t0, mover.LOST_S + 5)               # seconds, not the 180 s start wait (was 393 s live)
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")

    def test_a_quick_move_from_the_master_itself_is_refused_before_anything(self):
        """Audit M-05 (12-04): never a start elsewhere from an old or blank disk. Part 8: the master runs nothing itself, so
        a device still placed on it has no synced disk: refused, never stopped, kept where it was."""
        self.ctl.placement.set(LAB, 2, "master")
        ops = Ops(self.ctl, "master")
        j = self.mv.start(LAB, 2, "sat2", "quick", ops)
        self.assertEqual(j["state"], "failed")
        self.assertIn("placed on this server itself", j.get("reason") or "")
        self.assertEqual([e for e in ops.log if e[0] == "stop"], [])
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "master")

    def test_a_device_placed_on_the_master_itself_is_offered_no_move_and_each_machine_says_why(self):
        """Review of Part 8 step 2, item 2: the popup offered quick moves that _quick then refused."""
        self.ctl.placement.set(LAB, 2, "master")
        ops, skipped = Ops(self.ctl, "master"), []
        self.assertEqual(self.mv.targets(LAB, 2, ops.spec("sat1"), ops, skipped=skipped), [])
        self.assertTrue(skipped)
        self.assertTrue(all(why == mover.ON_MASTER_ITSELF for _, why in skipped), skipped)

    def test_cancel_before_the_stop_is_honoured_after_it(self):
        ops = Ops(self.ctl, "sat1")
        stop = ops.stop
        ops.stop = lambda n: (self.mv.cancel(LAB, 2), stop(n))[1]
        j = self.mv.start(LAB, 2, "sat2", "quick", ops)
        self.assertEqual(j["state"], "failed")
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")
        self.assertEqual([x for x in ops.log if x[0] == "start"], [("start", "sat1")])   # it came back

    # fixes5 review 2, item 5: a move's stop that did not answer in time ended the move with no rollback while the stop
    # it had sent went through: the device was down, and the message said it stayed where it was.
    def late_stop(self, goes_down, why="it took too long"):
        class LateStop(Ops):
            def stop(self, node):
                self.log.append(("stop", self.on))
                if goes_down:
                    self.on = None                                        # it went through after the wait ran out
                return False, why

            def stopped_after(self, node):
                self.log.append(("settled",))
                return self.on is None
        ops = LateStop(self.ctl, "sat1")
        return self.mv.start(LAB, 2, "sat2", "quick", ops), ops

    def test_a_stop_that_went_through_late_is_started_again_where_it_was(self):
        j, ops = self.late_stop(True)
        self.assertEqual(j["state"], "failed")
        self.assertIn("It could not be stopped: it took too long. It went down afterwards and was started again where it was.", j["reason"])
        self.assertEqual([x for x in ops.log if x[0] in ("start", "settled")], [("settled",), ("start", "sat1")])
        self.assertEqual(ops.on, "sat1")

    def test_a_lost_target_during_the_stop_reads_as_one_sentence_per_fact(self):
        """fixes5 review 3, item 2: _lost_why ends with "The device stays where it was."; the move added its own sentence
        after it ("... stays where it was.. It went down afterwards ...")."""
        j, ops = self.late_stop(True, why="sat2 stopped answering. The device stays where it was.")
        self.assertEqual(j["reason"], "It could not be stopped: sat2 stopped answering. "
                                      "It went down afterwards and was started again where it was.")

    def test_a_stop_that_never_went_through_leaves_it_running(self):
        j, ops = self.late_stop(False)
        self.assertIn("It stays where it was", j["reason"])
        self.assertEqual([x for x in ops.log if x[0] == "start"], [])
        self.assertEqual(ops.on, "sat1")

    def test_cancel_during_a_slow_stop_waits_for_it_then_starts_it_again(self):
        """Live 2026-11-23: a Cancel cut the stop wait short, the stop already sent went through, the device stayed stopped."""
        test = self

        class SlowStop(Ops):
            def stop(self, node):
                test.mv.cancel(LAB, 2)                                     # pressed while the stop runs
                for _ in range(5):
                    why = self.abort() if getattr(self, "abort", None) else ""
                    if why:
                        return False, why                                  # (the bug: the wait ended, the device still stopped)
                    test.clock.t += 1.0
                self.log.append(("stop", self.on)); self.on = None
                return True, ""
        ops = SlowStop(self.ctl, "sat1")
        j = self.mv.start(LAB, 2, "sat2", "quick", ops)
        self.assertEqual(j["state"], "failed")
        self.assertIn("Cancelled", j["reason"])
        self.assertEqual([x for x in ops.log if x[0] == "start"], [("start", "sat1")])   # started again where it was
        self.assertEqual(ops.on, "sat1")


class Desired(Cluster):
    def test_migration_entries_are_in_the_payload_only_while_they_exist(self):
        self.assertNotIn("migrations", self.ctl.get_desired("sat1"))
        self.ctl.desired.set_migration("sat1", {"id": "a", "role": "source"})
        self.assertEqual(self.ctl.get_desired("sat1")["migrations"][0]["id"], "a")
        v = self.ctl.desired.version("sat1")
        self.ctl.desired.clear_migration("sat1", "a")
        self.assertGreater(self.ctl.desired.version("sat1"), v)
        self.assertNotIn("migrations", self.ctl.get_desired("sat1"))

    def test_heartbeat_keeps_the_agent_version_and_path_rate_in_caps(self):
        self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 1, "version": "0.4.0", "path_bps": 123456, "caps": {"kvm": True}})
        c = self.ctl.store.get("sat1").caps
        self.assertEqual((c["agent"], c["path_bps"], c["kvm"]), ("0.4.0", 123456, True))

    def test_report_keeps_machine_and_migrations(self):
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running", "machine": "pc-i440fx-8.2", "romsize": 1 << 20}],
                                 "migrations": [{"id": "a", "role": "source", "state": "copying memory", "pct": 40}, {"nope": 1}]})
        r = self.ctl.reports["sat1"]
        self.assertEqual(r["running"][0]["machine"], "pc-i440fx-8.2")
        self.assertEqual(r["running"][0]["romsize"], 1 << 20)
        self.assertEqual([(m["id"], m["pct"]) for m in r["migrations"]], [("a", 40)])


if __name__ == "__main__":
    unittest.main()

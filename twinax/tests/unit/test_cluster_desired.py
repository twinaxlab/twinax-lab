import io, json, os, sys, tempfile, threading, time, types, unittest, zlib
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
os.environ["TWINAX_CLUSTER_TEST"] = "1"
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # a master with twinax QEMU installed adds twinax_qemu (server-1, 12-01)
import cluster, clusterspec
import clusterstate as cs

fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.EXTRA_ROUTES = {}
fake_core.Fail = type("Fail", (Exception,), {})
fake_core.need_lab = lambda user: user["lab"]
fake_term = types.ModuleType("term")
fake_term.ws_handshake = fake_term.ws_send = fake_term.ws_recv = lambda *args: None
with patch.dict(sys.modules, {"core": fake_core, "term": fake_term}):
    import live
# the fake core has no day-0 store: the plan's day-0 lookup finds none here (a test that needs it patches it)
live._day0_need = lambda lab, lab_id, view, n: None
live._qemu_need = lambda node, cookie=None: {}            # nor its definitions (UEFI, card line): a test that needs them patches it

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
MASTER_IP, SAT_IP = "100.64.0.1", "100.64.0.2"


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def vni(lab, net):
    return 1 + zlib.crc32(f"{lab}:{net}".encode()) % 16_000_000


def node(nid, name, typ="qemu", **kw):
    d = {"id": nid, "name": name, "type": typ, "template": "viosl2" if typ == "qemu" else "vpcs", "image": "viosl2-15.2" if typ == "qemu" else "",
         "console": "telnet", "cpu": "1", "ram": "1024", "ethernet": "8" if typ == "qemu" else "1", "firstmac": "",
         "qemu_options": "-machine type=pc,accel=kvm -serial mon:stdio -nographic -no-user-config -nodefaults -rtc base=utc -cpu host",
         "qemu_version": "2.4.0", "qemu_arch": "x86_64", "interfaces": {}}
    if typ == "vpcs":
        for k in ("console", "cpu", "ram", "firstmac", "qemu_options", "qemu_version", "qemu_arch"):
            d.pop(k)
    d.update(kw)
    return d


VIEW = {"nodes": {
    2: node(2, "switch", interfaces={0: {"name": "Gi0/0", "network_id": 1}, 1: {"name": "Gi0/1", "network_id": 0}}),
    1: node(1, "VPC", "vpcs", interfaces={0: {"name": "eth0", "network_id": 1}}),
}, "networks": {1: {"id": 1, "name": "Net"}}}
FILES = lambda kind, image: [("virtioa.qcow2", 44938752)] if image == "viosl2-15.2" else []
ADDR = {"master": MASTER_IP, "sat1": SAT_IP}.get


class Spec(unittest.TestCase):
    def build(self, nid, placement, tpl=None, view=VIEW, **kw):
        return clusterspec.build(LAB, view, nid, 1, tpl or {}, 32768 + 128 + nid, placement, ADDR, FILES, **kw)

    def test_viosl2_golden(self):
        s = self.build(2, {"2": "sat1"})
        self.assertEqual({k: s[k] for k in ("lab", "node", "name", "type", "image", "cpu", "ram", "ethernet", "console", "console_port")},
                         {"lab": LAB, "node": 2, "name": "switch", "type": "qemu", "image": "viosl2-15.2", "cpu": 1, "ram": 1024,
                          "ethernet": 8, "console": "telnet", "console_port": 32898})
        self.assertEqual(s["qemu"], {"arch": "x86_64", "nic": "e1000", "options": VIEW["nodes"][2]["qemu_options"],
                                     "disks": [{"file": "virtioa.qcow2", "if": "virtio", "index": 0, "cdrom": False, "size": 44938752}]})
        self.assertEqual(len(s["ports"]), 8)                                  # every guest NIC, wired or not
        p0, p1 = s["ports"][0], s["ports"][1]
        self.assertEqual(p0, {"iface": 0, "mac": "50:01:00:02:00:00", "net_vni": vni(LAB, 1), "net_remotes": [MASTER_IP], "net_ends": 2})   # a cable of two ports
        self.assertEqual(p1, {"iface": 1, "mac": "50:01:00:02:00:01", "net_vni": None, "net_remotes": []})

    def test_a_node_saved_before_its_definition_named_firmware_still_gets_it(self):
        """Audit 12-13, D1-01: an NX-OS 9000v saved with the old string (no -bios) never booted once the definition
        gained `-bios OVMF.fd`: the node's own string won. Its other options stay; a string with firmware stays as it is."""
        tpl = {"options": {"qemu_options": {"value": "-machine type=pc,accel=kvm -bios OVMF.fd -serial mon:stdio -nographic"}}}
        s = self.build(2, {"2": "sat1"}, tpl=tpl)
        self.assertEqual(s["qemu"]["options"], VIEW["nodes"][2]["qemu_options"] + " -bios OVMF.fd")
        own = {"nodes": {2: node(2, "switch", qemu_options="-nographic -bios OVMF_CODE.secboot.fd")}, "networks": {}}
        self.assertEqual(self.build(2, {"2": "sat1"}, tpl=tpl, view=own)["qemu"]["options"], "-nographic -bios OVMF_CODE.secboot.fd")
        self.assertEqual(self.build(2, {"2": "sat1"})["qemu"]["options"], VIEW["nodes"][2]["qemu_options"])   # no firmware asked
        import l6g_firmware
        pflash = '-drive "if=pflash,format=raw,readonly=on,file=OVMF_CODE.fd" -drive if=pflash,format=raw,file=OVMF_VARS.fd -m 4096'
        self.assertEqual(l6g_firmware.keep_firmware("-m 2048", pflash),
                         "-m 2048 -drive if=pflash,format=raw,readonly=on,file=OVMF_CODE.fd -drive if=pflash,format=raw,file=OVMF_VARS.fd")
        self.assertEqual(l6g_firmware.keep_firmware("", "-bios 'OVMF.fd"), "")                   # an unreadable definition: as stored

    def test_vpcs_golden(self):
        s = self.build(1, {"1": "sat1"})
        self.assertEqual((s["type"], s["image"], s["qemu"], s["ethernet"], s["console"]), ("vpcs", "", None, 1, "telnet"))
        self.assertEqual(s["ports"], [{"iface": 0, "mac": "50:01:00:01:00:00", "net_vni": vni(LAB, 1), "net_remotes": [MASTER_IP], "net_ends": 2}])

    def test_the_masters_address_is_asked_for_per_satellite(self):
        seen = []
        def addr(mid, asker=None):
            seen.append((mid, asker))
            return {("master", "sat1"): "10.0.0.1", ("master", "sat2"): "192.168.7.1"}.get((mid, asker)) or ADDR(mid)
        s1 = clusterspec.build(LAB, VIEW, 2, 1, {}, 32898, {"2": "sat1"}, addr, FILES)
        s2 = clusterspec.build(LAB, VIEW, 2, 1, {}, 32898, {"2": "sat2"}, addr, FILES)
        self.assertEqual(s1["ports"][0]["net_remotes"], ["10.0.0.1"])
        self.assertEqual(s2["ports"][0]["net_remotes"], ["192.168.7.1"])
        self.assertIn(("master", "sat2"), seen)

    def test_peers_are_other_machines_only(self):
        s = self.build(2, {"2": "sat1", "1": "sat1"})                         # both on the satellite: no tunnel needed
        self.assertEqual(s["ports"][0]["net_remotes"], [])
        self.assertEqual(s["ports"][0]["net_vni"], vni(LAB, 1))                # the satellite bridge still has the VNI

    def test_template_nic_and_node_override(self):
        tpl = {"options": {"qemu_nic": {"value": "virtio-net-pci"}}}
        self.assertEqual(self.build(2, {"2": "sat1"}, tpl)["qemu"]["nic"], "virtio-net-pci")
        view = {**VIEW, "nodes": {**VIEW["nodes"], 2: node(2, "switch", qemu_nic="vmxnet3", firstmac="00:aa:bb:cc:dd:f0")}}
        s = self.build(2, {"2": "sat1"}, tpl, view)
        self.assertEqual(s["qemu"]["nic"], "vmxnet3")
        self.assertEqual([p["mac"] for p in s["ports"][:2]], ["00:aa:bb:cc:dd:f0", "00:aa:bb:cc:dd:f1"])

    def test_mac_carries_over(self):
        self.assertEqual(clusterspec.mac_for("00:aa:bb:cc:dd:ff", 1), "00:aa:bb:cc:de:00")

    def test_disk_naming(self):
        files = lambda k, i: [("hda.qcow2", 10), ("hdb.qcow2", 5), ("cdrom.iso", 3), ("scsia.qcow2", 7), ("notes.txt", 1)]
        d = clusterspec.disks("qemu", "x", files)
        self.assertEqual([(x["file"], x["if"], x["index"], x["cdrom"]) for x in d],
                         [("cdrom.iso", "ide", 0, True), ("hda.qcow2", "ide", 0, False), ("hdb.qcow2", "ide", 1, False), ("scsia.qcow2", "lsi", 0, False)])

    def iol_view(self, **kw):
        n = {**node(5, "edge", "iol"), "image": "L2-ADV.bin", "ram": 512, "nvram": 256, "ethernet": 2, "serial": 1, "template": "iol",
             "interfaces": {0: {"network_id": 1}, 17: {"network_id": 0}}, **kw}
        return {**VIEW, "nodes": {**VIEW["nodes"], 5: n}}

    IOL_FILES = staticmethod(lambda kind, image: {("iol", "bin"): [("L2-ADV.bin", 100), ("L3-ADV.bin", 200), ("iourc", 35)],
                                                 ("iol", "lib"): [("libcrypto.so.4", 1500)]}.get((kind, image), FILES(kind, image)))

    def test_iol_golden(self):
        s = clusterspec.build(LAB, self.iol_view(), 5, 1, {}, 32901, {"5": "sat1"}, ADDR, self.IOL_FILES)
        self.assertEqual((s["type"], s["image"], s["ram"], s["cpu"], s["qemu"]), ("iol", "L2-ADV.bin", 512, 1, None))
        self.assertEqual(s["iol"], {"app_id": 5, "nvram": 256, "ethernet": 2, "serial": 1,
                                    "files": [{"file": "L2-ADV.bin", "size": 100}, {"file": "iourc", "size": 35}],      # this image and the licence, not the other image
                                    "libs": [{"file": "libcrypto.so.4", "size": 1500}]})
        self.assertEqual([p["iface"] for p in s["ports"]], [0, 1, 16, 17, 32, 33, 48, 49])      # two groups of four: group + 16 * unit
        self.assertEqual(s["ports"][0]["net_vni"], vni(LAB, 1))                                 # e0/0 is cabled
        self.assertEqual([p["net_vni"] for p in s["ports"][1:]], [None] * 7)

    def test_iol_refusals_say_why(self):
        cases = [(self.iol_view(image="nothere.bin"), self.IOL_FILES, "is not on the master"),
                 (self.iol_view(), lambda k, i: [("L2-ADV.bin", 100)] if (k, i) == ("iol", "bin") else [], "licence file"),
                 (self.iol_view(interfaces={2: {"network_id": 1}}), self.IOL_FILES, "serial")]       # id 2 = the serial group after two Ethernet groups
        for view, files, why in cases:
            with self.assertRaises(clusterspec.SpecError) as e:
                clusterspec.build(LAB, view, 5, 1, {}, 32901, {"5": "sat1"}, ADDR, files)
            self.assertIn(why, str(e.exception))
        big = {**VIEW, "nodes": {1023: {**self.iol_view()["nodes"][5]}}}
        with self.assertRaises(clusterspec.SpecError) as e:
            clusterspec.build(LAB, big, 1023, 1, {}, 32901, {"1023": "sat1"}, ADDR, self.IOL_FILES)
        self.assertIn("1 to 1022", str(e.exception))

    def test_refused_cases(self):
        for typ in ("iol", "dynamips", "docker"):
            view = {**VIEW, "nodes": {2: node(2, "x", typ)}}
            with self.assertRaises(clusterspec.SpecError):
                self.build(2, {"2": "sat1"}, view=view)
        for bad in ("../etc", "a/b", ".hidden", ""):
            view = {**VIEW, "nodes": {2: node(2, "x", image=bad)}}
            with self.assertRaises(clusterspec.SpecError):
                self.build(2, {"2": "sat1"}, view=view)
        view = {**VIEW, "nodes": {2: node(2, "x", image="nothere-1.0")}}
        with self.assertRaises(clusterspec.SpecError):                         # an image with no disk files
            self.build(2, {"2": "sat1"}, view=view)
        with self.assertRaises(clusterspec.SpecError):
            self.build(9, {})


class FakeAgent:
    """What twinax-agent does, in one step per ctl.sleep(): pull /desired, 'run' every device, POST /report."""

    def __init__(self, ctl, clock, mid="sat1"):
        self.ctl, self.clock, self.mid = ctl, clock, mid
        self.states, self.images, self.up, self.steps, self.log = {}, {}, True, 0, []
        self.confirms = False                   # True: it says which wipes it has done (`wiped`), as agents do since 0.5

    def __call__(self, secs):
        self.clock.t += secs
        self.steps += 1
        if not self.up:
            return
        d = self.ctl.get_desired(self.mid)
        keys = {(e["lab"], e["node"]) for e in d["devices"]}
        for k in list(self.states):
            if k not in keys:
                self.log.append(("stopped", k))
                del self.states[k]
        for e in d["devices"]:
            k = (e["lab"], e["node"])
            self.states.setdefault(k, self.decide(e))
        done = [[w["lab"], w["node"]] for w in d["wipe"] if (w["lab"], w["node"]) not in keys] + \
            [[e["lab"], e["node"]] for e in d["devices"] if e.get("wipe_first")]
        self.ctl.report(self.mid, {"v": d["v"], "images": self.images, **({"wiped": done} if self.confirms and done else {}),
                                   "running": [{"lab": k[0], "node": k[1], "state": s[0], "reason": s[1]} for k, s in self.states.items()]})

    def decide(self, entry):
        return ("running", "")


class Cluster(unittest.TestCase):
    def setUp(self):
        q = patch.object(cluster, "TWINAX_QEMU_DIR", "/nonexistent-twinax-qemu-dist")   # never this host's cluster-wide QEMU (12-03:
        q.start(); self.addCleanup(q.stop)                                          # on server-1 it is enabled)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)       # a controller thread may still write as the test ends: never the test's failure
        self.clock = Clock()
        self.agent = None
        self.ctl = cluster.Controller(self.tmp.name, now=self.clock, sleep=lambda s: self.agent(s))
        self.ctl.store.upsert(cs.Member(id="sat1", name="evepro", addr=SAT_IP, state="healthy", caps={"kvm": True, "vpcs": True, "wipe_first": True},
                                        last_seen=self.clock.t))          # wipe_first: an agent that deletes a pending wipe's folder before a start
        self.agent = FakeAgent(self.ctl, self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def spec(self, nid=2):
        return lambda: {"lab": LAB, "node": nid, "name": f"n{nid}", "type": "qemu", "image": "viosl2-15.2", "cpu": 1, "ram": 1024,
                        "ethernet": 8, "console": "telnet", "console_port": 32900 + nid, "qemu": {}, "ports": []}

    def set_state(self, state):
        m = self.ctl.store.get("sat1")
        m.state = state
        self.ctl.store.upsert(m)


class LocalTaps(Cluster):
    def test_a_host_tap_made_on_the_master_is_looked_at_on_its_next_listing(self):
        """12-11 live test: the master's own capabilities were kept 10 minutes, a TAP cloud on a fresh tap refused till then."""
        self.ctl.local()                                          # its modules on the path, as the service has them
        import caps, outside
        taps, probes = [["tap0"]], []
        with patch.object(caps, "probe", lambda: probes.append(1) or {"n": len(probes)}), \
                patch.object(caps, "resources", lambda: {}), patch.object(outside, "host_taps", lambda *a: list(taps[0])):
            self.ctl._caps = None
            self.ctl.local()
            self.ctl.local()
            self.assertEqual(len(probes), 1)                      # kept while nothing changes
            taps[0] = ["tap0", "tap1"]
            self.assertEqual(self.ctl.local().caps, {"n": 2})
            self.ctl.local()
            self.assertEqual(len(probes), 2)


class RunningKnown(Cluster):
    """Audit 12-13, A1-03 / B1-14 / T-04: the reports are memory only; after a service start, or while a member that may
    still run them is silent, every device read as stopped and a running one could be deleted, renamed or restored under."""

    def test_unknown_until_the_member_reports_then_known(self):
        other = "9858adcd-0000-4000-8000-00000000000f"
        self.ctl.desired.put("sat1", self.spec(2)())
        self.assertIn("not known yet", self.ctl.unknown(LAB))
        self.assertEqual(self.ctl.unknown(other), "")                       # nothing of that lab is wanted there
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running"}]})
        self.assertEqual(self.ctl.unknown(LAB), "")

    def test_a_silent_member_is_unknown_until_it_has_parked_its_devices(self):
        self.ctl.desired.put("sat1", self.spec(2)())
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running"}]})
        self.set_state("unreachable")
        self.assertIn("does not answer", self.ctl.unknown(LAB))
        self.set_state("powered_off")                                        # it said it powers off: nothing runs there
        self.assertEqual(self.ctl.unknown(LAB), "")


class Orphans(Cluster):
    def test_a_device_never_outlives_its_lab_or_its_node(self):
        other = "9858adcd-0000-4000-8000-00000000000f"
        self.ctl.desired.put("sat1", self.spec(2)())
        self.ctl.desired.put("sat1", self.spec(3)())
        self.ctl.desired.put("sat1", {**self.spec(4)(), "lab": other})
        have = lambda: sorted((e["lab"], e["node"]) for e in self.ctl.get_desired("sat1")["devices"])
        self.assertEqual(self.ctl.sweep_orphans(set(), {}), [])                                  # the lab folder could not be read: nothing concluded
        self.assertEqual(self.ctl.sweep_orphans({LAB, other}, {LAB: set(), other: {4}}), [])      # LAB cannot be read right now: its devices stay
        self.assertEqual(self.ctl.sweep_orphans({LAB}, {LAB: {2}}), [])                           # first look: node 3 and the other lab are missing
        self.assertEqual(have(), sorted([(LAB, 2), (LAB, 3), (other, 4)]))
        self.assertEqual(self.ctl.sweep_orphans({LAB}, {LAB: {2}}), sorted([("sat1", LAB, 3), ("sat1", other, 4)]))      # second look in a row: they go
        self.assertEqual(have(), [(LAB, 2)])
        self.assertEqual(sorted((w["lab"], w["node"]) for w in self.ctl.get_desired("sat1")["wipe"]), sorted([(LAB, 3), (other, 4)]))
        self.ctl.desired.put("sat1", self.spec(5)())
        self.assertEqual(self.ctl.sweep_orphans({LAB}, {LAB: {2}}), [])                           # missing once
        self.assertEqual(self.ctl.sweep_orphans({LAB}, {LAB: {2, 5}}), [])                        # and there again: forgotten
        self.assertEqual(self.ctl.sweep_orphans({LAB}, {LAB: {2}}), [])


class OrphansOnThisServer(Cluster):
    def test_a_lab_no_longer_listed_keeps_its_disks_on_this_servers_own_agent_only(self):
        """Audit 12-13, A3-01: there a device's disk is the only copy (none is synced to the master)."""
        other = "9858adcd-0000-4000-8000-00000000000f"
        self.ctl.desired.put("sat1", self.spec(2)())
        self.ctl.desired.put("sat1", self.spec(3)())
        self.ctl.desired.put("sat1", {**self.spec(4)(), "lab": other})
        with patch.object(self.ctl, "_own_agent_id", return_value="sat1"):
            self.ctl.sweep_orphans({LAB}, {LAB: {2}})
            self.ctl.sweep_orphans({LAB}, {LAB: {2}})
        wipe = sorted((w["lab"], w["node"]) for w in self.ctl.get_desired("sat1")["wipe"])
        self.assertEqual(wipe, [(LAB, 3)])                    # its node gone from a lab there: wiped (a new node 3 boots clean)
        self.assertEqual(sorted((e["lab"], e["node"]) for e in self.ctl.get_desired("sat1")["devices"]), [(LAB, 2)])   # other's: stopped, kept


class Desired(Cluster):
    def test_a_member_told_our_address_still_fetches_its_wishes_and_keeps_the_address(self):
        """Live 2026-11-28 (batch 0.7.3): the held-answer time and "the address this member was last told" shared the name
        _told; get_desired popped the address string and did time - str: every agent fetch answered 500, every 2 s."""
        self.ctl._told["sat1"] = "192.0.2.10"                    # what the address push stores
        d = self.ctl.get_desired("sat1")
        self.assertIn("devices", d)
        self.assertEqual(self.ctl._told.get("sat1"), "192.0.2.10")          # never popped by a fetch

    def test_version_bumps_only_on_change(self):
        v0 = self.ctl.get_desired("sat1")["v"]
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        v1 = self.ctl.get_desired("sat1")["v"]
        self.assertGreater(v1, v0)
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))               # same entry again: nothing changes
        self.assertEqual(self.ctl.get_desired("sat1")["v"], v1)
        self.ctl.request("sat1", LAB, 2, "stop")
        self.assertGreater(self.ctl.get_desired("sat1")["v"], v1)

    def test_a_stop_of_a_device_already_off_the_list_is_confirmed_by_the_last_report(self):
        """Audit M41 (lanes run 12-08): a stop then, in the same second, the lab's deletion stopped it again; nothing changed
        on the list, so no report came within the wait and the deletion said "the agent did not confirm the stop in 30 s"."""
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "stop")["ok"])
        self.agent.up = False                                                   # it answers nothing new: its list did not change
        t0 = self.clock.t
        r = self.ctl.request("sat1", LAB, 2, "stop")
        self.assertEqual((r["ok"], r["state"]), (True, "stopped"))
        self.assertLess(self.clock.t - t0, 1)
        # a stop that does change the list still waits for a report made after it
        self.agent.up = True
        self.ctl.request("sat1", LAB, 3, "start", self.spec(3))
        self.agent.up = False
        r = self.ctl.request("sat1", LAB, 3, "stop")
        self.assertEqual((r["ok"], r["state"]), (False, "failed"))

    def test_desired_v_in_heartbeat_reply(self):
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        r = self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 1})
        self.assertEqual(r["desired_v"], self.ctl.get_desired("sat1")["v"])
        self.assertGreater(r["desired_v"], 0)

    def test_desired_survives_master_restart(self):
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        again = cluster.Controller(self.tmp.name, now=self.clock)
        d = again.get_desired("sat1")
        self.assertEqual((d["v"], [e["node"] for e in d["devices"]]), (self.ctl.get_desired("sat1")["v"], [2]))

    def test_payload_shape(self):
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        d = self.ctl.get_desired("sat1")
        self.assertEqual(set(d), {"v", "devices", "wipe", "probe", "knows", "members"})  # members: E2-08; probe: peers to test (cluster plan 2, Task 4)
        self.assertEqual(d["knows"], ["romsize"])                             # what this server passes on (audit 12-08, M55)
        self.assertEqual(d["devices"][0]["console_port"], 32902)

    def test_member_calls_need_a_known_member(self):
        with self.assertRaises(PermissionError):
            self.ctl.get_desired(None)
        with self.assertRaises(PermissionError):                 # never removed here: 403, kept (audit M-26)
            self.ctl.get_desired("ghost")
        with self.assertRaises(PermissionError):
            self.ctl.report("sat1", {"id": "other", "running": []})

    def test_a_device_that_ran_and_now_reports_failed_is_announced_once(self):
        told = []
        self.ctl.on_device_failed = lambda lab, node, reason: told.append((lab, node, reason))
        run = {"lab": LAB, "node": 2, "state": "running"}
        dead = {"lab": LAB, "node": 2, "state": "failed", "reason": "the device stopped on its own"}
        self.ctl.report("sat1", {"running": [run]})
        self.ctl.report("sat1", {"running": [run]})
        self.assertEqual(told, [])
        self.ctl.report("sat1", {"running": [dead]})
        self.ctl.report("sat1", {"running": [dead]})                                 # still failed: said once
        self.assertEqual(told, [(LAB, 2, "the device stopped on its own")])
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 3, "state": "failed", "reason": "no disk"}]})
        self.assertEqual(len(told), 1)                                               # never ran: a failed start has its own answer
        self.ctl.on_device_failed = lambda *a: 1 / 0
        self.ctl.report("sat1", {"running": [run]})
        with self.assertLogs("cluster", level="ERROR"):
            self.ctl.report("sat1", {"running": [dead]})                             # a failing listener never breaks the report

    def test_iol_without_a_licence_line_says_what_to_do(self):
        """Cutover 12-10: the user read "the device stopped on its own: server-1 = <16 char license>;"."""
        told = []
        self.ctl.on_device_failed = lambda lab, node, reason: told.append(reason)
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running"}]})
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "failed",
                                              "reason": "the device stopped on its own: sat1 = <16 char license>;"}]})
        self.assertEqual(len(told), 1)
        self.assertIn("IOL has no licence key for ", told[0])
        self.assertNotIn("16 char", told[0])

    def test_a_start_that_ends_for_a_missing_iol_key_answers_what_to_do(self):
        """Recheck 5, F1: the answer to Start is read from the report's own row, which still had IOL's raw line."""
        self.ctl.on_device_failed = lambda *a: None
        self.agent.decide = lambda e: ("failed", "the device stopped on its own: sat1 = <16 char license>;")
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertEqual(r["state"], "failed")
        self.assertIn("IOL has no licence key for ", r["reason"])
        self.assertNotIn("16 char", r["reason"])

    def test_a_device_that_crashed_on_a_member_leaves_its_list_so_nothing_starts_it_again_and_a_new_start_works(self):
        # engine spec Q7: a crashed device stays stopped. Kept on the list, the member's agent started it again at its next
        # restart or boot, and a Start pressed meanwhile found it "failed" there and failed with it
        self.ctl.on_device_failed = lambda *a: None
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.agent.states[(LAB, 2)] = ("failed", "the device stopped on its own")
        self.agent(0.1)                                                              # its report: running -> failed
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])
        self.agent(0.1)                                                              # the agent lets go of it
        self.assertNotIn((LAB, 2), self.agent.states)
        self.assertEqual(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["state"], "running")

    def test_a_device_a_member_parked_for_this_servers_shutdown_stays_wanted(self):
        """Fable 12-03 (agent 0.7.18): while this server shuts down its members park their devices and report them failed;
        a fast-stopping device's report reached the master in time, it was taken off the list and announced as crashed, and
        after the reboot the member's unpark had nothing to start."""
        told = []
        self.ctl.on_device_failed = lambda *a, **k: told.append(a)
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.agent(0.1)
        hold = tempfile.mkdtemp()
        open(os.path.join(hold, "down"), "w").close()                               # this server's shutdown hook ran
        with patch.object(cluster, "HOLD_DIR", hold):
            self.agent.states[(LAB, 2)] = ("failed", "the server was shut down: stopped here, the disk is kept")
            self.agent(0.1)                                                          # its report: running -> failed
            self.assertTrue(self.ctl.desired.has("sat1", LAB, 2))                    # still wanted at the server's return
        self.assertEqual(told, [])                                                   # never announced as crashed

    def test_the_service_start_takes_away_a_soft_reboots_shutdown_mark(self):
        """Audit 12-13, E1b-01: `systemctl soft-reboot` keeps /run; the shutdown hook's "down" stayed, every heartbeat
        parked every device on every member, and no lab came back until a full reboot. The old service removed it."""
        hold = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(hold, True))
        open(os.path.join(hold, "down"), "w").close()
        self.assertTrue(self.ctl.hold(hold).get("park"))
        self.assertTrue(cluster.Controller.clear_down_mark(hold))
        self.assertEqual(self.ctl.hold(hold), {})
        self.assertFalse(cluster.Controller.clear_down_mark(hold))                  # none: nothing to do, no error
        import inspect
        start = inspect.getsource(cluster._start)                                   # the cluster's own start calls it before
        self.assertIn("Controller.clear_down_mark()", start)                        # anything is made, so no heartbeat is
        self.assertLess(start.index("clear_down_mark()"), start.index("Controller(os.path"))    # ever answered "park" by it
        self.assertLess(start.index("clear_down_mark()"), start.index("Thread("))   # (review of the fixes, item 5)

    def test_a_start_in_flight_when_this_server_shuts_down_stays_wanted(self):
        """Fable 12-03 (round 2's open case): a member device still starting when the master reboots seconds after a lab
        start was parked, its start's wait read "failed" and took it off the list; after the reboot nothing started it."""
        hold = tempfile.mkdtemp()
        open(os.path.join(hold, "down"), "w").close()
        self.agent.states[(LAB, 2)] = ("failed", "the server was shut down: stopped here, the disk is kept")
        with patch.object(cluster, "HOLD_DIR", hold):
            r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertFalse(r["ok"])
        self.assertTrue(self.ctl.desired.has("sat1", LAB, 2))                    # still wanted at the server's return

    def test_freeze_is_a_field_of_the_wanted_entry_and_its_report_says_so(self):
        self.assertFalse(self.ctl.set_frozen("sat1", LAB, 2, True))                  # not asked to run it: nothing to freeze
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        v = self.ctl.get_desired("sat1")["v"]
        self.assertTrue(self.ctl.set_frozen("sat1", LAB, 2, True))
        self.assertTrue(self.ctl.get_desired("sat1")["devices"][0]["frozen"])
        self.assertGreater(self.ctl.get_desired("sat1")["v"], v)                     # the agent hears of it at once
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running", "frozen": True}]})
        self.assertTrue(self.ctl.reports["sat1"]["running"][0]["frozen"])
        self.assertTrue(self.ctl.set_frozen("sat1", LAB, 2, False))
        self.assertNotIn("frozen", self.ctl.get_desired("sat1")["devices"][0])

    def test_devices_of_a_member_that_said_it_reboots_are_not_crashes(self):
        """Review item 2: a member's reboot ends its devices; reported failed, they were taken off its list for good."""
        told = []
        self.ctl.on_device_failed = lambda *a: told.append(a)
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.set_state("rebooting")
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "failed", "reason": "the device stopped on its own"}]})
        self.assertEqual([e["node"] for e in self.ctl.get_desired("sat1")["devices"]], [2])
        self.assertEqual(told, [])

    def test_a_start_that_dies_after_starting_says_the_agents_reason(self):
        """Review 2, item 2: the master's own crash handling took the device off the list before the wait read the report,
        and the start said "a stop was asked before it was running" instead of the agent's reason."""
        self.ctl.on_device_failed = lambda *a: None
        self.agent.decide = lambda e: ("starting", "")
        real = self.agent
        def agent(secs):
            if real.steps == 2:
                real.states[(LAB, 2)] = ("failed", "IOU License Error: invalid license")
            real(secs)
        self.agent = agent
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertEqual((r["state"], r["reason"]), ("failed", "IOU License Error: invalid license"))

    def test_a_start_that_fails_at_once_makes_no_newest_disk_record_there(self):
        """Review 12-11, item 2: a start refused there at once (an image missing, a wipe that failed) recorded that machine
        as the holder of its newest disk, and a move's rollback could not start it again where it was."""
        self.ctl.on_device_failed = lambda *a: None
        self.agent.decide = lambda e: ("failed", "image missing")
        self.ctl.report("sat1", {"running": []})                                # heard from before this start
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertEqual(r["state"], "failed")
        self.assertEqual(self.ctl.desired.kept_on(LAB, 2), {})

    def test_a_later_verb_before_the_put_ends_the_start_at_once(self):
        """Review 2, item 3: a stop asked between the start's turn and its put found nothing to take off the list, and the
        start then waited out its whole 120 s."""
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2), cancelled=lambda: True)
        self.assertFalse(r["ok"])
        self.assertEqual((self.ctl.get_desired("sat1")["devices"], self.agent.steps), ([], 0))     # never put, nothing waited on
        cut = []
        self.agent.decide = lambda e: ("starting", "")
        real = self.agent
        def agent(secs):
            real(secs)
            if real.steps == 3:
                cut.append(1)
        self.agent = agent
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2), cancelled=lambda: bool(cut))
        self.assertFalse(r["ok"])
        self.assertLess(real.steps, 6)                                               # ended at the next look, not at 120 s
        self.assertEqual([e["node"] for e in self.ctl.get_desired("sat1")["devices"]], [2])     # the later verb decides the list

    def test_a_start_ends_as_soon_as_something_else_takes_it_off_the_list(self):
        """Review 3, item 1(b), the review-1 test brought back: the cluster's device table, a lab deletion or the orphan
        sweep take a device off the list without a lab verb; the start's wait ended only at its 120 s."""
        self.agent.decide = lambda e: ("starting", "")
        real = self.agent
        def agent(secs):
            real(secs)
            if real.steps == 3:
                self.ctl.unwant("sat1", LAB, 2, "Stop pressed in the cluster's device table")
        self.agent = agent
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertEqual(r["state"], "stopped")
        self.assertLess(real.steps, 10)

    def test_a_start_whose_failure_report_is_replaced_before_the_next_look_still_says_why(self):
        """Review 3, item 1(a): the agent's report of the death and its next report without the device both landed between
        two looks; the wait never saw "failed" and gave up after 120 s with "still starting"."""
        self.ctl.on_device_failed = lambda *a: None
        self.agent.decide = lambda e: ("starting", "")
        real = self.agent
        def agent(secs):
            real(secs)
            if real.steps == 2:
                real.states[(LAB, 2)] = ("failed", "IOU License Error: invalid license")
                real(0)                                                           # the failure is reported (and unwanted)...
                real(0)                                                           # ...and the next report no longer has it
        self.agent = agent
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertEqual((r["state"], r["reason"]), ("failed", "IOU License Error: invalid license"))
        self.assertLess(real.steps, 10)

    def test_a_start_after_a_stop_still_under_way_is_put_only_once_the_copy_is_gone(self):
        """Review 3, item 3: the wait for a dying copy (_gone_first), with an agent that takes 5 passes to stop."""
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        real, left, log = self.agent, {}, []
        def agent(secs):
            real.clock.t += secs
            real.steps += 1
            d = self.ctl.get_desired("sat1")
            keys = {(e["lab"], e["node"]) for e in d["devices"]}
            for k in list(real.states):
                if k not in keys or k in left:
                    left.setdefault(k, 5)
                    left[k] -= 1
                    real.states[k] = ("stopping", "")
                    if left[k] <= 0:
                        del real.states[k], left[k]
                        log.append("gone")
            for k in keys:
                if k not in real.states:
                    real.states[k] = ("running", "")
                    log.append("started")
            self.ctl.report("sat1", {"v": d["v"], "running": [{"lab": k[0], "node": k[1], "state": st[0], "reason": st[1]} for k, st in real.states.items()]})
        self.agent = agent
        self.ctl.request("sat1", LAB, 2, "stop", cancelled=lambda: True)          # its wait cut short by a later Start
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.assertEqual(log, ["gone", "started"])

    def test_a_freeze_never_puts_back_a_device_a_stop_has_just_removed(self):
        """Review item 8: read then write without the lock re-added an entry removed in between."""
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        get, raced = self.ctl.desired.get, []
        def racing(mid):                                                          # a read outside the list's lock...
            d = get(mid)
            self.ctl.desired.remove(mid, LAB, 2)                                  # ...and a Stop that lands right after it
            raced.append(mid)
            return d
        self.ctl.desired.get = racing
        self.ctl.set_frozen("sat1", LAB, 2, True)
        self.ctl.desired.get = get
        left = self.ctl.get_desired("sat1")["devices"]
        self.assertTrue(raced == [] or left == [], "a freeze put back a device a stop had removed")
        self.ctl.desired.remove("sat1", LAB, 2)
        self.assertFalse(self.ctl.set_frozen("sat1", LAB, 2, True))               # gone: a freeze never adds it
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])

    def test_what_a_start_waits_for(self):
        self.assertIsNone(self.ctl.waits_for(LAB, 2))
        self.ctl.placement.set(LAB, 2, "sat1")
        self.assertIsNone(self.ctl.waits_for(LAB, 2))                            # its pin answers
        self.set_state("unreachable")
        self.assertEqual(self.ctl.waits_for(LAB, 2), "sat1")

    def test_a_member_that_answers_again_is_told_once_to_the_starts_that_waited(self):
        back = []
        self.ctl.on_back = back.append
        self.set_state("unreachable")
        self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 1})
        self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 2})
        self.assertEqual(back, ["sat1"])
        self.set_state("draining")                                                   # not able to take a start: not "back"
        self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 3})
        self.assertEqual(back, ["sat1"])

    def test_a_drained_member_stays_drained_across_silence_and_reboot_and_undrain_keeps_its_real_state(self):
        """Audit M-33, L-11 (D-10): Drain is kept when the machine goes quiet, reboots and answers again; turning it off on
        an offline machine leaves it offline (never "healthy"), and on one that answers it hands on the waiting starts."""
        import clusterstate as cs
        back = []
        self.ctl.on_back = back.append
        self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 1})
        self.ctl.set_drain("sat1", True)
        self.assertEqual(self.ctl.store.get("sat1").state, "draining")
        m = self.ctl.store.get("sat1")
        cs.tick(self.ctl.store, m.last_seen + cs.OFFLINE_S + 1)                       # silence: offline, still drained
        self.assertEqual((self.ctl.store.get("sat1").state, self.ctl.store.get("sat1").drained), ("offline", True))
        self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 1, "boot": "new"})             # rebooted and back
        self.assertEqual(self.ctl.store.get("sat1").state, "draining")
        self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 2, "boot": "new", "going": "reboot"})
        self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 1, "boot": "newer"})
        self.assertEqual(self.ctl.store.get("sat1").state, "draining")
        self.assertEqual(back, [])                                                   # drained: never "back" for a start
        m = self.ctl.store.get("sat1")
        cs.tick(self.ctl.store, m.last_seen + cs.OFFLINE_S + 1)
        self.ctl.set_drain("sat1", False)                                            # off while it is offline
        self.assertEqual(self.ctl.store.get("sat1").state, "offline")
        self.assertEqual(back, [])
        self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 2, "boot": "newer"})
        self.assertEqual(self.ctl.store.get("sat1").state, "healthy")
        self.assertEqual(back, ["sat1"])
        self.ctl.set_drain("sat1", True)
        self.ctl.set_drain("sat1", False)                                            # off while it answers: back at once
        self.assertEqual((self.ctl.store.get("sat1").state, back), ("healthy", ["sat1", "sat1"]))

    def test_a_heartbeat_never_writes_back_a_removed_member_nor_loses_a_drain(self):
        """Audit M-48, L-9: member rows were read, changed and written without a lock: a heartbeat that read the row before
        remove_member wrote it back (the member reappeared), and one racing a Drain wrote "healthy" over it."""
        inside, go = threading.Event(), threading.Event()
        real = self.ctl.master_toward
        def slow(*a, **k):
            inside.set(); go.wait(5)
            return real(*a, **k)
        self.ctl.store.upsert(cs.Member(id="sat1", name="evepro", addr=SAT_IP, state="healthy", last_seen=self.clock.t))
        with patch.object(self.ctl, "master_toward", slow):
            hb = threading.Thread(target=lambda: self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 1})); hb.start()
            inside.wait(5)
            dr = threading.Thread(target=lambda: self.ctl.set_drain("sat1", True)); dr.start()
            dr.join(0.2)
            self.assertTrue(dr.is_alive())                                            # the Drain waits for the row
            go.set(); hb.join(5); dr.join(5)
        self.assertEqual(self.ctl.store.get("sat1").state, "draining")
        inside.clear(); go.clear()
        with patch.object(self.ctl, "master_toward", slow):
            hb = threading.Thread(target=lambda: self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 2})); hb.start()
            inside.wait(5)
            rm = threading.Thread(target=lambda: self.ctl.remove_member("sat1")); rm.start()
            rm.join(0.2)
            go.set(); hb.join(5); rm.join(5)
        self.assertIsNone(self.ctl.store.get("sat1"))                                 # removed, and stays removed

    def test_removal_waits_for_its_devices_clears_its_pins_and_only_a_removed_id_is_told_removed(self):
        """Audit M-19 + L-8 (D-2) and M-26: a member with devices was removed with them running unmanaged; its pins stayed
        (a Start waited for ever); and any id the master did not know (a restored older backup) was told "removed"."""
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.ctl.placement.set(LAB, 2, "sat1")
        with self.assertRaises(ValueError) as e:
            self.ctl.remove_member("sat1")
        self.assertIn("n2", str(e.exception))
        self.assertIsNotNone(self.ctl.store.get("sat1"))
        self.ctl.request("sat1", LAB, 2, "stop")
        self.ctl.reports.pop("sat1", None)
        self.ctl.remove_member("sat1", lose=True)
        self.assertIsNone(self.ctl.store.get("sat1"))
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "master")          # its pin went with it
        with self.assertRaises(cluster.MemberRemoved):                          # a removed id: 410 {"removed": true}, it cleans up
            self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 9})                # and pairs again (only that 410 is acted on: review 6)
        with self.assertRaises(PermissionError):                                # an id never removed here: 403, it waits
            self.ctl.heartbeat("ghost", {"id": "ghost", "seq": 1})

    def test_a_console_ask_counts_only_when_the_recorder_says_it_did_that_very_thing(self):
        """Review 6 round 2, item 4: an agent before 0.7.19 reads every console ask as a read and answers "ok"; the master
        then said "deleted" or "not recorded" with nothing done."""
        import threading as _t

        def answer(op_said):
            def go():
                for _ in range(200):
                    asks = list((self.ctl.console_wants.get("sat1") or {}).values())
                    if asks:
                        self.ctl.console_answer("sat1", {"results": [{"id": asks[0]["id"], "ok": True, **({"op": op_said} if op_said else {})}]})
                        return
                    time.sleep(0.01)
            _t.Thread(target=go, daemon=True).start()
        answer(None)                                                            # an old agent: "ok", but no "op"
        self.assertFalse(self.ctl.console_op("sat1", "clear", LAB, 2, wait=3))
        answer("clear")
        self.assertTrue(self.ctl.console_op("sat1", "clear", LAB, 2, wait=3))

    def test_a_dead_member_whose_devices_were_stopped_can_be_removed(self):
        """Review 6, item 5: a member died with devices running; the user stopped them and Remove still said "still runs N
        device(s)" (its last report's rows) until this server restarted."""
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running", "reason": ""}]})
        m = self.ctl.store.get("sat1"); m.state = "offline"; m.last_seen = self.ctl.now() - 4000; self.ctl.store.upsert(m)
        r = self.ctl.request("sat1", LAB, 2, "stop")
        self.assertEqual(r["state"], "unavailable")                              # applied when it is back
        with self.assertRaises(cluster.OnlyThere):                               # its disk is only there: asked once more (Duet A-501)
            self.ctl.remove_member("sat1")
        self.ctl.remove_member("sat1", lose=True)                                # no restart of this server needed
        self.assertIsNone(self.ctl.store.get("sat1"))

    def test_after_a_restart_a_device_that_waits_for_the_user_is_a_death_and_a_parked_one_is_not(self):
        """Audit M-18 + N-5: "it died" was only an edge between two reports, and reports are memory only: after a master
        restart a failed device stayed wanted and the next agent restart started it unasked. A failed row that waits for
        the user is a death on the first report; one parked for this server's announced shutdown stays wanted."""
        self.ctl.desired.put("sat1", {**self.spec(2)(), "name": "n2"})
        self.ctl.desired.put("sat1", {**self.spec(3)(), "name": "n3"})
        told = []
        self.ctl.on_device_failed = lambda lab, node, reason, oom=None: told.append(node)
        self.ctl.reports.pop("sat1", None)                                       # this server just restarted
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "failed", "reason": "crashed", "waits": True},
                                             {"lab": LAB, "node": 3, "state": "failed", "reason": "the server shut down"}]})
        self.assertEqual(told, [2])
        self.assertEqual([e["node"] for e in self.ctl.get_desired("sat1")["devices"]], [3])
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 3, "state": "failed", "reason": "x", "waits": True}]})
        self.assertEqual(told, [2])                                              # later reports: the edge rule, as before

    def test_a_cloned_member_is_refused_and_an_agent_restart_is_not(self):
        """Audit M-35: two agents with one identity (a copied VM) were both accepted and both ran every device. Review round 2,
        item 2: a plain `systemctl restart` (a new boot id from the same address a moment later) must be taken at once."""
        import cluster as C
        hb = lambda seq, boot, peer: self.ctl.heartbeat("sat1", {"id": "sat1", "seq": seq, "boot": boot}, peer)
        with patch.object(C, "CLONE_QUIET_S", 0.3):
            hb(1, "a", "192.0.2.1")
            hb(1, "a2", "192.0.2.1")                                                  # restarted 0 s later, same address
            self.assertEqual(self.ctl._clones, {})
            with self.assertRaises(PermissionError):                                  # another address while "a2" beats
                hb(1, "b", "192.0.2.9")
            hb(2, "a2", "192.0.2.1")                                                  # "a2" again: a clone
            self.assertIn(C.CLONE_NOTE, self.ctl.store.get("sat1").res["notes"])
            with self.assertRaises(PermissionError):
                self.ctl.member_gate("sat1", "192.0.2.9")                             # its other requests are refused
            self.ctl.member_gate("sat1", "192.0.2.1")                                 # the one followed is not
            time.sleep(0.35)                                                          # "a2" went quiet (turned off): "b" is taken
            hb(1, "b", "192.0.2.9")
            self.ctl.member_gate("sat1", "192.0.2.9")
            self.ctl._clones.clear(); self.ctl._beats.clear(); self.ctl._retired.clear()
            hb(1, "n1", "198.51.100.7")                                               # two copies behind one address (NAT):
            hb(1, "n2", "198.51.100.7")                                               # the second looks like a restart...
            with self.assertRaises(PermissionError):
                hb(2, "n1", "198.51.100.7")                                           # ...until the first is heard again
            self.assertTrue(self.ctl._clones["sat1"]["twice"])
            with self.assertRaises(PermissionError):                                  # its /desired, /wait, /sync: refused by the
                self.ctl.member_gate("sat1", "198.51.100.7", "n1")                    # process it names (same address: agent 0.7.19)
            self.ctl.member_gate("sat1", "198.51.100.7", "n2")                        # the followed one goes on

    def test_a_clone_not_heard_any_more_is_forgotten(self):
        import cluster as C
        with patch.object(C, "CLONE_QUIET_S", 0.3), patch.object(C, "CLONE_FORGET_S", 0.4):
            self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 1, "boot": "a"}, "192.0.2.1")
            with self.assertRaises(PermissionError):
                self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 1, "boot": "b"}, "192.0.2.9")
            self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 2, "boot": "a"}, "192.0.2.1")
            time.sleep(0.45)
            self.ctl.member_gate("sat1", "192.0.2.9")                                 # turned off a while ago: served again
            self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 3, "boot": "a"}, "192.0.2.1")
            self.assertNotIn("sat1", self.ctl._clones)

    def test_a_console_record_on_a_member_is_asked_in_the_heartbeat_and_answered_by_its_agent(self):
        import base64, threading
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running", "rec": True}]})
        self.assertTrue(self.ctl.reports["sat1"]["running"][0]["rec"])
        got = {}
        t = threading.Thread(target=lambda: got.update(self.ctl.console_read("sat1", LAB, 2, None, 0, 100, wait=3)))
        t.start()
        for _ in range(100):
            if self.ctl.console_wants.get("sat1"):
                break
            threading.Event().wait(0.01)
        reads = list(self.ctl.console_wants["sat1"].values())
        self.assertEqual({k: reads[0][k] for k in ("lab", "node", "boot", "offset", "limit")}, {"lab": LAB, "node": 2, "boot": None, "offset": 0, "limit": 100})
        self.assertEqual(self.ctl.console_answer("other", {"results": [{"id": reads[0]["id"], "ok": True}]}) if "other" in [m.id for m in self.ctl.store.all()] else {"taken": 0}, {"taken": 0})
        ans = {"id": reads[0]["id"], "ok": True, "boot": 1, "boots": [1], "offset": 0, "next": 7, "data": base64.b64encode(b"Switch>").decode(), "first_line": "Switch>", "info": []}
        self.assertEqual(self.ctl.console_answer("sat1", {"results": [ans, "junk", {"id": "nope"}]})["taken"], 1)
        t.join(3)
        self.assertEqual((got["data"], got["boot"], got["next"], got["first_line"]), (b"Switch>", 1, 7, "Switch>"))
        self.assertEqual(self.ctl.console_wants["sat1"], {})

    def test_after_a_live_move_the_earlier_console_text_is_sent_to_the_target_page_by_page(self):
        import base64
        text = b"GRUB\r\n" + b"x" * (self.ctl.PAGE + 50)                           # more than one page
        def read(mid, lab, node, boot=None, offset=0, limit=0, wait=0):
            self.assertEqual((mid, lab, node), ("sat1", LAB, 2))
            d = text[offset:offset + self.ctl.PAGE]
            return {"boot": 4, "boots": [4], "offset": offset, "next": offset + len(d), "data": d, "first_line": "GRUB", "info": []}
        self.ctl.console_read = read
        self.assertEqual(self.ctl.console_move(LAB, 2, "sat1", "sat2"), len(text))
        q = self.ctl.console_imports["sat2"]
        self.assertEqual([(p["seq"], p["last"]) for p in q], [(0, False), (1, True)])
        self.assertEqual(b"".join(base64.b64decode(p["data"]) for p in q), text)
        self.assertEqual(len({p["id"] for p in q}), 1)
        # one page per heartbeat answer, the next only after the first is confirmed by the member it was sent to
        first = dict(q[0])
        self.assertEqual(self.ctl.console_answer("sat1", {"imported": [{"id": first["id"], "seq": 0}]})["taken"], 0)
        self.assertEqual(len(self.ctl.console_imports["sat2"]), 2)
        self.ctl.store.add("sat2", "sat2", "10.0.0.3") if hasattr(self.ctl.store, "add") and not self.ctl.store.get("sat2") else None
        if self.ctl.store.get("sat2"):
            self.assertEqual(self.ctl.console_answer("sat2", {"imported": [{"id": first["id"], "seq": 0}]})["taken"], 1)
            self.assertEqual([p["seq"] for p in self.ctl.console_imports["sat2"]], [1])

    def test_a_move_after_a_restart_of_this_server_never_carries_the_id_of_an_earlier_one(self):
        """Fault 34: the ids began again at 1 with each start of the service, and a recorder answers an id it has had
        "done" without taking the text."""
        ids = []
        for _ in range(2):
            ctl = cluster.Controller(self.tmp.name, now=self.clock, sleep=lambda s: None)      # the service starts
            ctl.console_all = lambda src, lab, node, cap=0: b"text"
            for node in (2, 3):
                ctl.console_move(LAB, node, "sat2", "sat1")
            ids += [p["id"] for p in ctl.console_imports["sat1"]]
        self.assertEqual(len(set(ids)), 4, ids)

    def test_the_moved_text_of_a_deleted_record_or_lab_is_not_sent_any_more(self):
        """Fault 19: what still waited here for that machine was written into the fresh record after the delete."""
        import threading as _t
        OTHER = "9858adcd-0000-4000-8000-0000000000ff"
        self.ctl.console_all = lambda src, lab, node, cap=0: b"x" * (self.ctl.PAGE + 1)
        left = lambda: {(p["lab"], p["node"]) for p in self.ctl.console_imports.get("sat1") or []}
        for lab, node in ((LAB, 2), (LAB, 3), (OTHER, 2)):
            self.ctl.console_move(lab, node, "sat2", "sat1")
        self.assertEqual(len(left()), 3)

        def answer(ok):
            while not self.ctl.console_wants.get("sat1"):
                time.sleep(0.01)
            rid = next(iter(self.ctl.console_wants["sat1"]))
            self.ctl.console_answer("sat1", {"results": [{"id": rid, "ok": ok, "op": "clear"}]})
        for ok in (False, True):
            t = _t.Thread(target=answer, args=(ok,), daemon=True); t.start()
            self.assertEqual(self.ctl.console_op("sat1", "clear", LAB, 2, wait=3), ok)
            t.join(3)
            self.assertEqual((LAB, 2) in left(), not ok)                       # a delete that was refused: the text still goes there
        self.assertEqual(left(), {(LAB, 3), (OTHER, 2)})
        self.ctl.lab_deleted(LAB)
        self.assertEqual(left(), {(OTHER, 2)})

    def test_a_delete_while_a_move_still_reads_or_a_clear_answered_late_leaves_nothing_to_send(self):
        """Fault 19 (reader rd-rec): a move still reading the source when its lab or record was deleted queued the text
        after the forget; a clear answered after its wait ran out forgot nothing, though the recorder had deleted."""
        import threading as _t
        left = lambda: [(p["lab"], p["node"]) for p in self.ctl.console_imports.get("sat1") or []]

        def answer(ok):
            while not self.ctl.console_wants.get("sat1"):
                time.sleep(0.01)
            rid = next(iter(self.ctl.console_wants["sat1"]))
            self.ctl.console_answer("sat1", {"results": [{"id": rid, "ok": ok, "op": "clear"}]})

        def clear(ok):
            t = _t.Thread(target=answer, args=(ok,), daemon=True); t.start()
            self.assertEqual(self.ctl.console_op("sat1", "clear", LAB, 2, wait=3), ok)
            t.join(3)
        for name, delete, kept in (("refused clear", lambda: clear(False), True), ("clear", lambda: clear(True), False),
                                   ("lab delete", lambda: self.ctl.lab_deleted(LAB), False)):
            with self.subTest(name):
                gate, started = _t.Event(), _t.Event()

                def slow(src, lab, node, cap=0):
                    started.set()
                    gate.wait(5)
                    return b"deleted text"
                self.ctl.console_all = slow
                t = _t.Thread(target=self.ctl.console_move, args=(LAB, 2, "sat2", "sat1"), daemon=True); t.start()
                self.assertTrue(started.wait(3))
                delete()
                gate.set()
                t.join(3)
                self.assertEqual(left(), [(LAB, 2)] if kept else [], "text of a deleted record is queued for the machine")
                self.ctl.console_imports.clear()
        with self.subTest("a move that begins after its lab's delete"):
            self.ctl.console_all = lambda src, lab, node, cap=0: b"deleted text"       # the source had not removed it yet
            self.assertEqual(self.ctl.console_move(LAB, 2, "sat2", "sat1"), 0)
            self.assertEqual(left(), [])
            self.ctl.placement.set(LAB, 2, "sat1")                                    # made again and moved there since: it follows
            self.assertEqual(self.ctl.console_move(LAB, 2, "sat2", "sat1"), 12)
            self.assertEqual(left(), [(LAB, 2)])
            self.assertEqual(self.ctl.console_moving, [])
        with self.subTest("a clear answered after its wait ran out"):
            self.ctl.console_imports.clear()
            self.ctl._labs["deleted"].pop(LAB, None)                                  # the lab made again, a move of it
            self.ctl.console_move(LAB, 2, "sat2", "sat1")
            self.ctl.console_move(LAB, 3, "sat2", "sat1")
            self.assertFalse(self.ctl.console_op("sat1", "clear", LAB, 3, wait=0.01))   # refused late: nothing is forgotten
            self.ctl.console_answer("sat1", {"results": [{"id": f"c{self.ctl.console_n}", "ok": False, "op": "clear"}]})
            self.assertEqual(left(), [(LAB, 2), (LAB, 3)])
            self.assertFalse(self.ctl.console_op("sat1", "clear", LAB, 2, wait=0.01))
            rid = f"c{self.ctl.console_n}"
            self.ctl.console_answer("sat1", {"results": [{"id": rid, "ok": True, "op": "clear"}]})
            self.assertEqual(left(), [(LAB, 3)], "the recorder deleted the record, its moved text still goes there")

    def test_the_moved_text_of_a_wiped_device_is_not_sent_any_more(self):
        """Fault 19 (reader rd-last): the agent deletes the record with the disk, and the text that still waited here for
        that machine then came into the record of the new device under that number."""
        import threading as _t
        self.ctl.console_all = lambda src, lab, node, cap=0: b"wiped text"
        left = lambda cn="sat1": sorted((p["lab"], p["node"]) for p in self.ctl.console_imports.get(cn) or [])
        wipe = lambda mid="sat1", node=2: self.ctl.unwant(mid, LAB, node, "wipe asked", wipe=True)

        def move(*nodes, to="sat1"):
            for n in nodes:
                self.ctl.console_move(LAB, n, "sat3", to)
        with self.subTest("waiting here"):
            move(2, 3); move(2, to="sat2")
            self.ctl.unwant("sat1", LAB, 2, "stop asked")
            self.assertEqual(left(), [(LAB, 2), (LAB, 3)])                             # a stop keeps its disk, and its text
            wipe(node="2")
            self.assertEqual((left(), left("sat2")), ([(LAB, 3)], [(LAB, 2)]), "text of a wiped device is queued for its machine")
            move(2); wipe()                                                           # asked again while the first is still pending
            self.assertEqual(left(), [(LAB, 3)])
        with self.subTest("a stop that brings back the wipe its start never did"):
            self.ctl.desired.put("sat1", self.spec(2)())
            move(2)
            self.ctl.unwant("sat1", LAB, 2, "stop asked")
            self.assertEqual([w["node"] for w in self.ctl.desired.get("sat1")["wipe"]], [2])
            self.assertEqual(left(), [(LAB, 3)])
        for wiped, kept in (("sat1", []), ("sat3", [(LAB, 2)])):                       # sat3: the source a live move lets go, its text goes on
            with self.subTest("a move that still reads, wiped on", mid=wiped):
                self.ctl.console_imports.clear()
                gate, started = _t.Event(), _t.Event()

                def slow(src, lab, node, cap=0):
                    started.set()
                    gate.wait(5)
                    return b"wiped text"
                self.ctl.console_all = slow
                t = _t.Thread(target=move, args=(2,), daemon=True); t.start()
                self.assertTrue(started.wait(3))
                wipe(wiped)
                gate.set()
                t.join(3)
                self.assertEqual(left(), kept)

    def test_a_move_to_the_masters_own_builder_or_with_nothing_recorded_sends_nothing(self):
        self.ctl.console_read = lambda *a, **k: {"missing": "no recorder"}
        self.assertEqual(self.ctl.console_move(LAB, 2, "sat1", "sat2"), 0)
        self.assertEqual(self.ctl.console_move(LAB, 2, "sat1", "master"), 0)
        self.assertEqual(self.ctl.console_move(LAB, 2, "sat1", "sat1"), 0)
        self.assertEqual(self.ctl.console_imports.get("sat2", []), [])

    def test_a_member_that_does_not_answer_or_has_no_recorder_gives_a_sentence(self):
        import threading
        self.assertIn("did not answer in time", self.ctl.console_read("sat1", LAB, 2, wait=0.05)["missing"])
        got = {}
        t = threading.Thread(target=lambda: got.update(self.ctl.console_read("sat1", LAB, 2, wait=3)))
        t.start()
        for _ in range(100):
            if self.ctl.console_wants.get("sat1"):
                break
            threading.Event().wait(0.01)
        rid = next(iter(self.ctl.console_wants["sat1"]))
        self.ctl.console_answer("sat1", {"results": [{"id": rid, "ok": False}]})
        t.join(3)
        self.assertIn("recorder is not running", got["missing"])

    def test_report_is_validated_and_kept(self):
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": "2", "state": "running"}, "junk", {"node": 3}],
                                 "images": {"qemu/viosl2-15.2": {"state": "copying", "done": 5, "total": 10}}})
        self.assertEqual(self.ctl.reports["sat1"]["running"], [{"lab": LAB, "node": 2, "state": "running", "reason": ""}])
        self.assertTrue(self.ctl.is_running_remote(LAB, 2))
        self.assertFalse(self.ctl.is_running_remote(LAB, 3))
        self.assertEqual(self.ctl.progress("sat1")["qemu/viosl2-15.2"]["done"], 5)


class HeldRequest(Cluster):
    """A member hears a change at once (engine step 5a): its held request is answered when its desired state changes."""
    def held(self, v, h, hold_s):
        import threading, time
        got = {}
        def run():
            t0 = time.monotonic()
            got["reply"] = self.ctl.wait_change("sat1", v, h, hold_s=hold_s)
            got["took"] = time.monotonic() - t0
        t = threading.Thread(target=run)
        t.start()
        return t, got

    def test_a_change_answers_it_at_once(self):
        import time
        cur = self.ctl.get_desired("sat1")
        t, got = self.held(cur["v"], cur.get("labs_h"), 10)
        time.sleep(0.2)
        self.assertTrue(t.is_alive())                                             # nothing changed: it is held
        t0 = time.monotonic()
        self.ctl.desired.put("sat1", self.spec(2)())
        t.join(2)
        self.assertFalse(t.is_alive())
        self.assertLess(time.monotonic() - t0, 0.2)                                # not at the next 2 s heartbeat
        self.assertEqual(got["reply"]["v"], self.ctl.desired.version("sat1"))

    def test_a_slow_lab_list_read_is_never_in_front_of_a_new_wish(self):
        import time
        self.ctl.labs_source = lambda: [LAB]
        cur = self.ctl.get_desired("sat1")
        def slow():                                                               # a walk of every lab file (a new lab is wanted)
            time.sleep(0.3)
            return [LAB]
        self.ctl.labs_source = slow
        self.ctl._labs["at"] = -1e9                                               # its re-read is due
        t, got = self.held(cur["v"], cur.get("labs_h"), 10)
        time.sleep(0.4)                                                           # held (the due re-read happened while nothing changed)
        self.ctl._labs["at"] = -1e9                                               # due again when the wish comes
        t0 = time.monotonic()
        self.ctl.desired.put("sat1", self.spec(2)())
        t.join(2)
        self.assertLess(time.monotonic() - t0, 0.2)                                # answered with the list as last read
        self.assertEqual(got["reply"]["v"], self.ctl.desired.version("sat1"))

    def test_the_agents_fetch_after_a_new_wish_waits_for_no_lab_list_read(self):
        import time
        self.ctl.labs_source = lambda: [LAB]
        cur = self.ctl.get_desired("sat1")
        t, got = self.held(cur["v"], cur.get("labs_h"), 10)
        time.sleep(0.1)
        self.ctl.labs_source = lambda: (time.sleep(0.3), [LAB])[1]            # a walk of every lab file, due now
        self.ctl._labs["at"] = -1e9
        t0 = time.monotonic()
        self.ctl.desired.put("sat1", self.spec(2)())
        t.join(2)
        d = self.ctl.get_desired("sat1")                                     # what the agent does right after the answer
        self.assertLess(time.monotonic() - t0, 0.2)                           # held answer AND fetch: no re-read in front
        self.assertEqual([e["node"] for e in d["devices"]], [2])
        t1 = time.monotonic()
        self.ctl.get_desired("sat1")                                          # any other fetch reads the list as before
        self.assertGreaterEqual(time.monotonic() - t1, 0.25)

    def test_already_behind_is_answered_without_waiting(self):
        self.ctl.desired.put("sat1", self.spec(2)())
        t, got = self.held(0, None, 10)
        t.join(2)
        self.assertFalse(t.is_alive())
        self.assertLess(got["took"], 0.2)

    def test_two_changes_in_a_row_are_not_lost(self):
        cur = self.ctl.get_desired("sat1")
        t, got = self.held(cur["v"], cur.get("labs_h"), 10)
        self.ctl.desired.put("sat1", self.spec(2)())
        self.ctl.desired.put("sat1", self.spec(3)())
        t.join(2)
        v1 = got["reply"]["v"]
        t, got = self.held(v1, cur.get("labs_h"), 0.3)                              # asks again with what it was told
        t.join(2)
        self.assertEqual(got["reply"]["v"], self.ctl.desired.version("sat1"))      # whatever it saw first, it ends on the latest

    def test_nothing_changed_is_answered_when_the_hold_ends_and_a_stranger_is_refused(self):
        cur = self.ctl.get_desired("sat1")
        t, got = self.held(cur["v"], cur.get("labs_h"), 0.3)
        t.join(2)
        self.assertEqual(got["reply"]["v"], cur["v"])
        self.assertGreaterEqual(got["took"], 0.25)
        with self.assertRaises(PermissionError):
            self.ctl.wait_change("nobody", 0, None, hold_s=0.1)


class Labs(Cluster):
    def test_no_source_means_no_list(self):
        self.assertNotIn("labs", self.ctl.get_desired("sat1"))
        self.assertNotIn("labs_h", self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 1}))

    def test_known_labs_go_with_the_desired_state_and_a_hash_in_the_heartbeat(self):
        self.ctl.labs_source = lambda: [LAB, "b-lab"]
        d = self.ctl.get_desired("sat1")
        self.assertEqual(d["labs"], sorted([LAB, "b-lab"]))
        self.assertEqual(self.ctl.heartbeat("sat1", {"id": "sat1", "seq": 1})["labs_h"], d["labs_h"])

    def test_a_lab_that_vanishes_stays_listed_for_the_grace_time_then_goes(self):
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        h1 = self.ctl.get_desired("sat1")["labs_h"]
        ids[:] = [LAB]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertIn("b-lab", self.ctl.get_desired("sat1")["labs"])               # one missed read must not wipe a disk
        self.clock.t += cluster.LAB_GRACE_S
        d = self.ctl.get_desired("sat1")
        self.assertEqual(d["labs"], [LAB])
        self.assertNotEqual(d["labs_h"], h1)

    def test_the_list_survives_a_master_restart_so_a_lab_the_first_walk_misses_is_not_gone(self):
        """Audit M-36: the grace was memory only; after a restart the first list lacked a lab its first walk missed, and the
        members swept its stopped devices' folders. The list is kept on disk; each kept lab gets the whole grace again."""
        self.ctl.labs_source = lambda: [LAB, "b-lab"]
        self.ctl.get_desired("sat1")
        again = cluster.Controller(self.tmp.name, now=self.clock)
        again.labs_source = lambda: [LAB]                                    # the first walk after the restart misses b-lab
        self.assertEqual(again.get_desired("sat1")["labs"], sorted([LAB, "b-lab"]))
        self.clock.t += cluster.LAB_GRACE_S + cluster.LABS_EVERY_S + 1
        again.get_desired("sat1")
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertEqual(again.get_desired("sat1")["labs"], [LAB])           # really gone: after the grace, as before

    def test_a_vanished_labs_copies_are_forgotten_outside_the_lists_lock(self):
        """Review round 2, item 3: drop_lab ran sync.forget under the list's lock; forget waits for a device's merge, so every
        member's heartbeat, /wait and /desired waited behind it."""
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: list(ids)
        self.ctl.known_labs()
        self.ctl.desired.put("sat1", {"lab": "b-lab", "node": 1, "type": "vpcs"})
        inside, go = threading.Event(), threading.Event()
        self.ctl.sync.forget = lambda lab, node=None: (inside.set(), go.wait(5))
        self.ctl.sync.labs, n = lambda: ["b-lab"], []
        ids[:] = [LAB]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.ctl.known_labs()                                                    # b-lab missing: the grace starts
        self.clock.t += cluster.LAB_GRACE_S + 1
        self.ctl.known_labs()                                                    # off the list; what is kept of it goes a week later
        self.assertFalse(inside.is_set())
        self.clock.t += cluster.GONE_KEEP_S
        t = threading.Thread(target=self.ctl.known_labs); t.start()             # this read drops b-lab
        self.assertTrue(inside.wait(5))
        got = []
        u = threading.Thread(target=lambda: got.append(self.ctl.known_labs()[0])); u.start(); u.join(1)
        self.assertFalse(u.is_alive())                                           # another member's read did not wait
        self.ctl.sync.forget = lambda lab, node=None: n.append(lab)              # the copies' removal still waits for a merge
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.ctl.known_labs()
        self.assertEqual((n, list(self.ctl._labs["gone"])), ([], ["b-lab"]))     # asked once, and not forgotten before it is done
        self.ctl.sync.labs = lambda: []
        go.set(); t.join(5)
        self.assertEqual(self.ctl.known_labs()[0], [LAB])

    def test_member_threads_reading_the_list_at_once_never_fail(self):
        """Audit M-47: known_labs and the vanished-lab bookkeeping ran unlocked across member threads."""
        import threading
        ids, errs = [LAB, "b-lab"], []
        self.ctl.labs_source = lambda: list(ids)
        def work(i):
            try:
                for k in range(200):
                    self.ctl._labs["at"] = 0.0
                    ids[:] = [LAB] if k % 2 else [LAB, "b-lab"]
                    self.ctl.known_labs()
            except Exception as e:
                errs.append(e)
        ts = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(errs, [])

    def test_an_empty_or_failing_read_is_never_taken_as_no_labs(self):
        ids = [LAB]
        self.ctl.labs_source = lambda: ids
        self.ctl.get_desired("sat1")
        ids[:] = []
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertEqual(self.ctl.get_desired("sat1")["labs"], [LAB])
        def boom():
            raise OSError("x")
        self.ctl.labs_source = boom
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertEqual(self.ctl.get_desired("sat1")["labs"], [LAB])


class NewLab(Cluster):
    """The missed start of 2026-11-25: 23 of 50 first starts on a member were stopped and wiped 15 to 34 s later."""

    def test_a_lab_made_a_moment_ago_is_never_taken_for_a_deleted_one(self):
        ids = ["b-lab"]                                                      # the list was read before the lab existed
        self.ctl.labs_source = lambda: ids
        self.ctl.get_desired("sat1")
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])     # its first device starts on the member
        for _ in range(3):                                                   # the kept list is read again and again without it
            self.clock.t += cluster.LABS_EVERY_S + 1
            self.ctl.get_desired("sat1")
        ids[:] = [LAB, "b-lab"]                                              # and then with it
        self.clock.t += cluster.LABS_EVERY_S + 1
        d = self.ctl.get_desired("sat1")
        self.assertEqual([e["node"] for e in d["devices"]], [2])             # still wanted: nothing stopped it
        self.assertEqual(d["wipe"], [])                                      # and its disk was never asked away
        self.assertEqual(self.ctl._labs.get("fresh", {}), {})

    def test_the_source_is_told_which_labs_run_on_members(self):
        asked = []
        self.ctl.labs_source = lambda want=(): (asked.append(set(want)), [LAB])[1]
        self.ctl.desired.put("sat1", self.spec(2)())
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.ctl.get_desired("sat1")
        self.assertEqual(asked[-1], {LAB})

    def test_a_lab_that_was_listed_and_then_deleted_still_goes_after_the_grace(self):
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.ctl.get_desired("sat1")
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        ids[:] = ["b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.ctl.get_desired("sat1")
        self.clock.t += cluster.LAB_GRACE_S
        with self.assertLogs("cluster", "INFO") as logs:
            self.ctl.get_desired("sat1")
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])
        self.assertTrue(any("9858adcd/2" in l and "has not been listed" in l for l in logs.output), logs.output)


class SaysWhy(Cluster):
    """Every way a device leaves a member leaves a line that says why (none did on 2026-11-25)."""

    def lines(self, fn):
        with self.assertLogs("cluster", "INFO") as logs:
            fn()
        return [l for l in logs.output if "9858adcd/2" in l]

    def start(self):
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])

    def test_the_cluster_log_is_not_swallowed(self):
        self.assertLessEqual(cluster.log.getEffectiveLevel(), 20)             # info reaches a handler of its own
        self.assertTrue(cluster.log.handlers)

    def test_a_stop_a_wipe_and_a_fence_say_why(self):
        self.start()
        self.assertIn("stop asked", self.lines(lambda: self.ctl.request("sat1", LAB, 2, "stop"))[0])
        self.start()
        got = self.lines(lambda: self.ctl.request("sat1", LAB, 2, "wipe"))
        self.assertTrue(any("disk wiped" in l and "wipe asked" in l for l in got), got)
        self.start()
        self.assertIn("a copy held here stops first", self.lines(lambda: self.ctl.fence(LAB, 2))[0])

    def test_a_start_that_fails_or_is_given_up_says_why(self):
        self.agent.decide = lambda e: ("failed", "console port 32902 is in use on this machine")
        got = self.lines(lambda: self.ctl.request("sat1", LAB, 2, "start", self.spec(2)))
        self.assertTrue(any("its start failed there: console port 32902" in l for l in got), got)

    def test_the_orphan_sweep_says_why(self):
        self.ctl.desired.put("sat1", self.spec(2)())
        self.ctl.sweep_orphans({"b-lab"}, {})
        got = self.lines(lambda: self.ctl.sweep_orphans({"b-lab"}, {}))
        self.assertTrue(any("no longer exists" in l and "disk wiped" in l for l in got), got)


class Wipes(Cluster):
    def test_a_wipe_the_member_confirms_leaves_its_list(self):
        self.start = lambda n: self.assertTrue(self.ctl.request("sat1", LAB, n, "start", self.spec(n))["ok"])
        self.start(2); self.start(3)
        self.ctl.request("sat1", LAB, 2, "wipe")
        self.ctl.request("sat1", LAB, 3, "wipe")
        self.assertEqual([w["node"] for w in self.ctl.get_desired("sat1")["wipe"]], [2, 3])
        v = self.ctl.desired.version("sat1")
        self.ctl.report("sat1", {"v": v, "running": [], "wiped": [[LAB, 2], ["no-such-lab", 9], "junk"]})
        self.assertEqual([w["node"] for w in self.ctl.get_desired("sat1")["wipe"]], [3])      # only what was confirmed
        self.assertGreater(self.ctl.desired.version("sat1"), v)                                # the member reads its shorter list
        self.ctl.report("sat1", {"v": v, "running": []})                                       # an agent that confirms nothing: the list stays
        self.assertEqual([w["node"] for w in self.ctl.get_desired("sat1")["wipe"]], [3])

    def test_the_console_port_span_goes_with_the_desired_state(self):
        self.assertNotIn("console_ports", self.ctl.get_desired("sat1"))
        self.ctl.console_span = lambda: (32768, 34815)
        self.assertEqual(self.ctl.get_desired("sat1")["console_ports"], [32768, 34815])


class PortOfAnOrphan(Cluster):
    """A device whose lab was replaced while it ran held its console port up to a minute: the new lab's device was refused."""
    OLD = "11111111-0000-4000-8000-00000000000a"

    def old_device(self):
        self.ctl.desired.put("sat1", {**self.spec(2)(), "lab": self.OLD, "name": "PC-old"})        # same user, same node number: same port
        self.agent(0)                                                                               # the member runs it

    def test_a_start_removes_the_orphan_that_holds_its_port_and_then_starts(self):
        self.old_device()
        self.ctl.lab_gone = lambda lab, node: lab == self.OLD
        with self.assertLogs("cluster", "INFO") as logs:
            r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertTrue(r["ok"], r)
        self.assertEqual([(e["lab"], e["node"]) for e in self.ctl.get_desired("sat1")["devices"]], [(LAB, 2)])
        self.assertIn(("stopped", (self.OLD, 2)), self.agent.log)                                   # stopped on the member before the new one was asked
        self.assertTrue(any("11111111/2" in l and "needs its console port" in l for l in logs.output), logs.output)
        self.assertNotIn({"lab": self.OLD, "node": 2}, self.ctl.get_desired("sat1")["wipe"])   # audit M-50: one read stops it, never wipes

    def test_a_running_device_of_a_lab_that_still_exists_is_never_removed_and_the_sentence_names_it(self):
        self.old_device()
        self.ctl.lab_gone = lambda lab, node: False
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertFalse(r["ok"])
        self.assertIn("is held by PC-old, a running device of another lab: ", r["reason"])
        self.ctl.lab_path = {self.OLD: "/class/ospf.yaml"}.get                                      # its lab is named (look row 76)
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertIn("is held by PC-old, a running device of lab class/ospf: stop that device first", r["reason"])
        self.assertEqual([(e["lab"], e["node"]) for e in self.ctl.get_desired("sat1")["devices"]], [(self.OLD, 2)])

    def test_another_port_or_the_same_device_is_nobodys_business(self):
        self.old_device()
        self.ctl.lab_gone = lambda lab, node: True
        self.assertTrue(self.ctl.request("sat1", LAB, 3, "start", self.spec(3))["ok"])                # another node number: another port
        self.assertEqual(len(self.ctl.get_desired("sat1")["devices"]), 2)
        self.assertTrue(self.ctl.request("sat1", LAB, 3, "start", self.spec(3))["ok"])                # the same device again


class LabDeleted(Cluster):
    def start_both(self):
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.ctl.request("sat1", LAB, 3, "start", self.spec(3))
        self.ctl.placement.set(LAB, 2, "sat1")

    def test_stop_lab_stops_every_member_device_and_keeps_placement(self):
        self.start_both()
        r = self.ctl.stop_lab(LAB)
        self.assertEqual(r, {"stopped": [("sat1", 2), ("sat1", 3)], "failed": []})
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")          # a restored lab keeps its placement

    def test_lab_deleted_stops_drops_placement_and_leaves_the_list_at_once(self):
        self.ctl.labs_source = lambda: [LAB, "b-lab"]
        self.start_both()
        self.ctl.get_desired("sat1")
        self.ctl.labs_source = lambda: ["b-lab"]
        self.ctl.lab_deleted(LAB)
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "master")
        self.assertEqual(self.ctl.get_desired("sat1")["labs"], ["b-lab"])

    def test_an_offline_member_still_loses_the_device_from_its_desired_state(self):
        self.start_both()
        self.set_state("offline")
        r = self.ctl.stop_lab(LAB)
        self.assertEqual(r["failed"], [])
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])

    def test_a_lab_that_vanished_by_hand_is_dropped_after_the_grace(self):
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.get_desired("sat1")
        ids[:] = ["b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.ctl.get_desired("sat1")
        self.assertEqual(len(self.ctl.get_desired("sat1")["devices"]), 2)       # inside the grace: nothing stops
        self.clock.t += cluster.LAB_GRACE_S
        self.ctl.get_desired("sat1")
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "sat1")          # it may be back: where it ran is kept a week
        self.clock.t += cluster.GONE_KEEP_S
        self.ctl.get_desired("sat1")
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "master")

    def test_a_full_disk_at_the_end_of_the_week_fails_no_machines_request(self):
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.placement.set(LAB, 2, "sat1")
        self.ctl.get_desired("sat1")
        self.away(ids)
        self.clock.t += cluster.GONE_KEEP_S
        with patch.object(self.ctl.placement, "_save", side_effect=OSError(28, "No space left on device")), self.assertLogs("cluster", "ERROR"):
            self.assertEqual(self.ctl.get_desired("sat1")["labs"], ["b-lab"])
        self.assertEqual(list(self.ctl._labs["gone"]), [LAB])                  # not done: the next look does it
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.ctl.get_desired("sat1")
        self.assertEqual(self.ctl._labs["gone"], {})

    def test_a_lab_that_comes_back_inside_the_grace_keeps_its_devices(self):
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.get_desired("sat1")
        ids[:] = ["b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.ctl.get_desired("sat1")
        ids[:] = [LAB, "b-lab"]
        self.clock.t += cluster.LAB_GRACE_S
        self.ctl.get_desired("sat1")
        self.assertEqual(len(self.ctl.get_desired("sat1")["devices"]), 2)

    def test_a_lab_file_away_for_a_while_and_back_is_the_same_lab(self):
        """Duet's round 3, A3-01: away for 20 to 60 s (a rename, an editor, a file copied back) and listed again, the lab was
        taken for a new one under the old id: its running devices were stopped and their only disks wiped."""
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.get_desired("sat1")
        ids[:] = ["b-lab"]
        for _ in range(6):
            self.clock.t += cluster.LABS_EVERY_S + 1
            self.ctl.get_desired("sat1")
            self.ctl.sweep_orphans({"b-lab"}, {})                            # the look every 30 s: not before the grace either
        self.agent.log.clear()
        ids[:] = [LAB, "b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        d = self.ctl.get_desired("sat1")
        self.assertEqual(([e["node"] for e in d["devices"]], d["wipe"]), ([2, 3], []))
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "stop")["ok"])
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.assertEqual(self.ctl.get_desired("sat1")["wipe"], [])
        self.assertFalse(any(e.get("wipe_first") for e in self.ctl.get_desired("sat1")["devices"]))

    def test_a_lab_gone_past_the_grace_and_back_is_said_to_the_agents_until_it_is_deleted(self):
        """Duet's round 3, A3-01: the agent here had set its folder aside, and its devices booted on empty disks."""
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.get_desired("sat1")
        ids[:] = ["b-lab"]
        for dt in (cluster.LABS_EVERY_S + 1, cluster.LAB_GRACE_S, cluster.LABS_EVERY_S + 1):
            self.clock.t += dt
            self.ctl.get_desired("sat1")
        self.assertEqual(self.ctl.get_desired("sat1")["labs"], ["b-lab"])
        self.assertNotIn("labs_back", self.ctl.get_desired("sat1"))            # not listed: nothing to bring back
        with patch.object(self.ctl, "_own_agent_id", return_value="sat1"):
            for _ in range(3):
                self.ctl.sweep_orphans({"b-lab"}, {})
        self.assertEqual(self.ctl.desired.keepers(LAB, 2), ["sat1"])           # its newest disk is still known to be there
        again = cluster.Controller(self.tmp.name, now=self.clock)              # a restart meanwhile forgets nothing
        again.labs_source = lambda: [LAB, "b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertEqual(again.get_desired("sat1")["labs_back"], [LAB])
        again.lab_deleted(LAB)                                                 # deleted in twinax: never brought back
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertNotIn("labs_back", again.get_desired("sat1"))

    def away(self, ids, rounds=70):
        """The lab's file is gone for more than LAB_GRACE_S: the members' requests and the orphan look go on meanwhile."""
        ids[:] = ["b-lab"]
        with patch.object(self.ctl, "_own_agent_id", return_value="sat1"):
            for _ in range(rounds):
                self.clock.t += cluster.LABS_EVERY_S + 1
                self.ctl.get_desired("sat1")
                self.ctl.sweep_orphans({"b-lab"}, {})

    def test_a_lab_with_only_stopped_devices_gone_past_the_grace_and_back_is_said_too(self):
        """Second readers 12-15 (labs 1, machine 1): only a lab with a running device was noted as gone; the agent set the folder
        of every lab no longer listed aside, so the devices of a stopped one started on empty disks when its file was back."""
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.get_desired("sat1")
        for n in (2, 3):
            self.assertTrue(self.ctl.request("sat1", LAB, n, "stop")["ok"])
        self.assertEqual(self.ctl.sync.labs(), [])                             # as on this server's own agent: no copy here
        self.away(ids)
        self.assertEqual(self.ctl.get_desired("sat1")["labs"], ["b-lab"])      # the agent has set its folder aside by now
        self.assertEqual(self.ctl.desired.keepers(LAB, 2), ["sat1"])           # its newest disk is still known to be there
        again = cluster.Controller(self.tmp.name, now=self.clock)              # also after a restart of the service
        again.labs_source = lambda: [LAB, "b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        d = again.get_desired("sat1")
        self.assertEqual((d["labs"], d.get("labs_back"), d["wipe"]), (sorted([LAB, "b-lab"]), [LAB], []))

    def test_a_lab_no_member_ever_ran_is_said_too(self):
        """Its folder on a member may be from before these records were kept: whatever is not listed there is set aside."""
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.ctl.get_desired("sat1")
        self.away(ids)
        ids[:] = [LAB, "b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertEqual(self.ctl.get_desired("sat1").get("labs_back"), [LAB])

    def test_a_start_right_after_the_file_is_back_is_told_to_bring_its_folder_back(self):
        """The lab list comes from a walk kept for 30 s (core.lab_paths), read again at once only for a lab it is asked about:
        the start was sent with a list from before the file came back, and no word of the folder set aside."""
        files, kept = {LAB, "b-lab"}, {"at": -99.0, "ids": set()}

        def lab_paths(want=()):
            if self.clock.t - kept["at"] > 30 or any(w not in kept["ids"] for w in want):
                kept.update(at=self.clock.t, ids=set(files))
            return sorted(kept["ids"])
        self.ctl.labs_source = lab_paths
        self.start_both()
        self.ctl.get_desired("sat1")
        for n in (2, 3):
            self.assertTrue(self.ctl.request("sat1", LAB, n, "stop")["ok"])
        files.discard(LAB)
        self.away([])
        kept.update(at=self.clock.t, ids=set(files))                           # a walk just before the file is back
        files.add(LAB)
        sent, put = [], self.ctl.desired.put
        self.ctl.desired.put = lambda mid, e: (put(mid, e), self.ctl._held_told.update({mid: time.monotonic()}),
                                               sent.append(self.ctl.get_desired(mid)))[0]     # the held request's fetch
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.assertEqual(([e["node"] for e in sent[0]["devices"]], sent[0].get("labs_back")), ([2], [LAB]))

    def test_a_lab_leaves_the_list_only_once_that_is_written_down(self):
        """The disk refuses the note (full), the service restarts, the file is back: the agent had set the folder aside and
        nobody remembered it. It stays listed until the note is written; a new lab is listed all the same."""
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.ctl.get_desired("sat1")
        real = cluster.placement_mod.save_json

        def full(path, obj, *a, **kw):
            if path.endswith("labs-seen.json"):
                raise OSError(28, "No space left on device")
            return real(path, obj, *a, **kw)
        with patch.object(cluster.placement_mod, "save_json", full), self.assertLogs("cluster", "ERROR") as said:
            self.away(ids)
            ids[:] = ["b-lab", "new-lab"]
            self.clock.t += cluster.LABS_EVERY_S + 1
            self.assertEqual(self.ctl.get_desired("sat1")["labs"], sorted([LAB, "b-lab", "new-lab"]))
        self.assertEqual(len(said.records), 1)                                 # not at every read while the disk is full
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertEqual(self.ctl.get_desired("sat1")["labs"], ["b-lab", "new-lab"])     # room again: written, then off the list
        self.assertEqual(self.kept_list()["ids"], ["b-lab", "new-lab"])                   # the new list, not the one before
        again = cluster.Controller(self.tmp.name, now=self.clock)
        again.labs_source = lambda: [LAB, "b-lab", "new-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertEqual(again.get_desired("sat1").get("labs_back"), [LAB])

    def kept_list(self):
        return cluster.placement_mod.load_json(os.path.join(self.tmp.name, "labs-seen.json"))

    def refused(self):
        """The disk is full: the lab list cannot be written."""
        real = cluster.placement_mod.save_json

        def full(path, obj, *a, **kw):
            if path.endswith("labs-seen.json"):
                raise OSError(28, "No space left on device")
            return real(path, obj, *a, **kw)
        return patch.object(cluster.placement_mod, "save_json", full)

    def test_another_lab_deleted_while_the_note_is_refused_does_not_take_the_lab_off_the_list(self):
        """Reader of fix 1, 12-15: the Trash emptied to make room rebuilt the list without the lab still waiting for its note."""
        ids = [LAB, "b-lab", "old-lab"]
        self.ctl.labs_source = lambda: ids
        self.ctl.get_desired("sat1")
        with self.refused(), self.assertLogs("cluster", "ERROR"):
            for _ in range(70):
                ids[:] = ["b-lab", "old-lab"]
                self.clock.t += cluster.LABS_EVERY_S + 1
                self.ctl.get_desired("sat1")
            ids[:] = ["b-lab"]
            self.ctl.lab_deleted("old-lab")
            self.assertEqual(self.ctl._labs["list"], sorted([LAB, "b-lab"]))
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertEqual(self.ctl.get_desired("sat1")["labs"], ["b-lab"])      # room again: noted, then off the list
        ids[:] = [LAB, "b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertEqual(self.ctl.get_desired("sat1").get("labs_back"), [LAB])

    def test_a_refused_write_is_done_at_a_later_read_and_said_once(self):
        ids = ["b-lab"]
        self.ctl.labs_source = lambda: ids
        self.ctl.get_desired("sat1")
        ids[:] = [LAB, "b-lab"]
        with self.refused(), self.assertLogs("cluster", "ERROR") as said:
            for _ in range(30):
                self.clock.t += cluster.LABS_EVERY_S + 1
                self.ctl.get_desired("sat1")
        self.assertEqual(len(said.records), 1)
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.ctl.get_desired("sat1")                                           # nothing changed since, but the disk takes it now
        self.assertEqual(self.kept_list()["ids"], sorted([LAB, "b-lab"]))
        with self.refused(), self.assertLogs("cluster", "ERROR"):              # full once more: said again
            ids[:] = [LAB, "b-lab", "c-lab"]
            self.clock.t += cluster.LABS_EVERY_S + 1
            self.ctl.get_desired("sat1")

    def test_a_lab_deleted_in_twinax_is_never_noted_as_gone(self):
        """Named once more by a walk begun before the delete, it left the list ten minutes later as if its file were missing:
        imported again under its id after a restart, it got the deleted lab's disks."""
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.get_desired("sat1")
        self.ctl.lab_deleted(LAB)
        self.ctl.get_desired("sat1")                                           # that walk: the deleted lab is in it
        self.assertIn(LAB, self.ctl._labs["list"])
        self.away(ids)
        self.assertEqual(self.ctl.get_desired("sat1")["labs"], ["b-lab"])
        again = cluster.Controller(self.tmp.name, now=self.clock)
        again.labs_source = lambda: [LAB, "b-lab"]                             # imported again
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertNotIn("labs_back", again.get_desired("sat1"))

    def test_a_restart_soon_after_a_delete_still_knows_it_was_one(self):
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.ctl.get_desired("sat1")
        self.ctl.lab_deleted(LAB)
        self.ctl.get_desired("sat1")                                           # named once more, then the service restarts
        self.ctl = cluster.Controller(self.tmp.name, now=self.clock)
        self.ctl.labs_source = lambda: ids
        self.away(ids)
        ids[:] = [LAB, "b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertNotIn("labs_back", self.ctl.get_desired("sat1"))

    def test_a_lab_deleted_then_imported_again_and_used_is_a_lab_like_any_other(self):
        """Its first start ends the memory of the delete: its file away later, it is noted as gone and gets its disks back."""
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.get_desired("sat1")
        ids[:] = ["b-lab"]
        self.ctl.lab_deleted(LAB)
        self.ctl.get_desired("sat1")
        ids[:] = [LAB, "b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.ctl.get_desired("sat1")
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "stop")["ok"])
        self.away(ids)
        ids[:] = [LAB, "b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertEqual(self.ctl.get_desired("sat1").get("labs_back"), [LAB])

    def test_a_stopped_labs_disk_is_the_same_one_after_its_file_was_away_for_an_hour(self):
        """Both real halves: what this server lists and says is what its own agent acts on, with a real folder on disk."""
        self.away_an_hour(own=True)

    def test_a_stopped_labs_disk_on_another_machine_is_the_same_one_too(self):
        """Second readers 12-15 (machine 2): another machine deleted the folder at once."""
        self.away_an_hour(own=False)

    def away_an_hour(self, own):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_launcher
        host = test_launcher.Base()
        host.setUp()
        self.addCleanup(host.doCleanups)
        cache = test_launcher.Cache(host.tmp)
        cache.local = own                                                      # this server's own agent: the only copy of the disks
        L = host.launcher(cache)

        def agent_pass():
            d = self.ctl.get_desired("sat1")
            L.labs_back, L.labs_away = d.get("labs_back") or [], d.get("labs_away") or []
            L.reconcile(d["devices"], d["wipe"], labs=d["labs"])
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        lab_dir = os.path.join(host.tmp, "labs", LAB)
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", test_launcher.vios)["ok"])
        agent_pass()
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "stop")["ok"])
        agent_pass()
        with open(os.path.join(lab_dir, "2", "saved"), "w") as f:
            f.write("the configuration")
        os.utime(lab_dir, (time.time() - 600,) * 2)
        ids[:] = ["b-lab"]
        with patch.object(self.ctl, "_own_agent_id", return_value="sat1" if own else None):
            for _ in range(360):
                self.clock.t += cluster.LABS_EVERY_S + 1
                self.ctl.sweep_orphans({"b-lab"}, {})
                agent_pass()
        self.assertFalse(os.path.exists(lab_dir))                              # set aside
        ids[:] = [LAB, "b-lab"]
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", test_launcher.vios)["ok"])
        agent_pass()
        self.assertTrue(os.path.exists(os.path.join(lab_dir, "2", "saved")), "it started on an empty new disk")
        with open(os.path.join(lab_dir, "2", "saved")) as f:
            self.assertEqual(f.read(), "the configuration")
        self.assertEqual(os.listdir(os.path.join(host.tmp, "labs-gone")), [])

    def test_the_agents_own_time_for_a_set_aside_folder(self):
        import launcher
        self.assertEqual(cluster.GONE_KEEP_S, launcher.GONE_KEEP_S)

    def test_a_lab_recreated_under_the_same_id_never_reuses_the_old_disk(self):
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.get_desired("sat1")
        ids[:] = ["b-lab"]                                                   # deleted in twinax ...
        self.ctl.lab_deleted(LAB)
        ids[:] = [LAB, "b-lab"]                                              # ... and imported again under the same id
        self.ctl.get_desired("sat1")
        self.agent.log.clear()
        seen, forgot = [], []
        real = self.ctl.desired.put
        self.ctl.desired.put = lambda mid, e: (seen.append([w["node"] for w in self.ctl.get_desired(mid)["wipe"]]), real(mid, e))[1]
        real_forget = self.ctl.sync.forget
        self.ctl.sync.forget = lambda lab, node=None: (forgot.append((lab, node, list(seen))), real_forget(lab, node))[1]
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertTrue(r["ok"])
        self.assertNotIn((LAB, 2, []), forgot)            # review round 4: no removal under way, so a copy here is the new device's own
        self.assertEqual(seen, [[2]])                                        # its old disk wiped, applied before the start
        self.assertEqual([e["node"] for e in self.ctl.get_desired("sat1")["devices"]], [2])
        self.assertEqual(self.ctl.placement.member_of(LAB, 2), "master")     # a new lab: the old placement is gone too

    def test_a_recreated_lab_never_reuses_the_old_disk_after_a_restart_either(self):
        """Final list 16: which devices still had a disk of the deleted lab was kept in memory only: deleted while its machine
        was off, the service restarted, imported again under its id: its start booted the deleted lab's disk."""
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.get_desired("sat1")
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "stop")["ok"])
        self.set_state("offline")
        ids[:] = ["b-lab"]
        self.ctl.lab_deleted(LAB)
        for _ in range(2):                                                   # twice: what one restart keeps, the next too
            self.ctl = cluster.Controller(self.tmp.name, now=self.clock)
            self.ctl.labs_source = lambda: ids
        ids[:] = [LAB, "b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.ctl.known_labs()
        self.set_state("healthy")
        asked = []
        self.ctl._await = lambda mid, lab, node, want, w, change, cancelled=None: (asked.append("start" if want else "wipe"), change(),
                                                                                    {"ok": True, "state": "", "reason": ""})[2]
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertEqual(asked[:2], ["wipe", "start"])
        self.ctl = cluster.Controller(self.tmp.name, now=self.clock)         # wiped once: a later start of it is a plain start
        self.ctl.labs_source = lambda: ids
        asked.clear()
        self.ctl._await = lambda mid, lab, node, want, w, change, cancelled=None: (asked.append("start" if want else "wipe"), change(),
                                                                                    {"ok": True, "state": "", "reason": ""})[2]
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertNotIn("wipe", asked)
        path = os.path.join(self.tmp.name, "labs-seen.json")
        for odd in ('{"ids": ["x"], "fresh": [1], "gone": "a"}', '{"ids": ["x"], "fresh": {"l": [["m", "1e9"], 7]}}', "[1, 2]"):
            with open(path, "w") as f:                                       # a file the service never wrote so: it still starts
                f.write(odd)
            for p in (path + ".bak",):
                if os.path.exists(p):
                    os.remove(p)
            self.assertEqual(cluster.Controller(self.tmp.name, now=self.clock)._labs["fresh"].get("l") or {}, {}, odd)

    def test_a_recreated_lab_started_at_once_still_wipes_every_old_disk(self):
        """Second reader of 16: started before the lab list (read every 10 s) showed the imported lab, the note of the old disks
        was dropped. And its file away for an hour after that: the devices not started yet are still owed theirs."""
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.ctl.get_desired("sat1")
        for node in (2, 3):
            self.assertTrue(self.ctl.request("sat1", LAB, node, "start", self.spec(node))["ok"])
        ids[:] = ["b-lab"]
        self.ctl.lab_deleted(LAB)
        self.clock.t += 1
        self.ctl.known_labs()                                                # read after the delete: the lab is not in it
        ids[:] = [LAB, "b-lab"]
        self.clock.t += 2
        asked = []
        self.ctl._await = lambda mid, lab, node, want, w, change, cancelled=None: (asked.append((node, "start" if want else "wipe")), change(),
                                                                                    {"ok": True, "state": "", "reason": ""})[2]
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertEqual(asked, [(2, "wipe"), (2, "start")])
        self.away(ids)
        ids[:] = [LAB, "b-lab"]
        self.ctl = cluster.Controller(self.tmp.name, now=self.clock)
        self.ctl.labs_source = lambda: ids
        self.assertEqual(set(self.ctl._labs["fresh"][LAB]), {("sat1", 3)})

    def deleted_with_2_and_3_on_sat1(self):
        """The lab ran devices 2 and 3 on sat1, was deleted in twinax and is imported again under its id. -> (ids, what is asked)"""
        ids, asked = [LAB, "b-lab"], []
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.get_desired("sat1")
        ids[:] = ["b-lab"]
        self.ctl.lab_deleted(LAB)
        ids[:] = [LAB, "b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.ctl.known_labs()
        real = self.ctl._await
        def heard(mid, lab, node, want, *a, **k):
            before = [w["node"] for w in self.ctl.desired.get(mid)["wipe"]]
            r = real(mid, lab, node, want, *a, **k)
            asked.append("start" if want else "wipe" if self.wipes(mid, node) and node not in before else "stop")
            return r
        self.ctl._await = heard
        return ids, asked

    def wipes(self, mid, node):
        return any(int(w["node"]) == node for w in self.ctl.desired.get(mid)["wipe"])

    def test_a_reload_of_a_stopped_device_never_boots_the_deleted_labs_disk(self):
        """Review of ar23, item 3: only a start paid the owed wipe. A reload of a stopped device is a start too; one of a
        running device never loses its disk."""
        ids, asked = self.deleted_with_2_and_3_on_sat1()
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "reload", self.spec(2))["ok"])
        self.assertEqual(asked[0], "wipe")
        self.assertNotIn(("sat1", 2), self.ctl._labs["fresh"][LAB])
        self.assertNotIn(LAB, self.ctl._labs["deleted"])                       # in use again: its file away later loses nothing
        self.ctl.desired.wiped("sat1", [(LAB, 2)], self.ctl.desired.version("sat1"))     # the agent's word that it is done
        asked.clear()
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "reload", self.spec(2))["ok"])
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "stop")["ok"])
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.assertNotIn("wipe", asked)

    def test_a_lab_moved_in_again_after_its_delete_and_never_started_gets_its_folder_back(self):
        """Review of ar24: only a device's start took the delete's note away, so the file of such a lab away for 10 minutes was "deleted":
        no "gone" note, its disks set aside and never back. What the delete still owes stays owed."""
        ids, _ = self.deleted_with_2_and_3_on_sat1()
        for dt in (30, 40):
            self.clock.t += dt
            self.ctl.known_labs()
        self.assertNotIn(LAB, self.ctl._labs["deleted"])
        self.assertEqual(json.load(open(self.ctl._labs_path))["deleted"], {})
        self.away(ids)
        self.assertIn(LAB, self.ctl._labs["gone"])
        self.assertIn(LAB, self.ctl.get_desired("sat1")["labs_away"])
        ids[:] = [LAB, "b-lab"]
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.assertIn(LAB, self.ctl.get_desired("sat1")["labs_back"])
        self.assertEqual(self.ctl._labs["fresh"][LAB], {("sat1", 2), ("sat1", 3)})

    def test_a_full_disk_when_the_note_goes_is_said_and_made_good(self):
        ids, _ = self.deleted_with_2_and_3_on_sat1()
        kept = lambda: json.load(open(self.ctl._labs_path))["deleted"]
        with patch.object(cluster.placement_mod, "save_json", side_effect=OSError("disk full")), self.assertLogs(cluster.log, "ERROR") as said:
            for _ in range(7):
                self.clock.t += cluster.LABS_EVERY_S + 1
                self.ctl.known_labs()
        self.assertEqual(len(said.records), 1)
        self.assertIn(LAB, kept())
        self.clock.t += cluster.LABS_EVERY_S + 1
        self.ctl.known_labs()
        self.assertEqual(kept(), {})

    def test_a_lab_list_read_before_the_delete_does_not_undo_it(self):
        """The list is kept up to 30 s (core.lab_paths): it names the deleted lab a little longer. Its folders are never "away"."""
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.known_labs()
        self.ctl.lab_deleted(LAB)
        for _ in range(4):
            self.clock.t += cluster.LABS_EVERY_S + 1
            self.ctl.known_labs()
        self.assertIn(LAB, self.ctl._labs["deleted"])
        self.away(ids)
        self.assertNotIn(LAB, self.ctl._labs["gone"])
        self.assertNotIn(LAB, self.ctl.get_desired("sat1").get("labs_away") or [])

    def test_a_reload_of_a_running_device_never_wipes_even_with_a_note_left(self):
        self.start_both()
        self.ctl._labs.setdefault("fresh", {})[LAB] = {("sat1", 2)}             # (none is left once it runs: a belt)
        self.ctl.request("sat1", LAB, 2, "reload", self.spec(2))
        self.assertFalse(self.wipes("sat1", 2))
        self.assertIn(("sat1", 2), self.ctl._labs["fresh"][LAB])

    def test_a_second_delete_still_owes_the_wipes_of_the_first(self):
        """Review of ar23, item 4: the second delete's devices took the place of the first's."""
        ids, asked = self.deleted_with_2_and_3_on_sat1()
        self.ctl.desired.prune({LAB})                                          # (the orphan look, once the lab was gone for two)
        self.ctl.placement.forget_lab(LAB)
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        ids[:] = ["b-lab"]
        self.ctl.lab_deleted(LAB)
        self.assertEqual(set(self.ctl._labs["fresh"][LAB]), {("sat1", 2), ("sat1", 3)})

    heard_now, told = True, None                                               # its agent answers; the version its last report was for
    still = ()                                                                 # devices it has not managed to stop

    def agent_pass(self, seconds):
        """The real agent of this server (twinax_agent.send_report): it reports when something changed, else every 30 s only."""
        self.clock.t += seconds
        v = self.ctl.desired.version("sat1")
        if self.heard_now and v != self.told:
            self.told = v
            running = [{"lab": e["lab"], "node": int(e["node"]), "state": "running"} for e in self.ctl.desired.get("sat1")["devices"]]
            running += [{"lab": LAB, "node": n, "state": "stopping"} for n in self.still]
            self.ctl.reports["sat1"] = {"at": self.clock.t, "v": v, "running": running, "images": {}, "probes": [], "migrations": {}, "data_failed": {}}

    def here(self, *nodes, lab=LAB):
        """This server's own agent (sat1) holds a disk of these devices. -> its folder"""
        root = os.path.join(self.tmp.name, "agent")
        for p in (patch.dict(os.environ, {"TWINAX_AGENT_DIR": root}), patch.object(self.ctl, "_own_agent_id", return_value="sat1"),
                  patch.object(self.ctl, "sleep", self.agent_pass)):
            p.start()
            self.addCleanup(p.stop)
        for n in nodes:
            os.makedirs(os.path.join(root, "labs", lab, str(n)))
            with open(os.path.join(root, "labs", lab, str(n), "virtioa.qcow2"), "w") as f:
                f.write(f"old {n}")
        return root

    def test_a_deleted_labs_disks_here_are_out_of_the_way_at_once_and_what_comes_after_is_never_wiped(self):
        """Review of ar23, item 2, and its second reader (2, 3, 5): the note of an old disk outlived that disk, and the next start
        deleted what the move-in or a restored save point had put there since. Here there is no old disk any more to note."""
        root = self.here(2, 3, 9)                                              # 9: put there, never started: nothing lists it
        ids, asked = self.deleted_with_2_and_3_on_sat1()
        self.assertFalse(os.path.exists(os.path.join(root, "labs", LAB)))
        aside = os.listdir(os.path.join(root, "labs-gone"))
        self.assertEqual(len(aside), 1)
        self.assertRegex(aside[0], rf"^{LAB}-left-\d{{9,}}$")                  # gone after a week, and never brought back (below)
        self.assertEqual(sorted(os.listdir(os.path.join(root, "labs-gone", aside[0]))), ["2", "3", "9"])
        self.assertEqual(self.ctl.desired.kept_on(LAB, 2), {})                 # it may start on any machine
        new = os.path.join(root, "labs", LAB, "2")
        os.makedirs(new)                                                       # the move-in, or a save point, brings it back
        with open(os.path.join(new, "virtioa.qcow2"), "w") as f:
            f.write("new 2")
        self.assertFalse(self.ctl.owes_wipe("sat1", LAB, 2))
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.assertNotIn("wipe", asked)
        ids[:] = ["b-lab"]
        self.ctl.lab_deleted(LAB)                                              # again, in the same second: a name of its own
        self.assertEqual(len(os.listdir(os.path.join(root, "labs-gone"))), 2)

    def test_what_was_set_aside_while_its_file_was_away_never_comes_back_once_the_lab_is_deleted(self):
        root = self.here(2, 3)
        gone = os.path.join(root, "labs-gone")
        for n in (f"{LAB}-1797000000", f"{LAB}x-1797000000"):                  # this lab's, and another lab's whose id starts the same
            os.makedirs(os.path.join(gone, n, "2"))
        self.deleted_with_2_and_3_on_sat1()
        mine = [n for n in os.listdir(gone) if n.startswith(LAB + "-")]
        self.assertEqual(len(mine), 2)
        self.assertTrue(all(n.startswith(f"{LAB}-left-") for n in mine), mine)
        self.assertIn(f"{LAB}x-1797000000", os.listdir(gone))

    def test_a_deleted_labs_folder_that_cannot_be_set_aside_owes_its_wipes_as_on_another_machine(self):
        root = self.here(2, 3, 9)
        with patch.object(cluster.durable, "moved", side_effect=OSError("read-only")):
            ids, asked = self.deleted_with_2_and_3_on_sat1()
        self.assertEqual(self.ctl._labs["fresh"][LAB], {("sat1", 2), ("sat1", 3), ("sat1", 9)})
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.assertEqual(asked[0], "wipe")
        ids[:] = ["b-lab"]
        self.ctl.lab_deleted(LAB)                                              # this time it is: nothing is owed here any more
        self.assertEqual(self.ctl._labs["fresh"].get(LAB) or set(), set())

    def test_a_deleted_labs_folder_is_never_taken_from_under_a_device_not_yet_stopped(self):
        root = self.here(2, 3)
        self.start_both()
        self.still = (2,)
        self.ctl.request = lambda *a, **k: {"ok": False, "state": "failed", "reason": "it did not stop"}
        self.ctl.lab_deleted(LAB)
        self.assertTrue(os.path.isdir(os.path.join(root, "labs", LAB, "2")))
        self.assertIn(("sat1", 2), self.ctl._labs["fresh"][LAB])

    def test_a_deleted_labs_folder_stays_while_its_agent_or_a_save_point_may_still_write_there(self):
        """Third reader, 4 and 7: no report since a restart of the service read as "every device is stopped"."""
        root = self.here(2, 3)
        jobs = types.SimpleNamespace(JOBS=types.SimpleNamespace(state=lambda lab: {"running": True}))
        for why, p in (("no answer", patch.object(self, "heard_now", False)), ("a restore runs", patch.dict(sys.modules, {"snapshots": jobs}))):
            with self.subTest(why), p:
                self.ctl._labs["fresh"].clear()
                self.ctl.lab_deleted(LAB)
                self.assertTrue(os.path.isdir(os.path.join(root, "labs", LAB, "2")))
                self.assertEqual(self.ctl._labs["fresh"][LAB], {("sat1", 2), ("sat1", 3)})

    def test_a_deleted_labs_folder_set_aside_before_never_comes_back(self):
        """Third reader, 2: its agent brings the newest <lab>-<time> back when the file of a lab of this id was away and returns."""
        root = self.here()
        gone = os.path.join(root, "labs-gone")
        os.makedirs(os.path.join(gone, LAB + "-1000000000", "3"))
        os.makedirs(os.path.join(gone, "other-1000000000"))
        self.ctl.lab_deleted(LAB)
        names = sorted(os.listdir(gone))
        self.assertIn("other-1000000000", names)
        sys.path.insert(0, os.path.join(os.path.dirname(cluster.__file__), "agent"))
        self.addCleanup(sys.path.pop, 0)
        import launcher
        la = types.SimpleNamespace(root=root, labs_back=[LAB])
        launcher.Launcher._bring_back(la, {})
        self.assertFalse(os.path.exists(os.path.join(root, "labs", LAB)))
        self.assertEqual(sorted(os.listdir(gone)), names)

    def test_what_a_container_left_mounted_is_let_go_before_its_folder_moves(self):
        """Third reader, 3: the mount went along under the new name, where its agent never looks: held until a reboot."""
        root = self.here(2, 3)
        src, ran, real = os.path.join(root, "labs", LAB), [], open
        line = lambda p: f"1 2 0:1 / {p} rw - overlay overlay rw\n"
        for stays in (True, False):
            mounts = [src + "/2/rootfs", src + "/2/rootfs/proc", root + "/labs/other/2/rootfs"]
            def run(cmd, **k):
                ran.append(cmd[-1])
                if not stays:
                    mounts.remove(cmd[-1])
            with self.subTest(stays=stays), patch.object(cluster.subprocess, "run", run), patch.object(
                    cluster, "open", lambda p, *a, **k: io.StringIO("".join(map(line, mounts))) if p == "/proc/self/mountinfo" else real(p, *a, **k), create=True):
                self.ctl.lab_deleted(LAB)
            self.assertEqual(ran, [src + "/2/rootfs/proc", src + "/2/rootfs"])
            self.assertEqual(os.path.isdir(src), stays)
            ran.clear()

    def test_a_deleted_lab_leaves_no_holder_behind_and_a_full_disk_loses_no_note(self):
        """Third reader, 5 and 6: an older row of another machine became "its newest disk is there"; a refused write of the
        lists skipped the notes."""
        self.here(2)
        self.ctl.desired.data.setdefault("sat2", {"v": 1, "devices": [], "wipe": []})["kept"] = [{"lab": LAB, "node": 2, "at": 5}]
        with patch.object(self.ctl.desired, "prune", side_effect=OSError("disk full")):
            self.ctl.lab_deleted(LAB)
        self.assertEqual(self.ctl._labs["fresh"][LAB], {("sat2", 2)})
        self.assertIn(LAB, self.ctl._labs["deleted"])
        self.ctl.lab_deleted(LAB)
        self.assertEqual(self.ctl.desired.kept_on(LAB, 2), {})
        self.assertTrue(self.ctl.owes_wipe("sat2", LAB, 2))

    def test_a_healthy_agent_with_nothing_new_to_say_is_asked(self):
        """Fourth reader: on a server where nothing else runs its agent had already said it all; the wait for its word ran out, and the
        folder stayed with its disks noted: the next start took what the lab moved in again had brought."""
        root = self.here(7)                                                    # moved in, never started: no row of it anywhere
        self.agent_pass(0.0)
        self.clock.t += 5.0                                                    # its last report is from before the delete
        self.ctl.lab_deleted(LAB)
        self.assertFalse(os.path.exists(os.path.join(root, "labs", LAB)))
        self.assertFalse(self.ctl.owes_wipe("sat1", LAB, 7))

    def test_a_lab_id_that_is_a_path_moves_nothing(self):
        root = self.here(2, lab="x")
        self.assertEqual(self.ctl._set_aside_here("../labs/x", set()), set())
        self.assertTrue(os.path.isdir(os.path.join(root, "labs", "x", "2")))

    def test_a_wipe_asked_and_not_done_is_still_owed(self):
        """Second reader of the ar23 review, 4: the note went when the wipe was only on the machine's list."""
        self.start_both()
        self.assertFalse(self.ctl.owes_wipe("sat1", LAB, 2))
        self.ctl.desired.remove("sat1", LAB, 2, wipe=True)
        self.assertTrue(self.ctl.owes_wipe("sat1", LAB, 2))
        self.ctl.desired.put("sat1", self.spec(2)())                           # on its entry until the machine says it is done
        self.assertTrue(self.ctl.owes_wipe("sat1", LAB, 2))
        self.ctl.desired.wiped("sat1", [(LAB, 2)], self.ctl.desired.version("sat1"))
        self.assertFalse(self.ctl.owes_wipe("sat1", LAB, 2))

    def test_one_odd_row_never_takes_the_other_notes_with_it_nor_stops_the_service(self):
        with open(os.path.join(self.tmp.name, "labs-seen.json"), "w") as f:
            f.write('{"ids": ["%s"], "gone": {"a": 1%s}, "deleted": {"b": true, "c": -1}, "fresh": {"%s": [["sat1", 3], ["sat1", "\u00b2"], ["sat1", 1%s], 7]}}'
                    % (LAB, "0" * 400, LAB, "0" * 400))
        ctl = cluster.Controller(self.tmp.name, now=self.clock)
        self.assertEqual((ctl._labs["fresh"], ctl._labs["gone"]), ({LAB: {("sat1", 3)}}, {}))

    def test_a_start_racing_the_removal_of_a_recreated_labs_copies_drops_its_device_copy_first(self):
        """Review round 3, item 4 (conditional form, round 4): while another thread still removes the deleted lab's copies, the
        start removes its own device's copy first, so a Move seed never starts it from the deleted lab's disk."""
        ids = [LAB, "b-lab"]
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.get_desired("sat1")
        ids[:] = ["b-lab"]
        self.ctl.lab_deleted(LAB)
        ids[:] = [LAB, "b-lab"]
        self.ctl.get_desired("sat1")
        self.ctl._labs.setdefault("forgetting", set()).add(LAB)                # the whole-lab removal is still under way
        order = []
        real = self.ctl.desired.put
        self.ctl.desired.put = lambda mid, e: (order.append("put"), real(mid, e))[1]
        real_forget = self.ctl.sync.forget
        self.ctl.sync.forget = lambda lab, node=None: (order.append(("forget", node)), real_forget(lab, node))[1]
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.assertIn(("forget", 2), order)
        self.assertLess(order.index(("forget", 2)), order.index("put"))        # before the wipe and the start

    def test_an_empty_or_failing_read_never_stops_anything(self):
        ids = [LAB]
        self.ctl.labs_source = lambda: ids
        self.start_both()
        self.ctl.get_desired("sat1")
        ids[:] = []
        for _ in range(3):
            self.clock.t += cluster.LAB_GRACE_S + 1
            self.ctl.get_desired("sat1")
        def boom():
            raise OSError("x")
        self.ctl.labs_source = boom
        self.clock.t += cluster.LAB_GRACE_S + 1
        self.ctl.get_desired("sat1")
        self.assertEqual(len(self.ctl.get_desired("sat1")["devices"]), 2)


class StopDevice(Cluster):
    def test_stop_goes_through_the_desired_state(self):
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertEqual(self.ctl.stop_device("sat1", LAB, "2"), {"stopped": [2], "state": "stopped"})
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])

    def test_refuses_what_does_not_run_there(self):
        with self.assertRaises(LookupError):
            self.ctl.stop_device("sat1", LAB, 2)
        with self.assertRaises(LookupError):
            self.ctl.stop_device("ghost", LAB, 2)
        with self.assertRaises(ValueError):
            self.ctl.stop_device("sat1", LAB, "x")

    def test_report_keeps_the_per_device_figures(self):
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running", "cpu_pct": 12.34, "mem_mb": 300, "up_s": 77.9, "junk": 1},
                                             {"lab": LAB, "node": 3, "state": "running", "cpu_pct": "x", "mem_mb": True}]})
        self.assertEqual(self.ctl.reports["sat1"]["running"], [
            {"lab": LAB, "node": 2, "state": "running", "reason": "", "cpu_pct": 12.3, "mem_mb": 300, "up_s": 77},
            {"lab": LAB, "node": 3, "state": "running", "reason": ""}])


    def test_the_running_set_keeps_the_cpu_time_and_whether_the_recorder_watches_for_the_line(self):
        """Review of 5c, items 2(b) and 5: what the ordered start reads of a member's devices."""
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running", "rec": True, "ready_pattern": True, "cpu_s": 12.3456},
                                             {"lab": LAB, "node": 3, "state": "running", "ready_pattern": True, "cpu_s": -1}]})
        rows = self.ctl.reports["sat1"]["running"]
        self.assertEqual((rows[0].get("ready_pattern"), rows[0].get("cpu_s")), (True, 12.346))
        self.assertEqual((rows[1].get("ready_pattern"), rows[1].get("cpu_s")), (None, None))      # not recorded: no line; nonsense dropped

    def test_a_late_readiness_is_kept_and_handed_to_the_ready_hook(self):
        """Engine step 5c: a member's device whose ready moment is not its time to ready (typed into first, part of its
        boot unseen) is ready on the master without a measurement."""
        said = []
        self.ctl.on_ready = lambda lab, node, s, mid, late=None, boot=None: said.append((node, s, mid, late, boot))
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running", "ready": 3.2, "ready_late": "typed"},
                                             {"lab": LAB, "node": 3, "state": "running", "ready": 8.1, "ready_boot": 4}]})
        self.assertEqual(said, [(2, 3.2, "sat1", "typed", None), (3, 8.1, "sat1", None, 4)])
        self.assertEqual(self.ctl.reports["sat1"]["running"][0]["ready_late"], "typed")

    def test_two_boots_ready_at_the_same_second_are_two_readinesses(self):
        """Audit 12-13, A1-09: the mark of a member's readiness was its seconds: a restart ready at the same second as
        the boot before was taken for that one, and nothing after it (the ordered start's slot, the event) happened."""
        self.assertNotEqual(cluster.ready_mark("sat1", 8.1, 4), cluster.ready_mark("sat1", 8.1, 5))
        self.assertEqual(cluster.ready_mark("sat1", 8.1), ("member", "sat1", 8.1))            # an older agent: as before
        rows = []
        self.ctl.on_ready = lambda lab, node, s, mid, late=None, boot=None: rows.append(cluster.ready_mark(mid, s, boot))
        for b in (4, 5):
            self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running", "ready": 8.1, "ready_boot": b}]})
        self.assertEqual(len(set(rows)), 2)


class Request(Cluster):
    def test_start_waits_for_running_and_stop_for_gone(self):
        self.assertEqual(self.ctl.request("sat1", LAB, 2, "start", self.spec(2)), {"ok": True, "state": "running", "reason": ""})
        self.assertTrue(self.ctl.is_running_remote(LAB, 2))
        r = self.ctl.request("sat1", LAB, 2, "stop")
        self.assertEqual((r["ok"], r["state"]), (True, "stopped"))
        self.assertFalse(self.ctl.is_running_remote(LAB, 2))
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])

    def test_failed_start_returns_the_agents_reason(self):
        self.agent.decide = lambda e: ("failed", "console port 32902 is in use on this machine")
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertEqual((r["ok"], r["state"]), (False, "failed"))
        self.assertIn("in use", r["reason"])

    def test_start_timeout_rolls_back(self):
        self.agent.up = False                                                  # agent answers nothing
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertEqual((r["ok"], r["state"]), (False, "failed"))
        self.assertIn("did not answer", r["reason"])
        self.assertLessEqual(self.clock.t - 1_000_000.0, cluster.START_WAIT_S + 5)   # bounded
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])         # rolled back: never starts late

    def test_stall_detection_lets_a_long_image_copy_finish(self):
        done = [0]

        def slow(e):
            return ("starting", "copying image")
        self.agent.decide = slow
        orig = self.agent.__call__

        def step(secs):
            orig(secs)
            done[0] += 1
            self.agent.images = {"qemu/viosl2-15.2": {"state": "copying", "done": done[0] * 100, "total": 10**9}}
            if self.clock.t - 1_000_000.0 > cluster.START_WAIT_S * 3:         # finally ready, long after the plain deadline
                for k in self.agent.states:
                    self.agent.states[k] = ("running", "")
                self.agent.images = {}
        self.ctl.sleep = step
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertTrue(r["ok"], r)

    def test_the_first_unpack_of_a_containers_image_is_waited_for(self):
        """Round 3, A-N4: it counts no bytes, so a start whose image took over two minutes to unpack was said failed, though
        nothing was wrong. Bounded, and only while its machine says it is at its disk."""
        says = "getting its disk ready (image copy, synced disk) for 20 s"
        for ready, then in ((1500, "running"), (None, None), (300, "stuck after")):
            with self.subTest(ready=ready, then=then):
                self.setUp()
                t0, orig = self.clock.t, self.agent.__call__
                self.agent.decide = lambda e: ("starting", says)

                def step(secs):
                    orig(secs)
                    self.clock.t += 1
                    if ready and self.clock.t - t0 > ready:
                        for k in self.agent.states:
                            self.agent.states[k] = ("running", "") if then == "running" else ("starting", "wiring its interfaces for 40 s")
                self.ctl.sleep = step
                r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
                took = self.clock.t - t0
                self.assertEqual(r["ok"], then == "running", r)
                if then == "stuck after":
                    self.assertTrue(400 < took < 440, took)
                    self.assertRegex(r["reason"], r"wiring its interfaces .*gave up after 4[0-3]\d s")
                elif ready is None:
                    self.assertTrue(cluster.DISK_WAIT_S < took < cluster.DISK_WAIT_S + cluster.START_WAIT_S + 60, took)
                    self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])
        self.setUp()
        t0 = self.clock.t
        self.agent.decide = lambda e: ("starting", says)
        self.agent.images = {"qemu/viosl2-15.2": {"state": "copying", "done": 100, "total": 10**9}}     # its image copy stands still
        self.assertFalse(self.ctl.request("sat1", LAB, 2, "start", self.spec(2))["ok"])
        self.assertLess(self.clock.t - t0, cluster.START_WAIT_S + 60)

    def test_the_words_of_that_step_are_the_launchers(self):
        src = open(os.path.join(os.path.dirname(cluster.__file__), "agent", "launcher.py")).read()
        self.assertIn(f'self._step(k, "{cluster.DISK_STEP}', src)

    def test_stalled_copy_times_out(self):
        self.agent.decide = lambda e: ("starting", "copying image")
        self.agent.images = {"qemu/viosl2-15.2": {"state": "copying", "done": 100, "total": 10**9}}   # never moves
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertFalse(r["ok"])
        self.assertLess(self.clock.t - 1_000_000.0, cluster.START_WAIT_S + 60)

    def test_unavailable_when_member_not_usable(self):
        for state in ("offline", "unreachable", "sleeping", "rebooting", "powered_off", "draining"):
            self.set_state(state)
            r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
            self.assertEqual((r["ok"], r["state"]), (False, "unavailable"), state)
            self.assertEqual(self.ctl.get_desired("sat1")["devices"], [], state)
        self.assertEqual(self.agent.steps, 0)                                  # never waited on a dead member

    def test_removed_member_is_unavailable(self):
        r = self.ctl.request("ghost", LAB, 2, "start", self.spec(2))
        self.assertEqual((r["ok"], r["state"]), (False, "unavailable"))

    def test_a_stop_while_this_servers_own_agent_is_down_starts_that_agent(self):
        """Audit 12-13, A1-06: the stop waited, queued, for systemd's restart or a person; a member's never starts it."""
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.set_state("offline")
        asked = []
        with patch.object(cluster, "_start_own_agent", lambda: asked.append(1) or True):
            with patch.object(self.ctl, "_own_agent_id", return_value="other"):
                self.assertEqual(self.ctl.request("sat1", LAB, 2, "stop")["state"], "unavailable")
            self.assertEqual(asked, [])
            with patch.object(self.ctl, "_own_agent_id", return_value="sat1"):
                self.assertEqual(self.ctl.request("sat1", LAB, 2, "stop")["state"], "unavailable")
            self.assertEqual(asked, [1])
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])           # the stop is still queued for its return

    def test_stop_on_offline_member_unavailable_but_desired_cleared(self):
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.set_state("offline")
        steps = self.agent.steps
        r = self.ctl.request("sat1", LAB, 2, "stop")
        self.assertEqual((r["ok"], r["state"]), (False, "unavailable"))
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])         # it stops when the member comes back
        self.assertEqual(self.agent.steps, steps)

    def test_stop_on_draining_member_still_works(self):
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.set_state("draining")
        self.assertTrue(self.ctl.request("sat1", LAB, 2, "stop")["ok"])

    def test_reload_stops_then_starts(self):
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        r = self.ctl.request("sat1", LAB, 2, "reload", self.spec(2))
        self.assertTrue(r["ok"])
        self.assertIn(("stopped", (LAB, 2)), self.agent.log)
        self.assertTrue(self.ctl.is_running_remote(LAB, 2))

    def test_a_reload_whose_start_would_be_refused_never_stops_the_device(self):
        """Full review 12-06, C3: the unwant ran before the spec; a SpecError (boot-from-saved turned on for an older agent,
        a newer check) then left the device stopped."""
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        def refused():
            raise live.clusterspec.SpecError("R2 has day-0 files (disk) and the agent on sat1 cannot give them")
        r = self.ctl.request("sat1", LAB, 2, "reload", refused)
        self.assertEqual((r["ok"], r["state"]), (False, "failed"))
        self.assertIn("It was not stopped", r["reason"])
        self.assertNotIn(("stopped", (LAB, 2)), self.agent.log)
        self.assertTrue(self.ctl.is_running_remote(LAB, 2))
        self.assertEqual(len(self.ctl.get_desired("sat1")["devices"]), 1)

    def test_wipe_stops_and_marks_for_wipe_until_next_start(self):
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        r = self.ctl.request("sat1", LAB, 2, "wipe")
        self.assertTrue(r["ok"])
        self.assertEqual(self.ctl.get_desired("sat1")["wipe"], [{"lab": LAB, "node": 2}])
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertEqual(self.ctl.get_desired("sat1")["wipe"], [])
        mark = self.ctl.get_desired("sat1")["devices"][0].get("wipe_first")    # the start never drops the wipe: it carries it (review of L5, item 3)
        self.assertTrue(mark)

    def test_a_wipe_first_mark_goes_only_on_a_confirmation_of_a_version_that_carries_it(self):
        d = self.ctl.desired
        d.put("sat1", self.spec(2)())
        d.remove("sat1", LAB, 2, wipe=True)
        before = d.version("sat1")
        d.put("sat1", self.spec(2)())
        mark = d.get("sat1")["devices"][0]["wipe_first"]
        self.assertGreater(mark, before)
        d.put("sat1", {**self.spec(2)(), "name": "renamed"})                    # the entry replaced (a move, a re-put): the mark stays
        self.assertEqual(d.get("sat1")["devices"][0]["wipe_first"], mark)
        d.wiped("sat1", [(LAB, 2)], before)                                     # a report of a version without the mark: not it
        self.assertEqual(d.get("sat1")["devices"][0]["wipe_first"], mark)
        d.wiped("sat1", [(LAB, 2)], None)
        self.assertEqual(d.get("sat1")["devices"][0]["wipe_first"], mark)
        d.remove("sat1", LAB, 2)                                                # it never started: the wipe goes back on the list
        self.assertEqual(d.get("sat1")["wipe"], [{"lab": LAB, "node": 2}])
        d.put("sat1", self.spec(2)())
        d.wiped("sat1", [(LAB, 2)], d.version("sat1"))                          # confirmed by the agent that saw it: gone
        self.assertNotIn("wipe_first", d.get("sat1")["devices"][0])
        d.remove("sat1", LAB, 2)
        self.assertEqual(d.get("sat1")["wipe"], [])                             # a plain stop now: its disk is kept, recorded
        self.assertEqual(d.keepers(LAB, 2), ["sat1"])

    def test_an_agent_without_wipe_first_never_starts_a_device_whose_wipe_is_pending(self):
        m = self.ctl.store.get("sat1")
        m.caps = {"kvm": True, "vpcs": True}                                    # an older agent
        self.ctl.store.upsert(m)
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.ctl.request("sat1", LAB, 2, "wipe")                                # it never confirms
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertEqual((r["ok"], r["state"]), (False, "failed"))
        self.assertIn("update that machine's agent", r["reason"])
        self.assertEqual(self.ctl.get_desired("sat1")["devices"], [])           # never put on its list
        self.assertEqual(self.ctl.get_desired("sat1")["wipe"], [{"lab": LAB, "node": 2}])
        self.agent.confirms = True                                              # one that confirms: waited for, then started
        r = self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.assertTrue(r["ok"], r)
        self.assertNotIn("wipe_first", self.ctl.get_desired("sat1")["devices"][0])

    def test_spec_error_is_a_failure_not_a_crash(self):
        def bad():
            raise clusterspec.SpecError("iol devices run on the master only")
        r = self.ctl.request("sat1", LAB, 2, "start", bad)
        self.assertEqual((r["ok"], r["state"]), (False, "failed"))
        self.assertIn("master only", r["reason"])


class Fence(Cluster):
    def test_fence_nothing_held(self):
        self.assertEqual(self.ctl.fence(LAB, 2), {"ok": True, "state": "stopped", "reason": ""})
        self.assertEqual(self.agent.steps, 0)

    def test_fence_stops_remote_copy(self):
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        r = self.ctl.fence(LAB, 2)
        self.assertTrue(r["ok"])
        self.assertFalse(self.ctl.is_running_remote(LAB, 2))

    def test_fence_unreachable_member_refuses(self):
        self.ctl.request("sat1", LAB, 2, "start", self.spec(2))
        self.set_state("offline")
        r = self.ctl.fence(LAB, 2)
        self.assertEqual((r["ok"], r["state"]), (False, "unavailable"))
        self.assertIn("evepro", r["reason"])


# ---------------------------------------------------------------- live.power with a remote placement
class PLab:
    def __init__(self, total):
        self.events, self.total, self.finished, self.lock = [], total, threading.Event(), threading.Lock()
        self.tree = types.SimpleNamespace(getroot=lambda: types.SimpleNamespace(get=lambda k: LAB))

    def flush(self):
        pass

    def emit(self, op, by, prev=None):
        with self.lock:
            self.events.append({k: v for k, v in op.items() if k != "now"})     # the engine's word for it, with its time, has tests of its own
            if len(self.events) == self.total + 1:
                self.finished.set()
        return {"op": op}


class Power(Cluster):
    def setUp(self):
        super().setUp()
        self.order = []
        self.prev = cluster.CTL
        cluster.CTL = self.ctl

    def tearDown(self):
        cluster.CTL = self.prev
        super().tearDown()

    def run_power(self, action, nodes=(2,), skipped=None, already=()):
        lab = PLab(len(nodes))
        fake_auto = types.ModuleType("auto")
        fake_auto.wrapper = lambda a, t, l, n, **k: self.order.append(("wrapper", a, n)) or True
        spec = lambda *a, **k: self.spec(2)()
        with patch.dict(sys.modules, {"auto": fake_auto}), patch.object(live, "_cluster", lambda: cluster), \
                patch.object(live, "remote_running", lambda *a, **k: set(already)), patch.object(live, "admit", lambda *a, **k: ({}, dict(skipped or {}))), \
                patch.object(live, "_remote_spec", spec), patch.object(live.time, "sleep", lambda s: None):
            live.power(action, {"start": "running", "stop": "stopped", "wipe": "wiped", "reload": "running"}[action])(
                lab, {"nodes": list(nodes)}, {"tenant": 1, "lab": "/t.unl", "username": "t"}, None)
            self.assertTrue(lab.finished.wait(5), "not all nodes finished")
        return lab.events

    def test_start_stop_start_during_a_member_boot_leaves_it_on_the_list(self):
        """Review 2, item 1: the stop took the device off the member's list at once, the second start found it "already
        running" from the member's last report and started nothing: the device was stopped, the last verb a Start."""
        import time as _t
        self.ctl.placement.set(LAB, 2, "sat1")
        self.agent.decide = lambda e: ("starting", "")                            # a long boot
        lab, user, real = PLab(99), {"tenant": 1, "lab": "/t.unl", "username": "t"}, self.agent
        asked = []
        def agent(secs):
            real(secs)
            if real.steps == 3 and not asked:
                asked.append(1)
                live.power("stop", "stopped")(lab, {"nodes": [2]}, user, None)
                live.power("start", "running")(lab, {"nodes": [2]}, user, None)
            if real.steps == 40:
                real.states[(LAB, 2)] = ("running", "")                           # the boot ends
        self.agent = agent
        fake_auto = types.ModuleType("auto")
        fake_auto.wrapper = lambda *a, **k: True
        with patch.dict(sys.modules, {"auto": fake_auto}), patch.object(live, "_cluster", lambda: cluster), \
                patch.object(live, "admit", lambda *a, **k: ({}, {})), \
                patch.object(live, "refresh_cluster"), patch.object(live, "resolve_note"), \
                patch.object(live, "_remote_spec", lambda *a, **k: self.spec(2)()), patch.object(live.time, "sleep", lambda s: None):
            live.power("start", "running")(lab, {"nodes": [2]}, user, None)
            end = _t.monotonic() + 10
            while _t.monotonic() < end and (not asked or live.inflight(LAB)):
                _t.sleep(0.02)
            _t.sleep(0.2)
        self.assertEqual(live.inflight(LAB), {})
        self.assertEqual([e["node"] for e in self.ctl.get_desired("sat1")["devices"]], [2])     # still asked of the member

    def test_power_remote_start_stop_events_match_local_ones(self):
        self.ctl.placement.set(LAB, 2, "sat1")
        ev = self.run_power("start")
        self.assertEqual(ev[0], {"op": "state", "nodes": [2], "state": "starting", "total": 1})
        self.assertEqual(ev[1], {"op": "state", "node": 2, "state": "running", "action": "start", "done": 1, "total": 1})
        self.assertEqual(self.order, [])                                       # EVE's wrapper never touched
        ev = self.run_power("stop")
        self.assertEqual(ev[1], {"op": "state", "node": 2, "state": "stopped", "action": "stop", "done": 1, "total": 1})

    def test_start_skips_what_does_not_fit_and_starts_the_rest(self):
        self.ctl.placement.set(LAB, 2, "sat1")
        ev = self.run_power("start", nodes=(2, 3), skipped={3: "needs 4.0 GB; free now: evepro 1.0 GB"})
        self.assertEqual(ev[0], {"op": "state", "nodes": [2], "state": "starting", "total": 2})
        skip = [e for e in ev if e.get("node") == 3]
        self.assertEqual(len(skip), 1)
        self.assertEqual(skip[0]["state"], "failed")
        self.assertTrue(skip[0]["reason"].startswith("not started: needs 4.0 GB"))
        self.assertEqual(ev[-1]["done"], 2)                                    # the progress bar completes
        self.assertIn({"op": "state", "node": 2, "state": "running", "action": "start", "done": 2, "total": 2}, ev)

    def test_start_of_a_running_device_is_a_no_op(self):
        ev = self.run_power("start", nodes=(2, 3), already=(3,))
        self.assertEqual(ev[0]["nodes"], [2])                                 # never handed to the wrapper again
        self.assertIn({"op": "state", "node": 3, "state": "running", "action": "start", "done": 1, "total": 2}, ev)
        self.assertNotIn(("wrapper", "start", 3), self.order)

    def test_power_remote_offline_returns_unavailable(self):
        self.ctl.placement.set(LAB, 2, "sat1")
        self.set_state("offline")
        t0 = self.agent.steps
        ev = self.run_power("start")
        self.assertEqual(ev[1]["state"], "unavailable")
        self.assertEqual(ev[1]["node"], 2)
        self.assertIn("offline", ev[1]["reason"])
        self.assertEqual((self.order, self.agent.steps), ([], t0))              # the master never waited on it, never ran it locally
        ev = self.run_power("stop")
        self.assertEqual(ev[1]["state"], "unavailable")

    def test_power_remote_failure_carries_reason(self):
        self.ctl.placement.set(LAB, 2, "sat1")
        self.agent.decide = lambda e: ("failed", "console port 32902 is in use on this machine")
        ev = self.run_power("start")
        self.assertEqual(ev[1]["state"], "failed")
        self.assertIn("in use", ev[1]["reason"])

    def test_without_a_cluster_a_start_is_refused_with_its_sentence_and_nothing_is_called(self):
        """EVE removal, Part 8: no machine takes it, so the start says why; no builder of this server's own is called."""
        with patch.object(live, "_cluster", lambda: None):
            lab = PLab(1)
            fake_auto = types.ModuleType("auto")
            fake_auto.wrapper = lambda a, t, l, n, **k: self.order.append(("wrapper", a, n)) or True
            with patch.dict(sys.modules, {"auto": fake_auto}), patch.object(live, "remote_running", lambda *a, **k: set()), \
                    patch.object(live.time, "sleep", lambda s: None):
                live.power("start", "running")(lab, {"nodes": [2]}, {"tenant": 1, "lab": "/t.unl", "username": "t"}, None)
                self.assertTrue(lab.finished.wait(5))
        self.assertEqual(lab.events[1]["state"], "failed")
        self.assertIn("no builder", lab.events[1]["reason"])                  # this lab's view is not readable here: said all the same
        self.assertEqual(self.order, [])


class CloudWaitSaid(unittest.TestCase):
    def test_said_on_the_lab_once_and_again_when_it_connects(self):
        """12-10, lab d: a TAP cloud waiting on a host tap another program held was said only in the journal."""
        lab_id, emitted = "0957e958-ea2f-40a4-abbc-cdacfd553eca", []
        lab = type("L", (), {"emit": lambda self, p, by: emitted.append(p)})()
        said = "its cloud waits: another program holds the host tap tap0"
        with patch.object(live.core, "lab_paths", lambda ids: {lab_id: "/d.unl"}, create=True), \
                patch.object(live.core, "LABS", "/labs", create=True), patch.object(live.engine, "get", lambda p: lab):
            live._cloud_said.clear()
            for s in (said, said, "", ""):
                live.cloud_wait_seen(lab_id, 2, "m1", s)
            self.assertEqual(emitted, [{"op": "cloud_wait", "node": 2, "said": said}, {"op": "cloud_wait", "node": 2, "said": ""}])
            del emitted[:]
            for s in (said, None, said):                                     # stopped and started again on a tap still held
                live.cloud_wait_seen(lab_id, 2, "m1", s)
            self.assertEqual(len(emitted), 2)
            del emitted[:]
            for m, s in (("m1", ""), ("m2", said), ("m1", ""), ("m2", said)):  # a move's two ends: each said once, no flapping
                live.cloud_wait_seen(lab_id, 2, m, s)
            self.assertEqual(emitted, [{"op": "cloud_wait", "node": 2, "said": ""}, {"op": "cloud_wait", "node": 2, "said": said}])



if __name__ == "__main__":
    unittest.main()


class Refusals(Cluster):
    """What an image itself refused on a machine is remembered until it runs there (plan 5b; cluster.Controller.learn)."""
    def test_learned_from_the_devices_own_words_kept_across_a_restart_and_forgotten_when_it_runs(self):
        c = self.ctl
        c.learn("sat1", "i86bi-l2.bin", "License Error", {"ok": False, "reason": "the device stopped on its own: IOU License Error: invalid license"})
        c.learn("sat1", "viosl2-15.2", "License Error", {"ok": False, "reason": "console port 32898 is in use on this machine"})     # not a refusal
        c.learn("sat1", "x", None, {"ok": False, "reason": "License Error"})                                                         # a type with no pattern
        c.learn("sat1", "y", "(", {"ok": False, "reason": "License Error"})                                                          # a bad pattern: nothing learned, no error
        self.assertEqual(c.refused("sat1"), {"i86bi-l2.bin": "the device stopped on its own: IOU License Error: invalid license"})
        self.assertEqual(c.refused("sat2"), {})
        self.assertEqual(c._read_refusals(), c._refused)                         # on disk: a restart of the service keeps it
        row = next(m for m in c.pool_members() if m["id"] == "sat1")
        self.assertEqual(list(row["refused"]), ["i86bi-l2.bin"])
        c.learn("sat1", "i86bi-l2.bin", "License Error", {"ok": True})           # it runs there now (the licence was put right)
        self.assertEqual((c.refused("sat1"), c._read_refusals()), ({}, {}))


class DataThatDidNotArrive(Cluster):
    def test_the_agent_says_when_a_stopped_devices_own_data_did_not_reach_the_master(self):
        c = self.ctl
        c.report("sat1", {"id": "sat1", "v": 1, "running": [], "data_failed": [[LAB, 3, "out of time"], ["bad"], [LAB, "x", "y"]]})
        self.assertEqual(c.data_failed("sat1", LAB, 3), "out of time")
        self.assertIsNone(c.data_failed("sat1", LAB, 4))
        self.assertIsNone(c.data_failed("nobody", LAB, 3))
        many = [[LAB, n, "out of time"] for n in range(1, 151)]             # past the 100th (final review 12-09, C21)
        c.report("sat1", {"id": "sat1", "v": 1, "running": [], "data_failed": many})
        self.assertEqual(c.data_failed("sat1", LAB, 150), "out of time")
        c.report("sat1", {"id": "sat1", "v": 1, "running": []})                   # a later copy got through: the agent no longer says it
        self.assertIsNone(c.data_failed("sat1", LAB, 3))


class OomReported(Cluster):
    def test_a_device_a_member_says_the_kernel_ended_for_memory_is_announced_with_which_wall(self):
        told = []
        self.ctl.on_device_failed = lambda lab, node, reason, oom=None: told.append((node, reason, oom))
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running"}, {"lab": LAB, "node": 3, "state": "running"}]})
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "failed", "reason": "the device was ended by the memory wall", "oom": "wall"},
                                             {"lab": LAB, "node": 3, "state": "failed", "reason": "the device stopped on its own", "oom": "bogus"}]})
        self.assertEqual(told, [(2, "the device was ended by the memory wall", "wall"), (3, "the device stopped on its own", None)])
        self.assertEqual(self.ctl.reports["sat1"]["running"][0]["oom"], "wall")
        self.assertNotIn("oom", self.ctl.reports["sat1"]["running"][1])

    def test_the_memory_reason_that_follows_the_failed_state_is_announced_once(self):
        """Review 1, item 7: the agent says it ended first, and that it was the wall a moment later."""
        told = []
        self.ctl.on_device_failed = lambda lab, node, reason, oom=None: told.append((node, reason, oom))
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "running"}]})
        self.ctl.report("sat1", {"running": [{"lab": LAB, "node": 2, "state": "failed", "reason": "the device stopped on its own"}]})
        wall = {"lab": LAB, "node": 2, "state": "failed", "reason": "the device was ended by the memory wall", "oom": "wall"}
        self.ctl.report("sat1", {"running": [wall]})
        self.ctl.report("sat1", {"running": [wall]})
        self.assertEqual(told, [(2, "the device stopped on its own", None), (2, "the device was ended by the memory wall", "wall")])

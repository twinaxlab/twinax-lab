"""F19: a device's properties are edited in the lab (set_node); its port count is never lowered below a cabled port, so no
cable vanishes without a word. Running devices keep their ports, CPU, RAM, image and console (stop first)."""
import os, shutil, sys, tempfile, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.DATA = "/unused"
fake_core.EXTRA_ROUTES = {}
fake_core.Fail = type("Fail", (Exception,), {"__init__": lambda self, code, msg: (Exception.__init__(self, msg), setattr(self, "code", code))[0]})
fake_core.need_lab = lambda user: "/x.yaml"
fake_term = types.ModuleType("term")
fake_term.ws_handshake = fake_term.ws_send = fake_term.ws_recv = lambda *args: None
with patch.dict(sys.modules, {"core": fake_core, "term": fake_term}):
    import live
engine = live.engine
import labstore  # noqa: E402

LAB = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<lab name="t" id="00000000-0000-0000-0000-000000000001"><topology><nodes>
<node id="1" name="R1" type="qemu" template="vios" image="vios-1" ethernet="4" cpu="1" ram="512" console="telnet" icon="Router.png" left="1" top="1">
  <interface id="0" name="Gi0/0" type="ethernet" network_id="1"/><interface id="3" name="Gi0/3" type="ethernet" network_id="1"/></node>
<node id="2" name="SW" type="iol" template="iol" image="i1" ethernet="2" icon="Switch.png" left="1" top="1">
  <interface id="17" name="e1/1" type="ethernet" network_id="1"/></node>
<node id="4" name="R4" type="iol" template="iol" image="i1" ethernet="1" serial="1" icon="Router.png" left="1" top="1">
  <interface id="16" name="s1/0" type="serial" remote_id="5" remote_if="16"/></node>
<node id="5" name="R5" type="iol" template="iol" image="i1" ethernet="1" serial="1" icon="Router.png" left="1" top="1">
  <interface id="16" name="s1/0" type="serial" remote_id="4" remote_if="16"/></node>
<node id="6" name="R6" type="qemu" template="vios" image="vios-1" ethernet="4" icon="Router.png" left="1" top="1"/>
</nodes><networks><network id="1" type="bridge" name="n" left="0" top="0" visibility="1"/></networks></topology></lab>"""


class NodeProperties(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "t.yaml")
        with open(self.path, "w") as f:
            f.write(LAB)
        self.lab = engine.Lab(self.path)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def refused(self, op):
        with self.assertRaises(fake_core.Fail) as e:
            live.check_port_count(self.lab, op)
        return e.exception

    def test_lowering_below_a_cabled_port_is_refused_with_its_name(self):
        e = self.refused({"op": "set_node", "id": 1, "attrs": {"ethernet": 3}})
        self.assertEqual(e.code, 409)
        self.assertIn("Gi0/3", str(e))
        self.assertIn("R1", str(e))

    def test_enough_ports_or_more_is_fine(self):
        live.check_port_count(self.lab, {"op": "set_node", "id": 1, "attrs": {"ethernet": 4}})
        live.check_port_count(self.lab, {"op": "set_node", "id": 1, "attrs": {"ethernet": 8}})
        live.check_port_count(self.lab, {"op": "set_node", "id": 1, "attrs": {"ram": 2048}})

    def test_iol_groups_count_in_fours(self):
        live.check_port_count(self.lab, {"op": "set_node", "id": 2, "attrs": {"ethernet": 2}})    # e1/1 = group 1, unit 1
        self.assertIn("e1/1", str(self.refused({"op": "set_node", "id": 2, "attrs": {"ethernet": 1}})))

    def test_not_a_number_or_zero(self):
        self.assertEqual(self.refused({"op": "set_node", "id": 1, "attrs": {"ethernet": "many"}}).code, 400)
        self.assertEqual(self.refused({"op": "set_node", "id": 1, "attrs": {"ethernet": 0}}).code, 400)

    def test_a_huge_count_is_refused_before_anything_is_built(self):
        """Review 2026-12-02: set(range(count)) on 100000000 exhausted memory. Bounded first, compared without a range."""
        import tracemalloc
        tracemalloc.start()
        e = self.refused({"op": "set_node", "id": 1, "attrs": {"ethernet": 100000000}})
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        self.assertEqual(e.code, 400)
        self.assertIn("1 to", str(e))
        self.assertLess(peak, 5_000_000, "memory grew with the count asked")
        self.assertEqual(self.refused({"op": "set_node", "id": 2, "attrs": {"ethernet": 17}}).code, 400)   # IOL: 16 groups at most
        self.assertIn("1 to 15", str(self.refused({"op": "set_node", "id": 4, "attrs": {"ethernet": 16}})))   # 1 serial group: 15 left

    def test_iol_with_a_serial_cable_keeps_its_groups(self):
        """Fable: an IOL serial cable (remote_id, network 0) was never seen; its serial ports move with the groups."""
        for nid in (4, 5):                                  # the device and its peer
            e = self.refused({"op": "set_node", "id": nid, "attrs": {"ethernet": 2}})
            self.assertEqual(e.code, 409)
            self.assertIn("serial", str(e))
        live.check_port_count(self.lab, {"op": "set_node", "id": 4, "attrs": {"ethernet": 1}})    # unchanged: fine
        live.check_port_count(self.lab, {"op": "set_node", "id": 2, "attrs": {"ethernet": 3}})    # no serial cable: fine

    def test_a_cable_past_the_count_is_refused(self):
        e = self.refused({"op": "attach", "node": 6, "iface": 4, "network": 1})
        self.assertEqual(e.code, 409)
        live.check_port_count(self.lab, {"op": "attach", "node": 6, "iface": 3, "network": 1})
        self.refused({"op": "link", "a": {"node": 6, "iface": 0}, "b": {"node": 2, "iface": 2}})      # IOL group 2 of 2: no
        live.check_port_count(self.lab, {"op": "link", "a": {"node": 6, "iface": 0}, "b": {"node": 2, "iface": 1}})

    def test_reduction_and_cable_never_both_commit(self):
        """Review 2026-12-02: the guard ran before the lab's lock, so a reduction to 3 ports and a cable on port 3 could both
        commit. Now the check runs inside Lab.apply under the lock, on the tree being changed: whichever comes second is refused."""
        cut = {"op": "set_node", "id": 6, "attrs": {"ethernet": 3}}
        cable = {"op": "attach", "node": 6, "iface": 3, "network": 1}
        chk = lambda op: (lambda tree: live.check_port_count(tree, op))
        seen = []
        def held(op):
            def f(tree):
                seen.append(self.lab.lock._is_owned())
                live.check_port_count(tree, op)
            return f
        live.check_port_count(self.lab, cut)                 # each passes alone, on the tree before the other
        live.check_port_count(self.lab, cable)
        self.lab.apply(cable, "a", check=held(cable))        # the cable commits first
        with self.assertRaises(fake_core.Fail):
            self.lab.apply(cut, "b", check=held(cut))        # the reduction is then refused
        self.assertEqual(seen, [True, True], "the check ran outside the lab's lock")
        self.lab.apply({"op": "detach", "node": 6, "iface": 3}, "a")
        self.lab.apply(cut, "b", check=chk(cut))             # the other order: the reduction first
        with self.assertRaises(fake_core.Fail):
            self.lab.apply(cable, "a", check=chk(cable))     # the cable on the removed port is refused
        import unl
        self.assertNotIn(3, unl.view(self.lab.tree)["nodes"][6].get("interfaces") or {})

    def test_do_op_checks_under_the_lock(self):
        import inspect
        src = inspect.getsource(live.do_op)
        self.assertIn("check=lambda tree: check_port_count(tree, op)", src)

    def test_properties_change_in_the_lab_file(self):
        self.lab.apply({"op": "set_node", "id": 1, "attrs": {"ram": 1024, "cpu": 2, "ethernet": 6, "console": "vnc", "image": "vios-2"}}, "u")
        self.lab.flush()
        node = next(n for n in labstore.tree(self.path).iter("node") if n.get("id") == "1")
        for k, v in (("ram", "1024"), ("cpu", "2"), ("ethernet", "6"), ("console", "vnc"), ("image", "vios-2")):
            self.assertEqual(node.get(k), str(v))

    def test_the_rest_of_the_device_form_is_saved(self):
        """12-14: EVE's device form also had serial groups, NVRAM, idle-PC, QEMU architecture, card and options, and the
        boot delay; the engine read them but the app could not change them."""
        attrs = {"serial": 2, "nvram": 256, "idlepc": "0x60a4f5c4", "qemu_arch": "i386", "qemu_nic": "virtio-net-pci",
                 "qemu_options": "-machine type=pc,accel=kvm", "delay": 30}
        self.lab.apply({"op": "set_node", "id": 1, "attrs": attrs}, "u")
        self.lab.flush()
        node = next(n for n in labstore.tree(self.path).iter("node") if n.get("id") == "1")
        for k, v in attrs.items():
            self.assertEqual(node.get(k), str(v))

    def test_a_machine_uuid_is_kept_for_a_licence_and_a_wrong_one_refused(self):
        """Owner 12-25 (Nokia's vSIM guide): an SR OS licence is tied to the UUID of the VM it runs on, so the device's
        machine UUID is set from its settings; written as the licence writes it, kept in lower case."""
        self.lab.apply({"op": "set_node", "id": 1, "attrs": {"uuid": "A8812F3E-A90D-4DE3-8A5E-6E44001E35F6"}}, "u")
        self.lab.flush()
        node = next(n for n in labstore.tree(self.path).iter("node") if n.get("id") == "1")
        self.assertEqual(node.get("uuid"), "a8812f3e-a90d-4de3-8a5e-6e44001e35f6")
        for bad in ("", "a8812f3e-a90d-4de3-8a5e", "a8812f3e-a90d-4de3-8a5e-6e44001e35f6x", "{a8812f3e-a90d-4de3-8a5e-6e44001e35f6}"):
            with self.assertRaises(ValueError, msg=bad) as e:
                self.lab.apply({"op": "set_node", "id": 1, "attrs": {"uuid": bad}}, "u")
            self.assertEqual(e.exception.code, 400, bad)

    def test_the_device_form_refuses_what_no_device_takes(self):
        for attrs in ({"idlepc": "60a4"}, {"idlepc": "0x; reboot"}, {"qemu_arch": "arm"}, {"qemu_nic": "ne2k"},
                      {"qemu_options": "-m 1\n-x"}, {"qemu_options": "-x" * 2100}, {"nvram": 0}, {"nvram": 70000},
                      {"serial": 17}, {"delay": -1}, {"delay": 4000}, {"qemu_version": "2.4.0"}):
            with self.assertRaises(ValueError, msg=attrs) as e:                # unl.OpError, under either import name
                self.lab.apply({"op": "set_node", "id": 1, "attrs": attrs}, "u")
            self.assertEqual(e.exception.code, 400, attrs)
        self.lab.apply({"op": "set_node", "id": 1, "attrs": {"idlepc": "", "qemu_arch": "", "qemu_nic": ""}}, "u")   # default

    def test_iol_serial_groups_follow_the_ethernet_rules(self):
        live.check_port_count(self.lab, {"op": "set_node", "id": 2, "attrs": {"serial": 14}})          # 2 + 14 = 16
        self.assertIn("0 to 14", str(self.refused({"op": "set_node", "id": 2, "attrs": {"serial": 15}})))
        live.check_port_count(self.lab, {"op": "set_node", "id": 2, "attrs": {"ethernet": 3, "serial": 13}})   # both at once:
        self.refused({"op": "set_node", "id": 2, "attrs": {"ethernet": 3, "serial": 14}})                   # each checked
        live.check_port_count(self.lab, {"op": "set_node", "id": 2, "attrs": {"ethernet": 14, "serial": 2}})   # against the
        self.refused({"op": "set_node", "id": 2, "attrs": {"ethernet": 15, "serial": 2}})                   # other's new value
        self.assertEqual(self.refused({"op": "set_node", "id": 1, "attrs": {"serial": 1}}).code, 400)  # not an IOL device
        self.assertEqual(self.refused({"op": "set_node", "id": 2, "attrs": {"serial": "x"}}).code, 400)
        for nid in (4, 5):                                   # a serial cable at either end keeps the groups
            e = self.refused({"op": "set_node", "id": nid, "attrs": {"serial": 2}})
            self.assertEqual(e.code, 409)
        live.check_port_count(self.lab, {"op": "set_node", "id": 4, "attrs": {"serial": 1}})          # unchanged: fine

    def test_a_serial_cable_after_a_group_reduction_is_refused(self):
        """Review ar22, 1: the reduction first, then a serial cable from a page that still showed the old ports."""
        self.lab.apply({"op": "set_node", "id": 2, "attrs": {"serial": 2}}, "u")       # SW: ethernet 2, serial groups 2-3
        live.check_port_count(self.lab, {"op": "serial_link", "a": {"node": 2, "iface": 2}, "b": {"node": 4, "iface": 17}})
        self.lab.apply({"op": "set_node", "id": 2, "attrs": {"serial": 0}}, "u")
        e = self.refused({"op": "serial_link", "a": {"node": 2, "iface": 2}, "b": {"node": 4, "iface": 17}})
        self.assertEqual(e.code, 409)
        self.assertIn("no serial port 2", str(e))
        self.refused({"op": "serial_link", "a": {"node": 4, "iface": 17}, "b": {"node": 2, "iface": 18}})   # either end

    def test_a_running_device_keeps_its_start_settings(self):
        for k, v in (("serial", 2), ("nvram", 256), ("idlepc", "0x1"), ("qemu_arch", "i386"), ("qemu_nic", "e1000"),
                     ("qemu_options", "-x"), ("uuid", "a8812f3e-a90d-4de3-8a5e-6e44001e35f6")):
            with self.assertRaises(fake_core.Fail, msg=k):
                live.check_running(self.lab, {"op": "set_node", "id": 1, "attrs": {k: v}}, {1})
        live.check_running(self.lab, {"op": "set_node", "id": 1, "attrs": {"delay": 5}}, {1})    # only read at a start

    def test_a_running_device_keeps_its_hardware(self):
        with self.assertRaises(fake_core.Fail):
            live.check_running(self.lab, {"op": "set_node", "id": 1, "attrs": {"ram": 1024}}, {1})
        live.check_running(self.lab, {"op": "set_node", "id": 1, "attrs": {"name": "R9"}}, {1})

    def test_a_starting_device_keeps_its_hardware_and_is_not_deleted(self):
        """Review of the C10 fix, item 4: only the slots and pins asked placement.in_flight; within a start's window a
        delete made an orphan and a changed image or port count came up unlike the lab file."""
        import placement
        with patch.object(placement, "in_flight", lambda lab_id, nid: int(nid) == 1):
            for op in ({"op": "set_node", "id": 1, "attrs": {"image": "vios-2"}}, {"op": "delete_node", "id": 1}):
                with self.assertRaises(fake_core.Fail) as e:
                    live.check_running(self.lab, op, set())
                self.assertIn("is starting", str(e.exception))
            live.check_running(self.lab, {"op": "set_node", "id": 1, "attrs": {"name": "R9"}}, set())
            live.check_running(self.lab, {"op": "delete_node", "id": 6}, set())       # not starting: as before


if __name__ == "__main__":
    unittest.main()

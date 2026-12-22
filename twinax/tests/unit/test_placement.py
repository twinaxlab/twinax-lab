import json, os, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import placement

LAB = "11111111-2222-3333-4444-555555555555"
MEMBERS = {
    "sat1": {"id": "sat1", "name": "evepro", "state": "healthy", "caps": {"kvm": True, "vpcs": True}},
    "nokvm": {"id": "nokvm", "name": "pi", "state": "healthy", "caps": {"kvm": False, "vpcs": False}},
}


class Placement(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "placement.json")
        self.store = placement.Store(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def assign(self, node, member, ntype="qemu", running=False):
        return placement.assign(self.store, LAB, node, member, ntype, running, MEMBERS.get)

    def test_missing_means_master_and_file_shape(self):
        self.assertEqual(self.store.member_of(LAB, 3), "master")
        self.assertEqual(self.store.lab(LAB), {})
        self.assign(3, "sat1")
        self.assertEqual(self.store.member_of(LAB, 3), "sat1")
        self.assertEqual(json.load(open(self.path)), {LAB: {"3": "sat1"}})     # {"<lab>": {"<node>": "<member>"}}
        self.assertEqual(placement.Store(self.path).member_of(LAB, 3), "sat1")  # survives a restart

    def test_auto_removes_the_pin_and_master_is_a_pin(self):
        self.assign(3, "sat1")
        self.assign(3, "master")                                     # an explicit pin to the master
        self.assertEqual(json.load(open(self.path)), {LAB: {"3": "master"}})
        self.assign(3, "auto")                                       # no pin: the planner chooses at start
        self.assertEqual(json.load(open(self.path)), {})
        self.assertEqual(self.store.member_of(LAB, 3), "master")

    def test_auto_entries_are_separate_and_pins_win(self):
        self.store.set_auto(LAB, [1, 2], {1: "sat1", 2: "master"})
        self.assertEqual(self.store.lab(LAB), {"1": "sat1"})         # master entries are not stored
        self.assertEqual(self.store.pins(LAB), {})
        self.assertEqual(json.load(open(self.path.replace(".json", "-auto.json"))), {LAB: {"1": "sat1"}})
        self.assign(1, "master")
        self.assertEqual(self.store.member_of(LAB, 1), "master")     # the pin over the automatic entry
        self.assertEqual(placement.Store(self.path).lab(LAB), {"1": "master"})
        self.store.set_auto(LAB, [1], {})                            # replanned: the old automatic entry goes
        self.store.drop_auto(LAB, [1])
        self.assertEqual(self.store.forget_lab(LAB), None)
        self.assertEqual((self.store.lab(LAB), placement.Store(self.path).lab(LAB)), ({}, {}))

    def test_refused_while_running(self):
        with self.assertRaises(placement.PlacementError) as e:
            self.assign(3, "sat1", running=True)
        self.assertEqual(e.exception.code, 409)
        self.assertEqual(self.store.lab(LAB), {})

    def test_unknown_member_refused(self):
        with self.assertRaises(placement.PlacementError) as e:
            self.assign(3, "ghost")
        self.assertEqual(e.exception.code, 404)

    def test_capabilities_per_node_type(self):
        self.assign(3, "sat1", "qemu")
        self.assign(4, "sat1", "vpcs")
        with self.assertRaises(placement.PlacementError) as e:
            self.assign(5, "nokvm", "qemu")
        self.assertIn("it has no KVM hardware virtualization", str(e.exception))        # plain words (full review 12-06, C14)
        with self.assertRaises(placement.PlacementError) as e:
            self.assign(6, "nokvm", "vpcs")
        self.assertIn("cannot run VPCS hosts", str(e.exception))                  # kinds in words too (review of C14, item 9)
        for t in ("iol", "dynamips", "docker"):                     # master-only in this plan
            with self.assertRaises(placement.PlacementError) as e:
                self.assign(7, "sat1", t)
            self.assertEqual(e.exception.code, 409)
        self.assign(7, "master", "iol")                              # master is always allowed

    def test_a_pin_is_refused_for_whatever_the_machine_lacks_with_the_starts_sentence(self):
        """Full review 12-06, C8: a pin asked only the type's cap; a device of several VMs pinned to an older agent was
        accepted and its start refused later. Every capability gets plain words (C14)."""
        dev = {"node": 3, "name": "vMX1", "type": "qemu", "multivm": True}
        with self.assertRaises(placement.PlacementError) as e:
            placement.assign(self.store, LAB, 3, "sat1", "qemu", False, MEMBERS.get, dev)
        self.assertEqual(e.exception.code, 409)
        self.assertIn("vMX1 cannot go to evepro, whose agent cannot run a device made of several VMs", e.exception.msg)
        self.assertNotIn("3", self.store.pins(LAB))
        placement.assign(self.store, LAB, 3, "sat1", "qemu", False, MEMBERS.get, {**dev, "multivm": False})
        self.assertEqual(self.store.pins(LAB)["3"], "sat1")
        for need in set(placement.NEEDS.values()):
            self.assertNotIn("_", placement.need_word(need))
            self.assertNotEqual(placement.need_word(need), need)

    def test_a_pin_to_this_server_is_refused_when_nothing_there_makes_the_device(self):
        """Review of the C fixes, item 6b: runtime_for answers "master" when this server's agent cannot take the device;
        that pin was stored unasked and the start then said no builder. The routes ask with `checked`: refused, said."""
        for dev in (None, {"type": "ethswitch"}, {"type": "qemu", "multivm": True}):
            with self.assertRaises(placement.PlacementError, msg=dev) as e:
                placement.assign(self.store, LAB, 3, "master", (dev or {}).get("type", "qemu"), False, MEMBERS.get, dev, checked=True)
            self.assertEqual(e.exception.code, 409)
            self.assertIn("pick another machine", e.exception.msg)
        self.assertEqual(self.store.pins(LAB), {})

    def test_device_kinds_are_said_in_words_with_no_parentheses_inside_parentheses(self):
        """Review of C14, item 9: "cannot run ethswitch devices", and "(it has no built-in switches (its agent ...))"."""
        import autoplace
        for t in placement.NEEDS:
            self.assertNotIn(t, placement.need_kind(t))
        for need in set(placement.NEEDS.values()):
            self.assertNotIn("(", placement.need_word(need))
        said = autoplace._why_not({"id": "m", "name": "m", "caps": {}}, {"type": "ethswitch"})
        self.assertIn("built-in Ethernet switches", said)

    def test_corrupt_file_reads_as_empty(self):
        open(self.path, "w").write("{not json")
        self.assertEqual(placement.Store(self.path).lab(LAB), {})

    def test_forget_lab(self):
        self.assign(3, "sat1")
        self.store.forget_lab(LAB)
        self.assertEqual(self.store.lab(LAB), {})


class OneMachine(unittest.TestCase):
    """The master's computer with its own twinax agent is one machine: the app is never shown, or asked for, a runtime."""
    HOST = {"id": "h1", "name": "twinax (twinax engine)", "state": "healthy", "caps": {"agent_port": 8492, "kvm": True, "vpcs": True}}
    MAC = {"id": "m2", "name": "member-mac", "state": "healthy", "caps": {"kvm": True}}

    def test_the_host_agent_is_found_by_what_it_reports(self):
        self.assertEqual(placement.host_agent([self.MAC, self.HOST])["id"], "h1")
        self.assertIsNone(placement.host_agent([self.MAC]))

    def test_shown_as_the_master(self):
        self.assertEqual([placement.shown(v, self.HOST) for v in ("h1", "m2", "master", "auto")], ["master", "m2", "master", "auto"])
        self.assertEqual(placement.shown("h1", None), "h1")

    def test_a_pin_to_the_masters_machine_picks_the_runtime_by_what_it_can_build(self):
        r = placement.runtime_for
        self.assertEqual(r("master", self.HOST, "qemu"), "h1")                       # twinax's agent: the device can move live
        self.assertEqual(r("master", self.HOST, "vpcs"), "h1")
        self.assertEqual(r("master", self.HOST, "iol"), "master")                    # its agent cannot: assign refuses the pin
        self.assertEqual(r("master", self.HOST, "docker"), "master")
        self.assertEqual(r("master", {**self.HOST, "state": "offline"}, "qemu"), "master")
        self.assertEqual(r("master", {**self.HOST, "caps": {"agent_port": 1}}, "qemu"), "master")
        self.assertEqual(r("master", None, "qemu"), "master")
        self.assertEqual(r("m2", self.HOST, "qemu"), "m2")
        self.assertEqual(r("auto", self.HOST, "qemu"), "auto")

    def test_a_start_on_this_server_goes_to_its_agent_or_nowhere(self):
        """EVE removal, Part 8: master_start answers this server's agent, or None (live.no_builder says why); never MASTER."""
        s = placement.master_start
        self.assertEqual(s(self.HOST, "qemu"), "h1")
        self.assertIsNone(s(self.HOST, "iol"))                                       # its agent has no IOL
        self.assertIsNone(s(self.HOST, "qemu", screen_ok=False))                     # a console it cannot serve
        self.assertIsNone(s({**self.HOST, "state": "offline"}, "qemu"))
        self.assertIsNone(s(None, "qemu"))

    def test_every_file_dynamips_keeps_is_known_in_one_list(self):
        """Full review 12-06, C17: three copies of the kept-file pattern, none with a 2600's flash0/flash1 (Dynamips
        dev_c2600.c: dev_bootflash_init(vm,"flash0") and "flash1"): its flash counted as nothing kept."""
        import re, clusterspec
        for f in ("c2600_i3_flash0", "c2600_i3_flash1", "c7200_i1_nvram", "c7200_i1_disk0", "c3725_i2_slot1", "c1700_i4_bootflash", "c3745_i5_rom"):
            self.assertTrue(re.fullmatch(clusterspec.DYN_FILE, f), f)
        self.assertTrue(re.fullmatch(clusterspec.DYN_FLASH, "c2600_i3_flash0"))
        self.assertFalse(re.fullmatch(clusterspec.DYN_FILE, "c7200_i1_log.txt"))
        here = os.path.join(os.path.dirname(__file__), "..", "..")
        for name in ("live.py", "placement.py", "snapshots.py"):
            self.assertNotIn("bootflash|", open(os.path.join(here, name)).read(), name)          # no copy of its own

    def test_a_move_to_this_server_without_eve_ng_goes_to_its_own_agent(self):
        """Full review 12-06, C1/C2: POST /lab/placement/move {"member": "master"} stopped the device for a start nothing
        could make, or ran it on the server's agent while placed on "master" (its Stop then did nothing)."""
        import types
        host = types.SimpleNamespace(id="hp", caps={"agent_port": 8492})
        ctl = types.SimpleNamespace(store=types.SimpleNamespace(all=lambda: [types.SimpleNamespace(id="m1", caps={}), host]))
        self.assertEqual(placement.move_target(ctl, "master"), "hp")
        self.assertEqual(placement.move_target(ctl, "m1"), "m1")
        ctl.store = types.SimpleNamespace(all=lambda: [])
        with self.assertRaises(placement.PlacementError) as e:
            placement.move_target(ctl, "master")
        self.assertEqual(e.exception.code, 409)

    def test_move_targets_list_the_masters_machine_once_with_its_better_offer(self):
        t = [{"member": "master", "name": "twinax (master)", "kind": "quick"}, {"member": "m3", "name": "asus", "kind": "warm"},
             {"member": "h1", "name": "twinax (twinax engine)", "kind": "live"}]
        got = placement.merge_targets(t, self.HOST, "twinax (master)")
        self.assertEqual(got, [{"member": "h1", "name": "twinax (master)", "kind": "live"}, {"member": "m3", "name": "asus", "kind": "warm"}])
        only = [{"member": "master", "name": "twinax (master)", "kind": "quick"}]
        self.assertEqual(placement.merge_targets(only, self.HOST, "twinax (master)"), only)
        self.assertEqual(placement.merge_targets(t, None, "x"), t)
        tie = [{"member": "master", "name": "a", "kind": "quick"}, {"member": "h1", "name": "b", "kind": "quick"}]
        self.assertEqual(placement.merge_targets(tie, self.HOST, "twinax")[0]["member"], "h1")


if __name__ == "__main__":
    unittest.main()

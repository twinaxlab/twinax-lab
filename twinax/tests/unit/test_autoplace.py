import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import autoplace



def plan(*a, **k):
    """Placed devices only (most tests); `skip` gives the skipped ones."""
    return autoplace.plan(*a, **k)[0]


def skip(*a, **k):
    return autoplace.plan(*a, **k)[1]

KVM = {"kvm": True, "vpcs": True}


def m(mid, free, state="healthy", caps=KVM, total=None):
    return {"id": mid, "name": mid, "state": state, "free_mb": free, "total_mb": total if total is not None else free + 1000, "caps": caps}


def d(node, ram=1024, typ="qemu", image="img", name=None):
    return {"node": node, "name": name or f"R{node}", "type": typ, "ram": ram, "image": image}


class Plan(unittest.TestCase):
    def test_this_server_itself_takes_nothing_its_agent_does(self):
        """EVE removal, Part 8: "the master" builds nothing itself; its own agent is a member like any other."""
        agent = m("here", 16000, caps={**KVM, "agent_port": 8492})
        self.assertEqual(plan([d(1), d(2, 64, typ="vpcs")], [m("master", 16000), agent]), {1: "here", 2: "here"})
        self.assertIn("no machine that is up can run", skip([d(1)], [m("master", 16000)])[1])

    def test_a_machine_that_runs_no_virtual_machine_is_not_short_of_memory(self):
        """Duet N-101: 28 GB free and no /dev/kvm was said as "needs 1.0 GB; ...", which the page read as memory."""
        said = skip([d(1)], [m("master", 16000), m("vm", 28000, caps={"vpcs": True})])[1]
        self.assertEqual(said, "no machine that is up can run QEMU devices: none has KVM hardware virtualization")
        said = skip([d(1)], [m("master", 16000), m("vm", 28000, caps={"vpcs": True}), m("full", 100)])[1]
        self.assertTrue(said.startswith("needs 1.0 GB; free now: "), said)

    def test_a_pin_to_this_server_passes_the_checks_of_its_own_agent(self):
        """Audit 12-08, M22: a pin to "this server" skipped the checks of the machine that runs it (UEFI, Open vSwitch, an
        outside network) and failed later in the start. It is checked as its own agent, and said in a sentence."""
        master = m("master", 16000)
        agent = m("here", 16000, caps={**KVM, "agent_port": 8492})
        uefi = {**d(1), "uefi": "x86_64"}
        got, why = autoplace.plan([uefi], [master, agent], pins={1: "master"})
        self.assertEqual(got, {})
        self.assertIn("pinned to master, whose agent cannot give a device its UEFI firmware", why[1])
        self.assertEqual(plan([d(1)], [master, agent], pins={1: "master"}), {1: "master"})         # what it can run: placed
        self.assertIn("where nothing builds it", skip([d(1)], [master], pins={1: "master"})[1])     # no agent on it at all

    def test_every_start_check_is_asked_before_a_machine_is_picked(self):
        """Fourth review 12-06, follow-up: the plan asked type, outside, OVS and several VMs, but not a screen console,
        day-0 files nor an IOL serial link: a device was placed on an agent whose start then refused it."""
        full = {**KVM, "iol": True, "multivm": True, "ovs": True, "iol_serial": True, "display": {"kinds": ["vnc"]},
                "day0": {"config": 1, "ways": ["disk"]}}
        for dev, cap, said in (({**d(1), "console": "vnc"}, "display", "which cannot give it a vnc console"),
                               ({**d(1), "day0": {"config": 1, "files": [{"how": "disk"}]}}, "day0",
                                "whose agent cannot give this device its day-0 files: update that machine's agent"),
                               ({**d(1, typ="iol"), "serial": True}, "iol_serial", "whose agent cannot carry a serial link")):
            old = m("old", 32000, caps={k: v for k, v in full.items() if k != cap})
            new = m("new", 8000, caps=full)
            master = m("master", 100)
            self.assertEqual(plan([dev], [master, old, new]), {1: "new"}, cap)
            self.assertIn(f"old, {said}" if cap != "display" else "old, which cannot give it a vnc console: its agent is older",
                          skip([dev], [master, old])[1], cap)
            self.assertEqual(plan([dict(dev)], [master, m("old", 32000, caps=full)]), {1: "old"}, cap)   # with it: placed

    def test_a_machine_whose_image_refused_is_said_once_with_its_image_reason(self):
        """Fifth review 12-06, item 2: a machine that can run the type but whose image refused there was also named
        "which cannot run iol devices"."""
        master = m("master", 100)
        a = {**m("a", 32000, caps={**KVM, "iol": True}), "refused": {"img": "IOU License Error"}}
        said = skip([d(1, typ="iol")], [master, a])[1]
        self.assertNotIn("cannot run iol devices", said)
        self.assertIn("not a, where its image did not run (IOU License Error)", said)

    def test_a_uefi_guest_and_a_nokia_node_go_only_where_their_start_is_taken(self):
        """Full review 12-06, C4/C5: the rule did not ask for UEFI firmware (the agent refuses a UEFI guest where it has
        none) nor for the launcher that puts a lone Nokia node's card line on QEMU (an older agent drops it)."""
        master = m("master", 100)
        fw = m("fw", 8000, caps={**KVM, "uefi": ["x86_64"]})
        nofw = m("nofw", 32000, caps={**KVM, "uefi": []})
        old = m("old", 32000)                                                   # an agent from before firmware names were rewritten
        self.assertEqual(plan([{**d(1), "uefi": "x86_64"}], [master, nofw, fw]), {1: "fw"})
        self.assertIn("nofw, which has no UEFI firmware for x86_64 devices", skip([{**d(1), "uefi": "x86_64"}], [master, nofw])[1])
        self.assertIn("old, whose agent cannot give a device its UEFI firmware", skip([{**d(1), "uefi": "x86_64"}], [master, old])[1])
        nosec = m("nosec", 32000, caps={**KVM, "uefi": ["x86_64"], "uefi_secure": []})   # review of C4, item 7
        self.assertEqual(plan([{**d(1), "uefi": "x86_64", "uefi_secure": True}], [master, nosec, {**fw, "caps": {**fw["caps"], "uefi_secure": ["x86_64"]}}]), {1: "fw"})
        self.assertIn("nosec, which has no UEFI firmware with secure boot", skip([{**d(1), "uefi": "x86_64", "uefi_secure": True}], [master, nosec])[1])
        new = m("new", 8000, caps={**KVM, "multivm": True})
        self.assertEqual(plan([{**d(2), "smbios": True}], [master, old, new]), {2: "new"})
        self.assertIn("old, whose agent cannot give a Nokia node its card line", skip([{**d(2), "smbios": True}], [master, old])[2])

    def test_a_sata_or_scsi_disk_goes_only_to_an_agent_with_its_controller(self):
        """Audit 12-13, A2-09: an agent from before the controller table gave QEMU `if=megasas`: the start failed there."""
        import autoplace, mover, caps as agentcaps, launcher
        self.assertEqual(sorted(agentcaps.DISK_CONTROLLERS), sorted(launcher.CONTROLLERS))
        master = m("master", 100)
        old = m("old", 32000)                                                   # no cap, no ctr_init: before 12-08
        mid = m("mid", 16000, caps={**KVM, "ctr_init": False})                  # 12-11 already: the table is there
        new = m("new", 8000, caps={**KVM, "disk_controllers": ["lsi", "megasas", "mptsas", "sata"]})
        self.assertEqual(plan([{**d(1), "disk_bus": ["megasas"]}], [master, old, new]), {1: "new"})
        self.assertEqual(plan([{**d(1), "disk_bus": ["megasas"]}], [master, old, mid]), {1: "mid"})
        self.assertIn("old, whose agent cannot give it a megasas disk controller", skip([{**d(1), "disk_bus": ["megasas"]}], [master, old])[1])
        self.assertEqual(mover.disk_bus({"disks": [{"if": "virtio"}, {"if": "sata"}, {"if": "ide", "cdrom": True}]}), ["sata"])

    def test_a_device_of_several_vms_goes_only_to_an_agent_that_runs_them(self):
        """Second review 12-06, item 1: the plan put a vMX on an older agent with room, whose start then refused it while
        another machine could run it."""
        vmx = {**d(1, 4096), "multivm": True}
        old, new = m("old", 32000), m("new", 8000, caps={**KVM, "multivm": True})
        self.assertEqual(plan([vmx], [m("m0", 100), old, new]), {1: "new"})
        self.assertNotIn(1, plan([vmx], [m("m0", 100), old]))
        self.assertEqual(plan([d(2)], [m("m0", 100), old]), {2: "old"})   # a plain device still goes there
        # its sentence says why, in the start check's words (third review 12-06, item 7)
        self.assertEqual(skip([vmx], [m("m0", 100), old], pins={1: "old"})[1],
                         "pinned to old, whose agent cannot run a device made of several VMs: update that machine's agent, or pick another machine")
        master = m("master", 100)
        self.assertIn("no machine that is up can run it: old, whose agent cannot run a device made of several VMs: update "
                      "that machine's agent, or pick another machine", skip([vmx], [master, old])[1])
        # the Open vSwitch sentence (fourth review 12-06, item 4)
        sw = {**d(3), "ovs": True}
        self.assertEqual(skip([sw], [m("m0", 100), old], pins={3: "old"})[3],
                         "pinned to old, which has no Open vSwitch for this device's Open vSwitch network: pick another machine")

    def test_the_master_and_its_host_agent_share_one_ram_budget(self):
        master = m("master", 3000, total=4000)
        here = m("here", 3000, caps={**KVM, "agent_port": 8492}, total=4000)
        got, skipped = autoplace.plan([d(i) for i in range(1, 6)] + [d(9, 512, typ="iol")], [master, here])
        self.assertEqual(len(got), 2)                    # 3000 - 512 reserve: two 1 GB devices on that host, not four
        self.assertEqual(sorted(skipped), [3, 4, 5, 9])  # the 1 GB qemus and the iol that no longer fit
        got = plan([d(1)], [master, here, m("s1", 8000)])
        self.assertIn(got[1], ("here", "s1"))

    def test_spreads_when_one_machine_is_too_small(self):
        # m0 has 3 GB free (minus reserve), five 1 GB devices: some must go to the other machine
        got = plan([d(i) for i in range(1, 6)], [m("m0", 3000, total=4000), m("s1", 8000)])
        self.assertEqual(sorted(got), [1, 2, 3, 4, 5])
        self.assertIn("s1", got.values())
        self.assertLessEqual(list(got.values()).count("m0"), 2)

    def test_hard_fit_never_overbooks(self):
        got = plan([d(i, 2000) for i in range(1, 5)], [m("m0", 5000, total=5000), m("s1", 5000, total=5000)])
        for mid in ("m0", "s1"):
            self.assertLessEqual(2000 * list(got.values()).count(mid), 5000 - 512)

    def test_what_does_not_fit_is_skipped_the_rest_still_starts(self):
        got, skipped = autoplace.plan([d(1, 6000, name="BigFW"), d(2, 100, typ="vpcs", name="PC1")], [m("m0", 4000), m("s1", 3000)])
        self.assertEqual(list(skipped), [1])
        self.assertIn("needs 5.9 GB", skipped[1])
        self.assertIn("s1", skipped[1])                      # says what each machine has free
        self.assertIn(2, got)                                # PC1 is placed: a partial lab is the user's call

    def test_pin_wins(self):
        got = plan([d(1), d(2)], [m("m0", 16000), m("s1", 2000)], pins={1: "s1"})
        self.assertEqual(got[1], "s1")

    def test_pin_to_unusable_is_skipped_not_moved(self):
        for state in ("offline", "unreachable", "draining", "sleeping"):
            got, skipped = autoplace.plan([d(1, name="SW"), d(2)], [m("m0", 16000), m("s1", 8000, state=state)], pins={1: "s1"})
            self.assertIn("pinned to s1", skipped[1])
            self.assertEqual(got, {2: "m0"})
        self.assertIn("no longer exists", skip([d(1)], [m("m0", 16000)], pins={1: "gone"})[1])

    def test_pin_that_does_not_fit_is_skipped_even_if_others_are_free(self):
        self.assertIn("(its pin)", skip([d(1, 4000, name="Big")], [m("m0", 16000), m("s1", 2000)], pins={1: "s1"})[1])

    def test_pins_use_ram_before_the_rest_is_placed(self):
        got = plan([d(1, 3000), d(2, 3000)], [m("m0", 4500, total=4500), m("s1", 8000)], pins={1: "m0"})
        self.assertEqual(got, {1: "m0", 2: "s1"})

    def test_capability_decides_where_a_type_can_go(self):
        members = [m("m0", 1000, total=1000, caps={**KVM, "iol": True}), m("pi", 20000, caps={"kvm": False, "vpcs": True})]
        got, skipped = autoplace.plan([d(1, 200, typ="vpcs"), d(2, 100, typ="iol"), d(3, 100, typ="docker")], members)
        self.assertEqual((got[1], got[2]), ("pi", "m0"))
        self.assertIn("no machine that is up can run", skipped[3])   # no machine has a container builder
        self.assertIn(4, skip([d(4, 4000)], members))       # qemu needs kvm: the pi cannot, m0 has no room

    def test_cached_image_wins(self):
        cached = lambda mid, image: mid == "s2"
        got = plan([d(1, 2000)], [m("m0", 1000, total=4000), m("s1", 16000), m("s2", 8000)], cached=cached)
        self.assertEqual(got[1], "s2")                       # s1 has more RAM free, but s2 already has the image

    def test_neighbours_stay_together(self):
        members = [m("m0", 4000, total=4000), m("s1", 4000, total=4000)]
        got = plan([d(1, 1000), d(2, 1000)], members, links={1: {2}, 2: {1}})
        self.assertEqual(got[1], got[2])

    def test_neighbour_already_running_pulls(self):
        members = [m("m0", 9000), m("s1", 9000)]
        got = plan([d(1, 500)], members, links={1: {7}}, placed={7: "s1"}, cached=lambda *a: True)
        self.assertEqual(got[1], "s1")

    def test_most_free_ram_wins_otherwise(self):
        got = plan([d(1, 500)], [m("s1", 5000), m("s2", 9000)], cached=lambda *a: True)
        self.assertEqual(got[1], "s2")

    def test_degraded_only_when_the_healthy_are_full(self):
        members = [m("m0", 3000, total=3000), m("s1", 16000, state="degraded")]
        self.assertEqual(plan([d(1, 1000)], members)[1], "m0")
        got = plan([d(i, 1000) for i in range(1, 5)], members)
        self.assertIn("s1", got.values())

    def test_unfit_degraded_and_offline_do_not_take_devices(self):
        self.assertIn(1, skip([d(1, 5000)], [m("m0", 2000), m("s1", 16000, state="offline")]))

    def test_deterministic(self):
        members = [m("m0", 8000), m("s1", 8000), m("s2", 8000)]
        devs = [d(i, 700) for i in range(1, 9)]
        self.assertEqual(plan(devs, members), plan(list(reversed(devs)), members))

    def test_unknown_free_ram_is_no_limit(self):
        got = plan([d(1, 99999)], [m("m0", None, total=0)])
        self.assertEqual(got, {1: "m0"})

    def test_neighbours_helper(self):
        view = {"nodes": {1: {"interfaces": {0: {"network_id": 5}}}, 2: {"interfaces": {0: {"network_id": 5}, 1: {"network_id": 6}}},
                          3: {"interfaces": {0: {"network_id": 6}}}, 4: {"interfaces": {}}}}
        self.assertEqual(autoplace.neighbours(view), {1: {2}, 2: {1, 3}, 3: {2}})

    def test_devices_on_one_nat_cloud_run_on_one_machine_or_the_rest_is_said(self):
        """Audit 12-13, E2-03: a NAT, private, TAP or UDP cloud is made on each machine on its own. R1 and R2 on Cloud9,
        room for one on each machine: they were placed apart with no message, each on its own NAT, unable to reach the other."""
        r1, r2 = {**d(1, 2048), "outside": ["nat"], "local": [2]}, {**d(2, 2048), "outside": ["nat"], "local": [1]}
        nat = {**KVM, "outside": [{"tag": "nat", "iface": "nat", "usable": True}]}
        n = lambda mid, free, **k: m(mid, free, caps={**nat, **k})
        got, skipped = autoplace.plan([r1, r2], [n("a", 3000), n("b", 3000)])
        self.assertEqual(len(got), 1)
        self.assertIn("exists on one machine only", skipped[(set([1, 2]) - set(got)).pop()])
        self.assertEqual(len(set(plan([r1, r2], [n("a", 5000), n("b", 5000)]).values())), 1)     # room: together
        got, skipped = autoplace.plan([r2], [n("a", 5000), n("b", 5000)], pins={2: "b"}, placed={1: "a"})
        self.assertEqual(got, {})
        self.assertIn("pin both to one machine", skipped[2])
        self.assertEqual(plan([r2], [n("a", 5000), n("b", 9000)], placed={1: "a"}), {2: "a"})   # follows the one running
        # this server and its own agent are one machine
        self.assertEqual(plan([r2], [n("master", 5000), n("here", 5000, agent_port=8492)], placed={1: "master"}), {2: "here"})

    def test_which_clouds_exist_on_one_machine_only(self):
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
        import outside
        for t in ("nat", "private:3", "tap:tap0", "udp:10000:192.0.2.9:10001", "pnet4"):
            self.assertTrue(outside.made_here(t), t)
        for t in ("card:eth1", "lan:192.168.1.0-24", "default", None, ""):
            self.assertFalse(outside.made_here(t), t)
        view = {"nodes": {1: {"interfaces": {0: {"network_id": 5}, 1: {"network_id": 7}}}, 2: {"interfaces": {0: {"network_id": 5}}},
                          3: {"interfaces": {0: {"network_id": 6}}}, 4: {"interfaces": {0: {"network_id": 7}}}},
                "networks": {5: {"type": "nat"}, 6: {"type": "nat"}, 7: {"type": "bridge"}}}
        self.assertEqual(outside.local_peers(view, 1), {2: ["nat"]})              # 4 shares a lab network: may be elsewhere
        self.assertEqual(outside.local_peers(view, 3), {})                        # alone on its own NAT

    def test_a_cloud_both_machines_bridge_is_one_network(self):
        """Duet's round 3, E2-N1: Cloud<N> bridged by the admins to one real network on several machines was taken for one
        each makes on its own: R2 was skipped ("exists on one machine only") where each machine had room for one."""
        rows = lambda iface: [{"tag": "pnet1", "iface": iface, "usable": True}, {"tag": "nat", "iface": "nat", "usable": True}]
        n = lambda mid, iface: m(mid, 3000, caps={**KVM, "outside": rows(iface)})
        dev = lambda i, tag, peer: {**d(i, 2048), "outside": [tag], "local": {peer: [tag]}}
        got, skipped = autoplace.plan([dev(1, "pnet1", 2), dev(2, "pnet1", 1)], [n("a", "pnet1"), n("b", "br-lab")])
        self.assertEqual((sorted(got.values()), skipped), (["a", "b"], {}))
        for case in ([n("a", "pnet1"), n("b", "private:1")], [n("a", "private:1"), n("b", "private:1")]):   # one has only its own
            got, skipped = autoplace.plan([dev(1, "pnet1", 2), dev(2, "pnet1", 1)], case)
            self.assertEqual((len(got), len(skipped)), (1, 1), case)
        got, skipped = autoplace.plan([dev(1, "nat", 2), dev(2, "nat", 1)], [n("a", "pnet1"), n("b", "pnet1")])
        self.assertEqual((len(got), len(skipped)), (1, 1))                        # the NAT is each machine's own, whatever pnet1 is


if __name__ == "__main__":
    unittest.main()


class Refused(unittest.TestCase):
    """An image that itself refused to run on a machine (an IOL licence that does not cover it) is not put there again by
    the automatic choice; every other image still is, and a pin there is still tried."""
    def test_only_that_image_on_that_machine_is_left_out(self):
        iol = {"caps": {"iol": True, "kvm": True}}
        a, b = {**m("a", 8000), **iol, "refused": {"i86bi-l2.bin": "IOU License Error: invalid license"}}, {**m("b", 4000), **iol}
        dev = lambda n, image: {"node": n, "name": f"R{n}", "type": "iol", "ram": 512, "image": image}
        small = {**m("m0", 100), **iol}
        got, skipped = autoplace.plan([dev(1, "i86bi-l2.bin"), dev(2, "i86bi-l3.bin")], [small, a, b])
        self.assertEqual((got[1], skipped), ("b", {}))                              # never where it refused
        self.assertEqual(got[2], "a")                                               # another image: the roomier machine, as always
        got, skipped = autoplace.plan([dev(1, "i86bi-l2.bin")], [small, a])
        self.assertEqual((got, skipped), ({}, {1: "needs 512 MB; free now: m0 0 MB; not a, where its image did not run (IOU License Error: invalid license)"}))
        got, skipped = autoplace.plan([dev(1, "i86bi-l2.bin")], [small, a], pins={1: "a"})
        self.assertEqual((got, skipped), ({1: "a"}, {}))                            # the user's word: tried again

"""Engine step 6 on an agent: a two-port network with both ports on this machine is carried tap to tap (agent/cable.py),
by eBPF where the machine can load the cable program, by the kernel's tc mirred otherwise, by the bridge when neither
works; the taps never leave their bridge, so a cable made, lost or taken away has no gap."""
import errno, filecmp, os, sys, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
from test_launcher import Base, LAB, VNI, vios, vpcs
import cable, launcher, net

A, B = "nt9858adcd0100", "nt9858adcd0200"


class Runner:
    def __init__(self, fail=()):
        self.cmds, self.fail = [], fail

    def __call__(self, cmd):
        self.cmds.append(list(cmd))
        return (2, "error") if any(f in " ".join(cmd) for f in self.fail) else (0, "")


class Tcx:
    """agent/tcx.py's calls, recorded in the same list as the commands: ["tcx", op, ifindex]."""
    MISSING = (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP)

    def __init__(self, cmds, err=0):
        self.cmds, self.err, self.on = cmds, err, set()

    def prog(self, op, ifindex, pin):
        self.cmds.append(["tcx", op, ifindex])
        if op == "attach":
            if self.err:
                return -1, self.err
            if ifindex in self.on:
                return -1, errno.EEXIST
            self.on.add(ifindex)
            return 0, 0
        if op == "detach":
            if ifindex not in self.on:
                return -1, errno.ENOENT
            self.on.discard(ifindex)
            return 0, 0
        return int(ifindex in self.on), 0

    def detach_all(self, ifindex, name):
        self.cmds.append(["tcx", "detach_all", ifindex, name])
        had = ifindex in self.on
        self.on.discard(ifindex)
        return int(had), 0


def port(vni=VNI, ends=2, remotes=()):
    return {"iface": 0, "mac": "", "net_vni": vni, "net_remotes": list(remotes), **({"net_ends": ends} if ends else {})}


def dev(node, **kw):
    return {"lab": LAB, "node": node, "ports": [port(**kw)]}


class Plan(unittest.TestCase):
    def test_two_ports_here_of_a_two_port_network_is_a_cable(self):
        self.assertEqual(cable.plan([dev(1), dev(2)], net.port_tap, {A, B}), {VNI: (A, B)})

    def test_everything_else_stays_on_its_bridge(self):
        self.assertEqual(cable.plan([dev(1), dev(2, remotes=["10.0.0.9"])], net.port_tap, {A, B}), {})   # one end tunnelled away
        self.assertEqual(cable.plan([dev(1, ends=3), dev(2, ends=3)], net.port_tap, {A, B}), {})           # a network of three
        self.assertEqual(cable.plan([dev(1, ends=None), dev(2, ends=None)], net.port_tap, {A, B}), {})     # a master of before: no mark
        self.assertEqual(cable.plan([dev(1), dev(2)], net.port_tap, {A}), {})                              # a tap not made yet
        self.assertEqual(cable.plan([dev(1)], net.port_tap, {A}), {})                                       # the other end elsewhere or stopped


class Install(unittest.TestCase):
    def cables(self, can, fail=(), idx=None, tcx_err=0):
        self.r = Runner(fail)
        self.idx = idx or {A: 11, B: 12}
        self.tcx = Tcx(self.r.cmds, tcx_err)
        c = cable.Cables(self.r, ifindex=lambda d: self.idx.get(d), tool="BPF", can=can, order=("ebpf", "mirred"), tcx=self.tcx)
        c.loaded = True
        return c

    def test_mirred_when_the_machine_cannot_load_the_program(self):
        c = self.cables({"ebpf": False, "mirred": True})
        self.assertEqual(c.reconcile({VNI: (A, B)}), {(A, B): "mirred"})
        self.assertIn(["tc", "filter", "add", "dev", A, "ingress", "pref", "49152", "matchall", "action", "mirred", "egress", "redirect", "dev", B], self.r.cmds)
        self.assertIn(["tc", "filter", "add", "dev", B, "ingress", "pref", "49152", "matchall", "action", "mirred", "egress", "redirect", "dev", A], self.r.cmds)
        self.assertFalse(any(c[:4] == ["ip", "link", "set", "dev"] and "nomaster" in c for c in self.r.cmds))   # the taps stay on their bridge
        self.r.cmds.clear()
        self.assertEqual(c.reconcile({VNI: (A, B)}), {(A, B): "mirred"})
        self.assertEqual(self.r.cmds, [])                                                 # nothing changed: nothing sent

    def test_ebpf_first_and_mirred_when_ebpf_fails_and_the_bridge_when_both_fail(self):
        c = self.cables({"ebpf": True, "mirred": True})
        self.assertEqual(c.reconcile({VNI: (A, B)}), {(A, B): "ebpf"})
        self.assertTrue(any(x[:4] == ["BPF", "map", "update", "pinned"] for x in self.r.cmds))
        with self.assertLogs("twinax-agent", level="WARNING"):
            c = self.cables({"ebpf": True, "mirred": True}, tcx_err=errno.EPERM)            # the program cannot go on
            self.assertEqual(c.reconcile({VNI: (A, B)}), {(A, B): "mirred"})
            c = self.cables({"ebpf": True, "mirred": True}, fail=("mirred",), tcx_err=errno.EPERM)
            self.assertEqual(c.reconcile({VNI: (A, B)}), {})                              # the bridge carries it
        self.assertEqual(sum(x == ["tc", "filter", "del", "dev", A, "ingress", "pref", "49152"] for x in self.r.cmds) >= 1, True)

    def test_half_a_cable_is_taken_back(self):
        c = self.cables({"ebpf": False, "mirred": True}, fail=(f"dev {B} ingress pref 49152 matchall",))
        self.assertEqual(c.reconcile({VNI: (A, B)}), {})
        self.assertIn(["tc", "filter", "del", "dev", A, "ingress", "pref", "49152"], self.r.cmds[self.r.cmds.index(
            ["tc", "filter", "add", "dev", A, "ingress", "pref", "49152", "matchall", "action", "mirred", "egress", "redirect", "dev", B]):])

    def test_a_cable_no_longer_wanted_or_whose_tap_was_made_again_is_redone(self):
        c = self.cables({"ebpf": False, "mirred": True})
        c.reconcile({VNI: (A, B)})
        self.r.cmds.clear()
        self.idx[B] = 99                                                                  # the device restarted: a new tap
        c.reconcile({VNI: (A, B)})
        self.assertIn(["tc", "filter", "add", "dev", B, "ingress", "pref", "49152", "matchall", "action", "mirred", "egress", "redirect", "dev", A], self.r.cmds)
        self.r.cmds.clear()
        c.reconcile({})                                                                   # a third port joined, or one end stopped
        self.assertIn(["tc", "filter", "del", "dev", A, "ingress", "pref", "49152"], self.r.cmds)
        self.assertNotIn(["tc", "filter", "del", "dev", A, "ingress", "pref", "1"], self.r.cmds)   # a link's stop is never touched
        self.assertEqual(c.state, {})

    def test_after_an_agent_restart_the_cable_of_the_last_run_is_made_again_not_doubled(self):
        c = self.cables({"ebpf": False, "mirred": True})
        c.reconcile({VNI: (A, B)})
        dels = [i for i, x in enumerate(self.r.cmds) if x == ["tc", "filter", "del", "dev", A, "ingress", "pref", "49152"]]
        adds = [i for i, x in enumerate(self.r.cmds) if x[:4] == ["tc", "filter", "add", "dev"] and x[4] == A]
        self.assertLess(dels[0], adds[0])                                                 # the old one off first: tc cannot replace it


    def test_an_ebpf_cable_goes_on_and_off_by_tcx_with_no_qdisc_in_this_order(self):
        """fixes10 review, job 2: the agent's cable added a clsact to each tap at install and deleted an empty one at
        removal (linkend._drop_empty_clsact): both are qdisc grafts, and every frame sent to the tap meanwhile was lost
        (the master's PCs, deploy1-fixes10). Now: each tap's map key, then its program by tcx; off: its program, then its
        key. No qdisc is added or deleted, and nothing is asked of tc."""
        self.r, self.idx = Runner(), {A: 11, B: 12}
        self.tcx = Tcx(self.r.cmds)
        with patch.object(cable, "tcxmod", self.tcx, create=True):          # the module default (create=True: the same
            c = cable.Cables(self.r, ifindex=self.idx.get, tool="BPF", can={"ebpf": True}, order=("ebpf",))   # test runs on
            c.loaded = c.swept = True                                       # the cable.py before, to show it fails there)
            self.assertEqual(c.reconcile({VNI: (A, B)}), {(A, B): "ebpf"})
        key = lambda i: ["hex", *cable._key(i)]
        self.assertEqual(self.r.cmds, [["BPF", "map", "update", "pinned", cable.PEERS, "key", *key(11), "value", *key(12)],
                                       ["tcx", "attach", 11],
                                       ["BPF", "map", "update", "pinned", cable.PEERS, "key", *key(12), "value", *key(11)],
                                       ["tcx", "attach", 12]])
        self.assertEqual(c.state[(A, B)]["by"], ("tcx", "tcx"))
        self.r.cmds.clear()
        c.reconcile({})
        self.assertEqual(self.r.cmds, [["tcx", "detach", 11], ["BPF", "map", "delete", "pinned", cable.PEERS, "key", *key(11)],
                                       ["tcx", "detach", 12], ["BPF", "map", "delete", "pinned", cable.PEERS, "key", *key(12)]])
        self.assertEqual(self.tcx.on, set())

    def test_a_kernel_without_tcx_uses_tc_from_then_on_and_never_deletes_a_clsact(self):
        c = self.cables({"ebpf": True, "mirred": True}, tcx_err=errno.EINVAL)              # before 6.6: no such attach type
        with self.assertLogs("twinax-agent", level="INFO") as said:
            self.assertEqual(c.reconcile({VNI: (A, B)}), {(A, B): "ebpf"})
        self.assertIn("no tcx in this kernel", said.output[0])
        self.assertEqual([x[:2] for x in self.r.cmds if x[0] == "tcx"], [["tcx", "attach"]])     # tried once, then tc for good
        for t in (A, B):
            self.assertIn(["tc", "filter", "add", "dev", t, "ingress", "pref", "49152", "bpf", "da", "pinned", cable.PROG], self.r.cmds)
        self.assertEqual(c.state[(A, B)]["by"], ("tc", "tc"))
        self.r.cmds.clear()
        c.reconcile({})
        self.assertEqual([x for x in self.r.cmds if x[0] == "tc"],
                         [["tc", "filter", "del", "dev", A, "ingress", "pref", "49152"], ["tc", "filter", "del", "dev", B, "ingress", "pref", "49152"]])
        self.assertFalse([x for x in self.r.cmds if x[0] == "tcx"])

    def test_half_a_tcx_cable_is_taken_back_by_tcx(self):
        c = self.cables({"ebpf": True}, fail=(f"key hex {' '.join(cable._key(12))}",))   # B's map key cannot be written
        c.order = ("ebpf",)
        self.assertEqual(c.reconcile({VNI: (A, B)}), {})
        self.assertIn(["tcx", "detach", 11], self.r.cmds)
        self.assertEqual(self.tcx.on, set())
        self.assertFalse([x for x in self.r.cmds if x[:2] == ["tc", "qdisc"]])


class Order(unittest.TestCase):
    def test_no_cable_way_is_on_until_its_bench(self):
        """Review 1, item 6: no bench against the bridge yet, so eBPF is off by default too; mirred lost its bench."""
        self.assertEqual(cable.ORDER, ())
        c = cable.Cables(Runner(), ifindex=lambda d: 1, tool="BPF", can={"ebpf": False, "mirred": True})
        self.assertEqual(c.mode_for(), [])                                               # the bridge, which won the bench
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write('{"order": ["mirred", "bogus"]}')
        self.assertEqual(cable.order(f.name), ("mirred",))
        self.assertEqual(cable.order("/nonexistent"), ())
        os.unlink(f.name)


class LeftOvers(unittest.TestCase):
    def test_the_first_pass_takes_off_cables_and_map_keys_this_run_does_not_want(self):
        """Review 1, item 6: a switch-off or an undo left pref-49152 filters and map keys; a container's veth made again
        then had a peer redirecting to a dead interface."""
        import tempfile, json as _json
        pin = tempfile.NamedTemporaryFile(delete=False)
        dump = _json.dumps([{"key": ["0b", "00", "00", "00"], "value": ["0c", "00", "00", "00"]},
                            {"key": ["63", "00", "00", "00"], "value": ["0b", "00", "00", "00"]}])
        cmds = []
        run = lambda cmd: (cmds.append(list(cmd)), (0, dump) if cmd[1:3] == ["-j", "map"] else (0, ""))[1]
        tcx = Tcx(cmds)
        tcx.on.add(13)                                                                # an earlier run's cable by tcx
        c = cable.Cables(run, ifindex={A: 11, B: 12, "nt9858adcd0300": 13}.get, tool="BPF", can={"ebpf": True}, order=("ebpf",), tcx=tcx)
        c.loaded = True
        old = cable.PEERS
        cable.PEERS = pin.name
        try:
            c.reconcile({VNI: (A, B)}, taps={A, B, "nt9858adcd0300"})
            self.assertIn(["tc", "filter", "del", "dev", "nt9858adcd0300", "ingress", "pref", "49152"], cmds)
            self.assertIn(["tcx", "detach_all", 13, "twinax_cable"], cmds)              # by its name: its pin may be gone
            self.assertNotIn(13, tcx.on)
            self.assertIn(["BPF", "map", "delete", "pinned", pin.name, "key", "hex", "63", "00", "00", "00"], cmds)   # ifindex 99: gone
            n = len(cmds)
            c.reconcile({VNI: (A, B)}, taps={A, B, "nt9858adcd0300"})
            self.assertEqual(cmds[n:], [])                                            # once per agent run
        finally:
            cable.PEERS = old
            os.unlink(pin.name)

    def test_with_no_way_on_even_a_wanted_pairs_old_cable_comes_off(self):
        """Review 2, finding 2: switched off (no cable.json, ORDER empty), a still-wanted pair's cable stayed, unknown to
        this run; a container's veth made anew then had its peer redirecting to a dead interface."""
        import tempfile, json as _json
        pin = tempfile.NamedTemporaryFile(delete=False)
        dump = _json.dumps([{"key": ["0b", "00", "00", "00"], "value": ["0c", "00", "00", "00"]},
                            {"key": ["0c", "00", "00", "00"], "value": ["0b", "00", "00", "00"]}])
        cmds = []
        run = lambda cmd: (cmds.append(list(cmd)), (0, dump) if cmd[1:3] == ["-j", "map"] else (0, ""))[1]
        c = cable.Cables(run, ifindex={A: 11, B: 12}.get, tool="BPF", can={"ebpf": True, "mirred": True}, order=(), tcx=Tcx(cmds))
        old = cable.PEERS
        cable.PEERS = pin.name
        try:
            self.assertEqual(c.reconcile({VNI: (A, B)}, taps={A, B}), {})
            for t in (A, B):
                self.assertIn(["tc", "filter", "del", "dev", t, "ingress", "pref", "49152"], cmds)
            for k in (["0b", "00", "00", "00"], ["0c", "00", "00", "00"]):
                self.assertIn(["BPF", "map", "delete", "pinned", pin.name, "key", "hex", *k], cmds)
        finally:
            cable.PEERS = old
            os.unlink(pin.name)

    def test_the_program_pins_its_own_maps_and_a_failure_waits_a_minute(self):
        cmds = []
        c = cable.Cables(lambda cmd: (cmds.append(list(cmd)), (1, "no"))[1], ifindex=lambda d: 5, tool="BPF", can={"ebpf": True}, order=("ebpf",),
                         tcx=Tcx(cmds))
        c.swept = True
        c.reconcile({VNI: (A, B)}, now=100.0)
        self.assertIn(["BPF", "prog", "load", cable.OBJ, cable.PROG, "type", "classifier", "pinmaps", cable.PIN + "/maps"], cmds)
        self.assertFalse(any(x[:3] == ["BPF", "map", "pin"] for x in cmds))       # never a pin by a name another program has
        n = len(cmds)
        c.reconcile({VNI: (A, B)}, now=130.0)
        self.assertEqual(cmds[n:], [])                                                # not every pass
        c.reconcile({VNI: (A, B)}, now=161.0)
        self.assertGreater(len(cmds), n)


class Probe(unittest.TestCase):
    def test_what_the_machine_can_do_is_found_by_doing_it_on_throwaway_interfaces(self):
        cable._capable.clear()
        r = Runner(fail=("prog load",))
        got = cable.capable(r, tool="BPF", obj=__file__, fresh=True)
        self.assertEqual(got, {"ebpf": False, "mirred": True})
        self.assertEqual(r.cmds[-2:], [["ip", "link", "del", "dev", "twinaxprb0"], ["ip", "link", "del", "dev", "twinaxprb1"]])
        self.assertFalse(any(net.OWNED["tap"].fullmatch(d) or net.OWNED["bridge"].fullmatch(d) for d in cable.PROBE))
        r = Runner()
        self.assertEqual(cable.capable(r, tool="BPF", obj=__file__, fresh=True), {"ebpf": True, "mirred": True})
        r = Runner()                                                                  # the probe's program goes on by tcx
        t = Tcx(r.cmds)
        self.assertEqual(cable.capable(r, tool="BPF", obj=__file__, fresh=True, tcx=t, ifindex={"twinaxprb1": 41}.get), {"ebpf": True, "mirred": True})
        self.assertIn(["tcx", "attach", 41], r.cmds)
        self.assertNotIn(["tc", "qdisc", "add", "dev", "twinaxprb1", "clsact"], r.cmds)
        r = Runner()                                                                  # a kernel without tcx: tc, as the cables
        self.assertEqual(cable.capable(r, tool="BPF", obj=__file__, fresh=True, tcx=Tcx(r.cmds, errno.EINVAL), ifindex={"twinaxprb1": 41}.get),
                         {"ebpf": True, "mirred": True})
        self.assertIn(["tc", "qdisc", "add", "dev", "twinaxprb1", "clsact"], r.cmds)
        cable._capable.clear()

    def test_the_agent_ships_the_masters_cable_program_unchanged(self):
        self.assertTrue(filecmp.cmp(os.path.join(HERE, "..", "..", "bpf", "twinax_cable.o"), cable.OBJ, shallow=False))


class InTheLauncher(Base):
    def test_two_devices_here_on_one_cable_are_carried_tap_to_tap_and_the_bridge_stays(self):
        L = self.launcher()
        r = Runner()
        # tcx: a stand-in, never the real bpf(2) (the first pass's sweep detaches by name on every twinax tap: review item 3)
        L.cables = cable.Cables(r, ifindex=lambda d: 7 if d in self.host.links else None, tool="BPF", can={"ebpf": False, "mirred": True},
                                order=("mirred",), tcx=Tcx(r.cmds))
        one, two = vios(remotes=()), {**vpcs(), "node": 1}
        one["ports"][0]["net_ends"] = 2
        two["ports"][0]["net_ends"] = 2
        L.reconcile([one, two])                                                           # started here
        L.reconcile([one, two])                                                           # both run: the cable
        self.assertEqual(L.cables.state, {("nt9858adcd0100", "nt9858adcd0200"): {"mode": "mirred", "ifs": (7, 7), "by": ("tc", "tc")}})
        self.assertIn(["ip", "link", "set", "dev", "nt9858adcd0200", "master", f"nb{VNI}"], self.host.cmds)
        L.reconcile([one])                                                                # one stops: its bridge again
        self.assertEqual(L.cables.state, {})
        self.assertTrue([c for c in r.cmds if c[0] == "tcx"])                             # the sweep went through the stand-in



class Object(unittest.TestCase):
    def test_the_shipped_object_holds_the_names_the_agent_loads_it_by(self):
        """A7: the objects kept their old map and program names after the rename (built before it): `pinmaps` would pin a
        map the agent never finds, and the cable would not come up. Both objects, and the agent's copy is the master's."""
        bpf = os.path.join(HERE, "..", "..", "bpf")
        for obj in ("twinax_cable.o", "twinax_cable_count.o"):
            with open(os.path.join(bpf, obj), "rb") as f:
                data = f.read()
            for name in (os.path.basename(cable.PEERS), cable.PROG_NAME):
                self.assertIn(name.encode() + b"\0", data, (obj, name))
        self.assertTrue(filecmp.cmp(cable.OBJ, os.path.join(bpf, "twinax_cable.o"), shallow=False))


if __name__ == "__main__":
    unittest.main()

"""One tunnel per lab network, sending to every machine on it (re-audit 12-14, E2-N4): the kernel refuses a second tunnel with
the same network id and port, so with one per machine a network on three machines reached only one other.

`Fake` is a machine whose `ip` and `bridge` answer as the kernel does (checked against it by the Kernel test, which runs the
same code on three real network namespaces and skips where unprivileged user namespaces are off)."""
import json, os, re, subprocess, sys, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = os.path.join(HERE, "..", "..", "agent")
sys.path[:0] = [HERE, os.path.join(HERE, "..", ".."), AGENT]
import net  # noqa: E402
from test_clouds import USERNS  # noqa: E402

A, B, C, D = "10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.4"
NAME = "nx5_0000"


class Fake:
    def __init__(self, links=()):
        self.links, self.vni, self.fdb, self.cmds, self.fail = {"lo", "nb5", *links}, {}, {}, [], lambda c: False

    def __call__(self, c):
        self.cmds.append(list(c))
        if self.fail(c):
            return 1, "cut"
        if c[:3] == ["ip", "-o", "link"]:
            return 0, "".join(f"{i}: {n}: <UP> mtu 1500\n" for i, n in enumerate(sorted(self.links), 1))
        if c[:5] == ["ip", "-4", "-o", "route", "get"]:
            return 0, f"{c[5]} dev eth0 src {A} uid 0\n"
        if c[:3] == ["ip", "link", "add"] and "vxlan" in c:
            vni = c[c.index("id") + 1]
            if vni in self.vni.values() or c[3] in self.links:
                return 2, "Error: A VXLAN device with the specified VNI already exists."
            self.links.add(c[3]); self.vni[c[3]] = vni
            self.fdb[c[3]] = [c[c.index("remote") + 1]] if "remote" in c else []
        if c[:3] == ["ip", "link", "del"]:
            if c[-1] not in self.links:
                return 1, "Cannot find device"
            self.links.discard(c[-1]); self.vni.pop(c[-1], None); self.fdb.pop(c[-1], None)
        if c[:2] == ["bridge", "fdb"]:
            dev = self.fdb.get(c[c.index("dev") + 1])
            if dev is None:
                return 255, "Cannot find device"
            if c[2] == "show":
                return 0, "".join(f"00:00:00:00:00:00 dst {d} self permanent\n" for d in dev)
            # as the kernel answers (measured 12-15): one that is there already, or a del of one that is not, is no error;
            # a del on a tunnel that sends to nobody is
            if c[2] == "del" and not dev:
                return 255, "RTNETLINK answers: No such file or directory"
            if (c[-1] in dev) != (c[2] == "append"):
                (dev.append if c[2] == "append" else dev.remove)(c[-1])
        return 0, ""


def port(*peers, iface=0):
    return {"iface": iface, "net_vni": 5, "net_remotes": list(peers), "net_ends": 3}


def entry(node, *ports):
    return {"lab": "9858adcd-4628-4df5-a179-9106e3c27500", "node": node, "type": "qemu", "ports": list(ports)}


class OneTunnel(unittest.TestCase):
    def setUp(self):
        self.k = Fake()
        self.n = net.Net(self.k)
        p = patch.object(net.linkend, "no_ipv6", lambda *a: True)
        p.start(); self.addCleanup(p.stop)

    def to(self):
        return {n: sorted(d) for n, d in self.k.fdb.items()}

    def test_a_network_on_three_machines_sends_to_both_others(self):
        self.assertEqual(self.n.wire(entry(1, port(B, C))), [])
        self.assertEqual(sorted(d for to in self.to().values() for d in to), [B, C])

    def test_an_older_agents_tunnels_are_replaced(self):
        self.k(["ip", "link", "add", "nx5_1234", "type", "vxlan", "id", "5", "remote", B])
        self.k(["ip", "link", "add", "nx55_1234", "type", "vxlan", "id", "55", "remote", B])
        self.assertEqual(self.n.ensure_vxlan(5, [B, C], "nb5"), [])
        self.assertEqual(self.to(), {NAME: [B, C], "nx55_1234": [B]})             # another network's is left alone

    def test_one_peer_that_cannot_be_reached_never_cuts_the_others(self):
        self.k.fail = lambda c: c[:2] == ["ip", "-4"] and c[-1] == C
        self.assertEqual(self.n.ensure_vxlan(5, [B, C], "nb5"), [C])
        self.assertEqual(self.to(), {NAME: [B]})
        self.k.fail = lambda c: False
        self.assertEqual(self.n.ensure_vxlan(5, [B, C], "nb5"), [])
        self.assertEqual(self.to(), {NAME: [B, C]})

    def test_a_device_that_names_fewer_machines_takes_none_away_until_no_device_names_it(self):
        """A live move: the source's list never holds its own target, another device of the network names it."""
        one, two = entry(1, port(B)), entry(2, port(B, C))
        for e in (two, one):
            self.n.wire(e)
        self.n.sweep({*self.n.names(one), *self.n.names(two), "nb5"}, self.n.tunnels_of([one, two]))
        self.assertEqual(self.to(), {NAME: [B, C]})
        self.n.sweep({*self.n.names(one), "nb5"}, self.n.tunnels_of([one]))
        self.assertEqual(self.to(), {NAME: [B]})

    def test_a_machine_that_could_not_be_taken_off_is_taken_off_at_the_next_pass(self):
        self.n.ensure_vxlan(5, [B, C], "nb5")
        self.k.fail = lambda c: c[:3] == ["bridge", "fdb", "del"]
        self.n.sweep({NAME, "nb5"}, {NAME: {B}})
        self.assertEqual(self.to(), {NAME: [B, C]})
        self.k.fail = lambda c: False
        self.n.sweep({NAME, "nb5"}, {NAME: {B}})
        self.assertEqual(self.to(), {NAME: [B]})
        n = len(self.k.cmds)
        self.n.sweep({NAME, "nb5"}, {NAME: {B}})
        self.assertFalse([c for c in self.k.cmds[n:] if c[0] == "bridge"])        # nothing to take off: no program started

    def test_a_tunnel_that_could_not_be_read_is_never_one_that_sends_to_nobody(self):
        """Readers 12-15, T4: one failed read at the pass that takes C off, or at the wiring after it left, and C was sent
        every frame of the network for good."""
        unread = lambda c: c[:3] == ["bridge", "fdb", "show"]
        for at in ("the sweep", "the wiring"):
            with self.subTest(at):
                self.setUp()
                self.n.ensure_vxlan(5, [B, C], "nb5")
                self.k.fail = unread
                if at == "the sweep":
                    self.n.sweep({NAME, "nb5"}, {NAME: {B}})
                else:
                    self.assertEqual(self.n.ensure_vxlan(5, [B], "nb5"), [B])      # wired again at the next pass
                self.k.fail = lambda c: False
                self.n.ensure_vxlan(5, [B], "nb5") if at == "the wiring" else None
                self.n.sweep({NAME, "nb5"}, {NAME: {B}})
                self.assertEqual(self.to(), {NAME: [B]})
        self.k.fail = unread                                                      # the relay's change: reached by the new
        self.assertFalse(self.n.set_tunnel_dst(NAME, B, "169.254.177.2"))         # address, and said to be unfinished
        self.assertEqual(self.to(), {NAME: [B, "169.254.177.2"]})

    def test_the_relay_moves_one_peer_and_leaves_the_other(self):
        relay = "169.254.177.2"
        self.n.ensure_vxlan(5, [B, C], "nb5")
        self.n.relays = {relay: B}
        self.assertTrue(self.n.set_tunnel_dst(NAME, B, relay))
        self.assertEqual(self.to(), {NAME: [C, relay]})
        self.assertEqual(self.n.ensure_vxlan(5, [B, C, D], "nb5"), [])            # another machine joins meanwhile
        self.assertEqual(self.to(), {NAME: [C, D, relay]})                        # B is not sent everything twice
        self.n.sweep({NAME, "nb5"}, {NAME: {B, C, D}})
        self.assertEqual(self.to(), {NAME: [C, D, relay]})
        self.assertTrue(self.n.set_tunnel_dst(NAME, B, B))
        self.assertEqual(self.to(), {NAME: [B, C, D]})

    def test_a_dead_relays_address_goes(self):
        self.n.ensure_vxlan(5, [B], "nb5")
        self.k.fdb[NAME].append("169.254.177.9")
        self.n.ensure_vxlan(5, [B], "nb5")                                        # the agent's start reads it
        self.n.sweep({NAME, "nb5"}, {NAME: {B}})
        self.assertEqual(self.to(), {NAME: [B]})


@unittest.skipUnless(USERNS, "needs unprivileged user namespaces")
class Kernel(unittest.TestCase):
    def test_three_real_machines(self):
        p = subprocess.run(["unshare", "-Urnm", sys.executable, "-I", os.path.join(HERE, "tunnels_netns.py"), os.path.abspath(AGENT)],
                           capture_output=True, text=True, timeout=110)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        r = json.loads(p.stdout.strip().splitlines()[-1])
        every = ["AB", "AC", "BA", "BC", "CA", "CB"]
        self.assertEqual(r["older"], [[0, 2]] * 3)                                # why: the kernel refuses the second one
        self.assertNotEqual(r["older_reach"], every)
        ready = {"got": [], "links": ["nx77_0000"], "isolated": True, "up": True, "on": True}
        for m, s in r["first"].items():
            self.assertEqual({**s, **ready, "to": sorted(r["peers"][m]), "inherit": True}, s)
        self.assertEqual(r["reach"], every)
        self.assertEqual(r["again"]["to"], sorted(r["peers"]["A"]))
        self.assertEqual((r["left"]["A"]["to"], r["left"]["B"]["to"]), ([r["peers"]["A"][0]], [r["peers"]["B"][0]]))
        self.assertEqual(r["left_reach"], ["AB", "BA"])
        for m, s in r["joined"].items():
            self.assertEqual(s["to"], sorted(r["peers"][m]))
        self.assertEqual([r["joined"][m]["inherit"] for m in "AB"], [False, False])   # a frame too big for that path is cut up
        self.assertEqual(r["joined_reach"], every)
        for k, s in enumerate(r["cut"], 1):
            self.assertEqual({**s, **ready, "to": sorted(r["peers"]["A"])}, s, f"command {k} cut")
        self.assertEqual(r["cut_reach"], every)


if __name__ == "__main__":
    unittest.main()

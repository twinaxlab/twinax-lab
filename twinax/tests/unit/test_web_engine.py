"""web.py, reviews of deploy 1: item 5b (a device an agent runs is running, with its own taps nt<node>_<n>, for the
addresses, /web/nodes and the inventory) and second pass P-19 (a network the agent carries tap to tap is held on its
bridge while a gateway or the lab browser is on it)."""
import os, shutil, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
masters = {}

fake_core = types.ModuleType("core")
fake_core.DATA = tempfile.mkdtemp()
fake_core.LABS = "/labs"
fake_core.EXTRA_ROUTES, fake_core.TICKS, fake_core.SEEN = {}, [], {}
fake_core.Fail = type("Fail", (Exception,), {"__init__": lambda s, code, msg: Exception.__init__(s, msg)})
fake_core.run = lambda *a, **k: ""
fake_core.eve = lambda *a, **k: {}
fake_core.need_lab = lambda user: user["lab"]
fake_core.lab_uuid = lambda lab, cookie: LAB
fake_core.lab_nodes = lambda lab: {"1": {"name": "PC1", "type": "vpcs"}, "2": {"name": "PC2", "type": "vpcs"}}
fake_core.lab_paths = lambda want=None: {LAB: "/x.yaml"}
fake_core.console_port_of = lambda lab, n, t=None: 32768 + 128 * int(t or 0) + int(n)
fake_core.exists = lambda d: True
fake_core.master_of = lambda d: masters.get(d)
unit_here = {"on": True}
fake_core.twinax_unit_here = lambda lab, node: unit_here["on"]


def _parse(name):                                     # core.parse_twinax_tap (tested on the real core in test_engine_routes)
    import re
    m = re.fullmatch(r"nt(?:([0-9a-f]{8})([0-9a-f]{2})([0-9a-f]{2})|(\d+)_(\d+))", name)
    return None if not m else (m.group(1), int(m.group(2), 16), int(m.group(3), 16)) if m.group(1) else (None, int(m.group(4)), int(m.group(5)))


fake_core.parse_twinax_tap = _parse
fake_core.twinax_taps = lambda lab, n, i: [f"nt{lab[:8]}{int(n):02x}{int(i):02x}", f"nt{int(n)}_{int(i)}"]
with patch.dict(sys.modules, {"core": fake_core}):
    import web


class Base(unittest.TestCase):
    def setUp(self):
        web.found.clear()
        web.gateways.clear()
        masters.clear()
        self.user = {"tenant": 1, "lab": "/x.yaml", "username": "moh"}


class BothBuilders(Base):
    def test_a_device_of_twinax_builder_is_running_and_its_own_taps_give_its_address(self):
        cl = types.ModuleType("cluster")
        cl.CTL = types.SimpleNamespace(running_remote=lambda lab: {2} if lab == LAB else set(), running_on_host=lambda lab: {2})
        web.found.update({"vunl1_1_0": {"ip": "10.77.0.1", "seen": 1}, "nt2_0": {"ip": "10.77.0.2", "seen": 1}})
        masters["nt2_0"] = "nb77"
        with patch.dict(sys.modules, {"cluster": cl}), patch.object(web, "lab_bridges", lambda lab, n: {0: "nb77"}):
            self.assertEqual(web.running_devices(1, LAB), {"2": "twinax"})               # node 1's old-builder tap counts no more
            self.assertEqual(web.addresses(self.user, "", "/x.yaml"), {"2": "10.77.0.2"})
        for tap in ("nt2_0", "nt9858adcd0200"):
            self.assertEqual(web.webgate.arp_said(f"{tap} In  ARP, Request who-has 10.77.0.1 tell 10.77.0.2, length 28", {}, 1), (tap, "10.77.0.2"))

    def test_a_switch_is_never_given_its_neighbours_address(self):
        """A24 (12-21): a layer-2 switch's ports carry its neighbours' ARP; each copy was taken as the switch's own address
        (Inventory, the Ansible file, Device web access)."""
        clock = iter([100.0, 100.003, 100.004, 102.0, 102.002, 200.0, 200.004]).__next__
        lines = ["nt9858adcd0100 In  ARP, Request who-has 10.0.0.2 tell 10.0.0.1, length 28",     # R1's own port
                 "nt9858adcd0301 In  ARP, Request who-has 10.0.0.2 tell 10.0.0.1, length 28",     # the switch forwards it
                 "nt9858adcd0302 In  ARP, Request who-has 10.0.0.2 tell 10.0.0.1, length 28",
                 "eth0 In  ARP, Request who-has 192.168.50.1 tell 192.168.50.9, length 28",       # a host outside, on a cloud
                 "nt9858adcd0303 In  ARP, Request who-has 192.168.50.1 tell 192.168.50.9, length 28",
                 "nt9858adcd0200 In  ARP, Reply 10.0.0.2 is-at 50:00:00:02:00:00, length 28",     # R2 answers on its own port
                 "nt9858adcd0302 In  ARP, Reply 10.0.0.2 is-at 50:00:00:02:00:00, length 28"]     # and the switch carries it
        web.found.clear(); getattr(web, "heard", {}).clear()
        with patch.object(web.time, "time", clock):
            web.sniff(types.SimpleNamespace(stdout=lines))
        self.assertEqual({d: v["ip"] for d, v in web.found.items()}, {"nt9858adcd0100": "10.0.0.1", "nt9858adcd0200": "10.0.0.2"})
        web.found.clear(); getattr(web, "heard", {}).clear()

    def test_twinax_names_with_the_lab_in_them_and_the_older_ones(self):
        """Gap G2: engine step 6 names a port nt<lab8><node><port>; nt<node>_<port> stays on a device started before.
        The older name carries no lab: it is this lab's port only while this lab's device runs on this machine."""
        port = lambda name: web.port_of("twinax", 1, LAB, 2, name, {1: "nb77"})
        for d in ("nt9858adcd0201", "nt2_1", "nt0123abcd0201", "nt3_1"):
            masters[d] = "nb77"
        self.assertEqual((port("nt9858adcd0201"), port("nt2_1"), port("nt0123abcd0201"), port("nt3_1"), port("vunl1_2_1")), (1, 1, None, None, None))
        masters["nt2_1"] = "nb99"                                              # another lab's bridge: another lab's device
        self.assertIsNone(port("nt2_1"))
        masters.pop("nt2_1")
        self.assertIsNone(port("nt2_1"))                                       # on no bridge, and no lab in its name
        cl = types.ModuleType("cluster")
        cl.CTL = types.SimpleNamespace(running_remote=lambda lab: {2}, running_on_host=lambda lab: {2})
        web.found.update({"nt9858adcd0200": {"ip": "10.77.0.2", "seen": 1}})
        masters["nt9858adcd0200"] = "nb77"
        with patch.dict(sys.modules, {"cluster": cl}), patch.object(web, "lab_bridges", lambda lab, n: {0: "nb77"}):
            self.assertEqual(web.addresses(self.user, "", "/x.yaml")["2"], "10.77.0.2")

    def test_a_tap_of_that_number_here_is_not_the_device_on_a_member(self):
        """fixes2 review, item 4: nt2_0 here (another lab's node 2, or a copy left) while this lab's node 2 runs on a member:
        never its address."""
        cl = types.ModuleType("cluster")
        cl.CTL = types.SimpleNamespace(running_remote=lambda lab: {2}, running_on_host=lambda lab: set())
        web.found.update({"nt2_0": {"ip": "10.99.0.2", "seen": 1}})
        masters["nt2_0"] = "nb77"
        with patch.dict(sys.modules, {"cluster": cl}), patch.object(web, "lab_bridges", lambda lab, n: {0: "nb77"}):
            self.assertEqual(web.running_devices(1, LAB), {"2": "member"})
            self.assertNotIn("2", web.addresses(self.user, "", "/x.yaml"))
        self.assertIsNone(web.port_of("member", 1, LAB, 2, "nt2_0"))
        self.assertIsNone(web.tap_of("member", 1, LAB, 2, 0))


class CableAndGateway(Base):
    """Opening a device's page holds its network on the agent's bridge first; whatever holds it (the gateway, the lab
    browser) keeps it a bridge until each has let go."""
    def setUp(self):
        super().setUp()
        self.order = []
        self.engine = types.ModuleType("engine")
        self.engine.get = lambda path: types.SimpleNamespace(tree="tree")
        self.unl = types.ModuleType("unl")
        self.unl.view = lambda tree: {"nodes": {1: {"interfaces": {0: {"network_id": 1}}}}, "networks": {1: {"type": "bridge"}}}
        self.c = types.SimpleNamespace(user=self.user, cookie="", body={"node": 1}, handler=types.SimpleNamespace(headers={}))

    def patches(self, gateway=None):
        return [patch.dict(sys.modules, {"engine": self.engine, "unl": self.unl}),
                patch.object(web, "probe", lambda ns, a, tries: (None, None)),
                patch.object(web, "diagnose", lambda *a: {"message": "no web server", "fixable": False}),
                patch.object(web, "run", lambda *a, **k: ""),
                patch.object(web.os, "listdir", lambda p: [])] + ([patch.object(web, "gateway", gateway)] if gateway else [])

    def gateway(self, br, ip, override=None, lab=None, tenant=None):
        self.order.append(("gateway", br, ip, lab, tenant))
        web.gateways[br] = {"ns": "evpgw-" + br, "host": "eg", "addrs": set(), "lab": (lab, tenant)}
        return "evpgw-" + br

    TAP = "nt" + LAB[:8] + "0100"                     # node 1, port 0, on this server's own agent

    def here(self, gateway=None):
        """Node 1 runs on this server's agent, its port 0 on the network's agent bridge nb77."""
        cl = types.ModuleType("cluster")
        cl.CTL = types.SimpleNamespace(running_remote=lambda lab: {1}, running_on_host=lambda lab: {1})
        masters[self.TAP] = "nb77"
        return self.patches(gateway) + [
            patch.dict(sys.modules, {"cluster": cl}), patch.object(web, "lab_bridges", lambda lab, n: {0: "nb77"}),
            patch.object(web, "hold_agent_nets", lambda lab, t, mine, nets, why: self.order.append(("hold", nets)) or ["nb77"]),
            patch.object(web, "unhold", lambda lab, t, brs, why: self.order.append(("unhold", brs)))]

    def test_opening_a_page_holds_the_agents_network_before_choosing_and_the_gateway_knows_its_lab(self):
        web.found[self.TAP] = {"ip": "10.77.0.1", "seen": 1}
        ps = self.here(self.gateway)
        for p in ps:
            p.start()
        try:
            r = web.web_node_open(self.c)
        finally:
            for p in ps:
                p.stop()
            web.gateways.clear()
        self.assertEqual(r["state"], "unreachable")
        self.assertEqual(self.order[0], ("hold", [1]))                                    # held before the candidates
        self.assertEqual(self.order[1], ("gateway", "nb77", "10.77.0.1", "/x.yaml", 1))   # the gateway knows its lab
        self.assertEqual(self.order[-1], ("unhold", []))                                  # the gateway is on it: kept

    def test_a_page_found_is_relayed_on_the_relays_own_port(self):
        """fixes3 review, item 2: the relay's port was overwritten by the tap-number function; every open that found a page
        ended in a TypeError (the success path was never tested: probe always answered nothing)."""
        web.found[self.TAP] = {"ip": "10.77.0.1", "seen": 1}
        relayed = []
        ps = self.here(self.gateway) + [patch.object(web, "probe", lambda ns, a, tries: ("10.77.0.1:443", "https")),
                                        patch.object(web, "open_relay", lambda c, port, *a: relayed.append(port) or {"state": "open"})]
        for p in ps:
            p.start()
        try:
            r = web.web_node_open(self.c)
        finally:
            for p in ps:
                p.stop()
            web.gateways.clear()
        self.assertEqual(r["state"], "open")
        self.assertEqual(len(relayed), 1)
        self.assertIsInstance(relayed[0], int)

    def test_a_port_on_a_cloud_of_this_machine_counts_with_the_address_set_for_it(self):
        """The review before 0.5.10: a port on a cloud sits on the cloud's bridge, not the lab's: its address was dropped here
        ("has shown no address yet"), and found on another machine."""
        web.found[self.TAP] = {"ip": "172.29.129.50", "seen": 1}
        self.unl.view = lambda tree: {"nodes": {1: {"interfaces": {0: {"network_id": 1}}}}, "networks": {1: {"type": "pnet9"}}}
        live = types.ModuleType("live"); live.outside_table = lambda lab: {"pnet9": "nat"}
        ways, real = [], web.lab_bridges
        ps = self.here() + [patch.object(web, "lab_bridges", real), patch.object(web, "lab_paths", lambda ids: {LAB: "/x.yaml"}, create=True), patch.dict(sys.modules, {"live": live}),
                            patch.object(web, "load", lambda p: {"nodes": {}, "nets": {"1": "172.29.129.9/24"}}),
                            patch.object(web, "gateway", lambda br, ip, override=None, **k: ways.append((br, ip, override)) or "ns")]
        for p in ps:
            p.start()
        try:
            masters[self.TAP] = "nc0011aabb"
            r = web.web_node_open(self.c)
            self.assertEqual(web.port_of("twinax", 1, LAB, 1, self.TAP), 0)
            masters["nt1_0"] = "nc0011aabb"
            self.assertIsNone(web.port_of("twinax", 1, LAB, 1, "nt1_0"))                 # no lab in its name: another lab's, perhaps
            self.assertEqual(web.outside_ips("/x.yaml", LAB, {1: "172.29.129.9/24"}), {"nat": "172.29.129.9/24"})
        finally:
            for p in reversed(ps):
                p.stop()
        self.assertEqual((r["state"], r["address"]), ("unreachable", "172.29.129.50"))
        self.assertEqual(ways, [("nc0011aabb", "172.29.129.50", "172.29.129.9/24")])

    def test_no_gateway_built_lets_the_bridge_go(self):
        ps = self.here()
        for p in ps:
            p.start()
        try:
            r = web.web_node_open(self.c)
        finally:
            for p in ps:
                p.stop()
        self.assertEqual(r["state"], "no-address")
        self.assertEqual(self.order, [("hold", [1]), ("unhold", ["nb77"])])

    def test_an_address_on_the_management_link_with_no_page_is_not_called_no_address(self):
        """Live 12-14 (B2:7, smoke FortiGate): the free port took 100.127.x.18 by DHCP, its page did not answer, and the
        user was told no address was seen. Now: unreachable, with that address and why."""
        free = "nt" + LAB[:8] + "0101"
        ps = self.here() + [patch.object(web.os, "listdir", lambda p: [free]),
                            patch.object(web, "port_of", lambda b, t, m, n, d, brs=None: 1 if d == free else None),
                            patch.object(web, "lab_nodes", lambda lab: {"1": {"type": "qemu"}}),
                            patch.object(web, "mgmt_link", lambda d, **k: ("evpmg-abc", "100.64.9.18")),
                            patch.object(web, "diagnose", lambda ns, a, *r: self.order.append(("diagnose", ns, a)) or {"message": "no web server", "fixable": False})]
        for p in ps:
            p.start()
        try:
            r = web.web_node_open(self.c)
        finally:
            for p in ps:
                p.stop()
        self.assertEqual((r["state"], r["address"], r["message"]), ("unreachable", "100.64.9.18", "no web server"))
        self.assertIn(("diagnose", "evpmg-abc", "100.64.9.18"), self.order)

    def test_a_port_on_its_own_management_link_is_still_the_devices_free_port(self):
        """Live 12-14 (smoke FortiGate, B2:7): the first open put port1 on its management bridge evm.. and the device took
        its address after that open's 25 s; every later open saw a port on a bridge that is not the lab's, so not this
        device's, and said "no address" for ever."""
        free = "nt" + LAB[:8] + "0100"
        masters[free] = "evmabc123"
        try:
            self.assertEqual(web.port_of("twinax", 1, LAB, 1, free, {}), 0)
            masters[free] = "nb99"                                           # another lab's bridge: still not its port
            self.assertIsNone(web.port_of("twinax", 1, LAB, 1, free, {0: "nb77"}))
        finally:
            masters.pop(free)

    def test_the_management_link_survives_a_rewire_restart_and_a_half_made_try(self):
        """Review ar16: (1) the agent's rewire takes the port off its bridge: put back while the lab has it uncabled,
        dropped once it is cabled or on another bridge; (2) a try that fails half way leaves nothing; (3) the lease file
        is kept, so after a service restart the address is known at once; (4) the card says unreachable, not no address."""
        dev, cmds = "nt" + LAB[:8] + "0100", []
        m = {"br": "evmabc123", "lab_id": LAB, "node": "1", "port": 0}
        def run(*a, **k):
            cmds.append(a)
            if a[:4] == ("ip", "link", "set", "dev"):
                masters[dev] = a[-1]
            return ""
        with patch.object(web, "run", run), patch.object(web, "lab_bridges", lambda lab, n: {}):
            self.assertTrue(web.mgmt_held(dev, m))                                       # off its bridge: put back
            self.assertEqual(masters.pop(dev), "evmabc123")
        with patch.object(web, "run", run), patch.object(web, "lab_bridges", lambda lab, n: {0: "nb77"}):
            self.assertFalse(web.mgmt_held(dev, m))                                      # cabled in the lab now: let go
        masters[dev] = "nb99"
        self.assertFalse(web.mgmt_held(dev, m))                                          # on another bridge
        masters.pop(dev)
        def fails(*a, **k):
            cmds.append(a)
            if a[:4] == ("ip", "netns", "add", "evpmg-x") or a[:3] == ("ip", "netns", "add"):
                raise web.Fail(500, "no")
            return ""
        cmds.clear()
        with patch.object(web, "run", fails), patch.object(web.linkend, "no_ipv6", lambda d: None):
            with self.assertRaises(web.Fail):
                web.mgmt_link(dev, 0)
        self.assertNotIn(dev, web.mgmts)
        dels = [c[3] for c in cmds if c[:3] == ("ip", "link", "del")]
        self.assertEqual(len(dels), 4)                                                   # before the try and after its failure
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.enterContext(patch.object(web, "WEBDIR", d))
        h = format(web.zlib.crc32(dev.encode()) & 0xFFFFFF, "06x")
        with open(f"{d}/evpmg-{h}.leases", "w") as f:         # one run out (before a restart), then the live one
            f.write(f"{int(time.time()) - 60} 00:50:01:00:01:00 100.64.9.11 * 01\n{int(time.time()) + 3600} 00:50:01:00:01:00 100.64.9.18 * 01\n")
        with patch.object(web, "run", lambda *a, **k: masters.__setitem__(dev, a[-1]) if a[:3] == ("ip", "link", "set") and a[4] == "master" else ""), \
                patch.object(web.linkend, "no_ipv6", lambda d: None):
            self.assertEqual(web.mgmt_link(dev, 1, LAB, "1", 0), ("evpmg-" + h, "100.64.9.18"))   # the lease from before
        web.mgmts.clear()
        masters.pop(dev, None)

    def test_the_address_watch_ends_at_the_stop_and_none_starts_after(self):
        """LF-11 (Duet gr reboot check, 12-14): every stop ended with systemd SIGKILLing the ARP watch."""
        class Proc:
            def __init__(self): self.alive, self.terms = True, 0
            def poll(self): return None if self.alive else 0
            def terminate(self): self.terms += 1; self.alive = False
            def wait(self, t=None): return 0
        started = []
        old = dict(web.sniffer)
        web.sniffer.update(proc=Proc(), stopping=False)
        try:
            p = web.sniffer["proc"]
            web.stop_watch()
            self.assertEqual((p.terms, web.sniffer["stopping"]), (1, True))
            with patch.object(web.subprocess, "Popen", lambda *a, **k: started.append(a)), patch.object(web.shutil, "which", lambda n: "/x"), \
                    patch.object(web, "browser_tick", lambda: None):
                web.tick()
            self.assertEqual(started, [])                                       # the watch is gone and none starts during the stop
        finally:
            web.sniffer.clear(); web.sniffer.update(old)

    def test_two_opens_at_once_make_one_management_link(self):
        """Review ar17: two opens of one device at once each removed the other's half-made link, and both failed."""
        dev, cmds = "nt" + LAB[:8] + "0102", []
        def run(*a, **k):
            cmds.append(a)
            time.sleep(0.01)
            return ""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        with patch.object(web, "run", run), patch.object(web, "WEBDIR", d), patch.object(web.linkend, "no_ipv6", lambda x: None), \
                patch.object(web, "mgmt_held", lambda dev, m: True):
            ts = [threading.Thread(target=web.mgmt_link, args=(dev, 0, LAB, "1", 2)) for _ in range(2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(sum(1 for c in cmds if c[:3] == ("ip", "link", "add") and "bridge" in c), 1)
        self.assertEqual(sum(1 for c in cmds if c[:3] == ("ip", "link", "del")), 2)        # the one clean-up before the make
        web.mgmts.pop(dev, None)

    def test_a_stopped_device_has_no_page_and_nothing_is_held(self):
        ps = self.patches()
        for p in ps:
            p.start()
        try:
            r = web.web_node_open(self.c)
        finally:
            for p in ps:
                p.stop()
        self.assertEqual(r["state"], "stopped")
        self.assertEqual((self.order, web.AGENT_HELD), ([], {}))

    def test_a_network_an_agent_carries_tap_to_tap_is_held_on_its_bridge_while_used(self):
        """Second pass P-19: the agent carries a two-port network tap to tap; a gateway (or the lab browser) joined in its
        bridge saw nothing. The network is sent without its two-port mark while held, and given back after."""
        import clusterspec
        refreshed = []
        fake_live = types.SimpleNamespace(refresh_cluster=lambda lab, t: refreshed.append(t))
        fake_engine = types.SimpleNamespace(get=lambda p: object())
        with patch.object(clusterspec, "vni", lambda lab, net: 500 + int(net)), \
                patch.object(web, "_refresh_agents", lambda lab, t: refreshed.append(("held", t))), \
                patch.dict(sys.modules, {"live": fake_live, "engine": fake_engine}):
            held = web.hold_agent_nets("/x.yaml", 1, LAB, [3, 3, 0], "web gateway")
            self.assertEqual(held, ["nb503"])
            self.assertIn((LAB, 3), clusterspec.HELD)
            self.assertEqual(refreshed, [("held", 1)])
            web.hold_agent_nets("/x.yaml", 1, LAB, [3], "lab browser")
            web.unhold("/x.yaml", 1, ["nb503"], "web gateway")
            self.assertIn((LAB, 3), clusterspec.HELD)                           # the browser still on it
            web.unhold("/x.yaml", 1, ["nb503"], "lab browser")
            self.assertNotIn((LAB, 3), clusterspec.HELD)
            self.assertEqual(refreshed[-1], 1)                                    # sent again: a cable again, in place
        self.assertEqual(web.AGENT_HELD, {})

    def test_a_dropped_gateway_lets_go_of_its_network(self):
        import clusterspec
        with patch.object(clusterspec, "vni", lambda lab, net: 500 + int(net)), \
                patch.object(web, "_refresh_agents", lambda lab, t: None), patch.object(web, "run", lambda *a, **k: ""), \
                patch.dict(sys.modules, {"live": types.SimpleNamespace(refresh_cluster=lambda lab, t: None),
                                         "engine": types.SimpleNamespace(get=lambda p: object())}):
            self.assertEqual(web.hold_agent_nets("/x.yaml", 1, LAB, [3], "web gateway"), ["nb503"])
            web.gateways["nb503"] = {"ns": "evpgw-nb503", "host": "eg", "addrs": set(), "lab": ("/x.yaml", 1)}
            web.gateway_drop("nb503")
        self.assertNotIn((LAB, 3), clusterspec.HELD)
        self.assertEqual(web.AGENT_HELD, {})


class DeclaredWebPage(unittest.TestCase):
    """B8: "Open web page" tries the port the device's type declares first (a firewall's 443, a router's WebFig on 80),
    the user's own setting still wins, and an undeclared type keeps 443 then 80."""
    def test_order(self):
        self.assertEqual(web.web_tries({}), [(443, "https"), (80, "http")])
        self.assertEqual(web.web_tries({}, {"port": 4444, "scheme": "https"}), [(4444, "https"), (443, "https"), (80, "http")])
        self.assertEqual(web.web_tries({}, {"port": 80, "scheme": "http"}), [(80, "http"), (443, "https")])
        self.assertEqual(web.web_tries({"port": "8080"}, {"port": 443, "scheme": "https"}), [(8080, "http")])
        self.assertEqual(web.web_tries({"scheme": "http"}, {"port": 443, "scheme": "https"}), [(80, "http")])
        big = {"port": 443, "scheme": "https", "also": [{"port": 8443, "scheme": "https"}]}       # BIG-IP: several NICs, or one
        self.assertEqual(web.web_tries({}, big), [(443, "https"), (8443, "https"), (80, "http")])
        self.assertEqual(web.web_tries({"port": "9443", "scheme": "https"}, big), [(9443, "https")])   # the user's port still wins

    def test_read_from_the_type(self):
        import devtypes
        store = devtypes.Store(tempfile.mkdtemp())             # the shipped type files
        et = types.ModuleType("enginetypes"); et.STORE = store
        with patch.dict(sys.modules, {"enginetypes": et}), patch.object(web, "lab_nodes", lambda lab: {"1": {"template": "pfsense"}, "2": {"template": "vpcs"}, "3": {"template": "mikrotik"}, "4": {"template": "bigip"}}):
            self.assertEqual(web.declared_web("/x.yaml", "1"), {"port": 443, "scheme": "https", "also": []})
            self.assertIsNone(web.declared_web("/x.yaml", "2"))
            self.assertEqual(web.declared_web("/x.yaml", "3"), {"port": 80, "scheme": "http", "also": []})
            self.assertIsNone(web.declared_web("/x.yaml", "9"))
            self.assertEqual(web.declared_web("/x.yaml", "4")["also"], [{"port": 8443, "scheme": "https"}])


if __name__ == "__main__":
    unittest.main()


class RelayCookies(unittest.TestCase):
    """Audit 12-13, B2-09: a device's page is on another port of this host, and a browser sends the host's cookies to
    every port: twinax's session cookie reached the device. The relay takes it out of every request, over http and
    https, and leaves the rest (the device's own cookies, bodies, a WebSocket) as they are."""
    NAMES = {"twinax_session", "unetlab_session"}

    def test_every_request_of_a_connection_loses_the_session_and_nothing_else(self):
        r = web.Requests(self.NAMES)
        body = b"Cookie: twinax_session=not-a-header"
        wire = (b"GET / HTTP/1.1\r\nHost: x\r\nCookie: twinax_session=T1; dev=1; unetlab_session=T2\r\n\r\n"
                b"POST /f HTTP/1.1\r\nContent-Length: %d\r\nCOOKIE: twinax_session=T3\r\n\r\n%s" % (len(body), body) +
                b"PUT /c HTTP/1.1\r\nTransfer-Encoding: chunked\r\nCookie: unetlab_session=T4\r\n\r\n5\r\nhello\r\n0\r\n\r\n"
                b"GET /ws HTTP/1.1\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nCookie: a=b; twinax_session=T5\r\n\r\n"
                b"\x81\x05Cookie")
        out = b"".join(r.feed(wire[i:i + 7]) for i in range(0, len(wire), 7))          # cut anywhere
        for t in (b"T1", b"T2", b"T3", b"T4", b"T5"):
            self.assertNotIn(t, out)
        self.assertIn(b"Cookie: dev=1\r\n", out)
        self.assertIn(b"\r\n\r\n" + body + b"PUT", out)                                 # the body as it was
        self.assertIn(b"5\r\nhello\r\n0\r\n\r\nGET /ws", out)
        self.assertTrue(out.endswith(b"Cookie: a=b\r\n\r\n\x81\x05Cookie"))             # after the upgrade: every byte
        self.assertNotIn(b"COOKIE", out)                                                # a line with only ours goes
        with self.assertRaises(ValueError):
            web.Requests(self.NAMES).feed(b"GET / HTTP/1.1\r\n" + b"X: y\r\n" * 20000)
        src = open(os.path.join(HERE, "..", "..", "accounts.py")).read()
        self.assertIn('COOKIE_NAMES = ("unetlab_session", "twinax_session")', src)    # the names the relay takes out

    def relay_through(self, scheme, tls=False):
        import socket, ssl, threading
        import pki
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d, True)
        got = []
        dev = socket.socket()
        dev.bind(("127.0.0.1", 0)); dev.listen(4)
        self.addCleanup(dev.close)
        if scheme == "https":
            pki.ensure_ca(d)
            c, k = pki.server_files(d, "device")
            sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); sctx.load_cert_chain(c, k)

        def device():
            s, _ = dev.accept()
            s = sctx.wrap_socket(s, server_side=True) if scheme == "https" else s
            s.settimeout(10)
            data = b""
            while b"\r\n\r\n" not in data:
                data += s.recv(4096)
            got.append(data)
            s.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            s.close()
        threading.Thread(target=device, daemon=True).start()
        front = socket.socket()
        front.bind(("127.0.0.1", 0)); front.listen(4)
        port = front.getsockname()[1]
        web.relays[port] = {"sock": front, "ns": "x", "target": dev.getsockname(), "scheme": scheme, "tls": tls, "last": 0}
        self.addCleanup(web.relay_close, port)
        web.core.SEEN["127.0.0.1"] = __import__("time").time()
        with patch.object(web, "in_ns", lambda ns, fn: fn()), patch.object(web, "_session_names", lambda: self.NAMES), \
                patch.object(web, "WEBDIR", d), patch.object(web, "_relay_tls", []):
            if scheme == "https":                    # its CA lost since: the pair it has goes on
                import pki
                pki.server_files(os.path.join(d, "relay-tls"), "twinax device page")
                for f in ("ca.pem", "ca.key"):
                    os.remove(os.path.join(d, "relay-tls", f))
            threading.Thread(target=web.relay_loop, args=(port,), daemon=True).start()
            c = socket.create_connection(("127.0.0.1", port), timeout=10)
            if scheme == "https" or tls:
                c = web.device_tls().wrap_socket(c, server_hostname=None)
            c.sendall(b"GET / HTTP/1.1\r\nHost: x\r\nCookie: twinax_session=SECRET; theirs=1\r\n\r\n")
            answer = b""
            while not answer.endswith(b"ok"):
                part = c.recv(4096)
                if not part:
                    break
                answer += part
            c.close()
        self.assertTrue(answer.endswith(b"ok"), answer)
        self.assertEqual(len(got), 1)
        self.assertNotIn(b"SECRET", got[0])
        self.assertIn(b"Cookie: theirs=1\r\n", got[0])

    def test_an_http_page_through_the_relay(self):
        self.relay_through("http")

    def test_an_https_page_through_the_relay(self):
        self.relay_through("https")

    def test_the_lab_browsers_page_is_https_over_its_plain_viewer(self):
        """Found live 12-27: its viewer draws nothing on a page that is not secure ("requires a secure connection")."""
        self.relay_through("http", tls=True)
        r = {"sock": None, "last": 0}
        with patch.dict(web.relays, {web.B_PORT: r}), patch.object(web, "browser_state", lambda: {"running": True, "memory_limit": 1}), \
                patch.object(web, "page_host", lambda c: "srv"), patch("labbrowser.present", lambda s: True), patch.object(web, "_b_paths", lambda: ("", "", "")):
            self.assertEqual(web.browser_view(None)["url"], f"https://srv:{web.B_PORT}/")
        src = open(os.path.join(HERE, "..", "..", "web.py")).read()
        self.assertNotIn('f"http://{host}:{B_PORT}', src)
        self.assertIn('"scheme": "http", "tls": True, "browser": True', src)

    def test_an_https_page_sending_both_ways_at_once_keeps_every_byte(self):
        """12-13: both ways of one TLS connection were read and written by two threads at once, which TLS does not allow:
        under load a request sometimes never reached the device. 2 MiB up then 2 MiB down (the relay waits on the device
        while it writes to it the whole time), every byte in order; each end here uses its socket one way at a time."""
        import socket, ssl, tempfile, threading, hashlib
        import pki
        d = tempfile.mkdtemp(); self.addCleanup(__import__("shutil").rmtree, d, True)
        pki.ensure_ca(d)
        c_, k_ = pki.server_files(d, "device")
        sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); sctx.load_cert_chain(c_, k_)
        dev = socket.socket(); dev.bind(("127.0.0.1", 0)); dev.listen(4); self.addCleanup(dev.close)
        up, down = bytes(range(256)) * 8192, bytes(reversed(range(256))) * 8192        # 2 MiB each
        got = {}

        def device():
            s = sctx.wrap_socket(dev.accept()[0], server_side=True)
            s.settimeout(30)
            head = b""
            while b"\r\n\r\n" not in head:
                head += s.recv(65536)
            body = head.split(b"\r\n\r\n", 1)[1]
            while len(body) < len(up):
                part = s.recv(65536)
                if not part:
                    break
                body += part
            got["dev"] = hashlib.sha256(body).hexdigest()
            s.sendall(down); s.close()
        threading.Thread(target=device, daemon=True).start()
        front = socket.socket(); front.bind(("127.0.0.1", 0)); front.listen(4)
        port = front.getsockname()[1]
        web.relays[port] = {"sock": front, "ns": "x", "target": dev.getsockname(), "scheme": "https", "last": 0}
        self.addCleanup(web.relay_close, port)
        web.core.SEEN["127.0.0.1"] = __import__("time").time()
        with patch.object(web, "in_ns", lambda ns, fn: fn()), patch.object(web, "_session_names", lambda: self.NAMES), \
                patch.object(web, "WEBDIR", d), patch.object(web, "_relay_tls", []):
            threading.Thread(target=web.relay_loop, args=(port,), daemon=True).start()
            c = web.device_tls().wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=30), server_hostname=None)
            c.sendall(b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(up))
            c.sendall(up)
            back = b""
            while len(back) < len(down):
                part = c.recv(65536)
                if not part:
                    break
                back += part
            c.close()
        self.assertEqual(back, down)
        for _ in range(100):
            if "dev" in got:
                break
            __import__("time").sleep(0.1)
        self.assertEqual(got.get("dev"), hashlib.sha256(up).hexdigest())

    def test_a_device_that_answers_and_closes_before_the_browser_read_it_all_loses_nothing(self):
        """Review of the 12-13 relay: a device that sends a big file then closes (Connection: close) faster than the
        browser reads lost what the relay still held for the browser. 8 MiB, a slow reader with a small buffer."""
        import hashlib, socket, threading, time
        dev = socket.socket(); dev.bind(("127.0.0.1", 0)); dev.listen(4); self.addCleanup(dev.close)
        body = bytes(range(256)) * 32768                                               # 8 MiB

        def device():
            s, _ = dev.accept()
            head = b""
            while b"\r\n\r\n" not in head:
                head += s.recv(4096)
            s.sendall(body); s.close()
        threading.Thread(target=device, daemon=True).start()
        front = socket.socket(); front.bind(("127.0.0.1", 0)); front.listen(4)
        port = front.getsockname()[1]
        web.relays[port] = {"sock": front, "ns": "x", "target": dev.getsockname(), "scheme": "http", "last": 0}
        self.addCleanup(web.relay_close, port)
        web.core.SEEN["127.0.0.1"] = time.time()
        with patch.object(web, "in_ns", lambda ns, fn: fn()), patch.object(web, "_session_names", lambda: self.NAMES):
            threading.Thread(target=web.relay_loop, args=(port,), daemon=True).start()
            c = socket.socket()
            c.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32768)                   # a browser that reads slowly
            c.settimeout(10)
            c.connect(("127.0.0.1", port))
            c.sendall(b"GET /big HTTP/1.0\r\nHost: x\r\n\r\n")
            time.sleep(1.5)                                                            # the device has sent all and closed
            got = b""
            while True:
                part = c.recv(16384)
                if not part:
                    break
                got += part
                time.sleep(0.002)                                                      # slow all along
            c.close()
        self.assertEqual((len(got), hashlib.sha256(got).hexdigest()), (len(body), hashlib.sha256(body).hexdigest()))

    def test_a_page_that_streams_one_way_is_not_cut_and_a_quiet_one_ends(self):
        """Review of the 12-13 fixes, item 4: each way had its own 600 s receive timeout, so a dashboard streaming to a
        browser that sent nothing was cut after 10 min. The pair ends only once neither way moved for RELAY_IDLE_S."""
        import socket, threading, time
        dev = socket.socket()
        dev.bind(("127.0.0.1", 0)); dev.listen(4)
        self.addCleanup(dev.close)

        def device():
            s, _ = dev.accept()
            data = b""
            while b"\r\n\r\n" not in data:
                data += s.recv(4096)
            for i in range(12):                       # 1.2 s of stream, the browser silent: longer than the idle limit
                s.sendall(b"x")
                time.sleep(0.1)
            time.sleep(5)                             # then quiet both ways
            s.close()
        threading.Thread(target=device, daemon=True).start()
        front = socket.socket()
        front.bind(("127.0.0.1", 0)); front.listen(4)
        port = front.getsockname()[1]
        web.relays[port] = {"sock": front, "ns": "x", "target": dev.getsockname(), "scheme": "http", "last": 0}
        self.addCleanup(web.relay_close, port)
        web.core.SEEN["127.0.0.1"] = time.time()
        with patch.object(web, "in_ns", lambda ns, fn: fn()), patch.object(web, "_session_names", lambda: self.NAMES), \
                patch.object(web, "RELAY_IDLE_S", 0.5):
            threading.Thread(target=web.relay_loop, args=(port,), daemon=True).start()
            c = socket.create_connection(("127.0.0.1", port), timeout=10)
            c.sendall(b"GET /stream HTTP/1.1\r\nHost: x\r\n\r\n")
            got, t0 = b"", time.time()
            while True:
                part = c.recv(4096)
                if not part:
                    break
                got += part
            ended = time.time() - t0
            c.close()
        self.assertEqual(got, b"x" * 12)                                  # the whole stream, never cut mid-way
        self.assertLess(ended, 4)                                         # and the quiet pair ended (not the device's close)

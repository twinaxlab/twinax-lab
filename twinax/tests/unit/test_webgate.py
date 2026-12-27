"""The web page of a device on another machine of the cluster (final audit B-31, B-19): the agent's side (agent/webgate.py)
over its own listener, and the server's (web.py) up to the bytes a browser gets."""
import http.server, os, shutil, socket, ssl, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_web_engine as E          # noqa: E402  (its stand-in core)
import pairing, pki, webgate         # noqa: E402

web, LAB = E.web, E.LAB
_core = types.ModuleType("core")
_core.__dict__.update({k: v for k, v in vars(E.fake_core).items() if not k.startswith("__")}, SENT=object(), jobs={},
                      Ctx=type("Ctx", (), {}), tool=lambda *a, **k: None, require_admin=lambda *a: None, is_admin=lambda *a: True, valid_token=lambda *a: None)
_core.__getattr__ = lambda name: (lambda *a, **k: None)
with patch.dict(sys.modules, {"core": _core}):
    import gconsole, l6g_routes      # noqa: E402
TAP0, TAP1 = "nt" + LAB[:8] + "0200", "nt" + LAB[:8] + "0201"
PKI = tempfile.mkdtemp()


def tearDownModule():
    shutil.rmtree(PKI, True)


class FakeNet:
    def __init__(self, masters): self.masters, self.have = masters, set(masters)
    def links(self): return self.have | set(self.masters.values())
    def master_of(self, d): return self.masters.get(d, "")


class Launcher:
    """Node 2 runs here: port 0 cabled (network 77 on nb77), port 1 connected to nothing."""
    def __init__(self, kind="qemu"):
        self.lock = threading.RLock()
        self.states = {(LAB, 2): {"state": "running"}, (LAB, 3): {"state": "stopped"}}
        self.want = {k: {"lab": LAB, "node": k[1], "type": kind, "ports": [{"iface": 0, "net_vni": 77}, {"iface": 1, "net_vni": None}]} for k in self.states}
        self.net = FakeNet({TAP0: "nb77", TAP1: ""})
    def entry(self, k, e): return e


class GateCase(unittest.TestCase):
    def setUp(self):
        self.l, self.cmds, self.d = Launcher(), [], tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        def run(*a, check=True, timeout=30):
            self.cmds.append(a)
            if a[:3] == ("ip", "link", "set") and "master" in a:
                self.l.net.masters[a[4] if a[3] == "dev" else a[3]] = a[-1]
            return ""
        self.t = [1000.0]
        self.g = webgate.Gate(self.l, run=run, lease_dir=self.d, run_dir=self.d, clock=lambda: self.t[0])
        self.g.WAIT_S = 0.1
        for p in (patch.object(webgate, "in_ns", lambda ns, fn: fn()), patch.object(webgate, "arp_free", lambda *a: True),
                  patch.object(webgate.os.path, "exists", lambda p, real=os.path.exists: True if p.startswith("/run/netns/") else real(p))):
            p.start(); self.addCleanup(p.stop)

    def ask(self, **k):
        return webgate.request({"lab": LAB, "node": 2, "tries": [[443, "https"], [80, "http"]], **k})


class Find(GateCase):
    def test_the_address_it_said_is_tried_on_its_own_network(self):
        self.g.seen[TAP0] = "10.0.0.5"
        with patch.object(webgate, "probe", lambda ns, a, tries: ((a, 80), "http") if ns == "evpgw-nb77" else (None, None)):
            self.assertEqual(self.g.find(self.ask())["way"], {"iface": 0, "address": "10.0.0.5", "port": 80, "scheme": "http", "mgmt": False, "host_ip": None})
            way = self.g.find(self.ask(address="10.9.9.9", host_ips={"77": "10.9.9.200/24"}))["way"]
        self.assertEqual((way["address"], way["host_ip"]), ("10.9.9.9", "10.9.9.200/24"))
        self.assertIn(("ip", "netns", "exec", "evpgw-nb77", "ip", "addr", "add", "10.0.0.254/24", "dev", "gw0"), self.cmds)
        self.assertEqual(sum(c[:3] == ("ip", "netns", "add") for c in self.cmds), 1)             # one namespace, both asks

    def test_a_free_port_gets_an_address_and_a_silent_device_a_reason(self):
        leases = os.path.join(self.d, f"dnsmasq.twinax-{webgate.mgmt_names(TAP1)['br']}.leases")
        with open(leases, "w") as f:
            f.write(f"{int(time.time()) + 3600} 00:50:01:00:02:01 100.64.9.18 * 01\n")
        with patch.object(webgate.linkend, "no_ipv6", lambda d: None), patch.object(webgate, "silence", lambda *a: "pings"):
            with patch.object(webgate, "probe", lambda ns, a, tries: ((a, 443), "https")):
                self.assertEqual(self.g.find(self.ask())["way"], {"iface": 1, "address": "100.64.9.18", "port": 443, "scheme": "https", "mgmt": True, "host_ip": None})
            with patch.object(webgate, "probe", lambda *a: (None, None)):
                self.assertEqual(self.g.find(self.ask()), {"address": "100.64.9.18", "iface": 1, "mgmt": True, "silence": "pings"})
        self.l.want[(LAB, 2)]["type"] = "iol"                                                    # never asks for DHCP on its own
        self.assertEqual(self.g.find(self.ask()), {"address": None})

    def test_a_port_on_a_cloud_is_never_taken_off_it(self):
        """Second reader 12-26, 1: a cloud's port has no network number ({"outside": tag}): it was taken for a free one, put on
        the private bridge and left dead."""
        self.l.want[(LAB, 2)]["ports"] = [{"iface": 0, "net_vni": None, "outside": "nat"}]
        self.l.net.masters = {TAP0: "nc0"}
        self.assertEqual(self.g.find(self.ask()), {"address": None})
        self.assertEqual((self.cmds, self.l.net.masters[TAP0]), ([], "nc0"))
        self.g.seen[TAP0] = "10.0.0.5"
        self.assertEqual(self.g.addrs(LAB, 2), {"0": "10.0.0.5"})
        with patch.object(webgate, "probe", lambda ns, a, tries: ((a, 443), "https") if ns == "evpgw-nc0" else (None, None)):
            way = self.g.find(self.ask())["way"]
        self.assertEqual((way["address"], way["mgmt"], self.l.net.masters[TAP0]), ("10.0.0.5", False, "nc0"))
        self.assertTrue(self.g._cabled(TAP0))
        with patch.object(webgate, "probe", lambda ns, a, tries: ((a, 443), "https")):             # the address the user set for it
            self.assertEqual(self.g.find(self.ask(outside_ips={"nat": "10.0.0.77/24"}))["way"]["host_ip"], "10.0.0.77/24")

    def test_a_network_that_cannot_be_joined_leaves_the_others_to_try(self):
        """Second reader 12-26, 2: the kernel takes no card on ovs-system: the whole search ended and left a half-made way."""
        self.l.want[(LAB, 2)]["ports"][1]["net_vni"] = 78
        self.l.net.masters = {TAP0: "ovs-system", TAP1: "nb78"}
        self.g.seen.update({TAP0: "10.0.0.5", TAP1: "10.1.0.5"})
        real = self.g.run

        def run(*a, check=True, timeout=30):
            if a[-2:] == ("master", "ovs-system"):
                raise webgate.Refused("ip: not supported", 503)
            return real(*a, check=check)
        self.g.run = run
        with patch.object(webgate, "probe", lambda ns, a, tries: ((a, 80), "http")):
            self.assertEqual(self.g.find(self.ask())["way"]["address"], "10.1.0.5")
        ns, host = webgate.gateway_names("ovs-system")
        last = [c for c in self.cmds if ns in c or host in c][-2:]
        self.assertEqual(last, [("ip", "netns", "del", ns), ("ip", "link", "del", host)])
        self.l.net.masters[TAP1] = "ovs-system"
        with self.assertRaises(webgate.Refused):                                                 # none could be joined: said
            self.g.find(self.ask())

    def test_only_a_device_that_runs_here_and_only_a_sound_request(self):
        for bad in ({"tries": [[0, "http"]]}, {"tries": [[80, "ftp"]]}, {"address": "127.0.0.1"}, {"address": "x; reboot"}, {"host_ips": {"77": "nope"}}, {"lab": "../x"}):
            with self.assertRaises(webgate.Refused) as e:
                self.ask(**bad)
            self.assertEqual(e.exception.code, 400)
        with self.assertRaises(webgate.Refused):
            self.g.find(self.ask(node=3))
        self.assertEqual(self.cmds, [])

    def test_an_unused_way_goes_a_used_one_stays(self):
        self.g.seen[TAP0] = "10.0.0.5"
        with patch.object(webgate, "probe", lambda ns, a, tries: ((a, 80), "http")), patch.object(webgate.shutil, "which", lambda n: None):
            self.g.find(self.ask())
            g = self.g.gateways["nb77"]
            g["busy"] = 1; self.t[0] += 5000; self.g.tick()
            self.assertIn("nb77", self.g.gateways)
            self.g.done(g); self.t[0] += webgate.IDLE_S + 1; self.g.tick()
            self.assertEqual(self.g.gateways, {})
            self.assertIn(("ip", "netns", "del", "evpgw-nb77"), self.cmds)
            self.g.find(self.ask()); self.l.net.masters.clear(); self.g.tick()                    # its network is gone
            self.assertEqual(self.g.gateways, {})

    def test_a_port_cabled_in_the_lab_leaves_its_management_link(self):
        with patch.object(webgate.linkend, "no_ipv6", lambda d: None), patch.object(webgate.shutil, "which", lambda n: None):
            self.g._mgmt(TAP1, 0)
            self.l.net.masters[TAP1] = ""; self.g.tick()                     # a rewire took it off: put back
            self.assertIn(TAP1, self.g.mgmts); self.assertTrue(self.l.net.masters[TAP1].startswith("evm"))
            self.l.net.masters[TAP1] = "nb78"; self.g.tick()
            self.assertEqual(self.g.mgmts, {})

    def test_what_its_devices_said_is_reported_per_port(self):
        self.g._listen(types.SimpleNamespace(stdout=[f"{TAP0} In  ARP, Request who-has 10.0.0.1 tell 10.0.0.5, length 28", "eno1 In  ARP, Request who-has 10.0.0.1 tell 10.0.0.7, length 28",
                                                     f"{TAP1} In  ARP, Request who-has 100.64.9.1 tell 100.64.9.18, length 28"], wait=lambda: 0))
        self.assertEqual(self.g.addrs(LAB, 2), {"0": "10.0.0.5"})
        self.assertEqual(self.g.addrs(LAB, 3), {})


class TheWholeWay(GateCase):
    """A browser's connection to the server's port, over the agent's real listener, to a device's real web server."""
    def device(self, tls):
        class Page(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *a): pass
            def do_GET(self):
                got.append(self.headers.get("Cookie"))
                body = b"x" * 300000
                self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        got = self.cookies = []
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
        if tls:
            cert, key = pki.server_files(PKI, "device")
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain(cert, key)
            s.socket = ctx.wrap_socket(s.socket, server_side=True)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close); self.addCleanup(s.shutdown)
        return s.server_address[1]

    def test_opened_read_and_closed(self):
        import http.client, clusterstate
        pki.ensure_ca(PKI)
        srv = pairing.master_server(PKI, lambda a: None, port=0, host="127.0.0.1", extra=self.g.routes(pairing.MASTER_CN))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        m = types.SimpleNamespace(id="m1", name="two", addr="127.0.0.1", dial="", fp="", state=next(iter(clusterstate.ANSWERS)), caps={"agent_port": srv.server_address[1]})
        ctl = types.SimpleNamespace(dir=PKI, agent_port=0, store=types.SimpleNamespace(get={"m1": m}.get), running_remote=lambda lab: {2}, running_on_host=lambda lab: set())
        cl = types.ModuleType("cluster"); cl.CTL, cl.member_of = ctl, lambda lab, n: "m1"
        holds = []
        real = socket.create_connection                       # "in the namespace", the device's address is this machine's loopback
        reach = lambda a, timeout=None, **k: real(("127.0.0.1", a[1]), timeout=timeout)
        self.g.seen[TAP0] = "10.0.0.5"
        with socket.socket() as f:
            f.bind(("127.0.0.1", 0)); free = f.getsockname()[1]
        for tls in (False, True):
            port = self.device(tls)
            c = types.SimpleNamespace(user={"tenant": 1, "lab": "/x.yaml"}, cookie="", body={"node": 2}, handler=types.SimpleNamespace(headers={"Host": "lab.example"}))
            with patch.dict(sys.modules, {"cluster": cl, "core": _core, "gconsole": gconsole, "l6g_routes": l6g_routes}), patch.object(l6g_routes, "_cluster", lambda: ctl), patch.object(gconsole, "_cluster", lambda: cl), \
                    patch.object(l6g_routes, "Fail", web.Fail), patch.object(webgate.socket, "create_connection", lambda a, *r, **k: reach(a, **k) if a[0] == "10.0.0.5" else real(a, *r, **k)), \
                    patch.object(web, "web_tries", lambda *a: [(port, "https" if tls else "http")]), patch.object(web, "node_nets", lambda *a: [1]), \
                    patch.object(web, "console_port_of", lambda *a: free - 10000), patch.object(web, "declared_web", lambda *a: None), \
                    patch.object(web, "hold_agent_nets", lambda lab, t, mine, nets, why, member=None: holds.append(("hold", why, member)) or ["nb77"]), \
                    patch.object(web, "unhold", lambda lab, t, brs, why: holds.append(("unhold", why, brs))), patch.dict(web.core.SEEN, {"127.0.0.1": time.time()}):
                r = web.web_node_open(c)
                self.assertEqual((r["state"], r["address"]), ("ready", "10.0.0.5"), r)
                self.assertEqual(r["url"], f"{'https' if tls else 'http'}://lab.example:{free}/")
                h = http.client.HTTPSConnection("127.0.0.1", free, timeout=10, context=ssl._create_unverified_context()) if tls else http.client.HTTPConnection("127.0.0.1", free, timeout=10)
                for _ in range(3):                                          # several requests of one connection
                    h.request("GET", "/", headers={"Cookie": "twinax_session=T1; dev=1"})
                    self.assertEqual(len(h.getresponse().read()), 300000)
                self.assertEqual(set(self.cookies), {"dev=1"})
                self.assertEqual(web.web_node_open(c)["state"], "ready")    # asked again: the same one, its networks still held
                self.assertEqual([x for x in holds if x[0] == "unhold"], [])
                self.assertEqual(self.g.gateways["nb77"]["busy"], 1)
                h.close()
                end = time.time() + 5
                while self.g.gateways["nb77"]["busy"] and time.time() < end:
                    time.sleep(0.02)
                self.assertEqual(self.g.gateways["nb77"]["busy"], 0)
                web.relay_close(free)
                self.assertEqual(holds[-1], ("unhold", f"web page {free}", ["nb77"]))
                holds.clear()

    def test_said_as_it_is_when_it_does_not_answer(self):
        cl = types.ModuleType("cluster"); cl.member_of = lambda lab, n: "m1"
        cl.CTL = types.SimpleNamespace(running_remote=lambda lab: {2}, running_on_host=lambda lab: set(), traffic_rows=lambda lab: {"2": {"addrs": {"0": "10.0.0.5"}}})
        said, gone = [{"address": "10.0.0.5", "iface": 0, "mgmt": False, "silence": "nobody"}, {"address": None}], []
        c = types.SimpleNamespace(user={"tenant": 1, "lab": "/x.yaml"}, cookie="", body={"node": 2}, handler=types.SimpleNamespace(headers={}))
        with patch.dict(sys.modules, {"cluster": cl, "core": _core, "gconsole": gconsole, "l6g_routes": l6g_routes}), patch.object(l6g_routes, "member_call", lambda *a, **k: said.pop(0)), patch.object(web, "node_nets", lambda *a: []), \
                patch.object(web, "hold_agent_nets", lambda *a: ["nb77"]), patch.object(web, "unhold", lambda *a: gone.append(a[2])), patch.object(web, "declared_web", lambda *a: None):
            r = web.web_node_open(c)
            self.assertEqual(r["state"], "unreachable"); self.assertIn("does not answer at 10.0.0.5", r["message"])
            self.assertEqual(web.web_node_open(c)["state"], "no-address")
            self.assertEqual(gone, [["nb77"], ["nb77"]])
            self.assertEqual(web.addresses(c.user, "", "/x.yaml"), {"2": "10.0.0.5"})
            row = next(n for n in web.web_nodes(c) if n["node"] == 2)
            self.assertEqual((row["address"], row["source"]), ("10.0.0.5", "discovered"))
        web.problems.clear()


class WhichAgent(unittest.TestCase):
    def test_a_member_opens_pages_the_agent_beside_the_server_does_not(self):
        """web.py does it on the server's own machine: a second one there would take its ways down at every start."""
        import twinax_agent as A
        for port, made in ((pairing.PORT, True), (8492, False)):
            a = A.Agent.__new__(A.Agent)
            a.launcher, a.gate, a.syncer = types.SimpleNamespace(), None, None
            stop = type("Stop", (Exception,), {})
            def serve(): raise stop
            a.serve_master = serve
            cleaned = []
            with patch.object(pairing, "LISTEN", port), patch.object(webgate, "clean", lambda *k: cleaned.append(1)), patch.object(webgate.Gate, "run_forever", lambda s: None):
                with self.assertRaises(stop):
                    a.forever()
            self.assertEqual((a.gate is not None, bool(cleaned)), (made, made))


if __name__ == "__main__":
    unittest.main()

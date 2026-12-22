"""Engine step 6: a port of a device on another machine is captured from the master's browser. The agent runs tcpdump
(master certificate only, a running device's own port only) and streams the pcap; the master relays it into its
capture list, to /capture/live or to termshark behind the same ticket and Origin checks as /term."""
import importlib.util, io, json, os, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ["TWINAX_CLUSTER_TEST"] = "1"                                        # cluster.py without starting the service's cluster
import capture as capmod
import pairing
from test_launcher import Base, LAB, vios

PCAP = b"\xd4\xc3\xb2\xa1" + b"\x00" * 20 + b"packet-bytes" * 100


class Request(unittest.TestCase):
    def test_limits_and_sentences(self):
        r = capmod.request({"lab": LAB, "node": 2, "iface": 0, "packets": 100, "filter": "icmp"})
        self.assertEqual(r, {"lab": LAB, "node": 2, "iface": 0, "seconds": 300, "packets": 100, "filter": "icmp"})
        self.assertEqual(capmod.argv("nt9858adcd0200", 10, 100, "icmp"),
                         ["timeout", "10", "tcpdump", "-i", "nt9858adcd0200", "-U", "-n", "-c", "100", "-w", "-", "--", "icmp"])
        self.assertNotIn("-c", capmod.argv("t", 10))
        for body, words in (({"lab": "x", "node": 1, "iface": 0}, "bad lab id"), ({"lab": LAB, "node": "a", "iface": 0}, "numbers"),
                            ({"lab": LAB, "node": 1, "iface": 0, "filter": "a;b"}, "not allowed"),
                            ({"lab": LAB, "node": 1, "iface": 0, "seconds": 99999}, "between 0 and 3600"),
                            # review 1, item 4: a filter word that tcpdump would take as an option (-w writes a file as root)
                            ({"lab": LAB, "node": 1, "iface": 0, "filter": "-w /x"}, "not allowed"),
                            ({"lab": LAB, "node": 1, "iface": 0, "filter": "icmp -Z root"}, "not allowed")):
            with self.assertRaises(capmod.Refused) as e:
                capmod.request(body)
            self.assertIn(words, str(e.exception))

    def test_a_relay_copies_until_the_end_and_stops_when_asked(self):
        sink = io.BytesIO()
        sink.close = lambda: None
        closed = []
        rel = capmod.Relay(io.BytesIO(PCAP), sink, close=lambda: closed.append(1))
        rel.wait(2)
        self.assertEqual((sink.getvalue(), rel.poll(), rel.bytes), (PCAP, 0, len(PCAP)))
        self.assertTrue(closed)
        r, w = os.pipe()                                                      # a stream that never ends by itself
        rel = capmod.Relay(os.fdopen(r, "rb", buffering=0), io.BytesIO(), close=lambda: os.close(w))
        self.assertIsNone(rel.poll())
        rel.send_signal()                                                     # the capture's stop: the connection is closed
        rel.wait(2)
        self.assertEqual(rel.poll(), 0)


class Handler:
    """Enough of BaseHTTPRequestHandler for a streaming route."""
    def __init__(self):
        self.out, self.code, self.headers, self.replied = io.BytesIO(), None, {}, None
        self.wfile = self.out
        self.connection = types.SimpleNamespace(settimeout=lambda t: None)

    def _reply(self, code, obj):
        self.replied = (code, obj)

    def send_response(self, code):
        self.code = code

    def send_header(self, k, v):
        self.headers[k] = v

    def end_headers(self):
        pass


class Proc:
    def __init__(self, argv, **kw):
        self.argv, self.stdout, self.killed, self.terminated = argv, io.BytesIO(PCAP), False, False

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0


class AgentRoute(unittest.TestCase):
    def setUp(self):
        self.started = []
        self.route = pairing.capture_route(self.find, popen=lambda argv, **kw: self.started.append(Proc(argv)) or self.started[-1])
        p = patch.object(capmod, "filter_ok", lambda flt, run=None: flt != "bad filter")
        p.start()
        self.addCleanup(p.stop)

    def find(self, req):
        if req["node"] == 9:
            raise capmod.Refused("that device is not running on this machine", 409)
        return "nt9858adcd0200"

    def test_the_master_gets_the_pcap_as_tcpdump_writes_it(self):
        h = Handler()
        self.route({"lab": LAB, "node": 2, "iface": 0, "seconds": 10, "packets": 100}, pairing.MASTER_CN, h)
        self.assertEqual((h.code, h.headers["Content-Type"], h.out.getvalue()), (200, "application/vnd.tcpdump.pcap", PCAP))
        self.assertEqual(h.headers["X-Twinax-Dev"], "nt9858adcd0200")             # the master lists the port under its real name
        self.assertEqual(self.started[0].argv[:8], ["timeout", "10", "tcpdump", "-i", "nt9858adcd0200", "-U", "-n", "-c"])
        self.assertTrue(self.started[0].terminated)                            # TERM: `timeout` hands it to tcpdump
        self.assertFalse(self.started[0].killed)                               # (a KILL of `timeout` left tcpdump running)
        self.assertTrue(self.started[0].stdout.closed)

    def test_only_the_master_and_only_a_running_devices_port(self):
        for body, cn, want in (({"lab": LAB, "node": 2, "iface": 0}, "member-x", 403), ({"lab": LAB, "node": 9, "iface": 0}, pairing.MASTER_CN, 409),
                               ({"lab": LAB, "node": 2, "iface": 0, "filter": "bad filter"}, pairing.MASTER_CN, 400)):
            h = Handler()
            self.route(body, cn, h)
            self.assertEqual(h.replied[0], want)
        self.assertEqual(self.started, [])

    def test_the_route_is_on_the_master_listener_only_when_asked(self):
        with tempfile.TemporaryDirectory() as d, patch.object(pairing, "_serve", lambda d, port, host, routes, client_ca=None: routes):
            self.assertNotIn(("POST", "/capture"), pairing.master_server(d, lambda a: None))
            self.assertTrue(pairing.master_server(d, lambda a: None, capture=self.find)[("POST", "/capture")].stream)


class Stream(unittest.TestCase):
    def test_the_read_timeout_is_set_before_the_answer_and_close_ends_a_quiet_stream(self):
        """Review 1, item 7: with `Connection: close` the response took the socket, the 4 s connect timeout stayed (a quiet
        capture ended after 4 s) and close() did nothing (a stop did not stop it)."""
        seen = []
        raw = types.SimpleNamespace(settimeout=lambda t: seen.append(("timeout", t)), shutdown=lambda how: seen.append(("shutdown", how)))
        conn = types.SimpleNamespace(sock=raw, request=lambda *a, **k: seen.append(("request",)),
                                     getresponse=lambda: (seen.append(("answer",)), setattr(conn, "sock", None), "resp")[2],
                                     close=lambda: seen.append(("close",)))
        s = pairing.Session.__new__(pairing.Session)
        s.c = conn
        self.assertEqual(s.stream("/capture", {}, read_timeout=330), "resp")
        self.assertLess(seen.index(("timeout", 330)), seen.index(("answer",)))
        s.close()
        self.assertIn(("shutdown", __import__("socket").SHUT_RDWR), seen)

    def test_ending_a_capture_terminates_before_it_kills(self):
        p = Proc([])
        capmod.end(p)
        self.assertEqual((p.terminated, p.killed, p.stdout.closed), (True, False, True))


class LauncherPort(Base):
    def test_only_a_running_devices_own_port_on_its_own_interface(self):
        L = self.launcher()
        with self.assertRaises(capmod.Refused):
            L.capture_dev(LAB, 2, 0)                                           # not running here
        L.reconcile([vios()])
        self.assertEqual(L.capture_dev(LAB, 2, 0), "nt9858adcd0200")
        with self.assertRaises(capmod.Refused) as e:
            L.capture_dev(LAB, 2, 7)
        self.assertEqual(e.exception.code, 404)
        L.legacy[(LAB, 2)] = True                                              # a device still on the old names
        self.host.links.add("nt2_0")
        self.assertEqual(L.capture_dev(LAB, 2, 0), "nt2_0")


class FakeSession:
    def __init__(self, status=200, body=PCAP, fp="pinned", headers=None):
        self.status, self.body, self.fp, self.closed, self.asked, self.headers = status, body, fp, False, None, headers

    def __call__(self, ip, port, timeout, client=None):
        self.ip = ip
        return self

    def stream(self, path, body, read_timeout=None):
        self.asked = (path, body)
        r = types.SimpleNamespace(status=self.status, read=io.BytesIO(self.body).read, read1=io.BytesIO(self.body).read1)
        if self.headers is not None:                                          # an agent from this part on names the port
            r.getheader = lambda k, d=None: self.headers.get(k, d)
        return r

    def close(self):
        self.closed = True


class MasterSide(unittest.TestCase):
    def call(self, sess, mid="sat1"):
        import cluster
        c = types.SimpleNamespace(store=types.SimpleNamespace(get=lambda m: types.SimpleNamespace(name="member-mac", dial="", addr="10.0.0.5", caps={}, fp="pinned") if m == "sat1" else None),
                                  dir="/x", agent_port=8491)
        with patch.object(cluster.pki, "server_files", lambda d: ("c", "k")):
            return cluster.Controller.capture_stream(c, mid, {"lab": LAB, "node": 2, "iface": 0, "seconds": 10}, session=sess)

    def test_the_master_asks_the_members_agent_on_the_pinned_connection(self):
        s = FakeSession()
        sess, resp = self.call(s)
        self.assertEqual((s.ip, s.asked[0], s.asked[1]["node"]), ("10.0.0.5", "/capture", 2))
        self.assertEqual(resp.read(), PCAP)

    def test_what_the_agent_says_no_to_is_its_sentence(self):
        s = FakeSession(status=409, body=json.dumps({"error": "that device is not running on this machine"}).encode())
        with self.assertRaises(capmod.Refused) as e:
            self.call(s)
        self.assertEqual((e.exception.code, str(e.exception), s.closed), (409, "that device is not running on this machine", True))
        with self.assertRaises(capmod.Refused) as e:
            self.call(FakeSession(fp="someone-else"))
        self.assertIn("certificate", str(e.exception))
        with self.assertRaises(capmod.Refused):
            self.call(FakeSession(), mid="gone")

    def test_an_agent_without_the_capture_route_is_named_as_older(self):
        """Merge review of part 6, item 3: an agent from before live captures answers 404 {"error": "unknown"} (a route it
        does not have). Before, the user read "unknown"."""
        s = FakeSession(status=404, body=json.dumps({"error": "unknown"}).encode())
        with self.assertRaises(capmod.Refused) as e:
            self.call(s)
        self.assertEqual((e.exception.code, str(e.exception), s.closed),
                         (409, "the agent on member-mac is older than live captures: update that machine's agent", True))
        with self.assertRaises(capmod.Refused) as e:                          # the agent's own 404 sentence stays its own
            self.call(FakeSession(status=404, body=json.dumps({"error": "node 2 has no interface 7"}).encode()))
        self.assertEqual((e.exception.code, str(e.exception)), (404, "node 2 has no interface 7"))

    def test_a_capture_of_a_member_device_lands_in_the_masters_list_with_its_limits(self):
        core = load_core()
        tmp = tempfile.mkdtemp()
        s = FakeSession()
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(capture_stream=lambda mid, req: (s, s.stream("/capture", req))))
        with patch.object(core, "CAPDIR", tmp), patch.dict(sys.modules, {"cluster": cl}):
            got = core.capture_remote("sat1", LAB, 2, 0, {"username": "u"}, {"packets": 50, "seconds": 20}, link="l2-0")
            core.captures[got["id"]]["proc"].wait(2)
            [c] = [c for c in core.capture_list() if c["id"] == got["id"]]
        self.assertEqual((c["packets"], c["link"], c["lab"], c["running"], c["bytes"]), (50, "l2-0", LAB, False, len(PCAP)))
        self.assertEqual(open(core.captures[got["id"]]["file"], "rb").read(), PCAP)
        self.assertEqual((s.asked[1]["packets"], s.asked[1]["seconds"]), (50, 20))


def load_core():
    spec = importlib.util.spec_from_file_location("core_remote_capture_test", os.path.join(HERE, "..", "..", "core.py"))
    core = importlib.util.module_from_spec(spec)
    with patch("os.makedirs"):
        spec.loader.exec_module(core)
    return core


class RecordingMark(unittest.TestCase):
    """Merge review of part 6, item 2: a capture of a device on an agent (the master's own included) was stored as
    "<member>:nt<lab8>.." and lab_view compared that with the local tap, so the port never showed "recording". It is
    matched on lab, node and port now, and listed under the name the agent captures on (a device still on the old names)."""

    def setUp(self):
        self.core = core = load_core()
        self.tmp = tempfile.mkdtemp()
        open(os.path.join(self.tmp, "x.yaml"), "w").close()
        view = {"id": LAB, "networks": {1: {"name": "Net", "type": "bridge"}},
                "nodes": {2: {"name": "R2", "template": "vios", "interfaces": {0: {"type": "ethernet", "network_id": 1}, 1: {"type": "ethernet", "network_id": 1}}}}}
        lab = types.SimpleNamespace(snapshot=lambda: {"lab": view})
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(is_running_remote=lambda l, n: True,
                                                             capture_stream=lambda mid, req: (self.s, self.s.stream("/capture", req))),
                                   member_of=lambda l, n: "sat1")
        mods = {"engine": types.SimpleNamespace(get=lambda path: lab), "cluster": cl,
                "live": types.SimpleNamespace(iface_names=lambda L, nid, user, cookie: {0: "Gi0/0", 1: "Gi0/1"}, _remote_rows=lambda L: {})}
        here = {"nt2_0", "nt2_1"}                                             # started before step 6: the old names
        for p in (patch.dict(sys.modules, mods), patch.object(core, "CAPDIR", self.tmp), patch.object(core, "LABS", self.tmp),
                  patch.object(core, "need_lab", lambda u: "/x.yaml"),
                  patch.object(core, "lab_paths", lambda *a: {}), patch.object(core, "link_runtime", lambda v, l: {}),
                  patch.object(core, "_remote_node", lambda l, n: (cl, {"host": "10.0.0.1", "port": 32769, "name": "server-1", "reason": None})),
                  patch.object(core, "twinax_unit_here", lambda l, n: True), patch.object(core, "exists", lambda d: d in here),
                  patch.object(core, "is_up", lambda d: True), patch.object(core, "master_of", lambda d: None),
                  patch.object(core, "read_quality", lambda d: None), patch.object(core, "timer_view", lambda t: None)):
            p.start()
            self.addCleanup(p.stop)

    def marks(self):
        return {l["iface"]: l["capturing"] for l in self.core.lab_view({"tenant": 0, "username": "u"}, "")["links"]}

    def test_a_port_of_a_device_on_the_masters_own_agent_shows_recording(self):
        self.s = FakeSession(headers={"X-Twinax-Dev": "nt2_0"})
        r, w = os.pipe()                                                      # a capture that runs until it is stopped
        self.s.stream = lambda path, body, read_timeout=None: types.SimpleNamespace(status=200, read=os.fdopen(r, "rb", buffering=0).read,
                                                                                     getheader=lambda k, d=None: {"X-Twinax-Dev": "nt2_0"}.get(k, d))
        self.s.close = lambda: os.close(w)
        got = self.core.capture_remote("sat1", LAB, 2, 0, {"username": "u"}, {"seconds": 20})
        self.assertEqual(self.marks(), {0: True, 1: False})
        self.assertEqual(self.core.captures[got["id"]]["iface"], "sat1:nt2_0")
        self.core.capture_stop(got["id"])
        self.assertEqual(self.marks(), {0: False, 1: False})

    def test_an_older_agent_names_nothing_and_a_local_capture_is_matched_by_its_interface(self):
        self.s = FakeSession()                                                # no X-Twinax-Dev: the name step 6 gives the port
        got = self.core.capture_remote("sat1", LAB, 2, 1, {"username": "u"}, {})
        self.assertEqual(self.core.captures[got["id"]]["iface"], "sat1:nt9858adcd0201")
        local = types.SimpleNamespace(poll=lambda: None)
        self.core.captures["9-1-0"] = {"proc": local, "iface": "vunl0_1_0"}
        idx = self.core.capture_index()
        self.assertEqual(self.core.capture_on(LAB, 1, 0, "vunl0_1_0", idx)[0], "9-1-0")
        self.assertIsNone(self.core.capture_on(LAB, 1, 0, "vunl0_1_1", idx))
        self.assertIsNone(self.core.capture_on("another-lab", 2, 0, "nt2_0", idx))   # a member's capture: its own lab only

    def test_the_engine_views_captures_mark_a_member_port_and_a_local_one(self):
        """Review 2 of the merge, item 2: enginev1.facts' captures (core.capture_facts) had no offline test."""
        self.s = FakeSession(headers={"X-Twinax-Dev": "nt2_0"})
        r, w = os.pipe()
        self.s.stream = lambda path, body, read_timeout=None: types.SimpleNamespace(status=200, read=os.fdopen(r, "rb", buffering=0).read,
                                                                                     getheader=lambda k, d=None: {"X-Twinax-Dev": "nt2_0"}.get(k, d))
        self.s.close = lambda: os.close(w)
        got = self.core.capture_remote("sat1", LAB, 2, 0, {"username": "u"}, {"seconds": 20, "packets": 50})
        self.core.captures["9-1-0"] = {"proc": types.SimpleNamespace(poll=lambda: None), "iface": "vunl0_1_0", "seconds": 30,
                                       "filter": "icmp", "started": 1000.5}
        taps = {(2, 0): "vunl0_2_0", (2, 1): "vunl0_2_1", (1, 0): "vunl0_1_0"}          # EVE's names, as facts() makes them
        f = self.core.capture_facts(LAB, taps)
        self.assertEqual(set(f), {(2, 0), (1, 0)})
        self.assertEqual((f[(2, 0)]["id"], f[(2, 0)]["seconds"], f[(2, 0)]["packets"]), (got["id"], 20, 50))
        self.assertEqual(f[(1, 0)], {"id": "9-1-0", "running": True, "seconds": 30, "filter": "icmp", "started": 1000})
        self.assertTrue(all(v["running"] for v in f.values()))        # the engine view says a listed capture runs
        self.assertEqual(self.core.capture_facts("another-lab", {(2, 0): "nt2_0"}), {})
        self.core.capture_stop(got["id"])
        self.assertEqual(set(self.core.capture_facts(LAB, taps)), {(1, 0)})


class Termshark(unittest.TestCase):
    def test_termshark_here_reads_the_members_capture_from_a_pipe(self):
        import test_term_access                                                # term.py loaded on that file's stand-in core
        term = test_term_access.term
        fake_core = types.SimpleNamespace(capture_member=lambda u, c, n: ("sat1", LAB), MAX_CAPTURE_S=3600)
        got = {}

        def spawner(argv, stdin=None):
            got["argv"], got["fd"] = argv, os.dup(stdin)
            return "proc", 99
        s = FakeSession()
        with patch.object(term, "core", fake_core):
            proc, master, relay = term.remote_termshark({}, "", 2, 0, "icmp", "/usr/bin/termshark",
                                                        stream=lambda *a: (s, s.stream("/capture", {})), spawner=spawner)
        relay.wait(2)
        with os.fdopen(got["fd"], "rb") as f:
            self.assertEqual(f.read(), PCAP)
        self.assertEqual((got["argv"], proc, master, s.closed), (["/usr/bin/termshark", "-f", "icmp"], "proc", 99, True))

    def test_tshark_stands_in_where_the_distro_has_no_termshark(self):
        """Fedora ships no termshark (test master 12-06): the capture window said "not installed"; tshark is everywhere."""
        import test_term_access
        term = test_term_access.term
        with patch.object(term.shutil, "which", lambda n, path=None: "/usr/bin/tshark" if n == "tshark" else None):
            self.assertEqual(term.capture_viewer(), "/usr/bin/tshark")
        with patch.object(term.shutil, "which", lambda n, path=None: f"/usr/bin/{n}"):
            self.assertEqual(term.capture_viewer(), "/usr/bin/termshark")
        with patch.object(term.shutil, "which", lambda n, path=None: None):
            self.assertIsNone(term.capture_viewer())
        self.assertEqual(term.viewer_argv("/usr/bin/tshark", "vnet0", "icmp"), ["/usr/bin/tshark", "-l", "-i", "vnet0", "-f", "icmp"])
        self.assertEqual(term.viewer_argv("/usr/bin/tshark", None, "icmp"), ["/usr/bin/tshark", "-l", "-r", "-"])
        self.assertEqual(term.viewer_argv("/usr/bin/termshark", "vnet0", ""), ["/usr/bin/termshark", "-i", "vnet0"])


if __name__ == "__main__":
    unittest.main()

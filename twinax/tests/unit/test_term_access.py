"""Who may open a browser console (review-api-security-2026-11-25.md, A3 and A1): only this server's own pages (Origin),
only with a one-time ticket (the cookie alone never opens one), and the v1 "open lab" check says what it is (it picks the
lab a request means; it is not a permission)."""
import ast, os, socket, sys, threading, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))

core = types.ModuleType("core")                     # the service's core needs EVE's files: what term.py uses of it, faked
core.EXTRA_ROUTES, core.SENT, core.LABS = {}, object(), "/unused"


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


core.Fail = Fail
for name in ("need_lab", "lab_uuid", "lab_nodes", "console_dial", "exists", "lab_paths"):
    setattr(core, name, lambda *a, **k: None)
with patch.dict(sys.modules, {"core": core}):
    import term, tickets
Hub = tickets.Hub                                   # the very module term.py raises its TicketError from


def lab_of():
    """enginev1.lab_of as written (enginev1 itself imports the whole service)."""
    src = open(os.path.join(HERE, "..", "..", "enginev1.py"), encoding="utf-8").read()
    fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "lab_of")
    ns = {"core": core, "Fail": Fail}
    exec(compile(ast.Module([fn], []), "enginev1.py", "exec"), ns)
    return ns["lab_of"]


def handler(headers):
    server, client = socket.socketpair()
    h = types.SimpleNamespace(connection=server, headers={"Sec-WebSocket-Key": "x", "Upgrade": "websocket", **headers}, wfile=server.makefile("wb"))
    return h, client, server


class Origin(unittest.TestCase):
    def ok(self, **headers):
        return term.origin_ok(types.SimpleNamespace(headers=headers))

    def test_the_servers_own_page_behind_apache(self):
        self.assertTrue(self.ok(Origin="https://lab.example:8443", **{"X-Forwarded-Host": "lab.example:8443", "Host": "127.0.0.1:8490"}))
        self.assertTrue(self.ok(Origin="http://10.0.0.5", **{"X-Forwarded-Host": "10.0.0.5"}))

    def test_the_host_header_when_nothing_is_forwarded(self):
        self.assertTrue(self.ok(Origin="http://10.0.0.5", Host="10.0.0.5"))

    def test_every_live_socket_handshake_judges_the_origin(self):
        """Audit 12-13, B2-09: only two routes judged it; the handshake itself now does, for every route."""
        h, client, server = handler({"Origin": "http://10.0.0.5:40001", "Host": "10.0.0.5"})
        self.addCleanup(client.close); self.addCleanup(server.close)
        with self.assertRaises(Fail):
            term.ws_handshake(h)
        h, client, server = handler({"Origin": "http://10.0.0.5", "Host": "10.0.0.5"})
        self.addCleanup(client.close); self.addCleanup(server.close)
        term.ws_handshake(h)
        self.assertTrue(client.recv(100).startswith(b"HTTP/1.1 101"))

    def test_a_lab_devices_web_page_on_another_port_of_this_host_is_refused(self):
        self.assertFalse(self.ok(Origin="http://10.0.0.5:40001", **{"X-Forwarded-Host": "10.0.0.5"}))

    def test_another_site_and_odd_origins_are_refused(self):
        for o in ("https://evil.example", "null", "http://10.0.0.5.evil.example", "file://", "http://10.0.0.5/x", "javascript:x"):
            self.assertFalse(self.ok(Origin=o, **{"X-Forwarded-Host": "10.0.0.5"}), o)
        self.assertFalse(self.ok(Origin="http://10.0.0.5"), "no host to compare with")

    def test_the_desktop_app_and_a_client_that_is_no_browser(self):
        self.assertTrue(self.ok(Origin="tauri://localhost", **{"X-Forwarded-Host": "10.0.0.5"}))
        self.assertTrue(self.ok(**{"X-Forwarded-Host": "10.0.0.5"}))          # no Origin: judged by its ticket alone

    def test_the_route_refuses_another_origin_before_any_upgrade(self):
        h, client, server = handler({"Origin": "http://10.0.0.5:40001", "X-Forwarded-Host": "10.0.0.5"})
        c = types.SimpleNamespace(handler=h, user={"username": "alice", "tenant": 1}, cookie="c", q={"node": "1", "ticket": "t"})
        with patch.object(term, "term") as t, patch.object(term, "watch") as w:
            with self.assertRaises(Fail) as e:
                term._route(c)
        self.assertEqual(e.exception.code, 403)
        t.assert_not_called(); w.assert_not_called()
        for x in (client, server):
            x.close()


class Ticket(unittest.TestCase):
    def open(self, q):
        h, client, server = handler({})
        dialled = []
        hub = Hub()
        with patch.object(term, "hub", hub), patch.object(term, "need_lab", lambda u: "/a.yaml"), patch.object(term, "lab_nodes", lambda lab: {"1": {"type": "qemu"}}), \
                patch.object(term, "lab_uuid", lambda lab, cookie: "uuid-1"), \
                patch.object(term, "console_address", lambda *a: dialled.append(a) or ("127.0.0.1", 1, "no device in this test")):
            if q.get("ticket") == "fresh":
                q = {**q, "ticket": hub.issue("alice", "/a.yaml", "1")}
            t = threading.Thread(target=term.term, args=(h, {"username": "alice", "tenant": 1}, "cookie", {"node": "1", **q}))
            t.start(); t.join(5)
        client.settimeout(2)
        got = b""
        try:
            while True:
                d = client.recv(65536)
                if not d:
                    break
                got += d
        except socket.timeout:
            pass
        for x in (client, server):
            x.close()
        return got, dialled

    def test_the_cookie_alone_never_opens_a_console(self):
        got, dialled = self.open({})
        self.assertIn(b"101", got)                                             # the browser is told why, in the terminal
        self.assertIn(b"ticket", got)
        self.assertEqual(dialled, [], "the device was reached without a ticket")

    def test_a_ticket_that_is_not_valid_opens_nothing(self):
        got, dialled = self.open({"ticket": "made-up"})
        self.assertIn(b"invalid", got)
        self.assertEqual(dialled, [])

    def test_a_valid_ticket_goes_on_to_the_device(self):
        got, dialled = self.open({"ticket": "fresh"})
        self.assertEqual(len(dialled), 1)
        self.assertIn(b"no device in this test", got)


class OpenLab(unittest.TestCase):
    def test_the_check_says_it_only_picks_the_lab_and_the_error_says_how_to_name_it(self):
        f = lab_of()
        self.assertIn("not access control", f.__doc__)
        c = types.SimpleNamespace(user={"role": "user", "lab": "/mine.yaml"})
        with patch.object(core, "lab_paths", lambda ids: {i: "/other.yaml" for i in ids}):
            with self.assertRaises(Fail) as e:
                f(c, "9858adcd-0000-4000-8000-000000000001")
        self.assertEqual(e.exception.code, 403)
        self.assertIn("?lab=", e.exception.msg)


class LiveTelnet(unittest.TestCase):
    def test_the_python_bridge_reads_a_doubled_0xff_as_one_data_byte(self):
        self.assertEqual(term.IAC_LIVE.sub(term.unescape, b"A\xff\xff\xfbB\xff\xfb\x01C\xff\xfa\x18\x00\xff\xf0D"), b"A\xff\xfbBCD")



class ContainerShell(unittest.TestCase):
    """Audit 12-08, M4: a container an agent runs gets a real shell through that agent (its text door "shell"), with the
    terminal's size carried in-band; the container's own console stays the Console."""

    def test_the_resize_a_terminal_sends_is_the_agents_sequence(self):
        self.assertEqual(term.resize_bytes(b'{"resize": [90, 20]}'), b"\x1b]twinax-resize;90;20\x07")
        for bad in (b"junk", b'{"resize": "x"}', b"{}"):
            self.assertEqual(term.resize_bytes(bad), b"")

    def test_a_shell_on_an_agent_is_opened_through_it(self):
        src = open(term.__file__).read()
        body = src[src.index("def term(handler, user, cookie, q):"):src.index("def resize_bytes") if src.index("def resize_bytes") > src.index("def term(") else None]
        self.assertIn('ch = gconsole.open_screen(mine, node, tenant, "shell")', body)
        self.assertIn("gconsole.pump(sock, ch, text=resize_bytes, tee=sess.broadcast)", body)
        self.assertLess(body.index("agent_runs = on_member or _on_an_agent(mine, node)"), body.index('if mode == "shell" and not agent_runs'))

    def test_an_open_shell_can_be_shared_and_is_unlisted_when_it_ends(self):
        """Audit 12-13, C2-01: the shell was never listed in the open sessions, so Share answered 409 "open that console
        first" every time. While it is open it is listed (a share is accepted, a viewer gets its output, may type into
        it); when it ends it is gone."""
        h, client, server = handler({})
        seen, typed, release = {}, [], threading.Event()
        shell = types.SimpleNamespace(sendall=typed.append)
        def pump(sock, ch, text=None, tee=None):
            with term.SESSIONS_LOCK:
                seen["listed"] = (term.SESSIONS.get(("alice", "uuid-1", 1, "shell")) or [None])[-1]
            tee(b"root@c1:/# ")
            seen["listed"].feed(b"ls\n")                     # a viewer allowed to write types
            release.wait(5)
        gc = types.ModuleType("gconsole")
        gc.open_screen, gc.pump = (lambda *a: shell), pump
        with patch.dict(sys.modules, {"gconsole": gc}), patch.object(term, "need_lab", lambda u: "/a.yaml"), \
                patch.object(term, "lab_nodes", lambda lab: {"1": {"type": "docker"}}), \
                patch.object(term, "lab_uuid", lambda lab, cookie: "uuid-1"), patch.object(term, "_on_an_agent", lambda *a: True), \
                patch.object(term, "hub", types.SimpleNamespace(redeem=lambda *a, **k: None, end_session=lambda *a: seen.setdefault("ended", a))), \
                patch.object(term, "ws_handshake", lambda h: None):
            t = threading.Thread(target=term.term, args=(h, {"username": "alice", "tenant": 1}, "cookie", {"node": "1", "mode": "shell", "ticket": "t"}))
            t.start()
            for _ in range(50):
                if "listed" in seen:
                    break
                threading.Event().wait(0.05)
            self.assertIsNotNone(seen.get("listed"), "the shell was not in the list of open sessions while it ran")
            self.assertEqual(seen["listed"].tail, b"root@c1:/# ")                     # what a viewer who joins sees first
            self.assertEqual(typed, [b"ls\n"])
            release.set()
            t.join(5)
        self.assertNotIn(("alice", "uuid-1", 1, "shell"), term.SESSIONS)
        self.assertEqual(seen.get("ended"), ("alice", "uuid-1", 1, "shell"))
        for x in (client, server):
            x.close()


if __name__ == "__main__":
    unittest.main()


class LiveCapture(unittest.TestCase):
    """Finding F4 (2026-11-27): a live capture of a device twinax's own builder runs was refused as "node stopped or not
    connected", because only EVE's interface name was looked for."""
    LAB = "5176604c-0000-4000-8000-000000000001"

    def pick(self, there, on_member, unit_here=False):
        names = lambda lab, node, iface: [f"nt{lab[:8]}{int(node):02x}{int(iface):02x}", f"nt{int(node)}_{int(iface)}"]   # core.twinax_taps
        return term.capture_device("13", 2, self.LAB, on_member, exists=lambda d: d in there, unit_here=lambda lab, node: unit_here,
                                   names=names)

    def test_the_name_with_the_lab_in_it_first(self):
        """Engine step 6 names a port nt<lab8><node><port>; a device started before keeps nt<node>_<port>."""
        self.assertEqual(self.pick({"nt5176604c0d02", "nt13_2"}, True, unit_here=True), ("nt5176604c0d02", None))

    def test_a_device_no_agent_holds_is_not_live(self):
        self.assertEqual(self.pick({"vunl0_13_2", "nt13_2"}, False), (None, "that interface is not live (node stopped or not connected)"))

    def test_a_device_twinax_builder_runs_on_this_machine(self):
        self.assertEqual(self.pick({"nt13_2"}, True, unit_here=True), ("nt13_2", None))

    def test_a_device_twinax_builder_runs_is_found_by_its_labs_tap_name(self):
        """Step 6: the tap carries the lab (nt<lab8><node><port>); the old name is only what a device started before it uses."""
        self.assertEqual(self.pick({"nt5176604c0d02"}, True, unit_here=True), ("nt5176604c0d02", None))
        self.assertEqual(self.pick({"nt5176604c0d02", "nt13_2"}, True, unit_here=True), ("nt5176604c0d02", None))

    def test_another_labs_device_of_the_same_number_is_never_listened_to(self):
        dev, why = self.pick({"nt13_2"}, True, unit_here=False)          # the name is here, this lab's device is not
        self.assertIsNone(dev)
        self.assertIn("another machine", why)
        dev, why = self.pick({"nt13_2"}, False)                          # placed on the master: twinax's name is not its interface
        self.assertIsNone(dev)

    def test_a_device_on_another_machine_is_said_as_it_is(self):
        dev, why = self.pick(set(), True)
        self.assertEqual((dev, why), (None, "this device runs on another machine of the cluster: its traffic cannot be captured live from here yet"))

    def test_a_stopped_device_keeps_its_sentence(self):
        self.assertEqual(self.pick(set(), False), (None, "that interface is not live (node stopped or not connected)"))
        self.assertEqual(self.pick(set(), True, unit_here=True), (None, "that interface is not connected to anything"))

"""The browser terminal's native bridge (bin/<machine>/twinax-term), driven the way term.py drives it: real sockets, the real
binary. Skipped on a machine whose processor has no binary built (there the loop in term.py carries the console)."""
import json, os, pty, socket, struct, subprocess, sys, termios, threading, time, types, unittest, fcntl
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
fake_core = types.ModuleType("core")
fake_core.EXTRA_ROUTES = {}
fake_core.SENT = object()
fake_core.LABS = "/unused"


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


fake_core.Fail = Fail
for name in ("need_lab", "lab_uuid", "lab_nodes", "console_dial", "exists"):
    setattr(fake_core, name, lambda *a, **k: None)
with patch.dict(sys.modules, {"core": fake_core}):
    import term, tickets
from tickets import Hub

EXE = os.path.join(HERE, "..", "..", "bin", os.uname().machine, "twinax-term")
BUILT = os.access(EXE, os.X_OK)


def frame(payload, opcode=2, fin=True):
    """A browser's frame: masked, any length."""
    key, n = b"\x01\x02\x03\x04", len(payload)
    ln = bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack("!H", n) if n < 65536 else bytes([0x80 | 127]) + struct.pack("!Q", n)
    return bytes([(0x80 if fin else 0) | opcode]) + ln + key + bytes(b ^ key[i % 4] for i, b in enumerate(payload))


class Browser:
    """The browser's end of a WebSocket: collects what arrives, frame by frame."""
    def __init__(self, sock):
        self.s, self.buf = sock, b""

    def frames(self, wait=1.0, until=None):
        """[(opcode, payload)] that arrive within `wait`; returns early once `until(frames)` holds."""
        got, end = [], time.time() + wait
        while time.time() < end:
            while len(self.buf) >= 2:
                op, n, off = self.buf[0] & 0x0f, self.buf[1] & 0x7f, 2
                if n == 126:
                    if len(self.buf) < 4:
                        break
                    n, off = struct.unpack("!H", self.buf[2:4])[0], 4
                elif n == 127:
                    if len(self.buf) < 10:
                        break
                    n, off = struct.unpack("!Q", self.buf[2:10])[0], 10
                if len(self.buf) < off + n:
                    break
                got.append((op, self.buf[off:off + n])); self.buf = self.buf[off + n:]
            if until and until(got):
                break
            self.s.settimeout(max(0.01, min(0.1, end - time.time())))
            try:
                d = self.s.recv(1 << 16)
            except socket.timeout:
                continue
            except OSError:
                break
            if not d:
                got.append(("eof", b""))
                break
            self.buf += d
        return got

    def data(self, wait=1.0, want=1):
        return b"".join(p for op, p in self.frames(wait, lambda g: sum(len(p) for op, p in g if op == 2) >= want) if op == 2)


def tcp_pair():
    l = socket.socket(); l.bind(("127.0.0.1", 0)); l.listen(1)
    a = socket.create_connection(l.getsockname()); b, _ = l.accept(); l.close()
    return a, b


@unittest.skipUnless(BUILT, "no native bridge built for this processor")
class Bridge(unittest.TestCase):
    def start(self, kind="telnet"):
        self.client, ws = tcp_pair()
        self.device, up = tcp_pair()
        self.ctl, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        fds = [ws.fileno(), up.fileno(), peer.fileno()]
        self.p = subprocess.Popen([EXE, str(fds[0]), str(fds[1]), kind, f"ctl={fds[2]}"], pass_fds=fds)
        for s in (ws, up, peer):
            s.close()
        self.b = Browser(self.client)
        self.addCleanup(self.stop)
        return self.b

    def stop(self):
        for s in (self.client, self.device, self.ctl):
            try:
                s.close()
            except OSError:
                pass
        try:
            self.p.wait(3)
        except subprocess.TimeoutExpired:
            self.p.kill(); self.p.wait()

    def viewer(self, share_id, write):
        client, ws = tcp_pair()
        socket.send_fds(self.ctl, [json.dumps({"add": share_id, "write": write}).encode()], [ws.fileno()])
        ws.close()
        self.addCleanup(client.close)
        return Browser(client)

    def from_device(self, n, wait=1.0):
        self.device.settimeout(wait)
        got = b""
        try:
            while len(got) < n:
                d = self.device.recv(65536)
                if not d:
                    break
                got += d
        except socket.timeout:
            pass
        return got

    def test_keys_reach_the_device_and_its_answer_the_screen(self):
        b = self.start()
        self.client.sendall(frame(b"show version\r"))
        self.assertEqual(self.from_device(13), b"show version\r")
        self.device.sendall(b"Cisco IOS Software\r\nSwitch>")
        self.assertEqual(b.data(want=27), b"Cisco IOS Software\r\nSwitch>")

    def test_telnet_negotiation_never_reaches_the_screen_and_a_0xff_key_is_doubled(self):
        b = self.start()
        self.device.sendall(b"\xff\xfb\x01\xff\xfb\x03login: \xff")          # negotiation, text, then half a sequence
        time.sleep(0.05)
        self.device.sendall(b"\xfd\x18ok")
        self.assertEqual(b.data(want=9), b"login: ok")
        self.client.sendall(frame(b"a\xffb"))
        self.assertEqual(self.from_device(4), b"a\xff\xffb")

    def test_a_message_in_pieces_and_a_long_one(self):
        self.start()
        self.client.sendall(frame(b"conf", fin=False) + frame(b"", 9) + frame(b"igure ", 0, fin=False) + frame(b"terminal\r", 0))
        self.assertEqual(self.from_device(19), b"configure terminal\r")
        paste = bytes(range(32, 127)) * 900                                   # a pasted configuration: the 16-bit and 64-bit lengths
        self.client.sendall(frame(paste[:300]) + frame(paste))
        self.assertEqual(self.from_device(300 + len(paste), wait=3), paste[:300] + paste)

    def test_a_ping_is_answered(self):
        b = self.start()
        self.client.sendall(frame(b"hi", 9))
        self.assertIn((10, b"hi"), b.frames(1.0, lambda g: any(op == 10 for op, _ in g)))

    def test_the_device_closing_ends_the_terminal_politely(self):
        b = self.start()
        self.device.sendall(b"bye")
        self.assertEqual(b.data(want=3), b"bye")
        self.device.close()
        got = b.frames(2.0, lambda g: any(op == "eof" for op, _ in g))
        self.assertIn((8, b""), got)
        self.assertEqual(self.p.wait(3), 0)
        self.assertEqual(self.ctl.recv(100), b"")                             # how term.py learns the console ended

    def test_the_browser_closing_ends_it_and_the_device_side_is_closed(self):
        self.start()
        self.client.sendall(frame(b"", 8))
        self.assertEqual(self.p.wait(3), 0)
        self.assertEqual(self.from_device(1), b"")

    def test_a_viewer_sees_the_recent_screen_then_everything_and_types_only_if_allowed(self):
        b = self.start()
        self.device.sendall(b"Switch>enable\r\nSwitch#")
        self.assertEqual(b.data(want=22), b"Switch>enable\r\nSwitch#")
        ro, rw = self.viewer("s-ro", False), self.viewer("s-rw", True)
        self.assertEqual(ro.data(want=22), b"Switch>enable\r\nSwitch#")
        self.assertEqual(rw.data(want=22), b"Switch>enable\r\nSwitch#")
        ro.s.sendall(frame(b"reload\r"))                                       # a read-only viewer's keys stop at the bridge
        rw.s.sendall(frame(b"sh ip\r"))
        self.assertEqual(self.from_device(6, wait=0.6), b"sh ip\r")
        self.assertEqual(self.from_device(1, wait=0.3), b"")
        self.device.sendall(b"output")
        for x in (b, ro, rw):
            self.assertEqual(x.data(want=6), b"output")

    def test_a_dropped_viewer_is_told_and_reported_and_the_owner_goes_on(self):
        b = self.start()
        v = self.viewer("s1", True)
        self.device.sendall(b"x")
        self.assertEqual(v.data(want=1), b"x")
        self.ctl.send(json.dumps({"drop": "s1"}).encode())
        got = v.frames(2.0, lambda g: any(op == "eof" for op, _ in g))
        self.assertIn((8, b""), got)
        self.ctl.settimeout(2)
        self.assertEqual(json.loads(self.ctl.recv(200)), {"gone": "s1"})
        v.s.close()
        self.device.sendall(b"still here")
        self.assertEqual(b.data(want=11), b"xstill here")

    def test_a_viewer_who_leaves_is_reported(self):
        self.start()
        v = self.viewer("s2", False)
        v.s.sendall(frame(b"", 8))
        self.ctl.settimeout(2)
        self.assertEqual(json.loads(self.ctl.recv(200)), {"gone": "s2"})

    def test_a_viewer_who_never_reads_is_dropped_and_the_owner_loses_nothing(self):
        b = self.start()
        v = self.viewer("lazy", False)
        v.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        block, sent, got = b"0123456789abcdef" * 4096, 0, bytearray()          # 64 KiB at a time, 6 MiB in all
        for _ in range(96):
            self.device.sendall(block); sent += len(block)
            got += b.data(wait=2.0, want=len(block))
        got += b.data(wait=0.5, want=1 << 30)
        self.assertEqual(len(got), sent)
        self.assertEqual(bytes(got[-len(block):]), block)
        self.ctl.settimeout(2)
        self.assertEqual(json.loads(self.ctl.recv(200)), {"gone": "lazy"})
        self.assertIsNone(self.p.poll())

    def test_when_the_service_goes_the_viewers_go_and_the_owner_stays(self):
        b = self.start()
        v = self.viewer("s3", True)
        self.device.sendall(b"a")
        self.assertEqual(v.data(want=1), b"a")
        self.ctl.close()
        self.assertIn((8, b""), v.frames(2.0, lambda g: any(op == "eof" for op, _ in g)))
        self.device.sendall(b"b")
        self.assertEqual(b.data(want=2), b"ab")
        self.client.sendall(frame(b"k"))
        self.assertEqual(self.from_device(1), b"k")

    def test_a_terminal_program_is_resized_by_a_text_frame(self):
        master, slave = pty.openpty()
        self.client, ws = tcp_pair()
        self.device, self.ctl = socket.socket(), socket.socket()               # unused ends, closed by stop()
        self.p = subprocess.Popen([EXE, str(ws.fileno()), str(master), "pty"], pass_fds=[ws.fileno(), master])
        ws.close(); os.close(master)
        self.addCleanup(self.stop)
        self.addCleanup(os.close, slave)
        self.client.sendall(frame(json.dumps({"resize": [132, 43]}).encode(), 1) + frame(b"ls\n"))
        os.set_blocking(slave, True)
        self.assertEqual(os.read(slave, 3), b"ls\n")
        rows, cols, _, _ = struct.unpack("HHHH", fcntl.ioctl(slave, termios.TIOCGWINSZ, b"\0" * 8))
        self.assertEqual((cols, rows), (132, 43))
        os.write(slave, b"file\n")
        self.assertIn(b"file", Browser(self.client).data(want=5))


class WholeTerminal(unittest.TestCase):
    """term.term() from the upgrade to the end, on the native bridge and on its own loop: the same console either way."""
    def run_term(self, q):
        dev_l = socket.socket(); dev_l.bind(("127.0.0.1", 0)); dev_l.listen(1)
        client, server = tcp_pair()
        handler = types.SimpleNamespace(connection=server, headers={"Sec-WebSocket-Key": "x", "Upgrade": "websocket"}, wfile=server.makefile("wb"))
        hub, user = Hub(), {"username": "alice", "tenant": 1}
        with patch.object(term, "hub", hub), patch.object(term, "need_lab", lambda u: "/a.yaml"), patch.object(term, "lab_nodes", lambda lab: {"1": {"type": "qemu"}}), \
                patch.object(term, "lab_uuid", lambda lab, cookie: "uuid-1"), patch.object(term, "_on_an_agent", lambda lab, node: True), \
                patch.object(term, "console_address", lambda lab, node, tenant: ("127.0.0.1", dev_l.getsockname()[1], "")), \
                patch.dict(sys.modules, {"conrecm": types.SimpleNamespace(served=lambda *a: True, REPLAY=b"<R>")}):
            ticket = hub.issue("alice", "/a.yaml", "1")                             # a console opens with a ticket only
            t = threading.Thread(target=term.term, args=(handler, user, "cookie", {"node": "1", "ticket": ticket, **q}))
            t.start()
            dev_l.settimeout(3)
            device, _ = dev_l.accept()
            b = Browser(client)
            client.settimeout(3)
            head = b""
            while b"\r\n\r\n" not in head:
                head += client.recv(1)
            self.assertIn(b"101", head)
            device.settimeout(3)
            self.assertEqual(device.recv(3), b"<R>")                               # the agent's recorder is asked for the boot so far
            device.sendall(b"boot line\r\n\xff\xfd\x03Switch>")
            self.assertEqual(b.data(want=18), b"boot line\r\nSwitch>")              # the boot so far, then the live console
            self.assertIn(("alice", "uuid-1", 1, "console"), term.SESSIONS)
            native = term.SESSIONS[("alice", "uuid-1", 1, "console")][-1].ctl is not None
            client.sendall(frame(b"en\r"))
            device.settimeout(3)
            self.assertEqual(device.recv(10), b"en\r")
            device.close()                                                          # the device stops: the terminal ends
            t.join(5)
            self.assertFalse(t.is_alive())
            self.assertNotIn(("alice", "uuid-1", 1, "console"), term.SESSIONS)
        for x in (client, server, dev_l):
            x.close()
        return native

    def test_a_stopped_device_is_refused_by_its_name_in_words(self):
        # row 2: the refusal is page text; it names the device and says what to do, never the bare reason phrase
        client, server = tcp_pair()
        handler = types.SimpleNamespace(connection=server, headers={"Sec-WebSocket-Key": "x", "Upgrade": "websocket"}, wfile=server.makefile("wb"))
        hub = Hub()
        with patch.object(term, "hub", hub), patch.object(term, "need_lab", lambda u: "/a.yaml"), patch.object(term, "lab_nodes", lambda lab: {"1": {"type": "vpcs", "name": "PC1"}}), \
                patch.object(term, "lab_uuid", lambda lab, cookie: "uuid-1"), patch.object(term, "_on_an_agent", lambda lab, node: False), \
                patch.object(term, "console_address", lambda lab, node, tenant: ("", 0, "start the device first")):
            term.term(handler, {"username": "alice", "tenant": 1}, "cookie", {"node": "1", "ticket": hub.issue("alice", "/a.yaml", "1")})
        client.settimeout(3)
        got = b""
        while b"stopped" not in got and len(got) < 4096:
            chunk = client.recv(4096)
            if not chunk:
                break
            got += chunk
        self.assertIn(b"PC1 is stopped. Start it to use its console.", got)
        for x in (client, server):
            x.close()

    @unittest.skipUnless(BUILT, "no native bridge built for this processor")
    def test_on_the_native_bridge(self):
        term._native.clear()
        self.assertTrue(self.run_term({}))

    def test_on_its_own_loop_when_asked_or_when_there_is_no_binary(self):
        self.assertFalse(self.run_term({"bridge": "python"}))
        with patch.dict(term._native, {"exe": None}):
            self.assertFalse(self.run_term({}))

    def test_a_bridge_that_does_not_start_leaves_the_console_on_its_own_loop(self):
        with patch.dict(term._native, {"exe": "/nonexistent/twinax-term"}), patch.object(term.subprocess, "Popen", side_effect=OSError("no exec")):
            self.assertFalse(self.run_term({}))

    def test_an_error_starting_the_bridge_never_leaves_the_console_listed(self):
        with patch.dict(term._native, {"exe": "/nonexistent/twinax-term"}), patch.object(term.subprocess, "Popen", side_effect=ValueError("bad fd")):
            dev_l = socket.socket(); dev_l.bind(("127.0.0.1", 0)); dev_l.listen(1)
            client, server = tcp_pair()
            handler = types.SimpleNamespace(connection=server, headers={"Sec-WebSocket-Key": "x", "Upgrade": "websocket"}, wfile=server.makefile("wb"))
            hub = Hub()
            with patch.object(term, "hub", hub), patch.object(term, "need_lab", lambda u: "/a.yaml"), patch.object(term, "lab_nodes", lambda lab: {"1": {"type": "qemu"}}), \
                    patch.object(term, "lab_uuid", lambda lab, cookie: "uuid-1"), patch.object(term, "_on_an_agent", lambda lab, node: True), \
                    patch.object(term, "console_address", lambda lab, node, tenant: ("127.0.0.1", dev_l.getsockname()[1], "")), \
                    patch.dict(sys.modules, {"conrecm": types.SimpleNamespace(served=lambda *a: False, REPLAY=b"")}):
                with self.assertRaises(ValueError):
                    term.term(handler, {"username": "alice", "tenant": 1}, "cookie", {"node": "1", "ticket": hub.issue("alice", "/a.yaml", "1")})
            self.assertNotIn(("alice", "uuid-1", 1, "console"), term.SESSIONS)
            for x in (client, server, dev_l):
                x.close()


class SessionOnTheBridge(unittest.TestCase):
    """term.py's part once the bridge carries the bytes: who is in, who is out."""
    def test_a_viewer_is_handed_over_then_let_go_when_the_bridge_reports_it(self):
        ours, bridge = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        sess, hub = term.Session(None, ours), Hub()
        s = hub.share("alice", "/a.yaml", 1, "console", "PC1", "bob", 5, True, {"alice", "bob"}, "uuid-1")
        server, client = socket.socketpair()
        handler = types.SimpleNamespace(connection=server, headers={"Sec-WebSocket-Key": "x", "Upgrade": "websocket"}, wfile=server.makefile("wb"))
        with patch.object(term, "hub", hub), patch.dict(term.SESSIONS, {("alice", "uuid-1", 1, "console"): [sess]}):
            t = threading.Thread(target=term.watch, args=(handler, {"username": "bob"}, s["ticket"]))
            t.start()
            bridge.settimeout(3)
            msg, fds, _, _ = socket.recv_fds(bridge, 4096, 4)
            self.assertEqual(json.loads(msg), {"add": s["id"], "write": True})
            self.assertEqual(len(fds), 1)                                      # the viewer's own socket went with it
            os.close(fds[0])
            self.assertTrue(t.is_alive())
            sess.gone(s["id"])                                                 # what term() does when the bridge says {"gone": id}
            t.join(3)
            self.assertFalse(t.is_alive())
        self.assertEqual(s["state"], "left")
        for x in (ours, bridge, server, client):
            x.close()

    def test_a_viewer_handed_to_a_bridge_that_never_started_is_let_go(self):
        ours, bridge = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        sess, hub = term.Session(None, ours), Hub()
        s = hub.share("alice", "/a.yaml", 1, "console", "PC1", "bob", 5, True, {"alice", "bob"}, "uuid-1")
        server, client = socket.socketpair()
        handler = types.SimpleNamespace(connection=server, headers={"Sec-WebSocket-Key": "x", "Upgrade": "websocket"}, wfile=server.makefile("wb"))
        with patch.object(term, "hub", hub), patch.dict(term.SESSIONS, {("alice", "uuid-1", 1, "console"): [sess]}):
            t = threading.Thread(target=term.watch, args=(handler, {"username": "bob"}, s["ticket"]), daemon=True)
            t.start()
            bridge.settimeout(3)
            _, fds, _, _ = socket.recv_fds(bridge, 4096, 4)
            for fd in fds:
                os.close(fd)
            sess.unbridge()                                                    # what term() does when Popen fails
            t.join(3)
            self.assertFalse(t.is_alive())
            self.assertEqual((sess.viewers, sess.ctl), ({}, None))
            sess.broadcast(b"after")                                           # the owner's own loop: no viewer without a sender
        self.assertEqual(s["state"], "left")
        with self.assertRaises(OSError):                                       # one who joins after: never handed to no bridge
            sess.admit({"id": "x", "sock": server}, False)
        for x in (ours, bridge, server, client):
            x.close()

    def test_the_owner_revoking_a_share_tells_the_bridge(self):
        ours, bridge = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        sess = term.Session(None, ours)
        v = {"id": "s9", "sock": None, "lock": threading.Lock(), "gone": threading.Event()}
        sess.viewers["s9"] = v
        sess.drop("s9")
        bridge.settimeout(2)
        self.assertEqual(json.loads(bridge.recv(200)), {"drop": "s9"})
        self.assertTrue(v["gone"].is_set())
        self.assertEqual(sess.viewers, {})
        ours.close(); bridge.close()


if __name__ == "__main__":
    unittest.main()

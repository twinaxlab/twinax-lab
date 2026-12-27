"""Graphical consoles on the server (gconsole.py): who may open a screen (the terminal's ticket, never the cookie alone),
that a view-only viewer's keys never reach the guest, the RDP gateway (it goes to the device's own remote desktop and
nowhere a request names), the screen's bytes through a real agent listener, and the port a desktop client opens."""
import json, os, random, shutil, socket, ssl, struct, subprocess, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))

core = types.ModuleType("core")                     # the service's core needs the server's files: what is used of it, faked
core.EXTRA_ROUTES, core.SENT, core.LABS = {}, object(), "/unused"



def held_port(test, addr="127.0.0.1"):
    """A TCP port the system gives, held (bound, never listening, SO_REUSEADDR) until the test ends (as test_dynrun's):
    a program binds it beside the hold, a connection to it is refused, and no other run can take it in between."""
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((addr, 0))
    test.addCleanup(s.close)
    return s.getsockname()[1]


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


core.Fail = Fail
for name in ("need_lab", "lab_uuid", "lab_nodes", "console_port", "console_port_of", "console_dial", "exists", "lab_paths", "tenant_of"):
    setattr(core, name, lambda *a, **k: None)
with patch.dict(sys.modules, {"core": core}):
    import gconsole
term = gconsole.term                                # the very modules gconsole itself uses, whichever test imported them first
Hub = type(term.hub)
import display, pairing, pki

LAB, LAB_ID = "/a.yaml", "0a1b2c3d-1111-2222-3333-444455556666"
NODES = {"1": {"name": "R1", "type": "qemu", "console": "telnet"}, "2": {"name": "Win", "type": "qemu", "console": "vnc"},
         "3": {"name": "Desk", "type": "qemu", "console": "rdp"}, "4": {"name": "Gns", "type": "qemu", "console": "spice"}}
USER = {"username": "ana", "tenant": 3, "lab": LAB}


def frame(data, opcode=2, mask=b"\x11\x22\x33\x44", fin=True):
    """A browser's frame (masked, as every client frame is)."""
    n = len(data)
    head = bytes([(0x80 if fin else 0) | opcode]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack("!H", n)
                                                      if n < 65536 else bytes([0x80 | 127]) + struct.pack("!Q", n))
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data))


def read_frame(sock):
    """A server's frame (never masked) -> (opcode, payload)."""
    return gconsole.ws_recv(sock)


def handler(headers=None):
    server, client = socket.socketpair()
    h = types.SimpleNamespace(connection=server, headers={"Sec-WebSocket-Key": "x", "Upgrade": "websocket", "Host": "lab.example", **(headers or {})},
                              wfile=server.makefile("wb"))
    return h, client


def upgraded(client):
    buf = b""
    while not buf.endswith(b"\r\n\r\n"):                # byte by byte: the screen's first frame may be right behind it
        got = client.recv(1)
        if not got:
            raise ConnectionError("closed during the upgrade")
        buf += got
    return buf


class FakeScreen:
    """A Channel: what the screen says is queued, what it is sent is kept."""

    def __init__(self, say=(b"RFB 003.008\n",), proto="vnc"):
        self.proto, self.sent, self.closed = proto, [], threading.Event()
        self._say, self._cv = list(say), threading.Condition()

    def say(self, data):
        with self._cv:
            self._say.append(data); self._cv.notify()

    def recv(self, n=65536):
        with self._cv:
            while not self._say and not self.closed.is_set():
                self._cv.wait(0.05)
            return self._say.pop(0) if self._say else b""

    def sendall(self, data):
        if self.closed.is_set():
            raise OSError("closed")
        self.sent.append(bytes(data))

    def close(self):
        self.closed.set()
        with self._cv:
            self._cv.notify_all()


class Rfb38Screen(FakeScreen):
    """A screen that speaks RFB 3.8 as QEMU does: each part of the handshake is answered only once the viewer's part is
    whole (the version, then the security list, then the result, then ServerInit), then a picture for each
    FramebufferUpdateRequest. What it is sent after the handshake is read as messages and kept."""
    INIT = struct.pack("!HH", 4, 2) + bytes([32, 24, 0, 1]) + struct.pack("!HHH", 255, 255, 255) + bytes([16, 8, 0, 0, 0, 0]) \
        + struct.pack("!I", 3) + b"Win"
    UPDATE = b"\x00\x00" + struct.pack("!H", 1) + struct.pack("!HHHHi", 0, 0, 4, 2, 0) + b"\x10\x20\x30\x00" * 8   # one raw 4x2 picture

    def __init__(self):
        super().__init__(say=(b"RFB 003.008\n",))
        self.inbox, self.stage, self.shared, self.messages = b"", 0, None, []

    def sendall(self, data):
        super().sendall(data)
        self.inbox += bytes(data)
        while self.inbox and not self.closed.is_set():
            if self.stage == 0:
                if len(self.inbox) < 12:
                    return
                if self.inbox[:12] != b"RFB 003.008\n":
                    return self.close()
                self.inbox, self.stage = self.inbox[12:], 1
                self.say(b"\x01\x01")                                                   # one security type: none
            elif self.stage == 1:
                if self.inbox[0] != 1:
                    return self.close()
                self.inbox, self.stage = self.inbox[1:], 2
                self.say(struct.pack("!I", 0))                                           # the security result: OK
            elif self.stage == 2:
                self.shared, self.inbox, self.stage = self.inbox[0], self.inbox[1:], 3
                self.say(self.INIT)
            else:
                t = self.inbox[0]
                if t == 2:
                    if len(self.inbox) < 4:
                        return
                    n = 4 + 4 * struct.unpack("!H", self.inbox[2:4])[0]
                elif t == 255:
                    n = 12
                else:
                    n = {0: 20, 3: 10, 4: 8, 5: 6}.get(t)
                    if n is None:
                        return self.close()
                if len(self.inbox) < n:
                    return
                msg, self.inbox = self.inbox[:n], self.inbox[n:]
                self.messages.append(msg)
                if t == 3:
                    self.say(self.UPDATE)


class Base(unittest.TestCase):
    def setUp(self):
        self.hub = Hub()
        self.opened, self.screen = [], FakeScreen()
        for target, new in (("hub", self.hub), ("SESSIONS", {})):
            p = patch.object(term, target, new); p.start(); self.addCleanup(p.stop)

        def opener(lab_id, node, tenant, what, **k):
            self.opened.append((lab_id, str(node), str(tenant), what))
            if isinstance(self.screen, Exception):
                raise self.screen
            return self.screen
        for name, new in (("need_lab", lambda u: u["lab"]), ("lab_nodes", lambda lab: NODES), ("lab_uuid", lambda lab, cookie: LAB_ID),
                          ("open_screen", opener)):
            p = patch.object(gconsole, name, new); p.start(); self.addCleanup(p.stop)

    def run_route(self, fn, *args):
        h, client = handler()
        t = threading.Thread(target=fn, args=(h, *args), daemon=True)
        self.addCleanup(t.join, 5)                       # a route still ending would speak to the next test's ticket hub
        self.addCleanup(client.close)                    # (runs first: cleanups go last in, first out)
        t.start()
        return client, t

    def refusal(self, client):
        upgraded(client)
        op, data = read_frame(client)
        self.assertEqual(op, 1)
        self.assertEqual(read_frame(client)[0], 8)
        return json.loads(data)["error"]


class WhoMayOpen(Base):
    def test_the_cookie_alone_never_opens_a_screen(self):
        client, t = self.run_route(gconsole.screen, USER, "cookie", {"node": "2"})
        self.assertIn("one-time ticket", self.refusal(client))
        t.join(3)
        self.assertEqual(self.opened, [])

    def test_a_ticket_opens_its_own_users_lab_and_device_once(self):
        for user, node, lab in (({**USER, "username": "bob"}, "2", LAB), (USER, "4", LAB), ({**USER, "lab": "/b.yaml"}, "2", "/b.yaml")):
            ticket = self.hub.issue("ana", LAB, "2")
            client, t = self.run_route(gconsole.screen, user, "cookie", {"node": node, "ticket": ticket})
            self.assertIn("another user, lab or device", self.refusal(client))
            t.join(3)
        self.assertEqual(self.opened, [])
        ticket = self.hub.issue("ana", LAB, "2")
        client, t = self.run_route(gconsole.screen, USER, "cookie", {"node": "2", "ticket": ticket})
        upgraded(client)
        self.assertEqual(read_frame(client), (2, b"RFB 003.008\n"))
        self.assertEqual(self.opened, [(LAB_ID, "2", "3", "vnc")])
        client.close(); t.join(3)
        client, t = self.run_route(gconsole.screen, USER, "cookie", {"node": "2", "ticket": ticket})
        self.assertIn("invalid, used or expired", self.refusal(client))                 # used up

    def test_a_text_console_has_no_screen_and_an_unknown_device_is_a_404(self):
        ticket = self.hub.issue("ana", LAB, "1")
        client, t = self.run_route(gconsole.screen, USER, "cookie", {"node": "1", "ticket": ticket})
        self.assertIn("R1 has a text console", self.refusal(client))
        with self.assertRaises(Fail) as e:
            gconsole.screen(handler()[0], USER, "cookie", {"node": "99", "ticket": "x"})
        self.assertEqual(e.exception.code, 404)

    def test_a_screen_that_cannot_be_reached_says_why_in_the_pane(self):
        self.screen = Fail(409, "start the device first")
        client, t = self.run_route(gconsole.screen, USER, "cookie", {"node": "2", "ticket": self.hub.issue("ana", LAB, "2")})
        self.assertEqual(self.refusal(client), "start the device first")

    def test_the_route_takes_a_ticket_or_a_share_never_both_and_no_share_of_a_remote_desktop(self):
        c = types.SimpleNamespace(q={"ticket": "a", "share": "b", "mode": "screen"}, handler=None, user=USER, cookie="")
        with self.assertRaises(Fail):
            gconsole.route(c)
        c.q = {"share": "b", "mode": "rdp"}
        with self.assertRaisesRegex(Fail, "one user's"):
            gconsole.route(c)


class Bytes(Base):
    def open(self):
        client, t = self.run_route(gconsole.screen, USER, "cookie", {"node": "2", "ticket": self.hub.issue("ana", LAB, "2")})
        upgraded(client)
        self.assertEqual(read_frame(client), (2, b"RFB 003.008\n"))
        return client, t

    def test_both_ways_as_they_are_and_listed_as_this_users_open_console(self):
        client, t = self.open()
        self.assertIn(("ana", LAB_ID, 2, "screen"), term.SESSIONS)
        client.sendall(frame(b"RFB 003.008\n"))
        big = os.urandom(200000)
        client.sendall(frame(big[:70000]) + frame(big[70000:], fin=False) + frame(b"tail", opcode=0))     # a message in pieces too
        self.screen.say(b"\x01" * 100000)
        self.assertEqual(read_frame(client), (2, b"\x01" * 100000))
        deadline = time.time() + 5
        while sum(map(len, self.screen.sent)) < 12 + len(big) + 4 and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(b"".join(self.screen.sent), b"RFB 003.008\n" + big + b"tail")
        client.sendall(frame(b"", opcode=8))
        t.join(3)
        self.assertTrue(self.screen.closed.is_set())
        self.assertNotIn(("ana", LAB_ID, 2, "screen"), term.SESSIONS)

    def test_a_screen_that_ends_closes_the_page(self):
        client, t = self.open()
        self.screen.close()
        self.assertEqual(read_frame(client)[0], 8)
        t.join(3)
        self.assertFalse(t.is_alive())

    def test_a_page_that_goes_away_closes_the_screen(self):
        client, t = self.open()
        client.close()
        self.assertTrue(self.screen.closed.wait(3))

    def test_a_silent_screen_is_pinged(self):
        with patch.object(gconsole, "PING_S", 0.2):
            client, t = self.open()
            client.settimeout(5)
            self.assertEqual(read_frame(client), (9, b""))


class Sharing(Base):
    def owner(self):
        client, t = self.run_route(gconsole.screen, USER, "cookie", {"node": "2", "ticket": self.hub.issue("ana", LAB, "2")})
        upgraded(client)
        read_frame(client)
        return client, t

    def join(self, write, screen=None):
        s = self.hub.share("ana", LAB, 2, "screen", "Win", "bob", 5, write, {"ana", "bob"}, LAB_ID)
        self.screen = screen or FakeScreen()
        client, t = self.run_route(gconsole.watch, {**USER, "username": "bob", "tenant": 9}, "cookie", s["ticket"])
        return s, client, t

    def test_a_view_only_viewer_sees_the_screen_and_what_they_press_never_reaches_the_guest(self):
        self.owner()
        s, client, t = self.join(write=False)
        upgraded(client)
        self.assertEqual(read_frame(client), (2, b"RFB 003.008\n"))
        self.assertEqual(self.opened[-1], (LAB_ID, "2", "3", "vnc"))                    # the owner's lab and pod, not the viewer's
        hello = b"RFB 003.008\n" + b"\x01" + b"\x01"
        request = b"\x03\x01" + struct.pack("!HHHH", 0, 0, 800, 600)
        key = b"\x04\x01\x00\x00" + struct.pack("!I", 0x61)
        pointer = b"\x05\x01" + struct.pack("!HH", 10, 10)
        qemu_key = b"\xff\x00" + struct.pack("!HII", 1, 0x61, 0x1e)
        paste = b"\x06\x00\x00\x00" + struct.pack("!I", 3) + b"rm "
        client.sendall(frame(hello + key + request + pointer + qemu_key + paste + request))
        deadline = time.time() + 5
        while len(b"".join(self.screen.sent)) < len(hello) + 20 and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(b"".join(self.screen.sent), hello + request + request)

    def test_a_view_only_viewer_opens_step_by_step_as_rfb_3_8_goes_and_pictures_flow(self):
        # the screen answers each part only once it has it whole, and the viewer sends each part only after the answer:
        # a filter that holds a part back until a later one comes stalls the view at its first step
        self.owner()
        screen = Rfb38Screen()
        s, client, t = self.join(write=False, screen=screen)
        upgraded(client)
        client.settimeout(5)

        def hear(n):
            got = b""
            while len(got) < n:
                op, data = read_frame(client)
                self.assertNotEqual(op, 8, "the view ended")
                got += data if op in (0, 2) else b""
            return got
        self.assertEqual(hear(12), b"RFB 003.008\n")
        client.sendall(frame(b"RFB 003.008\n"))
        self.assertEqual(hear(2), b"\x01\x01")
        client.sendall(frame(b"\x01"))
        self.assertEqual(hear(4), b"\x00\x00\x00\x00")
        client.sendall(frame(b"\x00"))                                                   # exclusive: passed on as shared
        self.assertEqual(hear(len(Rfb38Screen.INIT)), Rfb38Screen.INIT)
        self.assertEqual(screen.shared, 1)
        request = b"\x03\x01" + struct.pack("!HHHH", 0, 0, 4, 2)
        key = b"\x04\x01\x00\x00" + struct.pack("!I", 0x61)
        pointer = b"\x05\x01" + struct.pack("!HH", 1, 1)
        for before in (b"", key, pointer, b"\xff\x00" + struct.pack("!HII", 1, 0x61, 0x1e)):
            client.sendall(frame(before + request))
            self.assertEqual(hear(len(Rfb38Screen.UPDATE)), Rfb38Screen.UPDATE)              # a picture for each request
        self.assertEqual(screen.messages, [request] * 4)                                # and not one key or click

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_apps_own_rfb_client_opens_a_view_only_share_and_its_keys_never_reach_the_guest(self):
        # the pane's client (app/src/lib/l6b-rfb.js) in node, its bytes carried as the browser's frames
        rfb_js = os.path.abspath(os.path.join(HERE, "..", "..", "app", "src", "lib", "l6b-rfb.js"))
        script = """
import { Rfb } from %s;
const out = (kind, data) => { const b = Buffer.from(data), h = Buffer.alloc(5); h[0] = kind; h.writeUInt32BE(b.length, 1); process.stdout.write(Buffer.concat([h, b])); };
const surface = { resize() {}, blit() {}, copy() {}, cursor() {} };
const rfb = new Rfb({ send: (b) => out(68, b), surface, onState: (s) => out(83, JSON.stringify(s)), onEnd: (why) => out(69, why) });
let buf = Buffer.alloc(0), typed = false;
process.stdin.on("data", (d) => {
  buf = Buffer.concat([buf, d]);
  while (buf.length >= 4 && buf.length >= 4 + buf.readUInt32BE(0)) {
    const n = buf.readUInt32BE(0);
    rfb.feed(new Uint8Array(buf.subarray(4, 4 + n)));
    buf = buf.subarray(4 + n);
    if (rfb.frames >= 2 && !typed) { typed = true; rfb.key(true, 0x61, 0x1e); rfb.key(false, 0x61, 0x1e); rfb.pointer(1, 1, 1); rfb.ask(false); }
    if (rfb.frames >= 4) out(70, String(rfb.frames));
  }
});
""" % json.dumps(__import__("pathlib").Path(rfb_js).as_uri())
        self.owner()
        screen = Rfb38Screen()
        s, client, t = self.join(write=False, screen=screen)
        upgraded(client)
        node = subprocess.Popen(["node", "--input-type=module", "-e", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(node.wait, 5)
        self.addCleanup(node.kill)
        heard, done = [], threading.Event()

        def from_node():
            while True:
                head = node.stdout.read(5)
                if len(head) < 5:
                    return done.set()
                kind, body = head[0], node.stdout.read(struct.unpack("!I", head[1:])[0])
                if kind == 68:
                    client.sendall(frame(body))
                else:
                    heard.append((chr(kind), body.decode()))
                    if kind in (69, 70):
                        return done.set()

        def to_node():
            try:
                while not done.is_set():
                    op, data = read_frame(client)
                    if op == 8:
                        break
                    if op in (0, 2):
                        node.stdin.write(struct.pack("!I", len(data)) + data); node.stdin.flush()
            except (OSError, ConnectionError, ValueError):
                pass
        for f in (from_node, to_node):
            threading.Thread(target=f, daemon=True).start()
        self.assertTrue(done.wait(10), "the app's client never got its pictures: the view stalled")
        self.assertEqual(heard[0], ("S", json.dumps({"width": 4, "height": 2, "name": "Win"}, separators=(",", ":"))))
        self.assertEqual(heard[-1][0], "F", heard)                                         # pictures, no end
        self.assertEqual(screen.shared, 1)
        self.assertTrue(screen.messages and all(m[0] in (0, 2, 3) for m in screen.messages), screen.messages)
        # the 4th picture answers the full request sent after the key and the click: they were on the wire before it
        self.assertEqual(sum(m[:2] == b"\x03\x00" for m in screen.messages), 2, screen.messages)
        client.close()
        t.join(3)

    def test_a_view_only_viewer_that_answers_rfb_3_3_cannot_type_and_its_view_ends(self):
        self.owner()
        s, client, t = self.join(write=False)
        upgraded(client); read_frame(client)
        # 3.3 sends no security type: the screen takes the 13th byte as ClientInit and the 14th as the type of the first
        # message. A lone 0x04 there is a KeyEvent to the screen, and the request after it gives the key's code (0x61)
        request = b"\x03\x00" + struct.pack("!HHHH", 0, 0, 0x6103, 0)
        for piece in (b"RFB 003.003\n\x01", b"\x04", request):
            try:
                client.sendall(frame(piece))
            except OSError:                                                             # the view already ended at the version line
                break
        self.screen.closed.wait(3)
        self.assertEqual(self.screen.sent, [])                                          # not one byte of it reached the screen
        client.settimeout(5)
        try:
            while read_frame(client)[0] != 8:
                pass
        except ConnectionError:                                                         # ended: a close frame or the connection cut
            pass
        t.join(3)
        self.assertEqual(self.screen.sent, [])
        self.assertTrue(self.screen.closed.is_set())

    def test_can_type_passes_everything(self):
        self.owner()
        s, client, t = self.join(write=True)
        upgraded(client); read_frame(client)
        key = b"RFB 003.008\n\x01\x01" + b"\x04\x01\x00\x00" + struct.pack("!I", 0x61)
        client.sendall(frame(key))
        deadline = time.time() + 5
        while len(b"".join(self.screen.sent)) < len(key) and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(b"".join(self.screen.sent), key)

    def test_the_owner_closing_or_a_revoke_ends_the_view(self):
        owner, ot = self.owner()
        s, client, t = self.join(write=False)
        upgraded(client); read_frame(client)
        viewer_screen = self.screen
        owner.sendall(frame(b"", opcode=8))
        ot.join(3)
        self.assertTrue(viewer_screen.closed.wait(3))
        self.assertEqual(read_frame(client)[0], 8)
        t.join(3)
        self.assertEqual(s["state"], "ended")

    def test_no_view_without_the_owners_open_screen_or_of_a_text_console(self):
        s = self.hub.share("ana", LAB, 2, "screen", "Win", "bob", 5, False, {"ana", "bob"}, LAB_ID)
        client, t = self.run_route(gconsole.watch, {**USER, "username": "bob"}, "cookie", s["ticket"])
        self.assertIn("ana has closed that console", self.refusal(client))
        s = self.hub.share("ana", LAB, 1, "console", "R1", "bob", 5, False, {"ana", "bob"}, LAB_ID)
        client, t = self.run_route(gconsole.watch, {**USER, "username": "bob"}, "cookie", s["ticket"])
        self.assertIn("text console", self.refusal(client))
        self.assertEqual(self.opened, [])


class ViewOnly(unittest.TestCase):
    def test_pieces_cut_anywhere_give_the_same_answer(self):
        hello = b"RFB 003.008\n\x01\x01"
        encodings = b"\x02\x00" + struct.pack("!H", 3) + struct.pack("!iii", 16, 5, -258)
        fmt = b"\x00" + b"\x00" * 3 + bytes([32, 24, 0, 1]) + struct.pack("!HHH", 255, 255, 255) + bytes([16, 8, 0]) + b"\x00" * 3
        request = b"\x03\x01" + struct.pack("!HHHH", 0, 0, 1024, 768)
        drop = (b"\x04\x01\x00\x00" + struct.pack("!I", 0xffe3), b"\x05\x00" + struct.pack("!HH", 1, 2), b"\xff\x00" + struct.pack("!HII", 0, 1, 2),
                b"\x06\x00\x00\x00" + struct.pack("!I", 5) + b"hello", b"\xfb\x00" + struct.pack("!HH", 800, 600) + b"\x01\x00" + b"\x00" * 16)
        stream = hello + fmt + encodings + drop[0] + request + drop[1] + drop[2] + request + drop[3] + drop[4] + request
        want = hello + fmt + encodings + request * 3
        for step in (1, 2, 3, 7, 13, len(stream)):
            gate = gconsole.ViewOnly()
            self.assertEqual(b"".join(gate(stream[i:i + step]) for i in range(0, len(stream), step)), want, step)

    def test_a_message_it_does_not_know_ends_the_view(self):
        gate = gconsole.ViewOnly()
        gate(b"RFB 003.008\n\x01\x01")
        with self.assertRaises(ConnectionError):
            gate(b"\x63\x00\x00\x00")
        gate = gconsole.ViewOnly()
        gate(b"RFB 003.008\n\x01\x01")
        with self.assertRaises(ConnectionError):                                       # a QEMU message of a kind it does not know
            gate(b"\xff\x07\x00\x00")

    def test_only_version_3_8_without_a_password_is_a_view(self):
        key = b"\x04\x01\x00\x00" + struct.pack("!I", 0x61)
        for hello in (b"RFB 003.003\n\x01", b"RFB 003.003\n", b"RFB 003.007\n\x01\x01", b"RFB 003.008\n\x02", b"RFB 003.008\n\x00",
                      b"RFB 003.889\n\x01\x01", b"\x04"):
            gate, out = gconsole.ViewOnly(), b""
            with self.assertRaises(ConnectionError, msg=hello):
                for i in range(len(hello + key * 2)):                                   # byte by byte: nothing of a wrong part passes
                    out += gate((hello + key * 2)[i:i + 1])
            self.assertEqual(out, b"RFB 003.008\n" if hello.startswith(b"RFB 003.008\n") else b"", hello)   # a right version line, and only it
        gate = gconsole.ViewOnly()                                                     # ClientInit is always "shared": a viewer never
        self.assertEqual(gate(b"RFB 003.008\n\x01\x00"), b"RFB 003.008\n\x01\x01")  # disconnects the others

    def test_each_handshake_part_passes_as_soon_as_it_checks_out(self):
        # RFB 3.8 waits for the screen's answer between parts: a part held back until the next one stalls the view
        gate = gconsole.ViewOnly()
        self.assertEqual(gate(b"RFB 003.0"), b"")
        self.assertEqual(gate(b"08\n"), b"RFB 003.008\n")
        self.assertEqual(gate(b"\x01"), b"\x01")
        self.assertEqual(gate(b"\x00"), b"\x01")                                          # ClientInit, always shared
        request = b"\x03\x01" + struct.pack("!HHHH", 0, 0, 800, 600)
        self.assertEqual(gate(b"\x04\x01\x00\x00" + struct.pack("!I", 0x61) + request), request)

    def test_pasted_text_is_skipped_by_its_count_and_never_held(self):
        gate = gconsole.ViewOnly()
        gate(b"RFB 003.008\n\x01\x01")
        request = b"\x03\x01" + struct.pack("!HHHH", 0, 0, 800, 600)
        size = 48 * 65536 + 200
        self.assertEqual(gate(b"\x06\x00\x00\x00" + struct.pack("!i", size) + b"x" * 100), b"")
        piece = b"y" * 65536
        for _ in range(size // len(piece)):
            self.assertEqual(gate(piece), b"")
            self.assertLess(len(gate.buf), 64)
        self.assertEqual(gate(b"z" * 100 + request), request)                          # the 100 still owed, then the next message

    def test_pasted_text_longer_than_the_cap_ends_the_view(self):
        for size in (2**31 - 1, -2**31, gconsole.ViewOnly.CUT_MAX + 1):
            gate = gconsole.ViewOnly()
            gate(b"RFB 003.008\n\x01\x01")
            with self.assertRaises(ConnectionError, msg=size):
                gate(b"\x06\x00\x00\x00" + struct.pack("!i", size))


class Frames(unittest.TestCase):
    def test_a_browsers_frames_of_every_size_are_read_back(self):
        a, b = socket.socketpair()
        for data in (b"", b"x", os.urandom(125), os.urandom(126), os.urandom(65535), os.urandom(65536), os.urandom(300001)):
            threading.Thread(target=a.sendall, args=(frame(data),), daemon=True).start()
            self.assertEqual(gconsole.ws_recv(b), (2, data))
            threading.Thread(target=gconsole.ws_send, args=(a, data), daemon=True).start()
            self.assertEqual(gconsole.ws_recv(b), (2, data))
        a.sendall(bytes([0x82, 0x80 | 127]) + struct.pack("!Q", gconsole.WS_MAX + 1) + b"\0\0\0\0")
        with self.assertRaises(ConnectionError):
            gconsole.ws_recv(b)
        a.close(); b.close()


# ---------------------------------------------------------------- the remote desktop gateway
REQUEST = bytes.fromhex("3023" "a00402020d3e" "a2050c03646576" "a3050c03746f6b" "a60d040b" "0300000b06e00000000000")
CR = bytes.fromhex("0300000b06e00000000000")
CC_NLA = bytes.fromhex("030000130ed000001234000201080002000000")
CC_TLS = bytes.fromhex("030000130ed000001234000200080001000000")
CC_PLAIN = bytes.fromhex("030000130ed000001234000200080000000000")
CC_FAILED = bytes.fromhex("030000130ed000001234000300080005000000")


class RdCleanPath(unittest.TestCase):
    def test_a_request_written_by_hand_is_read(self):
        self.assertEqual(gconsole.rdcp_decode(REQUEST), {"version": 3390, "destination": "dev", "proxy_auth": "tok",
                                                          "preconnection_blob": None, "x224": CR})

    def test_anything_else_is_refused(self):
        for bad in (b"", b"\x30", REQUEST[:-3], b"\x03\x00\x00\x0b" + CR, REQUEST.replace(bytes.fromhex("0d3e"), bytes.fromhex("0d3d"))):
            with self.assertRaises(ValueError):
                gconsole.rdcp_decode(bad)

    def test_the_answer_carries_the_guests_packet_and_certificate(self):
        cert = bytes(range(256)) * 3                                                   # longer than a one-byte length
        got = gconsole.rdcp_response(CC_NLA, [cert])
        want = bytes.fromhex("3082033b" "a00402020d3e" "a6150413") + CC_NLA + bytes.fromhex("a782030830820304" "04820300") + cert \
            + bytes.fromhex("a9100c0e") + b"127.0.0.1:3389"
        self.assertEqual(got, want)

    def test_an_error_says_its_code_and_carries_a_refused_negotiation(self):
        self.assertEqual(gconsole.rdcp_error(103, http=409), bytes.fromhex("3015" "a00402020d3e" "a10d300b" "a003020167" "a10402020199"))
        self.assertEqual(gconsole.rdcp_error(2, x224=CC_FAILED),
                         bytes.fromhex("3026" "a00402020d3e" "a1073005" "a003020102" "a6150413") + CC_FAILED)

    def test_what_a_guest_picked(self):
        self.assertEqual(gconsole.negotiated(CC_NLA), ("tls", 2))
        self.assertEqual(gconsole.negotiated(CC_TLS), ("tls", 1))
        self.assertEqual(gconsole.negotiated(CC_PLAIN), ("plain", 0))
        self.assertEqual(gconsole.negotiated(CC_PLAIN[:11]), ("plain", 0))              # an old guest: no negotiation at all
        self.assertEqual(gconsole.negotiated(CC_FAILED), ("failed", 5))
        self.assertEqual(gconsole.negotiated(b"\x03\x00\x00\x0b\x06\xe0" + b"\0" * 5), ("failed", -1))


class Guest:
    """A guest's remote desktop on a loopback port: answers the first packet, then speaks TLS with its own certificate
    and says back what it hears, upper case."""

    def __init__(self, d, answer=CC_NLA):
        cert, key = pairing.ensure_cert(d)
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); self.ctx.load_cert_chain(cert, key)
        self.der = ssl.PEM_cert_to_DER_cert(open(cert).read())
        self.srv = socket.socket(); self.srv.bind(("127.0.0.1", 0)); self.srv.listen(2)
        self.port, self.answer, self.first = self.srv.getsockname()[1], answer, []
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        try:
            c, _ = self.srv.accept()
            self.first.append(c.recv(4096))
            c.sendall(self.answer)
            if gconsole.negotiated(self.answer)[0] != "tls":
                return c.close()
            t = self.ctx.wrap_socket(c, server_side=True)
            for d in iter(lambda: t.recv(4096), b""):
                t.sendall(d.upper())
        except (OSError, ssl.SSLError):
            pass


class Gateway(Base):
    def setUp(self):
        super().setUp()
        self.d = tempfile.mkdtemp(prefix="l6b-rdp-")
        self.addCleanup(shutil.rmtree, self.d, True)

    def start(self, answer=CC_NLA, node="3"):
        self.guest = Guest(self.d, answer)
        self.addCleanup(self.guest.srv.close)

        def opener(lab_id, n, tenant, what):
            self.opened.append((lab_id, str(n), str(tenant), what))
            s = socket.create_connection(("127.0.0.1", self.guest.port), timeout=5); s.settimeout(None)
            return gconsole.Channel(s, b"", "rdp")
        client, t = self.run_route(lambda h, *a: gconsole.rdp(h, *a, opener=opener), USER, "cookie",
                                   {"node": node, "ticket": self.hub.issue("ana", LAB, node)})
        upgraded(client)
        return client, t

    def test_it_goes_to_the_devices_own_remote_desktop_whatever_the_request_names(self):
        client, t = self.start()
        client.sendall(frame(REQUEST))                                                   # it names "dev": never looked up
        op, answer = read_frame(client)
        self.assertEqual(op, 2)
        self.assertEqual(answer, gconsole.rdcp_response(CC_NLA, [self.guest.der]))      # the guest's own answer and certificate
        self.assertEqual(self.guest.first, [CR])                                         # its first packet, as the page sent it
        self.assertEqual(self.opened, [(LAB_ID, "3", "3", "rdp")])                       # found by the ticket's device, nothing else
        client.sendall(frame(b"hello rdp"))
        self.assertEqual(read_frame(client), (2, b"HELLO RDP"))                          # through the TLS this server holds with the guest
        big = bytes(range(97, 123)) * 4000
        client.sendall(frame(big))
        got = b""
        while len(got) < len(big):
            got += read_frame(client)[1]
        self.assertEqual(got, big.upper())
        client.sendall(frame(b"", opcode=8)); t.join(3)

    def test_a_guest_that_refuses_or_only_speaks_the_old_encryption_is_said_as_a_negotiation_error(self):
        for answer in (CC_FAILED, CC_PLAIN):
            client, t = self.start(answer)
            client.sendall(frame(REQUEST))
            self.assertEqual(read_frame(client), (2, gconsole.rdcp_error(2, http=426, x224=answer)))   # 426: the pane names the guest setting
            self.assertEqual(read_frame(client)[0], 8)
            t.join(3)

    def test_a_first_message_that_is_no_request_and_a_guest_that_does_not_answer(self):
        client, t = self.start()
        client.sendall(frame(b"\x03\x00\x00\x0b" + CR))
        self.assertEqual(read_frame(client), (2, gconsole.rdcp_error(1, http=400)))
        t.join(3)
        self.assertEqual(self.opened, [])

        def down(*a):
            raise Fail(409, "start the device first")
        client, t = self.run_route(lambda h, *a: gconsole.rdp(h, *a, opener=down), USER, "cookie",
                                   {"node": "3", "ticket": self.hub.issue("ana", LAB, "3")})
        upgraded(client)
        client.sendall(frame(REQUEST))
        self.assertEqual(read_frame(client), (2, gconsole.rdcp_error(103, http=409)))

    def test_a_guest_that_says_nothing_is_said_in_time(self):
        silent = socket.socket(); silent.bind(("127.0.0.1", 0)); silent.listen(1)       # takes the connection, never answers
        self.addCleanup(silent.close)

        def opener(*a):
            s = socket.create_connection(silent.getsockname(), timeout=5); s.settimeout(None)
            return gconsole.Channel(s, b"", "rdp")
        with patch.object(gconsole, "FIRST_S", 0.5):
            client, t = self.run_route(lambda h, *a: gconsole.rdp(h, *a, opener=opener), USER, "cookie",
                                       {"node": "3", "ticket": self.hub.issue("ana", LAB, "3")})
            upgraded(client)
            client.settimeout(10)
            began = time.monotonic()
            client.sendall(frame(REQUEST))
            self.assertEqual(read_frame(client), (2, gconsole.rdcp_error(103, http=503)))
            self.assertLess(time.monotonic() - began, 5)
            t.join(5)
        self.assertFalse(t.is_alive())

    def test_only_a_device_with_an_rdp_console_and_only_with_a_ticket(self):
        client, t = self.run_route(gconsole.rdp, USER, "cookie", {"node": "2", "ticket": self.hub.issue("ana", LAB, "2")})
        self.assertIn("no remote desktop console", self.refusal(client))
        client, t = self.run_route(gconsole.rdp, USER, "cookie", {"node": "3"})
        self.assertIn("one-time ticket", self.refusal(client))


# ---------------------------------------------------------------- through a real agent listener
class Screen:
    def __init__(self, path):
        self.srv = socket.socket(socket.AF_UNIX); self.srv.bind(path); self.srv.listen(4)
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            c.sendall(b"RFB 003.008\n")
            threading.Thread(target=lambda c=c: [c.sendall(d[::-1]) for d in iter(lambda: c.recv(65536), b"")], daemon=True).start()


class ThroughTheAgent(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="l6b-agent-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.master, self.agent = os.path.join(self.d, "m"), os.path.join(self.d, "a")
        os.makedirs(self.master); os.makedirs(self.agent)
        pki.ensure_ca(self.master)
        self.cert, self.key = pki.server_files(self.master)
        shutil.copy(os.path.join(self.master, "ca.pem"), os.path.join(self.agent, "ca.pem"))
        self.info = {"kind": "vnc", "vnc": os.path.join(self.d, "vnc.sock"), "spice": None, "rdp": None}
        self.screen = Screen(self.info["vnc"])

        def find(req):
            if req["node"] != 2:
                raise display.Refused("that device is not running on this machine")
            return self.info
        self.srv = pairing._serve(self.agent, 0, "127.0.0.1", {("POST", "/display"): display.route(find)},
                                  client_ca=os.path.join(self.agent, "ca.pem"))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        for end in (self.screen.srv.close, self.srv.server_close, self.srv.shutdown):
            self.addCleanup(end)
        self.port = self.srv.server_address[1]
        self.fp = pki.fingerprint(os.path.join(self.agent, "listen.pem"))

    def test_one_thread_at_a_time_inside_a_tls_connection(self):
        """Duet B-617: a screen read in one thread while another wrote broke the TLS records now and then."""
        import ssl
        inside, both, guard = {}, [], threading.Lock()

        def watched(real):
            def go(sock, *a, **k):
                with guard:
                    inside[id(sock)] = inside.get(id(sock), 0) + 1
                    if inside[id(sock)] > 1:
                        both.append(real.__name__)
                try:
                    return real(sock, *a, **k)
                finally:
                    with guard:
                        inside[id(sock)] -= 1
            return go
        with patch.object(ssl.SSLSocket, "read", watched(ssl.SSLSocket.read)), patch.object(ssl.SSLSocket, "send", watched(ssl.SSLSocket.send)):
            ch = gconsole.agent_channel("127.0.0.1", self.port, self.cert, self.key, self.fp, {"lab": LAB_ID, "node": 2, "what": "vnc"})
            got, want = bytearray(), 12 + (3 << 20)

            def read():
                while len(got) < want:
                    data = ch.recv()
                    if not data:
                        break
                    got.extend(data)
            t = threading.Thread(target=read, daemon=True)
            t.start()
            for _ in range(48):
                ch.sendall(b"x" * 65536)
            t.join(20)
            self.assertEqual((len(got), both), (want, []))
            ch.settimeout(0.2)
            with self.assertRaises(OSError):                  # still a wait with an end, where one is set
                ch.recv()
            ch.close()

    def test_the_screen_arrives_and_what_is_sent_reaches_it(self):
        ch = gconsole.agent_channel("127.0.0.1", self.port, self.cert, self.key, self.fp, {"lab": LAB_ID, "node": 2, "what": "vnc"})
        self.assertEqual(ch.proto, "vnc")
        got = b""
        while len(got) < 12:
            got += ch.recv(12 - len(got))
        self.assertEqual(got, b"RFB 003.008\n")
        ch.sendall(b"abcdef")
        got = b""
        while len(got) < 6:
            got += ch.recv(6)
        self.assertEqual(got, b"fedcba")
        ch.close()

    def test_the_agents_refusal_is_the_sentence_and_another_machines_certificate_is_not_trusted(self):
        with self.assertRaises(Fail) as e:
            gconsole.agent_channel("127.0.0.1", self.port, self.cert, self.key, self.fp, {"lab": LAB_ID, "node": 5, "what": "vnc"})
        self.assertEqual((e.exception.code, e.exception.msg), (409, "that device is not running on this machine"))
        with self.assertRaisesRegex(Fail, "did not show its own certificate"):
            gconsole.agent_channel("127.0.0.1", self.port, self.cert, self.key, "0" * 64, {"lab": LAB_ID, "node": 2, "what": "vnc"})
        port = held_port(self)                           # bound, never listening: refused, and no other run can take it
        with self.assertRaisesRegex(Fail, "did not answer"):
            gconsole.agent_channel("127.0.0.1", port, self.cert, self.key, self.fp, {"lab": LAB_ID, "node": 2, "what": "vnc"})

    def test_an_agent_from_before_screens_is_named_as_that(self):
        old = pairing._serve(self.agent, 0, "127.0.0.1", {}, client_ca=os.path.join(self.agent, "ca.pem"))
        threading.Thread(target=old.serve_forever, daemon=True).start()
        self.addCleanup(old.server_close); self.addCleanup(old.shutdown)
        with self.assertRaisesRegex(Fail, "older than graphical consoles"):
            gconsole.agent_channel("127.0.0.1", old.server_address[1], self.cert, self.key, self.fp, {"lab": LAB_ID, "node": 2, "what": "vnc"})

    def test_a_browser_page_through_the_whole_path(self):
        """Ticket, WebSocket, this server, the agent's listener, the screen's socket: and back."""
        hub = Hub()
        member = types.SimpleNamespace(caps={"agent_port": self.port}, fp=self.fp, name="hp")
        ctl = types.SimpleNamespace(dir=self.master, agent_port=1, store=types.SimpleNamespace(get=lambda mid: member),
                                    console_target=lambda lab, node, port: {"member": "m1", "name": "hp", "host": "127.0.0.1", "port": port, "reason": ""})
        cl = types.SimpleNamespace(CTL=ctl)
        with patch.object(term, "hub", hub), patch.object(term, "SESSIONS", {}), patch.object(gconsole, "need_lab", lambda u: u["lab"]), \
                patch.object(gconsole, "lab_nodes", lambda lab: NODES), patch.object(gconsole, "lab_uuid", lambda lab, c: LAB_ID), \
                patch.object(gconsole, "console_port_of", lambda lab, n, t=None: 33000), patch.object(gconsole, "_cluster", lambda: cl):
            h, client = handler()
            t = threading.Thread(target=gconsole.screen, args=(h, USER, "c", {"node": "2", "ticket": hub.issue("ana", LAB, "2")}), daemon=True)
            t.start()
            upgraded(client)
            self.assertEqual(read_frame(client), (2, b"RFB 003.008\n"))
            client.sendall(frame(b"0123456789"))
            self.assertEqual(read_frame(client), (2, b"9876543210"))
            client.sendall(frame(b"", opcode=8))
            t.join(5)
            self.assertFalse(t.is_alive())
            client.close()


class OpenScreen(unittest.TestCase):
    def ctl(self, target, member=None):
        return types.SimpleNamespace(CTL=types.SimpleNamespace(dir="/x", agent_port=8491, console_target=lambda lab, node, port: target,
                                                               store=types.SimpleNamespace(get=lambda mid: member)))

    def test_a_device_on_an_agent_is_asked_of_that_agent_with_its_pinned_certificate(self):
        asked = []
        member = types.SimpleNamespace(caps={"agent_port": 9000}, fp="ff", name="hp")
        cl = self.ctl({"member": "m1", "name": "hp", "host": "10.0.0.5", "port": 33000, "reason": ""}, member)
        with patch.object(gconsole, "console_port_of", lambda lab, n, t=None: 33000), patch.dict(sys.modules, {"pki": types.SimpleNamespace(server_files=lambda d: ("c", "k"))}):
            got = gconsole.open_screen(LAB_ID, "2", "3", "native", cl=cl, channel=lambda *a: asked.append(a) or "channel")
        self.assertEqual(got, "channel")
        self.assertEqual(asked, [("10.0.0.5", 9000, "c", "k", "ff", {"lab": LAB_ID, "node": 2, "what": "native"})])

    def test_a_machine_that_cannot_be_reached_or_a_stopped_device_is_said(self):
        cl = self.ctl({"member": "m1", "name": "hp", "host": "10.0.0.5", "port": 33000, "reason": "hp is offline"})
        with patch.object(gconsole, "console_port_of", lambda lab, n, t=None: 33000), self.assertRaisesRegex(Fail, "hp is offline"):
            gconsole.open_screen(LAB_ID, "2", "3", "vnc", cl=cl)

    def test_a_device_no_agent_holds_has_no_screen(self):
        with patch.object(gconsole, "console_port_of", lambda lab, n, t=None: 33000), self.assertRaisesRegex(Fail, "start the device first"):
            gconsole.open_screen(LAB_ID, "2", "3", "vnc", cl=self.ctl(None))


# ---------------------------------------------------------------- desktop clients
class Links(unittest.TestCase):
    def test_the_link_each_console_opens(self):
        self.assertEqual(gconsole.native_url("lab.example", 32897, "vnc"), "vnc://lab.example:32897")
        self.assertEqual(gconsole.native_url("lab.example", 32897, "spice"), "spice://lab.example:32897")
        self.assertEqual(gconsole.native_url("10.0.0.1", 32897, "rdp"), "rdp://full%20address=s:10.0.0.1:32897")
        self.assertEqual(gconsole.native_url("lab.example", 32897, "telnet"), "telnet://lab.example:32897")

    def test_a_spice_console_is_spice_only_where_the_devices_machine_serves_it(self):
        self.assertEqual(gconsole.native_proto("spice", {"kinds": ["vnc", "spice"], "spice": True}), "spice")
        self.assertEqual(gconsole.native_proto("spice", {"kinds": ["vnc", "spice"], "spice": False}), "vnc")
        self.assertEqual(gconsole.native_proto("spice", None), "vnc")
        self.assertEqual([gconsole.native_proto(k, None) for k in ("vnc", "rdp", None)], ["vnc", "rdp", "telnet"])

    def test_the_servers_name_is_the_one_the_page_used(self):
        for headers, want in (({"Host": "lab.example:8080"}, "lab.example"), ({"Host": "127.0.0.1:8490", "X-Forwarded-Host": "10.1.2.3"}, "10.1.2.3"),
                              ({"Host": "[fd00::1]:443"}, "[fd00::1]"), ({"Host": "twinax"}, "twinax")):
            self.assertEqual(gconsole._server_name(types.SimpleNamespace(headers=headers)), want)

    def describe(self, node, running=True, cap={"kinds": ["vnc", "spice", "rdp"], "spice": False}):
        member = types.SimpleNamespace(caps={"display": cap} if cap is not None else {})
        cl = types.SimpleNamespace(member_of=lambda lab, n: "m1", CTL=types.SimpleNamespace(store=types.SimpleNamespace(get=lambda mid: member),
                                                                                           is_running_remote=lambda lab, n: running))
        with patch.object(gconsole, "console_port_of", lambda lab, n, t=None: 32768 + 128 * int(t) + int(n)):
            return gconsole.describe(LAB, LAB_ID, "3", node, NODES[node], cl, "lab.example")

    def test_what_a_pane_is_told_before_it_connects(self):
        self.assertEqual(self.describe("2"), {"node": 2, "name": "Win", "kind": "vnc", "running": True, "port": 33154, "protocols": ["vnc"],
                                              "native": "vnc", "url": "vnc://lab.example:33154", "reason": ""})
        d = self.describe("3")
        self.assertEqual((d["kind"], d["protocols"], d["url"]), ("rdp", ["rdp", "vnc"], "rdp://full%20address=s:lab.example:33155"))
        self.assertEqual(self.describe("4")["url"], "vnc://lab.example:33156")          # a spice console on a QEMU without SPICE
        self.assertEqual(self.describe("4", cap={"kinds": ["vnc", "spice"], "spice": True})["url"], "spice://lab.example:33156")
        self.assertEqual(self.describe("1")["url"], "telnet://lab.example:33153")
        self.assertEqual(self.describe("2", running=False)["reason"], "start the device first")
        self.assertIn("cannot show a rdp console", self.describe("3", cap={"kinds": ["vnc", "spice"], "spice": False})["reason"])

    def test_which_agent_can_build_a_console(self):
        full = {"display": {"kinds": ["vnc", "spice", "rdp"], "spice": False}}
        self.assertEqual([gconsole.can_build(NODES[n], full) for n in "1234"], ["", "", "", ""])
        self.assertIn("older than graphical consoles", gconsole.can_build(NODES["2"], {"kvm": True}))
        self.assertIn("cannot show a rdp console", gconsole.can_build(NODES["3"], {"display": {"kinds": ["vnc", "spice"]}}))
        self.assertEqual(gconsole.can_build(NODES["1"], {}), "")                         # a text console needs nothing
        self.assertIn("text console only", gconsole.can_build({"type": "iol", "console": "vnc"}, full))
        self.assertEqual(gconsole.can_build({"type": "docker", "console": "rdp"}, full), "")


class Relay(unittest.TestCase):
    def free(self):
        # below the range the kernel gives outgoing connections: no connection on this machine takes the port between
        # here and the relay's bind (a port from bind(0) did, now and then, while other suites ran)
        try:
            with open("/proc/sys/net/ipv4/ip_local_port_range") as f:
                low = int(f.read().split()[0])
        except (OSError, ValueError, IndexError):
            low = 32768
        taken = self.__dict__.setdefault("_ports", set())
        for _ in range(500):
            port = random.randrange(10000, low)
            if port in taken:
                continue
            s = socket.socket()
            try:
                s.bind(("0.0.0.0", port))
            except OSError:
                continue
            finally:
                s.close()
            taken.add(port)
            return port
        raise OSError("no free port below the outgoing range")

    def test_a_desktop_client_reaches_the_screen_and_a_stopped_device_frees_its_port(self):
        opened = []

        def opener(target):
            opened.append(target)
            return FakeScreen(say=(b"RFB 003.008\n",))
        r, port = gconsole.NativeRelay(opener, lambda a, t: True, bind="127.0.0.1"), self.free()
        r.sync({port: (LAB_ID, 2, 0)})
        c = socket.create_connection(("127.0.0.1", port), timeout=3)
        self.assertEqual(c.recv(12), b"RFB 003.008\n")
        self.assertEqual(opened, [(LAB_ID, 2, 0)])
        self.assertEqual(r.ports(), {port: (LAB_ID, 2, 0)})
        c.close()
        r.sync({})
        time.sleep(0.1)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=1)

    def test_a_link_with_an_ipv6_address_reaches_the_screen_too(self):
        """Audit 12-08, M91: a page reached over IPv6 gives a link with an IPv6 address; the listener was IPv4 only."""
        if not socket.has_ipv6:
            self.skipTest("no IPv6 in this Python")
        try:
            socket.create_server(("::1", 0), family=socket.AF_INET6).close()
        except OSError:
            self.skipTest("no IPv6 on this machine")
        peers = []
        r, port = gconsole.NativeRelay(lambda t: FakeScreen(say=(b"RFB 003.008\n",)), lambda a, t: peers.append(a) or True), self.free()
        r.sync({port: (LAB_ID, 2, 0)})
        try:
            for host in ("::1", "127.0.0.1"):
                c = socket.create_connection((host, port), timeout=3)
                self.assertEqual(c.recv(12), b"RFB 003.008\n", host)
                c.close()
        finally:
            r.sync({})
        self.assertIn("127.0.0.1", [gconsole._plain(a) for a in peers])          # an IPv4 caller as its plain address

    def test_a_server_with_no_ipv6_in_its_kernel_listens_on_ipv4(self):
        """Round 3, C2-N1: there the socket itself is refused (errno 97), outside the fall back: nothing listened, and the log
        said the port was in use."""
        real = socket.socket

        def no6(family=socket.AF_INET, *a, **k):
            if family == socket.AF_INET6:
                raise OSError(97, "Address family not supported by protocol")
            return real(family, *a, **k)
        r, port = gconsole.NativeRelay(lambda t: FakeScreen(say=(b"RFB 003.008\n",)), lambda a, t: True), self.free()
        with patch.object(gconsole.socket, "socket", no6), patch.object(gconsole.socket, "has_ipv6", True):
            s = r._listen(port)
        self.assertEqual((s.family, s.getsockname()), (socket.AF_INET, ("0.0.0.0", port)))
        s.close()

    def test_a_port_something_here_holds_is_left_alone_and_a_screen_that_cannot_open_closes_the_client(self):
        held = socket.socket(); held.bind(("127.0.0.1", 0)); held.listen(1)
        r = gconsole.NativeRelay(lambda t: (_ for _ in ()).throw(Fail(409, "start the device first")), lambda a, t: True,
                                bind="127.0.0.1")
        r.sync({held.getsockname()[1]: (LAB_ID, 2, 0)})
        self.assertEqual(r.ports(), {})
        port = self.free()
        r.sync({port: (LAB_ID, 2, 0)})
        c = socket.create_connection(("127.0.0.1", port), timeout=3)
        self.assertEqual(c.recv(10), b"")
        c.close(); r.stop(); held.close()

    def test_the_services_relay_listens_on_running_screens_only_for_signed_in_peers_and_caps_each_port(self):
        port, text_port = self.free(), self.free()
        devices = [{"lab": LAB_ID, "node": 2, "tenant": 3, "console": "vnc", "console_port": port},
                   {"lab": LAB_ID, "node": 1, "tenant": 3, "console": "telnet", "console_port": text_port}]
        ctl = types.SimpleNamespace(store=types.SimpleNamespace(all=lambda: [types.SimpleNamespace(id="m1")]), _unusable=lambda m, s: "",
                                    desired=types.SimpleNamespace(get=lambda mid: {"devices": devices}), is_running_remote=lambda lab, n: True)
        stop, synced, screens = threading.Event(), threading.Event(), []

        def sleep(s):                                                                   # one pass of the service's loop, then
            synced.set()                                                                # it ends when the test does
            if stop.wait(0.05):
                raise SystemExit

        def whoami(cookie):
            if cookie != "live":
                raise Fail(401, "your session has ended; sign in again")
            return {"username": "ana"}

        def opener(lab_id, node, tenant, what, **k):
            screens.append((lab_id, node, tenant, what))
            return FakeScreen(say=(b"RFB 003.008\n",))
        patches = [patch.object(gconsole, "_cluster", lambda: types.SimpleNamespace(CTL=ctl)), patch.object(gconsole, "open_screen", opener),
                   patch.object(gconsole, "_seen", {}), patch.object(gconsole.core, "whoami", whoami, create=True)]
        for p in patches:
            p.start(); self.addCleanup(p.stop)
        relay = gconsole.start(sleep=sleep)
        loop = next(t for t in threading.enumerate() if t.name == "screen-relay")

        def end():                                                                      # the loop first: it never listens again
            stop.set(); loop.join(5); relay.stop()
        self.addCleanup(end)
        self.assertTrue(synced.wait(5))
        self.assertIs(relay.peer_ok, gconsole.peer_signed_in)                          # never the open mode
        self.assertEqual(relay.ports(), {port: (LAB_ID, 2, 3)})                         # a running screen's port; never a text console's

        def tries():
            c = socket.create_connection(("127.0.0.1", port), timeout=3)
            c.settimeout(3)
            return c, c.recv(12)
        c, got = tries()
        self.assertEqual(got, b"")                                                      # nobody signed in from here
        c.close()
        here = types.SimpleNamespace(client_address=("127.0.0.1", 40000), headers={})
        gconsole.signed_in_from(here, LAB_ID, 3, "ended", [2])
        c, got = tries()
        self.assertEqual(got, b"")                                                      # a session that has ended
        c.close()
        self.assertEqual(screens, [])
        gconsole.signed_in_from(here, LAB_ID, 3, "live", [2])
        held = []
        for _ in range(gconsole.NativeRelay.PER_PORT):
            c, got = tries()
            self.assertEqual(got, b"RFB 003.008\n")                                    # signed in: the screen, up to the cap at once
            held.append(c)
        c, got = tries()
        self.assertEqual(got, b"")                                                      # one more: closed, no screen opened
        c.close()
        self.assertEqual(screens, [(LAB_ID, 2, 3, "native")] * gconsole.NativeRelay.PER_PORT)
        for c in held:
            c.close()
        with self.assertRaises(TypeError):
            gconsole.NativeRelay(lambda t: None)

    def test_only_an_address_signed_in_to_that_lab_reaches_its_screen(self):
        opened = []

        def opener(target):
            opened.append(target)
            return FakeScreen(say=(b"RFB 003.008\n",))
        p = patch.object(gconsole, "_seen", {}); p.start(); self.addCleanup(p.stop)
        r, port = gconsole.NativeRelay(opener, lambda a, t: gconsole.peer_signed_in(a, t, live=lambda c: c == "live")), self.free()
        r.bind = "127.0.0.1"
        self.addCleanup(r.stop)
        r.sync({port: (LAB_ID, 2, 3)})

        def tries():
            c = socket.create_connection(("127.0.0.1", port), timeout=3)
            try:
                return c.recv(12)
            finally:
                c.close()
        here = types.SimpleNamespace(client_address=("127.0.0.1", 40000), headers={})
        self.assertEqual(tries(), b"")                                                  # nobody signed in from here
        gconsole.signed_in_from(here, "another-lab", 3, "live", [2])
        gconsole.signed_in_from(here, LAB_ID, 4, "live", [2])
        gconsole.signed_in_from(here, LAB_ID, 3, "live", [1, 3])                        # audit 12-08, M52: the door is one device's
        self.assertEqual(tries(), b"")                                                  # another lab, another pod, another device
        gconsole.signed_in_from(here, LAB_ID, "3", "ended", [2])
        self.assertEqual(tries(), b"")                                                  # a session that has ended
        self.assertEqual(opened, [])
        gconsole.signed_in_from(here, LAB_ID, "3", "live", ["2"])
        self.assertEqual(tries(), b"RFB 003.008\n")
        self.assertEqual(opened, [(LAB_ID, 2, 3)])
        self.assertLessEqual(gconsole.SIGNED_IN_S, 60)                                  # the minute a client needs, not ten
        later = lambda: time.monotonic() + gconsole.SIGNED_IN_S + 1
        self.assertFalse(gconsole.peer_signed_in("127.0.0.1", (LAB_ID, 2, 3), live=lambda c: True, now=later))   # too long ago

    def test_the_address_is_the_web_servers_word_only_for_a_request_it_passed_on(self):
        with patch.object(gconsole.core, "client_ip", lambda h: h.get("X-Forwarded-For", "").split(",")[-1].strip(), create=True):
            for addr, headers, want in ((("127.0.0.1", 1), {"X-Forwarded-For": "10.0.0.7"}, "10.0.0.7"),
                                        (("10.0.0.9", 1), {"X-Forwarded-For": "10.0.0.7"}, "10.0.0.9"),     # a direct peer cannot name another
                                        (("::ffff:10.0.0.9", 1), {}, "10.0.0.9"), (("127.0.0.1", 1), {}, "127.0.0.1")):
                self.assertEqual(gconsole.client_address(types.SimpleNamespace(client_address=addr, headers=headers)), want)

    def test_connections_on_one_port_are_capped(self):
        screens = []

        def opener(target):
            screens.append(FakeScreen(say=(b"RFB 003.008\n",)))
            return screens[-1]
        r, port = gconsole.NativeRelay(opener, lambda a, t: True, bind="127.0.0.1"), self.free()
        self.addCleanup(r.stop)
        r.sync({port: (LAB_ID, 2, 0)})
        held = []
        self.assertGreaterEqual(r.PER_PORT, 8)                                       # a SPICE client's channels all get in (C2-09)
        for _ in range(r.PER_PORT):
            held.append(socket.create_connection(("127.0.0.1", port), timeout=3))
            self.assertEqual(held[-1].recv(12), b"RFB 003.008\n")
        extra = socket.create_connection(("127.0.0.1", port), timeout=3)
        self.assertEqual(extra.recv(12), b"")                                         # one too many: closed, no screen opened
        self.assertEqual(len(screens), r.PER_PORT)
        held.pop().close()
        deadline = time.time() + 3
        while r.busy[port] >= r.PER_PORT and time.time() < deadline:
            time.sleep(0.02)
        again = socket.create_connection(("127.0.0.1", port), timeout=3)
        self.assertEqual(again.recv(12), b"RFB 003.008\n")
        for c in held + [extra, again]:
            c.close()

    def test_only_running_devices_with_a_screen_and_never_a_port_a_text_console_has(self):
        def dev(node, console, port, lab=LAB_ID):
            return {"lab": lab, "node": node, "console": console, "console_port": port}
        members = [types.SimpleNamespace(id="m1"), types.SimpleNamespace(id="m2"), types.SimpleNamespace(id="off")]
        desired = {"m1": [dev(1, "telnet", 33153), dev(2, "vnc", 33154), dev(3, "rdp", 33155), dev(9, "vnc", 33161)],
                   "m2": [dev(4, "spice", 33156), dev(2, "telnet", 33161, "other-lab")], "off": [dev(5, "vnc", 33157)]}
        ctl = types.SimpleNamespace(store=types.SimpleNamespace(all=lambda: members), _unusable=lambda m, start: "offline" if m.id == "off" else "",
                                    desired=types.SimpleNamespace(get=lambda mid: {"devices": desired[mid]}),
                                    is_running_remote=lambda lab, node: node != 3)
        self.assertEqual(gconsole.wanted(ctl), {33154: (LAB_ID, 2, 3), 33156: (LAB_ID, 4, 3)})    # pod 3: 32768 + 128*3 + node
        # A2: a port handed out above every pod's block says nothing of its user: the record's tenant, else the engine's
        desired["m1"] += [{**dev(7, "vnc", 40001), "tenant": 3}, dev(8, "vnc", 40002, "lab-b")]
        with patch.object(gconsole.core, "tenant_of", lambda lab, node, pods=None: 5 if lab == "lab-b" else None, create=True):
            got = gconsole.wanted(ctl)
        self.assertEqual((got[40001], got[40002]), ((LAB_ID, 7, 3), ("lab-b", 8, 5)))
        desired["m1"] = desired["m1"][:-2]
        with patch.object(gconsole, "_seen", {}):                                       # the seam: a pod-3 account's links page
            gconsole.signed_in_from(types.SimpleNamespace(client_address=("127.0.0.1", 1), headers={}), LAB_ID, "3", "live", [2])
            self.assertTrue(gconsole.peer_signed_in("127.0.0.1", gconsole.wanted(ctl)[33154], live=lambda c: True))
        desired["m1"][1]["tenant"] = 5                                                  # a record that names its pod keeps it
        self.assertEqual(gconsole.wanted(ctl)[33154], (LAB_ID, 2, 5))
        ctl.store.all = lambda: 1 / 0
        with self.assertLogs("twinax.gconsole", "ERROR"):                                # said in the journal, never a crash of the relay
            self.assertEqual(gconsole.wanted(ctl), {})


if __name__ == "__main__":
    unittest.main()

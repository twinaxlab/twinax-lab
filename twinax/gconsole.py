"""Graphical consoles: a device's screen in the browser (VNC), a guest's own remote desktop (RDP), and the links a desktop
client opens (vnc://, spice://, rdp://).

A screen is never on a port of the network on the machine that runs the device (agent/display.py): this server is the
only one that reaches it, through the device's agent, and hands it on in three ways.

    ws(s)://server/api/twinax/term?node=N&mode=screen&ticket=T     the screen as VNC (RFB), byte for byte, in binary frames
    ws(s)://server/api/twinax/term?node=N&mode=rdp&ticket=T        the guest's remote desktop: an RDCleanPath gateway (the
                                                                 first message asks, the answer carries the guest's
                                                                 certificate, then RDP bytes inside the guest's TLS)
    <server>:<the device's console port>                         the same for a desktop client (NativeRelay): VNC, SPICE
                                                                 where the device's QEMU serves it, or RDP; only for a
                                                                 peer signed in to that lab, on the ports of screens that
                                                                 run (start(), called by the service)
The two WebSockets are the terminal's own route (term.py hands them here): the same one-time ticket, the same Origin
check, the same sign-in and the same lab permissions as a text console; `share=` joins another user's open screen with
their share ticket, view only unless they allowed typing (a view-only viewer's keys and pointer are dropped HERE).
A refusal is one text frame {"error": sentence} and the close; a screen that opens carries binary frames only.

    GET  /console/screen?node=N       {node, kind, running, protocols, reason}: what a pane shows before it connects
    GET  /console/links               [{node, name, kind, running, port, url}]: every device's console as a link a
                                      desktop client opens (the app's "Open all consoles" and "In my own app")
"""
import hashlib, json, logging, os, socket, ssl, struct, sys, threading, time

import core
import term                       # the terminal's WebSocket handshake, its table of open consoles and its ticket hub
from core import Fail, need_lab, lab_uuid, lab_nodes, console_port_of

TicketError = term.TicketError     # the very class the terminal's ticket hub raises

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
import display                    # the agent's side of the same thing: the kinds, and what a request says
import twinaxnames                  # the console port's numbering (the old number a port was made from: pair)

log = logging.getLogger("twinax.gconsole")
if not log.handlers:              # its lines say why a screen was refused; the root logger passes only warnings, so they were
    log.addHandler(logging.StreamHandler())       # never seen (12-14: a lane's refused screen gave no reason; as cluster.log)
    log.setLevel(logging.INFO)
    log.propagate = False
BUF = 1 << 16
WS_MAX = 4 << 20                  # a frame larger than this is refused before its payload is read (as term.py)
PING_S = 20                       # a screen nobody touches still says it is there (proxies close a silent WebSocket)
SEND_TIMEOUT_S = 30               # a viewer that takes nothing this long is cut off: the screen is never held for it
FIRST_S = 15                      # how long the first message of a remote desktop (its request) may take
MODES = ("screen", "rdp")         # the terminal route's modes that are this module's


def kind_of(node):
    """"vnc" | "spice" | "rdp" for a device whose console is a screen, None for a text console."""
    return display.kind((node or {}).get("console"))


# ---------------------------------------------------------------- the screen's byte stream
class Channel:
    """One open screen: recv(n), sendall(bytes), close(). `proto` = what it speaks ("vnc", "spice", "rdp")."""

    def __init__(self, sock, first=b"", proto="vnc"):
        self.sock, self.first, self.proto = sock, first, proto
        self._closed = False

    def recv(self, n=BUF):
        if self.first:
            data, self.first = self.first[:n], self.first[n:]
            return data
        return self.sock.recv(n)

    def sendall(self, data):
        self.sock.sendall(data)

    def settimeout(self, t):
        self.sock.settimeout(t)

    def close(self):
        if self._closed:
            return
        self._closed = True
        for end in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
            try:
                end()
            except OSError:
                pass


def _head(sock, limit=16384):
    """An HTTP answer's head, read off a socket -> (status, {header: value}, the bytes that came after it)."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        if len(buf) > limit:
            raise OSError("the agent's answer has no end")
        chunk = sock.recv(4096)
        if not chunk:
            raise OSError("the agent closed the connection")
        buf += chunk
    head, rest = buf.split(b"\r\n\r\n", 1)
    lines = head.decode("latin-1").split("\r\n")
    status = int(lines[0].split()[1])
    return status, {k.strip().lower(): v.strip() for k, _, v in (l.partition(":") for l in lines[1:])}, rest


def agent_channel(addr, port, cert, key, fp, req, connect=socket.create_connection, timeout=5):
    """The screen of a device on the agent at addr:port, asked over the cluster's own connection (this server's
    certificate, the agent's pinned by `fp`): POST /display, and the connection is the screen from the answer's head on.
    -> Channel; Fail with the agent's sentence."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE                       # pinned by its fingerprint below, as every call to an agent
    ctx.load_cert_chain(cert, key)
    try:
        raw = connect((addr, int(port)), timeout=timeout)
    except OSError as e:
        raise Fail(503, f"the machine the device runs on did not answer: {e}")
    s = None
    try:
        s = ctx.wrap_socket(raw)
        if fp and hashlib.sha256(s.getpeercert(binary_form=True)).hexdigest() != fp:
            raise Fail(503, "the machine the device runs on did not show its own certificate")
        body = json.dumps(req).encode()
        s.sendall(b"POST /display HTTP/1.1\r\nHost: agent\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        status, headers, rest = _head(s)
        if status != 200:
            n = int(headers.get("content-length") or 0)
            while len(rest) < n:
                more = s.recv(n - len(rest))
                if not more:
                    break
                rest += more
            try:
                why = json.loads(rest or b"{}").get("error") or f"HTTP {status}"
            except ValueError:
                why = f"HTTP {status}"
            if status == 404 and why == "unknown":        # the agent's answer to a route it does not have (agent/pairing.py)
                why = "the agent on the machine this device runs on is older than graphical consoles: update that machine's agent"
            raise Fail(status if status in (400, 403, 409) else 503, why)
        s.settimeout(None)
        for opt in ((socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1), (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)):
            try:
                s.setsockopt(*opt)
            except OSError:
                pass
        return Channel(s, rest, headers.get("x-twinax-display") or "vnc")
    except Fail:
        (s or raw).close()
        raise
    except (OSError, ValueError, IndexError) as e:
        (s or raw).close()
        raise Fail(503, f"the device's screen could not be asked of that machine: {e}")


def _cluster():
    cl = sys.modules.get("cluster")
    return cl if cl is not None and getattr(cl, "CTL", None) is not None else None


def open_screen(lab_id, node, tenant, what, cl=None, channel=agent_channel):
    """The screen of a running device -> Channel. `what`: "vnc" (the browser's), "rdp", or "native" (a desktop client's).
    Every device runs under an agent (this server's own included): its screen is asked of that agent."""
    cl = cl or _cluster()
    t = cl.CTL.console_target(lab_id, node, console_port_of(lab_id, node, tenant)) if cl else None
    if t is None:                                          # held by no agent: it does not run
        raise Fail(409, "start the device first")
    if t["reason"]:
        raise Fail(409, t["reason"])
    m = cl.CTL.store.get(t["member"])
    if m is None:
        raise Fail(409, "that machine is not in the cluster")
    import pki
    cert, key = pki.server_files(cl.CTL.dir)
    return channel(t["host"], int((m.caps or {}).get("agent_port") or cl.CTL.agent_port), cert, key, m.fp,
                   {"lab": lab_id, "node": int(node), "what": what})


# ---------------------------------------------------------------- WebSocket: just what a byte stream needs
def unmask(data, mask):
    n = len(data)
    if not n:
        return b""
    return (int.from_bytes(data, "little") ^ int.from_bytes((mask * (n // 4 + 1))[:n], "little")).to_bytes(n, "little")


def _exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return buf


def ws_recv(sock):
    """One frame: (opcode, payload). A continuation frame (0) is the rest of the message before it."""
    b1, b2 = _exact(sock, 2)
    n = b2 & 0x7F
    if n == 126:
        n = struct.unpack("!H", _exact(sock, 2))[0]
    elif n == 127:
        n = struct.unpack("!Q", _exact(sock, 8))[0]
    if n > WS_MAX:
        raise ConnectionError(f"a {n}-byte frame is larger than {WS_MAX}")
    mask = _exact(sock, 4) if b2 & 0x80 else None
    data = _exact(sock, n)
    return b1 & 0x0F, unmask(data, mask) if mask else data


def ws_send(sock, data, opcode=2):
    n = len(data)
    head = bytes([0x80 | opcode]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack("!H", n) if n < 65536 else bytes([127]) + struct.pack("!Q", n))
    sock.sendall(head + data)


def goodbye(sock, wait_s=2.0):
    """The close frame, then the page's own (briefly): a connection cut right behind its last words can lose them in the
    browser (seen in Firefox: the refusal never reached the page)."""
    try:
        ws_send(sock, b"", 8)
        sock.settimeout(wait_s)
        while ws_recv(sock)[0] != 8:
            pass
    except (OSError, ConnectionError):
        pass


def refuse(handler, msg):
    """The WebSocket opens only to say why not, in words the pane shows, and closes."""
    term.ws_handshake(handler)
    try:
        ws_send(handler.connection, json.dumps({"error": str(msg)}).encode(), 1)
    except OSError:
        return
    goodbye(handler.connection)


class ViewOnly:
    """What a view-only viewer's browser may say to a screen (RFB, client to server): everything that asks for the
    picture, nothing that touches the guest. Keys, the pointer, pasted text and a new screen size are dropped; a message
    this does not know ends the view (never passed on unread).
    Every byte is the viewer's and hostile: the handshake is held to the one this server's screens speak (version 3.8,
    no password), so this filter and the screen read the same bytes as the same messages. A viewer that answers 3.3
    sends no security type: the screen would take its next byte as the first message, and a key would pass as hello.
    RFB 3.8 goes step by step (the screen answers each part before the viewer sends the next), so each part is passed
    on as soon as it checks out, and nothing of a part that does not."""
    PASS = {0: 20, 3: 10, 150: 10}                         # SetPixelFormat, FramebufferUpdateRequest, EnableContinuousUpdates
    DROP = {4: 8, 5: 6}                                    # KeyEvent, PointerEvent
    VERSION, SEC_NONE = b"RFB 003.008\n", 1
    CUT_MAX = 8 << 20                                      # pasted text longer than this ends the view (it is never kept: skipped)

    def __init__(self):
        self.buf, self.stage, self.skip = b"", 0, 0        # stage: 0 the version line, 1 the security type, 2 ClientInit, 3 messages

    def __call__(self, data):
        if self.skip:                                      # the rest of a pasted text: counted away, never held
            n = min(self.skip, len(data))
            self.skip -= n
            data = data[n:]
        self.buf += data
        out = b""
        while self.stage < 3 and self.buf:
            # each part checked byte by byte as it comes, passed on whole once it is right: the screen waits for it
            if self.stage == 0:
                if self.buf[:12] != self.VERSION[:len(self.buf)]:
                    raise ConnectionError("a view-only viewer answered with another protocol version than 3.8")
                if len(self.buf) < 12:
                    return out
                out, self.buf = out + self.VERSION, self.buf[12:]
            elif self.stage == 1:
                if self.buf[0] != self.SEC_NONE:
                    raise ConnectionError("a view-only viewer asked for another security type than none")
                out, self.buf = out + bytes([self.SEC_NONE]), self.buf[1:]
            else:
                out, self.buf = out + b"\x01", self.buf[1:]   # ClientInit: shared, always
            self.stage += 1
        if self.stage < 3:
            return out
        while self.buf and not self.skip:
            t = self.buf[0]
            if t in self.PASS or t in self.DROP:
                n = self.PASS.get(t) or self.DROP[t]
            elif t == 2:                                   # SetEncodings: 4 + 4 for each
                if len(self.buf) < 4:
                    break
                n = 4 + 4 * struct.unpack("!H", self.buf[2:4])[0]
            elif t == 6:                                   # ClientCutText: 8 + its text (a negative length: the extended form)
                if len(self.buf) < 8:
                    break
                size = abs(struct.unpack("!i", self.buf[4:8])[0])
                if size > self.CUT_MAX:
                    raise ConnectionError(f"a view-only viewer pasted {size} bytes")
                rest = self.buf[8:]                        # dropped whatever it says: skipped by its count, never buffered
                self.skip, self.buf = max(0, size - len(rest)), rest[size:]
                continue
            elif t == 251:                                 # SetDesktopSize: 8 + 16 for each screen
                if len(self.buf) < 8:
                    break
                n = 8 + 16 * self.buf[6]
            elif t == 248:                                 # Fence: 9 + its payload
                if len(self.buf) < 9:
                    break
                n = 9 + self.buf[8]
            elif t == 255:                                 # QEMU's own: an extended key (12), sound on/off (4), sound format (10)
                if len(self.buf) < 4:
                    break
                sub, op = self.buf[1], struct.unpack("!H", self.buf[2:4])[0]
                if sub == 0:
                    n = 12
                elif sub == 1 and op in (0, 1, 2):
                    n = 10 if op == 2 else 4
                else:
                    raise ConnectionError(f"a view-only screen was sent a QEMU message it does not know ({sub}/{op})")
            else:
                raise ConnectionError(f"a view-only screen was sent a message it does not know ({t})")
            if len(self.buf) < n:
                break
            msg, self.buf = self.buf[:n], self.buf[n:]
            if t in self.PASS or t in (2, 248):
                out += msg
        return out


def pump(sock, ch, gate=None, alive=None, text=None, tee=None):
    """Bytes both ways between a browser's WebSocket and a screen until either side ends; both are then closed.
    `gate(bytes) -> bytes` filters what the browser says (ViewOnly); `alive()` false ends it (a share that ran out);
    `text(data) -> bytes` turns a text frame into bytes for the screen (a terminal's resize), else text frames go nowhere;
    `tee(bytes)` hears what the screen sends too (a shared container shell's viewers: term.Session.broadcast)."""
    lock, done = threading.Lock(), threading.Event()
    try:
        t = float(SEND_TIMEOUT_S)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("ll", int(t), int((t - int(t)) * 1e6)))
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except (OSError, AttributeError, struct.error):
        pass

    def finish():
        if done.is_set():
            return
        done.set()
        ch.close()
        try:
            sock.shutdown(socket.SHUT_RDWR)               # wakes the thread that reads the browser
        except OSError:
            pass

    def down():                                           # the screen -> the browser
        try:
            while not done.is_set():
                data = ch.recv(BUF)
                if not data:
                    break
                with lock:
                    ws_send(sock, data)
                if tee is not None:
                    tee(data)
        except (OSError, ConnectionError, ValueError):
            pass
        finally:
            with lock:
                try:
                    ws_send(sock, b"", 8)
                except OSError:
                    pass
            finish()

    def beat():
        while not done.wait(1):
            if alive is not None and not alive():
                break
            if time.monotonic() - beat.last >= PING_S:
                beat.last = time.monotonic()
                try:
                    with lock:
                        ws_send(sock, b"", 9)
                except OSError:
                    break
        finish()
    beat.last = time.monotonic()
    threads = [threading.Thread(target=f, daemon=True, name=f"twinax-screen-{f.__name__}") for f in (down, beat)]
    for t in threads:
        t.start()
    try:
        while not done.is_set():
            op, data = ws_recv(sock)
            if op == 8:
                break
            if op == 1 and text is not None and data:
                data, op = text(data), 2
            if op in (0, 2) and data:
                if gate is not None:
                    data = gate(data)
                if data:
                    ch.sendall(data)
    except (ConnectionError, OSError, ValueError):
        pass
    finally:
        finish()
        for t in threads:
            t.join(3)


# ---------------------------------------------------------------- who may open a screen (the terminal's own rules)
class Open:
    """A user's open screen, in the terminal's table of open consoles: what a share is checked against, and what ends
    with it."""

    def __init__(self, lab_id=None, tenant=None):
        self.viewers, self.lab_id, self.tenant = {}, lab_id, tenant

    def close(self):
        for kick in list(self.viewers.values()):
            try:
                kick()
            except Exception:
                pass


def _node(user, q):
    lab, tenant = need_lab(user), str(user["tenant"])
    node = str(int(q.get("node", 0)))
    a = lab_nodes(lab).get(node)
    if not a:
        raise Fail(404, "no such node")
    return lab, tenant, node, a


def _ticket(handler, user, lab, node, q):
    """The one-time ticket of the request, used up; False (and the refusal sent) without a good one."""
    try:
        if not q.get("ticket"):
            raise TicketError(403, "a console opens with a one-time ticket: reload this page")
        term.hub.redeem(q["ticket"], user["username"], lab, node)
        return True
    except TicketError as e:
        refuse(handler, e.msg)
        return False


def screen(handler, user, cookie, q):
    """mode=screen: the device's screen as VNC, to the page that asked with a ticket."""
    lab, tenant, node, a = _node(user, q)
    if not _ticket(handler, user, lab, node, q):
        return
    if not kind_of(a):
        return refuse(handler, f"{a.get('name') or 'this device'} has a text console, not a screen")
    lab_id = lab_uuid(lab, cookie)
    try:
        ch = open_screen(lab_id, node, tenant, "vnc")
    except Fail as e:
        return refuse(handler, e.msg)
    term.ws_handshake(handler)
    key, sess = (user["username"], int(node), "screen"), Open(lab_id, tenant)
    with term.SESSIONS_LOCK:
        term.SESSIONS[key] = sess
    try:
        pump(handler.connection, ch)
    finally:
        with term.SESSIONS_LOCK:
            if term.SESSIONS.get(key) is sess:
                del term.SESSIONS[key]
        sess.close()
        term.hub.end_session(*key)


def watch(handler, user, cookie, ticket):
    """mode=screen&share=: a second user joins the owner's open screen with a share ticket. Their view is a connection of
    its own to the same screen (the device shows one picture to all); it ends with the share, and without "can type" what
    they press never reaches the guest."""
    s = None
    try:
        s = term.hub.join(ticket, user["username"])
        if s["mode"] != "screen":
            raise Fail(400, "that share is of a text console")
        with term.SESSIONS_LOCK:
            sess = term.SESSIONS.get((s["owner"], int(s["node"]), "screen"))
        if sess is None:
            raise Fail(409, f"{s['owner']} has closed that console")
        ch = open_screen(sess.lab_id, s["node"], sess.tenant, "vnc")     # the owner's lab and pod: the screen they have open
    except (TicketError, Fail) as e:
        if s is not None:
            term.hub.leave(s, "ended")
        return refuse(handler, e.msg)
    term.ws_handshake(handler)
    s["kick"] = ch.close                                    # a revoke, or the owner closing their screen
    sess.viewers[s["id"]] = ch.close
    try:
        pump(handler.connection, ch, gate=None if s["write"] else ViewOnly(),
             alive=lambda: s["state"] == "joined" and time.time() < s["expires"])
    finally:
        sess.viewers.pop(s["id"], None)
        term.hub.leave(s, "expired" if time.time() >= s["expires"] else "left")


# ---------------------------------------------------------------- RDP: the gateway a browser's client asks (RDCleanPath)
RDCP_VERSION = 3390
ERR_GENERAL, ERR_NEGOTIATION, ERR_UNREACHABLE, ERR_TLS = 1, 2, 103, 105
PROTO_TLS = 0x1 | 0x2 | 0x8        # the security a guest may pick that is carried in TLS: TLS itself, NLA, NLA with early result


def _der_len(n):
    if n < 128:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _tlv(tag, body):
    return bytes([tag]) + _der_len(len(body)) + body


def _der_int(v):
    b = v.to_bytes(v.bit_length() // 8 + 1, "big")          # one more byte when the top bit is set: never read as negative
    return _tlv(0x02, b)


def _read_tlv(buf, at):
    """(tag, body, the position after it) of the DER element at `at`."""
    if at + 2 > len(buf):
        raise ValueError("cut short")
    tag, n, at = buf[at], buf[at + 1], at + 2
    if n & 0x80:
        k = n & 0x7F
        if not 1 <= k <= 4 or at + k > len(buf):
            raise ValueError("bad length")
        n, at = int.from_bytes(buf[at:at + k], "big"), at + k
    if at + n > len(buf):
        raise ValueError("cut short")
    return tag, buf[at:at + n], at + n


def rdcp_decode(data):
    """An RDCleanPath message -> {"version", "destination", "proxy_auth", "preconnection_blob", "x224"} (what a client
    sends; absent fields are None). ValueError for anything else."""
    tag, seq, _ = _read_tlv(bytes(data), 0)
    if tag != 0x30:
        raise ValueError("not a sequence")
    out, at = {"version": None, "destination": None, "proxy_auth": None, "preconnection_blob": None, "x224": None}, 0
    names = {0: "version", 2: "destination", 3: "proxy_auth", 5: "preconnection_blob", 6: "x224"}
    while at < len(seq):
        tag, body, at = _read_tlv(seq, at)
        if tag & 0xE0 != 0xA0:
            raise ValueError("not a tagged field")
        _, inner, _ = _read_tlv(body, 0)
        name = names.get(tag & 0x1F)
        if name == "version":
            out[name] = int.from_bytes(inner, "big")
        elif name == "x224":
            out[name] = bytes(inner)
        elif name:
            out[name] = inner.decode("utf-8")
    if out["version"] != RDCP_VERSION:
        raise ValueError("not an RDCleanPath request of this version")
    return out


def rdcp_response(x224, chain, addr="127.0.0.1:3389"):
    return _tlv(0x30, _tlv(0xA0, _der_int(RDCP_VERSION)) + _tlv(0xA6, _tlv(0x04, x224))
                + _tlv(0xA7, _tlv(0x30, b"".join(_tlv(0x04, c) for c in chain))) + _tlv(0xA9, _tlv(0x0C, addr.encode())))


def rdcp_error(code, http=None, tls_alert=None, x224=None):
    err = _tlv(0xA0, _der_int(code)) + (_tlv(0xA1, _der_int(http)) if http is not None else b"") \
        + (_tlv(0xA3, _der_int(tls_alert)) if tls_alert is not None else b"")
    return _tlv(0x30, _tlv(0xA0, _der_int(RDCP_VERSION)) + _tlv(0xA1, _tlv(0x30, err))
                + (_tlv(0xA6, _tlv(0x04, x224)) if x224 is not None else b""))


def read_tpkt(ch, limit=1 << 16):
    """One packet of the guest's first answer (TPKT: 03 00 and its length), whole."""
    buf = b""
    while len(buf) < 4:
        more = ch.recv(4 - len(buf))
        if not more:
            raise OSError("the remote desktop closed the connection")
        buf += more
    n = struct.unpack("!H", buf[2:4])[0]
    if buf[0] != 3 or not 4 <= n <= limit:
        raise OSError("the answer is not a remote desktop's")
    while len(buf) < n:
        more = ch.recv(n - len(buf))
        if not more:
            raise OSError("the remote desktop closed the connection")
        buf += more
    return buf


def negotiated(cc):
    """What the guest's connection confirm says -> ("tls", protocol) | ("plain", 0) | ("failed", its code)."""
    neg = cc[11:]                                           # after TPKT (4) and the confirm's own seven bytes
    if len(cc) < 11 or cc[5] & 0xF0 != 0xD0:
        return "failed", -1
    if len(neg) >= 8 and neg[0] == 0x02:
        proto = struct.unpack("<I", neg[4:8])[0]
        return ("tls", proto) if proto & PROTO_TLS else ("plain", 0)
    if len(neg) >= 8 and neg[0] == 0x03:
        return "failed", struct.unpack("<I", neg[4:8])[0]
    return "plain", 0


class TlsOver:
    """TLS spoken over a Channel (the guest's own TLS, inside the connection to its agent). The guest's certificate is
    its own (self-signed, never checked here: the user signs in to the guest itself); old guests' TLS is accepted."""

    def __init__(self, ch, ctx=None):
        if ctx is None:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            import warnings
            with warnings.catch_warnings():                 # a guest from the TLS 1.0 years is still a lab guest: Python
                warnings.simplefilter("ignore")             # warns that 1.0 is old, which is the point here
                for relax in (lambda: setattr(ctx, "minimum_version", ssl.TLSVersion.TLSv1), lambda: ctx.set_ciphers("DEFAULT:@SECLEVEL=0")):
                    try:
                        relax()
                    except (ssl.SSLError, ValueError):
                        pass
        self.ch, self.proto, self.lock = ch, "rdp", threading.Lock()
        self.inb, self.outb = ssl.MemoryBIO(), ssl.MemoryBIO()
        self.tls = ctx.wrap_bio(self.inb, self.outb)

    def _flush(self):
        data = self.outb.read()
        if data:
            self.ch.sendall(data)

    def handshake(self):
        while True:
            try:
                with self.lock:
                    self.tls.do_handshake()
                    self._flush()
                return
            except ssl.SSLWantReadError:
                with self.lock:
                    self._flush()
                data = self.ch.recv(BUF)
                if not data:
                    raise OSError("the remote desktop closed the connection during its TLS handshake")
                self.inb.write(data)

    def chain(self):
        """The guest's certificate (DER), first; the rest of its chain where this Python gives it."""
        try:
            got = [bytes(c.public_bytes(ssl.Encoding.DER) if hasattr(c, "public_bytes") else c) for c in self.tls.get_unverified_chain()]
            if got:
                return got
        except (AttributeError, ssl.SSLError, ValueError, TypeError):
            pass
        leaf = self.tls.getpeercert(binary_form=True)
        return [leaf] if leaf else []

    def recv(self, n=BUF):
        while True:
            try:
                with self.lock:
                    data = self.tls.read(n)
                    self._flush()
                return data
            except ssl.SSLWantReadError:
                with self.lock:
                    self._flush()
                raw = self.ch.recv(BUF)
                if not raw:
                    return b""
                self.inb.write(raw)
            except (ssl.SSLZeroReturnError, ssl.SSLEOFError):
                return b""

    def sendall(self, data):
        with self.lock:
            self.tls.write(data)
            self._flush()

    def close(self):
        self.ch.close()


def rdp(handler, user, cookie, q, opener=None):
    """mode=rdp: the gateway of the guest's remote desktop. The page's client sends one request (RDCleanPath): where it
    wants to go is not read (it goes to this device's own remote desktop and nowhere else: the ticket decides), its first
    RDP packet is passed to the guest, the guest's answer and certificate come back, and from then on the WebSocket
    carries RDP inside the TLS this server holds with the guest."""
    lab, tenant, node, a = _node(user, q)
    if not _ticket(handler, user, lab, node, q):
        return
    if kind_of(a) != "rdp":
        return refuse(handler, f"{a.get('name') or 'this device'} has no remote desktop console")
    lab_id = lab_uuid(lab, cookie)
    term.ws_handshake(handler)
    sock = handler.connection
    ch = None

    def fail(pdu):
        if ch is not None:
            ch.close()
        try:
            ws_send(sock, pdu)
        except OSError:
            return
        goodbye(sock)
    try:
        sock.settimeout(FIRST_S)
        op, first = ws_recv(sock)
        while op in (9, 10):
            op, first = ws_recv(sock)
        sock.settimeout(None)
        req = rdcp_decode(first) if op == 2 else None
        if not req or not req["x224"]:
            raise ValueError("no first packet")
    except (ConnectionError, OSError, ValueError, UnicodeDecodeError):
        return fail(rdcp_error(ERR_GENERAL, http=400))
    try:
        ch = (opener or open_screen)(lab_id, node, tenant, "rdp")
        ch.settimeout(FIRST_S)                              # a silent guest never holds this thread: its answer, its TLS, in time
        ch.sendall(req["x224"])
        cc = read_tpkt(ch)
    except Fail as e:
        log.info("remote desktop of %s/%s: %s", lab_id[:8], node, e.msg)
        return fail(rdcp_error(ERR_UNREACHABLE, http=e.code))
    except OSError as e:
        log.info("remote desktop of %s/%s did not answer: %s", lab_id[:8], node, e)
        return fail(rdcp_error(ERR_UNREACHABLE, http=503))
    how, _ = negotiated(cc)
    if how != "tls":                                        # refused, or only the encryption from before TLS: the client says which
        return fail(rdcp_error(ERR_NEGOTIATION, http=426, x224=cc))   # 426: the pane names the guest's setting (C2-18)
    try:
        tls = TlsOver(ch)
        tls.handshake()
        chain = tls.chain()
        if not chain:
            raise OSError("the remote desktop showed no certificate")
    except (ssl.SSLError, OSError) as e:
        log.info("remote desktop of %s/%s: TLS with the guest failed: %s", lab_id[:8], node, e)
        return fail(rdcp_error(ERR_TLS, http=502))
    try:
        ws_send(sock, rdcp_response(cc, chain))
        ch.settimeout(None)                                 # from here on a session nobody touches is not a silent guest
    except OSError:
        return ch.close()
    pump(sock, tls)


def route(c):
    """The terminal route's graphical modes (term._route hands them here after its Origin check)."""
    if c.q.get("ticket") and c.q.get("share"):
        raise Fail(400, "send either ticket or share")
    if c.q.get("mode") == "rdp":
        if c.q.get("share"):
            raise Fail(400, "a remote desktop session is one user's: it cannot be joined")
        rdp(c.handler, c.user, c.cookie, c.q)
    elif c.q.get("share"):
        watch(c.handler, c.user, c.cookie, c.q["share"])
    else:
        screen(c.handler, c.user, c.cookie, c.q)
    return core.SENT


# ---------------------------------------------------------------- what the app asks before it opens anything
def native_url(host, port, proto):
    """The link a desktop client opens for a console on host:port (the helper packs register these schemes)."""
    if proto == "rdp":
        return f"rdp://full%20address=s:{host}:{int(port)}"
    return f"{proto}://{host}:{int(port)}"


def _server_name(handler):
    """The name the page reached this server by (what its links must name), without a port."""
    host = (handler.headers.get("X-Forwarded-Host") or handler.headers.get("Host") or "").split(",")[0].strip()
    if host.startswith("["):
        return host[:host.index("]") + 1] if "]" in host else host
    return host.rsplit(":", 1)[0] if ":" in host else host


def _placed(cl, lab_id, node):
    """(member or None, running, the display cap of the machine that runs it or None)."""
    if not cl:
        return None, False, None
    mid = cl.member_of(lab_id, node)
    if not mid:
        return None, False, None
    m = cl.CTL.store.get(mid)
    return mid, bool(cl.CTL.is_running_remote(lab_id, node)), ((m.caps or {}).get("display") if m else None)


def native_proto(kind, cap):
    """What a desktop client speaks to a console of this kind on a machine with this display cap.
    shortcut: the cap is the machine's default QEMU's; the agent picks SPICE per device architecture (launcher), so a
    non-x86 guest whose QEMU lacks SPICE gets a spice:// link to a VNC stream; send the device's own pick if that appears."""
    if kind == "spice":
        return "spice" if (cap or {}).get("spice") else "vnc"
    return kind or "telnet"


def describe(lab, lab_id, tenant, node, a, cl, host):
    k = kind_of(a)
    mid, running, cap = _placed(cl, lab_id, node)
    port = console_port_of(lab_id, node, tenant)
    proto = native_proto(k, cap)
    reason = ""
    if not running:
        reason = "start the device first"
    elif k and mid and cap is not None and k not in (cap.get("kinds") or []):
        reason = f"the machine this device runs on cannot show a {k} console"
    return {"node": int(node), "name": a.get("name") or f"node {node}", "kind": k or "telnet", "running": running, "port": port,
            "protocols": (["rdp", "vnc"] if k == "rdp" else ["vnc"]) if k else ["telnet"], "native": proto,
            "url": native_url(host, port, proto), "reason": reason}


def screen_get(c):
    lab, tenant, node, a = _node(c.user, c.q)
    lab_id = lab_uuid(lab, c.cookie)
    signed_in_from(c.handler, lab_id, tenant, c.cookie, [node])
    return describe(lab, lab_id, tenant, node, a, _cluster(), _server_name(c.handler))


def links_get(c):
    lab, tenant = need_lab(c.user), str(c.user["tenant"])
    lab_id, cl, host = lab_uuid(lab, c.cookie), _cluster(), _server_name(c.handler)
    nodes = sorted(lab_nodes(lab).items(), key=lambda x: int(x[0]))
    signed_in_from(c.handler, lab_id, tenant, c.cookie, [n for n, _ in nodes])
    return [describe(lab, lab_id, tenant, n, a, cl, host) for n, a in nodes]


# ---------------------------------------------------------------- who may reach a console port (the relay below)
SIGNED_IN_S = 60                  # a desktop client is let in from an address whose signed-in user asked for that device's
_seen, _seen_lock = {}, threading.Lock()     # link this recently: (address, lab id, tenant, node) -> (cookie, until)
# Audit 12-08, M52: the door was the whole lab's for ten minutes after any ask. It is now one device's, for the minute its
# desktop client needs to connect (a client that connects later asks again: "In my own app"); a session already open stays.


def _plain(addr):
    a = str(addr or "")
    return a[7:] if a.startswith("::ffff:") else a


def client_address(handler):
    """The address of the computer a request came from: this service listens on loopback behind the web server, which
    appends the real address to X-Forwarded-For (core.client_ip); a request from anywhere else is its own address."""
    direct = _plain((getattr(handler, "client_address", None) or ("",))[0])
    if direct.startswith("127.") or direct == "::1":
        fwd = getattr(core, "client_ip", lambda h: "")(handler.headers)
        return _plain(fwd) or direct
    return direct


def signed_in_from(handler, lab_id, tenant, cookie, nodes, now=time.monotonic):
    """A signed-in user asked from this address for the links of these devices of the lab: that user's desktop client
    may connect to those screens, for SIGNED_IN_S."""
    addr, t = client_address(handler), now()
    if not addr or not cookie:
        return
    with _seen_lock:
        for k in [k for k, (_, until) in _seen.items() if until <= t]:
            del _seen[k]
        for n in nodes:
            _seen[(addr, lab_id, int(tenant), int(n))] = (cookie, t + SIGNED_IN_S)


def _session_live(cookie):
    try:
        return bool(core.whoami(cookie))
    except Exception:
        return False


def peer_signed_in(addr, target, live=_session_live, now=time.monotonic):
    """True when a live signed-in session asked from `addr`, within the last SIGNED_IN_S, for the link of the target's
    device (like the console recorder's conrecd.peer_ok: a known address, never anyone on the network). The session is
    asked once per connection."""
    lab_id, node, tenant = target
    with _seen_lock:
        got = _seen.get((_plain(addr), lab_id, int(tenant), int(node)))
    return bool(got and got[1] > now() and live(got[0]))


can_build = display.can_build       # why an agent with these capabilities cannot build a device's console, or ""


# ---------------------------------------------------------------- desktop clients: the console port of a screen
class NativeRelay:
    """A screen at this server's address for a desktop client (the app's "In my own app" link, a bookmark from before):
    this server listens on the device's console port while the device runs and passes each connection to the device's
    screen, in the protocol that console speaks. The port belongs to the device's number as it always did; the machine
    that runs the device never listens on it. A port something here already holds is left alone and said once.
    Started by the service (start()). Every peer is hostile until `peer_ok(address, target)` says it has a live
    signed-in session for that lab (peer_signed_in); at most PER_PORT connections at once on one port."""
    PER_PORT = 16          # a SPICE client opens a channel each (main, display, inputs, cursor, sound, USB): 4 cut it (C2-09)

    def __init__(self, opener, peer_ok, bind="0.0.0.0"):
        self.opener, self.peer_ok, self.bind = opener, peer_ok, bind
        self.listeners, self.refused, self.lock = {}, set(), threading.Lock()
        self.busy = {}                                      # port -> connections open (or being checked) on it

    def sync(self, want):
        """`want` = {port: what the opener needs to find the screen}: listen on each, stop the ones no longer wanted."""
        with self.lock:
            for port in list(self.listeners):
                s, target = self.listeners[port]
                if want.get(port) != target:
                    self.listeners.pop(port)
                    for close in (lambda: s.shutdown(socket.SHUT_RDWR), s.close):   # shutdown wakes the thread in accept()
                        try:
                            close()
                        except OSError:
                            pass
            for port, target in want.items():
                if port in self.listeners:
                    continue
                try:
                    s = self._listen(port)
                except OSError as e:                        # _listen closed its socket
                    if port not in self.refused:
                        self.refused.add(port)
                        log.info("screen relay: port %s is in use here (%s): that console opens in the browser only", port, e)
                    continue
                self.refused.discard(port)
                self.listeners[port] = (s, target)
                threading.Thread(target=self._accept, args=(s, port, target), daemon=True, name=f"screen-relay-{port}").start()

    def _listen(self, port):
        """The port on both address families when bound to every address: a page reached over IPv6 gives a link with an
        IPv6 address, which an IPv4-only listener refused (audit 12-08, M91). IPv4 alone where IPv6 cannot be had."""
        if self.bind == "0.0.0.0" and socket.has_ipv6:
            s = None
            try:
                s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)      # a kernel started without IPv6 refuses it here
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                s.bind(("::", port))
                s.listen(16)
                return s
            except OSError:                                 # no IPv6 on this host (disabled in the kernel): IPv4 as before
                if s is not None:
                    s.close()
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((self.bind, port))
            s.listen(16)
        except OSError:
            s.close()
            raise
        return s

    def _accept(self, s, port, target):
        while True:
            try:
                c, addr = s.accept()
            except OSError:
                return                                      # closed by sync(): no longer wanted
            with self.lock:
                full = self.busy.get(port, 0) >= self.PER_PORT
                if not full:
                    self.busy[port] = self.busy.get(port, 0) + 1
            if full:                                        # never a thread per connection beyond the cap
                c.close()
                continue
            threading.Thread(target=self._one, args=(c, addr, port, target), daemon=True, name="screen-relay-pipe").start()

    def _one(self, c, addr, port, target):
        try:
            if not self.peer_ok(addr[0], target):
                log.info("screen relay: %s on port %s has no signed-in session for that lab: closed", addr[0], port)
                return c.close()
            try:
                ch = self.opener(target)
            except Exception as e:
                log.info("screen relay: %s: %s", target, getattr(e, "msg", e))
                return c.close()
            try:
                c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                c.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            except OSError:
                pass
            display.pipe(ch.recv, ch.sendall, ch.close, c)
        finally:
            with self.lock:
                self.busy[port] -= 1

    def ports(self):
        with self.lock:
            return {p: t for p, (_, t) in self.listeners.items()}

    def stop(self):
        self.sync({})


def wanted(ctl):
    """{console port: (lab id, node, tenant)} for every device with a screen an agent runs now. A port a text console
    of another running device has (the same number in another lab of that user) is that console's: not listened on."""
    out, text, pods = {}, set(), {}                       # pods: the users' table read once per call, not per device
    try:
        for m in ctl.store.all():
            if ctl._unusable(m, False):
                continue
            for e in ctl.desired.get(m.id)["devices"]:
                port = int(e.get("console_port") or 0)
                if not port:
                    continue
                if not display.kind(e.get("console")):
                    text.add(port)
                elif ctl.is_running_remote(e["lab"], e["node"]):
                    # the record an agent gets names no pod: the engine's wanted record does (a port handed out per device
                    # says nothing of its user, A2); else the one its old number was made from. Read as 0, every account of
                    # another pod was refused at its own screen's port (lane l6b_4a, 12-14)
                    tenant = e.get("tenant")
                    tenant = core.tenant_of(e["lab"], e["node"], pods=pods) if tenant is None else tenant
                    tenant = twinaxnames.pair(port)[0] if tenant is None else tenant
                    out[port] = (e["lab"], int(e["node"]), int(tenant))
    except Exception:
        log.exception("screen relay: the devices on the cluster's machines could not be read")
    return {p: t for p, t in out.items() if p not in text}


RELAY_EVERY_S = 1.0


def start(sleep=time.sleep):
    """The relay for desktop clients, kept in step with what runs (called once, by the service's start): it listens only
    on the console ports of screens that run, and only a peer with a live signed-in session for that lab and pod gets
    through (peer_signed_in; there is no open mode)."""
    def opener(target):
        lab_id, node, tenant = target
        return open_screen(lab_id, node, tenant, "native")
    relay = NativeRelay(opener, peer_signed_in)

    def loop():
        while True:
            try:
                cl = _cluster()
                relay.sync(wanted(cl.CTL) if cl else {})
            except Exception:
                log.exception("screen relay")
            sleep(RELAY_EVERY_S)
    threading.Thread(target=loop, daemon=True, name="screen-relay").start()
    return relay


core.EXTRA_ROUTES[("GET", "/console/screen")] = screen_get
core.EXTRA_ROUTES[("GET", "/console/links")] = links_get

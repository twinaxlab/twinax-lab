"""Browser terminal: a WebSocket that carries a node console, a shell inside a Docker node, or a live capture.

    ws(s)://server/api/twinax/term?node=N[&mode=console|shell|capture&iface=I][&lab=/x.yaml]

console  - the node's own console (telnet port), for every node type with a telnet console
screen   - the node's screen (VNC), for a node whose console is vnc, spice or rdp; rdp - its own remote desktop (gconsole.py)
shell    - a shell inside a Docker node (docker exec)
capture  - termshark (a terminal Wireshark), else tshark's packet list, on one of the node's interfaces
Binary frames carry terminal bytes both ways; a text frame {"resize": [cols, rows]} resizes the terminal.

    POST /console/ticket {node}                   one-time ticket for /term?ticket= (30 s, bound to user, lab and node)
    POST /console/share {node, mode, to, minutes, write}   let one other user join this open console (see tickets.py)
    GET  /console/shares                          {mine: who watches, incoming: shares offered to me, with their ticket}
    POST /console/revoke {id}                     owner ends a share at once
    GET  /console/users                           names a console can be shared with
A /term request must present a valid one-time ticket (?ticket=, from POST /console/ticket): the session cookie alone
never opens a console, so a page that the browser merely sends the cookie from cannot. /term?share=<share ticket> joins
the owner's open session. A ticket never replaces the sign-in.
Both refuse a browser page of another origin (Origin header): a lab device's own web page, on another port of this same
host, is same-site and gets the cookie, but it is not this server's page (review-api-security-2026-11-25.md, A3).
"""
import base64, collections, fcntl, logging, hashlib, json, os, pty, re, shutil, signal, socket, struct, subprocess, sys, termios, time

import threading

import core, waitfd
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
from core import Fail, need_lab, lab_uuid, lab_nodes, console_dial, exists
from tickets import hub, TicketError

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


# ---------------------------------------------------------------- who may open a console
def origin_ok(h):
    """The page that opens the WebSocket (its Origin) is one of this server's, or the desktop app's. The server's own origin
    is the host the browser asked for: Apache passes it on as X-Forwarded-Host (Host is then its own 127.0.0.1:8490). A
    client that is no browser sends no Origin: it is judged by its ticket alone."""
    from eveapi.api import own_origin                     # one rule with the compatible API's own calls (B2-N3)
    origin = h.headers.get("Origin")
    return origin is None or own_origin(origin, h.headers.get("X-Forwarded-Host") or h.headers.get("Host"))


# ---------------------------------------------------------------- WebSocket framing (RFC 6455, just what a terminal needs)
def ws_handshake(h):
    if not origin_ok(h):                               # every live socket, whichever route opened it (audit 12-13, B2-09):
        raise Fail(403, "this page is not twinax lab's own")   # another site's page in the same browser never gets one
    key = h.headers.get("Sec-WebSocket-Key")
    if not key or "websocket" not in (h.headers.get("Upgrade") or "").lower():
        raise Fail(400, "WebSocket upgrade expected")
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    h.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
    h.wfile.flush()


def refuse(sock, why):
    """The server's own words, as a text frame {"error": ...} and the end of the socket: the page shows them as page text. What
    a device prints is always bytes, so one is never taken for the other (look list, row 2)."""
    ws_send(sock, json.dumps({"error": why}).encode(), opcode=1)
    ws_send(sock, b"", opcode=8)


def ws_send(sock, data, opcode=2):
    n = len(data)
    head = bytes([0x80 | opcode]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack("!H", n) if n < 65536 else bytes([127]) + struct.pack("!Q", n))
    sock.sendall(head + data)


SEND_TIMEOUT_S = 10              # a viewer's socket that takes nothing this long is cut off (audit M-30)


class Sender:
    """One viewer's outgoing frames, written by the viewer's own thread (audit M-30, L-14): a sleeping laptop's full socket
    never blocks the lab's events, a member's report or a console's owner. A socket that takes nothing for SEND_TIMEOUT_S, or
    MAX_QUEUED frames behind, is cut off; the page reconnects and catches up from its version."""
    MAX_QUEUED = 4096

    def __init__(self, sock, on_dead=None, name="twinax-ws-send"):
        self.sock, self.on_dead, self.alive = sock, on_dead, True
        self._q, self._cv = collections.deque(), threading.Condition()
        try:
            t = float(SEND_TIMEOUT_S)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("ll", int(t), int((t - int(t)) * 1e6)))
        except (OSError, AttributeError, struct.error):
            pass
        threading.Thread(target=self._run, daemon=True, name=name).start()

    def put(self, data, opcode=2):
        """Never blocks. `data`: bytes, or a function giving them (run in the sender's thread). None = close after the rest."""
        with self._cv:
            if self.alive and len(self._q) < self.MAX_QUEUED:
                self._q.append((data, opcode))
                self._cv.notify()
                return True
            full = self.alive
        if full:
            self.kill()                                   # too far behind: cut off, it catches up on reconnect
        return False

    def end(self):
        """Close the socket once what is queued is written."""
        self.put(None)

    def _run(self):
        while True:
            with self._cv:
                while self.alive and not self._q:
                    self._cv.wait()
                if not self.alive:
                    return
                data, opcode = self._q.popleft()
            if data is None:
                self.kill()
                return
            try:
                ws_send(self.sock, data() if callable(data) else data, opcode)
            except OSError:                               # a timeout or a reset: the viewer is gone or too slow
                self.kill()
                return
            except Exception:                             # a frame that cannot be made: said, never a silent reconnect loop
                logging.getLogger("twinax.term").exception("a frame for a viewer could not be made: the viewer is cut off")
                self.kill()
                return

    def kill(self):
        with self._cv:
            was, self.alive = self.alive, False
            self._q.clear()
            self._cv.notify_all()
        if not was:
            return
        try:
            self.sock.shutdown(socket.SHUT_RDWR)          # wakes the viewer's reading thread
        except OSError:
            pass
        if self.on_dead:
            try:
                self.on_dead()
            except Exception:
                pass


def recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return buf


WS_MAX = 4 << 20             # a frame larger than this is refused before its payload is read (audit M-39: up to 2^64 was read whole)


def ws_recv(sock):
    """One frame: (opcode, payload)."""
    b1, b2 = recv_exact(sock, 2)
    n = b2 & 0x7F
    if n == 126:
        n = struct.unpack("!H", recv_exact(sock, 2))[0]
    elif n == 127:
        n = struct.unpack("!Q", recv_exact(sock, 8))[0]
    if n > WS_MAX:
        raise ConnectionError(f"a {n}-byte frame is larger than {WS_MAX}")
    mask = recv_exact(sock, 4) if b2 & 0x80 else b"\0\0\0\0"
    data = bytearray(recv_exact(sock, n))
    for i in range(n):
        data[i] ^= mask[i % 4]
    return b1 & 0x0F, bytes(data)


# ---------------------------------------------------------------- what the terminal is attached to
def set_size(fd, cols, rows):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def spawn(argv, stdin=None):
    """Run argv on a pseudo-terminal; returns (process, master fd). `stdin` = a pipe to read instead of the terminal (a
    capture relayed from another machine): the pty stays its controlling terminal, which termshark opens as /dev/tty."""
    master, slave = pty.openpty()
    set_size(master, 120, 32)
    def controlling_tty():            # new session with the pty as its terminal; programs like termshark open /dev/tty
        os.setsid()
        fcntl.ioctl(1, termios.TIOCSCTTY, 0)
    p = subprocess.Popen(argv, stdin=slave if stdin is None else stdin, stdout=slave, stderr=slave, preexec_fn=controlling_tty, close_fds=True,
                         env={**os.environ, "TERM": "xterm-256color", "HOME": "/root"})
    os.close(slave)
    return p, master


def capture_viewer():
    """The packet viewer this machine has: termshark (a terminal Wireshark), else tshark's live packet list. Fedora ships
    no termshark (test master 12-06) and the capture window said "not installed" there; wireshark-cli is on every distro.
    -> its path, or None"""
    for name in ("termshark", "tshark"):
        path = shutil.which(name, path="/usr/local/bin:/usr/bin")
        if path:
            return path
    return None


def viewer_argv(viewer, dev, flt):
    """The viewer's command line: on this machine's interface dev, or on a pcap from standard input (dev None; the
    agent there already applies the filter, so tshark, which takes no capture filter on a read, gets none)."""
    tshark = os.path.basename(viewer) == "tshark"
    if dev is None:
        return [viewer, "-l", "-r", "-"] if tshark else [viewer] + (["-f", flt] if flt else [])
    return [viewer] + (["-l"] if tshark else []) + ["-i", dev] + (["-f", flt] if flt else [])


def remote_termshark(user, cookie, node, iface, flt, termshark, stream=None, spawner=None):
    """The viewer here (termshark or tshark) on a capture an agent streams from another machine: its pcap is the viewer's
    standard input (a pipe a relay thread fills), the pty its screen. -> (process, master fd, relay); Fail with the
    agent's sentence."""
    import capture as capmod
    member, lab_id = core.capture_member(user, cookie, node)
    sess, resp = (stream or core.capture_stream)(member, lab_id, int(node), int(iface), core.MAX_CAPTURE_S, 0, flt)
    r, w = os.pipe()
    try:
        proc, master = (spawner or spawn)(viewer_argv(termshark, None, flt), stdin=r)
    except Exception:
        os.close(w)
        sess.close()
        raise
    finally:
        os.close(r)
    relay = capmod.Relay(resp, os.fdopen(w, "wb", buffering=0), close=sess.close)
    return proc, master, relay


_native = {}


def native_term():
    """The native bridge for this machine's processor (bin/<machine>/twinax-term), or None: then the loop in this file does the
    same job. Looked at once; a binary that does not run here is the same as none."""
    if "exe" not in _native:
        exe = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", os.uname().machine, "twinax-term")
        try:
            ok = subprocess.run([exe, "--check"], capture_output=True, timeout=5).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        _native["exe"] = exe if ok else None
    return _native["exe"]


class Session:
    """One live console of its owner: output goes to the owner and to every viewer; input from viewers only if allowed.
    With `ctl` (the native bridge's control socket) the bridge carries the bytes and this object only says who is in."""
    def __init__(self, write, ctl=None):
        self.write, self.viewers, self.tail, self.ctl = write, {}, b"", ctl
        self.lock = threading.Lock()
        self.send_lock = threading.Lock()

    def admit(self, v, write):
        """Hand a viewer's socket to the native bridge."""
        with self.send_lock:
            if self.ctl is None:                           # the bridge did not start after all: unbridge() let this viewer go
                raise OSError("the console's bridge is not running")
            socket.send_fds(self.ctl, [json.dumps({"add": v["id"], "write": bool(write)}).encode()], [v["sock"].fileno()])

    def unbridge(self):
        """The bridge did not start: the loop in term() carries the console. A viewer already handed to the bridge has no
        sender of its own, so it is let go (its page joins again) rather than left on a bridge that never reads."""
        with self.lock, self.send_lock:
            self.ctl, ended = None, list(self.viewers.values())
            self.viewers.clear()
        for v in ended:
            v["gone"].set()

    def gone(self, share_id):
        """The native bridge says this viewer left."""
        with self.lock:
            v = self.viewers.pop(share_id, None)
        if v:
            v["gone"].set()

    def broadcast(self, data):
        self.tail = (self.tail + data)[-16384:]           # a viewer who joins late first sees the recent screen
        with self.lock:
            viewers = list(self.viewers.values())
        for v in viewers:
            self.send(v, data)

    def send(self, v, data, opcode=2):
        """Queued for the viewer's own sender (audit M-30): one stalled viewer never holds the owner's console output."""
        if not v["tx"].put(data, opcode):
            self.drop(v["id"])

    def feed(self, data):
        with self.send_lock:
            self.write(data)

    def drop(self, share_id):
        with self.lock:
            v = self.viewers.pop(share_id, None)
        if v and self.ctl is not None:                     # the bridge holds the socket: it says goodbye and closes its side
            try:
                with self.send_lock:
                    self.ctl.send(json.dumps({"drop": share_id}).encode())
            except OSError:
                pass
            v["gone"].set()
            return
        if v:
            v["tx"].put(b"", 8)                            # goodbye, then the socket is shut (wakes the viewer's thread)
            v["tx"].end()

    def close(self):
        for sid in list(self.viewers):
            self.drop(sid)


SESSIONS = {}     # (user, lab id, node, mode) -> the Sessions of that user's open console, newest last (one per tab)
SESSIONS_LOCK = threading.Lock()


def listed(key, sess):
    with SESSIONS_LOCK:
        SESSIONS.setdefault(key, []).append(sess)


def unlisted(key, sess):
    """This console closed; its shares end with the last tab that has it open (final audit C-04)."""
    with SESSIONS_LOCK:
        left = [s for s in SESSIONS.get(key, ()) if s is not sess]
        if left:
            SESSIONS[key] = left
        else:
            SESSIONS.pop(key, None)
    sess.close()
    if not left:
        hub.end_session(*key)


def newest(owner, lab_id, node, mode):
    with SESSIONS_LOCK:
        return (SESSIONS.get((owner, lab_id, int(node), mode)) or [None])[-1]


def lab_events_path(lab):
    return os.path.normpath(core.LABS + lab)


def _record(lab, user, kind, node, detail):
    import events
    events.record(lab_events_path(lab), user, kind, int(node), None, detail)


hub.record = _record


def watch(handler, user, ticket):
    """A second user joins the owner's console with a share ticket."""
    ws_handshake(handler)
    sock = handler.connection
    s = None
    try:
        s = hub.join(ticket, user["username"])
        if s["mode"] in ("screen", "rdp"):                 # a screen's share joins on the screen route (gconsole.watch), never here
            hub.leave(s, "ended")
            raise Fail(400, "that share is of a screen: open it from the screen's own pane")
        sess = newest(s["owner"], s["lab_id"], s["node"], s["mode"])
        if sess is None:
            hub.leave(s, "ended")
            raise Fail(409, f"{s['owner']} has closed that console")
    except (TicketError, Fail) as e:
        refuse(sock, e.msg)
        return
    v = {"id": s["id"], "sock": sock, "gone": threading.Event()}
    s["kick"] = lambda: sess.drop(s["id"])
    with sess.lock:                                        # read once, under the lock unbridge() takes
        native = sess.ctl is not None
        if not native:                                     # the Python path writes to the viewer itself: through its own sender
            v["tx"] = Sender(sock, on_dead=lambda: sess.drop(s["id"]), name="twinax-console-view")
        sess.viewers[s["id"]] = v
    if native:                                             # the owner's console runs on the native bridge: so does this view
        try:
            sess.admit(v, s["write"])
            while s["state"] == "joined" and time.time() < s["expires"] and not v["gone"].wait(1):
                pass
        except OSError:
            pass
        finally:
            sess.drop(s["id"])
            hub.leave(s, "expired" if time.time() >= s["expires"] else "left")
        return
    if sess.tail:
        sess.send(v, sess.tail)
    try:
        last = time.time()
        while s["state"] == "joined" and time.time() < s["expires"] and s["id"] in sess.viewers:
            r = waitfd.readable([sock], 1)
            if not r:
                if time.time() - last > 30:
                    sess.send(v, b"", 9)
                    last = time.time()
                continue
            op, data = ws_recv(sock)
            if op == 8:
                break
            if op == 2 and data and s["write"]:           # read-only viewers' keystrokes are dropped here, whatever the browser sends
                sess.feed(data)
    except (ConnectionError, OSError):
        pass
    finally:
        sess.drop(s["id"])
        hub.leave(s, "expired" if time.time() >= s["expires"] else "left")


IAC_LIVE = re.compile(rb"\xff\xff|\xff[\xfb-\xfe].|\xff\xfa.*?\xff\xf0", re.S)   # a live telnet stream: 0xff 0xff is one data 0xff


def unescape(m):
    return b"\xff" if m.group() == b"\xff\xff" else b""


def _on_an_agent(lab, node):
    """Is this device placed on a machine's agent (this server's own included)?"""
    cl = sys.modules.get("cluster")
    try:
        return bool(cl is not None and getattr(cl, "CTL", None) is not None and cl.member_of(lab, int(node)) is not None)
    except Exception:
        return False


def console_address(lab, node, tenant):
    """(host, port, why): a device on a cluster member is reached on that member's address; everything else on this server."""
    cl = sys.modules.get("cluster")
    if cl is None or getattr(cl, "CTL", None) is None:
        return "127.0.0.1", console_dial(tenant, node, lab), ""
    return cl.console_target(lab, node, tenant)


def _unit_here(lab_id, node):
    """True when twinax's own builder runs this device on THIS machine (core.twinax_unit_here: its agent's unit is here)."""
    return core.twinax_unit_here(lab_id, node)


def capture_device(node, iface, lab_id, on_member, exists=exists, unit_here=_unit_here, names=None):
    """The network device a live capture of this port listens on, on this machine -> (name, None) or (None, why not).
    The agent names it nt<lab8><node><port> (engine step 6) or, on a device started before, nt<node>_<port>
    (core.twinax_taps, newest first). That older name carries no lab: a name is only taken when this lab's own device runs
    here, never because some device of that number does. A device on another machine has no interface here to listen
    on: said as it is (it read "node stopped or not connected" for a running, wired device: finding F4, 2026-11-27)."""
    if on_member:
        if unit_here(lab_id, node):
            mine = next((d for d in (names or core.twinax_taps)(lab_id, node, iface) if exists(d)), None)
            return (mine, None) if mine else (None, "that interface is not connected to anything")
        return None, "this device runs on another machine of the cluster: its traffic cannot be captured live from here yet"
    return None, "that interface is not live (node stopped or not connected)"


def resize_bytes(data):
    """A terminal's {"resize": [cols, rows]} as the agent's shell takes it in-band (agent/display.py RESIZE); b"" else."""
    try:
        c, r = (int(x) for x in json.loads(data)["resize"])
    except (ValueError, TypeError, KeyError):
        return b""
    return b"\x1b]twinax-resize;%d;%d\x07" % (c, r)


def term(handler, user, cookie, q):
    lab, tenant = need_lab(user), str(user["tenant"])
    node = str(int(q.get("node", 0)))
    a = lab_nodes(lab).get(node)
    if not a:
        raise Fail(404, "no such node")
    mine = lab_uuid(lab, cookie)
    try:
        if not q.get("ticket"):
            raise TicketError(403, "a console opens with a one-time ticket: reload this page")
        hub.redeem(q["ticket"], user["username"], lab, node)
    except TicketError as e:
        ws_handshake(handler)
        refuse(handler.connection, e.msg)
        return
    cl = sys.modules.get("cluster")
    on_member = bool(cl and getattr(cl, "CTL", None) and cl.member_of(mine, node))
    # a container an agent runs (a member's, or this machine's own) has a console like any device (its terminal, held by the
    # recorder there) and a shell: a program of its own the agent starts inside it (audit 12-08, M4)
    agent_runs = on_member or _on_an_agent(mine, node)
    mode = q.get("mode") or "console"
    if mode == "shell" and not agent_runs:        # no agent runs it: not running, its console says so
        mode = "console"
    ws_handshake(handler)
    sock = handler.connection
    proc = master = tel = None
    try:
        if mode == "shell":
            if a.get("type") != "docker":
                raise Fail(400, "a shell is only available on container devices")
            import gconsole
            ch = gconsole.open_screen(mine, node, tenant, "shell")
            # listed like a console, so it can be shared: viewers get what the shell prints, an allowed viewer types into
            # it (audit 12-13, C2-01: never listed, every share answered 409 "open that console first")
            key, sess = (user["username"], mine, int(node), mode), Session(ch.sendall)
            listed(key, sess)
            try:
                gconsole.pump(sock, ch, text=resize_bytes, tee=sess.broadcast)
            finally:
                unlisted(key, sess)
            return
        elif mode == "capture":
            dev, why = capture_device(node, int(q.get("iface", 0)), mine, on_member)
            if why and not on_member:
                raise Fail(409, why)
            ts = capture_viewer()
            if not ts:
                raise Fail(503, "neither termshark nor tshark is installed on the server")
            flt = q.get("filter") or ""
            if not re.fullmatch(r"[A-Za-z0-9 .:/()\[\]!=<>&|\-]{0,200}", flt) or any(t.startswith("-") for t in flt.split()):
                raise Fail(400, "filter contains characters that are not allowed")
            if why:                                       # on another machine: its agent captures, the viewer here shows it
                proc, master, _relay = remote_termshark(user, cookie, node, int(q.get("iface", 0)), flt, ts)
            else:
                proc, master = spawn(viewer_argv(ts, dev, flt))
        else:
            host, port, why = console_address(mine, node, tenant)
            if why:
                raise Fail(409, why)
            # every device runs under an agent: one no agent holds is not running. Told by where the device is placed, not
            # by the address: a server whose own agent is kept on loopback (a machine with no other address) had every
            # console of that agent's devices refused here (second pass 12-08, P-14)
            if host == "127.0.0.1" and not _on_an_agent(mine, node):
                raise Fail(409, "start the device first")
            tel = socket.create_connection((host, port), timeout=5)
            tel.settimeout(None)
    except Fail as e:
        # the page shows this as its own text: the device by its name, in words (row 2; the cluster's reason is the same phrase)
        who = a.get("name") or "This device"
        refuse(sock, f"{who} is stopped. Start it to use its console." if e.msg == "start the device first" else e.msg)
        return
    except OSError as e:
        logging.warning("console of node %s: %s", node, e)
        refuse(sock, f"The console of {a.get('name') or 'this device'} does not answer.")
        return
    out = master if master is not None else tel.fileno()
    def write(data):
        if master is not None:
            os.write(master, data)
        else:
            tel.sendall(data.replace(b"\xff", b"\xff\xff"))
    if tel is not None and mode == "console":             # the current boot from its first line, then the live console
        try:
            import conrecm
            if conrecm.served(mine, node):                # its agent's recorder serves this console and shows the boot on request
                tel.sendall(conrecm.REPLAY)
        except Exception:
            pass                                          # no record is never a reason to refuse a console
    key = (user["username"], mine, int(node), mode)
    exe, bridge, ctl, peer = (None if q.get("bridge") == "python" else native_term()), None, None, None
    if exe:
        try:
            ctl, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        except OSError:
            exe = None
    # listed before the bridge carries a byte: a console the user already sees is never missing from the list (unit run 12-10)
    sess = Session(write, ctl if exe else None)
    listed(key, sess)
    try:
        if exe:                                           # every key and every byte from here on: the native bridge's, not this process's
            try:
                fds = [sock.fileno(), out, peer.fileno()]
                bridge = subprocess.Popen([exe, str(fds[0]), str(fds[1]), "pty" if master is not None else "telnet", f"ctl={fds[2]}"],
                                          pass_fds=fds, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
            except OSError:
                bridge = None                             # no bridge is never a reason to refuse a console: the loop below carries it
                sess.unbridge()
            finally:
                peer.close()
        while bridge is not None:                         # only who watches is this process's business now
            r = waitfd.readable([ctl], 1)
            if r:
                m = ctl.recv(4096)
                if not m:
                    break                                 # the bridge ended: the console closed on one side or the other
                try:
                    sess.gone(json.loads(m).get("gone"))
                except ValueError:
                    pass
            elif bridge.poll() is not None:
                break
        while bridge is None:
            r = waitfd.readable([sock, out], 30)
            if not r:
                ws_send(sock, b"", opcode=9)                      # ping keeps proxies from closing an idle console
                continue
            if out in r:
                data = os.read(master, 65536) if master is not None else tel.recv(65536)
                if not data:
                    break
                if tel is not None:
                    data = IAC_LIVE.sub(unescape, data)
                if data:
                    ws_send(sock, data)
                    sess.broadcast(data)
            if sock in r:
                op, data = ws_recv(sock)
                if op == 8:
                    break
                if op == 1:
                    try:
                        msg = json.loads(data)
                        if "resize" in msg and master is not None:
                            set_size(master, int(msg["resize"][0]), int(msg["resize"][1]))
                            os.killpg(proc.pid, signal.SIGWINCH)
                    except (ValueError, KeyError, TypeError, OSError):
                        pass
                elif op == 2 and data:
                    sess.feed(data)
    except (ConnectionError, OSError):
        pass
    finally:
        unlisted(key, sess)
        if proc is not None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
        for f in (master,):
            if f is not None:
                try:
                    os.close(f)
                except OSError:
                    pass
        if tel is not None:
            tel.close()
        if bridge is not None:
            if bridge.poll() is None:
                bridge.terminate()
            try:
                bridge.wait(2)
            except subprocess.TimeoutExpired:
                bridge.kill(); bridge.wait()
        if ctl is not None:
            ctl.close()


def _route(c):
    if not origin_ok(c.handler):
        raise Fail(403, "a console opens only from this server's own pages")
    if c.q.get("mode") in ("screen", "rdp"):               # a graphical console: the same door, its own carrier (gconsole.py)
        import gconsole
        return gconsole.route(c)
    if c.q.get("ticket") and c.q.get("share"):
        raise Fail(400, "send either ticket or share")
    if c.q.get("share"):
        watch(c.handler, c.user, c.q["share"])
    else:
        term(c.handler, c.user, c.cookie, c.q)
    return core.SENT


def ticket_post(c):
    lab = need_lab(c.user)
    node = str(int(c.body.get("node", 0)))
    if node not in lab_nodes(lab):
        raise Fail(404, "no such node")
    return {"ticket": hub.issue(c.user["username"], lab, node), "expires_in": 30}


def users_get(c):
    return sorted(r[0] for r in core.sql("select username from users") if r[0] != c.user["username"])


def share_post(c):
    b = c.body
    lab, node, mode = need_lab(c.user), int(b.get("node", 0)), str(b.get("mode") or "console")
    lab_id = lab_uuid(lab, c.cookie)
    if newest(c.user["username"], lab_id, node, mode) is None:
        raise Fail(409, "open that console first")
    try:
        s = hub.share(c.user["username"], lab, node, mode, b.get("name") or f"node {node}", str(b.get("to", "")),
                      int(b.get("minutes", 0)), bool(b.get("write")), {r[0] for r in core.sql("select username from users")}, lab_id)
    except (TicketError, ValueError) as e:
        raise Fail(getattr(e, "code", 400), getattr(e, "msg", "minutes must be a number"))
    return {k: s[k] for k in ("id", "to", "node", "mode", "write", "expires", "state")}


def shares_get(c):
    me = c.user["username"]
    return {"mine": hub.mine(me), "incoming": hub.incoming(me)}


def revoke_post(c):
    try:
        s = hub.revoke(c.user["username"], str(c.body.get("id", "")))
    except TicketError as e:
        raise Fail(e.code, e.msg)
    return {"revoked": s["id"]}


# ---------------------------------------------------------------- console records: said, switched per lab, deleted (CB-26, D14)
def _rec_ctx(c):
    import live
    lab = need_lab(c.user)
    return lab, lab_uuid(lab, c.cookie), live._cluster()


def record_get(c):
    import conrecm
    _, lab_id, _ = _rec_ctx(c)
    return {"on": conrecm.lab_records(lab_id)}


def record_post(c):
    """The lab's recording switch: kept with the lab, told to every recorder that records its devices now (this server's and
    its members'), and said again with every start. -> {"on", "not_followed": [machine names]}: the recorders that did
    not confirm it (an older version, or one that did not answer): the pane names them (review 6 round 2, item 4)."""
    import auto, live, conrecm
    live.can_edit(c.user)
    lab, lab_id, cl = _rec_ctx(c)
    on = bool(c.body.get("on", True))
    path, _ = auto.lab_file(c)
    with auto.lock:
        d = auto.load(path)
        d["record_consoles"] = on
        auto.save(path, d, c, lab)
    missed = []
    r = conrecm.conrecd.call({"op": "record", "lab": lab_id, "on": on}) or {}
    if not (r.get("ok") and r.get("op") == "record"):
        missed.append("this server")
    if cl:
        for mid in sorted((cl.CTL.lab_members(lab_id) or {}).keys()):
            if not cl.CTL.console_op(mid, "record", lab_id, on=on):
                missed.append(cl.CTL._name(mid) if hasattr(cl.CTL, "_name") else mid)
    return {"on": on, "not_followed": missed}


def record_delete(c):
    """One device's console record deleted, on the machine that keeps it. A running device keeps its console and records
    on in a fresh boot ("clear"); a recorder that cannot confirm it is a 409, never "deleted"."""
    import live
    live.can_edit(c.user)
    _, lab_id, cl = _rec_ctx(c)
    try:
        node = int(c.body.get("node"))
    except (TypeError, ValueError):
        raise Fail(400, "node is required")
    try:                                                     # a question standing there goes with the record: nothing would
        pod = core.tenant_of(lab_id, node)                   # know of it any more, and an Enter answer it (readers 12-15, V9)
        asks = core._asked(pod, node, core.console_target_of(pod, node, lab_id) or ("127.0.0.1", core.console_dial(pod, node, lab_id)), lab_id)
    except Fail:
        asks = ""                                            # stopped, or not to be read: its record can still be deleted
    if asks:
        raise Fail(409, f"its console is waiting for an answer or holds a line not yet entered ({asks.strip()[-60:]!r}): finish "
                        "that on its console first, then delete its record")
    mid = cl.CTL.placement.member_of(lab_id, node) if cl else None
    if mid and mid != "master":
        if not cl.CTL.console_op(mid, "clear", lab_id, node):
            raise Fail(409, "the machine that keeps its record did not confirm it (it did not answer, or it needs agent 0.7.19): "
                            "nothing was deleted")
    else:
        import conrecm
        r = conrecm.conrecd.call({"op": "clear", "lab": lab_id, "node": node}) or {}
        if not (r.get("ok") and r.get("op") == "clear"):
            raise Fail(409, "this server's console recorder did not confirm it: nothing was deleted")
    return {"deleted": node}


core.EXTRA_ROUTES[("GET", "/console/record")] = record_get
core.EXTRA_ROUTES[("POST", "/console/record")] = record_post
core.EXTRA_ROUTES[("POST", "/console/record/delete")] = record_delete
core.EXTRA_ROUTES[("GET", "/term")] = _route
core.EXTRA_ROUTES[("POST", "/console/ticket")] = ticket_post
core.EXTRA_ROUTES[("GET", "/console/users")] = users_get
core.EXTRA_ROUTES[("POST", "/console/share")] = share_post
core.EXTRA_ROUTES[("GET", "/console/shares")] = shares_get
core.EXTRA_ROUTES[("POST", "/console/revoke")] = revoke_post

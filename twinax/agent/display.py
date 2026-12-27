"""A device's screen, on the machine that runs it (graphical consoles: VNC, SPICE, RDP).

A device whose console is `vnc`, `spice` or `rdp` gets a screen from its QEMU, never on a port of the network: VNC (and
SPICE where this machine's QEMU has it) on a unix socket in the device's own folder, RDP as a forward from one loopback
port to the guest's port 3389 through a card of its own that reaches nothing else. A container's screen is a port inside
its own network namespace. The master is the only one who reaches a screen: it asks this agent (`POST /display` on the
paired listener, master certificate only) and the connection that asked becomes the screen's byte stream, both ways.

    kind(console)                      "vnc" | "spice" | "rdp" for a graphical console, None for a text one
    qemu_args(e, workdir, ...)         what goes on the QEMU line, and what is written in the device's folder (INFO)
    caps(qemu)                         what this machine's QEMU can do, for the master (probed by starting it once)
    caps_cached(qemu)                  the same, probed again only when the QEMU program's file changes
    route(find)                        the listener's route; `find(request)` -> the device's INFO, raising Refused

Python 3.10+ stdlib only.
"""
import hashlib, json, os, re, select, socket, subprocess, threading
import tlspipe

KINDS = ("vnc", "spice", "rdp")
ALIASES = {"html5_vnc": "vnc", "html5_rdp": "rdp", "html5_spice": "spice"}     # older labs' names for the same consoles
VNC_SOCK, SPICE_SOCK, INFO = "vnc.sock", "spice.sock", "display.json"
SUN_PATH = 107                # the longest unix socket path the kernel takes (sockaddr_un, less its end byte)
RDP_GUEST_PORT, VNC_GUEST_PORT = 3389, 5900
# the card an RDP console is reached through: its own small network, cut off from this machine and from everything else
# (restrict=on), in the range no lab addresses its devices from. The guest gets .15 from it, with no gateway and no DNS.
RDP_NET, RDP_GUEST = "169.254.77.0/24", "169.254.77.15"
LAB_OK = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
POINTERS = ("tablet", "usb-mouse", "virtio-mouse", "vmmouse")      # an option that already gives the guest a pointer of its own choice
BUF = 1 << 16


class Refused(ValueError):
    """A screen that cannot be opened; the message is the sentence the user sees. `code` is the HTTP status."""

    def __init__(self, msg, code=409):
        super().__init__(msg)
        self.code = code


TEXT = ("", "telnet", "html5_telnet")       # a text console, in the names labs were saved with


def canon(console):
    """The console's name as every part compares it: "telnet" for any text console's name (a lab saved by the old
    platform's browser console says html5_telnet: it was refused by the server and the agent both, and the device
    could not start; audit 12-08, M67), else the name as it is."""
    c = str(console or "").strip().lower()
    return "telnet" if c in TEXT else str(console)


def kind(console):
    """"vnc" | "spice" | "rdp" for a console that is a screen, None for a text console (telnet, or nothing said)."""
    c = str(console or "").strip().lower()
    c = ALIASES.get(c, c)
    return c if c in KINDS else None


def can_build(node, caps):
    """Why an agent with these capabilities cannot build this device's console, or "" when it can (or the console is text)."""
    k = kind((node or {}).get("console"))
    if not k:
        return ""
    if node.get("type") == "docker":
        return "" if (caps or {}).get("display") is not None else "its agent is older than graphical consoles"
    if node.get("type") != "qemu":
        return f"a {node.get('type')} device has a text console only"
    d = (caps or {}).get("display")
    if d is None:
        return "its agent is older than graphical consoles: update that machine's agent"
    return "" if k in (d.get("kinds") or []) else f"its QEMU cannot show a {k} console"


def info_path(workdir):
    return os.path.join(workdir, INFO)


def rdp_mac(lab, node):
    """The address of the RDP card: the device's own, the same at every start (a guest remembers a card by it), locally
    administered, and never one the lab's own cards carry (theirs start 50:)."""
    h = hashlib.sha256(f"{lab}/{int(node)}".encode()).digest()
    return "52:54:00:%02x:%02x:%02x" % (h[0], h[1], h[2])


def _has(tokens, words):
    text = " ".join(tokens).lower()
    return any(w in text for w in words)


def qemu_args(e, workdir, options=(), nic="e1000", spice=False, rdp_port=None):
    """(arguments, info) for one QEMU device with a graphical console; ([], None) for a text console.
    `options` = the device's own options as the launcher passes them on (to see what they already give the guest);
    `nic` = the card model of the device's own ports (its RDP card is the same model: the guest has that driver);
    `spice` = this machine's QEMU has SPICE; `rdp_port` = a free loopback port for the forward to the guest's RDP.
    Every screen is also on VNC: it is what the browser shows before a guest's own remote desktop answers, and what a
    SPICE console is shown as where a QEMU has no SPICE. Nothing here listens on an address of the network.
    `info` is what `route` reads later: {"kind", "vnc": socket path, "spice": socket path or None, "rdp": port or None}."""
    k = kind(e.get("console"))
    if not k:
        return [], None
    vnc = os.path.join(workdir, VNC_SOCK)
    if len(vnc.encode()) > SUN_PATH:
        raise ValueError(f"the device's folder is too deep for its screen's socket ({len(vnc.encode())} characters, {SUN_PATH} fit)")
    # force-shared: the owner's browser, a viewer the console was shared with and a desktop client see one screen together
    args, info = ["-vnc", f"unix:{vnc},share=force-shared"], {"kind": k, "vnc": vnc, "spice": None, "rdp": None}
    arch = str((e.get("qemu") or {}).get("arch") or "")
    if arch in ("x86_64", "i386") and not _has(options, POINTERS):
        # a pointer that says where it is, not how far it moved: without one the guest's arrow and the viewer's drift apart
        args += ([] if "-usb" in options else ["-usb"]) + ["-device", "usb-tablet"]
    if k == "spice" and spice:
        sock = os.path.join(workdir, SPICE_SOCK)
        args += ["-spice", f"unix=on,addr={sock},disable-ticketing=on"]
        info["spice"] = sock
    if k == "rdp":
        port = int(rdp_port or 0)
        if not 1024 <= port <= 65535:
            raise ValueError("an RDP console needs a free port on this machine for its forward")
        args += ["-netdev", f"user,id=twinaxrdp,restrict=on,net={RDP_NET},dhcpstart={RDP_GUEST},"
                            f"hostfwd=tcp:127.0.0.1:{port}-{RDP_GUEST}:{RDP_GUEST_PORT}",
                 "-device", f"{nic},netdev=twinaxrdp,mac={rdp_mac(e['lab'], e['node'])}"]
        info["rdp"] = port
    return args, info


def ctr_info(e, netns):
    """The info of a container with a graphical console: its screen is a port of its own, reached inside its network
    namespace (`netns` = that namespace's name), never through an address of this machine."""
    k = kind(e.get("console"))
    if not k:
        return None
    return {"kind": k, "netns": netns, "vnc": None, "spice": None, "rdp": None}


def write_info(workdir, info):
    """The device's display info, in its folder, replaced whole (a start that has none removes an older one)."""
    path = info_path(workdir)
    if info is None:
        try:
            os.remove(path)
        except OSError:
            pass
        return
    tmp = f"{path}.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(info, f)
    os.replace(tmp, path)


def read_info(workdir):
    try:
        with open(info_path(workdir)) as f:
            d = json.load(f)
        return d if isinstance(d, dict) and kind(d.get("kind")) else None
    except (OSError, ValueError):
        return None


def clear(workdir):
    """Before a start: the sockets an earlier run of the device left in its folder (one that was ended hard) are removed,
    so nothing takes a dead socket for this run's screen."""
    for name in (VNC_SOCK, SPICE_SOCK):
        try:
            os.remove(os.path.join(workdir, name))
        except OSError:
            pass


def up(workdir):
    """The device's screen is there: its QEMU listens on the socket (it does before the guest's first instruction). Asked
    by connecting, never by the file alone: a socket file outlives a QEMU that was ended hard."""
    info = read_info(workdir)
    if not (info and info.get("vnc") and os.path.exists(info["vnc"])):
        return False
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(1)
        s.connect(info["vnc"])
        return True
    except OSError:
        return False
    finally:
        s.close()


# ---------------------------------------------------------------- what this machine's QEMU can do
PROBES = {"vnc": ["-vnc", "unix:{dir}/v.sock"], "spice": ["-spice", "unix=on,addr={dir}/s.sock,disable-ticketing=on"],
          "rdp": ["-netdev", "user,id=p,restrict=on"]}
QUIT = b'{"execute":"qmp_capabilities"}\n{"execute":"quit"}\n'


def caps(qemu, run=subprocess.run, tmp=None):
    """{"kinds": [the console kinds a device can be given here]}: each one asked of the QEMU itself, started with no machine
    and told to quit at once (an option its build does not have ends it with an error instead). A SPICE console is
    always possible: it is shown as VNC where the QEMU has no SPICE (`spice`: whether it has)."""
    import tempfile
    have = {}
    with tempfile.TemporaryDirectory(prefix="twinax-display-", dir=tmp) as d:
        for name, opts in PROBES.items():
            try:
                r = run([qemu, "-machine", "none", "-nodefaults", "-display", "none", "-S", "-qmp", "stdio", *[o.format(dir=d) for o in opts]],
                        input=QUIT, capture_output=True, timeout=20)
                have[name] = r.returncode == 0
            except (OSError, subprocess.SubprocessError):
                have[name] = False
    kinds = (["vnc", "spice"] if have["vnc"] else []) + (["rdp"] if have["vnc"] and have["rdp"] else [])
    return {"kinds": kinds, "spice": bool(have["vnc"] and have["spice"])}


_caps_seen = {}                   # the QEMU program's path -> ((its mtime), what caps() found): asked again only when it changes


def caps_cached(qemu, run=subprocess.run, tmp=None):
    """caps(qemu), asked of the QEMU once per installed build of it (its file's mtime): the agent's capabilities are read on
    every beat, and three QEMU starts per beat are not free."""
    import shutil
    path = shutil.which(qemu) or qemu
    try:
        mtime = os.stat(path).st_mtime_ns
    except OSError:
        mtime = None
    got = _caps_seen.get(path)
    if got is None or got[0] != mtime:
        got = _caps_seen[path] = (mtime, caps(qemu, run=run, tmp=tmp))
    return got[1]


# ---------------------------------------------------------------- the door: one connection of the master, one screen
def request(body):
    """The agent's side of a screen request -> {lab, node, what}; Refused otherwise. `what`: "vnc" (what the browser
    shows), "rdp" (the guest's own remote desktop) or "native" (the protocol a desktop client of this console speaks)."""
    if not isinstance(body, dict):
        raise Refused("the request is an object", 400)
    lab = str(body.get("lab") or "")
    if not LAB_OK.fullmatch(lab):
        raise Refused("bad lab id", 400)
    try:
        node = int(body.get("node"))
    except (TypeError, ValueError):
        raise Refused("node is a number", 400)
    what = str(body.get("what") or "vnc")
    if what not in ("vnc", "rdp", "native") and not TEXT_DOOR.fullmatch(what):
        raise Refused("what is vnc, rdp, native, shell or part:<name>", 400)
    return {"lab": lab, "node": node, "what": what}


# ---------------------------------------------------------------- text doors: a shell in a container, a part's console
TEXT_DOOR = re.compile(r"shell|part:[a-z]{1,8}[0-9]{0,2}")       # part names as the master checks them (decc_routes.PART_NAME)
SHELL = "command -v bash >/dev/null 2>&1 && exec bash -l || exec sh -l"
PLAN = "multivm.json"                                            # l6d_multirun.PLAN: the parts' console sockets


RESIZE = b"\x1b]twinax-resize;"         # + b"<cols>;<rows>\x07": the master's in-band size of the terminal (never typed)


class Pty:
    """The master end of a program's terminal, as a socket: recv, sendall, shutdown, close (what `pipe` drives). Closing
    it hangs the terminal up, which ends the program. A RESIZE sequence in what is sent sizes the terminal and is taken
    out."""

    def __init__(self, fd):
        self.fd, self.closed, self.held = fd, False, b""
        self.lock, self.reading = threading.Lock(), False

    def _size(self, spec):
        import fcntl, struct, termios
        try:
            cols, rows = (int(x) for x in spec.split(b";"))
            if 0 < cols < 1000 and 0 < rows < 1000:
                with self.lock:                                  # never on a number a close gave back meanwhile
                    if self.fd is not None and not self.closed:
                        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except (ValueError, OSError, TypeError):                 # TypeError: closed meanwhile (fd None)
            pass

    def _write(self, data):
        # a copy of the descriptor, taken under the lock: a close meanwhile can never let these bytes reach another file
        # that got the same number (review of the 12-13 fixes); a write that blocks never holds the lock
        with self.lock:
            if self.fd is None or self.closed:
                raise OSError("the terminal is closed")
            fd = os.dup(self.fd)
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)

    def recv(self, n):
        """A read that a close ends: closing the descriptor never woke a read blocked on it, so the terminal was not hung
        up and the shell lived on (audit 12-13, C2-02); the reader closes it itself, so its number is never read again
        once reused."""
        with self.lock:
            if self.closed:
                return b""
            self.reading = True
        try:
            p = select.poll()
            p.register(self.fd, select.POLLIN | select.POLLHUP | select.POLLERR)
            while not self.closed:
                if p.poll(500):
                    return b"" if self.closed else os.read(self.fd, n)
            return b""
        except (OSError, ValueError):                            # EIO: the program and its terminal are gone
            return b""
        finally:
            with self.lock:
                self.reading = False
                if self.closed:
                    self._close_fd()

    def sendall(self, data):
        data, self.held = self.held + bytes(data), b""
        while data:
            i = data.find(RESIZE)
            if i < 0:
                # a sequence cut between two reads is held; a lone Escape (one byte) is never held back
                k = next((k for k in range(len(RESIZE) - 1, 1, -1) if data.endswith(RESIZE[:k])), 0)
                data, self.held = (data[:-k], data[-k:]) if k else (data, b"")
                self._write(data)
                return
            j = data.find(b"\x07", i)
            if j < 0:
                self._write(data[:i])
                self.held = data[i:] if len(data) - i < 64 else b""
                if not self.held:
                    self._write(data[i:])
                return
            self._write(data[:i])
            self._size(data[i + len(RESIZE):j])
            data = data[j + 1:]

    def shutdown(self, how=None):
        self.close()

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            if not self.reading:                                 # else the reader closes it as it leaves (recv)
                self._close_fd()

    def _close_fd(self):
        fd, self.fd = self.fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def exec_shell(rt_path, cid, run=subprocess.run, timeout=10, root=None):
    """A shell started inside a running container by the runtime's exec, its terminal handed to us over a console socket
    (as a container's own console is handed to the recorder) -> Pty. The runtime leaves once the shell runs (--detach):
    nothing of ours stands between the keys and the shell, and a resize sizes the shell's own terminal. Refused with the
    runtime's sentence."""
    import ctr, shutil, tempfile
    d = tempfile.mkdtemp(prefix="twinax-shell-")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        path = os.path.join(d, "console.sock")
        srv.bind(path)
        srv.listen(1)
        srv.settimeout(timeout)
        try:
            p = run([rt_path, f"--root={root or ctr.STATE_ROOT}", "exec", "--tty", "--detach", "--console-socket", path, cid,
                     "/bin/sh", "-c", SHELL], capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError) as err:
            raise Refused(f"the shell could not be started: {err}")
        if p.returncode != 0:
            raise Refused("the shell could not be started: " + ((p.stderr or p.stdout or "").strip().splitlines() or ["no reason given"])[-1])
        try:
            conn, _ = srv.accept()
            with conn:
                conn.settimeout(timeout)
                _, fds, _, _ = socket.recv_fds(conn, 1024, 1)
        except OSError as err:
            raise Refused(f"the shell's terminal was not handed over: {err}")
        if not fds:
            raise Refused("the shell's terminal was not handed over")
        for extra in fds[1:]:
            os.close(extra)
        return Pty(fds[0])
    finally:
        srv.close()
        shutil.rmtree(d, ignore_errors=True)


def text_door(launcher, runtime=None, shell=exec_shell, connect=None):
    """`text` for `route`, over the launcher: a shell inside a running container of this machine (the runtime's exec, on
    a terminal of its own: the container's own program and console are untouched; audit 12-08, M4), or the serial console
    of a running device's part (its socket in the plan the start wrote). Refused with the sentence otherwise."""
    def open_(req):
        k = (req["lab"], int(req["node"]))
        with launcher.lock:
            st, e = launcher.states.get(k), (getattr(launcher, "want", None) or {}).get(k)
        if not e or not st or st.get("state") not in ("starting", "running"):
            raise Refused("that device is not running on this machine")
        what = req["what"]
        if what == "shell":
            if e.get("type") != "docker":
                raise Refused("a shell is only for container devices", 400)
            import ctr
            name, path = (runtime or ctr.runtime)()
            if not path:
                raise Refused("this machine has no container runtime")
            return shell(path, ctr.name_of(*k))
        part = what.split(":", 1)[1]
        try:
            with open(os.path.join(launcher.workdir(*k), PLAN)) as f:
                parts = json.load(f).get("parts") or []
        except (OSError, ValueError, AttributeError):
            raise Refused("this device has no parts on this machine: stop and start it")
        path = next((str(p["console"]) for p in parts[1:] if isinstance(p, dict) and p.get("name") == part and p.get("console")), None)
        if not path:
            raise Refused(f"this device has no part {part} with a console of its own", 404)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5)
        try:
            (connect or s.connect)(path)
        except OSError as err:
            s.close()
            raise Refused(f"the console of part {part} does not answer: {err}")
        s.settimeout(None)
        return s
    return open_


def protocol(info, what):
    """The protocol a request for `what` gets from a device with this info: a desktop client of a SPICE console speaks
    SPICE where the QEMU serves it, VNC otherwise; of an RDP console, RDP; everything else is VNC."""
    k = kind(info.get("kind"))
    if what == "rdp" or (what == "native" and k == "rdp"):
        if k != "rdp":
            raise Refused("this device's console is not a remote desktop", 400)
        return "rdp"
    if what == "native" and k == "spice" and info.get("spice"):
        return "spice"
    return "vnc"


CLONE_NEWNET = 0x40000000


def setns(fd, nstype=CLONE_NEWNET):
    """os.setns where this Python has it (3.12+); the C library's own setns(2) through ctypes on 3.10 and 3.11."""
    f = getattr(os, "setns", None)
    if f is not None:
        return f(fd, nstype)
    import ctypes, ctypes.util
    libc = ctypes.CDLL(ctypes.util.find_library("c") or None, use_errno=True)
    if libc.setns(ctypes.c_int(fd), ctypes.c_int(nstype)) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def _in_netns(name, port, netns_dir="/run/netns", timeout=5):
    """A connection to 127.0.0.1:`port` inside the network namespace `name` (a container's own): made by a thread that
    enters the namespace and ends, so nothing else of this process ever leaves its own."""
    out = {}

    def dial():
        try:
            fd = os.open(os.path.join(netns_dir, name), os.O_RDONLY)
            try:
                setns(fd, CLONE_NEWNET)
            finally:
                os.close(fd)
            out["sock"] = socket.create_connection(("127.0.0.1", int(port)), timeout=timeout)
        except (OSError, AttributeError) as e:
            out["err"] = e
    t = threading.Thread(target=dial, name="twinax-display-netns")
    t.start()
    t.join(timeout + 2)
    if "sock" not in out:
        err = out.get("err")
        raise err if isinstance(err, OSError) else OSError(err or "the container's network could not be entered")
    return out["sock"]


def connect(info, what, timeout=5):
    """(socket, protocol) of the device's screen as `what` asks for it; Refused with the sentence when it does not answer."""
    proto = protocol(info, what)
    try:
        if info.get("netns"):
            s = _in_netns(str(info["netns"]), RDP_GUEST_PORT if proto == "rdp" else VNC_GUEST_PORT, timeout=timeout)
        elif proto == "rdp":
            s = socket.create_connection(("127.0.0.1", int(info["rdp"])), timeout=timeout)
        else:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(timeout)
            try:
                s.connect(str(info["spice" if proto == "spice" else "vnc"]))
            except OSError:
                s.close()
                raise
    except (OSError, KeyError, TypeError, ValueError) as e:
        if proto == "rdp":
            raise Refused(f"the device's remote desktop does not answer yet: {e}")
        raise Refused(f"the device's screen does not answer: {e}")
    s.settimeout(None)
    return s, proto


def pipe(a_read, a_write, a_end, sock):
    """Bytes both ways between one side given as functions (read(n) -> bytes, write(bytes), end()) and a socket, until
    either closes; both are then ended. Returns when both directions are done."""
    done = threading.Event()

    def finish():
        if done.is_set():
            return
        done.set()
        for close in (lambda: sock.shutdown(socket.SHUT_RDWR), a_end):
            try:
                close()
            except Exception:
                pass

    def up_():
        try:
            while not done.is_set():
                data = a_read(BUF)
                if not data:
                    break
                sock.sendall(data)
        except (OSError, ValueError):
            pass
        finally:
            finish()
    t = threading.Thread(target=up_, daemon=True, name="twinax-display-in")
    t.start()
    try:
        while not done.is_set():
            data = sock.recv(BUF)
            if not data:
                break
            a_write(data)
    except (OSError, ValueError):
        pass
    finally:
        finish()
        t.join(5)
        try:
            sock.close()
        except OSError:
            pass


def route(find, master_cn="twinax-master", dial=connect, text=None):
    """POST /display {lab, node, what}: the master only. The answer's body is the screen itself: after the headers this
    connection carries the screen's protocol both ways until one side closes it. `find(request)` -> the device's display
    info (raising Refused: not running here, no screen). `text(request)` opens a text door (shell, part:<name>): its
    protocol is "console", bytes as typed."""
    def handle(body, cn, h):
        if cn != master_cn:
            return h._reply(403, {"error": "only the master may do this"})
        try:
            req = request(body)
            if TEXT_DOOR.fullmatch(req["what"]):
                if text is None:
                    raise Refused("this machine opens no shells or part consoles", 400)
                sock, proto = text(req), "console"
            else:
                info = find(req)
                if not info:
                    raise Refused("this device has no screen on this machine (it was started before screens, or has a text console): "
                                  "stop and start it")
                sock, proto = dial(info, req["what"])
        except Refused as e:
            return h._reply(e.code, {"error": str(e)})
        h.send_response(200)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("X-Twinax-Display", proto)
        h.send_header("Connection", "close")
        h.end_headers()
        h.wfile.flush()
        h.close_connection = True
        conn = h.connection
        conn.settimeout(None)                             # a screen nobody touches is not an idle connection
        for s in (conn, sock) if isinstance(sock, socket.socket) else (conn,):
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                if s.family in (socket.AF_INET, socket.AF_INET6):
                    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

        both = tlspipe.BothWays(conn)
        try:
            first = h.rfile.peek(1)                       # what came with the request, or nothing yet
        except OSError:
            first = b""
        if first:
            sock.sendall(h.rfile.read1(len(first)))
        pipe(both.recv, both.sendall, lambda: conn.shutdown(socket.SHUT_RDWR), sock)
    handle.stream = True
    return handle


def finder(launcher):
    """`find` for `route`, over the launcher: only a device of this lab that runs here now, by the info its start wrote."""
    def find(req):
        k = (req["lab"], int(req["node"]))
        with launcher.lock:
            st, e = launcher.states.get(k), (getattr(launcher, "want", None) or {}).get(k)
        if not e or not st or st.get("state") not in ("starting", "running"):
            raise Refused("that device is not running on this machine")
        return read_info(launcher.workdir(*k))
    return find

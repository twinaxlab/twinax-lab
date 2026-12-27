#!/usr/bin/env python3
"""twinax-console: the console recorder of one machine (engine spec, section 5). Its own unit: it outlives the agent and
the twinax service, and a device's console is recorded whether or not anyone is watching.

One attachment per device:
  upstream  where the device's console comes from
            {"connect": [host, port]}  the recorder dials it and keeps dialling (a wrapper's port, a VPCS port)
            {"listen": "/path.sock"}   the recorder listens and the device dials in (twinax-built QEMU: `-serial` on a unix
                                       socket), so the recorder is there before the first byte
            {"exec": [argv...]}        the recorder runs a command and records what it prints (a container's own output);
                                       "{since}" in an argument becomes the time of the last recorded byte of this boot,
                                       so a re-run never records anything twice and nothing printed before it is lost
  serve     optional TCP port on which any number of telnet clients reach the device through the recorder.
            "auto" = a port of the recorder's own choice, on this machine only: for a console that takes ONE client at a
            time on a port the recorder cannot have (a VPCS under a wrapper). The recorder is then that one client and
            everyone else reaches the device through it; `front {port}` says which port that is.
Control: JSON lines on a unix socket (CTL), one request per line, one answer per line.
  attach {lab, node, upstream, serve?, boot: "new"|"same"}   detach {lab, node, end?}   boot {lab, node}
  import {id, lab, node, seq, last, data base64}   earlier text of the current boot (a device that arrived by a live move), in pages
  read {lab, node, boot?, offset?, limit?} -> data base64    list   remove {lab, node}   ping
  front {port} -> {serve}   the recorder's port in front of the console the device has on `port` (null: dial the device)
  labs -> {labs: [id]}      the labs that have a record here        remove_lab {lab}   a lab that no longer exists
A console has one source: an attach to a console another device was dialled on replaces that older attachment.
What is attached is kept on disk, so a restarted recorder dials everything again and goes on in the same boot.
A console is never let go of in silence: a detach, a remove or a replacing attach (with the asking client's pid), a device
connection that ends (EOF or its errno) or that is dropped for another, each say one line (the same words as the native
recorder's, main.rs), never anything on the console's own path.
"""
import asyncio, base64, json, logging, os, re, shutil, signal, socket, struct, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import durable
durable.install()                               # every rename of the recorder reaches the disk whole (LF-12)
import conrec

ROOT = os.environ.get("TWINAX_CONSOLE_ROOT", "/var/lib/twinax-console")
CTL = os.environ.get("TWINAX_CONSOLE_CTL", "/run/twinax/console.sock")
AGENT_DIR = os.environ.get("TWINAX_AGENT_DIR", "/var/lib/twinax-agent")
_ALLOWED = {"at": -1e9, "set": None}


def allowed_peers(now=time.monotonic, agent_dir=None):
    """Who may open a console here (audit CB-12: they were open to anyone on the network): this machine itself and the
    server it is paired with (master.json: its address and the ones it had). None = not paired (a master's own recorder,
    or no agent): every address, as before. Read again each minute."""
    if now() - _ALLOWED["at"] < 60:
        return _ALLOWED["set"]
    d, got = agent_dir or AGENT_DIR, None
    for f in ("master.json", "master.json.bak"):
        try:
            with open(os.path.join(d, f)) as fh:
                m = json.load(fh)
            got = {str(m["m"]), *[str(x) for x in (m.get("old") or [])]}
            break
        except (OSError, ValueError, KeyError, TypeError):
            continue
    if got and any(_is_mine(a) for a in got):
        got = None                                # this machine IS the server (its own agent is paired to itself): its consoles
    _ALLOWED.update(at=now(), set=got)            # are served as a master's always were (review 6 round 2, item 3)
    return got


def _is_mine(addr):
    """True when `addr` is one of this machine's own addresses (it can be bound here)."""
    try:
        fam = socket.AF_INET6 if ":" in str(addr) else socket.AF_INET
        s = socket.socket(fam, socket.SOCK_STREAM)
        try:
            s.bind((str(addr), 0))
            return True
        finally:
            s.close()
    except (OSError, ValueError):
        return False


def peer_ok(addr, allowed):
    if allowed is None:
        return True
    a = str(addr or "")
    if a.startswith("::ffff:"):
        a = a[7:]
    return a.startswith("127.") or a == "::1" or a in allowed
REDIAL_S = 0.02               # while a device is starting: often enough that its first bytes find us connected
REDIAL_IDLE_S = 1.0           # once it has been unreachable for a while
OWED_S = 5.0                 # between two tries to attach again what a restarted recorder could not
QUEUE_MAX = 1 << 20           # bytes waiting for one slow client before it is dropped (never the device, never the others)
# Keys typed while the device's console is not connected yet (a device just started: its process is up and counts as
# ready, the recorder's dial or the device's dial-in comes a moment later) are held and sent when it connects, instead of
# dropped: the first command after a restart was lost 2 times in 8 (`ip 10.77.0.1/24` never taken, 2026-12-02). Only
# what was typed in the last HELD_S: an old keystroke never lands in a boot (a key can stop a boot loader), at most HELD_MAX.
HELD_S = 5.0
HELD_MAX = 4096
FRONT_PORTS = (20000, 32767)  # where an "auto" port is picked: below every console port and below what the kernel hands out
LAB_ID = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
TELNET_NOP = b"\xff\xf1"                     # IAC NOP
IAC_HELLO = bytes([255, 251, 1, 255, 251, 3, 255, 251, 0, 255, 253, 0])      # telnet: WILL ECHO, WILL SGA, WILL BINARY, DO BINARY: what QEMU's own
                                                                              # console and console wrappers send, so every client already knows it
REPLAY = bytes([255, 250, 82, 255, 240])      # a client that wants the current boot shown first says so (telnet subnegotiation "R").
                                              # Only on request: a script on the console must never be fed old prompts.


strip_iac = conrec.strip_iac      # removes telnet negotiation from a stream (also used when a raw boot is read)
log = logging.getLogger("twinax-console")


def peer_pid(sock):
    """Who is on the other end of a unix socket (SO_PEERCRED), 0 when not known. Once per connection, never per byte."""
    try:
        return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[0]
    except (OSError, AttributeError, struct.error):
        return 0


def who(pid):
    """'pid 1234 (twinax-agent)' for the journal; None: the recorder itself (at its start, or a call inside this process)."""
    if pid is None:
        return "the recorder itself"
    if pid <= 0:
        return "an unknown peer"
    try:
        with open(f"/proc/{pid}/comm") as f:
            return f"pid {pid} ({f.read().strip()})"
    except OSError:
        return f"pid {pid} (gone)"


def dev_name(lab, node):
    return f"{str(lab)[:8]}/{node}"


def reached_itself(sock):
    """A dial that connected to nobody but itself: the system gave it the very port it dialled as its source (possible for
    any local port inside the range outgoing connections are numbered from, while nobody listens on it yet)."""
    try:
        return sock.getsockname()[:2] == sock.getpeername()[:2]
    except OSError:
        return False


def drop_now(sock):
    """Close a connection so that nothing of it lingers: reset, not the polite close. A dial that reached itself and is
    closed politely leaves its port unusable for a minute more (both of its ends are that port, waiting each other out)."""
    import struct
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    except OSError:
        pass
    if hasattr(sock, "close"):                         # asyncio's own view of a socket has none: its transport closes it
        sock.close()


def escape_iac(data):
    """0xff doubled toward a telnet peer: a data byte 0xff never reads as the start of a command (IAC)."""
    return data.replace(b"\xff", b"\xff\xff")


class Attachment:
    def __init__(self, daemon, lab, node, upstream, serve, tag=None, front=False):
        self.front = bool(front) or serve == "auto"        # serve on a port of our own choice, local only
        self.d, self.lab, self.node, self.upstream, self.tag = daemon, lab, int(node), upstream, tag
        self.serve = None if serve == "auto" else serve
        self.rec = conrec.Record(daemon.root, lab, node, boot_max=int(os.environ.get("TWINAX_CONSOLE_BOOT_MAX") or conrec.BOOT_MAX),
                                 device_max=int(os.environ.get("TWINAX_CONSOLE_DEVICE_MAX") or conrec.DEVICE_MAX), saver=daemon.saver)
        self.clients, self.up_writer, self.tasks, self.servers = {}, None, [], []
        self.held = []                # (monotonic time, keys) typed while no device connection was up (HELD_S)
        self.listen_ino = None        # the inode of our listen socket's path: unlinked only while it is still ours
        self.connected, self.closed, self.last_byte, self.at = False, False, None, time.monotonic()
        self.dev_at, self.dropped = None, None  # when the device connection that is up now came; a writer this recorder dropped
        self.told = [None, 0]         # the last "device connection ended" line and how many came since unsaid (one a second)
        self.ready_rx = None          # the device's readiness pattern, kept for a restart of the recorder
        self.links, self.refused = 0, False     # this boot: connections from the device so far; a dial found nobody before the first

    @staticmethod
    def _defer(fn):
        """A disk write off the recorder's loop (a keystroke never waits for it)."""
        try:
            asyncio.get_running_loop().run_in_executor(None, fn)
        except RuntimeError:
            fn()

    def linked(self):
        """The device's console is connected (again). Its readiness time is a true one only when nothing it printed in this
        boot can have been missed: a dialled console must have been found closed at least once before (the recorder was
        there before it opened), and any connection after the first means a stretch in between was not seen."""
        self.links += 1
        if self.links > 1:
            self.rec.late("gap", self._defer)
        elif "connect" in self.upstream and not self.refused:
            self.rec.late("head", self._defer)

    def new_boot(self):
        """A new boot on a console that stays attached: the connection that is up now saw it from its first byte."""
        n = self.rec.new_boot()
        self.links, self.refused = (1 if self.connected else 0), False
        return n

    def spec(self):
        return {"lab": self.lab, "node": self.node, "upstream": self.upstream, "serve": self.serve, "tag": self.tag, "front": self.front,
                "ready": self.ready_rx}

    def set_ready(self, pattern):
        """Readiness (step 5c): the type's pattern, looked for in this boot. -> a sentence when it cannot be used."""
        said = self.rec.set_ready(pattern)
        self.ready_rx = pattern if (pattern and not said) else None
        return said

    async def start(self, boot):
        self.rec.new_boot() if boot == "new" else self.rec.resume()
        if boot != "new" and "exec" not in self.upstream:
            self.rec.late("gap", self._defer)              # this boot went on without us (a restarted recorder, a moved device): what it printed meanwhile was not seen
        if "listen" in self.upstream:
            path = self.upstream["listen"]
            os.makedirs(os.path.dirname(path), exist_ok=True)
            try:
                os.unlink(path)
            except OSError:
                pass
            self.servers.append(await asyncio.start_unix_server(self._device_in, path))
            self.listen_ino = os.lstat(path).st_ino
        elif "exec" in self.upstream:
            self.tasks.append(asyncio.ensure_future(self._run()))
        else:
            self.tasks.append(asyncio.ensure_future(self._dial()))
        if self.front:
            await self._serve_front()
        elif self.serve:
            self.servers.append(await asyncio.start_server(self._client_in, "0.0.0.0", int(self.serve), reuse_address=True))

    async def _serve_front(self):
        """The port kept from before a restart when it is still free (open consoles find it again), else a new one."""
        import random
        tries = ([int(self.serve)] if self.serve else []) + random.sample(range(FRONT_PORTS[0], FRONT_PORTS[1] + 1), 64)
        for port in tries:
            try:
                self.servers.append(await asyncio.start_server(self._client_in, "127.0.0.1", port, reuse_address=True))
            except OSError:
                continue
            self.serve = port
            return
        raise OSError("no free port to serve this console on")

    def said(self):
        """Its device connection, its clients and its boot so far, for one line of the journal."""
        dev = (f"its {self.kind()} device connection (up {self._age()} ms) closed here" if self.up_writer is not None and self.connected
               else "no device connection")
        return f"{dev}, {len(self.clients)} client(s), {self.rec.total()} bytes this boot"

    def kind(self):
        return "tcp" if "connect" in self.upstream else "unix"

    def _age(self):
        return round((time.monotonic() - self.dev_at) * 1000) if self.dev_at else 0

    def gone(self, ended, why):
        """The device connection is gone: `ended` from the device's side (EOF, an errno), else dropped here (for another)."""
        now = time.monotonic()
        if ended and self.told[0] is not None and now - self.told[0] < 1.0:
            self.told[1] += 1                          # a console taken and closed again at once: one such line a second
            return
        more = f" ({self.told[1]} more since the last line, not said)" if self.told[1] else ""
        log.info("twinax-console: %s: %s device connection %s (%s) after %d ms, %d client(s), %d bytes this boot%s", dev_name(self.lab, self.node),
                 self.kind(), "ended" if ended else "dropped here", why, self._age(), len(self.clients), self.rec.total(), more)
        self.told = [now, 0]

    async def stop(self, end, why="", asker=None):
        if why:                                        # never in silence: why, who asked, what was cut (deploy1-fixes12)
            log.info("twinax-console: %s: let go (%s%s) by %s: %s", dev_name(self.lab, self.node), why, ", boot closed" if end else "",
                     who(asker), self.said())
        self.closed = True
        for t in self.tasks:
            t.cancel()
        for s in self.servers:
            s.close()
        for w in list(self.clients):
            w.close()
        if self.up_writer:
            self.up_writer.close()
        if "listen" in self.upstream and self.listen_ino is not None:
            try:
                if os.lstat(self.upstream["listen"]).st_ino == self.listen_ino:     # never another attachment's socket
                    os.unlink(self.upstream["listen"])
            except OSError:
                pass
        if end:
            self.rec.end_boot()
        else:
            self.rec.release()                         # its file is closed now, never left to the garbage collector (12-04)

    # ---- the device side
    async def _dial(self):
        host, port = self.upstream["connect"]
        tries = 0
        while not self.closed:
            try:
                r, w = await asyncio.open_connection(host, int(port))
            except OSError:
                tries += 1
                self.refused = self.refused or self.links == 0        # its console was not open yet: we were there before it
                await asyncio.sleep(REDIAL_S if tries < 1500 else REDIAL_IDLE_S)
                continue
            sock = w.get_extra_info("socket")
            if sock is not None and reached_itself(sock):
                # nobody listens yet and the system gave this dial the console's own port as its source: it reached itself,
                # and would hold the port the device needs (see native/console main.rs, self_connected)
                drop_now(sock)
                w.transport.abort()                    # at once: nothing of it is waited for
                tries += 1
                self.refused = self.refused or self.links == 0
                await asyncio.sleep(REDIAL_S)
                continue
            if sock is not None:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.linked()
            w.write(TELNET_NOP)                        # a dialled VPCS prints its banner and prompt only once its peer sends
            began = time.monotonic()                   # something: a no-op wakes it, never a key (native main.rs: linked)
            await self._pump(r, w, telnet=True)
            # a console that takes the connection and drops it at once (a wrapper with no device behind it yet) is dialled
            # again after a pause, slower and slower, never in a busy loop (audit L15-2: 7 320 connections a second)
            tries = 0 if time.monotonic() - began >= 1.0 else tries + 1
            await asyncio.sleep(REDIAL_S if tries < 1500 else REDIAL_IDLE_S)

    async def _run(self):
        import datetime
        tries = 0
        while not self.closed:
            b = (self.rec.boots() or [{}])[-1]
            since = datetime.datetime.fromtimestamp(self.last_byte or b.get("started") or 0, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            argv = [a.replace("{since}", since) for a in self.upstream["exec"]]
            try:
                p = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                                                         stdin=asyncio.subprocess.DEVNULL)
            except OSError:
                await asyncio.sleep(REDIAL_IDLE_S)
                continue
            self.connected, got = True, False
            try:
                while True:
                    data = await p.stdout.read(65536)
                    if not data:
                        break
                    got = True
                    self.rec.write(data)
                    self.last_byte = self.rec.clock()
                    for cw in list(self.clients):
                        self._send(cw, data)
            finally:
                self.connected = False
                if p.returncode is None:
                    try:
                        p.kill()
                    except ProcessLookupError:
                        pass
                await p.wait()
            tries = 0 if got else tries + 1
            await asyncio.sleep(0.1 if tries < 100 else REDIAL_IDLE_S)

    async def _device_in(self, r, w):
        if self.up_writer is not None:                 # one device per socket: a second dial-in replaces a dead first
            if self.connected:
                self.gone(False, f"replaced by a new dial-in from {who(peer_pid(w.get_extra_info('socket')))}")
            self.dropped = self.up_writer
            self.up_writer.close()
        self.linked()
        await self._pump(r, w)

    async def _pump(self, r, w, telnet=False):
        self.up_writer, self.connected, self.dev_at = w, True, time.monotonic()
        neg, end = [b""], "EOF"
        try:
            await self._send_held(w)
            while True:
                data = await r.read(65536)
                if not data:
                    break
                if telnet:                             # a dialled console speaks telnet: its option bytes are not console text
                    data = strip_iac(data, neg)
                    if not data:
                        continue
                self.rec.write(data)
                for cw in list(self.clients):
                    self._send(cw, data)
        except asyncio.IncompleteReadError:
            pass
        except OSError as e:
            end = f"errno {e.errno} ({e.strerror})" if e.errno else str(e)
        finally:
            if not self.closed and self.dropped is not w:     # not let go of here (stop and _device_in say their own line)
                self.gone(True, end)
            if self.dropped is w:
                self.dropped = None
            if self.up_writer is w:                    # a replaced connection's end leaves its successor connected
                self.up_writer, self.connected = None, False
            w.close()

    async def _send_held(self, w):
        """What was typed while the device was not connected, sent as soon as it is: only the last HELD_S of it."""
        now, held, self.held = time.monotonic(), self.held, []
        keys = b"".join(k for t, k in held if now - t <= HELD_S)
        if keys:
            self.rec.late("typed", self._defer)
            w.write(escape_iac(keys) if "connect" in self.upstream else keys)
            await w.drain()

    # ---- the client side (serve mode)
    def _send(self, cw, data):
        if cw.transport.get_write_buffer_size() > QUEUE_MAX:
            cw.close()                                 # a client that does not read is cut loose; the device is never slowed
            self.clients.pop(cw, None)
            return
        cw.write(escape_iac(data))                     # the clients speak telnet (IAC_HELLO): a 0xff of the device's is data

    async def _client_in(self, r, w):
        peer = (w.get_extra_info("peername") or ("",))[0]
        if not peer_ok(peer, allowed_peers()):         # CB-12: only this machine and its server type on its devices
            log.warning("twinax-console: a console connection from %s refused (not this machine's server)", peer)
            w.close()
            return
        sock = w.get_extra_info("socket")
        if sock is not None:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        state = [b""]
        self.clients[w] = state
        w.write(IAC_HELLO)
        try:
            while True:                                # stays open while the device restarts: bytes simply resume
                data = await r.read(65536)
                if not data:
                    break
                if REPLAY in state[0] + data:          # the app's terminal: the boot so far, then the live console
                    w.write(escape_iac(self.rec.tail()))
                keys = strip_iac(data, state)
                if keys and self.up_writer is not None:
                    self.rec.late("typed", self._defer)             # a prompt seen after this may be the device's answer to it, not its own line
                    self.up_writer.write(escape_iac(keys) if "connect" in self.upstream else keys)   # a dialled console is telnet too
                    await self.up_writer.drain()       # a device that reads slowly: this client waits, nothing typed is ever cut
                elif keys:                             # no device connection yet: held for it (HELD_S), never dropped
                    self.held.append((time.monotonic(), keys))
                    while sum(len(k) for _, k in self.held) > HELD_MAX:
                        self.held.pop(0)
        except OSError:
            pass
        finally:
            self.clients.pop(w, None)
            w.close()


class Daemon:
    def __init__(self, root=ROOT, ctl=CTL):
        self.root, self.ctl, self.att = root, ctl, {}
        self.owed, self.owed_at = {}, 0.0           # (lab, node) -> what a restarted recorder could not attach again yet (_again)
        self.imports, self.imported = {}, []        # (lab, node) -> pages so far; ids already put in front (a repeated page is taken once)
        self.state = os.path.join(root, "attached.json")
        self.asker = None                           # the pid of the control client whose request is handled now (None: this process)
        self.saver = conrec.Saver()                 # the records' index files, written off the loop (fault 50)
        self.turn = asyncio.Lock()                  # held by the one request that opens, closes or deletes a record (TURNS)

    async def _unsaved(self, folder):
        """Before `folder` is deleted: nothing that waits under it is written any more, and none under it is being written.
        The consoles go on meanwhile (native/console holds such a request the same way). No await may follow before the
        delete: only this loop gives the saver new files."""
        while not self.saver.forget(folder):
            await asyncio.sleep(0.05)

    def _off_path(self):
        return os.path.join(self.root, "off-labs.json")

    def off_labs(self):
        """Labs whose consoles are not recorded here (audit CB-26, D14), kept across restarts."""
        if getattr(self, "_off", None) is None:
            try:
                with open(self._off_path()) as f:
                    self._off = set(json.load(f))
            except (OSError, ValueError):
                self._off = set()
        return self._off

    def set_record(self, lab, on):
        off = self.off_labs()
        (off.discard if on else off.add)(lab)
        os.makedirs(self.root, exist_ok=True)
        tmp = self._off_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(sorted(off), f)
        os.replace(tmp, self._off_path())
        for k, a in self.att.items():
            if k[0] == lab:
                a.rec.keep = bool(on)

    def _save(self):
        os.makedirs(self.root, exist_ok=True)
        tmp = self.state + ".tmp"
        with open(tmp, "w") as f:
            json.dump([a.spec() for a in self.att.values()] + [{k: v for k, v in s.items() if k != "said"} for s in self.owed.values()], f)
        os.replace(tmp, self.state)

    async def restore(self):
        try:
            specs = json.load(open(self.state))
        except (OSError, ValueError):
            return
        for s in specs if isinstance(specs, list) else []:
            try:
                self.owed[(s["lab"], int(s["node"]))] = s  # all of them before the first: a stop half way forgets no device
            except (KeyError, TypeError, ValueError):
                logging.error("a line of %s cannot be read: %r", self.state, s)
        await self._again()

    async def _again(self):
        """Attach what an earlier recorder had and this one has not yet. One that fails (its port busy for a moment) stays on
        the list and is tried again every OWED_S, until the device is attached anew or let go."""
        same = lambda a, b: any(a.get(k) is not None and a.get(k) == b.get(k) for k in ("connect", "listen"))
        for key, s in list(self.owed.items()):
            try:
                if any(same(s["upstream"], o.upstream) for o in self.att.values()):
                    self.owed.pop(key, None)               # its console is another device's by now
                    self._save()
                    continue
                a = await self.attach(s["lab"], s["node"], s["upstream"], s.get("serve"), "same", s.get("tag"), s.get("front"))
                a.set_ready(s.get("ready"))                # found again in what the boot has printed so far
                self._save()
            except Exception as e:
                if not s.get("said"):
                    s["said"] = True
                    logging.error("could not re-attach %s/%s, tried again: %s", s.get("lab"), s.get("node"), e)
        self.owed_at = time.monotonic()

    async def attach(self, lab, node, upstream, serve, boot, tag=None, front=False, asker=None):
        key = (lab, int(node))
        if "listen" in upstream:                           # the same for a socket path: two on one path would share one file.
            for k, o in list(self.att.items()):            # Never a path a device is connected on now: it cannot dial again by
                if k != key and o.upstream.get("listen") == upstream["listen"] and o.connected:      # itself, so the attach is refused
                    raise ValueError(f"that console socket is in use by a running device ({k[0]}/{k[1]})")
        old = self.att.pop(key, None)
        if old:
            await old.stop(end=boot == "new", why="a new attach of it", asker=asker)     # a new boot ends the one before it
        on_it = f"an attach of {dev_name(lab, node)} on its console"
        if "connect" in upstream:                          # that console now belongs to this device: whoever was dialled there before is gone
            same = [str(upstream["connect"][0]), int(upstream["connect"][1])]
            for k, o in list(self.att.items()):
                if "connect" in o.upstream and [str(o.upstream["connect"][0]), int(o.upstream["connect"][1])] == same:
                    await self.att.pop(k).stop(end=True, why=on_it, asker=asker)
        if "listen" in upstream:
            for k, o in list(self.att.items()):
                if k != key and o.upstream.get("listen") == upstream["listen"]:
                    await self.att.pop(k).stop(end=True, why=on_it, asker=asker)
        a = Attachment(self, lab, node, upstream, serve, tag, front)      # tag: who made it (so each caller tidies only its own)
        a.rec.keep = lab not in self.off_labs()            # the lab's switch, before its first byte (CB-26)
        try:
            await a.start(boot)
        except BaseException:                              # a start that failed half way (its serve port taken) leaves
            await a.stop(end=False, why="its attach failed")   # nothing running: its dial task held the device's one console
            self._save()                                   # connection for ever (audit L15-4); attached.json says so
            raise
        self.att[key] = a
        self.owed.pop(key, None)
        self._save()
        return a

    def forget_imports(self, lab, node=None):
        """The records of a lab (or of one device) are deleted: what waits here of a moved text goes with them, and its last
        page is answered as taken, or the deleted text would come back with it."""
        for k in [k for k in self.imports if k[0] == lab and node in (None, k[1])]:
            self.imported = (self.imported + [self.imports.pop(k)["id"]])[-200:]

    TURNS = ("attach", "boot", "detach", "clear", "remove", "remove_lab")

    async def handle(self, req):
        asker = self.asker                             # read before the first await: another client's request may come meanwhile
        if req.get("op") not in self.TURNS:
            return await self._handle(req, asker)
        async with self.turn:                          # in the order they were asked (native/console: must_wait): a device attached
            return await self._handle(req, asker)      # while a delete waited for the disk went with the old one (fault 50)

    async def _handle(self, req, asker):
        op, lab, node = req.get("op"), req.get("lab"), req.get("node")
        key = (lab, int(node)) if node is not None else None
        if op == "ping":
            return {"ok": True, "attached": len(self.att)}
        if op == "list":                               # asked at each pass of the agent: the moment to try what is still owed
            if self.owed and not self.turn.locked() and time.monotonic() - self.owed_at >= OWED_S:
                async with self.turn:
                    await self._again()
            return {"ok": True, "devices": [{**{k: v for k, v in a.spec().items() if k != "ready"}, "connected": a.connected, "clients": len(a.clients),
                                             "boot": a.rec.current(), "bytes": a.rec.total(), "age": int(time.monotonic() - a.at),
                                             "ready": a.rec.ready(), "ready_pattern": bool(a.ready_rx),
                                             **({"ready_late": a.rec.ready_late()} if a.rec.ready_late() else {})} for a in self.att.values()]}
        if op == "labs":
            try:
                return {"ok": True, "labs": sorted(d for d in os.listdir(self.root) if LAB_ID.match(d))}
            except OSError:
                return {"ok": True, "labs": []}
        if op == "record":                             # a lab's consoles recorded or not (D14); its attachments follow at once
            if not LAB_ID.match(str(lab or "")):
                return {"ok": False, "error": "not a lab id"}
            self.set_record(lab, bool(req.get("on", True)))
            return {"ok": True, "op": "record", "on": lab not in self.off_labs()}
        if op == "clear":                              # a device's record deleted; a running console goes on (CB-26)
            if not LAB_ID.match(str(lab or "")) or node is None:
                return {"ok": False, "error": "lab and node are required"}
            await self._unsaved(os.path.join(self.root, lab, str(int(node))))
            self.forget_imports(lab, int(node))
            a = self.att.get(key)
            if a:
                a.rec.clear()
            else:
                conrec.Record(self.root, lab, int(node), saver=self.saver).remove()
            return {"ok": True, "op": "clear"}
        if op == "remove_lab":
            if not LAB_ID.match(str(lab or "")):
                return {"ok": False, "error": "not a lab id"}
            for k in [k for k in self.owed if k[0] == lab]:
                del self.owed[k]
            for k in [k for k in self.att if k[0] == lab]:
                await self.att.pop(k).stop(end=True, why="remove_lab", asker=asker)
            await self._unsaved(os.path.join(self.root, lab))
            self._save()
            self.forget_imports(lab)
            shutil.rmtree(os.path.join(self.root, lab), ignore_errors=True)
            return {"ok": True}
        if op == "attach":
            if req.get("record") in (True, False) and LAB_ID.match(str(lab or "")):
                self.set_record(lab, req["record"])         # the server says the lab's switch with each start (CB-26)
            self.owed.pop(key, None)                        # a start of its own now: what was owed from before is over
            a = await self.attach(lab, node, req["upstream"], req.get("serve"), req.get("boot") or "same", req.get("tag"), asker=asker)
            said = a.set_ready(req.get("ready"))               # a pattern that cannot be used is said; the device is recorded all the same
            self._save()
            return {"ok": True, "boot": a.rec.current(), "serve": a.serve, **({"ready_error": said} if said else {})}
        if op == "front":                                  # asked at every console open: an answer, never a wait
            port = int(req.get("port") or 0)
            a = next((x for x in self.att.values() if x.front and x.serve and (x.upstream.get("connect") or [0, 0])[1] == port), None)
            return {"ok": True, "serve": a.serve if a else None}
        if op == "boot":
            a = self.att.get(key)
            if not a:
                return {"ok": False, "error": "not attached"}
            return {"ok": True, "boot": a.new_boot()}
        if op == "detach":
            a, owed = self.att.pop(key, None), self.owed.pop(key, None)
            if a:
                await a.stop(end=bool(req.get("end", True)), why="detach", asker=asker)
            if a or owed:
                self._save()
            return {"ok": True}
        if op == "import":
            mid, seq = str(req.get("id") or ""), int(req.get("seq") or 0)
            if mid in self.imported:
                return {"ok": True, "done": True}
            buf = self.imports.setdefault(key, {"id": mid, "seq": -1, "data": bytearray(), "cut": 0})
            if buf["id"] != mid:                           # a newer move of the same device replaces an unfinished older one
                buf = self.imports[key] = {"id": mid, "seq": -1, "data": bytearray(), "cut": 0}
            if buf["seq"] < 0 < seq:                       # the pages before it were confirmed by a recorder that is gone, so
                logging.warning("%s: the first part of its earlier console text was lost in a restart of the recorder: the rest is recorded",
                                dev_name(lab, node))       # they never come again: the rest is taken and says so (waited for, it
                buf["seq"], buf["data"] = seq - 1, bytearray(conrec.CUT_OFF)    # stood in the way of every later moved text)
            if seq == buf["seq"] + 1:
                buf["data"] += base64.b64decode(req.get("data") or "")
                buf["seq"] = seq
                keep = int(os.environ.get("TWINAX_CONSOLE_BOOT_MAX") or conrec.BOOT_MAX)
                if len(buf["data"]) > 2 * keep:            # longer than a boot may be: its start and newest bytes are kept
                    cut = len(buf["data"]) - 2 * keep
                    del buf["data"][keep:keep + cut]
                    buf["cut"] += cut
            if not (req.get("last") and seq == buf["seq"]):
                return {"ok": True, "done": False, "seq": buf["seq"]}
            a = self.att.get(key)
            rec = a.rec if a else conrec.Record(self.root, lab, node, saver=self.saver)
            if rec.current() is None:                      # nothing recorded here yet: the moved text is its first boot
                rec.resume(); rec.end_boot()
            got = self.imports[key]

            def taken():
                del self.imports[key]
                self.imported = (self.imported + [mid])[-200:]
            # refused by the disk: raised, and the text is still here when its last page is offered again
            rec.prepend(bytes(got["data"]), got["cut"], taken, mid)
            return {"ok": True, "done": True, **({"truncated": got["cut"]} if got["cut"] else {})}
        if op in ("read", "remove"):
            a = self.att.get(key)
            rec = a.rec if a else conrec.Record(self.root, lab, node, saver=self.saver)
            if op == "remove":
                if self.owed.pop(key, None):
                    self._save()
                if a:
                    await a.stop(end=True, why="remove", asker=asker)
                    self.att.pop(key, None)
                    self._save()
                await self._unsaved(rec.dir)
                self.forget_imports(lab, int(node))
                rec.remove()
                return {"ok": True}
            got = rec.read(req.get("boot"), req.get("offset") or 0, req.get("limit") or (1 << 20))
            return {"ok": True, **{k: v for k, v in got.items() if k != "data"}, "data": base64.b64encode(got["data"]).decode(),
                    "first_line": rec.first_line(got["boot"]) if got["boots"] else "", "info": rec.boots()}
        return {"ok": False, "error": f"unknown op {op!r}"}

    async def _ctl_client(self, r, w):
        pid = peer_pid(w.get_extra_info("socket"))
        try:
            while True:
                line = await r.readline()
                if not line:
                    break
                try:
                    self.asker = pid
                    res = await self.handle(json.loads(line))
                except Exception as e:
                    logging.exception("control request failed")
                    res = {"ok": False, "error": str(e)[:200]}
                w.write(json.dumps(res).encode() + b"\n")
                await w.drain()
        except OSError:
            pass
        finally:
            w.close()

    async def run(self):
        os.makedirs(os.path.dirname(self.ctl), exist_ok=True)
        try:
            os.unlink(self.ctl)
        except OSError:
            pass
        await self.restore()
        srv = await asyncio.start_unix_server(self._ctl_client, self.ctl, limit=1 << 20)
        os.chmod(self.ctl, 0o600)
        stop = asyncio.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_event_loop().add_signal_handler(sig, stop.set)
        await stop.wait()
        srv.close()
        for a in list(self.att.values()):               # the devices go on running: their boots stay open for the next recorder
            await a.stop(end=False)
        self.saver.flush(20)                            # what waits is written (native/console: within what a stop is given)


def call(req, ctl=CTL, timeout=5.0):
    """One control request from another process (the agent, the twinax service). None when the recorder is not there."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:                                               # closed on every path: a refused or timed-out call left its socket open
        s.settimeout(timeout)                          # until the garbage collector ran (12-04)
        s.connect(ctl)
        s.sendall(json.dumps(req).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(1 << 20)
            if not chunk:
                break
            buf += chunk
        return json.loads(buf) if buf else None
    except (OSError, ValueError):
        return None
    finally:
        s.close()


def private(root=None):
    """Console records hold what was typed (audit CB-26): readable by root only. New files 0600 in 0700 folders (umask),
    and what an older version left readable is made so too."""
    os.umask(0o077)
    root = root or ROOT
    for d, dirs, files in os.walk(root):
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
        for f in files:
            try:
                os.chmod(os.path.join(d, f), 0o600)
            except OSError:
                pass


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    private()
    asyncio.run(Daemon().run())

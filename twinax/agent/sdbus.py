"""The service manager asked directly, on one kept connection: StartTransientUnit and StopUnit over systemd's own private
socket (/run/systemd/private, root only), instead of a `systemd-run` or `systemctl` process for every start and stop.

Written from the D-Bus specification (wire format, SASL EXTERNAL) and systemd's documented D-Bus API
(org.freedesktop.systemd1.Manager: StartTransientUnit, StopUnit, Subscribe, signal JobRemoved). Python 3.10+ stdlib only.

    m = Manager()                                   # connects lazily; any failure -> SdbusError, the caller falls back
    m.start_transient("twinax-x-1.service", props, ["/usr/bin/env", ...], wait_s=30)   -> "done" | "failed" | ...
    m.stop("twinax-x-1.service", wait_s=30)          -> "done" | ...

`props` = [(name, signature, value)] with the signatures systemd documents for each property ("s", "b", "t", "as", ...).
One request at a time (a lock): the agent's starts are threads, and the answer to each is matched by its serial."""
import os, socket, struct, threading, time

PRIVATE = "/run/systemd/private"
CONNECT_S = 2.0                  # a connection that is not up and answering a Ping in this long is given up (the command runs)
CONNECT_FAILS_OFF = 3            # that many failed connections in a row: the service manager is not asked directly in this run
NUDGE_S = 0.02                   # no answer to a fresh connection's first message this soon: it is nudged (see _connect)
DEST, PATH, IFACE = "org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager"


class SdbusError(Exception):
    """The connection broke or did not answer: whether the call took effect is not known (the caller looks)."""


class SdbusRefused(SdbusError):
    """The service manager answered with an error (`name`): the call did not take effect."""
    def __init__(self, name, why):
        super().__init__(f"{name}: {why}")
        self.name = name


class SdbusTimeout(SdbusError):
    """No answer in the time given (the call may still take effect)."""


class SdbusUnusable(SdbusError):
    """This client cannot talk to this service manager at all (another byte order): switch it off."""


def _pad(buf, n):
    buf.extend(b"\0" * (-len(buf) % n))


def _sig_items(sig):
    """Split a signature into its complete types."""
    out, i = [], 0
    while i < len(sig):
        j = _skip(sig, i)
        out.append(sig[i:j]); i = j
    return out


def _skip(sig, i):
    c = sig[i]
    if c == "a":
        return _skip(sig, i + 1)
    if c in "({":
        close, depth, j = ")" if c == "(" else "}", 1, i + 1
        while depth:
            if sig[j] in "({":
                depth += 1
            elif sig[j] in ")}":
                depth -= 1
            j += 1
        return j
    return i + 1


ALIGN = {"y": 1, "b": 4, "n": 2, "q": 2, "i": 4, "u": 4, "x": 8, "t": 8, "d": 8, "s": 4, "o": 4, "g": 1, "a": 4, "(": 8, "{": 8, "v": 1, "h": 4}


def _put(buf, t, v):
    """Marshal value v of complete type t (little endian)."""
    c = t[0]
    _pad(buf, ALIGN[c])
    if c in "bu":
        buf += struct.pack("<I", int(bool(v)) if c == "b" else int(v))
    elif c == "i":
        buf += struct.pack("<i", int(v))
    elif c == "t":
        buf += struct.pack("<Q", int(v))
    elif c == "x":
        buf += struct.pack("<q", int(v))
    elif c == "y":
        buf += struct.pack("<B", int(v))
    elif c in "so":
        b = v.encode()
        buf += struct.pack("<I", len(b)) + b + b"\0"
    elif c == "g":
        b = v.encode()
        buf += struct.pack("<B", len(b)) + b + b"\0"
    elif c == "v":
        sig, val = v
        _put(buf, "g", sig)
        _put(buf, sig, val)
    elif c == "a":
        inner = t[1:]
        at = len(buf)
        buf += b"\0\0\0\0"
        _pad(buf, ALIGN[inner[0]])
        start = len(buf)
        for x in v:
            _put(buf, inner, x)
        struct.pack_into("<I", buf, at, len(buf) - start)
    elif c in "({":
        for st, x in zip(_sig_items(t[1:-1]), v):
            _put(buf, st, x)
    else:
        raise SdbusError(f"type {t} is not written here")


def _get(data, pos, t):
    """Unmarshal one value of complete type t at pos -> (value, new pos)."""
    c = t[0]
    pos += -pos % ALIGN[c]
    if c in "bu":
        v = struct.unpack_from("<I", data, pos)[0]
        return (bool(v) if c == "b" else v), pos + 4
    if c == "i":
        return struct.unpack_from("<i", data, pos)[0], pos + 4
    if c in "tx":
        return struct.unpack_from("<Q" if c == "t" else "<q", data, pos)[0], pos + 8
    if c == "y":
        return data[pos], pos + 1
    if c in "so":
        n = struct.unpack_from("<I", data, pos)[0]
        return data[pos + 4:pos + 4 + n].decode(errors="replace"), pos + 5 + n
    if c == "g":
        n = data[pos]
        return data[pos + 1:pos + 1 + n].decode(), pos + 2 + n
    if c == "v":
        sig, pos = _get(data, pos, "g")
        return _get(data, pos, sig)
    if c == "a":
        n = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        pos += -pos % ALIGN[t[1]]
        end, out = pos + n, []
        while pos < end:
            x, pos = _get(data, pos, t[1:])
            out.append(x)
        return out, end
    if c in "({":
        out = []
        for st in _sig_items(t[1:-1]):
            x, pos = _get(data, pos, st)
            out.append(x)
        return out, pos
    raise SdbusError(f"type {t} is not read here")


class Manager:
    """One kept connection; any number of threads may wait on it at once (16 stops of a lab wait together, as 16 systemctl
    processes did): one of them reads for all, the others are woken when what they wait for has come."""

    def __init__(self, path=PRIVATE, timeout=30.0, mode="drain"):
        self.path, self.timeout, self.s, self.serial = path, timeout, None, 0
        self.cv = threading.Condition()
        self.buf, self.reading, self.broken = b"", False, None
        self.replies, self.removed = {}, {}    # serial -> (type, signature, body); job path -> result (JobRemoved)
        self.wanted = set()
        # The service manager sends every unit and job signal of the machine to every direct connection (subscribed or not:
        # an Unsubscribe changed nothing). Read by nobody while idle, they queue up: 2000 unit starts of others between two
        # of ours left 7 901 645 bytes waiting on our socket and the next two calls took 0.42 and 1.35 s (review 1 item 2,
        # work/rows2/results/idle.json, arm "kept"); in the same test at 14:12 the manager grew from 18.5 to 52.7 MB
        # (results/failed/idle-close-arm.json). So one thread reads the kept connection all the time and drops
        # what nobody waits for ("drain"). "kept" (the first patch) and "close" (a connection per call) are bench arms.
        self.mode, self.waiters, self.gen, self.subscribed = mode, 0, 0, False
        self.stopping, self.drainer, self.connect_fails = False, None, 0

    # ---- the connection (called with self.cv held)
    def _connect(self):
        try:
            self._connect_once()
            self.connect_fails = 0
        except SdbusError as err:
            self.connect_fails += 1
            if self.connect_fails >= CONNECT_FAILS_OFF:
                raise SdbusUnusable(f"{CONNECT_FAILS_OFF} connections in a row failed, the last: {err}")
            raise

    def _connect_once(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(CONNECT_S)
        try:
            s.connect(self.path)
            s.sendall(b"\0AUTH EXTERNAL " + str(os.geteuid()).encode().hex().encode() + b"\r\n")
            line = b""
            while not line.endswith(b"\r\n"):
                got = s.recv(256)
                if not got:
                    raise SdbusError("the service manager closed the connection at its greeting")
                line += got
            if not line.startswith(b"OK"):
                raise SdbusError(f"the service manager refused us: {line.strip()[:80]!r}")
            s.sendall(b"BEGIN\r\n")
        except (OSError, SdbusError) as e:
            s.close()
            raise e if isinstance(e, SdbusError) else SdbusError(f"cannot reach the service manager: {e}")
        self.s, self.buf, self.broken, self.replies, self.removed, self.wanted = s, b"", None, {}, {}, set()
        self.gen += 1                                   # every waiter of the connection before this one stops waiting on it
        self.subscribed = False
        try:
            self._greet()
        except BaseException as e:                      # a connection half made is never left as the current one
            self._drop(e if isinstance(e, SdbusError) else SdbusError(str(e)), s)
            raise e if isinstance(e, SdbusError) else SdbusError(f"the connection to the service manager failed: {e}")

    def _greet(self):
        # The service manager leaves a message that reached it in the same read as our BEGIN unread until something more
        # arrives (user manager, systemd 262: 18 of 150 fresh connections never got an answer; none when the message came
        # 5 ms later, work/rows2/bench): the first message is a Ping, sent again until it is answered.
        deadline = time.monotonic() + CONNECT_S
        serial = self._send("Ping", "", [], iface="org.freedesktop.DBus.Peer", path="/")
        while True:
            try:
                self._wait_reply(serial, min(deadline, time.monotonic() + NUDGE_S), self.gen)
                break
            except SdbusTimeout:
                if time.monotonic() >= deadline:
                    raise
                self._send("Ping", "", [], iface="org.freedesktop.DBus.Peer", path="/", reply=False)
        if self.mode in ("kept", "drain"):
            self._subscribe()

    def _drain(self):
        """Read the connection while nobody else does: what the machine's units say is read and dropped, never queued."""
        with self.cv:
            while not self.stopping:
                if self.s is None:
                    self.cv.wait(1.0)
                    continue
                gen, s = self.gen, self.s
                try:
                    self._pump(lambda: self.stopping or self.s is None, time.monotonic() + 1.0, gen)
                except SdbusError:
                    pass                                 # a timeout (nothing came) or a broken connection (the next call connects)
                except Exception as e:                   # never a dead reader on a live connection: it goes, the next call connects
                    self._drop(SdbusError(f"its reader failed: {e}"), s)
                    self.cv.wait(0.5)

    def _subscribe(self):
        self._wait_reply(self._send("Subscribe", "", []), time.monotonic() + self.timeout, self.gen)    # JobRemoved comes to us now
        self.subscribed = True

    def close(self):
        with self.cv:
            self.stopping = True
            self._drop(SdbusError("closed"))

    def _drop(self, err, s=None):
        """Close the connection `s` (default: the current one). One that is no longer current (a reader that was still on
        it when another thread had connected again) is closed alone: the new one stays."""
        s = self.s if s is None else s
        if s is not None:
            try:
                s.close()
            except OSError:
                pass
        if s is self.s:
            self.s, self.broken = None, err
        self.cv.notify_all()

    def _send(self, member, sig, args, iface=IFACE, path=PATH, reply=True):
        if self.s is None:
            raise SdbusError("no connection to the service manager")
        self.serial += 1
        if reply:
            self.wanted.add(self.serial)                 # only answers someone waits for are kept
        body = bytearray()
        for t, v in zip(_sig_items(sig), args):
            _put(body, t, v)
        fields = [(1, ("o", path)), (2, ("s", iface)), (3, ("s", member)), (6, ("s", DEST))] + ([(8, ("g", sig))] if sig else [])
        head = bytearray(b"l\x01" + (b"\x00" if reply else b"\x01") + b"\x01")       # flag 1: no reply expected
        head += struct.pack("<II", len(body), self.serial)
        _put(head, "a(yv)", fields)
        _pad(head, 8)
        s = self.s
        try:
            s.sendall(bytes(head) + bytes(body))
        except OSError as e:
            err = SdbusError(f"the connection to the service manager broke: {e}")
            self._drop(err, s)
            raise err
        return self.serial

    def _one_message(self, s, deadline):
        """Read until one whole message is in self.buf (called WITHOUT the lock, by the one reader) -> it, or raises."""
        while True:
            if len(self.buf) >= 16:
                blen, _serial, flen = struct.unpack_from("<III", self.buf, 4)
                hlen = 16 + flen + (-(16 + flen) % 8)
                if len(self.buf) >= hlen + blen:
                    msg, self.buf = self.buf[:hlen + blen], self.buf[hlen + blen:]
                    return msg, hlen
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            s.settimeout(min(left, 1.0))
            try:
                got = s.recv(65536)
            except socket.timeout:
                continue
            if not got:
                raise OSError("the service manager closed the connection")
            self.buf += got

    def _pump(self, done, deadline, gen):
        """Wait (self.cv held) until done() is true: read for everyone when nobody else does, else sleep until woken.
        `gen` = the connection the caller asked on: once it is gone (broken, or replaced by another thread's), the answer
        can never come on it, and the caller is told at once (not 30 s later)."""
        while not done():
            if self.gen != gen or self.s is None:
                raise self.broken or SdbusError("the connection to the service manager was replaced while waiting")
            if self.broken:
                raise self.broken
            if time.monotonic() >= deadline:
                raise SdbusTimeout("the service manager did not answer in time")
            if self.reading:
                self.cv.wait(min(1.0, max(0.0, deadline - time.monotonic())))
                continue
            self.reading, s = True, self.s
            self.cv.release()
            try:
                try:
                    msg, hlen = self._one_message(s, min(deadline, time.monotonic() + 1.0))
                    err = None
                except TimeoutError:
                    msg, err = None, None
                except OSError as e:
                    msg, err = None, SdbusError(f"the connection to the service manager broke: {e}")
            finally:
                self.cv.acquire()
                self.reading = False
            if err:
                self._drop(err, s)                       # the connection it read, not whatever is current now
                raise err
            if msg is not None and s is not self.s:
                continue                                 # read from a connection that has since been replaced: not ours to use
            if msg is not None and msg[0] != 0x6C:
                err = SdbusUnusable(f"the service manager writes byte order {chr(msg[0])!r}: not read here")
                self._drop(err, s)
                raise err
            if msg is not None:
                fields, _ = _get(msg, 12, "a(yv)")
                f = {k: v for k, v in fields}
                sig, body = f.get(8, ""), msg[hlen:]
                if msg[1] in (2, 3) and 5 in f:
                    if f[5] in self.wanted:
                        self.replies[f[5]] = (msg[1], f.get(4, "error"), sig, body)
                elif msg[1] == 4 and f.get(3) == "JobRemoved" and sig == "uoss":
                    pos, vals = 0, []
                    for t in "uoss":
                        v, pos = _get(body, pos, t)
                        vals.append(v)
                    self.removed[vals[1]] = vals[3]
                    if len(self.removed) > 4096:               # every job of the machine is told to a subscriber: only recent ones are kept
                        for k in list(self.removed)[:2048]:
                            del self.removed[k]
            self.cv.notify_all()

    def _wait_reply(self, serial, deadline, gen):
        self._pump(lambda: serial in self.replies, deadline, gen)
        mtype, name, sig, body = self.replies.pop(serial)
        self.wanted.discard(serial)
        if mtype == 3:
            why = _get(body, 0, "s")[0] if sig.startswith("s") else ""
            raise SdbusRefused(name, why)
        out, pos = [], 0
        for t in _sig_items(sig):
            v, pos = _get(body, pos, t)
            out.append(v)
        return out

    def _job(self, member, sig, args, wait_s):
        """Ask, then wait for the job's end (as systemd-run and systemctl do). -> its result ("done", "failed", ...)."""
        deadline = time.monotonic() + wait_s
        with self.cv:
            if self.stopping:                            # closed: a thread that waited for the lock never connects it again
                raise SdbusError("closed")               # (batch 0.7.3 review, item 5); the caller falls back to systemctl
            self.waiters += 1
            try:
                if self.s is None:
                    self._connect()
                if self.mode == "drain" and (self.drainer is None or not self.drainer.is_alive()):
                    self.drainer = threading.Thread(target=self._drain, daemon=True, name="sdbus-drain")
                    self.drainer.start()
                gen = self.gen
                if not self.subscribed:
                    self._subscribe()
                job = self._wait_reply(self._send(member, sig, args), deadline, gen)[0]
                self._pump(lambda: job in self.removed, deadline, gen)
                return self.removed.pop(job)
            finally:
                self.waiters -= 1
                if not self.waiters and self.s is not None:
                    if self.mode == "close":
                        self._drop(SdbusError("closed: nobody waits on it"))
                    pass

    def start_transient(self, unit, props, argv, wait_s=30.0):
        p = [(n, (s, v)) for n, s, v in props] + [("ExecStart", ("a(sasb)", [(argv[0], list(argv), False)]))]
        return self._job("StartTransientUnit", "ssa(sv)a(sa(sv))", [unit, "fail", p, []], wait_s)

    def stop(self, unit, wait_s=30.0):
        return self._job("StopUnit", "ss", [unit, "replace"], wait_s)


# ---- a systemd-run line as the same unit's properties (one place builds the line: launcher.unit_command)
def _usec(v):
    """systemd's time span ("10", "150ms", "5s", "2min") -> microseconds, or None."""
    import re
    m = re.fullmatch(r"(\d+)\s*(us|ms|s|min)?", v.strip())
    if not m:
        return None
    return int(m.group(1)) * {"us": 1, "ms": 1000, None: 1000000, "s": 1000000, "min": 60000000}[m.group(2)]


def _bytes(v):
    import re
    m = re.fullmatch(r"(\d+)([KMGT]?)", v.strip())
    return int(m.group(1)) << {"": 0, "K": 10, "M": 20, "G": 30, "T": 40}[m.group(2)] if m else None


def props_of(cmd):
    """(unit, [(name, signature, value)], argv) of a `systemd-run` line, or None when it says anything not mapped here
    (the line is then run as it is: nothing it asks for is ever dropped)."""
    import shlex
    if not cmd or os.path.basename(cmd[0]) != "systemd-run" or "--" not in cmd:
        return None
    opts, argv = cmd[1:cmd.index("--")], cmd[cmd.index("--") + 1:]
    unit, props, allow, i = None, [], [], 0
    while i < len(opts):
        o = opts[i]
        if o == "--unit":
            unit, i = opts[i + 1], i + 2
            continue
        if o == "--collect":
            props.append(("CollectMode", "s", "inactive-or-failed"))
        elif o == "--quiet":
            pass
        elif o.startswith("--working-directory="):
            props.append(("WorkingDirectory", "s", o.split("=", 1)[1]))
        elif o.startswith("--slice="):
            props.append(("Slice", "s", o.split("=", 1)[1]))
        elif o == "-p" and i + 1 < len(opts) and "=" in opts[i + 1]:
            k, v = opts[i + 1].split("=", 1)
            i += 1
            if k in ("MemoryMax", "MemoryHigh") and _bytes(v) is not None:
                props.append((k, "t", _bytes(v)))
            elif k == "CPUQuota" and v.endswith("%") and v[:-1].isdigit():
                props.append(("CPUQuotaPerSecUSec", "t", int(v[:-1]) * 10000))
            elif k == "CPUWeight" and v.isdigit():
                props.append((k, "t", int(v)))
            elif k == "TimeoutStopSec" and _usec(v) is not None:
                props.append(("TimeoutStopUSec", "t", _usec(v)))
            elif k in ("StandardOutput", "StandardError") and v.startswith("append:"):
                props.append((k + "FileToAppend", "s", v[len("append:"):]))
            elif k in ("KillMode", "DevicePolicy", "Type", "PIDFile"):
                props.append((k, "s", v))
            elif k == "PrivateTmp" and v in ("yes", "no"):
                props.append((k, "b", v == "yes"))
            elif k == "TemporaryFileSystem" and ":" in v:
                props.append((k, "a(ss)", [tuple(v.split(":", 1))]))
            elif k == "DeviceAllow" and len(v.split()) == 2:
                allow.append(tuple(v.split()))
            elif k == "ExecStop":
                words = shlex.split(v)
                props.append((k, "a(sasb)", [(words[0], words, False)]))
            else:
                return None
        else:
            return None
        i += 1
    if allow:
        props.append(("DeviceAllow", "a(ss)", allow))
    if not unit or not argv:
        return None
    return (unit if unit.endswith(".service") else unit + ".service"), props, argv

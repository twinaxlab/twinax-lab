"""A capture of one port of a device, on the machine that holds it (engine step 6), shared by the master and the agents.

The master captures a device it runs on its own machine; for a device on a member it asks that member's agent
(`POST /capture` on the agent's listener, master certificate only), which runs tcpdump on the port's host interface and
streams the pcap back; the master relays it into its capture file (the list, the packet viewer and the download are the
same as for its own devices), to a browser's live view (termshark through the same ticket and Origin checks as /term) or
to `/capture/live`. Limits: seconds (tcpdump under timeout), packets (tcpdump -c), a filter checked by tcpdump -d first.
Python 3.10+ stdlib only.
"""
import re, subprocess, threading

MAX_S = 3600
MAX_PACKETS = 10_000_000
FILTER_OK = re.compile(r"[A-Za-z0-9 .:/()\[\]!=<>&|\-]{0,200}")
LAB_OK = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


class Refused(ValueError):
    """A capture that cannot be made; the message is the sentence the user sees. `code` is the HTTP status."""

    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


def _n(body, key, hi, default):
    v = body.get(key)
    if v in (None, ""):
        return default
    try:
        x = int(float(v))
    except (TypeError, ValueError):
        raise Refused(f"{key} must be a number")
    if not 0 <= x <= hi:
        raise Refused(f"{key} must be between 0 and {hi}")
    return x


def request(body):
    """The agent's side of a capture request -> {lab, node, iface, seconds, packets, filter}; Refused otherwise."""
    if not isinstance(body, dict):
        raise Refused("the request is an object")
    lab = str(body.get("lab") or "")
    if not LAB_OK.fullmatch(lab):
        raise Refused("bad lab id")
    try:
        node, iface = int(body.get("node")), int(body.get("iface"))
    except (TypeError, ValueError):
        raise Refused("node and iface are numbers")
    flt = str(body.get("filter") or "").strip()
    if not filter_safe(flt):
        raise Refused("filter contains characters that are not allowed")
    return {"lab": lab, "node": node, "iface": iface, "seconds": _n(body, "seconds", MAX_S, 300) or 300,
            "packets": _n(body, "packets", MAX_PACKETS, 0), "filter": flt}


def filter_safe(flt):
    """The characters a filter may have, and no word that starts with "-": tcpdump would take it as an option (-w writes a
    file, -z runs a command), as root (review 1 of part 6, item 4). The argv also ends tcpdump's options with "--"."""
    return bool(FILTER_OK.fullmatch(flt)) and not any(t.startswith("-") for t in flt.split())


def argv(dev, seconds, packets=0, flt=""):
    """tcpdump writing pcap to its standard output, unbuffered, ended by itself at the time and/or packet limit."""
    return ["timeout", str(int(seconds)), "tcpdump", "-i", dev, "-U", "-n", *(["-c", str(int(packets))] if packets else []), "-w", "-", "--", *flt.split()]


NO_TOOL = "tcpdump is not installed on that machine: install it there, then start the capture again"


def filter_ok(flt, run=subprocess.run):
    """tcpdump compiles the filter (no interface needed): a bad one is one sentence, before anything runs."""
    if not flt:
        return True
    if not filter_safe(flt):
        return False
    try:
        return run(["tcpdump", "-d", "--", *flt.split()], capture_output=True).returncode == 0
    except OSError:
        raise Refused(NO_TOOL, 503)


def end(proc, wait_s=2.0):
    """End a capture's process: SIGTERM first, which `timeout` hands on to tcpdump (a SIGKILL of `timeout` would leave
    tcpdump running with no limit), then kill what is left; its output pipe is closed."""
    try:
        proc.terminate()
        try:
            proc.wait(wait_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(wait_s)
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        out = getattr(proc, "stdout", None)
        if out is not None:
            try:
                out.close()
            except OSError:
                pass


def gone(src, client, step=1.0):
    """Wait until `src` has bytes or the `client` socket went away -> True when it went away. A filtered capture with no
    matching frame writes nothing, so a plain read never returned and a closed stream's tcpdump ran on until its time
    limit (p6 proofs, 2026-11-29: still there 8 s after the stream closed)."""
    import select, socket
    watch = [src, client]
    while True:
        try:
            r, _, _ = select.select(watch, [], [], step)
        except (OSError, ValueError, TypeError, AttributeError) as e:   # io.UnsupportedOperation is an OSError: a stand-in
            return False                                  # with no file descriptor (a test's stream) reads as before
        if client in r:
            try:
                if not client.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT):
                    return True
                watch = [src]                             # it sent something (it never should): stop watching, never spin
            except BlockingIOError:
                pass
            except OSError:
                return True
            except ValueError:                            # an SSL socket cannot be peeked: the master sends nothing after its
                return True                               # request, so readable here is its close (close_notify or the FIN)
        if src in r:
            return False


def pump(src, write, stop=None, client=None):
    """Copy a byte stream (a readable with read1, or read) to `write` until it ends, `write` fails, `stop` is set or the
    `client` socket (given: the stream's reader) goes away. -> bytes copied."""
    n = 0
    read = getattr(src, "read1", None) or src.read
    while stop is None or not stop.is_set():
        if client is not None and gone(src, client):
            break
        try:
            chunk = read(65536)
        except (OSError, ValueError):
            break
        if not chunk:
            break
        try:
            write(chunk)
        except (OSError, ValueError):
            break
        n += len(chunk)
    return n


ROOM_EVERY = 16 << 20


class Relay:
    """A capture on another machine, relayed into a file (or a pipe) here. Looks like the tcpdump process core.captures
    holds for a local capture: poll() is None while it runs, send_signal/kill end it, wait() waits for its end. Ending it
    closes the connection, and the agent then ends its tcpdump (its write fails)."""

    def __init__(self, response, sink, close=None, room=None):
        self.room, self.checked, self.why = room, 0, ""      # room() -> why it must end now ("" = go on), asked every 16 MB
        self.resp, self.sink, self.close_conn = response, sink, close
        self.stop, self.bytes = threading.Event(), 0
        self.t = threading.Thread(target=self._run, daemon=True, name="capture-relay")
        self.t.start()

    def _run(self):
        try:
            self.bytes = pump(self.resp, self._write, self.stop)
        finally:
            for c in (getattr(self.sink, "close", None), self.close_conn):
                try:
                    if c:
                        c()
                except OSError:
                    pass

    def _write(self, chunk):
        self.checked += len(chunk)
        if self.room and self.checked >= ROOM_EVERY:
            self.checked, self.why = 0, self.room()
            if self.why:
                raise OSError(self.why)                      # pump ends, and with it the agent's tcpdump
        self.sink.write(chunk)
        flush = getattr(self.sink, "flush", None)
        if flush:
            flush()

    def poll(self):
        return None if self.t.is_alive() else 0

    def send_signal(self, sig=None):
        self.stop.set()
        if self.close_conn:
            try:
                self.close_conn()
            except OSError:
                pass

    kill = send_signal

    def wait(self, timeout=None):
        self.t.join(timeout)
        if self.t.is_alive():
            raise subprocess.TimeoutExpired("capture relay", timeout)
        return 0

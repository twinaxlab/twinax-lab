"""One connection's bytes carried to another, both ways, in one thread: the relay of a device's web page (web.py) and an
https page's live socket (webfront)."""
import contextlib, select, socket, ssl, threading, time


def pump(cl, dev, change=None, idle=None, moved=lambda: None, stall=None):
    """Both ways of one page's connection in ONE thread: an SSL socket read in one thread and written in another at
    once is not safe (12-13: a request sometimes never reached the device, under load). Non-blocking sockets and a
    wait on both; a TLS socket's already-decrypted bytes (pending()) are read before any wait. Ends when either side
    closes, once NEITHER way moved a byte for `idle` seconds (None: a quiet console stays open; a page streaming one way
    only is never cut), or once what is held for a side is not taken for `stall` seconds (None: as `idle`). `moved()` is
    called whenever bytes move."""
    other, out = {cl: dev, dev: cl}, {cl: b"", dev: b""}     # out[s]: bytes still to write to s
    by_fd, poll = {cl.fileno(): cl, dev.fileno(): dev}, select.poll()     # poll: select fails past descriptor 1024
    for s in (cl, dev):
        s.setblocking(False)
    last, ending, needs_in = time.time(), False, set()
    while True:
        # one side closed (or its read failed): nothing more is read; what is held for the other is sent, then it ends
        # (a device answering a big file with Connection: close faster than the browser reads: nothing lost)
        if ending and not any(out.values()):
            return
        room = lambda s: not ending and len(out[other[s]]) < 1 << 20     # a side whose bytes the other has not taken waits
        ready = [s for s in (cl, dev) if room(s) and getattr(s, "pending", lambda: 0)()]
        if not ready:
            for s in (cl, dev):
                # a TLS send that waits for a read (renegotiation) waits on POLLIN, never a POLLOUT that is always ready
                m = (select.POLLIN if room(s) else 0) | ((select.POLLIN if s in needs_in else select.POLLOUT) if out[s] else 0)
                if m:
                    poll.register(s, m)
                else:                                # nothing to wait for on it: its hang-up must not wake us in a loop
                    with contextlib.suppress(KeyError):      # (read once its bytes are taken: room again)
                        poll.unregister(s)
            limit = stall if stall is not None and any(out.values()) else idle
            events = poll.poll(None if limit is None else max(0.0, limit - (time.time() - last)) * 1000)
            if not events:
                if limit is not None and time.time() - last >= limit:
                    return
                continue
            ready = [by_fd[fd] for fd, ev in events if ev & ~select.POLLOUT and room(by_fd[fd])]   # data, hang-up, error
        for s in ready:
            try:
                data = s.recv(65536)
            except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError, InterruptedError):
                continue
            except OSError:
                data = b""
            if not data:
                ending = True
                break
            if s is cl and change:
                data = change(data)
            out[other[s]] += data
            last = time.time()
            moved()
        for s in (cl, dev):
            if out[s]:
                try:
                    n = s.send(out[s])
                except ssl.SSLWantReadError:
                    needs_in.add(s)
                    continue
                except (ssl.SSLWantWriteError, BlockingIOError, InterruptedError):
                    continue
                except OSError:
                    if not ending:
                        raise
                    out[s] = b""                     # the side that left takes nothing more
                    continue
                needs_in.discard(s)
                out[s] = out[s][n:]
                last = time.time()
                moved()


class BothWays:
    """A TLS connection one thread reads while another writes: every call into it is made under one lock and never waits
    there (the wait is a poll outside it). Two threads inside one TLS connection broke its record numbering now and then,
    and the screen or shell dropped (final audit, Duet B-617)."""

    def __init__(self, sock):
        self.sock, self.lock, self.wait_s = sock, threading.Lock(), sock.gettimeout()
        sock.setblocking(False)

    def settimeout(self, t):
        self.wait_s = t

    def _call(self, work, event):
        while True:
            with self.lock:
                try:
                    return work()
                except ssl.SSLWantReadError:
                    event = select.POLLIN
                except ssl.SSLWantWriteError:
                    event = select.POLLOUT
                except (BlockingIOError, InterruptedError):
                    pass
            poll = select.poll()                             # poll: select fails past descriptor 1024
            poll.register(self.sock.fileno(), event)         # (a closed one: ValueError, as its callers expect)
            if not poll.poll(None if self.wait_s is None else self.wait_s * 1000):
                raise socket.timeout("timed out")

    def recv(self, n=65536):
        return self._call(lambda: self.sock.recv(n), select.POLLIN)

    def sendall(self, data):
        view = memoryview(data)
        while view:
            view = view[self._call(lambda: self.sock.send(view), select.POLLOUT):]

"""The consoles of devices that run on members, reachable at this server (owner's "In my own terminal app": the app's
telnet:// link names this server and the device's console port). A member serves its consoles to this server only
(audit CB-12), so this server listens on each such device's console port and passes the bytes both ways to the member.
A port this server already uses (one of its own devices) is left alone. Never raises; nothing is recorded here (the
member's recorder keeps the record)."""
import logging, socket, threading

import waitfd

log = logging.getLogger("twinax.conrelay")
BUF = 1 << 16


def listen_on(bind, port):
    """The port on both address families when bound to every address: a page reached over IPv6 gives a link with an
    IPv6 address, which an IPv4-only listener refused (audit 12-08, M91). IPv4 alone where IPv6 cannot be had."""
    if bind == "0.0.0.0" and socket.has_ipv6:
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
        s.bind((bind, port))
        s.listen(16)
    except OSError:
        s.close()
        raise
    return s


def _pump(a, b):
    """Bytes both ways until either side closes."""
    socks = [a, b]
    try:
        for s in socks:
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        while True:
            r = waitfd.readable(socks, 300)
            for s in r:
                data = s.recv(BUF)
                if not data:
                    return
                (b if s is a else a).sendall(data)
    except OSError:
        return
    finally:
        for s in socks:
            try:
                s.close()
            except OSError:
                pass


class Relay:
    def __init__(self, bind="0.0.0.0", connect=socket.create_connection):
        self.bind, self.connect = bind, connect
        self.listeners = {}             # port -> (listening socket, (member host, member port))
        self.refused = set()            # ports this server could not take (its own device uses it): said once
        self.lock = threading.Lock()

    def sync(self, want):
        """`want` = {port here: (member host, member port)}: listen on each, stop the ones no longer wanted."""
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
                    s = listen_on(self.bind, port)
                except OSError as e:                      # listen_on closed its socket
                    if port not in self.refused:
                        self.refused.add(port)
                        log.info("console relay: port %s is in use here (%s): the device's own terminal link reaches it there", port, e)
                    continue
                self.refused.discard(port)
                self.listeners[port] = (s, target)
                threading.Thread(target=self._accept, args=(s, target), daemon=True, name=f"conrelay-{port}").start()

    def _accept(self, s, target):
        while True:
            try:
                c, _ = s.accept()
            except OSError:
                return                                    # closed by sync(): no longer wanted
            threading.Thread(target=self._one, args=(c, target), daemon=True, name="conrelay-pipe").start()

    def _one(self, c, target):
        try:
            u = self.connect(target, timeout=5)
        except OSError as e:
            log.info("console relay: %s:%s did not answer: %s", target[0], target[1], e)
            c.close()
            return
        _pump(c, u)

    def ports(self):
        with self.lock:
            return dict((p, t) for p, (_, t) in self.listeners.items())

    def stop(self):
        self.sync({})


def wanted(ctl):
    """{console port: (member address, console port)} for every device a usable member runs now."""
    out, here = {}, set()
    try:
        members = list(ctl.store.all())
        # this server's own agent: its devices hold their ports themselves (dialled, the relay reached itself). One wanted there
        # now (a move back to this server) is let go at once: its start waits 5 s for the port (review 7)
        mine = {m.id for m in members if (m.caps or {}).get("agent_port")}
        for mid in mine:
            here |= {int(e.get("console_port") or 0) for e in ctl.desired.get(mid)["devices"]}
        running = {(e["lab"], int(e["node"])) for e in ctl.running_entries()}
        for m in members:
            if m.id in mine or ctl._unusable(m, False):
                continue
            host = (m.dial or m.addr or "").strip()
            if not host:
                continue
            for e in ctl.desired.get(m.id)["devices"]:
                port = e.get("console_port")
                if str(e.get("console") or "telnet") != "telnet":
                    continue                              # a screen: its port is served by gconsole.NativeRelay, never dialled as text
                if port and int(port) not in here and (e["lab"], int(e["node"])) in running:
                    out[int(port)] = (host, int(port))
    except Exception:
        log.exception("console relay: the devices on members could not be read")
    return out

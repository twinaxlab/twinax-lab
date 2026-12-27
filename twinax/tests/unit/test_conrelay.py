"""The consoles of member devices at this server's address (conrelay.py): the own-terminal-app link names this server, and a
member answers this server only (audit CB-12)."""
import os, socket, sys, threading, time, types, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import conrelay


_HELD = []


def free_port():
    """Held for the rest of the run (bound, never listening, SO_REUSEADDR): the relay binds it beside the hold, and no other
    suite or outgoing connection takes it in between, as it could a port found free and let go (two runs at once, 12-05)."""
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", 0))
    _HELD.append(s)
    return s.getsockname()[1]


class Device:
    """A member's console: echoes what it gets, prefixed."""
    def __init__(self):
        self.srv = socket.socket(); self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0)); self.srv.listen(4); self.port = self.srv.getsockname()[1]
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            c.sendall(b"Router>")
            threading.Thread(target=lambda c=c: [c.sendall(b"echo:" + d) for d in iter(lambda: c.recv(100), b"")], daemon=True).start()


class Relay(unittest.TestCase):
    def test_bytes_pass_both_ways_and_a_device_gone_frees_its_port(self):
        dev, here = Device(), free_port()
        r = conrelay.Relay(bind="127.0.0.1")
        r.sync({here: ("127.0.0.1", dev.port)})
        c = socket.create_connection(("127.0.0.1", here), timeout=3)
        self.assertEqual(c.recv(100), b"Router>")
        c.sendall(b"show clock\r")
        self.assertEqual(c.recv(100), b"echo:show clock\r")
        c.close()
        r.sync({})                                                     # the device stopped or moved
        time.sleep(0.1)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", here), timeout=1)
        dev.srv.close()

    def test_a_port_this_server_already_uses_is_left_alone(self):
        busy = socket.socket(); busy.bind(("127.0.0.1", 0)); busy.listen(1)
        r = conrelay.Relay(bind="127.0.0.1")
        with self.assertLogs("twinax.conrelay", level="INFO"):
            r.sync({busy.getsockname()[1]: ("127.0.0.1", 1)})
        self.assertEqual(r.ports(), {})
        busy.close()

    def test_wanted_lists_running_devices_of_usable_members_only(self):
        m1 = types.SimpleNamespace(id="m1", dial="", addr="10.0.0.5", caps={})
        m2 = types.SimpleNamespace(id="m2", dial="", addr="10.0.0.6", caps={})
        me = types.SimpleNamespace(id="me", dial="", addr="10.0.0.1", caps={"agent_port": 8492})
        dev = lambda node, port, **k: {"lab": "L", "node": node, "console_port": port, **k}
        want = {"m1": [dev(1, 32897), dev(2, 32898), dev(4, 32900, console="vnc"), dev(5, 32901)], "m2": [dev(6, 32902)], "me": [dev(3, 32899)]}
        ctl = types.SimpleNamespace(store=types.SimpleNamespace(all=lambda: [m1, m2, me]),
                                    _unusable=lambda m, start: "offline" if m.id == "m2" else "",
                                    desired=types.SimpleNamespace(get=lambda mid: {"devices": want[mid]}),
                                    running_entries=lambda: [{"lab": "L", "node": n} for n in (1, 3, 4, 5, 6)])
        self.assertEqual(conrelay.wanted(ctl), {32897: ("10.0.0.5", 32897), 32901: ("10.0.0.5", 32901)})    # never this server's own device 3
        want["me"].append(dev(5, 32901))                               # device 5 is moving back here: its port is let go while m1 still runs it
        self.assertEqual(conrelay.wanted(ctl), {32897: ("10.0.0.5", 32897)})

    def test_the_service_starts_it(self):
        """Final audit, agy F-13: written, and never started: "In my own terminal app" was refused for a device on another machine."""
        with open(os.path.join(os.path.dirname(__file__), "..", "..", "cluster.py")) as f:
            self.assertIn("threading.Thread(target=_relay_consoles", f.read())


class ManyConsoles(unittest.TestCase):
    def test_a_descriptor_past_1024_is_waited_on(self):
        """Final audit B-12: select.select refuses it, and every further console closed as it opened."""
        import fcntl, resource, waitfd
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if hard < 1200:
            self.skipTest("this machine allows too few descriptors")
        resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, 1200), hard))
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))
        a, b = socket.socketpair()
        high = socket.socket(fileno=fcntl.fcntl(a.fileno(), fcntl.F_DUPFD, 1100))
        for s in (a, b, high):
            self.addCleanup(s.close)
        self.assertEqual(waitfd.readable([high], 0.01), [])
        b.send(b"x")
        self.assertEqual(waitfd.readable([high], 1), [high])
        here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.assertEqual([f for f in os.listdir(here) if f.endswith(".py") and "select.select(" in open(os.path.join(here, f)).read().replace("never select.select:", "")], [])


if __name__ == "__main__":
    unittest.main()

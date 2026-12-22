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
        m1 = types.SimpleNamespace(id="m1", dial="", addr="10.0.0.5")
        m2 = types.SimpleNamespace(id="m2", dial="", addr="10.0.0.6")
        ctl = types.SimpleNamespace(store=types.SimpleNamespace(all=lambda: [m1, m2]),
                                    _unusable=lambda m, start: "offline" if m.id == "m2" else "",
                                    desired=types.SimpleNamespace(get=lambda mid: {"devices": [
                                        {"lab": "L", "node": 1, "console_port": 32897}, {"lab": "L", "node": 2, "console_port": 32898}]}),
                                    is_running_remote=lambda lab, node: node == 1)
        self.assertEqual(conrelay.wanted(ctl), {32897: ("10.0.0.5", 32897)})


if __name__ == "__main__":
    unittest.main()

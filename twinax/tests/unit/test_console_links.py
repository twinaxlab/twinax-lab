import os, socket, struct, sys, threading, time, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
fake_core = types.ModuleType("core")
fake_core.EXTRA_ROUTES = {}
fake_core.SENT = object()
fake_core.LABS = "/unused"


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


fake_core.Fail = Fail
for name in ("need_lab", "lab_uuid", "lab_nodes", "console_port", "console_port_of", "console_dial", "exists"):
    setattr(fake_core, name, lambda *a, **k: None)
with patch.dict(sys.modules, {"core": fake_core}):
    import term, tickets
from tickets import Hub, TicketError

USERS = {"alice", "bob", "carol"}


def masked(payload, opcode=2):
    key = b"\x01\x02\x03\x04"
    return bytes([0x80 | opcode, 0x80 | len(payload)]) + key + bytes(b ^ key[i % 4] for i, b in enumerate(payload))


class Record(unittest.TestCase):
    def test_a_record_is_not_deleted_under_a_question_that_waits(self):
        """V9: once its record was gone, nothing knew of the question any more, and the next Enter answered it."""
        cleared, live = [], types.SimpleNamespace(can_edit=lambda u: None)
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(placement=types.SimpleNamespace(member_of=lambda lab, n: "sat1"),
                                                             console_op=lambda *a, **k: cleared.append(a) or True))
        c = types.SimpleNamespace(user={"username": "admin", "tenant": 0}, body={"node": 1}, cookie="")
        said = [""]

        def asked(tenant, node, target, lab_id=None):
            self.assertEqual((tenant, node, target, lab_id), (3, 1, ("192.0.2.1", 5), "lab"))   # the pod it runs in, not the asker's; its lab (A2)
            if said[0] is None:
                raise Fail(409, "console not reachable")
            return said[0]
        with patch.dict(sys.modules, {"live": live}), patch.object(term, "_rec_ctx", lambda c: (None, "lab", cl)), \
                patch.object(term.core, "tenant_of", lambda lab, n: 3, create=True), patch.object(term.core, "console_target_of", lambda t, n, lab=None: ("192.0.2.1", 5), create=True), \
                patch.object(term.core, "_asked", asked, create=True):
            for said[0], gone in (("Proceed with reload? [confirm]", False), ("", True), (None, True)):
                del cleared[:]
                if gone:
                    self.assertEqual(term.record_delete(c), {"deleted": 1})
                else:
                    with self.assertRaisesRegex(Fail, "finish that on its console first"):
                        term.record_delete(c)
                self.assertEqual(len(cleared), int(gone), said[0])


class Tickets(unittest.TestCase):
    def setUp(self):
        self.hub = Hub(record=lambda *a: self.events.append(a))
        self.events = []

    def test_single_use_and_expiry(self):
        t = self.hub.issue("alice", "/a.yaml", 1)
        self.hub.redeem(t, "alice", "/a.yaml", "1")
        with self.assertRaises(TicketError):
            self.hub.redeem(t, "alice", "/a.yaml", "1")
        t = self.hub.issue("alice", "/a.yaml", 1)
        with patch("time.time", return_value=time.time() + 31):
            with self.assertRaises(TicketError):
                self.hub.redeem(t, "alice", "/a.yaml", "1")

    def test_binding(self):
        t = self.hub.issue("alice", "/a.yaml", 1)
        for who in (("bob", "/a.yaml", 1), ("alice", "/b.yaml", 1), ("alice", "/a.yaml", 2)):
            with self.assertRaises(TicketError):
                self.hub.redeem(t, *who)
        self.hub.redeem(t, "alice", "/a.yaml", 1)      # wrong attempts did not burn it

    def share(self, to="bob", minutes=5, write=False):
        return self.hub.share("alice", "/a.yaml", 1, "console", "PC1", to, minutes, write, USERS)

    def test_share_only_to_existing_other_users_and_fixed_durations(self):
        for to, minutes in (("ghost", 5), ("alice", 5), ("bob", 7)):
            with self.assertRaises(TicketError):
                self.share(to, minutes)
        self.assertEqual(self.share()["to"], "bob")

    def test_share_ticket_is_for_one_user_and_single_use(self):
        s = self.share()
        with self.assertRaises(TicketError):
            self.hub.join(s["ticket"], "carol")
        self.hub.join(s["ticket"], "bob")
        with self.assertRaises(TicketError):
            self.hub.join(s["ticket"], "bob")
        self.assertEqual([e[2] for e in self.events], ["console.share", "console.join"])

    def test_share_expires(self):
        s = self.share(minutes=5)
        with patch("time.time", return_value=time.time() + 301):
            with self.assertRaises(TicketError):
                self.hub.join(s["ticket"], "bob")
            self.assertEqual(self.hub.mine("alice"), [])

    def test_revoke(self):
        s = self.share()
        self.hub.join(s["ticket"], "bob")
        kicked = []
        s["kick"] = lambda: kicked.append(1)
        with self.assertRaises(TicketError):
            self.hub.revoke("bob", s["id"])           # only the owner
        self.hub.revoke("alice", s["id"])
        self.assertEqual(kicked, [1])
        self.assertEqual(self.hub.mine("alice"), [])
        self.assertEqual(self.events[-1][2], "console.revoke")
        with self.assertRaises(TicketError):
            self.hub.join(s["ticket"], "bob")

    def test_incoming_shows_ticket_only_to_target(self):
        self.share()
        self.assertEqual(len(self.hub.incoming("bob")), 1)
        self.assertIn("ticket", self.hub.incoming("bob")[0])
        self.assertEqual(self.hub.incoming("carol"), [])
        self.assertNotIn("ticket", self.hub.mine("alice")[0])


class Viewing(unittest.TestCase):
    """A viewer joins through term.watch: read-only input never reaches the device, read-write input does."""
    def run_viewer(self, write, frames):
        hub = Hub()
        got = []
        sess = term.Session(got.append)
        s = hub.share("alice", "/a.yaml", 1, "console", "PC1", "bob", 5, write, USERS, "uuid-1")
        server, client = socket.socketpair()
        handler = types.SimpleNamespace(connection=server, headers={"Sec-WebSocket-Key": "x", "Upgrade": "websocket"},
                                        wfile=server.makefile("wb"))
        with patch.object(term, "hub", hub), patch.dict(term.SESSIONS, {("alice", "uuid-1", 1, "console"): [sess]}):
            t = threading.Thread(target=term.watch, args=(handler, {"username": "bob"}, s["ticket"]))
            t.start()
            for f in frames:
                client.sendall(masked(f))
            time.sleep(0.3)
            client.sendall(masked(b"", 8))
            t.join(5)
        client.close()
        server.close()
        return got

    def test_read_only_input_dropped(self):
        self.assertEqual(self.run_viewer(False, [b"reboot\r"]), [])

    def test_read_write_input_reaches_device(self):
        self.assertEqual(self.run_viewer(True, [b"ls\r"]), [b"ls\r"])


if __name__ == "__main__":
    unittest.main()

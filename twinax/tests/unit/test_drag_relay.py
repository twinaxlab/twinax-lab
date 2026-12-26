"""Live drag positions are relayed to the other viewers of a lab, checked and never applied (2026-11-30: applying each
step reloaded the lab for everyone and wrote the lab file 10 times a second)."""
import os, sys, types, unittest
from unittest.mock import patch
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
fake_core = types.ModuleType("core")                 # as test_add_node.py: live without a server's data folder
fake_core.DATA = "/unused"
fake_core.EXTRA_ROUTES = {}
fake_core.Fail = type("Fail", (Exception,), {})
fake_core.need_lab = lambda user: "/x.yaml"
fake_term = types.ModuleType("term")
fake_term.ws_handshake = fake_term.ws_send = fake_term.ws_recv = lambda *args: None
with patch.dict(sys.modules, {"core": fake_core, "term": fake_term}):
    import live


class Fake:
    def __init__(self):
        self.alive, self.got, self.user = True, [], {"username": "u"}

    def send(self, m):
        self.got.append(m)


class DragRelay(unittest.TestCase):
    def test_items_are_checked(self):
        items = [{"kind": "node", "id": "3", "left": 10.6, "top": "4"}, {"kind": "text", "id": 1, "left": 0, "top": 0},
                 {"kind": "node", "id": "x", "left": 0, "top": 0}, "junk", {"kind": "network", "id": 2, "left": 1}]
        self.assertEqual(live.drag_items(items), [{"kind": "node", "id": 3, "left": 11, "top": 4}])
        self.assertEqual(live.drag_items("nope"), [])
        self.assertEqual(len(live.drag_items([{"kind": "node", "id": i, "left": 0, "top": 0} for i in range(900)])), 500)

    def test_relayed_to_the_others_only(self):
        a, b, gone = Fake(), Fake(), Fake()
        gone.alive, a.user = False, {"username": "moh"}
        with live.clients_lock:
            live.clients["/t.yaml"] = {a, b, gone}
        try:
            live.relay_drag("/t.yaml", a, [{"kind": "node", "id": 1, "left": 2, "top": 3}])
        finally:
            with live.clients_lock:
                live.clients.pop("/t.yaml", None)
        self.assertEqual(a.got, [])
        self.assertEqual(gone.got, [])
        self.assertEqual(b.got, [{"type": "drag", "client": id(a), "user": "moh", "items": [{"kind": "node", "id": 1, "left": 2, "top": 3}]}])


if __name__ == "__main__":
    unittest.main()

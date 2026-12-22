"""Audit M-39, M-54, M-32 (12-04): bounds the master did not have."""
import json, os, socket, struct, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import clusterstate  # noqa: E402


class WsFrame(unittest.TestCase):
    def term(self):
        import importlib.util
        fake = types.ModuleType("core")
        fake.EXTRA_ROUTES, fake.Fail = {}, type("Fail", (Exception,), {})
        fake.__getattr__ = lambda name: (lambda *a, **k: None)                  # term.py's other names from core: unused here
        with patch.dict(sys.modules, {"core": fake}):
            spec = importlib.util.spec_from_file_location("term_limits_test", os.path.join(HERE, "..", "..", "term.py"))
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
        return m

    def test_a_huge_frame_is_refused_before_its_payload_is_read(self):
        term = self.term()
        a, b = socket.socketpair()
        a.sendall(bytes([0x82, 0x80 | 127]) + struct.pack("!Q", 1 << 40))       # announces 1 TiB, sends nothing more
        with self.assertRaises(ConnectionError):
            term.ws_recv(b)

    def test_a_64k_frame_still_passes(self):
        term = self.term()
        a, b = socket.socketpair()
        payload = b"x" * 65536
        a.sendall(bytes([0x82, 127]) + struct.pack("!Q", len(payload)) + payload)
        self.assertEqual(term.ws_recv(b), (2, payload))


class MemberRow(unittest.TestCase):
    def test_a_row_with_a_field_this_version_does_not_know_still_loads(self):
        d = tempfile.mkdtemp()
        st = clusterstate.Store(os.path.join(d, "m.db")) if hasattr(clusterstate, "Store") else None
        if st is None:
            self.skipTest("no Store")
        st.upsert(clusterstate.Member(id="sat1", name="sat1", addr="10.0.0.2"))
        with st._db() as db:
            row = json.loads(db.execute("SELECT data FROM members").fetchone()[0])
            row["added_by_a_newer_version"] = 1
            db.execute("UPDATE members SET data = ?", (json.dumps(row),))
        self.assertEqual(st.get("sat1").id, "sat1")
        self.assertEqual([m.id for m in st.all()], ["sat1"])


class ServiceFile(unittest.TestCase):
    def test_the_master_service_has_room_for_many_consoles(self):
        self.assertIn("LimitNOFILE=65536", open(os.path.join(HERE, "..", "..", "twinax.service")).read())


if __name__ == "__main__":
    unittest.main()

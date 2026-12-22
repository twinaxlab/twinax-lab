"""/capture/live ends when its viewer goes away even while the agent's tcpdump writes nothing. Before (p6 proofs,
2026-11-29): a filtered capture with no matching frame never wrote, the stream's read never returned, and the tcpdump of
a closed stream ran on for up to MAX_CAPTURE_S."""
import importlib.util, os, socket, sys, threading, time, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
spec = importlib.util.spec_from_file_location("capture_live_core", os.path.join(HERE, "..", "..", "core.py"))
core = importlib.util.module_from_spec(spec)
with patch("os.makedirs"):                                # its data folders are the server's
    spec.loader.exec_module(core)


class MemberStreamEndsWithItsViewer(unittest.TestCase):
    """core._end_when_gone: a member's stream (the master blocked reading the agent's answer) is ended once the viewer
    goes away (p6 proofs, 2026-11-29 19:12: the member's tcpdump ran on after the viewer closed)."""
    def test_the_agent_connection_is_closed_when_the_viewer_leaves(self):
        server, viewer = socket.socketpair()
        ended, done = threading.Event(), threading.Event()
        t = threading.Thread(target=core._end_when_gone, args=(server, ended.set, done, 0.1), daemon=True)
        t.start()
        viewer.close()
        self.assertTrue(ended.wait(1.5))
        server.close()

    def test_a_stream_that_ended_by_itself_closes_nothing(self):
        server, viewer = socket.socketpair()
        ended, done = threading.Event(), threading.Event()
        t = threading.Thread(target=core._end_when_gone, args=(server, ended.set, done, 0.1), daemon=True)
        t.start()
        done.set()
        t.join(1.0)
        viewer.close()
        self.assertFalse(ended.is_set())
        server.close()


class NamedLiveStreams(unittest.TestCase):
    """DELETE /capture/live?stream=<id> (core.capture_live_end) ends a named stream; an unknown name is a 404."""
    def test_a_named_stream_is_ended_and_forgotten(self):
        ended = []
        core.LIVE["s1"] = lambda: ended.append(1)
        self.assertEqual(core.capture_live_end({"stream": "s1"}), {"ended": True})
        self.assertEqual((ended, "s1" in core.LIVE), ([1], False))

    def test_an_unknown_stream_is_a_404(self):
        with self.assertRaises(core.Fail) as e:
            core.capture_live_end({"stream": "nope"})
        self.assertEqual(e.exception.code, 404)

    def test_a_forgotten_stream_has_its_own_limit(self):
        self.assertEqual((core.LIVE_DEFAULT_S, core.MAX_CAPTURE_S), (300, 3600))


if __name__ == "__main__":
    unittest.main()

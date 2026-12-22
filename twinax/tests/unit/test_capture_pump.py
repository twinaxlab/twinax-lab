"""agent/capture.pump with its reader's socket: the agent's /capture stream ends when the reader goes away even while
tcpdump writes nothing. Before (p6 proofs, 2026-11-29): a filtered capture with no matching frame never wrote, pump's
read never returned, and the agent's tcpdump of a closed stream ran on until its time limit."""
import os, socket, sys, threading, time, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
import capture


class PumpEndsWithItsReader(unittest.TestCase):
    def setUp(self):
        self.r, self.w = os.pipe()
        self.src = os.fdopen(self.r, "rb", buffering=0)
        self.server, self.reader = socket.socketpair()

    def tearDown(self):
        self.src.close()
        self.server.close()
        for x in (lambda: os.close(self.w), self.reader.close):
            try:
                x()
            except OSError:
                pass

    def test_a_reader_that_closes_ends_the_pump_with_no_frame_written(self):
        got = []
        threading.Timer(0.2, self.reader.close).start()
        t0 = time.monotonic()
        n = capture.pump(self.src, got.append, client=self.server)
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertEqual((n, got), (0, []))

    def test_frames_still_go_through_while_the_reader_is_there(self):
        got = []
        os.write(self.w, b"frame")
        threading.Timer(0.3, self.reader.close).start()
        capture.pump(self.src, got.append, client=self.server)
        self.assertEqual(got, [b"frame"])

    def test_without_a_reader_socket_it_copies_to_the_end_as_before(self):
        got = []
        os.write(self.w, b"abc")
        os.close(self.w)
        self.assertEqual(capture.pump(self.src, got.append), 3)


class TlsReader:
    """An SSL socket as select sees it (its fd) and as recv(flags) answers on it: ValueError."""
    def __init__(self, sock):
        self.s = sock

    def fileno(self):
        return self.s.fileno()

    def recv(self, n, flags=0):
        if flags:
            raise ValueError("non-zero flags not allowed in calls to recv() on <class 'ssl.SSLSocket'>")
        return self.s.recv(n)


class TlsReaderGoes(unittest.TestCase):
    def test_a_tls_reader_that_becomes_readable_is_taken_as_gone(self):
        """The agent's listener is TLS: a peek raises ValueError, and the master sends nothing after its request, so the
        socket turning readable (close_notify or the FIN) is its close (2026-11-29)."""
        r, w = os.pipe()
        src = os.fdopen(r, "rb", buffering=0)
        server, master = socket.socketpair()
        try:
            master.close()
            self.assertTrue(capture.gone(src, TlsReader(server), step=0.1))
        finally:
            src.close(); os.close(w); server.close()


if __name__ == "__main__":
    unittest.main()

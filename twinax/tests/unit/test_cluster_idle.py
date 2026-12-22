"""The master's member listener never waits on a socket forever (live 2026-11-25: a member's MPTCP connection died
mid-POST, every read returned ENOTCONN, OpenSSL retried it inside one read call and a core ran at 100 % for hours)."""
import os, socket, ssl, sys, tempfile, threading, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import cluster


class IdleMember(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ctl = cluster.Controller(os.path.join(self.tmp.name, "cluster"))
        self.old = cluster._Handler.timeout

    def tearDown(self):
        cluster._Handler.timeout = self.old
        self.tmp.cleanup()

    def test_handler_has_a_finite_timeout(self):
        self.assertTrue(cluster.REQ_IDLE_S and cluster.REQ_IDLE_S > cluster.WAIT_HOLD_S)
        self.assertEqual(cluster._Handler.timeout, cluster.REQ_IDLE_S)

    def test_a_silent_client_never_blocks_the_next_one(self):
        """A member that connects and never sends its ClientHello (a laptop asleep mid-connect) must not stop another
        member from being answered: the handshake runs in the connection's own thread (review 2026-12-02, R1)."""
        srv = cluster.make_server(self.ctl, "127.0.0.1", 0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        silent = socket.create_connection(srv.server_address, timeout=5)      # TCP only, then nothing
        try:
            import http.client
            ctx = ssl.create_default_context()
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            time.sleep(0.3)
            c = http.client.HTTPSConnection(*srv.server_address, context=ctx, timeout=5)
            t0 = time.monotonic()
            c.request("GET", "/nothing-here")
            r = c.getresponse(); r.read(); c.close()
            self.assertEqual(r.status, 404)
            self.assertLess(time.monotonic() - t0, 2.0)
        finally:
            silent.close(); srv.shutdown(); srv.server_close()

    def test_replies_are_not_held_by_nagle(self):
        """Every reply of the member listener arrives without the 40 ms Nagle + delayed-ACK stall (TLS 1.3 session tickets
        and the headers are small writes; 2026-12-01 every IOL start's licence fetch paid it). Fresh connections, as a
        member's image fetch makes them."""
        srv = cluster.make_server(self.ctl, "127.0.0.1", 0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            import http.client
            ctx = ssl.create_default_context()
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            t = []
            for _ in range(9):
                c = http.client.HTTPSConnection(*srv.server_address, context=ctx, timeout=5)
                c.connect()
                t0 = time.perf_counter()
                c.request("GET", "/nothing-here")
                r = c.getresponse(); r.read()
                t.append(time.perf_counter() - t0)
                c.close()
            self.assertEqual(r.status, 404)
            self.assertLess(sorted(t)[4], 0.02, [round(x * 1000, 1) for x in t])
        finally:
            srv.shutdown(); srv.server_close()

    def test_stalled_body_is_dropped_and_frees_the_thread(self):
        """A member that sends half a POST and goes silent is cut off; the request thread ends."""
        cluster._Handler.timeout = 0.5
        srv = cluster.make_server(self.ctl, "127.0.0.1", 0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            ctx = ssl.create_default_context()
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            raw = socket.create_connection(srv.server_address, timeout=5)
            s = ctx.wrap_socket(raw)
            s.sendall(b"POST /hb HTTP/1.1\r\nHost: x\r\nContent-Length: 100\r\n\r\n{\"a\":")
            t0 = time.monotonic()
            s.settimeout(5)
            closed = False
            while not closed:                                      # it may answer the cut request first; then it closes
                try:
                    closed = s.recv(4096) == b""
                except (ConnectionError, ssl.SSLError):
                    closed = True
            self.assertTrue(closed)
            self.assertLess(time.monotonic() - t0, 3)
            busy = lambda: [t for t in threading.enumerate() if "process_request" in t.name]
            deadline = time.monotonic() + 2
            while busy() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(busy(), [])
            s.close()
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()

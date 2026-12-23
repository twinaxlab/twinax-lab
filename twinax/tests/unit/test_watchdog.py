import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import watchdog  # noqa: E402


class _StatusHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, format, *args):
        pass


class _FakeNotifySocket:
    def __init__(self, *args):
        self.messages = []

    def sendto(self, message, address):
        self.messages.append((message, address))

    def close(self):
        pass


class Watchdog(unittest.TestCase):
    def test_without_notify_socket_it_is_a_no_op(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(watchdog.start())

    def test_sends_ready_and_watchdog_for_a_live_http_server(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _StatusHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        fake_socket = _FakeNotifySocket()
        try:
            with mock.patch.dict(
                os.environ,
                {
                    "NOTIFY_SOCKET": "@test-notify",
                    "WATCHDOG_USEC": "30000",
                },
                clear=True,
            ), mock.patch.object(watchdog, "PORT", server.server_address[1]), mock.patch.object(
                watchdog,
                "STATUS_URL",
                "http://127.0.0.1:%d/api/twinax/status" % server.server_address[1],
            ), mock.patch.object(
                watchdog, "_make_notify_socket", return_value=fake_socket
            ):
                watchdog.start()
                self.assertTrue(
                    self._wait_for_message(fake_socket, b"READY=1")
                )
                self.assertTrue(
                    self._wait_for_message(fake_socket, b"WATCHDOG=1")
                )
        finally:
            server.shutdown()
            server.server_close()

    def test_does_not_send_watchdog_when_http_server_does_not_answer(self):
        fake_socket = _FakeNotifySocket()
        with mock.patch.dict(
            os.environ,
            {
                "NOTIFY_SOCKET": "@test-notify",
                "WATCHDOG_USEC": "30000",
            },
            clear=True,
        ), mock.patch.object(watchdog, "PORT", 1), mock.patch.object(
            watchdog, "_make_notify_socket", return_value=fake_socket
        ):
            watchdog.start()
            time.sleep(0.15)
        self.assertNotIn(b"WATCHDOG=1", [message for message, _ in fake_socket.messages])

    def test_children_never_inherit_the_notify_socket(self):
        """A31 (12-21): on Ubuntu 24.04 and Debian 12 the journal said "Got notification message from PID ..., but reception
        only permitted for main PID": a child of the service had NOTIFY_SOCKET."""
        import subprocess
        fake_socket = _FakeNotifySocket()
        for env in ({"NOTIFY_SOCKET": "@test-notify", "WATCHDOG_USEC": "30000000", "WATCHDOG_PID": "1"}, {"NOTIFY_SOCKET": "@test-notify"}):
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(watchdog, "PORT", 1), \
                    mock.patch.object(watchdog, "_make_notify_socket", return_value=fake_socket):
                watchdog.start()
                child = subprocess.run([sys.executable, "-c", "import os; print(sorted(k for k in os.environ if 'NOTIFY' in k or 'WATCHDOG' in k))"],
                                       capture_output=True, text=True).stdout.strip()
                self.assertEqual(child, "[]", env)

    @staticmethod
    def _wait_for_message(fake_socket, expected):
        for _ in range(50):
            if expected in [message for message, _ in fake_socket.messages]:
                return True
            time.sleep(0.01)
        return False


if __name__ == "__main__":
    unittest.main()

"""Systemd watchdog integration for the twinax HTTP service."""
import os
import socket
import threading
import time
import urllib.error
import urllib.request


HOST = "127.0.0.1"
PORT = 8490
STATUS_URL = "http://127.0.0.1:8490/api/twinax/status"


def _make_notify_socket():
    return socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)


def _notify(notify_socket, address, message):
    try:
        notify_socket.sendto(message, address)
    except OSError:
        pass


def _notify_address(value):
    return "\0" + value[1:] if value.startswith("@") else value


def _port_is_open():
    try:
        connection = socket.create_connection((HOST, PORT), timeout=1)
    except OSError:
        return False
    connection.close()
    return True


DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _status_is_alive():
    try:
        with DIRECT.open(STATUS_URL, timeout=5):            # its own page: never through a proxy (second pass P-30)
            return True
    except urllib.error.HTTPError:
        return True
    except (OSError, urllib.error.URLError):
        return False


def _run(notify_socket, address, interval):
    while not _port_is_open():
        time.sleep(0.1)

    _notify(notify_socket, address, b"READY=1")
    while True:
        time.sleep(interval)
        if _status_is_alive():
            _notify(notify_socket, address, b"WATCHDOG=1")


def start():
    # taken out of the environment: a child that inherits them writes to systemd, which refuses it in the journal (A31)
    notify_path = os.environ.pop("NOTIFY_SOCKET", None)
    watchdog_usec = os.environ.pop("WATCHDOG_USEC", None)
    os.environ.pop("WATCHDOG_PID", None)
    if not notify_path or not watchdog_usec:
        return None

    try:
        interval = int(watchdog_usec) / 3_000_000
    except ValueError:
        return None
    if interval <= 0:
        return None

    notify_socket = _make_notify_socket()
    thread = threading.Thread(
        target=_run,
        args=(notify_socket, _notify_address(notify_path), interval),
        daemon=True,
    )
    thread.start()
    return thread

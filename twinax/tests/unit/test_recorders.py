"""One suite, two recorders: the Python one (agent/conrecd.py) and the native one (native/console, Rust). Each runs as its own
process, as in production, and is driven only through its control socket and real sockets, so the two must behave alike.
The last class is what only the native one does: nothing is lost when the recorder itself is killed."""
import contextlib, select, threading, base64, json, os, re, shutil, signal, socket, struct, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = os.path.join(HERE, "..", "..", "agent")
CRATE = os.path.join(HERE, "..", "..", "native", "console")
NATIVE = os.path.join(CRATE, "target", "x86_64-unknown-linux-musl", "release", "twinax-console")
LAB = "9858adcd-0000-4000-8000-000000000001"
REPLAY = bytes([255, 250, 82, 255, 240])


def build_native():
    cargo = shutil.which("cargo") or os.path.expanduser("~/.cargo/bin/cargo")
    if os.path.exists(cargo):
        subprocess.run([cargo, "build", "--release", "--quiet", "--target", "x86_64-unknown-linux-musl"], cwd=CRATE, capture_output=True, timeout=600)
    return os.path.exists(NATIVE)


HAVE_NATIVE = build_native()


_HELD = []


def free_port():
    """A port free on every address (as the recorders bind it, 12-03), held for the rest of the run: bound, never listening,
    SO_REUSEADDR. The recorders (asyncio's reuse_address, Rust's std) and the tests' own devices bind it beside the hold;
    no other suite and no outgoing connection's own port can take it in between, as it could a port found free and let go
    (two full runs at once, 12-05: "Address already in use" on a dialled device's port)."""
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("0.0.0.0", 0))
    _HELD.append(s)
    return s.getsockname()[1]


def clean(data):
    """Console text without the telnet option bytes a recorder sends on accept."""
    out, i = bytearray(), 0
    while i < len(data):
        if data[i] == 255 and i + 2 < len(data) and 251 <= data[i + 1] <= 254:
            i += 3
        else:
            out.append(data[i]); i += 1
    return bytes(out)


NOP = b"\xff\xf1"          # telnet IAC NOP: what both recorders send first on each dialled link (wakes a VPCS)


class Recorder:
    def __init__(self, kind, env=None):
        self.kind, self.tmp = kind, tempfile.mkdtemp()
        self.root, self.ctl = os.path.join(self.tmp, "rec"), os.path.join(self.tmp, "ctl.sock")
        self.env = {**os.environ, "TWINAX_CONSOLE_ROOT": self.root, "TWINAX_CONSOLE_CTL": self.ctl, **(env or {})}
        self.env.pop("NOTIFY_SOCKET", None)
        self.p = None
        self.start()

    def argv(self):
        return [NATIVE] if self.kind == "native" else [sys.executable, os.path.join(AGENT, "conrecd.py")]

    def start(self, **kw):
        self.p = subprocess.Popen(self.argv(), env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
        for _ in range(200):
            if self.call({"op": "ping"}):
                return
            time.sleep(0.02)
        self.reap()                       # never left running: a conrecd.py lived 16 h after a start that failed here
        raise AssertionError(f"the {self.kind} recorder did not come up")

    def stop(self, sig=signal.SIGTERM):
        if self.p and self.p.poll() is None:
            self.p.send_signal(sig)
            try:
                self.p.wait(timeout=10)
            finally:
                self.reap()               # a recorder that ignores the signal is killed, not left behind

    def reap(self):
        if self.p and self.p.poll() is None:
            self.p.kill()
            self.p.wait()

    def call(self, req, timeout=5.0):
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect(self.ctl)
            s.sendall(json.dumps(req).encode() + b"\n")
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(1 << 20)
                if not chunk:
                    break
                buf += chunk
            s.close()
            return json.loads(buf) if buf else None
        except (OSError, ValueError):
            return None

    def read(self, node=3, **kw):
        r = self.call({"op": "read", "lab": LAB, "node": node, **kw})
        return base64.b64decode(r["data"]), r


class NeverLeftRunning(unittest.TestCase):
    """The helper itself (fixes10b review): a recorder whose start failed, or that outlived the wait of a stop, stayed
    alive after the suite (a conrecd.py orphaned for 16 h on the workstation)."""
    def helper(self, argv):
        r = Recorder.__new__(Recorder)
        r.kind, r.tmp = "python", tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, r.tmp, True)
        r.root, r.ctl, r.env, r.p = os.path.join(r.tmp, "rec"), os.path.join(r.tmp, "ctl.sock"), dict(os.environ), None
        r.argv = lambda: argv
        self.addCleanup(lambda: r.p and r.p.poll() is None and (r.p.kill(), r.p.wait()))
        return r

    def test_a_start_that_never_comes_up_kills_what_it_started(self):
        r = self.helper([sys.executable, "-c", "import time; time.sleep(60)"])          # never answers a ping
        with patch_sleep():
            self.assertRaises(AssertionError, r.start)
        self.assertIsNotNone(r.p.poll())

    def test_a_stop_whose_wait_runs_out_kills_the_recorder(self):
        r = self.helper([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(60)"])
        r.p = subprocess.Popen(r.argv(), stdout=subprocess.PIPE)
        r.p.stdout.readline()                                          # its SIGTERM is ignored from here on
        r.p.stdout.close()
        wait = r.p.wait
        r.p.wait = lambda timeout=None: wait(timeout=min(timeout, 0.3) if timeout else None)
        self.assertRaises(subprocess.TimeoutExpired, r.stop)
        self.assertIsNotNone(r.p.poll())


class patch_sleep:
    """time.sleep short for the start's 200 pings (4 s otherwise)."""
    def __enter__(self):
        self.real = time.sleep
        time.sleep = lambda s: self.real(min(s, 0.001))

    def __exit__(self, *a):
        time.sleep = self.real


def recv_for(sock, seconds, until=None):
    sock.settimeout(0.05)
    buf, end = b"", time.time() + seconds
    while time.time() < end:
        try:
            d = sock.recv(65536)
            if not d:
                break
            buf += d
            if until is not None and until in clean(buf):
                break
        except socket.timeout:
            pass
    return buf


class Both:
    """Mixed into a TestCase per recorder (KIND is set there)."""
    KIND = None

    def setUp(self):
        self.r = Recorder(self.KIND)
        self.addCleanup(lambda: (self.r.stop(), shutil.rmtree(self.r.tmp, ignore_errors=True)))

    def device_dialling(self, sock_path):
        d = socket.socket(socket.AF_UNIX)
        for _ in range(100):
            try:
                d.connect(sock_path); return d
            except OSError:
                time.sleep(0.02)
        raise AssertionError("the recorder is not listening for the device")

    def test_a_device_whose_port_is_busy_at_a_restart_is_attached_later(self):
        """Final audit A-05: it was taken off the list at the recorder's restart and never recorded again."""
        r, busy = self.r, socket.socket()
        busy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        busy.bind(("0.0.0.0", 0)); port = busy.getsockname()[1]; busy.close()
        for node, serve in ((1, None), (2, port), (3, None)):
            self.assertTrue(r.call({"op": "attach", "lab": LAB, "node": node, "upstream": {"listen": os.path.join(r.tmp, f"{node}.sock")},
                                    "serve": serve, "boot": "new"})["ok"])
        nodes = lambda: sorted(x["node"] for x in r.call({"op": "list"})["devices"])
        listed = lambda: sorted(x["node"] for x in json.load(open(os.path.join(r.root, "attached.json"))))
        r.stop()
        with socket.socket() as busy:
            busy.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            busy.bind(("0.0.0.0", port)); busy.listen()
            r.start()
            self.assertEqual((nodes(), listed()), ([1, 3], [1, 2, 3]))
        end = time.monotonic() + 12
        while nodes() != [1, 2, 3] and time.monotonic() < end:
            time.sleep(0.2)
        self.assertEqual((nodes(), listed()), ([1, 2, 3], [1, 2, 3]))

    def test_what_is_new_to_read_is_told_from_a_record_cut_to_its_bound(self):
        """Owner 12-20, conrecm.news_end: the idle screen of a console is no news; here with the recorder itself, whose size counts
        what was printed while its file was cut (the stand-in of test_conrecm says the same)."""
        sys.path.insert(0, os.path.join(AGENT, ".."))
        import conrecm
        from unittest.mock import patch
        (r, d), idle = self.small(), b"\r\n" * 33 + b"DSW con0 is now available\r\n\r\nPress RETURN to get started.\r\n"
        printed = [0]
        def prints(data):
            d.sendall(data); printed[0] += len(data)
            for _ in range(250):
                size = next(x["bytes"] for x in r.call({"op": "list"})["devices"] if x["node"] == 3)
                if size >= printed[0]:
                    break
                time.sleep(0.02)
            self.assertEqual(size, printed[0])
            return conrecm.news_end(LAB, 3, size)
        conrecm._news.clear(); conrecm._news_off[0] = 0.0
        with patch.object(conrecm.conrecd, "call", lambda q, timeout=5.0: r.call(q)):
            for _ in range(20):
                prints(b"debug: a line of a chatty device\r\n" * 300)
            self.assertGreater(r.call({"op": "read", "lab": LAB, "node": 3})["info"][-1]["dropped"], 64 << 10)
            at = printed[0]
            self.assertEqual(prints(idle), at)
            self.assertEqual(prints(b"DSW>" + idle), at)
            self.assertEqual(prints(b"%LINK-3-UPDOWN: Interface Gi0/1, changed state to down\r\n"), printed[0])
            at = printed[0]
            self.assertEqual(prints(idle), at)

    def test_a_console_that_is_dialled_is_recorded_from_a_device_that_starts_later(self):
        port = free_port()
        r = self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "boot": "new"})
        self.assertEqual((r["ok"], r["boot"]), (True, 1))
        time.sleep(0.15)                                                 # the device is not up yet: the recorder keeps dialling
        srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(("127.0.0.1", port)); srv.listen(1)
        srv.settimeout(3)
        c, _ = srv.accept()
        c.sendall(b"\xff\xfb\x01\xff\xfb\x03first line\r\nSwitch>")       # a telnet console: its option bytes are not text
        time.sleep(0.3)
        data, info = self.r.read()
        self.assertEqual(data, b"first line\r\nSwitch>")
        self.assertEqual((info["first_line"], info["boot"], info["boots"]), ("first line", 1, [1]))
        dev = [d for d in self.r.call({"op": "list"})["devices"] if d["node"] == 3][0]
        self.assertEqual((dev["connected"], dev["boot"]), (True, 1))
        self.assertIn(dev["bytes"], (19, 25))                            # the text, or the text with its 6 option bytes (kept raw, taken out when read)
        self.assertIn("age", dev)
        c.close(); srv.close()

    def dev_row(self, node=3):
        return [d for d in self.r.call({"op": "list"})["devices"] if d["node"] == node][0]

    def test_a_device_is_ready_when_its_own_console_says_so_once_per_boot_and_never_by_time(self):
        """Engine step 5c: the type's pattern, seen in the current boot's text (painted or cut anywhere), is the only thing
        that makes a device ready."""
        sock = os.path.join(self.r.tmp, "dev.sock")
        r = self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": "new", "ready": "Press RETURN to get started"})
        self.assertTrue(r["ok"]); self.assertNotIn("ready_error", r)
        dev = self.device_dialling(sock)
        dev.sendall(b"booting\r\nPress RET"); time.sleep(0.4)
        row = self.dev_row()
        self.assertEqual((row["ready"], row["ready_pattern"]), (None, True))          # not yet: half a line, and no clock makes it ready
        dev.sendall(b"URN to \x1b[1mget started\x1b[0m!\r\n"); time.sleep(0.4)
        first = self.dev_row()["ready"]
        self.assertTrue(0.3 <= first <= 5, first)                                     # seconds from the boot's start to the line
        dev.sendall(b"Press RETURN to get started!\r\n"); time.sleep(0.3)
        self.assertEqual(self.dev_row()["ready"], first)                              # once per boot
        _, info = self.r.read()
        self.assertEqual(info["info"][-1].get("ready"), first)                        # kept with the boot
        # the recorder is restarted: still ready, and since the same moment
        self.r.stop(); self.r.start(); time.sleep(0.3)
        row = self.dev_row()
        self.assertEqual((row["ready"], row["ready_pattern"]), (first, True))
        # a new boot starts not ready, whatever the boot before said
        self.assertEqual(self.r.call({"op": "boot", "lab": LAB, "node": 3})["boot"], 2)
        self.assertIsNone(self.dev_row()["ready"])
        dev.close()

    def test_a_recorder_restarted_before_the_line_was_noted_finds_it_in_what_the_boot_printed(self):
        sock = os.path.join(self.r.tmp, "dev.sock")
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": "new"})        # no pattern yet (an older launcher)
        dev = self.device_dialling(sock)
        dev.sendall(b"Press RETURN to get started!\r\n"); time.sleep(0.3)
        self.assertEqual((self.dev_row()["ready"], self.dev_row()["ready_pattern"]), (None, False))   # no pattern: unknown, never ready
        r = self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": "same", "ready": "Press RETURN to get started"})
        self.assertTrue(r["ok"])
        self.assertIsNotNone(self.dev_row()["ready"])                                 # found in the boot's own text
        self.assertIn(self.dev_row().get("ready_late"), ("found", "gap"))             # but when it was printed is not known: no measurement
        dev.close()

    # ---- engine step 5c, the wrong VPCS rows: a readiness time is a true one, or it says why it is not
    def listening(self, port):
        srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(("127.0.0.1", port)); srv.listen(1)
        srv.settimeout(3)
        return srv

    def test_a_dialled_console_found_closed_first_gives_a_true_time(self):
        port = free_port()
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "boot": "new", "ready": "VPCS> ?$"})
        time.sleep(0.15)                                                              # the device is not up yet: a dial finds it closed
        srv = self.listening(port)
        c, _ = srv.accept()
        c.sendall(b"Welcome\r\nVPCS> "); time.sleep(0.3)
        row = self.dev_row()
        self.assertIsNotNone(row["ready"])
        self.assertIsNone(row.get("ready_late"))
        c.close(); srv.close()

    def test_a_dialled_console_is_woken_by_a_telnet_no_op_and_its_answer_is_a_true_time(self):
        """Smoke 12-09 on a test master: a VPCS prints its banner and prompt only once its peer sends something, so a
        recorded VPCS had no readiness until a key was typed (always "typed": no time to ready). Both recorders send a
        telnet no-op (IAC NOP) on each dialled link: never a key, so the prompt that answers it is a true time."""
        port = free_port()
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "boot": "new", "ready": "VPCS> ?$"})
        time.sleep(0.15)
        srv = self.listening(port)
        dev, _ = srv.accept()
        dev.settimeout(2)
        self.assertEqual(dev.recv(2), NOP)
        dev.sendall(b"Welcome\r\n\rVPCS> "); time.sleep(0.3)
        row = self.dev_row()
        self.assertIsNotNone(row["ready"])
        self.assertIsNone(row.get("ready_late"))
        dev.close(); srv.close()

    def test_a_prompt_that_answers_a_key_is_ready_but_not_a_time_to_ready(self):
        """The VPCS case: its prompt was printed before the recorder was connected and is lost; the next one is the
        answer to a key typed into it. The device is ready; the moment is not its time to ready."""
        port = free_port()
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "serve": "auto", "boot": "new", "ready": "VPCS> ?$"})
        time.sleep(0.15)
        srv = self.listening(port)
        dev, _ = srv.accept()                                                         # its first prompt went nowhere
        dev.settimeout(2); self.assertEqual(dev.recv(2), NOP)                        # the wake-up no-op (test above)
        front = self.r.call({"op": "front", "port": port})["serve"]
        cl = socket.create_connection(("127.0.0.1", front)); time.sleep(0.2)
        cl.sendall(b"\r")
        dev.settimeout(2); self.assertEqual(dev.recv(10), b"\r")
        self.assertIsNone(self.dev_row()["ready"])
        dev.sendall(b"\r\nVPCS> "); time.sleep(0.3)
        row = self.dev_row()
        self.assertIsNotNone(row["ready"])                                            # ready: it answers
        self.assertEqual(row.get("ready_late"), "typed")                              # but no row in the measurements
        self.assertEqual(self.r.read()[1]["info"][-1].get("late"), "typed")           # kept with the boot
        # written beside the boot off the recorder's loop (review of 5c, item 9: never a disk write on a keystroke)
        mark = os.path.join(self.r.root, LAB, "3", "boot-1.late")
        for _ in range(50):
            if os.path.exists(mark):
                break
            time.sleep(0.02)
        with open(mark) as f:
            self.assertEqual(f.read().strip(), "typed")
        # a new boot starts clean
        self.r.call({"op": "boot", "lab": LAB, "node": 3})
        dev.sendall(b"VPCS> "); time.sleep(0.3)
        self.assertIsNone(self.dev_row().get("ready_late"))
        for s in (cl, dev, srv):
            s.close()

    def test_a_console_open_before_the_recorder_dialled_or_dialled_twice_is_not_a_time(self):
        port = free_port()
        srv = self.listening(port)                                                    # open already: what it printed first is unknown
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "boot": "new", "ready": "VPCS> ?$"})
        c, _ = srv.accept()
        c.sendall(b"VPCS> "); time.sleep(0.3)
        self.assertEqual(self.dev_row().get("ready_late"), "head")
        c.close(); srv.close()
        port = free_port()
        self.r.call({"op": "attach", "lab": LAB, "node": 4, "upstream": {"connect": ["127.0.0.1", port]}, "boot": "new", "ready": "VPCS> ?$"})
        time.sleep(0.15)
        srv = self.listening(port)
        c, _ = srv.accept()
        c.sendall(b"booting\r\n"); time.sleep(0.2); c.close()                       # the connection drops: the recorder dials again
        c, _ = srv.accept()
        c.sendall(b"VPCS> "); time.sleep(0.3)
        row = self.dev_row(4)
        self.assertIsNotNone(row["ready"])
        self.assertEqual(row.get("ready_late"), "gap")
        c.close(); srv.close()

    def test_a_device_that_dials_in_from_its_first_byte_gives_a_true_time(self):
        sock = os.path.join(self.r.tmp, "dev.sock")
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": "new", "ready": "Press RETURN to get started"})
        dev = self.device_dialling(sock)
        dev.sendall(b"Press RETURN to get started!\r\n"); time.sleep(0.3)
        self.assertIsNone(self.dev_row().get("ready_late"))
        dev.close()

    def test_a_pattern_that_cannot_be_used_is_said_and_the_device_is_recorded_all_the_same(self):
        sock = os.path.join(self.r.tmp, "dev.sock")
        r = self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": "new", "ready": "("})
        self.assertTrue(r["ok"])
        self.assertIn("readiness pattern", r["ready_error"])
        dev = self.device_dialling(sock)
        dev.sendall(b"hello\r\n"); time.sleep(0.3)
        self.assertEqual(self.r.read()[0], b"hello\r\n")
        self.assertEqual((self.dev_row()["ready"], self.dev_row()["ready_pattern"]), (None, False))
        dev.close()

    def test_a_device_that_dials_in_is_served_to_many_clients_who_all_type_and_one_asks_for_the_boot_so_far(self):
        sock, port = os.path.join(self.r.tmp, "dev.sock"), free_port()
        self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})["ok"])
        dev = self.device_dialling(sock)
        dev.sendall(b"booting...\r\nRouter>")
        time.sleep(0.2)
        a, b = socket.create_connection(("127.0.0.1", port)), socket.create_connection(("127.0.0.1", port))
        hello = recv_for(a, 0.3)
        self.assertTrue(hello.startswith(b"\xff\xfb\x01\xff\xfb\x03"), hello)        # telnet: character mode, the recorder echoes nothing itself
        self.assertEqual(clean(hello), b"")                                           # nothing old is shown unless asked for
        b.sendall(REPLAY)
        self.assertEqual(clean(recv_for(b, 1.0, until=b"Router>")), b"booting...\r\nRouter>")
        a.sendall(b"en\r"); b.sendall(b"\xff\xfd\x03conf t\r")
        dev.settimeout(1.0)
        got = b""
        while len(got) < 10:
            got += dev.recv(100)
        self.assertEqual(sorted(got), sorted(b"en\rconf t\r"))                        # both clients reach the device, option bytes do not
        dev.sendall(b"Router#")
        self.assertEqual(clean(recv_for(a, 1.0, until=b"Router#")), b"Router#")
        self.assertEqual(clean(recv_for(b, 1.0, until=b"Router#")), b"Router#")
        self.assertEqual(self.r.read()[0], b"booting...\r\nRouter>Router#")
        for s in (a, b, dev):
            s.close()

    def test_a_one_client_console_is_held_by_the_recorder_and_served_on_a_port_of_its_own(self):
        port = free_port()
        srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(("127.0.0.1", port)); srv.listen(1)
        r = self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "serve": "auto", "boot": "new"})
        front = r["serve"]
        self.assertTrue(20000 <= front <= 32767)
        self.assertEqual(self.r.call({"op": "front", "port": port}), {"ok": True, "serve": front})
        self.assertEqual(self.r.call({"op": "front", "port": port + 1}), {"ok": True, "serve": None})
        srv.settimeout(3)
        dev, _ = srv.accept()
        dev.settimeout(1.0); self.assertEqual(dev.recv(2), NOP)       # the wake-up no-op comes first
        dev.sendall(b"VPCS> ")
        a, b = socket.create_connection(("127.0.0.1", front)), socket.create_connection(("127.0.0.1", front))
        time.sleep(0.2)
        a.sendall(b"a"); b.sendall(b"b")
        dev.settimeout(1.0)
        got = b""
        while len(got) < 2:
            got += dev.recv(10)
        self.assertEqual(sorted(got), sorted(b"ab"))
        self.assertEqual(self.r.read()[0][:6], b"VPCS> ")
        self.r.stop(); self.r.start()                                    # the recorder restarts: same port, so an address handed out stays right
        self.assertEqual(self.r.call({"op": "front", "port": port}), {"ok": True, "serve": front})
        self.r.call({"op": "detach", "lab": LAB, "node": 3})
        self.assertEqual(self.r.call({"op": "front", "port": port}), {"ok": True, "serve": None})
        for s in (a, b, dev, srv):
            s.close()

    def test_what_a_command_prints_is_recorded_and_it_is_run_again_from_the_last_byte(self):
        script = os.path.join(self.r.tmp, "logs.sh")
        with open(script, "w") as f:
            f.write("#!/bin/sh\necho \"$1\" >> %s\necho out-$$\nexit 0\n" % os.path.join(self.r.tmp, "calls"))
        os.chmod(script, 0o755)
        self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"exec": [script, "--since={since}"]}, "boot": "new"})["ok"])
        time.sleep(0.6)
        data, _ = self.r.read()
        self.assertGreaterEqual(data.count(b"out-"), 2)                 # ran, ended, ran again
        calls = open(os.path.join(self.r.tmp, "calls")).read().split()
        self.assertRegex(calls[0], r"^--since=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$")

    def test_boots_are_kept_apart_and_a_restart_of_the_recorder_goes_on_in_the_same_boot(self):
        sock = os.path.join(self.r.tmp, "dev.sock")
        attach = lambda boot: self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": boot})
        self.assertEqual(attach("new")["boot"], 1)
        d = self.device_dialling(sock); d.sendall(b"one"); time.sleep(0.15); d.close()
        self.assertEqual(attach("new")["boot"], 2)
        d = self.device_dialling(sock); d.sendall(b"two"); time.sleep(0.15)
        self.r.stop(); self.r.start()
        d2 = self.device_dialling(sock); d2.sendall(b"-more"); time.sleep(0.2)
        data, info = self.r.read()
        self.assertEqual((data, info["boot"], info["boots"]), (b"two-more", 2, [1, 2]))
        self.assertEqual(self.r.read(boot=1)[0], b"one")
        self.assertEqual([(b["n"], b["bytes"], b["ended"] is not None) for b in info["info"]], [(1, 3, True), (2, 8, False)])
        self.assertEqual(self.r.call({"op": "boot", "lab": LAB, "node": 3})["boot"], 3)
        self.assertEqual(self.r.call({"op": "boot", "lab": LAB, "node": 9}), {"ok": False, "error": "not attached"})
        for s in (d, d2):
            s.close()

    def test_a_lab_switched_off_is_served_but_nothing_reaches_the_disk_and_the_files_are_root_only(self):
        """Audit CB-26 (D14) on both recorders (the native one runs on the machines): the per-lab switch, kept across a
        restart, applied at once to a running console; records 0600 in 0700 folders."""
        sock, port = os.path.join(self.r.tmp, "dev.sock"), free_port()
        self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new", "record": False})["ok"])
        dev = self.device_dialling(sock)
        dev.sendall(b"secret typed text\r\nRouter>")
        c = socket.create_connection(("127.0.0.1", port))
        c.sendall(REPLAY)
        self.assertIn(b"Router>", clean(recv_for(c, 1.0, until=b"Router>")))           # the console works
        time.sleep(0.2)
        self.assertEqual(self.r.read()[0], b"")                                         # nothing on disk
        self.assertTrue(self.r.read()[1]["info"][-1].get("off"))                        # the boot says it was not recorded
        self.assertEqual(self.r.call({"op": "record", "lab": LAB, "on": True}), {"ok": True, "op": "record", "on": True})
        dev.sendall(b"after\r\n")
        time.sleep(0.3)
        self.assertEqual(self.r.read()[0], b"after\r\n")
        self.assertEqual(self.r.call({"op": "record", "lab": LAB, "on": False})["on"], False)
        self.r.stop(); self.r.start()
        self.assertIn(LAB, json.load(open(os.path.join(self.r.root, "off-labs.json"))))  # kept across a restart
        for d, _, fs in os.walk(os.path.join(self.r.root, LAB)):
            self.assertEqual(os.stat(d).st_mode & 0o777, 0o700, d)
            for f in fs:
                self.assertEqual(os.stat(os.path.join(d, f)).st_mode & 0o777, 0o600, f)
        c.close(); dev.close()

    def test_keys_typed_before_the_device_connects_reach_it_when_it_does(self):
        """Both recorders (audit L15-1: the native one dropped them; the Python one held them since 12-02): what is typed while
        the device's console is not connected yet is held and sent when it connects, dialling in or dialled."""
        sock, port = os.path.join(self.r.tmp, "dev.sock"), free_port()
        self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})["ok"])
        c = socket.create_connection(("127.0.0.1", port))
        recv_for(c, 0.2)
        c.sendall(b"\rip 10.77.0.1/24\r")                                  # typed while no device is connected
        time.sleep(0.2)
        dev = self.device_dialling(sock)                                    # the device dials in now
        dev.settimeout(2)
        got = b""
        while len(got) < 17:
            got += dev.recv(64)
        self.assertEqual(got, b"\rip 10.77.0.1/24\r")
        c.sendall(b"show ip\r")                                            # and keys typed after it are not held back
        self.assertEqual(dev.recv(64), b"show ip\r")
        c.close(); dev.close()
        dport, serve = free_port(), free_port()                             # a dialled (telnet) console: the same
        self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": 4, "upstream": {"connect": ["127.0.0.1", dport]}, "serve": serve, "boot": "new"})["ok"])
        c = socket.create_connection(("127.0.0.1", serve))
        recv_for(c, 0.2)
        c.sendall(b"en\r")
        time.sleep(0.2)
        srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(("127.0.0.1", dport)); srv.listen(1)
        srv.settimeout(3)
        d, _ = srv.accept()
        d.settimeout(2)
        got = b""
        while b"en\r" not in got:
            more = d.recv(64)
            if not more:
                break
            got += more
        self.assertIn(b"en\r", got)
        c.close(); d.close(); srv.close()

    def test_a_console_that_drops_every_connection_at_once_is_never_dialled_in_a_busy_loop(self):
        """Audit L15-2/3: a console that accepts and closes at once was dialled again with no pause (Python: 7 320 a second)."""
        srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(("127.0.0.1", 0)); srv.listen(64)
        port, n, stop = srv.getsockname()[1], [0], threading.Event()

        def closer():
            srv.settimeout(0.1)
            while not stop.is_set():
                try:
                    c, _ = srv.accept(); n[0] += 1; c.close()
                except OSError:
                    pass
        t = threading.Thread(target=closer, daemon=True); t.start()
        self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": 5, "upstream": {"connect": ["127.0.0.1", port]}, "boot": "new"})["ok"])
        time.sleep(1.0)
        stop.set(); t.join(2); srv.close()
        self.assertLess(n[0], 200, n[0])                                     # paced (about 50 a second at most)

    def test_an_attach_that_fails_leaves_no_connection_to_the_device(self):
        """Audit L15-4: the serve port was taken, the attach failed, and its dial task kept the device's console (a VPCS
        takes one client) for ever."""
        srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(("127.0.0.1", 0)); srv.listen(8)
        busy = socket.socket(); busy.bind(("0.0.0.0", 0)); busy.listen(1)                 # the serve port, taken
        r = self.r.call({"op": "attach", "lab": LAB, "node": 6, "upstream": {"connect": ["127.0.0.1", srv.getsockname()[1]]},
                         "serve": busy.getsockname()[1], "boot": "new"})
        self.assertFalse((r or {}).get("ok"), r)
        time.sleep(0.5)
        srv.settimeout(0.3)
        held = []
        try:
            while True:
                c, _ = srv.accept(); c.settimeout(0.3)
                try:
                    if c.recv(1) != b"":
                        held.append(c)                                           # still open from the recorder's side
                except socket.timeout:
                    held.append(c)
        except socket.timeout:
            pass
        self.assertEqual(held, [], "a failed attach still holds the device's console")
        srv.close(); busy.close()

    def test_a_record_index_of_another_shape_never_takes_the_recorder_down(self):
        """Audit L15-7: one index.json that is JSON but not boots crash-looped the native recorder for every device."""
        d = os.path.join(self.r.root, LAB, "7")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "index.json"), "w") as f:
            json.dump({"boots": [1, "x", {"no": "n"}, None]}, f)
        sock = os.path.join(self.r.tmp, "dev7.sock")
        r = self.r.call({"op": "attach", "lab": LAB, "node": 7, "upstream": {"listen": sock}, "boot": "new"})
        self.assertTrue(r and r["ok"], r)
        self.assertTrue(self.r.call({"op": "ping"})["ok"])                     # still up
        self.assertEqual(self.r.read(node=7)[1]["boots"][-1], r["boot"])

    def test_a_running_devices_record_deleted_keeps_its_console_and_records_on(self):
        """Review 6 round 2, item 2: "remove" let go of the attachment: a running device lost its console. "clear" deletes
        the stored text and records on in a fresh boot; the served console and the device connection stay."""
        sock, port = os.path.join(self.r.tmp, "dev.sock"), free_port()
        self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})["ok"])
        dev = self.device_dialling(sock)
        dev.sendall(b"old secret\r\nRouter>")
        c = socket.create_connection(("127.0.0.1", port))
        recv_for(c, 0.3)
        time.sleep(0.2)
        self.assertEqual(self.r.call({"op": "clear", "lab": LAB, "node": 3}), {"ok": True, "op": "clear"})
        self.assertEqual(self.r.read()[0], b"")                                          # the old text is gone
        dev.sendall(b"new line\r\n")
        self.assertIn(b"new line", clean(recv_for(c, 1.0, until=b"new line")))         # the console still relays
        c.sendall(b"en\r")
        dev.settimeout(1.0)
        self.assertEqual(dev.recv(10), b"en\r")                                         # and still types into the device
        time.sleep(0.3)
        data, info = self.r.read()
        self.assertEqual((data, info["boots"]), (b"new line\r\n", [1]))
        self.assertTrue(info["info"][-1].get("cleared"))
        self.assertTrue([d for d in self.r.call({"op": "list"})["devices"] if d["node"] == 3][0]["connected"])
        c.close(); dev.close()

    def test_only_this_machine_and_its_server_open_a_console(self):
        """Audit CB-12: a member's consoles were open to anyone on the network. Paired (master.json), only loopback and the
        server's addresses are served; another address is closed at once."""
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("192.0.2.1", 9)); mine = probe.getsockname()[0]               # this machine's own outward address
        except OSError:
            self.skipTest("no address but loopback")
        finally:
            probe.close()
        if mine.startswith("127."):
            self.skipTest("no address but loopback")
        for server, served in (("198.51.100.7", False), (mine, True)):
            agent = tempfile.mkdtemp(dir=self.r.tmp)
            json.dump({"m": server, "old": [], "p": 1}, open(os.path.join(agent, "master.json"), "w"))
            r = Recorder(self.KIND, env={"TWINAX_AGENT_DIR": agent})
            self.addCleanup(lambda r=r: (r.stop(), shutil.rmtree(r.tmp, ignore_errors=True)))
            sock, port = os.path.join(r.tmp, "dev.sock"), free_port()
            self.assertTrue(r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})["ok"])
            local = socket.create_connection(("127.0.0.1", port))
            self.assertTrue(recv_for(local, 0.5).startswith(b"\xff\xfb"))             # loopback: always served
            other = socket.create_connection((mine, port))                              # comes from `mine`, not loopback
            got = recv_for(other, 0.5)
            self.assertEqual(bool(got), served, (server, got))
            local.close(); other.close(); r.stop()

    def test_a_console_has_one_source_records_of_a_deleted_lab_go_and_remove_takes_the_record(self):
        other, port = "9858adcd-0000-4000-8000-000000000002", free_port()
        self.r.call({"op": "attach", "lab": other, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "boot": "new"})
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "boot": "new"})
        self.assertEqual([(d["lab"], d["node"]) for d in self.r.call({"op": "list"})["devices"]], [(LAB, 3)])
        self.assertEqual(self.r.call({"op": "labs"})["labs"], sorted([LAB, other]))
        self.assertEqual(self.r.call({"op": "remove_lab", "lab": "../etc"}), {"ok": False, "error": "not a lab id"})
        self.assertEqual(self.r.call({"op": "remove_lab", "lab": other}), {"ok": True})
        self.assertEqual(self.r.call({"op": "labs"})["labs"], [LAB])
        self.assertEqual(self.r.call({"op": "remove", "lab": LAB, "node": 3}), {"ok": True})
        self.assertEqual(self.r.call({"op": "list"})["devices"], [])
        self.assertFalse(os.path.exists(os.path.join(self.r.root, LAB, "3")))
        self.assertEqual(self.r.read()[1]["boots"], [])
        self.assertEqual(self.r.call({"op": "nonsense"})["ok"], False)

    def test_the_text_a_moved_device_brings_is_put_in_front_in_pages_and_a_repeated_page_is_taken_once(self):
        sock = os.path.join(self.r.tmp, "dev.sock")
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": "new"})
        d = self.device_dialling(sock); d.sendall(b" here"); time.sleep(0.15)
        page = lambda seq, text, last=False: self.r.call({"op": "import", "id": "m1", "lab": LAB, "node": 3, "seq": seq, "last": last, "data": base64.b64encode(text).decode()})
        self.assertEqual(page(0, b"from "), {"ok": True, "done": False, "seq": 0})
        self.assertEqual(page(0, b"from "), {"ok": True, "done": False, "seq": 0})          # the same page again: taken once
        self.assertEqual(page(1, b"there", last=True), {"ok": True, "done": True})
        self.assertEqual(page(1, b"there", last=True), {"ok": True, "done": True})          # the whole move again: nothing twice
        self.assertEqual(self.r.read()[0], b"from there here")
        d.close()

    def page(self, mid, seq, text, last=False, node=3, r=None):
        return (r or self.r).call({"op": "import", "id": mid, "lab": LAB, "node": node, "seq": seq, "last": last, "data": base64.b64encode(text).decode()})

    def test_a_moved_text_whose_first_pages_a_restart_lost_never_stands_in_the_way_and_says_what_is_missing(self):
        """Fault 18: only the pages not yet confirmed are offered again. The recorder that comes next answered "seq -1" to
        them for ever, and no later moved text reached that machine."""
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": os.path.join(self.r.tmp, "dev.sock")}, "boot": "new"})
        self.assertEqual(self.page("m1", 0, b"first "), {"ok": True, "done": False, "seq": 0})
        self.r.stop(); self.r.start()
        self.assertEqual(self.page("m1", 1, b"second "), {"ok": True, "done": False, "seq": 1})
        self.assertEqual(self.page("m1", 1, b"second "), {"ok": True, "done": False, "seq": 1})          # taken once all the same
        self.assertEqual(self.page("m1", 2, b"third", last=True), {"ok": True, "done": True})
        data, info = self.r.read()
        self.assertTrue(data.startswith(b"[... console record: the first part of this boot") and data.endswith(b"]\r\nsecond third"), data)
        self.assertEqual(info["info"][-1]["bytes"], len(data))

    def test_a_moved_text_taken_just_before_a_restart_is_not_put_in_front_again_when_its_last_page_comes_again(self):
        """Fault 18 (reader rd-rec): the recorder was killed between taking a moved text and its "done" reaching the service,
        so its last page came again: put in front a second time, behind a false "the first part was lost" line."""
        CUT_OFF = b"[... console record: the first part of this boot, recorded on another machine, was lost on its way here ...]\r\n"
        cases =((3, [b"first ", b"second"], False), (4, [b"one page"], False), (5, [b"first ", b"second"], True))
        for node, pages, before in cases:
            sock = os.path.join(self.r.tmp, f"dev{node}.sock")
            self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": node, "upstream": {"listen": sock}, "boot": "new"})["ok"])
            for seq, text in enumerate(pages):
                self.page(f"m{node}", seq, text, last=seq == len(pages) - 1, node=node)
            self.assertEqual(self.r.read(node)[0], b"".join(pages))
        self.r.stop()
        os.unlink(os.path.join(self.r.root, LAB, "5", "boot-1.log"))
        with open(os.path.join(self.r.root, LAB, "5", "boot-1.log"), "wb"):
            pass                                                # killed before the text's file replaced this one: as it was then
        self.r.start()
        for node, pages, before in cases:
            with self.subTest(node=node, pages=len(pages), killed_before_the_file_was_replaced=before):
                sock = os.path.join(self.r.tmp, f"dev{node}.sock")
                self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": node, "upstream": {"listen": sock}, "boot": "same"})["ok"])
                self.assertEqual(self.page(f"m{node}", len(pages) - 1, pages[-1], last=True, node=node), {"ok": True, "done": True})
                data, info = self.r.read(node)
                self.assertEqual(data, (CUT_OFF + pages[-1]) if before else b"".join(pages))
                if not before:                                  # (there the file was emptied under its index)
                    self.assertEqual(info["info"][-1]["bytes"], len(data))

    BOOT_TEXT = b"".join(b"boot message %04d\r\n" % i for i in range(300))           # 5700 bytes, the same on every machine

    def small(self):
        """A recorder that keeps 64 KiB of a boot, device 3 attached and dialled in. -> (recorder, the device's socket)"""
        r = Recorder(self.KIND, env={"TWINAX_CONSOLE_BOOT_MAX": str(64 << 10)})
        self.addCleanup(lambda: (r.stop(), shutil.rmtree(r.tmp, ignore_errors=True)))
        return r, self.up_again(r, "new")

    def up_again(self, r, boot="same"):
        sock = os.path.join(r.tmp, "dev.sock")
        self.assertTrue(r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": boot})["ok"])
        d = self.device_dialling(sock); self.addCleanup(d.close)
        return d

    def test_a_moved_text_that_was_not_put_in_is_never_answered_done(self):
        """Fault 18 (reader rd-last): its mark was written before the file and told by the file's first bytes. Refused by the
        disk, or killed between the two, the text was "in" when the device had printed the same boot messages here."""
        theirs = self.BOOT_TEXT + b"R1#WORK DONE ON THE OTHER MACHINE\r\n"
        for case in ("offered again", "killed, then offered again", "a half-made file left by a kill, used again by a trim"):
            with self.subTest(case):
                r, d = self.small()
                at = os.path.join(r.root, LAB, "3", "boot-1.log.tmp")
                d.sendall(self.BOOT_TEXT); time.sleep(0.3)
                if "trim" in case:
                    with open(at, "wb") as f:
                        f.write(theirs[:100])
                    os.setxattr(at, "user.twinax.moved", b"m1")
                    d.sendall(b"x" * (100 << 10)); time.sleep(0.5)
                    self.assertFalse(os.path.exists(at))                              # (the trim took it)
                else:
                    os.mkdir(at)
                    self.assertFalse(self.page("m1", 0, theirs, last=True, r=r)["ok"])
                    os.rmdir(at)
                if "killed" in case:
                    r.stop(signal.SIGKILL); r.start(); self.up_again(r)
                self.assertEqual(self.page("m1", 0, theirs, last=True, r=r), {"ok": True, "done": True})
                data = r.read()[0]
                self.assertEqual(data.count(b"WORK DONE ON THE OTHER MACHINE"), 1, "answered done, and the text is nowhere")
                self.assertEqual(self.page("m1", 0, theirs, last=True, r=r), {"ok": True, "done": True})
                self.assertEqual(r.read()[0], data)

    def test_a_moved_text_stays_known_through_a_trim_a_new_boot_and_the_other_recorder(self):
        """Fault 18: what is in is not put in again after a restart, whatever replaced or followed its file since."""
        text = b"R1#WORK DONE ON THE OTHER MACHINE\r\n"
        for case in ("a trim", "a new boot", "a trim and a new boot", "the other recorder"):
            with self.subTest(case):
                r, d = self.small()
                self.assertTrue(self.page("m1", 0, text, last=True, r=r)["done"])
                if "trim" in case:
                    d.sendall(b"x" * (100 << 10)); time.sleep(0.5)
                    self.assertIn(b"middle of this boot dropped", r.read()[0])
                if "new boot" in case:
                    self.assertEqual(r.call({"op": "boot", "lab": LAB, "node": 3})["boot"], 2)
                    time.sleep(0.5)
                r.stop(signal.SIGKILL)
                if "other" in case:
                    r.kind = "native" if self.KIND == "python" else "python"
                r.start(); self.up_again(r)
                before = [r.read(boot=n)[0] for n in r.read()[1]["boots"]]
                self.assertEqual(self.page("m1", 0, text, last=True, r=r), {"ok": True, "done": True})
                self.assertEqual([r.read(boot=n)[0] for n in r.read()[1]["boots"]], before, "put in front a second time")
                self.assertEqual(b"".join(before).count(text), 1)

    def test_no_console_waits_while_a_records_index_stands_still_and_no_boot_is_forgotten_by_a_kill(self):
        """Fault 50 (reader rd-rec): the Python recorder wrote a record's index on its loop, so a disk that stood still on it
        stopped every console and every request. Written by a thread of its own as in the native one, a read sees what
        waits, a kill before it is written forgets no boot, and a record deleted meanwhile is not made again."""
        index = lambda node=3: os.path.join(self.r.root, LAB, str(node), "index.json")
        port = free_port()
        sock4 = os.path.join(self.r.tmp, "dev4.sock")
        self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": 4, "upstream": {"listen": sock4}, "serve": port, "boot": "new"})["ok"])
        d4 = self.device_dialling(sock4); self.addCleanup(d4.close)
        console = socket.create_connection(("127.0.0.1", port)); self.addCleanup(console.close)
        recv_for(console, 0.3)
        sock3 = os.path.join(self.r.tmp, "dev3.sock")
        self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock3}, "boot": "new"})["ok"])
        end = time.time() + 5
        while not os.path.exists(index()) and time.time() < end:
            time.sleep(0.02)
        time.sleep(0.3)
        fifo = os.path.join(self.r.root, LAB, "3", ".index.tmp")

        def whole(boots):
            end = time.time() + 12
            while time.time() < end:
                try:
                    with open(index()) as f:
                        if [b["n"] for b in json.load(f)["boots"]] == boots:
                            return
                except (OSError, ValueError):
                    pass
                time.sleep(0.05)
            self.fail(f"the newest index ({boots}) was never written")
        os.mkfifo(fifo)                                                    # the disk stands still on that record's index
        self.assertEqual(self.r.call({"op": "boot", "lab": LAB, "node": 3}, timeout=2.0), {"ok": True, "boot": 2})
        d4.sendall(b"<1>")
        self.assertIn(b"<1>", clean(recv_for(console, 2.0, until=b"<1>")), "another device's console stood still")
        d3 = self.device_dialling(sock3); self.addCleanup(d3.close)
        d3.sendall(b"boot two"); time.sleep(0.3)
        self.assertEqual(self.r.read()[1]["boots"], [1, 2])               # what waits is what a read sees
        self.r.stop(signal.SIGKILL); self.r.start()                       # killed before that index was written
        self.assertEqual(self.r.read()[1]["boots"], [1, 2])
        self.assertEqual(self.r.call({"op": "boot", "lab": LAB, "node": 3}, timeout=2.0)["boot"], 3)
        self.assertEqual(self.r.read(boot=2)[0], b"boot two")             # its number was not given again: not emptied
        os.close(os.open(fifo, os.O_RDONLY | os.O_NONBLOCK))               # the disk moves again: that save fails, the next is written
        whole([1, 2, 3])
        # a record deleted while its save waits behind the one the disk holds: answered once it may be, never made again
        os.mkfifo(fifo)
        self.assertEqual(self.r.call({"op": "boot", "lab": LAB, "node": 3}, timeout=2.0)["boot"], 4)
        self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": 5, "upstream": {"listen": os.path.join(self.r.tmp, "dev5.sock")},
                                     "boot": "new"}, timeout=2.0)["ok"])
        removed = []
        t = threading.Thread(target=lambda: removed.append(self.r.call({"op": "remove", "lab": LAB, "node": 5}, timeout=30)), daemon=True)
        t.start(); time.sleep(0.3)
        d4 = self.device_dialling(sock4); self.addCleanup(d4.close)                   # (their connections went with the kill)
        console = socket.create_connection(("127.0.0.1", port)); self.addCleanup(console.close)
        recv_for(console, 0.3)
        d4.sendall(b"<2>")
        self.assertIn(b"<2>", clean(recv_for(console, 2.0, until=b"<2>")), "another device's console stood still")
        os.close(os.open(fifo, os.O_RDONLY | os.O_NONBLOCK))
        t.join(30)
        self.assertEqual(removed, [{"ok": True}])
        whole([1, 2, 3, 4])
        self.assertFalse(os.path.exists(os.path.join(self.r.root, LAB, "5")), "a deleted record was made again by its waiting save")

    def test_a_device_attached_while_its_delete_waits_for_the_disk_is_not_deleted_with_the_old_one(self):
        """Fault 50 (reader rd-last): the attach was answered "ok" at once, then the delete that still waited took the new
        device away. What is asked after a delete is done after it."""
        sock = os.path.join(self.r.tmp, "dev.sock")
        for op in ("remove", "remove_lab"):
            with self.subTest(op=op):
                at = os.path.join(self.r.root, LAB, "3")
                up = {"op": "attach", "upstream": {"listen": sock}, "boot": "new"}
                self.assertTrue(self.r.call({"lab": LAB, "node": 3, **up})["ok"])
                end = time.time() + 5
                while not os.path.exists(os.path.join(at, "index.json")) and time.time() < end:
                    time.sleep(0.02)
                time.sleep(0.3)
                os.mkfifo(os.path.join(at, ".index.tmp"))                             # the disk stands still on that record's index
                self.assertEqual(self.r.call({"op": "boot", "lab": LAB, "node": 3}, timeout=2.0)["boot"], 2)
                got, asks = {}, []
                for n, req in enumerate(({"op": op}, up, {"op": "boot"}, {"op": "detach"}, {**up, "boot": "same"})):
                    asks.append(threading.Thread(target=lambda n=n, req=req: got.update({n: self.r.call({"lab": LAB, "node": 3, **req}, timeout=20)}), daemon=True))
                    asks[-1].start(); time.sleep(0.2)
                early = dict(got)
                os.close(os.open(os.path.join(at, ".index.tmp"), os.O_RDONLY | os.O_NONBLOCK))    # it moves again
                for t in asks:
                    t.join(20)
                self.assertEqual([d["node"] for d in self.r.call({"op": "list"})["devices"]], [3], "the new device was deleted with the old one")
                self.assertEqual([got.get(n, {}).get("ok") for n in range(5)], [True] * 5, got)
                self.assertEqual([got[n].get("boot") for n in (1, 2, 4)], [1, 2, 2], got)    # in the order they were asked
                self.assertEqual(early, {}, "answered before the delete it was asked after")
                d = self.device_dialling(sock); d.sendall(b"the new device"); time.sleep(0.3); d.close()
                self.assertEqual(self.r.read()[0], b"the new device")
                self.assertTrue(self.r.call({"op": "remove", "lab": LAB, "node": 3})["ok"])

    def test_a_moved_text_the_disk_refused_is_whole_when_its_last_page_is_offered_again(self):
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": os.path.join(self.r.tmp, "dev.sock")}, "boot": "new"})
        refused = os.path.join(self.r.root, LAB, "3", "boot-1.log.tmp")
        os.mkdir(refused)
        self.page("m1", 0, b"first ")
        self.assertFalse(self.page("m1", 1, b"second", last=True)["ok"])
        os.rmdir(refused)
        self.assertEqual(self.page("m1", 1, b"second", last=True), {"ok": True, "done": True})
        self.assertEqual(self.r.read()[0], b"first second")

    @unittest.skipIf(os.geteuid() == 0, "root reads it anyway")
    def test_a_moved_text_never_replaces_a_record_that_cannot_be_read(self):
        """Third reader of fault 18: the Python recorder took an unreadable boot file for an empty one and put the moved text in
        its place: what was printed here was gone."""
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": os.path.join(self.r.tmp, "dev.sock")}, "boot": "new"})
        self.assertEqual(self.page("m0", 0, b" here", last=True), {"ok": True, "done": True})
        boot = os.path.join(self.r.root, LAB, "3", "boot-1.log")
        os.chmod(boot, 0o200)
        self.assertFalse(self.page("m1", 0, b"from there", last=True)["ok"])
        os.chmod(boot, 0o600)
        self.assertEqual(self.r.read()[0], b" here")
        self.assertEqual(self.page("m1", 0, b"from there", last=True), {"ok": True, "done": True})     # offered again: taken
        self.assertEqual(self.r.read()[0], b"from there here")

    def test_a_moved_text_whose_record_or_lab_is_deleted_never_brings_it_back(self):
        """Fault 19: what the recorder still held of it (its first pages, or all of it given back by the disk) was written
        into the fresh record when its last page came, and a deleted lab's folder was made again."""
        sock = os.path.join(self.r.tmp, "dev.sock")
        for op in ("clear", "remove", "remove_lab"):
            for given_back in (False, True):
                with self.subTest(op=op, given_back=given_back):
                    mid = f"m-{op}-{given_back}"
                    self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": "new"})["ok"])
                    boot = self.r.read()[1]["boot"]
                    self.assertFalse(self.page(mid, 0, b"old secret ")["done"])
                    if given_back:
                        os.mkdir(os.path.join(self.r.root, LAB, "3", f"boot-{boot}.log.tmp"))
                        self.assertFalse(self.page(mid, 1, b"text", last=True)["ok"])
                    self.assertTrue(self.r.call({"op": op, "lab": LAB, "node": 3})["ok"])
                    self.assertEqual(self.page(mid, 1, b"text", last=True), {"ok": True, "done": True})      # settled: not offered for ever
                    self.assertEqual(self.r.read()[0], b"")
                    if op == "remove_lab":
                        self.assertEqual(self.r.call({"op": "labs"})["labs"], [])

    def test_a_moved_text_that_is_in_the_file_is_not_put_there_again_when_only_its_index_was_refused(self):
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": os.path.join(self.r.tmp, "dev.sock")}, "boot": "new"})
        time.sleep(0.3)
        os.mkdir(os.path.join(self.r.root, LAB, "3", ".index.tmp"))
        self.page("m1", 0, b"once", last=True)
        self.assertEqual(self.page("m1", 0, b"once", last=True), {"ok": True, "done": True})
        self.assertEqual(self.r.read()[0], b"once")

    def test_a_0xff_of_the_device_is_telnet_data_to_every_client_and_a_typed_0xff_stays_data_to_a_telnet_device(self):
        """Review H2: the clients speak telnet (the recorder opens with WILL BINARY), so a data 0xff goes out doubled."""
        sock, port = os.path.join(self.r.tmp, "dev.sock"), free_port()
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})
        dev = self.device_dialling(sock)
        c = socket.create_connection(("127.0.0.1", port)); recv_for(c, 0.3)
        dev.sendall(b"A\xff\xfaB")                                         # serial noise: not a telnet command
        self.assertTrue(recv_for(c, 1.0).endswith(b"A\xff\xff\xfaB"))
        c.sendall(REPLAY)
        self.assertTrue(recv_for(c, 1.0).endswith(b"A\xff\xff\xfaB"))       # the boot so far: the same
        l = socket.socket(); l.bind(("127.0.0.1", 0)); l.listen(1); l.settimeout(5)
        port2 = free_port()
        self.r.call({"op": "attach", "lab": LAB, "node": 4, "upstream": {"connect": ["127.0.0.1", l.getsockname()[1]]}, "serve": port2, "boot": "new"})
        d2, _ = l.accept()
        c2 = socket.create_connection(("127.0.0.1", port2)); recv_for(c2, 0.3)
        c2.sendall(b"x\xff\xffy")                                           # a typed 0xff, as telnet sends it
        d2.settimeout(2)
        self.assertEqual(d2.recv(2), NOP)                                   # the wake-up no-op comes first
        got = b""
        while len(got) < 4:
            got += d2.recv(100)
        self.assertEqual(got, b"x\xff\xffy")                                # still data on the device's telnet console
        for x in (dev, c, l, d2, c2):
            x.close()

    def test_a_listen_path_given_twice_belongs_to_the_newer_attachment(self):
        """Review M2: detaching the older one must never remove the newer one's socket."""
        sock = os.path.join(self.r.tmp, "dev.sock")
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": "new"})
        self.r.call({"op": "attach", "lab": LAB, "node": 4, "upstream": {"listen": sock}, "boot": "new"})
        self.r.call({"op": "detach", "lab": LAB, "node": 3})
        self.assertTrue(os.path.exists(sock))
        d = self.device_dialling(sock); d.sendall(b"four"); time.sleep(0.3)
        self.assertEqual(self.r.read(node=4)[0], b"four")
        self.assertEqual([x["node"] for x in self.r.call({"op": "list"})["devices"]], [4])
        d.close()

    def test_a_listen_path_a_device_is_connected_on_is_never_taken_over(self):
        """The lead's rule on review M2: the newer attach wins only over an attachment nothing is connected to. A running
        device was handed its console already connected and cannot dial again: its path is refused to anyone else."""
        sock, port = os.path.join(self.r.tmp, "dev.sock"), free_port()
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})
        dev = self.device_dialling(sock)
        c = socket.create_connection(("127.0.0.1", port)); recv_for(c, 0.3)
        r = self.r.call({"op": "attach", "lab": LAB, "node": 4, "upstream": {"listen": sock}, "boot": "new"})
        self.assertFalse(r.get("ok"), r)
        self.assertIn("in use by a running device", r.get("error", ""))
        dev.sendall(b"still here"); time.sleep(0.3)
        self.assertTrue(recv_for(c, 1.0).endswith(b"still here"))            # the running device's console was not touched
        self.assertEqual([x["node"] for x in self.r.call({"op": "list"})["devices"]], [3])
        for x in (dev, c):
            x.close()

    def test_a_moved_text_longer_than_two_boots_is_taken_with_its_start_and_its_newest_bytes(self):
        """Review L5: the import finishes (it was offered again for ever)."""
        r = Recorder(self.KIND, env={"TWINAX_CONSOLE_BOOT_MAX": str(64 << 10)})
        self.addCleanup(lambda: (r.stop(), shutil.rmtree(r.tmp, ignore_errors=True)))
        sock = os.path.join(r.tmp, "dev.sock")
        r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": "new"})
        pages = [bytes([65 + i]) * (64 << 10) for i in range(5)]                # 320 KiB into a 64 KiB bound
        for i, p in enumerate(pages):
            res = r.call({"op": "import", "id": "big", "lab": LAB, "node": 3, "seq": i, "last": i == 4, "data": base64.b64encode(p).decode()})
            self.assertEqual(res.get("seq", i), i)
        self.assertTrue(res["done"])
        self.assertGreater(res["truncated"], 0)
        data = r.read(limit=4 << 20)[0]
        self.assertTrue(data.startswith(b"A" * 1000) and data.endswith(b"E" * 1000))
        self.assertLessEqual(len(data), (128 << 10) + 200)

    def test_a_large_paste_into_a_device_that_reads_slowly_arrives_whole(self):
        """Typed bytes are never cut (found 2026-11-26: past 64 KiB waiting for the device, the rest was dropped without a
        word: the end of a pasted configuration). The client is made to wait instead."""
        sock, port = os.path.join(self.r.tmp, "dev.sock"), free_port()
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})
        dev = self.device_dialling(sock)
        c = socket.create_connection(("127.0.0.1", port)); recv_for(c, 0.3)
        paste = bytes(range(32, 127)) * 22000                              # about 2 MB of text: more than every buffer on the way
        sender = threading.Thread(target=lambda: c.sendall(paste), daemon=True)
        sender.start()
        time.sleep(1.0)                                                    # the device takes nothing for a while
        got, end = bytearray(), time.time() + 30
        dev.settimeout(2)
        while len(got) < len(paste) and time.time() < end:
            try:
                d = dev.recv(4096)                                         # and then reads in small pieces
            except socket.timeout:
                break
            if not d:
                break
            got += d
        self.assertEqual(len(got), len(paste))
        self.assertEqual(bytes(got), paste)
        sender.join(5)
        self.assertEqual(self.r.call({"op": "ping"})["ok"], True)          # and the recorder answered all along
        for x in (dev, c):
            x.close()

    def test_a_client_that_does_not_read_never_holds_back_the_device_or_the_other_clients(self):
        sock, port = os.path.join(self.r.tmp, "dev.sock"), free_port()
        self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})
        dev = self.device_dialling(sock)
        stuck = socket.create_connection(("127.0.0.1", port))                              # never reads
        stuck.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        good = socket.create_connection(("127.0.0.1", port))
        time.sleep(0.1)
        burst, t0 = b"x" * 65536, time.time()
        dev.settimeout(5)
        got = 0
        good.settimeout(0.01)
        for _ in range(48):                                                                 # 3 MB: far more than one client's queue
            dev.sendall(burst)
            try:
                got += len(good.recv(1 << 20))
            except socket.timeout:
                pass
        got += len(clean(recv_for(good, 2.0)))
        self.assertLess(time.time() - t0, 6, "the device was held back")
        self.assertGreater(got, 2 << 20, "the reading client was held back")
        self.assertGreaterEqual(self.r.read(limit=1)[1]["info"][-1]["bytes"], 48 * 65536)
        for s in (dev, stuck, good):
            s.close()


class Bound(unittest.TestCase):
    """The size bound of one boot, the same for both recorders."""
    def check(self, kind):
        r = Recorder(kind, env={"TWINAX_CONSOLE_BOOT_MAX": str(256 << 10)})
        self.addCleanup(lambda: (r.stop(), shutil.rmtree(r.tmp, ignore_errors=True)))
        sock = os.path.join(r.tmp, "dev.sock")
        r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": "new"})
        d = socket.socket(socket.AF_UNIX)
        for _ in range(100):
            try:
                d.connect(sock); break
            except OSError:
                time.sleep(0.02)
        d.sendall(b"HEAD-OF-BOOT\r\n")
        for i in range(40):
            d.sendall((b"%04d" % i) * 8192)                                # 40 x 32 KiB = 1.25 MiB into a 256 KiB bound
            time.sleep(0.005)
        d.sendall(b"\r\nLAST-LINE")
        time.sleep(0.6)
        data, info = r.read(limit=4 << 20)
        printed = 14 + 40 * 32768 + 11
        self.assertLessEqual(len(data), (256 << 10) + 200)
        self.assertTrue(data.startswith(b"HEAD-OF-BOOT\r\n"))
        self.assertTrue(data.endswith(b"\r\nLAST-LINE"))
        self.assertEqual(data.count(b"middle of this boot dropped"), 1)
        b = info["info"][-1]
        self.assertEqual(b["bytes"], printed)
        self.assertGreater(b["dropped"], printed - (256 << 10) - 200)
        d.close()

    def test_python(self):
        self.check("python")

    @unittest.skipUnless(HAVE_NATIVE, "the native recorder is not built")
    def test_native(self):
        self.check("native")


class PythonRecorder(Both, unittest.TestCase):
    KIND = "python"


@unittest.skipUnless(HAVE_NATIVE, "the native recorder is not built (cargo build in twinax/native/console)")
class NativeRecorder(Both, unittest.TestCase):
    KIND = "native"


class Manager(Recorder):
    """The native recorder under a service manager played by the test: what the recorder parks (FDSTORE=1) is kept here and
    handed back at every start as descriptors 3, 4, 5... with their names, exactly as systemd does: two entries may carry
    one name (a new one never replaces an old one), and removing by name removes every entry of that name."""
    def __init__(self, env=None):
        self.kind, self.tmp, self.p, self.store = "native", tempfile.mkdtemp(), None, []          # [(name, fd)] in the order stored
        self.root, self.ctl = os.path.join(self.tmp, "rec"), os.path.join(self.tmp, "ctl.sock")
        self.note = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.note.bind(os.path.join(self.tmp, "notify"))
        self.note.settimeout(0.05)
        self.env = {**os.environ, "TWINAX_CONSOLE_ROOT": self.root, "TWINAX_CONSOLE_CTL": self.ctl, "NOTIFY_SOCKET": os.path.join(self.tmp, "notify"), **(env or {})}
        self.start()

    @staticmethod
    def polled(fd):
        p = select.poll(); p.register(fd, 0)
        return [e for _, e in p.poll(0)]

    def drain(self):
        while True:
            try:
                msg, fds, _, _ = socket.recv_fds(self.note, 4096, 8)
            except socket.timeout:
                return
            fields = dict(l.split("=", 1) for l in msg.decode().split("\n") if "=" in l)
            if fields.get("FDSTORE") == "1":
                for fd in fds:
                    self.store.append((fields["FDNAME"], fd))
            elif fields.get("FDSTOREREMOVE") == "1":
                for name, fd in self.store:
                    if name == fields["FDNAME"]:
                        os.close(fd)
                self.store = [(n, fd) for n, fd in self.store if n != fields["FDNAME"]]

    def start(self):
        hung = {fd for _, fd in self.store if any(e & (select.POLLHUP | select.POLLERR) for e in self.polled(fd))}
        for fd in hung:                                                   # systemd drops one that hung up (no FDPOLL=0)
            os.close(fd)
        self.store = [(n, fd) for n, fd in self.store if fd not in hung]
        names = [n for n, _ in self.store]
        fds = [fd for _, fd in self.store]

        def place():
            top = max(fds + [2]) + 1
            moved = [os.dup2(fd, top + i) for i, fd in enumerate(fds)]
            for i, fd in enumerate(moved):
                os.dup2(fd, 3 + i)
            os.closerange(3 + len(fds), top + len(fds) + 1)
        env = {**self.env, "LISTEN_FDS": str(len(fds)), "LISTEN_FDNAMES": ":".join(names), "NC": NATIVE}
        self.p = subprocess.Popen(["/bin/sh", "-c", 'LISTEN_PID=$$ exec "$NC"'], env=env, preexec_fn=place if fds else None, close_fds=not fds,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(300):
            if self.call({"op": "ping"}):
                self.drain()
                return
            time.sleep(0.01)
        self.reap()
        raise AssertionError("the native recorder did not come back")

    def kill(self):
        self.drain()
        self.p.kill(); self.p.wait()                                      # a crash: nothing is closed politely

    def close(self):
        self.stop()
        self.note.close()
        for _, fd in self.store:
            os.close(fd)
        shutil.rmtree(self.tmp, ignore_errors=True)


@unittest.skipUnless(HAVE_NATIVE, "the native recorder is not built")
class ContainerTerminal(unittest.TestCase):
    """A container's console is a terminal its runtime makes and hands to whoever listens on its console socket (runc,
    crun). The recorder is that listener: it holds the terminal itself, nothing stands between it and the container."""

    def hand_over(self, sock):
        import pty
        master, slave = pty.openpty()
        s = socket.socket(socket.AF_UNIX)
        for _ in range(100):
            try:
                s.connect(sock); break
            except OSError:
                time.sleep(0.02)
        socket.send_fds(s, [b"/dev/ptmx"], [master])                    # what a runtime sends: the master side, with a name
        s.close(); os.close(master)
        return slave

    def test_the_handed_terminal_is_the_device_served_recorded_and_kept_through_a_kill(self):
        r = Manager()
        self.addCleanup(r.close)
        sock, port = os.path.join(r.tmp, "console.sock"), free_port()
        self.assertTrue(r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock, "pty": True}, "serve": port, "boot": "new"})["ok"])
        slave = self.hand_over(sock); name = os.ttyname(slave)
        c = socket.create_connection(("127.0.0.1", port)); recv_for(c, 0.3)
        os.write(slave, b"/ # ")
        self.assertTrue(clean(recv_for(c, 1.0, until=b"/ # ")).endswith(b"/ # "))
        c.sendall(b"ls\r")
        got = b""
        end = time.time() + 2
        while b"ls" not in got and time.time() < end:
            if select.select([slave], [], [], 0.2)[0]:
                got += os.read(slave, 100)
        self.assertIn(b"ls", got)                                       # typed keys reach the program on the terminal
        d = [x for x in r.call({"op": "list"})["devices"] if x["node"] == 3][0]
        self.assertTrue(d["connected"])
        r.kill()                                                        # the recorder dies: the terminal is parked, the container never notices
        os.write(slave, b"printed-while-it-was-dead ")
        r.start()
        os.write(slave, b"after")
        self.assertIn(b"printed-while-it-was-dead after", clean(recv_for(c, 2.0, until=b"after")))
        self.assertIn(b"printed-while-it-was-dead after", r.read()[0].replace(b"\r", b""))
        # nothing inside holds its console for a moment (a container's systemd at boot, cEOS 12-11): not its end, the recorder
        # holds the terminal's other side (also after the kill above: pty_of again on the parked terminal)
        os.close(slave)
        time.sleep(0.5)
        self.assertTrue([x for x in r.call({"op": "list"})["devices"] if x["node"] == 3][0]["connected"])
        # and a recorder restarted at that very moment has it back, twice in a row (Duet A-401: the terminal had hung up, the
        # service manager had dropped it, and the console was dead until the container's next start)
        for n in range(2):
            r.kill(); r.start()
            self.assertTrue([x for x in r.call({"op": "list"})["devices"] if x["node"] == 3][0]["connected"])
            slave = os.open(name, os.O_RDWR | os.O_NOCTTY); os.write(slave, b"back-%d" % n)
            self.assertIn(b"back-%d" % n, clean(recv_for(c, 2.0, until=b"back-%d" % n)))
            os.close(slave)
        # its end is said by the agent: detach before a stop, or on its pass for a device that ended alone
        self.assertTrue(r.call({"op": "detach", "lab": LAB, "node": 3, "end": True})["ok"])
        self.assertFalse([x for x in r.call({"op": "list"})["devices"] if x["node"] == 3 and x.get("connected")])
        r.drain()
        self.assertEqual([n for n, _ in r.store if n[:2] in ("D_", "T_")], [])                     # nothing of it is kept
        with self.assertRaises(OSError):
            os.close(os.open(name, os.O_RDWR | os.O_NOCTTY))
        c.close()


@unittest.skipUnless(HAVE_NATIVE, "the native recorder is not built")
class NothingIsLostWhenTheRecorderIsStopped(unittest.TestCase):
    """A service manager that forgets a stopped unit's descriptors (systemd before 254): the holder keeps a second copy."""

    def holder(self, path):
        h = subprocess.Popen([NATIVE, "hold"], env={**os.environ, "TWINAX_CONSOLE_HOLD": path, "NOTIFY_SOCKET": ""}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (h.kill(), h.wait()))
        for _ in range(200):
            if os.path.exists(path):
                return h
            time.sleep(0.01)
        raise AssertionError("the holder did not come up")

    def stopped(self, r):
        """`systemctl stop` on such a machine: the recorder ends cleanly and the manager closes everything it held for it."""
        r.stop()
        r.drain()
        for _, fd in r.store:
            os.close(fd)
        r.store = []

    def test_a_stop_the_kernel_gives_to_another_of_its_threads_ends_it_at_once(self):
        """Open-points A12: the main loop checked its stop flag, then slept in epoll with no timer; a SIGTERM taken by the
        writer thread (any thread may get a process signal) or landing between the two waited for the next console event,
        and the service manager killed it after 10 s, unsaved. Sent here to a thread that is not the main one (tgkill)."""
        import ctypes
        r = Recorder("native")
        self.addCleanup(lambda: (r.reap(), shutil.rmtree(r.tmp, ignore_errors=True)))
        others = [int(t) for t in os.listdir(f"/proc/{r.p.pid}/task") if int(t) != r.p.pid]
        self.assertTrue(others, "the recorder has a thread besides its main one")
        self.assertEqual(ctypes.CDLL(None, use_errno=True).syscall(234, r.p.pid, min(others), signal.SIGTERM), 0)   # tgkill
        self.assertEqual(r.p.wait(timeout=3), 0)

    def test_a_wake_rung_without_a_stop_leaves_the_recorder_idle(self):
        """Review of A12, item 2: the stop's eventfd rung with no STOP set (a forked child signalled before its exec shares the
        handler and the fd) was never read, so the loop spun at a full CPU (0.99 s a second measured); now it is emptied."""
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        r = Recorder("native")
        self.addCleanup(lambda: (r.stop(), shutil.rmtree(r.tmp, ignore_errors=True)))
        def kind(n):
            with contextlib.suppress(FileNotFoundError):                            # closed since the list was read
                return os.readlink(f"/proc/{r.p.pid}/fd/{n}")
        fds = [int(n) for n in os.listdir(f"/proc/{r.p.pid}/fd") if kind(n) == "anon_inode:[eventfd]"]
        self.assertTrue(fds)
        pidfd = libc.syscall(434, r.p.pid, 0)                                      # pidfd_open
        self.addCleanup(os.close, pidfd)
        for n in fds:
            mine = libc.syscall(438, pidfd, n, 0)                                  # pidfd_getfd: its eventfd, here
            self.assertGreaterEqual(mine, 0, os.strerror(ctypes.get_errno()))
            os.write(mine, (1).to_bytes(8, "little")); os.close(mine)
        def cpu():
            f = open(f"/proc/{r.p.pid}/stat").read().rsplit(")", 1)[1].split()
            return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")
        time.sleep(0.1); was = cpu(); time.sleep(1)
        self.assertLess(cpu() - was, 0.2)
        self.assertIsNone(r.p.poll())
        self.assertEqual(r.call({"op": "ping"}) is not None, True)

    def test_a_stop_and_a_later_start_keep_the_device_its_open_console_and_every_byte(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        hold = os.path.join(tmp, "hold.sock")
        h = self.holder(hold)
        r = Manager(env={"TWINAX_CONSOLE_HOLD": hold})
        self.addCleanup(r.close)
        sock, port = os.path.join(r.tmp, "dev.sock"), free_port()
        self.assertTrue(r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})["ok"])
        dev = socket.socket(socket.AF_UNIX); dev.connect(sock)
        console = socket.create_connection(("127.0.0.1", port))
        time.sleep(0.3)
        dev.sendall(b"before ")
        self.assertEqual(clean(recv_for(console, 1.0, until=b"before ")), b"before ")
        self.stopped(r)
        dev.sendall(b"while-it-was-stopped ")                             # the device goes on; nobody reads yet
        console.sendall(b"k")                                             # and the user types
        r.start()                                                         # nothing handed back by the manager
        dev.sendall(b"after")
        self.assertEqual(clean(recv_for(console, 2.0, until=b"after")), b"while-it-was-stopped after")   # the same open console
        dev.settimeout(2.0)
        self.assertEqual(dev.recv(10), b"k")
        data, info = r.read()
        self.assertEqual((data, info["boots"]), (b"before while-it-was-stopped after", [1]))              # one boot, every byte
        r.drain()
        self.assertEqual(sorted(n[0] for n, _ in r.store), ["C", "C", "D", "L", "P", "Q", "S"])          # and back with the manager
        # a holder that died and came back empty is given everything again, with nothing being parked at that moment
        h.kill(); h.wait()
        os.unlink(hold)
        self.holder(hold)
        time.sleep(1.6)
        self.stopped(r)
        dev.sendall(b" twice")
        r.start()
        self.assertEqual(clean(recv_for(console, 2.0, until=b"twice")), b" twice")
        self.assertEqual(r.read()[0], b"before while-it-was-stopped after twice")
        for s_ in (dev, console):
            s_.close()

    def test_without_a_holder_a_recorder_that_is_told_of_one_still_runs(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        r = Manager(env={"TWINAX_CONSOLE_HOLD": os.path.join(tmp, "nobody.sock")})
        self.addCleanup(r.close)
        sock = os.path.join(r.tmp, "dev.sock")
        self.assertTrue(r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": "new"})["ok"])
        dev = socket.socket(socket.AF_UNIX); dev.connect(sock); dev.sendall(b"recorded"); time.sleep(0.3)
        self.assertEqual(r.read()[0], b"recorded")
        dev.close()


@unittest.skipUnless(HAVE_NATIVE, "the native recorder is not built")
class NothingIsLostWhenTheRecorderDies(unittest.TestCase):
    def test_killed_and_started_again_with_the_device_and_an_open_console_untouched(self):
        r = Manager()
        self.addCleanup(r.close)
        sock, port = os.path.join(r.tmp, "dev.sock"), free_port()
        self.assertTrue(r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})["ok"])
        dev = socket.socket(socket.AF_UNIX); dev.connect(sock)
        console = socket.create_connection(("127.0.0.1", port))
        time.sleep(0.2)
        dev.sendall(b"before ")
        self.assertEqual(clean(recv_for(console, 1.0, until=b"before ")), b"before ")
        r.drain()
        # parked: the control socket and the open console, the device's connection, both listeners, both ends of its pipe
        self.assertEqual(sorted(n[0] for n, _ in r.store), ["C", "C", "D", "L", "P", "Q", "S"])
        r.kill()
        dev.sendall(b"while-it-was-dead ")                                # the device goes on; nobody reads yet
        console.sendall(b"k")                                             # and the user types
        r.start()
        dev.sendall(b"after")
        self.assertEqual(clean(recv_for(console, 2.0, until=b"after")), b"while-it-was-dead after")      # the same open console, nothing missing
        dev.settimeout(2.0)
        self.assertEqual(dev.recv(10), b"k")                              # typed while it was dead: delivered
        data, info = r.read()
        self.assertEqual((data, info["boots"]), (b"before while-it-was-dead after", [1]))                # one boot, every byte
        d = [x for x in r.call({"op": "list"})["devices"] if x["node"] == 3][0]
        self.assertEqual((d["connected"], d["clients"], d["serve"]), (True, 1, port))
        for s in (dev, console):
            s.close()

    def test_every_open_console_stays_open_through_kill_after_kill(self):
        # Found live 2026-11-24 (tools/prove-recorder.py): with two consoles open, one of them closed at the second or third kill.
        r = Manager()
        self.addCleanup(r.close)
        sock, port = os.path.join(r.tmp, "dev.sock"), free_port()
        self.assertTrue(r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})["ok"])
        dev = socket.socket(socket.AF_UNIX); dev.connect(sock)
        consoles = [socket.create_connection(("127.0.0.1", port)) for _ in range(4)]
        silent = consoles.pop()                                           # one of them never reads
        time.sleep(0.2)
        for i in range(7):
            mark = b"<mark %d>" % i
            dev.sendall(mark)
            for n, c in enumerate(consoles):
                self.assertIn(mark, clean(recv_for(c, 2.0, until=mark)), f"console {n} missed what the device printed after kill {i}")
            r.drain()
            self.assertEqual(sorted(n[0] for n, _ in r.store).count("C"), 5, f"after kill {i}")      # the control socket and the four consoles
            r.kill()
            r.start()
        d = [x for x in r.call({"op": "list"})["devices"] if x["node"] == 3][0]
        self.assertEqual((d["connected"], d["clients"]), (True, 4))
        silent.settimeout(1.0)
        got = b""
        try:
            while b"<mark 6>" not in got:
                chunk = silent.recv(65536)
                self.assertNotEqual(chunk, b"", "the console that had not read yet was closed")
                got += chunk
        except socket.timeout:
            self.fail("the console that had not read yet lost what waited for it")
        for s in consoles + [silent, dev]:
            s.close()

    def test_a_device_that_never_stops_printing_while_the_recorder_is_killed_again_and_again_is_recorded_exactly(self):
        import random, threading
        r = Manager(env={"TWINAX_CONSOLE_BOOT_MAX": str(64 << 20), "TWINAX_CONSOLE_DEVICE_MAX": str(256 << 20)})
        self.addCleanup(r.close)
        sock, port = os.path.join(r.tmp, "dev.sock"), free_port()
        self.assertTrue(r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})["ok"])
        dev = socket.socket(socket.AF_UNIX); dev.connect(sock)
        lazy = socket.create_connection(("127.0.0.1", port))             # a viewer that never reads
        busy = socket.create_connection(("127.0.0.1", port))             # and one that does
        lines, done = 120000, threading.Event()
        want = b"".join(b"%08d the quick brown fox jumps over the lazy dog\r\n" % i for i in range(lines))

        def device():
            step = 54 * 400
            for i in range(0, len(want), step):
                dev.sendall(want[i:i + step])                             # about 2 MB/s, as a device flooding its console
                time.sleep(0.01)
            done.set()

        def reader():
            busy.settimeout(0.2)
            while not done.is_set():
                try:
                    busy.recv(1 << 20)
                except (socket.timeout, OSError):
                    pass
        threading.Thread(target=device, daemon=True).start()
        threading.Thread(target=reader, daemon=True).start()
        rnd, kills = random.Random(7), 0
        while not done.is_set():
            time.sleep(rnd.uniform(0.05, 0.35))
            r.kill()
            kills += 1
            time.sleep(rnd.uniform(0.0, 0.08))                            # dead for a moment: the device prints into the socket
            r.start()
        self.assertGreaterEqual(kills, 8)
        time.sleep(0.5)
        got, offset = bytearray(), 0
        while True:
            data, info = r.read(offset=offset, limit=4 << 20)
            if not data:
                break
            got += data
            offset = info["next"]
        self.assertEqual(len(got), len(want), f"{len(want) - len(got)} bytes missing after {kills} kills")
        self.assertEqual(bytes(got), want)                               # not one byte lost, doubled or out of place
        self.assertEqual(info["boots"], [1])
        for s in (dev, lazy, busy):
            s.close()

    def test_a_device_that_talks_on_its_standard_streams_is_given_the_recorder_as_its_terminal(self):
        r = Recorder("native")
        self.addCleanup(lambda: (r.stop(), shutil.rmtree(r.tmp, ignore_errors=True)))
        sock, port = os.path.join(r.tmp, "dev.sock"), free_port()
        self.assertTrue(r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})["ok"])
        # the device: prints a banner on stdout, an error on stderr, then answers each line it reads on stdin
        dev = subprocess.Popen([NATIVE, "exec-with", sock, "--stdio", "--", "/bin/sh", "-c",
                                'printf "banner\r\n"; printf "an error\r\n" >&2; while read l; do printf "got:%s\r\n" "$l"; [ "$l" = bye ] && exit 7; done'])
        console = socket.create_connection(("127.0.0.1", port))
        self.assertIn(b"an error", clean(recv_for(console, 2.0, until=b"an error")))
        console.sendall(b"hello\n")
        self.assertIn(b"got:hello", clean(recv_for(console, 2.0, until=b"got:hello")))
        console.sendall(b"bye\n")
        self.assertEqual(dev.wait(5), 7)                                   # the device itself ran under the launcher's pid: its exit status is the unit's
        time.sleep(0.2)
        data, info = r.read()
        self.assertEqual(data, b"banner\r\nan error\r\ngot:hello\r\ngot:bye\r\n")     # from its first byte, both streams, in order
        console.close()

    def test_a_device_started_through_the_recorders_launcher_is_wired_before_it_exists(self):
        r = Recorder("native")
        self.addCleanup(lambda: (r.stop(), shutil.rmtree(r.tmp, ignore_errors=True)))
        sock = os.path.join(r.tmp, "dev.sock")
        self.assertTrue(r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": "new"})["ok"])
        p = subprocess.run([NATIVE, "exec-with", sock, "--", "/bin/sh", "-c", "printf 'first byte and the rest' >&{fd}; echo $PPID"],
                           capture_output=True, text=True, timeout=10)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotEqual(int(p.stdout.strip()), r.p.pid)              # the recorder is not the device's parent
        time.sleep(0.2)
        self.assertEqual(r.read()[0], b"first byte and the rest")
        self.assertEqual(subprocess.run([NATIVE, "exec-with", os.path.join(r.tmp, "nobody.sock"), "--", "true"], capture_output=True, timeout=10).returncode, 111)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAVE_NATIVE, "no native recorder built here")
class ARecordThatCannotBeWritten(unittest.TestCase):
    """The recorder's disk is full while a device prints. The console must go on at the device's own speed and the record
    must say what it could not keep. With a real full disk (member-mac, 2026-11-27) a device printing in small pieces stood
    still instead: the pipe to the writer fills by pieces, not by bytes, and "less than half full" then never ended."""
    LIMIT, KIND = 256 << 10, "native"

    def setUp(self):
        import resource
        def limited():                                   # no file of this process may grow past LIMIT: a write beyond it fails,
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)    # as on a full disk (the signal that comes with it is not taken)
            resource.setrlimit(resource.RLIMIT_FSIZE, (self.LIMIT, self.LIMIT))
        self.r = Recorder.__new__(Recorder)
        self.r.kind, self.r.tmp = self.KIND, tempfile.mkdtemp()
        self.r.root, self.r.ctl = os.path.join(self.r.tmp, "rec"), os.path.join(self.r.tmp, "ctl.sock")
        self.r.env = {**os.environ, "TWINAX_CONSOLE_ROOT": self.r.root, "TWINAX_CONSOLE_CTL": self.r.ctl}
        self.r.env.pop("NOTIFY_SOCKET", None)
        self.r.start(preexec_fn=limited)

    def tearDown(self):
        self.r.stop()
        shutil.rmtree(self.r.tmp, ignore_errors=True)

    def test_the_device_is_never_held_back_and_the_loss_is_counted(self):
        sock, port = os.path.join(self.r.tmp, "dev.sock"), free_port()
        self.assertTrue(self.r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "tag": "t", "boot": "new"})["ok"])
        dev = socket.socket(socket.AF_UNIX)
        for _ in range(200):
            try:
                dev.connect(sock); break
            except OSError:
                time.sleep(0.01)
        view = socket.create_connection(("127.0.0.1", port))
        total, got, done = 20000, [0], threading.Event()
        def read():
            view.settimeout(0.2)
            buf = b""
            while not done.is_set():
                try:
                    d = view.recv(1 << 16)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not d:
                    break
                buf += d
                *lines, buf = buf.split(b"\n")
                got[0] += sum(1 for l in lines if b"line " in l)
        threading.Thread(target=read, daemon=True).start()
        def write():                                     # 20 000 lines of 72 bytes, one piece each: 1.4 MB, five times the limit
            try:
                for n in range(total):
                    dev.sendall(b"line %08d the device prints and prints and prints and prints and prints\r\n" % n)
            except OSError:
                pass
        t = threading.Thread(target=write, daemon=True)
        t0 = time.time()
        t.start()
        t.join(timeout=15)
        self.assertFalse(t.is_alive(), f"the device was held back: a viewer had {got[0]} of {total} lines after 15 s")
        end = time.time() + 5
        while got[0] < total and time.time() < end:
            time.sleep(0.05)
        done.set()
        self.assertEqual(got[0], total)                                              # every line reached the open console
        self.assertLess(time.time() - t0, 15)
        self.assertIsNotNone(self.r.call({"op": "ping"}))                            # and the recorder is still there
        data, r = self.r.read()
        info = r["info"][-1]
        self.assertGreater(info.get("lost") or 0, 500 << 10)                         # what could not be kept is counted, not hidden
        self.assertLessEqual(len(data), self.LIMIT + 4096)
        self.assertTrue(data.startswith(b"line 00000000"))                           # the start of the boot is what was kept
        dev.close(); view.close()


class ARecordThatCannotBeWrittenPython(ARecordThatCannotBeWritten):
    """The Python recorder, the same test: the two must behave alike."""
    KIND = "python"


@unittest.skipUnless(HAVE_NATIVE, "the native recorder is not built")
class StateFiles(unittest.TestCase):
    """Audit round 3 (REC-N1 to REC-N8): the recorder's own small files. A FIFO in a file's place is a disk that stands still
    (its open waits), a folder in its place is a disk that refuses."""

    def manager(self):
        r = Manager()
        self.addCleanup(r.close)
        return r

    def recorder(self):
        r = Recorder("native")
        self.addCleanup(lambda: (r.stop(signal.SIGKILL), shutil.rmtree(r.tmp, ignore_errors=True)))
        return r

    def attach(self, r, node=3, boot="new", **kw):
        sock = os.path.join(r.tmp, f"dev{node}.sock")
        a = r.call({"op": "attach", "lab": LAB, "node": node, "upstream": {"listen": sock}, "boot": boot, **kw})
        self.assertTrue((a or {}).get("ok"), a)
        return sock

    def dial(self, sock):
        d = socket.socket(socket.AF_UNIX)
        d.connect(sock)
        self.addCleanup(d.close)
        return d

    def until(self, check, seconds, msg):
        end = time.time() + seconds
        while not check():
            self.assertLess(time.time(), end, msg)
            time.sleep(0.02)

    def path(self, r, name="index.json", node=3):
        return os.path.join(r.root, LAB, str(node), name)

    def test_an_index_the_disk_holds_back_holds_no_console_and_no_answer_and_no_boot_is_forgotten(self):
        r = self.manager()
        port = free_port()
        self.attach(r)
        dev = self.dial(self.attach(r, 4, serve=port))
        console = socket.create_connection(("127.0.0.1", port)); self.addCleanup(console.close)
        self.until(lambda: os.path.exists(self.path(r)), 5, "its first index was never written")
        time.sleep(0.3)
        os.mkfifo(self.path(r, ".index.tmp"))
        self.assertEqual(r.call({"op": "boot", "lab": LAB, "node": 3}, timeout=2.0), {"ok": True, "boot": 2})
        self.assertEqual((r.call({"op": "boot", "lab": LAB, "node": 3}, timeout=2.0) or {}).get("boot"), 3)
        dev.sendall(b"still here")
        self.assertIn(b"still here", clean(recv_for(console, 2.0, until=b"still here")))      # another device's console goes on
        self.attach(r, boot="same")                                                          # let go and taken again meanwhile
        self.assertEqual(r.read()[1]["boots"], [1, 2, 3])
        self.assertGreaterEqual(r.call({"op": "ping"})["unsaved"], 1)
        r.kill()                                                                             # and the recorder dies before it was written
        with open(self.path(r)) as f:
            self.assertEqual([b["n"] for b in json.load(f)["boots"]], [1])
        r.start()
        self.assertEqual(r.read()[1]["boots"], [1, 2, 3])                                    # none forgotten, none emptied by a later one
        self.assertEqual(r.call({"op": "boot", "lab": LAB, "node": 3})["boot"], 4)
        os.close(os.open(self.path(r, ".index.tmp"), os.O_RDONLY | os.O_NONBLOCK))           # that save fails now; the disk is well again

        def whole():
            with open(self.path(r)) as f:
                return [b["n"] for b in json.load(f)["boots"]] == [1, 2, 3, 4]
        self.until(whole, 10, "the newest index was never written")

    def test_a_disk_that_refuses_the_list_of_devices_costs_no_console_at_the_next_restart(self):
        r = self.manager()
        refused = os.path.join(r.root, "attached.json.tmp")
        os.makedirs(refused)
        dev = self.dial(self.attach(r))
        other = "9858adcd-0000-4000-8000-000000000002"
        r.call({"op": "record", "lab": other, "on": False})
        dev.sendall(b"one "); time.sleep(0.2)
        for _ in range(2):                                                                   # also when it dies twice in that state
            r.kill()
            self.assertFalse(os.path.exists(os.path.join(r.root, "attached.json")))
            r.start()
            self.assertEqual([(x["node"], x["connected"]) for x in r.call({"op": "list"})["devices"]], [(3, True)])
        self.assertEqual(r.call({"op": "ping"})["save_failed"], [os.path.join(r.root, "attached.json")])
        dev.sendall(b"two"); time.sleep(0.2)
        self.assertEqual(r.read()[0], b"one two")
        os.rmdir(refused)                                                                    # room again: written without being asked
        self.until(lambda: not r.call({"op": "ping"})["save_failed"], 8, "never saved again")
        with open(os.path.join(r.root, "attached.json")) as f:
            self.assertEqual([x["node"] for x in json.load(f)], [3])
        with open(os.path.join(r.root, "off-labs.json")) as f:
            self.assertEqual(json.load(f), [other])
        r.drain()
        self.assertNotIn("STATE", [n for n, _ in r.store])

    def test_a_kept_connection_the_list_does_not_name_is_held_for_its_device_never_closed(self):
        r = self.manager()
        dev = self.dial(self.attach(r)); time.sleep(0.2)
        r.kill()
        os.unlink(os.path.join(r.root, "attached.json"))
        r.start()
        dev.settimeout(0.5)
        with self.assertRaises(socket.timeout):                                              # open: an end would read as b""
            dev.recv(1)
        self.attach(r, boot="same")
        dev.sendall(b"goes on"); time.sleep(0.2)
        self.assertEqual(r.read()[0], b"goes on")
        self.assertTrue(r.call({"op": "detach", "lab": LAB, "node": 3})["ok"])
        r.drain()
        self.assertEqual([n for n, _ in r.store if n != "CTL"], [])                          # let go: nothing stays parked

    def unnamed(self):
        """A recorder that came back holding a device connection its list does not name. -> (recorder, the device's end)"""
        r = self.manager()
        dev = self.dial(self.attach(r)); time.sleep(0.2)
        r.kill()
        os.unlink(os.path.join(r.root, "attached.json"))
        r.start()
        return r, dev

    def test_a_kept_connection_of_the_run_before_never_prints_into_a_new_boot(self):
        """Fault 23: an attach for a new boot took the held connection of the run before, and its text opened that boot."""
        r, dev = self.unnamed()
        dev.sendall(b"the run before")
        self.attach(r, boot="new"); time.sleep(0.3)
        data, info = r.read()
        self.assertEqual((data, info["boot"]), (b"", 2))
        r.drain()                                                                            # the service manager lets go of its copy
        dev.settimeout(1)
        with self.assertRaises(ConnectionError):                                             # let go (its text was never read)
            dev.recv(1)
        new = self.dial(os.path.join(r.tmp, "dev3.sock")); new.sendall(b"this run"); time.sleep(0.3)
        self.assertEqual(r.read()[0], b"this run")

    def test_a_kept_connection_nobody_claims_is_listed_and_goes_with_its_device(self):
        r, dev = self.unnamed()
        held = lambda: {k: v for k, v in r.call({"op": "list"}).items() if k in ("held", "devices")}
        self.assertEqual(held(), {"devices": [], "held": [{"lab": LAB, "node": 3}]})
        self.attach(r, boot="same")                                                          # claimed: one of the devices again
        dev.sendall(b"goes on"); time.sleep(0.2)
        self.assertEqual((r.read()[0], held()["held"]), (b"goes on", []))
        r.kill(); os.unlink(os.path.join(r.root, "attached.json")); r.start()
        dev.close()                                                                          # the device ends unclaimed
        self.until(lambda: held()["held"] == [], 3, "held after its device ended")
        r.drain()
        self.assertNotIn(f"D_{LAB}_3", [n for n, _ in r.store])

    def test_the_list_is_whole_at_every_moment_of_a_restart(self):
        import ctypes
        r = self.manager()
        for n in (3, 4, 5):
            self.attach(r, n)
        r.kill()
        libc = ctypes.CDLL(None, use_errno=True)
        fd = libc.inotify_init1(os.O_NONBLOCK)
        self.addCleanup(os.close, fd)
        libc.inotify_add_watch(fd, r.root.encode(), 0x80)                                    # IN_MOVED_TO
        r.start()
        time.sleep(0.2)
        self.assertEqual(os.read(fd, 1 << 16).count(b"attached.json\0"), 1)                   # written once, with all three in it
        with open(os.path.join(r.root, "attached.json")) as f:
            self.assertEqual(sorted(x["node"] for x in json.load(f)), [3, 4, 5])

    def test_a_moved_text_the_disk_refuses_is_said_and_taken_when_it_is_offered_again(self):
        r = self.recorder()
        page = lambda seq, text, last=False, node=3: r.call({"op": "import", "id": f"m{node}", "lab": LAB, "node": node, "seq": seq, "last": last,
                                                             "data": base64.b64encode(text).decode()})
        dev = self.dial(self.attach(r)); dev.sendall(b" here"); time.sleep(0.2)
        refused = self.path(r, "boot-1.log.tmp")
        os.mkdir(refused)
        page(0, b"from ")
        a = page(1, b"there", last=True)
        self.assertEqual((a["ok"], "could not be written" in a.get("error", "")), (False, True), a)
        self.assertEqual(r.read()[0], b" here")                                              # what was there is untouched
        os.rmdir(refused)
        self.assertEqual(page(1, b"there", last=True), {"ok": True, "done": True})           # only the last page is offered again
        dev.sendall(b", more"); time.sleep(0.2)
        data, info = r.read()
        self.assertEqual(data, b"from there here, more")
        self.assertEqual(info["info"][-1]["bytes"], len(data))
        self.assertEqual(page(1, b"there", last=True), {"ok": True, "done": True})
        self.assertEqual(r.read()[0], data)
        page(0, b"stored ", node=7)                                                          # a device that is not attached here
        self.assertEqual(page(1, b"text", last=True, node=7), {"ok": True, "done": True})
        data, info = r.read(7)
        self.assertEqual((data, info["boots"], info["info"][-1]["bytes"]), (b"stored text", [1], 11))

    def watched(self, r, node=4):
        """A device with an open console. -> a check that its console still goes on."""
        port = free_port()
        dev = self.dial(self.attach(r, node, serve=port))
        console = socket.create_connection(("127.0.0.1", port)); self.addCleanup(console.close)
        n = [0]

        def goes_on(when):
            n[0] += 1
            tag = b"<%d>" % n[0]
            dev.sendall(tag)
            self.assertIn(tag, clean(recv_for(console, 2.0, until=tag)), f"another device's console stood still: {when}")
        goes_on("before anything")
        return goes_on

    def ask(self, r, req):
        """One request from a client of its own, its answer later. -> [answer]"""
        got = []
        t = threading.Thread(target=lambda: got.append(r.call({"lab": LAB, **req}, timeout=20)), daemon=True)
        t.start(); time.sleep(0.1)
        self.addCleanup(t.join, 20)
        return got

    def stuck_trim(self, r):
        """Device 9, whose first trim stands still. -> the FIFO that holds it: opened for reading, the disk moves again."""
        os.makedirs(os.path.join(r.root, LAB, "9"))
        fifo = self.path(r, "boot-1.log.tmp", 9)
        os.mkfifo(fifo)
        show = ("import os, time\nup = os.getppid()\nfor _ in range(45): os.write(1, b'x' * 100000)\n"
                "while os.getppid() == up: time.sleep(0.1)")
        r.call({"op": "attach", "lab": LAB, "node": 9, "upstream": {"exec": [sys.executable, "-c", show]}, "boot": "new"})
        self.until(lambda: [d for d in r.call({"op": "list"})["devices"] if d["node"] == 9 and d["bytes"] >= 4500000], 10, "nothing was printed")
        time.sleep(0.3)
        return fifo

    def test_no_console_waits_while_another_devices_trim_is_flushed(self):
        """Fault 33: a start, a stop, an attach, a detach or a delete waited for it on the loop that carries every console."""
        r = self.recorder()
        goes_on = self.watched(r)
        other = "9858adcd-0000-4000-8000-000000000002"
        for lab, node in ((LAB, 6), (other, 3)):
            self.assertTrue(r.call({"op": "attach", "lab": lab, "node": node, "upstream": {"listen": os.path.join(r.tmp, f"{lab[-1]}{node}.sock")}, "boot": "new"})["ok"])
        fifo = self.stuck_trim(r)
        up ={"op": "attach", "node": 5, "upstream": {"listen": os.path.join(r.tmp, "dev5.sock")}, "boot": "new"}
        asked = []
        for req in (up, {"op": "boot", "node": 5}, {"op": "detach", "node": 5}, up, {"op": "clear", "node": 6}, {"op": "remove", "node": 6},
                    {"op": "remove_lab", "lab": other},
                    {"op": "import", "id": "m1", "node": 7, "seq": 0, "last": True, "data": base64.b64encode(b"moved").decode()}):
            asked.append(self.ask(r, req))
            goes_on(req["op"])
        self.assertTrue(r.call({"op": "list"})["ok"])                                        # what needs no disk is answered
        os.close(os.open(fifo, os.O_RDONLY))                                                 # the disk moves again
        self.until(lambda: all(asked), 10, "a request was never answered")
        self.assertEqual([a[0]["ok"] for a in asked], [True] * 8, asked)
        self.assertEqual([a[0].get("boot") for a in asked[:4]], [1, 2, None, 3])              # done in the order they were asked
        self.assertEqual(sorted(d["node"] for d in r.call({"op": "list"})["devices"]), [4, 5, 9])
        self.assertEqual(r.call({"op": "labs"})["labs"], [LAB])
        self.assertFalse(os.path.exists(os.path.join(r.root, LAB, "6")))
        self.assertEqual(r.read(7)[0], b"moved")
        self.until(lambda: not r.call({"op": "ping"})["unsaved"], 10, "the indexes are not written any more")

    def test_no_console_waits_while_the_index_of_a_deleted_record_is_flushed(self):
        r = self.recorder()
        goes_on = self.watched(r)
        for op in ("clear", "remove", "remove_lab"):
            lab = "9858adcd-0000-4000-8000-000000000003"
            at = os.path.join(r.root, lab, "3")
            req = {"lab": lab, "node": 3}
            sock = os.path.join(r.tmp, "dev3.sock")
            self.assertTrue(r.call({"op": "attach", **req, "upstream": {"listen": sock}, "boot": "new"})["ok"])
            self.until(lambda: os.path.exists(os.path.join(at, "index.json")) and not r.call({"op": "ping"})["unsaved"], 5, "no index")
            os.mkfifo(os.path.join(at, ".index.tmp"))
            r.call({"op": "boot", **req}); time.sleep(0.2)                                    # its index stands still now
            got = self.ask(r, {"op": op, **req})
            goes_on(op)
            self.assertEqual(got, [])
            os.close(os.open(os.path.join(at, ".index.tmp"), os.O_RDONLY))
            self.until(lambda: got, 10, "the delete was never answered")
            self.assertTrue(got[0]["ok"], got)
            self.until(lambda: not r.call({"op": "ping"})["unsaved"], 10, "the indexes are not written any more")
            self.assertEqual(r.call({"op": "read", **req})["boots"], [1] if op == "clear" else [])
            self.assertEqual(os.path.exists(at), op == "clear")

    def test_a_moved_text_taken_as_the_recorder_is_stopped_is_answered_and_counted(self):
        """Fault 20: the text was in the file and nobody was told, so it was offered again and recorded twice."""
        for node, attached in ((3, True), (7, False)):
            with self.subTest(attached=attached):
                r = self.recorder()
                page = {"op": "import", "id": "m1", "node": node, "seq": 0, "last": True, "data": base64.b64encode(b"x" * 100000).decode()}
                at = os.path.dirname(self.path(r, node=node))
                if attached:
                    self.attach(r, node)
                os.makedirs(at, exist_ok=True)
                fifo = os.path.join(at, "boot-1.log.tmp")
                os.mkfifo(fifo)                                                              # its write stands still
                got = self.ask(r, page)
                r.p.send_signal(signal.SIGTERM); time.sleep(0.3)
                fd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)                              # and goes on: the text passes through
                n, end = 0, time.time() + 5
                while n < 100000 and time.time() < end:
                    try:
                        n += len(os.read(fd, 1 << 16))
                    except BlockingIOError:
                        pass
                    time.sleep(0.001)
                r.p.wait(10); os.close(fd)
                self.assertEqual(n, 100000, "the recorder ended before the text was in its file")
                self.until(lambda: got, 2, "never answered")
                self.assertEqual(got, [{"ok": True, "done": True}])
                with open(os.path.join(at, "index.json")) as f:
                    self.assertEqual(json.load(f)["boots"][-1]["bytes"], 100000)

    def test_a_device_attached_again_while_its_moved_text_is_written_counts_and_shows_it_once(self):
        """Fault 21: the record opened meanwhile had read the text from the file, and was given it a second time."""
        r, port = self.recorder(), free_port()
        self.attach(r)
        fifo = self.stuck_trim(r)
        got = self.ask(r, {"op": "import", "id": "m1", "node": 3, "seq": 0, "last": True, "data": base64.b64encode(b"moved text").decode()})
        again = self.ask(r, {"op": "attach", "node": 3, "upstream": {"listen": os.path.join(r.tmp, "dev3.sock")}, "boot": "same", "serve": port})
        os.close(os.open(fifo, os.O_RDONLY))                                                 # the disk moves again
        self.until(lambda: got and again, 5, "never answered")
        self.assertEqual((got[0], again[0]["ok"]), ({"ok": True, "done": True}, True))
        self.assertEqual([d["bytes"] for d in r.call({"op": "list"})["devices"] if d["node"] == 3], [10])
        c = socket.create_connection(("127.0.0.1", port)); self.addCleanup(c.close)
        recv_for(c, 0.3); c.sendall(REPLAY)
        self.assertEqual(recv_for(c, 0.5), b"moved text")

    def test_a_moved_text_refused_while_its_record_is_deleted_is_settled(self):
        """Fault 18: the refused text was let go with the record, its last page then offered (and answered "seq -1") for ever."""
        r = self.recorder()
        page = lambda seq, text, last=False: r.call({"op": "import", "id": "m1", "lab": LAB, "node": 3, "seq": seq, "last": last,
                                                     "data": base64.b64encode(text).decode()}, timeout=10)
        self.attach(r)
        fifo = self.path(r, "boot-1.log.tmp")
        os.mkfifo(fifo)                                                                      # its write stands still, then fails
        page(0, b"from ")
        got = []
        asks = [threading.Thread(target=lambda: got.append(page(1, b"x" * 100000, last=True))),
                threading.Thread(target=lambda: got.append(r.call({"op": "clear", "lab": LAB, "node": 3}, timeout=10)))]
        for t in asks:
            t.start(); time.sleep(0.3)
        os.close(os.open(fifo, os.O_RDONLY))
        for t in asks:
            t.join(10)
        self.assertEqual(sorted(a["ok"] for a in got), [False, True], got)
        self.assertEqual(page(1, b"x" * 100000, last=True), {"ok": True, "done": True})
        self.assertEqual(r.read()[0], b"")                                                   # deleted is deleted

    def test_an_index_refused_a_moment_before_a_stop_is_written_by_the_stop(self):
        """Fault 51: the stop skipped a save that waited out its 5 s, though the disk took files again."""
        r = self.recorder()
        self.attach(r); time.sleep(0.3)
        refused = self.path(r, ".index.tmp")
        os.mkdir(refused)
        r.call({"op": "detach", "lab": LAB, "node": 3})
        self.until(lambda: r.call({"op": "ping"})["save_failed"], 3, "the save was never refused")
        os.rmdir(refused)
        r.stop()
        with open(self.path(r)) as f:
            self.assertIsNotNone(json.load(f)["boots"][-1]["ended"])

    def test_a_save_cut_half_way_is_swept_at_the_next_start(self):
        r = self.recorder()
        self.attach(r)
        r.stop(signal.SIGKILL)
        left = [self.path(r, n) for n in (".index.tmp", "boot-1.log.tmp")] + [os.path.join(r.root, "attached.json.tmp")]
        for p in left:
            with open(p, "wb") as f:
                f.write(b"half")
        r.start()
        self.assertEqual([p for p in left if os.path.exists(p)], [])
        self.assertTrue(os.path.exists(self.path(r, "boot-1.log")))

    def test_output_skipped_while_the_disk_stood_still_is_said_though_the_command_prints_no_more(self):
        """Fault 22: what did not fit in the queue was counted as lost, and said in the file, only at the next output."""
        r = self.recorder()
        os.makedirs(os.path.dirname(self.path(r)))
        fifo = self.path(r, "boot-1.log.tmp")
        os.mkfifo(fifo)
        show = ("import os, time\nup = os.getppid()\nfor _ in range(300): os.write(1, b'x' * 100000)\n"
                "while os.getppid() == up: time.sleep(0.1)")
        r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"exec": [sys.executable, "-c", show]}, "boot": "new"})
        self.until(lambda: r.call({"op": "list"})["devices"][0]["bytes"] >= 30000000, 30, "the command was held back")
        time.sleep(0.2)
        os.close(os.open(fifo, os.O_RDONLY))                                                 # the disk moves again
        time.sleep(1.5)
        data, info = r.read(limit=4 << 20)
        b = info["info"][-1]
        # the recorder's own lines are not the device's output: as many as there were stops (a busy machine had 1105 bytes of them, 12-20)
        own = sum(len(l) for l in re.findall(rb"[^\nx]*console record: [0-9]+ bytes not recorded here[^\nx]*\n?", data))
        self.assertLess(abs(b["bytes"] - b["dropped"] - b.get("lost", 0) - len(data) + own), 1000, (b, len(data), own))
        # said where it was skipped: output that still fitted the queue may follow it (12 to 20 KB on one core; Duet's round 4)
        said = sum(int(n) for n in re.findall(rb"console record: ([0-9]+) bytes not recorded here", data))
        self.assertGreater(said, b["lost"] - 200000, b)          # (the first refused write's own line goes with the trimmed middle)

    def test_a_command_that_prints_while_the_disk_stands_still_takes_no_endless_memory(self):
        r = self.recorder()
        os.makedirs(os.path.dirname(self.path(r)))
        os.mkfifo(self.path(r, "boot-1.log.tmp"))                                            # its first trim never ends
        show = ("import os, time\nup = os.getppid()\nfor _ in range(1500): os.write(1, b'x' * 100000)\n"
                "while os.getppid() == up: time.sleep(0.1)")                                 # it ends with its recorder, which is killed
        r.call({"op": "attach", "lab": LAB, "node": 3, "upstream": {"exec": [sys.executable, "-c", show]}, "boot": "new"})
        seen = lambda: (r.call({"op": "list"}) or {"devices": [{"bytes": 0}]})["devices"][0]["bytes"]
        self.until(lambda: seen() >= 150000000, 60, "the command was held back")
        with open(f"/proc/{r.p.pid}/status") as f:
            rss = int([l for l in f if l.startswith("VmRSS")][0].split()[1])
        self.assertLess(rss, 60 << 10, "KB held for what the disk did not take")

"""agent/sdbus.py: the service manager asked on one kept connection (StartTransientUnit, StopUnit) instead of a systemd-run
or systemctl process per start and stop (16 to 20 ms each, work/rows/a-bench/units.py). A stand-in for systemd's private
socket speaks the D-Bus wire format back; the launcher uses the connection and falls back to the commands."""
import os, socket, struct, sys, tempfile, threading, time, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # as test_launcher: never the real twinax QEMU installed on this machine
import sdbus      # noqa: E402
import launcher   # noqa: E402


def message(mtype, serial, sig="", args=(), reply_to=None, member=None, error=None):
    body = bytearray()
    for t, v in zip(sdbus._sig_items(sig), args):
        sdbus._put(body, t, v)
    fields = []
    if member:
        fields += [(1, ("o", sdbus.PATH)), (2, ("s", sdbus.IFACE)), (3, ("s", member))]
    if error:
        fields.append((4, ("s", error)))
    if reply_to is not None:
        fields.append((5, ("u", reply_to)))
    if sig:
        fields.append((8, ("g", sig)))
    head = bytearray(b"l" + bytes([mtype]) + b"\x00\x01") + struct.pack("<II", len(body), serial)
    sdbus._put(head, "a(yv)", fields)
    sdbus._pad(head, 8)
    return bytes(head) + bytes(body)


class FakeSystemd:
    """systemd's private socket, as far as the agent uses it. `order`: "reply-first" or "signal-first" for JobRemoved."""
    def __init__(self, order="reply-first", hold=0.0, refuse=None, flood=0, endian=b"l"):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "private")
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(self.path); self.srv.listen(4)
        self.order, self.hold, self.calls, self.units, self.serial = order, hold, [], set(), 1000
        self.refuse, self.flood, self.endian, self.conns, self.flooded = refuse, flood, endian, 0, 0
        self.deaf, self.subs, self.silent = False, set(), False
        self.lock = threading.Lock()
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.conns += 1
            threading.Thread(target=self.conn, args=(c,), daemon=True).start()

    def conn(self, c):
        try:
            self._conn(c)
        except OSError:
            pass                                          # the client closed it (it does when nobody waits)

    def _conn(self, c):
        buf = b""
        while b"\r\n" not in buf:
            buf += c.recv(256)
        assert buf.startswith(b"\0AUTH EXTERNAL "), buf
        c.sendall(b"OK 0123456789abcdef0123456789abcdef\r\n")
        buf = b""
        while b"BEGIN\r\n" not in buf:
            buf += c.recv(256)
        buf = buf.split(b"BEGIN\r\n", 1)[1]
        if self.deaf and buf:                          # systemd 262: what came in the same read as BEGIN waits for more
            held = buf
            buf = c.recv(65536)
            if not buf:
                return
            buf = held + buf
        while True:
            while len(buf) < 16 or len(buf) < self._size(buf):
                got = c.recv(65536)
                if not got:
                    return
                buf += got
            n = self._size(buf)
            msg, buf = buf[:n], buf[n:]
            threading.Thread(target=self.answer, args=(c, msg), daemon=True).start()

    @staticmethod
    def _size(buf):
        blen, _s, flen = struct.unpack_from("<III", buf, 4)
        return 16 + flen + (-(16 + flen) % 8) + blen

    def answer(self, c, msg):
        try:
            self._answer(c, msg)
        except OSError:
            pass                                         # the client closed it meanwhile

    def _answer(self, c, msg):
        if self.silent:
            return                                       # a service manager that never answers
        fields, _ = sdbus._get(msg, 12, "a(yv)")
        f = dict(fields)
        serial = struct.unpack_from("<I", msg, 8)[0]
        hlen = 16 + struct.unpack_from("<I", msg, 12)[0]
        hlen += -hlen % 8
        member, sig = f.get(3), f.get(8, "")
        args, pos = [], 0
        for t in sdbus._sig_items(sig):
            v, pos = sdbus._get(msg[hlen:], pos, t)
            args.append(v)
        with self.lock:
            self.calls.append((member, args))
            self.serial += 1
            jid = self.serial
        if member == "Subscribe":
            self.subs.add(id(c))
        if member == "Unsubscribe":
            self.subs.discard(id(c))
        if member in ("Subscribe", "Ping", "Unsubscribe"):
            if not msg[2] & 1:                            # flag 1: no reply expected
                c.sendall(message(2, jid, reply_to=serial))
            return
        unit = args[0]
        if member == "StopUnit" and unit not in self.units:
            c.sendall(message(3, jid, "s", ["Unit " + unit + " not loaded."], reply_to=serial, error="org.freedesktop.systemd1.NoSuchUnit"))
            return
        if member == "StartTransientUnit" and self.refuse:
            c.sendall(message(3, jid, "s", ["no"], reply_to=serial, error=self.refuse))
            return
        if member == "StartTransientUnit":
            self.units.add(unit)
        else:
            self.units.discard(unit)
        job = f"/org/freedesktop/systemd1/job/{jid}"
        reply = message(2, jid, "o", [job], reply_to=serial)
        signal = message(4, jid + 100000, "uoss", [jid, job, unit, "done"], member="JobRemoved")
        time.sleep(self.hold)
        with self.lock:
            out = signal + reply if self.order == "signal-first" else reply + signal
            c.sendall(self.endian + out[1:] if self.endian != b"l" else out)
        if self.flood:                                   # the rest of the machine: every unit's signals, sent to subscribers only
            noise = message(4, 7, "so", ["other.service", "/org/freedesktop/systemd1/unit/other"], member="UnitNew")
            time.sleep(0.05)                             # the client has had its answer and left (or not)
            try:
                for _ in range(self.flood):
                    if id(c) not in self.subs:
                        break
                    c.sendall(noise)
                    self.flooded += 1
            except OSError:
                pass                                     # the client closed its connection: nothing waits there for it


def settle(fake, n):
    """The fake answers on threads: wait until it has seen n calls."""
    end = time.monotonic() + 2
    while len(fake.calls) < n and time.monotonic() < end:
        time.sleep(0.01)


PROPS = [("Description", "s", "x"), ("MemoryMax", "t", 1 << 30), ("DeviceAllow", "a(ss)", [("char-pts", "rw")])]


class Wire(unittest.TestCase):
    def test_values_go_out_and_come_back_the_same(self):
        for sig, val in [("s", "twinax-1.service"), ("t", 1 << 40), ("b", True), ("as", ["a", "bb"]), ("a(ss)", [("x", "rw")]),
                         ("a(sasb)", [("/bin/x", ["/bin/x", "-v"], False)])]:
            b = bytearray()
            sdbus._put(b, sig, val)
            got, _ = sdbus._get(bytes(b), 0, sig)
            norm = lambda v: [norm(x) for x in v] if isinstance(v, (list, tuple)) else v
            self.assertEqual(norm(got), norm(val), sig)


class Calls(unittest.TestCase):
    def test_a_variant_is_written_with_its_type_and_read_as_its_value(self):
        b = bytearray()
        sdbus._put(b, "a(sv)", [("MemoryMax", ("t", 5)), ("Slice", ("s", "twinaxlab.slice"))])
        self.assertEqual(sdbus._get(bytes(b), 0, "a(sv)")[0], [["MemoryMax", 5], ["Slice", "twinaxlab.slice"]])

    def test_a_start_waits_for_its_job_whichever_comes_first(self):
        for order in ("reply-first", "signal-first"):
            fake = FakeSystemd(order)
            m = sdbus.Manager(fake.path, timeout=5)
            self.addCleanup(m.close)
            self.assertEqual(m.start_transient("twinax-a-1.service", PROPS, ["/usr/bin/env", "sleep", "1"]), "done")
            name, args = fake.calls[-1]
            self.assertEqual((name, args[0], args[1]), ("StartTransientUnit", "twinax-a-1.service", "fail"))
            got = {p[0]: p[1] for p in args[2]}                  # a variant is read as its value
            self.assertEqual(got["ExecStart"], [["/usr/bin/env", ["/usr/bin/env", "sleep", "1"], False]])
            self.assertEqual(got["MemoryMax"], 1 << 30)
            settle(fake, 3)
            self.assertEqual([c[0] for c in fake.calls], ["Ping", "Subscribe", "StartTransientUnit"])
            self.assertEqual(m.stop("twinax-a-1.service"), "done")
            # one connection, subscribed only while a call waits on it (nothing is sent to us while idle)
            settle(fake, 4)
            self.assertEqual([c[0] for c in fake.calls], ["Ping", "Subscribe", "StartTransientUnit", "StopUnit"])    # one connection, kept

    def test_many_waiters_on_one_connection_wait_together(self):
        fake = FakeSystemd(hold=0.3)
        m = sdbus.Manager(fake.path, timeout=5)
        self.addCleanup(m.close)
        for i in range(8):
            fake.units.add(f"twinax-a-{i}.service")
        res, t0 = [], time.monotonic()
        ts = [threading.Thread(target=lambda i=i: res.append(m.stop(f"twinax-a-{i}.service"))) for i in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(res, ["done"] * 8)
        self.assertLess(time.monotonic() - t0, 1.5)              # eight jobs of 0.3 s each: together, not one after the other

    def test_thousands_of_signals_between_two_calls_neither_queue_nor_slow_the_next(self):
        fake = FakeSystemd(flood=20000)
        m = sdbus.Manager(fake.path, timeout=5)
        self.addCleanup(m.close)
        self.assertEqual(m.start_transient("twinax-a-1.service", PROPS, ["/bin/true"]), "done")
        end = time.monotonic() + 5
        while fake.flooded < 20000 and time.monotonic() < end:     # the machine goes on: units of others start and stop
            time.sleep(0.05)                                       # the machine goes on: units of others start and stop
        t0 = time.monotonic()
        self.assertEqual(m.stop("twinax-a-1.service"), "done")
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(fake.conns, 1)                       # one connection, kept
        import fcntl, termios, struct as st
        time.sleep(0.5)
        waiting = st.unpack("i", fcntl.ioctl(m.s.fileno(), termios.FIONREAD, st.pack("i", 0)))[0]
        self.assertGreaterEqual(fake.flooded, 20000)          # all of it sent, and all of it read while nobody called
        self.assertLess(waiting, 65536)

    def test_the_first_patchs_way_queues_the_flood(self):
        fake = FakeSystemd(flood=20000)
        m = sdbus.Manager(fake.path, timeout=5, mode="kept")
        self.addCleanup(m.close)
        m.start_transient("twinax-a-1.service", PROPS, ["/bin/true"])
        time.sleep(0.5)
        import fcntl, termios, struct as st
        waiting = st.unpack("i", fcntl.ioctl(m.s.fileno(), termios.FIONREAD, st.pack("i", 0)))[0]
        self.assertGreater(waiting, 10000)                   # what the review saw: the machine's signals, waiting for nobody

    def test_a_waiter_on_a_connection_that_is_gone_is_told_at_once(self):
        fake = FakeSystemd(hold=3.0)
        m = sdbus.Manager(fake.path, timeout=10)
        self.addCleanup(m.close)
        fake.units.add("twinax-a-1.service")
        got = {}
        def wait():
            t0 = time.monotonic()
            try:
                m.stop("twinax-a-1.service")
            except sdbus.SdbusError as e:
                got["err"], got["took"] = e, time.monotonic() - t0
        t = threading.Thread(target=wait); t.start()
        time.sleep(0.3)
        with m.cv:                                           # another thread's reconnect replaced the connection
            m.gen += 1
            m.cv.notify_all()
        t.join(5)
        self.assertIn("err", got)
        self.assertLess(got["took"], 2.0)

    def test_a_refusal_is_told_apart_from_a_broken_connection(self):
        fake = FakeSystemd(refuse="org.freedesktop.DBus.Error.InvalidArgs")
        m = sdbus.Manager(fake.path, timeout=5)
        self.addCleanup(m.close)
        with self.assertRaises(sdbus.SdbusRefused) as e:
            m.start_transient("twinax-a-1.service", PROPS, ["/bin/true"])
        self.assertEqual(e.exception.name, "org.freedesktop.DBus.Error.InvalidArgs")

    def test_another_byte_order_is_not_read(self):
        fake = FakeSystemd(endian=b"B")
        m = sdbus.Manager(fake.path, timeout=5)
        self.addCleanup(m.close)
        fake.units.add("twinax-a-1.service")
        with self.assertRaises(sdbus.SdbusUnusable):
            m.stop("twinax-a-1.service")

    def test_a_first_message_the_service_manager_left_unread_is_nudged(self):
        fake = FakeSystemd()
        fake.deaf = True
        m = sdbus.Manager(fake.path, timeout=5)
        self.addCleanup(m.close)
        import socket as so
        real = so.socket.sendall
        held = {}
        def together(sock, data, *a):                        # BEGIN and the first message in one write, as the kernel may join them
            if data == b"BEGIN\r\n":
                held[id(sock)] = data
                return None
            if id(sock) in held:
                data = held.pop(id(sock)) + data
            return real(sock, data, *a)
        so.socket.sendall = together
        try:
            t0 = time.monotonic()
            fake.units.add("twinax-a-1.service")
            self.assertEqual(m.stop("twinax-a-1.service"), "done")
        finally:
            so.socket.sendall = real
        self.assertLess(time.monotonic() - t0, 1.0)              # nudged after NUDGE_S, not left until the timeout
        self.assertIn("Ping", [c[0] for c in fake.calls])

    def test_a_service_manager_that_never_answers_is_given_up_quickly_and_then_switched_off(self):
        fake = FakeSystemd()
        fake.silent = True
        saved = sdbus.CONNECT_S
        sdbus.CONNECT_S = 0.3
        try:
            m = sdbus.Manager(fake.path, timeout=30)
            self.addCleanup(m.close)
            for i in range(2):
                t0 = time.monotonic()
                with self.assertRaises(sdbus.SdbusError) as e:
                    m.stop("twinax-a-1.service")
                self.assertNotIsInstance(e.exception, sdbus.SdbusUnusable)
                self.assertLess(time.monotonic() - t0, 2.0)          # the connect deadline, not the call's 30 s
                self.assertIsNone(m.s)                               # a half made connection is not kept
            with self.assertRaises(sdbus.SdbusUnusable):            # the third in a row: off for the run
                m.stop("twinax-a-1.service")
        finally:
            sdbus.CONNECT_S = saved

    def test_an_old_reader_never_closes_the_new_connection(self):
        fake = FakeSystemd()
        m = sdbus.Manager(fake.path, timeout=5)
        self.addCleanup(m.close)
        fake.units.add("twinax-a-1.service")
        m.stop("twinax-a-1.service")
        old = m.s
        with m.cv:
            m._drop(sdbus.SdbusError("gone"))
            m._connect()
            new = m.s
            m._drop(sdbus.SdbusError("the old reader's error"), old)      # what a reader still on the old one does
        self.assertIs(m.s, new)
        self.assertIsNone(m.broken)

    def test_a_reader_that_fails_drops_its_connection_and_a_dead_reader_is_started_again(self):
        fake = FakeSystemd()
        m = sdbus.Manager(fake.path, timeout=5)
        self.addCleanup(m.close)
        fake.units.add("twinax-a-1.service"); fake.units.add("twinax-a-2.service")
        m.stop("twinax-a-1.service")
        first = m.drainer
        self.assertTrue(first.is_alive())
        real = m._pump
        def boom(done, deadline, gen):
            if threading.current_thread() is first:
                raise RuntimeError("a reader's bug")
            return real(done, deadline, gen)
        m._pump = boom
        end = time.monotonic() + 3
        while m.s is not None and time.monotonic() < end:
            time.sleep(0.05)
        self.assertIsNone(m.s)                                       # its connection went with the failure
        m._pump = real
        with m.cv:
            m.stopping = True                                         # the old reader ends
            m.cv.notify_all()
        first.join(3)
        m.stopping = False
        self.assertEqual(m.stop("twinax-a-2.service"), "done")          # the next call connects and starts a reader again
        self.assertIsNot(m.drainer, first)
        self.assertTrue(m.drainer.is_alive())
        self.assertEqual(fake.conns, 2)

    def test_a_reader_whose_connection_broke_closes_only_that_one(self):
        """rows3 review: the reader site of _pump drops the connection it READ (`_drop(err, s)`): another thread may have
        connected again while it read without the lock, and `_drop(err)` would close that new one."""
        m = sdbus.Manager("/nonexistent", timeout=5)
        old, new = socket.socketpair()
        self.addCleanup(old.close); self.addCleanup(new.close)
        with m.cv:
            m.s, m.gen = old, 1

        def read_then_break(s, deadline):
            with m.cv:                                                # another thread's _connect, while the reader is out
                m.s, m.gen = new, 2
            raise OSError("the service manager closed the connection")
        m._one_message = read_then_break
        with m.cv, self.assertRaises(sdbus.SdbusError):
            m._pump(lambda: False, time.monotonic() + 2, 1)
        self.assertIs(m.s, new, "the new connection stays current")
        self.assertIsNone(m.broken)
        self.assertEqual(old.fileno(), -1, "the broken one is closed")
        self.assertNotEqual(new.fileno(), -1, "the new one is not")

    def test_a_closed_manager_is_never_connected_again(self):
        fake = FakeSystemd(hold=1.0)
        fake.units.update({"twinax-a-1.service", "twinax-a-2.service"})
        m = sdbus.Manager(fake.path, timeout=5)
        got = []

        def wait():
            try:
                got.append(m.stop("twinax-a-1.service"))
            except sdbus.SdbusError as e:
                got.append(str(e))
        t = threading.Thread(target=wait)
        t.start()
        end = time.monotonic() + 3
        while not any(c[0] == "StopUnit" for c in fake.calls) and time.monotonic() < end:
            time.sleep(0.01)                              # the waiter is inside its job now
        m.close()
        t.join(5)
        self.assertEqual(len(got), 1)
        self.assertNotEqual(got[0], "done")               # the waiter is told (an error), not left waiting for its job
        with self.assertRaises(sdbus.SdbusError) as e:
            m.stop("twinax-a-2.service")
        self.assertIn("closed", str(e.exception))
        self.assertIsNone(m.s)
        self.assertEqual(fake.conns, 1)                   # no second connection after the close
        self.assertFalse(any(c[1][:1] == ["twinax-a-2.service"] for c in fake.calls))

    def test_nothing_is_sent_on_no_connection(self):
        with self.assertRaises(sdbus.SdbusError):
            sdbus.Manager("/nonexistent")._send("StopUnit", "ss", ["x", "replace"])

    def test_an_error_of_the_service_manager_is_said(self):
        fake = FakeSystemd()
        m = sdbus.Manager(fake.path, timeout=5)
        self.addCleanup(m.close)
        with self.assertRaises(sdbus.SdbusError) as e:
            m.stop("twinax-gone-1.service")
        self.assertIn("NoSuchUnit", str(e.exception))

    def test_no_service_manager_is_an_error_not_a_hang(self):
        m = sdbus.Manager("/nonexistent/private", timeout=1)
        with self.assertRaises(sdbus.SdbusError):
            m.start_transient("twinax-a-1.service", [], ["/bin/true"])


class Lines(unittest.TestCase):
    E = {"lab": "9858adcd-4628-4df5-a179-9106e3c27500", "node": 9}

    def test_every_line_the_launcher_makes_maps_whole(self):
        for e in ({**self.E, "type": "docker", "ram": 256, "cpu": 1}, {**self.E, "type": "iol", "ram": 512},
                  {**self.E, "type": "qemu", "ram": 1024, "cpu": 2, "engine": {"graceful": True}}, {**self.E, "type": "vpcs"},
                  {**self.E, "type": "qemu", "ram": 1024, "cpu": 1, "engine": {"memory": "high", "cpu_share": "weight"}}):
            cmd = launcher.unit_command(e, "/wd", ["/bin/dev", "a b"], env=("X=1",), slice_="twinaxlab.slice")
            got = sdbus.props_of(cmd)
            self.assertIsNotNone(got, cmd)
            unit, props, argv = got
            self.assertEqual(unit, "twinax-9858adcd-9.service")
            self.assertEqual(argv, cmd[cmd.index("--") + 1:])
            names = [p[0] for p in props]
            n_p = sum(1 for w in cmd if w == "-p")
            self.assertEqual(len(props) + sum(len(p[2]) - 1 for p in props if p[0] == "DeviceAllow"), n_p + 3, (names, cmd))   # + collect, folder, slice

    def test_a_property_not_mapped_here_keeps_the_command(self):
        self.assertIsNone(sdbus.props_of(["systemd-run", "--unit", "x", "-p", "Nice=5", "--", "/bin/true"]))
        self.assertIsNone(sdbus.props_of(["systemd-run", "--unit", "x", "--scope", "--", "/bin/true"]))

    def test_units(self):
        cmd = ["systemd-run", "--unit", "u", "-p", "MemoryMax=288M", "-p", "CPUQuota=150%", "-p", "TimeoutStopSec=300ms", "-p", "PrivateTmp=yes",
               "-p", "TemporaryFileSystem=/tmp:mode=1777,size=16m", "--", "/x"]
        self.assertEqual(sdbus.props_of(cmd)[1], [("MemoryMax", "t", 288 << 20), ("CPUQuotaPerSecUSec", "t", 1500000),
                                                   ("TimeoutStopUSec", "t", 300000), ("PrivateTmp", "b", True),
                                                   ("TemporaryFileSystem", "a(ss)", [("/tmp", "mode=1777,size=16m")])])


class Launcher(unittest.TestCase):
    class Bus:
        def __init__(self, fail=None):
            self.calls, self.fail = [], fail
        def start_transient(self, unit, props, argv):
            self.calls.append(("start", unit))
            if self.fail:
                raise self.fail if isinstance(self.fail, Exception) else sdbus.SdbusError(self.fail)
            return "done"
        def stop(self, unit):
            self.calls.append(("stop", unit))
            return "done"

    def launcher(self, bus, cmds):
        L = launcher.Launcher(tempfile.mkdtemp(), None, run=lambda c: (cmds.append(list(c)), (0, "inactive" if c[1:2] == ["is-active"] else ""))[1],
                              port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        L.bus = bus
        return L

    def test_a_start_and_a_stop_go_over_the_connection(self):
        cmds, bus = [], self.Bus()
        L = self.launcher(bus, cmds)
        cmd = launcher.unit_command({**Lines.E, "type": "vpcs"}, "/wd", ["/bin/vpcs"])
        self.assertEqual(L._unit_start(cmd), (0, ""))
        L._stop_unit("twinax-9858adcd-9.service")
        self.assertEqual(bus.calls, [("start", "twinax-9858adcd-9.service"), ("stop", "twinax-9858adcd-9.service")])
        self.assertEqual(cmds, [])

    def test_a_broken_connection_falls_back_to_the_command(self):
        cmds, bus = [], self.Bus(fail="the connection to the service manager broke")
        L = self.launcher(bus, cmds)
        cmd = launcher.unit_command({**Lines.E, "type": "vpcs"}, "/wd", ["/bin/vpcs"])
        self.assertEqual(L._unit_start(cmd)[0], 0)
        self.assertEqual(cmds, [["systemctl", "is-active", "twinax-9858adcd-9.service"], cmd])    # not there: the command starts it

    def test_a_refused_property_switches_the_connection_off_and_the_command_runs(self):
        cmds, bus = [], self.Bus(fail=sdbus.SdbusRefused("org.freedesktop.DBus.Error.InvalidArgs", "Unknown assignment"))
        L = self.launcher(bus, cmds)
        cmd = launcher.unit_command({**Lines.E, "type": "vpcs"}, "/wd", ["/bin/vpcs"])
        self.assertEqual(L._unit_start(cmd)[0], 0)
        self.assertEqual(cmds, [cmd])                         # refused = never started: no look, the command itself
        self.assertIsNone(L.bus)                              # and the commands for the rest of this run

    def test_a_connection_switched_off_is_closed_with_its_reader(self):
        """rows3 review: _bus_failed(off=True) closed nothing: the Manager's socket and drain thread stayed for the run."""
        cmds, bus = [], self.Bus(fail=sdbus.SdbusUnusable("byte order B"))
        bus.close = lambda: bus.calls.append(("close", None))
        L = self.launcher(bus, cmds)
        cmd = launcher.unit_command({**Lines.E, "type": "vpcs"}, "/wd", ["/bin/vpcs"])
        self.assertEqual(L._unit_start(cmd)[0], 0)
        self.assertIsNone(L.bus)
        self.assertEqual(bus.calls[-1], ("close", None))
        fake = FakeSystemd()                                         # and a real Manager: its reader ends, its socket closes
        m = sdbus.Manager(fake.path, timeout=5)
        fake.units.add("twinax-a-1.service")
        m.stop("twinax-a-1.service")
        reader, L.bus = m.drainer, m
        L._bus_failed(sdbus.SdbusUnusable("x"), off=True)
        reader.join(3)
        self.assertFalse(reader.is_alive())
        self.assertIsNone(m.s)

    def test_a_unit_left_activating_is_asked_again_before_it_is_called_a_leftover(self):
        """rows3 review: _left_unit read "activating" once; it now waits as _unit_start does, up to ACTIVATING_S."""
        for answers, want in ((["activating", "activating", "active"], 0), (["activating", "failed"], 1)):
            cmds = []
            def run(c, answers=answers):
                cmds.append(list(c))
                return (0, answers.pop(0) if answers else "active") if c[1:2] == ["is-active"] else (0, "")
            L = launcher.Launcher(tempfile.mkdtemp(), None, run=run, port_free=lambda p: True, port_open=lambda p: True, threaded=False)
            L.bus = self.Bus(fail=sdbus.SdbusRefused("org.freedesktop.systemd1.UnitExists", "exists"))
            cmd = launcher.unit_command({**Lines.E, "type": "vpcs"}, "/wd", ["/bin/vpcs"])
            self.assertEqual(L._unit_start(cmd)[0], want, cmds)
            stopped = ["systemctl", "stop", "twinax-9858adcd-9.service"] in cmds
            self.assertEqual(stopped, want == 1, cmds)                # a start on its way is never stopped as a leftover

    def test_another_refusal_keeps_the_connection_for_the_next_start(self):
        cmds, bus = [], self.Bus(fail=sdbus.SdbusRefused("org.freedesktop.DBus.Error.AccessDenied", "no"))
        L = self.launcher(bus, cmds)
        cmd = launcher.unit_command({**Lines.E, "type": "vpcs"}, "/wd", ["/bin/vpcs"])
        self.assertEqual(L._unit_start(cmd)[0], 0)
        self.assertEqual(cmds, [cmd])
        self.assertIs(L.bus, bus)                                    # only a property refusal switches it off

    def test_a_unit_said_activating_is_asked_again_before_it_counts(self):
        answers, cmds = ["activating", "activating", "active"], []
        def run(c):
            cmds.append(list(c))
            if c[1:2] == ["is-active"]:
                return 0, answers.pop(0) if answers else "active"
            return 0, ""
        L = launcher.Launcher(tempfile.mkdtemp(), None, run=run, port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        L.bus = self.Bus(fail="the connection to the service manager broke")
        cmd = launcher.unit_command({**Lines.E, "type": "vpcs"}, "/wd", ["/bin/vpcs"])
        self.assertEqual(L._unit_start(cmd), (0, ""))
        self.assertEqual(sum(1 for c in cmds if c[1:2] == ["is-active"]), 3)
        self.assertNotIn(cmd, cmds)                                  # started by the broken call after all: never twice

    def test_a_unit_that_stays_activating_counts_after_the_bound(self):
        cmds = []
        L = launcher.Launcher(tempfile.mkdtemp(), None, run=lambda c: (cmds.append(list(c)), (0, "activating"))[1],
                              port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        L.bus = self.Bus(fail="the connection to the service manager broke")
        saved, launcher.ACTIVATING_S = launcher.ACTIVATING_S, 0.3
        try:
            t0 = time.monotonic()
            cmd = launcher.unit_command({**Lines.E, "type": "vpcs"}, "/wd", ["/bin/vpcs"])
            self.assertEqual(L._unit_start(cmd), (0, ""))
            self.assertLess(time.monotonic() - t0, 1.0)
        finally:
            launcher.ACTIVATING_S = saved

    def test_any_failure_of_the_connection_falls_back(self):
        cmds, bus = [], self.Bus(fail=RuntimeError("anything at all"))
        L = self.launcher(bus, cmds)
        cmd = launcher.unit_command({**Lines.E, "type": "vpcs"}, "/wd", ["/bin/vpcs"])
        self.assertEqual(L._unit_start(cmd)[0], 0)
        self.assertEqual(cmds[-1], cmd)

    def test_a_broken_start_then_already_exists_on_the_retry(self):
        cmds = []
        def run(c):
            cmds.append(list(c))
            if c[0] == "systemd-run":
                return 1, "Failed to start transient service unit: Unit twinax-9858adcd-9.service already exists."
            if c[1:2] == ["is-active"]:
                return 3, "failed"
            return 0, ""
        L = launcher.Launcher(tempfile.mkdtemp(), None, run=run, port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        L.bus = self.Bus(fail="the connection to the service manager broke")
        cmd = launcher.unit_command({**Lines.E, "type": "vpcs"}, "/wd", ["/bin/vpcs"])
        rc, why = L._unit_start(cmd)
        self.assertEqual(rc, 1)                               # not started, and said why
        self.assertIn("left from an earlier start", why)
        self.assertIn(["systemctl", "stop", "twinax-9858adcd-9.service"], cmds)    # the leftover goes: the next start finds the name free

    def test_a_stand_in_machine_has_no_connection(self):
        self.assertIsNone(launcher.Launcher(tempfile.mkdtemp(), None, run=lambda c: (0, "")).bus)


if __name__ == "__main__":
    unittest.main()

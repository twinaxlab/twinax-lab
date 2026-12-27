"""twinax's native IOL runner (native/console twinax-iol): a stand-in for the IOL binary speaks IOU's local datagram protocol
(NETMAP + the 8-byte header) and the runner must carry frames both ways, leave the console alone and end as the device ends.
Skipped where the binary is not built."""
import os, select, signal, socket, struct, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
EXE = os.path.join(HERE, "..", "..", "native", "console", "target", "x86_64-unknown-linux-musl", "release", "twinax-iol")
PY = os.path.join(HERE, "..", "..", "agent", "iolrun.py")

# the stand-in device: binds <netio>/<id>, says "ready" on its console, then per line read from its console:
#   "send <port byte> <hex>"  -> sends that frame from that port to the number NETMAP gives for it
#   "exit <n>"                -> ends with that status
# and every frame it receives is printed as "frame <dst id> <src id> <dst port> <src port> <type bytes> <hex>".
FAKE = r'''
import os, selectors, socket, struct, sys
netio, me = sys.argv[1], int(sys.argv[2])
peer = {}
for line in open("NETMAP"):
    a, b = line.split()
    bay, unit = a.split(":")[1].split("/")
    peer[int(bay) + int(unit) * 16] = int(b.split(":")[0])
s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); s.bind(f"{netio}/{me}")
sel = selectors.DefaultSelector(); sel.register(s, selectors.EVENT_READ); sel.register(0, selectors.EVENT_READ)
os.write(1, b"ready\r\n")
buf = b""
while True:
    for key, _ in sel.select():
        if key.fileobj is s:
            d = s.recv(70000)
            dst, src, dp, sp = struct.unpack("!HHBB", d[:6])
            os.write(1, f"frame {dst} {src} {dp} {sp} {d[6:8].hex()} {d[8:].hex()}\r\n".encode())
        else:
            chunk = os.read(0, 4096)
            if not chunk:
                sys.exit(3)
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                w = line.decode().split()
                if w and w[0] == "send":
                    port = int(w[1])
                    s.sendto(struct.pack("!HHBBBB", peer[port], me, port, port, 1, 0) + bytes.fromhex(w[2]), f"{netio}/{peer[port]}")
                elif w and w[0] == "exit":
                    sys.exit(int(w[1]))
'''


class Both:
    """The same checks for the native runner and for the Python one."""
    TEST_LIMIT_S = 60

    def setUp(self):
        # audit L-16: one run of this file hung on a line that never came; every test here (its cleanup's wait included)
        # now ends within TEST_LIMIT_S, failing with what it waited for
        def late(sig, frame):
            raise TimeoutError(f"{self.id()} did not end within {self.TEST_LIMIT_S} s")
        old = signal.signal(signal.SIGALRM, late)
        signal.alarm(self.TEST_LIMIT_S)
        self.addCleanup(lambda: (signal.alarm(0), signal.signal(signal.SIGALRM, old)))

    def test_a_wait_that_never_ends_fails_instead_of_hanging(self):
        signal.alarm(1)
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], stdout=subprocess.PIPE)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        with self.assertRaises(TimeoutError):
            p.stdout.readline()
        signal.alarm(self.TEST_LIMIT_S)

    def start(self, ports=("0/0", "1/0"), wake=False, stderr=None):
        self.tmp = tempfile.mkdtemp()
        self.netio = os.path.join(self.tmp, "netio")
        self.wake = wake if isinstance(wake, str) else os.path.join(self.tmp, "wake.sock")
        self.wires = {}                                    # port text -> our end of a datagram pair standing in for the tap
        args, fds = [], []
        for p in ports:
            ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
            self.wires[p] = ours
            fds.append(theirs)
            args += ["--port", f"{p}=fd:{theirs.fileno()}"]
        if wake:
            args += ["--wake", self.wake]
        self.p = subprocess.Popen(self.RUN + ["run", "--id", "7", "--bridge", "519", "--netio", self.netio] + args + ["--", sys.executable, "-c", FAKE, self.netio, "7"],
                                  cwd=self.tmp, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, pass_fds=[f.fileno() for f in fds],
                                  start_new_session=True)
        for f in fds:
            f.close()
        self.addCleanup(self.stop)
        self.assertEqual(self.p.stdout.readline(), b"ready\r\n")       # the device's console is its own: nothing of ours in it
        return self.p

    def stop(self):
        try:                                               # the whole group: the Python runner killed outright leaves its device running
            os.killpg(self.p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.p.wait()
        for w in self.wires.values():
            w.close()

    def say(self, line):
        self.p.stdin.write(line.encode() + b"\n"); self.p.stdin.flush()

    def test_netmap_names_each_port_against_ours(self):
        self.start()
        self.assertEqual(open(os.path.join(self.tmp, "NETMAP")).read(), "7:0/0 519:0/0\n7:1/0 519:1/0\n")

    def test_a_frame_from_the_device_leaves_on_that_ports_wire_only(self):
        self.start()
        frame = bytes(range(64))
        self.say(f"send 1 {frame.hex()}")                  # port byte 1 = bay 1, unit 0
        self.wires["1/0"].settimeout(2)
        self.assertEqual(self.wires["1/0"].recv(70000), frame)
        self.wires["0/0"].settimeout(0.2)
        with self.assertRaises(socket.timeout):
            self.wires["0/0"].recv(70000)

    def test_a_frame_from_a_wire_reaches_the_device_with_the_header_of_its_port(self):
        self.start(ports=("0/0", "2/3"))
        frame = b"\xff" * 6 + b"\x02" * 6 + b"\x08\x06" + b"x" * 1486       # a full-size frame
        self.wires["2/3"].send(frame)
        line = self.p.stdout.readline().decode().split()
        self.assertEqual(line[:6], ["frame", "7", "519", str(2 + 3 * 16), str(2 + 3 * 16), "0100"])
        self.assertEqual(bytes.fromhex(line[6]), frame)

    def test_many_frames_both_ways_keep_their_order_and_content(self):
        self.start(ports=("0/0",))
        w = self.wires["0/0"]
        for i in range(200):
            w.send(struct.pack("!I", i) + b"p" * 60)
        got = [bytes.fromhex(self.p.stdout.readline().decode().split()[6]) for _ in range(200)]
        self.assertEqual([struct.unpack("!I", g[:4])[0] for g in got], list(range(200)))
        for i in range(200):
            self.say(f"send 0 {(struct.pack('!I', i) + b'q' * 60).hex()}")
        w.settimeout(2)
        self.assertEqual([struct.unpack("!I", w.recv(2000)[:4])[0] for _ in range(200)], list(range(200)))

    def test_the_devices_exit_status_is_ours_and_our_socket_is_gone(self):
        p = self.start()
        self.say("exit 42")
        self.assertEqual(p.wait(5), 42)
        end = time.monotonic() + 2                         # the native keeper notices the device's end a moment later
        while os.path.exists(os.path.join(self.netio, "519")) and time.monotonic() < end:
            time.sleep(0.01)
        self.assertFalse(os.path.exists(os.path.join(self.netio, "519")))

    def test_a_stop_is_passed_on_to_the_device(self):
        p = self.start()
        t0 = time.monotonic()
        p.send_signal(signal.SIGTERM)
        self.assertIn(p.wait(5), (-signal.SIGTERM, 128 + signal.SIGTERM))    # the device itself (native), or passed on to it
        self.assertLess(time.monotonic() - t0, 1.0)

    def poke(self, n=1):
        """What the recorder does when a typed key got no answer in time (console/src/wake.rs): one datagram, any content."""
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        for _ in range(n):
            s.sendto(b"w", self.wake)
        s.close()

    def test_a_wake_request_sends_the_device_one_empty_frame_from_its_lowest_port(self):
        p = self.start(ports=("0/2", "1/0"), wake=True)
        self.assertEqual(os.stat(self.wake).st_mode & 0o777, 0o600)          # only ours to write to
        self.poke()
        r, _, _ = select.select([p.stdout], [], [], 2)
        self.assertTrue(r, "no wake reached the device")
        # header only: to the device (7), from our side (519), port 1/0 (byte 1) both ways, 0x01 0x00, no frame after it
        self.assertEqual(p.stdout.readline().decode().split(), ["frame", "7", "519", "1", "1", "0100"])
        for w in self.wires.values():                                          # nothing of it on any wire
            w.settimeout(0.1)
            with self.assertRaises(socket.timeout):
                w.recv(2000)
        self.say("exit 0")
        self.assertEqual(p.wait(5), 0)
        end = time.monotonic() + 2
        while os.path.exists(self.wake) and time.monotonic() < end:
            time.sleep(0.01)
        self.assertFalse(os.path.exists(self.wake))                           # nothing left behind

    def test_wake_requests_that_wait_together_are_one_wake(self):
        p = self.start(ports=("0/0",), wake=True)
        runner = self.packet_path()
        os.kill(runner, signal.SIGSTOP)                                      # the runner paused: five requests wait for it
        try:
            self.poke(5)
            time.sleep(0.1)
        finally:
            os.kill(runner, signal.SIGCONT)
        self.assertEqual(p.stdout.readline().decode().split(), ["frame", "7", "519", "0", "0", "0100"])
        r, _, _ = select.select([p.stdout], [], [], 0.3)
        self.assertFalse(r, "one request, one wake")

    def test_a_wake_socket_that_cannot_be_made_is_said_and_the_device_runs(self):
        p = self.start(ports=("0/0",), wake="/nonexistent-twinax-iol-dir/wake.sock", stderr=subprocess.PIPE)   # start() read its "ready"
        self.say(f"send 0 {b'still carried'.hex()}")
        self.wires["0/0"].settimeout(2)
        self.assertEqual(self.wires["0/0"].recv(2000), b"still carried")       # its links work, only the wake is missing
        self.say("exit 0")
        self.assertEqual(p.wait(5), 0)
        self.assertIn(b"no keystroke wake", p.stderr.read())

    def test_without_wake_no_socket_is_made(self):
        self.start(ports=("0/0",))
        self.assertFalse(os.path.exists(self.wake))

    @unittest.skipIf(os.getuid() == 0, "root writes anywhere")
    def test_a_folder_that_cannot_be_made_is_said_with_its_reason(self):
        """Soak of 12-27: /tmp was full, and the device said another user had made its folder."""
        tmp = tempfile.mkdtemp()
        os.mkdir(os.path.join(tmp, "shut"), 0o500)
        r = subprocess.run(self.RUN + ["run", "--id", "7", "--bridge", "519", "--netio", os.path.join(tmp, "shut", "n"), "--", "/bin/true"], cwd=tmp, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Permission denied", r.stderr)

    def test_a_binary_that_cannot_run_is_said_and_is_a_failure(self):
        tmp = tempfile.mkdtemp()
        r = subprocess.run(self.RUN + ["run", "--id", "7", "--bridge", "519", "--netio", os.path.join(tmp, "n"), "--", "/nonexistent/iol"], cwd=tmp, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("/nonexistent/iol", r.stderr)


@unittest.skipUnless(os.access(EXE, os.X_OK), "twinax-iol is not built for this processor")
class Native(Both, unittest.TestCase):
    RUN = [EXE]

    def helpers(self):
        """The runner's own processes beside the device: {pid: parent pid} of every process running our binary on this netio."""
        got = {}
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                if os.path.realpath(f"/proc/{d}/exe") == os.path.realpath(EXE) and self.netio.encode() in open(f"/proc/{d}/cmdline", "rb").read():
                    got[int(d)] = int(open(f"/proc/{d}/stat").read().rsplit(")", 1)[1].split()[1])
            except OSError:
                pass
        return got

    def packet_path(self):
        h = self.helpers()
        return next(k for k in h if h[k] in h)                               # the keeper's child carries the packets

    def test_nothing_of_ours_is_the_devices_parent(self):
        """The spec's rule for every native helper: it never owns a device. What the caller started IS the device."""
        p = self.start(ports=("0/0",))
        self.assertEqual(os.path.realpath(f"/proc/{p.pid}/exe"), os.path.realpath(sys.executable))       # the stand-in device itself
        self.assertEqual(int(open(f"/proc/{p.pid}/stat").read().rsplit(")", 1)[1].split()[1]), os.getpid())  # its parent: who started it
        h = self.helpers()
        self.assertEqual(len(h), 2, h)                                       # the keeper and its worker, beside it
        self.assertNotIn(p.pid, h.values())                                  # neither is the device's child either

    def test_every_helper_killed_leaves_the_device_running_with_its_console(self):
        p = self.start(ports=("0/0",))
        h = self.helpers()
        keeper = next(k for k in h if h[k] not in h)
        os.kill(keeper, signal.SIGKILL)                                      # the keeper first: nobody starts a worker again
        for k in h:
            if k != keeper:
                try:
                    os.kill(k, signal.SIGKILL)
                except ProcessLookupError:
                    pass                                                     # the worker never outlives its keeper
        time.sleep(0.3)
        self.assertEqual(self.helpers(), {})
        self.assertIsNone(p.poll(), "the device died with its helper")
        self.say("exit 9")                                                   # its console is its own: it still reads its keys
        self.assertEqual(p.wait(5), 9)

    def test_the_helpers_end_when_the_device_has_ended(self):
        p = self.start(ports=("0/0",))
        self.assertEqual(len(self.helpers()), 2)
        p.kill(); p.wait()
        end = time.monotonic() + 2
        while self.helpers() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(self.helpers(), {})                                 # nothing left running, and our socket is gone
        self.assertFalse(os.path.exists(os.path.join(self.netio, "519")))

    def test_the_wake_survives_a_crash_of_the_packet_path(self):
        p = self.start(ports=("0/0",), wake=True)
        h = self.helpers()
        os.kill(next(k for k in h if h[k] in h), signal.SIGKILL)              # the worker; the keeper holds the wake socket
        line = None
        for _ in range(20):                                                   # a new worker takes the wakes on the same socket
            self.poke()
            r, _, _ = select.select([p.stdout], [], [], 0.1)
            if r:
                line = p.stdout.readline().decode().split()
                break
        self.assertEqual(line, ["frame", "7", "519", "0", "0", "0100"])
        self.assertIsNone(p.poll())

    def test_a_crash_of_the_packet_path_leaves_the_device_running_and_frames_flow_again(self):
        """Review M4: the packet path crashing (a panic aborts) must not take the device, its running config, with it."""
        p = self.start(ports=("0/0",))
        h = self.helpers()
        worker = next(k for k in h if h[k] in h)                             # the keeper's child carries the packets
        os.kill(worker, signal.SIGKILL)
        time.sleep(0.5)
        self.assertIsNone(p.poll(), "the device died with its packet path")
        w = self.wires["0/0"]
        for _ in range(20):                                  # a new worker carries frames on the same sockets and taps
            w.send(b"after the crash")
            r, _, _ = select.select([p.stdout], [], [], 0.1)
            if r:
                break
        line = p.stdout.readline().decode().split()
        self.assertEqual(bytes.fromhex(line[6]), b"after the crash")
        self.say(f"send 0 {b'and back'.hex()}")
        w.settimeout(2)
        self.assertEqual(w.recv(2000), b"and back")


class Python(Both, unittest.TestCase):
    RUN = [sys.executable, PY]

    def packet_path(self):
        return self.p.pid                                                    # the runner itself (the device is its child)


class Format(unittest.TestCase):
    def test_header_and_netmap_golden_bytes(self):
        sys.path.insert(0, os.path.dirname(PY))
        import iolrun
        self.assertEqual(iolrun.pack(519, 7, 16, 16, b"\xaa\xbb"), bytes([2, 7, 0, 7, 16, 16, 1, 0, 0xaa, 0xbb]))
        self.assertEqual(iolrun.unpack(iolrun.pack(7, 519, 1, 1, b"frame")), (7, 519, 1, 1, b"frame"))
        self.assertEqual([iolrun.port_byte(p) for p in ("0/0", "1/0", "0/1", "3/15", "15/15")], [0, 1, 16, 243, 255])
        self.assertEqual(iolrun.netmap(7, 519, ["0/0", "0/1"]), "7:0/0 519:0/0\n7:0/1 519:0/1\n")
        with self.assertRaises(ValueError):
            iolrun.port_byte("16/0")


if __name__ == "__main__":
    unittest.main()

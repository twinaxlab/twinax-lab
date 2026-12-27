"""The low findings of the final audit in the shipped programs (Duet A-203, A-402, A-404), each run for real. A-403: native/console/tests/drain.rs."""
import os, pty, re, signal, socket, struct, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.join(HERE, "..", "..")
sys.path[:0] = [os.path.join(TOP, "agent")]
import conrecd  # noqa: E402

ARCH = os.uname().machine
CONSOLE, VPCS, TERM = (os.path.join(TOP, p) for p in (f"agent/bin/{ARCH}/twinax-console", f"agent/bin/{ARCH}/vpcs", f"bin/{ARCH}/twinax-term"))
LAB = "11111111-2222-4333-8444-%012d"


class Recorder(unittest.TestCase):
    def start(self, **env):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.d, self.ctl = t.name, t.name + "/c.sock"
        e = {**os.environ, "TWINAX_CONSOLE_ROOT": self.d + "/root", "TWINAX_CONSOLE_CTL": self.ctl, "TWINAX_AGENT_DIR": self.d + "/agent", **env}
        e.pop("NOTIFY_SOCKET", None)
        os.mkdir(self.d + "/root")
        p = subprocess.Popen([CONSOLE], env=e, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        end = time.time() + 10
        while not self.ask(op="ping") and time.time() < end:
            time.sleep(0.02)

    def ask(self, timeout=20, **req):
        return conrecd.call(req, ctl=self.ctl, timeout=timeout)

    def device(self, n, serve="auto"):
        sock = f"{self.d}/dev{n}.sock"
        r = self.ask(op="attach", lab=LAB % n, node=1, upstream={"listen": sock}, serve=serve, boot="new")
        c = socket.socket(socket.AF_UNIX)
        self.addCleanup(c.close)
        c.connect(sock)
        return c, r["serve"]

    @unittest.skipIf(os.geteuid() == 0, "root writes in any folder")
    def test_what_a_quiet_device_printed_while_the_disk_was_full_is_recorded_once_there_is_room(self):
        """A-402"""
        self.start()
        os.chmod(self.d + "/root", 0o500)                                     # nothing can be written
        self.addCleanup(os.chmod, self.d + "/root", 0o700)
        dev, _ = self.device(1)
        dev.sendall(b"the last line\r\nR1#")
        time.sleep(1)
        os.chmod(self.d + "/root", 0o700)
        end = time.time() + 12
        def text():
            return b"".join(open(os.path.join(p, f), "rb").read() for p, _, fs in os.walk(self.d + "/root") for f in fs if f.endswith(".log"))
        while b"R1#" not in text() and time.time() < end:                     # the file itself: asking the recorder would have it look
            time.sleep(0.2)
        self.assertIn(b"the last line\r\nR1#", text())


class Terminal(unittest.TestCase):
    def test_a_slow_browser_gets_the_last_output_and_the_goodbye(self):
        """A-404"""
        with socket.socket() as srv:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
            srv.bind(("127.0.0.1", 0)); srv.listen(1)
            br = socket.socket(); br.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
            br.connect(srv.getsockname())
            ws, _ = srv.accept()
        self.addCleanup(br.close)
        ws.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
        m, s = pty.openpty()
        prog = subprocess.Popen(["sh", "-c", "stty -opost; seq 1 60000; echo THE END"], stdin=s, stdout=s, stderr=s, start_new_session=True)
        os.close(s)
        t = subprocess.Popen([TERM, str(ws.fileno()), str(m), "pty"], pass_fds=[ws.fileno(), m])
        ws.close(); os.close(m)
        time.sleep(1)
        got, br_end = b"", time.time() + 30
        br.settimeout(10)
        br.sendall(b"\x82\x81\0\0\0\0x")                                      # a key typed meanwhile
        while time.time() < br_end:
            x = br.recv(65536)
            if not x:
                break
            got += x
        text, o, closed = b"", 0, False
        while o + 2 <= len(got):
            op, n, h = got[o] & 15, got[o + 1] & 127, 2
            if n == 126:
                n, h = struct.unpack(">H", got[o + 2:o + 4])[0], 4
            elif n == 127:
                n, h = struct.unpack(">Q", got[o + 2:o + 10])[0], 10
            text += got[o + h:o + h + n] if op == 2 else b""
            closed = closed or op == 8
            o += h + n
        self.assertEqual((text[-8:].strip(), closed), (b"THE END", True))
        prog.wait(10)
        self.assertEqual(t.wait(10), 0)


@unittest.skipUnless(os.path.exists(VPCS), "no VPCS here")
class Vpcs(unittest.TestCase):
    def mac(self, n):
        with tempfile.TemporaryDirectory() as d, socket.create_server(("127.0.0.1", 0)) as f:
            port = f.getsockname()[1]
            f.close()
            p = subprocess.Popen([VPCS, "-m", str(n), "-N", "PC", "-i", "1", "-p", str(port)], cwd=d, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                end, b = time.time() + 15, b""
                while time.time() < end:
                    try:
                        s = socket.create_connection(("127.0.0.1", port), 1)
                        break
                    except OSError:
                        time.sleep(0.1)
                with s:
                    s.settimeout(1)
                    while time.time() < end and not re.search(rb"([0-9a-f]{2}:){5}[0-9a-f]{2}", b):
                        for c in b"\rshow ip all\r":                       # one key at a time: it takes no more
                            s.sendall(bytes([c]))
                            time.sleep(0.02)
                        try:
                            while True:
                                b += s.recv(65536)
                        except socket.timeout:
                            pass
                return re.search(rb"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", b)[0].decode()
            finally:
                p.kill()
                p.wait()
                for pid in filter(str.isdigit, os.listdir("/proc")):      # the one that serves the port left for a session of its own
                    try:
                        with open(f"/proc/{pid}/cmdline", "rb") as c:
                            if c.read().split(b"\0")[:-1][-2:] == [b"-p", str(port).encode()]:
                                os.kill(int(pid), signal.SIGKILL)
                    except OSError:
                        pass

    def test_devices_1_and_257_of_a_lab_have_addresses_of_their_own(self):
        """A-203"""
        self.assertEqual([self.mac(n) for n in (1, 255, 257, 513)], ["00:50:79:66:68:01", "00:50:79:66:68:ff", "00:50:79:66:69:01", "00:50:79:66:6a:01"])


if __name__ == "__main__":
    unittest.main()

import importlib.util, os, re, socket, sys, threading, time, unittest
import unittest.mock

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
spec = importlib.util.spec_from_file_location("console_io_core", os.path.join(HERE, "..", "..", "core.py"))
core = importlib.util.module_from_spec(spec)
with unittest.mock.patch("os.makedirs"):                  # its data folders are the server's
    spec.loader.exec_module(core)


def vpcs_like():
    """A console that behaves as VPCS's does (measured on EVE's vpcs, fixes6): telnet options at connect, what is typed
    before the Enter's prompt is dropped, the prompt 0.1 s after the Enter, a ping answered 20 ms after its line.
    -> (port, the server's thread)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=talk, args=(c,), daemon=True).start()

    def talk(c):
        try:
            c.sendall(b"\xff\xfb\x01\xff\xfb\x03\x1b]0;VPC\x07")
            buf, woke = b"", False
            while True:
                got = c.recv(4096)
                if not got:
                    return
                buf += got
                while b"\r" in buf:
                    line, buf = buf.split(b"\r", 1)
                    if not woke:                  # before its prompt: the Enter wakes it, anything typed with it is lost
                        woke, buf = True, b""
                        time.sleep(0.1)
                        c.sendall(b"\r\n\rPC1> ")
                        break
                    c.sendall(line + b"\r\n")
                    if line.startswith(b"ping"):
                        time.sleep(0.02)
                        c.sendall(b"84 bytes from 10.77.0.2 icmp_seq=1 ttl=64 time=0.4 ms\r\n")
                        time.sleep(0.5)       # VPCS waits out its interval before the next prompt
                    c.sendall(b"\r\nPC1> ")
        except OSError:
            pass
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    return srv, t


def busy_vpcs(tail_s=1.0):
    """One VPCS shared by every connection, as the real one is (fixes7, measured on EVE's vpcs on server-1): a ping's
    reply 20 ms after its line, then `tail_s` (its interval) before its prompt; what is typed during that tail is lost and
    the tail ends in `Bad command: "pipe2 failed"` and a prompt; an Enter at its prompt gives a fresh one 0.1 s later.
    -> (server socket, its thread)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    st = {"busy_until": 0.0, "garbled": False}
    lock, conns = threading.Lock(), []

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            conns.append(c)
            threading.Thread(target=talk, args=(c,), daemon=True).start()

    def end_tail(c, at):                          # VPCS's screen: every client of the console sees it
        time.sleep(max(0, at - time.time()))
        with lock:
            if st["busy_until"] != at:
                return
            st["busy_until"], garbled, st["garbled"] = 0.0, st["garbled"], False
        for x in list(conns):
            try:
                x.sendall((b'\r\n\rPC1> pipe2 failed\r\nBad command: "pipe2 failed". Use ? for help.\r\n' if garbled else b"")
                          + b"\r\n\rPC1> ")
            except OSError:
                pass

    def talk(c):
        try:
            c.sendall(b"\xff\xfb\x01\xff\xfb\x03\x1b]0;VPC\x07")
            buf = b""
            while True:
                got = c.recv(4096)
                if not got:
                    return
                with lock:
                    if time.time() < st["busy_until"]:        # inside a ping's tail: lost, and garbles the tail's end
                        st["garbled"] = True
                        threading.Thread(target=end_tail, args=(c, st["busy_until"]), daemon=True).start()
                        continue
                buf += got
                while b"\r" in buf:
                    line, buf = buf.split(b"\r", 1)
                    if not line:
                        time.sleep(0.1)
                        c.sendall(b"\r\n\rPC1> ")
                        continue
                    c.sendall(line + b"\r\n")
                    if line.startswith(b"ping"):
                        count = int((re.search(rb"-c (\d+)", line) or [0, b"1"])[1])
                        for k in range(count):
                            time.sleep(0.02)
                            c.sendall(b"84 bytes from 10.77.0.2 icmp_seq=%d ttl=64 time=0.4 ms\r\n" % (k + 1))
                            if k + 1 < count:
                                time.sleep(tail_s)
                        with lock:
                            st["busy_until"] = at = time.time() + tail_s
                        threading.Thread(target=end_tail, args=(c, at), daemon=True).start()
                    else:
                        c.sendall(b"\r\nPC1> ")
        except OSError:
            pass
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    return srv, t


def starting_vpcs(start_s=1.2):
    """A VPCS still starting (2026-12-02, live): it accepts the console connection but reads nothing for `start_s`, then
    prints its banner and prompt and answers lines. What was typed before that is lost."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)

    def talk(c):
        try:
            c.settimeout(start_s)
            t_end = time.time() + start_s
            while time.time() < t_end:                    # starting: whatever comes in is thrown away
                try:
                    if not c.recv(4096):
                        return
                except socket.timeout:
                    break
            c.settimeout(None)
            c.sendall(b"Welcome to Virtual PC Simulator\r\n\r\nVPCS> ")
            buf = b""
            while True:
                got = c.recv(4096)
                if not got:
                    return
                buf += got
                while b"\r" in buf:
                    line, buf = buf.split(b"\r", 1)
                    c.sendall(line + b"\r\n" + (b"Checking for duplicate address...\r\n" if line.startswith(b"ip ") else b"") + b"\r\nVPCS> ")
        except OSError:
            pass

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=talk, args=(c,), daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()
    return srv


class CommandWaitsForThePrompt(unittest.TestCase):
    """A command sent to a device whose console does not read yet was lost: `ip 10.77.0.1/24` 0.4 s after a fixed wait,
    while VPCS was still starting, never taken (2026-12-02, 1 restart in 12). It is typed after the prompt now."""
    def test_a_command_to_a_starting_console_is_taken(self):
        srv = starting_vpcs(1.2)
        try:
            out = core.console_io(1, 1, send="ip 10.77.0.1/24", wait=1.0, target=("127.0.0.1", srv.getsockname()[1]))
            self.assertIn("ip 10.77.0.1/24", out)
            self.assertIn("Checking for duplicate address", out)
        finally:
            srv.close()

    def test_a_console_at_its_prompt_costs_no_wait(self):
        srv, _ = vpcs_like()
        try:
            t0 = time.time()
            out = core.console_io(1, 1, send="ping 10.77.0.2 -c 1", wait=2, target=("127.0.0.1", srv.getsockname()[1]),
                                  until=re.compile(r"bytes from"))
            self.assertIn("84 bytes from", out)
            self.assertLess(time.time() - t0, 0.4)
        finally:
            srv.close()


class NoEnterIntoAQuestion(unittest.TestCase):
    """Readers 12-15, Q7: the Enter that wakes a console (a check, an experiment, the saved config's push, node/exec, a
    move) went into whatever a person had left there: `reload`'s [confirm] among it."""
    def talk(self, screen, **kw):
        import conrecm
        srv, typed, served = socket.socket(), bytearray(), kw.pop("served", True)
        answer = kw.pop("answer", b"\r\nPC1> ")
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)

        def serve():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                threading.Thread(target=device, args=(c,), daemon=True).start()

        def device(c):
            with c:
                try:
                    while True:
                        got = c.recv(4096)
                        if not got:
                            return
                        typed.extend(got)
                        c.sendall(answer * got.count(b"\r"))
                except OSError:
                    pass
        threading.Thread(target=serve, daemon=True).start()
        record = lambda lab_id, n, boot=None, offset=0, limit=0, target=None: {"boot": 1, "offset": 0, "next": len(screen), "data": screen,
                                                                  "info": [{"n": 1, "bytes": len(screen), "dropped": 0}]}
        patch = unittest.mock.patch
        with patch.object(core, "runs_in", lambda t, n: "lab"), patch.object(conrecm, "served", lambda *a: served), \
                patch.object(conrecm, "here", lambda *a: True, create=True), patch.object(conrecm, "read", record):
            try:
                return core.console_io(1, 1, wait=0.4, target=("127.0.0.1", srv.getsockname()[1]), **kw), typed
            except core.Fail as e:
                return e, typed
            finally:
                srv.close()

    def test_it_is_refused_in_words_and_nothing_is_typed(self):
        for screen in (b"R1#reload\r\nProceed with reload? [confirm]", b"R1#write era"):
            for send in (None, "ping 10.77.0.2 -c 1"):
                r, typed = self.talk(screen, send=send)
                self.assertIsInstance(r, core.Fail, screen)
                self.assertIn(screen.split(b"\n")[-1].decode(), r.msg)
                time.sleep(0.05)
                self.assertEqual(bytes(typed), b"", screen)

    def test_a_question_the_enter_brings_up_is_not_typed_into_either(self):
        """V8: the look was taken once; IOS's setup question got an Enter each second and then the command itself."""
        for answer in (b"\r\nWould you like to enter the initial configuration dialog? [yes/no]: ", b"\r\nProceed with reload? [confirm]"):
            for served in (True, False):
                r, typed = self.talk(b"Press RETURN to get started!", send="ping 10.0.0.1", answer=answer, served=served)
                self.assertIsInstance(r, core.Fail, answer)
                self.assertIn(answer.decode().strip()[-50:], r.msg)
                self.assertEqual(bytes(typed), b"\r", answer)

    def test_a_prompt_a_command_still_at_work_and_a_dialogs_own_answer_are_typed_as_before(self):
        for screen in (b"R1#", b"booting\r\nPC1> ", b"R1#show running-config\r\n", b""):
            self.assertIn("PC1>", self.talk(screen)[0])
        r, typed = self.talk(b"Proceed with reload? [confirm]", send="", wake=False)            # the caller answers the question
        self.assertEqual((r, bytes(typed)), ("\nPC1> ", b"\r"))
        self.assertIn("PC1>", self.talk(b"Proceed with reload? [confirm]", served=False)[0])   # no recorder: not known


def dropping_vpcs(busy_s=0.6, ran=None):
    """VPCS busy right after its prompt (checking a new address, 12-02 smoke): typed characters are thrown away but the
    Enter still gives a bare prompt. Then it answers lines. `ran` collects the commands it really ran."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)

    def talk(c):
        try:
            got = c.recv(4096)                            # the wake's Enter
            c.sendall(b"\r\nVPCS> ")
            busy_until, buf = time.time() + busy_s, b""
            while True:
                got = c.recv(4096)
                if not got:
                    return
                if time.time() < busy_until:
                    if b"\r" in got:
                        c.sendall(b"\r\nVPCS> ")          # its characters lost, the Enter answered
                    continue
                buf += got
                while b"\r" in buf:
                    line, buf = buf.split(b"\r", 1)
                    (ran if ran is not None else []).append(line.decode())
                    c.sendall(line + b"\r\n\r\n84 bytes from 10.77.0.2 icmp_seq=1 ttl=64 time=0.4 ms\r\n\r\nVPCS> ")
        except OSError:
            pass

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=talk, args=(c,), daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()
    return srv


class DroppedCommandIsTypedAgain(unittest.TestCase):
    """12-02 smoke test_workbook_run (twice in 70 runs): the ping came back as "\\nVPCS> " only, never echoed: the device
    dropped it. A bare prompt with no echo for a second = not read, typed once more; it runs exactly once."""
    def test_a_dropped_command_runs_once(self):
        ran = []
        srv = dropping_vpcs(0.3, ran)
        try:
            out = core.console_io(1, 1, send="ping 10.77.0.2 -c 1", wait=4, target=("127.0.0.1", srv.getsockname()[1]),
                                  until=re.compile(r"bytes from"))
            self.assertIn("84 bytes from", out)
            self.assertEqual(ran, ["ping 10.77.0.2 -c 1"])
        finally:
            srv.close()

    def test_a_command_with_output_is_never_typed_twice(self):
        ran = []
        srv = dropping_vpcs(0.0, ran)
        try:
            core.console_io(1, 1, send="ping 10.77.0.2 -c 1", wait=2.5, target=("127.0.0.1", srv.getsockname()[1]))
            self.assertEqual(ran, ["ping 10.77.0.2 -c 1"])
        finally:
            srv.close()


class ReadEndsAtTheAnswer(unittest.TestCase):
    """fixes5 live (PCs loop): every round's "reach" was 2.43-2.46 s whatever happened: the console read always lasted its
    whole window (0.4 s wake + wait_s 2), and the first ping already had its reply. With `until` the read ends at the
    answer, and the wake ends at the fresh prompt (at most the same 0.4 s)."""
    def test_until_ends_the_read_at_the_answer_and_without_it_the_window_is_kept(self):
        srv, _ = vpcs_like()
        try:
            port = srv.getsockname()[1]
            t0 = time.time()
            out = core.console_io(1, 1, send="ping 10.77.0.2 -c 1", wait=2, target=("127.0.0.1", port),
                                  until=re.compile(r"bytes from|not reachable|timeout"))
            took = time.time() - t0
            self.assertIn("84 bytes from 10.77.0.2", out)
            self.assertLess(took, 0.4)                    # 0.1 s prompt + 20 ms reply, not 2 s
            t0 = time.time()
            out = core.console_io(1, 1, send="ping 10.77.0.2 -c 1", wait=1.0, target=("127.0.0.1", port))
            self.assertGreaterEqual(time.time() - t0, 1.0)  # no `until`: the same full window as before
            self.assertIn("84 bytes from", out)
            t0 = time.time()                              # the echo first: a reply already on the screen never ends it
            out = core.console_io(1, 1, send="show ip", wait=1.0, target=("127.0.0.1", port), until=re.compile("bytes from"))
            self.assertGreaterEqual(time.time() - t0, 1.0)
        finally:
            srv.close()

    def test_the_next_command_waits_for_the_device_a_read_left_inside_its_ping(self):
        """fixes7 (batch 0.7.3 live, `eve-restart-loop.py --calibrate` round 1, "PC1 does not reach PC2 after the cleanup's
        window"): the reach ping's read ended at its reply (`until`), VPCS then waits out its ping interval (1 s) before its
        prompt, and the loop's next ping 0.2 s later was typed into that: VPCS printed `Bad command: "pipe2 failed"` and
        never pinged. The wiring was right all along. The next conversation on that console now waits for its prompt."""
        srv, _ = busy_vpcs(tail_s=1.0)
        try:
            port = srv.getsockname()[1]
            for until in (None, re.compile(r"bytes from|not reachable|timeout")):
                t0 = time.time()
                out = core.console_io(1, 1, send="ping 10.77.0.2 -c 1", wait=2, target=("127.0.0.1", port),
                                      until=re.compile(r"bytes from|not reachable|timeout"))
                self.assertIn("bytes from", out)
                self.assertLess(time.time() - t0, 0.4)    # the answer still comes at the reply, not after the tail
                out = core.console_io(1, 1, send="ping 10.77.0.2 -c 2", wait=3, target=("127.0.0.1", port), until=until)
                self.assertNotIn("pipe2 failed", out)
                self.assertIn("bytes from", out)
                time.sleep(1.2)                           # the second ping's own tail, before the next pair
        finally:
            srv.close()

    def test_a_bad_until_is_refused(self):
        with unittest.mock.patch.object(core, "need_lab", lambda u: "/x.yaml"), \
             unittest.mock.patch.object(core, "lab_uuid", lambda *a: "lab"), \
             unittest.mock.patch.object(core, "_remote_node", lambda *a: (unittest.mock.Mock(**{"CTL.is_running_remote.return_value": True}),
                                                                          {"reason": "", "host": "h", "port": 1})):
            for bad in ("(", "a{99999999999999999999}"):                     # the second is an OverflowError, not a re.error
                with self.subTest(bad), self.assertRaises(core.Fail) as e:
                    core.node_exec({"tenant": 1}, "", {"node": 1, "command": "ping", "until": bad})
                self.assertIn("until", e.exception.msg)
                with self.subTest(bad), unittest.mock.patch.object(core, "console_io", lambda *a, **k: "x"), \
                     unittest.mock.patch.object(core, "lab_nodes", lambda lab: {"1": {"name": "R1"}}):       # one bad task never ends the others
                    r = core.lab_check({"tenant": 1}, "", {"checks": [{"node": 1, "command": "ping", "expect": bad}, {"node": 1, "command": "ping", "expect": "x"}]})
                    self.assertEqual([False, True], [c["pass"] for c in r["results"]])

    def test_the_workbook_checks_at_the_privileged_prompt(self):
        """A28 (12-21): a workbook check typed into the console in whatever mode it was."""
        asked = []
        with unittest.mock.patch.object(core, "need_lab", lambda u: "/x.yaml"), \
             unittest.mock.patch.object(core, "lab_uuid", lambda *a: "lab"), \
             unittest.mock.patch.object(core, "_remote_node", lambda *a: (unittest.mock.Mock(**{"CTL.is_running_remote.return_value": True}),
                                                                          {"reason": "", "host": "h", "port": 1})), \
             unittest.mock.patch.object(core, "lab_nodes", lambda lab: {"1": {"name": "HQ", "template": "vios"}}), \
             unittest.mock.patch.object(core, "console_io", lambda *a, **k: "HQ>show crypto ikev2 sa\n% Invalid input\n"), \
             unittest.mock.patch.object(core, "check_io", lambda *a: asked.append(a) or "show crypto ikev2 sa\nREADY\n", create=True):
            r = core.lab_check({"tenant": 1}, "", {"checks": [{"node": 1, "command": "show crypto ikev2 sa", "expect": "READY"}]})
        self.assertEqual([True], [c["pass"] for c in r["results"]])
        self.assertEqual([a[2:5] for a in asked], [("lab", "vios", "show crypto ikev2 sa")])


def monitor_like(seen):
    """A console in QEMU's monitor mode as snapshots.monitor drives it: Ctrl-A c gives `(qemu)`, a line is echoed and
    answered. `seen` gets the time of every connection."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            seen.append(time.time())
            threading.Thread(target=talk, args=(c,), daemon=True).start()

    def talk(c):
        buf = b""
        try:
            while True:
                got = c.recv(4096)
                if not got:
                    return
                buf += got
                while True:
                    if buf.startswith(b"\x01c"):
                        buf = buf[2:]
                        c.sendall(b"QEMU monitor\r\n(qemu) ")
                    elif b"\r" in buf:
                        line, buf = buf.split(b"\r", 1)
                        c.sendall(line + b"\r\nVM status: running\r\n(qemu) ")
                    else:
                        break
        except OSError:
            pass
    threading.Thread(target=serve, daemon=True).start()
    return srv


class OneLockPerConsole(unittest.TestCase):
    """fixes9 review, item 5: a snapshot's QEMU monitor took _console_locks[(tenant, node)], console_io the lock of
    (tenant, node, target): two locks, so a readiness check, a push or node/exec could type into the monitor (where `quit`,
    `stop` and `q` are commands). Both take core.console_lock now, which a read left inside a command still holds."""
    def snapshots(self):
        import types
        with unittest.mock.patch.dict(sys.modules, {"core": core, "live": types.ModuleType("live"), "engine": types.ModuleType("engine")}):
            spec = importlib.util.spec_from_file_location("snapshots_console_test", os.path.join(HERE, "..", "..", "snapshots.py"))
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
        return m

    def test_the_monitor_waits_for_a_conversation_on_the_console_and_its_finish(self):
        snap, seen = self.snapshots(), []
        srv, _ = busy_vpcs(tail_s=1.0)
        mon = monitor_like(seen)
        ports = [srv.getsockname()[1], mon.getsockname()[1]]
        try:
            with unittest.mock.patch.object(core, "console_dial", lambda t, n, lab=None: ports.pop(0)):
                out = core.console_io(1, 7, send="ping 10.77.0.2 -c 1", wait=2, until=re.compile(r"bytes from|not reachable|timeout"))
                answered = time.time()
                self.assertIn("bytes from", out)                  # the console stays this conversation's for the ping's tail
                got = snap.monitor(1, 7, "info status", timeout=2)
            self.assertEqual(got, "VM status: running")
            self.assertGreaterEqual(seen[0] - answered, 0.7)       # the monitor only after the device's prompt was back
        finally:
            srv.close()
            mon.close()

    def test_one_lock_per_console(self):
        self.assertIs(core.console_lock(1, 7), core.console_lock("1", "7"))
        self.assertIsNot(core.console_lock(1, 7), core.console_lock(1, 8))
        self.assertIsNot(core.console_lock(1, 7), core.console_lock(1, 7, ("10.0.0.2", 32769)))   # a member's device


class NoThreadForTheFinish(unittest.TestCase):
    """fixes9 review, item 6: when the finish thread could not be started, the console lock was never given back and the
    socket never closed: every later conversation on that node waited for ever."""
    def test_the_lock_is_given_back_and_the_socket_closed(self):
        a, b = socket.socketpair()
        self.addCleanup(b.close)

        def io(*args, left=None, lab_id=None):
            left((a, b"", time.time() + 1))
            return "the answer"

        class NoThread:
            def __init__(self, *args, **kw):
                pass

            def start(self):
                raise RuntimeError("can't start new thread")
        with unittest.mock.patch.object(core, "_console_io", io), unittest.mock.patch.object(core.threading, "Thread", NoThread):
            out = core.console_io(1, 9, send="ping 10.77.0.2 -c 1", wait=2, until=re.compile("bytes from"))
        self.assertEqual(out, "the answer")
        self.assertEqual(a.fileno(), -1)                          # closed
        lock = core._console_locks[("1", "9", None)]
        self.assertTrue(lock.acquire(blocking=False))             # given back
        lock.release()


if __name__ == "__main__":
    unittest.main()

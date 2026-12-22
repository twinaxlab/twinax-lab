"""The graceful stop of a QEMU guest (agent/qstop.py, the device unit's ExecStop)."""
import json, os, socket, sys, tempfile, threading, time, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
import launcher, qstop


class Qemu:
    """QEMU's side of a QMP socket: greets, answers, and on system_powerdown either ends (closes) or ignores it."""
    def __init__(self, honours=True, answers=True, status="running", event=b""):
        self.path = os.path.join(tempfile.mkdtemp(), "qmp.sock")
        self.honours, self.answers, self.got, self.status, self.event = honours, answers, [], status, event
        self.srv = socket.socket(socket.AF_UNIX); self.srv.bind(self.path); self.srv.listen(1)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        c, _ = self.srv.accept()
        f = c.makefile("rwb", buffering=0)
        if not self.answers:
            time.sleep(30); return
        f.write(b'{"QMP": {"version": {}}}\n')
        for line in f:
            cmd = json.loads(line)["execute"]; self.got.append(cmd)
            f.write(b'{"timestamp": {}, "event": "POWERDOWN"}\n' if cmd == "system_powerdown" else self.event if cmd == "query-status" else b"")
            f.write(json.dumps({"return": {"status": self.status} if cmd == "query-status" else {}}).encode() + b"\n")
            if (cmd == "system_powerdown" and self.honours) or cmd == "quit":
                time.sleep(0.1); c.close(); return


class Stop(unittest.TestCase):
    def test_a_guest_that_honours_the_button_is_waited_for_and_no_longer(self):
        q = Qemu()
        t = time.monotonic()
        self.assertEqual(qstop.powerdown(q.path, 5.0), "gone")
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertEqual(q.got, ["qmp_capabilities", "query-status", "system_powerdown"])

    def test_a_guest_paused_for_its_last_copy_is_ended_at_once_never_waited_for(self):
        """Review 6, item 6: a graceful guest on a member shut down and paused before its last disk copy; its unit's stop
        pressed the button of a paused guest and waited the whole grace time, then killed it."""
        q = Qemu(honours=False, status="paused")
        t = time.monotonic()
        self.assertEqual(qstop.powerdown(q.path, 5.0), "gone")
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertEqual(q.got, ["qmp_capabilities", "query-status", "quit"])

    def test_an_event_with_an_error_is_never_taken_for_an_answer(self):
        """Review 12-11, item 3: a failed copy's BLOCK_JOB_COMPLETED (it carries "error") reaches the device's own socket
        since the copies have theirs; read as query-status's answer, a paused guest got the button instead of quit."""
        q = Qemu(honours=False, status="paused",
                 event=b'{"timestamp": {}, "event": "BLOCK_JOB_COMPLETED", "data": {"device": "twinax-nd0", "error": "No space"}}\n')
        self.assertEqual(qstop.powerdown(q.path, 5.0), "gone")
        self.assertEqual(q.got, ["qmp_capabilities", "query-status", "quit"])

    def test_a_guest_that_ignores_it_costs_the_wait_and_never_more(self):
        q = Qemu(honours=False)
        t = time.monotonic()
        self.assertEqual(qstop.powerdown(q.path, 0.4), "ignored")
        self.assertLess(time.monotonic() - t, 1.0)

    def test_no_socket_or_a_silent_qemu_never_blocks_a_stop(self):
        t = time.monotonic()
        self.assertEqual(qstop.powerdown("/nonexistent/qmp.sock", 5.0), "unreachable")
        self.assertEqual(qstop.powerdown(Qemu(answers=False).path, 0.3), "unreachable")
        self.assertLess(time.monotonic() - t, 1.5)


class Unit(unittest.TestCase):
    E = {"lab": "9858adcd-4628-4df5-a179-9106e3c27500", "node": 2, "type": "qemu", "ram": 1024, "cpu": 1}

    def test_only_a_type_that_honours_the_button_has_the_ask_in_its_unit(self):
        plain = launcher.unit_command(self.E, "/wd", ["qemu"])
        self.assertFalse([a for a in plain if a.startswith("ExecStop=")])                    # vIOS-L2, IOL: no slower stop
        asked = launcher.unit_command({**self.E, "engine": {"graceful": True}}, "/wd", ["qemu"])
        stop = [a for a in asked if a.startswith("ExecStop=")]
        self.assertEqual(stop, [f"ExecStop={sys.executable} {os.path.join(launcher.HERE, 'qstop.py')} /wd/qmp.sock {launcher.GRACE_S}"])
        self.assertEqual(asked[asked.index(stop[0]) - 1], "-p")
        self.assertIn("TimeoutStopSec=10", asked)                                            # longer than the wait: the ask is never cut short
        self.assertTrue(os.path.isfile(os.path.join(launcher.HERE, "qstop.py")))


if __name__ == "__main__":
    unittest.main()

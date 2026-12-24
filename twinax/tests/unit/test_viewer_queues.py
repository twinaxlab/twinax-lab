"""Audit M-30 + L-14 (2026-12-04): every viewer has its own queue and sender thread.
- A viewer whose socket takes nothing (a sleeping laptop) never blocks the one who sends: a lab verb, a member's report, the
  console's owner; it is cut off after the send timeout or when too far behind (the page reconnects and catches up).
- A lab's subscribers get its events under the lab's lock, so the pages see them in version order."""
import os, shutil, socket, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import engine  # noqa: E402


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


fake_core = types.ModuleType("core")                 # as test_term_native and test_cluster_wiring do: never the real /opt
fake_core.EXTRA_ROUTES, fake_core.SENT, fake_core.LABS, fake_core.DATA, fake_core.Fail = {}, object(), "/unused", "/unused", Fail
for name in ("need_lab", "lab_uuid", "lab_nodes", "console_port", "console_port_of", "console_dial", "exists"):
    setattr(fake_core, name, lambda *a, **k: None)
with patch.dict(sys.modules, {"core": fake_core}):
    sys.modules.pop("term", None)
    import term  # noqa: E402
    import live  # noqa: E402

SAMPLE = os.path.join(HERE, "fixtures", "sample.unl")


def stalled_pair():
    """(our end, the viewer's end that never reads), with small buffers so a few frames fill them."""
    a, b = socket.socketpair()
    for s in (a, b):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    return a, b


def wait_for(cond, t=5):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class SenderTest(unittest.TestCase):
    def test_a_stalled_viewer_never_blocks_the_sender_and_is_cut_off_after_the_timeout(self):
        a, b = stalled_pair()
        dead = threading.Event()
        with patch.object(term, "SEND_TIMEOUT_S", 0.3):
            tx = term.Sender(a, on_dead=dead.set)
        t0 = time.monotonic()
        for _ in range(200):
            tx.put(b"x" * 8192)
        self.assertLess(time.monotonic() - t0, 0.5)               # 1.6 MB to a socket that reads nothing: no wait
        self.assertTrue(dead.wait(5))                               # the timeout cut it off
        self.assertFalse(tx.alive)
        self.assertFalse(tx.put(b"late"))
        a.close(); b.close()

    def test_a_viewer_too_far_behind_is_cut_off(self):
        a, b = stalled_pair()
        dead = threading.Event()
        with patch.object(term, "SEND_TIMEOUT_S", 60), patch.object(term.Sender, "MAX_QUEUED", 5):
            tx = term.Sender(a, on_dead=dead.set)
            for _ in range(50):
                tx.put(b"y" * 8192)
        self.assertTrue(dead.wait(2))
        a.close(); b.close()

    def test_frames_arrive_in_order_and_end_closes_after_them(self):
        a, b = socket.socketpair()
        tx = term.Sender(a)
        for i in range(20):
            tx.put(str(i).encode(), 1)
        tx.put(lambda: b"made-late", 1)
        tx.end()
        got = []
        b.settimeout(5)
        while True:
            try:
                op, data = term.ws_recv(b)
            except (ConnectionError, OSError):
                break
            got.append(data)
        self.assertEqual(got, [str(i).encode() for i in range(20)] + [b"made-late"])
        self.assertTrue(wait_for(lambda: not tx.alive))
        a.close(); b.close()


    def test_a_frame_that_cannot_be_made_is_said_not_silent(self):
        """Review round 2, item 7: a TypeError from the lazy json.dumps cut the page off with no word (a reconnect loop)."""
        a, b = socket.socketpair()
        tx = term.Sender(a)
        with self.assertLogs("twinax.term", "ERROR"):
            tx.put(lambda: (_ for _ in ()).throw(TypeError("not serialisable")), 1)
            self.assertTrue(wait_for(lambda: not tx.alive))
        a.close(); b.close()


class ConsoleViewer(unittest.TestCase):
    def test_one_stalled_viewer_never_holds_the_owners_console_output(self):
        a, b = stalled_pair()
        sess = term.Session(lambda d: None)
        with patch.object(term, "SEND_TIMEOUT_S", 0.3):
            v = {"id": "v1", "sock": a, "gone": threading.Event()}
            v["tx"] = term.Sender(a, on_dead=lambda: sess.drop("v1"))
        sess.viewers["v1"] = v
        t0 = time.monotonic()
        for _ in range(300):
            sess.broadcast(b"z" * 4096)
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertTrue(wait_for(lambda: "v1" not in sess.viewers))   # cut off, the owner's console went on
        a.close(); b.close()


class LabEvents(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "lab.unl")
        shutil.copy(SAMPLE, self.path)
        engine.forget_all()
        self.lab = engine.get(self.path)

    def tearDown(self):
        engine.forget_all()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_subscribers_get_events_under_the_labs_lock_in_version_order(self):
        held = []
        engine.subscribe(self.path, lambda ev: held.append((ev["v"], self.lab.lock._is_owned())))
        threads = [threading.Thread(target=lambda i=i: (self.lab.emit({"op": "state", "node": 1, "state": str(i)}, "t")
                                                        if i % 2 else self.lab.apply({"op": "move", "node": 1, "left": i, "top": 1}, "t")))
                   for i in range(40)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([v for v, _ in held], sorted(v for v, _ in held))
        self.assertEqual(len(held), 40)
        self.assertTrue(all(o for _, o in held))

    def test_observers_run_outside_the_labs_lock(self):
        owned = []
        fn = lambda path, ev: owned.append(self.lab.lock._is_owned())
        engine.observers.append(fn)
        try:
            self.lab.emit({"op": "state", "node": 1, "state": "started"}, "t")
            self.lab.apply({"op": "move", "node": 1, "left": 5, "top": 1}, "t")
        finally:
            engine.observers.remove(fn)
        self.assertEqual(owned, [False, False])


class LiveClient(unittest.TestCase):
    def test_a_lab_verb_never_waits_for_a_stalled_page(self):
        a, b = stalled_pair()
        with patch.object(term, "SEND_TIMEOUT_S", 0.3), patch.dict(sys.modules, {"term": term}):
            cl = live.Client(a, {"username": "u"}, "", "/x.yaml")
        t0 = time.monotonic()
        for i in range(500):
            cl.on_event({"v": i, "op": {"op": "move", "node": 1, "left": i, "pad": "p" * 2000}, "by": "u"})
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertTrue(wait_for(lambda: not cl.alive))
        a.close(); b.close()


if __name__ == "__main__":
    unittest.main()

"""Final audit, a disk with no room left (A-01, A-05, A-06, A-07, B-21): nothing stops for good, nothing takes the last of
it, and it is said."""
import collections, os, sqlite3, sys, tempfile, threading, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(__file__)
sys.path[:0] = [os.path.join(HERE, "..", ".."), os.path.join(HERE, "..", "..", "agent")]
os.environ["TWINAX_CLUSTER_TEST"] = "1"            # cluster.py without starting the service's cluster
import capture, cluster, clusterstate, launcher, sync, syncstore, twinax_agent
from test_remote_capture import FakeSession, LAB, load_core

Usage = collections.namedtuple("Usage", "total used free")
room = lambda free: (lambda path: Usage(100 << 30, 0, free))


class Copies(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.s = syncstore.SyncStore(self.t.name + "/sync", lambda cmd: (0, ""))
        self.send("A" * 1000)

    def send(self, text, **kw):
        p = self.t.name + "/up"
        with open(p, "w") as f:
            f.write(text)
        return self.s.receive(**{**dict(lab=LAB, node=3, disk="hda", gen="g", seq=0, kind="full", path=p, base=None), **kw})

    def files(self):
        return sorted(os.listdir(self.t.name + f"/sync/{LAB}/3/hda"))

    def test_a_small_increment_of_a_big_copy_is_refused_when_the_copy_does_not_fit_twice(self):
        with patch.object(syncstore.shutil, "disk_usage", room(syncstore.ROOM_KEEP + 999)), self.assertRaises(syncstore.SyncError) as e:
            self.send("b", seq=1, kind="inc")
        self.assertIn("no room", str(e.exception))
        self.assertEqual(self.files(), ["meta.json", "overlay.qcow2"])
        with patch.object(syncstore.shutil, "disk_usage", room(syncstore.ROOM_KEEP + 1000)):
            self.assertTrue(self.send("b", seq=1, kind="inc")["ok"])

    def test_a_copy_that_fails_half_way_leaves_nothing_and_gives_its_room_back(self):
        def half(src, dst):
            open(dst, "w").close()
            raise OSError(28, "No space left on device")
        with patch.object(syncstore.shutil, "move", half), self.assertRaises(OSError):
            self.send("b", seq=1, kind="inc")
        self.assertEqual((self.files(), self.s._copying), (["meta.json", "overlay.qcow2"], 0))
        d = self.t.name + f"/sync/{LAB}/3/hda/"
        with open(d + "inc-1.qcow2", "w") as f:                # a merge cut half-way still needs its increment
            f.write("whole")
        with patch.object(syncstore.shutil, "move", half), self.assertRaises(OSError):
            self.send("b", seq=1, kind="inc")
        with open(d + "inc-1.qcow2") as f:
            self.assertEqual(f.read(), "whole")
        self.assertTrue(self.send("b", seq=1, kind="inc")["ok"])

    def test_an_upload_the_last_stop_cut_is_removed_at_the_start(self):
        d = self.t.name + "/cluster"
        os.makedirs(d)
        open(d + "/upload-1234.part", "w").close()
        cluster.Controller(d)
        self.assertFalse(os.path.exists(d + "/upload-1234.part"))


class Members(unittest.TestCase):
    def test_a_heartbeat_counts_when_the_disk_takes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            s = clusterstate.Store(d + "/m.db")
            m = clusterstate.Member(id="sat1", name="one", addr="10.0.0.2")
            s.upsert(m)
            s.all()
            def full(self):
                raise sqlite3.OperationalError("database or disk is full")
            with patch.object(clusterstate.Store, "_db", full):
                self.assertEqual(s.get("sat1").name, "one")
                m.name = "two"
                s.upsert(m, must=False)
                self.assertEqual((s.get("sat1").name, [x.name for x in s.all()]), ("two", ["two"]))
                with self.assertRaises(sqlite3.OperationalError):            # an admin's own change is never lost unsaid
                    s.upsert(m)
            self.assertEqual(s.get("sat1").name, "two")                      # room again, not written yet: still the newest
            m.name = "three"
            s.upsert(m, must=False)
            self.assertEqual((s.unsaved, clusterstate.Store(d + "/m.db").get("sat1").name), ({}, "three"))
            s.remove("sat1")
            self.assertEqual(s.all(), [])


class Guest(unittest.TestCase):
    """A stand-in for QEMU held by a full disk (seen on the real one, 12-26: io-error, still held after room came back,
    running after `cont`)."""

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.status, self.cmds, me = "io-error", [], self

        class Qmp:
            def __init__(self, sock, timeout=0):
                pass

            def cmd(self, name, args=None, timeout=0):
                me.cmds.append(name)
                if name == "cont":
                    me.status = "running"
                return {"status": me.status}

            def close(self):
                pass
        p = patch.object(sync, "Qmp", Qmp)
        p.start()
        self.addCleanup(p.stop)
        self.l = types.SimpleNamespace(disk_wait={}, workdir=lambda *k: self.t.name)

    def test_it_is_said_while_it_lasts_and_the_guest_runs_on_with_room(self):
        with patch.object(launcher.shutil, "disk_usage", room(0)):
            launcher.Launcher.wake(self.l, (LAB, 2), ["s"])
        self.assertIn("disk of its machine is full", self.l.disk_wait[(LAB, 2)])
        self.assertNotIn("cont", self.cmds)
        with patch.object(launcher.shutil, "disk_usage", room(1 << 30)):
            launcher.Launcher.wake(self.l, (LAB, 2), ["s"])
            self.assertEqual(self.cmds.count("cont"), 1)
            launcher.Launcher.wake(self.l, (LAB, 2), ["s"])
        self.assertEqual((self.l.disk_wait, self.cmds.count("cont")), ({}, 1))

    def test_a_guest_paused_for_any_other_reason_is_left_alone(self):
        for self.status in ("paused", "running", "shutdown", "inmigrate"):
            launcher.Launcher.wake(self.l, (LAB, 2), ["s"])
        self.assertNotIn("cont", self.cmds)

    def test_the_agent_looks_at_its_running_guests_only(self):
        seen = []
        st = lambda s: {"state": s}
        l = types.SimpleNamespace(lock=threading.Lock(), workdir=lambda lab, n: f"/w/{n}", disk_wait={("L", 9): "x"}, frozen={("L", 3): True},
                                  states={("L", 1): st("running"), ("L", 2): st("starting"), ("L", 3): st("running"), ("L", 4): st("running"), ("L", 5): st("running")},
                                  wake=lambda k, socks: seen.append((k, socks)))
        dev = lambda n, t="qemu", **kw: {"lab": "L", "node": n, "type": t, **kw}
        a = types.SimpleNamespace(launcher=l, migrator=types.SimpleNamespace(busy=lambda lab, n: n == 5),
                                  desired={"devices": [dev(1), dev(2), dev(3), dev(4, "docker"), dev(5)]})
        twinax_agent.Agent.wake_full(a)
        self.assertEqual(seen, [(("L", 1), [launcher.qmp_socket("/w/1")])])
        self.assertEqual(l.disk_wait, {})


class Capture(unittest.TestCase):
    def setUp(self):
        self.core = load_core()
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        p = patch.object(self.core, "CAPDIR", self.t.name)
        p.start()
        self.addCleanup(p.stop)

    def start(self):
        s = FakeSession()
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(capture_stream=lambda mid, req: (s, s.stream("/capture", req))))
        with patch.dict(sys.modules, {"cluster": cl}):
            return self.core.capture_remote("sat1", LAB, 2, 0, {"username": "u"}, {"seconds": 20})["id"]

    def test_it_ends_before_the_disk_is_full_and_says_why(self):
        with patch.object(self.core.shutil, "disk_usage", room(0)), self.assertRaises(self.core.Fail) as e:
            self.start()
        self.assertEqual(e.exception.code, 409)
        with patch.object(capture, "ROOM_EVERY", 1), patch.object(self.core, "capture_room", lambda n=iter(["", "full"]): next(n)):
            cid = self.start()
            self.core.captures[cid]["proc"].wait(2)
        [c] = self.core.capture_list()
        self.assertEqual((c["running"], c["why"], c["bytes"]), (False, "full", 0))

    def test_a_download_is_sent_in_pieces(self):
        p = self.t.name + "/x.pcap"
        with open(p, "wb") as f:
            f.write(os.urandom((5 << 20) + 3))
        sent = []
        h = types.SimpleNamespace(send_response=lambda c: None, send_header=lambda k, v: sent.append((k, v)), end_headers=lambda: None,
                                  wfile=types.SimpleNamespace(write=lambda b: sent.append(b)))
        self.core.H.reply_file(h, p, "t", "x.pcap")
        body = [b for b in sent if isinstance(b, bytes)]
        self.assertLessEqual(max(map(len, body)), 1 << 20)
        self.assertEqual(b"".join(body), open(p, "rb").read())
        self.assertIn(("Content-Length", str((5 << 20) + 3)), sent)


if __name__ == "__main__":
    unittest.main()

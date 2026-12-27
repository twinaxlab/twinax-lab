"""Copies of device disks between machines (final audit, Duet A-504, A-505, A-507, A-508, A-509)."""
import hashlib, http.client, http.server, os, shutil, subprocess, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
import images, qcow2, sync, syncstore, twinax_agent

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
MB = 1 << 20


def qimg(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


@unittest.skipUnless(shutil.which("qemu-img") and shutil.which("qemu-io"), "no qemu-img or qemu-io here")
class Merge(unittest.TestCase):
    """With the real qemu-img."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.t = self.tmp.name
        self.base = os.path.join(self.t, "base.qcow2")
        self.sh("qemu-img", "create", "-q", "-f", "qcow2", self.base, "64M")
        self.s = syncstore.SyncStore(os.path.join(self.t, "sync"), qimg)
        self.send(self.layer("full", "write -P 1 0 8M", "write -P 2 20M 1M"), 0, "full")
        self.over = self.s.overlay_path(LAB, 3, "hda.qcow2")

    def sh(self, *cmd):
        rc, out = qimg(list(cmd))
        self.assertEqual(rc, 0, out)
        return out

    def layer(self, name, *writes):
        """One copy as an agent sends it: compressed clusters over its own path of the image."""
        plain, p = os.path.join(self.t, name + ".plain"), os.path.join(self.t, name)
        self.sh("qemu-img", "create", "-q", "-f", "qcow2", "-b", self.base, "-F", "qcow2", plain)
        self.sh("qemu-io", *[x for w in writes for x in ("-c", w)], plain)
        self.sh("qemu-img", "convert", "-q", "-c", "-O", "qcow2", "-B", self.base, "-F", "qcow2", plain, p)
        return p

    def send(self, path, seq, kind="inc", gen="g"):
        return self.s.receive(LAB, 3, "hda.qcow2", gen, seq, kind, path, self.base)

    def holds(self, *reads):
        out = self.sh("qemu-io", *[x for r in reads for x in ("-c", "read " + r)], self.over)
        self.assertNotIn("verification failed", out)
        self.assertIn("No errors", self.sh("qemu-img", "check", self.over))

    def test_an_increment_is_written_into_the_copy_never_the_whole_copy_again(self):
        ino, copied = os.stat(self.over).st_ino, []
        with patch.object(syncstore.shutil, "copyfile", side_effect=lambda *a: copied.append(a)):
            self.assertEqual(self.send(self.layer("i1", "write -P 3 4M 64k"), 1), {"ok": True, "seq": 1})
        self.assertEqual((copied, os.stat(self.over).st_ino), ([], ino))
        self.holds("-P 1 0 4M", "-P 3 4M 64k", "-P 2 20M 1M")
        self.assertEqual(self.s.state(LAB, 3)["hda.qcow2"]["seq"], 1)
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.over))), ["meta.json", "overlay.qcow2"])

    def test_a_copy_goes_on_after_its_image_folder_was_renamed(self):
        """The review before 0.5.11: the copy named a folder that is gone, and no increment was taken any more."""
        old, new = (os.path.join(self.t, "qemu", d, "hda.qcow2") for d in ("vios-15", "vios-15b"))
        other = os.path.join(self.t, "qemu", "vios-16", "hda.qcow2")
        for p in (old, other):
            os.makedirs(os.path.dirname(p))
            shutil.copy(self.base, p)
        self.base = old
        self.send(self.layer("full2", "write -P 1 0 8M"), 0, "full", gen="r")
        os.rename(os.path.dirname(old), os.path.dirname(new))
        self.base = new                                        # the device has the new name; its machine compared the two files
        self.assertEqual(self.send(self.layer("r1", "write -P 3 4M 64k"), 1, gen="r"), {"ok": True, "seq": 1})
        self.holds("-P 1 0 4M", "-P 3 4M 64k")
        self.assertEqual(qcow2.info(self.over)["backing"], new)
        full = self.layer("full3", "write -P 1 0 8M")          # still made over the first image, the device given another one
        self.base = other
        self.send(full, 0, "full", gen="s")
        self.assertEqual(qcow2.info(self.over)["backing"], new)
        inc = self.layer("s1", "write -P 5 4M 64k")
        self.sh("qemu-img", "rebase", "-u", "-b", "/member/qemu/vios-15b/hda.qcow2", "-F", "qcow2", inc)
        self.assertEqual(self.send(inc, 1, gen="s"), {"ok": True, "seq": 1})
        self.assertEqual(qcow2.info(self.over)["backing"], new)      # never laid over the other image

    def test_one_cut_by_a_crash_is_written_again_at_the_next_start(self):
        """At each point: before the clusters, after them, after the record; nothing is lost and no full copy is asked."""
        for n, at in enumerate(("commit", "_write_meta", "_publishing off"), 1):
            real = getattr(self.s, "run")
            inc = self.layer(f"i{n}", f"write -P {n + 10} {n}M 64k")

            def die(*a, **k):
                raise SystemExit
            if at == "commit":
                cut = patch.object(self.s, "run", side_effect=lambda c: die() if c[1] == "commit" else real(c))
            elif at == "_write_meta":
                cut = patch.object(self.s, "_write_meta", side_effect=die)
            else:
                pub = self.s._publishing
                cut = patch.object(self.s, "_publishing", side_effect=lambda d, on, said=None: pub(d, on, said) if on else die())
            with cut, self.assertRaises(SystemExit):
                self.send(inc, n)
            self.assertIsNone(self.s.overlay_path(LAB, 3, "hda.qcow2"), at)     # half of it is given to nobody
            self.s = syncstore.SyncStore(self.s.dir, qimg)                      # the next start
            self.assertEqual(self.s.state(LAB, 3)["hda.qcow2"]["seq"], n, at)
            self.holds(f"-P {n + 10} {n}M 64k", "-P 2 20M 1M")
        self.assertEqual(self.send(self.layer("i4", "write -P 9 9M 64k"), 4), {"ok": True, "seq": 4})

    def test_one_that_failed_half_way_takes_that_increment_again_and_no_other(self):
        real, inc = self.s.run, self.layer("i1", "write -P 5 5M 64k")
        shutil.copy(inc, inc + ".again")

        def half(cmd):
            if cmd[1] == "commit":
                real(["qemu-io", "-c", "write -P 99 30M 64k", self.over])       # it wrote, then the disk failed
                return 1, "Input/output error"
            return real(cmd)
        with patch.object(self.s, "run", half), self.assertRaises(syncstore.SyncError):
            self.send(inc, 1)
        self.addCleanup(setattr, self.s, "_heal", self.s._heal)
        self.s._heal = lambda *a: None                                          # (its own repair a moment later: test_duet_verify)
        self.assertEqual(self.s.state(LAB, 3), {})                              # offered to no start meanwhile
        self.assertEqual(self.send(self.layer("i2", "write -P 6 6M 64k"), 2)["need"], "full")
        self.assertEqual(self.send(self.layer("same"), 0, "same")["need"], "full")
        self.assertEqual(self.send(inc + ".again", 1), {"ok": True, "seq": 1})
        self.holds("-P 5 5M 64k")

    def test_the_room_an_increment_needs_is_its_clusters_unpacked(self):
        inc = self.layer("i1", "write -P 7 0 8M")
        self.assertLess(os.path.getsize(inc), MB)
        self.assertEqual(qcow2.allocated(inc), 8 * MB)
        self.assertIsNone(qcow2.allocated("/dev/null"))
        use = lambda free: patch.object(syncstore.shutil, "disk_usage", return_value=types.SimpleNamespace(free=syncstore.ROOM_KEEP + free))
        with use(7 * MB), self.assertRaises(syncstore.SyncError):
            self.send(inc, 1)
        with use(9 * MB):
            self.assertTrue(self.send(inc, 1)["ok"])

    def test_while_it_is_written_the_copy_is_still_known_and_a_fetch_waits(self):
        real, inside, go, got = self.s.run, threading.Event(), threading.Event(), []

        def slow(cmd):
            if cmd[1] == "commit":
                inside.set(); go.wait(10)
            return real(cmd)
        with patch.object(self.s, "run", slow):
            t = threading.Thread(target=self.send, args=(self.layer("i1", "write -P 3 4M 64k"), 1)); t.start()
            self.assertTrue(inside.wait(10))
            self.assertEqual(self.s.state(LAB, 3)["hda.qcow2"]["seq"], 0)       # "never synced" was a blank start elsewhere
            f = threading.Thread(target=lambda: got.append(self.s.overlay_path(LAB, 3, "hda.qcow2"))); f.start()
            time.sleep(0.2)
            self.assertEqual(got, [])
            go.set(); t.join(10); f.join(10)
        self.assertEqual(got, [self.over])


class Server(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        time.sleep(self.server.slow)
        self.send_response(200); self.send_header("Content-Length", "11"); self.end_headers(); self.wfile.write(b'{"ok":true}')
    def do_GET(self):
        self.server.asked += 1
        cut = self.server.asked <= self.server.cuts
        self.send_response(200); self.send_header("Content-Length", "100000"); self.end_headers()
        self.wfile.write(b"x" * (40000 if cut else 100000))
        self.close_connection = True


class Wire(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        self.srv.slow, self.srv.asked, self.srv.cuts = 0, 0, 0
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close); self.addCleanup(self.srv.shutdown)
        self.link = twinax_agent.Link.__new__(twinax_agent.Link)
        self.link._boot_h = lambda: {}
        self.link._connect = lambda timeout=1.0: http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=1.0)
        self.f = os.path.join(self.tmp.name, "f")
        with open(self.f, "wb") as f:
            f.write(b"d" * 1000)

    def test_the_answer_to_a_whole_copy_is_waited_for(self):
        self.srv.slow = 1.6                                                     # longer than the connection's own limit
        self.assertEqual(self.link.upload("/sync?x", self.f), {"ok": True})
        t0 = time.monotonic()
        with self.assertRaises(TimeoutError):                                   # at a stop: no longer than the stop has
            self.link.upload("/sync?x", self.f, deadline=time.monotonic() + 0.2)
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_a_cut_disk_is_never_taken_as_whole(self):
        self.srv.cuts = 9
        with self.assertRaises(images.Cut):
            self.link.download("/seed?x", self.f)

    def test_a_disk_cut_by_a_restart_of_the_server_is_fetched_again(self):
        self.srv.cuts = 2
        a = types.SimpleNamespace(link=self.link)
        with patch.object(images, "RETRY_GAP_S", 0.01):
            twinax_agent.Agent.fetch_seed(a, LAB, 2, "hda.qcow2", self.f)
        self.assertEqual((self.srv.asked, os.path.getsize(self.f)), (3, 100000))


class Fetches(unittest.TestCase):
    DATA = os.urandom(300000)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.asked, self.plan = [], []
        self.t = 0.0

    def fetch(self, kind, image, name, start=0, same=None):
        """`plan`: what each try does: a number of bytes then an orderly end, an exception, or None: the whole file."""
        self.asked.append(start)
        do = self.plan.pop(0) if self.plan else None
        if isinstance(do, Exception):
            raise do
        data = self.DATA
        sha = hashlib.sha256(data).hexdigest()
        start = start if same == sha and not getattr(self, "old", False) else 0
        left = [data[start:start + do] if do is not None else data[start:]]

        def read(n):
            out, left[0] = left[0][:n], left[0][n:]
            return out
        return sha, len(data), types.SimpleNamespace(read=read, close=lambda: None, start=start)

    def cache(self):
        def sleep(s):
            self.t += s
        return images.Cache(self.tmp.name, self.fetch, free=lambda p: 1 << 40, chunk=1 << 14,
                            wait=lambda fn, got: images.patient(fn, got, clock=lambda: self.t, sleep=sleep))

    def test_a_cut_copy_goes_on_from_where_it_was(self):
        self.plan = [100000, ConnectionRefusedError("no"), 50000, None]
        c = self.cache()
        p = c.ensure("qemu", "x-1", ["hda.qcow2"])["hda.qcow2"]
        self.assertEqual(open(p, "rb").read(), self.DATA)
        self.assertEqual(self.asked, [0, 100000, 100000, 150000])
        self.assertEqual((c.progress()["qemu/x-1"]["done"], c.progress()["qemu/x-1"]["state"]), (300000, "ready"))

    def test_from_the_start_when_the_server_cannot_go_on_or_has_another_file(self):
        self.old, self.plan = True, [100000, None]
        self.assertEqual(open(self.cache().ensure("qemu", "x-1", ["hda.qcow2"])["hda.qcow2"], "rb").read(), self.DATA)
        self.old, self.plan = False, [100000, None]
        real, new = self.fetch, os.urandom(200000)

        def swap(*a, **k):
            if self.asked:
                self.DATA = new
            return real(*a, **k)
        self.asked, self.fetch = [], swap
        self.assertEqual(open(self.cache().ensure("qemu", "x-2", ["hda.qcow2"])["hda.qcow2"], "rb").read(), new)

    def test_it_gives_up_after_minutes_and_at_once_when_asking_again_is_no_use(self):
        self.plan = [ConnectionRefusedError("no")] * 1000
        with self.assertRaises(images.ImageError):
            self.cache().ensure("qemu", "x-1", ["hda.qcow2"])
        self.assertAlmostEqual(self.t, images.RETRY_FOR_S, delta=10)
        for e in (images.NotThere("no such"), OSError(28, "No space left on device")):
            self.t, self.asked, self.plan = 0.0, [], [e]
            with self.assertRaises(images.ImageError):
                self.cache().ensure("qemu", "x-1", ["hda.qcow2"])
            self.assertEqual((self.t, self.asked), (0.0, [0]))
        self.assertEqual([f for _, _, fs in os.walk(self.tmp.name) for f in fs], [])

    def test_a_licence_that_is_here_is_not_waited_for(self):
        c = self.cache()
        c.ensure("iol", "lib", ["iourc"])
        self.plan = [ConnectionRefusedError("no")] * 9
        c.ensure("iol", "lib", ["iourc"])
        self.assertEqual(self.t, 0.0)


class OlderServer(unittest.TestCase):
    """The review before 0.5.11: a server before it knows no `ask` and answers with the whole image: 12 GB went into memory."""
    def test_a_question_never_reads_an_image(self):
        read = []
        def answer(kind, body, length):
            heads = {"Content-Type": kind, "Content-Length": str(length)}
            r = types.SimpleNamespace(status=200, getheader=lambda k, d=None: heads.get(k, d), read=lambda n=-1: (read.append(n), body)[1])
            return types.SimpleNamespace(request=lambda *a, **k: None, getresponse=lambda: r, close=lambda: read.append("closed"))
        f = images.Fetcher.__new__(images.Fetcher)
        f.ctx, f.hosts = None, lambda: (["192.0.2.1"], 1)
        stamp = b'{"size": 5, "stamp": "1:5:9"}'
        for conn, want in ((answer("application/octet-stream", stamp, 12 << 30), None), (answer("application/json", stamp, len(stamp)), "1:5:9")):
            read.clear()
            with patch.object(images.pairing, "MasterHTTPS", lambda *a, **k: conn):
                self.assertEqual(f.stamp("qemu", "win-11", "hda.qcow2"), want)
                self.assertEqual([n for n in read if n != "closed"], [] if want is None else read[:1])
                self.assertIn("closed", read)
                self.assertTrue(f.there("qemu", "win-11", "hda.qcow2"))


class Layer(unittest.TestCase):
    """A container's layer that does not fit in its stop (A-509)."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.now, self.sent, self.up = 1000.0, [], None
        self.wd = os.path.join(self.tmp.name, "wd")
        os.makedirs(os.path.join(self.wd, "upper"))
        with open(os.path.join(self.wd, "upper", "db"), "w") as f:
            f.write("1")
        self.devs = [{"lab": LAB, "node": 5, "type": "docker", "dir": self.wd}]
        self.k = (LAB, 5)

        def upload(q, path, deadline):
            if self.up:
                raise self.up(deadline) if callable(self.up) else self.up
            self.sent.append(q["kind"])
            return {"ok": True}
        self.F = sync.FileSync(lambda: self.devs, upload, run=lambda cmd, timeout=None: (open(cmd[cmd.index("--file") + 1], "w").close(), (0, ""))[1],
                               clock=lambda: self.now)
        self.F.tick()

    def stop(self):
        self.F.final(LAB[:8], 5)
        self.devs = []

    def test_its_copy_goes_on_after_the_stop_and_is_then_said_to_be_there(self):
        self.up = TimeoutError("out of time")
        self.stop()
        self.assertEqual((list(self.F.failed), list(self.F.late)), ([self.k], [self.k]))
        self.up = lambda deadline: self.assertIsNone(deadline) or OSError("the server restarts")
        self.F.tick()
        self.assertEqual(list(self.F.late), [self.k])                           # tried again later
        self.up, self.now = None, self.now + sync.RETRY_S + 1
        self.F.tick()
        self.assertEqual((self.sent, self.F.failed, self.F.late), (["full"], {}, {}))

    def test_it_ends_when_refused_wiped_started_again_or_after_long(self):
        for how in ("refused", "wiped", "started", "long"):
            with self.subTest(how):
                self.setUp()
                self.up = TimeoutError("out of time")
                self.stop()
                if how == "refused":
                    self.up = RuntimeError("403 this member does not run that device")
                elif how == "wiped":
                    shutil.rmtree(self.wd); self.up = None
                elif how == "started":
                    self.devs = [{"lab": LAB, "node": 5, "type": "docker", "dir": self.wd}]
                else:
                    self.now += sync.LATE_S + 1
                self.F.tick()
                self.assertEqual((self.F.late, self.sent), ({}, []))
                self.assertEqual(list(self.F.failed), [self.k])                 # never "it is there" when it is not


if __name__ == "__main__":
    unittest.main()

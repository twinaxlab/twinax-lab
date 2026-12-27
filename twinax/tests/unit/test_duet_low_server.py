"""The low findings of the final audit in the server and the agent (Duet A-205 to A-612)."""
import hashlib, io, json, os, shutil, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", ".."), os.path.join(HERE, "..", "..", "agent")]
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
import own_modules
OWN = own_modules.Own()
with patch.dict(os.environ, TWINAX_CLUSTER_TEST="1"):            # imported beside core it would start the service's controller
    import cluster
with patch("os.makedirs"):
    import core, engine, enginestate, enginev1, live, placement, wanted
import host, images, l6e_disks, launcher, sync
setUpModule, tearDownModule = OWN.done()

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"
SAMPLE = os.path.join(HERE, "fixtures", "sample.unl")


class Tmp(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = t.name


class Disks(Tmp):
    def test_the_disk_figure_leaves_out_the_mounted_image(self):
        """A-205"""
        for p, kb in (("upper/own", 400), ("rootfs/image", 4000), ("upper/rootfs/mine", 400)):      # only the mount at the top
            os.makedirs(os.path.dirname(f"{self.d}/{p}"), exist_ok=True)
            with open(f"{self.d}/{p}", "wb") as f:
                f.write(os.urandom(kb << 10))
        L = types.SimpleNamespace(disk_seen={}, workdir=lambda lab, n: self.d)
        self.assertEqual(launcher.Launcher.disk_use(L, LAB, 1), 1)

    def overlay(self, plain_there):
        base, ran = f"{self.d}/base.qcow2", []
        open(base, "w").close(); open(f"{self.d}/hda.qcow2", "w").close()
        if plain_there:
            open(base + ".plain", "w").close()
        L = types.SimpleNamespace(native_disk=True, seeder=None, _own_backing=lambda *a: None, _same_image=lambda *a: None,
                                  run=lambda c: (ran.append(c[1:]), (0, ""))[1], _format=lambda p: "raw")
        with patch.object(launcher.qcow2, "info", lambda p: {"backing": base + ".plain"}):
            launcher.Launcher._overlay(L, self.d, "hda.qcow2", base)
        return ran, base

    def test_a_disk_over_an_uncompressed_copy_that_is_gone_goes_back_to_the_image(self):
        """A-207"""
        ran, base = self.overlay(False)
        self.assertEqual(ran, [["rebase", "-u", "-b", base, "-F", "raw", f"{self.d}/hda.qcow2"]])
        self.assertEqual(self.overlay(True)[0], [])

    def test_an_edited_file_keeps_its_attributes_and_its_other_names(self):
        """A-612"""
        os.makedirs(self.d + "/etc")
        for n in ("a", "b"):
            with open(f"{self.d}/etc/{n}", "w") as f:
                f.write("old content, longer")
        try:
            os.setxattr(self.d + "/etc/a", "user.x", b"1")
        except OSError:
            self.skipTest("no extended attributes here")
        os.link(self.d + "/etc/b", self.d + "/etc/b2")
        l6e_disks.dir_write(self.d, "/etc/a", b"new")
        l6e_disks.dir_write(self.d, "/etc/b", b"new")
        self.assertEqual((open(self.d + "/etc/a").read(), os.getxattr(self.d + "/etc/a", "user.x")), ("new", b"1"))
        self.assertEqual((open(self.d + "/etc/b2").read(), os.path.samefile(self.d + "/etc/b", self.d + "/etc/b2")), ("new", True))
        self.assertEqual(sorted(os.listdir(self.d + "/etc")), ["a", "b", "b2"])

    def test_a_file_with_two_names_keeps_its_text_when_the_disk_is_full(self):
        os.makedirs(self.d + "/etc")
        with open(self.d + "/etc/b", "w") as f:
            f.write("old content")
        os.link(self.d + "/etc/b", self.d + "/etc/b2")
        real, n = os.fsync, []
        def full(fd):
            n.append(fd)
            if len(n) == 1:
                raise OSError(28, "No space left on device")
            real(fd)
        with patch.object(l6e_disks.os, "fsync", full), self.assertRaises(OSError):
            l6e_disks.dir_write(self.d, "/etc/b", b"much longer new content")
        self.assertEqual(open(self.d + "/etc/b2").read(), "old content")


class Images(Tmp):
    def test_an_image_replaced_by_one_of_the_same_size_is_copied_again(self):
        """A-511"""
        class Fetch:
            data, stamped, calls, says = b"a" * 1000, "1", 0, True
            def stamp(self, *a):
                return self.stamped if self.says else None
            def __call__(self, *a):
                self.calls += 1
                b = io.BytesIO(self.data)
                return hashlib.sha256(self.data).hexdigest(), len(self.data), b
        f = Fetch()
        c = images.Cache(self.d, f, free=lambda p: 10 ** 12)
        def ensure():
            getattr(c, "_asked", {}).clear()
            p = c.ensure("iol", "bin", [{"file": "x.bin", "size": 1000}])["x.bin"]
            return open(p, "rb").read()[:1], f.calls
        self.assertEqual(ensure(), (b"a", 1))
        self.assertEqual(ensure(), (b"a", 1))                 # which file it is of is noted with it: nothing is fetched again
        f.stamped = "2"
        self.assertEqual(ensure(), (b"a", 2))                 # touched, the same bytes: kept
        f.data, f.stamped = b"b" * 1000, "3"
        self.assertEqual(ensure()[0], b"b")
        f.data, f.stamped, f.says = b"c" * 1000, "4", False
        self.assertEqual(ensure()[0], b"b")                   # the server does not say: the copy here is used


class Agent(Tmp):
    def test_memory_sharing_switched_off_stays_off(self):
        """A-512"""
        for pref, after in (('{"enabled": false}', "0"), ('{"enabled": true}', "1"), (None, "1"), ("[]", "1"), ("not json", "1")):
            files = {host.KSM: "0", "/var/lib/twinax/data/ksm.json": pref}
            host.tune(self.d + "/restore.json", lambda c: (0, ""), files.get, lambda p, v: files.update({p: v}) or True, lambda c: None)
            self.assertEqual(files[host.KSM], after, pref)

    def test_a_layer_that_takes_long_to_look_at_is_looked_at_less(self):
        """A-510"""
        t, looks = [1000.0], []
        def slow(root, names):
            looks.append(t[0])
            t[0] += 0.8
            return "same"
        F = sync.FileSync(lambda: [{"lab": LAB, "node": 3, "type": "docker", "dir": self.d}], lambda *a: {"ok": True}, clock=lambda: t[0])
        with patch.object(sync, "data_signature", slow), patch.object(F, "_send", lambda dev, plan, s, sig, dl: s.update(sent=sig)):
            for _ in range(24):                               # two minutes
                F.tick()
                t[0] += 5
        self.assertLess(len(looks), 10)
        self.assertGreater(len(looks), 4)


class States(Tmp):
    def test_a_device_that_never_ran_has_not_booted(self):
        """A-309"""
        s = enginestate.Since(self.d)
        def after(*names):
            s.forget("lab")
            for i, n in enumerate(names):
                s.update("lab", 1, n, None, i, announce=True)
            return bool(s.get("lab", 1).get("unbuilt"))
        self.assertTrue(after("queued", "stopped"))
        self.assertTrue(after("never_built", "queued", "stopped"))
        self.assertTrue(after("never_built", "stopped"))
        self.assertFalse(after("queued", "started", "stopped"))
        self.assertFalse(after("started", "never_built"))
        self.assertTrue(after("started", "never_built", "queued", "stopped"))

    def test_a_lab_read_writes_its_records_once(self):
        """A-314"""
        s, w, n = enginestate.Since(self.d + "/s"), wanted.Store(self.d + "/w"), [0]
        real = os.replace
        def count(*a):
            n[0] += 1
            return real(*a)
        with patch("os.replace", count):
            with s.batch(), w.batch():
                for i in range(50):
                    s.update(LAB, i, "never_built", None, 1.0)
                    w.set(LAB, i, True, "start", "ana")
                self.assertEqual(n[0], 0)
                t = threading.Thread(target=lambda: w.set(LAB, 99, False, "stop", "bob"))     # another thread's is written as it comes
                t.start(); t.join()
                self.assertEqual(n[0], 1)
        self.assertEqual(n[0], 3)
        self.assertEqual(len(wanted.Store(self.d + "/w").get(LAB)), 51)
        self.assertEqual(len(json.load(open(f"{self.d}/s/{LAB}.json"))), 50)
        with self.assertRaises(ZeroDivisionError):            # a block that fails has still written what it changed
            with s.batch():
                s.update(LAB, 60, "queued", None, 1.0)
                1 / 0
        self.assertIn("60", json.load(open(f"{self.d}/s/{LAB}.json")))
        with s.batch():
            s.update(LAB, 61, "queued", None, 1.0)
            s.forget(LAB)
        self.assertFalse(os.path.exists(f"{self.d}/s/{LAB}.json"))


class Labs(Tmp):
    def setUp(self):
        super().setUp()
        engine.forget_all()
        self.addCleanup(engine.forget_all)
        self.p = self.d + "/lab.yaml"
        shutil.copy(SAMPLE, self.p)

    def test_a_delayed_start_takes_the_lab_as_it_is_now(self):
        """A-303"""
        old = engine.get(self.p)
        with engine._mod_lock:
            del engine._labs[old.path]                        # nobody looked at it for ten minutes
        new = engine.get(self.p)
        self.assertIsNot(old, new)
        self.assertIs(live._lab_now(old, "x"), new)

    def test_the_open_pages_of_a_moved_lab_are_told(self):
        """A-311"""
        got, sent = [], []
        engine.subscribe(self.p, got.append)
        with engine.moving(self.p):
            os.rename(self.p, self.d + "/other.yaml")
        self.assertEqual(got, [{"gone": True}])
        live.Client.on_event(types.SimpleNamespace(send=sent.append), got[0])
        self.assertEqual(sent, [{"type": "gone"}])
        user = {"username": "ana", "role": "admin", "tenant": 0}
        with self.assertRaises(core.Fail) as e:
            live.do_op(self.p, {"op": "move", "node": 1, "left": 1, "top": 1}, user, None)
        self.assertEqual(e.exception.code, 404)
        with open(self.p, "w") as f:
            f.write("version: 1\n  bad: [")
        with self.assertRaises(core.Fail) as e:
            live.do_op(self.p, {"op": "move", "node": 1, "left": 1, "top": 1}, user, None)
        self.assertEqual(e.exception.code, 409)

    def test_a_move_that_did_not_happen_tells_nobody(self):
        got = []
        engine.subscribe(self.p, got.append)
        with engine.moving(self.p):
            pass
        self.assertEqual(got, [])


class Full(Tmp):
    def test_a_placement_the_disk_did_not_take_is_not_so_in_memory(self):
        """A-606"""
        p = placement.Store(self.d + "/placement.json")
        p.set_auto(LAB, [2], {2: "sat1"})
        with patch.object(placement, "save_json", side_effect=OSError(28, "No space left on device")), self.assertRaises(OSError):
            p.set_auto(LAB, [2], {2: "sat2"})
        self.assertEqual(p.member_of(LAB, 2), "sat1")
        p.set_auto(LAB, [2], {2: "sat2"})
        self.assertEqual(p.member_of(LAB, 2), "sat2")


if __name__ == "__main__":
    unittest.main()

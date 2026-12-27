"""What Duet's check of the 347 fixes found (12-27, V-1 to V-29): one test per fault, red on the code before."""
import contextlib, hashlib, io, json, logging, os, re, shutil, sqlite3, subprocess, sys, tempfile, threading, time, types, unittest, zipfile
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", ".."), os.path.join(HERE, "..", "..", "agent")]
os.environ.setdefault("TWINAX_CLUSTER_TEST", "1")
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")
import own_modules
OWN = own_modules.Own()
with patch("os.makedirs"):
    import core, labs, store
import cluster, clusterstate, ctr, experiments, images, l6g_update, launcher, linkstyle, movein.clab, movein.netlab, moveout, qcow2, sync, syncstore
import auto, impairments
setUpModule, tearDownModule = OWN.done()

LAB = "2180afcd-150b-4dfa-bfa7-a1482bc92a44"
FULL = OSError(28, "No space left on device")
done = lambda out="", err="", rc=0: types.SimpleNamespace(returncode=rc, stdout=out, stderr=err)


def until(f, s=5.0):
    end = time.time() + s
    while not f() and time.time() < end:
        time.sleep(0.01)
    return f()


class Tmp(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = t.name

    def put(self, path, data=b"x"):
        p = os.path.join(self.d, path)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
        return p


class Units(unittest.TestCase):
    def test_a_dollar_reaches_the_program_as_it_was_typed(self):
        """V-5: systemd put its own variables into a device's options ($x gone, "$$" one "$")."""
        words = ["-smbios", "type=1,serial=$ABC$$x${HOME}", "$NOPE", "50%"]
        cmd = launcher.unit_command({"lab": LAB, "node": 1, "type": "qemu", "ram": 64, "cpu": 1, "qemu": {}}, "/w", ["qemu", *words], ())
        sent = cmd[cmd.index("--") + 1:]
        # systemd's own rule: "$$" is one "$", and any other "$" starts a variable
        self.assertFalse([w for w in sent if re.search(r"(?<!\$)(\$\$)*\$(?!\$)", w)], sent)
        self.assertEqual([w.replace("$$", "$") for w in sent][-4:], words)


class ImageCache(Tmp):
    def cache(self, fetch):
        return images.Cache(self.d, fetch, free=lambda p: 10 ** 12)

    def test_a_containers_unpacked_copy_goes_and_the_pass_goes_on(self):
        """V-1: the unpacker's mark beside the archive was asked of the server, which refuses such a name: nothing after it was freed."""
        for k in ("aa", "bb"):
            self.put(f"ctr/{k}/rootfs.tar"); self.put(f"ctr/{k}/rootfs/bin/sh"); self.put(f"ctr/{k}/rootfs.unpacked"); self.put(f"ctr/{k}/odd name.x")
        self.put("qemu/gone/virtioa.qcow2")
        f = types.SimpleNamespace(there=lambda kind, image, name: getattr(images, "REFUSED", None) if kind == "ctr" and name != "rootfs.tar" else False)
        self.cache(f).drop(set(), lambda d: False, lambda: set())
        self.assertFalse(os.path.exists(f"{self.d}/qemu/gone"))
        self.assertFalse([k for k in ("aa", "bb") if os.path.exists(f"{self.d}/ctr/{k}/rootfs.tar") or os.path.exists(f"{self.d}/ctr/{k}/rootfs")])

    def fetcher(self):
        class Fetch:
            data, stamped, calls, gate = b"a" * 100, "1", 0, threading.Event()
            def stamp(self, *a):
                return self.stamped
            def __call__(self, *a, **k):
                self.calls += 1
                self.gate.wait(5)                                  # the server reads the whole image for its checksum
                return hashlib.sha256(self.data).hexdigest(), len(self.data), io.BytesIO(self.data)
        f = Fetch()
        f.gate = threading.Event(); f.gate.set()
        return f

    def ensure(self, c):
        c._asked = {k: v for k, v in c._asked.items() if v == float("inf")}
        return open(c.ensure("qemu", "i", [{"file": "hda.qcow2", "size": 100}])["hda.qcow2"], "rb").read()[:1]

    def test_a_start_never_waits_while_the_server_reads_the_image_again(self):
        """V-23: a copy with no stamp (an older agent's, or a fresh download) was asked for whole at its next start."""
        f = self.fetcher()
        c = self.cache(f)
        self.assertEqual((self.ensure(c), self.ensure(c), f.calls), (b"a", b"a", 1))        # noted at the download
        rec = f"{self.d}/qemu/i/hda.qcow2.sha256"
        old = {k: v for k, v in json.load(open(rec)).items() if k != "stamp"}
        with open(rec, "w") as h:
            json.dump(old, h)
        f.gate.clear()
        t0 = time.time()
        self.assertEqual((self.ensure(c), self.ensure(c)), (b"a", b"a"))
        self.assertLess(time.time() - t0, 2)
        f.gate.set()
        self.assertTrue(until(lambda: "stamp" in json.load(open(rec))))
        self.assertEqual(f.calls, 2)                                                        # asked once, not once a start

    def test_an_older_copy_of_another_file_is_copied_again_at_the_next_start(self):
        f = self.fetcher()
        c = self.cache(f)
        self.ensure(c)
        rec = f"{self.d}/qemu/i/hda.qcow2.sha256"
        with open(rec, "w") as h:
            json.dump({"sha256": hashlib.sha256(f.data).hexdigest(), "size": 100}, h)
        f.data, f.stamped = b"b" * 100, "2"
        self.assertEqual(self.ensure(c), b"a")
        self.assertTrue(until(lambda: not os.path.exists(rec)))
        self.assertEqual(self.ensure(c), b"b")


class Cluster(Tmp):
    def test_the_member_table_of_before_is_read_on_a_full_disk(self):
        """V-3: in WAL mode, with no room for its side files, the service did not start."""
        p = f"{self.d}/members.db"
        s = clusterstate.Store(p)
        s.upsert(clusterstate.Member(id="m1", name="one", addr="203.0.113.1"))
        with contextlib.closing(sqlite3.connect(p)) as db:
            db.execute("PRAGMA journal_mode=WAL")
        real = sqlite3.connect
        def full(path, *a, **k):
            if os.fspath(path) == p:
                raise sqlite3.OperationalError("database or disk is full")
            return real(path, *a, **k)
        with patch.object(clusterstate.sqlite3, "connect", full), self.assertLogs("cluster", logging.WARNING):
            self.assertEqual([m.id for m in clusterstate.Store(p).all()], ["m1"])

    def test_the_service_writes_what_is_wanted_once_more_when_it_stops(self):
        """V-48: a Stop pressed on a full disk, room made, the service restarted at once: the device ran again."""
        import ast
        with open(os.path.join(os.path.dirname(cluster.__file__), "twinax.py"), encoding="utf-8") as f:
            stop = next(n for n in ast.walk(ast.parse(f.read())) if isinstance(n, ast.FunctionDef) and n.name == "_stop")
        kept, gone = [], []
        store = lambda n: types.SimpleNamespace(save_again=lambda: kept.append(n))
        fakes = {"cluster": types.SimpleNamespace(CTL=types.SimpleNamespace(desired=store("list"))), "enginev1": types.SimpleNamespace(WANTED=store("wanted")),
                 "accounts": types.SimpleNamespace(flush=lambda force: None), "movein_routes": types.SimpleNamespace(stop_for_exit=lambda: None)}
        ns = {"sys": types.SimpleNamespace(modules=fakes), "engine": types.SimpleNamespace(save_at_stop=lambda: True),
              "signal": types.SimpleNamespace(signal=lambda *a: None, SIG_DFL=0), "os": types.SimpleNamespace(kill=lambda *a: gone.append(a), getpid=lambda: 1)}
        with patch.dict(sys.modules, fakes):
            exec(compile(ast.Module([stop], []), "stop", "exec"), ns)
            ns["_stop"](15, None)
        self.assertEqual((kept, len(gone)), (["list", "wanted"], 1))

    def test_a_stop_counts_on_a_full_disk_and_is_written_later(self):
        """V-4: Stop and Wipe were carried out and said "failed"."""
        w = cluster.Desired(f"{self.d}/desired.json")
        w.put("m1", {"lab": LAB, "node": 1, "type": "vpcs", "ports": []})
        with patch.object(cluster.placement_mod, "save_json", side_effect=FULL), patch.object(cluster.threading, "Timer") as timer:
            w.remove("m1", LAB, 1) if hasattr(w, "remove") else w.drop("m1", LAB, 1)
            self.assertEqual(w.get("m1")["devices"], [])
            self.assertEqual(timer.call_count, 1)
        self.assertEqual(len(cluster.Desired(f"{self.d}/desired.json").get("m1")["devices"]), 1)
        w.save_again()
        self.assertEqual(cluster.Desired(f"{self.d}/desired.json").get("m1")["devices"], [])

    def test_only_a_type_that_keeps_something_holds_a_removed_member(self):
        """V-2: a built-in switch was named as "its newest disk is only there"."""
        c = types.SimpleNamespace(desired=types.SimpleNamespace(kept_rows=lambda mid: [{"lab": LAB, "node": n, "type": t, "name": t}
                                                                                       for n, t in enumerate(("ethswitch", "atmswitch", "qemu", "iol"))]),
                                  sync=types.SimpleNamespace(kind=lambda *a: None), _disk_elsewhere=lambda mid, *a: "" if mid else "on m1")
        self.assertEqual(cluster.Controller.only_there(c, "m1"), ["iol", "qemu"])

    def test_the_servers_own_no_ends_the_wait_of_a_move(self):
        """V-16: with its disk full, a quick move stood at 30 % for half an hour, the device down."""
        c = types.SimpleNamespace(reports={"m1": {}})
        c.data_failed = types.MethodType(cluster.Controller.data_failed, c)
        for why, pct in (("507 no room for a 900 MB copy on the master", None), ("the last copy of its disk hda.qcow2 failed: 507 no room", None),
                         ("500 internal", None), ("timed out", 40), ("no time was left in this stop for its last copy", 40), ("at 10:507 x", 40)):
            c.reports["m1"] = {"data_failed": {(LAB, 1): why}, "data_late": {(LAB, 1): 40}}
            self.assertEqual(cluster.Controller.data_late(c, "m1", LAB, 1), pct, why)

    def test_a_copy_that_cannot_reach_the_server_and_does_not_move_is_not_waited_for(self):
        import mover
        for why, ends in (("[Errno 111] Connection refused", True), ("timed out", False)):
            t = [1000.0]
            class Cancelled(Exception): pass
            def check(j):
                if t[0] > 1600:
                    raise Cancelled
            ctl = types.SimpleNamespace(data_late=lambda *a: 0, data_failed=lambda *a, why=why: why, _unusable=lambda m, s: False,
                                        store=types.SimpleNamespace(get=lambda m: types.SimpleNamespace(last_seen=t[0])))
            mv = types.SimpleNamespace(ctl=ctl, now=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s), _check=check)
            with contextlib.nullcontext() if ends else self.assertRaises(Cancelled):
                mover.Mover._late_copy(mv, {}, LAB, 1, "m1")
            self.assertEqual(t[0] < 1200, ends)

    def test_a_vms_late_copy_says_why_it_fails_now(self):
        k = (LAB, 1)
        copy = self.put("sync/inc")
        def no(*a):
            raise RuntimeError("507 no room")
        s = types.SimpleNamespace(late={k: {"dev": {"disks": [["hda"]], "dir": self.d}, "until": 1e12, "at": 0}}, clock=lambda: 5.0, upload=no, failed={k: "no time"},
                                  st={(*k, "hda"): {"gen": "g", "seq": 0, "pending": {"path": copy, "seq": 1, "kind": "inc", "wall": time.time()}}},
                                  _lock=lambda key: threading.Lock())
        sync.Syncer._late(s, k)
        self.assertRegex(s.failed[k], ": 507 no room")
        self.assertIn(k, s.late)


@unittest.skipUnless(shutil.which("qemu-img") and shutil.which("qemu-io"), "needs qemu-img and qemu-io")
class Copies(Tmp):
    """The real store with the real qemu-img."""
    def setUp(self):
        super().setUp()
        for m in ("srv", "mem"):
            os.makedirs(f"{self.d}/{m}/qemu/X")
            self.sh("qemu-img", "create", "-q", "-f", "qcow2", f"{self.d}/{m}/qemu/X/hda.qcow2", "8M")
            self.write(f"{self.d}/{m}/qemu/X/hda.qcow2", 1, 0)
        self.calls = []
        self.s = syncstore.SyncStore(f"{self.d}/sync", self.run_)

    def sh(self, *cmd):
        return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout

    def write(self, p, byte, mb):
        self.sh("qemu-io", "-f", "qcow2", "-c", f"write -P {byte} {mb}M 1M", p)

    def has(self, p, byte, mb):
        return "Pattern verification failed" not in subprocess.run(["qemu-io", "-r", "-f", "qcow2", "-c", f"read -P {byte} {mb}M 1M", p], capture_output=True, text=True).stdout

    def run_(self, cmd):
        self.calls.append(cmd)
        p = subprocess.run(cmd, capture_output=True, text=True)
        return p.returncode, p.stdout + p.stderr

    def up(self, kind, seq, byte, image="X", base=None, member="X"):
        p = f"{self.d}/up{seq}"
        self.sh("qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", f"{self.d}/mem/qemu/{member}/hda.qcow2", p)
        self.write(p, byte, seq + 1)
        return self.s.receive(LAB, 1, "hda.qcow2", "g", seq, kind, p, base=f"{self.d}/srv/qemu/{image}/hda.qcow2")

    def test_the_image_itself_is_never_written_by_an_increment_that_was_cut(self):
        """V-15: cut between the increment's place and its pointing, the next start committed it into the image every device reads."""
        self.assertTrue(self.up("full", 0, 2)["ok"])
        image = f"{self.d}/srv/qemu/X/hda.qcow2"
        was = hashlib.sha256(open(image, "rb").read()).hexdigest()
        d = self.s._dir(LAB, 1, "hda.qcow2")
        inc = f"{d}/inc-1.qcow2"                                                    # what an older release may have left
        self.sh("qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", image, inc)
        self.write(inc, 9, 3)
        self.s._publishing(d, True, {"inc": "inc-1.qcow2", "meta": {"gen": "g", "seq": 1, "at": 1.0}})
        s = syncstore.SyncStore(f"{self.d}/sync", self.run_)
        self.assertEqual(hashlib.sha256(open(image, "rb").read()).hexdigest(), was)
        self.assertEqual(s.state(LAB, 1)["hda.qcow2"]["seq"], 1)
        self.assertTrue(self.has(f"{d}/overlay.qcow2", 9, 3))
        self.up("inc", 2, 5)                                                        # and a new one has its name only once it is pointed here
        moved = [c[-1] for c in self.calls if c[1] == "rebase" and "inc-2" in c[-1]]
        self.assertEqual(moved, [f"{d}/inc-2.qcow2.part"])

    def cut_once(self, times=1):
        real, left = self.run_, [times]
        def run(cmd):
            if cmd[1] == "commit" and left[0]:
                left[0] -= 1
                os.utime(cmd[-1].replace("inc-1", "overlay"), (1, 1))              # it wrote something, then it was killed
                return -9, ""
            return real(cmd)
        self.s.run = run

    def test_a_merge_that_is_killed_is_done_again_at_once(self):
        """V-22: the copy read as "never synced" until the same increment came again, all of its data here."""
        self.up("full", 0, 2)
        self.cut_once()
        self.assertEqual(self.up("inc", 1, 3)["seq"], 1)
        self.assertEqual(self.s.state(LAB, 1)["hda.qcow2"]["seq"], 1)

    def test_a_copy_left_cut_is_mended_when_it_is_looked_at(self):
        self.up("full", 0, 2)
        self.cut_once(2)
        with self.assertRaises(syncstore.SyncError):
            self.up("inc", 1, 3)
        self.assertEqual(self.s.state(LAB, 1), {})
        self.assertTrue(until(lambda: self.s.state(LAB, 1)))
        self.assertTrue(self.has(self.s.overlay_path(LAB, 1, "hda.qcow2"), 3, 2))

    def test_a_device_whose_image_folder_was_renamed_names_the_new_one_from_its_start_on(self):
        """V-14: every later copy of it was refused, and it could not be moved any more."""
        for m in ("srv", "mem"):
            shutil.copytree(f"{self.d}/{m}/qemu/X", f"{self.d}/{m}/qemu/Y")
        shutil.rmtree(f"{self.d}/srv/qemu/X")
        for i in "XY":
            with open(f"{self.d}/mem/qemu/{i}/hda.qcow2.sha256", "w") as f:
                f.write('{"sha256": "aa", "size": 1}')
        L = launcher.Launcher(self.d, None, run=lambda c, **k: self.run_(c), threaded=False)
        L.native_disk = True
        wd = f"{self.d}/wd"
        os.makedirs(wd)
        with patch.object(launcher.twinaxqemu, "bin", lambda n: n):
            disk = L._overlay(wd, "hda.qcow2", f"{self.d}/mem/qemu/X/hda.qcow2", (LAB, 1), {})
            self.assertEqual(L._overlay(wd, "hda.qcow2", f"{self.d}/mem/qemu/Y/hda.qcow2", (LAB, 1), {}), disk)
            self.assertEqual(qcow2.info(disk)["backing"], f"{self.d}/mem/qemu/Y/hda.qcow2")
            own = self.put("wd/other.qcow2")                                        # a disk over no image folder at all is left alone
            qcow2.create_overlay(f"{wd}/hdb.qcow2", own, "raw", 1 << 20)
            L._overlay(wd, "hdb.qcow2", f"{self.d}/mem/qemu/Y/hda.qcow2", (LAB, 1), {})
            self.assertEqual(qcow2.info(f"{wd}/hdb.qcow2")["backing"], own)
        shutil.copy(disk, f"{self.d}/full")
        self.assertTrue(self.s.receive(LAB, 1, "hda.qcow2", "g", 0, "full", f"{self.d}/full", base=f"{self.d}/srv/qemu/Y/hda.qcow2")["ok"])
        self.assertEqual(self.up("inc", 1, 3, image="Y", member="Y")["seq"], 1)


    def test_a_device_that_starts_elsewhere_after_the_rename_takes_its_copy(self):
        """V-6: stopped at the rename and started on another machine first: "wipe it", with all of its work here."""
        for last in ("full", "inc"):
            with self.subTest(last):
                self.up("full", 0, 2)
                if last == "inc":
                    self.up("inc", 1, 3)
                os.rename(f"{self.d}/srv/qemu/X", f"{self.d}/srv/qemu/Y")
                base, over = f"{self.d}/srv/qemu/Y/hda.qcow2", self.s.overlay_path(LAB, 1, "hda.qcow2")
                self.s = syncstore.SyncStore(f"{self.d}/sync", self.run_)                  # the record outlives the service
                for _ in range(2):
                    self.s.follow_image(LAB, 1, "hda.qcow2", base)
                    self.assertEqual(qcow2.info(over)["backing"], base)
                self.assertTrue(self.has(over, 2, 1) and self.has(over, 1, 0))
                self.assertEqual(self.up("full", 0, 4, image="Y")["seq"], 0)                # sent by the machine that still runs it over X
                self.assertEqual(qcow2.info(over)["backing"], base)
                os.rename(f"{self.d}/srv/qemu/Y", f"{self.d}/srv/qemu/X")

    def test_a_new_image_under_the_old_name_changes_nothing(self):
        """Reader T1: vios became vios-old, a newer vios came: the copy was read over the newer one."""
        self.up("full", 0, 2)
        os.rename(f"{self.d}/srv/qemu/X", f"{self.d}/srv/qemu/Y")
        os.makedirs(f"{self.d}/srv/qemu/X")
        self.sh("qemu-img", "create", "-q", "-f", "qcow2", f"{self.d}/srv/qemu/X/hda.qcow2", "8M")
        self.write(f"{self.d}/srv/qemu/X/hda.qcow2", 7, 0)
        over = self.s.overlay_path(LAB, 1, "hda.qcow2")
        self.s.follow_image(LAB, 1, "hda.qcow2", f"{self.d}/srv/qemu/Y/hda.qcow2")
        self.assertEqual(qcow2.image_of(qcow2.info(over)["backing"]), "Y")
        self.assertTrue(self.has(over, 1, 0) and self.has(over, 2, 1))

    def renamed(self):
        """X is Y now, and another image came in under the name X."""
        os.rename(f"{self.d}/srv/qemu/X", f"{self.d}/srv/qemu/Y")
        os.makedirs(f"{self.d}/srv/qemu/X")
        self.sh("qemu-img", "create", "-q", "-f", "qcow2", f"{self.d}/srv/qemu/X/hda.qcow2", "8M")
        self.write(f"{self.d}/srv/qemu/X/hda.qcow2", 7, 0)

    def follows(self, name):
        self.s.follow_image(LAB, 1, "hda.qcow2", f"{self.d}/srv/qemu/{name}/hda.qcow2")
        return qcow2.image_of(qcow2.info(self.s.overlay_path(LAB, 1, "hda.qcow2"))["backing"]) == name

    def test_an_increment_after_the_rename_forgets_nothing(self):
        """Reader U1: the device still set to X sent one more increment, and the newer X took the good record's place."""
        self.up("full", 0, 2)
        self.renamed()
        self.assertEqual(self.up("inc", 1, 3)["seq"], 1)
        os.rename(f"{self.d}/srv/qemu/X", f"{self.d}/srv/qemu/Z")
        self.assertFalse(self.follows("Z"))                                              # never put on the other image
        self.assertTrue(self.follows("Y"))
        over = self.s.overlay_path(LAB, 1, "hda.qcow2")
        self.assertTrue(self.has(over, 1, 0) and self.has(over, 2, 1) and self.has(over, 3, 2))

    def test_a_whole_copy_of_a_device_off_the_list_forgets_nothing_either(self):
        """Reader U2: named by its own path only, and X is another image here by now."""
        self.up("full", 0, 2)
        self.renamed()
        c = types.SimpleNamespace(sync=self.s, image_file=lambda kind, image, f: (f"{self.d}/srv/{kind}/{image}/{f}", None))
        p = f"{self.d}/late"
        self.sh("qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", f"{self.d}/mem/qemu/X/hda.qcow2", p)
        self.write(p, 5, 3)
        base = cluster.Controller._base_named(c, LAB, 1, "hda.qcow2", p)
        self.assertTrue(self.s.receive(LAB, 1, "hda.qcow2", "g2", 0, "full", p, base=base)["ok"])
        self.assertTrue(self.follows("Y"))
        over = self.s.overlay_path(LAB, 1, "hda.qcow2")
        self.assertTrue(self.has(over, 1, 0) and self.has(over, 5, 3))

    def test_an_image_that_came_after_the_copy_is_never_taken_for_its_own(self):
        """Reader U3: a copy without names, its X replaced before this version's first start."""
        self.up("full", 0, 2)
        d = self.s._dir(LAB, 1, "hda.qcow2")
        self.s._write_meta(d, {k: v for k, v in self.s._meta(d).items() if k != "images"})
        time.sleep(0.05)
        self.renamed()
        self.s = syncstore.SyncStore(f"{self.d}/sync", self.run_)
        self.assertEqual(self.up("inc", 1, 3)["seq"], 1)                                 # renews the copy's time (reader V1)
        self.s = syncstore.SyncStore(f"{self.d}/sync", self.run_)
        os.rename(f"{self.d}/srv/qemu/X", f"{self.d}/srv/qemu/Z")
        self.assertFalse(self.follows("Z"))

    def test_a_new_whole_copy_after_the_rename_is_never_put_on_the_other_image(self):
        """Reader V2: the agent started again, so the running device sent a whole copy, X being another image here."""
        self.up("full", 0, 2)
        self.renamed()
        self.up("full", 0, 4)
        os.rename(f"{self.d}/srv/qemu/X", f"{self.d}/srv/qemu/Z")
        self.assertFalse(self.follows("Z"))

    def test_an_image_folder_put_back_from_a_backup_is_still_the_copys_own(self):
        """Reader W1: the same file by its size and date, another place on the disk."""
        x = f"{self.d}/srv/qemu/X"
        for kind in ("full", "inc"):                                                     # reader X1: an increment tells it as well
            with self.subTest(kind):
                self.up("full", 0, 2)
                shutil.copytree(x, x + ".new"); shutil.rmtree(x); os.rename(x + ".new", x)
                self.assertFalse(self.s.other_image(LAB, 1, "hda.qcow2", x + "/hda.qcow2"))
                self.up(kind, 0 if kind == "full" else 1, 4)
                os.rename(x, f"{self.d}/srv/qemu/Y")
                self.assertTrue(self.follows("Y"))
                os.rename(f"{self.d}/srv/qemu/Y", x)

    def test_an_image_shrunk_in_place_is_still_the_copys_own(self):
        """Reader V4: the same bytes in a new file, under the same name."""
        import l6e_imagecommit as ic
        self.up("full", 0, 2)
        x = f"{self.d}/srv/qemu/X/hda.qcow2"
        def shrink(p, deep, progress=None):
            shutil.copy(p, p + ".new"); os.replace(p + ".new", p)
            return {"before": 2, "after": 1, "kept": False}
        with patch.object(ic, "image_dir", lambda *a: (os.path.dirname(x), True)), patch.object(ic, "running_users", lambda *a, **k: []), \
                patch.object(ic.disks, "shrink", shrink), patch.object(cluster, "CTL", types.SimpleNamespace(sync=self.s)):
            ic.shrink_image("X", False)
        self.up("inc", 1, 3)
        self.assertFalse(self.s.other_image(LAB, 1, "hda.qcow2", x))
        self.up("full", 0, 4)
        os.rename(f"{self.d}/srv/qemu/X", f"{self.d}/srv/qemu/Y")
        self.assertTrue(self.follows("Y"))

    def test_a_damaged_name_in_a_copy_never_keeps_the_service_from_starting(self):
        self.up("full", 0, 2)
        d = self.s._dir(LAB, 1, "hda.qcow2")
        self.s._write_meta(d, {k: v for k, v in self.s._meta(d).items() if k != "images"})
        raw = open(f"{d}/overlay.qcow2", "rb").read()
        self.assertIn(b"/hda.qcow2", raw)
        with open(f"{d}/overlay.qcow2", "wb") as f:
            f.write(raw.replace(b"/hda.qcow2", b"/hd\0.qcow2", 1))
        self.assertIn("hda.qcow2", syncstore.SyncStore(f"{self.d}/sync", self.run_).state(LAB, 1))

    def test_a_copy_of_an_earlier_version_learns_its_images_name_at_the_services_start(self):
        """Reader T2."""
        self.up("full", 0, 2)
        d = self.s._dir(LAB, 1, "hda.qcow2")
        old = {k: v for k, v in self.s._meta(d).items() if k != "images"}
        self.s._write_meta(d, old)
        self.s = syncstore.SyncStore(f"{self.d}/sync", self.run_)
        self.s.sweep()
        self.assertEqual({k: v for k, v in self.s._meta(d).items() if k != "images"}, old)
        os.rename(f"{self.d}/srv/qemu/X", f"{self.d}/srv/qemu/Y")
        self.s.follow_image(LAB, 1, "hda.qcow2", f"{self.d}/srv/qemu/Y/hda.qcow2")
        self.assertEqual(qcow2.image_of(qcow2.info(self.s.overlay_path(LAB, 1, "hda.qcow2"))["backing"]), "Y")

    def test_a_copy_over_another_image_never_follows(self):
        self.up("full", 0, 2)
        over = self.s.overlay_path(LAB, 1, "hda.qcow2")
        shutil.copytree(f"{self.d}/srv/qemu/X", f"{self.d}/srv/qemu/Y")
        for gone in (False, True):                                                       # another file: chosen by a person, X here or not
            if gone:
                shutil.rmtree(f"{self.d}/srv/qemu/X")
            self.s.follow_image(LAB, 1, "hda.qcow2", f"{self.d}/srv/qemu/Y/hda.qcow2")
            self.assertEqual(qcow2.image_of(qcow2.info(over)["backing"]), "X")
        self.s.follow_image(LAB, 1, "hda.qcow2", None)
        self.s.follow_image(LAB, 7, "hda.qcow2", f"{self.d}/srv/qemu/Y/hda.qcow2")


class Starts(unittest.TestCase):
    def test_a_start_given_other_day_0_files_or_ports_is_not_the_wanted_one(self):
        """V-17: it booted without the config, or with the old number of ports."""
        e = {"type": "qemu", "image": "i", "ethernet": 2, "day0": None, "ports": [{"iface": 0, "mac": "a", "net_vni": 1}]}
        k = (LAB, 1)
        for change, other in (({"day0": {"files": ["x"]}}, True), ({"ethernet": 3}, True), ({"ports": [*e["ports"], {"iface": 1, "mac": "b"}]}, True),
                              ({"ports": [{"iface": 0, "mac": "c"}]}, True), ({"ports": [{"iface": 0, "mac": "a", "net_vni": 9}]}, False), ({"seed": ["x"]}, False)):
            L = types.SimpleNamespace(want={k: {**e, **change}})
            with self.subTest(change=change), self.assertRaises(launcher.Superseded) if other else contextlib.nullcontext():
                launcher.Launcher._still(L, k, e)


class SecondPart(unittest.TestCase):
    """What the check of the medium findings handed back (12-27)."""
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.d = t.name

    def test_a_cluster_key_a_full_disk_left_empty_is_made_again(self):
        """A-506"""
        import pki
        d = self.d + "/pki"
        os.makedirs(d)
        open(d + "/ca.key", "w").close()
        cert, key = pki.server_files(d)
        self.assertTrue(pki.matching_set(d))
        with open(d + "/ca.pem") as f:
            ca = f.read()
        open(d + "/server.key", "w").close()                                   # its own pair: issued again by the same CA
        pki.server_files(d)
        self.assertTrue(pki.matching_set(d))
        open(d + "/ca.key", "w").close()                                       # one that signed is never replaced
        with self.assertRaisesRegex(RuntimeError, "ca.key is missing or damaged"):
            pki.ensure_ca(d)
        with open(d + "/ca.pem") as f:
            self.assertEqual(f.read(), ca)

    def test_a_key_openssl_wrote_nothing_of_never_gets_its_name(self):
        import pki
        d = self.d + "/pki"
        with patch.object(pki, "_run", lambda *a: open(a[a.index("-out") + 1], "w").close()), self.assertRaisesRegex(OSError, "disk full"):
            pki.ensure_ca(d)
        self.assertEqual(os.listdir(d), [])

    def test_a_certificate_needs_no_counter_file(self):
        """V-50: a power cut left ca.srl empty, and no machine could be added ever again."""
        import pki
        with tempfile.TemporaryDirectory() as d:
            pki.ensure_ca(d)
            open(os.path.join(d, "ca.srl"), "w").close()
            got = [pki.issue(d, n)[0] for n in "ab"]
            serial = [subprocess.run(["openssl", "x509", "-noout", "-serial"], input=c, capture_output=True, text=True, check=True).stdout for c in got]
            self.assertNotEqual(*serial)

    def test_the_yaml_package_of_the_systems_older_python_is_used(self):
        """E-104: RHEL 9 runs twinax on python 3.11 or 3.12, and python3-pyyaml is the 3.9 one's."""
        import glob, shutil, movein.common as c
        try:
            import yaml
        except ImportError:
            self.skipTest("no PyYAML here")
        top = self.d + "/lib64/python3.9/site-packages"
        shutil.copytree(os.path.dirname(yaml.__file__), top + "/yaml", ignore=shutil.ignore_patterns("*.so", "__pycache__"))
        kept = {n: m for n, m in sys.modules.items() if n == "yaml" or n.startswith("yaml.")}
        text, got = "a: &x {b: [1, 2,\n  3], c: 'd'}\ne: *x\n", []
        class Without:                                                        # this python has no package of its own
            @staticmethod
            def find_spec(name, path=None, target=None):
                if name == "yaml" and len(sys.meta_path) > 1 and not isinstance(sys.meta_path[-1], c._OtherYaml):
                    raise ImportError("No module named 'yaml'")
        others = [f for f in sys.meta_path]
        try:
            for n in kept:
                del sys.modules[n]
            sys.meta_path[:] = [Without, *(f for f in others if "PathFinder" not in str(f))]
            path = next(f for f in others if "PathFinder" in str(f))
            class Paths:
                @staticmethod
                def find_spec(name, p=None, target=None):
                    return None if name == "yaml" else path.find_spec(name, p, target)
            sys.meta_path.append(Paths)
            with patch.object(glob, "glob", lambda p: [top] if "site-packages" in p else []):
                ts = [threading.Thread(target=lambda: got.append(c.load_yaml(text))) for _ in range(6)]
                [t.start() for t in ts]; [t.join(20) for t in ts]
            self.assertEqual(got, [{"a": {"b": [1, 2, 3], "c": "d"}, "e": {"b": [1, 2, 3], "c": "d"}}] * 6)
            self.assertTrue(sys.modules["yaml"].__file__.startswith(self.d))
        finally:
            sys.meta_path[:] = others
            for n in [n for n in sys.modules if n == "yaml" or n.startswith("yaml.")]:
                del sys.modules[n]
            sys.modules.update(kept)

    def test_a_yaml_package_that_breaks_half_way_leaves_nothing_to_the_next(self):
        import glob
        import movein.common as c
        tops = []
        for n, first in (("9", "import yaml.part\nraise RuntimeError('not for this python')\n"), ("1", "from .part import who\n")):
            top = f"{self.d}/{n}/site-packages"; tops.append(top)
            os.makedirs(top + "/yaml")
            with open(top + "/yaml/__init__.py", "w") as f: f.write(first)
            with open(top + "/yaml/part.py", "w") as f: f.write(f"who = {n!r}\n")
        kept = {n: sys.modules.pop(n) for n in [*sys.modules] if n == "yaml" or n.startswith("yaml.")}
        finders = [*sys.meta_path]
        path = next(f for f in finders if "PathFinder" in str(f))
        class Paths:
            @staticmethod
            def find_spec(name, p=None, target=None):
                return None if name == "yaml" else path.find_spec(name, p, target)
        try:
            sys.meta_path[:] = [Paths if f is path else f for f in finders]
            with patch.object(glob, "glob", lambda p: tops if p.startswith("/usr/lib*") else []):
                self.assertEqual(c._yaml().who, "1")
        finally:
            sys.meta_path[:] = finders
            for n in [n for n in sys.modules if n == "yaml" or n.startswith("yaml.")]:
                del sys.modules[n]
            sys.modules.update(kept)

    def test_a_listener_key_and_certificate_that_do_not_belong_together_are_made_again(self):
        """The disk filled between the two writes: both whole, never one another's, for good (reader 2, 3)."""
        import pki
        d = self.d + "/pki"
        pki.server_files(d)
        _, k = pki.issue(d, "other")
        with open(d + "/server.key", "w") as f:
            f.write(k)
        self.assertFalse(pki.matching_set(d))
        pki.server_files(d)
        self.assertTrue(pki.matching_set(d))
        for n in ("ca.pem", "ca.key"):                                         # both emptied: it signed, never a new one in silence
            open(f"{d}/{n}", "w").close()
        with self.assertRaisesRegex(RuntimeError, "from a backup"):
            pki.ensure_ca(d)
        for n in ("ca.key", "ca.pem"):                                         # or gone
            os.remove(f"{d}/{n}")
            with self.assertRaisesRegex(RuntimeError, "from a backup"):
                pki.ensure_ca(d)


class LabFiles(Tmp):
    def test_a_macs_own_notes_in_a_zip_are_no_labs(self):
        """V-26"""
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            for n in ("CCNP/r1.unl", "./CCNP/r2.unl", "__MACOSX/CCNP/._r1.unl", "CCNP/._r1.unl", ".mine/r3.unl"):
                z.writestr(n, "x")
        self.assertEqual([n for n, _ in store.extract_labs(b.getvalue(), folders=True)], ["CCNP/r1.unl", "CCNP/r2.unl", ".mine/r3.unl"])

    def test_an_archive_whose_lab_cannot_be_read_makes_no_folder(self):
        import base64
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("a/b/bad.unl", "not a lab")
        os.makedirs(self.d + "/labs")
        c = types.SimpleNamespace(user={"username": "x"}, body={"id": "a" * 32, "offset": 0, "data": base64.b64encode(b.getvalue()).decode(), "last": True, "folder": "/"})
        with patch.object(core, "LABS", self.d + "/labs"), patch.object(labs, "IMPORT_DIR", self.d + "/in"), patch.object(labs, "may_change", lambda u: None), \
                patch.object(labs, "allowed", lambda *a: None), self.assertRaisesRegex(core.Fail, "bad.unl is not a valid lab"):
            labs.r_import(c)
        self.assertEqual(os.listdir(self.d + "/labs"), [])

    def test_the_look_of_a_cable_never_erases_a_data_file_that_cannot_be_read(self):
        """V-28"""
        p = self.put("lab.json", b'{"workbook": "mine", \xff')
        with self.assertRaisesRegex(core.Fail, "saving would erase"):
            linkstyle._save(p, auto.load(p))
        self.assertTrue(open(p, "rb").read().startswith(b'{"workbook"'))
        linkstyle._save(self.d + "/new.json", {"a": 1})
        self.assertEqual(auto.load(self.d + "/new.json"), {"a": 1})

    def test_the_half_image_of_a_download_being_converted_stays(self):
        """V-21: another person's upload swept it, and the download failed."""
        stage = f"{self.d}/images/qemu/.twinax-upload-{'2e' * 16}"
        os.makedirs(stage); os.makedirs(self.d + "/up")
        job = {"type": "qemu", "image_id": "myentry", "proc": types.SimpleNamespace(poll=lambda: None)}
        with patch.object(store.imagepaths, "IMAGES_ROOT", self.d + "/images"), patch.object(store, "UPLOAD_ROOT", self.d + "/up"), \
                patch.dict(os.environ), patch.object(store.core, "jobs", {"j": job}, create=True):
            os.environ.pop("TWINAX_JOB", None)
            store.sweep_uploads()
            self.assertTrue(os.path.isdir(stage))
            job["proc"].poll = lambda: 0
            store.sweep_uploads()
            self.assertFalse(os.path.isdir(stage))


class Runs(Tmp):
    def test_a_fault_takes_every_part_of_its_profile(self):
        """V-19: duplicated, reordered and damaged packets were left out."""
        for saved, corrupt in (({"delay_ms": 5, "jitter_ms": 0, "loss_pct": 1, "rate_kbit": 0, "corrupt_pct": 7, "name": "x"}, 7),
                               ({"delay_ms": 5, "jitter_ms": 0, "loss_pct": 1, "rate_kbit": 0}, 0)):
            with patch.object(impairments, "find", lambda n, saved=saved: saved):
                got = experiments.Live.profile(None, "x")
            self.assertEqual((sorted(got), got["corrupt_pct"]), (sorted(k for k, _ in impairments.FIELDS), corrupt))

    def test_a_run_cut_before_an_update_is_not_said_to_be_undone(self):
        """V-20: the version before kept no note of its fault."""
        saved = []
        for res, ok in (({"id": "r", "status": "running"}, False), ({"id": "r", "status": "running", "undo": []}, True)):
            with patch.object(experiments, "load", lambda i, res=res: {"results": {"e": [dict(res)]}}), patch.object(experiments, "save_result", lambda i, r: saved.append(r)), \
                    patch.object(experiments.JOBS, "state", lambda i: {}):
                experiments.put_back("lab", None)
            self.assertEqual((saved[-1]["restored"], bool(saved[-1]["restore_errors"])), (ok, not ok))


XR9 = {0: "MgmtEth0/RP0/CPU0/0", 1: "Internal use", 2: "Internal use", 3: "Gi0/0/0/0", 4: "Gi0/0/0/1", 5: "Gi0/0/0/2"}


class Ports(Tmp):
    def wire(self, names, *wants):
        made, notes = {"a": {"type": "qemu", "template": "t", "ethernet": len(names), "interfaces": {}}}, []
        movein.netlab.wire(made, {"a": [(f"link-{i}", w) for i, w in enumerate(wants, 1)]}, lambda d: names, notes)
        return {v: k for k, v in made["a"]["interfaces"].items()}, notes

    def test_netlab_never_cables_a_port_the_device_keeps_for_itself(self):
        """V-9"""
        key = lambda got: {k: int(v) for k, v in got.items()}
        self.assertEqual(key(self.wire(XR9, None, None)[0]), {"link-1": 3, "link-2": 4})
        self.assertEqual(key(self.wire(XR9, "GigabitEthernet0/0/0/1", "MgmtEth0/RP0/CPU0/0")[0]), {"link-1": 4, "link-2": 0})
        self.assertEqual(key(self.wire({0: "fxp0", 1: "not used", 2: "ge-0/0/0"}, None)[0]), {"link-1": 2})
        self.assertEqual(key(self.wire({0: "eth0", 1: "swp1", 2: "swp2"}, None)[0]), {"link-1": 1})
        self.assertEqual(key(self.wire({0: "eth0", 1: "eth1"}, None)[0]), {"link-1": 0})       # a Linux VM's first card is a port as any

    def test_containerlab_counts_the_ports_a_person_can_cable_both_ways(self):
        """E-102, V-9: eth1 of an XRv 9000 was put on "Internal use"."""
        path = f"{self.d}/x.clab.yml"
        with open(path, "w") as f:
            f.write("name: x\ntopology:\n  nodes:\n    r: {kind: cisco_xrv9k, image: 'vrnetlab/cisco_xrv9k:7.2.1'}\n    h: {kind: linux, image: 'alpine:3.20'}\n"
                    "  links:\n    - endpoints: ['r:eth1', 'h:eth1']\n    - endpoints: ['r:Gi0/0/0/2', 'h:eth2']\n")
        import eveapi
        names = lambda a: {i: XR9.get(i, f"Gi0/0/0/{i - 3}") for i in range(int(a["ethernet"]))} if a["type"] == "qemu" else {i: f"eth{i}" for i in range(int(a["ethernet"]))}
        with patch.object(eveapi, "default", lambda: types.SimpleNamespace(images=lambda kind, tpl: ["xrv9k-7.2.1"])):
            back = movein.clab.Topology(path, template={"xrv9k": {"type": "qemu", "ethernet": 6, "ram": 16384, "cpu": 4}}.get, ports=names,
                                        card=lambda _: None, run=lambda cmd: (0, ""), store=None)
            back.build()
        r = next(el for a, el, *_ in back.nodes.values() if a["name"] == "r")
        self.assertEqual(sorted(int(i.get("id")) for i in r.iter("interface") if i.get("network_id")), [0, 3, 5], back.notes)     # 0: its management port, on the outside
        import movein.gns3lab as g
        with patch.object(g, "_ports", names):
            n = {"type": "qemu", "template": "xrv9k", "ethernet": 6}
            self.assertEqual((sorted(moveout.inner(n)), [moveout.linear(n, i) for i in (0, 3, 5)]), ([1, 2], [0, 1, 3]))


class Updates(Tmp):
    SAID = "error: Failed dependencies:\n\topenssh-clients is needed by twinax-master-1.0-1.noarch\n\tpython3 >= 3.10 is needed by twinax-master-1.0-1.noarch\n"

    def test_what_an_rpm_needs_is_fetched_first_or_named(self):
        """V-10: rpm fetches nothing: an update to a release with one more dependency never went in, "rpm ended with 1"."""
        self.assertEqual(l6g_update.rpm_needs(self.SAID), ["openssh-clients", "python3 >= 3.10"])
        self.assertEqual(l6g_update.rpm_needs("error: x is needed by y"), [])
        ran = []
        run = lambda cmd, **k: (ran.append(cmd), done())[1]
        which = lambda t: "/usr/bin/dnf" if t == "dnf" else None
        self.assertTrue(l6g_update.fetch_needs(["openssh-clients"], run, lambda s: None, which))
        self.assertEqual(ran, [["dnf", "install", "-y", "openssh-clients"]])
        self.assertFalse(l6g_update.fetch_needs(["--nogpgcheck"], run, lambda s: None, which))
        self.assertFalse(l6g_update.fetch_needs(["x"], run, lambda s: None, lambda t: None))
        self.assertEqual(len(ran), 1)

    def test_an_update_says_the_room_it_needs_before_it_starts(self):
        """V-13"""
        self.put("p/usr/f", b"x" * (1 << 20))
        self.assertEqual(l6g_update.no_room(self.d, self.d + "/p/usr", lambda p: types.SimpleNamespace(free=1 << 40)), "")
        self.assertIn("make room", l6g_update.no_room(self.d, self.d + "/p/usr", lambda p: types.SimpleNamespace(free=52 << 20)))

    def test_the_release_that_runs_is_found_past_the_newest_twenty(self):
        """V-12"""
        asked, got = [], []
        rel = {"tag_name": "v0.3.1", "assets": [{"name": "twinax-0.3.1.release", "browser_download_url": "https://github.com/o/r/f", "size": 3}]}
        def opener(req, timeout=None):
            asked.append(req.full_url)
            return io.BytesIO(json.dumps(rel).encode())
        one = lambda v: l6g_update.github_release(v, "o/r", opener)
        self.assertEqual(l6g_update.keep_installed("0.3.1", self.d, lambda: [], lambda r, root: got.append(r["version"]), one), "")
        self.assertEqual((got, asked), (["0.3.1"], ["https://api.github.com/repos/o/r/releases/tags/v0.3.1"]))



class KeptImageLists(unittest.TestCase):
    def test_a_damaged_kept_list_counts_as_not_read(self):
        """The list of a lab's images failed whole on it."""
        import imagesources as s
        with tempfile.TemporaryDirectory() as d:
            for i, bad in enumerate(("[1]", '{"at": "noon", "entries": []}', '{"tried": [1]}', '{"at": 1, "problems": 3}', "x", '"x"')):
                p, asked = os.path.join(d, f"{i}.json"), []
                with open(p, "w") as f:
                    f.write(bad)
                with patch.object(s, "_cache_path", lambda _: p), patch.object(s, "_own_list", list), patch.object(s, "_imported", list), \
                        patch.object(s, "configured", lambda: [{"url": "https://lists.example/a"}]), patch.object(s, "_read_later", asked.append):
                    self.assertEqual((s.all_entries(), asked), ([], ["https://lists.example/a"]), bad)
                    with patch.object(s, "_imported_ids", list), patch.object(store, "index_row", lambda: None):
                        self.assertEqual([r["count"] for r in s.rows()], [0, 0], bad)


class NotRead(unittest.TestCase):
    def test_a_version_not_saved_says_so_in_words_the_page_shows(self):
        """V-35: two devices with their reasons made a sentence the page hides (more than 240 characters)."""
        why = "the console asks for a login and the kept user name and password were refused by the device, or it is at another prompt"
        for n in (1, 2, 3, 40):
            for name in ("R", "a-core-router-with-a-long-name-of-its-own", "n" * 150):
                rows = [{"node": i, "name": f"{name}{i}", "result": "login", "reason": why} for i in range(n)]
                c = types.SimpleNamespace(body={"export": True}, user={"username": "u"})
                with patch.object(auto, "lab_file", lambda c: ("/nowhere", "/x.yaml")), patch.object(core, "read_running", lambda lab, user: {"results": rows}), \
                        self.assertRaises(core.Fail) as e:
                    auto.git_commit(c)
                self.assertLessEqual(len(e.exception.msg), 240)
                self.assertRegex(e.exception.msg, "^no version was saved, .*: .+[.] Try again")
        self.assertEqual(auto.few(["R1 (off)", "R2 (busy)"]), "R1 (off); R2 (busy)")
        self.assertEqual(auto.few([f"R{i} (busy)" for i in range(5)]), "R0 (busy); R1 (busy); R2 (busy); and 2 more")


if __name__ == "__main__":
    unittest.main()

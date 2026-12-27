"""What Duet's part of the final audit found (12-26): one test per fault, red on the code before."""
import logging, os, socket, sqlite3, sys, tempfile, threading, time, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", ".."), os.path.join(HERE, "..", "..", "agent")]
os.environ.setdefault("TWINAX_CLUSTER_TEST", "1")
import own_modules
OWN = own_modules.Own()
with patch("os.makedirs"):                      # core makes its folders at import
    import core
import cluster, clusterstate, wanted
setUpModule, tearDownModule = OWN.done()

LAB = "2180afcd-150b-4dfa-bfa7-a1482bc92a44"


class FullDisk(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = t.name

    def test_the_member_table_needs_no_room_to_be_read(self):
        """A-101: in WAL mode a read makes files, and the service did not start on a full disk."""
        p = os.path.join(self.d, "members.db")
        with sqlite3.connect(p) as db:                                   # a table of before
            db.execute("PRAGMA journal_mode=WAL")
        db.close()
        s = clusterstate.Store(p)
        db = sqlite3.connect(p)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA journal_mode").fetchone(), ("delete",))
        self.assertEqual((s.all(), sorted(os.listdir(self.d))), ([], ["members.db", "members.db.copy"]))

    def test_what_is_wanted_counts_when_the_disk_is_full_and_is_written_later(self):
        """A-310, B-206: the service did not start with a verb in flight; a Stop was accepted and never carried out."""
        s = wanted.Store(self.d)
        s.set(LAB, 1, True, "start", "x")
        real = os.replace
        with patch.object(wanted.os, "replace", side_effect=OSError(28, "No space left on device")), patch.object(wanted.threading, "Timer") as timer:
            self.assertEqual(s.drop_pending(), 1)
            i = s.set(LAB, 1, False, "stop", "x")
            self.assertTrue(s.done(LAB, 1, i))
            self.assertEqual((s.pending(LAB), s.get(LAB)[1]["run"]), ([], False))
            self.assertEqual(timer.call_count, 1)                        # one retry waits, not one per verb
        self.assertEqual(os.listdir(self.d), [LAB + ".json"])            # no half file stays
        self.assertTrue(wanted.Store(self.d).get(LAB)[1]["run"])
        s.save_again()                                                   # the disk has room again
        self.assertIs(os.replace, real)
        self.assertFalse(wanted.Store(self.d).get(LAB)[1]["run"])


class RemovedImages(unittest.TestCase):
    def test_what_is_cached_of_a_removed_image_goes_and_nothing_a_device_needs(self):
        """B-602: "Remove" freed nothing: each machine kept its copy or link, and the uncompressed copy beside it, for good."""
        import images, launcher, qcow2, twinax_agent
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root, on_server = t.name, {"kept"}
        def put(path, data=b"x"):
            p = os.path.join(root, path)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(data)
            return p
        for image in ("kept", "gone", "disk-on-it", "plain-under", "started"):
            for end in ("", ".sha256", ".plain"):
                put(f"images/qemu/{image}/virtioa.qcow2{end}")
        for key in ("old", "running"):
            put(f"images/ctr/{key}/rootfs.tar"); put(f"images/ctr/{key}/rootfs.tar.sha256"); put(f"images/ctr/{key}/rootfs/bin/sh")
        put("images/iol/bin/L3.bin"); put("images/iol/bin/L2.bin"); put("images/iol/bin/iourc")
        base = lambda image, end="": os.path.join(root, f"images/qemu/{image}/virtioa.qcow2{end}")
        os.makedirs(os.path.join(root, "labs", LAB, "1")); os.makedirs(os.path.join(root, "labs-gone", LAB + "-1766000000", "2"))
        qcow2.create_overlay(os.path.join(root, "labs", LAB, "1", "virtioa.qcow2"), base("disk-on-it"), "raw", 1 << 20)
        qcow2.create_overlay(os.path.join(root, "labs-gone", LAB + "-1766000000", "2", "virtioa.qcow2"), base("plain-under", ".plain"), "raw", 1 << 20)
        os.mkfifo(os.path.join(root, "labs", LAB, "1", "go"))                     # a pipe: opening it would hang the thread
        fetch = types.SimpleNamespace(there=lambda kind, image, name: image in on_server)
        L = launcher.Launcher(root, images.Cache(os.path.join(root, "images"), fetch), run=lambda *a, **k: (0, ""), threaded=False)
        mounts = put("mounts", f"overlay /x overlay lowerdir={root}/images/ctr/running/rootfs,upperdir=/u 0 0\n".encode()).__str__()
        L.folder_mounted = lambda p: launcher.Launcher.folder_mounted(p, mounts)
        a = types.SimpleNamespace(clock=lambda: 700.0, images_at=0.0, desired_v=3, launcher=L,
                                  desired={"devices": [{"type": "qemu", "image": "started"}, {"type": "iol", "image": "L3.bin", "iol": {"files": [{"file": "L3.bin"}, "iourc"]}}]})
        here = lambda: sorted(f"{k}/{i}" for k in ("qemu", "ctr") for i in os.listdir(os.path.join(root, "images", k)))
        all_of = here()
        with patch.object(L, "bases_used", return_value=None):                      # a disk that cannot be read: nothing goes
            twinax_agent.Agent.drop_images(a)
        self.assertEqual(here(), all_of)
        a.images_at = 0.0
        asked = []
        fetch.there = lambda *x: asked.append(x)                                    # the server does not say: nothing goes
        twinax_agent.Agent.drop_images(a)
        self.assertEqual((here(), len(asked)), (all_of, 1))                         # and it is not asked for every other file
        waits = []
        with open(os.path.join(root, "master.json"), "w") as f:
            f.write('{"m": "192.0.2.1", "p": 1}')
        real = images.Fetcher.__new__(images.Fetcher)
        real.d, real.ctx = root, None
        def off(host, port, context=None, timeout=None):
            waits.append(timeout)
            raise OSError("off")
        with patch.object(images.pairing, "MasterHTTPS", off):
            self.assertIsNone(real.there("qemu", "gone", "virtioa.qcow2"))
        self.assertLessEqual(waits[0], 15)                                          # a server that is off: seconds, not minutes
        a.images_at, fetch.there = 0.0, lambda kind, image, name: image in on_server
        twinax_agent.Agent.drop_images(a)
        self.assertEqual(here(), ["ctr/running", "qemu/disk-on-it", "qemu/kept", "qemu/plain-under", "qemu/started"])
        self.assertEqual(sorted(os.listdir(os.path.join(root, "images/iol/bin"))), ["L3.bin", "iourc"])
        self.assertEqual(len(os.listdir(os.path.join(root, "images/qemu/disk-on-it"))), 3)


CAPS = {"qemu": True, "container": True, "kvm": True, "iol": True, "vpcs": True, "docker": True, "dynamips": True, "arch": "x86_64", "cpus": 8, "wipe_first": True,
        "every_disk_at_stop": True, "every_file_at_stop": True, "seed_if_older": True}


class DisksStay(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.clock = types.SimpleNamespace(t=time.time())
        self.ctl = cluster.Controller(t.name, now=lambda: self.clock.t, sleep=lambda s: setattr(self.clock, "t", self.clock.t + s))
        logging.getLogger("cluster").setLevel(logging.CRITICAL)
        self.addCleanup(logging.getLogger("cluster").setLevel, logging.NOTSET)
        self.ctl.local = lambda: self.machine("master", "srv (master)", 20000)
        self.ctl.store.upsert(self.machine("own", "srv", 20000, agent_port=8492))

    def machine(self, mid, name, free, **caps):
        return clusterstate.Member(id=mid, name=name, addr="10.0.0.1", state="healthy", caps={**CAPS, "ram_mb": 64000, **caps}, res={"ram_free_mb": free}, last_seen=self.clock.t)

    def test_a_clock_set_back_hides_no_new_lab(self):
        """A-106: the list of labs was not read again until the clock had caught up, and the agent, told the old list, took
        the new lab for a deleted one and set its disks aside."""
        labs = {"aaaaaaaa-old"}
        self.ctl.labs_source = lambda want=(): set(labs)
        beat = lambda n: self.ctl.heartbeat("own", {"id": "own", "boot": "b", "seq": n, "ts": self.clock.t})
        beat(1)
        self.clock.t -= 7200
        labs.add("bbbbbbbb-new")
        beat(2)
        self.assertEqual(self.ctl.get_desired("own")["labs"], ["aaaaaaaa-old", "bbbbbbbb-new"])

    def test_a_second_machine_does_not_take_the_first_ones_disks(self):
        """A-107, A-609: the planner gave the devices stopped on the first machine to the emptier second one, where each start was refused."""
        kinds = {1: "iol", 2: "qemu", 3: "vpcs", 4: "docker"}
        for n, k in kinds.items():
            self.ctl.desired.put("own", {"lab": LAB, "node": n, "name": f"R{n}", "type": k, "ports": [], "console_port": 33000 + n})
            self.ctl.desired.seen("own", {(LAB, n)})
            self.ctl.unwant("own", LAB, n, "stop asked")
        self.ctl.store.upsert(self.machine("m2", "tower", 60000))
        dev = lambda n, k, ram=1024: {"node": n, "name": f"R{n}", "type": k, "ram": ram, "image": ""}
        got, skipped = self.ctl.plan_start(LAB, [dev(n, k) for n, k in kinds.items()] + [dev(9, "iol")], {})
        self.assertEqual((got, skipped), ({1: "own", 2: "own", 3: "own", 4: "own", 9: "m2"}, {}))          # 9 never ran: where there is room
        self.assertEqual([self.ctl.seed_elsewhere(got[n], LAB, n, k) for n, k in kinds.items()], [None] * 4)
        got, skipped = self.ctl.plan_start(LAB, [dev(1, "iol", 40000)], {})
        self.assertEqual(got, {})
        self.assertRegex(skipped[1], r"^its disk is only on srv: needs .*; srv has .* free$")
        self.ctl.placement.set(LAB, 1, "m2")                                                          # the user's own word stands
        self.assertEqual(self.ctl.plan_start(LAB, [dev(1, "iol")], {})[0], {1: "m2"})


    def test_a_machine_with_the_only_copy_of_a_disk_is_not_removed_in_silence(self):
        """A-501: "Nothing is deleted on it", and the agent deleted every disk there, with no copy here."""
        for n, k in ((1, "qemu"), (2, "vpcs")):
            self.ctl.desired.put("own", {"lab": LAB, "node": n, "name": f"R{n}", "type": k, "ports": [], "console_port": 33000 + n})
            self.ctl.desired.seen("own", {(LAB, n)})
            self.ctl.unwant("own", LAB, n, "stop asked")
        with self.assertRaisesRegex(Exception, r"^srv has the only copy of what R1, R2 saved\. Removing it deletes that"):
            self.ctl.remove_member("own")
        self.assertIsNotNone(self.ctl.store.get("own"))                  # nothing done yet
        self.assertFalse(os.path.exists(os.path.join(self.ctl.dir, "removed.json")))
        self.clock.t += 5
        with patch.object(self.ctl.sync, "as_of", return_value=self.clock.t), patch.object(self.ctl, "_disk_elsewhere", return_value=None):
            self.assertEqual(self.ctl.only_there("own"), [])             # copied here since: nothing is lost
        c = types.SimpleNamespace(user={"role": "admin", "username": "a"}, body={"id": "own"})
        with patch.object(cluster, "CTL", self.ctl), patch("core.need_admin"):
            self.assertIn("R1, R2", cluster._route_remove(c)["only_there"])
            self.assertEqual(cluster._route_remove(types.SimpleNamespace(user=c.user, body={"id": "own", "lose": True})), {"removed": "own"})
        self.assertIsNone(self.ctl.store.get("own"))


class ChangedImage(unittest.TestCase):
    """A-607: a disk made over one image was laid over another one after the device's image was changed."""
    def setUp(self):
        import launcher, qcow2
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d, self.launcher, self.q = t.name, launcher, qcow2
        self.base = {}
        for image in ("vios-15", "vios-16", "renamed-15"):
            os.makedirs(f"{self.d}/qemu/{image}")
            self.base[image] = f"{self.d}/qemu/{image}/virtioa.qcow2"
            qcow2.create_overlay(self.base[image], "/none", "raw", 1 << 20)
        os.makedirs(f"{self.d}/wd")
        self.L = launcher.Launcher(self.d, None, run=self.run_, port_free=lambda p: True, port_open=lambda p: True, threaded=False)
        self.L.native_disk = True                                        # the disks are real files here

    def run_(self, cmd, **kw):
        if "rebase" in cmd:                                              # what qemu-img rebase -u does to the header, seen by the real tool too
            self.q.create_overlay(cmd[-1], cmd[cmd.index("-b") + 1], "qcow2", 1 << 20)
        return 0, "{}"

    def start(self, image, **e):
        return self.L._overlay(f"{self.d}/wd", "virtioa.qcow2", self.base[image], (LAB, 1), e)

    def test_a_disk_of_another_image_is_not_started(self):
        p = self.start("vios-15")
        self.assertEqual(self.start("vios-15"), p)
        with open(p, "ab") as f:                                         # it was used: an empty one is made again (Duet V-24)
            f.write(b"D" * self.q.CLUSTER)
        with self.assertRaisesRegex(self.launcher.LaunchError, "made from the image vios-15, and the device now has vios-16: wipe it"):
            self.start("vios-16")
        self.assertEqual(self.q.info(p)["backing"], self.base["vios-15"])      # left as it is: the old image chosen again starts it
        self.assertEqual(self.start("vios-15"), p)
        with self.assertRaises(self.launcher.LaunchError):
            self.start("renamed-15")
        for i in ("vios-15", "renamed-15"):
            with open(self.base[i] + ".sha256", "w") as f:
                f.write('{"sha256": "aa", "size": 1}')
        self.assertEqual(self.start("renamed-15"), p)                    # the same file under another name

    def test_nor_is_the_servers_copy_of_it(self):
        self.L.seeder = lambda lab, node, disk, dest: self.q.create_overlay(dest, "/srv/addons/qemu/vios-15/virtioa.qcow2", "qcow2", 1 << 20)
        with self.assertRaisesRegex(self.launcher.LaunchError, "made from the image vios-15"):
            self.start("vios-16", seed=["virtioa.qcow2"])
        self.assertEqual(os.listdir(f"{self.d}/wd"), [])
        self.assertTrue(os.path.exists(self.start("vios-15", seed=["virtioa.qcow2"])))

    def test_the_server_keeps_the_name_of_the_image_a_copy_was_made_over(self):
        import syncstore
        s = syncstore.SyncStore(f"{self.d}/sync", self.run_, time.time)
        for now, want in (("vios-15", self.base["vios-15"]), ("vios-16", self.base["vios-15"]), ("renamed-15", "/member/qemu/vios-15/virtioa.qcow2")):
            if now == "renamed-15":
                os.rename(f"{self.d}/qemu/vios-15", f"{self.d}/qemu/gone")      # the first image is not here: the copy keeps its name
            up = f"{self.d}/up"
            self.q.create_overlay(up, "/member/qemu/vios-15/virtioa.qcow2", "qcow2", 1 << 20)
            self.assertTrue(s.receive(LAB, 1, "virtioa.qcow2", "g" + now[:4] + now[-2:], 0, "full", up, base=self.base[now])["ok"])
            self.assertEqual(self.q.info(s.overlay_path(LAB, 1, "virtioa.qcow2"))["backing"], want)


class Pairing(unittest.TestCase):
    def test_a_removed_or_late_machine_says_what_to_do(self):
        """A-108: its port was closed, and the server said the agent was not running and had to be installed."""
        import pairing
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        ctl = cluster.Controller(tempfile.mkdtemp(), sleep=lambda s: None)
        ctl.route = lambda ip: ("10.0.0.1", False)

        def add():
            end = time.time() + 10
            while True:                                                  # its listener is up in a moment
                try:
                    return ctl.add_member("10.9.8.7", session=lambda i, p, t: pairing.Session("127.0.0.1", port, t))
                except ValueError as e:
                    if "not running" not in str(e) or time.time() > end:
                        return str(e)
                    time.sleep(0.05)
        for removed, want in ((True, "was removed from a cluster and waits for your word: run `sudo twinax-agent pair` on it"),
                              (False, "stopped accepting new pairings: restart the agent on it")):
            d, over = tempfile.mkdtemp(), threading.Event()
            if removed:
                pairing.close_window(d)

            def sleep(s):
                if over.wait(0.02):
                    raise SystemExit
            t = threading.Thread(target=lambda: self.quiet(pairing.wait_for_pairing, d, "0.10.5", dict, sleep=sleep, log=lambda m: None, host="127.0.0.1", port=port, window_s=0))
            t.start()
            try:
                self.assertIn(want, add())
            finally:
                over.set()
                t.join(10)
        self.assertRegex(str(self.refused(ctl, pairing, port)), "or no longer waits to be added.*twinax-agent pair")

    def quiet(self, fn, *a, **k):
        try:
            fn(*a, **k)
        except SystemExit:
            pass

    def refused(self, ctl, pairing, port):
        with self.assertRaises(ValueError) as e:                         # an older agent: its port is closed
            ctl.add_member("10.9.8.7", session=lambda i, p, t: pairing.Session("127.0.0.1", port, t))
        return e.exception


class MoveTile(unittest.TestCase):
    def test_the_move_says_that_snapshots_go(self):
        """A-608: a move carries the present state; the snapshots inside the disk went without a word."""
        import placement, snapshots
        lab = types.SimpleNamespace(tree=None)
        core = types.SimpleNamespace(EXTRA_ROUTES={}, Fail=Exception, STREAM_ROUTES={})
        ctl = types.SimpleNamespace(is_running_remote=lambda l, n: True, store=types.SimpleNamespace(all=lambda: []), local=lambda: types.SimpleNamespace(name="srv"),
                                    placement=types.SimpleNamespace(member_of=lambda l, n: "own"),
                                    mover=types.SimpleNamespace(jobs={}, status=lambda l, n=None: {}, busy=lambda l, n: False,
                                                                targets=lambda *a, **k: [{"member": "m2", "name": "tower", "kind": "live", "unsaved": ""}]))
        with patch.object(snapshots, "list_node", return_value=[{"name": "clean"}, {"name": "ospf"}, {"name": "sp-12"}]), \
                patch("unl.view", return_value={"nodes": {1: {"type": "qemu"}}, "networks": {}}):
            placement.register(core, lambda: ctl)
            route = core.EXTRA_ROUTES[("GET", "/lab/placement/move_plan")]
            cells = dict(zip(route.__code__.co_freevars, route.__closure__))
            cells["lab_ctx"].cell_contents = lambda c: (lab, LAB)
            cells["lab_ops"].cell_contents = lambda *a: types.SimpleNamespace(spec=lambda *a, **k: {})
            cells["local_of"].cell_contents = lambda *a: ()
            got = route(types.SimpleNamespace(q={"node": "1"}, user={}, cookie=""))
        self.assertEqual(got["targets"][0]["unsaved"], "The move deletes its 2 snapshots and its part of 1 save point.")


class DownloadedLab(unittest.TestCase):
    def test_no_option_between_another_and_its_value_hides_the_value(self):
        """A-201: `-drive -nographic <a host disk>` was read as three loose words, then -nographic was taken out."""
        import launcher
        for v in ('file=json:{"driver":"host_device",,"filename":"\\u002fdev\\u002fsda"},if=virtio,format=raw', "file=nbd:h:1,if=virtio"):
            for between in ("-nographic", "-serial mon:stdio", "-nographic -nographic", "-serial -nographic"):
                with self.assertRaises(launcher.LaunchError, msg=(between, v)):
                    launcher.sanitize_options(f"-drive {between} '{v}'")
        for bad in ("-serial x -device -nographic usb-host,hostbus=1", "-device -nographic vfio-pci,host=01:00.0"):
            with self.assertRaises(launcher.LaunchError, msg=bad):
                launcher.sanitize_options(bad)
        self.assertEqual(launcher.sanitize_options("-machine type=pc -nographic -rtc base=utc"), ["-machine", "type=pc", "-rtc", "base=utc"])


if __name__ == "__main__":
    unittest.main()

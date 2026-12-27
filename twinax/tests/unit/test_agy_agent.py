"""The final audit's findings in the machine software (A-01 to A-10), each with the input that showed it."""
import asyncio, errno, json, os, shutil, socket, subprocess, sys, tempfile, threading, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "..", "agent"), HERE]
import capture, cfgdisk, conrec, conrecd, ctr, deps, pairing

LAB = "11111111-2222-4333-8444-555555555555"


class Tmp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)


class Lasts(Tmp):
    def test_a_host_tap_that_is_held_leaves_no_open_file_at_each_try(self):          # A-25
        import fcntl, outside
        made = os.open(os.path.join(self.d, "tun"), os.O_RDWR | os.O_CREAT)
        with mock.patch.object(outside.os, "open", lambda *a: made), \
             mock.patch.object(fcntl, "ioctl", side_effect=OSError(errno.EBUSY, "Device or resource busy")):
            self.assertRaises(OSError, outside._open_tap, "tap0")
        with self.assertRaises(OSError):
            os.fstat(made)

    def test_a_private_network_never_promises_addresses(self):                       # A-28
        sys.path.insert(0, os.path.join(HERE, "..", ".."))
        import hostnets
        row = next(r for r in hostnets.picker(self.d, addr=lambda: {}, run=lambda cmd: (0, "")) if r["label"].startswith("Private network"))
        self.assertIn("gives no addresses", row["detail"])
        self.assertNotIn("DHCP", row["detail"])

    @unittest.skipUnless(shutil.which("qemu-img"), "no qemu-img here")
    def test_a_disk_cut_before_its_images_name_is_not_read_as_whole(self):           # A-30
        import qcow2
        base, top = os.path.join(self.d, "base.qcow2"), os.path.join(self.d, "hda.qcow2")
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", base, "8M"], check=True)
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-b", base, "-F", "qcow2", top, "8M"], check=True)
        self.assertEqual((qcow2.info(top)["backing"], qcow2.info(top)["backing_format"]), (base, "qcow2"))
        with open(top, "rb") as f:
            data = f.read()
        at = data.index(base.encode())
        for keep in (112, at, at + 8):
            with open(top, "wb") as f:
                f.write(data[:keep])
            self.assertIsNone(qcow2.info(top), keep)

    def test_two_devices_killed_together_both_hear_why(self):                        # A-31
        import reserve
        kills, inside, most, n = {"n": 1}, [], [], threading.Lock()
        def run(cmd):
            with n:
                inside.append(1)
                most.append(len(inside))
            threading.Event().wait(0.05)
            with n:
                inside.pop()
            return 0, "1000.5 host kernel: oom-kill:constraint=CONSTRAINT_NONE\n"
        look = reserve.OomLook(run=run, root=self.d, read=lambda p: f"oom_kill {kills['n']}\n" if p == "/proc/vmstat" else "", clock=lambda: 900.0)
        kills["n"], got = 2, []
        ts = [threading.Thread(target=lambda: got.append(look.lines_for(950.0))) for _ in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual((max(most), len(got), all(got)), (1, 4, True))              # one at a time, and each has the line


class NoTcpdump(unittest.TestCase):
    def test_a_machine_without_tcpdump_says_so_with_and_without_a_filter(self):
        with mock.patch.dict(os.environ, PATH="/nonexistent"):
            with self.assertRaises(capture.Refused) as e:
                capture.filter_ok("icmp")
            self.assertIn("tcpdump is not installed", str(e.exception))
            for flt in ("", "icmp"):
                h = mock.Mock()
                pairing.capture_route(lambda req: "eth0", popen=mock.Mock(side_effect=AssertionError("started")))(
                    {"lab": LAB, "node": 1, "iface": 0, "seconds": 5, "filter": flt}, pairing.MASTER_CN, h)
                code, body = h._reply.call_args[0]
                self.assertEqual((code, "tcpdump is not installed" in body["error"]), (503, True), body)


class Switches(Tmp):
    def test_a_full_tmp_does_not_end_the_pass_over_every_device(self):
        import l6f_swnet
        asked = []
        with mock.patch.object(l6f_swnet.tempfile, "mkstemp", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            got = l6f_swnet.configure({"lab": LAB, "node": 1, "type": "ethhub", "ports": [{"iface": 0}]}, lambda c: (asked.append(c), (0, ""))[1])
        self.assertEqual((got, len(asked)), ([], 4))                      # each line on its own

    def test_the_uplink_pairs_go_when_the_package_is_removed(self):
        import l6f_ovsnet
        open(os.path.join(self.d, "nu42"), "w").close(); open(os.path.join(self.d, "eth0"), "w").close()
        with mock.patch.object(l6f_ovsnet, "SYS_NET", self.d), mock.patch.object(l6f_ovsnet, "present", lambda: True), \
                mock.patch.object(l6f_ovsnet, "ours", lambda run: {}), mock.patch.dict(l6f_ovsnet._CLEAN, {"v": False}):
            self.assertEqual(l6f_ovsnet.sweep(lambda c: (0, ""), []), ["nu42"])


class ConfigDisk(Tmp):
    def test_an_iso_tool_that_hangs_leaves_nothing_and_the_disk_is_still_made(self):
        dest = os.path.join(self.d, "day0.img")
        def hangs(argv, **kw):
            open(argv[argv.index("-o") + 1], "w").close()
            raise subprocess.TimeoutExpired(argv, 60)
        got = cfgdisk.build({"a": b"1"}, "cidata", "iso", dest, run=hangs, which=lambda n: "/usr/bin/" + n)
        self.assertEqual((got, os.listdir(self.d)), ((dest, "vfat"), ["day0.img"]))

    def test_the_path_tables_are_in_the_standards_order(self):
        img = cfgdisk.iso_image({"a/x/1.txt": b"hello", "a-b/x/2.txt": b"world", "a/w/3.txt": b"!", "a-b/y": b""}, "cidata")
        for vol in (16, 17):                                    # the plain tree's volume descriptor, then Joliet's
            d = img[vol * 2048:(vol + 1) * 2048]
            size, at = int.from_bytes(d[132:136], "little"), int.from_bytes(d[140:144], "little") * 2048
            t, rows = img[at:at + size], []
            while t:
                n = t[0]
                rows.append((int.from_bytes(t[6:8], "little"), t[8:8 + n], int.from_bytes(t[2:6], "little")))
                t = t[8 + n + n % 2:]
            self.assertEqual([r[:2] for r in rows[1:]], sorted(r[:2] for r in rows[1:]))
            for parent, name, lba in rows[1:]:                  # and each folder is where its parent says it is
                up = img[rows[parent - 1][2] * 2048:][:2048]
                self.assertIn(lba.to_bytes(4, "little") + lba.to_bytes(4, "big"), up, name)


class Recorder(Tmp, unittest.IsolatedAsyncioTestCase):
    async def test_a_dial_that_reached_itself_is_dropped_and_dialled_again(self):
        got = asyncio.Event()
        async def device(r, w):
            got.set()
        srv = await asyncio.start_server(device, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        d, first = conrecd.Daemon(self.d, os.path.join(self.d, "ctl")), [True]
        def itself(sock):
            was, first[0] = first[0], False
            return was
        with mock.patch.object(conrecd, "reached_itself", itself):
            a = await d.attach(LAB, 1, {"connect": ["127.0.0.1", port]}, None, "new")
            for _ in range(100):
                if a.connected:
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(a.connected)
        await a.stop(end=True)
        srv.close()

    async def test_a_restart_with_one_port_busy_keeps_the_device_and_attaches_it_later(self):
        busy = socket.socket(); busy.bind(("0.0.0.0", 0)); busy.listen()
        port = busy.getsockname()[1]
        spec = lambda n, serve=None: {"lab": LAB, "node": n, "upstream": {"listen": os.path.join(self.d, f"{n}.sock")}, "serve": serve,
                                      "tag": "t", "front": False, "ready": None}
        listed = lambda: sorted(s["node"] for s in json.load(open(os.path.join(self.d, "attached.json"))))
        with open(os.path.join(self.d, "attached.json"), "w") as f:
            json.dump([spec(1), spec(2, port), spec(3)], f)
        d = conrecd.Daemon(self.d, os.path.join(self.d, "ctl"))
        await d.restore()
        self.assertEqual((sorted(k[1] for k in d.att), listed()), ([1, 3], [1, 2, 3]))
        busy.close()
        d.owed_at = -100.0
        r = await d.handle({"op": "list"})
        self.assertEqual(sorted(x["node"] for x in r["devices"]), [1, 2, 3])
        self.assertEqual((d.owed, listed()), ({}, [1, 2, 3]))
        d.owed[(LAB, 9)] = spec(9)                              # let go of, or started anew: nothing is owed any more
        await d.handle({"op": "detach", "lab": LAB, "node": 9})
        self.assertEqual((d.owed, listed()), ({}, [1, 2, 3]))
        for a in d.att.values():
            await a.stop(end=True)


class Record(Tmp):
    def full(self, *a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")

    def names(self):
        return sorted(n for _, _, fs in os.walk(self.d) for n in fs if n.endswith(".tmp"))

    def test_a_trim_the_disk_refuses_leaves_no_half_file(self):
        r = conrec.Record(self.d, LAB, 1, boot_max=4096, head_keep=512)
        r.new_boot()
        r.write(b"x" * 4000)
        with mock.patch.object(conrec.os, "replace", self.full):
            try:
                r.write(b"y" * 4000)
            except OSError:
                pass
        self.assertEqual(self.names(), [])

    def test_moved_text_is_counted_and_the_record_closed_when_the_trim_after_it_fails(self):
        r = conrec.Record(self.d, LAB, 1, boot_max=4096, head_keep=512)
        r.new_boot(); r.write(b"here"); r.end_boot()
        real, took = os.replace, []
        def second(a, b):
            if took and b.endswith(".log"):
                self.full()
            return real(a, b)
        with mock.patch.object(conrec.os, "replace", second):
            r.prepend(b"z" * 6000, 123, lambda: took.append(1), "m1")
        self.assertEqual((took, r.open_n, r.index["boots"][-1]["dropped"], self.names()), ([1], None, 123, []))
        with mock.patch.object(conrec.os, "replace", self.full):    # refused before it is taken: nothing changed at all
            with self.assertRaises(OSError):
                r.prepend(b"q", 0, lambda: took.append(2), "m2")
        self.assertEqual((took, r.open_n, self.names()), ([1], None, []))

    def test_a_folder_that_cannot_be_made_costs_the_text_never_the_console(self):
        r = conrec.Record(self.d, LAB, 1, saver=mock.Mock(pending=lambda p: None))
        with mock.patch.object(conrec.os, "makedirs", self.full):
            r.new_boot()
            r.write(b"lost")
        r.write(b"kept")                                        # the disk takes it again: the folder is made then
        self.assertIn(b"kept", r.read()["data"])
        self.assertEqual(r.lost, 4)


class Deps(Tmp):
    def test_the_server_is_looked_for_where_every_install_puts_it(self):
        self.assertEqual(deps.MASTER, "/opt/twinax/twinax.py")
        with open(os.path.join(HERE, "..", "..", "install.sh")) as f:
            self.assertIn("/opt/twinax", f.read())

    def test_a_package_manager_still_at_work_is_not_joined_by_others(self):
        ran = []
        def run(cmd, **kw):
            ran.append(cmd)
            if "install" in cmd:
                return 124, "apt-get still runs after 900 s: left to finish"
            return 0, "Candidate: 1"
        osr = os.path.join(self.d, "os"); open(osr, "w").write("ID=debian\nVERSION_ID=13\n")
        out = deps.ensure(run=run, osr=osr, state=os.path.join(self.d, "s"), which=lambda n: "/usr/bin/" + n, have=lambda k: k not in ("crun", "zstd"))
        self.assertEqual(len([c for c in ran if "install" in c]), 1)
        self.assertTrue(any("still runs" in x for x in out["failed"]), out)


class Container(Tmp):
    def test_a_start_that_fails_after_the_mount_unmounts_it(self):
        e = {"lab": LAB, "node": 7}
        for bad in ("netns", "write"):
            ran, up = [], [False]
            def run(cmd):
                ran.append(cmd)
                up[0] = cmd[0] == "mount" or (up[0] and cmd[0] != "umount")
                return (1, "Operation not permitted") if bad == "netns" and cmd[:3] == ["ip", "netns", "add"] else (0, "")
            with mock.patch.object(ctr, "mounted", lambda p: up[0]), mock.patch.object(ctr, "runtime", lambda: (None, None)), \
                 mock.patch.object(ctr, "config", mock.Mock(side_effect=OSError(28, "No space left on device") if bad == "write" else None, return_value={})):
                why = ctr.prepare(e, self.d, "/lower", run)
            self.assertTrue(why)
            self.assertFalse(up[0], (bad, ran))


class HostNotes(Tmp):
    def test_changes_made_at_once_are_all_kept(self):
        import host, twinax_agent
        p = os.path.join(self.d, "restore.json")
        with mock.patch.object(twinax_agent, "state_dir", lambda: self.d):
            work = [lambda i=i: twinax_agent.record_mtu(f"eth{i}", 1500) for i in range(12)] + \
                   [lambda i=i: host.firewall_open(p, [(str(7000 + i), "tcp")], run=lambda c, i=i: (0, "Status: active") if c == ["ufw", "status"] else (0, "")) for i in range(12)] + \
                   [lambda: host.reserve_ports(p, 49200, 49299, read=lambda f: "32768 60999" if f == host.PORT_RANGE else "", write=lambda f, v: True)]
            bad = []
            def go(fn):
                try:
                    fn()
                except Exception as e:
                    bad.append(repr(e))
            ts = [threading.Thread(target=go, args=(w,)) for w in work]
            [t.start() for t in ts]; [t.join(20) for t in ts]
            d = json.load(open(p))
            self.assertEqual((bad, len(d["mtu"]), d["reserved_ports"]), ([], 12, ""))
            self.assertEqual({r[1] for r in d["firewall"]} >= {f"{7000 + i}/tcp" for i in range(12)}, True)
            self.assertEqual([f for f in os.listdir(self.d) if f not in ("restore.json", "restore.json.bak")], [])
            self.assertEqual(host.untune(p, run=lambda c: (0, ""), write=lambda f, v: True), ["reserved ports"])
            self.assertEqual(sorted(json.load(open(p))), ["firewall", "mtu"])      # what it did not put back stays noted


class Iol(Tmp):
    def test_a_device_that_cannot_start_leaves_no_socket_and_says_one_line(self):
        for extra, words in ((["--port", "0/0=nosuch"], "could not be opened"), ([], "could not be started")):
            r = subprocess.run([sys.executable, os.path.join(HERE, "..", "..", "agent", "iolrun.py"), "run", "--id", "7", "--bridge", "519", "--netio", self.d + "/n",
                                "--wake", self.d + "/wake.sock", *extra, "--", "/nonexistent/iol"], capture_output=True, text=True, cwd=self.d, timeout=20)
            self.assertEqual((r.returncode, "Traceback" in r.stderr, words in r.stderr), (1, False, True), r.stderr)
            self.assertEqual((os.listdir(self.d + "/n"), os.path.exists(self.d + "/wake.sock")), ([], False))


class DiskFiles(Tmp):
    def test_what_the_disks_filesystem_refuses_is_said_not_a_server_fault(self):
        import l6e_disks as disks
        root = self.d + "/fs"; os.makedirs(root)
        open(root + "/f", "w").close()
        e = disks.Edit.__new__(disks.Edit)
        e.disk, e.fmt, e.method, e.run = "d", "qcow2", "nbd", lambda *a, **k: (0, "")
        full = lambda r: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left on device"))
        with mock.patch.object(disks, "nbd_connect", lambda *a: "/dev/nbd0"), mock.patch.object(disks, "nbd_disconnect", lambda *a: None), \
             mock.patch.object(disks, "nbd_settled", lambda *a: [{"fs": "/dev/sda1", "type": "ext4", "dev": "/dev/nbd0p1"}]), mock.patch.object(disks, "_umount", lambda *a: None):
            for work, code in ((lambda r: disks.dir_write(root, "/f/sub", b"x"), 400), (lambda r: disks.dir_remove(root, "/f/sub"), 400), (full, 507)):
                with self.assertRaises(disks.Refused) as got:
                    e._nbd(False, "/dev/sda1", work)
                self.assertEqual(got.exception.code, code)


if __name__ == "__main__":
    unittest.main()

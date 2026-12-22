"""A device's screen on the machine that runs it (agent/display.py): what QEMU is told for a vnc, spice or rdp console,
that nothing of it listens on an address of the network, what the machine's QEMU is asked once, and the one door the
master reaches a screen through (POST /display on the paired listener, here with real certificates)."""
import json, os, shutil, socket, ssl, subprocess, sys, tempfile, threading, time, types, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import display, pairing, pki

LAB = "0a1b2c3d-1111-2222-3333-444455556666"
QEMU = shutil.which("qemu-system-x86_64")
FIX = os.path.join(HERE, "fixtures", "qemu-10.2.4")


def entry(console="vnc", arch="x86_64", node=7):
    return {"lab": LAB, "node": node, "type": "qemu", "console": console, "qemu": {"arch": arch}}



def held_port(test, addr="127.0.0.1"):
    """A TCP port the system gives, held (bound, never listening, SO_REUSEADDR) until the test ends (as test_dynrun's):
    a program binds it beside the hold, a connection to it is refused, and no other run can take it in between."""
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((addr, 0))
    test.addCleanup(s.close)
    return s.getsockname()[1]


class Kinds(unittest.TestCase):
    def test_a_text_console_is_no_screen_and_old_names_mean_the_same_consoles(self):
        for c in (None, "", "telnet", "html5_telnet", "serial", "ssh"):
            self.assertIsNone(display.kind(c), c)
        self.assertEqual([display.kind(c) for c in ("vnc", "VNC", " rdp ", "spice", "html5_vnc", "html5_rdp")],
                         ["vnc", "vnc", "rdp", "spice", "vnc", "rdp"])


class Options(unittest.TestCase):
    def setUp(self):
        self.wd = "/var/lib/twinax-agent/labs/%s/7" % LAB

    def test_a_text_console_adds_nothing(self):
        self.assertEqual(display.qemu_args(entry("telnet"), self.wd), ([], None))

    def test_vnc_is_a_socket_in_the_devices_own_folder_never_a_port(self):
        args, info = display.qemu_args(entry("vnc"), self.wd, options=["-vga", "std", "-usbdevice", "tablet"])
        self.assertEqual(args, ["-vnc", f"unix:{self.wd}/vnc.sock,share=force-shared"])
        self.assertEqual(info, {"kind": "vnc", "vnc": f"{self.wd}/vnc.sock", "spice": None, "rdp": None})

    def test_no_argument_of_any_kind_names_an_address_of_the_network(self):
        for console in ("vnc", "spice", "rdp"):
            args, _ = display.qemu_args(entry(console), self.wd, spice=True, rdp_port=29417)
            text = " ".join(args)
            self.assertNotIn("0.0.0.0", text)
            self.assertNotIn("::", text)
            for a in args:
                if "hostfwd=" in a:                                   # the only port there is: on the loopback address
                    self.assertIn("hostfwd=tcp:127.0.0.1:29417-", a)
                if a.startswith(("unix", "unix=")) or "unix:" in a:
                    self.assertIn(self.wd, a)

    def test_a_pointer_that_says_where_it_is_is_added_only_when_the_family_gave_none(self):
        self.assertEqual(display.qemu_args(entry(), self.wd)[0][-3:], ["-usb", "-device", "usb-tablet"])
        self.assertEqual(display.qemu_args(entry(), self.wd, options=["-usb"])[0][-2:], ["-device", "usb-tablet"])
        for own in (["-usbdevice", "tablet"], ["-device", "usb-tablet"], ["-device", "virtio-tablet-pci"], ["-device", "usb-mouse"]):
            self.assertNotIn("usb-tablet", display.qemu_args(entry(), self.wd, options=own)[0], own)
        self.assertNotIn("usb-tablet", display.qemu_args(entry(arch="aarch64"), self.wd)[0])     # no PC there to put it on

    def test_spice_is_served_only_where_the_qemu_has_it_and_the_screen_is_on_vnc_either_way(self):
        args, info = display.qemu_args(entry("spice"), self.wd, spice=False)
        self.assertNotIn("-spice", args)
        self.assertEqual((info["kind"], info["spice"], info["vnc"]), ("spice", None, f"{self.wd}/vnc.sock"))
        args, info = display.qemu_args(entry("spice"), self.wd, spice=True)
        self.assertEqual(args[args.index("-spice") + 1], f"unix=on,addr={self.wd}/spice.sock,disable-ticketing=on")
        self.assertIn("-vnc", args)
        self.assertEqual(info["spice"], f"{self.wd}/spice.sock")

    def test_rdp_is_a_card_of_its_own_that_reaches_nothing_but_the_forward(self):
        args, info = display.qemu_args(entry("rdp"), self.wd, nic="virtio-net-pci", rdp_port=29417)
        net = args[args.index("-netdev") + 1]
        self.assertEqual(net, "user,id=twinaxrdp,restrict=on,net=169.254.77.0/24,dhcpstart=169.254.77.15,"
                              "hostfwd=tcp:127.0.0.1:29417-169.254.77.15:3389")
        dev = args[args.index("-netdev") + 3]
        self.assertTrue(dev.startswith("virtio-net-pci,netdev=twinaxrdp,mac=52:54:00:"), dev)     # the family's own card model
        self.assertEqual(info["rdp"], 29417)
        self.assertIn("-vnc", args)                                    # its screen before the guest's remote desktop answers

    def test_the_rdp_cards_address_is_the_devices_own_and_never_a_lab_cards(self):
        a, b = display.rdp_mac(LAB, 7), display.rdp_mac(LAB, 8)
        self.assertEqual(a, display.rdp_mac(LAB, 7))
        self.assertNotEqual(a, b)
        self.assertNotEqual(a, display.rdp_mac(LAB.replace("0a", "0b"), 7))
        self.assertRegex(a, r"^52:54:00(:[0-9a-f]{2}){3}$")

    def test_an_rdp_console_without_a_port_and_a_folder_too_deep_are_said_not_started_wrong(self):
        for bad in (None, 0, 80, 70000):
            with self.assertRaises(ValueError):
                display.qemu_args(entry("rdp"), self.wd, rdp_port=bad)
        with self.assertRaisesRegex(ValueError, "too deep"):
            display.qemu_args(entry(), "/" + "x" * 110)

    def test_the_cluster_qemu_has_every_option_and_device_used(self):
        """twinax QEMU 10.2.4's own lists (read from the server): VNC, the user network with a forward, the tablet."""
        with open(os.path.join(FIX, "help.txt")) as h, open(os.path.join(FIX, "devices.txt")) as dv:
            help_, devices = h.read(), dv.read()
        self.assertIn("-vnc <display>", help_)
        self.assertIn("-netdev user,id=str", help_)
        for word in ("restrict=on|off", "hostfwd=rule", "dhcpstart=addr"):
            self.assertIn(word, help_)
        self.assertIn('"usb-tablet"', devices)
        self.assertNotIn("-spice", help_)                              # built without it: a spice console is shown as VNC there


@unittest.skipUnless(QEMU, "no QEMU on this machine")
class RealQemu(unittest.TestCase):
    """The arguments, given to a real QEMU (whatever this machine has), started paused and told to quit."""

    def start(self, args, d):
        return subprocess.run([QEMU, "-machine", "pc", "-nodefaults", "-display", "none", "-S", "-qmp", "stdio", *args],
                              input=display.QUIT, capture_output=True, timeout=60)

    def test_every_kinds_arguments_are_taken(self):
        probed = display.caps(QEMU)
        for console in probed["kinds"]:
            with tempfile.TemporaryDirectory() as d:
                port = held_port(self)                       # QEMU's forward binds beside the hold (SO_REUSEADDR)
                args, info = display.qemu_args(entry(console), d, nic="e1000", spice=probed["spice"], rdp_port=port)
                r = self.start(args, d)
                self.assertEqual(r.returncode, 0, (console, r.stderr[-300:]))

    def test_what_the_machines_qemu_can_do_is_asked_of_it(self):
        got = display.caps(QEMU)
        self.assertIn("vnc", got["kinds"])
        self.assertIsInstance(got["spice"], bool)


class Caps(unittest.TestCase):
    def run_with(self, ok):
        def run(cmd, **k):
            name = next(n for n, o in display.PROBES.items() if o[0] in cmd)
            return types.SimpleNamespace(returncode=0 if name in ok else 1)
        return display.caps("qemu-x", run=run)

    def test_kinds_follow_what_the_qemu_takes(self):
        self.assertEqual(self.run_with({"vnc", "spice", "rdp"}), {"kinds": ["vnc", "spice", "rdp"], "spice": True})
        self.assertEqual(self.run_with({"vnc", "rdp"}), {"kinds": ["vnc", "spice", "rdp"], "spice": False})     # spice shown as VNC
        self.assertEqual(self.run_with({"vnc"}), {"kinds": ["vnc", "spice"], "spice": False})
        self.assertEqual(self.run_with({"spice", "rdp"}), {"kinds": [], "spice": False})                     # no VNC: no screen at all

    def test_a_qemu_that_cannot_be_run_has_no_kinds(self):
        def run(cmd, **k):
            raise OSError("no such file")
        self.assertEqual(display.caps("nope", run=run), {"kinds": [], "spice": False})


class CapsOncePerBuild(unittest.TestCase):
    def test_the_qemu_is_asked_again_only_when_its_program_changes(self):
        from unittest.mock import patch
        calls = []

        def run(cmd, **k):
            calls.append(cmd[0])
            return types.SimpleNamespace(returncode=0)
        with tempfile.TemporaryDirectory() as d, patch.dict(display._caps_seen, clear=True):
            q = os.path.join(d, "qemu-system-x86_64")
            open(q, "w").close()
            for _ in range(5):                                                         # five caps beats: one probe of three runs
                self.assertEqual(display.caps_cached(q, run=run), {"kinds": ["vnc", "spice", "rdp"], "spice": True})
            self.assertEqual(len(calls), 3)
            os.utime(q, ns=(1, 1))                                                     # a new build of QEMU installed
            display.caps_cached(q, run=run)
            self.assertEqual(len(calls), 6)
            display.caps_cached(os.path.join(d, "missing"), run=run)                   # none installed: asked once, kept too
            display.caps_cached(os.path.join(d, "missing"), run=run)
            self.assertEqual(len(calls), 9)


class Netns(unittest.TestCase):
    def test_a_python_without_os_setns_enters_a_containers_network_through_the_c_library(self):
        from unittest.mock import patch
        import errno
        self.assertEqual(display.CLONE_NEWNET, getattr(os, "CLONE_NEWNET", 0x40000000))
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
        self.addCleanup(srv.close)
        with patch.object(os, "setns", None, create=True):                            # Python 3.10 and 3.11 have none
            try:                                                                       # this process's own network: as root it is entered,
                display._in_netns("net", srv.getsockname()[1], netns_dir="/proc/self/ns", timeout=2).close()
            except OSError as e:                                                       # otherwise the kernel itself refuses (not Python)
                self.assertEqual(e.errno, errno.EPERM, e)


class Info(unittest.TestCase):
    def test_written_read_and_removed_with_a_start_that_has_none(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(display.read_info(d))
            self.assertFalse(display.up(d))
            info = {"kind": "vnc", "vnc": os.path.join(d, "vnc.sock"), "spice": None, "rdp": None}
            display.write_info(d, info)
            self.assertEqual(display.read_info(d), info)
            self.assertFalse(display.up(d))                             # its QEMU has not made the socket yet
            s = socket.socket(socket.AF_UNIX); s.bind(info["vnc"])
            self.assertFalse(display.up(d))                            # the file is there, nobody listens: not a screen
            s.listen(1)
            self.assertTrue(display.up(d))
            s.close()
            self.assertFalse(display.up(d))                            # a QEMU ended hard leaves the file: still not a screen
            display.clear(d)
            self.assertFalse(os.path.exists(info["vnc"]))
            display.clear(d)                                            # nothing to remove is not an error
            display.write_info(d, None)
            self.assertIsNone(display.read_info(d))
            self.assertEqual([f for f in os.listdir(d) if f.startswith("display.json")], [])

    def test_a_file_that_is_not_an_info_reads_as_none(self):
        with tempfile.TemporaryDirectory() as d:
            for text in ("", "[]", "{", json.dumps({"kind": "telnet"})):
                with open(display.info_path(d), "w") as f:
                    f.write(text)
                self.assertIsNone(display.read_info(d), text)

    def test_a_containers_screen_is_inside_its_own_network(self):
        self.assertIsNone(display.ctr_info({"console": "telnet"}, "twinax-0a1b2c3d-7"))
        self.assertEqual(display.ctr_info({"console": "rdp"}, "twinax-0a1b2c3d-7"),
                         {"kind": "rdp", "netns": "twinax-0a1b2c3d-7", "vnc": None, "spice": None, "rdp": None})


class Request(unittest.TestCase):
    def test_only_a_lab_a_node_and_a_known_word(self):
        self.assertEqual(display.request({"lab": LAB, "node": "7"}), {"lab": LAB, "node": 7, "what": "vnc"})
        self.assertEqual(display.request({"lab": LAB, "node": 7, "what": "native"})["what"], "native")
        for what in ("shell", "part:fpc0"):                                           # text doors (audit 12-08, M4)
            self.assertEqual(display.request({"lab": LAB, "node": 7, "what": what})["what"], what)
        for bad in ([], {"lab": "../../etc", "node": 1}, {"lab": LAB}, {"lab": LAB, "node": "x"}, {"lab": LAB, "node": 1, "what": "bash"},
                    {"lab": LAB, "node": 1, "what": "part:../x"}, {"lab": LAB, "node": 1, "what": "part:"}):
            with self.assertRaises(display.Refused) as e:
                display.request(bad)
            self.assertEqual(e.exception.code, 400)

    def test_the_protocol_a_request_gets(self):
        vnc, spice, nospice, rdp = ({"kind": "vnc"}, {"kind": "spice", "spice": "/x/spice.sock"}, {"kind": "spice", "spice": None}, {"kind": "rdp"})
        self.assertEqual([display.protocol(i, "vnc") for i in (vnc, spice, nospice, rdp)], ["vnc"] * 4)        # the browser's: always VNC
        self.assertEqual([display.protocol(i, "native") for i in (vnc, spice, nospice, rdp)], ["vnc", "spice", "vnc", "rdp"])
        self.assertEqual(display.protocol(rdp, "rdp"), "rdp")
        with self.assertRaisesRegex(display.Refused, "not a remote desktop"):
            display.protocol(vnc, "rdp")


class Screen:
    """A device's screen on a unix socket: says a banner, then answers what it gets (a short piece prefixed)."""

    def __init__(self, path, banner=b"RFB 003.008\n"):
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(path)
        self.srv.listen(4)
        self.banner, self.closed = banner, threading.Event()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self.one, args=(c,), daemon=True).start()

    def one(self, c):
        c.sendall(self.banner)
        try:
            for d in iter(lambda: c.recv(4096), b""):
                c.sendall(b"got:" + d if len(d) < 100 else d)        # a long piece comes back as it is
        except OSError:
            pass
        self.closed.set()
        c.close()


class Door(unittest.TestCase):
    """POST /display on a real paired listener: the master's certificate, the screen's bytes both ways."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="l6b-door-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.master, self.agent, self.wd = (os.path.join(self.d, n) for n in ("master", "agent", "wd"))
        for p in (self.master, self.agent, self.wd):
            os.makedirs(p)
        pki.ensure_ca(self.master)
        self.cert, self.key = pki.server_files(self.master)                       # CN twinax-master, of the cluster's CA
        shutil.copy(os.path.join(self.master, "ca.pem"), os.path.join(self.agent, "ca.pem"))
        self.info = {"kind": "vnc", "vnc": os.path.join(self.wd, "vnc.sock"), "spice": None, "rdp": None}
        self.screen = Screen(self.info["vnc"])
        self.found = []

        def find(req):
            self.found.append(req)
            if req["node"] == 9:
                raise display.Refused("that device is not running on this machine")
            return None if req["node"] == 8 else self.info
        self.srv = pairing._serve(self.agent, 0, "127.0.0.1", {("POST", "/display"): display.route(find)},
                                  client_ca=os.path.join(self.agent, "ca.pem"))
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.addCleanup(self.screen.srv.close)

    def ask(self, body, cert=None):
        ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
        ctx.load_cert_chain(*(cert or (self.cert, self.key)))
        s = ctx.wrap_socket(socket.create_connection(("127.0.0.1", self.port), timeout=5))
        data = json.dumps(body).encode()
        s.sendall(b"POST /display HTTP/1.1\r\nContent-Length: %d\r\n\r\n" % len(data) + data)
        return s

    def head(self, s):
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += s.recv(4096)
        head, rest = buf.split(b"\r\n\r\n", 1)
        return head.decode(), rest

    def read(self, s, n, got=b""):
        while len(got) < n:
            more = s.recv(n - len(got))
            if not more:
                break
            got += more
        return got

    def test_the_connection_becomes_the_screen_both_ways(self):
        s = self.ask({"lab": LAB, "node": 7})
        head, rest = self.head(s)
        self.assertIn("200", head.splitlines()[0])
        self.assertIn("X-Twinax-Display: vnc", head)
        self.assertEqual(self.read(s, 12, rest), b"RFB 003.008\n")
        s.sendall(b"RFB 003.008\n")
        self.assertEqual(self.read(s, 16), b"got:RFB 003.008\n")
        big = os.urandom(300000)                                                   # more than any one buffer
        s.sendall(big)
        self.assertEqual(self.read(s, len(big)), big)
        self.assertEqual(self.found, [{"lab": LAB, "node": 7, "what": "vnc"}])
        s.close()
        self.assertTrue(self.screen.closed.wait(5), "the screen's connection was left open after the master closed its own")

    def test_a_screen_that_closes_ends_the_masters_connection(self):
        s = self.ask({"lab": LAB, "node": 7})
        _, rest = self.head(s)
        self.read(s, 12, rest)
        self.screen.srv.close()
        os.remove(self.info["vnc"])
        s2 = self.ask({"lab": LAB, "node": 7})
        head, _ = self.head(s2)
        self.assertIn("409", head.splitlines()[0])                                 # its socket is gone: said, not hung
        s.close(); s2.close()

    def test_refusals_are_sentences_with_their_status(self):
        for body, code, words in (({"lab": LAB, "node": 9}, "409", "not running on this machine"),
                                  ({"lab": LAB, "node": 8}, "409", "has no screen on this machine"),
                                  ({"lab": "x", "node": 7}, "400", "bad lab id"),
                                  ({"lab": LAB, "node": 7, "what": "rdp"}, "400", "not a remote desktop")):
            s = self.ask(body)
            head, rest = self.head(s)
            self.assertIn(code, head.splitlines()[0], body)
            self.assertIn(words, rest.decode() + s.recv(4096).decode() if not rest else rest.decode())
            s.close()

    def test_only_the_master_may_ask(self):
        other = os.path.join(self.d, "other")
        os.makedirs(other)
        try:
            cert_key = pki.issue(self.master, "member-1")                          # a certificate of the cluster, but not the master's
        except Exception as e:
            self.skipTest(f"no member certificate could be issued here: {e}")
        c, k = os.path.join(other, "c.pem"), os.path.join(other, "k.pem")
        for path, text in ((c, cert_key[0]), (k, cert_key[1])):
            with open(path, "w") as f:
                f.write(text)
        s = self.ask({"lab": LAB, "node": 7}, cert=(c, k))
        head, _ = self.head(s)
        self.assertIn("403", head.splitlines()[0])
        self.assertEqual(self.found, [])                                           # never looked for the device
        s.close()

    def test_an_rdp_console_is_reached_on_its_loopback_forward(self):
        guest = socket.socket(); guest.bind(("127.0.0.1", 0)); guest.listen(1)
        self.info.update(kind="rdp", rdp=guest.getsockname()[1])
        s = self.ask({"lab": LAB, "node": 7, "what": "native"})
        head, _ = self.head(s)
        self.assertIn("X-Twinax-Display: rdp", head)
        c, _ = guest.accept()
        s.sendall(b"\x03\x00\x00\x0b")
        self.assertEqual(c.recv(4), b"\x03\x00\x00\x0b")
        c.sendall(b"\x03\x00\x00\x13")
        self.assertEqual(self.read(s, 4), b"\x03\x00\x00\x13")
        s.close(); c.close(); guest.close()


class Finder(unittest.TestCase):
    def test_only_a_device_that_runs_here_now_and_by_what_its_start_wrote(self):
        with tempfile.TemporaryDirectory() as d:
            wd = os.path.join(d, "labs", LAB, "7")
            os.makedirs(wd)
            info = {"kind": "vnc", "vnc": os.path.join(wd, "vnc.sock"), "spice": None, "rdp": None}
            display.write_info(wd, info)
            L = types.SimpleNamespace(lock=threading.Lock(), states={(LAB, 7): {"state": "running"}, (LAB, 5): {"state": "failed"}},
                                      want={(LAB, 7): {"type": "qemu"}, (LAB, 5): {"type": "qemu"}}, workdir=lambda lab, node: os.path.join(d, "labs", lab, str(node)))
            find = display.finder(L)
            self.assertEqual(find({"lab": LAB, "node": 7}), info)
            for node in (5, 6):
                with self.assertRaisesRegex(display.Refused, "not running on this machine"):
                    find({"lab": LAB, "node": node})



class TextDoors(unittest.TestCase):
    """Audit 12-08, M4: "Container shell" showed the container's first process; a container whose program is a daemon
    could not be typed into. The agent now starts a shell inside it (the runtime's exec), and serves a part's console
    (which the master asked of agents that had no such door)."""

    def launcher(self, d, typ="docker"):
        return types.SimpleNamespace(lock=threading.Lock(), states={(LAB, 7): {"state": "running"}}, want={(LAB, 7): {"type": typ}},
                                     workdir=lambda lab, node: os.path.join(d, str(node)))

    def test_a_shell_is_the_runtimes_exec_of_the_running_container_only(self):
        got = []
        door = display.text_door(self.launcher("/nonexistent"), runtime=lambda: ("crun", "/usr/bin/crun"),
                                 shell=lambda path, cid: got.append((path, cid)) or "pty")
        self.assertEqual(door({"lab": LAB, "node": 7, "what": "shell"}), "pty")
        import ctr
        self.assertEqual(got, [("/usr/bin/crun", ctr.name_of(LAB, 7))])
        with self.assertRaisesRegex(display.Refused, "not running"):
            door({"lab": LAB, "node": 8, "what": "shell"})
        with self.assertRaisesRegex(display.Refused, "only for container"):
            display.text_door(self.launcher("/x", "qemu"))({"lab": LAB, "node": 7, "what": "shell"})
        with self.assertRaisesRegex(display.Refused, "no container runtime"):
            display.text_door(self.launcher("/x"), runtime=lambda: (None, None))({"lab": LAB, "node": 7, "what": "shell"})

    def test_the_runtimes_refusal_is_said_and_nothing_is_left(self):
        before = set(os.listdir(tempfile.gettempdir()))
        run = lambda argv, **kw: types.SimpleNamespace(returncode=1, stdout="", stderr="crun: container `x` is not running")
        with self.assertRaisesRegex(display.Refused, "is not running"):
            display.exec_shell("/usr/bin/crun", "x", run=run)
        self.assertEqual({f for f in set(os.listdir(tempfile.gettempdir())) - before if f.startswith("twinax-shell-")}, set())

    def test_a_parts_console_is_its_socket_from_the_plan(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "7"))
            with open(os.path.join(d, "7", display.PLAN), "w") as f:
                json.dump({"parts": [{"name": "re", "console": "/a"}, {"name": "fpc0", "console": os.path.join(d, "fpc.sock")}]}, f)
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(os.path.join(d, "fpc.sock"))
            srv.listen(1)
            door = display.text_door(self.launcher(d, "qemu"))
            s = door({"lab": LAB, "node": 7, "what": "part:fpc0"})
            c, _ = srv.accept()
            s.sendall(b"x")
            self.assertEqual(c.recv(1), b"x")
            for x in (s, c, srv):
                x.close()
            with self.assertRaisesRegex(display.Refused, "no part re with a console"):      # the control part: the device's own
                door({"lab": LAB, "node": 7, "what": "part:re"})

    def test_a_write_a_close_cuts_never_reaches_a_file_that_took_its_number(self):
        """Review of the 12-13 fixes: the write read the descriptor's number, a close gave it back, a file opened meanwhile
        got it, and the typed bytes went into that file."""
        import pty, tty
        from unittest.mock import patch
        master, slave = pty.openpty()
        tty.setraw(slave)
        p, real, other = display.Pty(master), os.write, []
        path = os.path.join(tempfile.mkdtemp(), "other")
        self.addCleanup(shutil.rmtree, os.path.dirname(path), True)

        def write(fd, data):
            if not other:                                     # the terminal closes between the check and the write, and
                p.close()                                     # a file takes the lowest free number: the one just closed
                other.append(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
            return real(fd, data)
        try:
            with patch.object(display.os, "write", write):
                try:
                    p.sendall(b"secret")
                except OSError:
                    pass
        finally:
            for fd in other + [slave]:
                os.close(fd)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"")

    def test_a_resize_in_what_is_typed_sizes_the_terminal_and_is_taken_out(self):
        import fcntl, pty, struct, termios, tty
        master, slave = pty.openpty()
        tty.setraw(slave)                                     # bytes as sent: a line-mode terminal waits for a newline
        p = display.Pty(master)
        try:
            for chunk in (b"ab\x1b]twinax-re", b"size;120;40\x07cd", b"\x1b", b"e\x1b]twinax-resize;90;20\x07f"):
                p.sendall(chunk)
            import select
            got = b""
            while select.select([slave], [], [], 0.3)[0]:
                got += os.read(slave, 100)
            self.assertEqual(got, b"ab\x1b]twinax-resize;120;40\x07cd\x1be\x1b]twinax-resize;90;20\x07f".replace(
                b"\x1b]twinax-resize;120;40\x07", b"").replace(b"\x1b]twinax-resize;90;20\x07", b""))   # a lone Escape is a key
            rows, cols = struct.unpack("HHHH", fcntl.ioctl(slave, termios.TIOCGWINSZ, b"\0" * 8))[:2]
            self.assertEqual((cols, rows), (90, 20))
        finally:
            p.close()
            os.close(slave)

    def test_closing_while_a_read_waits_hangs_the_terminal_up_and_the_shell_ends(self):
        """Audit 12-13, C2-02: the close did not wake a read blocked on the terminal, so it was never hung up and the
        shell lived on."""
        import pty, subprocess, time
        master, slave = pty.openpty()
        sh = subprocess.Popen(["sh", "-c", "read x"], stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
                              preexec_fn=lambda: __import__("fcntl").ioctl(0, __import__("termios").TIOCSCTTY, 0))
        os.close(slave)
        p = display.Pty(master)
        got = []
        t = threading.Thread(target=lambda: got.append(p.recv(100)), daemon=True)   # never holds the run if it fails
        try:
            t.start()
            time.sleep(0.3)                                   # the read is waiting
            p.close()
            t.join(3)
            self.assertFalse(t.is_alive())
            self.assertEqual(got, [b""])
            self.assertIsNotNone(sh.wait(5))                  # hung up: the shell ended
        finally:
            if sh.poll() is None:
                sh.kill()
                sh.wait()

    def test_the_agents_listener_has_the_text_doors(self):
        src = open(os.path.join(HERE, "..", "..", "agent", "twinax_agent.py")).read()
        self.assertIn("display.route(display.finder(self.launcher), text=display.text_door(self.launcher))", src)

if __name__ == "__main__":
    unittest.main()

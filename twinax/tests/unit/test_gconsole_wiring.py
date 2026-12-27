"""Graphical consoles, where they meet the files others own: the launcher (a vnc, spice or rdp device gets its screen and
keeps no port of the network), the agent's listener and capabilities, which agent builds such a device, and the
terminal route that hands a screen's WebSocket on."""
import ast, json, os, sys, tempfile, types, unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import test_launcher as tl                    # its fake machine and image cache
import caps, display, launcher, pairing

LAB = tl.LAB


def screen_device(console, **kw):
    return tl.vios(console=console, **kw)


class Recorder:
    """The console recorder as the launcher sees it: up, native or not; keeps what it was asked."""

    def __init__(self, up=True):
        self.up, self.asked = up, []

    def __call__(self, req):
        self.asked.append(req)
        if not self.up:
            return None
        if req["op"] == "list":
            return {"ok": True, "devices": []}
        return {"ok": True}


class Launch(tl.Base):
    def start(self, entry, recorder=None, busy=()):
        self.busy = set(busy)
        L = launcher.Launcher(self.tmp, tl.Cache(self.tmp), run=self.host.run, port_free=lambda p: p not in self.busy,
                              port_open=lambda p: False, threaded=False, recorder=recorder, qemu_version="10.2.4")
        L._go = lambda gate, wait_s=0.0: True
        with patch.object(launcher, "_any_free_port", lambda: 29417):
            L.reconcile([entry])
        return L

    def argv(self):
        return self.host.units["twinax-9858adcd-2"]["argv"]

    def test_a_vnc_device_gets_its_screen_on_a_socket_in_its_own_folder_and_nothing_on_its_console_port(self):
        rec = Recorder()
        L = self.start(screen_device("vnc"), rec, busy={32898})                # the port is held (the master's relay): never waited for
        self.assertEqual(self.states(L)[(LAB, 2)][0], "starting", self.states(L))
        argv = self.argv()
        i = argv.index("-vnc")
        self.assertEqual(argv[i:], ["-vnc", f"unix:{self.wd()}/vnc.sock,share=force-shared", "-usb", "-device", "usb-tablet"])   # last of all
        self.assertIn("-display", argv)
        self.assertEqual(argv[argv.index("-display") + 1], "none")
        self.assertNotIn("32898", " ".join(argv))                              # no word of the line names its console port
        attach = next(r for r in rec.asked if r["op"] == "attach")
        self.assertNotIn("serve", attach)                                      # its serial line is recorded, served on no port
        self.assertEqual(attach["upstream"], {"listen": f"{self.wd()}/console.sock"})
        self.assertEqual(display.read_info(self.wd()), {"kind": "vnc", "vnc": f"{self.wd()}/vnc.sock", "spice": None, "rdp": None})

    def test_without_a_recorder_its_serial_line_goes_nowhere_and_it_runs_once_its_screen_is_there(self):
        L = self.start(screen_device("vnc"))
        argv = self.argv()
        self.assertEqual(argv[argv.index("-serial") + 1], "null")
        self.assertNotIn("32898", " ".join(argv))
        L.reconcile([screen_device("vnc")])
        self.assertEqual(self.states(L)[(LAB, 2)][0], "starting")              # its QEMU has not made the screen's socket yet
        import socket
        s = socket.socket(socket.AF_UNIX); s.bind(os.path.join(self.wd(), "vnc.sock")); s.listen(1)
        L.reconcile([screen_device("vnc")])
        self.assertEqual(self.states(L)[(LAB, 2)][0], "running")
        s.close()

    def test_an_rdp_device_gets_a_card_of_its_own_after_everything_else(self):
        L = self.start(screen_device("rdp"), Recorder())
        argv = self.argv()
        self.assertEqual(argv[-4:], ["-netdev", "user,id=twinaxrdp,restrict=on,net=169.254.77.0/24,dhcpstart=169.254.77.15,"
                                                "hostfwd=tcp:127.0.0.1:29417-169.254.77.15:3389",
                                     "-device", f"e1000,netdev=twinaxrdp,mac={display.rdp_mac(LAB, 2)}"])
        self.assertLess(argv.index("virtio-blk-pci,drive=twinaxd0,iothread=twinaxio"), argv.index("-vnc"))    # the image's cards and disks first
        self.assertEqual(display.read_info(self.wd())["rdp"], 29417)

    def test_a_spice_device_is_served_spice_only_where_the_qemu_has_it(self):
        for has in (False, True):
            self.host.units.clear()
            # one probe cache since the full review 12-06 (B23): each QEMU build is asked once, so each case starts empty
            with patch.object(display, "caps", lambda qemu, **k: {"kinds": ["vnc", "spice"], "spice": has}), patch.dict(display._caps_seen, clear=True):
                self.start(screen_device("spice"), Recorder())
            self.assertEqual("-spice" in self.argv(), has)
            self.assertIn("-vnc", self.argv())
            self.assertEqual(bool(display.read_info(self.wd())["spice"]), has)

    def test_a_familys_own_screen_options_never_reach_the_line(self):
        e = screen_device("vnc")
        e["qemu"]["options"] += " -vnc :1 -spice port=5930,disable-ticketing -vga std -usbdevice tablet"
        self.start(e, Recorder())
        argv = self.argv()
        self.assertEqual([a for a in argv if a in ("-vnc", "-spice")], ["-vnc"])
        self.assertNotIn(":1", argv)
        self.assertNotIn("usb-tablet", argv)                                   # the family brought its own pointer
        self.assertEqual(argv[argv.index("-vga") + 1], "std")

    def test_a_text_device_is_started_as_before_and_an_older_screen_file_is_removed(self):
        os.makedirs(self.wd())
        display.write_info(self.wd(), {"kind": "vnc", "vnc": "/x/vnc.sock", "spice": None, "rdp": None})
        rec = Recorder()
        self.start(tl.vios(), rec)
        self.assertNotIn("-vnc", self.argv())
        self.assertEqual(next(r for r in rec.asked if r["op"] == "attach")["serve"], 32898)
        self.assertIsNone(display.read_info(self.wd()))
        self.host.units.clear()
        with patch.object(launcher.Launcher, "_wait_free", lambda self, port, seconds=5.0: self.port_free(port)):
            L = self.start(tl.vios(), Recorder(), busy={32898})                # a text console needs its port: still waited for, still said
        self.assertIn("console port 32898 is in use", self.states(L)[(LAB, 2)][1])

    def test_a_console_no_machine_gives_and_a_screen_on_a_type_without_one_are_sentences(self):
        L = self.start(screen_device("ssh"))
        self.assertIn("a ssh console is not one this machine can give", self.states(L)[(LAB, 2)][1])
        e = {**tl.vpcs(), "console": "vnc"}
        L = launcher.Launcher(self.tmp, tl.Cache(self.tmp), run=self.host.run, port_free=lambda p: True, port_open=lambda p: False, threaded=False)
        L.reconcile([e])
        self.assertIn("a vpcs device has a text console only", self.states(L)[(LAB, 1)][1])


class Agent(unittest.TestCase):
    def test_the_listener_has_the_screens_door_only_when_given_one(self):
        with tempfile.TemporaryDirectory() as d:
            for kw, has in (({}, False), ({"screen": display.route(lambda req: None)}, True)):
                seen = {}
                with patch.object(pairing, "_serve", lambda d, port, host, routes, client_ca=None: seen.update(routes)):
                    pairing.master_server(d, lambda a: None, **kw)
                self.assertEqual(("POST", "/display") in seen, has)
            self.assertTrue(display.route(lambda req: None).stream)

    def test_the_agent_says_which_screens_its_qemu_can_show_asking_its_qemu_once_per_build(self):
        asked = []

        def probe(qemu, **k):
            asked.append(qemu)
            return {"kinds": ["vnc", "spice", "rdp"], "spice": False}
        with patch.object(display, "caps", probe), patch.dict(display._caps_seen, clear=True):
            for _ in range(3):                                                 # three caps beats
                self.assertEqual(caps._display(), {"kinds": ["vnc", "spice", "rdp"], "spice": False})
        self.assertEqual(len(asked), 1)
        with open(os.path.join(HERE, "..", "..", "agent", "caps.py")) as f:
            src = f.read()
        self.assertIn('"display": _safe(_display)', src)
        with open(os.path.join(HERE, "..", "..", "agent", "twinax_agent.py")) as f:
            src = f.read()
        self.assertIn("screen=display.route(display.finder(self.launcher), text=display.text_door(self.launcher))", src)


def fn(path, *names):
    """Functions of a module that cannot be imported whole here, as written."""
    with open(os.path.join(HERE, "..", "..", path), encoding="utf-8") as f:
        src = f.read()
    return [n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name in names], src


class Server(unittest.TestCase):
    def live(self, *names):
        nodes, _ = fn("live.py", *names)
        import placement

        class SpecError(Exception):
            pass
        ns = {"clusterspec": types.SimpleNamespace(SpecError=SpecError), "SpecError": SpecError}
        exec(compile(ast.Module(nodes, []), "live.py", "exec"), ns)
        self._mods = {"placement": placement, "display": display}
        return ns

    def test_an_agent_builds_a_screen_for_a_qemu_device_and_a_container_only(self):
        ns = self.live("agent_builds")
        with patch.dict(sys.modules, self._mods):
            for node, want in (({"type": "qemu"}, True), ({"type": "qemu", "console": "vnc"}, True), ({"type": "qemu", "console": "rdp"}, True),
                               ({"type": "qemu", "console": "spice"}, True), ({"type": "docker", "console": "rdp"}, True),
                               ({"type": "iol", "console": "vnc"}, False), ({"type": "vpcs", "console": "vnc"}, False),
                               ({"type": "qemu", "console": "ssh"}, False), ({"type": "dynamips"}, True),   # a Dynamips router is agent-built (L6a2)
                               ({"type": "dynamips", "console": "vnc"}, False)):
                self.assertEqual(ns["agent_builds"](node), want, node)

    def test_a_device_with_a_screen_goes_only_to_a_machine_that_can_show_it(self):
        ns = self.live("screen_check", "screen_why")
        pool = [{"id": "m1", "name": "hp", "caps": {"display": {"kinds": ["vnc"]}}}, {"id": "m2", "name": "old", "caps": {"kvm": True}}]
        cl = types.SimpleNamespace(CTL=types.SimpleNamespace(pool_members=lambda: pool))
        with patch.dict(sys.modules, self._mods):
            ns["screen_check"]({"name": "Win"}, {"type": "qemu", "console": "vnc"}, "m1", cl)
            ns["screen_check"]({"name": "R1"}, {"type": "qemu", "console": "telnet"}, "m2", cl)      # a text console asks nothing
            with self.assertRaisesRegex(ns["SpecError"], "Win has a vnc console and the machine old cannot give it one: its agent is older"):
                ns["screen_check"]({"name": "Win"}, {"type": "qemu", "console": "vnc"}, "m2", cl)

    def test_the_terminal_route_hands_a_screen_on_after_its_own_origin_check(self):
        _, src = fn("term.py")
        route = src[src.index("def _route(c):"):src.index("def ticket_post(c):")]
        self.assertLess(route.index("origin_ok(c.handler)"), route.index('c.q.get("mode") in ("screen", "rdp")'))
        self.assertLess(route.index('c.q.get("mode") in ("screen", "rdp")'), route.index("watch(c.handler"))
        self.assertIn("return gconsole.route(c)", route)

    def test_the_text_relay_never_dials_a_screen_and_the_service_starts_the_screens_own(self):
        import conrelay
        dev = lambda node, console: {"lab": LAB, "node": node, "console": console, "console_port": 33000 + node}
        m = types.SimpleNamespace(id="m1", dial="10.0.0.5", addr="10.0.0.5", caps={})
        ctl = types.SimpleNamespace(store=types.SimpleNamespace(all=lambda: [m]), _unusable=lambda m, s: "",
                                    desired=types.SimpleNamespace(get=lambda mid: {"devices": [dev(1, "telnet"), dev(2, "vnc"), dev(3, "rdp")]}),
                                    running_entries=lambda: [{"lab": LAB, "node": n} for n in (1, 2, 3)])
        self.assertEqual(conrelay.wanted(ctl), {33001: ("10.0.0.5", 33001)})
        _, src = fn("twinax.py")
        self.assertLess(src.index("import gconsole"), src.index("core.main()"))   # its routes are there before the service listens
        calls = [ast.unparse(n) for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and isinstance(n.func.value, ast.Name) and n.func.value.id == "gconsole"]
        self.assertEqual(calls, ["gconsole.start()"])                          # the relay, in its signed-in mode only (no arguments
        self.assertLess(src.index("gconsole.start()"), src.index("core.main()"))   # to open it: test_gconsole.Relay)

    def test_a_screens_share_ticket_is_refused_on_the_text_route(self):
        import socket
        core = types.ModuleType("core")                                        # term.py's core needs the server's files: faked
        core.EXTRA_ROUTES, core.SENT, core.LABS = {}, object(), "/unused"

        class Fail(Exception):
            def __init__(self, code, msg):
                super().__init__(msg)
                self.code, self.msg = code, msg
        core.Fail = Fail
        for name in ("need_lab", "lab_uuid", "lab_nodes", "console_port", "console_port_of", "console_dial", "exists", "lab_paths"):
            setattr(core, name, lambda *a, **k: None)
        with patch.dict(sys.modules, {"core": core}):
            import term, gconsole
        hub = type(term.hub)()
        s = hub.share("ana", "/a.yaml", 2, "screen", "Win", "bob", 5, False, {"ana", "bob"}, "lab-id")
        server, client = socket.socketpair()
        h = types.SimpleNamespace(connection=server, headers={"Sec-WebSocket-Key": "x", "Upgrade": "websocket"}, wfile=server.makefile("wb"))
        with patch.object(term, "hub", hub), patch.object(term, "SESSIONS", {("ana", "lab-id", 2, "screen"): [gconsole.Open("lab-id", "3")]}):
            term.watch(h, {"username": "bob"}, s["ticket"])                     # the owner's open screen is in the same table
        h.wfile.close(); server.close()
        client.settimeout(5)
        said = b"".join(iter(lambda: client.recv(4096), b""))
        client.close()
        self.assertIn(b"that share is of a screen", said)
        self.assertEqual(s["state"], "ended")


if __name__ == "__main__":
    unittest.main()

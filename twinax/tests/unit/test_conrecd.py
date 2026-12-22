import asyncio, base64, json, os, re, socket, sys, tempfile, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "agent"))
import conrecd

LAB = "9858adcd-0000-4000-8000-000000000001"


def free_port():
    # free on every address, as the recorder binds it (0.0.0.0): a port free on 127.0.0.1 only can be a live connection's on
    # the machine's own address (12-03, server-1: "address already in use" on 34817)
    # held for the rest of the run (bound, never listening, SO_REUSEADDR): the recorder binds it beside the hold, and no other
    # suite or outgoing connection takes it in between, as it could a port found free and let go (two runs at once, 12-05)
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("0.0.0.0", 0))
    _HELD.append(s)
    return s.getsockname()[1]


_HELD = []


class Iac(unittest.TestCase):
    def test_negotiation_is_removed_also_across_chunks(self):
        st = [b""]
        self.assertEqual(conrecd.strip_iac(b"a\xff\xfd\x01b\xff", st), b"ab")
        self.assertEqual(conrecd.strip_iac(b"\xfb\x03c\xff\xffd", st), b"c\xffd")
        self.assertEqual(conrecd.strip_iac(b"\xff\xfa\x1f\x00\x50\x00\x18\xff\xf0e", st), b"e")
        self.assertEqual(st, [b""])


class Recorder(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp()
        self.d = conrecd.Daemon(self.tmp, os.path.join(self.tmp, "ctl.sock"))

    async def asyncTearDown(self):
        for a in list(self.d.att.values()):
            await a.stop(end=False)

    async def read(self, **kw):
        r = await self.d.handle({"op": "read", "lab": LAB, "node": 3, **kw})
        return base64.b64decode(r["data"]), r

    async def test_connect_mode_records_a_device_that_starts_later(self):
        port = free_port()
        await self.d.handle({"op": "attach", "lab": LAB, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "boot": "new"})
        await asyncio.sleep(0.1)                                        # the device is not up yet: the recorder keeps dialling
        said = []
        async def device(r, w):
            if not said:                                                # a device prints its boot text once
                said.append(1); w.write(b"\xff\xfb\x01\xff\xfb\x03first line\r\nSwitch>"); await w.drain()       # a telnet console: its option bytes are not text
            await asyncio.sleep(0.2); w.close()
        srv = await asyncio.start_server(device, "127.0.0.1", port)
        await asyncio.sleep(0.4)
        srv.close()
        data, r = await self.read()
        self.assertEqual(data, b"first line\r\nSwitch>")
        self.assertEqual((r["first_line"], r["boot"]), ("first line", 1))

    async def test_a_one_client_console_is_held_by_the_recorder_and_served_to_everyone(self):
        port, got, live = free_port(), [], []
        async def device(r, w):                                         # like a VPCS: one session at a time, a second caller is turned away
            if live:
                w.close(); return
            live.append(w)
            self.assertEqual(await r.readexactly(2), conrecd.TELNET_NOP)    # the wake-up no-op comes first
            w.write(b"VPCS> "); await w.drain()
            try:
                while True:
                    d = await r.read(100)
                    if not d:
                        break
                    got.append(d); w.write(d); await w.drain()
            finally:
                live.clear(); w.close()
        srv = await asyncio.start_server(device, "127.0.0.1", port)
        r = await self.d.handle({"op": "attach", "lab": LAB, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "serve": "auto", "boot": "new"})
        front = r["serve"]
        self.assertTrue(conrecd.FRONT_PORTS[0] <= front <= conrecd.FRONT_PORTS[1])
        self.assertEqual(await self.d.handle({"op": "front", "port": port}), {"ok": True, "serve": front})
        self.assertEqual(await self.d.handle({"op": "front", "port": port + 1}), {"ok": True, "serve": None})
        await asyncio.sleep(0.2)
        ar, aw = await asyncio.open_connection("127.0.0.1", front)
        br, bw = await asyncio.open_connection("127.0.0.1", front)
        await asyncio.sleep(0.1)
        aw.write(b"a"); bw.write(b"b"); await asyncio.sleep(0.2)
        self.assertEqual(sorted(b"".join(got)), sorted(b"ab"))         # both reach the device through its one session
        a, b = await ar.read(100), await br.read(100)
        self.assertEqual(sorted(a.replace(conrecd.IAC_HELLO, b"")), sorted(b"ab"))
        self.assertEqual(sorted(b.replace(conrecd.IAC_HELLO, b"")), sorted(b"ab"))
        self.assertEqual((await self.read())[0][:6], b"VPCS> ")
        for a_ in list(self.d.att.values()):                            # the recorder restarts: same port, so an address handed out stays right
            await a_.stop(end=False)
        d2 = conrecd.Daemon(self.tmp, os.path.join(self.tmp, "ctl.sock"))
        await d2.restore()
        self.assertEqual(await d2.handle({"op": "front", "port": port}), {"ok": True, "serve": front})
        await d2.handle({"op": "detach", "lab": LAB, "node": 3})
        self.assertEqual(await d2.handle({"op": "front", "port": port}), {"ok": True, "serve": None})
        aw.close(); bw.close(); srv.close()

    async def test_a_console_has_one_source_and_a_deleted_lab_leaves_nothing(self):
        other, port = "9858adcd-0000-4000-8000-000000000002", free_port()
        await self.d.handle({"op": "attach", "lab": other, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "boot": "new"})
        await self.d.handle({"op": "attach", "lab": LAB, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "boot": "new"})
        devs = (await self.d.handle({"op": "list"}))["devices"]
        self.assertEqual([(d["lab"], d["node"]) for d in devs], [(LAB, 3)])            # the earlier device on that console was let go
        self.assertIn("age", devs[0])
        self.assertEqual((await self.d.handle({"op": "labs"}))["labs"], sorted([LAB, other]))
        self.assertEqual(await self.d.handle({"op": "remove_lab", "lab": "../etc"}), {"ok": False, "error": "not a lab id"})
        self.assertEqual(await self.d.handle({"op": "remove_lab", "lab": LAB}), {"ok": True})
        self.assertEqual((await self.d.handle({"op": "labs"}))["labs"], [other])
        self.assertEqual((await self.d.handle({"op": "list"}))["devices"], [])

    async def test_listen_mode_serves_many_clients_and_carries_keys(self):
        sock, port = os.path.join(self.tmp, "dev.sock"), free_port()
        await self.d.handle({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})
        dr, dw = await asyncio.open_unix_connection(sock)               # the device dials in (QEMU's serial)
        dw.write(b"boot text\r\n"); await dw.drain()
        c1 = await asyncio.open_connection("127.0.0.1", port)
        c2 = await asyncio.open_connection("127.0.0.1", port)
        self.assertEqual(await c1[0].readexactly(len(conrecd.IAC_HELLO)), conrecd.IAC_HELLO)
        self.assertEqual(await c2[0].readexactly(len(conrecd.IAC_HELLO)), conrecd.IAC_HELLO)
        dw.write(b"Switch>"); await dw.drain()
        self.assertEqual(await c1[0].readexactly(7), b"Switch>")
        self.assertEqual(await c2[0].readexactly(7), b"Switch>")
        c1[1].write(b"\xff\xfd\x03en\r"); await c1[1].drain()            # negotiation never reaches the device
        self.assertEqual(await dr.readexactly(3), b"en\r")
        data, _ = await self.read()
        self.assertEqual(data, b"boot text\r\nSwitch>")                  # recorded with nobody watching, and while watched
        for c in (c1, c2):
            c[1].close()

    async def test_the_boot_so_far_is_shown_only_to_a_client_that_asks(self):
        sock, port = os.path.join(self.tmp, "dev.sock"), free_port()
        await self.d.handle({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})
        dr, dw = await asyncio.open_unix_connection(sock)
        dw.write(b"boot text\r\nSwitch>"); await dw.drain(); await asyncio.sleep(0.05)
        script = await asyncio.open_connection("127.0.0.1", port)       # a script: it must not be fed the old prompt
        app = await asyncio.open_connection("127.0.0.1", port)          # the app's terminal asks for the boot so far
        await script[0].readexactly(len(conrecd.IAC_HELLO)); await app[0].readexactly(len(conrecd.IAC_HELLO))
        app[1].write(conrecd.REPLAY); await app[1].drain()
        self.assertEqual(await app[0].readexactly(18), b"boot text\r\nSwitch>")
        dw.write(b"!"); await dw.drain()
        self.assertEqual(await script[0].readexactly(1), b"!")           # the script saw only what came after it connected
        self.assertEqual(await app[0].readexactly(1), b"!")
        with self.assertRaises(asyncio.TimeoutError):                    # and the request itself never reached the device
            await asyncio.wait_for(dr.readexactly(1), 0.1)
        for c in (script, app):
            c[1].close()
        dw.close()

    async def test_keys_typed_before_the_device_connects_reach_it_when_it_does(self):
        """A device just started counts as ready before its console is connected: what is typed meanwhile is held and
        sent when it connects (the first command after a restart was lost, 2026-12-02)."""
        sock, port = os.path.join(self.tmp, "dev.sock"), free_port()
        await self.d.handle({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})
        c = await asyncio.open_connection("127.0.0.1", port)
        await c[0].readexactly(len(conrecd.IAC_HELLO))
        c[1].write(b"\rip 10.77.0.1/24\r"); await c[1].drain()          # typed while no device is connected
        await asyncio.sleep(0.2)
        dr, dw = await asyncio.open_unix_connection(sock)               # the device dials in now
        self.assertEqual(await asyncio.wait_for(dr.readexactly(17), 2), b"\rip 10.77.0.1/24\r")
        c[1].write(b"show ip\r"); await c[1].drain()                    # and keys typed after it are not held back
        self.assertEqual(await asyncio.wait_for(dr.readexactly(8), 2), b"show ip\r")
        c[1].close(); dw.close()

    async def test_old_keys_never_land_in_a_boot(self):
        """Only what was typed in the last HELD_S is sent: a keystroke from long before never reaches a booting device."""
        old = conrecd.HELD_S
        conrecd.HELD_S = 0.2
        try:
            sock, port = os.path.join(self.tmp, "dev.sock"), free_port()
            await self.d.handle({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})
            c = await asyncio.open_connection("127.0.0.1", port)
            await c[0].readexactly(len(conrecd.IAC_HELLO))
            c[1].write(b"old\r"); await c[1].drain()
            await asyncio.sleep(0.5)
            dr, dw = await asyncio.open_unix_connection(sock)
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(dr.readexactly(1), 0.3)
            c[1].close(); dw.close()
        finally:
            conrecd.HELD_S = old

    async def test_keys_typed_before_a_dialled_console_answers_reach_it(self):
        """The recorder dials the device (telnet): keys typed before the device listens reach it once the dial succeeds."""
        port, serve = free_port(), free_port()
        await self.d.handle({"op": "attach", "lab": LAB, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "serve": serve,
                             "front": True, "boot": "new"})
        a = next(iter(self.d.att.values()))
        await asyncio.sleep(0.1)
        c = await asyncio.open_connection("127.0.0.1", a.serve)
        await c[0].readexactly(len(conrecd.IAC_HELLO))
        c[1].write(b"en\r"); await c[1].drain()
        got = []
        async def device(r, w):
            got.append(await r.readexactly(2 + 3)); await asyncio.sleep(1)
        srv = await asyncio.start_server(device, "127.0.0.1", port)
        for _ in range(40):
            if got:
                break
            await asyncio.sleep(0.05)
        self.assertEqual(got, [conrecd.TELNET_NOP + b"en\r"])          # after the wake-up no-op
        c[1].close(); srv.close()

    async def test_a_restart_of_the_device_is_a_new_boot_and_clients_stay(self):
        sock, port = os.path.join(self.tmp, "dev.sock"), free_port()
        await self.d.handle({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "serve": port, "boot": "new"})
        c = await asyncio.open_connection("127.0.0.1", port)
        await c[0].readexactly(len(conrecd.IAC_HELLO))
        dr, dw = await asyncio.open_unix_connection(sock)
        dw.write(b"one"); await dw.drain(); await asyncio.sleep(0.05); dw.close()
        self.assertEqual((await self.d.handle({"op": "boot", "lab": LAB, "node": 3}))["boot"], 2)
        dr, dw = await asyncio.open_unix_connection(sock)
        dw.write(b"two"); await dw.drain()
        self.assertEqual(await c[0].readexactly(6), b"onetwo")           # the same client saw both boots
        self.assertEqual((await self.read())[0], b"two")                 # the record keeps them apart
        self.assertEqual((await self.read(boot=1))[0], b"one")
        c[1].close()

    async def test_a_restarted_recorder_goes_on_in_the_same_boot(self):
        port = free_port()
        async def device(r, w):
            w.write(b"A"); await w.drain(); await asyncio.sleep(5)
        srv = await asyncio.start_server(device, "127.0.0.1", port)
        await self.d.handle({"op": "attach", "lab": LAB, "node": 3, "upstream": {"connect": ["127.0.0.1", port]}, "boot": "new"})
        await asyncio.sleep(0.2)
        for a in list(self.d.att.values()):
            await a.stop(end=False)
        d2 = conrecd.Daemon(self.tmp, os.path.join(self.tmp, "ctl2.sock"))
        await d2.restore()
        await asyncio.sleep(0.2)
        r = await d2.handle({"op": "read", "lab": LAB, "node": 3})
        self.assertEqual((base64.b64decode(r["data"]), r["boot"], r["boots"]), (b"AA", 1, [1]))
        for a in list(d2.att.values()):
            await a.stop(end=False)
        srv.close()

    async def test_exec_mode_records_a_commands_output_and_passes_the_time(self):
        out = os.path.join(self.tmp, "args")
        script = os.path.join(self.tmp, "dev.sh")
        open(script, "w").write(f'#!/bin/sh\necho "$1" >> {out}\necho "container says hi"\nexec sleep 5\n')   # exec: the detach's kill ends it, nothing left
        os.chmod(script, 0o755)
        await self.d.handle({"op": "attach", "lab": LAB, "node": 3, "upstream": {"exec": [script, "--since={since}"]}, "boot": "new"})
        await asyncio.sleep(0.4)
        data, r = await self.read()
        self.assertEqual((data, r["first_line"]), (b"container says hi\n", "container says hi"))
        self.assertRegex(open(out).read(), r"^--since=20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+Z\n$")
        await self.d.handle({"op": "detach", "lab": LAB, "node": 3})

    async def test_a_moved_devices_earlier_text_arrives_in_pages_once(self):
        sock = os.path.join(self.tmp, "dev.sock")
        await self.d.handle({"op": "attach", "lab": LAB, "node": 3, "upstream": {"listen": sock}, "boot": "same"})
        dr, dw = await asyncio.open_unix_connection(sock)
        dw.write(b"on the new machine"); await dw.drain(); await asyncio.sleep(0.05)
        page = lambda seq, text, last=False: {"op": "import", "id": "mv1", "lab": LAB, "node": 3, "seq": seq, "last": last, "data": base64.b64encode(text).decode()}
        self.assertEqual((await self.d.handle(page(0, b"GRUB\r\n")))["done"], False)
        self.assertEqual((await self.d.handle(page(0, b"GRUB\r\n")))["seq"], 0)            # the same page again: taken once
        self.assertEqual((await self.d.handle(page(2, b"skipped")))["seq"], 0)               # out of order: not taken
        self.assertTrue((await self.d.handle(page(1, b"Switch> on the old machine\r\n", True)))["done"])
        self.assertTrue((await self.d.handle(page(1, b"Switch> on the old machine\r\n", True)))["done"])   # the answer was lost: asked again, not doubled
        data, r = await self.read()
        self.assertEqual(data, b"GRUB\r\nSwitch> on the old machine\r\non the new machine")
        self.assertEqual((r["boots"], r["first_line"]), ([1], "GRUB"))
        dw.write(b" and on"); await dw.drain(); await asyncio.sleep(0.05)
        self.assertTrue((await self.read())[0].endswith(b"on the new machine and on"))
        dw.close()

    async def test_control_socket_and_the_call_helper(self):
        task = asyncio.ensure_future(self.d.run())
        await asyncio.sleep(0.1)
        loop = asyncio.get_event_loop()
        self.assertEqual(await loop.run_in_executor(None, conrecd.call, {"op": "ping"}, self.d.ctl), {"ok": True, "attached": 0})
        self.assertFalse((await loop.run_in_executor(None, conrecd.call, {"op": "nope"}, self.d.ctl))["ok"])
        self.assertIsNone(conrecd.call({"op": "ping"}, os.path.join(self.tmp, "absent.sock")))
        task.cancel()

    async def test_read_and_remove_of_a_device_that_is_not_attached(self):
        data, r = await self.read()
        self.assertEqual((data, r["boots"]), (b"", []))
        self.assertTrue((await self.d.handle({"op": "remove", "lab": LAB, "node": 3}))["ok"])


class SaysWhat(unittest.IsolatedAsyncioTestCase):
    """The recorder never lets go of a console in silence (deploy1-fixes12: a container's shell ended 0.1 s after its start
    and nothing said whether its console was closed from its side or taken from it): a detach, a remove, a replacing attach
    (with the asking client's pid), a device connection that ends or is dropped for another: one line each, the native
    recorder's words (native/console tests/events.rs)."""

    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp()
        self.d = conrecd.Daemon(self.tmp, os.path.join(self.tmp, "ctl.sock"))
        self.srv = await asyncio.start_unix_server(self.d._ctl_client, self.d.ctl)

    async def asyncTearDown(self):
        self.srv.close()
        for a in list(self.d.att.values()):
            await a.stop(end=False)

    async def ask(self, req):
        r, w = await asyncio.open_unix_connection(self.d.ctl)
        w.write(json.dumps(req).encode() + b"\n"); await w.drain()
        got = json.loads(await r.readline())
        w.close()
        return got

    async def device(self, node, data):
        r, w = await asyncio.open_unix_connection(os.path.join(self.tmp, f"c{node}.sock"))
        w.write(data); await w.drain(); await asyncio.sleep(0.1)
        return r, w

    async def test_a_detach_a_remove_a_replacing_attach_and_a_device_end_say_who_and_what(self):
        me = f" by pid {os.getpid()} ("
        attach = lambda n: self.ask({"op": "attach", "lab": LAB, "node": n, "upstream": {"listen": os.path.join(self.tmp, f"c{n}.sock")}, "boot": "new"})
        with self.assertLogs("twinax-console", "INFO") as got:
            self.assertTrue((await attach(2))["ok"])
            r, w = await self.device(2, b"hello")
            self.assertTrue((await attach(2))["ok"])                    # the same device again: the one before is let go, and said
            self.assertEqual(await r.read(10), b"")                     # its old connection was closed here
            r, w = await self.device(2, b"ab")
            r2, w2 = await self.device(2, b"")                          # a second dial-in on its socket replaces the first
            self.assertTrue((await self.ask({"op": "detach", "lab": LAB, "node": 2, "end": True}))["ok"])
            self.assertTrue((await attach(3))["ok"])
            r, w = await self.device(3, b"bye")
            w.close(); await asyncio.sleep(0.1)                         # its program ended
            self.assertTrue((await self.ask({"op": "remove", "lab": LAB, "node": 3}))["ok"])
            n = len(got.output)
            self.assertTrue((await self.ask({"op": "detach", "lab": LAB, "node": 9}))["ok"])       # nothing attached: nothing said
            self.assertEqual(len(got.output), n)
        said = "\n".join(got.output)
        L8 = LAB[:8]
        self.assertRegex(said, rf"twinax-console: {L8}/2: let go \(a new attach of it, boot closed\){re.escape(me)}[^)]*\): its unix device connection \(up \d+ ms\) closed here, 0 client\(s\), 5 bytes this boot")
        self.assertIn(f"twinax-console: {L8}/2: unix device connection dropped here (replaced by a new dial-in from pid {os.getpid()} (", said)
        self.assertRegex(said, rf"twinax-console: {L8}/2: let go \(detach, boot closed\){re.escape(me)}[^)]*\): its unix device connection \(up \d+ ms\) closed here, 0 client\(s\), 2 bytes this boot")
        self.assertRegex(said, rf"twinax-console: {L8}/3: unix device connection ended \(EOF\) after \d+ ms, 0 client\(s\), 3 bytes this boot")
        self.assertRegex(said, rf"twinax-console: {L8}/3: let go \(remove, boot closed\){re.escape(me)}[^)]*\): no device connection")
        self.assertEqual(said.count("/2: unix device connection ended"), 0)    # what this recorder closed is never "ended"


class SelfConnect(unittest.TestCase):
    """Found 2026-11-26 ("console port in use", a start refused in the regression and a move failed in the soak): a client
    that keeps dialling a local port nobody listens on is in the end given that port as its own and connects to itself."""

    def provoke(self):
        import socket
        lo, hi = map(int, open("/proc/sys/net/ipv4/ip_local_port_range").read().split())
        reserved = open("/proc/sys/net/ipv4/ip_local_reserved_ports").read().strip()
        port = lo + 172                                               # connect() numbers from the low end in steps of two: the same parity
        if reserved:
            self.skipTest("this machine keeps ports away from outgoing connections: the kernel cannot be made to do it here")
        for _ in range(400000):
            s = socket.socket()
            try:
                s.connect(("127.0.0.1", port))
                return s, port
            except OSError:
                s.close()
        self.skipTest("the kernel never gave the dial its own port")

    def test_a_dial_that_reached_itself_is_told_from_a_real_one(self):
        import socket
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "agent"))
        import conrecd, launcher
        s, port = self.provoke()
        try:
            self.assertTrue(conrecd.reached_itself(s))
        finally:
            conrecd.drop_now(s)                                       # reset: closed politely, the port would stay taken a minute
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
        c = socket.create_connection(srv.getsockname())
        self.assertFalse(conrecd.reached_itself(c))
        for x in (c, srv):
            x.close()
        # and the launcher's "does its console answer" never says yes to a port nobody listens on, however often it asks
        self.assertFalse(any(launcher._port_open(port) for _ in range(30000)))
        # and the port is still the device's to take: no socket of THIS process holds it (a bind test failed when another
        # program's outgoing connection drew the same ephemeral port during a regression, 2026-11-28)
        self.assertEqual(self.own_sockets_on(port), [])

    @staticmethod
    def own_sockets_on(port):
        mine = set()
        for fd in os.listdir("/proc/self/fd"):
            try:
                link = os.readlink(f"/proc/self/fd/{fd}")
            except OSError:
                continue
            if link.startswith("socket:["):
                mine.add(link[8:-1])
        held = []
        for table in ("/proc/net/tcp", "/proc/net/tcp6"):
            try:
                rows = open(table).read().splitlines()[1:]
            except OSError:
                continue
            for row in rows:
                f = row.split()
                if int(f[1].rsplit(":", 1)[1], 16) == port and f[9] in mine:
                    held.append(row.strip())
        return held


if __name__ == "__main__":
    unittest.main()


class ConsolePeers(unittest.TestCase):
    """Audit CB-12 (12-04): a member's consoles were open to anyone on its network (type on any lab device, read its boot
    record). Only this machine and the server it is paired with may connect now."""
    def test_only_this_machine_and_its_server(self):
        import json as _j, tempfile as _t
        d = _t.mkdtemp()
        _j.dump({"m": "192.168.1.10", "p": 8491, "old": ["10.0.0.5"]}, open(os.path.join(d, "master.json"), "w"))
        conrecd._ALLOWED.update(at=-1e9, set=None)
        allowed = conrecd.allowed_peers(agent_dir=d)
        for ok in ("127.0.0.1", "::1", "192.168.1.10", "::ffff:10.0.0.5"):
            self.assertTrue(conrecd.peer_ok(ok, allowed), ok)
        for bad in ("192.168.1.99", "10.0.0.6", ""):
            self.assertFalse(conrecd.peer_ok(bad, allowed), bad)
        conrecd._ALLOWED.update(at=-1e9, set=None)
        self.assertIsNone(conrecd.allowed_peers(agent_dir=_t.mkdtemp()))       # not paired (a master's own): every address
        self.assertTrue(conrecd.peer_ok("192.168.1.99", None))
        conrecd._ALLOWED.update(at=-1e9, set=None)


class Private(unittest.TestCase):
    def test_records_are_root_only(self):
        """Audit CB-26: console records (what was typed) were 0644 in 0755 folders."""
        import stat as _s, tempfile as _t
        root = _t.mkdtemp()
        os.makedirs(os.path.join(root, "lab", "3"))
        open(os.path.join(root, "lab", "3", "boot-1.log"), "w").write("enable\nsecret")
        os.chmod(os.path.join(root, "lab", "3", "boot-1.log"), 0o644)
        old = os.umask(0o022)
        try:
            conrecd.private(root)
            self.assertEqual(_s.S_IMODE(os.stat(os.path.join(root, "lab", "3", "boot-1.log")).st_mode), 0o600)
            self.assertEqual(_s.S_IMODE(os.stat(os.path.join(root, "lab")).st_mode), 0o700)
            self.assertEqual(os.umask(0o022), 0o077)                              # new ones too
        finally:
            os.umask(old)


class RecordSwitch(unittest.TestCase):
    """Audit CB-26 (decision D14): recording is on by default, said in the pane, switched per lab, and deletable."""
    LAB = "9858adcd-4628-4df5-a179-9106e3c27500"

    def test_a_lab_switched_off_writes_nothing_and_is_remembered(self):
        import conrec
        root = tempfile.mkdtemp()
        d = conrecd.Daemon(root=root)
        d.set_record(self.LAB, False)
        self.assertIn(self.LAB, conrecd.Daemon(root=root).off_labs())     # kept across a restart of the recorder
        rec = conrec.Record(root, self.LAB, 3)
        rec.new_boot()
        rec.keep = False
        rec.write(b"enable\r\nsecret\r\n")
        boots = [f for f in os.listdir(os.path.join(root, self.LAB, "3")) if f.startswith("boot-")]
        self.assertEqual([f for f in boots if os.path.getsize(os.path.join(root, self.LAB, "3", f))], [])   # nothing on disk
        rec.keep = True
        rec.write(b"after\r\n")
        self.assertTrue(any(os.path.getsize(os.path.join(root, self.LAB, "3", f)) for f in os.listdir(os.path.join(root, self.LAB, "3"))
                            if f.startswith("boot-")))
        d.set_record(self.LAB, True)
        self.assertNotIn(self.LAB, conrecd.Daemon(root=root).off_labs())

    def test_the_lab_setting_is_on_unless_turned_off(self):
        import json as _j, types as _ty
        from unittest.mock import patch
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
        import conrecm
        data = tempfile.mkdtemp()
        os.makedirs(os.path.join(data, "labs"))
        with patch.dict(sys.modules, {"core": _ty.SimpleNamespace(DATA=data)}):
            self.assertTrue(conrecm.lab_records("L1"))
            _j.dump({"record_consoles": False}, open(os.path.join(data, "labs", "L1.json"), "w"))
            self.assertFalse(conrecm.lab_records("L1"))

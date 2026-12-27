"""F26 (release order G step 2): the SSH console server. Pure parts always; the whole server (a real SSH client, a stand-in
device that speaks telnet) when asyncssh is installed."""
import asyncio, os, socket, sys, tempfile, threading, types, unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
D = tempfile.mkdtemp()
core = types.ModuleType("core")
core.DATA, core.EXTRA_ROUTES = D, {}
with patch.dict(sys.modules, {"core": core}):
    import importlib.util
    spec = importlib.util.spec_from_file_location("sshcon_test", os.path.join(os.path.dirname(__file__), "..", "..", "sshcon.py"))
    sshcon = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sshcon)

DEVS = [{"lab": "/class/ipsec.yaml", "lab_id": "A", "node": 1, "name": "HQ", "tenant": 0},
        {"lab": "/class/ipsec.yaml", "lab_id": "A", "node": 2, "name": "BR", "tenant": 0},
        {"lab": "/bob/ipsec.yaml", "lab_id": "B", "node": 1, "name": "HQ", "tenant": 3},
        {"lab": "/bob/ospf.yaml", "lab_id": "C", "node": 7, "name": "R7", "tenant": 3}]


class Pure(unittest.TestCase):
    def test_resolve(self):
        r = lambda t: sshcon.resolve(DEVS, t)
        self.assertEqual(r("/class/ipsec/HQ")[0]["lab_id"], "A")
        self.assertEqual(r("ospf/r7")[0]["node"], 7)                    # a lab by its last part, a device in any case
        self.assertEqual(r("ospf/7")[0]["name"], "R7")                  # or by its number
        self.assertEqual(r("R7")[0]["lab_id"], "C")                     # a device alone, when only one lab has it
        self.assertIn("2 labs", r("ipsec/HQ")[1])                       # two labs of that name: both said
        self.assertIn("open /class/ipsec/HQ or open /bob/ipsec/HQ", r("HQ")[1])
        self.assertIn("no running lab", r("nope/HQ")[1])
        self.assertIn("no running device X1", r("ospf/X1")[1])
        self.assertIsNone(r("")[0])

    def test_strip_iac_keeps_what_a_read_cut(self):
        stream = b"ab\xff\xfb\x01c\xff\xff d\xff\xfa\x18\x01\xff\xf0e\xff\xf1f"
        for cut in range(len(stream) + 1):                             # every place a read can end
            a, rest = sshcon.strip_iac(stream[:cut])
            b, rest2 = sshcon.strip_iac(rest + stream[cut:])
            self.assertEqual((a + b, rest2), (b"abc\xff def", b""), cut)

    def test_strip_iac_drops_a_runaway(self):
        self.assertEqual(sshcon.strip_iac(b"x\xff\xfa" + b"y" * 5000), (b"x", b""))

    def test_line(self):
        l = sshcon.Line()
        self.assertEqual(l.feed(b"opn\x7fen R1\r\n"), (b"opn\b \ben R1\r\n", ["open R1"]))   # CR LF is one Enter
        self.assertEqual(l.feed(b"\n"), (b"\r\n", [""]))
        self.assertEqual(l.feed(b"ab\x03"), (b"ab^C\r\n", [""]))
        self.assertEqual(l.feed(b"\x04"), (b"", [None]))                # Ctrl+D on an empty line: out
        self.assertEqual(sshcon.Line(echo=False).feed(b"list\r"), (b"", ["list"]))

    def test_visible_asks_the_judge_once_per_lab(self):
        asked = []
        def allowed(acct, lab):
            asked.append(lab)
            return (lab != "/bob/ospf.yaml"), ""
        rows = [{"lab_id": "A", "node": 2, "tenant": 0}, {"lab_id": "A", "node": 1, "tenant": 0}, {"lab_id": "C", "node": 7, "tenant": 3},
                {"lab_id": "Z", "node": 1, "tenant": 0}, {"lab_id": "A", "node": 9, "tenant": None}]
        names = {"/class/ipsec.yaml": {"1": {"name": "HQ"}, "2": {"name": "BR"}}}
        with patch.object(sshcon, "allowed", allowed):
            got = sshcon.visible({}, rows, {"A": "/class/ipsec.yaml", "C": "/bob/ospf.yaml"}, lambda lab: names.get(lab, {}))
        self.assertEqual([(d["lab"], d["node"], d["name"]) for d in got], [("/class/ipsec.yaml", 1, "HQ"), ("/class/ipsec.yaml", 2, "BR")])
        self.assertEqual(sorted(asked), ["/bob/ospf.yaml", "/class/ipsec.yaml"])   # a lab gone (Z) or no owner (tenant None): skipped

    def test_allowed_is_the_apis_judge(self):
        seen = []
        policy = types.ModuleType("policy")
        policy.decide = lambda *a: (seen.append(a), (False, "you can only use your own folder (/alice) and /Shared"))[1]
        with patch.dict(sys.modules, {"policy": policy}):
            ok, why = sshcon.allowed({"username": "alice", "folder": "/alice", "tenant": "4"}, "/bob/x.yaml")
        self.assertEqual((ok, seen), (False, [("alice", "/alice", "4", "GET", "/api/labs/bob/x.yaml", None)]))


try:
    import asyncssh
except ImportError:
    asyncssh = None


@unittest.skipIf(asyncssh is None, "asyncssh not installed")
class Server(unittest.TestCase):
    """A real SSH client against the server; the device is a stand-in telnet server that negotiates, echoes and closes."""
    @classmethod
    def setUpClass(cls):
        cls.dev = socket.socket()
        cls.dev.bind(("127.0.0.1", 0))
        cls.dev.listen(8)
        cls.got = []
        def device():
            while True:
                try:
                    c, _ = cls.dev.accept()
                except OSError:
                    return
                def one(c=c):
                    c.sendall(b"\xff\xfb\x01\xff\xfb\x03HQ>")         # WILL ECHO, WILL SGA, then a prompt
                    while True:
                        d = c.recv(1024)
                        if not d:
                            break
                        cls.got.append(d)
                        if b"bye" in d:
                            c.close()
                            return
                        c.sendall(d.replace(b"\xff\xff", b"\xff\xff"))
                threading.Thread(target=one, daemon=True).start()
        threading.Thread(target=device, daemon=True).start()
        port = cls.dev.getsockname()[1]
        accounts = types.ModuleType("accounts")
        accounts.verify = lambda n, p: {"username": "alice"} if (n.lower(), p) == ("alice", "pw") else None
        accounts.account_valid = lambda n: True
        accounts.user = lambda n: {"username": "alice", "folder": "/class", "pod": 0}
        api = types.ModuleType("eveapi.api")
        fails = {}
        api.FAILS, api.FAILS_LOCK = fails, threading.Lock()
        api.signin_wait = lambda a, n, now: 30 if fails.get((a, n), 0) >= 3 else 0
        api.signin_failed = lambda a, n, now: fails.__setitem__((a, n), fails.get((a, n), 0) + 1)
        api.signin_said = lambda *a: None
        api.refused_lines = api.refused_done = lambda *a: []
        eveapi = types.ModuleType("eveapi")
        eveapi.api = api
        term = types.ModuleType("term")
        term.console_address = lambda lab, node, tenant: ("127.0.0.1", port, "" if node == "1" else "")
        term._on_an_agent = lambda lab, node: node == "1"
        conrecm = types.ModuleType("conrecm")
        conrecm.served = lambda lab, node: True
        conrecm.REPLAY = b"\xff\xfa\x99replay\xff\xf0"
        cls.mods = patch.dict(sys.modules, {"accounts": accounts, "eveapi": eveapi, "eveapi.api": api, "term": term, "conrecm": conrecm})
        cls.mods.start()
        cls.vis = patch.object(sshcon, "visible", lambda acct: DEVS[:2])
        cls.vis.start()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            cls.port = s.getsockname()[1]
        st = sshcon.start(port=cls.port, host="127.0.0.1")
        assert st["on"], st

    @classmethod
    def tearDownClass(cls):
        cls.vis.stop()
        cls.mods.stop()
        cls.dev.close()

    def session(self, script, password="pw", user="alice", command=None):
        """Type each item of `script` (waiting for the text before it) and return everything the client saw."""
        async def go():
            async with asyncssh.connect("127.0.0.1", self.port, username=user, password=password, known_hosts=None) as conn:
                p = await conn.create_process(command, term_type=None if command else "xterm", encoding=None)
                seen = b""
                for wait_for, send in script:
                    while wait_for not in seen:
                        seen += await asyncio.wait_for(p.stdout.read(4096), 5)
                    p.stdin.write(send)
                p.stdin.write_eof() if command is None and not script else None
                try:
                    while True:
                        d = await asyncio.wait_for(p.stdout.read(4096), 5)
                        if not d:
                            break
                        seen += d
                except asyncio.TimeoutError:
                    pass
                return seen
        return asyncio.run(go())

    def test_list_open_type_escape_exit(self):
        out = self.session([(b"twinax> ", b"list\r"), (b"BR", b"open ipsec/HQ\r"), (b"HQ>", b"show ver\xff\r"),
                            (b"show ver", b"\x1d"), (b"twinax> ", b"exit\r")])
        self.assertIn(b"/class/ipsec\r\n    1  HQ\r\n    2  BR", out)
        self.assertIn(b"Connected to HQ (/class/ipsec)", out)
        self.assertNotIn(b"\xfb", out)                                  # the telnet talk never reaches the terminal
        self.assertIn(b"show ver\xff\r", out)                           # 0xff typed: doubled to the device, one back
        self.assertIn(b"\xff\xfa\x99replay\xff\xf0", b"".join(self.got))  # the boot replay asked of the recorder
        self.assertTrue(out.rstrip().endswith(b"Signed out."))

    def test_a_resized_window_a_signal_and_a_break_end_nothing(self):
        """Duet B-601: every resize of the terminal window closed the session, in a console and at the prompt."""
        async def go():
            async with asyncssh.connect("127.0.0.1", self.port, username="alice", password="pw", known_hosts=None) as conn:
                p = await conn.create_process(term_type="xterm", encoding=None)
                async def until(text):
                    seen = b""
                    while text not in seen:
                        got = await asyncio.wait_for(p.stdout.read(4096), 5)
                        self.assertTrue(got, "the session ended")
                        seen += got
                def events():
                    p.change_terminal_size(200, 50)
                    p.send_signal("INT")
                    p.send_break(100)
                await until(b"twinax> ")
                events()
                p.stdin.write(b"open HQ\r")
                await until(b"HQ>")
                events()
                p.stdin.write(b"still here\r")
                await until(b"still here")
        asyncio.run(go())

    def test_stopped_device_and_device_that_closes(self):
        out = self.session([(b"twinax> ", b"open BR\r"), (b"Start it", b"open HQ\r"), (b"HQ>", b"bye\r"), (b"closed.", b"exit\r")])
        self.assertIn(b"BR is stopped. Start it to use its console.", out)
        self.assertIn(b"The console of HQ closed.", out)

    def test_one_command(self):
        out = self.session([], command="list")
        self.assertIn(b"/class/ipsec", out)

    def test_wrong_password_refused_and_counted(self):
        with self.assertRaises(asyncssh.PermissionDenied):
            self.session([], password="no", user="Alice")
        with self.assertRaises(asyncssh.PermissionDenied):
            self.session([], password="no", user="nobody")


if __name__ == "__main__":
    unittest.main()

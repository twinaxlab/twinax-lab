"""Dynamips routers on twinax lab's own builder (EVE removal, lane L6a): agent/dynrun.py.

What a router is made of (families, slots, modules, interface numbers), the command line Dynamips is started with, the
unit's runner with a stand-in Dynamips (its arguments and ports, the stop, the crash notice, a port it could not open,
serial links between two routers), which Dynamips a machine uses, and the saved configuration out of the NVRAM.
The last class runs the real Dynamips where one is on the machine (twinax lab's build, or the machine's package)."""
import json, os, signal, socket, stat, struct, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import dynrun

DYNRUN = os.path.join(HERE, "..", "..", "agent", "dynrun.py")
OPTS = {"c1710": "-P 1700 -t 1710 -o 4 -c 0x2102 -X", "c3725": "-P 3725 -o 4 -c 0x2102 -X --disk0 128 --disk1 128",
        "c7200": "-P 7200 -t npe-400 -o 4 -c 0x2102 -X --disk0 128 --disk1 128"}

# The stand-in Dynamips. With no image it prints the banner and usage of the version in $FAKE_VERSION. With one it
# writes what it was started with to fake.json (argv, the console address it listens on, the unix sockets it bound),
# then, by its image's name:
#   run.image    runs until SIGINT, says "Shutdown completed." and ends 0; a frame on a unix port is sent back reversed
#   deaf.image   as run.image, but ignores SIGINT
#   crash.image  says "boom: no such thing" on its error stream and ends 3
#   port.image   says it could not open a port, and runs on (as the real one does)
FAKE = r'''#!/usr/bin/env python3
import json, os, selectors, signal, socket, sys, time
a = sys.argv[1:]
print("Cisco Router Simulation Platform (version %s-amd64/Linux stable)" % os.environ.get("FAKE_VERSION", "0.2.26"))
image = a[-1] if a and not a[-1].startswith("-") and (len(a) < 2 or a[-2] != "-P") else None
if not image:
    print("Please specify an IOS image filename\n\nAvailable options:\n  -T <port>          : Console is on TCP <port>")
    if os.environ.get("FAKE_VERSION", "0.2.26") >= "0.2.15":
        print("  --noctrl           : Disable ctrl+] monitor console\n  --console-binding-addr: binding address for tcp console/aux")
    open("c7200_i0_log.txt", "w").close()
    sys.exit(1)
kind = os.path.basename(image)
sel, con, unix = selectors.DefaultSelector(), None, {}
if "-T" in a:
    con = socket.socket(); con.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    con.bind((a[a.index("--console-binding-addr") + 1] if "--console-binding-addr" in a else "0.0.0.0", int(a[a.index("-T") + 1])))
    con.listen(1)
for i, w in enumerate(a):
    if w == "-s" and a[i + 1].split(":")[2] == "unix":
        slot, port, _, mine, theirs = a[i + 1].split(":")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); s.bind(mine)
        unix[mine] = theirs
        sel.register(s, selectors.EVENT_READ, theirs)
if "-C" in a:
    open("pushed-config", "wb").write(open(a[a.index("-C") + 1], "rb").read())
json.dump({"argv": a, "console": list(con.getsockname()) if con else None, "unix": unix, "pid": os.getpid()}, open("fake.json.part", "w"))
os.replace("fake.json.part", "fake.json")
if kind == "crash.image":
    print("starting simulation", flush=True)
    sys.stderr.write("boom: no such thing\n"); sys.exit(3)
if kind == "port.image":
    sys.stderr.write("netio_tap_create: unable to open TAP device nt0 (Device or resource busy)\n")
    sys.stderr.write("C3725 'default': unable to create NETIO descriptor for slot 0\n"); sys.stderr.flush()
stop = []
signal.signal(signal.SIGINT, (lambda *_: open("sigint", "w").close()) if kind == "deaf.image" else (lambda *_: stop.append(1)))
print("C3725 'default': starting simulation", flush=True)
sys.stdout.write("C3725 'default': halfway (CPU0 PC=0xbfc0"); sys.stdout.flush()     # what the real one leaves when killed:
while not stop:                                                                        # a line its buffer never finished
    for key, _ in sel.select(0.05):
        frame = key.fileobj.recv(65536)
        open("frames", "ab").write(frame.hex().encode() + b"\n")
        if frame.startswith(b"echo"):
            try:
                key.fileobj.sendto(frame[4:][::-1], key.data)
            except OSError:
                pass
        elif frame.startswith(b"say"):                       # a frame the stand-in router sends by itself
            pass
    if os.path.exists("send"):
        data = open("send", "rb").read(); os.unlink("send")
        for s_ in list(sel.get_map().values()):
            try:
                s_.fileobj.sendto(data, s_.data)
            except OSError:
                pass
open("sigint", "w").close()
print("Shutdown in progress...\nShutdown completed.", flush=True)
'''

# The stand-in nvram_export: <nvram file> <startup file> [<private file>]. The NVRAM stand-in is a JSON file:
# {"startup": text, "private": text, "needs_mark": bool}; with needs_mark it is found only when byte 0x200 says C1700.
FAKE_EXPORT = r'''#!/usr/bin/env python3
import json, sys
raw = open(sys.argv[1], "rb").read()
print("Cisco NVRAM configuration export.\nReading %s..." % sys.argv[1])
try:
    d = json.loads(raw.split(b"\0")[0].decode())
except ValueError:
    sys.stderr.write("NVRAM not found\n"); sys.exit(1)
if d.get("needs_mark") and raw[0x200:0x205] != b"C1700":
    sys.stderr.write("NVRAM not found\n"); sys.exit(1)
print("Found NVRAM format c7200")
open(sys.argv[2], "w").write(d["startup"])
if len(sys.argv) > 3:
    open(sys.argv[3], "w").write(d.get("private", ""))
    if not d.get("private"):
        sys.stderr.write("%s: No error information\n" % sys.argv[3]); sys.exit(1)
'''


def script(folder, name, text):
    path = os.path.join(folder, name)
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, 0o755)
    return path


def held_port(test, addr="127.0.0.1"):
    """A TCP port the system gives, held (bound, never listening, SO_REUSEADDR) until the test ends: the runner's check and
    the device (both SO_REUSEADDR, as Dynamips' own console is) bind it beside the hold, and nothing else can take it in
    between, as it could a port found free and let go (a suite running at the same time: "Address already in use")."""
    s = socket.socket(socket.AF_INET6 if ":" in addr else socket.AF_INET)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((addr, 0))
    test.addCleanup(s.close)
    return s.getsockname()[1]


def own_octet(test, net):
    """A loopback block 127.<net>.<n>.0/24 no other run of these tests uses now: a lock (a socket on its .254) held until
    the test ends, so the serial links' fixed port numbers inside it cannot meet another run's."""
    for n in sorted(range(1, 255), key=lambda n: (n * 7919 + os.getpid()) % 251):
        guard = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            guard.bind((f"127.{net}.{n}.254", 29998))
        except OSError:
            guard.close()
            continue
        test.addCleanup(guard.close)
        return n
    raise unittest.SkipTest("no free loopback address for this test")


def kill_group(p):
    """End a runner started in a session of its own and everything it started, and reap it."""
    try:
        os.killpg(p.pid, signal.SIGKILL)             # its group outlives it while its Dynamips runs: never another's
    except ProcessLookupError:
        pass
    p.wait()


def entry(family="c3725", slots=None, ports=(0, 1), links=(), idlepc="0x60c08728", **kw):
    return {"lab": "0123abcd-0000-4000-8000-000000000001", "node": 3, "name": "R3", "type": "dynamips", "ram": 256,
            "ports": [{"iface": i, "mac": f"50:01:00:03:00:{i:02x}"} for i in ports],
            "dyn": {"family": family, "options": OPTS[family], "nvram": 128, "idlepc": idlepc, "slots": slots or {},
                    **({"links": list(links)} if links else {})}, **kw}


LINK = {"iface": 32, "local": ["127.64.1.3", 30032], "remote": ["127.64.1.4", 30032], "peer": 4, "peer_iface": 32}


class WhatARouterIs(unittest.TestCase):
    def test_interface_numbers_are_sixteen_per_slot_as_the_lab_file_keeps_them(self):
        self.assertEqual(dynrun.ifaces("c1710", {}), [0, 1])
        self.assertEqual(dynrun.ifaces("c3725", {}), [0, 1])
        self.assertEqual(dynrun.ifaces("c7200", {}), [0])
        self.assertEqual(dynrun.ifaces("c3725", {1: "NM-1FE-TX", 2: "NM-16ESW"}), [0, 1, 16] + list(range(32, 48)))
        self.assertEqual(dynrun.ifaces("c7200", {"1": "PA-FE-TX", "3": "PA-4E", "6": "PA-8E"}), [0, 16, 48, 49, 50, 51] + list(range(96, 104)))

    def test_a_serial_module_gives_serial_ports_and_no_ethernet_ones(self):
        self.assertEqual(dynrun.ifaces("c3725", {1: "NM-4T"}), [0, 1])
        self.assertEqual(dynrun.ifaces("c3725", {1: "NM-4T"}, "serial"), [16, 17, 18, 19])
        self.assertEqual(dynrun.ifaces("c7200", {2: "PA-8T", 1: "PA-4T+"}, "serial"), [16, 17, 18, 19] + list(range(32, 40)))

    def test_slots_are_read_from_the_node_and_checked_against_the_family(self):
        self.assertEqual(dynrun.slots_of("c3725", {"slot1": "NM-1FE-TX", "slot2": "", "name": "R"}), {1: "NM-1FE-TX"})
        self.assertEqual(dynrun.slots_of("c7200", {"slot6": "PA-8E"}), {6: "PA-8E"})
        for template, node, word in (("c3725", {"slot3": "NM-1FE-TX"}, "no slot 3"), ("c3725", {"slot1": "PA-8E"}, "does not take"),
                                     ("c1710", {"slot1": "NM-1FE-TX"}, "no slot 1"), ("c2600", {}, "not a Dynamips router"),
                                     ("c7200", {"slot1": "NM-16ESW; rm -rf /"}, "does not take")):
            with self.subTest(template=template, node=node), self.assertRaises(dynrun.DynError) as err:
                dynrun.slots_of(template, node)
            self.assertIn(word, str(err.exception))

    def test_every_shipped_definition_gives_options_the_runner_passes_on(self):
        import devdefs
        for family in ("c1710", "c3725", "c7200"):
            d = devdefs.get(family, "GenuineIntel")
            self.assertEqual(d["type"], "dynamips")
            self.assertEqual(" ".join(dynrun.tokens(d["dynamips_options"])), d["dynamips_options"])       # nothing dropped, nothing added
            self.assertEqual(d["dynamips_options"], OPTS[family])                                         # what these tests build with
            self.assertEqual(dynrun.platform_of(d["dynamips_options"]), dynrun.FAMILIES[family]["platform"])
            self.assertTrue(set(m for m in d.get("modules") or {} if m) <= set(dynrun.FAMILIES[family]["modules"]))
            self.assertTrue(dynrun.IDLEPC_OK.match(d["idlepc"]))

    def test_an_option_that_opens_a_port_or_names_a_file_is_refused_by_name(self):
        for bad, word in (("-P 3725 -H 7200", "-H"), ("-P 3725 -l /etc/passwd", "-l"), ("-P 3725 -T 23", "-T"), ("-P 3725 -C x", "-C"),
                          ("-P 3725 -s 0:0:tap:x", "-s"), ("-P 3725 --filepid /run/x", "--filepid"), ("-P 3725 -R rom", "-R"),
                          ("-P 3725 -o", "-o has no usable value"), ("-P 3725 -c ../x", "-c has no usable value"),
                          ("-o 4", "no platform"), ("-P 3725 'unclosed", "cannot be read")):
            with self.subTest(bad=bad), self.assertRaises(dynrun.DynError) as err:
                dynrun.tokens(bad)
            self.assertIn(word, str(err.exception))


class CommandLine(unittest.TestCase):
    def cmd(self, e, **kw):
        return dynrun.command(e, "/opt/dynamips", "/img/x.image", 20001, tap=lambda i: f"nt0123abcd3i{i}", **kw)

    def test_a_3725_with_a_fast_ethernet_module(self):
        self.assertEqual(self.cmd(entry(slots={"1": "NM-1FE-TX"}, ports=(0, 1, 16))),
                         ["/opt/dynamips", "-P", "3725", "-o", "4", "-c", "0x2102", "-X", "--disk0", "128", "--disk1", "128",
                          "-i", "3", "-r", "256", "-n", "128", "--idle-pc", "0x60c08728", "-m", "50:01:00:03:00:00",
                          "-T", "20001", "--console-binding-addr", "127.0.0.1", "--noctrl",
                          "-p", "1:NM-1FE-TX",
                          "-s", "0:0:tap:nt0123abcd3i0", "-s", "0:1:tap:nt0123abcd3i1", "-s", "1:0:tap:nt0123abcd3i16", "/img/x.image"])

    def test_a_7200_with_port_adapters_and_a_serial_link(self):
        e = entry("c7200", slots={"1": "PA-8E", "2": "PA-4T+"}, ports=[0] + list(range(16, 24)), links=[LINK], idlepc="0x62f21000")
        c = self.cmd(e)
        self.assertEqual(c[:8], ["/opt/dynamips", "-P", "7200", "-t", "npe-400", "-o", "4", "-c"])
        self.assertEqual(c[c.index("-p"):c.index("-s")], ["-p", "1:PA-8E", "-p", "2:PA-4T+"])
        nios = [c[i + 1] for i, w in enumerate(c) if w == "-s"]
        self.assertEqual(nios, ["0:0:tap:nt0123abcd3i0"] + [f"1:{p}:tap:nt0123abcd3i{16 + p}" for p in range(8)] + ["2:0:unix:serial32.dyn:serial32.run"])
        self.assertLess(max(i for i, w in enumerate(c) if w == "-p"), min(i for i, w in enumerate(c) if w == "-s"))   # a module before its ports

    def test_a_1710_has_its_two_board_ports_and_no_slot(self):
        c = self.cmd(entry("c1710", idlepc="0x80369ac4", ram=96))
        self.assertEqual(c[1:9], ["-P", "1700", "-t", "1710", "-o", "4", "-c", "0x2102"])
        self.assertEqual(c[c.index("-r") + 1], "96")                                   # the entry's RAM, as given
        self.assertEqual([c[i + 1] for i, w in enumerate(c) if w == "-s"], ["0:0:tap:nt0123abcd3i0", "0:1:tap:nt0123abcd3i1"])
        self.assertNotIn("-p", c)

    def test_the_first_boot_gives_its_startup_file_before_its_modules(self):
        c = self.cmd(entry(slots={"1": "NM-1FE-TX"}), extra=["-C", "/d/day0/startup-config"])
        self.assertEqual(c[c.index("-C") + 1], "/d/day0/startup-config")
        self.assertLess(c.index("-C"), c.index("-p"))
        self.assertNotIn("-C", self.cmd(entry()))                                      # every later start: its NVRAM is its own

    def test_no_idle_pc_is_none_and_a_bad_one_is_refused(self):
        for none in ("", "0x0", None):
            self.assertNotIn("--idle-pc", self.cmd(entry(idlepc=none)))
        with self.assertRaises(dynrun.DynError):
            self.cmd(entry(idlepc="60c08728; reboot"))

    def test_its_addresses_come_from_its_first_port_and_never_from_a_process_number(self):
        c = self.cmd(entry())
        self.assertEqual(c[c.index("-m") + 1], "50:01:00:03:00:00")
        self.assertNotIn("-m", self.cmd(entry(ports=())))                              # no port known: Dynamips' own default

    def test_a_port_the_router_does_not_have_is_refused_with_its_name(self):
        with self.assertRaises(dynrun.DynError) as err:
            self.cmd(entry(ports=(0, 1, 16)))                                          # slot 1 is empty
        self.assertIn("1/0", str(err.exception))
        with self.assertRaises(dynrun.DynError) as err:
            self.cmd(entry(slots={"1": "NM-1FE-TX"}, links=[{**LINK, "iface": 16}]))   # a serial link on an Ethernet module
        self.assertIn("serial module", str(err.exception))

    def test_an_older_dynamips_is_not_given_options_it_does_not_know(self):
        c = dynrun.command(entry(), "/opt/dynamips", "/img/x.image", 32899, bind="0.0.0.0", has=frozenset())
        self.assertNotIn("--console-binding-addr", c)
        self.assertNotIn("--noctrl", c)

    def test_a_dynamips_that_cannot_bind_its_console_is_never_used_behind_a_recorder(self):
        """Full review 12-06, B16: without --console-binding-addr the console a recorder was to hold on 127.0.0.1 opened on
        every address of the machine. The command refuses it, and find() passes over such a binary with the reason."""
        with self.assertRaises(dynrun.DynError):
            self.cmd(entry(), has=frozenset())
        old = lambda p: ((0, 2, 23), frozenset({"--noctrl"}))
        path, v, why = dynrun.find([sys.executable], probe=old)                # any program that runs: the probe answers
        self.assertIsNone(path)
        self.assertIn("no --console-binding-addr", why)

    def test_no_recorder_means_the_console_port_itself_on_every_address(self):
        c = dynrun.command(entry(), "/opt/dynamips", "/img/x.image", 32899, bind="0.0.0.0")
        self.assertEqual(c[c.index("-T") + 1], "32899")
        self.assertEqual(c[c.index("--console-binding-addr") + 1], "0.0.0.0")

    def test_the_runner_goes_in_front_with_one_option_per_serial_link(self):
        r = dynrun.runner(entry(slots={"2": "NM-4T"}, links=[LINK]), ["/opt/dynamips", "x"])
        self.assertEqual(r[1:], [os.path.abspath(dynrun.__file__), "run", "--serial", "2/0=127.64.1.3:30032:127.64.1.4:30032", "--", "/opt/dynamips", "x"])
        self.assertEqual(dynrun.parse_serial(r[4]), (32, ("127.64.1.3", 30032), ("127.64.1.4", 30032)))
        self.assertEqual(dynrun.runner(entry(), ["x"])[2:], ["run", "--", "x"])
        for bad in ({**LINK, "local": ["10.0.0.1", 30032]}, {**LINK, "remote": ["127.0.0.1", 0]}, {"iface": 32}):
            with self.subTest(bad=bad), self.assertRaises(dynrun.DynError):
                dynrun.serial_args([bad])


class Runner(unittest.TestCase):
    """dynrun.py run in front of the stand-in Dynamips, each test in a folder of its own."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="dynrun-test-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.fake = script(self.d, "dynamips", FAKE)
        self.procs = []
        self.addCleanup(self.end_all)

    def end_all(self):
        for p in self.procs:                         # the whole group: a runner killed outright leaves its Dynamips running
            kill_group(p)
            for f in (p.stdout, p.stderr):
                f and f.close()

    def port(self, addr="127.0.0.1"):
        s = socket.socket()
        s.bind((addr, 0))
        self.addCleanup(s.close)
        return s

    def start(self, image="run.image", e=None, folder=None, fake=None, port=None):
        folder = folder or self.d
        port = held_port(self) if port is None else port
        e = e or entry()
        inner = dynrun.command(e, fake or self.fake, image, port, tap=lambda i: f"nt{i}")
        p = subprocess.Popen(dynrun.runner(e, inner), cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        self.procs.append(p)
        p.inner, p.port, p.folder = inner, port, folder
        return p

    def wait_for(self, path, p=None, seconds=20):
        end = time.monotonic() + seconds
        while not os.path.exists(path):
            if time.monotonic() > end or (p is not None and p.poll() is not None):
                self.fail(f"{os.path.basename(path)} never appeared" + (f"; the runner said: {p.stderr.read().decode()}" if p else ""))
            time.sleep(0.01)

    def started(self, p):
        self.wait_for(os.path.join(p.folder, "fake.json"), p)
        with open(os.path.join(p.folder, "fake.json")) as f:
            return json.load(f)

    def test_dynamips_gets_exactly_its_command_line_and_its_console_is_on_this_machine_only(self):
        p = self.start(e=entry(slots={"1": "NM-1FE-TX"}, ports=(0, 1, 16)))
        got = self.started(p)
        self.assertEqual(got["argv"], p.inner[1:])
        self.assertEqual(got["console"], ["127.0.0.1", p.port])
        with socket.create_connection(("127.0.0.1", p.port), timeout=5):
            pass
        self.assertNotEqual(got["pid"], p.pid)                                         # the runner stays the unit's main process

    def test_a_stop_asks_dynamips_first_and_is_never_a_failure(self):
        p = self.start()
        self.started(p)
        t0 = time.monotonic()
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(20), 0)
        self.assertLess(time.monotonic() - t0, dynrun.STOP_S)
        self.assertTrue(os.path.exists(os.path.join(self.d, "sigint")))                # asked, not just ended
        self.assertIn(b"Shutdown completed.", p.stdout.read())                         # what it printed is in the unit's log

    def test_a_dynamips_that_does_not_end_when_asked_is_ended_and_the_stop_still_succeeds(self):
        p = self.start("deaf.image")
        self.started(p)
        t0 = time.monotonic()
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(30), 0)
        self.assertGreaterEqual(time.monotonic() - t0, dynrun.STOP_S)
        self.assertTrue(os.path.exists(os.path.join(self.d, "sigint")))
        self.assertIn(f"dynrun: Dynamips did not end cleanly when asked to stop (signal 9, {dynrun.STOP_S:.0f} s after it was asked)",
                      p.stdout.read().decode())                                    # in the unit's log, never hidden
        with open(os.path.join(self.d, "fake.json")) as f:
            with self.assertRaises(ProcessLookupError):
                os.kill(json.load(f)["pid"], 0)                                        # nothing of it is left behind

    def test_a_crash_ends_the_unit_with_dynamips_own_code_and_its_last_words_as_the_last_line(self):
        p = self.start("crash.image")
        self.assertEqual(p.wait(20), 3)
        out = p.stdout.read().decode()
        self.assertEqual(out.strip().splitlines()[-1], "dynrun: Dynamips ended by itself (exit code 3): boom: no such thing")
        self.assertIn("starting simulation", out)
        self.assertIn("boom: no such thing", p.stderr.read().decode())

    def test_a_dynamips_ended_from_outside_is_a_crash_too(self):
        p = self.start()
        got = self.started(p)
        os.kill(got["pid"], signal.SIGKILL)
        self.assertEqual(p.wait(20), 1)
        self.assertTrue(p.stdout.read().decode().strip().splitlines()[-1].startswith("dynrun: Dynamips ended by itself (signal 9)"))   # a line of its own

    def test_a_port_dynamips_could_not_open_ends_the_start_instead_of_a_router_with_a_dead_port(self):
        p = self.start("port.image")
        self.assertEqual(p.wait(20), 1)
        last = p.stdout.read().decode().strip().splitlines()[-1]
        self.assertEqual(last, "dynrun: the router was not started: netio_tap_create: unable to open TAP device nt0 (Device or resource busy)")
        with open(os.path.join(self.d, "fake.json")) as f:
            with self.assertRaises(ProcessLookupError):
                os.kill(json.load(f)["pid"], 0)

    def test_a_console_port_in_use_is_said_before_dynamips_is_started(self):
        held = self.port()
        held.listen(1)
        p = self.start(port=held.getsockname()[1])
        self.assertNotEqual(p.wait(20), 0)
        self.assertIn(f"the console port {held.getsockname()[1]} cannot be opened", p.stderr.read().decode())
        self.assertFalse(os.path.exists(os.path.join(self.d, "fake.json")))

    def test_a_missing_dynamips_is_one_sentence(self):
        p = self.start(fake=os.path.join(self.d, "not-there"))
        self.assertNotEqual(p.wait(20), 0)
        self.assertIn("cannot run", p.stderr.read().decode())

    # ---- serial links
    def pair(self):
        n = own_octet(self, 65)
        a, b = [f"127.65.{n}.3", 30032], [f"127.65.{n}.4", 30048]
        da, db = os.path.join(self.d, "a"), os.path.join(self.d, "b")
        os.mkdir(da), os.mkdir(db)
        ea = entry(slots={"2": "NM-4T"}, links=[{"iface": 32, "local": a, "remote": b}])
        eb = entry("c7200", slots={"3": "PA-4T+"}, ports=(0,), links=[{"iface": 48, "local": b, "remote": a}])
        return (da, ea), (db, eb)

    def frames(self, folder, n=1, seconds=20):
        path, end = os.path.join(folder, "frames"), time.monotonic() + seconds
        while True:
            try:
                with open(path) as f:
                    got = [bytes.fromhex(l) for l in f.read().split()]
            except OSError:
                got = []
            if len(got) >= n or time.monotonic() > end:
                return got
            time.sleep(0.01)

    def say(self, folder, data):
        with open(os.path.join(folder, "send.part"), "wb") as f:
            f.write(data)
        os.replace(os.path.join(folder, "send.part"), os.path.join(folder, "send"))

    def test_two_routers_exchange_frames_over_a_serial_link_both_ways(self):
        (da, ea), (db, eb) = self.pair()
        pa, pb = self.start(e=ea, folder=da), self.start(e=eb, folder=db)
        ga, gb = self.started(pa), self.started(pb)
        self.assertEqual(ga["unix"], {"serial32.dyn": "serial32.run"})                 # Dynamips' end and ours, in its own folder
        self.assertEqual(gb["unix"], {"serial48.dyn": "serial48.run"})
        self.say(da, b"\x0f\x00\x08\x00 from a")
        self.assertEqual(self.frames(db), [b"\x0f\x00\x08\x00 from a"])                # the frame as it was sent, nothing added
        self.say(db, b"echo-not, from b")
        self.assertEqual(self.frames(da), [b"echo-not, from b"])
        self.say(da, b"echo" + b"abc")                                                 # b answers a frame that starts with "echo"
        self.assertEqual(self.frames(da, 2)[-1], b"cba")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(da, "serial32.run")).st_mode), 0o600)

    def test_either_end_stops_and_starts_again_and_the_link_carries_on(self):
        (da, ea), (db, eb) = self.pair()
        pa, pb = self.start(e=ea, folder=da), self.start(e=eb, folder=db)
        self.started(pa), self.started(pb)
        pb.send_signal(signal.SIGTERM)
        self.assertEqual(pb.wait(20), 0)
        self.assertFalse(os.path.exists(os.path.join(db, "serial48.run")))             # nothing of the link is left in its folder
        self.say(da, b"into the void")                                                 # the other end is away: lost, as on a line
        time.sleep(0.3)
        self.assertIsNone(pa.poll())                                                   # and never the end of this router
        os.unlink(os.path.join(db, "fake.json"))
        pb = self.start(e=eb, folder=db)
        self.started(pb)
        for _ in range(100):                                                           # the first frames may still be refused once
            self.say(da, b"again")
            if self.frames(db, 1, 0.2):
                break
        self.assertIn(b"again", self.frames(db))

    def test_a_serial_end_that_cannot_be_opened_ends_the_start_with_its_reason(self):
        e = entry(slots={"2": "NM-4T"}, links=[{"iface": 32, "local": ["127.65.0.1", 30032], "remote": ["127.65.0.2", 30032]}])
        inner = dynrun.command(e, self.fake, "run.image", held_port(self))        # 192.0.2.9 is refused before anything binds
        p = subprocess.run([sys.executable, DYNRUN, "run", "--serial", "2/0=192.0.2.9:30032:127.65.0.2:30032", "--", *inner],
                           cwd=self.d, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("the serial link 2/0=192.0.2.9:30032:127.65.0.2:30032 cannot be opened", p.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.d, "fake.json")))


class WhichDynamips(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="dynrun-test-")
        self.addCleanup(self.tmp.cleanup)
        self.fake = script(self.tmp.name, "dynamips", FAKE)

    def said(self, version):
        def run(cmd):
            r = subprocess.run(cmd, cwd=self.tmp.name, capture_output=True, text=True, env={**os.environ, "FAKE_VERSION": version})
            return r.stdout + r.stderr
        return run

    def test_a_binary_says_its_version_and_the_options_it_knows(self):
        v, has = dynrun.probe(self.fake, self.said("0.2.26"))
        self.assertEqual(v, (0, 2, 26))
        self.assertEqual(has, frozenset({"--noctrl", "--console-binding-addr"}))
        self.assertEqual(dynrun.probe(self.fake, self.said("0.2.12")), ((0, 2, 12), frozenset()))
        self.assertEqual(dynrun.probe(script(self.tmp.name, "other", "#!/bin/sh\necho hello\n"), self.said("x")), (None, frozenset()))
        self.assertEqual(dynrun.probe(os.path.join(self.tmp.name, "absent")), (None, frozenset()))

    def test_the_probe_leaves_nothing_where_it_was_asked_from(self):
        before = sorted(os.listdir(self.tmp.name))
        cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, cwd)
        self.assertEqual(dynrun._said([self.fake, "-P", "7200"]).splitlines()[0], "Cisco Router Simulation Platform (version 0.2.26-amd64/Linux stable)")
        self.assertEqual(sorted(os.listdir(self.tmp.name)), before)                    # its log went to a folder of its own

    def test_twinax_labs_own_build_first_then_the_machines_when_new_enough(self):
        own, pkg = self.fake, script(self.tmp.name, "pkg-dynamips", FAKE)
        ask = lambda versions: (lambda p: dynrun.probe(p, self.said(versions[p])))
        self.assertEqual(dynrun.find([own, pkg], probe=ask({own: "0.2.26", pkg: "0.2.23"}))[:2], (own, (0, 2, 26)))
        self.assertEqual(dynrun.find([os.path.join(self.tmp.name, "absent"), pkg], probe=ask({pkg: "0.2.23"}))[:2], (pkg, (0, 2, 23)))
        path, v, why = dynrun.find([pkg], probe=ask({pkg: "0.2.8"}))
        self.assertIsNone(path)
        self.assertIn("older than 0.2.10", why)
        self.assertIn("has no Dynamips for this processor", dynrun.find([None, None])[2])

    def test_nvram_export_is_the_one_beside_the_dynamips_in_use(self):
        tool = script(self.tmp.name, "nvram_export", FAKE_EXPORT)
        self.assertEqual(dynrun.export_tool(self.fake, which=lambda n: None), tool)
        os.unlink(tool)
        if not os.access(dynrun.shipped("nvram_export"), os.X_OK):
            self.assertIsNone(dynrun.export_tool(self.fake, which=lambda n: None))
        self.assertEqual(dynrun.export_tool(None, which=lambda n: "/usr/bin/true") if not os.access(dynrun.shipped("nvram_export"), os.X_OK) else "/usr/bin/true",
                         "/usr/bin/true")


class SavedConfiguration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="dynrun-test-")
        self.addCleanup(self.tmp.cleanup)
        self.d = os.path.join(self.tmp.name, "device")
        os.mkdir(self.d)
        self.tool = script(self.tmp.name, "nvram_export", FAKE_EXPORT)

    def nvram(self, name, **d):
        body = json.dumps(d).encode()
        with open(os.path.join(self.d, name), "wb") as f:
            f.write(body + bytes(0x400 - len(body)))

    def test_the_startup_and_private_configurations_come_out_of_the_nvram_file(self):
        self.nvram("c7200_i3_nvram", startup="hostname R3\n", private="crypto key\n")
        self.assertEqual(dynrun.export_config(self.d, tool=self.tool), {"startup": b"hostname R3\n", "private": b"crypto key\n"})

    def test_a_router_with_no_private_configuration_still_gives_its_startup_one(self):
        self.nvram("c7200_i3_nvram", startup="hostname R3\n")                          # nvram_export fails when asked for an empty one
        self.assertEqual(dynrun.export_config(self.d, tool=self.tool), {"startup": b"hostname R3\n", "private": b""})

    def test_a_3725_keeps_its_nvram_inside_its_rom_file(self):
        self.nvram("c3725_i3_rom", startup="hostname R5\n")
        for other in ("c3725_i3_slot0", "c3725_i3_log.txt", "c3725_i3_lock"):
            open(os.path.join(self.d, other), "wb").close()
        self.assertEqual(dynrun.export_config(self.d, tool=self.tool)["startup"], b"hostname R5\n")
        self.assertEqual(dynrun.kept_files(self.d), ["c3725_i3_rom", "c3725_i3_slot0"])  # what it keeps: never its log or its lock

    def test_a_1710_that_never_booted_is_read_through_a_marked_copy_and_its_own_file_is_not_touched(self):
        self.nvram("c1700_i3_nvram", startup="hostname R1\n", needs_mark=True)
        path = os.path.join(self.d, "c1700_i3_nvram")
        with open(path, "rb") as f:
            before = f.read()
        self.assertEqual(dynrun.export_config(self.d, tool=self.tool)["startup"], b"hostname R1\n")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_nothing_saved_is_said_in_a_sentence(self):
        with self.assertRaises(dynrun.DynError) as err:
            dynrun.export_config(self.d, tool=self.tool)
        self.assertIn("has saved nothing yet", str(err.exception))
        with open(os.path.join(self.d, "c7200_i3_nvram"), "wb") as f:
            f.write(bytes(1024))
        with self.assertRaises(dynrun.DynError) as err:
            dynrun.export_config(self.d, tool=self.tool)
        self.assertIn("no saved configuration was found", str(err.exception))
        self.assertIn("NVRAM not found", str(err.exception))
        with self.assertRaises(dynrun.DynError) as err:
            dynrun.export_config(self.d, tool=os.path.join(self.tmp.name, "absent"))
        self.assertIn("could not be run", str(err.exception))

    def test_the_command_line_writes_the_two_files(self):
        self.nvram("c7200_i3_nvram", startup="hostname R3\n", private="key\n")
        os.symlink(self.tool, os.path.join(self.tmp.name, "nvram_export.link"))
        out = os.path.join(self.tmp.name, "s"), os.path.join(self.tmp.name, "p")
        env = {**os.environ, "PATH": self.tmp.name + os.pathsep + os.environ.get("PATH", "")}
        r = subprocess.run([sys.executable, DYNRUN, "export", self.d, *out], capture_output=True, text=True, env=env, timeout=60)
        if not dynrun.export_tool(dynrun.find()[0]):
            self.assertIn("no nvram_export", r.stderr)                                 # a machine with none: said, never empty files
        else:                    # the real tool cannot read this stand-in NVRAM: a sentence, no traceback, no file (the real
            self.assertTrue(r.returncode and r.stderr.startswith("dynrun: ") and "Traceback" not in r.stderr, r.stderr)   # one: RealDynamips)
        self.assertFalse(any(os.path.exists(o) for o in out))


def stand_in_image(entry=0x80008000):
    """A router image for the real Dynamips: a MIPS big-endian ELF whose only code is a jump to itself."""
    code, names = struct.pack(">II", 0x1000FFFF, 0), b"\0.text\0.shstrtab\0"
    off_names = 52 + len(code)
    off_sh = (off_names + len(names) + 3) & ~3
    head = b"\x7fELF" + bytes([1, 2, 1]) + bytes(9) + struct.pack(">HHIIIIIHHHHHH", 2, 8, 1, entry, 0, off_sh, 0, 52, 32, 0, 40, 3, 2)
    sh = bytes(40) + struct.pack(">10I", 1, 1, 0x6, entry, 52, len(code), 0, 0, 4, 0) + struct.pack(">10I", 7, 3, 0, 0, off_names, len(names), 0, 0, 1, 0)
    body = head + code + names
    return body + bytes(off_sh - len(body)) + sh


REAL = os.environ.get("TWINAX_DYNAMIPS") or dynrun.find()[0]


@unittest.skipUnless(REAL, "no Dynamips on this machine (tools/build-dynamips.sh builds twinax lab's own)")
class RealDynamips(unittest.TestCase):
    """The same runner in front of the real Dynamips: it takes the command line of every family, puts the startup
    configuration in the NVRAM, nvram_export gives it back byte for byte, and a stop ends it."""
    CONFIG = b"hostname R3\n!\ninterface FastEthernet0/0\n ip address 10.0.0.3 255.255.255.0\n no shutdown\n!\nend\n"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="dynrun-test-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.has = dynrun.probe(REAL)[1]
        with open(os.path.join(self.d, "startup-config"), "wb") as f:
            f.write(self.CONFIG)

    def free_port(self):
        return held_port(self)

    def cmd(self, e, image, port):
        return dynrun.runner(e, dynrun.command(e, REAL, image, port, extra=["-C", os.path.join(self.d, "startup-config")], has=self.has))

    def test_every_family_takes_its_command_line_and_its_configuration_goes_in_and_comes_out(self):
        with open(os.path.join(self.d, "bogus.image"), "wb") as f:
            f.write(b"not a router image\n")
        n = own_octet(self, 66)
        cases = (("c3725", {"1": "NM-1FE-TX", "2": "NM-4T"}, 32), ("c7200", {"1": "PA-8E", "2": "PA-4T+"}, 32), ("c1710", {}, None))
        for family, slots, serial in cases:
            with self.subTest(family=family):
                d = os.path.join(self.d, family)
                os.mkdir(d)
                links = [{"iface": serial, "local": [f"127.66.{n}.3", 30000 + serial], "remote": [f"127.66.{n}.4", 30000 + serial]}] if serial else []
                e = entry(family, slots=slots, ports=(), links=links)
                r = subprocess.run(self.cmd(e, os.path.join(self.d, "bogus.image"), self.free_port()), cwd=d, capture_output=True, text=True, timeout=120)
                # the image is not one: Dynamips ends, and that is the notice; nothing before it was refused
                self.assertEqual(r.returncode, 1, r.stdout[-400:] + r.stderr[-400:])
                last = r.stdout.strip().splitlines()[-1]
                self.assertTrue(last.startswith("dynrun: Dynamips ended by itself (exit code 1): "), last)
                self.assertIn("mage", last)                                              # its reason names the image
                for bad in ("unknown card type", "unable to create NETIO", "nvalid option", "unable to parse"):
                    self.assertNotIn(bad, r.stderr)
                self.assertEqual(dynrun.platform_of(OPTS[family]), dynrun.kept_files(d)[0].split("_")[0])
                self.assertTrue(all(f.split("_")[1] == "i3" for f in dynrun.kept_files(d)))   # named by its node number
                got = dynrun.export_config(d, tool=dynrun.export_tool(REAL))
                self.assertEqual(got["startup"], self.CONFIG)

    def test_a_router_runs_listens_on_this_machine_only_and_a_stop_ends_it(self):
        image = os.path.join(self.d, "loop.image")
        with open(image, "wb") as f:
            f.write(stand_in_image())
        port = self.free_port()
        e = entry("c3725", ports=())
        p = subprocess.Popen(self.cmd(e, image, port), cwd=self.d, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            end, seen = time.monotonic() + 60, b""
            while time.monotonic() < end and p.poll() is None:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1) as c:
                        c.settimeout(5)
                        while b"Connected to Dynamips VM" not in seen:               # after its telnet option bytes
                            got = c.recv(4096)
                            if not got:
                                break
                            seen += got
                        break
                except OSError:
                    time.sleep(0.05)
            self.assertIsNone(p.poll(), "Dynamips ended instead of running the stand-in image")
            self.assertIn(b"Connected to Dynamips VM", seen)                             # its console answers, and replays its boot
            with open("/proc/net/tcp") as f:
                bound = [l.split()[1] for l in f.read().splitlines()[1:] if l.split()[1].endswith(f":{port:04X}") and l.split()[3] == "0A"]
            self.assertEqual(bound, [f"0100007F:{port:04X}"])                            # 127.0.0.1, never every address
            t0 = time.monotonic()
            p.send_signal(signal.SIGTERM)
            self.assertEqual(p.wait(30), 0)
            # the stand-in image is one endless jump: Dynamips waits 10 s for such a processor before it ends by itself, so
            # this stop is the runner's limit; a router that runs IOS ends as soon as it is asked (the lead's live proof)
            self.assertLess(time.monotonic() - t0, dynrun.STOP_S + 2)
            self.assertFalse([l for l in open("/proc/net/tcp").read().splitlines()[1:] if l.split()[1].endswith(f":{port:04X}") and l.split()[3] == "0A"])
            self.assertEqual(dynrun.export_config(self.d, tool=dynrun.export_tool(REAL))["startup"], self.CONFIG)
            # the command line (what the agent runs) writes both files from the real NVRAM with the real tool
            out = os.path.join(self.d, "s.cfg"), os.path.join(self.d, "p.cfg")
            r = subprocess.run([sys.executable, DYNRUN, "export", self.d, *out], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(out[0], "rb") as f:
                self.assertEqual(f.read(), self.CONFIG)
            self.assertTrue(os.path.exists(out[1]))
        finally:
            kill_group(p)
            p.stdout.close(), p.stderr.close()


if __name__ == "__main__":
    unittest.main()

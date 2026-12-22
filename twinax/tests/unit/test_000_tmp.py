# Loaded first by `unittest discover` (files load in name order, before any test runs), which does not import this
# package's __init__.py. Every temporary folder of the run then lands in one folder, removed at exit: the tests call
# tempfile.mkdtemp() without cleaning up, /tmp is RAM on the workstation, and 17,131 folders had piled up (2026-12-01).
#
# Same place, second run-wide rule: no test leaves a process behind. Every run left five stand-in Dynamips running
# (2026-12-05): a test that ends with a process of its own still alive fails here, by its name, and the process is
# ended. "Its own" = started by the runner (any depth), or carrying this run's mark (inherited environment, or the run
# folder on its command line), so a process that left its parent (a new session, a double fork) is still found.
import atexit, os, shutil, signal, subprocess, sys, tempfile, time, unittest

MARK = "TWINAX_UNIT_RUN"

if not os.path.basename(tempfile.gettempdir()).startswith("twinax-unit-"):
    RUN_TMP = tempfile.mkdtemp(prefix="twinax-unit-")
    tempfile.tempdir = RUN_TMP
    os.environ["TMPDIR"] = RUN_TMP
    atexit.register(shutil.rmtree, RUN_TMP, True)
os.environ.setdefault(MARK, tempfile.gettempdir())

# Long-lived helpers Python itself starts once per run and ends at exit: not a test's leftover.
RUNTIME_HELPERS = (b"multiprocessing.forkserver", b"multiprocessing.resource_tracker")


class Procs:
    """The run's own processes, read from /proc: what each is is read once, when it is first seen."""

    def __init__(self, me, mark, folder):
        self.me, self.mark, self.folder = me, (mark + "=" + folder).encode(), folder.encode()
        self.known = {}                                  # pid -> (ours,)
        self.labels = {}                                 # pid -> where it was first seen (a test's name)
        self.grace = 5.0                                  # a loaded machine (several suites at once) still ends a killed child well within it

    @staticmethod
    def _read(pid, what):
        try:
            with open(f"/proc/{pid}/{what}", "rb") as f:
                return f.read()
        except OSError:
            return None

    def _stat(self, pid):
        raw = self._read(pid, "stat")
        if not raw:
            return None
        rest = raw[raw.rfind(b")") + 2:].split()         # the name may hold spaces and brackets
        return rest[0], int(rest[1])                      # state, parent

    def ours(self):
        """{pid: command line} of the run's own processes that are alive now (zombies are not)."""
        live = {int(p) for p in os.listdir("/proc") if p.isdigit()}
        for gone in self.known.keys() - live:
            del self.known[gone]
            self.labels.pop(gone, None)
        stats = {pid: self._stat(pid) for pid in live - self.known.keys() - {self.me}}
        new = {pid for pid, st in stats.items() if st}
        while new:                                        # parents first: a child is ours when its parent is
            ready = {pid for pid in new if stats[pid][1] not in new or stats[pid][1] == pid} or set(new)
            for pid in ready:
                parent = stats[pid][1]
                cmd = (self._read(pid, "cmdline") or b"").replace(b"\0", b" ")
                env = (self._read(pid, "environ") or b"").split(b"\0")
                ours = (parent == self.me or self.known.get(parent, (False,))[0] or self.mark in env or self.folder in cmd)
                self.known[pid] = (ours and not any(h in cmd for h in RUNTIME_HELPERS),)
            new -= ready
        out = {}
        for pid, (ours,) in self.known.items():
            st = self._stat(pid) if ours else None
            if st and st[0] not in (b"Z", b"X"):
                out[pid] = (self._read(pid, "cmdline") or b"").replace(b"\0", b" ").decode(errors="replace").strip()
        return out

    def end(self, pids):
        """Kill them (and the groups they lead), then reap the ones that are the runner's own children."""
        for pid in pids:
            for kill in (os.killpg, os.kill):
                try:
                    if kill is os.kill or os.getpgid(pid) == pid:
                        kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        until = time.monotonic() + 5
        while time.monotonic() < until and set(pids) & self.ours().keys():
            time.sleep(0.02)
        for pid in pids:
            try:
                os.waitpid(pid, os.WNOHANG)
            except OSError:
                pass

    def left(self, before):
        """The processes alive now that were not before; a process ending right now is given `grace` seconds to end."""
        until = time.monotonic() + self.grace
        while True:
            now = self.ours()
            extra = {p: c for p, c in now.items() if p not in before}
            if not extra or time.monotonic() > until:
                return extra
            time.sleep(0.05)


PROCS = getattr(unittest, "_twinax_unit_procs", None)
if PROCS is None:                                         # once per run, under either import name of this module
    PROCS = unittest._twinax_unit_procs = Procs(os.getpid(), MARK, os.environ[MARK])
    _run = unittest.TestCase.run
    _last = ["the start of the run"]

    def _check(test, before):
        if os.getpid() != PROCS.me:                       # a test's forked child running this code: not the runner
            return
        t0 = time.monotonic()
        extra = PROCS.left(before)
        _last[0] = test.id()
        if extra:
            waited = time.monotonic() - t0
            PROCS.end(list(extra))
            raise AssertionError(f"{test.id()} left {len(extra)} process(es) running {waited:.1f} s after it ended (now killed): "
                                 + "; ".join(f"pid {p}: {c[:200]}" for p, c in sorted(extra.items())))

    def run(self, result=None):
        before = PROCS.ours()
        for pid in before:                                # alive before this test: a fixture's, or a previous leak
            PROCS.labels.setdefault(pid, f"between {_last[0]} and {self.id()} (a class or module fixture)")
        self.addCleanup(_check, self, set(before))        # the first cleanup added runs last: after the test's own
        return _run(self, result)

    unittest.TestCase.run = run

    # Third run-wide rule: no test writes the server's own folder (step evaluation 3, 12-11: a replay deleted accounts
    # through the real policy module, whose file was /var/lib/twinax/data/policy.json; absent on the workstation, a live
    # server's rights on any other). Such a write is refused, and the test that made it fails by its name. The server's
    # folders: its code, its data and labs (Part 8 steps 3-4), and the one before step 4.
    SERVERS = ("/opt/twinax", "/var/lib/twinax")
    SERVER = " or ".join(SERVERS)
    WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
    unittest._twinax_unit_server_writes = HITS = []

    def _server(path):
        try:
            p = os.fsdecode(os.fspath(path))
        except TypeError:                                 # a file descriptor: not a path
            return False
        p = os.path.normpath(os.path.join(os.getcwd(), p))
        return any(p == s or p.startswith(s + "/") for s in SERVERS)


    def _guard(event, args):
        if event == "open":
            hit = args[0] is not None and (args[2] or 0) & WRITES and _server(args[0])
        elif event == "os.rename":
            hit = _server(args[0]) or _server(args[1])
        elif event in ("os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.truncate", "shutil.rmtree"):
            hit = _server(args[0])
        else:
            return
        if hit and event in ("os.mkdir", "os.chmod"):
            # a folder made or its mode set: refused, nothing written, not counted. Modules make their server folders as
            # they load (core, auto, backup), and the engine's stores before each save: tests whose stores are the
            # server's (plan: move-in plan, later items) pass only because that save fails; the save itself (open,
            # rename, remove) is never let through and fails its test
            raise PermissionError(f"a unit test must not write the server's folder {SERVER}: {event} {args[0]!r}")
        if hit:
            f, where = sys._getframe(1), "?"             # the twinax line that wrote: the cause, in one read
            while f is not None:
                if "/twinax/" in f.f_code.co_filename and not f.f_code.co_filename.endswith("test_000_tmp.py"):
                    where = f"{os.path.basename(f.f_code.co_filename)}:{f.f_lineno}"
                    break
                f = f.f_back
            HITS.append(f"{event} {args[0]!r} at {where}")
            raise PermissionError(f"a unit test must not write the server's folder {SERVER}: {event} {args[0]!r}")
    sys.addaudithook(_guard)

    _check_procs = _check

    def _check(test, before, _hits=[0]):
        said = []
        if os.getpid() == PROCS.me and len(HITS) > _hits[0]:
            new, _hits[0] = HITS[_hits[0]:], len(HITS)
            said.append(f"{test.id()} wrote the server's folder {SERVER} (refused): " + "; ".join(new[:5]))
        try:                                              # both checks run: one never hides the other
            _check_procs(test, before)
        except AssertionError as e:
            said.insert(0, str(e))
        if said:
            raise AssertionError("; ".join(said))

    def _at_exit():                                       # a safety net for a run of one module: nothing outlives the run
        if os.getpid() != PROCS.me:
            return
        left = PROCS.ours()
        if left:
            sys.stderr.write("twinax-unit: processes left at the end of the run (now killed): "
                             + "; ".join(f"{PROCS.labels.get(p, '?')}: {c[:200]}" for p, c in sorted(left.items())) + "\n")
            PROCS.end(list(left))
    atexit.register(_at_exit)                             # registered after rmtree: runs before it


class RunTmp(unittest.TestCase):
    def test_temp_folders_go_to_the_run_folder(self):
        self.assertTrue(os.path.basename(os.path.dirname(tempfile.mkdtemp())).startswith("twinax-unit-"))


class NoServerFolderWrite(unittest.TestCase):
    """The server-folder guard itself: the write is refused and its test fails by its name; a read still works."""

    def test_a_write_under_the_server_folder_is_refused_and_fails_its_test(self):
        def body(inner):
            try:
                with open("/var/lib/twinax/data/policy.json.unit-guard.tmp", "w"):
                    pass
            except OSError as e:                          # code that swallows the error still fails its test
                inner.refused = e
        t = type("Writer", (unittest.TestCase,), {"test_it": body})("test_it")
        result = unittest.TestResult()
        t.run(result)
        self.assertIsInstance(t.refused, PermissionError)
        bad = result.failures + result.errors
        self.assertEqual(len(bad), 1, bad)
        self.assertIn("Writer.test_it wrote the server's folder /opt/twinax or /var/lib/twinax (refused): "
                      "open '/var/lib/twinax/data/policy.json.unit-guard.tmp'", bad[0][1])

    def test_reads_and_other_folders_are_untouched(self):
        with self.assertRaises(FileNotFoundError):        # a read is not a write: the usual answer
            open("/var/lib/twinax/data/no-such-file")
        with open(os.path.join(tempfile.mkdtemp(), "f"), "w") as f:
            f.write("x")


DAEMON = """import os, sys, time
if os.fork(): os._exit(0)
os.setsid()
if os.fork(): os._exit(0)
to = os.environ.get("PIDFILE") or sys.argv[1]
open(to + ".part", "w").write(str(os.getpid())); os.replace(to + ".part", to)
time.sleep(60)
"""


class NoProcessLeftBehind(unittest.TestCase):
    """The leak check itself: a test that leaves a process fails by its name, and the process is ended."""

    def run_inner(self, body):
        t = type("Leaky", (unittest.TestCase,), {"test_it": body})("test_it")
        result = unittest.TestResult()
        t.run(result)
        return t, result

    def assert_caught(self, result, pid):
        bad = result.failures + result.errors
        self.assertEqual(len(bad), 1, bad)
        self.assertRegex(bad[0][1], r"Leaky\.test_it left 1 process\(es\) running [0-9.]+ s after it ended \(now killed\): pid %d" % pid)
        until = time.monotonic() + 5
        while (PROCS._stat(pid) or (b"Z",))[0] not in (b"Z", b"X") and time.monotonic() < until:
            time.sleep(0.02)
        self.assertIn((PROCS._stat(pid) or (b"Z",))[0], (b"Z", b"X"))           # ended (its reaper takes the rest)

    def test_a_child_left_running_fails_its_test(self):
        t, result = self.run_inner(lambda inner: setattr(inner, "p", subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])))
        self.assert_caught(result, t.p.pid)
        self.assertIsNotNone(t.p.poll())

    def setUp(self):
        self.addCleanup(setattr, PROCS, "grace", PROCS.grace)
        PROCS.grace = 0.2                                 # the inner tests' leaks are certain: no need to wait for them

    def daemon(self, clean_env):
        folder = tempfile.mkdtemp()
        pidfile = os.path.join(folder, "pid")
        if clean_env:                                     # no mark: its command line names a file in the run folder
            script = os.path.join(folder, "daemon.py")
            with open(script, "w") as f:
                f.write(DAEMON)
            cmd, env = [sys.executable, script, pidfile], {"PATH": os.environ.get("PATH", "")}
        else:                                             # nothing of the run folder on its command line: the mark it inherits
            cmd, env = [sys.executable, "-c", DAEMON], {**os.environ, "PIDFILE": pidfile}

        def body(inner):
            subprocess.run(cmd, env=env, check=True, timeout=10)
            until = time.monotonic() + 10
            while not os.path.exists(pidfile) and time.monotonic() < until:
                time.sleep(0.01)
        t, result = self.run_inner(body)
        with open(pidfile) as f:
            return result, int(f.read())

    def test_a_double_forked_process_in_a_session_of_its_own_is_found_by_the_runs_mark(self):
        self.assert_caught(*self.daemon(clean_env=False))

    def test_a_double_forked_process_with_a_clean_environment_is_found_by_the_run_folder(self):
        self.assert_caught(*self.daemon(clean_env=True))

    def test_a_test_that_ends_what_it_started_passes(self):
        def body(inner):
            p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            inner.addCleanup(p.wait)
            inner.addCleanup(p.kill)
        self.assertTrue(self.run_inner(body)[1].wasSuccessful())

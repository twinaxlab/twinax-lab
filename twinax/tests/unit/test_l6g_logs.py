"""Brief L6g (3, 7): the log viewer's reader (agent/l6g_logread: journal with a fake journalctl, files for real) and the
rotation of twinax's own log files (l6g_logrotate)."""
import gzip, json, os, subprocess, sys, tempfile, time, types, unittest, unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import l6g_logread as lr
import l6g_logrotate as rot


def entry(i, msg, unit="twinax.service", prio=6):
    return json.dumps({"__CURSOR": f"s=1;i={i}", "__REALTIME_TIMESTAMP": str(1_700_000_000_000_000 + i), "MESSAGE": msg,
                       "_SYSTEMD_UNIT": unit, "PRIORITY": str(prio)})


class FakeJournal:
    def __init__(self, lines, grep=True):
        self.lines, self.grep, self.calls = lines, grep, []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if "--grep" in cmd and not self.grep:
            return types.SimpleNamespace(returncode=1, stdout="", stderr="Compiled without pattern matching support")
        rows = self.lines
        if "--after-cursor" in cmd:
            i = int(cmd[cmd.index("--after-cursor") + 1].split("i=")[1])
            rows = rows[i + 1:]
        if "--grep" in cmd:
            import re
            pat = cmd[cmd.index("--grep") + 1]
            rows = [r for r in rows if re.search(pat, json.loads(r)["MESSAGE"], re.I)]
        n = int(cmd[cmd.index("-n") + 1])
        return types.SimpleNamespace(returncode=0, stdout="\n".join(rows[-n:]), stderr="")


class Reader(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.j = FakeJournal([entry(i, f"line {i}" + (" ERROR disk" if i % 10 == 3 else "")) for i in range(50)])
        self.which = lambda n: "/bin/" + n

    def test_sources_name_the_journal_groups_and_files_that_exist(self):
        f = os.path.join(self.t.name, "pull-1.log")
        open(f, "w").close()
        got = lr.sources({"file:pull-1.log": f, "file:gone.log": "/nope"}, which=self.which)
        self.assertEqual([s["id"] for s in got], ["service", "agent", "devices", "updates", "file:pull-1.log"])
        self.assertEqual([s["id"] for s in lr.sources({}, which=lambda n: None)], [])

    def test_journal_lines_units_and_tail(self):
        r = lr.read("service", 5, run=self.j, which=self.which)
        self.assertEqual([x["text"] for x in r["lines"]], [f"line {i}" for i in range(45, 50)])
        cmd = self.j.calls[-1]
        self.assertIn("twinax.service", cmd)
        self.j.lines.append(entry(50, "new one"))
        t = lr.read("service", 5, after=r["after"], run=self.j, which=self.which)
        self.assertEqual([x["text"] for x in t["lines"]], ["new one"])
        self.assertEqual(lr.read("service", 5, after=t["after"], run=self.j, which=self.which)["lines"], [])

    def test_search_by_journalctl_or_by_hand_when_it_cannot(self):
        r = lr.read("service", 100, q="error disk", run=self.j, which=self.which)
        self.assertEqual(len(r["lines"]), 5)
        j2 = FakeJournal(self.j.lines, grep=False)
        r2 = lr.read("service", 100, q="ERROR DISK", run=j2, which=self.which)
        self.assertEqual([x["text"] for x in r2["lines"]], [x["text"] for x in r["lines"]])

    def test_bad_requests_are_sentences(self):
        for kw in ({"lines": "x"}, {"q": "x" * 300}, {"after": "s=1; rm -rf /"}):
            with self.assertRaises(lr.Bad):
                lr.read("service", **{"lines": 10, **kw}, run=self.j, which=self.which)
        with self.assertRaises(lr.Bad):
            lr.read("file:other", 10, files={}, run=self.j, which=self.which)
        self.assertEqual(lr.read("service", 999999, run=self.j, which=self.which)["lines"][0]["text"], "line 0")   # capped, not refused

    def test_a_log_the_rotation_compressed_is_read_as_the_same_log(self):
        """Audit 12-08, M96: a finished job's log, once compressed, was no longer listed and its last message read empty."""
        import gzip, tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, d, True)
        p = os.path.join(d, "pull-1-qemu-7.log")
        with gzip.open(p + ".gz", "wb") as f:
            f.write(b"fetching\n42%\ninstalled vios-15.6\n")
        got = lr.read("file:pull-1-qemu-7.log", lines=2, files={"file:pull-1-qemu-7.log": p + ".gz"})
        self.assertEqual([r["text"] for r in got["lines"]], ["42%", "installed vios-15.6"])
        with gzip.open(p + ".gz", "wb") as f:                          # Codex part 3, E24: past the old 64 MB read
            for i in range(70):
                f.write((f"line {i} " + "x" * (1 << 20)).encode()[:1 << 20] + b"\n")
            f.write(b"ERROR the image could not be installed\n")
        got = lr.read("file:pull-1-qemu-7.log", lines=1, files={"file:pull-1-qemu-7.log": p + ".gz"})
        self.assertEqual(got["lines"][-1]["text"], "ERROR the image could not be installed")

    def test_file_tail_search_and_follow_across_a_rotation(self):
        p = os.path.join(self.t.name, "pull-9.log")
        with open(p, "w") as f:
            f.write("".join(f"row {i}\n" for i in range(100)))
        files = {"file:pull-9.log": p}
        r = lr.read("file:pull-9.log", 3, files=files)
        self.assertEqual([x["text"] for x in r["lines"]], ["row 97", "row 98", "row 99"])
        with open(p, "a") as f:
            f.write("row 100\n")
        r2 = lr.read("file:pull-9.log", 50, after=r["after"], files=files)
        self.assertEqual([x["text"] for x in r2["lines"]], ["row 100"])
        self.assertEqual([x["text"] for x in lr.read("file:pull-9.log", 50, q="ROW 5", files=files)["lines"]], ["row 5"] + [f"row {i}" for i in range(50, 60)])
        os.unlink(p)
        with open(p, "w") as f:                                       # rotated: a new file under the same name
            f.write("fresh\n")
        self.assertEqual([x["text"] for x in lr.read("file:pull-9.log", 50, after=r2["after"], files=files)["lines"]], ["fresh"])

    def test_the_agent_route_answers_the_master_only(self):
        route = lr.route_for("twinax-master")
        self.assertEqual(route({"list": True}, "someone")[0], 403)
        code, out = route({"source": "nope"}, "twinax-master")
        self.assertEqual(code, 400)

    @unittest.skipUnless(lr.has_journal() and subprocess.run(["journalctl", "-n", "1", "-q"], capture_output=True).returncode == 0,
                         "no readable journal here")
    def test_the_real_journalctl_takes_these_options(self):
        r = lr._journal(("systemd-journald.service",), 3, "", None, subprocess.run)
        self.assertIsInstance(r["lines"], list)


class Rotation(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.d = self.t.name
        self.addCleanup(self.t.cleanup)

    def make(self, name, size=10, age_days=0.0):
        p = os.path.join(self.d, name)
        with open(p, "wb") as f:
            f.write(b"x" * (size - 1) + b"\n")
        t = time.time() - age_days * 86400
        os.utime(p, (t, t))
        return p

    def test_old_big_job_logs_are_compressed_and_keep_their_age(self):
        p = self.make("pull-1.log", 200_000, 2)
        small = self.make("pull-2.log", 100, 2)
        fresh = self.make("pull-3.log", 200_000, 0)
        did = rot.rotate([self.d])
        self.assertEqual(did, ["compressed pull-1.log"])
        self.assertEqual(gzip.open(p + ".gz").read(), b"x" * 199_999 + b"\n")
        self.assertAlmostEqual(os.path.getmtime(p + ".gz"), time.time() - 2 * 86400, delta=5)
        self.assertTrue(os.path.exists(small) and os.path.exists(fresh))

    def test_only_logs_beyond_the_newest_and_older_than_the_limit_go(self):
        for i in range(rot.KEEP_N + 5):
            self.make(f"pull-{i:03}.log", 10, 40 + i)
        self.make("pull-new.log", 10, 1)
        did = rot.rotate([self.d])
        self.assertEqual(len([d for d in did if d.startswith("removed")]), 6)
        self.assertEqual(len(os.listdir(self.d)), rot.KEEP_N)
        self.assertIn("pull-new.log", os.listdir(self.d))

    def test_a_running_jobs_log_is_never_compressed_or_removed_but_kept_small(self):
        p = self.make("pull-run.log", 200_000, 60)
        with unittest.mock.patch.object(rot, "KEEP_N", 0):
            self.assertEqual(rot.rotate([self.d], running=[p]), [])
        self.assertTrue(os.path.exists(p))
        with unittest.mock.patch.object(rot, "MAX_BYTES", 100_000):
            with open(p, "ab") as f:
                f.write(b"".join(b"line %d\n" % i for i in range(20000)))
            ino = os.stat(p).st_ino
            rot.rotate([self.d], running=[p])
        self.assertLess(rot.used(os.stat(p)), 60_000 + 8192)             # what it holds on the disk (a punched start holds none)
        self.assertEqual(os.stat(p).st_ino, ino)                       # the writer's file, not a new one
        with open(p, "rb") as f:
            self.assertTrue(f.read().endswith(b"line 19999\n"))

    def test_a_line_written_while_the_log_is_cut_back_is_never_lost(self):
        """Codex part 3, E22: the copy-and-cut lost what the job wrote between its read and its cut, its last error too."""
        p = self.make("pull-live.log", 200_000, 60)
        with open(p, "ab") as w:
            w.write(b"x" * 300_000 + b"\n")
            real = rot._punch
            def punch(fd, n):                                          # the job writes at that very moment
                w.write(b"ERROR the last line\n"); w.flush()
                return real(fd, n)
            with unittest.mock.patch.object(rot, "_punch", punch), unittest.mock.patch.object(rot, "MAX_BYTES", 100_000):
                rot.rotate([self.d], running=[p])
        with open(p, "rb") as f:
            self.assertTrue(f.read().endswith(b"ERROR the last line\n"))

    def test_other_files_and_links_are_left_alone(self):
        self.make("events.sqlite", 200_000, 90)
        os.symlink("/etc/hostname", os.path.join(self.d, "x.log"))
        self.assertEqual(rot.rotate([self.d, "/nonexistent"]), [])



if __name__ == "__main__":
    unittest.main()

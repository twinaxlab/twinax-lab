"""A program a feature needs may be absent on the distro twinax runs on: the server says which one, never crashes.

Found on the Fedora test master (12-06): the status page called apt-cache on every poll (500 to every request), the
5 s tick started tcpdump (a traceback every tick) and the GitHub state called gh. The rule: every call of an optional
program goes through core.tool / core.run, or follows a check of it (shutil.which, core.missing) or of EVE-NG's own tree
(the programs EVE-NG brings)."""
import os, re, subprocess, sys, unittest
from unittest import mock

EV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path.insert(0, EV)

with mock.patch("os.makedirs"):                 # core makes its folders under /opt at import
    import core  # noqa: E402

# programs a fresh machine may not have: the packages install what twinax's features need, but a feature must still say
# a missing one (a removed package, a distro without it)
OPTIONAL = ("docker", "iptables", "tcpdump", "git", "gh", "ldapwhoami", "dnsmasq", "script", "apt-cache", "mysql",
            "my_print_defaults", "ovs-vsctl", "php", "termshark", "tshark")
RAW = re.compile(r'subprocess\.(?:run|Popen|check_output|check_call|call)\(\s*\[\s*"(' + "|".join(map(re.escape, OPTIONAL)) + r')"')
GUARD = lambda name: re.compile(r'(shutil\.which\(\s*"%s"|missing\(\s*"%s")' % (re.escape(name), re.escape(name)))


def server_files():
    for root, dirs, files in os.walk(EV):
        dirs[:] = [d for d in dirs if d not in ("tests", "agent", "app", "www", "native", "node_modules", "__pycache__")]
        for f in files:
            if f.endswith(".py"):
                yield os.path.join(root, f)


class MissingTools(unittest.TestCase):
    def test_every_optional_program_is_checked_before_it_is_run(self):
        bad = []
        for path in server_files():
            lines = open(path, encoding="utf-8").read().splitlines()
            for i, line in enumerate(lines):
                m = RAW.search(line)
                if m and not any(GUARD(m.group(1)).search(l) for l in lines[max(0, i - 12):i + 1]):
                    bad.append(f"{os.path.relpath(path, EV)}:{i + 1}: {m.group(1)}")
        self.assertEqual(bad, [], "an optional program run with no check (use core.tool / core.missing):\n" + "\n".join(bad))

    def test_a_missing_program_is_said_never_raised(self):
        absent = "twinax-no-such-program"
        self.assertEqual(core.run(absent, check=False), "")
        with self.assertRaises(core.Fail) as e:
            core.run(absent)
        self.assertEqual(e.exception.code, 503)
        self.assertIn("is not installed on this server", e.exception.msg)
        p = core.tool([absent, "x"], capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stdout), (127, ""))
        self.assertIn(absent, p.stderr)
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(core.Fail) as e:
                core.missing("tcpdump", "A capture")
        self.assertEqual(e.exception.msg, "A capture needs tcpdump, which is not installed on this server")

    def test_the_status_page_measures_the_labs_disk_and_needs_no_page_sharing(self):
        """Audit 12-08, M24: the old platform's folder was measured and the kernel's page-sharing files read: where
        either is missing the whole status failed."""
        import tempfile
        asked, labs = [], tempfile.mkdtemp()
        self.addCleanup(os.rmdir, labs)
        real_text = core._text

        def text(path):
            if "/ksm/" in path:
                raise FileNotFoundError(path)
            return real_text(path)
        usage = lambda p: (asked.append(p), __import__("collections").namedtuple("U", "total used free")(100 << 30, 40 << 30, 60 << 30))[1]
        with mock.patch.object(core, "LABS", labs), mock.patch.object(core.shutil, "disk_usage", usage), mock.patch.object(core, "_text", text), \
                mock.patch.object(core, "wall_here", lambda: None):
            got = core.host_status()
        self.assertEqual(asked, [labs])
        self.assertEqual(got["ksm"], {"enabled": False, "saved_mb": 0})

    def test_a_device_the_agent_runs_is_running_and_is_typed_into_on_its_machine(self):
        """Second pass 12-08, P-4: Push now, the workbook's checks and its experiments asked the old platform's process
        list alone, and typed into this machine's own port: "not running" for every device an agent runs."""
        import types
        target = {"host": "10.0.0.7", "port": 32899, "reason": ""}
        cl = types.SimpleNamespace(member_of=lambda lab, node: "m1",
                                   CTL=types.SimpleNamespace(console_target=lambda lab, node, port: target))
        with mock.patch.object(core, "running_of", lambda t: {"3": "LAB"}), mock.patch.dict(sys.modules, {"cluster": cl}):
            self.assertEqual(core.runs_in(0, 3), "LAB")
            self.assertIsNone(core.runs_in(0, 4))
            self.assertEqual(core.console_target_of(0, 3), ("10.0.0.7", 32899))
            self.assertIsNone(core.console_target_of(0, 4))
            seen = []
            with mock.patch.object(core, "_console_io", lambda tenant, node, send, wait, wake, target, until, left=None, lab_id=None: seen.append(target) or "ok"):
                self.assertEqual(core.console_io(0, 3, send="show version"), "ok")
            self.assertEqual(seen, [("10.0.0.7", 32899)])

    def test_the_status_page_asks_no_package_tool_without_eve_ng(self):
        calls = []
        real = subprocess.run
        def spy(cmd, *a, **kw):
            calls.append(cmd[0] if isinstance(cmd, (list, tuple)) else cmd)
            return real(["true"], *a, **kw)
        with mock.patch.object(core.subprocess, "run", spy):
            try:
                core.host_status()
            except Exception:
                pass                                    # the rest of the page reads this machine; only the call matters here
        self.assertNotIn("apt-cache", calls)


if __name__ == "__main__":
    unittest.main()

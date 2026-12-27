"""DEC-B (12-05), the agent's integration decisions. twinax runs on x86-64 only (Intel or AMD; owner 12-05): the agent
refuses to start and its packages refuse to install anywhere else, the master refuses to pair such a machine, and no arm64
helper is built or shipped. A device ends with its runner. A SELinux module that did not load fails the package install
loudly on an enforcing machine; the tar install's deps step has a time limit. A GNS3 router's WIC bays come in as slots
8 + n (lane L6a2's scheme)."""
import json, os, re, shutil, signal, subprocess, sys, tarfile, tempfile, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", "..", ".."))
EVE, AGENT, TOOLS = os.path.join(ROOT, "twinax"), os.path.join(ROOT, "twinax", "agent"), os.path.join(ROOT, "tools")
sys.path.insert(0, HERE)
sys.path.insert(0, EVE)
sys.path.insert(0, AGENT)
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # never the real twinax QEMU a member agent installed here
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import cluster, dynrun, twinax_agent, pairing
from movein import common as movein_common, gns3 as movein_gns3
from test_dynrun import FAKE, entry, held_port, kill_group, script

SENTENCE = "twinax runs on x86-64 (Intel or AMD) machines"


def read(*p):
    with open(os.path.join(*p)) as f:
        return f.read()


def stubs(test, **bodies):
    """A folder of stand-in programs, first on PATH: {name: shell body}."""
    d = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, d, True)
    for name, body in bodies.items():
        with open(os.path.join(d, name), "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(os.path.join(d, name), 0o755)
    return d


def ended(pid, seconds=5):
    """True once `pid` has ended (gone, or a zombie its reaper has not taken yet) within `seconds`."""
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        try:
            with open(f"/proc/{pid}/stat") as f:
                if f.read().rsplit(")", 1)[1].split()[0] in ("Z", "X"):
                    return True
        except OSError:
            return True
        time.sleep(0.02)
    return False


# ------------------------------------------------------------------------------------------------ item 1: the version
class Version(unittest.TestCase):
    def test_the_agents_version_and_its_packages_carry_it(self):
        with open(os.path.join(os.path.dirname(TOOLS), "twinax", "core.py")) as f:
            self.assertIn(f'\nVERSION = "{twinax_agent.VERSION}" ', f.read())                   # one number for all of a release (owner 12-27)
        for kind in ("deb", "rpm", "tar"):
            self.assertIn("import twinax_agent; print(twinax_agent.VERSION)", read(TOOLS, f"build-agent-{kind}.sh"))


# ------------------------------------------------------------------------------------------- item 2: x86-64 only
class OnlyX86(unittest.TestCase):
    def test_one_sentence_and_one_check(self):
        self.assertEqual(pairing.ARCH_REFUSED, SENTENCE)
        for arch in ("x86_64", "amd64", "AMD64"):
            self.assertTrue(pairing.arch_ok(arch), arch)
        for arch in ("aarch64", "arm64", "armv7l", "riscv64", "i686", "ppc64le", ""):
            self.assertFalse(pairing.arch_ok(arch), arch)
        with mock.patch.object(pairing.platform, "machine", lambda: "x86_64"):
            self.assertTrue(pairing.arch_ok())
        with mock.patch.object(pairing.platform, "machine", lambda: "aarch64"):
            self.assertFalse(pairing.arch_ok())

    def test_the_agent_does_not_start_on_another_processor(self):
        """Refused before it touches anything (no memory saver, no port, no pairing window), and systemd does not
        restart it every 3 s for ever."""
        host = mock.MagicMock()
        with mock.patch.object(pairing.platform, "machine", lambda: "aarch64"), mock.patch.object(twinax_agent, "host", host), \
                mock.patch.object(twinax_agent, "reserve", mock.MagicMock()) as res, \
                mock.patch.object(twinax_agent.pairing, "wait_for_pairing", mock.MagicMock()) as wait, \
                mock.patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            rc = twinax_agent.main(["run"])
        self.assertEqual(rc, twinax_agent.ARCH_EXIT)
        self.assertIn(SENTENCE, err.getvalue())
        self.assertEqual((host.mock_calls, res.mock_calls, wait.mock_calls), ([], [], []))
        unit = read(AGENT, "systemd", "twinax-agent.service")
        self.assertIn(f"RestartPreventExitStatus={twinax_agent.ARCH_EXIT}", unit)
        self.assertIn("Restart=always", unit)                                      # any other end still restarts it

    def preinst(self, machine, *args):
        bin_ = stubs(self, uname=f'[ "$1" = -m ] && echo {machine} || echo Linux')
        return subprocess.run(["sh", os.path.join(AGENT, "debian", "preinst"), *args], capture_output=True, text=True,
                              timeout=30, env={**os.environ, "PATH": bin_ + ":" + os.environ["PATH"], "TWINAX_EVE_ROOT": "/nonexistent-twinax-test-eve",
                                                           "TWINAX_ROOT": "/nonexistent-twinax-test-root"})   # no EVE-NG here; never this machine's /run

    def test_the_deb_and_the_tar_refuse_to_install_on_another_processor(self):
        for machine in ("aarch64", "armv7l", "riscv64"):
            r = self.preinst(machine, "install")
            self.assertEqual(r.returncode, 1, machine)
            self.assertIn(SENTENCE, r.stderr)
            self.assertIn("nothing was installed", r.stderr)
        r = self.preinst("aarch64", "upgrade")
        self.assertEqual(r.returncode, 1)
        r = self.preinst("x86_64", "install")
        self.assertNotIn(SENTENCE, r.stderr)
        if os.path.isdir("/run/systemd/system"):
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('scripts/preinst" install', read(TOOLS, "build-agent-tar.sh"))   # the tar's install.sh runs it first

    def test_the_rpm_refuses_to_install_on_another_processor(self):
        text = read(TOOLS, "build-agent-rpm.sh")
        pre = text.split("\n%pre\n", 1)[1].split("\n\n", 1)[0].replace("\\$", "$")     # as rpmbuild gets it from the heredoc
        bin_ = stubs(self, uname='[ "$1" = -m ] && echo aarch64 || echo Linux')
        r = subprocess.run(["sh", "-c", pre, "pre", "1"], capture_output=True, text=True, timeout=30,
                           env={**os.environ, "PATH": bin_ + ":" + os.environ["PATH"]})
        self.assertEqual(r.returncode, 1)
        self.assertIn(SENTENCE, r.stderr)
        bin_ = stubs(self, uname='[ "$1" = -m ] && echo x86_64 || echo Linux')
        r = subprocess.run(["sh", "-c", pre, "pre", "1"], capture_output=True, text=True, timeout=30,
                           env={**os.environ, "PATH": bin_ + ":" + os.environ["PATH"]})
        self.assertNotIn(SENTENCE, r.stderr)

    def test_the_master_refuses_to_pair_another_processor(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        now = [1_000_000.0]

        class Session:
            fp, calls = "ab" * 32, []

            def __init__(self, arch):
                self.arch = arch

            def call(self, path, body=None):
                Session.calls.append(path)
                if path == "/hello":
                    return 200, {"agent": "0.8.0", "name": "pi", "paired": False, "open": True, "ts": now[0],
                                 "caps": {"arch": self.arch, "ram_mb": 4000}}
                return 200, {"ok": True}

            def close(self):
                pass
        ctl = cluster.Controller(os.path.join(tmp, "m"), now=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s),
                                 route=lambda ip: ("192.168.1.10", False), agent_port=1)
        for arch in ("aarch64", "arm64"):
            Session.calls = []
            with self.assertRaises(ValueError) as e:
                ctl.add_member("10.9.8.7", session=lambda i, p, t: Session(arch))
            self.assertEqual(str(e.exception), f"pi cannot be added: {SENTENCE}")
            self.assertEqual(Session.calls, ["/hello"])                               # never paired
            self.assertEqual(ctl.store.all(), [])
        Session.calls = []
        got = ctl.add_member("10.9.8.7", session=lambda i, p, t: Session("x86_64"))
        self.assertEqual(Session.calls, ["/hello", "/pair"])
        self.assertEqual(ctl.store.get(got["member"]).caps["arch"], "x86_64")


class NoArmHelpers(unittest.TestCase):
    def test_no_arm64_helper_is_built(self):
        native = read(TOOLS, "build-native.sh")
        self.assertNotIn("aarch64", native)
        self.assertNotIn("arm64", native)
        self.assertIn("x86_64:x86_64-unknown-linux-musl", native)
        self.assertIn("x86_64:amd64", native)                                          # VPCS for x86-64 still
        dyn = read(TOOLS, "build-dynamips.sh")
        self.assertIn('MACHINES="${MACHINES:-x86_64}"', dyn)
        r = subprocess.run(["sh", os.path.join(TOOLS, "build-dynamips.sh")], capture_output=True, text=True, timeout=30,
                           env={**os.environ, "MACHINES": "aarch64", "OUTROOT": tempfile.mkdtemp()})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(SENTENCE, r.stderr)                                              # said before anything is fetched

    def test_the_packages_ship_no_arm64_helper(self):
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)

        def build(kind):
            r = subprocess.run([os.path.join(TOOLS, f"build-agent-{kind}.sh")], capture_output=True, text=True, timeout=300,
                               env={**os.environ, "TWINAX_DIST": out})
            self.assertEqual(r.returncode, 0, r.stderr[-1500:])
            return r.stdout.strip().splitlines()[-1]
        lists = {}
        with tarfile.open(build("tar")) as t:
            lists["tar"] = t.getnames()
            top = lists["tar"][0].split("/")[0]
            manifest = t.extractfile(f"{top}/files/usr/lib/twinax-agent/bin/BUILD-MANIFEST.tsv").read().decode()
        if shutil.which("dpkg-deb"):
            lists["deb"] = subprocess.run(["dpkg-deb", "--contents", build("deb")], capture_output=True, text=True).stdout.splitlines()
        if shutil.which("rpmbuild"):
            lists["rpm"] = subprocess.run(["rpm", "-qlp", build("rpm")], capture_output=True, text=True).stdout.splitlines()
        for kind, names in lists.items():
            self.assertFalse([n for n in names if "aarch64" in n], kind)
            self.assertTrue([n for n in names if n.endswith("bin/x86_64/twinax-console")], kind)
        self.assertNotIn("aarch64/", manifest)
        self.assertIn("x86_64/twinax-console", manifest)
        self.assertRegex(read(TOOLS, "build-master", "payload.sh"), r"--exclude=bin/aarch64")      # deb, rpm and tar (A9)


# ------------------------------------------------------------------------------- item 3: a device ends with its runner
class DeviceEndsWithItsRunner(unittest.TestCase):
    """PR_SET_PDEATHSIG (SIGKILL) in the device's child: a runner killed outright (outside systemd, or a unit whose kill
    mode spares the rest) never leaves its device running alone."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def start(self, cmd):
        p = subprocess.Popen(cmd, cwd=self.tmp, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        self.addCleanup(kill_group, p)                                                 # whatever a failing run leaves
        return p

    def device_pid(self, path, p):
        until = time.monotonic() + 20
        while not os.path.exists(path):
            self.assertIsNone(p.poll(), "the runner ended before its device started")
            self.assertLess(time.monotonic(), until, "the device never started")
            time.sleep(0.01)
        with open(path) as f:
            return json.load(f)["pid"]

    def kill_runner(self, p, dev):
        self.assertFalse(ended(dev, 0))
        os.kill(p.pid, signal.SIGKILL)                                                 # the runner only, never its group
        p.wait(10)
        self.assertTrue(ended(dev), "the device ran on without its runner")

    def test_dynamips_ends_when_dynrun_is_killed(self):
        fake = script(self.tmp, "dynamips", FAKE)
        e = entry()
        p = self.start(dynrun.runner(e, dynrun.command(e, fake, "run.image", held_port(self), tap=lambda i: f"nt{i}")))
        self.kill_runner(p, self.device_pid(os.path.join(self.tmp, "fake.json"), p))

    def test_an_iol_device_ends_when_iolrun_is_killed(self):
        device = 'import json, os, time; json.dump({"pid": os.getpid()}, open("dev.part", "w")); os.replace("dev.part", "dev.json"); time.sleep(60)'
        p = self.start([sys.executable, os.path.join(AGENT, "iolrun.py"), "run", "--id", "7", "--bridge", "519",
                        "--netio", os.path.join(self.tmp, "netio"), "--", sys.executable, "-c", device])
        self.kill_runner(p, self.device_pid(os.path.join(self.tmp, "dev.json"), p))


# -------------------------------------------------------------------------- item 6: SELinux said loudly, deps bounded
class SelinuxLoud(unittest.TestCase):
    """The deb's postinst (the tar runs the same file) against a fake root holding the real helper: a module that did not
    load on an enforcing machine ends the install non-zero with what to do, after everything else was set up."""

    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self.root, self.fs = os.path.join(self.t, "root"), os.path.join(self.t, "selinuxfs")
        for p in ("usr/lib/twinax-agent/selinux", "usr/lib/sysctl.d"):
            os.makedirs(os.path.join(self.root, p))
        shutil.copy(os.path.join(TOOLS, "agent-selinux", "twinax-selinux"), os.path.join(self.root, "usr/lib/twinax-agent/"))
        shutil.copy(os.path.join(TOOLS, "agent-selinux", "twinax_agent.cil"), os.path.join(self.root, "usr/lib/twinax-agent/selinux/"))
        shutil.copy(os.path.join(AGENT, "sysctl", "90-twinax.conf"), os.path.join(self.root, "usr/lib/sysctl.d/"))
        os.makedirs(self.fs)
        self.log = os.path.join(self.t, "calls")
        say = f'echo "$(basename "$0") $*" >> "{self.log}"'
        self.bin = stubs(self, semodule=f'{say}\n[ "$1" = -i ] && exit 3\nexit 0', sysctl=say, systemctl=say,
                         restorecon=say, chcon=say, **{"twinax-agent": say})

    def postinst(self, enforce):
        with open(os.path.join(self.fs, "enforce"), "w") as f:
            f.write(enforce)
        return subprocess.run(["sh", os.path.join(AGENT, "debian", "postinst"), "configure"], capture_output=True, text=True,
                              timeout=60, env={**os.environ, "PATH": self.bin + ":" + os.environ["PATH"], "TWINAX_ROOT": self.root,
                                               "SELINUXFS": self.fs})

    def test_enforcing_and_not_loaded_fails_the_install_loudly(self):
        r = self.postinst("1")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("could not be loaded", r.stderr)                                 # the helper's own reason
        self.assertIn("SELinux is enforcing", r.stderr)
        self.assertIn("twinax-selinux install", r.stderr.strip().splitlines()[-1])       # the last line: what to run once fixed
        calls = read(self.log)
        self.assertIn("semodule -i", calls)
        self.assertIn("systemctl enable --now twinax-agent.service", calls)              # the rest was still set up

    def test_permissive_says_it_and_installs(self):
        r = self.postinst("0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("could not be loaded", r.stderr)

    def test_the_rpm_says_it_too_and_no_failure_is_hidden(self):
        for text in (read(AGENT, "debian", "postinst"), read(TOOLS, "build-agent-rpm.sh")):
            line = next(l for l in text.splitlines() if "twinax-selinux install" in l)
            self.assertNotRegex(line, r"\|\|\s*true")
            self.assertIn("SELinux is enforcing", text)
            self.assertRegex(text, r"exit 1")


class TarDepsBounded(unittest.TestCase):
    """The tar's install.sh: the step that installs what the devices need ends at its time limit, with a sentence."""

    @classmethod
    def setUpClass(cls):
        text = read(TOOLS, "build-agent-tar.sh")
        cls.step = text.split("# deps step: start\n", 1)[1].split("# deps step: end\n", 1)[0]

    def driver(self, body):
        """The step's python (NP, the unpacked twinax-python) replaced by `body`."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        with open(os.path.join(d, "np"), "w") as f:
            f.write('#!/bin/sh\n[ "$1" = - ] && exit 0\n' + body + "\n")        # "-": the summary after the step
        return {**os.environ, "NP": os.path.join(d, "np"), "D": d}, d

    def test_a_deps_step_that_hangs_is_stopped_and_said(self):
        mark = os.path.join(tempfile.mkdtemp(), "pm-done")
        self.addCleanup(shutil.rmtree, os.path.dirname(mark), True)
        env, d = self.driver(f'(sleep 2; touch "{mark}") >/dev/null 2>&1 & exec sleep 60')
        t0 = time.monotonic()
        r = subprocess.run(["sh", "-ec", self.step], capture_output=True, text=True, timeout=60,
                           env={**env, "TWINAX_DEPS_LIMIT": "1"})
        self.assertLess(time.monotonic() - t0, 30)
        self.assertEqual(r.returncode, 0, r.stderr)                                     # the install goes on
        self.assertIn("did not finish within", r.stdout)
        self.assertIn("twinax-agent deps", r.stdout)
        # only the Python driver was stopped: the package manager it started finished its transaction (A17)
        for _ in range(50):
            if os.path.exists(mark):
                break
            time.sleep(0.1)
        self.assertTrue(os.path.exists(mark))

    def test_an_agent_update_skips_the_step(self):
        """A17: the agent's own update never runs the package manager under a time limit (its deps unit does it)."""
        mark = os.path.join(tempfile.mkdtemp(), "ran")
        self.addCleanup(shutil.rmtree, os.path.dirname(mark), True)
        env, d = self.driver(f'touch "{mark}"; exit 0')
        r = subprocess.run(["sh", "-ec", self.step], capture_output=True, text=True, timeout=60, env={**env, "TWINAX_SKIP_DEPS": "1"})
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertFalse(os.path.exists(mark))

    def test_the_limit_is_the_units_own(self):
        self.assertIn("TWINAX_DEPS_LIMIT:-1800", self.step)
        # the unit itself never kills a package manager mid-transaction (review of the fixes 12-06, A4)
        self.assertIn("TimeoutStartSec=6h", read(AGENT, "systemd", "twinax-agent-deps.service"))
        env, _ = self.driver("exit 0")
        r = subprocess.run(["sh", "-ec", self.step], capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("did not finish", r.stdout)


# --------------------------------------------------------------------------------- item 7: GNS3 WIC bays, the README
class Gns3Slots(unittest.TestCase):
    def test_slots_and_wic_bays(self):
        props = {"platform": "c3725", "slot0": "GT96100-FE", "slot1": "NM-4T", "slot2": "", "wic0": "WIC-2T", "wic1": None,
                 "wic2": "WIC-1T", "ram": 256}
        self.assertEqual(movein_gns3.dynamips_slots(props), {"0": "GT96100-FE", "1": "NM-4T", "8": "WIC-2T", "10": "WIC-1T"})
        self.assertEqual(movein_gns3.dynamips_slots({"slot0": "C7200-IO-FE", "slot3": "PA-8T"}), {"0": "C7200-IO-FE", "3": "PA-8T"})

    def test_ports_follow_the_one_rule_of_every_slot(self):
        """GNS3 numbers a WIC's ports on adapter 0 from 16 * (bay + 1), as Dynamips does; twinax keeps bay n as slot 8 + n."""
        f = movein_gns3.dynamips_iface
        self.assertEqual([f(0, 0), f(0, 1), f(1, 3), f(6, 7)], [0, 1, 19, 103])
        self.assertEqual([f(0, 16), f(0, 17), f(0, 32), f(0, 49)], [128, 129, 144, 161])
        self.assertEqual(dynrun.dynamips_port(128), (0, 16))                            # back to Dynamips' numbering
        self.assertEqual(dynrun.dynamips_port(161), (0, 49))

    def test_a_project_carries_each_routers_slots_and_its_cabled_ports(self):
        fix = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, fix, True)
        proj = os.path.join(fix, "lab")
        os.makedirs(proj)
        r1, r2 = "11111111-aaaa-4bbb-8ccc-000000000001", "11111111-aaaa-4bbb-8ccc-000000000002"
        topo = {"type": "topology", "revision": 9, "version": "2.2.40", "name": "lab", "project_id": "p-2",
                "topology": {"nodes": [
                    {"node_id": r1, "name": "R1", "node_type": "dynamips", "compute_id": "local", "console_type": "telnet",
                     "properties": {"platform": "c3725", "image": "c3725.image", "slot1": "NM-1FE-TX", "wic0": "WIC-2T"}},
                    {"node_id": r2, "name": "R2", "node_type": "dynamips", "compute_id": "local", "console_type": "telnet",
                     "properties": {"platform": "c3725", "image": "c3725.image", "wic1": "WIC-1T"}}],
                    "links": [{"link_id": "l1", "nodes": [{"node_id": r1, "adapter_number": 0, "port_number": 17},
                                                          {"node_id": r2, "adapter_number": 0, "port_number": 32}]},
                              {"link_id": "l2", "nodes": [{"node_id": r1, "adapter_number": 1, "port_number": 0},
                                                          {"node_id": r2, "adapter_number": 0, "port_number": 0}]}],
                    "drawings": []}}
        with open(os.path.join(proj, "lab.gns3"), "w") as f:
            json.dump(topo, f)
        plan = movein_common.scan(proj)
        p = next(i for i in plan.labs if i.kind == "project")
        self.assertEqual(p.info["dynamips"], {
            r1: {"name": "R1", "platform": "c3725", "slots": {"1": "NM-1FE-TX", "8": "WIC-2T"}, "ifaces": {"0/17": 129, "1/0": 16}},
            r2: {"name": "R2", "platform": "c3725", "slots": {"9": "WIC-1T"}, "ifaces": {"0/0": 0, "0/32": 144}}})

    def test_the_readme_documents_slot_modules(self):
        text = read(EVE, "devices", "README.md")
        self.assertIn("slot_modules", text)
        self.assertRegex(text, r"8 \+ n")


if __name__ == "__main__":
    unittest.main()

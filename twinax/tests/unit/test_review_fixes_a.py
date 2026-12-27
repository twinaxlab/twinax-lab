"""Review of the fixes 12-06, area A (installers, packages, self-update): one test per item that fails without its fix."""
import json, os, re, shutil, signal, subprocess, sys, tempfile, textwrap, threading, time, types, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
EVE = os.path.abspath(os.path.join(HERE, "..", ".."))
ROOT = os.path.dirname(EVE)
AGENT = os.path.join(EVE, "agent")
TOOLS = os.path.join(ROOT, "tools")
sys.path.insert(0, EVE)
sys.path.insert(0, AGENT)
import deps                                   # noqa: E402
import l6e_disks                              # noqa: E402
import l6g_selfupdate as su                   # noqa: E402
import l6g_update as up                       # noqa: E402

ok = types.SimpleNamespace(returncode=0, stdout="", stderr="")


def read(*p):
    with open(os.path.join(*p), encoding="utf-8") as f:
        return f.read()


def stub(d, name, body):
    p = os.path.join(d, name)
    with open(p, "w") as f:
        f.write(body)
    os.chmod(p, 0o755)
    return p


class NeedRestart(unittest.TestCase):
    """Item 1: the rule covered only the device and console units; the agent, the update units, the clouds' helpers and
    the server could still be restarted by needrestart after a library update."""

    def rules(self):
        return [re.compile(r) for r in re.findall(r"override_rc\}\{qr\((.+?)\)\}\s*=\s*0;", read(TOOLS, "agent-needrestart.conf"))]

    def test_every_twinax_unit_is_kept_and_nothing_else(self):
        rs = self.rules()
        self.assertTrue(rs)
        mine = ("twinax-0a1b2c3d-12.service", "twinax-console.service", "twinax-console-hold.service", "twinax-agent.service",
                "twinax-agent-update-1733500000.service", "twinax-agent-deps.service", "twinaxcloud-nb1.service",
                "twinaxcloud-dhcp-nb1.service", "twinax-mig-0a1b-3.service", "twinax-update-1.service")
        for u in mine:
            self.assertTrue(any(r.search(u) for r in rs), u)
        for u in ("ssh.service", "systemd-journald.service", "networkd-dispatcher.service", "nginx.service"):
            self.assertFalse(any(r.search(u) for r in rs), u)

    def postinst(self, root, *args):
        fake = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, fake, True)
        for n in ("systemctl", "sysctl", "ufw", "twinax-agent"):
            stub(fake, n, "#!/bin/sh\nexit 0\n")
        return subprocess.run(["sh", os.path.join(AGENT, "debian", args[0]), *args[1:]], capture_output=True, text=True,
                              timeout=60, env={**os.environ, "TWINAX_ROOT": root, "PATH": fake + ":" + os.environ["PATH"]})

    def test_the_rule_is_written_even_before_needrestart_is_installed_and_goes_with_the_package(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, "usr/lib/twinax-agent"))
        os.makedirs(os.path.join(root, "usr/lib/sysctl.d"))
        shutil.copy(os.path.join(AGENT, "sysctl", "90-twinax.conf"), os.path.join(root, "usr/lib/sysctl.d"))
        shutil.copy(os.path.join(TOOLS, "agent-needrestart.conf"), os.path.join(root, "usr/lib/twinax-agent/needrestart.conf"))
        self.assertFalse(os.path.exists(os.path.join(root, "etc/needrestart")))
        r = self.postinst(root, "postinst", "configure")
        self.assertEqual(r.returncode, 0, r.stderr)
        rule = os.path.join(root, "etc/needrestart/conf.d/twinax-agent.conf")
        self.assertEqual(read(rule), read(TOOLS, "agent-needrestart.conf"))
        r = self.postinst(root, "postrm", "remove")
        self.assertFalse(os.path.exists(rule), r.stderr)
        self.assertFalse(os.path.exists(os.path.join(root, "etc/needrestart")))       # the folders it made, empty, go too

    def test_the_rpm_writes_and_removes_the_rule(self):
        src = read(TOOLS, "build-agent-rpm.sh")
        post = src.split("rpm-post\" <<'EOF'\n", 1)[1].split("\nEOF\n", 1)[0]       # the install step %post runs (Part 8 step 4)
        spec_post = src.split("\n%post\n", 1)[1].split("\n%preun\n", 1)[0]
        self.assertTrue(spec_post.startswith("sh /usr/lib/twinax-agent/rpm-post\n"), spec_post)
        postun = src.split("\n%postun\n", 1)[1]
        self.assertIn("cp /usr/lib/twinax-agent/needrestart.conf /etc/needrestart/conf.d/twinax-agent.conf", post)
        self.assertIn("rm -f /etc/needrestart/conf.d/twinax-agent.conf", postun)


class SystemValuesWithoutPython(unittest.TestCase):
    """Item 3a: the postinst recorded the system values with python3, using what python 3.7 brought; on a machine whose
    python3 is older (twinax runs on a newer one beside it) the install stopped there, before the agent was started."""

    def test_postinst_records_the_values_with_no_working_python3(self):
        root, fake = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        self.addCleanup(shutil.rmtree, fake, True)
        os.makedirs(os.path.join(root, "usr/lib/sysctl.d"))
        shutil.copy(os.path.join(AGENT, "sysctl", "90-twinax.conf"), os.path.join(root, "usr/lib/sysctl.d"))
        log = os.path.join(fake, "calls")
        stub(fake, "python3", "#!/bin/sh\necho 'Python 3.6.8: no capture_output here' >&2\nexit 1\n")
        stub(fake, "sysctl", textwrap.dedent('''\
            #!/bin/sh
            case "$1" in
                -n) case "$2" in net.core.rmem_max) printf '4096\\t131072\\t6291456\\n' ;; *) echo 0 ;; esac ;;
            esac
            exit 0
            '''))
        stub(fake, "systemctl", f'#!/bin/sh\necho "systemctl $*" >> "{log}"\n')
        stub(fake, "twinax-agent", "#!/bin/sh\nexit 0\n")
        stub(fake, "ufw", "#!/bin/sh\nexit 0\n")
        for sh in ("/bin/sh", shutil.which("busybox") and "busybox-sh"):
            if not sh:
                continue
            shutil.rmtree(os.path.join(root, "var"), ignore_errors=True)
            cmd = ([shutil.which("busybox"), "sh"] if sh == "busybox-sh" else [sh]) + [os.path.join(AGENT, "debian", "postinst"), "configure"]
            env = {"TWINAX_ROOT": root, "PATH": fake + ":/usr/bin:/bin"}
            if sh == "busybox-sh":                                    # busybox's own sed, awk and tr, as on a small system
                bb = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, bb, True)
                for t in ("sed", "tr", "mv", "mkdir", "chmod", "cat", "grep", "awk", "printf", "rm", "cp", "ls"):
                    os.symlink(shutil.which("busybox"), os.path.join(bb, t))
                env["PATH"] = fake + ":" + bb
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env)
            self.assertEqual(r.returncode, 0, (sh, r.stderr))
            got = json.load(open(os.path.join(root, "var/lib/twinax-agent/restore.json")))
            self.assertEqual(got, {"sysctl": {"net.core.rmem_max": "4096\t131072\t6291456", "net.core.wmem_max": "0",
                                              "net.ipv4.tcp_mtu_probing": "0"}}, sh)
            self.assertEqual(oct(os.stat(os.path.join(root, "var/lib/twinax-agent/restore.json")).st_mode & 0o777), "0o600")
            self.assertIn("twinax-agent.service", read(log))             # it went on to start the agent

    def test_the_rpm_records_them_in_sh_too(self):
        post = read(TOOLS, "build-agent-rpm.sh").split("rpm-post\" <<'EOF'\n", 1)[1].split("\nEOF\n", 1)[0]
        self.assertNotIn("python3 -", post)
        self.assertNotIn("capture_output", post)
        self.assertIn('printf \'%s"%s": "%s"\'', post)                     # a shipped script: one %, no rpm macro doubling

    def test_the_master_rollback_runs_stores_py_on_this_python(self):
        calls = []
        up._down({}, here="/x", run=lambda c, **k: calls.append(c) or types.SimpleNamespace(returncode=0, stdout="[]", stderr=""))
        self.assertEqual(calls[0][0], sys.executable)


class TwinaxPython(unittest.TestCase):
    """Item 3c: twinax-python preferred the newest python3.N anywhere (a hand-built one in /usr/local without ssl
    included) over the distribution's python3, and changed interpreter by itself at the next restart."""

    def run_np(self, path, dirs):
        return subprocess.run(["/bin/sh", os.path.join(AGENT, "twinax-python"), "x.py"], capture_output=True, text=True,
                              timeout=30, env={"PATH": path, "TWINAX_PY_DIRS": dirs})

    def test_python3_first_then_the_distributions_then_local_and_only_one_that_has_ssl_sqlite3_ctypes(self):
        usr, local = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, usr, True)
        self.addCleanup(shutil.rmtree, local, True)
        good = '#!/bin/sh\n[ "$1" = -c ] && exit 0\necho "$0 $*"\n'
        broken = '#!/bin/sh\n[ "$1" = -c ] && exit 1\necho "$0 $*"\n'          # no ssl: its import check fails
        stub(local, "python3.14", broken)
        stub(local, "python3.13", good)
        stub(usr, "python3.11", good)
        stub(usr, "python3.12", broken)
        stub(usr, "python3", good)                                         # 3.10+ with what twinax needs: it is used
        r = self.run_np(usr, f"{usr} {local}")
        self.assertEqual(r.stdout.strip(), f"{usr}/python3 x.py", r.stderr)
        stub(usr, "python3", broken)                                       # too old: the distribution's newest good one
        r = self.run_np(usr, f"{usr} {local}")
        self.assertEqual(r.stdout.strip(), f"{usr}/python3.11 x.py", r.stderr)
        os.remove(os.path.join(usr, "python3.11"))                         # none there: /usr/local's newest good one
        r = self.run_np(usr, f"{usr} {local}")
        self.assertEqual(r.stdout.strip(), f"{local}/python3.13 x.py", r.stderr)


class PackageManagerNeverKilled(unittest.TestCase):
    """Item 4: deps killed apt after 900 s, its unit after 1800 s, and both updaters on their own timeouts: dpkg was left
    "interrupted" and every later install asked for a hand-run fix."""

    def test_deps_stops_waiting_and_leaves_the_command_to_finish(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        flag = os.path.join(d, "finished")
        code = f"import time; time.sleep(1.5); open({flag!r}, 'w').write('done')"
        t0 = time.monotonic()
        rc, out = deps._run([sys.executable, "-c", code], timeout=0.3)
        self.assertEqual(rc, 124)
        self.assertIn("still runs", out)
        self.assertLess(time.monotonic() - t0, 1.2)
        for _ in range(100):                                                   # its content, not the file: open() makes it
            if os.path.exists(flag) and read(flag) == "done":                  # before write() fills it (flaked under load 12-11)
                break
            time.sleep(0.1)
        self.assertEqual(read(flag), "done")                               # never killed: it reached its end

    def test_deps_reads_a_long_output_whole(self):
        rc, out = deps._run([sys.executable, "-c", "print('x' * 300000)"], timeout=30)
        self.assertEqual((rc, len(out.strip())), (0, 300000))

    def test_the_deps_unit_has_no_limit_and_leaves_what_it_started(self):
        u = read(AGENT, "systemd", "twinax-agent-deps.service")
        self.assertRegex(u, r"(?m)^TimeoutStartSec=6h$")         # finite (E1b-16); KillMode=process spares dpkg
        self.assertRegex(u, r"(?m)^KillMode=process$")

    def test_both_updaters_wait_for_the_install_to_its_end(self):
        self.assertIsNone(su.PM_TIMEOUT)
        src = read(AGENT, "l6g_selfupdate.py")
        self.assertNotIn("timeout=1500", src)
        self.assertEqual(src.count("timeout=PM_TIMEOUT"), 3)       # the install, the way back, the cut's dpkg --configure -a
        self.assertNotRegex(read(EVE, "l6g_update.py"), r"run\(cmd, capture_output=True, text=True, timeout=1800\)")
        # through pm_run since 12-14 (it waits for rpm's lock); the install itself still has no time limit
        src = read(EVE, "l6g_update.py")
        self.assertGreaterEqual(src.count("= pm_run(run, cmd, "), 2)                      # the install, and once more with what it needed
        for call in src.split("= pm_run(run, cmd, ")[1:]:
            self.assertRegex(call.split("\n")[0], r"\btimeout=None\b")


class InstallFlags(unittest.TestCase):
    """Item 9: apt pulled a Recommends new in a release: offline, the update failed before installing anything."""

    def test_no_recommends_in_either_updater(self):
        self.assertIn("--no-install-recommends", su.command("/v/twinax-agent_0.8.0_all.deb", "deb", lambda n: "/usr/bin/" + n))
        man = {"version": "0.5.0", "files": {"twinax-master_0.5.0_all.deb": {"role": "master", "pkg": "deb"},
                                             "twinax-agent_0.8.0_all.deb": {"role": "agent", "pkg": "deb"}}}
        cmds = up.install_commands(man, "/r", "deb", which=lambda n: "/usr/bin/" + n)
        self.assertIn("--no-install-recommends", cmds[0])


class UnknownPackaging(unittest.TestCase):
    """Item 14: a dpkg-query that timed out made the agent say "tar"; the master then offered the tar to a deb member."""

    def test_a_tool_that_does_not_answer_is_never_read_as_tar(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        su._LAST_PKG.clear()
        self.addCleanup(su._LAST_PKG.clear)
        hang = lambda cmd, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 30))
        which = lambda n: "/usr/bin/" + n
        self.assertIsNone(su.packaging(hang, which, state=d))                   # nothing known yet: none
        self.assertEqual(su.packaging(lambda c, **k: ok, which, state=d), "deb")   # an answer is kept
        self.assertEqual(su.packaging(hang, which, state=d), "deb")             # a busy moment: the last answer
        su._LAST_PKG.clear()                                                   # after a restart: from the state folder
        self.assertEqual(su.packaging(hang, which, state=d), "deb")
        with self.assertRaisesRegex(ValueError, "not known"):
            su.command("/v/twinax-agent_0.8.0_all.deb", None, which)

    def test_the_masters_probe_is_bounded_and_says_so(self):
        hang = lambda cmd, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, kw.get("timeout")))
        with self.assertRaisesRegex(up.Bad, "did not answer"):
            up.packaging(hang, lambda n: "/usr/bin/" + n)


class Offers(unittest.TestCase):
    """Item 2: once every first member was passed over, no member was ever offered the release again; a record that could
    not be written recursed on every heartbeat; two heartbeats wrote the record at once."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        d = os.path.join(self.root, "releases", "0.5.0")
        os.makedirs(d)
        with open(os.path.join(d, "manifest.json"), "w") as f:
            json.dump({"version": "0.5.0", "files": {"twinax-agent_0.8.1_all.deb": {"role": "agent", "pkg": "deb", "version": "0.8.1",
                                                                                     "size": 1, "sha256": "0" * 64}}}, f)
        self.patches = [mock.patch.object(up, "releases", lambda root=None: [{"version": "0.5.0", "dir": d,
                         "files": {"twinax-agent_0.8.1_all.deb": {"role": "agent", "pkg": "deb", "version": "0.8.1", "size": 1,
                                                                 "sha256": "0" * 64}}}]),
                        mock.patch.object(up, "state", lambda root=None: {"current": "0.5.0", "holds": []}),
                        mock.patch.object(up, "rel_dir", lambda root=None: self.root)]
        for p in self.patches:
            p.start()
        self.addCleanup(mock.patch.stopall)
        self.now = [1000.0]
        mock.patch.object(up.time, "time", lambda: self.now[0]).start()
        self.caps = {"pkg": "deb", "arch": "x86_64", "agent": "0.8.0"}

    def test_a_one_member_cluster_is_offered_the_release_again_after_its_turn(self):
        ms = [{"id": "m1", "state": "healthy", "caps": self.caps}]
        self.assertIsNotNone(up.agent_offer("m1", self.caps, self.root, ms))
        self.now[0] += up.FIRST_S + 1                                      # it was busy for 30 min: passed over...
        self.assertIsNotNone(up.agent_offer("m1", self.caps, self.root, ms))   # ...and a new round offers it again

    def test_every_member_passed_over_starts_a_new_round(self):
        ms = [{"id": m, "state": "healthy", "caps": self.caps} for m in ("m1", "m2")]
        offer = lambda mid: up.agent_offer(mid, self.caps, self.root, ms)
        self.assertIsNotNone(offer("m1"))
        self.now[0] += up.FIRST_S + 1
        self.assertIsNotNone(offer("m2"))
        self.now[0] += up.FIRST_S + 1
        self.assertIsNotNone(offer("m1"))                                  # m2 had its turn too: m1 again
        self.assertIsNone(offer("m2"))

    def test_a_record_that_cannot_be_written_never_recurses(self):
        ms = [{"id": m, "state": "healthy", "caps": self.caps} for m in ("m1", "m2", "m3")]
        with mock.patch.object(up.os, "replace", side_effect=OSError(28, "No space left on device")):
            for _ in range(3):
                self.now[0] += up.FIRST_S + 1
                up.agent_offer("m2", self.caps, self.root, ms)             # before: RecursionError here

    def test_two_heartbeats_at_once_keep_the_record_whole(self):
        ms = [{"id": f"m{i}", "state": "healthy", "caps": self.caps} for i in range(8)]
        errs = []

        def beat(mid):
            try:
                for _ in range(40):
                    up.agent_offer(mid, self.caps, self.root, ms)
            except Exception as e:                                         # noqa: BLE001
                errs.append(e)
        ts = [threading.Thread(target=beat, args=(m["id"],)) for m in ms]
        [t.start() for t in ts]
        [t.join(60) for t in ts]
        self.assertEqual(errs, [])
        rec = json.load(open(os.path.join(self.root, "agent-first.json")))
        self.assertEqual(list(rec), ["0.8.1"])
        self.assertEqual(list(rec["0.8.1"]["since"]), ["m0"])               # one first member, written once


class Notes(unittest.TestCase):
    """Item 13: a member waiting to try an install again, passed over, or too old to update itself showed nothing."""

    def test_a_retry_is_said_by_the_member(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.assertIsNone(su.retry_note(d))
        with open(os.path.join(d, su.RESULT_FILE), "w") as f:
            json.dump({"retry": "0.8.1", "tries": 2, "after": 1000 + 1200, "why": "apt-get ended with 100: lock held"}, f)
        note = su.retry_note(d, lambda: 1000.0)
        self.assertEqual(note, "agent 0.8.1 not installed here: apt-get ended with 100: lock held; tried again in 20 min")
        self.assertIn("l6g_selfupdate.retry_note(self.d, self.wall)", read(AGENT, "twinax_agent.py"))

    def test_the_update_page_names_a_too_old_or_passed_over_member(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        rel = {"version": "0.5.0", "dir": "/r/0.5.0", "files": {"twinax-agent_0.8.1_all.deb": {"role": "agent", "pkg": "deb",
                                                                 "version": "0.8.1", "size": 1, "sha256": "0" * 64}}}
        with mock.patch.object(up, "releases", lambda root=None: [rel]), \
                mock.patch.object(up, "state", lambda root=None: {"current": "0.5.0"}), \
                mock.patch.object(up, "rel_dir", lambda r=None: root):
            old = up.agent_note("m1", {"pkg": "deb", "arch": "x86_64", "agent": "0.7.20"})
            self.assertIn("Its software (0.7.20) cannot update itself", old)
            caps = {"pkg": "deb", "arch": "x86_64"}
            self.assertEqual([up.behind({**caps, "agent": v}) for v in ("0.7.20", "0.8.1", None)], [True, False, None])
            self.assertIn("apt install ./twinax-agent_0.8.1_all.deb", old)
            rpm = {**rel, "files": {"a-0.8.1.rpm": {**rel["files"]["twinax-agent_0.8.1_all.deb"], "pkg": "rpm"}}}
            with mock.patch.object(up, "releases", lambda root=None: [rpm]):     # after a power cut the first says "Nothing to do"
                note = up.agent_note("m1", {"pkg": "rpm", "arch": "x86_64", "agent": "0.7.20"})     # (Duet's round 4)
            self.assertIn("dnf install ./a-0.8.1.rpm, or, if the power went", note)
            self.assertIn("dnf reinstall ./a-0.8.1.rpm", note)
            self.assertEqual(up.agent_note("m1", {"pkg": "deb", "arch": "x86_64", "agent": "0.8.1"}), "")
            with open(os.path.join(root, "agent-first.json"), "w") as f:
                json.dump({"0.8.1": {"since": {"m2": 1}, "passed": ["m2"]}}, f)
            self.assertIn("Passed over for version 0.8.1", up.agent_note("m2", {"pkg": "deb", "arch": "x86_64", "agent": "0.8.0"}))
        self.assertIn('"note": l6g_update.agent_note(m.id, m.caps or {}, installed=getattr(core, "VERSION", None))',
                      read(EVE, "l6g_routes.py"))
        self.assertIn("{#if m.note}", read(EVE, "app", "src", "admin", "L6gUpdate.svelte"))


class ServiceUnits(unittest.TestCase):
    """Item 6: systemd executed a file under /opt (and /usr/lib) directly; where SELinux enforces it may refuse that."""

    def test_the_server_and_its_shutdown_notice_run_through_sh(self):
        self.assertRegex(read(EVE, "twinax.service"), r"(?m)^ExecStart=/bin/sh /opt/twinax/twinax-python /opt/twinax/twinax.py$")
        self.assertRegex(read(EVE, "master", "twinax-master-down.service"), r"(?m)^ExecStop=/bin/sh /usr/lib/twinax-master/twinax-master-down$")

    def test_the_server_and_the_agent_keep_their_helpers_in_their_own_role(self):
        # Fedora test master 12-06: ssh-keygen (git remote key) and ip netns exec (web gateway) were refused by SELinux
        for unit in (read(EVE, "twinax.service"), read(AGENT, "systemd", "twinax-agent.service")):
            self.assertRegex(unit, r"(?m)^SELinuxContext=-system_u:system_r:unconfined_t:s0$")


class FlattenOutlivesTheAgent(unittest.TestCase):
    """Item 7: qemu-img's progress went to a pipe the agent held; when the agent ended, qemu-img died of SIGPIPE at its
    next line, leaving a half-written copy; a copy left by an agent that ended was never cleaned."""

    def fake_qemu_img(self, d):
        return stub(d, "qemu-img", textwrap.dedent(f'''\
            #!{sys.executable}
            import sys, time
            out = sys.argv[-1]
            for i in range(1, 11):
                sys.stdout.write("    (%d.00/100%%)\\r" % (i * 10)); sys.stdout.flush(); time.sleep(0.15)
            open(out, "w").write("all of it")
            '''))

    def test_a_real_copy_ends_although_the_agent_that_started_it_was_killed(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        q, out = self.fake_qemu_img(d), os.path.join(d, "disk.part")
        agent = subprocess.Popen([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import l6e_disks; "
                                  "l6e_disks._convert([sys.argv[2], 'convert', '-p', sys.argv[3]], lambda p: print(p, flush=True))",
                                  AGENT, q, out], stdout=subprocess.PIPE, text=True)
        self.assertTrue(agent.stdout.readline().strip())                    # the copy runs and says how far it is
        agent.kill()                                                        # the agent ends (its unit leaves its children)
        agent.wait()
        for _ in range(60):
            if os.path.exists(out):
                break
            time.sleep(0.1)
        self.assertEqual(read(out), "all of it")                           # before: SIGPIPE at the next progress line

    def test_progress_and_output_while_the_agent_runs(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        seen = []
        rc, said = l6e_disks._convert([self.fake_qemu_img(d), "convert", "-p", os.path.join(d, "x.part")], seen.append, poll_s=0.05)
        self.assertEqual(rc, 0)
        self.assertTrue(seen and max(seen) >= 50, seen)

    def test_a_copy_left_by_an_ended_agent_is_stopped_and_removed_at_the_next_start(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        job = os.path.join(root, l6e_disks.JOBS_DIR, "j1")
        os.makedirs(job)
        part, kept = os.path.join(job, "disk0.qcow2.part"), os.path.join(job, "disk1.qcow2")
        open(part, "w").close()
        open(kept, "w").close()
        writer = subprocess.Popen([sys.executable, "-c", "import time, sys; time.sleep(60)", "convert", "-O", "qcow2", "src", part])
        self.addCleanup(lambda: writer.poll() is None and writer.kill())
        time.sleep(0.2)
        gone = l6e_disks.sweep_parts(root)
        self.assertEqual(gone, [part])
        self.assertEqual(writer.wait(10), -signal.SIGTERM)                 # it held the device's disk: stopped
        self.assertFalse(os.path.exists(part))
        self.assertTrue(os.path.exists(kept))                              # a finished copy waits for the master
        self.assertIn("sweep_parts(root)", read(AGENT, "l6e_disks.py"))

    def test_an_upgrade_of_the_master_never_restarts_its_agent(self):
        src = read(TOOLS, "build-master", "postinst")
        self.assertIn("TWINAX_AGENT_PORT=8492", src)
        for case, environ, want in (("already on 8492", "TWINAX_AGENT_PORT=8492", None), ("still on 8491", "PATH=/x", "restart")):
            d = tempfile.mkdtemp()
            self.addCleanup(shutil.rmtree, d, True)
            log = os.path.join(d, "calls")
            env_file = os.path.join(d, "environ")
            with open(env_file, "wb") as f:
                f.write(environ.encode() + b"\0")
            stub(d, "systemctl", f'#!/bin/sh\necho "$*" >> "{log}"\n[ "$1" = show ] && echo 4242\nexit 0\n')
            stub(d, "bash", "#!/bin/sh\nexit 0\n")                          # install.sh: not this test's
            body = src.replace('"/proc/$pid/environ"', f'"{env_file}"')
            r = subprocess.run(["sh", "-c", body, "postinst", "configure"], capture_output=True, text=True, timeout=30,
                               env={"PATH": d + ":/usr/bin:/bin"})
            self.assertEqual(r.returncode, 0, r.stderr)
            calls = read(log)
            self.assertEqual("restart twinax-agent.service" in calls, want == "restart", (case, calls))


class InstallSh(unittest.TestCase):
    """Items 10a, 11: install.sh executed twinax-python from the unpacked copy (noexec /tmp: "Permission denied") and
    deleted the app's files against a copy that had no built app."""

    def test_python_through_sh_the_app_required_and_cleaned_only_against_a_built_one(self):
        src = read(EVE, "install.sh")
        self.assertNotRegex(src, r'"\$PY"')
        self.assertIn('py() { if [ -f "$PYF" ]; then sh "$PYF" "$@"; else python3 "$@"; fi; }', src)
        self.assertIn('[ -f "$S/www/app/index.html" ] ||', src)
        self.assertLess(src.index('[ -f "$S/www/app/index.html" ] ||'), src.index("systemctl stop twinax"))   # before any stop
        self.assertIn('if [ -d "$S/www/app/assets" ]; then', src)
        self.assertIn("www/app/index.html", read(TOOLS, "build-master", "payload.sh"))

    def test_the_master_tar_installs_by_its_mode_list(self):
        src = read(TOOLS, "build-master-tar.sh")
        self.assertNotIn('cp -R "$D/files/usr/lib/twinax-master"', src)
        self.assertIn('install -D -o 0 -g 0 -m "$m" "$D/files$f"', src)
        self.assertIn("files.list", src)


class MasterPayload(unittest.TestCase):
    """Item 12: the master package took agent/bin whole: a built Dynamips went in with no source and no refusal."""

    def test_dynamips_never_in_the_master_package(self):
        src = read(TOOLS, "build-master", "payload.sh")
        for x in ("--exclude='agent/bin/*/dynamips'", "--exclude='agent/bin/*/nvram_export'", "-name dynamips -o -name nvram_export"):
            self.assertIn(x, src)


class MasterRemoval(unittest.TestCase):
    """Item 17: removing the master stopped this host's agent and left its lab devices running with nothing to stop them."""

    def test_the_devices_stop_before_the_agent(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        log = os.path.join(d, "calls")
        stub(d, "twinax-agent", f'#!/bin/sh\necho "twinax-agent $*" >> "{log}"\n')
        stub(d, "systemctl", f'#!/bin/sh\necho "systemctl $*" >> "{log}"\n')
        r = subprocess.run(["sh", os.path.join(TOOLS, "build-master", "prerm"), "remove"], capture_output=True, text=True,
                           timeout=60, env={"PATH": d + ":/usr/bin:/bin"})
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = read(log).splitlines()
        self.assertIn("twinax-agent cleanup", calls)
        self.assertLess(calls.index("twinax-agent cleanup"), calls.index("systemctl disable --now twinax-agent.service"))
        self.assertIn("stopping this host's lab devices", r.stdout)


if __name__ == "__main__":
    unittest.main()

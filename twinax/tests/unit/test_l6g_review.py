"""Brief L6g2: the fixes of the app+host review of lane L6g (12-05), one class per item: the install run that always ends
cleanly (1), stores brought down by the stores.py on disk (2), members' agent updates with a way back and one member first
(3), no downgrade through Install (4), the helper packs' links (5), the bug-report bundle's names (6), the proxy's
credentials (7), systemd required for an update (8), job logs shrunk without a hole (9) and the first boot (10)."""
import io, json, os, shutil, stat, subprocess, sys, tarfile, tempfile, time, types, unittest, unittest.mock, zipfile
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
import l6g_firstboot as fb
import l6g_helpers, l6g_logrotate, l6g_proxy, l6g_sign, l6g_update as up
import l6g_selfupdate as su
import l6g_sysinfo as si

spec = __import__("importlib.util").util.spec_from_file_location("l6g_release", os.path.join(HERE, "..", "..", "..", "tools", "l6g-release.py"))
rel = __import__("importlib.util").util.module_from_spec(spec)
spec.loader.exec_module(rel)
SK = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
PK = l6g_sign.public_of(SK)
ok = types.SimpleNamespace(returncode=0, stdout="", stderr="")


def bare(cmd):
    """A command without its leading `env NAME=value ...` (package installs run under a fixed environment)."""
    cmd = list(cmd)
    if cmd[:1] == ["env"]:
        cmd = cmd[1:]
        while cmd and "=" in cmd[0] and not cmd[0].startswith("-"):
            cmd = cmd[1:]
    return cmd


def rd(p):
    with open(p) as f:
        return f.read()


class Kept(unittest.TestCase):
    """Releases 0.5.0 and 0.6.0 kept, 0.5.0 installed through the updater."""

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.d = self.t.name
        self.root = os.path.join(self.d, "state")
        for v in ("0.5.0", "0.6.0"):
            pk = []
            for name, role in ((f"twinax-master_{v}_all.deb", "master"), ("twinax-agent_0.8.0_all.deb", "agent")):
                p = os.path.join(self.d, name)
                with open(p, "wb") as f:
                    f.write(name.encode() * 9)
                pk.append(f"{role}:deb:{p}")
            out = os.path.join(self.d, f"twinax-{v}.release")
            rel.build(SK, v, out, pk, notes=v, now=0)
            up.add(out, self.root, [PK])
        self.ran = []
        self.which = patch.object(up.shutil, "which", lambda n: "/usr/bin/" + n)
        self.which.start()
        self.addCleanup(self.which.stop)

    def current(self, cur, prev=None, census=None):
        s = up.state(self.root)
        s["current"], s["previous"] = cur, prev
        s["census"] = census or {}
        s["busy"] = {"unit": "u", "version": "x", "mode": "update", "by": "admin", "at": 1}
        up.save(s, self.root)

    def run_(self, raising=()):
        def run(cmd, **kw):
            self.ran.append(cmd)
            for word, exc in raising:
                if word in " ".join(cmd):
                    raise exc
            return types.SimpleNamespace(returncode=0 if cmd[0] != "rpm" and cmd[:2] != ["dpkg-query", "-W"] or cmd == ["dpkg-query", "-W", "twinax-master"] else 1,
                                         stdout="", stderr="")
        return run

    def ended_cleanly(self, result):
        s = up.state(self.root)
        self.assertIsNone(s["busy"])
        self.assertEqual(s["history"][-1]["result"], result)
        self.assertIn(["systemctl", "start", "twinax"], self.ran)
        self.assertIn(["systemctl", "start", "twinax"], self.ran)


class RunAlwaysEnds(Kept):
    """Item 1: whatever raises, the service starts again, the history line is written and busy is cleared."""

    def test_a_raising_down_on_the_way_back(self):
        self.current("0.5.0")
        answers = iter([False, True])
        got = up.run_install("0.6.0", "update", self.root, self.run_(), check=lambda: next(answers), census=lambda: {"c": 1},
                             down=lambda c: 1 / 0, say=lambda s: None)
        self.assertTrue(got.startswith("failed, back on 0.5.0; ITS STORED DATA COULD NOT BE BROUGHT BACK"), got)   # said in the result (M75)
        self.assertEqual(got[:21], "failed, back on 0.5.0")                  # the older code still went back in
        self.ended_cleanly(got)

    def test_a_raising_down_on_a_fallback(self):
        self.current("0.6.0", "0.5.0", {"0.6.0": {"c": 2}})
        got = up.run_install("0.5.0", "fallback", self.root, self.run_(), check=lambda: True, census=lambda: {},
                             down=lambda c: 1 / 0, say=lambda s: None)
        self.assertTrue(got.startswith("failed"), got)
        self.assertFalse([c for c in self.ran if c[0] == "apt-get"])     # nothing older went in on newer stores
        self.ended_cleanly(got)
        self.assertEqual(up.state(self.root)["current"], "0.6.0")

    def test_an_install_that_times_out_goes_back(self):
        self.current("0.5.0")
        run = self.run_(raising=(("twinax-master_0.6.0", subprocess.TimeoutExpired(["apt-get"], 1800)),))
        got = up.run_install("0.6.0", "update", self.root, run, check=lambda: True, census=lambda: {}, down=lambda c: [],
                             say=lambda s: None)
        self.assertEqual(got, "failed, back on 0.5.0")
        self.ended_cleanly(got)

    def test_every_command_raising_still_ends_cleanly(self):
        self.current("0.5.0")
        boom = OSError("no such program")
        run = self.run_(raising=(("releases/", boom), ("systemctl", boom)))   # every package install and every systemctl
        got = up.run_install("0.6.0", "update", self.root, run, check=lambda: True, census=lambda: {}, down=lambda c: [],
                             say=lambda s: None)
        self.assertTrue(got.startswith("failed"), got)
        self.ended_cleanly(got)

    def test_a_raising_census_and_a_release_not_kept(self):
        self.current("0.5.0")
        got = up.run_install("0.6.0", "update", self.root, self.run_(), check=lambda: True, census=lambda: 1 / 0,
                             down=lambda c: [], say=lambda s: None)
        self.assertTrue(got.startswith("failed"), got)
        self.ended_cleanly(got)
        self.current("0.5.0")
        got = up.run_install("9.9.9", "update", self.root, self.run_(), say=lambda s: None)
        self.ended_cleanly(got)


class DownOnDisk(Kept):
    """Item 2: the way back runs `python3 <HERE>/stores.py down --to <census>` from disk, never the cached module."""

    def test_the_way_back_runs_the_stores_py_on_disk(self):
        here = os.path.join(self.d, "code")
        os.makedirs(here)
        seen = os.path.join(self.d, "seen.json")
        with open(os.path.join(here, "stores.py"), "w") as f:
            f.write("import json, sys\n"
                    f"json.dump({{'argv': sys.argv[1:], 'census': json.load(open(sys.argv[3]))}}, open({seen!r}, 'w'))\n"
                    "print(json.dumps([{'store': 's', 'did': ['back']}]))\n")
        cached = types.ModuleType("stores")
        cached.down = lambda *a, **k: self.fail("the module loaded before the update was used")
        self.current("0.5.0")
        answers = iter([False, True])
        with patch.object(up, "HERE", here), patch.dict(sys.modules, {"stores": cached}):
            got = up.run_install("0.6.0", "update", self.root, self.run_(), check=lambda: next(answers),
                                 census=lambda: {"labs": {"format": 1}}, say=lambda s: None)
        self.assertEqual(got, "failed, back on 0.5.0")
        s = json.loads(rd(seen))
        self.assertEqual((s["argv"][0], s["argv"][1]), ("down", "--to"))
        self.assertEqual(s["census"], {"labs": {"format": 1}})
        self.assertFalse(os.path.exists(s["argv"][2]))                  # the census file is removed after

    def test_a_failing_stores_py_is_said(self):
        here = os.path.join(self.d, "code2")
        os.makedirs(here)
        with open(os.path.join(here, "stores.py"), "w") as f:
            f.write("import sys\nsys.stderr.write('format 9 unknown')\nsys.exit(3)\n")
        with self.assertRaises(up.Bad) as e:
            up._down({"x": 1}, here)
        self.assertIn("format 9 unknown", str(e.exception))


class NoDowngrade(Kept):
    """Item 4: Install refuses a release that is not newer; going back is the previous release, by Go back."""

    def test_an_older_signed_release_is_refused_by_install(self):
        self.current("0.6.0", "0.5.0")
        s = up.state(self.root)
        s["busy"] = None
        up.save(s, self.root)
        run = lambda cmd, **kw: (self.ran.append(cmd), ok)[1]
        with self.assertRaises(up.Bad) as e:
            up.start("0.5.0", "update", "admin", self.root, run, lambda n: "/bin/" + n)
        self.assertIn("older", str(e.exception))
        with self.assertRaises(up.Bad):
            up.start("0.6.0", "update", "admin", self.root, run, lambda n: "/bin/" + n)
        self.assertEqual(self.ran, [])
        self.assertEqual(up.start("0.5.0", "fallback", "admin", self.root, run, lambda n: "/bin/" + n)[:14], "twinax-update-")

    def test_never_updated_here_the_running_version_counts(self):
        s = up.state(self.root)
        s["busy"] = None
        up.save(s, self.root)
        with self.assertRaises(up.Bad):
            up.start("0.5.0", "update", "admin", self.root, lambda c, **k: ok, lambda n: "/bin/" + n, installed="0.5.1")

    def test_the_run_itself_refuses_too(self):
        self.current("0.6.0", "0.5.0")
        got = up.run_install("0.5.0", "update", self.root, self.run_(), check=lambda: True, census=lambda: {},
                             down=lambda c: [], say=lambda s: None)
        self.assertTrue(got.startswith("failed"), got)
        self.assertFalse([c for c in self.ran if c[0] in ("apt-get", "dpkg")])
        self.assertEqual(up.state(self.root)["current"], "0.6.0")


class SystemdRequired(Kept):
    """Item 8: no Popen fallback: without systemd-run (or when it fails) nothing starts and the busy mark is cleared."""

    def test_no_systemd_run_refuses_in_a_sentence(self):
        s = up.state(self.root)
        s["busy"] = None
        up.save(s, self.root)
        with patch.object(up.subprocess, "Popen", lambda *a, **k: self.fail("started outside systemd")):
            with self.assertRaises(up.Bad) as e:
                up.start("0.6.0", "update", "admin", self.root, lambda c, **k: ok, lambda n: None, installed="0.5.0")
            self.assertIn("systemd", str(e.exception))
            failing = lambda c, **k: types.SimpleNamespace(returncode=1, stdout="", stderr="Failed to start transient service")
            with self.assertRaises(up.Bad) as e:
                up.start("0.6.0", "update", "admin", self.root, failing, lambda n: "/bin/" + n, installed="0.5.0")
            self.assertIn("transient", str(e.exception))
        self.assertIsNone(up.state(self.root)["busy"])                  # the next try is not told "an update is running"

    def test_the_agent_update_needs_systemd_too(self):
        with self.assertRaises(RuntimeError):
            su.install("/v/twinax-agent_0.8.0_all.deb", "deb", "0.8.0", "0.7.20", lambda c, **k: ok, lambda n: None)
        with self.assertRaises(RuntimeError):
            su.install("/v/twinax-agent_0.8.0_all.deb", "deb", "0.8.0", "0.7.20",
                       lambda c, **k: types.SimpleNamespace(returncode=1, stdout="", stderr="no"), lambda n: "/bin/" + n)
        calls = []
        unit = su.install("/v/twinax-agent_0.8.0_all.deb", "deb", "0.8.0", "0.7.20", lambda c, **k: calls.append(c) or ok,
                          lambda n: "/bin/" + n, state="/var/lib/twinax-agent")
        self.assertEqual(calls[0][:3], ["systemd-run", "--unit", unit])
        self.assertEqual(calls[0][-6:], ["apply", "/v/twinax-agent_0.8.0_all.deb", "deb", "0.8.0", "0.7.20", "/var/lib/twinax-agent"])
        with self.assertRaises(ValueError):
            su.install("/v/twinax-agent_0.8.0_all.deb", "deb", "0.8.0; rm", "0.7.20", lambda c, **k: ok, lambda n: "/bin/" + n)


class OneMemberFirst(Kept):
    """Item 3, the master: the new agent goes to one member; the rest once that one runs it and is healthy."""

    def test_one_member_first_then_the_rest(self):
        self.current("0.6.0")
        caps = lambda agent="0.7.20": {"pkg": "deb", "arch": "x86_64", "agent": agent}
        patch.object(up, "AGENT_SELF_UPDATE", "0.7.0").start()           # the 0.8.0 floor has its own test below
        self.addCleanup(patch.stopall)
        ms = [{"id": "m1", "state": "healthy", "caps": caps()}, {"id": "m2", "state": "healthy", "caps": caps()},
              {"id": "m3", "state": "healthy", "caps": caps()}]
        offer = lambda mid: up.agent_offer(mid, next(m["caps"] for m in ms if m["id"] == mid), self.root, ms)
        self.assertEqual(offer("m1")["version"], "0.8.0")
        self.assertIsNone(offer("m2"))
        self.assertIsNone(offer("m3"))
        ms[0].update(state="unreachable", caps=caps("0.8.0"))            # it took it but does not answer: the rest wait
        self.assertIsNone(offer("m2"))
        ms[0].update(state="healthy", caps=caps("0.7.20"))               # it went back (its update failed): the rest wait
        self.assertIsNone(offer("m2"))
        up.set_hold("m1", True, self.root)                               # the admin holds it: the next member is the first
        self.assertEqual(offer("m2")["version"], "0.8.0")
        self.assertIsNone(offer("m3"))
        up.set_hold("m1", False, self.root)
        ms[0].update(state="healthy", caps=caps("0.8.0"))                # runs it and answers: every member may take it
        self.assertEqual(offer("m2")["version"], "0.8.0")
        self.assertEqual(offer("m3")["version"], "0.8.0")
        self.assertIsNone(offer("m1"))


class FirstMemberPassedOver(Kept):
    """Full review 12-06, A3 and A20: the first member that does not run the new agent within FIRST_S is passed over (its
    update failed and went back): one bad member never holds every other back. An agent before 0.8.0 is never offered."""

    def test_a_failed_first_member_is_passed_over_after_its_time(self):
        self.current("0.6.0")
        caps = lambda agent="0.8.0~rc": {"pkg": "deb", "arch": "x86_64", "agent": agent}
        patch.object(up, "AGENT_SELF_UPDATE", "0.7.0").start()
        self.addCleanup(patch.stopall)
        ms = [{"id": "m1", "state": "healthy", "caps": caps()}, {"id": "m2", "state": "healthy", "caps": caps()}]
        offer = lambda mid: up.agent_offer(mid, next(m["caps"] for m in ms if m["id"] == mid), self.root, ms)
        now = [1000.0]
        patch.object(up.time, "time", lambda: now[0]).start()
        self.assertIsNotNone(offer("m1"))
        self.assertIsNone(offer("m2"))
        now[0] += up.FIRST_S + 1                                         # m1 went back: still not on the new agent
        self.assertIsNotNone(offer("m2"))
        self.assertIsNone(offer("m1"))

    def test_no_offer_to_an_agent_before_0_8_0(self):
        self.current("0.6.0")
        caps = {"pkg": "deb", "arch": "x86_64", "agent": "0.7.20"}
        self.assertIsNone(up.agent_offer("m1", caps, self.root, [{"id": "m1", "state": "healthy", "caps": caps}]))
        self.assertIsNone(up.agent_offer("m1", {**caps, "agent": ""}, self.root))


class AgentWayBack(unittest.TestCase):
    """Item 3, the member: install, wait for twinax-agent active plus one good heartbeat, else put the previous agent back."""

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.d = self.t.name
        self.state = os.path.join(self.d, "state")
        os.makedirs(self.state)
        self.pkg = os.path.join(self.d, "twinax-agent_0.8.0_all.deb")
        with open(self.pkg, "wb") as f:
            f.write(b"new agent")
        self.now = [1000.0]
        self.ran = []

    def clock(self):
        return self.now[0]

    def sleep(self, s):
        self.now[0] += s

    def run_(self, comes_up=True, install_rc=0, on_install=None, back_up=True, master_away=False):
        def run(cmd, **kw):
            self.ran.append(cmd)
            cmd = bare(cmd)
            went_back = any(self.pkg not in c and bare(c)[:2] == ["apt-get", "install"] for c in self.ran) or \
                ["systemctl", "daemon-reload"] in [bare(c) for c in self.ran]
            if cmd == ["systemctl", "restart", "twinax-agent"] and went_back and back_up:
                su.heartbeat_ok("0.7.20", self.state, lambda: self.now[0])     # the agent it went back to runs and answers
            if cmd[:2] == ["apt-get", "install"]:
                if on_install and self.pkg in cmd:
                    on_install()
                return types.SimpleNamespace(returncode=install_rc if self.pkg in cmd else 0, stdout="", stderr="dpkg error")
            if cmd == ["systemctl", "restart", "twinax-agent"] and comes_up and not went_back:
                su.heartbeat_ok("0.8.0", self.state, lambda: self.now[0])
            if cmd[:2] == ["systemctl", "is-active"]:          # an agent put back that does not come up is not running
                up = "failed" if went_back and not back_up and not master_away else "active"
                return types.SimpleNamespace(returncode=0, stdout=up + "\n", stderr="")
            return ok
        return run

    def apply(self, run, files=None):
        return su.apply(self.pkg, "deb", "0.8.0", "0.7.20", self.state, run, lambda n: "/usr/bin/" + n, self.sleep, self.clock,
                        self.clock, root="/", files=files, say=lambda s: None)      # the copy holds this test's own files only

    def keep(self, version="0.7.20"):
        k = os.path.join(self.state, su.KEEP_DIR)
        os.makedirs(k, exist_ok=True)
        with open(os.path.join(k, f"twinax-agent_{version}_all.deb"), "wb") as f:
            f.write(b"old agent")
        with open(os.path.join(k, "keep.json"), "w") as f:
            json.dump({"version": version, "file": f"twinax-agent_{version}_all.deb", "kind": "deb"}, f)
        return os.path.join(k, f"twinax-agent_{version}_all.deb")

    def test_back_on_the_old_agent_is_written_only_once_it_runs_and_answers(self):
        """Audit 12-08, M103: "back on 0.7.20" was written before the way back went in and never checked."""
        self.keep()
        self.assertEqual(self.apply(self.run_(comes_up=False)), 1)      # the old agent comes up after its package went back in
        with open(os.path.join(self.state, su.RESULT_FILE)) as f:
            r = json.load(f)
        self.assertEqual((r["failed"], r["back_on"]), ("0.8.0", "0.7.20"))
        self.assertNotIn("going_back", r)

    def test_a_master_that_answers_neither_agent_is_away_and_the_update_is_tried_again(self):
        """Audit 12-13, E1b-07: the new agent ran, its master was away (a restart, the network): the version was marked
        "failed" for good. Both agents run and neither is answered: tried again later; the old one runs meanwhile."""
        self.keep()
        self.assertEqual(self.apply(self.run_(comes_up=False, back_up=False, master_away=True)), 1)
        self.assertIsNone(su.failed_version(self.state))
        with open(os.path.join(self.state, su.RESULT_FILE)) as f:
            r = json.load(f)
        self.assertEqual((r["retry"], r["tries"], r["back_on"]), ("0.8.0", 1, "0.7.20"))
        self.assertIn("answered neither", r["why"])

    def test_a_beat_of_the_new_version_counts_whatever_the_wall_clock_says(self):
        """Audit 12-13, E1b-07: a beat written at a wall time before the install began (the clock stepped back) was not
        the new agent's: a working agent was put back and marked failed."""
        def beat_from_the_past(cmd, **kw):
            if bare(cmd) == ["systemctl", "restart", "twinax-agent"]:
                su.heartbeat_ok("0.8.0", self.state, lambda: self.now[0] - 3600)
            return inner(cmd, **kw)
        inner = self.run_(comes_up=False)
        self.keep()
        self.assertEqual(self.apply(beat_from_the_past), 0)

    def test_a_way_back_that_does_not_come_up_is_never_called_back_on(self):
        self.keep()
        said = []
        got = su.apply(self.pkg, "deb", "0.8.0", "0.7.20", self.state, self.run_(comes_up=False, back_up=False), lambda n: "/usr/bin/" + n,
                       self.sleep, self.clock, self.clock, root="/", files=None, say=said.append)
        self.assertEqual(got, 1)
        with open(os.path.join(self.state, su.RESULT_FILE)) as f:
            r = json.load(f)
        self.assertEqual((r["failed"], r["back_failed"]), ("0.8.0", "0.7.20"))
        self.assertNotIn("back_on", r)
        self.assertIn("did not run and answer", r["back_why"])
        self.assertTrue(any("GOING BACK TO AGENT 0.7.20 FAILED" in t for t in said))

    def test_the_first_heartbeats_mark_says_whether_it_was_written(self):
        """Audit 12-08, M107: a failed write was the agent's only try; the updater then put a working agent back."""
        self.assertTrue(su.heartbeat_ok("0.8.0", self.state))
        self.assertFalse(su.heartbeat_ok("0.8.0", os.path.join(self.state, "not-there")))

    def test_a_healthy_new_agent_is_kept_as_the_next_way_back(self):
        self.keep()
        self.assertEqual(self.apply(self.run_()), 0)
        k = os.path.join(self.state, su.KEEP_DIR)
        self.assertEqual(sorted(os.listdir(k)), ["keep.json", "twinax-agent_0.8.0_all.deb"])
        self.assertIsNone(su.failed_version(self.state))

    def test_the_postinsts_restart_is_the_only_one(self):
        """Review of the fixes 12-06, A8: postinst restarts the agent on the new files; apply restarted it again seconds
        later, cutting what the new agent had begun (a device start)."""
        self.keep()
        inv = ["first"]

        def run(cmd, **kw):
            self.ran.append(cmd)
            c = bare(cmd)
            if c[:2] == ["apt-get", "install"] and self.pkg in c:
                inv[0] = "second"                                         # the package's postinst restarted the agent
                su.heartbeat_ok("0.8.0", self.state, lambda: self.now[0])
                return ok
            if c[:3] == ["systemctl", "show", "-p"]:
                return types.SimpleNamespace(returncode=0, stdout=inv[0] + "\n", stderr="")
            if c[:2] == ["systemctl", "is-active"]:
                return types.SimpleNamespace(returncode=0, stdout="active\n", stderr="")
            return ok
        self.assertEqual(self.apply(run), 0)
        self.assertNotIn(["systemctl", "restart", "twinax-agent"], self.ran)
        self.ran.clear()
        self.keep()                                                       # the same starting point again
        inv[0] = "same"                                                   # an install whose scripts did not restart it

        def run2(cmd, **kw):
            c = bare(cmd)
            if c[:2] == ["apt-get", "install"] and self.pkg in c:
                self.ran.append(cmd)
                return ok
            if c == ["systemctl", "restart", "twinax-agent"]:
                self.ran.append(cmd)
                su.heartbeat_ok("0.8.0", self.state, lambda: self.now[0])
            return run(cmd, **kw)
        self.assertEqual(self.apply(run2), 0)
        self.assertIn(["systemctl", "restart", "twinax-agent"], self.ran)    # then apply restarts it, once

    def test_a_damaged_retry_record_still_puts_the_agent_back(self):
        """Review of the fixes 12-06, A15: `tries` that is not a number raised in retry(), before the way back."""
        code = os.path.join(self.d, "usr/lib/twinax-agent/twinax_agent.py")
        os.makedirs(os.path.dirname(code))
        with open(code, "w") as f:
            f.write("VERSION = '0.7.20'\n")
        with open(os.path.join(self.state, su.RESULT_FILE), "w") as f:
            json.dump({"retry": "0.8.0", "tries": "many"}, f)

        def half_written():
            with open(code, "w") as f:
                f.write("VERSION = '0.8.0'  # half\n")
        self.assertEqual(self.apply(self.run_(install_rc=1, on_install=half_written), files=[code]), 1)
        self.assertEqual(rd(code), "VERSION = '0.7.20'\n")
        self.assertEqual(su.retry_wait("0.8.0", self.state, lambda: self.now[0]), su.RETRY_S)   # counted as a first try

    def test_no_heartbeat_puts_the_kept_package_back(self):
        old = self.keep()
        self.assertEqual(self.apply(self.run_(comes_up=False)), 1)
        self.assertIn(su.command(old, "deb", lambda n: "/usr/bin/" + n), self.ran)
        after = self.ran[self.ran.index(su.command(old, "deb", lambda n: "/usr/bin/" + n)):]
        self.assertEqual(after.count(["systemctl", "restart", "twinax-agent"]), 1)       # one restart, then only looks (M103)
        self.assertEqual(su.failed_version(self.state), "0.8.0")
        self.assertGreaterEqual(self.now[0] - 1000.0, su.HEALTH_S)

    def test_a_failed_install_without_a_kept_package_restores_the_agents_files(self):
        code = os.path.join(self.d, "usr/lib/twinax-agent/twinax_agent.py")
        os.makedirs(os.path.dirname(code))
        with open(code, "w") as f:
            f.write("VERSION = '0.7.20'\n")

        def half_written():
            with open(code, "w") as f:
                f.write("VERSION = '0.8.0'  # half of a broken install\n")
        self.assertEqual(self.apply(self.run_(install_rc=1, on_install=half_written), files=[code]), 1)
        self.assertEqual(rd(code), "VERSION = '0.7.20'\n")
        self.assertIn(["systemctl", "daemon-reload"], self.ran)
        # an install that failed is tried again later, never refused for ever (full review 12-06, A3)
        self.assertIsNone(su.failed_version(self.state))
        self.assertEqual(su.retry_wait("0.8.0", self.state, lambda: self.now[0]), su.RETRY_S)

    def test_the_way_back_replaces_a_running_program_and_changes_nothing_when_it_cannot_finish(self):
        """Seventh review 12-06: the way back wrote into the files in place: a running program (the console recorder
        outlives the agent) stopped it with "Text file busy", half restored."""
        prog = os.path.join(self.d, "usr/lib/twinax-agent/bin/x86_64/twinax-console")
        code = os.path.join(self.d, "usr/lib/twinax-agent/twinax_agent.py")
        os.makedirs(os.path.dirname(prog))
        shutil.copy(shutil.which("sleep"), prog)
        with open(code, "w") as f:
            f.write("VERSION = '0.7.20'\n")
        snap = su.way_back("tar", "0.7.20", os.path.join(self.state, "k"), files=[prog, code])[1]
        old = open(prog, "rb").read()
        os.unlink(prog)
        with open(prog, "wb") as f:                                    # the new version's program, running
            f.write(old + b"\0new")
        os.chmod(prog, 0o755)
        with open(code, "w") as f:
            f.write("VERSION = '0.8.0'\n")
        busy = subprocess.Popen([prog, "60"])
        self.addCleanup(busy.wait)
        self.addCleanup(busy.kill)
        su._restore(snap, "/")
        self.assertEqual((open(prog, "rb").read(), rd(code)), (old, "VERSION = '0.7.20'\n"))
        # a way back that cannot finish (a file where a folder must go) changes no file
        with open(code, "w") as f:
            f.write("VERSION = '0.8.0'\n")
        bad = os.path.join(self.state, "bad.tar")
        with tarfile.open(bad, "w") as tf:
            tf.add(code, arcname=code.lstrip("/"))
            info = tarfile.TarInfo(prog.lstrip("/") + "/inside")
            tf.addfile(info, io.BytesIO(b""))
        with self.assertRaises(OSError):
            su._restore(bad, "/")
        self.assertEqual(rd(code), "VERSION = '0.8.0'\n")
        self.assertEqual([n for n in os.listdir(os.path.dirname(code)) if n.startswith(".twinax-back.")], [])

    def test_an_install_that_times_out_also_goes_back(self):
        old = self.keep()

        ver = ["0.7.20"]

        def run(cmd, **kw):
            self.ran.append(cmd)
            if bare(cmd)[:2] == ["apt-get", "install"] and self.pkg in cmd:
                ver[0] = "0.8.0 half-configured"                       # dpkg had begun: the package database changed
                raise subprocess.TimeoutExpired(cmd, 1500)
            if cmd[:2] == ["dpkg-query", "-W"]:
                return types.SimpleNamespace(returncode=0, stdout=ver[0], stderr="")
            return ok
        self.assertEqual(self.apply(run), 1)
        self.assertIn(su.command(old, "deb", lambda n: "/usr/bin/" + n), self.ran)

    def test_an_install_that_changed_nothing_leaves_the_agent_running_and_is_tried_again_later(self):
        """Full review 12-06, A3: a failed install (apt refused, a held lock) blacklisted the version for ever and went back
        over an agent it had not touched. Now: no way back, no restart, a start of the unit (a no-op when it runs), and a
        retry after 10 min, then 20, 40 ..."""
        old = self.keep()
        for n in (1, 2, 3):
            self.ran.clear()
            self.assertEqual(self.apply(self.run_(install_rc=100)), 1)
            self.assertNotIn(su.command(old, "deb", lambda n: "/usr/bin/" + n), self.ran)
            self.assertNotIn(["systemctl", "restart", "twinax-agent"], self.ran)
            self.assertEqual(self.ran[-1], ["systemctl", "start", "twinax-agent"])
            self.assertIsNone(su.failed_version(self.state))
            self.assertEqual(su.retry_wait("0.8.0", self.state, lambda: self.now[0]), su.RETRY_S * 2 ** (n - 1))
        self.assertEqual(su.retry_wait("0.9.0", self.state, lambda: self.now[0]), 0)        # another version: at once

    def test_the_failed_mark_is_written_before_the_way_back(self):
        """A7: a way back cut half-way (power, a kill) still leaves the version marked."""
        old = self.keep()
        seen = []
        inner = self.run_(comes_up=False)

        def run(cmd, **kw):
            if cmd == su.command(old, "deb", lambda n: "/usr/bin/" + n):
                seen.append(su.failed_version(self.state))
            return inner(cmd, **kw)
        self.assertEqual(self.apply(run), 1)
        self.assertEqual(seen, ["0.8.0"])

    def test_one_update_at_a_time(self):
        """A7: a second apply while one runs does nothing and marks nothing."""
        import fcntl
        self.keep()
        with open(os.path.join(self.state, su.LOCK_FILE), "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(self.apply(self.run_()), 1)
        self.assertEqual(self.ran, [])
        self.assertFalse(os.path.exists(os.path.join(self.state, su.RESULT_FILE)))

    def test_selinux_labels_not_in_force_fail_the_health_check(self):
        """A19: twinax-selinux check is part of the health check."""
        old = self.keep()
        sel = os.path.join(self.d, "usr/lib/twinax-agent/twinax-selinux")
        os.makedirs(os.path.dirname(sel))
        open(sel, "w").close()
        inner = self.run_()

        def run(cmd, **kw):
            if cmd == ["sh", sel, "check"]:
                self.ran.append(cmd)
                return types.SimpleNamespace(returncode=1, stdout="", stderr="not labelled")
            return inner(cmd, **kw)
        got = su.apply(self.pkg, "deb", "0.8.0", "0.7.20", self.state, run, lambda n: "/usr/bin/" + n, self.sleep, self.clock,
                       self.clock, root=self.d, files=None, say=lambda s: None)
        self.assertEqual(got, 1)
        self.assertEqual(su.failed_version(self.state), "0.8.0")
        self.assertIn(su.command(old, "deb", lambda n: "/usr/bin/" + n), self.ran)

    def test_a_files_way_back_removes_what_the_failed_version_added_and_relabels(self):
        """A6: the way back by files left the new version's own files and the temporary names' SELinux labels."""
        lib = os.path.join(self.d, "usr/lib/twinax-agent")
        os.makedirs(lib)
        code, added, sel = (os.path.join(lib, n) for n in ("twinax_agent.py", "only_new.py", "twinax-selinux"))
        with open(code, "w") as f:
            f.write("VERSION = '0.7.20'\n")
        open(sel, "w").close()
        lst = os.path.join(self.d, "files.list")
        with open(lst, "w") as f:
            f.write(f"644\t{code}\n755\t{sel}\n")
        prerm = os.path.join(self.d, "prerm")                            # the list and the removal scripts beside it are
        with open(prerm, "w") as f:                                      # the install's too (review of the fixes, A5)
            f.write("old prerm\n")
        patch.object(su, "TAR_LIST", lst).start()
        patch.object(su, "SELINUX", sel).start()
        self.addCleanup(patch.stopall)

        def run(cmd, **kw):
            self.ran.append(cmd)
            if cmd[:1] == ["sh"] and "./install.sh" in cmd[2]:
                with open(code, "w") as f:
                    f.write("VERSION = '0.8.0'\n")
                open(added, "w").close()
                with open(lst, "a") as f:
                    f.write(f"644\t{added}\n")
                with open(prerm, "w") as f:
                    f.write("new prerm\n")
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            if cmd[:2] == ["systemctl", "is-active"]:
                return types.SimpleNamespace(returncode=0, stdout="active\n", stderr="")
            return ok
        tar = os.path.join(self.d, "twinax-agent-0.8.0.tar")
        open(tar, "w").close()
        got = su.apply(tar, "tar", "0.8.0", "0.7.20", self.state, run, lambda n: "/usr/bin/" + n, self.sleep, self.clock,
                       self.clock, root="/", files=None, say=lambda s: None)
        self.assertEqual(got, 1)                                         # no heartbeat of 0.8.0: back
        self.assertEqual(rd(code), "VERSION = '0.7.20'\n")
        self.assertFalse(os.path.exists(added))
        self.assertIn(["sh", sel, "install"], self.ran)
        self.assertEqual(rd(lst), f"644\t{code}\n755\t{sel}\n")      # the list names what is there again
        self.assertEqual(rd(prerm), "old prerm\n")                      # and the old version's removal runs

    def test_the_package_must_match_the_sha256_its_master_named(self):
        """Item 23: a cached package of the same name but other bytes is removed and the update refused."""
        import hashlib
        good = hashlib.sha256(b"new agent").hexdigest()
        su.check_sha256(self.pkg, good)
        open(self.pkg + ".sha256", "w").close()
        with self.assertRaises(ValueError):
            su.check_sha256(self.pkg, "0" * 64)
        self.assertFalse(os.path.exists(self.pkg) or os.path.exists(self.pkg + ".sha256"))
        with self.assertRaises(ValueError):
            su.check_sha256(self.pkg, None)

    def test_no_way_back_means_nothing_is_installed(self):
        self.assertEqual(self.apply(self.run_(), files=[]), 1)
        self.assertFalse([c for c in self.ran if c[:2] == ["apt-get", "install"]])
        with open(os.path.join(self.state, su.RESULT_FILE)) as f:
            self.assertIn("no way back", json.load(f)["why"])

    def test_packaging_is_bounded_and_a_hung_tool_counts_as_unknown(self):
        """Full review 12-06, B20: dpkg-query and rpm ran without a time limit in the capabilities probe."""
        seen = []

        def run(cmd, **kw):
            seen.append(kw.get("timeout"))
            if cmd[0] == "dpkg-query":
                raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
            return types.SimpleNamespace(returncode=0 if cmd == ["rpm", "-q", "twinax-agent"] else 1)
        # a dpkg-query that does not answer is never read as "not a deb" (review of the fixes 12-06, A14): no answer known
        su._LAST_PKG.clear()
        self.addCleanup(su._LAST_PKG.clear)
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(su.packaging(run, lambda n: "/usr/bin/" + n, state=d))
        self.assertTrue(seen and all(t == 30 for t in seen), seen)
        self.assertEqual(su.packaging(lambda c, **k: types.SimpleNamespace(returncode=0 if c == ["rpm", "-q", "twinax-agent"] else 1),
                                      lambda n: "/usr/bin/" + n if n == "rpm" else None, state=self.state), "rpm")

    def test_an_update_cut_in_the_package_tool_is_installed_again_once_at_the_next_start(self):
        """LF-13 follow-up: a power cut in rpm/dpkg left twinax-agent half done on a member; nothing mended it."""
        self.keep()
        busy, at_cut = os.path.join(self.state, su.BUSY_FILE), []
        self.apply(self.run_(on_install=lambda: at_cut.append(rd(busy))))   # the disk as the power cut leaves it,
        with open(busy, "w") as f:                                          # inside the package tool (no finally runs)
            f.write(at_cut[0])
        half = lambda cmd, **kw: types.SimpleNamespace(returncode=0, stderr="", stdout={
            "dpkg-query": "iU", "dpkg": "twinax-agent is half configured"}.get(bare(cmd)[0], ""))
        started, ran = [], []
        run = lambda cmd, **kw: (ran.append(bare(cmd)), half(cmd))[1]
        got = su.settle_cut(self.state, run, lambda n: "/usr/bin/" + n, start=lambda *a, **k: started.append(a) or "u1",
                            say=lambda s: None)
        self.assertEqual(got, "again")
        self.assertEqual(started[0][:4], (self.pkg, "deb", "0.8.0", "0.7.20"))
        self.assertFalse([c for c in ran if "--configure" in c])           # it restarts the agent: it ended this repair (E-09)
        self.keep()
        self.ran.clear()                                                    # the update's own unit does it, before apt
        inner = self.run_()
        su.apply(self.pkg, "deb", "0.8.0", "0.7.20", self.state, lambda cmd, **kw: types.SimpleNamespace(returncode=0, stdout="half", stderr="")
                 if bare(cmd) == ["dpkg", "--audit"] else inner(cmd, **kw), lambda n: "/usr/bin/" + n, self.sleep, self.clock, self.clock, say=lambda s: None)
        flat = [" ".join(bare(c)) for c in self.ran]
        self.assertLess(next(i for i, c in enumerate(flat) if "--configure -a" in c), next(i for i, c in enumerate(flat) if c.startswith("apt-get install")))
        with open(busy, "w") as f:
            json.dump({**json.loads(at_cut[0]), "by": su.REPAIR_BY}, f)
        # the start again is cut in turn: said, never a third install
        with open(busy) as f:
            self.assertEqual(json.load(f)["by"], su.REPAIR_BY)
        started.clear()
        self.assertEqual(su.settle_cut(self.state, half, lambda n: "/usr/bin/" + n, start=lambda *a, **k: started.append(a),
                                       say=lambda s: None), "said")
        self.assertEqual(started, [])
        self.assertFalse(os.path.exists(busy))

    def test_the_files_kept_before_a_cut_are_the_way_back_after_it(self):
        """Final audit E-10: the install started again after the cut kept the new version's files as the way back."""
        code, keep = os.path.join(self.d, "agent.py"), os.path.join(self.state, su.KEEP_DIR)
        put = lambda text: open(code, "w").write(text)
        kept = lambda: tarfile.open(os.path.join(keep, "snapshot.tar")).extractfile(code.lstrip("/")).read().decode()
        put("0.7.20")
        su.way_back("deb", "0.7.20", keep, files=[code])
        put("0.8.0 half")
        su.way_back("deb", "0.7.20", keep, files=[code], again=True)
        self.assertEqual(kept(), "0.7.20")
        su.way_back("deb", "0.8.0", keep, files=[code], again=True)            # kept for another version: no way back to this one
        self.assertEqual(kept(), "0.8.0 half")
        put("0.8.0")
        su.way_back("deb", "0.8.0", keep, files=[code])                        # an update of its own keeps what runs now
        self.assertEqual(kept(), "0.8.0")

    def test_a_cut_in_the_way_back_mends_toward_the_running_version_never_the_failed_one(self):
        """Review ar19, item 2: the mark still named the failed 0.8.0 while the way back installed 0.7.20; a cut there
        installed 0.8.0 again at the next start."""
        kept = self.keep()
        busy, at_cut = os.path.join(self.state, su.BUSY_FILE), []
        inner = self.run_(comes_up=False)

        def run(cmd, **kw):
            if bare(cmd)[:2] == ["apt-get", "install"] and kept in cmd:
                at_cut.append(rd(busy))                                      # the disk as a cut in the way back leaves it
            return inner(cmd, **kw)
        self.assertEqual(self.apply(run), 1)
        with open(busy, "w") as f:
            f.write(at_cut[0])
        half = lambda cmd, **kw: types.SimpleNamespace(returncode=0, stderr="", stdout={
            "dpkg-query": "iU", "dpkg": "twinax-agent is half configured"}.get(bare(cmd)[0], ""))
        started = []
        self.assertEqual(su.settle_cut(self.state, half, lambda n: "/usr/bin/" + n,
                                       start=lambda *a, **k: started.append(a) or "u1", say=lambda s: None), "again")
        self.assertEqual(started[0][:3], (kept, "deb", "0.7.20"))
        # re-audit 12-14, E1-N9: that repair is an install of the version that runs here: its success forgot that 0.8.0 had
        # failed, and the machine took 0.8.0 and went back once more
        self.ran.clear()

        def up_again(cmd, **kw):
            if bare(cmd) == ["systemctl", "restart", "twinax-agent"]:
                su.heartbeat_ok("0.7.20", self.state, lambda: self.now[0])
            return types.SimpleNamespace(returncode=0, stdout="active\n" if bare(cmd)[:2] == ["systemctl", "is-active"] else "", stderr="")
        self.assertEqual(su.apply(kept, "deb", "0.7.20", "0.7.20", self.state, up_again, lambda n: "/usr/bin/" + n, self.sleep,
                                  self.clock, self.clock, root="/", files=None, say=lambda s: None), 0)
        self.assertEqual(su.failed_version(self.state), "0.8.0")
        r = su._result(self.state)
        self.assertEqual((r["back_on"], "going_back" in r), ("0.7.20", False))
        # a cut after the failure was written and before the way back's mark: the failed version is never installed again
        with open(busy, "w") as f:
            json.dump({"version": "0.8.0", "path": self.pkg, "kind": "deb", "current": "0.7.20", "by": ""}, f)
        started.clear()
        self.assertEqual(su.settle_cut(self.state, half, lambda n: "/usr/bin/" + n, start=lambda *a, **k: started.append(a),
                                       say=lambda s: None), "said")
        self.assertEqual(started, [])

    def test_a_cut_that_left_the_agent_whole_only_drops_its_mark_and_a_running_update_keeps_it(self):
        with open(os.path.join(self.state, su.BUSY_FILE), "w") as f:
            json.dump({"version": "0.8.0", "path": self.pkg, "kind": "deb", "current": "0.7.20", "by": ""}, f)
        import fcntl
        with open(os.path.join(self.state, su.LOCK_FILE), "a") as lock:     # an update runs: its own end clears it
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIsNone(su.settle_cut(self.state, lambda *a, **k: None, start=lambda *a, **k: self.fail("started")))
        whole = lambda cmd, **kw: types.SimpleNamespace(returncode=0, stderr="", stdout="ii" if bare(cmd)[0] == "dpkg-query" else "")
        self.assertEqual(su.settle_cut(self.state, whole, start=lambda *a, **k: self.fail("started"), say=lambda s: None), "said")
        self.assertFalse(os.path.exists(os.path.join(self.state, su.BUSY_FILE)))
        self.keep()
        self.assertEqual(self.apply(self.run_()), 0)                          # a run that ends leaves no mark
        self.assertFalse(os.path.exists(os.path.join(self.state, su.BUSY_FILE)))

    def test_the_agent_unit_never_kills_the_work_it_started(self):
        """B2: a restart of the agent killed qemu-nbd in the middle of a disk edit (it ran in the agent's cgroup)."""
        unit = rd(os.path.join(HERE, "..", "..", "agent", "systemd", "twinax-agent.service"))
        self.assertRegex(unit, r"(?m)^KillMode=process$")

    def test_the_owned_file_list_comes_from_the_package_tool(self):
        real = os.path.join(self.d, "f.py")
        open(real, "w").close()
        run = lambda cmd, **kw: types.SimpleNamespace(returncode=0 if cmd == ["dpkg-query", "-L", "twinax-agent"] else 1,
                                                      stdout=f"/.\n/usr\n{real}\n/../etc/shadow\nrelative\n", stderr="")
        self.assertEqual(su._owned_files("deb", run, lambda n: "/bin/" + n), [real])


class HelperLinks(unittest.TestCase):
    """Item 5: no host starting with "-", no control characters, capture links only to the pack's own server."""

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.d = self.t.name
        b = os.path.join(self.d, "bin")
        os.makedirs(b)
        for tool in ("sh", "sed", "grep", "dirname", "tr"):
            os.symlink(shutil.which(tool), os.path.join(b, tool))
        for n in ("xterm", "telnet", "vncviewer", "xfreerdp", "remote-viewer", "wireshark", "curl", "notify-send", "putty"):
            with open(os.path.join(b, n), "w") as f:
                f.write(f'#!/bin/sh\necho "{n} $*" >> "{self.d}/calls"\n')
            os.chmod(os.path.join(b, n), 0o755)
        self.bin = b

    def run_link(self, link, server="lab.example:8080"):
        z = zipfile.ZipFile(io.BytesIO(l6g_helpers.pack("linux", server)))
        z.extractall(self.d)
        calls = os.path.join(self.d, "calls")
        if os.path.exists(calls):
            os.unlink(calls)
        p = subprocess.run(["sh", os.path.join(self.d, "twinax-helper", "twinax-helper"), link], env={"PATH": self.bin, "HOME": self.d},
                           capture_output=True, text=True, timeout=20)
        end = time.time() + (5 if link.startswith("capture") and p.returncode == 0 else 0.2)      # the capture pipe runs in the background
        while time.time() < end and not (os.path.exists(calls) and "curl" in rd(calls)):
            time.sleep(0.02)
        got = rd(calls).splitlines() if os.path.exists(calls) else []
        return p.returncode, [c for c in got if not c.startswith("notify-send")]

    def test_a_host_never_starts_with_a_dash(self):
        for link in ("telnet://-cleanup:23", "telnet://-e/bin/sh:23", "vnc://-via:5900", "spice://--spice-debug:5901",
                     "rdp://full%20address=s:-x:3389", "capture://-o:8080/abcdefghijklmnop1234"):
            rc, calls = self.run_link(link)
            self.assertEqual((rc, calls), (1, []), link)
        self.assertEqual(self.run_link("telnet://lab-1.example:23")[1], ["putty -telnet lab-1.example -P 23"])

    def test_a_newline_or_control_character_refuses_the_link(self):
        for link in ("telnet://a:23\nb", "telnet://x;id\ntelnet://a:23", "capture://lab.example:8080/abcdefghijklmnop1234\nx",
                     "telnet://a\t:23", "vnc://a:5900\r", "telnet://a\x1b:23"):
            rc, calls = self.run_link(link)
            self.assertEqual((rc, calls), (1, []), repr(link))

    def test_capture_goes_only_to_the_server_the_pack_came_from(self):
        t = "abcdefghijklmnop1234"
        rc, calls = self.run_link(f"capture://LAB.example:8080/{t}")
        self.assertEqual(rc, 0)
        self.assertIn(f"curl -s -N http://LAB.example:8080/api/twinax/l6g/capture/stream?t={t}", calls)
        for link in (f"capture://evil.example:8080/{t}", f"capture://lab.example:9999/{t}", f"capture://lab.example/{t}"):
            self.assertEqual(self.run_link(link), (1, []), link)
        self.assertEqual(self.run_link(f"capture://lab.example:8080/{t}", server=None), (1, []))   # no server in the pack

    def test_the_pack_names_only_a_sane_server(self):
        for bad in ("-x", "a'b:80", "a b", "lab.example:8080\n", "$(id)", "lab;rm"):
            for os_name in ("linux", "windows"):
                with self.assertRaises(ValueError, msg=bad):
                    l6g_helpers.pack(os_name, bad)
        w = zipfile.ZipFile(io.BytesIO(l6g_helpers.pack("windows", "[2001:db8::1]:8443"))).read("twinax-helper/twinax-helper.ps1").decode()
        self.assertIn("$Server = '[2001:db8::1]:8443'", w)

    def test_the_windows_handler_has_the_same_rules(self):
        import re
        ps = zipfile.ZipFile(io.BytesIO(l6g_helpers.pack("windows", "lab.example:8080"))).read("twinax-helper/twinax-helper.ps1").decode()
        guard = ps.index("if ($Link -match '[\\x00-\\x1F\\x7F]')")
        self.assertLess(guard, ps.index("$scheme = $Matches[1]"))
        self.assertLess(ps.index("if ($rest -match '[\\x00-\\x1F\\x7F]')"), ps.index('if ($scheme -eq "capture")'))
        self.assertIn('-ne $Server) { Fail', ps)
        pats = re.findall(r"\$rest -notmatch '([^']+)'", ps)
        self.assertEqual(len(pats), 2)
        for p in pats:
            rx = re.compile(p.replace("\\z", "\\Z"))
            self.assertFalse(rx.match("-cleanup:23"))
            self.assertFalse(rx.match("-o:8080/abcdefghijklmnop1234"))
            self.assertFalse(rx.match("a:23\n"))
        self.assertTrue(re.compile(pats[1].replace("\\z", "\\Z")).match("lab.example:23"))

    def test_the_route_builds_the_pack_for_the_address_it_was_reached_by(self):
        with patch("os.makedirs"):
            import core
        import l6g_routes as R
        h = types.SimpleNamespace(headers={"Host": "server-1:8080"}, sent=None)
        h.reply = lambda code, obj=None, raw=None, ctype=None, extra=None: setattr(h, "sent", raw)
        R.r_helpers(core.Ctx({"username": "u1", "role": "user", "tenant": 0}, "c", {"os": "linux"}, {}, h))
        self.assertIn("server='server-1:8080'", zipfile.ZipFile(io.BytesIO(h.sent)).read("twinax-helper/twinax-helper").decode())
        for host in ("-x:80", "a b"):
            h.headers = {"Host": host}
            with self.assertRaises(core.Fail):
                R.r_helpers(core.Ctx({"username": "u1", "role": "user", "tenant": 0}, "c", {"os": "linux"}, {}, h))


MOUNTS = """/dev/mapper/rl_labsrv-root / xfs rw 0 0
tmpfs /run tmpfs rw 0 0
synology.hansen.lan:/volume1/lab /mnt/kari-nas nfs4 rw 0 0
//files.lan/share /mnt/x cifs rw 0 0
nas:/export /mnt/y nfs rw 0 0
"""


class BugReportNames(unittest.TestCase):
    """Item 6: machine entries are numbered, never named; /media and /run/media folders are scrubbed."""

    def test_media_folders_lose_their_owner(self):
        out = si.Scrubber().text("mounted /run/media/alice/USB and /media/bob/disk; home /home/carol/labs")
        for name in ("alice", "bob", "carol"):
            self.assertNotIn(name, out)
        self.assertIn("/run/media/user-", out)
        self.assertIn("/media/user-", out)

    def test_every_accounts_name_is_one_the_bug_report_scrubs(self):
        """Audit 12-08, M14: the account store answers {name: account}; read as a list, no name was taken from it."""
        with patch("os.makedirs"):
            import core
            import l6g_routes as R
        acc = types.ModuleType("accounts")
        acc.users = lambda: {"alice": {"username": "alice"}, "bob smith": {"username": "bob smith"}}
        pol = types.ModuleType("policy")
        pol.load = lambda: {}
        with patch.dict(sys.modules, {"accounts": acc, "policy": pol}):
            users, hosts = R._known_names()
        self.assertEqual(users, {"alice", "bob smith"})
        with patch.dict(sys.modules, {"accounts": acc, "policy": pol}), patch.object(R.l6g_sysinfo, "_read", lambda *a: MOUNTS), \
                patch.object(R.l6g_proxy, "get", lambda: {"url": "http://webproxy.hansen-as.no:3128"}):
            self.assertLessEqual({"webproxy.hansen-as.no", "synology.hansen.lan", "nas", "files.lan"}, R._known_names()[1])
            self.assertNotIn("tmpfs", R._known_names()[1])
        acc.users = lambda: (_ for _ in ()).throw(OSError("store not ready"))     # Codex part 3, E25: never made without them
        with patch.dict(sys.modules, {"accounts": acc, "policy": pol}), self.assertRaises(core.Fail) as e:
            R._known_names()
        self.assertEqual(e.exception.code, 503)
        out = si.Scrubber(["k", "alice"]).text("signed in: user=k from by k; ok k-lab and a book")
        self.assertNotIn("user=k ", out + " ")
        self.assertIn("a book", out)                                     # a letter elsewhere is left as it is

    def test_what_the_page_says_is_taken_out_is(self):
        """Duet E-204: a deleted account, its lab's path, a name joined by _ or -, and df's devices and shares stayed."""
        s = si.Scrubber(["admin", "kari"], ["labsrv", "webproxy.hansen-as.no"])
        out = s.text("admin: DELETE /api/users/per.hansen 200\nlab /per.hansen/kundenett-hansen-as.yaml opened\n"
                     "lab /var/lib/twinax/labs/per.hansen/x.yaml\nVG rl_labsrv, /mnt/kari-nas, Could not connect to webproxy.hansen-as.no:3128")
        for name in ("hansen", "kari", "kundenett", "labsrv"):
            self.assertNotIn(name, out)
        self.assertIn("/var/lib/twinax/labs/lab-", out)
        self.assertIn("/etc/twinax/x.yaml", s.text("read /etc/twinax/x.yaml"))
        self.assertIn("twinax-agent", si.Scrubber(["twinax", "agent"]).text("twinax-agent[1]: up"))   # a program's name stays readable
        df = ("Type  Size  Used Avail Use% Mounted on\nxfs   70G  12G  58G  18% /\nnfs4  1T  2G  9G  3% /mnt/kari nas\n"
              "xfs   70G  12G  58G  18% /var/lib/twinax\nfuse  0  0  0  - /mnt/hansen")
        got = si._disks(df)
        self.assertEqual(("kari" in got, "nas" in got, "hansen" in got, "18% /var/lib/twinax" in got, "Mounted on" in got), (False, False, False, True, True))

    def test_a_short_host_name_is_scrubbed_too(self):
        """Audit 12-13, E1b-11: names of 1 or 2 letters were skipped, so a host called `vm` stayed in every journal line."""
        out = si.Scrubber(hosts=["vm", "h"]).text("Dec 13 10:00:00 vm twinax-agent[1]: ok\nDec 13 10:00:01 h kernel: x\n"
                                                    "hostname=h; a vm-like word and a letter h")
        self.assertNotIn(" vm twinax-agent", out)
        self.assertNotIn(" h kernel", out)
        self.assertNotIn("hostname=h;", out)
        self.assertIn("a letter h", out)                                  # one letter elsewhere is left alone
        self.assertIn("vm-like", out)

    def test_no_host_or_user_name_in_the_bundle_listing_or_any_entry(self):
        with patch("os.makedirs"):
            import core
        import l6g_routes as R
        m = types.SimpleNamespace(id="m1", name="workstation-laptop", state="healthy", caps={"hostname": "workstation-laptop", "agent": "0.7.20"})
        m2 = types.SimpleNamespace(id="m2", name="hp-tower", state="unreachable", caps={"hostname": "hp-tower"})

        def call(mid, path, body, timeout=20):
            if mid == "m2":
                raise core.Fail(503, "hp-tower did not answer: timed out")
            return {"system": "kernel on workstation-laptop, disk /run/media/zelda/backup", "units": "twinax-agent on workstation-laptop",
                    "journal": "zelda signed in from /home/zelda"}
        fake = lambda *a, **k: f"text on {os.uname().nodename}, by operator7"
        h = types.SimpleNamespace(headers={"Host": "x"}, sent=None)
        h.reply = lambda code, obj=None, raw=None, ctype=None, extra=None: setattr(h, "sent", raw)
        with patch.object(R, "members", lambda: [m, m2]), patch.object(R, "member_call", call), \
             patch.object(R, "_known_names", lambda: ({"zelda"}, {os.uname().nodename, "workstation-laptop", "hp-tower"})), \
             patch.object(R.l6g_sysinfo, "system_text", fake), patch.object(R.l6g_sysinfo, "units_text", fake), \
             patch.object(R.l6g_sysinfo, "journal_text", fake), patch.object(R, "log_files", lambda: {}):
            R.r_sysinfo(core.Ctx({"username": "operator7", "role": "admin", "tenant": 0}, "c", {}, {}, h))
        with tarfile.open(fileobj=io.BytesIO(h.sent), mode="r:gz") as tf:
            names = tf.getnames()
            texts = [tf.extractfile(n).read().decode() for n in names]
        listing = subprocess.run(["tar", "-tzf", "-"], input=h.sent, capture_output=True).stdout.decode()
        self.assertIn("twinax-report/machines/machine-1.txt", names)
        self.assertIn("twinax-report/machines/machine-2.txt", names)
        for word in ("workstation-laptop", "hp-tower", "zelda", "operator7", os.uname().nodename):
            self.assertNotIn(word, listing, word)
            for n, t in zip(names, texts):
                self.assertNotIn(word, n, word)
                self.assertNotIn(word, t, (word, n))


class ProxyCredentials(unittest.TestCase):
    """Item 7: credentials only in root-only files; characters no target quotes alike are refused; %% in drop-ins."""

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.r = self.t.name
        for d in ("etc/apt/apt.conf.d", "etc/dnf"):
            os.makedirs(os.path.join(self.r, d))
        with open(os.path.join(self.r, "etc/dnf/dnf.conf"), "w") as f:
            f.write("[main]\ngpgcheck=True\n")
        with open(os.path.join(self.r, "etc/environment"), "w") as f:
            f.write('PATH="/usr/bin"\n')
        os.chmod(os.path.join(self.r, "etc/environment"), 0o644)
        self.env = {}

    def mode(self, p):
        return stat.S_IMODE(os.stat(os.path.join(self.r, p)).st_mode)

    def test_world_readable_files_never_get_the_password(self):
        l6g_proxy.apply("http://alice:s3cret@proxy.example:3128", None, self.r, lambda *a, **k: None, self.env)
        env = rd(os.path.join(self.r, "etc/environment"))
        self.assertIn("https_proxy=http://proxy.example:3128", env)
        dnf = rd(os.path.join(self.r, "etc/dnf/dnf.conf"))
        for text in (env, dnf):
            self.assertNotIn("s3cret", text)
            self.assertNotIn("alice", text)
        self.assertEqual(self.mode("etc/environment"), 0o644)
        for p in ("etc/apt/apt.conf.d/90twinax-proxy", "etc/systemd/system/twinax-agent.service.d/twinax-proxy.env"):
            self.assertIn("alice:s3cret@", rd(os.path.join(self.r, p)), p)
            self.assertEqual(self.mode(p), 0o600, p)
        unit = rd(os.path.join(self.r, "etc/systemd/system/twinax-agent.service.d/twinax-proxy.conf"))
        self.assertNotIn("s3cret", unit)                                  # `systemctl show` prints a unit's Environment= (E1b-12)
        self.assertEqual(unit, "[Service]\nEnvironmentFile=-/etc/systemd/system/twinax-agent.service.d/twinax-proxy.env\n")
        self.assertEqual(self.env["https_proxy"], "http://alice:s3cret@proxy.example:3128")   # the service's own process

    def test_without_a_password_dnf_conf_names_the_proxy(self):
        l6g_proxy.apply("http://proxy.example:3128", None, self.r, lambda *a, **k: None, self.env)
        self.assertIn("proxy=http://proxy.example:3128", rd(os.path.join(self.r, "etc/dnf/dnf.conf")))

    def test_dnf5_gets_a_root_only_drop_in_with_the_password(self):
        os.makedirs(os.path.join(self.r, "etc/dnf/libdnf5.conf.d"))
        did = l6g_proxy.apply("http://alice:s3cret@proxy.example:3128", None, self.r, lambda *a, **k: None, self.env)
        p = "etc/dnf/libdnf5.conf.d/90-twinax-proxy.conf"
        self.assertEqual(rd(os.path.join(self.r, p)),
                         "[main]\nproxy=http://proxy.example:3128\nproxy_username=alice\nproxy_password=s3cret\n")
        self.assertEqual(self.mode(p), 0o600)
        self.assertNotIn("proxy", rd(os.path.join(self.r, "etc/dnf/dnf.conf")))
        self.assertIn("dnf: proxy set", did)
        l6g_proxy.apply("", None, self.r, lambda *a, **k: None, self.env)
        self.assertFalse(os.path.exists(os.path.join(self.r, p)))

    def test_characters_no_target_file_quotes_alike_are_refused(self):
        for bad in ('http://al"ice:pw@p.example:3128', "http://alice:p\\w@p.example:3128", "http://alice:p%41@p.example:3128",
                    "http://alice:p w@p.example:3128", "http://alice:p\tw@p.example:3128", "http://al\x01ice:pw@p.example:3128",
                    "http://alice:pw\n@p.example:3128", "http://-p.example:3128"):
            with self.assertRaises(l6g_proxy.Bad, msg=repr(bad)):
                l6g_proxy.check(bad)
        self.assertEqual(l6g_proxy.check("http://alice:p!w$rd:x@p.example:3128")[0], "http://alice:p!w$rd:x@p.example:3128")

    def test_systemd_environment_files_quote_their_values(self):
        self.assertEqual(l6g_proxy._systemd('no_proxy=a%b"c\\d$e`f'), 'no_proxy="a%b\\"c\\\\d\\$e\\`f"')
        did = l6g_proxy.apply("http://proxy.example:3128", "localhost", self.r, lambda *a, **k: None, self.env)
        env = rd(os.path.join(self.r, "etc/systemd/system/twinax.service.d/twinax-proxy.env"))
        self.assertIn('https_proxy="http://proxy.example:3128"\n', env)
        self.assertIn("twinax-agent.service: proxy set (taken at its next restart)", did)    # never "set" while it runs without
        self.assertIn("twinax.service: proxy set", did)
        l6g_proxy.apply("", None, self.r, lambda *a, **k: None, self.env)
        self.assertEqual(os.listdir(os.path.join(self.r, "etc/systemd/system/twinax.service.d")), [])


class ShrinkWithoutHole(unittest.TestCase):
    """Item 9: a log shrunk while its writer appends keeps no run of NUL bytes (the writers open with "a")."""

    def shrink_while_written(self, mode):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "pull-1.log")
            with open(p, mode) as w:
                w.write(b"line of a long job\n" * 400)
                w.flush()
                l6g_logrotate._shrink(p, 1000)
                w.write(b"the job's next line\n")
                w.flush()
            with open(p, "rb") as f:
                return f.read()

    def test_an_appending_writer_leaves_no_hole(self):
        # since Codex part 3 E22 (M163) the start is freed in place: it reads as zeros, only at the start, and the log
        # reader skips them; what is kept has no hole and ends with the line written meanwhile
        data = self.shrink_while_written("ab")
        kept = data.lstrip(b"\0")
        self.assertNotIn(b"\0", kept)
        self.assertTrue(kept.endswith(b"the job's next line\n"))
        self.assertLess(len(kept), 1200 + 4096)                 # freed by whole blocks of 4 KiB

    def test_why_the_writers_append(self):
        self.assertIn(b"\0" * 100, self.shrink_while_written("wb"))     # a writer at its own offset: a sparse file


class FirstBootOnce(unittest.TestCase):
    """Item 10: wicked, connman, dhcpcd, iwd and a real card's global address count as set up; it runs once."""

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.r = self.t.name
        for n, dev in (("enp3s0", True), ("docker0", False), ("lo", False)):
            d = os.path.join(self.r, "sys/class/net", n)
            os.makedirs(d)
            if dev:
                os.makedirs(os.path.join(d, "device"))
            with open(os.path.join(d, "carrier"), "w") as f:
                f.write("1")
        self.addrs, self.active = "[]", "inactive\ninactive\ninactive\ninactive\n"
        self.ran = []

    def run_(self, cmd, **kw):
        self.ran.append(cmd)
        if cmd[:3] == ["ip", "-j", "addr"]:
            return types.SimpleNamespace(returncode=0, stdout=self.addrs, stderr="")
        if cmd[:2] == ["systemctl", "is-active"]:
            return types.SimpleNamespace(returncode=3, stdout=self.active, stderr="")
        if cmd[:2] == ["systemctl", "is-enabled"]:
            return types.SimpleNamespace(returncode=1, stdout="", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="[]" if cmd[:2] == ["ip", "-j"] else "", stderr="")

    def write(self, path, text=""):
        p = os.path.join(self.r, path)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)

    def test_other_network_managers_mean_hands_off(self):
        which = lambda n: "/bin/" + n
        self.assertEqual(fb.configured(self.r, self.run_, which), (False, ""))
        for path, text, by in (("etc/sysconfig/network/ifcfg-eth0", "BOOTPROTO=dhcp\n", "wicked"),
                               ("etc/wicked/ifconfig/eth0.xml", "<interface/>", "wicked"),
                               ("var/lib/connman/ethernet_525400123456_cable/settings", "[x]\n", "connman"),
                               ("var/lib/connman/lab.config", "[service_x]\n", "connman"),
                               ("var/lib/iwd/home.psk", "[Security]\n", "iwd"),
                               ("etc/dhcpcd.conf", "hostname\ninterface eth0\nstatic ip_address=10.0.0.5/24\n", "dhcpcd")):
            with tempfile.TemporaryDirectory() as r:
                p = os.path.join(r, path)
                os.makedirs(os.path.dirname(p))
                with open(p, "w") as f:
                    f.write(text)
                self.assertEqual(fb.configured(r, self.run_, which), (True, by), path)
        self.write("etc/dhcpcd.conf", "# defaults only\nhostname\noption rapid_commit\n")
        self.assertEqual(fb.configured(self.r, self.run_, which), (False, ""))   # dhcpcd's shipped file alone is not a setup
        self.active = "inactive\nactive\ninactive\ninactive\n"
        self.assertEqual(fb.configured(self.r, self.run_, which), (True, "connman"))

    def test_a_real_card_with_a_global_address_means_set_up(self):
        which = lambda n: "/bin/" + n
        self.addrs = json.dumps([{"ifname": "docker0", "addr_info": [{"local": "172.17.0.1", "scope": "global"}]}])
        self.assertEqual(fb.configured(self.r, self.run_, which), (False, ""))     # not a card with a device behind it
        self.addrs = json.dumps([{"ifname": "enp3s0", "addr_info": [{"local": "192.168.1.20", "scope": "global"}]}])
        self.assertEqual(fb.configured(self.r, self.run_, which), (True, "an address on enp3s0"))

    def test_it_runs_once(self):
        which = lambda n: "/bin/" + n if n in ("netplan", "ip", "systemctl") else None
        out = io.StringIO()
        with patch("sys.stdout", out), patch.object(sys.stdin, "isatty", lambda: False):
            self.assertEqual(fb.main(["--if-needed", "--first-install"], self.r, self.run_, which), 0)
            self.assertTrue(os.path.exists(os.path.join(self.r, fb.STATE.lstrip("/"), "firstboot", "done")))
            for f in os.listdir(os.path.join(self.r, "etc/netplan")):              # its setup taken away by hand afterwards
                os.unlink(os.path.join(self.r, "etc/netplan", f))
            n = len(self.ran)
            self.assertEqual(fb.main(["--if-needed", "--first-install"], self.r, self.run_, which), 0)
        self.assertIn("done on this machine before", out.getvalue())
        self.assertEqual(len(self.ran), n)                                        # nothing checked, nothing written
        self.assertEqual(os.listdir(os.path.join(self.r, "etc/netplan")), [])


class FirstBootRecheck(FirstBootOnce):
    """Item 10, re-check: the done mark is written whenever it decided (found set up, an update), so a later install never
    acts whatever the network looks like then; networkd in /run and vendor folders, netifrc and netctl count as set up;
    an update run never acts."""
    which = staticmethod(lambda n: "/bin/" + n if n in ("netplan", "ip", "systemctl") else None)

    def mark(self):
        return os.path.join(self.r, fb.STATE.lstrip("/"), "firstboot", "done")

    def tree(self):
        return sorted(os.path.join(d, f) for d, _, fs in os.walk(self.r) for f in fs if not d.startswith(os.path.dirname(self.mark())))

    def main(self, *argv):
        out = io.StringIO()
        with patch("sys.stdout", out), patch.object(sys.stdin, "isatty", lambda: False):
            self.assertEqual(fb.main(list(argv), self.r, self.run_, self.which), 0)
        return out.getvalue()

    def test_already_set_up_marks_done_and_a_later_run_with_the_link_down_does_nothing(self):
        self.addrs = json.dumps([{"ifname": "enp3s0", "addr_info": [{"local": "192.168.1.20", "scope": "global"}]}])
        before = self.tree()
        self.assertIn("the network is set up (an address on enp3s0)", self.main("--if-needed", "--first-install"))
        self.assertTrue(os.path.exists(self.mark()))
        self.assertIn("set up by an address on enp3s0", rd(self.mark()))
        self.assertEqual(self.tree(), before)                                     # only the mark was written
        self.addrs = "[]"                                                         # later: link down, no address, no cable
        with open(os.path.join(self.r, "sys/class/net/enp3s0/carrier"), "w") as f:
            f.write("0")
        self.assertEqual(fb.configured(self.r, self.run_, self.which), (False, ""))   # it would look unset now
        n = len(self.ran)
        for argv in (("--if-needed", "--first-install"), ("--if-needed",)):
            self.assertIn("done on this machine before", self.main(*argv))
        self.assertEqual(len(self.ran), n)                                        # nothing checked, nothing run
        self.assertEqual(self.tree(), before)
        self.assertFalse(os.path.exists(os.path.join(self.r, "etc/netplan")))

    def test_an_update_never_acts_even_on_an_unset_network(self):
        self.assertEqual(fb.configured(self.r, self.run_, self.which), (False, ""))
        before, self.ran = self.tree(), []
        self.assertIn("an update, not a first install", self.main("--if-needed"))
        self.assertEqual(self.ran, [])                                            # no check, no network tool
        self.assertEqual(self.tree(), before)
        self.assertIn("update", rd(self.mark()))
        self.assertIn("done on this machine before", self.main("--if-needed", "--first-install"))
        self.assertEqual(self.tree(), before)

    def test_check_writes_no_mark(self):
        self.assertIn("network not set up", self.main("--check"))
        self.assertFalse(os.path.exists(self.mark()))

    def test_first_install_on_an_unset_network_still_sets_it_up(self):
        self.main("--if-needed", "--first-install")
        self.assertEqual(os.listdir(os.path.join(self.r, "etc/netplan")), ["60-twinax.yaml"])
        self.assertIn(["netplan", "apply"], self.ran)
        self.assertIn("set up here", rd(self.mark()))

    # systemd's own vendor files (as shipped on Fedora and Ubuntu): containers, VMs, tunnels, Wi-Fi ad-hoc
    VENDOR = {"80-container-host0.network": "[Match]\nVirtualization=container\nName=host0\n\n[Network]\nDHCP=yes\n",
              "80-container-ve.network": "[Match]\nName=ve-*\nDriver=veth\n\n[Network]\nAddress=0.0.0.0/28\n",
              "80-container-vb.network": "[Match]\nKind=veth\nName=vb-*\n\n[Network]\nDHCP=yes\n",
              "80-namespace-ns.network": "[Match]\nKind=veth\nName=ns-*\n",
              "80-vm-vt.network": "[Match]\nName=vt-*\nDriver=tun\n\n[Network]\nAddress=0.0.0.0/28\n",
              "80-6rd-tunnel.network": "# 6rd\n[Match]\nKind=sit\nName=6rd-*\n\n[Network]\nDHCPPrefixDelegation=yes\n",
              "80-wifi-adhoc.network": "[Match]\nType=wlan\nWLANInterfaceType=ad-hoc\n",
              "89-ethernet.network.example": "[Match]\nKind=!*\nType=ether\n\n[Network]\nDHCP=yes\n",
              "99-default.link": "[Match]\nOriginalName=*\n\n[Link]\nNamePolicy=keep kernel\n"}

    def test_systemds_shipped_vendor_files_are_not_a_setup(self):
        for d in ("usr/lib/systemd/network", "lib/systemd/network"):
            for name, text in self.VENDOR.items():
                self.write(f"{d}/{name}", text)
        self.write("etc/netctl/examples/ethernet-dhcp", "Interface=eth0\nConnection=ethernet\nIP=dhcp\n")
        self.write("etc/conf.d/net", "# This blank configuration will automatically use DHCP for any net.*\n# scripts in /etc/init.d.\n")
        self.assertEqual(fb.configured(self.r, self.run_, self.which), (False, ""))

    def test_networkd_in_run_and_vendor_folders_netifrc_and_netctl_mean_set_up(self):
        for path, text, by in (("run/systemd/network/10-netplan-enp3s0.network", "[Match]\nName=enp3s0\n", "systemd-networkd"),
                               ("etc/systemd/network/99-default.link", "", "systemd-networkd"),
                               ("etc/systemd/network/25-br.netdev", "[NetDev]\nName=br0\nKind=bridge\n", "systemd-networkd"),
                               ("usr/lib/systemd/network/89-ethernet.network", "[Match]\nKind=!*\nType=ether\n", "systemd-networkd"),
                               ("usr/lib/systemd/network/50-cloud.network", "[Match]\nName=en* eth*\n\n[Network]\nDHCP=yes\n", "systemd-networkd"),
                               ("lib/systemd/network/50-any.network", "[Network]\nDHCP=yes\n", "systemd-networkd"),
                               ("etc/conf.d/net", "# set by hand\nconfig_eth0=\"dhcp\"\n", "netifrc"),
                               ("etc/netctl/wired", "Interface=enp3s0\nConnection=ethernet\nIP=dhcp\n", "netctl")):
            with tempfile.TemporaryDirectory() as r:
                shutil.copytree(os.path.join(self.r, "sys"), os.path.join(r, "sys"))
                p = os.path.join(r, path)
                os.makedirs(os.path.dirname(p))
                with open(p, "w") as f:
                    f.write(text)
                self.assertEqual(fb.configured(r, self.run_, self.which), (True, by), path)
        self.write("usr/lib/systemd/network/50-other.network", "[Match]\nName=wlx*\n")   # names no card of this machine
        self.assertEqual(fb.configured(self.r, self.run_, self.which), (False, ""))

    def test_found_set_up_by_networkd_in_run_writes_nothing_but_the_mark(self):
        self.write("run/systemd/network/10-netplan-enp3s0.network", "[Match]\nName=enp3s0\n")
        before = self.tree()
        self.assertIn("set up (systemd-networkd)", self.main("--if-needed", "--first-install"))
        self.assertEqual(self.tree(), before)
        self.assertTrue(os.path.exists(self.mark()))
        self.assertFalse(any(c[0] in ("netplan", "nmcli", "ifup") for c in self.ran))


if __name__ == "__main__":
    unittest.main()

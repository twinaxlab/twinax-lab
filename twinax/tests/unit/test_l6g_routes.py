"""Brief L6g: the routes (l6g_routes) with the real core and stand-ins for what a running server would have: admin-only
pages, the helper download, the capture link's one-time ticket, the log viewer on this server and on a member, the update
page, the proxy, the bug report."""
import io, json, os, sys, tarfile, tempfile, time, types, unittest, zipfile
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
with patch("os.makedirs"):
    import core
import l6g_routes as R
from core import Fail


class Handler:
    def __init__(self, headers=None):
        self.headers, self.sent = headers or {"Host": "lab.example:8080"}, None

    def reply(self, code, obj=None, raw=None, ctype="application/json", extra=None):
        self.sent = (code, raw if raw is not None else obj, ctype, extra or {})


def ctx(role="admin", q=None, body=None, headers=None, lab="/l.yaml"):
    return core.Ctx({"username": "u1", "role": role, "tenant": 0, "lab": lab}, "unetlab_session=abc", q or {}, body or {}, Handler(headers))


class Routes(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        R._tickets.clear()

    def test_a_cut_update_is_settled_by_the_background_loop_in_a_thread_of_its_own(self):
        """Duet E:LIVE-3(c) 12-14: after a power cut nobody opened the update page and the agent stayed down. The service's
        start puts the settle in its 5 s loop; it runs in its own thread, one at a time (rpm -V never holds the loop)."""
        ticks, ran, gate = [], [], __import__("threading").Event()
        with patch.object(core, "TICKS", ticks), patch.object(R.l6g_proxy, "load_into"), \
                patch.object(R.l6g_logrotate, "start"), patch.object(R.l6g_fwstore, "watch"):
            R.start(threads=True)
        self.assertIn(R.settle_tick, ticks)
        with patch.object(R.l6g_update, "settle_cut", lambda **kw: (ran.append(1), gate.wait(5))):
            R.settle_tick()
            R.settle_tick()                                  # the first one still runs: no second one
            gate.set()
            for _ in range(100):
                if not R._settling.locked():
                    break
                __import__("time").sleep(0.02)
        self.assertEqual(ran, [1])
        self.assertFalse(R._settling.locked())

    def test_a_settle_thread_that_cannot_start_leaves_the_next_tick_free(self):
        """LF-13 follow-up: Thread.start raising (no thread left) kept the settle lock held: no cut was ever settled again."""
        with patch.object(R.threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            with self.assertRaises(RuntimeError):
                R.settle_tick()
        self.assertFalse(R._settling.locked())

    def test_every_admin_route_refuses_other_roles(self):
        admin = [k for k in core.EXTRA_ROUTES if k[1].startswith("/admin/l6g/")]
        self.assertEqual(len(admin), 14)                    # 14: update/daily (owner 12-20)
        for key in admin:
            with self.assertRaises(Fail) as e:
                core.EXTRA_ROUTES[key](ctx(role="user"))
            self.assertEqual(e.exception.code, 403, key)

    def test_helper_pack_download(self):
        c = ctx(role="user", q={"os": "windows"})
        self.assertIs(R.r_helpers(c), core.SENT)
        code, raw, ctype, extra = c.handler.sent
        self.assertEqual((code, ctype), (200, "application/zip"))
        self.assertIn("twinax-helper-windows.zip", extra["Content-Disposition"])
        self.assertIn("twinax-helper/install.cmd", zipfile.ZipFile(io.BytesIO(raw)).namelist())
        with self.assertRaises(Fail):
            R.r_helpers(ctx(q={"os": "macos"}))

    def test_capture_link_ticket_is_used_once_and_names_the_page_address(self):
        c = ctx(body={"node": 3, "iface": 1}, headers={"Host": "lab.example:8080", "X-Forwarded-Proto": "https"})
        url = R.r_capture_link(c)["url"]
        self.assertRegex(url, r"^capture://lab\.example:8080/[A-Za-z0-9_-]{16,128}\?s=1$")
        t = url.split("/")[-1].split("?")[0]
        got = []
        with patch.object(core, "whoami", lambda cookie: {"username": "u1", "role": "admin", "tenant": 0}), \
             patch.object(core, "capture_live", lambda h, user, cookie, q: got.append((user["lab"], cookie, q))):
            R.capture_stream(Handler(), {"t": t})
            with self.assertRaises(Fail) as e:
                R.capture_stream(Handler(), {"t": t})
        self.assertEqual(e.exception.code, 403)
        self.assertEqual(got, [("/l.yaml", "unetlab_session=abc", {"node": "3", "iface": "1", "seconds": "3600"})])

    def test_capture_link_needs_a_lab_a_port_and_a_sane_address(self):
        for kw in ({"lab": None, "body": {"node": 1, "iface": 0}}, {"body": {"node": 1}},
                   {"body": {"node": 1, "iface": 0}, "headers": {"Host": "evil host\";x"}}):
            with self.assertRaises(Fail):
                R.r_capture_link(ctx(**kw))

    def test_an_old_ticket_is_refused(self):
        R._tickets["old"] = {"cookie": "c", "lab": "/l.yaml", "q": {}, "until": 0}
        with self.assertRaises(Fail):
            R.capture_stream(Handler(), {"t": "old"})

    def test_logs_on_this_server(self):
        p = os.path.join(self.t.name, "pull-1.log")
        with open(p, "w") as f:
            f.write("a\nb\n")
        with patch.object(R, "log_files", lambda: {"file:pull-1.log": p}):
            src = R.r_log_sources(ctx())
            self.assertEqual(src["nodes"][0]["id"], "master")
            self.assertIn("file:pull-1.log", [s["id"] for s in src["nodes"][0]["sources"]])
            self.assertEqual([l["text"] for l in R.r_logs(ctx(q={"source": "file:pull-1.log"}))["lines"]], ["a", "b"])
            with self.assertRaises(Fail):
                R.r_logs(ctx(q={"source": "file:other"}))

    def member_setup(self, answer):
        m = types.SimpleNamespace(id="m1", name="member-hp", addr="10.0.0.2", dial="", fp="", caps={"agent_port": 8491}, state="healthy")
        ctl = types.SimpleNamespace(store=types.SimpleNamespace(get=lambda mid: m if mid == "m1" else None, all=lambda: [m]),
                                    dir=self.t.name, agent_port=8491)
        sess = lambda *a, **k: types.SimpleNamespace(fp="", call=lambda path, body: answer(path, body), close=lambda: None)
        return ctl, sess

    def test_logs_of_a_member_go_through_its_agent(self):
        seen = []
        ctl, sess = self.member_setup(lambda path, body: (seen.append((path, body)), (200, {"lines": [{"text": "x"}], "after": "c"}))[1])
        with patch.object(R, "_cluster", lambda: ctl), patch("pki.server_files", lambda d: ("c", "k")), patch("pairing.Session", sess):
            self.assertEqual(R.r_logs(ctx(q={"node": "m1", "source": "agent", "lines": "50"}))["after"], "c")
        self.assertEqual(seen, [("/l6g/logs", {"source": "agent", "lines": "50", "q": "", "after": None})])

    def test_this_server_is_listed_once_though_an_agent_runs_beside_the_service(self):
        ctl, sess = self.member_setup(lambda path, body: (200, {"sources": []}))      # caps name agent_port: that agent
        with patch.object(R, "_cluster", lambda: ctl):
            self.assertEqual([n["id"] for n in R.r_log_sources(ctx())["nodes"]], ["master"])

    def test_a_machine_known_to_be_off_is_not_dialled_for_its_logs(self):
        dialled = []
        ctl, sess = self.member_setup(lambda path, body: (dialled.append(path), (200, {"sources": []}))[1])
        m = ctl.store.all()[0]
        m.caps, m.state = {}, "offline"                      # three of them kept the Logs page waiting for 12 s (look work)
        with patch.object(R, "_cluster", lambda: ctl), patch("pki.server_files", lambda d: ("c", "k")), patch("pairing.Session", sess):
            got = R.r_log_sources(ctx())["nodes"][1]
            self.assertEqual((got["reason"], got["sources"], dialled), ("member-hp is not online.", [], []))
            m.state = "healthy"
            R.r_log_sources(ctx())
        self.assertEqual(dialled, ["/l6g/logs"])

    def test_this_servers_own_logs_come_newest_first_and_a_silent_machine_is_said_without_an_error_number(self):
        paths = {}
        for i, n in enumerate(("pull-1.log", "pull-2.log")):
            paths[f"file:{n}"] = p = os.path.join(self.t.name, n)
            open(p, "w").close()
            os.utime(p, (1000 + i, 1000 + i))
        ctl, _ = self.member_setup(lambda path, body: None)
        ctl.store.all()[0].caps = {}

        def dead(*a, **k):
            raise OSError(113, "No route to host")
        with patch.object(R, "_cluster", lambda: ctl), patch("pki.server_files", lambda d: ("c", "k")), patch("pairing.Session", dead), \
             patch.object(R, "log_files", lambda: paths):
            here, other = R.r_log_sources(ctx())["nodes"]
        self.assertEqual([s["id"] for s in here["sources"] if s["kind"] == "file"], ["file:pull-2.log", "file:pull-1.log"])
        self.assertTrue(all(s["kind"] == "journal" for s in here["sources"][:-2]))
        self.assertEqual(other["reason"], "member-hp did not answer.")

    def test_a_devices_lines_say_its_lab_and_its_name(self):
        lines = [{"unit": "twinax-b7db7d3a-1.service", "text": "x"}, {"unit": "twinax-b7db7d3a-9.service", "text": "y"}, {"unit": "twinax.service", "text": "z"}]
        with patch.object(core, "lab_paths", lambda want=None: {"b7db7d3a-1111-2222-3333-444444444444": "/class/ospf.yaml"}), \
             patch.object(core, "lab_nodes", lambda rel: {"1": {"name": "R1"}}), \
             patch.object(R.l6g_logread, "read", lambda *a: {"lines": [dict(l) for l in lines], "after": None}):
            self.assertEqual([l.get("who") for l in R.r_logs(ctx(q={"source": "devices"}))["lines"]], ["class/ospf, R1", None, None])

    def test_an_older_agent_is_said_in_a_sentence(self):
        ctl, sess = self.member_setup(lambda path, body: (404, {"error": "unknown"}))
        ctl.store.all()[0].caps = {}
        with patch.object(R, "_cluster", lambda: ctl), patch("pki.server_files", lambda d: ("c", "k")), patch("pairing.Session", sess):
            with self.assertRaises(Fail) as e:
                R.r_logs(ctx(q={"node": "m1", "source": "agent"}))
            self.assertEqual(e.exception.code, 409)
            self.assertIn("older", e.exception.msg)
            src = R.r_log_sources(ctx())
        self.assertIn("older", src["nodes"][1]["reason"])

    def test_update_page_and_holds(self):
        ctl, _ = self.member_setup(lambda p, b: (200, {}))
        ctl.store.all()[0].caps = {}
        with patch.object(R, "_cluster", lambda: ctl), patch.object(R.l6g_update, "STATE", self.t.name), \
             patch.object(R.l6g_update, "rel_dir", lambda root=None: os.path.join(self.t.name, "releases")):
            v = R.r_update(ctx())
            self.assertEqual([m["name"] for m in v["members"]], ["member-hp"])
            self.assertEqual(R.r_hold(ctx(body={"member": "m1", "hold": True})), {"holds": ["m1"]})
            self.assertTrue(R.r_update(ctx())["members"][0]["held"])
            with self.assertRaises(Fail):
                R.r_hold(ctx(body={"member": "nobody", "hold": True}))
            with self.assertRaises(Fail):
                R.r_fallback(ctx())                                      # nothing to go back to
            s = R.l6g_update.state()                                     # a record from before a hand install:
            s["current"], s["previous"] = "0.0.1", "0.0.0"                # never the way back (re-check of Part 8 step 4)
            R.l6g_update.save(s)
            started = []
            with patch.object(R.l6g_update, "start", lambda *a, **k: started.append((a, k))), self.assertRaises(Fail) as e:
                R.r_fallback(ctx())
            self.assertEqual((e.exception.code, started), (409, []))
            with self.assertRaises(Fail):
                R.r_upload_finish(ctx(body={"id": "c" * 32}))

    def test_an_update_mid_work_is_refused_with_why_unless_anyway(self):
        """Audit 12-13, E1b-06: the server's own update restarted its agent mid device start and cut a restore."""
        backup = types.SimpleNamespace(state={"job": None})
        started = []
        own = types.SimpleNamespace(_own_agent_id=lambda: "a1", reports={"a1": {"running": [{"state": "starting"}], "images": {}}})
        with patch.object(R.l6g_update, "start", lambda *a, **k: started.append(a) or "u"), \
                patch.dict(sys.modules, {"cluster": types.SimpleNamespace(CTL=own), "backup": backup}):
            with self.assertRaises(Fail) as e:
                R.r_install(ctx(body={"version": "0.5.0"}))
            self.assertEqual(e.exception.code, 423)
            self.assertIn("a device on this server is starting", e.exception.msg)
            own.reports["a1"]["running"] = [{"state": "running"}]
            with patch.dict(backup.state, {"job": "restore of twinax-x.tar"}), self.assertRaises(Fail) as e:
                R.r_install(ctx(body={"version": "0.5.0"}))
            self.assertIn("restore of twinax-x.tar is running", e.exception.msg)
            with patch.dict(backup.state, {"job": "restore of twinax-x.tar"}):
                R.r_install(ctx(body={"version": "0.5.0", "anyway": True}))            # the admin's own choice
            self.assertEqual(len(started), 1)
            # re-audit 12-14, E1-N4: these two are children of the service the update stops, and were not asked
            run = {"proc": object()}
            with patch.dict(sys.modules, {"movein_routes": types.SimpleNamespace(RUN=run)}):
                with self.assertRaises(Fail) as e:
                    R.r_install(ctx(body={"version": "0.5.0"}))
                self.assertIn("Move labs here is running", e.exception.msg)
                run["proc"] = None
                proc = types.SimpleNamespace(poll=lambda: None)
                with patch.object(core, "jobs", {"j1": {"proc": proc, "name": "vios-15.9", "image_id": "x"}}, create=True):
                    with self.assertRaises(Fail) as e:
                        R.r_install(ctx(body={"version": "0.5.0"}))
                    self.assertIn("the image job vios-15.9 is running", e.exception.msg)
                    proc.poll = lambda: 0                                              # ended: no reason to wait
                    R.r_install(ctx(body={"version": "0.5.0"}))
            self.assertEqual(len(started), 2)
            started.pop()
            R.r_install(ctx(body={"version": "0.5.1"}))                                # idle: as before
            self.assertEqual(len(started), 2)

    def test_proxy_keeps_its_password_when_the_page_leaves_it_out(self):
        calls = []
        with patch.object(R.l6g_proxy, "get", lambda: {"url": "http://u:pw@p.example:3128", "no_proxy": ""}), \
             patch.object(R.l6g_proxy, "apply", lambda url, np: calls.append(url) or []), \
             patch.object(R.l6g_proxy, "public", lambda: {}):
            R.r_proxy_set(ctx(body={"url": "http://p.example:3128", "keep_password": True}))
            R.r_proxy_set(ctx(body={"url": "http://q.example:3128", "keep_password": True}))
        self.assertEqual(calls, ["http://u:pw@p.example:3128", "http://q.example:3128"])

    def test_a_range_of_addresses_reached_directly_is_refused_unless_it_was_saved_before(self):
        """Duet E-205: apt read 10.0.0.0/8 and *.lan, twinax's own downloads did not."""
        calls, saved = [], "localhost,10.0.0.0/8"
        with patch.object(R.l6g_proxy, "get", lambda: {"url": "", "no_proxy": saved}), \
             patch.object(R.l6g_proxy, "apply", lambda url, np: calls.append(np) or []), \
             patch.object(R.l6g_proxy, "public", lambda: {}):
            for np in ("localhost,192.168.0.0/16", "*.lan"):
                with self.assertRaises(R.Fail) as e:
                    R.r_proxy_set(ctx(body={"url": "http://p.example:3128", "no_proxy": np}))
                self.assertIn(np.split(",")[-1], e.exception.msg)
            R.r_proxy_set(ctx(body={"url": "http://p.example:3128", "no_proxy": saved}))
            R.r_proxy_set(ctx(body={"url": "http://p.example:3128", "no_proxy": "localhost,.lan,10.0.0.5"}))
            R.r_proxy_set(ctx(body={"url": "", "no_proxy": "10.1.0.0/16"}))          # taking it out is never refused
        self.assertEqual(calls, [saved, "localhost,.lan,10.0.0.5", "10.1.0.0/16"])

    def test_a_saved_password_never_moves_from_https_to_http(self):
        """Audit 12-13, C2-13: the scheme was not compared, so https -> http put the account on a clear-text proxy."""
        calls = []
        with patch.object(R.l6g_proxy, "get", lambda: {"url": "https://u:pw@p.example:3128", "no_proxy": ""}), \
             patch.object(R.l6g_proxy, "apply", lambda url, np: calls.append(url) or []), \
             patch.object(R.l6g_proxy, "public", lambda: {}):
            R.r_proxy_set(ctx(body={"url": "http://p.example:3128", "keep_password": True}))
        self.assertEqual(calls, ["http://p.example:3128"])

    def test_bug_report_download(self):
        fake = lambda *a, **k: "text on " + os.uname().nodename
        with patch.object(R.l6g_sysinfo, "system_text", fake), patch.object(R.l6g_sysinfo, "units_text", fake), \
             patch.object(R.l6g_sysinfo, "journal_text", fake), patch.object(R, "log_files", lambda: {}):
            c = ctx()
            R.r_sysinfo(c)
        code, raw, ctype, extra = c.handler.sent
        self.assertEqual(ctype, "application/gzip")
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
            text = tf.extractfile("twinax-report/system.txt").read().decode()
        self.assertNotIn(os.uname().nodename, text)



class DailyLook(unittest.TestCase):
    """Owner 12-20: the look at GitHub for a new release is off until an admin turns it on; on, once a day, a newer release
    is told on an admin's Labs page; nothing is installed until the admin chooses. Before, the service looked every day
    by itself as soon as the project's GitHub address was set."""

    class Stop(Exception):
        pass

    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        for p in (patch.object(R.l6g_update, "STATE", self.t.name), patch.object(R.l6g_update, "GITHUB_REPO", "twinax/lab"),
                  patch.object(R.l6g_update, "installed_version", lambda: "0.4.1")):
            p.start()
            self.addCleanup(p.stop)
        self.asked = []
        self.lister = lambda: (self.asked.append(1), [{"version": "0.5.0", "name": "0.5.0"}, {"version": "0.4.1", "name": "0.4.1"}])[1]

    def one_pass(self, target):
        """Run the release thread's loop until it would sleep."""
        stop = types.SimpleNamespace(clear=lambda: None, wait=lambda *a: (_ for _ in ()).throw(self.Stop()), set=lambda: None)
        real = R.l6g_update.check_github
        with patch.object(R, "_daily_wake", stop, create=True), patch.object(R.time, "sleep", lambda *a: (_ for _ in ()).throw(self.Stop())), \
                patch.object(R.l6g_update, "check_github", lambda root=None: real(root, lister=self.lister)):
            with self.assertRaises(self.Stop):
                target()

    def test_nothing_is_asked_of_github_until_an_admin_turns_it_on(self):
        started = []
        with patch.object(R.threading, "Thread", lambda target=None, **k: types.SimpleNamespace(start=lambda: started.append(target))), \
                patch.object(core, "TICKS", []), patch.object(R.l6g_proxy, "load_into"), patch.object(R.l6g_logrotate, "start"), \
                patch.object(R.l6g_fwstore, "watch"):
            R.start(threads=True)
        loops = [t for t in started if t is not None and "daily" in getattr(t, "__name__", "")]
        self.assertEqual(len(loops), 1, started)
        self.one_pass(loops[0])
        self.assertEqual(self.asked, [], "GitHub was asked with nothing chosen")
        self.assertIsNone(R.l6g_update.news())
        self.assertFalse(R.l6g_update.public()["github"]["daily"])

    def test_turned_on_it_looks_at_once_then_once_a_day_and_tells_only_a_newer_release(self):
        self.assertTrue(R.r_daily(ctx(body={"on": True}))["github"]["daily"])
        self.assertTrue(R._daily_wake.is_set())                                  # the loop looks now, not in an hour
        R._daily_wake.clear()
        self.one_pass(R.daily_loop)
        self.assertEqual(self.asked, [1])
        self.assertEqual(R.l6g_update.news(), "0.5.0")
        self.one_pass(R.daily_loop)                                              # looked a moment ago: not again
        self.assertEqual(self.asked, [1])
        self.assertTrue(R.l6g_update.daily_due(now=time.time() + 86400))
        with patch.object(R.l6g_update, "installed_version", lambda: "0.5.0"):
            self.assertIsNone(R.l6g_update.news())                               # this server is the newest: nothing to say
        with patch.object(R.l6g_update, "GITHUB_REPO", ""):
            self.assertIsNone(R.l6g_update.news())                               # review 1: no address, no news either
        R.r_daily(ctx(body={"on": False}))
        self.assertIsNone(R.l6g_update.news())
        self.assertFalse(R.l6g_update.daily_due(now=time.time() + 10 * 86400))

    def test_a_look_by_hand_says_which_releases_are_newer(self):
        """Final audit E-04: the answer carried no `newer`, so the page said "This is the newest release." beside a newer one."""
        real = R.l6g_update.check_github
        with patch.object(R.l6g_update, "check_github", lambda: real(lister=self.lister)), patch.object(core, "VERSION", "0.4.1", create=True):
            self.assertEqual([r["version"] for r in R.r_check(ctx())["newer"]], ["0.5.0"])
            core.VERSION = "0.5.0"
            self.assertEqual(R.r_check(ctx())["newer"], [])

    def test_a_backup_to_another_machine_or_an_image_on_its_way_is_never_cut(self):
        """Final audit E-16."""
        M = types.ModuleType
        off, get = M("offsite"), M("getimage")
        off.state, get._jobs = {"job": None}, {}
        with patch.dict(sys.modules, {"offsite": off, "getimage": get, "backup": None}), patch.object(core, "jobs", {}, create=True):
            idle = R.server_busy()
            off.state["job"] = "off-server backup"
            self.assertIn("off-server backup", R.server_busy())
            off.state["job"] = None
            get._jobs["frr"] = {"state": "running"}
            self.assertIn("image", R.server_busy())
            get._jobs["frr"] = {"state": "done"}
            self.assertEqual(R.server_busy(), idle)

    def test_getting_and_installing_a_release_fetch_the_one_that_runs(self):
        asked = []
        with patch.object(R.l6g_update, "keep_installed", lambda v: asked.append(v) or "offline"), patch.object(core, "VERSION", "0.4.1", create=True), \
                patch.object(R.l6g_update, "github_fetch", lambda rel: {"version": rel["version"], "files": {}}), patch.object(R, "server_busy", lambda: ""), \
                patch.object(R.l6g_update, "start", lambda *a, **k: "unit"):
            R.l6g_update.check_github(lister=self.lister)
            self.assertEqual(R.r_fetch(ctx(body={"version": "0.5.0"}))["version"], "0.5.0")      # not fetched: said in the log, never in the way here
            R.r_install(ctx(body={"version": "0.5.0"}))
        self.assertEqual(asked, ["0.4.1", "0.4.1"])

    def test_only_an_admin_turns_it_and_only_with_a_yes_or_no(self):
        with self.assertRaises(Fail) as e:
            R.r_daily(ctx(body={"on": "yes"}))
        self.assertEqual(e.exception.code, 400)
        with patch.object(R.l6g_update, "GITHUB_REPO", ""), self.assertRaises(Fail) as e:
            R.r_daily(ctx(body={"on": True}))
        self.assertEqual(e.exception.code, 409)
        with self.assertRaises(Fail) as e:
            R.R[("POST", "/admin/l6g/update/daily")](ctx(role="user", body={"on": True}))
        self.assertEqual(e.exception.code, 403)

    def test_the_status_tells_an_admin_and_nobody_else_and_never_fails_on_it(self):
        R.l6g_update.set_daily(True)
        R.l6g_update.check_github(lister=self.lister)
        h = types.SimpleNamespace()
        with patch.object(core, "own_rows", lambda st, u: {"cpu_pct": 1}), patch.object(core, "pooled_status", lambda: {}):
            admin = core.H.route(h, "GET", "/status", {}, {}, {"username": "a", "role": "admin", "tenant": 0}, None)
            user = core.H.route(h, "GET", "/status", {}, {}, {"username": "b", "role": "user", "tenant": 1}, None)
            self.assertEqual(admin["release"], "0.5.0")
            self.assertNotIn("release", user)
            with patch.object(R.l6g_update, "news", lambda: 1 / 0), self.assertLogs(level="ERROR"):
                self.assertIsNone(core.H.route(h, "GET", "/status", {}, {}, {"username": "a", "role": "admin", "tenant": 0}, None)["release"])


if __name__ == "__main__":
    unittest.main()

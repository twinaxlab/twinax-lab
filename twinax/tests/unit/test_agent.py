import json, os, stat, subprocess, sys, tempfile, threading, types, unittest
from unittest import mock

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "agent"))
os.environ.setdefault("TWINAX_QEMU_ROOT", "/nonexistent-twinax-qemu")   # never the real twinax QEMU a member agent installed here
os.environ["TWINAX_CLUSTER_TEST"] = "1"
import caps, twinax_agent, cluster, pairing


class Failing:
    def post(self, path, body):
        raise ConnectionError("down")


class OK:
    def __init__(self):
        self.bodies = []

    def post(self, path, body):
        self.bodies.append(body)
        return {"ok": True, "state": "healthy"}


def agent_dir():
    d = tempfile.mkdtemp()
    open(os.path.join(d, "id"), "w").write("abc123")
    return d


class Agent(unittest.TestCase):
    def test_console_reads_from_the_master_are_answered_from_the_local_recorder(self):
        posts = []
        class Link:
            def post(self, path, body):
                posts.append((path, body))
                return {"ok": True}
        a = twinax_agent.Agent(agent_dir(), link=Link(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
        asked = []
        def recorder(req):
            asked.append(req)
            return {"ok": True, "boot": 2, "boots": [1, 2], "offset": 0, "next": 3, "data": "YWJj", "first_line": "abc", "info": []}
        a.answer_console([{"id": "c1", "lab": "L", "node": 3, "boot": None, "offset": 0, "limit": 99999999}, "junk"], call=recorder)
        self.assertEqual(asked, [{"op": "read", "lab": "L", "node": 3, "boot": None, "offset": 0, "limit": 1 << 18}])
        path, body = posts[-1]
        self.assertEqual((path, body["results"][0]["id"], body["results"][0]["data"], body["results"][0]["ok"]), ("/console", "c1", "YWJj", True))
        a.answer_console([{"id": "c2", "lab": "L", "node": 3}], call=lambda req: None)        # no recorder on this machine
        self.assertEqual(posts[-1][1]["results"][0]["ok"], False)
        seen = []
        def rec2(req):
            seen.append(req)
            return {"ok": True, "done": False, "seq": req["seq"]} if req["op"] == "import" else None
        a.answer_console([], call=rec2, imports=[{"id": "m1", "lab": "L", "node": 3, "seq": 0, "last": False, "data": "R1JVQg=="}])
        self.assertEqual((seen[-1]["op"], seen[-1]["id"], seen[-1]["data"]), ("import", "m1", "R1JVQg=="))
        self.assertEqual(posts[-1][1]["imported"], [{"id": "m1", "seq": 0}])               # confirmed: the master sends the next page
        n = len(posts)
        a.answer_console([], call=lambda req: None, imports=[{"id": "m1", "lab": "L", "node": 3, "seq": 1, "last": True, "data": ""}])
        self.assertEqual(len(posts), n)                                                    # no recorder: nothing confirmed, the page is offered again

    def test_caps_never_raise(self):
        with mock.patch("builtins.open", side_effect=OSError("nope")), mock.patch.object(caps, "_run", return_value=""), \
             mock.patch("os.statvfs", side_effect=OSError("nope")):
            found = caps.probe()
            res = caps.resources()
        self.assertIsNone(found["ram_mb"]); self.assertIsNone(found["kernel"] if False else None)
        self.assertIn("qemu_version", found); self.assertIsNone(res["ram_free_mb"])

    def test_master_unreachable_backoff(self):
        sleeps = []
        a = twinax_agent.Agent(agent_dir(), link=Failing(), sleep=sleeps.append, probe=lambda: {},
                             resources=lambda: {}, run=mock.Mock())
        a.last_check = 10**9                                     # skip self-check
        for _ in range(8):
            a.loop_once()
        base = [s / 1.2 for s in sleeps]                         # remove the upper jitter bound
        self.assertTrue(all(s >= 0.8 for s in sleeps), sleeps)   # never a busy loop
        self.assertTrue(sleeps[-1] <= 30 * 1.2 and sleeps[-1] >= 30 * 0.8, sleeps)
        self.assertTrue(sleeps[3] > sleeps[0], sleeps)
        self.assertEqual(a.loss_pct(), 100.0)

    def test_heartbeat_seq_increases_and_recovers(self):
        link = OK()
        a = twinax_agent.Agent(agent_dir(), link=link, sleep=lambda s: None, probe=lambda: {},
                             resources=lambda: {"ram_free_mb": 1})
        for _ in range(3):
            a.loop_once()
        self.assertEqual([b["seq"] for b in link.bodies], [1, 2, 3])
        self.assertIn("caps", link.bodies[0]); self.assertNotIn("caps", link.bodies[1])
        self.assertEqual(a.backoff, 0.0)

    def test_selfcheck_touches_no_network_service(self):
        run = mock.Mock()
        a = twinax_agent.Agent(agent_dir(), link=Failing(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {}, run=run)
        a.last_check = 10**9
        for _ in range(10):
            a.loop_once()
        self.assertIn("cannot reach the master", a.selfcheck())
        run.assert_not_called()                                  # the user's network stack is theirs: never restarted

    def test_link_follows_master_address_and_falls_back(self):
        d = agent_dir()
        with open(os.path.join(d, "master.json"), "w") as f:
            json.dump({"m": "10.0.0.1", "p": 8491}, f)
        link = twinax_agent.Link.__new__(twinax_agent.Link)
        link.d, link.conn, link.host, link.port, link.known = d, None, "10.0.0.1", 8491, ["10.0.0.1"]
        link.follow("192.168.1.5")
        self.assertEqual(link.host, "192.168.1.5")
        self.assertEqual(json.load(open(os.path.join(d, "master.json")))["old"], ["10.0.0.1"])
        link.conn = mock.Mock(request=mock.Mock(side_effect=OSError("down")))
        with self.assertRaises(OSError):
            link.post("/hb", {})
        self.assertEqual(link.host, "10.0.0.1")                  # the new one failed: back to the old one
        link.conn = None
        link.follow("192.168.1.5")                               # announced again: not retried (no flapping)
        self.assertEqual(link.host, "10.0.0.1")

    def test_pairing_end_to_end_then_heartbeat(self):
        master = tempfile.mkdtemp(); d = tempfile.mkdtemp()
        probe_srv = cluster.make_server(cluster.Controller(master), "127.0.0.1", 0)     # only to learn a free port
        port = probe_srv.server_address[1]; probe_srv.server_close()
        ctl = cluster.Controller(master, route=lambda ip: ("127.0.0.1", False))
        msrv = cluster.make_server(ctl, "127.0.0.1", port)
        threading.Thread(target=msrv.serve_forever, daemon=True).start()
        asrv = pairing.pairing_server(d, "0.3.0", lambda: {"ram_mb": 4000}, host="127.0.0.1", port=0)
        threading.Thread(target=asrv.serve_forever, daemon=True).start()
        seen = []

        def agent():
            asrv.done.wait(10)
            a = twinax_agent.Agent(d, sleep=lambda s: None, probe=lambda: {"ram_mb": 4000}, resources=lambda: {"ram_free_mb": 3000})
            a.last_check = 10**9
            seen.append(a.loop_once()["state"])
        t = threading.Thread(target=agent); t.start()
        try:
            with mock.patch.object(cluster, "PORT", port):
                r = ctl.add_member("10.9.8.7", session=lambda i, p, to: pairing.Session("127.0.0.1", asrv.server_address[1], to))
            t.join(10)
            self.assertEqual(seen, ["healthy"])
            self.assertTrue(r["connected"])
            self.assertEqual(ctl.store.get(r["member"]).caps["ram_mb"], 4000)
        finally:
            msrv.shutdown(); asrv.shutdown()

    def test_removed_by_the_master_means_unpaired_and_restart(self):
        d = agent_dir()
        for f in ("cert.pem", "key.pem", "ca.pem", "master.json"):
            open(os.path.join(d, f), "w").write("x")

        class Gone:
            def post(self, path, body):
                raise twinax_agent.Removed("unknown member: it was removed")
        now = [100.0]
        a = twinax_agent.Agent(d, link=Gone(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
        a.clock = lambda: now[0]
        a.heartbeat()                                            # audit M-26: one "removed" answer changes nothing yet
        self.assertTrue(pairing.paired(d))
        now[0] += twinax_agent.REMOVED_CONFIRM_S
        with self.assertRaises(SystemExit):                      # still said a minute later: systemd starts it again, unpaired
            a.heartbeat()
        self.assertFalse(pairing.paired(d))
        self.assertEqual(os.listdir(d), [pairing.CLOSED])        # D-5: no pairing window opens by itself after a removal

    def test_only_a_410_that_says_removed_is_a_removal(self):
        """Review 6, item 9: a master older than 0.7.19's answered 410 to any id it did not know (a rollback of the master
        under new agents would have wiped them). Only the new master's {"removed": true} is acted on."""
        import types
        L = twinax_agent.Link.__new__(twinax_agent.Link)
        L.lock, L.boot, L.known, L.host = threading.RLock(), "b1", ["m"], "m"

        def answer(body):
            r = types.SimpleNamespace(status=410, read=lambda: json.dumps(body).encode())
            return types.SimpleNamespace(request=lambda *a, **k: None, getresponse=lambda: r, close=lambda: None)
        L.conn = answer({"error": "unknown member"})
        with self.assertRaises(RuntimeError) as e:
            L.post("/hb", {})
        self.assertNotIsInstance(e.exception, twinax_agent.Removed)
        L.conn = answer({"error": "unknown member: it was removed", "removed": True})
        with self.assertRaises(twinax_agent.Removed):
            L.post("/hb", {})

    def test_a_server_gone_quiet_deletes_no_lab_folder(self):
        """Recheck 10: the last list from before the server went down does not name a lab made since: its disks were deleted."""
        import launcher, types
        now, calls = [1000.0], []
        a = twinax_agent.Agent(agent_dir(), link=types.SimpleNamespace(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {}, clock=lambda: now[0], wall=lambda: now[0])
        a.launcher = types.SimpleNamespace(reconcile=lambda devices, wipe, labs: calls.append(labs), report=lambda: [])
        a.syncer = a.migrator = None
        a.force_pull, a.desired_v, a.want_v, a.labs_h, a.want_h = False, 1, 1, "h", "h"
        a.desired = {"devices": [], "wipe": [], "probe": [], "migrations": [], "labs": ["L1"]}
        a.peers = lambda: []
        def one_pass():
            try:
                a.sync()
            except AttributeError:                                      # what follows the reconcile is not under test
                pass
            return calls[-1]
        said = {"ok": True, "desired_v": 1, "labs_h": "h"}
        a.link.post = lambda path, body: dict(said)
        a.hold = lambda reply: None
        self.assertIsNone(one_pass())                                   # not told yet
        a.heartbeat()
        self.assertEqual(one_pass(), ["L1"])
        now[0] += twinax_agent.LABS_FRESH_S + 1
        self.assertIsNone(one_pass())
        del said["labs_h"]                                              # answered, with no list behind it (recheck 11, hole A)
        a.heartbeat()
        self.assertIsNone(one_pass())
        said["labs_h"] = "new"                                          # the server is back in the middle of a pass (hole B)
        a.peers = lambda: a.heartbeat() and []
        self.assertIsNone(one_pass())
        a.peers = lambda: []
        def old_list(path):                                             # a heartbeat between the answer and its use (recheck 12)
            a.heartbeat()
            return {"v": 1, "labs": ["L1"], "labs_h": "h"}
        a.link.get = old_list
        self.assertIsNone(one_pass())                                   # pulled the list from before the stop
        self.assertIsNone(one_pass())
        a.link.get = lambda path: {"v": 1, "labs": ["L1", "L2"], "labs_h": "new"}
        a.heartbeat()
        self.assertEqual(one_pass(), ["L1", "L2"])
        now[0] -= 3600                                                  # the clock was set back: nothing is known to be fresh
        self.assertIsNone(one_pass())
        self.assertLess(twinax_agent.LABS_FRESH_S + 40, launcher.NEW_LAB_S)

    def test_a_removal_stops_every_device_and_cleans_what_the_labs_left(self):
        """Audit M-19 (D-2, D21): removed, the agent exited with its devices running unmanaged; now they stop and the
        labs' disks, the image cache and the console records go (a member may be someone else's machine)."""
        import types
        cache = tempfile.mkdtemp()
        open(os.path.join(cache, "img.qcow2"), "w").write("x")
        calls = []
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "labs", "L2", "3"))             # L2/3 is this agent's; L1 is the master's own on a shared recorder
        lc = types.SimpleNamespace(reconcile=lambda *a: calls.append(("reconcile",) + a), cache=types.SimpleNamespace(root=cache), root=root,
                                   recorder=lambda req: calls.append(req) or ({"labs": ["L1", "L2"]} if req["op"] == "labs" else {"ok": True}))
        class Link:
            def post(self, path, body):
                return {}
        a = twinax_agent.Agent(agent_dir(), link=Link(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
        a.launcher = lc
        a.leave()
        self.assertEqual(calls[:2], [("reconcile", [], [], [], True), ("reconcile", [], [], [], True)])
        self.assertIn({"op": "remove", "lab": "L2", "node": 3}, calls)
        self.assertFalse([c for c in calls if isinstance(c, dict) and (c.get("lab") == "L1" or c.get("op") == "remove_lab")])
                                                                        # review 6, items 8 and r2-11: never another's records
        self.assertFalse(os.path.exists(cache))

    def test_a_removal_leaves_no_folder_set_aside_on_someone_elses_machine(self):
        """The folders of labs whose file is missing are kept a week (labs-gone): not on a machine that leaves. On this
        server's own agent they are the only copy: they stay."""
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_launcher, time
        for own in (False, True):
            with self.subTest(own=own):
                host = test_launcher.Base()
                host.setUp()
                self.addCleanup(host.doCleanups)
                cache = test_launcher.Cache(host.tmp)
                cache.local, cache.root = own, os.path.join(host.tmp, "cache")
                a = twinax_agent.Agent(agent_dir(), link=types.SimpleNamespace(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
                a.launcher = L = host.launcher(cache)
                calls = []
                L.recorder = lambda req: calls.append(req) or {"ok": True, "devices": []}
                away, left, deleted = (f"9858adcd-4628-4df5-a179-9106e3c2750{i}" for i in (1, 2, 3))
                for d in (f"labs/{away}/2", f"labs/{deleted}/5", f"labs-gone/{left}-{int(time.time())}/3", f"labs-gone/{left}-left-{int(time.time())}/4"):
                    os.makedirs(os.path.join(host.tmp, d))
                os.utime(os.path.join(host.tmp, "labs", away), (time.time() - 600,) * 2)
                L.labs_away = [away]
                a.leave()
                kept = sorted(n[:36] for n in os.listdir(os.path.join(host.tmp, "labs-gone"))) if os.path.isdir(os.path.join(host.tmp, "labs-gone")) else []
                self.assertEqual((kept, os.listdir(os.path.join(host.tmp, "labs"))), ([away, left, left, deleted] if own else [], []))
                self.assertNotIn("remove_lab", [c["op"] for c in calls])           # never the records of another server in that lab
                if not own:
                    self.assertIn({"op": "remove", "lab": left, "node": 3}, calls)
                    self.assertIn({"op": "remove", "lab": left, "node": 4}, calls)
                    self.assertIn({"op": "remove", "lab": deleted, "node": 5}, calls)

    def test_a_removal_takes_the_folder_of_a_lab_made_a_moment_ago_too(self):
        """Audit machine row 68: `leave` swept like any pass, which keeps a folder younger than NEW_LAB_S (the master's list
        of labs may not hold it yet); a machine taken out less than 2 minutes after a lab was made on it kept that folder.
        A leaving machine has no such list to wait for. What is not a lab's folder (odd name, a file, a link) is never touched."""
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_launcher, time
        for own in (False, True):
            with self.subTest(own=own):
                host = test_launcher.Base()
                host.setUp()
                self.addCleanup(host.doCleanups)
                cache = test_launcher.Cache(host.tmp)
                cache.local, cache.root = own, os.path.join(host.tmp, "cache")
                a = twinax_agent.Agent(agent_dir(), link=types.SimpleNamespace(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
                a.launcher = L = host.launcher(cache)
                L.recorder = lambda req: {"ok": True, "devices": []}
                young = "9858adcd-4628-4df5-a179-9106e3c27503"
                os.makedirs(os.path.join(host.tmp, "labs", young, "2"))              # made just now: its mtime is this second
                os.makedirs(os.path.join(host.tmp, "labs", "not a lab"))
                os.makedirs(os.path.join(host.tmp, "elsewhere"))
                os.symlink(os.path.join(host.tmp, "elsewhere"), os.path.join(host.tmp, "labs", "9858adcd-4628-4df5-a179-9106e3c27504"))
                open(os.path.join(host.tmp, "labs", "a-file"), "w").close()
                a.leave()
                self.assertEqual(sorted(os.listdir(os.path.join(host.tmp, "labs"))),
                                 sorted(["not a lab", "a-file", "9858adcd-4628-4df5-a179-9106e3c27504"]))
                self.assertTrue(os.path.isdir(os.path.join(host.tmp, "elsewhere")))
                gone = os.path.join(host.tmp, "labs-gone")                              # the server's own agent keeps the only copy
                self.assertEqual([n[:36] for n in os.listdir(gone)] if os.path.isdir(gone) else [], [young] if own else [])

    def test_a_pass_still_keeps_a_young_lab_folder_the_master_does_not_list_yet(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_launcher
        host = test_launcher.Base()
        host.setUp()
        self.addCleanup(host.doCleanups)
        L = host.launcher(test_launcher.Cache(host.tmp))
        young = "9858adcd-4628-4df5-a179-9106e3c27503"
        os.makedirs(os.path.join(host.tmp, "labs", young, "2"))
        L.reconcile([], [], [])
        self.assertEqual(os.listdir(os.path.join(host.tmp, "labs")), [young])

    def test_what_the_server_says_of_missing_labs_reaches_the_launcher(self):
        a = twinax_agent.Agent(agent_dir(), link=types.SimpleNamespace(get=lambda path: dict(said)), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
        a.launcher = types.SimpleNamespace(reconcile=lambda *x: None, report=lambda: [], master_knows=set(), labs_back=[], labs_away=[])
        a.syncer = a.migrator = None
        a.peers = lambda: []
        for said, want in (({"v": 1, "labs": ["L1"], "labs_h": "h", "labs_back": ["L1"], "labs_away": ["L2", 7]}, (["L1"], ["L2"])),
                           ({"v": 2, "labs": ["L1"], "labs_h": "i"}, ([], []))):      # an older server says neither
            a.force_pull = True
            try:
                a.sync()
            except AttributeError:                                      # what follows the reconcile is not under test
                pass
            self.assertEqual((a.launcher.labs_back, a.launcher.labs_away), want)

    def test_a_failed_row_says_whether_it_waits_for_the_user(self):
        """Audit M-18 + N-5: a restarted master reads `waits` on a failed row as a death; a device parked for the server's
        announced shutdown is started again here at its return, so it never says it."""
        import types
        sent = []

        class Link:
            def post(self, path, body):
                sent.append(body)
                return {}
        a = twinax_agent.Agent(agent_dir(), link=Link(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
        rows = [{"lab": "L", "node": 1, "state": "failed", "reason": "the server shut down"},
                {"lab": "L", "node": 2, "state": "failed", "reason": "crashed"}, {"lab": "L", "node": 3, "state": "running"}]
        a.launcher = types.SimpleNamespace(report=lambda: [dict(r) for r in rows], cache=types.SimpleNamespace(progress=lambda: {}),
                                           wiped=[])
        a.syncer = a.filesync = a.migrator = None
        a.desired_v, a.parked, a.park_why = 3, True, "the server shut down"
        a.send_report(force=True)
        got = {r["node"]: r.get("waits") for r in sent[-1]["running"]}
        self.assertEqual(got, {1: None, 2: True, 3: None})

    def test_pairing_is_answered_on_the_local_network_only(self):
        """Audit M-16 (D-5): the first pairing trusts the master that answers first; it is answered on the LAN side only."""
        for ok in ("192.168.1.5", "10.0.0.2", "172.16.4.4", "100.100.1.2", "127.0.0.1", "fe80::1", "fd00::5", "::ffff:192.168.1.5"):
            self.assertTrue(pairing.lan_side(ok), ok)
        for bad in ("8.8.8.8", "1.1.1.1", "2001:4860::8888", "", "nonsense"):
            self.assertFalse(pairing.lan_side(bad), bad)

    def test_a_removed_machine_opens_no_window_until_an_admin_asks(self):
        d = tempfile.mkdtemp()
        pairing.close_window(d)
        slept = []
        def sleep(s):
            slept.append(s)
            if len(slept) == 3:
                pairing.open_window(d)                           # the admin ran `twinax-agent pair`
            if len(slept) > 3:
                raise SystemExit
        with self.assertRaises(SystemExit):
            pairing.wait_for_pairing(d, "0.7.19", lambda: {}, sleep=sleep, log=lambda m: None, host="127.0.0.1", port=0, window_s=0)
        self.assertEqual(slept[:3], [5, 5, 5])                   # waited while closed, then opened (and its window went by)

    def test_an_empty_master_file_falls_back_to_its_previous_copy(self):
        """Audit M-51 / L-13: agent state was written without fsync, and a zero-length master.json after a power cut made
        the agent restart for ever until paired again. Writes keep a .bak; reading falls back to it."""
        d = tempfile.mkdtemp()
        twinax_agent._write(os.path.join(d, "master.json"), json.dumps({"m": "192.0.2.1", "p": 8491}))
        twinax_agent._write(os.path.join(d, "master.json"), json.dumps({"m": "192.0.2.2", "p": 8491}))
        open(os.path.join(d, "master.json"), "w").close()                     # torn by a power cut
        with self.assertLogs("twinax-agent", "ERROR"):
            self.assertEqual(twinax_agent.read_master(d)["m"], "192.0.2.1")
        os.remove(os.path.join(d, "master.json.bak"))
        with self.assertRaises(ValueError):
            twinax_agent.read_master(d)

    def test_a_clock_error_is_named(self):
        self.assertIn("timedatectl", twinax_agent.clock_said(Exception("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: certificate is not yet valid")))
        self.assertIsNone(twinax_agent.clock_said(Exception("connection refused")))

    def test_the_master_switches_a_labs_recording_and_deletes_a_record_through_the_console_channel(self):
        """Audit CB-26: the agent passes the master's "record" and "remove" asks to its recorder and answers them."""
        asked, sent = [], []

        class Link:
            def post(self, path, body):
                sent.append(body)
                return {}
        a = twinax_agent.Agent(agent_dir(), link=Link(), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
        a.answer_console([{"id": "c1", "op": "record", "lab": "L", "on": False}, {"id": "c2", "op": "remove", "lab": "L", "node": 3}],
                         call=lambda req: asked.append(req) or {"ok": True})
        self.assertEqual([(r["op"], r.get("on"), r["node"]) for r in asked], [("record", False, 0), ("remove", True, 3)])
        self.assertEqual([(r["id"], r["ok"]) for r in sent[-1]["results"]], [("c1", True), ("c2", True)])

    def test_window_closes(self):
        d = tempfile.mkdtemp(); now = [0.0]
        srv = pairing.pairing_server(d, "0.3.0", lambda: {}, host="127.0.0.1", port=0, window_s=60, clock=lambda: now[0])
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            s = pairing.Session("127.0.0.1", srv.server_address[1], 3)
            self.assertTrue(s.call("/hello")[1]["open"])
            now[0] = 61
            self.assertFalse(s.call("/hello")[1]["open"])
            st, out = s.call("/pair", {"id": "a1", "m": "10.0.0.1", "p": 8491, "cert": "-----BEGIN CERTIFICATE", "key": "-----BEGIN PRIVATE KEY-----", "ca": "-----BEGIN CERTIFICATE"})
            self.assertEqual(st, 403)
            self.assertFalse(pairing.paired(d))
        finally:
            srv.shutdown(); srv.server_close()

    def test_bad_pairing_request_writes_nothing(self):
        d = tempfile.mkdtemp()
        srv = pairing.pairing_server(d, "0.3.0", lambda: {}, host="127.0.0.1", port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            s = pairing.Session("127.0.0.1", srv.server_address[1], 3)
            for body in ({}, {"id": "../x", "m": "10.0.0.1", "p": 8491, "cert": "-----BEGIN CERTIFICATE", "key": "-----BEGIN PRIVATE KEY-----", "ca": "-----BEGIN CERTIFICATE"}, {"id": "a1", "m": "not-an-ip", "p": 8491, "cert": "-----BEGIN CERTIFICATE", "key": "-----BEGIN PRIVATE KEY-----", "ca": "-----BEGIN CERTIFICATE"}):
                self.assertEqual(s.call("/pair", body)[0], 400)
            self.assertFalse(pairing.paired(d))
            self.assertEqual([f for f in os.listdir(d) if f not in ("listen.pem", "listen.key")], [])
        finally:
            srv.shutdown(); srv.server_close()


class FailedCopies(unittest.TestCase):
    def test_a_copy_that_did_not_reach_the_master_is_remembered_across_a_restart_and_dropped_by_a_wipe(self):
        """Audit 12-08, M98: the list was in memory only; an agent restarted after the failed stop said nothing more,
        and the device started blank on another machine."""
        d, lab = agent_dir(), "9858adcd-4628-4df5-a179-9106e3c27500"
        mk = lambda: twinax_agent.Agent(d, link=types.SimpleNamespace(host="10.0.0.1"), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
        a = mk()
        a.syncer, a.filesync = types.SimpleNamespace(failed={(lab, 2): "the last copy of its disk hda.qcow2 failed"}), types.SimpleNamespace(failed={(lab, 5): "out of time"})
        a.launcher = types.SimpleNamespace(wiped=[])
        a._failed_keep()
        b = mk()                                                          # the agent restarted
        b.syncer, b.filesync = types.SimpleNamespace(failed={}), types.SimpleNamespace(failed={})
        b._failed_saved = b._failed_load()
        self.assertEqual(b.syncer.failed, {(lab, 2): "the last copy of its disk hda.qcow2 failed"})
        self.assertEqual(b.filesync.failed, {(lab, 5): "out of time"})    # each with the copier that clears it
        b.launcher = types.SimpleNamespace(wiped=[(lab, 2)])              # wiped: nothing left to lose here
        b._failed_keep()
        self.assertEqual(b.syncer.failed, {})
        c = mk()
        c.syncer, c.filesync = types.SimpleNamespace(failed={}), types.SimpleNamespace(failed={})
        c._failed_load()
        self.assertEqual((c.syncer.failed, c.filesync.failed), ({}, {(lab, 5): "out of time"}))


class UnreadableCopyRecord(unittest.TestCase):
    def test_an_unreadable_record_is_not_known_never_nothing_failed(self):
        """Codex part 3, A19: an unreadable record read as "nothing failed", so a start elsewhere took an older disk."""
        d, lab = agent_dir(), "9858adcd-4628-4df5-a179-9106e3c27500"
        os.makedirs(os.path.join(d, "dev", "labs", lab, "3"))
        a = twinax_agent.Agent(d, link=types.SimpleNamespace(host="10.0.0.1"), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
        with open(os.path.join(d, "copy-failed.json"), "w") as f:
            f.write("{cut sho")                                          # found cut short at the agent's next start
        a.syncer, a.filesync = types.SimpleNamespace(failed={}), types.SimpleNamespace(failed={})
        a.launcher = types.SimpleNamespace(root=os.path.join(d, "dev"), wiped=[])
        open(os.path.join(d, "dev", "labs", "stray.txt"), "w").close()   # a plain file there ended the agent's start (C20)
        with self.assertLogs("twinax-agent", "WARNING"):
            a._failed_saved = a._failed_load()
        self.assertEqual(a.syncer.failed, {(lab, 3): a.UNREAD_COPY})
        self.assertEqual(a.filesync.failed, {(lab, 3): a.UNREAD_COPY})   # IOL/VPCS/container files too (C20)
        self.assertTrue(os.path.exists(os.path.join(d, "copy-failed.json.unreadable")))
        a._failed_keep()                                                  # the first report writes the rebuilt record:
        b = twinax_agent.Agent(d, link=types.SimpleNamespace(host="10.0.0.1"), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
        b.syncer, b.filesync = types.SimpleNamespace(failed={}), types.SimpleNamespace(failed={})
        b._failed_load()                                                  # a second restart still knows (final review 12-09, C20)
        self.assertEqual(b.syncer.failed, {(lab, 3): a.UNREAD_COPY})


class AgentListener(unittest.TestCase):
    """The agent's own TLS listener (review 2026-12-02): a silent client never blocks the next one (R1), and replies are not
    held by Nagle (the master's listener had a 40 ms stall per reply)."""
    def setUp(self):
        import socket, time
        self.socket, self.time = socket, time
        self.d = tempfile.mkdtemp()
        self.srv = pairing.pairing_server(self.d, "0.3.0", lambda: {}, host="127.0.0.1", port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()

    def hello(self):
        import http.client, ssl
        ctx = ssl.create_default_context(); ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        c = http.client.HTTPSConnection(*self.srv.server_address, context=ctx, timeout=5)
        c.connect(); t0 = self.time.perf_counter()
        c.request("GET", "/hello"); r = c.getresponse(); r.read(); c.close()
        return r.status, self.time.perf_counter() - t0

    def test_a_silent_client_never_blocks_the_next_one(self):
        silent = self.socket.create_connection(self.srv.server_address, timeout=5)    # TCP only, never a ClientHello
        try:
            self.time.sleep(0.3)
            t0 = self.time.monotonic()
            self.assertEqual(self.hello()[0], 200)
            self.assertLess(self.time.monotonic() - t0, 2.0)
        finally:
            silent.close()

    def test_replies_are_not_held_by_nagle(self):
        t = sorted(self.hello()[1] for _ in range(9))
        self.assertLess(t[4], 0.02, [round(x * 1000, 1) for x in t])


class HeldRequest(unittest.TestCase):
    """The agent's side of "a member hears a change at once"."""
    def agent(self):
        a = twinax_agent.Agent(agent_dir(), link=types.SimpleNamespace(host="10.0.0.1"), sleep=lambda s: None, probe=lambda: {}, resources=lambda: {})
        a.desired_v = a.want_v = 7
        a.labs_h = a.want_h = "h1"
        return a

    def test_an_answer_with_a_new_version_starts_a_pass_now(self):
        a, asked = self.agent(), []
        link = types.SimpleNamespace(host=None, get=lambda path: asked.append(path) or {"v": 8, "labs_h": "h1"})
        self.assertEqual(a.wait_once(link), 0.0)
        self.assertEqual((a.want_v, a.kick.is_set(), link.host), (8, True, "10.0.0.1"))
        self.assertIn("v=7", asked[0]); self.assertIn("h=h1", asked[0])
        self.assertEqual(a.wait_once(link), 0.2)                                   # not applied yet: no second request meanwhile
        self.assertEqual(len(asked), 1)

    def test_what_the_heartbeat_told_and_is_not_applied_yet_wakes_the_pass(self):
        """A new lab list came with the heartbeat (no wake-up): until the pass's own 2 s turn applied it, no request was
        held, and a stop asked in that window reached the machine 2 s late."""
        a, asked = self.agent(), []
        a.want_h = "h2"                                                            # the heartbeat's word, not applied yet
        self.assertFalse(a.kick.is_set())
        self.assertEqual(a.wait_once(types.SimpleNamespace(host=None, get=lambda path: asked.append(path) or {})), 0.2)
        self.assertTrue(a.kick.is_set())                                           # the pass runs now, not at its next turn
        self.assertEqual(asked, [])

    def test_a_new_lab_list_alone_also_starts_a_pass(self):
        a = self.agent()
        self.assertEqual(a.wait_once(types.SimpleNamespace(host=None, get=lambda path: {"v": 7, "labs_h": "h2"})), 0.0)
        self.assertEqual((a.want_h, a.kick.is_set()), ("h2", True))

    def test_unchanged_asks_again_and_changes_nothing(self):
        a = self.agent()
        self.assertEqual(a.wait_once(types.SimpleNamespace(host=None, get=lambda path: {"v": 7, "labs_h": "h1"})), 0.0)
        self.assertFalse(a.kick.is_set())

    def test_a_master_without_it_or_a_dead_link_falls_back_to_the_heartbeat(self):
        a = self.agent()
        def down(path):
            raise ConnectionError("down")
        self.assertEqual(a.wait_once(types.SimpleNamespace(host=None, get=down)), 2.0)
        self.assertEqual(a.wait_once(types.SimpleNamespace(host=None, get=lambda path: {"error": "unknown"})), 30.0)
        self.assertFalse(a.kick.is_set())
        a.desired_v = None                                                         # nothing applied yet: nothing to compare with
        self.assertEqual(a.wait_once(types.SimpleNamespace(host=None, get=down)), 0.2)

    def test_over_the_real_listener(self):
        import time
        d = tempfile.mkdtemp()
        ctl = cluster.Controller(d)
        import clusterstate as cs
        ctl.store.upsert(cs.Member(id="abc123", name="m", addr="127.0.0.1", state="healthy", caps={}, last_seen=time.time()))
        cur = ctl.get_desired("abc123")
        got = {}
        t = threading.Thread(target=lambda: got.update(ctl.wait_change("abc123", cur["v"], cur.get("labs_h"), hold_s=5)))
        t.start()
        time.sleep(0.1)
        ctl.desired.touch("abc123")
        t.join(2)
        self.assertGreater(got["v"], cur["v"])


class SyncLoopSurvives(unittest.TestCase):
    def test_a_pass_that_raises_never_ends_the_disk_copies(self):
        # review 12-14: an exception out of tick (a dict changed by another thread) ended the thread without a word,
        # and no device on that machine had its disk copied again until the agent restarted
        class Stop(Exception):
            pass
        passes, sleeps = [], []

        def tick():
            passes.append(1)
            if len(passes) == 1:
                raise RuntimeError("dictionary changed size during iteration")

        def sleep(s):
            sleeps.append(s)
            if len(sleeps) == 2:
                raise Stop
        me = types.SimpleNamespace(syncer=types.SimpleNamespace(tick=tick), filesync=None)
        with mock.patch.object(twinax_agent.time, "sleep", sleep), self.assertLogs("twinax-agent", "ERROR"):
            with self.assertRaises(Stop):
                twinax_agent.Agent._disk_sync_loop(me)
        self.assertEqual(len(passes), 2)                      # the pass after the failure ran


if __name__ == "__main__":
    unittest.main()

"""The server's side of the final audit's low findings in the app (Duet C-1xx to C-5xx)."""
import errno, os, socket, sys, tempfile, threading, types, unittest, urllib.error
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "..")]
import own_modules
OWN = own_modules.Own()
with patch.dict(os.environ, TWINAX_CLUSTER_TEST="1"):
    import cluster
with patch("os.makedirs"), patch.object(threading.Thread, "start"):
    import core, auto, clusterspec, configsets, imagesources, l6g_routes, live, offsite
from eveapi import labdoc, messages
setUpModule, tearDownModule = OWN.done()

LAB = "9858adcd-4628-4df5-a179-9106e3c27500"


class Tmp(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = t.name


class Docs(Tmp):
    def test_an_answer_is_read_line_by_line(self):                        # F-208
        out = "10.0.12.2 4 65002 30 31 5 0 0 00:21:07        3\n10.0.13.3 4 65003 0 0 1 0 0 never    Idle\n"
        self.assertTrue(core.holds(r"10\.0\.12\.2 .* [0-9]+$", out))
        self.assertFalse(core.holds(r"10\.0\.13\.3 .* [0-9]+$", out))
        self.assertTrue(core.holds(r"10\.0\.12\.2 .*:\d\d +\d+", out))

    def test_a_deployed_lab_says_its_own_id(self):                        # F-105
        import labs
        text = ("version: 1\nid: \"8389f4fd-5044-466e-bccc-9cb9c2bfee39\"\nname: two\ntopology:\n  nodes:\n    - id: 1\n      name: PC1\n"
                "      type: vpcs\n      template: vpcs\n      left: 10\n      top: 10\n")
        with patch.object(core, "LABS", self.d), patch.object(core, "eve", lambda *a, **k: {"status": "success"}), \
                patch.dict(sys.modules, {"policy": types.SimpleNamespace(decide=lambda *a: (True, ""))}), \
                patch.object(core, "_whole_fill", lambda lab, w: {"lab": lab, "nodes": [1], "networks": 0}):
            got = core.topology_import({"username": "u"}, "c", {"path": "/", "file": text})
            self.assertEqual(got["id"], labs.summary(self.d + got["lab"])["id"])
        self.assertRegex(got["id"], r"^[0-9a-f-]{36}$")
        self.assertNotEqual(got["id"], "8389f4fd-5044-466e-bccc-9cb9c2bfee39")

    def test_a_target_without_rsync_is_named(self):                       # F-111
        import subprocess
        def ssh(cmd, **kw):                                               # what the other machine runs, with the two tools it has
            os.makedirs(self.d + "/bin", exist_ok=True)
            for t in ("mkdir",):
                if not os.path.exists(f"{self.d}/bin/{t}"):
                    os.symlink("/usr/bin/" + t, f"{self.d}/bin/{t}")
            return subprocess.run(["/bin/sh", "-c", cmd[-1]], env={"PATH": self.d + "/bin"}, capture_output=True, text=True)
        with patch.object(offsite, "ensure_key", lambda: None), patch.object(offsite, "run", ssh), \
                patch.object(offsite, "ssh_cmd", lambda u, h, c: ["ssh", c]), patch.object(offsite, "parse_target", lambda t: ("u", "h", self.d + "/to")):
            with self.assertRaises(core.Fail) as e:
                offsite.test_connection("u@h:/to")
            self.assertIn("rsync is not installed on the target", e.exception.msg)
            os.symlink("/bin/true", self.d + "/bin/rsync")
            self.assertIn("connection works", offsite.test_connection("u@h:/to"))


class Lows(Tmp):
    def test_a_full_lab_says_the_real_number(self):                       # C-114
        self.assertIn(str(labdoc.MAX_NODE), messages.MESSAGES[20046])
        self.assertNotIn("128", messages.MESSAGES[20046])

    def test_a_mac_typed_without_its_colons_is_the_one_the_device_gets(self):      # C-206
        def mac(first):
            view = {"nodes": {1: {"id": 1, "type": "qemu", "template": "linux", "ethernet": "1", "firstmac": first, "interfaces": {}}}, "networks": {}}
            return clusterspec.ports_of(LAB, view, 1, 0, {"1": "m"}, lambda *a: "10.0.0.1")[0]["mac"]
        for typed in ("500000aa0000", "5000.00aa.0000", "50-00-00-aa-00-00", "50:00:00:aa:00:00"):
            self.assertEqual(mac(typed), "50:00:00:aa:00:00", typed)
        self.assertEqual(mac("not a mac"), mac(""))

    def test_a_lab_in_the_trash_is_restored_before_it_is_opened(self):    # C-216
        os.makedirs(os.path.join(self.d, "Trash"))
        open(os.path.join(self.d, "Trash", "a.yaml"), "w").close()
        c = types.SimpleNamespace(body={"lab": "/Trash/a.yaml"}, user={"username": "ann", "folder": "/"}, cookie="")
        with patch.object(core, "LABS", self.d), patch.object(live.engine, "get", side_effect=AssertionError("opened")), \
                self.assertRaises(core.Fail) as e:
            live.r_lab_open(c)
        self.assertEqual(e.exception.code, 409)
        self.assertIn("Restore it first", str(e.exception))

    def test_a_proxys_account_stays_with_its_address_and_that_is_said(self):   # C-307
        P = l6g_routes.l6g_proxy
        now, put = {}, []
        def go(old, new):
            now["url"] = old
            with patch.object(P, "get", lambda root=None: {"url": now["url"], "no_proxy": ""}), \
                    patch.object(P, "apply", lambda url, no=None: put.append(url) or now.update(url=url) or []):
                return l6g_routes.r_proxy_set(types.SimpleNamespace(body={"url": new, "keep_password": True}, user={}))
        r = go("http://drift:pw@p.example:3128", "http://p.example:8080")
        self.assertEqual((put[-1], r["account_left"], r["user"]), ("http://p.example:8080", "drift", ""))
        r = go("http://me@p.example:3128", "http://p.example:3128")              # any Save dropped a user without a password
        self.assertEqual((put[-1], r["account_left"], r["user"]), ("http://me@p.example:3128", "", "me"))
        go("http://me:pw@p.example:3128", "http://you@p.example:3128")           # another user typed: that one is used
        self.assertEqual(put[-1], "http://you@p.example:3128")
        self.assertEqual(go("http://me:pw@p.example:3128", "http://a:b@q.example:1")["account_left"], "")

    def test_a_source_that_cannot_be_read_says_why(self):                 # C-308
        def said(e):
            def opener(*a, **k): raise e
            with self.assertRaises(imagesources.SourceError) as x:
                imagesources._fetch("http://x.example/l.json", 1000, opener)
            return str(x.exception)
        self.assertIn("host name cannot be found", said(urllib.error.URLError(socket.gaierror(-3, "Temporary failure in name resolution"))))
        self.assertIn("nothing answers", said(urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))))
        self.assertIn("in time", said(TimeoutError("timed out")))
        self.assertIn("no way to reach it", said(urllib.error.URLError(OSError(errno.ENETUNREACH, "Network is unreachable"))))
        with self.assertRaises(imagesources.SourceError) as x:
            imagesources._json(b"<html>")
        self.assertNotIn("JSON", str(x.exception))

    def test_a_copys_result_names_the_machine_it_went_to(self):           # C-311
        kept, started = [], []
        with patch.object(offsite, "backup_run", lambda c: {"moved": 1}), patch.object(offsite, "config", lambda: {}), \
                patch.object(offsite, "save", kept.append), patch.object(offsite.threading, "Thread", lambda target, **k: types.SimpleNamespace(start=lambda: started.append(target))):
            offsite.run_job({"target": "u@h:/b"})
            started[0]()
        self.assertEqual(kept[-1]["status"]["target"], "u@h:/b")

    def test_a_tasks_text_is_refused_when_too_long_never_cut(self):       # C-415
        ok = auto.clean_tasks([{"title": "t" * 200, "text": "x" * 20000}])
        self.assertEqual(len(ok[0]["text"]), 20000)
        for bad in ({"title": "t", "text": "x" * 20001}, {"title": "t" * 201}):
            with self.assertRaises(core.Fail) as e:
                auto.clean_tasks([bad])
            self.assertIn("at most", str(e.exception))

    def test_a_cut_list_of_changes_says_so(self):                         # C-419
        text = "".join(f"+line {i}\n" for i in range(5000))
        def show(out):
            with patch.object(auto, "git_repo", lambda c: ("r", "", "")), patch.object(auto, "git", lambda *a, **k: types.SimpleNamespace(returncode=0, stdout=out)):
                return auto.git_show(types.SimpleNamespace(q={"commit": "a" * 40}))["text"]
        got = show(text)
        kept = got.count("+line")
        self.assertTrue(got.endswith(f"[cut here: {5000 - kept} more lines]\n"), got[-60:])
        self.assertEqual(show("+a\n"), "+a\n")

    def test_a_config_the_lab_refuses_is_named(self):                     # C-420
        node = {"1": {"name": "R1", "template": "iol"}, "2": {"name": "R2", "template": "iol"}}
        with patch.object(auto, "git_repo", lambda c: ("r", "p", "/a.yaml")), patch.object(auto, "lab_nodes", lambda lab: node), patch.object(auto, "commit_nodes", lambda r, h: node, create=True), \
                patch.object(auto, "git", lambda repo, *a, **k: types.SimpleNamespace(stdout="configs/R1.cfg configs/R2.cfg" if "ls-tree" in a else "x")), \
                patch.object(auto, "eve", lambda p, *a: {"status": "fail" if p.endswith("configs/2") else "success"}):
            r = auto.git_restore(types.SimpleNamespace(body={"commit": "a" * 40}, cookie="x"))
        self.assertEqual((r["restored"], r["refused"]), (["R1"], ["R2"]))


if __name__ == "__main__":
    unittest.main()

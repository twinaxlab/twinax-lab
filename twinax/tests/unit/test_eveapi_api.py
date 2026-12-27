"""The EVE-compatible API beyond the recorded calls: sign-in with an old password, sessions, pods, the policy asked before
every call, labs kept in twinax's own format, and the edges a script must never be able to use (paths out of the labs
folder, archives that write elsewhere)."""
import hashlib, importlib.util, io, json, os, re, shutil, sys, tempfile, threading, time, types, unittest, zipfile
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, ROOT)
import accounts, unl


def load(name, path, **kw):
    spec = importlib.util.spec_from_file_location(name, path, **kw)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


api = sys.modules.get("twx_eveapi") or load("twx_eveapi", os.path.join(ROOT, "eveapi", "__init__.py"),
                                            submodule_search_locations=[os.path.join(ROOT, "eveapi")])
DEFS = {"vpcs": {"type": "vpcs", "config_script": "embedded", "description": "Virtual PC (VPCS)", "name": "VPC", "icon": "Desktop.png", "ethernet": 1},
        "vios": {"type": "qemu", "config_script": "config_vios.py", "description": "Cisco vIOS Router", "name": "vIOS", "cpulimit": 1,
                 "icon": "Router.png", "cpu": 1, "ram": 1024, "ethernet": 4, "console": "telnet", "qemu_arch": "x86_64", "qemu_version": "2.4.0",
                 "qemu_options": "-nographic"},
        "svc-dns": {"type": "docker", "description": "a twinax light type"}}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="eveapi-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        api.api.FAILS.clear()                                   # sign-in failures are the process's: each test starts clean
        api.api.REFUSED.clear()
        self.labs, self.data = os.path.join(self.dir, "labs"), os.path.join(self.dir, "data")
        os.makedirs(self.labs)
        os.makedirs(self.data)
        p = patch.multiple(accounts, PATH=os.path.join(self.data, "accounts.json"), SESSIONS=os.path.join(self.data, "sessions.json"),
                           SHARED=os.path.join(self.data, "shared_pods.json"))
        p.start()
        self.addCleanup(p.stop)
        accounts.forget()
        self.addCleanup(accounts.forget)
        # the backend's role, account and day-0 calls take the loaded modules: their files are this test's, never the
        # server's /var/lib/twinax/data (step evaluation 3, 12-11: role calls wrote the real policy.json.lock)
        import day0files
        for p in [patch.object(day0files, "_store", day0files.Store(os.path.join(self.data, "engine", "day0")))] + (
                [patch.object(sys.modules["policy"], "POLICY", os.path.join(self.data, "policy.json")),
                 patch.dict(sys.modules["policy"]._cache, {"mtime": None, "data": {"users": {}}})]
                if "policy" in sys.modules else []):
            p.start()
            self.addCleanup(p.stop)
        self.up, self.verdict, self.stopped = set(), ["absent"], []
        self.be = api.Backend(labs=self.labs, data=self.data, _definitions=lambda: DEFS, icon_ok=lambda n: True, container_images=lambda: [], lab_stop=lambda rel, doc, user: None, lab_forget=lambda lab_id: None,
                              icons=lambda: {"Router.png": "Router.png"}, running=lambda tenant, lab_id: set(self.up), power=self.power,
                              decide=lambda u, m, path, bp: None if self.verdict[0] == "absent" else self.verdict[0](u, m, path, bp),
                              _folder=lambda kind: ["vios-15.6", "vios-15.9", "viosl2-1"] if kind == "qemu" else [])
        self.cookie = None

    def power(self, verb, rel, doc, user, ids):
        self.stopped.append((verb, ids))
        for n in ids or []:
            self.up.discard(n) if verb != "start" else self.up.add(n)
        return 0

    def ask(self, method, path, body=None, cookie=None, headers=None, raw=None):
        h = {"cookie": self.cookie if cookie is None else cookie, "host": "lab.example:80", "content-type": "application/json", **(headers or {})}
        r = api.handle(api.Request(method, path, headers=h, body=raw if raw is not None else (json.dumps(body).encode() if body is not None else b""),
                                   client="10.9.8.7"), self.be)
        try:
            return r.status, json.loads(r.body or b"{}"), r
        except ValueError:
            return r.status, None, r

    def sign_in(self, user="admin", password="pw", **more):
        st, d, r = self.ask("POST", "/api/auth/login", {"username": user, "password": password, **more}, cookie="")
        if st == 200:
            self.cookie = dict(r.headers)["Set-Cookie"].split(";")[0]
        return st, d

    def admin(self):
        accounts.add("admin", "pw", pod=0)
        self.assertEqual(self.sign_in()[0], 200)

    def lab(self, name="a", text=None):
        if text is None:
            self.assertEqual(self.ask("POST", "/api/labs", {"path": "/", "name": name, "version": "1"})[0], 200)
        else:
            with open(os.path.join(self.labs, name + ".yaml"), "w") as f:
                f.write(text)
        return f"/api/labs/{name}.unl"


class SignIn(Base):
    def test_a_lab_name_the_lab_list_allows_is_allowed_here_too(self):
        """Audit 12-13, C1-01: "v1.2" and "a+b" were refused here (60018/20001) while the app and the lab list allow them."""
        self.admin()
        for name in ("v1.2", "a+b"):
            self.lab(name)
        self.assertEqual(self.ask("POST", "/api/labs", {"path": "/", "name": "a/b", "version": "1"})[0], 400)
        here = os.path.join(os.path.dirname(__file__), "..", "..")
        rule = re.search(r'NAME_OK = re\.compile\(r"([^"]+)"\)', open(os.path.join(here, "labs.py")).read()).group(1)
        self.assertEqual(sys.modules["twx_eveapi.labdoc"].LAB_NAME.pattern, rule)
        self.assertIn(f're.fullmatch(r"{rule}", name or "")', open(os.path.join(here, "core.py")).read())

    def test_old_password_signs_in_is_upgraded_and_signs_in_again(self):
        accounts.import_users([{"username": "alice", "password": hashlib.sha256(b"s3cret").hexdigest(), "pod": 4, "name": "Alice"}])
        stored = lambda: json.load(open(accounts.PATH))["users"]["alice"]["password"]
        with open(accounts.PATH) as f:
            self.assertIn("sha256:", f.read())
        self.assertEqual(self.sign_in("alice", "s3cret")[0], 200)
        with open(accounts.PATH) as f:
            text = f.read()
        self.assertNotIn("sha256:", text)
        self.assertNotIn(hashlib.sha256(b"s3cret").hexdigest(), text)
        self.assertEqual(self.ask("GET", "/api/auth")[1]["data"]["tenant"], 4)             # its pod number came along
        self.assertEqual(self.sign_in("alice", "s3cret")[0], 200)

    def test_a_wrong_password_never_upgrades_and_never_signs_in(self):
        accounts.import_users([{"username": "alice", "password": hashlib.sha256(b"s3cret").hexdigest()}])
        with open(accounts.PATH) as f:
            before = f.read()
        st, d = self.sign_in("alice", "nope")
        self.assertEqual((st, d["status"], d["code"]), (500, "fail", 500))
        self.assertIsNone(self.cookie)
        with open(accounts.PATH) as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(self.sign_in("ghost", "x")[0], 500)
        self.assertEqual(self.sign_in("alice", 12345)[0], 500)                             # a number is its digits, as before

    def test_first_sign_in_gets_the_next_free_pod(self):
        accounts.add("admin", "pw", pod=0)
        accounts.add("b", "pw", pod=1)
        accounts.add("new", "pw")
        self.assertEqual(self.sign_in("new")[0], 200)
        me = self.ask("GET", "/api/auth")[1]["data"]
        self.assertEqual((me["tenant"], me["html5"], me["folder"], me["lab"], me["role"]), (2, 1, None, None, "admin"))
        self.assertEqual(self.sign_in("new", html5="-1")[0], 200)
        self.assertEqual(self.ask("GET", "/api/auth")[1]["data"]["html5"], 0)

    def test_an_expired_account_is_told_so(self):
        accounts.add("old", "pw", expiration=int(time.time()) - 10)
        st, d = self.sign_in("old")
        self.assertEqual((st, d["status"], d["message"]), (401, "unauthorized", "Authentication failed: user has been expired (90018)."))

    def test_either_cookie_name_and_sign_out(self):
        self.admin()
        value = self.cookie.split("=", 1)[1]
        self.assertEqual(self.ask("GET", "/api/auth", cookie=f"other=1; twinax_session={value}")[0], 200)
        self.assertEqual(self.ask("GET", "/api/auth", cookie="unetlab_session=not-a-session")[0], 401)
        st, d, r = self.ask("GET", "/api/auth/logout")
        self.assertEqual(st, 200)
        self.assertRegex([v for k, v in r.headers if k == "Set-Cookie"][0], r"^unetlab_session=; path=/; expires=.*; HttpOnly; SameSite=Strict$")
        self.assertEqual(self.ask("GET", "/api/auth")[0], 401)
        self.assertEqual(self.ask("GET", "/api/status")[0], 412)

    def test_the_cookie_is_httponly_samesite_and_carries_the_servers_name(self):
        accounts.add("admin", "pw", pod=0)
        st, d, r = self.ask("POST", "/api/auth/login", {"username": "admin", "password": "pw"}, cookie="")
        c = dict(r.headers)["Set-Cookie"]
        self.assertRegex(c, r"^unetlab_session=[0-9a-f-]{36}; domain=lab\.example; path=/api/; expires=\w{3}, \d\d-\w{3}-3600 [\d:]+ UTC; HttpOnly; HttpOnly; SameSite=Strict$")
        self.assertNotIn("Secure", c)                                                    # HTTP is the main door

    def test_a_session_left_alone_for_an_hour_has_ended(self):
        self.admin()
        now = time.time()
        with patch.object(accounts.time, "time", lambda: now + 3500):
            self.assertEqual(self.ask("GET", "/api/status")[0], 200)
        with patch.object(accounts.time, "time", lambda: now + 3500 + 3700):
            self.assertEqual(self.ask("GET", "/api/status")[0], 412)

    def test_concurrent_sign_ins(self):
        for i in range(6):
            accounts.import_users([{"username": f"u{i}", "password": hashlib.sha256(b"pw").hexdigest()}])
        got = []
        def one(i):
            st, d, r = self.ask("POST", "/api/auth/login", {"username": f"u{i}", "password": "pw"}, cookie="")
            c = dict(r.headers).get("Set-Cookie", "").split(";")[0]
            got.append((st, self.ask("GET", "/api/auth", cookie=c)[1].get("data", {}).get("username")))
        ts = [threading.Thread(target=one, args=(i % 6,)) for i in range(18)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(got), sorted((200, f"u{i % 6}") for i in range(18)))
        self.assertEqual(sorted(accounts.pod_of(f"u{i}") for i in range(6)), list(range(6)))

    def test_a_shared_pod_is_the_accounts_tenant(self):
        accounts.add("owner", "pw", pod=0)
        accounts.add("guest", "pw", pod=1)
        with open(accounts.SHARED, "w") as f:
            json.dump({"guest": {"pod": 0, "lab": "/x.unl"}}, f)
        self.sign_in("guest")
        me = self.ask("GET", "/api/auth")[1]["data"]
        self.assertEqual((me["tenant"], me["lab"]), (0, "/x.unl"))


class RefusedSaid(unittest.TestCase):
    def setUp(self):
        api.api.REFUSED.clear()
        self.addCleanup(api.api.REFUSED.clear)

    def test_a_refused_flood_is_said_once_a_minute_per_address_with_its_count(self):
        """Duet B2:5: each refused wrong sign-in wrote a journal line (29 000 in a minute); now one a minute per address,
        counted, whatever names it rotates (patch review 12-14, 1)."""
        lines = api.api.refused_lines
        self.assertEqual(lines("10.0.0.9", "nobody", 1000.0), [("10.0.0.9", "nobody", "refused (too many failures)")])
        self.assertEqual(sum(len(lines("10.0.0.9", f"user{i}", 1000.0 + i / 100)) for i in range(5000)), 0)  # 5000 names
        self.assertEqual(len(lines("10.0.0.8", "nobody", 1001.0)), 1)                     # another address: its own line
        (said,) = lines("10.0.0.9", "last", 1060.0)                                         # a minute on: 5000 + this one
        self.assertEqual(said[1], "last")
        self.assertIn("5001 times", said[2])

    def test_what_a_burst_left_unsaid_is_said_at_the_next_sign_in_and_when_the_table_is_trimmed(self):
        """Patch review 12-14, 2: a burst then silence lost its count; a trimmed entry lost its count."""
        lines = api.api.refused_lines
        lines("10.0.0.9", "a", 1000.0)
        for i in range(999):
            self.assertEqual(lines("10.0.0.9", "a", 1000.0 + i / 100), [])
        (said,) = api.api.refused_done("10.0.0.9")                                         # the next sign-in not refused
        self.assertIn("999 times", said[2])
        self.assertEqual(api.api.refused_done("10.0.0.9"), [])                               # said once
        with patch.object(api.api, "REFUSED_MAX", 3):
            for ip in ("1.0.0.1", "1.0.0.2", "1.0.0.3"):
                lines(ip, "x", 2000.0); lines(ip, "x", 2000.5)                              # each holds 1 unsaid
            out = lines("1.0.0.4", "x", 2001.0)                                             # full, none stale: all go
            self.assertEqual(sorted(a for a, _, _ in out), ["1.0.0.1", "1.0.0.2", "1.0.0.3", "1.0.0.4"])
            self.assertLessEqual(len(api.api.REFUSED), 3)


class Multipart(unittest.TestCase):
    def test_fields_and_file_and_a_big_upload_without_copies(self):
        """Duet B2:11: the whole body through the email parser held ~10x a 200 MiB import; split as bytes now."""
        b = "x1y2"
        body = (f"--{b}\r\nContent-Disposition: form-data; name=\"path\"\r\n\r\n/fold\r\n--{b}\r\nContent-Disposition: form-data; "
                f"name=\"file\"; filename=\"a.zip\"\r\nContent-Type: application/zip\r\n\r\n").encode() + b"PK\x03\x04\r\n--not-it\r\n" \
               + f"\r\n--{b}--\r\n".encode()
        want = {"path": "/fold", "file": {"name": "a.zip", "data": b"PK\x03\x04\r\n--not-it\r\n"}}
        self.assertEqual(api.api.multipart(f"multipart/form-data; boundary={b}", body), want)
        self.assertEqual(api.api.multipart(f'multipart/form-data; boundary="{b}"', body), want)
        self.assertEqual(api.api.multipart("multipart/form-data", body), {})                       # no boundary: nothing
        self.assertEqual(api.api.multipart(f"multipart/form-data; boundary={b}", body[:60]), {})    # a cut body: no half part
        b64 = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"p.png\"\r\nContent-Transfer-Encoding: base64\r\n\r\n"
               f"iVBORw0K\r\n--{b}--\r\n").encode()
        self.assertEqual(api.api.multipart(f"multipart/form-data; boundary={b}", b64)["file"]["data"], b"\x89PNG\r\n")
        import resource
        big = b"\0" * (64 << 20)
        body = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"big.zip\"\r\n\r\n").encode() + big + f"\r\n--{b}--\r\n".encode()
        r0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        self.assertEqual(len(api.api.multipart(f"multipart/form-data; boundary={b}", body)["file"]["data"]), len(big))
        self.assertLess(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - r0, 3 * 64 * 1024)  # kB: well under 3 copies


class Users(Base):
    def test_password_change_and_pod_edits(self):
        self.admin()
        self.assertEqual(self.ask("POST", "/api/users", {"username": "bob", "password": "pass-one", "role": "admin", "pod": "5"})[0], 201)
        self.assertEqual(self.ask("POST", "/api/users", {"username": "eve2", "password": "pass-eve2","role": "admin", "pod": "5"})[1]["message"], "Database error (90003).")
        self.assertIsNone(accounts.user("eve2"))
        self.assertEqual(self.ask("POST", "/api/users", {"username": "x"})[0], 400)
        self.assertEqual(self.ask("PUT", "/api/users/bob", {"password": "pass-two", "name": "Bob <b>", "pod": "6", "pexpiration": "-1"})[0], 200)
        u = self.ask("GET", "/api/users/bob")[1]["data"]
        self.assertEqual((u["name"], u["pod"], u["role"]), ("Bob &lt;b&gt;", 6, "admin"))
        self.assertEqual(self.sign_in("bob", "pass-one")[0], 500)
        self.assertEqual(self.sign_in("bob", "pass-two")[0], 200)
        self.sign_in()
        self.assertEqual(self.ask("PUT", "/api/users/bob", {"pod": "0"})[0], 500)          # the admin's pod: refused, nothing changed
        self.assertEqual(accounts.pod_of("bob"), 6)
        self.assertEqual(self.ask("PUT", "/api/users/bob", {"pod": ""})[0], 200)
        self.assertEqual(self.ask("GET", "/api/users/bob")[1]["data"]["pod"], -1)
        self.assertEqual(sorted(self.ask("GET", "/api/users/")[1]["data"]), ["admin", "bob"])
        self.assertEqual(self.ask("GET", "/api/users")[0], 404)                           # the old API had no such address

    def test_a_refused_new_account_is_said_with_its_own_reason(self):
        """Duet's round 3, C1-08 (c), C1-N6: "Bad Name" answered "Cannot create user, check if already exists"."""
        self.admin()
        new = lambda name: self.ask("POST", "/api/users", {"username": name, "password": "pass-one", "role": "admin"})[:2]
        for name in ("Bad Name", "josé", "a/b", " bob", "x" * 65, ""):
            st, d = new(name)
            self.assertEqual((st, d["message"]), (400, "An account name holds letters, digits and . _ @ - only, 64 at most. Choose another."), name)
        self.assertEqual(new("Admin")[1]["message"], "Cannot create user, check if already exists (60045).")
        with patch.object(accounts, "add", side_effect=accounts.Broken("accounts.json cannot be read: x")):
            self.assertEqual((new("carl")[0], new("carl")[1]["message"]), (500, "accounts.json cannot be read: x"))
        self.assertEqual(sorted(self.ask("GET", "/api/users/")[1]["data"]), ["admin"])


class Policy(Base):
    def test_every_call_but_sign_in_is_judged_first(self):
        self.admin()
        seen = []
        def judge(u, method, path, bp):
            seen.append((u["username"], u["tenant"], method, path, bp))
            return (False, "no") if path.startswith("/api/users") else (True, "")
        self.verdict[0] = judge
        st, d, _ = self.ask("GET", "/api/users/")
        self.assertEqual((st, d), (403, {"code": 403, "status": "forbidden", "message": "no"}))
        self.assertEqual(self.ask("POST", "/api/labs", {"path": "/", "name": "n", "source": "/s.unl", "folder": 3})[0], 400)
        self.assertEqual(seen[-1], ("admin", 0, "POST", "/api/labs", ["/", "/s.unl", "/3"]))    # a number is used as a path too
        self.ask("POST", "/api/export", {"0": "/a.unl", "1": "/b", "path": "/"})
        self.assertEqual(seen[-1][4], ["/a.unl", "/b", "/"])
        self.assertEqual(self.ask("GET", "/api/auth")[0], 200)
        self.assertEqual(self.ask("GET", "/api/auth/logout")[0], 200)
        self.assertFalse([s for s in seen if s[3].startswith("/api/auth")])
        self.assertEqual(self.ask("GET", "/api/labs/My%20Lab.unl/nodes")[0], 412)          # signed out: asked of nobody
        self.sign_in()
        self.ask("GET", "/api/labs/My%20Lab.unl/nodes")
        self.assertEqual(seen[-1][3], "/api/labs/My Lab.unl/nodes")                        # judged on the address as it will be used

    def test_a_policy_that_cannot_answer_refuses_changes_and_starts(self):
        self.admin()
        self.lab()
        self.verdict[0] = lambda *a: (None, "broken")
        self.assertEqual(self.ask("GET", "/api/labs/a.unl")[0], 200)
        self.assertEqual(self.ask("PUT", "/api/labs/a.unl/Lock", {})[0], 503)
        self.assertEqual(self.ask("GET", "/api/labs/a.unl/nodes/start")[0], 503)
        self.assertEqual(self.ask("DELETE", "/api/labs/a.unl")[0], 503)


class FolderLockThroughTheApi(Base):
    def locked(self, home):
        fake = types.ModuleType("core")
        fake.DATA, fake.EXTRA_ROUTES, fake.TICKS, fake.Fail = self.data, {}, [], type("Fail", (Exception,), {})
        with patch.dict(sys.modules, {"core": fake}):
            spec = importlib.util.spec_from_file_location("policy_b201", os.path.join(ROOT, "policy.py"))
            pol = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(pol)
        lock = {"role": "editor", "folder_lock": True, "home": home}
        self.verdict[0] = lambda u, m, path, bp: pol.decide(u["username"], "/alice", u["tenant"], m, path, bp)
        for p in (patch.object(pol, "rule", lambda n: lock if n == "alice" else None), patch.object(pol, "quota_ok", lambda *a: (True, ""))):
            p.start()
            self.addCleanup(p.stop)
        return pol

    def test_a_locked_listing_names_only_its_own_way_and_a_twinaxed_home_is_reached_from_the_root(self):
        """Review ar20, items 3 and 4: the listing's wiring (paths at the root and below), a home under another folder
        reached through it, and rules that cannot be read naming nothing of others."""
        pol = self.locked("/class/alice")
        for d in ("class/alice", "class/bob", "bob", "Shared"):
            os.makedirs(os.path.join(self.labs, d))
        for f in ("root.yaml", "class/x.yaml", "class/alice/a.yaml", "bob/b.yaml"):
            with open(os.path.join(self.labs, f), "w") as fh:
                fh.write('<lab name="x" id="11111111-2222-3333-4444-55555555555%d" version="1"></lab>' % len(f))
        open(os.path.join(self.data, "policy.json"), "w").write("{}")
        accounts.add("alice", "pw", pod=1)
        self.assertEqual(self.sign_in("alice", "pw")[0], 200)
        names = lambda d: (sorted(f["name"] for f in d["data"]["folders"]), sorted(f["file"] for f in d["data"]["labs"]))
        with patch.dict(sys.modules, {"policy": pol}):
            self.assertEqual(names(self.ask("GET", "/api/folders/")[1]), (["Shared", "class"], []))
            self.assertEqual(names(self.ask("GET", "/api/folders/class")[1]), (["..", "alice"], []))
            self.assertEqual(names(self.ask("GET", "/api/folders/class/alice")[1]), ([".."], ["a.unl"]))
            self.assertEqual(self.ask("GET", "/api/folders/bob")[0], 403)
            with patch.object(pol, "listing_filter", side_effect=OSError("torn")):
                self.assertEqual(names(self.ask("GET", "/api/folders/")[1]), ([], []))

    def test_a_body_path_without_its_slash_or_with_dots_is_judged_as_used(self):
        """Audit 12-13, B2-01 (Duet ran it): the policy skipped body values with no leading slash as "not paths", the API
        used them from the labs root; export items climbed with "../". A locked editor read and wrote Bob's folder."""
        self.locked("/alice")
        for d in ("alice", "bob"):
            os.makedirs(os.path.join(self.labs, d))
        with open(os.path.join(self.labs, "bob", "secret.yaml"), "w") as f:
            f.write('<lab name="secret" id="11111111-2222-3333-4444-555555555555" version="1"></lab>')
        accounts.add("alice", "pw", pod=1)
        self.assertEqual(self.sign_in("alice", "pw")[0], 200)
        for body, where in (({"path": "bob", "0": "secret.unl"}, "/api/export"),
                            ({"path": "/alice", "0": "../bob/secret.unl"}, "/api/export"),
                            ({"path": "/alice", **{str(i): "x.unl" for i in range(250)}, "250": "../bob/secret.unl"}, "/api/export"),
                            ({"path": "bob", "name": "planted2"}, "/api/labs"),
                            ({"path": "bob", "name": "dropped"}, "/api/folders"),
                            ({"source": "bob/secret.unl", "name": "copy"}, "/api/labs")):
            self.assertEqual(self.ask("POST", where, body)[0], 403, (where, str(body)[:80]))
        self.assertEqual(self.ask("POST", "/api/labs", {"path": "alice", "name": "mine"})[0], 200)   # its own folder still works
        # Duet's round 3: a number is a folder's name to the call, no path is the root, an encoded address is the same
        # address, and a move read its JSON under a content type the lock read as an upload (B2-N1, B1-N1)
        for d in ("5", "True"):
            os.makedirs(os.path.join(self.labs, d))
        for how, where, body in (("POST", "/api/labs", {"path": 5, "name": "planted"}), ("POST", "/api/folders", {"path": True, "name": "x"}),
                                 ("POST", "/api/folders", {"name": "x"}), ("POST", "/api/folders", {"path": None, "name": "x"}),
                                 ("PUT", "/api/labs/alice/mine.unl/move", {"path": 5}), ("PUT", "/api/labs/alice/mine.unl/move", {}),
                                 ("POST", "/api/%65xport", {"path": "/alice", "0": "../bob/secret.unl"})):
            self.assertEqual(self.ask(how, where, body)[0], 403, (where, body))
        self.ask("PUT", "/api/labs/alice/mine.unl/move", {"path": "/bob"}, headers={"content-type": "multipart/form-data; boundary=zz"})
        self.assertEqual({d: sorted(os.listdir(os.path.join(self.labs, d))) for d in ("alice", "bob", "5", "True")},
                         {"alice": ["mine.yaml"], "bob": ["secret.yaml"], "5": [], "True": []})
        self.assertIsNone(self.be.store.path("/alice/../bob/secret.unl"))                         # never followed through ".."


class Labs(Base):
    def test_a_control_character_in_a_text_field_leaves_the_lab_readable(self):
        """Audit 12-13, B1-01 (Duet ran it): 200 "Lab has been saved", then every route of the lab 400 invalid XML."""
        self.admin()
        self.lab()
        self.assertEqual(self.ask("PUT", "/api/labs/a.unl", {"description": "x\u001by", "author": "\u0000\u0008"})[0], 200)
        st, d, _ = self.ask("GET", "/api/labs/a.unl")
        self.assertEqual((st, d["data"]["description"]), (200, "x\u001by"))

    def test_no_address_leaves_the_labs_folder(self):
        self.admin()
        with open(os.path.join(self.dir, "outside.yaml"), "w") as f:
            f.write('<lab name="outside" id="11111111-2222-4333-8444-555555555555"/>')
        for path in ("/api/labs/../outside.unl", "/api/labs/%2e%2e/outside.unl", "/api/labs/x/../../outside.unl"):
            self.assertEqual(self.ask("GET", path)[0], 404, path)
            self.assertEqual(self.ask("DELETE", path)[0], 404, path)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "outside.yaml")))
        self.assertEqual(self.ask("GET", "/api/folders/..")[0], 400)
        self.assertEqual(self.ask("DELETE", "/api/folders/../data")[0], 400)
        self.assertEqual(self.ask("POST", "/api/folders", {"path": "/", "name": "../up"})[0], 400)
        self.assertEqual(self.ask("POST", "/api/labs", {"path": "/..", "name": "x"})[0], 400)
        self.assertEqual(self.ask("POST", "/api/labs", {"path": "/", "name": "../x"})[0], 400)
        self.assertEqual(self.ask("PUT", "/api/folders/a", {"path": "/../b"})[0], 404)
        self.assertEqual(sorted(os.listdir(self.dir)), ["data", "labs", "outside.yaml"])
        self.assertEqual(self.ask("DELETE", "/api/folders/")[1]["message"], "Cannot delete root folder (60010).")

    def test_rename_clone_and_move(self):
        self.admin()
        self.lab("a")
        self.lab("b")
        self.assertEqual(self.ask("PUT", "/api/labs/a.unl", {"name": "b"})[1]["message"], "Lab already exists (20039).")
        self.assertEqual(self.ask("PUT", "/api/labs/a.unl", {"name": "c"})[0], 200)
        self.assertEqual(sorted(os.listdir(self.labs)), ["b.yaml", "c.yaml"])
        self.assertEqual(self.ask("GET", "/api/labs/c.unl")[1]["data"]["name"], "c")
        old = self.ask("GET", "/api/labs/c.unl")[1]["data"]["id"]
        followed = []
        self.be.day0_follow = lambda a, b: followed.append((a, b))
        with open(os.path.join(self.labs, "c.yaml")) as f:
            was = f.read()
        with open(os.path.join(self.labs, "c.yaml"), "w") as f:                         # a device with a hardware id
            f.write(was.replace("<topology>", '<topology><nodes><node id="1" name="R1" type="qemu" template="vios" image="vios-1" '
                                'uuid="11111111-2222-4333-8444-555555555555" left="1" top="1"/></nodes>', 1) if "<topology>" in was else was)
        self.assertEqual(self.ask("POST", "/api/labs", {"source": "/c.unl", "name": "copy"})[0], 200)
        with open(os.path.join(self.labs, "copy.yaml")) as f:
            copy = f.read()
        self.assertNotIn("11111111-2222-4333-8444-555555555555", copy)                 # audit 12-08, M62: its own hardware ids
        self.assertEqual(len(followed), 1)                                             # and its first-configuration files
        self.assertEqual(followed[0][0], old)
        self.assertNotEqual(self.ask("GET", "/api/labs/copy.unl")[1]["data"]["id"], old)   # a copy is a lab of its own
        self.assertEqual(self.ask("GET", "/api/labs/c.unl")[1]["data"]["id"], old)         # the lab's id never changes
        # final review 12-09, C12: a failed copy of the first-configuration files is the clone's failure, nothing published
        def broken(a, b):
            raise OSError(28, "No space left on device")
        self.be.day0_follow = broken
        self.assertEqual(self.ask("POST", "/api/labs", {"source": "/c.unl", "name": "copy2"})[0], 400)
        self.assertFalse(os.path.exists(os.path.join(self.labs, "copy2.yaml")))
        self.assertEqual(self.ask("PUT", "/api/labs/c.unl/move", {"path": "/nowhere"})[0], 404)
        self.assertEqual(self.ask("PUT", "/api/labs/c.unl", {})[1]["message"], "Lab has not been modified (20030).")
        self.assertEqual(self.ask("PUT", "/api/labs/c.unl/whatever", {})[1]["message"], "Request not valid (60027).")

    def test_a_node_of_a_type_only_twinax_has_never_breaks_the_lab(self):
        self.admin()
        url = self.lab("t", '<lab name="t" id="11111111-2222-4333-8444-555555555555"><topology><nodes>'
                            '<node id="1" name="dns" type="docker" template="svc-dns" image="x" ethernet="1" left="1" top="1"/>'
                            '<node id="2" name="odd" type="newkind" template="not-known" left="1" top="1" mine="kept"/></nodes></topology></lab>')
        st, d, _ = self.ask("GET", url + "/nodes")
        self.assertEqual((st, sorted(d["data"])), (200, ["1", "2"]))
        self.assertEqual(self.ask("PUT", url + "/nodes/2", {"left": 5})[0], 201)
        with open(os.path.join(self.labs, "t.yaml")) as f:
            kept = real_labstore.parse(f.read()).tree
        self.assertEqual([n.get("mine") for n in kept.iter("node")], [None, "kept"])

    def test_deleting_a_running_node_stops_it_first(self):
        self.admin()
        url = self.lab()
        self.ask("POST", url + "/nodes", {"type": "vpcs", "template": "vpcs", "name": "P", "ethernet": 1})
        self.up.add(1)
        self.assertEqual(self.ask("GET", url + "/nodes/1")[1]["data"]["status"], 2)
        forgot = []
        with patch.object(self.be, "node_forget", lambda lab, nid: forgot.append(int(nid)), create=True):
            self.assertEqual(self.ask("DELETE", url + "/nodes/1")[0], 200)
        self.assertEqual(self.stopped, [("stop", [1])])
        self.assertEqual(forgot, [1])                     # what it saved on the machines goes with it (second pass P-11)

    def test_the_apis_delete_and_add_follow_the_canvass_rules(self):
        """Final review 12-09, helper item 13: the API's delete only started the files' removal (no day-0 or snapshot
        set-aside), and its add gave out a number with neither the set-aside nor the leftovers check: a script's delete
        then add of node 3 listed the old one's snapshots and booted its day-0 config."""
        self.admin()
        url = self.lab()
        calls, refuse = [], [None]
        live = types.SimpleNamespace(node_deleted=lambda lab, nid: calls.append(("deleted", int(nid))),
                                     number_given=lambda lab, nid: calls.append(("given", int(nid))) or (
                                         (_ for _ in ()).throw(RuntimeError(refuse[0])) if refuse[0] else None))
        with patch.dict(sys.modules, {"live": live}):
            self.assertEqual(self.ask("POST", url + "/nodes", {"type": "vpcs", "template": "vpcs", "name": "P", "ethernet": 1})[0], 201)
            self.assertEqual(self.ask("DELETE", url + "/nodes/1")[0], 200)
            refuse[0] = "files of a deleted device could not be deleted now"
            self.assertEqual(self.ask("POST", url + "/nodes", {"type": "vpcs", "template": "vpcs", "name": "P", "ethernet": 1})[0], 400)
        self.assertEqual(calls, [("given", 1), ("deleted", 1), ("given", 1)])
        self.assertNotIn("<node ", open(os.path.join(self.labs, "a.yaml")).read())   # refused: no node was written

    def test_many_nodes_in_one_call(self):
        self.admin()
        url = self.lab()
        st, d, _ = self.ask("POST", url + "/nodes", {"type": "vpcs", "template": "vpcs", "name": "PC", "numberNodes": 3, "left": 10, "top": 10, "ethernet": 1})
        self.assertEqual((st, d["data"]["id"]), (201, [1, 2, 3]))
        nodes = self.ask("GET", url + "/nodes")[1]["data"]
        self.assertEqual([(n["name"], n["left"]) for n in nodes.values()], [("PC1", 10), ("PC2", 70), ("PC3", 130)])

    def test_export_and_import(self):
        self.admin()
        self.lab("a")
        os.makedirs(os.path.join(self.labs, "f"))
        self.assertEqual(self.ask("POST", "/api/labs", {"path": "/f", "name": "inner"})[0], 200)
        st, d, _ = self.ask("POST", "/api/export", {"0": "/a.unl", "1": "/f", "path": "/"})
        self.assertEqual((st, d["message"]), (200, "Export is ready (80075)."))
        self.assertRegex(d["data"], r"^/api/Exports/unetlab_export-\d{8}-\d{6}\.zip$")
        with zipfile.ZipFile(os.path.join(self.data, "Exports", os.path.basename(d["data"]))) as z:
            self.assertEqual(sorted(z.namelist()), ["a.unl", "f/inner.unl"])
            self.assertNotIn(' id="', z.read("a.unl").decode())
        self.assertEqual(self.ask("POST", "/api/export", {"0": "/a.unl", "path": "/nope"})[0], 400)
        self.assertEqual(self.ask("POST", "/api/export", {"0": "/a.yaml", "path": "/"})[0], 200)        # either ending, as in an address
        self.assertEqual(self.ask("POST", "/api/labs", {"source": "/a.yaml", "name": "a2"})[0], 200)
        os.remove(self.labs + "/a2.yaml")
        # audit 12-08, M40: the link it answers downloads, for the account that made it (or an admin) only
        st, body, r = self.ask("GET", d["data"])
        self.assertEqual((st, dict(r.headers)["Content-Type"]), (200, "application/zip"))
        self.assertEqual(r.body[:2], b"PK")
        self.assertEqual(self.ask("GET", d["data"], cookie="")[0], 412)              # not signed in
        self.assertEqual(self.ask("POST", "/api/users", {"username": "kid", "password": "kid-pass1", "role": "user"})[0], 201)
        pol = types.SimpleNamespace(ROLES=("admin", "editor", "user"), role_of=lambda n: "admin" if n == "admin" else "user")
        with patch.dict(sys.modules, {"policy": pol}):
            self.sign_in("kid", "kid-pass1")
            self.assertEqual(self.ask("GET", d["data"])[0], 404)                     # another account's export
        self.sign_in()

        def upload(members, path="/"):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                for name, text in members.items():
                    z.writestr(name, text)
            b = "xxBOUNDxx"
            raw = (f'--{b}\r\nContent-Disposition: form-data; name="path"\r\n\r\n{path}\r\n--{b}\r\nContent-Disposition: form-data; name="file"; '
                   f'filename="l.zip"\r\nContent-Type: application/zip\r\n\r\n').encode() + buf.getvalue() + f"\r\n--{b}--\r\n".encode()
            return self.ask("POST", "/api/import", raw=raw, headers={"content-type": f"multipart/form-data; boundary={b}"})
        good = '<lab name="imp" id="11111111-2222-4333-8444-555555555555" version="1"></lab>'
        self.assertEqual(upload({"imp.unl": good, "sub/two.unl": good, "notes.txt": "x"})[0], 200)
        self.assertEqual(sorted(os.listdir(self.labs)), ["a.yaml", "f", "imp.yaml", "sub"])
        self.assertEqual(upload({"../escape.unl": good})[1]["message"], "Cannot import UNeTLab file (80079).")
        self.assertEqual(upload({"/abs.unl": good})[0], 400)
        self.assertEqual(upload({"bad.unl": "<lab"})[0], 400)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "escape.yaml")))
        self.assertEqual(self.ask("POST", "/api/import", raw=b"x", headers={"content-type": "multipart/form-data; boundary=q"})[1]["message"],
                         "Failed to upload file, check file size (80081).")
        # final review 12-09, C11: a lab this import wrote stays held until the import ends, so taking it back after a
        # later member failed never removes another caller's write in between
        seen, real = [], self.be.store.write
        def write(rel, tree, **k):
            if rel == "/c2.unl":
                with self.be.store.writing("/c1.unl", wait=0) as free:      # another caller tries to add a node to c1
                    seen.append(free)
                raise OSError(28, "No space left on device")
            return real(rel, tree, **k)
        with patch.object(self.be.store, "write", write):
            self.assertEqual(upload({"c1.unl": good, "c2.unl": good})[0], 400)
        self.assertEqual(seen, [False])
        self.assertFalse(os.path.exists(os.path.join(self.labs, "c1.yaml")))
        with self.be.store.writing("/c1.unl", wait=0) as free:                # let go once the import ended
            self.assertTrue(free)


class Lists(Base):
    def test_a_qemu_family(self):
        self.admin()
        st, d, _ = self.ask("GET", "/api/list/templates/")
        self.assertEqual(d["data"], {"svc-dns": "a twinax light type.missing", "vios": "Cisco vIOS Router", "vpcs": "Virtual PC (VPCS)"})
        o = self.ask("GET", "/api/list/templates/vios")[1]["data"]
        self.assertEqual(o["options"]["image"], {"name": "Image", "type": "list", "value": "vios-15.9", "list": {"vios-15.6": "vios-15.6", "vios-15.9": "vios-15.9"}})
        self.assertEqual((o["options"]["ram"]["value"], o["options"]["ethernet"]["name"], o["options"]["console"]["value"], o["qemu"]),
                         (1024, "Ethernets", "telnet", {"arch": "x86_64", "version": "2.4.0", "options": "-nographic"}))
        self.assertEqual(o["options"]["qemu_version"]["list"][""], "tpl(2.4.0)")
        self.assertEqual(o["options"]["qemu_nic"]["list"][""], "tpl(e1000)")
        self.assertEqual(o["options"]["config"]["list"], ["None", "Exported"])

    def test_the_default_image_is_the_newest_release(self):
        """Second reader 12-23: the default was the last of the folder list sorted as text, vios-15.9 after vios-15.10."""
        self.admin()
        self.be._folder = lambda kind: sorted(["vios-15.6", "vios-15.9", "vios-15.10", "viosl2-1"]) if kind == "qemu" else []
        o = self.ask("GET", "/api/list/templates/vios")[1]["data"]
        self.assertEqual(o["options"]["image"]["value"], "vios-15.10")

    def test_server_calls(self):
        self.assertEqual(self.ask("GET", "/api/icons", cookie="")[1], {"Router.png": "Router.png"})    # the one list given to anyone
        self.admin()
        self.assertEqual(self.ask("GET", "/api/update")[1]["message"], "Failed to update UNetLab (60059).")
        self.assertEqual(self.ask("POST", "/api/cpulimit", {"state": True})[0], 200)
        self.assertEqual(self.ask("POST", "/api/cpulimit", {"state": False})[0], 400)       # never "done" for what is not (M60)
        self.assertEqual(self.ask("POST", "/api/uksm", {"state": True})[0], 400)
        self.be.log_dir = self.data
        with open(os.path.join(self.data, "x.txt"), "w") as f:
            f.write("one\ntwo evp\nthree evp\n")
        self.assertEqual(self.ask("GET", "/api/logs/x.txt/1/evp")[1], ["three evp"])
        self.assertEqual(self.ask("GET", "/api/logs/..%2Faccounts.json/10/")[0], 404)       # a log is named by its file name only
        self.assertEqual(self.ask("GET", "/api/logs/none.txt/10/")[1], [])
        reader = types.SimpleNamespace(read=lambda group, lines=200: {"lines": [
            {"t": 0, "unit": "twinax.service", "text": f"{group} one"}, {"t": 1, "unit": "twinax.service", "text": f"{group} two"}]})
        with patch.dict(sys.modules, {"l6g_logread": reader}):                # audit 12-08, M31: the old names, from the journal
            got = self.ask("GET", "/api/logs/api.txt/10/")[1]
            self.assertEqual([g.split(": ", 1)[1] for g in got], ["service two", "service one"])     # newest first, as it was
            self.assertEqual(len(self.ask("GET", "/api/logs/cpulimit.log/1/")[1]), 1)
            self.assertEqual(self.ask("GET", "/api/logs/none.txt/10/")[1], [])                      # not a log of the platform
        st, d, _ = self.ask("GET", "/api/status")
        self.assertEqual(sorted(d["data"]), sorted(["version", "qemu_version", "uksm", "ksm", "cpulimit", "cpu", "disk", "cached", "mem", "swap",
                                                    "iol", "dynamips", "qemu", "docker", "vpcs"]))
        self.assertEqual(d["data"]["version"], "6.2.0-4")

    def test_the_door_for_twinax_s_own_modules(self):
        self.admin()
        self.lab()
        r = api.call("/api/labs/a.unl", self.cookie, be=self.be)
        self.assertEqual((r["status"], r["data"]["name"]), ("success", "a"))
        self.assertEqual(api.call("/api/labs/a.unl/configs/1", self.cookie, "PUT", {"data": "x"}, be=self.be)["code"], 404)
        self.assertEqual(api.call("/api/auth", "", be=self.be)["status"], "unauthorized")


class ReviewFixes(Base):
    """The accounts/API review of 12-05."""
    def test_the_door_takes_a_name_as_it_is(self):
        self.admin()
        good = '<lab name="{}" id="11111111-2222-4333-8444-55555555555{}" version="1"></lab>'
        os.makedirs(os.path.join(self.labs, "f%41?"))
        for rel, n in (("a%41?b.yaml", 1), ("aA.yaml", 2), ("x%41.yaml", 3), ("xA.yaml", 4), ("f%41?/in.yaml", 5)):
            with open(os.path.join(self.labs, rel), "w") as f:
                f.write(good.format(os.path.basename(rel)[:-5], n))
        for rel, n in (("/a%41?b.unl", 1), ("/x%41.unl", 3), ("/f%41?/in.unl", 5)):
            r = api.call("/api/labs" + rel, self.cookie, be=self.be)
            self.assertEqual((r["status"], r["data"]["id"][-1]), ("success", str(n)), rel)    # that lab, never aA / xA

    def test_a_new_password_signs_everyone_else_out(self):
        """The fresh-install stranger: the default password signed someone else in first; the owner changes it."""
        accounts.add("admin", "twinax", pod=0, pristine=True)
        self.assertEqual(self.sign_in("admin", "twinax")[0], 200)
        stranger = self.cookie
        self.assertEqual(self.sign_in("admin", "twinax")[0], 200)
        self.assertEqual(self.ask("PUT", "/api/users/admin", {"password": "mine-now"})[0], 200)
        self.assertEqual(self.ask("GET", "/api/auth")[0], 200)                             # the owner goes on
        self.assertEqual(self.ask("GET", "/api/auth", cookie=stranger)[0], 401)            # the stranger is out

    def test_a_full_disk_never_fails_a_sign_in(self):
        accounts.add("admin", "pw", pod=0)
        real = accounts._write
        def full(path, d, keep=None):
            raise OSError(28, "No space left on device")
        with patch.object(accounts, "_write", full), patch("builtins.print"):
            self.assertEqual(self.sign_in(html5=0)[0], 200)                                 # html5 changes: a preference
            self.assertEqual(self.ask("GET", "/api/auth")[0], 200)
            self.assertEqual(self.ask("GET", "/api/folders/")[0], 200)
        self.assertIs(accounts._write, real)

    def test_an_archive_that_unpacks_too_large_is_refused_before_unpacking(self):
        self.admin()
        mod = sys.modules[api.__name__ + ".api"]
        def upload(members):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for name, text in members.items():
                    z.writestr(name, text)
            b = "xxBOUNDxx"
            raw = (f'--{b}\r\nContent-Disposition: form-data; name="path"\r\n\r\n/\r\n--{b}\r\nContent-Disposition: form-data; name="file"; '
                   f'filename="l.zip"\r\nContent-Type: application/zip\r\n\r\n').encode() + buf.getvalue() + f"\r\n--{b}--\r\n".encode()
            return self.ask("POST", "/api/import", raw=raw, headers={"content-type": f"multipart/form-data; boundary={b}"})
        good = '<lab name="imp" id="11111111-2222-4333-8444-555555555555" version="1"></lab>'
        with patch.object(mod, "IMPORT_BYTES", 4096), patch.object(unl, "load", side_effect=AssertionError("unpacked")):
            self.assertEqual(upload({"imp.unl": good, "big.bin": "0" * 8192})[1]["message"], "Cannot import UNeTLab file (80079).")
        with patch.object(mod, "IMPORT_MEMBERS", 3):
            self.assertEqual(upload({f"n{i}.txt": "x" for i in range(4)})[0], 400)
            self.assertEqual(upload({"imp.unl": good, "a.txt": "x"})[0], 200)
        self.assertEqual(sorted(os.listdir(self.labs)), ["imp.yaml"])
        self.assertEqual((mod.IMPORT_BYTES, mod.IMPORT_MEMBERS), (256 << 20, 4096))


class LabForget(unittest.TestCase):
    """Deleting a lab: what twinax kept for it goes, never while another lab file still carries its id."""
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="eveapi-forget-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.lab_id = "11111111-2222-4333-8444-555555555555"
        self.forgot, self.paths = [], []
        core = types.SimpleNamespace(_labids={}, lab_paths=lambda: self.paths)
        labs = types.SimpleNamespace(forget_lab=self.forgot.append)
        p = patch.dict(sys.modules, {"core": core, "labs": labs})
        p.start()
        self.addCleanup(p.stop)
        self.be = api.Backend(labs=os.path.join(self.dir, "labs"), data=self.dir)

    def test_a_deleted_lab_is_forgotten_unless_another_file_carries_its_id(self):
        self.paths = [self.lab_id]
        self.be.lab_forget(self.lab_id)
        self.assertEqual(self.forgot, [])
        self.paths = []
        self.be.lab_forget(self.lab_id)
        self.assertEqual(self.forgot, [self.lab_id])

class NotYetSwitched(Base):
    def test_a_new_lab_is_a_unl_until_the_service_reads_the_new_format(self):
        self.admin()
        self.lab("a")
        self.assertEqual(os.listdir(self.labs), ["a.yaml"])


class LastAccount(Base):
    def test_an_account_cannot_delete_itself_so_the_store_never_empties(self):
        self.admin()
        accounts.add("bob", "pw", pod=1)
        st, d, _ = self.ask("DELETE", "/api/users/Admin")                 # names are compared without case
        self.assertEqual((st, d["message"]), (400, "You cannot delete your own account."))
        forgot = []
        with patch.object(self.be, "account_forget", lambda name, pod: forgot.append(name)):
            self.assertEqual(self.ask("DELETE", "/api/users/bob")[0], 201)
        self.assertEqual(forgot, ["bob"])                 # its role, tokens, captures and share pins go too (Antigravity 16)
        self.assertEqual(sorted(accounts.users()), ["admin"])


class OwnFormat(Base):
    """A lab is twinax's own YAML file, shown and edited at its `.unl` address."""
    def test_a_leftover_file_in_the_older_format_is_never_the_lab(self):
        """Audit 12-08, M20's question for today: both files there (one that could not be converted). The `.yaml` is the lab."""
        self.admin()
        old = '<lab name="b" id="11111111-2222-4333-8444-555555555555" version="9"/>'
        with open(os.path.join(self.labs, "b.unl"), "w") as f:
            f.write(old)
        self.lab("b", '<lab name="b" id="11111111-2222-4333-8444-555555555556" version="1"/>')
        self.assertEqual(str(self.ask("GET", "/api/labs/b.unl")[1]["data"]["version"]), "1")
        self.assertEqual(self.ask("PUT", "/api/labs/b.unl", {"version": "2"})[0], 200)
        self.assertEqual(real_labstore.tree(os.path.join(self.labs, "b.yaml")).getroot().get("version"), "2")
        with open(os.path.join(self.labs, "b.unl")) as f:
            self.assertEqual(f.read(), old)

    def test_read_edit_list_rename_delete_at_either_address(self):
        self.admin()
        self.lab("y", '<lab name="y" id="11111111-2222-4333-8444-555555555555" version="1"/>')
        for end in (".unl", ".yaml"):                  # a script may write either; the answers keep the address scripts know
            self.assertEqual(self.ask("GET", "/api/labs/y" + end)[1]["data"]["filename"], "y.unl")
        self.assertEqual([l["file"] for l in self.ask("GET", "/api/folders/")[1]["data"]["labs"]], ["y.unl"])
        self.assertEqual(self.ask("PUT", "/api/labs/y.yaml/Lock", {})[0], 200)
        self.assertEqual(real_labstore.tree(os.path.join(self.labs, "y.yaml")).getroot().get("lock"), "1")
        self.assertEqual(os.listdir(self.labs), ["y.yaml"])                                # never a second copy beside it
        self.assertEqual(self.ask("POST", "/api/labs", {"path": "/", "name": "y"})[1]["message"], "Lab already exists (60016).")
        self.assertEqual(self.ask("PUT", "/api/labs/y.unl", {"name": "z"})[0], 400)                # locked (audit 12-13, B1-06)
        self.assertEqual(self.ask("PUT", "/api/labs/y.unl/Unlock", {})[0], 200)
        self.assertEqual(self.ask("PUT", "/api/labs/y.yaml", {"name": "z"})[0], 200)
        self.assertEqual(os.listdir(self.labs), ["z.yaml"])
        self.assertEqual(self.ask("DELETE", "/api/labs/z.yaml")[0], 200)
        self.assertEqual(os.listdir(self.labs), [])


try:
    import labstore as real_labstore
except Exception:                                   # lane L2's module: tested with it whenever it is in the tree
    real_labstore = None


@unittest.skipUnless(real_labstore is not None, "the lab store is not in the tree yet")
class WithTheLabStore(Base):
    """The same, through the real lab store: a converted lab keeps its id and everything the API did not name."""
    def test_a_converted_lab_is_read_and_edited_in_place(self):
        self.admin()
        src = os.path.join(self.dir, "src.unl")
        with open(src, "w") as f:
            f.write(unl.dump(unl.load('<lab name="conv" id="11111111-2222-4333-8444-555555555555" version="1" author="me"><topology><nodes>'
                                      '<node id="1" name="P1" type="vpcs" template="vpcs" image="" ethernet="1" delay="0" icon="Desktop.png" '
                                      'config="0" left="10" top="20" z="7"/></nodes></topology></lab>')))
        self.assertEqual(real_labstore.convert_unl(src, os.path.join(self.labs, "conv.yaml")), [])
        self.assertEqual(self.ask("GET", "/api/labs/conv.unl")[1]["data"]["id"], "11111111-2222-4333-8444-555555555555")
        self.assertEqual(self.ask("PUT", "/api/labs/conv.unl/nodes/1", {"name": "P1b", "left": 30})[0], 201)
        self.assertEqual(self.ask("PUT", "/api/labs/conv.unl/configs/1", {"data": "set pcname x\r\n# caf\u00e9\n"})[0], 201)
        self.assertEqual(os.listdir(self.labs), ["conv.yaml"])
        view = real_labstore.read(os.path.join(self.labs, "conv.yaml")).view()
        self.assertEqual((view["id"], view["nodes"][1]["name"], view["nodes"][1]["left"], view["nodes"][1]["z"]),
                         ("11111111-2222-4333-8444-555555555555", "P1b", 30, "7"))
        self.assertEqual(self.ask("GET", "/api/labs/conv.unl/configs/1")[1]["data"]["data"], "set pcname x\r\n# caf\u00e9\n")
        boots = lambda: real_labstore.read(os.path.join(self.labs, "conv.yaml")).view()["nodes"][1]["config"]
        self.assertEqual(boots(), "0")
        self.assertEqual(self.ask("PUT", "/api/labs/conv.unl/configs/1", {"data": "set pcname x\n", "boot": True})[0], 201)
        self.assertEqual(boots(), "1")                         # Duet F-101: the editor's text was kept and never given to the device
        self.ask("PUT", "/api/labs/conv.unl/configs/1", {"data": "", "boot": True})
        self.assertEqual(boots(), "0")

    def test_a_family_twinax_gives_a_config_itself_has_one_to_read(self):
        """Duet B-306, B-305: only the families of the old platform's scripts were listed and could be opened."""
        self.admin()
        rows = [("R1", "frr", "docker"), ("H1", "linux-host", "qemu"), ("F1", "fortinet", "qemu"), ("S1", "veos", "qemu"), ("V1", "vmxpair", "qemu"), ("W1", "win", "qemu")]
        src = os.path.join(self.dir, "s.unl")
        with open(src, "w") as f:
            f.write('<lab name="b" id="11111111-2222-4333-8444-555555555556" version="1"><topology><nodes>'
                    + "".join(f'<node id="{i}" name="{n}" type="{k}" template="{t}" image="" config="1"/>' for i, (n, t, k) in enumerate(rows, 1))
                    + '</nodes></topology><objects><configs><config id="3">Y29uZmlnIHN5c3RlbQ==</config></configs></objects></lab>')
        real_labstore.convert_unl(src, os.path.join(self.labs, "b.yaml"))
        with unittest.mock.patch("os.makedirs"):               # core makes its folders at import
            import enginetypes
        real = api.Backend(labs=self.labs, data=self.data)._definitions()
        self.be._definitions = lambda: real
        self.assertIsNotNone(enginetypes.STORE.get("frr"))
        self.assertEqual([r["name"] for r in self.ask("GET", "/api/labs/b.unl/configs")[1]["data"].values()], ["R1", "H1", "F1", "S1", "V1"])
        self.assertEqual(self.ask("GET", "/api/labs/b.unl/configs/3")[1]["data"]["data"], "config system")
        self.assertEqual(self.ask("GET", "/api/labs/b.unl/configs/6")[1]["message"], "Startup config not available (60058).")


class CachesFollowTheDisk(unittest.TestCase):
    """An image that just arrived is seen at once (lane proof 12-07: a container added 3 s after its pull had no image)."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_a_new_image_folder_is_seen_at_once(self):
        q = os.path.join(self.dir, "qemu")
        os.makedirs(q)
        be = api.Backend(labs=self.dir, data=self.dir, image_roots=lambda kind: [q])
        self.assertEqual(be._folder("qemu"), [])
        os.makedirs(os.path.join(q, "viosl2-15.2"))
        open(os.path.join(q, "viosl2-15.2", "virtioa.qcow2"), "w").close()
        self.assertEqual(be._folder("qemu"), ["viosl2-15.2"])

    def test_a_folder_without_a_disk_is_offered_as_no_image(self):
        """G5 12-24: a failed download left an empty folder; Add node offered it and its start failed."""
        q = os.path.join(self.dir, "qemu")
        for n in ("vsrxng-24.4R1.9", "notes-1", "vios-15.6"):
            os.makedirs(os.path.join(q, n))
        open(os.path.join(q, "notes-1", "readme.txt"), "w").close()
        open(os.path.join(q, "vios-15.6", "virtioa.qcow2"), "w").close()
        be = api.Backend(labs=self.dir, data=self.dir, image_roots=lambda kind: [q])
        self.assertEqual(be._folder("qemu"), ["vios-15.6"])

    def test_a_changed_stamp_drops_the_cache_and_an_unchanged_one_keeps_it(self):
        be, made, stamp = api.Backend(labs=self.dir, data=self.dir), [], [1]
        get = lambda: be._once("k", lambda: made.append(1) or len(made), ttl=60, stamp=lambda: stamp[0])
        self.assertEqual((get(), get()), (1, 1))
        stamp[0] = 2
        self.assertEqual(get(), 2)

    def test_a_deleted_own_definition_leaves_the_list_at_once(self):
        """Smoke 12-09 on a test master: a custom template deleted was still listed for up to 30 s (the list's cache had
        no stamp)."""
        import devdefs
        from unittest import mock
        own = os.path.join(self.dir, "devices")
        os.makedirs(own)
        open(os.path.join(own, "evptwin.yaml"), "w").close()
        names = lambda: [f[:-5] for f in os.listdir(own)]
        with mock.patch.object(devdefs, "CUSTOM", own), mock.patch.object(devdefs, "names", names), \
                mock.patch.object(devdefs, "get", lambda n, v: {"description": n}):
            be = api.Backend(labs=self.dir, data=self.dir)
            self.assertIn("evptwin", be._definitions())
            os.remove(os.path.join(own, "evptwin.yaml"))
            os.utime(own, ns=(1, 1))                    # a folder's mtime can stay within one tick of the read above
            self.assertNotIn("evptwin", be._definitions())


if __name__ == "__main__":
    unittest.main()


class NodeIcons(unittest.TestCase):
    def test_a_moved_labs_icon_without_a_file_here_is_kept(self):
        """Cutover 12-10: the icon folder holds twinax's own symbols; Desktop.png, ESXi.png... were answered as Router.png."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        open(os.path.join(d, "twinax-carbon-router.svg"), "w").close()
        be = api.Backend(labs="/nonexistent", data="/nonexistent")
        be.icon_dirs = (d,)
        for name, ok in (("Desktop.png", True), ("ESXi.png", True), ("My icon+1.svg", True), ("../../etc/x.png", False), ("a\nb.png", False),
                         ("x.php", False), ("uploaded/not-uploaded.png", True), ("uploaded/acme/router-x.svg", True), ("uploaded/../x.png", False),
                         ("uploaded/a/b/x.png", False), ("other/x.png", False)):
            self.assertEqual(be.icon_ok(name), ok, name)


class NetworkIcons(unittest.TestCase):
    def test_with_no_icon_folder_a_networks_own_icon_is_kept(self):
        """Audit 12-08, M83: twinax ships no folder of network icons; every network icon was then "not known", so a
        moved lab's networks were answered with a stand-in and an edit of one failed."""
        be = api.Backend(labs="/nonexistent", data="/nonexistent")
        be.net_icon_dirs = ("/nonexistent/net_icons",)
        self.assertTrue(be.net_icon_ok("01-Cloud-Default.svg"))
        self.assertFalse(be.net_icon_ok("../../etc/passwd"))
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        open(os.path.join(d, "lan.png"), "w").close()
        be2 = api.Backend(labs="/nonexistent", data="/nonexistent")
        be2.net_icon_dirs = (d,)
        self.assertTrue(be2.net_icon_ok("lan.png"))
        self.assertTrue(be2.net_icon_ok("other.png"))                   # kept as a node's is (recheck 8)
        self.assertFalse(be2.net_icon_ok("a\nb.png"))


class DefinitionIcons(unittest.TestCase):
    def test_the_icon_a_definition_names_is_a_known_icon(self):
        """Second pass 12-08, P-31: the icon folder holds twinax's own symbols only, so the icon of every device
        definition was "not known" and each new device was drawn as a router."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        open(os.path.join(d, "twinax-carbon-cloud.svg"), "w").close()
        be = api.Backend(labs="/nonexistent", data="/nonexistent",
                         _definitions=lambda: {"asav": {"type": "qemu", "icon": "Firewall-2D-ASA-S.svg"}, "x": {"type": "qemu"}})
        be.icon_dirs = (d,)
        self.assertTrue(be.icon_ok("Firewall-2D-ASA-S.svg"))
        self.assertTrue(be.icon_ok("twinax-carbon-cloud.svg"))
        self.assertIn("Firewall-2D-ASA-S.svg", be.icons())
        self.assertNotIn("Nobody-Has-This.svg", be.icons())             # kept in a lab (NodeIcons), never offered


class DeleteKeepsWhatStillRuns(Base):
    def test_a_lab_whose_device_did_not_stop_is_not_deleted(self):
        """Codex part 3, B28: a failed stop was logged and the lab (or its whole folder) removed: the device that still ran
        could no longer be managed."""
        self.admin()
        self.lab("a")
        def refuse(rel, doc, user):
            raise api.backend.StopFailed("not stopped: R1 on sat1")
        self.be.lab_stop = refuse
        st, d, _ = self.ask("DELETE", "/api/labs/a.unl")
        self.assertEqual(st, 400)
        self.assertTrue(os.path.exists(os.path.join(self.labs, "a.yaml")))
        os.makedirs(os.path.join(self.labs, "f"))
        shutil.copy(os.path.join(self.labs, "a.yaml"), os.path.join(self.labs, "f", "b.yaml"))
        self.assertEqual(self.ask("DELETE", "/api/folders/f")[0], 400)
        self.assertTrue(os.path.exists(os.path.join(self.labs, "f", "b.yaml")))


class OneRole(Base):
    def test_an_accounts_role_is_the_rights_rules_role_made_and_shown(self):
        """Audit 12-08, M19 (owner: one source for an account's role): made as "admin" through the API, an account was
        shown as admin there and treated as a plain user by the rights rules."""
        self.admin()
        given = {}
        pol = types.SimpleNamespace(ROLES=("admin", "editor", "user"), role_of=lambda n: given.get(n, "user"),
                                    set_role=given.__setitem__)
        with patch.dict(sys.modules, {"policy": pol}):
            self.assertEqual(self.ask("POST", "/api/users", {"username": "ops", "password": "ops-pass", "role": "admin"})[0], 201)
            self.assertEqual(given, {"ops": "admin"})
            self.assertEqual(self.ask("POST", "/api/users", {"username": "kid", "password": "kid-pass","role": "user"})[0], 201)
            listed = self.ask("GET", "/api/users/")[1]["data"]
            self.assertEqual((listed["ops"]["role"], listed["kid"]["role"]), ("admin", "user"))
            self.assertEqual(self.ask("GET", "/api/users/kid")[1]["data"]["role"], "user")

    def test_a_user_changes_its_own_password_and_nothing_else(self):
        """Audit 12-08, M39: after the first sign-in nobody could change a password in the app, and a non-admin could not
        change its own at all. Its own account: the password only; another account: refused."""
        self.admin()
        self.assertEqual(self.ask("POST", "/api/users", {"username": "kid", "password": "kid-pass1", "role": "user", "pod": "7"})[0], 201)
        self.assertEqual(self.ask("POST", "/api/users", {"username": "ann", "password": "ann-passA", "role": "user", "pod": "8"})[0], 201)
        pol = types.SimpleNamespace(ROLES=("admin", "editor", "user"), role_of=lambda n: "admin" if n == "admin" else "user")
        with patch.dict(sys.modules, {"policy": pol}):
            self.assertEqual(self.sign_in("kid", "kid-pass1")[0], 200)
            self.assertEqual(self.ask("PUT", "/api/users/kid", {"password": "kid-pass2", "pod": "0", "expiration": "1"})[0], 200)
            self.assertEqual((accounts.pod_of("kid"), self.ask("GET", "/api/users/kid")[1]["data"]["expiration"]), (7, -1))
            self.assertEqual(self.ask("PUT", "/api/users/ann", {"password": "ann-other"})[0], 400)           # not its own
            self.assertEqual(self.ask("PUT", "/api/users/kid", {"password": "short"})[0], 400)    # C1-07: 8 characters
        self.assertEqual(self.sign_in("kid", "kid-pass2")[0], 200)
        self.assertEqual(self.sign_in("ann", "ann-passA")[0], 200)

    def test_passwords_under_8_characters_and_unknown_accounts_are_refused(self):
        """Audit 12-13, C1-07: any password was taken (the first-password page asks for 8), and a PUT for an account that
        does not exist answered "saved"."""
        self.admin()
        self.assertEqual(self.ask("POST", "/api/users", {"username": "bo", "password": "1234567", "role": "admin"})[0], 400)
        self.assertIsNone(accounts.user("bo"))
        self.assertEqual(self.ask("PUT", "/api/users/admin", {"password": "1234567"})[0], 400)
        self.assertEqual(self.sign_in()[0], 200)                                         # unchanged
        self.assertEqual(self.ask("PUT", "/api/users/nobody", {"password": "long-enough"})[0], 404)

class WhatRunsAnywhere(unittest.TestCase):
    """Audit 12-08, M3: "stop every node" and the status counts looked only under the old platform's folder; on a server
    without it they stopped nothing and counted nothing, and answered as if all was done."""

    def setUp(self):
        self.stops = []
        rows = [{"lab_id": "L1", "node": 1, "tenant": 0, "builder": "twinax"}, {"lab_id": "L1", "node": 2, "tenant": 0, "builder": "twinax"},
                {"lab_id": "L2", "node": 1, "tenant": 4, "builder": "twinax"}]
        nodes = {"/a.unl": {"1": {"type": "qemu"}, "2": {"type": "docker"}}, "/b.unl": {"1": {"type": "qemu"}}}
        core = types.SimpleNamespace(
            running_rows=lambda strict=False: list(rows), host_status=lambda: {"running": [], "counts": {}},
            lab_paths=lambda ids: {"L1": "/a.unl", "L2": "/b.unl"}, lab_nodes=lambda lab: nodes[lab],
            admin_stop=lambda body, by: self.stops.append((body["tenant"], by)) or {"stopped": [1], "left": self.left.get(body["tenant"], [])})
        self.left = {}
        live = types.SimpleNamespace(verb_and_wait=lambda *a: {})
        p = patch.dict(sys.modules, {"core": core, "live": live, "engine": types.SimpleNamespace()})
        p.start()
        self.addCleanup(p.stop)
        self.be = api.Backend(labs="/nonexistent", data="/nonexistent")

    def test_stop_all_reaches_every_account_that_runs_something(self):
        self.assertTrue(self.be.stop_all({"username": "root"}))
        self.assertEqual(self.stops, [(0, "root"), (4, "root")])
        self.left = {4: [("L2", 1)]}                         # a stop refused or timed out (final review 12-09, C15)
        self.assertFalse(self.be.stop_all({"username": "root"}))

    def test_a_start_still_under_way_when_the_wait_ends_is_not_a_failure(self):
        """Audit 12-08, M12: a start that needed more than the wait was answered "failed" while it went on and succeeded."""
        live, eng = sys.modules["live"], sys.modules["engine"]
        sys.modules["core"].LABS = "/labs"
        eng.get = lambda path: "lab"
        user = {"tenant": 0, "username": "admin"}
        live.verb_and_wait = lambda lab, verb, ids, who: {1: (True, "running")}            # 2 is still starting
        self.assertEqual(self.be.power("start", "/a.unl", None, user, [1, 2]), 0)
        live.verb_and_wait = lambda lab, verb, ids, who: {1: (True, "running"), 2: (False, "failed")}
        self.assertNotEqual(self.be.power("start", "/a.unl", None, user, [1, 2]), 0)       # one that ended and failed: a failure
        live.verb_and_wait = lambda lab, verb, ids, who: {1: (True, "stopped")}
        self.assertNotEqual(self.be.power("stop", "/a.unl", None, user, [1, 2]), 0)        # a stop not done is not done

    def test_the_status_counts_what_runs(self):
        c = self.be.counts()
        self.assertEqual((c["qemu"], c["docker"], c["iol"]), (2, 1, 0))


class SignIns(Base):
    def test_ten_failures_close_the_name_for_a_minute_and_each_sign_in_is_one_journal_line(self):
        """Audit 12-13, B2-05 and B2-06: no record of sign-ins, and no limit on guessing."""
        import contextlib, io
        self.admin()
        out = io.StringIO()
        clock = [1000.0]
        with contextlib.redirect_stdout(out), patch.object(api.api.time, "monotonic", lambda: clock[0]):
            for _ in range(10):
                self.assertEqual(self.sign_in("admin", "wrong-secret")[0], 500)
            st, d = self.sign_in("admin", "pw")
            self.assertEqual(st, 429)                                                    # even the right password waits
            self.assertIn("try again in 60 seconds", d["message"])
            clock[0] += 61
            self.assertEqual(self.sign_in("admin", "pw")[0], 200)
            self.assertEqual(self.sign_in("admin", "wrong-secret")[0], 500)              # the success cleared the count
            self.assertEqual(self.sign_in("admin", "pw")[0], 200)
            self.assertEqual(self.ask("POST", "/api/labs", {"name": "b", "path": "/"})[0], 200)
        said = out.getvalue()
        self.assertNotIn("wrong-secret", said)
        self.assertEqual(said.count("sign-in failed: 'admin' from 10.9.8.7"), 11)
        self.assertEqual(said.count("sign-in ok: 'admin' from 10.9.8.7"), 2)
        self.assertIn("sign-in refused (too many failures)", said)
        self.assertIn("admin 'admin' from 10.9.8.7: POST /api/labs -> 200", said)

    def test_fifty_failures_from_one_address_close_it_whatever_the_name_and_the_table_stays_small(self):
        clock = [1000.0]
        with patch.object(api.api.time, "monotonic", lambda: clock[0]), patch("sys.stdout"):
            for i in range(50):
                self.sign_in(f"guess{i}", "x")
            self.assertEqual(self.sign_in("admin", "pw")[0], 429)
            with patch.object(api.api, "FAILS_MAX", 20):
                clock[0] += 2000
                for i in range(30):
                    api.api.signin_failed(f"10.0.0.{i}", "n", clock[0])
                self.assertLessEqual(len(api.api.FAILS), 22)


    def test_a_name_that_is_no_account_is_never_written(self):
        """Duet's round 3, B2-N5: a password typed into the name field was in the journal, in clear."""
        import contextlib, io
        self.admin()
        out, clock = io.StringIO(), [1000.0]
        with contextlib.redirect_stdout(out), patch.object(api.api.time, "monotonic", lambda: clock[0]):
            for _ in range(12):                                                         # the last two are refused unheard
                self.sign_in("My-Passw0rd", "x")
            clock[0] += 61
            self.sign_in("ADMIN", "wrong")                                              # an account, however it is typed
        said = out.getvalue()
        self.assertNotIn("My-Passw0rd", said)
        hidden = set(re.findall(r"sign-in [^:]*: (name#[0-9a-f]{12}) from", said))
        self.assertEqual(len(hidden), 1)                                                # one name, one mark: still countable
        self.assertIn("sign-in failed: 'ADMIN' from 10.9.8.7", said)


class OtherPages(Base):
    """Duet's round 3, B2-N3 and B2-09: a device's own web page (same host, another port) is same-site, so the browser sends
    the session cookie with what that page asks of this API; it took every such call."""
    FORM = {"content-type": "text/plain", "user-agent": "Mozilla/5.0"}

    def test_no_other_page_changes_anything(self):
        self.admin()
        body = b'{"username":"evil","password":"evilevil","role":"admin","x":"=y"}'
        for origin in ("http://lab.example:32801", "http://evil.example", "null", "https://lab.example:32801", "http://lab.example:80.evil", "http://["):
            st, d, _ = self.ask("POST", "/api/users", raw=body, headers={**self.FORM, "host": "lab.example", "origin": origin})
            self.assertEqual((st, d["message"]), (403, "this page is not twinax lab's own"), origin)
        self.assertNotIn("evil", accounts.users())
        self.lab("a")
        for method, path in (("DELETE", "/api/labs/a.unl"), ("PUT", "/api/labs/a.unl"), ("POST", "/api/auth/login")):
            self.assertEqual(self.ask(method, path, {}, headers={"host": "lab.example", "origin": "http://lab.example:32801"})[0], 403)
        self.assertEqual(os.listdir(self.labs), ["a.yaml"])

    def test_this_servers_pages_the_desktop_app_and_scripts_go_on(self):
        self.admin()
        for i, h in enumerate(({"host": "lab.example", "origin": "http://lab.example"}, {"host": "lab.example:8443", "origin": "https://lab.example:8443"},
                               {"host": "127.0.0.1:8490", "x-forwarded-host": "lab.example", "origin": "HTTP://Lab.Example"},
                               {"host": "[fd00::1]:8080", "origin": "http://[fd00::1]:8080"},
                               {"host": "lab.example", "origin": "tauri://localhost"}, {"host": "lab.example"})):
            self.assertEqual(self.ask("POST", "/api/labs", {"path": "/", "name": f"n{i}", "version": "1"}, headers=h)[0], 200, h)

    def test_this_servers_page_behind_a_proxy_that_passes_another_host_on(self):
        """Readers 12-15, P1: a plain proxy_pass sends its upstream's name as Host: sign-in itself was refused there."""
        h = {"host": "127.0.0.1:8080", "origin": "https://lab.example", "user-agent": "Mozilla/5.0", "sec-fetch-site": "same-origin"}
        self.admin()
        self.assertEqual(self.ask("POST", "/api/labs", {"path": "/", "name": "n", "version": "1"}, headers=h)[0], 200)
        self.assertEqual(self.ask("POST", "/api/labs", {"path": "/", "name": "m", "version": "1"}, headers={**h, "sec-fetch-site": "same-site"})[0], 403)

    def test_a_devices_page_signs_nobody_out(self):
        """Readers 12-15, P5: the sign-out is a GET too."""
        self.admin()
        web = {"host": "lab.example", "user-agent": "Mozilla/5.0"}
        self.assertEqual(self.ask("GET", "/api/auth/logout", headers={**web, "referer": "http://lab.example:32801/"})[0], 403)
        self.assertEqual(self.ask("GET", "/api/auth")[0], 200)
        self.assertEqual(self.ask("GET", "/api/auth/logout", headers={**web, "referer": "http://lab.example/"})[0], 200)
        self.assertEqual(self.ask("GET", "/api/auth")[0], 401)

    def test_a_start_by_address_is_taken_from_a_script_or_this_servers_page_only(self):
        self.admin()
        lab = self.lab("a")
        self.assertEqual(self.ask("POST", f"{lab}/nodes", {"type": "vpcs", "template": "vpcs", "name": "p", "count": 1})[0], 201)
        web = {"host": "lab.example", "user-agent": "Mozilla/5.0 (X11)"}
        for verb in ("start", "stop", "wipe"):
            for where in ("/nodes/" + verb, f"/nodes/1/{verb}"):
                for h in ({**web, "referer": "http://lab.example:32801/x.html"}, web, {**web, "referer": "about:blank"},
                          {**web, "sec-fetch-site": "same-site"}, {**web, "sec-fetch-site": "cross-site", "referer": "http://lab.example/"},
                          {"host": "lab.example", "origin": "http://lab.example:32801"}):
                    self.assertEqual(self.ask("GET", lab + where, headers=h)[0], 403, (where, h))
                self.assertEqual(self.stopped, [])
        for h in ({}, {"user-agent": "curl/8.9"}, {"user-agent": "python-requests/2.32"}, {**web, "referer": "http://lab.example/lab?x=1"},
                  {**web, "sec-fetch-site": "same-origin"}, {**web, "sec-fetch-site": "none"},
                  # Windows scripts: their default names begin as a browser's (readers 12-15, P2)
                  {**web, "user-agent": "Mozilla/5.0 (Windows NT; Windows NT 10.0; en-US) WindowsPowerShell/5.1.19041.1"},
                  {**web, "user-agent": "Mozilla/5.0 (Windows NT 10.0; Microsoft Windows 10.0.19045; en-US) PowerShell/7.4.1"},
                  {**web, "user-agent": "Mozilla/4.0 (compatible; Win32; WinHttp.WinHttpRequest.5)"}):
            self.assertEqual(self.ask("GET", f"{lab}/nodes/1/start", headers=h)[0], 200, h)
        self.assertEqual(self.ask("GET", f"{lab}/nodes", headers={**web, "referer": "http://lab.example:32801/"})[0], 200)   # reads nothing it can see

    def test_a_picture_in_a_downloaded_lab_acts_on_nothing(self):
        """Final audit, Duet C-509: a device's icon or a note's picture may name a wipe or the sign-out; this server's own page
        asks for it then, as a picture. The app's own calls and an address typed by hand go on."""
        self.admin()
        lab = self.lab("a")
        self.assertEqual(self.ask("POST", f"{lab}/nodes", {"type": "vpcs", "template": "vpcs", "name": "p", "count": 1})[0], 201)
        web = {"host": "lab.example", "user-agent": "Mozilla/5.0 (X11)", "referer": "http://lab.example/lab/a.unl"}
        for h in ({"accept": "image/avif,image/webp,*/*;q=0.8"}, {"accept": "image/webp,*/*"}, {"accept": "text/css,*/*;q=0.1"},
                  {"accept": "text/html,application/xhtml+xml,*/*;q=0.8"}, {"sec-fetch-site": "same-origin", "sec-fetch-dest": "image"},
                  {"sec-fetch-site": "same-origin", "sec-fetch-dest": "document"}):
            for where in (f"{lab}/nodes/1/wipe", f"{lab}/nodes/stop", f"{lab}/nodes/1/start", "/api/auth/logout"):
                self.assertEqual(self.ask("GET", where, headers={**web, **h})[0], 403, (where, h))
        for h in ({"accept": "*/*"}, {}, {"sec-fetch-site": "same-origin", "sec-fetch-dest": "empty", "accept": "*/*"},
                  {"sec-fetch-site": "none", "sec-fetch-dest": "document", "accept": "text/html"}):
            self.assertEqual(self.ask("GET", f"{lab}/nodes/1/start", headers={**web, **h})[0], 200, h)
        self.assertEqual(self.ask("GET", f"{lab}/nodes", headers={**web, "accept": "text/html"})[0], 200)


class AuditLows(Base):
    """Audit 12-13 lows on the lab-file API: exports, folder and import names, a folder's rename, the last hour of an
    account, sign-out, a lab another copy shares, inf/nan."""
    def test_two_exports_in_one_second_are_two_files_and_nothing_named_is_refused(self):
        self.admin()
        self.lab("a")
        now = time.time()
        with patch.object(api.api.time, "time", lambda: now):                       # both in one second
            one = self.ask("POST", "/api/export", {"0": "/a.unl", "path": "/"})[1]["data"]
            two = self.ask("POST", "/api/export", {"0": "/a.unl", "path": "/"})[1]["data"]
        self.assertNotEqual(one, two)
        self.assertRegex(one, r"^/api/Exports/unetlab_export-\d{8}-\d{6}\.zip$")    # under the cookie's own path (T-02)
        self.assertEqual(self.ask("GET", one)[0], 200)
        self.assertEqual(self.ask("GET", one[4:])[0], 200)                            # the old link still works
        self.assertEqual(self.ask("POST", "/api/export", {"0": "/none.unl", "path": "/"})[0], 400)
        d = os.path.join(self.data, "Exports")
        self.assertEqual(len([n for n in os.listdir(d) if n.endswith(".zip")]), 2)    # no empty zip was left

    def test_exports_older_than_a_day_go(self):
        self.admin()
        self.lab("a")
        d = os.path.join(self.data, "Exports")
        os.makedirs(d)
        old = os.path.join(d, "unetlab_export-20200101-000000.zip")
        for p in (old, old + ".owner", os.path.join(d, "keep.txt")):
            open(p, "w").close()
            os.utime(p, (time.time() - 2 * 86400,) * 2)
        self.assertEqual(self.ask("POST", "/api/export", {"0": "/a.unl", "path": "/"})[0], 200)
        left = os.listdir(d)
        self.assertNotIn(os.path.basename(old), left)
        self.assertNotIn(os.path.basename(old) + ".owner", left)
        self.assertIn("keep.txt", left)                                                # never a file it did not make

    def test_folder_names_a_person_cannot_see_or_type_are_refused(self):
        self.admin()
        for bad in (" ", "\t", "a\tb", " lead", "trail ", ".hid", 'q"uote', "Trash"):
            self.assertEqual(self.ask("POST", "/api/folders", {"path": "/", "name": bad})[0], 400, repr(bad))
        self.assertEqual(self.ask("POST", "/api/folders", {"path": "/", "name": "ok name"})[0], 200)
        self.assertEqual(self.ask("POST", "/api/folders", {"path": "/", "name": "plain"})[0], 200)
        self.assertEqual(self.ask("PUT", "/api/folders/plain", {"path": "/.hidden"})[0], 400)
        self.assertEqual(sorted(os.listdir(self.labs)), ["ok name", "plain"])
        os.makedirs(os.path.join(self.labs, "old (2019)"))                       # an older folder's name is not judged
        self.assertEqual(self.ask("POST", "/api/folders", {"path": "/old (2019)", "name": "new"})[0], 200)
        self.assertEqual(self.ask("PUT", "/api/folders/plain", {"path": "/moved"})[0], 200)

    def test_an_import_takes_only_names_the_lab_list_takes_and_its_folders_are_like_the_pages(self):
        self.admin()
        good = '<lab name="imp" id="11111111-2222-4333-8444-555555555555" version="1"></lab>'

        def upload(members):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                for name, text in members.items():
                    z.writestr(name, text)
            b = "xxBOUNDxx"
            raw = (f'--{b}\r\nContent-Disposition: form-data; name="path"\r\n\r\n/\r\n--{b}\r\nContent-Disposition: form-data; name="file"; '
                   f'filename="l.zip"\r\nContent-Type: application/zip\r\n\r\n').encode() + buf.getvalue() + f"\r\n--{b}--\r\n".encode()
            return self.ask("POST", "/api/import", raw=raw, headers={"content-type": f"multipart/form-data; boundary={b}"})[0]
        for bad in (".hid.unl", "sub/.x/l.unl", "Trash/l.unl", "a\tb.unl", "q'x.unl"):
            self.assertEqual(upload({bad: good}), 400, bad)
        self.assertEqual(upload({"fine.unl": good, "page.unl": "<html/>"}), 400)      # not a lab: nothing of it comes (Duet's round 3)
        self.assertEqual(upload({"fine.unl": good, "new.yaml": "version: 1\nname: x\n"}), 400)     # this call takes .unl: a YAML lab is not
        self.assertEqual(os.listdir(self.labs), [])                                   # passed over in silence (reviewer, ar28)
        self.assertEqual(upload({"sub/deep/l.unl": good, "compose.yaml": "services: {}\n"}), 200)
        self.assertEqual(os.stat(os.path.join(self.labs, "sub", "deep")).st_mode & 0o777, 0o755)

    def test_create_clone_and_rename_take_the_names_the_lab_list_takes_and_no_other(self):
        """Duet's round 3, B1-10, B1-N6: a rename took a line break (a lab no call could reach again) and refused "v1.3",
        which create takes; create took ".hid", " lead" and "."."""
        self.admin()
        self.lab("a")
        calls = {"rename": lambda n: self.ask("PUT", "/api/labs/a.unl", {"name": n})[0],
                 "create": lambda n: self.ask("POST", "/api/labs", {"path": "/", "name": n})[0],
                 "clone": lambda n: self.ask("POST", "/api/labs", {"source": "/a.unl", "name": n})[0]}
        for how, call in calls.items():
            for bad in ("x\ny", "a\tb", " ", " lead", "trail ", ".hid", ".", "a" * 61, ""):
                self.assertEqual(call(bad), 400, (how, bad))
        self.assertEqual(sorted(os.listdir(self.labs)), ["a.yaml"])
        self.assertEqual((calls["create"]("v1.3"), calls["clone"]("v1.4"), calls["rename"]("v1.5")), (200, 200, 200))
        self.assertEqual(sorted(os.listdir(self.labs)), ["v1.3.yaml", "v1.4.yaml", "v1.5.yaml"])

    def test_a_cable_changed_here_is_changed_on_the_running_devices_too(self):
        """G step 5: an unplug through this API was saved in the lab, and the running device's traffic went on."""
        self.admin()
        lab = self.lab()
        body = {"type": "vpcs", "template": "vpcs", "name": "PC"}
        self.assertEqual(self.ask("POST", lab + "/nodes", body)[0], 201)
        self.assertEqual(self.ask("POST", lab + "/networks", {"type": "bridge", "name": "n", "visibility": 1})[0], 201)
        seen = []
        def refresh(l, tenant):
            free = self.be.store._locks[self.be.store.file("/a.unl")].acquire(blocking=False)     # the file is let go by then
            if free:
                self.be.store._locks[self.be.store.file("/a.unl")].release()
            seen.append((l, tenant, free))
        def now(path, lab_id):                                                   # live.lab_now: by the path and the lab's own id
            self.assertEqual(lab_id, self.be.store.read("/a.unl").getroot().get("id"))
            return os.path.basename(path)
        mods = (types.SimpleNamespace(), types.SimpleNamespace(refresh_cluster=refresh, lab_now=now), types.SimpleNamespace())
        with patch.object(self.be, "_engine", lambda: mods):
            for method, rest, body, want in (("PUT", "/nodes/1/interfaces", {"0": 1}, 1), ("PUT", "/nodes/1/interfaces", {"0": ""}, 1),
                                             ("PUT", "/nodes/1/interfaces", {"0": 99}, 0), ("PUT", "/networks/1", {"left": 5}, 1),
                                             ("PUT", "/networks", [{"id": 1, "left": 6}], 1), ("PUT", "/nodes/1", {"name": "PC1"}, 0),
                                             ("DELETE", "/networks/1", None, 1), ("DELETE", "/nodes/1", None, 1)):
                seen.clear()
                self.ask(method, lab + rest, body)
                self.assertEqual(seen, [("a.yaml", 0, True)] * want, (method, rest, body))
            mods[1].refresh_cluster = lambda *a: 1 / 0                      # a failure there never fails the call that was written
            self.assertEqual(self.ask("POST", lab + "/networks", {"type": "bridge", "name": "n", "visibility": 1})[0], 201)
            self.assertEqual(self.ask("DELETE", lab + "/networks/1")[0], 200)

    def test_a_running_device_keeps_its_number_of_ports(self):
        """G step 5 review, item 1: fewer ports on a running device took them away under it, dead until a restart."""
        self.admin()
        lab = self.lab()
        self.assertEqual(self.ask("POST", lab + "/nodes", {"type": "qemu", "template": "vios", "name": "R1", "image": "vios-15.9", "ethernet": 4})[0], 201)
        ports = lambda: self.be.store.read("/a.unl").getroot().find(".//node").get("ethernet")
        self.assertEqual(ports(), "4")
        self.up = {1}
        for rest, body in (("/nodes/1", {"ethernet": 2}), ("/nodes", [{"id": 1, "ethernet": 2}]), ("/nodes/1", {"ethernet": 2, "name": "NEW"})):
            code, out = self.ask("PUT", lab + rest, body)[:2]
            self.assertEqual((code, ports()), (400, "4"), rest)
            self.assertIn("stop R1 first", json.dumps(out) if not isinstance(out, (str, bytes)) else str(out))
        self.assertEqual(self.ask("PUT", lab + "/nodes/1", {"ethernet": 4, "name": "R2"})[0], 201)     # the same number: not a change
        self.up = set()
        self.assertEqual((self.ask("PUT", lab + "/nodes/1", {"ethernet": 2})[0], ports()), (201, "2"))
        # on another machine, starting, or not known yet: the live engine says so
        class Refused(Exception):                                                # as core.Fail: its sentence is `msg`
            msg = "not known yet"
        def live(run=(), starting=False, known=True):
            def need(doc):
                if not known:
                    raise Refused
            return types.SimpleNamespace(need_known=need, remote_running=lambda doc: set(run), _starting_now=lambda doc, n: starting)
        for l in (live(run=[1]), live(starting=True), live(known=False)):
            with patch.object(self.be, "_engine", lambda: (types.SimpleNamespace(), l, types.SimpleNamespace())):
                self.assertEqual((self.ask("PUT", lab + "/nodes/1", {"ethernet": 3})[0], ports()), (400, "2"))
        with patch.object(self.be, "_engine", lambda: (types.SimpleNamespace(), live(), types.SimpleNamespace())):
            self.assertEqual((self.ask("PUT", lab + "/nodes/1", {"ethernet": 3})[0], ports()), (201, "3"))

    def test_a_refused_folder_move_lets_no_lab_go(self):
        """Duet's round 3, B1-N3: a folder moved into itself was refused after every lab in it had left the live engine."""
        self.admin()
        os.makedirs(os.path.join(self.labs, "f"))
        self.assertEqual(self.ask("POST", "/api/labs", {"path": "/f", "name": "l"})[0], 200)
        went = []
        with patch.object(self.be, "let_go", lambda rel: went.append(rel) or True):
            self.assertEqual(self.ask("PUT", "/api/folders/f", {"path": "/f/in"})[0], 400)
            self.assertEqual(self.ask("PUT", "/api/folders/", {"path": "/all"})[0], 400)
        self.assertEqual((went, sorted(os.listdir(self.labs))), ([], ["f"]))

    def test_a_folder_renamed_lets_each_of_its_labs_go_first_and_stops_when_one_cannot(self):
        self.admin()
        os.makedirs(os.path.join(self.labs, "f", "g"))
        self.assertEqual(self.ask("POST", "/api/labs", {"path": "/f/g", "name": "inner"})[0], 200)
        went = []
        with patch.object(self.be, "let_go", lambda rel: went.append(rel) or False):
            self.assertEqual(self.ask("PUT", "/api/folders/f", {"path": "/h"})[0], 400)
        self.assertEqual(went, ["/f/g/inner.unl"])
        self.assertTrue(os.path.isdir(os.path.join(self.labs, "f")))                  # its unsaved edits were not saved: kept
        with patch.object(self.be, "let_go", lambda rel: True):
            self.assertEqual(self.ask("PUT", "/api/folders/f", {"path": "/h"})[0], 200)

    def test_an_account_signs_in_in_its_last_hour(self):
        accounts.add("late", "pw", expiration=int(time.time()) + 600)
        self.assertEqual(self.sign_in("late")[0], 200)

    def test_sign_out_ends_the_cookie_the_sign_in_set(self):
        self.admin()
        st, d, r = self.ask("GET", "/api/auth/logout")
        sets = [v for k, v in r.headers if k == "Set-Cookie"]
        self.assertTrue(any(re.match(r"^unetlab_session=; domain=lab\.example; path=/api/; expires=", v) for v in sets), sets)

    def test_a_deleted_lab_never_stops_the_devices_another_copy_of_it_runs(self):
        stopped = []
        labs_mod = types.SimpleNamespace(stop_devices=lambda p: stopped.append(p) or {"failed": []},
                                         id_elsewhere=lambda lab_id, p: lab_id == "11111111-2222-4333-8444-555555555555")
        be = api.Backend(labs=self.labs, data=self.data)
        with open(os.path.join(self.labs, "c.yaml"), "w") as f:
            f.write('<lab name="c" id="11111111-2222-4333-8444-555555555555" version="1"></lab>')
        doc = types.SimpleNamespace(id="11111111-2222-4333-8444-555555555555", nodes=lambda: {})
        with patch.dict(sys.modules, {"labs": labs_mod}), patch.object(be, "_engine", lambda: True):
            be.lab_stop("/c.unl", doc, {})
            self.assertEqual(stopped, [])
            doc.id = "99999999-2222-4333-8444-555555555555"
            be.lab_stop("/c.unl", doc, {})
            self.assertEqual(len(stopped), 1)

    def test_inf_and_nan_never_crash_a_call(self):
        self.assertEqual(api.api.number(float("inf")), 0)
        self.assertEqual(api.api.number(float("nan")), 0)
        self.assertEqual(api.api.text(float("inf")), "inf")
        self.admin()
        self.lab("a")
        st, _, _ = self.ask("PUT", "/api/labs/a.unl", raw=b'{"name": "a", "version": 1e400, "description": NaN}')
        self.assertLess(st, 500)

    def test_a_lab_that_does_not_dump_leaves_no_temporary_file(self):
        self.admin()
        self.lab("a")
        with patch.object(real_labstore, "text", side_effect=ValueError("bad tree")):
            with self.assertRaises(ValueError):
                self.be.store.write("/a.unl", object())
        self.assertEqual([n for n in os.listdir(self.labs) if n.endswith(".tmp")], [])


class AuditLabFile(Base):
    """Audit 12-13: an edit never moves a lab's file, an import never shares another lab's id, a locked lab is not changed."""
    def test_an_edit_without_a_name_never_renames_the_file(self):
        self.admin()
        self.lab("a", '<lab name="inner" id="11111111-2222-4333-8444-555555555555" version="1"></lab>')
        self.assertEqual(self.ask("PUT", "/api/labs/a.unl", {"description": "new words"})[0], 200)
        self.assertEqual(sorted(os.listdir(self.labs)), ["a.yaml"])
        self.assertEqual(self.ask("PUT", "/api/labs/a.unl", {"name": "x\ny", "description": "more"})[0], 200)    # a name that is
        self.assertEqual(sorted(os.listdir(self.labs)), ["a.yaml"])                   # refused is none (Duet's round 3)
        with open(os.path.join(self.labs, "a.yaml")) as f:
            self.assertIn("description: more\n", f.read())
        self.assertEqual(self.ask("PUT", "/api/labs/a.unl", {"name": "b"})[0], 200)  # a name sent still renames
        self.assertEqual(sorted(os.listdir(self.labs)), ["b.yaml"])

    def test_an_import_whose_id_another_lab_carries_is_a_lab_of_its_own(self):
        self.admin()
        same = "11111111-2222-4333-8444-555555555555"
        labs_mod = types.SimpleNamespace(id_elsewhere=lambda lab_id, p: lab_id == same)
        tree = unl.load(f'<lab name="x" id="{same}" version="1"><topology><nodes><node id="1" name="R" type="vpcs" uuid="aaaaaaaa-2222-4333-8444-555555555555"/></nodes></topology></lab>')
        with patch.dict(sys.modules, {"labs": labs_mod}):
            got = self.be.store.add("/x.unl", tree)
        self.assertEqual(got, "/x.unl")                                               # its own name: nothing is there
        text_ = open(os.path.join(self.labs, "x.yaml")).read()
        self.assertNotIn(same, text_)
        self.assertNotIn("aaaaaaaa-2222-4333-8444-555555555555", text_)

    def test_a_locked_lab_is_never_changed_through_this_api(self):
        self.admin()
        lab = self.lab("a")
        self.assertEqual(self.ask("POST", f"{lab}/networks", {"type": "bridge", "name": "n1"})[0], 201)
        self.assertEqual(self.ask("PUT", f"{lab}/Lock")[0], 200)
        before = open(os.path.join(self.labs, "a.yaml")).read()
        for method, path, body in (("POST", f"{lab}/networks", {"type": "bridge", "name": "n2"}), ("PUT", lab, {"description": "x"}),
                                   ("PUT", f"{lab}/networks/1", {"name": "m"}), ("DELETE", f"{lab}/networks/1", None),
                                   ("PUT", f"{lab}/nodes/export", None)):
            st, d, _ = self.ask(method, path, body)
            self.assertEqual((st, d["message"]), (400, "The lab is locked: unlock it in Lab, Lock lab."), (method, path))
        self.assertEqual(open(os.path.join(self.labs, "a.yaml")).read(), before)
        self.assertEqual(self.ask("PUT", f"{lab}/Unlock")[0], 200)
        self.assertEqual(self.ask("PUT", lab, {"description": "x"})[0], 200)

    def test_a_device_of_a_locked_lab_is_not_stopped_by_a_delete_that_is_refused(self):
        """Duet's round 3, B1-N4: the running device was stopped first, then the delete refused."""
        self.admin()
        text_ = '<lab name="a" id="11111111-2222-4333-8444-555555555555" version="1"{}><topology><nodes><node id="1" name="R" type="vpcs"/></nodes></topology></lab>'
        lab = self.lab("a", text_.format(' lock="1"'))
        self.up.add(1)
        self.assertEqual(self.ask("DELETE", f"{lab}/nodes/1")[0], 400)
        self.assertEqual((self.stopped, self.up), ([], {1}))
        self.lab("a", text_.format(""))
        self.assertEqual(self.ask("DELETE", f"{lab}/nodes/1")[0], 200)                # unlocked: stopped, then deleted
        self.assertEqual(self.stopped, [("stop", [1])])

    def test_a_number_of_thousands_of_digits_never_breaks_a_labs_calls(self):
        """Final list 47: a ram or delay of 5,000 digits in a lab file: every device call of that lab answered 500."""
        self.admin()
        for k in ("ram", "delay", "cpu", "ethernet"):
            lab = self.lab("a", '<lab name="a" id="11111111-2222-4333-8444-555555555555" version="1"><topology><nodes><node id="1" name="R" type="qemu" '
                           f'template="vios" image="vios-15.9" left="1" top="1" {k}="{"9" * 5000}"/></nodes></topology></lab>')
            self.assertEqual([self.ask("GET", lab + p)[0] for p in ("", "/nodes", "/nodes/1", "/nodes/1/interfaces", "/topology")], [200] * 5, k)

    def test_a_refused_rename_or_move_leaves_the_lab_open_in_the_live_engine(self):
        """Final list 45 (B1-N3's sibling for one lab): the lab left the live engine before the call was looked at."""
        self.admin()
        text_ = '<lab name="{}" id="11111111-2222-4333-8444-55555555555{}" version="1"{}><topology><nodes/><networks/></topology></lab>'
        lab = self.lab("a", text_.format("a", 1, ""))
        self.lab("taken", text_.format("taken", 2, ""))
        self.lab("locked", text_.format("locked", 3, ' lock="1"'))
        os.makedirs(os.path.join(self.labs, "f"))
        gone = []
        with patch.object(self.be, "let_go", lambda rel: not gone.append(rel)):
            for path, body in ((lab + "/move", {"path": "/nowhere"}), (lab + "/move", {"path": "/"}), (lab, {"name": "taken"}), (lab, {"name": "a\nb"}),
                               ("/api/labs/locked.unl", {"name": "free"}), ("/api/labs/locked.unl/move", {"path": "/f"}), ("/api/labs/none.unl/move", {"path": "/f"})):
                st, _, _ = self.ask("PUT", path, body)
                self.assertEqual((st == 200, gone), (False, []), (path, body))
            self.assertEqual((self.ask("PUT", lab, {"name": "b"})[0], gone), (200, ["/a.unl"]))      # taken: let go before its file moves
            self.assertEqual((self.ask("PUT", "/api/labs/b.unl/move", {"path": "/f"})[0], gone), (200, ["/a.unl", "/b.unl"]))

"""twinax's own web front (EVE removal, part 4): the addresses Apache served for twinax, served by the service itself
with the same cache rules; the service's routes reached with the path and the caller's address as before; /Exports and
/Logs closed; nothing outside the served folders ever read."""
import gzip, http.client, json, os, shutil, socket, ssl, subprocess, sys, tempfile, threading, time, unittest, unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import webfront


class Service(BaseHTTPRequestHandler):
    """A stand-in for the service's handler (core.H): says what it was asked, as it saw it."""
    protocol_version = "HTTP/1.0"
    rbufsize = 0

    def log_message(self, *a):
        pass

    def handle_one(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.dumps({"method": method, "path": self.path, "for": self.headers.get_all("X-Forwarded-For"),
                           "host": self.headers.get("X-Forwarded-Host"), "proto": self.headers.get("X-Forwarded-Proto"),
                           "body": self.rfile.read(n).decode() if n else "", "timeout": self.connection.gettimeout(),
                           "keepalive": self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.handle_one("GET")

    def do_POST(self):
        self.handle_one("POST")


class Api:
    def __init__(self):
        self.seen = []

    def __call__(self, r):
        self.seen.append(r)

        class R:
            status, body = 201, b'{"ok":1}'
            headers = [("Content-Type", "application/json"), ("Set-Cookie", "unetlab_session=x; path=/api/; HttpOnly; HttpOnly; SameSite=Lax")]
        return R


class Request:
    def __init__(self, method, path, query, headers, body, client):
        self.method, self.path, self.query, self.headers, self.body, self.client = method, path, query, headers, body, client


class Base(unittest.TestCase):
    read_s, max_conn, one_address, head_s, body_s, service = 30, 1024, None, 30, 20, Service

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="front-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        www, data, img = (os.path.join(self.dir, d) for d in ("www", "data", "img"))
        for d, files in ((www, {"term.html": "<p>term</p>", "twinax-cli.py": "#!py", "vendor/x.js": "x()", "app/index.html": "<html>app</html>",
                                "app/favicon.png": "PNG", "app/assets/index-abc.js": "console.log(1);" * 100, "app/assets/a.css": "a{}",
                                "app/brand/logo.svg": "<svg/>", "app/fonts/f.woff2": "W"}),
                         (data, {"icons/mine.svg": "<svg onload=1/>", "policy.json": "{}", "accounts.json": "secret"}),
                         (img, {"icons/Router.png": "R", "cloud.png": "C"})):
            for name, text in files.items():
                os.makedirs(os.path.dirname(os.path.join(d, name)), exist_ok=True)
                with open(os.path.join(d, name), "w") as f:
                    f.write(text)
        self.api = Api()
        self.cfg = webfront.Config(www=www, data=data, images=(img,), eveapi=self.api, read_s=self.read_s, max_conn=self.max_conn,
                                   one_address=self.one_address, head_s=self.head_s, body_s=self.body_s,
                                   whoami=lambda cookie, ip: {"username": "a"} if "unetlab_session=ok" in cookie else None,
                                   token_user=lambda t: "a" if t == "good" else None)
        self.cfg.request = Request
        self.up = webfront.start(self.service, ThreadingHTTPServer, self.cfg, http=("127.0.0.1", 0), https=None, say=lambda s: None)
        self.addCleanup(lambda: [(s.shutdown(), s.server_close()) for s in self.up])
        self.port = self.up[0].server_address[1]

    def ask(self, path, method="GET", headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            c.request(method, path, body=body, headers=headers or {})
            r = c.getresponse()
            return r.status, dict((k.lower(), v) for k, v in r.getheaders()), r.read()
        finally:
            c.close()


class Addresses(Base):
    def test_a_path_no_url_parser_takes_is_refused_with_an_answer(self):
        """Audit 12-13, T-03: `//[x` made urlsplit raise; the handler went on with no URL, sent nothing and wrote a
        traceback per request to the journal, before any sign-in. (Python 3.11+ reduces a leading // first: the parser's
        refusal is forced here, as an older Python or another odd form gives it.)"""
        real = webfront.urllib.parse.urlsplit
        def split(u, *a, **k):
            if "bad-url" in str(u):
                raise ValueError("Invalid IPv6 URL")
            return real(u, *a, **k)
        with unittest.mock.patch.object(webfront.urllib.parse, "urlsplit", split):
            self.assertEqual(self.ask("/bad-url")[0], 400)
        self.assertEqual(self.ask("//[x")[0], 404)                         # what a current Python makes of it

    def test_the_app_page_at_every_page_address(self):
        for path in ("/", "/login", "/login/", "/console", "/ds", "/lab/a/b c.unl", "/lab/x.unl?x=1"):
            st, h, body = self.ask(path.replace(" ", "%20"))
            self.assertEqual((st, body, h["cache-control"]), (200, b"<html>app</html>", "no-cache"), path)
            self.assertTrue(h["content-type"].startswith("text/html"))

    def test_cache_rules(self):
        self.assertEqual(self.ask("/assets/index-abc.js")[1]["cache-control"], "public, max-age=31536000, immutable")
        self.assertEqual(self.ask("/brand/logo.svg")[1]["cache-control"], "public, max-age=86400")
        self.assertEqual(self.ask("/fonts/f.woff2")[1]["cache-control"], "public, max-age=86400")
        self.assertEqual(self.ask("/favicon.png")[1]["cache-control"], "public, max-age=86400")
        self.assertEqual(self.ask("/images/icons/Router.png")[1]["cache-control"], "public, max-age=86400")
        self.assertEqual(self.ask("/static/term.html")[1]["cache-control"], "no-cache")
        self.assertEqual(self.ask("/static/vendor/x.js")[1]["cache-control"], "no-cache")
        self.assertNotIn("cache-control", self.ask("/static/twinax-cli.py")[1])
        self.assertEqual(self.ask("/images/cloud.png")[0], 200)

    def test_uploaded_icons_cannot_run_scripts(self):
        st, h, body = self.ask("/images/icons/uploaded/mine.svg")
        self.assertEqual((st, h["x-content-type-options"], h["content-security-policy"], h["cache-control"]),
                         (200, "nosniff", "default-src 'none'; style-src 'unsafe-inline'", "public, max-age=86400"))

    def test_closed_folders(self):
        for path in ("/Exports", "/Exports/x.zip", "/Exports/unetlab_export-20261208-120000.zip/..", "/Logs/", "/Logs/access.txt"):
            self.assertEqual(self.ask(path)[0], 403, path)
        self.assertEqual(webfront.resolve("/Exports/unetlab_export-20261208-120000.zip", None), ("eveapi",))   # its maker's (M40)
        self.assertEqual(self.ask("/static")[1]["location"], "/static/")
        self.assertEqual(self.ask("/static/")[0], 403)                       # a folder is never listed
        self.assertEqual(self.ask("/static/vendor/")[0], 403)

    def test_nothing_outside_the_served_folders(self):
        for path in ("/static/../data/accounts.json", "/static/%2e%2e/data/accounts.json", "/assets/../../data/policy.json",
                     "/images/icons/uploaded/../accounts.json", "/images/icons/uploaded/..%2faccounts.json", "/themes/adminLTE/", "/html5/",
                     "/files/windows.zip", "/accounts.json", "/assets/none.js", "/static/%00"):
            st, _, body = self.ask(path)
            self.assertIn(st, (403, 404), path)
            self.assertNotIn(b"secret", body)
        os.symlink(os.path.join(self.dir, "data", "accounts.json"), os.path.join(self.dir, "www", "leak.txt"))
        self.assertEqual(self.ask("/static/leak.txt")[0], 404)               # a link out of the folder is outside it

    def test_only_reads_on_files(self):
        self.assertEqual(self.ask("/assets/a.css", "POST", body="x")[0], 405)
        st, h, body = self.ask("/assets/a.css", "HEAD")
        self.assertEqual((st, body, h["content-length"]), (200, b"", "3"))

    def test_rdp_link_file(self):
        st, h, body = self.ask("/rdp/?target=lab.example&port=32769")
        self.assertEqual((st, h["content-type"]), (200, "application/x-rdp"))
        self.assertIn("lab.example_32769.rdp", h["content-disposition"])
        self.assertIn(b"full address:s:lab.example:32769", body)
        self.assertEqual(self.ask("/rdp/?target=a%0d%0aX:1&port=1")[0], 400)


class Revalidation(Base):
    def test_not_sent_again_when_unchanged(self):
        st, h, body = self.ask("/assets/index-abc.js")
        self.assertEqual(self.ask("/assets/index-abc.js", headers={"If-None-Match": h["etag"]})[0], 304)
        self.assertEqual(self.ask("/assets/index-abc.js", headers={"If-Modified-Since": h["last-modified"]})[0], 304)
        p = os.path.join(self.dir, "www", "app", "assets", "index-abc.js")
        with open(p, "a") as f:
            f.write("more")
        os.utime(p, (time.time() + 5, time.time() + 5))
        st2, h2, body2 = self.ask("/assets/index-abc.js", headers={"If-None-Match": h["etag"]})
        self.assertEqual(st2, 200)
        self.assertTrue(body2.endswith(b"more"))

    def test_compressed_for_browsers_that_ask(self):
        plain = self.ask("/assets/index-abc.js")
        self.assertNotIn("content-encoding", plain[1])
        st, h, body = self.ask("/assets/index-abc.js", headers={"Accept-Encoding": "gzip, deflate"})
        self.assertEqual((h["content-encoding"], h["vary"]), ("gzip", "Accept-Encoding"))
        self.assertEqual(gzip.decompress(body), plain[2])
        self.assertLess(len(body), len(plain[2]))
        self.assertNotIn("content-encoding", self.ask("/favicon.png", headers={"Accept-Encoding": "gzip"})[1])
        st, h2, plain = self.ask("/assets/index-abc.js", headers={"Accept-Encoding": "gzip;q=0"})         # audit 12-08, M97
        self.assertNotIn("content-encoding", h2)
        self.assertEqual(h2["vary"], "Accept-Encoding")
        self.assertNotEqual(h2["etag"], h["etag"])                       # each form has its own validator

    def test_one_byte_range_is_answered_with_its_part(self):
        """Audit 12-13, T-06: Range was ignored (200, the whole file): a resumed download of a large file began again."""
        whole = self.ask("/assets/index-abc.js")[2]
        st, h, body = self.ask("/assets/index-abc.js", headers={"Range": "bytes=2-9", "Accept-Encoding": "gzip"})
        self.assertEqual((st, body, h["content-range"]), (206, whole[2:10], f"bytes 2-9/{len(whole)}"))
        self.assertNotIn("content-encoding", h)                          # the part of the file itself
        self.assertEqual(self.ask("/assets/index-abc.js", headers={"Range": "bytes=-4"})[2], whole[-4:])
        self.assertEqual(self.ask("/assets/index-abc.js", headers={"Range": f"bytes={len(whole)}-"})[0], 416)
        self.assertEqual(self.ask("/assets/index-abc.js", headers={"Range": "bytes=0-1,4-5"})[:1], (200,))   # several: all of it
        for huge in ("9" * 5000 + "-", "0-" + "9" * 5000, "-" + "9" * 5000):      # int() refuses them: the connection just closed (B2-N2)
            self.assertEqual(self.ask("/assets/index-abc.js", headers={"Range": "bytes=" + huge})[::2], (200, whole), huge[:3])
        st, h, body = self.ask("/assets/index-abc.js", headers={"Range": "bytes=2-9", "If-Range": '"old"'})
        self.assertEqual((st, body), (200, whole))                       # changed since the caller's part: all of it


class ServiceRoutes(Base):
    def test_paths_reach_the_service_as_before(self):
        for public, inner in (("/api/twinax/status", "/status"), ("/api/twinax/v1/labs/a%20b?x=1", "/v1/labs/a%20b?x=1"),
                              ("/api/twinax/lab", "/lab"), ("/api/twinax/ws?lab=/x.unl&v=3", "/ws?lab=/x.unl&v=3"),
                              ("/api/twinax/term?x=1", "/term?x=1"), ("/api/twinax/term", "/term"), ("/api/twinax/", "/")):
            self.assertEqual(json.loads(self.ask(public)[2])["path"], inner, public)

    def test_the_callers_address_is_the_connections_never_its_own_word(self):
        got = json.loads(self.ask("/api/twinax/status", headers={"X-Forwarded-For": "6.6.6.6", "X-Forwarded-Host": "evil", "Host": "lab.example:80"})[2])
        self.assertEqual((got["for"], got["host"], got["proto"]), (["127.0.0.1"], "lab.example:80", "http"))

    def test_post_body_goes_through(self):
        got = json.loads(self.ask("/api/twinax/token", "POST", {"X-Requested-With": "twinax", "Content-Type": "application/json"}, '{"name":"ci"}')[2])
        self.assertEqual((got["method"], got["path"], got["body"]), ("POST", "/token", '{"name":"ci"}'))

    def test_eve_api_calls_go_to_the_compatible_api(self):
        st, h, body = self.ask("/api/auth/login?x=1", "POST", {"Content-Type": "application/json", "Cookie": "a=b"}, '{"username":"u"}')
        self.assertEqual((st, body), (201, b'{"ok":1}'))
        self.assertIn("HttpOnly", h["set-cookie"])
        self.assertIn("SameSite=Lax", h["set-cookie"])
        r = self.api.seen[-1]
        self.assertEqual((r.method, r.path, r.query, r.body, r.client), ("POST", "/api/auth/login", {"x": "1"}, b'{"username":"u"}', "127.0.0.1"))
        self.assertEqual(self.ask("/api/twinax")[0], 201)                    # not twinax's own prefix: the compatible API answers
        self.assertEqual(self.ask("/api/labs/x.unl", "POST", {"Content-Length": str(17 << 20), "Cookie": "unetlab_session=ok"})[0], 413)


class Limits(Base):
    """The accounts/API review of 12-05: a connection that stalls ends, connections are capped, nothing large is held
    for a caller not signed in."""
    read_s, max_conn, one_address = 0.5, 3, 3

    def raw(self, data=b""):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        self.addCleanup(s.close)
        if data:
            s.sendall(data)
        return s

    def closed_within(self, s, seconds):
        """Seconds until the front closed the connection (whatever it sent first is read and dropped)."""
        started = time.monotonic()
        s.settimeout(seconds)
        try:
            while s.recv(65536):
                pass
        except ConnectionResetError:
            pass
        return time.monotonic() - started

    def test_an_idle_connection_is_closed(self):
        self.assertLess(self.closed_within(self.raw(), 5), 3)

    def test_stalled_headers_are_ended(self):
        self.assertLess(self.closed_within(self.raw(b"GET /assets/a.css HTTP/1.0\r\nHost: x\r\n"), 5), 3)

    def test_a_stalled_body_is_ended_and_never_reaches_the_api(self):
        s = self.raw(b"POST /api/labs/x.unl HTTP/1.0\r\nCookie: unetlab_session=ok\r\nContent-Type: application/json\r\n"
                     b"Content-Length: 100\r\n\r\n{\"name\"")
        self.assertLess(self.closed_within(s, 5), 3)
        self.assertEqual(self.api.seen, [])

    def test_the_service_keeps_its_own_connections_open_and_every_one_is_kept_alive(self):
        got = json.loads(self.ask("/api/twinax/status")[2])
        self.assertEqual((got["timeout"], bool(got["keepalive"])), (None, True))

    def test_connections_above_the_cap_are_closed_at_once(self):
        held = [self.raw() for _ in range(self.max_conn)]
        time.sleep(0.2)                                                  # the front has taken all three
        self.assertLess(self.closed_within(self.raw(), 5), 0.4)          # the fourth: closed before any read limit
        for s in held:
            s.close()
        for _ in range(50):
            try:
                if self.ask("/assets/a.css")[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.05)
        self.assertEqual(self.ask("/assets/a.css")[0], 200)              # the slots came back

    def test_a_large_body_is_read_only_after_sign_in(self):
        head = (b"POST /api/import HTTP/1.0\r\nContent-Type: multipart/form-data; boundary=x\r\nContent-Length: %d\r\n%s\r\n")
        with patch.object(webfront, "PRE_AUTH", 1024):
            s = self.raw(head % (50 << 20, b"") + b"x" * 2048)            # 50 MB announced, 2 kB sent, no session
            s.settimeout(5)
            self.assertTrue(s.recv(64).startswith(b"HTTP/1.0 201"))     # answered (the API says "not signed in") at once
            self.assertEqual(self.api.seen[-1].body, b"")
            s = self.raw(head % (4096, b"Cookie: unetlab_session=ok\r\n") + b"y" * 4096)
            s.settimeout(5)
            self.assertTrue(s.recv(64).startswith(b"HTTP/1.0 201"))
            self.assertEqual(self.api.seen[-1].body, b"y" * 4096)
            st = self.ask("/api/auth/login", "POST", {"Content-Type": "application/json"}, '{"username":"u","password":"p"}')[0]
            self.assertEqual((st, self.api.seen[-1].body), (201, b'{"username":"u","password":"p"}'))   # a sign-in is read


class SlowCallers(Base):
    """Audit 12-08, M1: the read limit alone starts again at every byte, so a caller that sent one byte now and then kept
    its connection for ever; 1024 of them, with no account, kept every slot and the server was shut for everyone."""
    read_s, head_s, body_s, max_conn, one_address = 0.6, 1.0, 1.0, 4, 2
    raw = Limits.raw

    def trickle(self, s, data, every=0.2, most=6.0):
        """One byte at a time, each well inside the read limit. -> seconds until the front closed the connection."""
        started = time.monotonic()
        for i in range(len(data)):
            try:
                s.sendall(data[i:i + 1])
                s.settimeout(every)
                if s.recv(4096) == b"":
                    break
            except TimeoutError:
                pass
            except OSError:
                break
            if time.monotonic() - started > most:
                break
        return time.monotonic() - started

    def test_a_request_head_sent_a_byte_at_a_time_ends_at_its_total_time(self):
        took = self.trickle(self.raw(), b"GET /assets/a.css HTTP/1.0\r\n" + b"X-Pad: " + b"a" * 200 + b"\r\n\r\n")
        self.assertLess(took, 2.5)                                      # one second of head time, never 40 s of trickle

    def test_a_body_sent_a_byte_at_a_time_ends_and_never_reaches_the_api(self):
        s = self.raw(b"POST /api/labs/x.unl HTTP/1.0\r\nCookie: unetlab_session=ok\r\nContent-Type: application/json\r\n"
                     b"Content-Length: 300\r\n\r\n")
        self.assertLess(self.trickle(s, b"x" * 300), 2.5)
        self.assertEqual(self.api.seen, [])

    def test_a_body_that_keeps_coming_at_a_fair_rate_is_read_past_the_first_limit(self):
        with patch.object(webfront, "BODY_RATE", 100):                  # 100 bytes buy a second
            s = self.raw(b"POST /api/labs/x.unl HTTP/1.0\r\nCookie: unetlab_session=ok\r\nContent-Type: application/json\r\n"
                         b"Content-Length: 1200\r\n\r\n")
            for _ in range(6):                                          # 1.8 s in all: past the 1 s a silent body gets
                s.sendall(b"y" * 200)
                time.sleep(0.3)
            s.settimeout(5)
            self.assertTrue(s.recv(64).startswith(b"HTTP/1.0 201"))
        self.assertEqual(self.api.seen[-1].body, b"y" * 1200)

    def test_requests_on_one_kept_connection_each_get_their_own_time(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(c.close)
        for _ in range(3):
            c.request("GET", "/assets/a.css")
            r = c.getresponse()
            self.assertEqual((r.status, r.read()), (200, b"a{}"))
            time.sleep(0.45)                                            # 1.35 s in all, past one head time

    def test_a_body_without_a_length_is_refused_and_never_read_as_a_request(self):
        s = self.raw(b"POST /api/labs/x.unl HTTP/1.1\r\nHost: x\r\nCookie: unetlab_session=ok\r\nTransfer-Encoding: chunked\r\n\r\n"
                     b"1c\r\nGET /assets/a.css HTTP/1.1\r\n\r\n0\r\n\r\n")
        s.settimeout(5)
        got = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            got += chunk
        self.assertIn(b" 411 ", got.split(b"\r\n")[0])
        self.assertEqual((got.count(b"HTTP/1."), self.api.seen), (1, []))       # one answer, then closed: nothing smuggled

    def test_one_address_never_holds_every_slot(self):
        held = [self.raw() for _ in range(2)]                           # all this address may hold
        time.sleep(0.2)
        self.assertLess(Limits.closed_within(self, self.raw(), 5), 0.4)  # its third: closed at once
        other = socket.create_connection(("127.0.0.1", self.port), timeout=5, source_address=("127.0.0.2", 0))
        self.addCleanup(other.close)
        other.sendall(b"GET /assets/a.css HTTP/1.0\r\n\r\n")
        self.assertTrue(other.recv(64).startswith(b"HTTP/1.0 200"))    # another caller is still served
        for s in held:
            s.close()
        time.sleep(0.3)
        self.assertEqual(self.ask("/assets/a.css")[0], 200)              # and its own slots came back

    def test_a_tls_handshake_that_never_finishes_is_not_waited_for(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)

        class Stuck:
            fileno, settimeout = a.fileno, a.settimeout

            def do_handshake(self):
                raise webfront.ssl.SSLWantReadError()
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            webfront.handshake(Stuck(), started + 0.4)
        self.assertLess(time.monotonic() - started, 1.5)


class SlowCallersUnbuffered(SlowCallers):
    """The same with the service's own handler shape (it reads its socket unbuffered)."""
    class service(Service):
        rbufsize = 0

        def handle_one(self, method):
            n, parts = int(self.headers.get("Content-Length") or 0), []
            while n > 0:
                chunk = self.rfile.read(n)
                if not chunk:
                    break
                parts.append(chunk)
                n -= len(chunk)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()


class PreAuth(Base):
    """Nothing large is held for a caller not signed in on the service's routes either (its own class: the connection cap
    of Limits would close a reply's connection that is still lingering)."""
    read_s = 0.5
    raw = Limits.raw

    def reply_of(self, s):
        s.settimeout(5)
        got = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                return got
            got += chunk

    def test_a_large_body_on_the_services_routes_is_read_only_after_sign_in(self):
        """Re-check of 12-05: /api/twinax goes to the service, which reads up to 16 MiB of JSON before its own
        sign-in check; 1024 connections of it were 16 GiB before anyone signed in."""
        head = b"POST %s HTTP/1.0\r\nX-Requested-With: twinax\r\nContent-Type: application/json\r\nContent-Length: %d\r\n%s\r\n"
        with patch.object(webfront, "PRE_AUTH", 1024):
            for path in (b"/api/twinax/token", b"/api/twinax/lab/new", b"/api/twinax/v1/labs", b"/api/twinax/ws"):
                for who in (b"", b"Cookie: unetlab_session=gone\r\n", b"Authorization: Bearer bad\r\n",
                            b"Authorization: Bearer bad\r\nCookie: unetlab_session=ok\r\n"):     # the service goes by the token
                    started = time.monotonic()
                    got = self.reply_of(self.raw(head % (path, 16 << 20, who) + b"x" * 2048))      # 16 MiB announced, 2 kB sent
                    self.assertTrue(got.startswith(b"HTTP/1.0 401"), (path, who, got[:60]))       # the stand-in only says 200
                    self.assertIn(b'"not signed in"', got)
                    self.assertLess(time.monotonic() - started, 3)
            for path, inner in (("/api/twinax/token", "/token"), ("/api/twinax/lab/new", "/lab/new")):
                for who in ({"Cookie": "a=b; unetlab_session=ok"}, {"Authorization": "Bearer good"}):
                    st, _, body = self.ask(path, "POST", {"X-Requested-With": "twinax", **who}, "y" * 4096)
                    got = json.loads(body)
                    self.assertEqual((st, got["path"], got["body"]), (200, inner, "y" * 4096), (path, who))
                st, _, body = self.ask(path, "POST", {"X-Requested-With": "twinax"}, "z" * 1024)   # small: the service's to answer
                self.assertEqual((st, json.loads(body)["body"]), (200, "z" * 1024))


class Doors(unittest.TestCase):
    def test_one_door_for_ipv6_and_ipv4_callers(self):
        d = tempfile.mkdtemp(prefix="front-")
        self.addCleanup(shutil.rmtree, d, True)
        up = webfront.start(Service, ThreadingHTTPServer, webfront.Config(www=d, data=d), http=("::", 0), https=None, say=lambda s: None)
        self.addCleanup(lambda: [(s.shutdown(), s.server_close()) for s in up])
        self.assertEqual(len(up), 1)
        port = up[0].server_address[1]
        hosts = ["127.0.0.1"] + (["::1"] if up[0].address_family == socket.AF_INET6 else [])
        for host in hosts:
            c = http.client.HTTPConnection(host, port, timeout=10)
            c.request("GET", "/api/twinax/x")
            self.assertEqual(json.loads(c.getresponse().read())["for"], [host], host)     # an IPv4 caller is named as before
            c.close()
        if len(hosts) < 2:
            self.skipTest("no IPv6 on this machine: the door fell back to IPv4 (checked above)")

    def test_a_taken_port_is_said_and_left(self):
        d = tempfile.mkdtemp(prefix="front-")
        self.addCleanup(shutil.rmtree, d, True)
        taken = ThreadingHTTPServer(("127.0.0.1", 0), Service)
        self.addCleanup(taken.server_close)
        said = []
        up = webfront.start(Service, ThreadingHTTPServer, webfront.Config(www=d, data=d), http=taken.server_address, https=None, say=said.append)
        self.assertEqual(up, [])
        self.assertEqual(len(said), 1)

    @unittest.skipUnless(shutil.which("openssl"), "no openssl here")
    def test_gzip_goes_only_to_a_caller_that_takes_it(self):
        """Audit 12-08, M97: the coding's name was looked for and its q-value ignored: `gzip;q=0` was sent gzip."""
        for header, want in (("gzip", True), ("gzip, deflate, br", True), ("br;q=1.0, gzip;q=0.5", True), ("x-gzip", True), ("*", True),
                             ("gzip;q=0", False), ("gzip; q=0.0, br", False), ("*;q=0", False), ("br, deflate", False), ("identity", False),
                             ("", False), (None, False), ("gzip;q=0, *", False)):
            self.assertEqual(webfront.accepts_gzip(header), want, header)

    def test_an_answer_whose_reader_takes_nothing_is_given_up(self):
        """Audit 12-08, M109: a backup download whose reader stopped reading held a connection for ever."""
        a, b = socket.socketpair()
        self.addCleanup(a.close); self.addCleanup(b.close)
        webfront.send_limit(a, 1)
        t0, sent = time.monotonic(), 0
        with self.assertRaises(OSError):
            while time.monotonic() - t0 < 20:
                sent += a.send(b"x" * 65536)                           # nobody reads on the other end
        self.assertLess(time.monotonic() - t0, 10)
        self.assertGreater(sent, 0)
        a2, b2 = socket.socketpair()
        self.addCleanup(a2.close); self.addCleanup(b2.close)
        webfront.send_limit(a2, 1)
        b2.settimeout(3)
        a2.sendall(b"ping")
        time.sleep(1.5)                                                # a quiet connection is not a stalled one
        a2.sendall(b"pong")
        self.assertEqual(b2.recv(16), b"pingpong")

    def test_a_certificate_and_a_key_that_are_not_one_pair_are_made_again(self):
        """Audit 12-08, M79: both files there was enough; a pair that did not match (a restore of mixed files) failed to
        load at every start and HTTPS stayed down."""
        d = tempfile.mkdtemp(prefix="front-")
        self.addCleanup(shutil.rmtree, d, True)
        cfg = webfront.Config(www=d, data=d)
        import unittest.mock
        no_stock = unittest.mock.patch.object(webfront.os.path, "isfile", lambda p, real=os.path.isfile: real(p) and "snakeoil" not in p)
        with no_stock, unittest.mock.patch("builtins.print"):
            cert, key = webfront.tls_files(cfg)
            self.assertTrue(webfront.pair_ok(cert, key))
            first = open(cert).read()
            other = tempfile.mkdtemp(prefix="front-")
            self.addCleanup(shutil.rmtree, other, True)
            c2, k2 = webfront.tls_files(webfront.Config(www=other, data=other))
            shutil.copy(k2, key)                                       # the key of another pair beside this certificate
            self.assertFalse(webfront.pair_ok(cert, key))
            self.assertIsNone(webfront.tls_files(cfg, make=False))     # never handed out as it is
            cert, key = webfront.tls_files(cfg)                        # made again: a pair that loads
            self.assertTrue(webfront.pair_ok(cert, key))
            self.assertNotEqual(open(cert).read(), first)

    @unittest.skipUnless(shutil.which("openssl"), "no openssl here")
    def test_a_live_socket_of_an_https_page_can_be_handed_to_a_helper(self):
        """12-20, the owner's console over https: "Disconnected" at once. The console route gives its socket's descriptor to a helper
        process; on the TLS socket its text went out bare and the browser dropped the connection. Every test before used http."""
        class Live(BaseHTTPRequestHandler):
            rbufsize, protocol_version = 0, "HTTP/1.0"
            def log_message(self, *a): pass
            def handle_one(self, method):
                self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")
                fd = self.connection.fileno()
                # says hello, gives back what it gets until a line "bye", then a long last word
                subprocess.Popen([sys.executable, "-c", f"""import os, socket
s = socket.socket(fileno={fd}); s.sendall(b"hello"); got = b""
while b"bye" not in got[-8:]:
    d = s.recv(65536); got = got[-8:] + d; s.sendall(d)
s.sendall(b"z" * 3000000)"""], pass_fds=[fd]).wait(30)
        d = tempfile.mkdtemp(prefix="front-")
        self.addCleanup(shutil.rmtree, d, True)
        up = webfront.start(Live, ThreadingHTTPServer, webfront.Config(www=d, data=d), http=("127.0.0.1", 0), https=("127.0.0.1", 0), say=lambda s: None)
        self.addCleanup(lambda: [(s.shutdown(), s.server_close()) for s in up])
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        for door, wrap in zip(up, (lambda s: s, ctx.wrap_socket)):
            c = wrap(socket.create_connection(door.server_address[:2], 10))
            self.addCleanup(c.close)
            c.sendall(b"GET /api/twinax/term?node=1 HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
            def read(until):
                got = b""
                while not until(got):
                    part = c.recv(65536)
                    if not part:
                        break
                    got += part
                return got
            self.assertTrue(read(lambda g: g.endswith(b"hello")).startswith(b"HTTP/1.1 101"))
            paste = b"x" * 400000                                        # more than one TLS record, both ways at once
            threading.Thread(target=c.sendall, args=(paste,), daemon=True).start() if door is up[0] else c.sendall(paste[:60000])
            n = len(paste) if door is up[0] else 60000
            self.assertEqual(read(lambda g: len(g) >= n), b"x" * n)
            c.sendall(b"bye")
            last = read(lambda g: False)                                 # to its end: nothing of the last words is lost
            self.assertEqual((last[:3], len(last)), (b"bye", 3000003))

    def test_the_labs_live_channel_speaks_over_https(self):
        """Review 12-20: the real route set a TCP option on its socket, which a local pair's end refuses: over https its hello never came."""
        import types
        from types import SimpleNamespace as NS
        from unittest import mock
        core = types.ModuleType("core")
        core.DATA, core.EXTRA_ROUTES, core.Fail, core.need_lab = "/unused", {}, type("Fail", (Exception,), {}), lambda user: "/x.yaml"
        core.lab_uuid = core.lab_nodes = core.console_dial = core.exists = core.SENT = None                  # term takes them by name; not asked here
        mods = patch.dict(sys.modules, {"core": core})        # for the whole test: live imports some of it as it runs
        mods.start(); self.addCleanup(mods.stop)
        # the real ones, over the stand-in core: a stand-in another test file left loaded (no file of its own) goes too (12-20: the
        # full run had a bare `engine` here, this file alone did not)
        left = [n for n, m in sys.modules.items() if n not in ("core", "__main__") and getattr(m, "__spec__", None) is None and not getattr(m, "__file__", None)]
        [sys.modules.pop(m, None) for m in ["live", "term", *left]]
        import live
        class Live(BaseHTTPRequestHandler):
            rbufsize, protocol_version = 0, "HTTP/1.0"
            def log_message(self, *a): pass
            def handle_one(self, method):
                live.r_ws(NS(handler=self, user={"username": "u", "role": "admin"}, cookie="", q={}))
        lab = NS(run="r1", lock=threading.RLock(), events_since=lambda v, run: None)
        for p in (mock.patch.object(live, "lab_file", lambda u: "/x.yaml"), mock.patch.object(live, "full_snapshot", lambda lab, u: {"lab": {}}), mock.patch.object(live, "presence", lambda p: None),
                  mock.patch.object(live.engine, "get", lambda p: lab), mock.patch.object(live.engine, "subscribe", lambda p, f: None), mock.patch.object(live.engine, "unsubscribe", lambda p, f: None)):
            p.start(); self.addCleanup(p.stop)
        d = tempfile.mkdtemp(prefix="front-")
        self.addCleanup(shutil.rmtree, d, True)
        up = webfront.start(Live, ThreadingHTTPServer, webfront.Config(www=d, data=d), http=("127.0.0.1", 0), https=("127.0.0.1", 0), say=lambda s: None)
        self.addCleanup(lambda: [(s.shutdown(), s.server_close()) for s in up])
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        for door, wrap in zip(up, (lambda s: s, ctx.wrap_socket)):
            c = wrap(socket.create_connection(door.server_address[:2], 5))
            self.addCleanup(c.close)
            c.sendall(b"GET /api/twinax/ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA==\r\n\r\n")
            got = b""
            while b"snapshot" not in got:
                part = c.recv(65536)
                self.assertTrue(part, ("closed", got[-200:]))
                got += part
            self.assertIn(b"hello", got)
            self.assertNotIn(b" 500 ", got)

    def test_https_door_with_its_own_certificate(self):
        d = tempfile.mkdtemp(prefix="front-")
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "app"))
        with open(os.path.join(d, "app", "index.html"), "w") as f:
            f.write("tls")
        cfg = webfront.Config(www=d, data=d, tls=("/nonexistent/c", "/nonexistent/k"))
        import unittest.mock
        with unittest.mock.patch.object(webfront.os.path, "isfile", lambda p, real=os.path.isfile: real(p) and "snakeoil" not in p):
            up = webfront.start(Service, ThreadingHTTPServer, cfg, http=None, https=("127.0.0.1", 0), say=lambda s: None)
        self.addCleanup(lambda: [(s.shutdown(), s.server_close()) for s in up])
        self.assertEqual(len(up), 1)
        self.assertEqual(oct(os.stat(os.path.join(d, "web-tls", "key.pem")).st_mode & 0o777), "0o600")
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        c = http.client.HTTPSConnection("127.0.0.1", up[0].server_address[1], timeout=10, context=ctx)
        c.request("GET", "/")
        self.assertEqual(c.getresponse().read(), b"tls")
        c.close()
        c = http.client.HTTPSConnection("127.0.0.1", up[0].server_address[1], timeout=10, context=ctx)
        c.request("GET", "/api/twinax/x")
        self.assertEqual(json.loads(c.getresponse().read())["proto"], "https")
        c.close()
        plain = http.client.HTTPConnection("127.0.0.1", up[0].server_address[1], timeout=5)      # not TLS: dropped, the door stays up
        try:
            plain.request("GET", "/")
            plain.getresponse()
        except Exception:
            pass
        plain.close()
        c = http.client.HTTPSConnection("127.0.0.1", up[0].server_address[1], timeout=10, context=ctx)
        c.request("GET", "/")
        self.assertEqual(c.getresponse().status, 200)
        c.close()


class BusyDoor(unittest.TestCase):
    def test_a_door_held_at_start_opens_by_itself_once_free(self):
        """Duet E:LIVE-8: 443 held by another program when twinax started stayed shut until a restart."""
        holder = socket.socket()
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port, said = holder.getsockname()[1], []
        with patch.object(webfront, "BUSY_RETRY_S", 0.2):
            up = webfront.start(Service, ThreadingHTTPServer, webfront.Config(www=tempfile.mkdtemp(), data=tempfile.mkdtemp(), images=()),
                                http=("127.0.0.1", port), https=None, say=said.append)
            self.addCleanup(lambda: [(s.shutdown(), s.server_close()) for s in up])
            self.assertEqual(up, [])                                        # held: not open
            self.assertIn("tried again", said[0])
            holder.close()
            end = time.monotonic() + 10
            while not up and time.monotonic() < end:
                time.sleep(0.1)
        self.assertEqual([s.server_address[1] for s in up], [port])       # opened by itself, no restart
        self.assertIn("opened", said[-1])
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("GET", "/firstrun")
        self.assertTrue(c.getresponse().status)                             # and it answers
        c.close()


if __name__ == "__main__":
    unittest.main()

"""twinax's own web front: the app, API and consoles served in the service's own process.

One listener on port 80 (HTTP is the main door) and one on 443 with the server's self-signed certificate, both answering:
    /                      /login /console /ds /lab/<path>     the app's page (never cached: "no-cache")
    /assets/ /brand/ /fonts/ /favicon.png                      the app's files (assets for a year, the rest for a day)
    /static/                                                     the capture view, the console page, the command line
    /images/icons/uploaded/    icons uploaded in the image store (nosniff, no scripts);  /images/...   device icons
    /api/twinax/...  (+ its WebSockets)                        twinax's own API: the service's routes
    /api/...                                                   the EVE-compatible API (eveapi)
    /Exports/<export>.zip  an export's zip, to the signed-in account that made it or an admin (eveapi)
    /Exports /Logs         otherwise closed (403)
Nothing else is served. The service's own handler class is wrapped, not changed: a request for the service reaches it
with the path Apache used to give it and with X-Forwarded-For / X-Forwarded-Host set here from the connection itself
(whatever a client sent under those names is dropped), so every route reads the caller exactly as before.
"""
import collections, contextlib, errno, gzip, io, mimetypes, os, posixpath, re, select, socket, socketserver, ssl, subprocess, threading, time
import struct
import urllib.parse
from email.utils import formatdate, parsedate_to_datetime

import tlspipe

TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".html": "text/html; charset=utf-8",
         ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
         ".ico": "image/x-icon", ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".json": "application/json",
         ".map": "application/json", ".txt": "text/plain; charset=utf-8", ".py": "text/x-python; charset=utf-8",
         ".wasm": "application/wasm", ".webp": "image/webp", ".pdf": "application/pdf"}
SQUEEZE = ("text/", "application/json", "image/svg+xml", "application/wasm")
YEAR, DAY, FRESH = "public, max-age=31536000, immutable", "public, max-age=86400", "no-cache"
ICON_HEADERS = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"}
MAX_JSON, MAX_UPLOAD = 16 << 20, 200 << 20
PRE_AUTH = 64 << 10                            # the most read from a caller not signed in, on every route (a sign-in is a few hundred bytes)
READ_S = 30                                    # a request line, headers, a body or a file send that stalls this long ends
MAX_CONN = 1024                                # connections served at once by both doors; one more is closed at once
# What Apache's mod_reqtimeout gave in front of the service (audit 12-08, M1: READ_S alone starts again at every byte, so
# one byte every 29 s on each of 1024 connections, from anyone and without an account, kept every slot and the app, both
# APIs and every console were shut for everyone):
SEND_STALL_S = 120            # an answer whose reader takes nothing for this long is given up (Apache's TimeOut was 300)
HEAD_S = 30                                    # a whole request head, the TLS handshake included, counted from the accept
BODY_S, BODY_RATE = 20, 500                    # a body: this long, plus one second for every 500 bytes that arrived


class Timed(socket.SocketIO):
    """A connection's reads. While `end` is set, the waits together end at that time, however the bytes are spread;
    with `rate`, every byte that arrives buys its share of a second. Otherwise the socket's own limit rules."""
    def __init__(self, sock, stall):
        super().__init__(sock, "rb")
        self.end, self.rate, self.stall = None, 0, stall

    def readinto(self, b):
        if self.end is None:
            return super().readinto(b)
        left = self.end - time.monotonic()
        if left <= 0:
            raise TimeoutError("the request came too slowly")
        self._sock.settimeout(min(left, self.stall))
        n = super().readinto(b)
        if n and self.rate:
            self.end += n / self.rate
        return n

    @contextlib.contextmanager
    def within(self, seconds, rate=0):
        was = self._sock.gettimeout()
        self.end, self.rate = time.monotonic() + seconds, rate
        try:
            yield
        finally:
            self.end, self.rate = None, 0
            with contextlib.suppress(OSError):
                self._sock.settimeout(was)


def handshake(sock, end):
    """The TLS handshake inside the request head's time: one sent a byte at a time is not waited for."""
    sock.settimeout(0)
    p = select.poll()                          # (not select(): a file number above 1023 is an error there)
    while True:
        try:
            return sock.do_handshake()
        except ssl.SSLWantReadError:
            want = select.POLLIN
        except ssl.SSLWantWriteError:
            want = select.POLLOUT
        left = end - time.monotonic()
        if left <= 0:
            raise TimeoutError("the TLS handshake came too slowly")
        p.register(sock, want)
        p.poll(left * 1000)


class Config:
    """Where things are. Every value can be given; the defaults are the installed layout."""
    def __init__(self, www="/opt/twinax/www", data="/var/lib/twinax/data", images=("/opt/twinax/www/images", "/opt/unetlab/html/images"),
                 eveapi=None, tls=None, whoami=None, read_s=READ_S, max_conn=MAX_CONN, token_user=None, head_s=HEAD_S,
                 body_s=BODY_S, one_address=None):
        self.head_s, self.body_s = head_s, body_s
        self.one_address = one_address or max(1, max_conn // 2)   # the most one address holds: never every slot
        self.www, self.app, self.data, self.images = www, os.path.join(www, "app"), data, tuple(images)
        self._eveapi, self.tls, self._whoami, self.read_s, self.max_conn = eveapi, tls, whoami, read_s, max_conn
        self._token_user = token_user

    def signed_in(self, cookie, ip):
        """Whether a request's cookie is a live session (a large body is read only for one)."""
        if self._whoami is None:
            import accounts
            self._whoami = accounts.whoami
        return self._whoami(cookie, ip) is not None

    def token_ok(self, token):
        """Whether an API token (Authorization: Bearer) belongs to an account (a large body is read only for one)."""
        if self._token_user is None:
            import accounts
            self._token_user = accounts.token_user
        return bool(token) and self._token_user(token) is not None

    def eveapi(self, request):
        if self._eveapi is None:
            import eveapi
            self._eveapi = lambda r: eveapi.handle(r, eveapi.default())
        return self._eveapi(request)

    def request(self, *a, **kw):
        import eveapi
        return eveapi.Request(*a, **kw)


# ---------------------------------------------------------------- which answer for which address
def resolve(path, cfg):
    """The answer to a (decoded) address, as a tuple:
        ("redirect", to)   ("deny",)   ("missing",)   ("eveapi",)   ("rdp",)
        ("service", path for the service)
        ("file", folder it must stay inside, path under it, Cache-Control or None, extra headers)"""
    if "\0" in path or not path.startswith("/"):
        return ("missing",)
    if re.fullmatch(r"/Exports/unetlab_export-[0-9]{8}-[0-9]{6}\.zip", path):
        return ("eveapi",)                         # an export's zip, to the account that made it (audit M40)
    if re.match(r"/(Exports|Logs)(/|$)", path):
        return ("deny",)
    for public, inner in (("/api/twinax/ws", "/ws"), ("/api/twinax/term", "/term"), ("/api/twinax/", "/")):
        if path.startswith(public):
            return ("service", inner + path[len(public):])
    if path == "/api" or path.startswith("/api/"):
        return ("eveapi",)
    if path.startswith("/images/icons/uploaded/"):
        return ("file", os.path.join(cfg.data, "icons"), path[len("/images/icons/uploaded/"):], DAY, ICON_HEADERS)
    if path.startswith("/images/"):
        return ("file", cfg.images, path[len("/images/"):], DAY if path.startswith("/images/icons") else None, {})
    m = re.fullmatch(r"/(assets|brand|fonts)/(.*)", path)
    if m:
        return ("file", cfg.app, f"{m.group(1)}/{m.group(2)}", YEAR if m.group(1) == "assets" else DAY, {})
    if path in ("/favicon.png", "/favicon.ico"):
        return ("file", cfg.app, "favicon.png", DAY, {})
    if re.fullmatch(r"/(login|console|ds)?/?", path) or path.startswith("/lab/"):
        return ("file", cfg.app, "index.html", FRESH, {})
    if path == "/static":
        return ("redirect", "/static/")
    if path.startswith("/static/"):
        return ("file", cfg.www, path[len("/static/"):], FRESH if path.endswith((".js", ".css", ".html")) else None, {})
    if path in ("/rdp", "/rdp/"):
        return ("rdp",)
    return ("missing",)


def find(roots, rel):
    """The file `rel` names inside one of the folders, never outside it (a link out of it counts as outside); a folder
    answers with its index.html when it has one. -> the path, "" for a folder with no page, None for nothing."""
    for root in (roots,) if isinstance(roots, str) else roots:
        base = os.path.realpath(root)
        p = os.path.realpath(os.path.join(base, posixpath.normpath("/" + rel).lstrip("/")))
        if p != base and not p.startswith(base + os.sep):
            continue
        if os.path.isdir(p):
            if os.path.isfile(os.path.join(p, "index.html")):
                return os.path.join(p, "index.html")
            return ""
        if os.path.isfile(p):
            return p
    return None


def byte_range(value, size):
    """One `Range: bytes=a-b` (or `a-`, `-n`) -> (first, last) inside the file; "unsatisfiable" when it lies past its end;
    None for none, several ranges or another unit (the whole file is sent: allowed by RFC 9110)."""
    m = re.fullmatch(r"\s*bytes\s*=\s*([0-9]{0,18})\s*-\s*([0-9]{0,18})\s*", value or "")     # (int() refuses thousands of digits: B2-N2)
    if not m or not (m.group(1) or m.group(2)):
        return None
    if not m.group(1):                                  # the last n bytes
        n = int(m.group(2))
        return (max(0, size - n), size - 1) if n and size else "unsatisfiable"
    first = int(m.group(1))
    if first >= size:
        return "unsatisfiable"
    last = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
    return (first, last) if last >= first else None


def content_type(path):
    ext = os.path.splitext(path)[1].lower()
    return TYPES.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"


_squeezed, _squeezed_lock = {}, threading.Lock()


def squeezed(path, st):
    """The file gzip-compressed, kept for as long as the file does not change (64 MiB of them at most)."""
    key = (path, st.st_mtime_ns, st.st_size)
    with _squeezed_lock:
        hit = _squeezed.get(key)
    if hit is None:
        with open(path, "rb") as f:
            hit = gzip.compress(f.read(), 6, mtime=0)
        with _squeezed_lock:
            if sum(len(v) for v in _squeezed.values()) + len(hit) > (64 << 20):
                _squeezed.clear()
            _squeezed[key] = hit
    return hit


def rdp_file(query):
    """A remote-desktop link file for a device's console (`/rdp/?target=<server>&port=<port>`)."""
    target, port = str(query.get("target") or ""), str(query.get("port") or "")
    if not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]{1,255}", target) or not re.fullmatch(r"[0-9]{1,5}", port):
        return None
    body = "\r\n".join(["screen mode id:i:2", "smart sizing:i:1", "autoreconnection enabled:i:1", "authentication level:i:0",
                        "prompt for credentials:i:0", f"full address:s:{target}:{port}"]) + "\r\n"
    return f"{target}_{port}.rdp", body.encode()


def _inner(raw, inner):
    """The service's path for a public one, with the caller's own spelling of everything after the prefix (an encoded
    character stays encoded, as the proxy before passed it)."""
    for public, to in (("/api/twinax/ws", "/ws"), ("/api/twinax/term", "/term"), ("/api/twinax/", "/")):
        if raw.startswith(public):
            return to + raw[len(public):]
    return urllib.parse.quote(inner, safe="/%+:@!$&'()*,;=~")


# ---------------------------------------------------------------- the handler in front of the service's own
def front(base, cfg=None):
    """A request handler class: `base` (the service's: it must have handle_one(method), as core.H does) with this front
    before it."""
    cfg = cfg or Config()

    class Front(base):
        server_version, sys_version = "twinax", ""
        disable_nagle_algorithm = True         # an answer's headers and its body never wait on each other (two small writes)
        timeout = cfg.read_s                   # request line, headers, body, file sends: each read or write ends after this

        def setup(self):
            sock = self.request
            head_end = time.monotonic() + cfg.head_s
            sock.settimeout(cfg.read_s)
            with contextlib.suppress(OSError):  # a peer that is gone (a laptop shut) is found, even on a lifted WebSocket
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                for name, v in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 6)):
                    if hasattr(socket, name):
                        sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), v)
            host = str(self.client_address[0])
            if host.startswith("::ffff:") and "." in host:  # the dual-stack door: an IPv4 caller is named as before
                self.client_address = (host[7:],) + tuple(self.client_address[1:2])
            if isinstance(sock, ssl.SSLSocket):  # the handshake is this connection's own wait, not the listener's
                handshake(sock, head_end)
                sock.settimeout(cfg.read_s)
            super().setup()
            old, self.timed = self.rfile, Timed(self.connection, cfg.read_s)
            self.rfile = self.timed if self.rbufsize == 0 else io.BufferedReader(self.timed, max(self.rbufsize, io.DEFAULT_BUFFER_SIZE))
            old.close()
            self.timed.end, self.served = head_end, False

        def handle_one_request(self):
            if self.served:                     # a later request on this connection: its own head time, from here
                self.timed.end = time.monotonic() + cfg.head_s
            self.served = True
            super().handle_one_request()

        def read_body(self, n):                 # the service's own body read: the same total time and least rate
            with self.timed.within(cfg.body_s, BODY_RATE):
                return super().read_body(n)

        def do_GET(self):
            self.handle_one("GET")

        def do_POST(self):
            self.handle_one("POST")

        def do_PUT(self):
            self.handle_one("PUT")

        def do_DELETE(self):
            self.handle_one("DELETE")

        def do_HEAD(self):
            self.handle_one("HEAD")

        def do_OPTIONS(self):
            self.handle_one("OPTIONS")

        def handle_one(self, method):
            self.timed.end = None               # the head is in
            self.request.settimeout(cfg.read_s)
            if self.headers.get("Transfer-Encoding"):   # a body without a length is not read here: it is refused and the
                self.close_connection = True            # connection ends, so its bytes are never taken for the next
                return self._plain(411, "Length required")   # request (audit 12-08, M17)
            try:
                url = urllib.parse.urlsplit(self.path)
                act = resolve(urllib.parse.unquote(url.path), cfg)
            except ValueError:                              # `//[x`: a path no URL parser takes (T-03: `url` was left
                try:                                        # unbound, a traceback per request and no answer)
                    return self._plain(400, "Bad request")
                except OSError:
                    self.close_connection = True
                    return
            kind = act[0]
            if kind == "service":
                if method in ("HEAD", "OPTIONS"):
                    return self._plain(501, "Unsupported method")
                try:
                    if self._unsigned_large():          # the service reads up to 16 MiB of JSON before it asks who calls
                        self._send(401, b'{"status":"fail","message":"not signed in"}',
                                   {"Content-Type": "application/json", "Cache-Control": "no-store"})
                        return self._linger()
                except OSError:
                    self.close_connection = True
                    return
                self.path = _inner(url.path, act[1]) + (f"?{url.query}" if url.query else "")
                for name in ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Real-IP", "Forwarded"):
                    del self.headers[name]                  # only what this front saw itself is passed on
                self.headers["X-Forwarded-For"] = self.client_address[0]
                self.headers["X-Forwarded-Host"] = self.headers.get("Host") or ""
                self.headers["X-Forwarded-Proto"] = "https" if isinstance(self.request, ssl.SSLSocket) else "http"
                self.request.settimeout(None)               # the service's own: WebSockets and captures stay open while
                send_limit(self.request, SEND_STALL_S)      # quiet; its body reads keep their own limit (core.H.read_body).
                # A reader that takes nothing for SEND_STALL_S is let go (M109)
                live = isinstance(self.request, ssl.SSLSocket) and "websocket" in (self.headers.get("Upgrade") or "").lower()
                return self._unwrapped(lambda: super(Front, self).handle_one(method)) if live else super().handle_one(method)
            try:
                return self._front(method, url, act)
            except OSError:                                 # a caller that stalled (the read limit) or went away
                self.close_connection = True

        def _unwrapped(self, serve):
            """A live socket of an https page: the service gets a plain socket, one thread here carries it to and from the TLS one.
            Those routes hand their socket's descriptor to a helper process, or read and write it in two threads: on the TLS socket
            itself the helper wrote bare text into it and the browser ended every console at once (owner, 12-20)."""
            tls, files = self.request, (self.connection, self.rfile, self.wfile)
            near, far = socket.socketpair()
            send_limit(near, SEND_STALL_S)
            with contextlib.suppress(OSError):
                tls.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)      # what the service asks of its own end means this one

            def carry():
                try:
                    tlspipe.pump(tls, far, stall=SEND_STALL_S)
                except (OSError, ValueError):
                    pass                                    # the browser is gone
                finally:
                    far.close()                             # the service reads the end of its socket
            carrier = threading.Thread(target=carry, daemon=True, name="twinax-tls-live")
            carrier.start()
            self.request = self.connection = near
            self.rfile, self.wfile = near.makefile("rb", 0), socketserver._SocketWriter(near)
            self.close_connection = True
            try:
                return serve()
            finally:
                with contextlib.suppress(OSError):
                    near.shutdown(socket.SHUT_RDWR)         # also where a helper still holds a copy; what was written is still sent
                carrier.join(SEND_STALL_S + 5)              # its last words are out before the server closes the TLS socket
                self.rfile.close(); near.close()
                self.request, (self.connection, self.rfile, self.wfile) = tls, files
                self.close_connection = True

        def _front(self, method, url, act):
            kind = act[0]
            if kind == "eveapi":
                return self._eveapi(method, url)
            if method not in ("GET", "HEAD"):
                return self._plain(405, "Method not allowed", {"Allow": "GET, HEAD"})
            if kind == "redirect":
                to = act[1] + (f"?{url.query}" if url.query else "")
                return self._plain(302, "", {"Location": urllib.parse.quote(to, safe="/%+:@!$&'()*,;=~?#")})
            if kind == "deny":
                return self._plain(403, "Forbidden")
            if kind == "rdp":
                made = rdp_file(dict(urllib.parse.parse_qsl(url.query)))
                if made is None:
                    return self._plain(400, "Bad request")
                return self._send(200, made[1], {"Content-Type": "application/x-rdp", "Cache-Control": "public",
                                                 "Content-Disposition": f"attachment; filename={made[0]}"}, method)
            if kind == "file":
                p = find(act[1], act[2])
                if p == "":
                    return self._plain(403, "Forbidden")
                if p:
                    return self._file(method, p, FRESH if p.endswith(".html") and act[1] == cfg.app else act[3], act[4])
            return self._plain(404, "Not found")

        # -------- answers
        def _send(self, code, body, headers, method="GET"):
            self.send_response(code)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if method != "HEAD" and body:
                self.wfile.write(body)

        def _plain(self, code, text, headers=None):
            self._send(code, (text + "\n").encode() if text else b"", {"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store", **(headers or {})})

        def _file(self, method, path, cache, extra):
            try:
                st = os.stat(path)
            except OSError:
                return self._plain(404, "Not found")
            ctype = content_type(path)
            # which form goes out is chosen first, by what the caller accepts (its q-values read: `gzip;q=0` declines
            # it), and each form has its own validator and says it varies, on a 304 too: a caller that declined gzip
            # was sent it, and a cache could hand one form to a caller that asked for the other (audit 12-08, M97)
            squeeze = ctype.startswith(SQUEEZE) and st.st_size > 256
            want = byte_range(self.headers.get("Range"), st.st_size)              # one `bytes=` range: 206 (audit 12-13, T-06)
            packed = squeeze and st.st_size <= (32 << 20) and want is None and accepts_gzip(self.headers.get("Accept-Encoding"))
            etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}{"-gz" if packed else ""}"'
            head = {"Content-Type": ctype, "Last-Modified": formatdate(st.st_mtime, usegmt=True), "ETag": etag, **extra}
            if squeeze:
                head["Vary"] = "Accept-Encoding"
            if cache:
                head["Cache-Control"] = cache
            if self._unchanged(etag, st.st_mtime):
                self.send_response(304)
                for k in ("ETag", "Cache-Control", "Last-Modified", "Vary"):
                    if k in head:
                        self.send_header(k, head[k])
                self.end_headers()
                return
            if packed:
                head["Content-Encoding"] = "gzip"
                return self._send(200, squeezed(path, st), head, method)
            if want is not None and self.headers.get("If-Range") not in (None, etag):
                want = None                                 # the file changed since the part the caller has: all of it
            if want == "unsatisfiable":
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{st.st_size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = want if want is not None else (0, st.st_size - 1)
            self.send_response(206 if want is not None else 200)
            for k, v in head.items():
                self.send_header(k, v)
            self.send_header("Accept-Ranges", "bytes")
            if want is not None:
                self.send_header("Content-Range", f"bytes {start}-{end}/{st.st_size}")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            if method != "HEAD":
                with open(path, "rb") as f:
                    f.seek(start)
                    left = end - start + 1                  # exactly the size announced, whatever is appended meanwhile
                    while left > 0:
                        chunk = f.read(min(left, 1 << 16))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)

        def _unchanged(self, etag, mtime):
            tag = self.headers.get("If-None-Match")
            if tag is not None:
                return etag in [t.strip() for t in tag.split(",")] or tag.strip() == "*"
            since = self.headers.get("If-Modified-Since")
            if since:
                try:
                    return int(mtime) <= parsedate_to_datetime(since).timestamp()
                except (TypeError, ValueError, IndexError):
                    return False
            return False

        def _body(self, limit):
            try:
                left = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            if left < 0 or left > limit:
                return None
            parts = []
            with self.timed.within(cfg.body_s, BODY_RATE):
                while left > 0:                             # the service's socket file is unbuffered: read until all is in
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        return None
                    parts.append(chunk)
                    left -= len(chunk)
            return b"".join(parts)

        def _unsigned_large(self):
            """A body above PRE_AUTH from a caller with neither a live session nor a known API token: never handed to the
            service, which would read it before its own sign-in check (no route of the service takes more than a few
            hundred bytes before sign-in). A length that is not a number is the service's to refuse; it reads nothing."""
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return False
            if size <= PRE_AUTH:
                return False
            auth = self.headers.get("Authorization") or ""
            bearer = auth[7:].strip() if auth.startswith("Bearer ") else None
            if bearer:
                return not cfg.token_ok(bearer)
            return not cfg.signed_in(self.headers.get("Cookie") or "", self.client_address[0])

        def _eveapi(self, method, url):
            upload = "multipart/form-data" in (self.headers.get("Content-Type") or "")
            try:
                size = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                size = -1
            unread = False
            if size > PRE_AUTH and not cfg.signed_in(self.headers.get("Cookie") or "", self.client_address[0]):
                body, unread = b"", True                    # never held before sign-in: the API answers "not signed in"
            else:
                body = self._body(MAX_UPLOAD if upload else MAX_JSON)
            if body is None:
                self._send(413, b'{"code":413,"status":"fail","message":"request too large"}', {"Content-Type": "application/json"})
                return self._linger()
            r = cfg.eveapi(cfg.request(method, url.path, dict(urllib.parse.parse_qsl(url.query)), {k: v for k, v in self.headers.items()},
                                       body, self.client_address[0]))
            self.send_response(r.status)
            for k, v in r.headers:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(r.body)))
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(r.body)
            if unread:
                self._linger()

        def _linger(self):
            """An answer given before the body was read: the rest that is already on its way is read and dropped for a
            moment (as Apache's lingering close), so the caller reads the answer instead of a reset connection."""
            self.close_connection = True
            with contextlib.suppress(OSError):
                self.wfile.flush()
                self.request.shutdown(socket.SHUT_WR)
                self.request.settimeout(0.5)
                end = time.monotonic() + 2
                while time.monotonic() < end and self.request.recv(1 << 16):
                    pass

    return Front


# ---------------------------------------------------------------- listeners
CERT = [None]                   # the certificate the HTTPS door serves, once it is open


def tls_files(cfg, make=True):
    """(certificate, key) for the HTTPS door: the pair given, twinax's own (made once, self-signed, as the old front's
    was), or the system's stock pair where there is one. None when there is none and none can be made."""
    own = os.path.join(cfg.data, "web-tls")
    pairs = ([tuple(cfg.tls)] if cfg.tls else []) + [(os.path.join(own, "cert.pem"), os.path.join(own, "key.pem")),
                                                    ("/etc/ssl/certs/ssl-cert-snakeoil.pem", "/etc/ssl/private/ssl-cert-snakeoil.key")]
    for cert, key in pairs:
        if os.path.isfile(cert) and os.path.isfile(key):
            if pair_ok(cert, key):
                return cert, key
            # both files are there and they are not one pair (a restore of mixed files, a cut between the two renames
            # below): chosen by presence alone, the same pair failed to load at every start and the HTTPS door stayed
            # shut (audit 12-08, M79). The next pair is looked at; twinax's own is made again below
            print(f"webfront: {cert} and {key} are not a certificate and its key: not used", flush=True)
    if not make:
        return None
    cert, key = pairs[-2]
    try:
        os.makedirs(own, mode=0o700, exist_ok=True)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650", "-subj", f"/CN={socket.gethostname() or 'twinax'}",
                        "-keyout", key + ".tmp", "-out", cert + ".tmp"], check=True, capture_output=True, timeout=60)
        os.chmod(key + ".tmp", 0o600)
        os.replace(key + ".tmp", key)
        os.replace(cert + ".tmp", cert)
        return cert, key
    except (OSError, subprocess.SubprocessError):
        return None


def accepts_gzip(header):
    """Does an Accept-Encoding header take gzip? Its own q-value decides (0 declines it), else the `*` entry's; a header
    that does not name it does not take it (RFC 9110, 12.5.3)."""
    named, star = None, None
    for part in str(header or "").split(","):
        name, _, params = part.strip().partition(";")
        q = 1.0
        m = re.search(r"(?:^|;)\s*q\s*=\s*([0-9.]+)", params)
        if m:
            try:
                q = float(m.group(1))
            except ValueError:
                q = 0.0
        name = name.strip().lower()
        if name in ("gzip", "x-gzip"):
            named = q
        elif name == "*":
            star = q
    return (named if named is not None else star or 0.0) > 0


def send_limit(sock, seconds):
    """A send on this socket that makes no progress for `seconds` fails (the kernel's own send timeout; reads are not
    touched, so a quiet WebSocket or capture stays open). A backup download whose reader stopped reading held its
    connection and the open archive for ever: the old front cut such a caller off (audit 12-08, M109)."""
    with contextlib.suppress(OSError, AttributeError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("ll", int(seconds), 0))


def pair_ok(cert, key):
    """Do the two files load as one certificate with its key?"""
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
        return True
    except (ssl.SSLError, OSError, ValueError):
        return False


def tls_server(server_class):
    class Secure(server_class):
        context = None

        def get_request(self):
            sock, addr = super().get_request()
            return self.context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), addr

        def handle_error(self, request, client_address):
            import sys
            if not isinstance(sys.exc_info()[1], OSError):  # (ssl errors are OSErrors) a browser that turns away at the
                super().handle_error(request, client_address)   # certificate warning is not a fault; anything else is said
    return Secure


def door(server_class, gate, v6=False, share=None):
    """The listener class of one door: at most `gate`'s count of connections served at once over all doors (one more is
    closed at once: threads and memory stay bounded however many connections a caller opens), and on "::" both IPv6 and
    IPv4 callers on the one port, as Apache listens. `share` = (the most one address may hold, over all doors; its counts;
    their lock): one address never holds every slot, so it cannot shut the doors for everyone else."""
    most, held, held_lock = share or (None, collections.Counter(), threading.Lock())

    def who(client_address):
        host = str(client_address[0])
        return host[7:] if host.startswith("::ffff:") and "." in host else host

    def let_go(client_address):
        gate.release()
        with held_lock:
            held[who(client_address)] -= 1
            if held[who(client_address)] <= 0:
                del held[who(client_address)]

    class Door(server_class):
        if v6:
            address_family = socket.AF_INET6

        def server_bind(self):
            if v6:
                with contextlib.suppress(OSError, AttributeError):
                    self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            super().server_bind()

        def process_request(self, request, client_address):
            if not gate.acquire(blocking=False):
                self.shutdown_request(request)
                return
            with held_lock:
                full = most is not None and held[who(client_address)] >= most
                held[who(client_address)] += 1
            if full:
                let_go(client_address)
                self.shutdown_request(request)
                return
            try:
                super().process_request(request, client_address)
            except BaseException:
                let_go(client_address)         # no thread took it (the caller closes the connection)
                raise

        def process_request_thread(self, request, client_address):
            try:
                super().process_request_thread(request, client_address)
            finally:
                let_go(client_address)
    return Door


BUSY_RETRY_S = 5                               # a door another program holds is tried again this often, until it opens


def say_now(s):
    print(s, flush=True)                        # journald stamps a line when it is written, not when said


def start(base_handler, server_class, cfg=None, http=("::", 80), https=("::", 443), say=say_now):
    """Open the front's doors, each served on its own thread. A door another program holds (an old web front, anything
    on 443 at boot) is said once and tried again every BUSY_RETRY_S in the background: it opens by itself once the port
    is free, with no restart (Duet E:LIVE-8: 443 stayed shut until a restart). On a machine without IPv6 a "::" door
    opens on 0.0.0.0.
    -> the servers that listen (each has .server_address and .shutdown()); a door opened later is added to this list."""
    cfg = cfg or Config()
    handler, up, gate = front(base_handler, cfg), [], threading.BoundedSemaphore(cfg.max_conn)
    share = (cfg.one_address, collections.Counter(), threading.Lock())

    def open_door(name, where):
        """-> (server, None) | (None, the OSError that kept it shut) | (None, None): no certificate, never retried."""
        while True:
            v6 = ":" in where[0]
            try:
                cls = door(tls_server(server_class) if name == "https" else server_class, gate, v6, share)
                if name == "https":
                    pair = tls_files(cfg)
                    if pair is None:
                        return None, None
                    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                    ctx.load_cert_chain(*pair)
                    CERT[0] = pair[0]                   # the helper pack pins it for capture links (audit 12-13, C2-22)
                    srv = cls(where, handler, bind_and_activate=False)
                    srv.context = ctx
                    try:
                        srv.server_bind()
                        srv.server_activate()
                    except OSError:
                        srv.server_close()
                        raise
                else:
                    srv = cls(where, handler)
                return srv, None
            except OSError as e:
                if v6 and where[0] == "::" and e.errno not in (errno.EADDRINUSE, errno.EACCES):
                    where = ("0.0.0.0",) + tuple(where[1:])
                    continue
                return None, e

    def serve(name, srv):
        threading.Thread(target=srv.serve_forever, daemon=True, name=f"webfront-{name}").start()
        up.append(srv)

    def retry(name, where):
        while True:
            time.sleep(BUSY_RETRY_S)
            srv, e = open_door(name, where)
            if srv is not None:
                say(f"web front: {name} door {where[0]}:{where[1]} opened (its port is free now)")
                serve(name, srv)
                return
            if e is None or e.errno != errno.EADDRINUSE:  # no certificate, or a refusal waiting will not change
                return

    for name, where in (("http", http), ("https", https)):
        if not where:
            continue
        srv, e = open_door(name, where)
        if srv is not None:
            serve(name, srv)
        elif e is None:
            say("web front: no certificate for the HTTPS door and none could be made: HTTP only")
        else:
            busy = e.errno == errno.EADDRINUSE
            say(f"web front: {name} door {where[0]}:{where[1]} not opened ({e})"
                + (": another program holds it; tried again every few seconds" if busy else ""))
            if busy:
                threading.Thread(target=retry, args=(name, where), daemon=True, name=f"webfront-{name}-wait").start()
    return up

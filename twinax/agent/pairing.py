"""How a satellite gets paired: the master dials the agent, the admin only types the agent's IP.

Unpaired, the agent listens on 8491 (TLS, its own self-signed certificate) and accepts ONE pairing, only during the
first PAIR_WINDOW_S after the agent started. The master pins the certificate it saw, so what it sends (the member's
certificate and key, its CA) goes only to the machine it dialed. Once paired the agent trusts only that CA: this
listener closes, and a second one answers the master alone (client certificate CN twinax-master) so the master can hand
over a new address of itself when it moved networks while the satellite could not reach it.

Trust model, in one line: whoever reaches the port in the first PAIR_WINDOW_S of an unpaired agent can pair it, so
install the agent and add it within the window (restart the agent to open a new one). Python stdlib + the openssl CLI."""
import http.client, ipaddress, json, os, platform, shutil, socket, ssl, subprocess, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8491                                      # the cluster's port: the master's listener, every member's, peers' rate tests
# this agent's own listeners: PORT, except for the agent on the master host itself (twinax-master package), whose server holds PORT
LISTEN = int(os.environ.get("TWINAX_AGENT_PORT") or PORT)
PAIR_WINDOW_S = 1800
MASTER_CN = "twinax-master"
FILES = ("cert.pem", "key.pem", "ca.pem", "id", "master.json")
PEM_KEY = ("-----BEGIN EC PRIVATE KEY-----", "-----BEGIN PRIVATE KEY-----")
# twinax runs on x86-64 machines only (owner, 12-05): an agent refuses to start elsewhere, the master to pair such a machine
ARCH_REFUSED = "twinax runs on x86-64 (Intel or AMD) machines"


def peer_cn(sock):
    """The commonName of the certificate the other end showed (verified against our CA by the handshake), or None."""
    try:
        return dict(x[0] for x in (sock.getpeercert() or {}).get("subject", ())).get("commonName")
    except (AttributeError, ValueError, TypeError):
        return None


class MasterHTTPS(http.client.HTTPSConnection):
    """A connection to the master: our CA signs every member too, so the certificate must also be the master's own
    (CN twinax-master), as the master's calls in are checked here; a member that answered at the master's address was
    taken for it (audit 12-13, E2-14)."""
    def connect(self):
        super().connect()
        if peer_cn(self.sock) != MASTER_CN:
            self.close()
            raise ssl.SSLError(f"the server at {self.host} is not this cluster's master (its certificate is not the master's)")


def arch_ok(arch=None):
    """True for an x86-64 processor name (this machine's when `arch` is None)."""
    return str(platform.machine() if arch is None else arch).lower() in ("x86_64", "amd64")


def _write(path, data):
    """Written so a power cut leaves the old file or the new one, never an empty one (audit M-51: no fsync; a zero-length
    master.json then made the agent restart for ever, L-13): the new file synced, the old kept as .bak, the folder synced."""
    tmp = path + ".part"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        if os.path.getsize(path) > 0:
            shutil.copy2(path, path + ".bak")
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        dfd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


PEER = threading.local()            # the asking address, for the routes that answer the local network only
CLOSED = "pairing-closed"          # written when the master removed this machine: no window opens until `twinax-agent pair`


def lan_side(addr):
    """Audit M-16, decision D-5 (owner, 12-04): the cluster runs on a trusted local network, and the pairing (where the
    master's first answer is trusted) is answered there only: private, link-local, unique-local, loopback, and the
    100.64/10 shared range overlay networks use. Never a public address."""
    try:
        ip = ipaddress.ip_address(str(addr).split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_link_local or ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10")


def closed(d):
    return os.path.exists(os.path.join(d, CLOSED))


def close_window(d):
    """Removed by the master: the window stays shut across restarts until an admin opens it (`twinax-agent pair`)."""
    os.makedirs(d, mode=0o700, exist_ok=True)
    _write(os.path.join(d, CLOSED), "removed by its master\n")


def open_window(d):
    try:
        os.remove(os.path.join(d, CLOSED))
    except OSError:
        pass


def paired(d):
    return os.path.exists(os.path.join(d, "id")) and os.path.exists(os.path.join(d, "cert.pem"))


def unpair(d):
    """Forget the master (its CA, our certificate): the agent is open for a new pairing after it restarts."""
    for f in FILES:
        for g in (f, f + ".bak"):                               # the durable writes' copies go too (review 6, item 10)
            try:
                os.remove(os.path.join(d, g))
            except OSError:
                pass


def _loads(cert, key):
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
        return True
    except (OSError, ValueError):                     # ssl.SSLError is an OSError; a cut file is one or the other
        return False


def ensure_cert(d):
    """This agent's own certificate for the pairing/management listener (made once; made again when a power cut left half a
    file, which kept the agent from starting for good). Returns (cert path, key path)."""
    os.makedirs(d, mode=0o700, exist_ok=True)
    cert, key = os.path.join(d, "listen.pem"), os.path.join(d, "listen.key")
    if not _loads(cert, key):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "3650",
                        "-subj", f"/CN={socket.gethostname()}", "-addext", "extendedKeyUsage=serverAuth", "-keyout", key + ".new", "-out", cert + ".new"],
                       check=True, capture_output=True, timeout=30)
        os.chmod(key + ".new", 0o600)
        for p in (key, cert):
            fd = os.open(p + ".new", os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(p + ".new", p)
    return cert, key


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        """A connection that idles out or drops is ordinary (the handler's timeout closes it): no traceback in the journal."""
        import sys
        if not isinstance(sys.exc_info()[1], OSError):
            super().handle_error(request, client_address)


def _handler(routes):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 10                                           # an idle connection never holds the port

        def setup(self):
            # The TLS handshake in this connection's own thread, bounded: in the one accept thread a client gone silent
            # before its ClientHello blocked every new connection (review 2026-12-02, R1). TCP_NODELAY: the headers and the
            # body are small writes and Nagle held each reply for the master's delayed ACK, 40 ms (the master's listener
            # had the same stall, measured 41 -> 0.5 ms).
            self.request.settimeout(self.timeout)
            self.request.do_handshake()
            super().setup()
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

        def log_message(self, *a):
            pass

        def _reply(self, code, obj):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _run(self, method):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                raw = routes.get((method, self.path))
                if getattr(raw, "raw", False):                 # a byte stream (the member-to-member rate test): read and thrown away
                    if n > RATE_MAX_BYTES:
                        return self._reply(413, {"error": "too large"})
                    left = n
                    while left > 0:
                        got = self.rfile.read(min(left, 1 << 16))
                        if not got:
                            break
                        left -= len(got)
                    cert = self.connection.getpeercert() or {}
                    return self._reply(*raw(n, next((v for rdn in cert.get("subject", ()) for k, v in rdn if k == "commonName"), None)))
                if n > 1 << 20:
                    return self._reply(413, {"error": "too large"})
                body = json.loads(self.rfile.read(n) or b"{}") if method == "POST" else {}
                fn = routes.get((method, self.path))
                if not fn:
                    return self._reply(404, {"error": "unknown"})
                cert = self.connection.getpeercert() or {}
                cn = next((v for rdn in cert.get("subject", ()) for k, v in rdn if k == "commonName"), None)
                if getattr(fn, "stream", False):               # the route writes its own answer (a capture's byte stream)
                    return fn(body, cn, self)
                PEER.addr = (self.client_address or ("",))[0]
                code, out = fn(body, cn)
                self._reply(code, out)
            except Exception as e:                             # one bad request never ends the listener
                self._reply(500, {"error": f"{type(e).__name__}: {e}"})

        def do_GET(self):
            self._run("GET")

        def do_POST(self):
            self._run("POST")
    return H


RATE_MAX_BYTES = 16 << 20


def _serve(d, port, host, routes, client_ca=None):
    cert, key = ensure_cert(d)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert, key)
    if client_ca:
        tls.load_verify_locations(client_ca)
        tls.verify_mode = ssl.CERT_REQUIRED
    srv = _Server((host, port), _handler(routes))
    srv.socket = tls.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)   # handshake: H.setup (R1)
    return srv


def pairing_server(d, version, probe, name=socket.gethostname, now=time.time, clock=time.monotonic, window_s=PAIR_WINDOW_S,
                   port=LISTEN, host="0.0.0.0"):
    """The unpaired listener (not started). `.done` is set once a master paired us; `.left()` = seconds the window stays open.
    With the window over it goes on answering, that it is closed and why: a closed port read "the agent is not running,
    install the package" on the server, which helped nobody (final audit, Duet A-108)."""
    t0, lock, done = clock(), threading.Lock(), threading.Event()

    def left():
        return max(0, int(window_s - (clock() - t0)))

    def hello(body, cn):
        if not lan_side(getattr(PEER, "addr", "")):
            return 403, {"error": "pairing is answered on the local network only"}
        out = {"agent": version, "name": name(), "paired": paired(d) or done.is_set(), "open": left() > 0 and not done.is_set(), "ts": now()}
        if closed(d):
            out["removed"] = True
        if out["paired"]:
            try:
                out["id"] = open(os.path.join(d, "id")).read().strip()
            except OSError:
                pass
        else:
            out["caps"] = probe()
        return 200, out

    def pair(body, cn):
        if not lan_side(getattr(PEER, "addr", "")):
            return 403, {"error": "pairing is answered on the local network only"}
        with lock:                                             # one pairing: a second one finds us paired
            if paired(d) or done.is_set():
                return 409, {"error": "already paired"}
            if left() <= 0:
                return 403, {"error": "the pairing window is closed"}
            try:
                mid, m, p = str(body["id"]), str(body["m"]), int(body["p"])
                cert, k, ca = str(body["cert"]), str(body["key"]), str(body["ca"])
                ipaddress.IPv4Address(m)
            except (KeyError, TypeError, ValueError):
                return 400, {"error": "bad pairing request"}
            if not (cert.startswith("-----BEGIN CERTIFICATE") and ca.startswith("-----BEGIN CERTIFICATE") and k.startswith(PEM_KEY)
                    and mid.isalnum() and 0 < p < 65536):
                return 400, {"error": "bad pairing request"}
            os.makedirs(d, mode=0o700, exist_ok=True)
            for fname, text in (("cert.pem", cert), ("key.pem", k), ("ca.pem", ca), ("master.json", json.dumps({"m": m, "p": p}))):
                _write(os.path.join(d, fname), text)
            _write(os.path.join(d, "id"), mid)                 # last: `paired` turns true only when everything is there
            done.set()
            return 200, {"ok": True, "id": mid}

    srv = _serve(d, port, host, {("GET", "/hello"): hello, ("POST", "/pair"): pair})
    srv.done, srv.left = done, left
    return srv


def wait_for_pairing(d, version, probe, sleep=time.sleep, log=print, **kw):
    """Run the pairing listener until a master pairs us. After the window closes it only answers that it is closed, and this
    waits (restart the agent to open a new window). Returns True once paired."""
    if closed(d):                                              # removed by its master: never open again by itself (D-5)
        log("this machine was removed from its cluster: run `sudo twinax-agent pair` on it to open a pairing window")
        shut = pairing_server(d, version, probe, **{**kw, "window_s": 0})
        threading.Thread(target=shut.serve_forever, daemon=True, name="pairing").start()
        try:
            while closed(d):
                sleep(5)
        finally:
            shut.shutdown(); shut.server_close()
    srv = pairing_server(d, version, probe, **kw)
    threading.Thread(target=srv.serve_forever, daemon=True, name="pairing").start()
    try:
        while not srv.done.is_set():
            if srv.left() <= 0:
                log("the pairing window is closed: restart twinax-agent to open it again")
                while not srv.done.is_set():                   # a pairing that came in with the last second counts
                    sleep(5)
            sleep(0.5)
        sleep(0.5)                                             # let the pairing reply leave before the socket goes
        return True
    finally:
        try:
            srv.shutdown(); srv.server_close()
        except Exception:
            pass


def master_server(d, on_master, port=LISTEN, host="0.0.0.0", capture=None, counters=None, screen=None, extra=None, members=None):
    """The paired listener (not started): the master may tell us its new address, and ask for a live capture of a port of
    a device here (`capture(request) -> host interface`, raising capture.Refused). Needs a client certificate from our
    CA whose CN is twinax-master. `extra`: more master-only routes ({(method, path): route}, each checks the CN itself)."""
    def master(body, cn):
        if cn != MASTER_CN:
            return 403, {"error": "only the master may do this"}
        addr = str(body.get("addr") or "")
        try:
            ipaddress.IPv4Address(addr)
        except ValueError:
            return 400, {"error": "bad address"}
        on_master(addr)
        return 200, {"ok": True}
    def ratetest(n, cn):
        # `members()`: the ids the master lists now (None: not told yet, or a master from before it): a removed member's
        # certificate stays valid under the CA for years and was still taken here (audit 12-13, E2-08)
        known = members() if members is not None else None
        if not cn or (known is not None and cn not in known and cn != MASTER_CN):
            return 403, {"error": "a certificate of a member of this cluster is needed"}
        return 200, {"ok": True, "bytes": n}
    ratetest.raw = True                                        # same mTLS listener, no new port: another member times an upload to us
    routes = {("POST", "/master"): master, ("POST", "/ratetest"): ratetest}
    if capture is not None:
        routes[("POST", "/capture")] = capture_route(capture)
    if counters is not None:
        routes[("POST", "/counters")] = counters_route(counters)
    if screen is not None:                                     # POST /display: a device's screen, to the master only (display.route)
        routes[("POST", "/display")] = screen
    routes.update({k: v for k, v in (extra or {}).items() if k not in routes})
    return _serve(d, port, host, routes, client_ca=os.path.join(d, "ca.pem"))


def counters_route(read):
    """POST /counters {lab, node}: the master only. {"counters": {port: the kernel's own counters of that cabled port}},
    read now: the report carries them every STATS_EVERY_S (10 s), and a link's counters asked for were up to that old
    (p6 proofs 2026-11-29: end a read 61.5 GB against the tap's 90.0 GB)."""
    def route(body, cn):
        if cn != MASTER_CN:
            return 403, {"error": "only the master may do this"}
        try:
            return 200, {"counters": read(body) or {}}
        except (KeyError, ValueError, TypeError) as e:
            return 400, {"error": f"bad request: {e}"}
    return route


def capture_route(find, popen=None):
    """POST /capture {lab, node, iface, seconds?, packets?, filter?}: the master only. The answer is the pcap itself,
    streamed as tcpdump writes it, until a limit ends it or the master closes the connection (tcpdump is then ended)."""
    import subprocess
    import capture as capmod
    popen = popen or subprocess.Popen

    def route(body, cn, h):
        if cn != MASTER_CN:
            return h._reply(403, {"error": "only the master may do this"})
        try:
            req = capmod.request(body)
            if not shutil.which("tcpdump"):                # said here: `timeout` would answer an empty capture instead
                raise capmod.Refused(capmod.NO_TOOL, 503)
            if not capmod.filter_ok(req["filter"]):
                raise capmod.Refused("tcpdump rejected that filter")
            dev = find(req)
        except capmod.Refused as e:
            return h._reply(e.code, {"error": str(e)})
        proc = popen(capmod.argv(dev, req["seconds"], req["packets"], req["filter"]), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            h.send_response(200)
            h.send_header("Content-Type", "application/vnd.tcpdump.pcap")
            h.send_header("X-Twinax-Dev", dev)                   # the port's interface as named here (a device still on the old names)
            h.send_header("Connection", "close")
            h.end_headers()
            h.close_connection = True
            h.connection.settimeout(None)                      # a capture with no traffic for a while is not an idle connection
            capmod.pump(proc.stdout, lambda b: (h.wfile.write(b), h.wfile.flush()), client=h.connection)   # ends with its reader
        finally:
            capmod.end(proc)
    route.stream = True
    return route


class Session:
    """What the master uses to talk to an agent: one connection, so the certificate seen first (`fp`, sha256) is the one
    every later call goes to. `client` = (cert path, key path) to present."""

    def __init__(self, ip, port=PORT, timeout=5, client=None):
        import hashlib
        ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE   # pinned by fp
        if client:
            ctx.load_cert_chain(*client)
        self.c = http.client.HTTPSConnection(ip, port, context=ctx, timeout=timeout)
        self.c.connect()
        self.fp = hashlib.sha256(self.c.sock.getpeercert(binary_form=True)).hexdigest()

    def call(self, path, body=None):
        self.c.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None,
                       {"Content-Type": "application/json"})
        r = self.c.getresponse()
        return r.status, json.loads(r.read() or b"{}")

    def stream(self, path, body, read_timeout=None):
        """POST `body`, answer = the response itself, to read as it arrives (a capture). The connect used the short
        timeout; reading waits `read_timeout` (None: as long as the stream lasts). The socket is kept: an answer with
        `Connection: close` hands it to the response, and close() must still be able to end it (review 1, item 7)."""
        self.c.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        self.raw = self.c.sock
        if self.raw is not None:
            self.raw.settimeout(read_timeout)            # before the answer: a quiet capture is not the end of it
        return self.c.getresponse()

    def close(self):
        """Ends the connection at once, a stream being read included: its reader wakes, the agent's write fails."""
        raw = getattr(self, "raw", None)
        if raw is not None:
            try:
                raw.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.c.close()

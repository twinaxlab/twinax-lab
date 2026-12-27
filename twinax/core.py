#!/usr/bin/env python3
"""twinax lab service: labs, accounts, the live engine and the routes of the app.

The browser sends the session cookie and every request is authorised by asking twinax's own
/api/auth who the caller is.

Features: link quality (netem), link suspend/resume, hot links, packet capture,
running-node overview, lab timer, fix-permissions, version info.
"""
import datetime, hashlib, json, logging, os, re, secrets, shutil, signal, socket, struct, subprocess, sys, threading, uuid
import time, urllib.parse, urllib.request
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
import twinaxnames              # every name twinax gives on a machine, one file shared with the agents
import reserve                # the memory wall for labs (docs/briefs/host-reserve.md), the same code as on every member
import labpath, labstore      # a lab's file: its name, and reading and writing it
import imagepaths             # where device images live (twinax's folder, then an older one while it is there)
import waitfd
import durable                # a file written whole or not at all, even across a power cut (LF-12)
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


# files read or written whole, each closed at once (12-04: never left to the garbage collector)
def _text(path, **kw):
    with open(path, **kw) as f:
        return f.read()


def _bytes(path):
    with open(path, "rb") as f:
        return f.read()


def _json(path):
    with open(path) as f:
        return json.load(f)


def _write(path, text):
    with open(path, "w") as f:
        f.write(text)


NAT_FORWARD_RECORD = "/run/twinax-cloud/forward.json"     # agent/outside.py's record (its STATE_DIR); the same file on this host


def nat_forward_record(path=None):
    """Before the NAT switch turns IPv4 forwarding on, record the value it had, as the agent's routed clouds do: the last
    routed cloud to go puts back only what was there before anything of twinax turned it on (full review 12-06, B8).
    An existing record is kept (the first one to turn it on wrote it). A record that cannot be written raises: forwarding
    is then not turned on, since nothing could ever give the machine its own value back (Codex part 3, A20)."""
    path = path or NAT_FORWARD_RECORD
    try:
        was = _text("/proc/sys/net/ipv4/ip_forward").strip() or "0"
    except OSError as e:
        print("NAT switch: forwarding's earlier value not read:", e, flush=True)
        return
    if was != "1" and not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _write(path, json.dumps({"was": was}))


def _dump(obj, path):
    durable.write(path, json.dumps(obj))

VERSION = "1.0"                             # 0.4: the packages are twinax-master / twinax-agent (Part 8 step 4); 0.5: every name on the machine is twinax's (A7); .1: the server batch of release step 1 (A23-A35); .2: release step 2 (SSH consoles, testbed, declared lab, rights per lab, imports); .3: its testbed never asks at load; .4: release step 3 (a console port per device, 255 per lab; FortiGate/ASAv config CDs); .5: its handed-out ports kept away from outgoing connections first; .6: release step 4 (image sources); .7: the desktop app
LISTEN = ("127.0.0.1", 8490)
READ_S = 30                                    # a request body that stops coming for this long ends its request
EVE = "http://127.0.0.1"
LABS = "/var/lib/twinax/labs"                  # twinax's own (Part 8 step 3; install.sh moves an older tree here)
DATA = "/var/lib/twinax/data"
REQ_MARKS = ("twinax",)                         # the app's X-Requested-With
CAPDIR = DATA + "/captures"
STATE = DATA + "/state.json"
SETDIR = DATA + "/configsets"
NAT_IF, NAT_NET, NAT_GW = "pnet9", "172.29.129.0/24", "172.29.129.254"      # shows up as network type "Cloud9"
MAX_CAPTURE_S = 3600
LIVE_DEFAULT_S = 300      # a /capture/live with no `seconds`: a forgotten stream ends here, not after MAX_CAPTURE_S
LIVE = {}                 # stream id -> its end(): DELETE /capture/live?stream=<id> ends it (2026-11-29)
os.makedirs(CAPDIR, exist_ok=True)

lock = threading.Lock()
captures = {}        # id -> dict(proc, iface, file, started, seconds, user, label)
timers = {}          # lab id -> dict(ends, lab, user, tenant, minutes)
settings = {"natcloud": False, "nat_block_lan": True}
tokens = {}          # sha256(token) -> dict(user, name, created)
forwards = {}        # port -> dict(target, client, sock, last, scheme, label, bridge_ip)
jobs = {}            # id -> dict(proc, type, image_id, name, log, started, total, path)
ADDONS = imagepaths.LEGACY    # the older image folder, read while it is there (imagepaths keeps the one rule)


class Fail(Exception):
    def __init__(self, code, msg):
        super().__init__(msg); self.code = code; self.msg = msg


# A program a feature needs may be absent on a distro twinax installs on (Fedora had no apt-cache, tcpdump or gh: the
# status page answered 500 to every poll, test master 12-06). One rule for every call of an outside program: a missing
# one is said in a sentence naming it, never a crash.
def missing(name, what):
    """Fail(503) naming the program a feature needs when it is not installed here; None when it is."""
    if not shutil.which(name):
        raise Fail(503, f"{what} needs {name}, which is not installed on this server")


def or_why(fn):
    """(what fn gives, "") or ("", why it cannot): for a page that shows the rest all the same."""
    try:
        return fn(), ""
    except Fail as e:
        return "", e.msg


def tool(argv, **kw):
    """subprocess.run for an outside program that may be absent: a missing one answers returncode 127 with a sentence
    in stderr (as a shell would), never FileNotFoundError."""
    try:
        return subprocess.run(argv, **kw)
    except FileNotFoundError:
        said = f"{argv[0]} is not installed on this server"
        return subprocess.CompletedProcess(argv, 127, "" if kw.get("text") else b"", said if kw.get("text") else said.encode())


def run(*cmd, check=True, timeout=30):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        if check:
            raise Fail(503, f"{cmd[0]} is not installed on this server")
        return ""
    if check and p.returncode != 0:
        raise Fail(500, f"{' '.join(cmd)}: {p.stderr.strip() or p.stdout.strip()}")
    return p.stdout


def eve(path, cookie, method="GET", body=None):
    """A call of the EVE-compatible API as the calling user, answered in this process by twinax's own code (eveapi) over
    its own stores: the same paths, the same answers as the old platform's API gave over HTTP. A write to a lab holds
    that lab's own saves until it is done (N-1): eveapi's lab store does that for every write."""
    import eveapi
    return eveapi.call(path, cookie, method, body)


_cnf_lock = threading.Lock()                   # its own: db_cnf may be called with `lock` held (sql() under it)


def db_cnf():
    """`--defaults-extra-file=` of a root-only file with the database account (audit CB-38: the password and every query,
    session cookies in them, were on the command line, readable by any local account in `ps`). Always the FIRST option."""
    p = os.path.join(DATA, ".eve-db.cnf")
    if not os.path.exists(p):
        with _cnf_lock:                                            # two first callers never share the .part file
            if not os.path.exists(p):
                fd = os.open(p + ".part", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write("[client]\nuser=eve-ng\npassword=eve-ng\n")       # the database's stock account
                os.replace(p + ".part", p)
    return "--defaults-extra-file=" + p


def sql(query):
    """The account queries twinax's modules make (who exists, which pod is whose), answered from twinax's own account
    store in the shape the database client gave: rows of text, NULL as "NULL" (accounts.sql names every one of them)."""
    import accounts
    try:
        return accounts.sql(query)
    except accounts.AccountError:
        raise Fail(500, "database error")


MYSQL_DATA = "/var/lib/mysql"                  # the database server's usual data folder (its configuration may name another)


def _old_db():
    """Whether the old platform's database is on this server: its folder in the database server's data folder (the
    usual one, or the one the server's configuration names), else the running server's own list of databases. Never
    decided from an error's wording."""
    dirs = {MYSQL_DATA}
    if shutil.which("my_print_defaults"):
        try:
            out = subprocess.run(["my_print_defaults", "mysqld"], capture_output=True, text=True, timeout=10).stdout
            dirs |= {l.split("=", 1)[1] for l in out.splitlines() if l.startswith("--datadir=")}
        except (OSError, subprocess.SubprocessError):
            pass
    if not shutil.which("mysql"):               # no client to read it with: a data folder a removal left behind is not a
        return False                            # database twinax can carry anything from (full review 12-06, D5)
    if any(os.path.isdir(os.path.join(d, "eve_ng_db")) for d in dirs):
        return True
    try:
        p = subprocess.run(["mysql", db_cnf(), "-N", "-B", "-e", "show databases"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    return p.returncode == 0 and "eve_ng_db" in p.stdout.split()


def _old_accounts():
    """The accounts of the platform twinax ran on, read once from its database while that database is still there (the
    switch on a server that had it): rows for accounts.import_users. None: no such database on this server; raises
    Fail when it is there and cannot be read now."""
    if not _old_db():
        return None
    query = ("select u.username, u.password, u.email, u.name, u.expiration, u.folder, u.html5, u.cookie, u.session, u.ip, p.id, "
             "p.expiration, p.lab_id, u.role from users u left join pods p on u.username = p.username")
    p = tool(["mysql", db_cnf(), "-N", "-B", "eve_ng_db"], input=query, capture_output=True, text=True, timeout=20)
    if p.returncode != 0:
        raise Fail(500, "database error")
    keys = ("username", "password", "email", "name", "expiration", "folder", "html5", "cookie", "session", "ip", "pod", "pexpiration", "lab", "role")
    return [{k: (None if v == "NULL" else v) for k, v in zip(keys, line.split("\t"))} for line in p.stdout.splitlines() if line]


OLD_DB_TRIES = 60                                # 5 minutes of 5 s ticks: then the fresh install's account (D5)
_old_db_tries = [0]


def accounts_ready():
    """At each start with twinax's own account store: the accounts, pods, open labs, live sessions and API tokens of the
    old platform are carried into it while it has none of its own yet (every password keeps working); a server that
    never had any gets the fresh install's account, marked as made up: an account of the same name found later in the
    old database takes its place while nobody has changed it. True when the store is ready; False while the old
    database is there but cannot be read, or the store cannot be used (asked again by the 5 s loop, said once: never a
    made-up account beside real ones, and never a stop of the service)."""
    import accounts, firstrun as fr
    try:
        carried = False
        if not accounts.users() or accounts.pristine():
            try:
                rows = _old_accounts()
            except Exception:
                # the old database is there and cannot be read: asked again for a while, then the fresh install's account
                # is made (marked as made up: a readable old database later still takes its place), never stuck for good
                _old_db_tries[0] += 1
                if accounts.users():                 # the made-up account stays until the old database answers
                    rows = None
                elif _old_db_tries[0] < OLD_DB_TRIES:
                    raise
                else:
                    print(f"accounts: the old database could not be read for {OLD_DB_TRIES * 5} s: the fresh install's "
                          "account is made; the old accounts are carried over once that database answers, as long as that "
                          "account's password has not been changed (review D17)", flush=True)
                    rows = None
            if rows:
                import policy                # each old account gets the admin role it had there, its entry written before it
                got = policy.bring_accounts(rows, own=True)    # exists, or none comes and the loop asks again (review 12-11 r7, r8 item 1)
                carried = bool(got["added"])
                print(f"accounts: {len(got['added'])} carried over from the old database"
                      + (f", in place of the made-up {', '.join(got['replaced'])}" if got["replaced"] else "")
                      + (f"; not carried (a name twinax does not take): {', '.join(got['refused'])}" if got.get("refused") else ""), flush=True)
            elif not accounts.users():
                if accounts.initialized():       # it had accounts: an emptied or unreadable store is never answered with
                    raise accounts.Emptied(      # the well-known default account (audit 12-08, M10)
                        "the account store is empty on a server that had accounts: no default account is made. As root "
                        "on the server: python3 /opt/twinax/accounts.py admin NAME")
                accounts.add(fr.USER, fr.PASSWORD, name="Administrator", pod=0, pristine=True)
                print("accounts: a fresh server, the default account was made", flush=True)
        n = accounts.import_tokens(tokens, once="state.json", record=carried)
        if n:
            print(f"accounts: {n} API tokens carried over", flush=True)
    except Exception as e:
        _accounts_lost[0] = isinstance(e, accounts.Emptied)
        said = f"accounts: {e}" if _accounts_lost[0] else f"accounts: NOT READY ({type(e).__name__}: {e}): asked again every 5 s"
        if _accounts_said[0] != said:
            _accounts_said[0] = said
            print(said, flush=True)
        return False
    return True


_accounts_said = [None]
_accounts_lost = [False]                         # the store is empty on a server that had accounts: an admin repairs it there
ACCOUNTS_LOST = "This server's accounts are missing or cannot be read. Its administrator restores them on the server itself."
ACCOUNTS_READY = [True]                          # False while accounts_ready() keeps answering False (the sign-in page says so)


def accounts_tick(_n=[0]):
    """Every 5 s: the account store is made ready again while it is not (the old database could not be read yet), while
    it is empty (a broken file recovered as empty, D19), and once a minute while it holds only the made-up account and
    the old database is there (its accounts take that account's place once it answers, D5)."""
    import accounts
    _n[0] += 1
    try:
        empty = not accounts.users()
    except Exception:
        empty = True
    made_up = ACCOUNTS_READY[0] and not empty and _n[0] % 12 == 0 and accounts.pristine() and _old_db()
    if not ACCOUNTS_READY[0] or empty or made_up:
        ACCOUNTS_READY[0] = accounts_ready()


def eve_path(url):
    """The path and query a /eve/... request asks of the EVE-compatible API, its own slashes kept (full review 12-06, D17)."""
    raw = url.path[4:] if url.path.startswith("/eve/") else url.path
    return raw + ("?" + url.query if url.query else "")


def cookie_for_token(auth):
    """API token -> a session of the account that made it, as a Cookie header value. One session per token, kept while
    it lives (an hour from its last use); a browser's own session is never touched."""
    import accounts
    key = hashlib.sha256(auth.encode()).hexdigest()
    hit = _token_cookie.get(key)
    if hit and time.time() - hit[1] < TOKEN_COOKIE_S:
        return hit[0]
    user = accounts.token_user(auth)
    if not user:
        raise Fail(401, "unknown API token")
    if hit and accounts.session_user(hit[0].split("=", 1)[1]):
        _token_cookie[key] = (hit[0], time.time())
        return hit[0]
    try:
        accounts.ensure_pod(user)                       # an account that never signed in still has its own pod
        cookie = accounts.COOKIE_NAMES[0] + "=" + accounts.session_new(user, None)
    except accounts.AccountError:
        raise Fail(401, "the user who created this token cannot sign in")
    _token_cookie[key] = (cookie, time.time())
    return cookie


TOKEN_COOKIE_S = 20                                      # how long a token's session is reused without asking the account store
_token_cookie = {}                                       # again; whoami still says on every call whether that session is valid


_firstrun = [0, None]


def firstrun():
    """Cached 5 s: the sign-in page asks before anyone is signed in, and each answer would otherwise start mysql. While
    the default password is still set it is read again at each ask: the gate below lets go the moment it is changed."""
    import accounts, firstrun as fr
    if time.time() - _firstrun[0] > 5 or (_firstrun[1] or {}).get("default"):
        try:
            default = accounts.has_password(fr.USER, fr.PASSWORD)
        except Exception:                               # an unreadable store reads as "not default": the page names nothing
            default = False
        _firstrun[:] = [time.time(), {"default": default, "user": fr.USER}]
    return _firstrun[1]


FIRSTRUN_SAY = "Choose your own password first: the default one must not stay."


def firstrun_gate(user, method, path):
    """The default account with its default password can do nothing on the server but change it (audit CB-08 part 1,
    owner decision D20: admin / twinax stays the fresh install's account, the change is forced by the server, not only by
    the app's popup). `GET /status` stays: the app needs it to show that popup. Listing and restoring a backup stay too: a
    move from another server restores its backup on the fresh install, whose accounts then replace the default one with
    their own passwords (a password chosen first marked admin as changed, and the backup's admin was kept out, cutover 12-10)."""
    if (method, path) == ("GET", "/status") or (method, path.replace("/manage/", "/admin/", 1)) in (
            ("GET", "/admin/backups"), ("POST", "/admin/backups/restore")):     # the app's /manage/ is the same route
        return
    try:
        fr = firstrun()
    except Exception:
        return
    if fr and fr.get("default") and user.get("username") == fr.get("user"):
        raise Fail(403, FIRSTRUN_SAY)


def whoami(cookie):
    """The signed-in account of a request's cookie (either cookie name), as the dict every route knows: username, email,
    name, role, tenant, folder, lab, html5, lang. Answered by twinax's own account store."""
    import accounts
    if not accounts.cookie_tokens(cookie):
        raise Fail(401, "not signed in")
    u = accounts.whoami(cookie)
    if u is None:
        raise Fail(401, "your session has ended; sign in again")
    if u.get("folder") is not None and not os.path.isdir(LABS + str(u["folder"])):
        u["folder"] = "/"                               # a last-viewed folder that is gone
    return u


def need_lab(user):
    if not user.get("lab") and user.get("lab_refused"):          # the folder lock (audit M-14)
        raise Fail(403, user["lab_refused"])
    if user.get("lab") and user.get("lab_look_only"):           # rights per lab: a viewer reads the lab, never acts on it
        raise Fail(403, user["lab_say"])
    if not user.get("lab"):
        raise Fail(409, "no lab is open; open a lab first")
    return user["lab"]


# ---------------------------------------------------------------- host interfaces
TWINAX_TAP_RE = re.compile(r"nt(?:([0-9a-f]{8})([0-9a-f]{2})([0-9a-f]{2})|(\d+)_(\d+))")


def twinax_taps(lab_id, node, ifid):
    """Every name a port of a device twinax's builder runs can have on its machine, newest first: the name with the lab in it
    (nt<lab8><node><port>, engine step 6: twinaxnames.tap(lab, node, iface)) and the older nt<node>_<port>, which a device
    started before keeps until its next start. Only from agent/twinaxnames.py (the one place for names), whichever of the
    two it has: the master and every agent carry the same file, so a name it cannot make is on no machine."""
    n, i, out = int(node), int(ifid), []
    try:
        out.append(twinaxnames.tap(lab_id, n, i))
    except (TypeError, ValueError):                       # twinaxnames before step 6 (tap(node, iface)), or no name that high
        pass
    for f in (getattr(twinaxnames, "legacy_tap", None), twinaxnames.tap):
        try:
            name = f(n, i) if f else None
        except (TypeError, ValueError):
            continue
        if name and name not in out:
            out.append(name)
    return out


def parse_twinax_tap(name):
    """'nt<lab8><node><port>' -> (lab8, node, port); 'nt<node>_<port>' -> (None, node, port); None for any other name."""
    m = TWINAX_TAP_RE.fullmatch(str(name))
    if not m:
        return None
    return (m.group(1), int(m.group(2), 16), int(m.group(3), 16)) if m.group(1) else (None, int(m.group(4)), int(m.group(5)))


def twinax_unit_here(lab_id, node):
    """True when twinax's own builder runs this device on THIS machine (its agent's unit is in the kernel's table)."""
    unit = f"{twinaxnames.unit(lab_id, node)}.service"
    if os.path.isdir("/sys/fs/cgroup/system.slice"):          # in the lab slice (the memory wall), or started before it
        return any(os.path.isdir(f"/sys/fs/cgroup/{sl}/{unit}") for sl in ("twinaxlab.slice", "system.slice"))
    return subprocess.run(["systemctl", "is-active", "--quiet", unit]).returncode == 0


def twinax_port_here(lab_id, node, ifid, unit_here=None, have=None):
    """The port's interface when twinax's builder runs this device on this machine -> (name, None); (None, why) when it runs
    here but that port has no interface; (None, None) when it does not run here."""
    if not (unit_here or twinax_unit_here)(lab_id, node):
        return None, None
    for d in twinax_taps(lab_id, node, ifid):
        if (have or exists)(d):
            return d, None
    return None, "that interface is not connected to anything"


def exists(dev):
    return os.path.isdir(f"/sys/class/net/{dev}")


def is_up(dev):
    try:
        return bool(int(_text(f"/sys/class/net/{dev}/flags").strip(), 16) & 1)
    except OSError:
        return False


def master_of(dev):
    p = f"/sys/class/net/{dev}/master"
    return os.path.basename(os.readlink(p)) if os.path.islink(p) else None


def read_quality(dev):
    out = run("tc", "qdisc", "show", "dev", dev, check=False)
    q = {"delay_ms": 0, "jitter_ms": 0, "loss_pct": 0, "rate_kbit": 0}
    m = re.search(r"netem.*", out)
    if not m:
        return q
    s = m.group(0)
    def ms(v, unit):
        v = float(v); return v * 1000 if unit == "s" else v / 1000 if unit == "us" else v
    d = re.search(r"delay ([\d.]+)(us|ms|s)(?:\s+([\d.]+)(us|ms|s))?", s)
    if d:
        q["delay_ms"] = round(ms(d.group(1), d.group(2)), 3)
        if d.group(3):
            q["jitter_ms"] = round(ms(d.group(3), d.group(4)), 3)
    l = re.search(r"loss ([\d.]+)%", s)
    if l:
        q["loss_pct"] = float(l.group(1))
    r = re.search(r"rate ([\d.]+)([KMG]?)bit", s)
    if r:
        q["rate_kbit"] = round(float(r.group(1)) * {"": 0.001, "K": 1, "M": 1000, "G": 1e6}[r.group(2)], 3)
    return q


def num(body, key, lo, hi):
    try:
        v = float(body.get(key) or 0)
    except (TypeError, ValueError):
        raise Fail(400, f"{key} must be a number")
    if not lo <= v <= hi:
        raise Fail(400, f"{key} must be between {lo} and {hi}")
    return v


def quality_devs(dev, scope, user=None):
    """The host devices a /link/quality call touches: the link itself, or every device on its network."""
    br = master_of(dev) if scope == "network" else None
    # the devices' ports on it (not the links that join it to other bridges or machines)
    out = [d for d in os.listdir(f"/sys/class/net/{br}/brif") if parse_twinax_tap(d)] if br else [dev]
    p = parse_twinax_tap(dev)
    if scope != "network" or user is None or not p:
        return out
    # and the lab's own list of that network's ports, each by its newest name: an eBPF cable has no bridge (Codex r2 N-06: a
    # cable's other end was left as it was), and a switch over several machines has only this one's ports on the bridge here
    import engine, engineobj, unl
    view = unl.view(engine.get(LABS + need_lab(user)).tree)
    table = engineobj.link_table(view)
    lid = engineobj.link_of(table).get((p[1], p[2]))
    net = table[lid].get("network") if lid else None
    for l in table.values() if net is not None else ():
        for end in (l["a"], l["b"]):
            if l.get("network") == net and "node" in end:
                names = twinax_taps(view.get("id"), end["node"], end["iface"])
                if not any(n in out for n in names):
                    out.append(names[0])
    return out


def link_quality(user, devs, body, seen=None):
    """The old /link/quality and the impairment profiles, through the link verbs (engine step 6): each host interface of
    this lab's devices is a port of a link, whose stored conditioning then follows it everywhere (restarts, both ends).
    A port with no link (not cabled) gets the values on its interface as before: one on this machine only."""
    import engine, enginev1
    lab = engine.get(LABS + need_lab(user))
    lab_id = lab.tree.getroot().get("id")
    seen = set() if seen is None else seen
    for d in devs:
        p = parse_twinax_tap(d)                    # a port of this lab's device (its agent's tap name)
        if not (p and d in twinax_taps(lab_id, p[1], p[2]) and enginev1.condition_port(lab, user, p[1], p[2], body, seen)):
            if not exists(d):
                raise Fail(409, NO_CABLE)
            set_quality(d, body)


def set_quality(dev, body):
    delay, jitter = num(body, "delay_ms", 0, 60000), num(body, "jitter_ms", 0, 60000)
    loss, rate = num(body, "loss_pct", 0, 100), num(body, "rate_kbit", 0, 10_000_000)
    if jitter and not delay:
        raise Fail(400, "jitter needs a delay")
    if not (delay or loss or rate):
        run("tc", "qdisc", "del", "dev", dev, "root", check=False)
        return
    cmd = ["tc", "qdisc", "replace", "dev", dev, "root", "netem"]
    if delay:
        cmd += ["delay", f"{delay}ms"] + ([f"{jitter}ms"] if jitter else [])
    if loss:
        cmd += ["loss", f"{loss}%"]
    run(*cmd, "corrupt", "0%", "rate", f"{rate}kbit")      # said when 0 too: the kernel keeps what is not (Duet A-701)


# ---------------------------------------------------------------- lab view
def _file_lab_id(lab):
    """The id in the lab file's head (only a file under LABS), or None. 12-03: the lab API refuses to load a lab that
    holds one of twinax's shipped light types ("invalid node template svc-dns"), and every feature keyed on the lab's id
    (events, web access, checks, ordered start, config sets) failed in such a lab."""
    path = os.path.realpath(LABS + labpath.address(str(lab)))
    if not path.startswith(os.path.realpath(LABS) + os.sep) or not labpath.is_lab(path):
        return None
    try:
        return labstore.id_of(path)
    except OSError:
        return None


def lab_uuid(lab, cookie):
    mine = _file_lab_id(lab)                   # the file first: never the API's loader (see _file_lab_id)
    if mine:
        return mine
    d = eve("/api/labs" + lab, cookie).get("data") or {}
    if not d.get("id"):
        raise Fail(404, f"lab {lab} not found")
    return d["id"]


def runs_in(tenant, node):
    """The id of the lab this user's node runs in now, on whichever machine (None when it does not run): Push now, the
    workbook's checks and its experiments (second pass 12-08, P-4)."""
    return running_of(tenant).get(str(node))


def console_target_of(tenant, node, lab_id=None):
    """(host, port) of the console of this user's running node (of lab `lab_id` when given: one number may run in two of
    the user's labs), on whichever machine's agent (this server's own included); None when it does not run: what
    console_io dials when no target is given."""
    try:
        lab_id = lab_id or running_of(tenant).get(str(node))
        if not lab_id:
            return None
        cl, rt = _remote_node(lab_id, int(node))
        return (rt["host"], rt["port"]) if cl and rt and not rt.get("reason") else None
    except Exception:
        return None


def _remote_node(lab_id, node):
    """(cluster module, target) when the node is placed on a cluster member; (None, None) for this machine or no cluster.
    target = {"host", "port", "reason", "name"} from cluster.console_target."""
    cl = sys.modules.get("cluster")
    if cl is None or getattr(cl, "CTL", None) is None or cl.member_of(lab_id, node) is None:
        return None, None
    return cl, cl.CTL.console_target(lab_id, node, console_port_of(lab_id, node))


def link_runtime(view, lab_id, remote=None):
    """{(node, iface): {id, end, state, stopped, disconnected}} for every port of a link (the engine API's link object, step
    6), so the canvas shows a stopped or pulled cable and its buttons call the link verbs with the link's id."""
    try:
        import engineobj, links
        table = engineobj.link_table(view)
        recs = links.store().all(lab_id, table) if links.store().has(lab_id) else {}
    except Exception:
        return {}
    if remote is None and recs:                           # nothing is set on any cable: nothing can have failed
        import live
        remote = live._remote_rows(lab_id)                # {} when it cannot be read, never raises
    out = {}
    for lid, l in table.items():
        r = recs.get(lid) or {}
        ends = [l[s] for s in ("a", "b") if "node" in l[s]]
        why = next((w for e in ends for w in [(((remote or {}).get(str(e["node"])) or {}).get("links_bad") or {}).get(str(e["iface"]))] if w), None)
        st = {**({"not_applied": why} if why else {}),       # a delay or stop the machine could not set was shown as set (Duet N-104)
              "id": lid, "state": links.state(r), "stopped": bool(r.get("stopped")),
              "disconnected": {s: bool((r.get("disconnected") or {}).get(s)) for s in ("a", "b")},
              "conditioning": {s: links.cond_of(r, s) for s in ("a", "b")}}        # the popup opens filled with these
        for side in ("a", "b"):
            if "node" in l[side]:
                out[(int(l[side]["node"]), int(l[side]["iface"]))] = {**st, "end": side}
    return out


_EXTRAS_SAID = set()


def _extras_said(cause, trace=True):
    """One journal line per cause, never one per poll per viewer (review 12-02 round 2, item 4)."""
    if cause not in _EXTRAS_SAID:
        _EXTRAS_SAID.add(cause)
        import logging
        (logging.exception if trace else logging.warning)("device figures for the canvas: %s not read", cause)


def device_extras(lab_id, remote=None, now=None):
    """{node: {"wall_mb", "wall_used_mb", "console_next", ...}} for the canvas's effects 6 and 7 (owner 12-02), on the rows
    it already polls (no second poll): what each device's agent reported (members that answer only), with its uptime
    (corrected by the report's age: up_s rides the 10 s stats cadence) and its time to ready, which the canvas's "booting"
    and "a start is never news" read (review 12-02 round 2, item 1). A report that cannot be read never fails the lab view."""
    out, now = {}, time.time() if now is None else now
    try:
        if remote is None:
            import live
            remote = live._remote_rows(lab_id)
        for k, e in (remote or {}).items():
            d = {"wall_mb": e.get("mem_max_mb"), "wall_used_mb": e.get("wall_used_mb"), "console_next": e.get("rec_bytes"),
                 "mem_mb": e.get("mem_mb"), "cpu_pct": e.get("cpu_pct")}       # the lab view's CPU column (audit 12-13, C1-03)
            if isinstance(e.get("up_s"), (int, float)) and isinstance(e.get("at"), (int, float)):
                d["uptime_s"] = int(e["up_s"] + max(0.0, now - e["at"]))
                d["report_at"], d["said_at"] = e["at"], now        # one clock: what was read before a console was closed is no news (newsOf)
            if isinstance(e.get("ready"), (int, float)) and not isinstance(e.get("ready"), bool):
                d["boot_s"] = round(float(e["ready"]), 1)
            if type(d["console_next"]) is int:
                import conrecm
                d["console_next"] = conrecm.news_end(lab_id, k, d["console_next"])   # an idle console's own screen is no news (owner 12-20)
                if conrecm.at_prompt(lab_id, k):
                    d["prompt"] = 1                        # its console waits at a prompt: booted, whatever its type says (12-24)
            out[str(k)] = {x: v for x, v in d.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
            if e.get("cloud_wait"):
                out[str(k)]["unconnected"] = str(e["cloud_wait"])      # a port with nothing behind it: shown on the device (Duet A-703)
    except Exception:
        _extras_said("members' rows")
    return out


def lab_view(user, cookie):
    """The open lab with live state. Topology comes from twinax's in-memory copy of the lab file (no per-node API calls:
    those cost 2 + one per node, ~150 ms); runtime numbers come from /proc and the host's interfaces."""
    import engine, live as livemod
    lab, tenant = need_lab(user), user["tenant"]
    if not os.path.exists(LABS + lab):
        raise Fail(404, f"lab {lab} not found")
    L = engine.get(LABS + lab)
    v = L.snapshot()["lab"]
    nodes, nets, mine = v["nodes"], v["networks"], v["id"]
    out_nodes, links = [], []
    lk = link_runtime(v, mine)
    cap_index = capture_index()
    extra = device_extras(mine)
    for nid in sorted(nodes):
        n = nodes[nid]
        cl, rt = _remote_node(mine, nid)            # a device on a cluster member: its state and console come from there
        if cl:
            up = cl.CTL.is_running_remote(mine, nid)
            out_nodes.append({"id": int(nid), "name": n.get("name"), "template": n.get("template"), "status": 2 if up else 0,
                              "console": f"{n.get('console') or 'telnet'}://{rt['host']}:{rt['port']}", "cpu_pct": None, "mem_mb": None,
                              "uptime_s": None, "boot_s": None, "member": rt["name"], **extra.get(str(nid), {}),
                              **({"unavailable": rt["reason"]} if rt["reason"] and rt["reason"] != "start the device first" else {})})
        else:                                       # placed on no machine: it does not run
            out_nodes.append({"id": int(nid), "name": n.get("name"), "template": n.get("template"), "status": 0,
                              "console": f"{n.get('console') or 'telnet'}://127.0.0.1:{console_port_of(mine, nid, tenant)}", "cpu_pct": None,
                              "mem_mb": None, "uptime_s": None, "boot_s": None, **extra.get(str(nid), {})})
        here = bool(cl) and twinax_unit_here(mine, nid)          # twinax's builder runs it on this machine: its ports are here
        wired = {k: i for k, i in n.get("interfaces", {}).items() if i.get("type") in (None, "ethernet")}
        try:
            ports = livemod.iface_names(L, nid, user, cookie)          # every port, connected or not (cached per node)
        except Fail:
            ports = {}
        for ifid in sorted(set(ports) | set(wired)):
            i = wired.get(ifid) or {"name": ports.get(ifid), "network_id": 0}
            if here:
                dev = twinax_port_here(mine, nid, ifid, unit_here=lambda *a: True)[0] or twinax_taps(mine, nid, ifid)[-1]
                live = exists(dev)
            else:                                   # on another machine (its agent has the port) or not running
                dev, live = None, False
            net_id = int(i.get("network_id") or 0)
            net = nets.get(net_id) if net_id else None
            links.append({"node": int(nid), "node_name": n.get("name"), "iface": int(ifid), "iface_name": i.get("name") or ports.get(ifid),
                          "network": net_id, "network_name": net.get("name") if net else None, "dev": dev, "live": live,
                          "up": is_up(dev) if live else None, "bridge": master_of(dev) if live else None,
                          "quality": read_quality(dev) if live else None,
                          "capturing": capture_on(mine, nid, ifid, dev, cap_index) is not None,
                          **({"link": lk[(int(nid), int(ifid))]} if (int(nid), int(ifid)) in lk else {})})
    return {"lab": lab, "id": mine, "tenant": tenant, "nodes": out_nodes,
            "networks": [{"id": int(k), "name": w.get("name"), "type": w.get("type")} for k, w in sorted(nets.items())],
            "links": links, "timer": timer_view(mine)}


def find_link(user, cookie, body):
    """{node, iface} of the caller's open lab, checked against the lab -> (node, iface)."""
    try:
        node, ifid = int(body["node"]), int(body["iface"])
    except (KeyError, TypeError, ValueError):
        raise Fail(400, "node and iface are required integers")
    lab = need_lab(user)
    ifs = (eve(f"/api/labs{lab}/nodes/{node}/interfaces", cookie).get("data") or {}).get("ethernet")
    if ifs is None:
        raise Fail(404, f"node {node} not found in {lab}")
    keys = set(map(str, ifs.keys() if isinstance(ifs, dict) else range(len(ifs))))
    if str(ifid) not in keys:
        raise Fail(404, f"node {node} has no interface {ifid}")
    return node, ifid


NOT_RUNNING = "that node is not running, so the interface does not exist yet"


NO_CABLE = "that port has no cable"


def live_link(user, cookie, body):
    """{node, iface} of the caller's open lab -> (node, iface, the port's interface), for a running device on whichever
    machine (twinaxnames: the name with the lab in it, or the older one). On another machine the name is that machine's:
    `exists` says whether it is here, and what is asked of it goes through its cable's record (enginev1), which its agent
    applies."""
    node, ifid = find_link(user, cookie, body)
    lab_id = lab_uuid(need_lab(user), cookie)
    cl, _ = _remote_node(lab_id, node)
    if cl:
        mine, why = twinax_port_here(lab_id, node, ifid)
        if mine:
            return node, ifid, mine
        if why:
            raise Fail(409, why)
        if cl.CTL.is_running_remote(lab_id, node):
            return node, ifid, twinax_taps(lab_id, node, ifid)[0]
    raise Fail(409, NOT_RUNNING)


# ---------------------------------------------------------------- lab file, console, automation
_labxml = {}


def lab_nodes(lab):
    """{node_id: attributes} straight from the lab file (cached by mtime)."""
    f = LABS + labpath.address(lab)
    try:
        m = os.path.getmtime(f)
    except OSError:
        return {}
    if _labxml.get(f, (0, None))[0] != m:
        try:
            _labxml[f] = (m, {n.get("id"): dict(n.attrib) for n in labstore.tree(f).iter("node")})
        except ValueError:
            _labxml[f] = (m, {})
    return _labxml[f][1]


def console_port(tenant, node):
    """The number a device's console had before A2 (32768 + 128 x user + node): what consoleports gives first."""
    return twinaxnames.console_port(tenant, node)


def console_port_of(lab_id, node, tenant=None):
    """The console port of device `node` of lab `lab_id`: the one kept for it (consoleports), else its old number."""
    import consoleports
    got = consoleports.of(lab_id, node) if lab_id else None
    return got if got is not None else console_port(tenant or 0, node)


def device_port(lab_id, node, tenant):
    """The console port a start of this device uses: kept for it, else handed out now (consoleports, A2). The ports of
    the devices the machines are asked to run are never handed to another. ValueError when none is free."""
    import consoleports
    ctl = getattr(sys.modules.get("cluster"), "CTL", None)
    busy = lambda: [(e.get("console_port") or 0, e["lab"], e["node"]) for m in (ctl.store.all() if ctl else ())
                    for e in ctl.desired.get(m.id)["devices"]]          # read under consoleports' lock (review item 3)
    gone = (ctl.lab_gone if ctl and ctl.lab_gone else lambda lab, node: False)
    port = consoleports.take(lab_id, node, tenant, max(_top_pod(), CONSOLE_TENANTS_MIN - 1), busy, gone)
    _keep_away(port)
    return port


_kept_away = [0]              # the highest console port this server has kept away from outgoing connections


def _keep_away(port):
    """This server keeps a port handed out past what it kept away at its start away now too (members get the span with
    the devices they run). shortcut: a member may start such a device before it applies the wider span; only past POOL
    handed-out ports, then reserve on the member before the start."""
    if port <= _kept_away[0]:
        return
    try:
        import host
        lo, hi = console_span()
        host.reserve_ports(os.path.join(DATA, "restore.json"), lo, hi)
        _kept_away[0] = hi
    except Exception:
        logging.exception("console ports not kept away from outgoing connections")


CONSOLE_TENANTS_MIN = 16      # tenants whose console ports are always kept, however few exist


def _top_pod():
    """The highest pod of any account (an admin's fixed pod in shared_pods.json counts too); 0 when unreadable."""
    try:
        import accounts
        return max([int(p or 0) for u in accounts.users().values() for p in (u.get("pod"), accounts._where(u)[0])] or [0])
    except Exception:                         # accounts unreadable: the minimum span, never a failed start
        return 0


def console_span():
    """(lowest, highest) console port this server gives out: 128 per tenant, for every account's pod and at least
    CONSOLE_TENANTS_MIN, and every port handed out per device above that (consoleports). Members keep these ports away
    from outgoing connections (they sit inside the range the kernel hands to those on most systems)."""
    import consoleports
    hi = console_port(min(max(_top_pod() + 1, CONSOLE_TENANTS_MIN), 127), 0) - 1
    return console_port(0, 0), min(max(hi + consoleports.POOL, consoleports.highest() or 0), 65535)


def console_dial(tenant, node, lab_id=None):
    """The port on which a console of this machine is reached now. The device's own, except a console that takes one
    client and is held by the recorder: that one is reached through the recorder (it serves any number of clients)."""
    port = console_port_of(lab_id, node, tenant)
    try:
        import conrecm
        return conrecm.front(port)
    except Exception:
        return port


_console_locks = {}


def console_lock(tenant, node, target=None, lab_id=None):
    """The one lock of a node's console: every conversation on it takes this one (readiness checks, pushes, node/exec, a
    snapshot's QEMU monitor), and it is held until a read left inside a command is back at the prompt (_to_the_prompt).
    Before (fixes9 review, item 5): the monitor took a lock of its own, so a check could type into the monitor, where
    `quit`, `stop` and `q` are commands. One per device: its lab when known (one number may run in two labs of a user)."""
    return _console_locks.setdefault((str(lab_id or tenant), str(node), target), threading.Lock())


def console_io(tenant, node, send=None, wait=3.0, wake=True, target=None, until=None, lab_id=None):
    """One conversation at a time per console: boot checks, pushes and commands never overlap on a node.
    `target` = (host, port) of a device on a cluster member; None = found here: the machine that runs the node now
    (console_target_of), else this machine. `lab_id`: the lab of the node (else the one of the user's labs it runs in)."""
    lab_id = lab_id or runs_in(tenant, node)
    if target is None:
        target = console_target_of(tenant, node, lab_id)
    lock = console_lock(tenant, node, target, lab_id)
    lock.acquire()
    left = []
    try:
        return _console_io(tenant, node, send, wait, wake, target, until, left=left.append, lab_id=lab_id)
    finally:
        if left:
            try:
                threading.Thread(target=_to_the_prompt, args=(*left[0], lock), daemon=True, name="console-finish").start()
            except Exception:                     # no thread (fixes9 review, item 6): the console is never left locked
                import logging
                logging.exception("console of node %s: its finish not started", node)
                try:
                    left[0][0].close()
                except OSError:
                    pass
                lock.release()
        else:
            lock.release()


def _to_the_prompt(s, tail, end, lock):
    """A read that ended at its `until` left the device inside its command: VPCS waits out its ping interval (1 s) before
    its prompt, and what is typed meanwhile is lost (it answers `Bad command: "pipe2 failed"`). The console stays this
    conversation's until the device's prompt is back, at most to the end of the window its caller gave; the next one
    waits for it. Before (fixes7, batch 0.7.3 live): the restart loop's ping 0.2 s after a reach ping never ran, and read
    as "PC1 does not reach PC2" with the wiring right."""
    try:
        s.settimeout(0.05)
        while time.time() < end and not PROMPT.search(_plain(tail)):
            try:
                chunk = s.recv(65535)
                if not chunk:
                    break
                tail += chunk
            except socket.timeout:
                pass
    except OSError:
        pass
    finally:
        try:
            s.close()
        except OSError:
            pass
        lock.release()


def _plain(raw):
    return re.sub(rb"\xff[\xfb-\xfe].", b"", raw).decode(errors="replace").replace("\r", "")


def _asked(tenant, node, target, lab_id=None):
    """The question, or the line typed and not entered, that a console shows now; "" when there is none, or no recorder
    serves it. An Enter there confirms a `reload` (re-audit 12-14, D2-07; readers 12-15, Q7)."""
    conrecm, lab_id = sys.modules.get("conrecm"), lab_id or runs_in(tenant, node)
    if not conrecm or not lab_id or not conrecm.served(lab_id, int(node)):
        return ""
    import cfgrunner
    try:
        return cfgrunner.unanswered(cfgrunner.screen(target, lab_id, int(node)))
    except (OSError, cfgrunner.ConfigError):
        raise Fail(409, "console not reachable (node stopped, or not a telnet console)")


def _not_into(asks):
    if asks:
        raise Fail(409, f"its console is waiting for an answer or holds a line not yet entered ({asks.strip()[-60:]!r}): "
                        "finish that on its console first")


def _console_io(tenant, node, send=None, wait=3.0, wake=True, target=None, until=None, left=None, lab_id=None):
    """Talk to a node's telnet console from the server side. Returns what it printed.

    wake=True presses Enter first to get a fresh prompt, never into a question or a line someone is typing (_asked: 409).
    Turn it off inside a dialog (login, password change), where that extra Enter would be taken as an answer. `until` (a compiled pattern): stop reading as soon as it
    appears after the device echoed `send`, instead of always for `wait` (a ping's answer then dates the reply: the
    restart loop's 2.4 s "reach" was this read's own length, fixes5 live). `left`: given what an early end leaves (the
    socket, what came after the answer, the window's end) for _to_the_prompt, which then owns the socket."""
    try:
        s = socket.create_connection(target or ("127.0.0.1", console_dial(tenant, node, lab_id)), timeout=3)
        if s.getsockname()[:2] == s.getpeername()[:2]:      # nobody listens yet and the dial was given the console's own port: it
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))   # reached itself. Reset (a polite close
            s.close()                                       # would keep the port a minute more): the device needs that port
            raise ConnectionRefusedError("nothing listens on that console yet")
    except OSError:
        raise Fail(409, "console not reachable (node stopped, or not a telnet console)")
    buf, s_end = b"", time.time() + wait
    try:
        s.settimeout(0.5)
        if wake:
            from cfgrunner import question
            _not_into(_asked(tenant, node, s.getpeername()[:2], lab_id))
            s_end = time.time() + wait
            s.sendall(b"\r")
        if send is not None:
            if wake:                              # the device's prompt first: what is typed before a console reads it is
                woke, w_end, nudge = b"", time.time() + WAKE_S, time.time() + 1.0      # lost (VPCS still starting threw
                s.settimeout(0.02)                # away `ip 10.77.0.1/24` sent 0.4 s after a fixed wait, 2026-12-02). Usually
                while time.time() < w_end and not PROMPT.search(_plain(woke)):         # there in about 0.1 s; Enter again
                    try:                                                                # each second; at most WAKE_S
                        woke += s.recv(65535)
                    except socket.timeout:
                        pass
                    if time.time() >= nudge and not PROMPT.search(_plain(woke)):
                        _not_into(question(_plain(woke)))      # what that Enter brought up may be a question itself (V8)
                        s.sendall(b"\r")
                        nudge = time.time() + 1.0
                _not_into(question(_plain(woke)))
                s.settimeout(0.5)
            s.sendall(send.encode() + b"\r")
            s_end = max(s_end, time.time() + wait)    # the answer's whole window, after a slow wake too
        echo = send.encode() if send else b""
        resent, sent_at = not echo, time.time()   # a command the device dropped is typed once more (below)
        while time.time() < s_end:
            try:
                chunk = s.recv(65535)
                if not chunk:
                    break
                buf += chunk
            except socket.timeout:
                pass
            lines = [l for l in _plain(buf).split("\n") if l.strip()] if not resent else None
            if (not resent and time.time() - sent_at > 1.0 and len(lines) == 1 and PROMPT.search(lines[0])
                    and len(lines[0].strip()) <= 40):   # a second with no echo: a late prompt of the wake's nudge is not it
                # only a bare prompt line: a wrapped echo or any output (a command that ran) never matches this
                # a prompt came back without our command's echo: the device was busy (VPCS checking a new address) and
                # dropped what was typed. Not read = never run, so typing it again is safe; once (smoke test_workbook_run
                # read "\nVPCS> " for its ping twice in 70 runs, the same ping a second later answered, 12-02)
                resent, buf = True, b""
                s.sendall(send.encode() + b"\r")
            if until is not None and echo and echo in buf:
                after = buf.split(echo, 1)[1]
                m = until.search(after.decode(errors="replace"))
                if m:
                    if left is not None:          # what came after the answer: the prompt may be in it already
                        left((s, after.decode(errors="replace")[m.end():].encode(), s_end))
                        s = None
                    break
    except OSError:                       # node stopped while we were talking to it
        if not buf:
            raise Fail(409, "console closed (the node is stopping or restarting)")
    finally:
        if s is not None:
            s.close()
    text = re.sub(rb"\xff[\xfb-\xfe].", b"", buf).decode(errors="replace")
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07", "", text).replace("\r", "")


PROMPT = re.compile(r"(login:|[Pp]assword:|[>#$%\]] ?)\s*$")
WAKE_S = 5.0                              # longest wait for a console's prompt before a command is typed


def node_ready(user, cookie, q):
    """A node no agent runs (cluster._wrap_node_ready answers for the ones an agent runs): not running, so not ready; an
    asked TCP port is still tried."""
    need_lab(user)
    out = {"node": int(q.get("node", 0)), "running": False, "console_answering": False, "prompt": None, "tcp_open": None,
           "uptime_s": None, "boot_s": None, "ready": False}
    if q.get("tcp"):
        m = re.fullmatch(r"(\d{1,3}(?:\.\d{1,3}){3}):(\d{1,5})", q["tcp"])
        if not m:
            raise Fail(400, "tcp must look like 10.0.0.1:22")
        try:
            socket.create_connection((m.group(1), int(m.group(2))), timeout=3).close()
            out["tcp_open"] = True
        except OSError:
            out["tcp_open"] = False
    return out


def node_exec(user, cookie, body):
    lab, tenant, node = need_lab(user), user["tenant"], int(body.get("node", 0))
    lab_id = lab_uuid(lab, cookie)
    cl, rt = _remote_node(lab_id, node)
    if not cl or rt["reason"] or not cl.CTL.is_running_remote(lab_id, node):
        raise Fail(409, (rt or {}).get("reason") or "that node is not running in this lab")
    if "command" not in body or body["command"] is None:
        raise Fail(400, "command is required (an empty string sends just Enter)")
    cmd = str(body["command"])
    if len(cmd) > 2000 or "\x00" in cmd:
        raise Fail(400, "command is too long (max 2000 characters)")
    try:
        until = re.compile(str(body["until"])) if body.get("until") else None
    except (re.error, OverflowError):
        raise Fail(400, "until is not a valid regular expression")
    if body.get("at_prompt"):                     # a check's (A28): at the family's privileged prompt
        out = check_io(tenant, node, lab_id, (lab_nodes(lab).get(str(node)) or {}).get("template"), cmd, num(body, "wait_s", 0, 60) or 3)
    else:
        out = console_io(tenant, node, send=cmd, wait=num(body, "wait_s", 0, 60) or 3, wake=bool(body.get("wake", True)),
                         target=(rt["host"], rt["port"]), until=until, lab_id=lab_id)
    res = {"node": node, "command": cmd, "output": out[-8000:]}
    if body.get("expect"):
        res["pass"] = holds(body["expect"], out)
    return res


def holds(want, out):
    """Does the answer hold this text, as it stands or read as a regular expression? "[110/20]" and "*> 10.9.0.0" are both
    in an answer and no expression that finds them, and a right solution was marked wrong (Duet C-406)."""
    if str(want) in out:
        return True
    try:
        return bool(re.search(str(want), out, re.M))        # ^ and $ of a line: an answer has many (Duet F-208)
    except (re.error, OverflowError):
        return False


def version_of(items):
    """What a list was when it was read: sent back with a save, so nobody's change is written over unseen (Duet C-407)."""
    return hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()[:16]


def same_version(body, items):
    if body.get("rev") is not None and body["rev"] != version_of(items):
        raise Fail(409, "Somebody changed this list meanwhile. Look at it again, then save.")


def check_io(tenant, node, lab_id, template, cmd, wait):
    """A check's command (A28): typed at its family's privileged prompt when the family has one (`enable` first, the
    console left as it was found), else where the console is."""
    import cfgrunner
    m = cfgrunner.prompt_method(template)
    if m is None and cfgrunner.prompt_method(template, True):          # a family that may ask for a login: with one saved
        login = cfgrunner.RUNNER.d.settings(lab_id, int(node))
        m = cfgrunner.prompt_method(template, login.get("user") is not None or login.get("password") is not None)
    if m is None:
        return console_io(tenant, node, send=cmd, wait=wait, lab_id=lab_id)
    try:
        return cfgrunner.command_at_prompt(cfgrunner.RUNNER.d, lab_id, int(node), tenant, m, cmd, wait)
    except cfgrunner.ConfigError as e:
        raise Fail(409, cfgrunner._sentence(e))


def lab_check(user, cookie, body):
    """Run verification commands on nodes and report pass/fail per check."""
    checks = body.get("checks")
    if not isinstance(checks, list) or not checks or len(checks) > 100:
        raise Fail(400, "checks must be a list of {name, node, command, expect}")
    names = {n["name"]: nid for nid, n in lab_nodes(need_lab(user)).items()}
    results = []
    for c in checks:
        node = c.get("node")
        if isinstance(node, str) and not node.isdigit():
            node = names.get(node)
        try:
            r = node_exec(user, cookie, {"node": node, "command": c.get("command"), "expect": c.get("expect"), "wait_s": c.get("wait_s"),
                                         "at_prompt": True})
            results.append({"name": c.get("name") or c.get("command"), "node": r["node"], "pass": r.get("pass", True), "output": r["output"][-600:]})
        except (Fail, TypeError, ValueError) as e:
            results.append({"name": c.get("name") or c.get("command"), "node": node, "pass": False, "error": getattr(e, "msg", str(e))})
    return {"passed": sum(1 for r in results if r["pass"]), "total": len(results), "results": results}


def lab_reset(user, cookie, body):
    """Back to the initial state: stop every node, wipe their disks, optionally load a config set and start again.
    The engine's verbs, each waited for (live.verb_and_wait), as the lab's own buttons: every builder and machine (review of deploy 1, item 5a). -> {step: "success" | "failed for node(s) ..."}."""
    import engine, live
    lab = need_lab(user)
    L = engine.get(LABS + lab)
    lab_id = L.tree.getroot().get("id")
    nodes = sorted(int(n) for n in lab_nodes(lab))
    if body.get("config_set"):                    # known before the wipe, never after it (final audit B-19: every disk was gone, then "no such config set")
        if not os.path.exists(set_path(lab, cookie, body["config_set"])):
            raise Fail(404, f"no config set named {body['config_set']}: nothing was stopped or wiped")
        import cfgrunner
        cfgrunner._refuse_locked(L)

    hold = None
    if body.get("start"):                         # the quota is asked before the stop, the start then not again: a reset never
        why, hold = live.judge_and_hold(L, nodes, user)   # stops a lab it then refuses to start (fixes3 review, item 8); its
        if why:                                   # room is kept from here to its start (fixes5 review, item 6)
            raise Fail(403, why)

    def step(verb):
        """"success", or "queued for node(s) ..." (still in the engine's queue when the wait ended: the ordered start);
        a real failure stops the reset with its sentence (fixes2 review, item 3: it read as a success)."""
        got = live.verb_and_wait(L, verb, nodes, user, cookie, **({"quota": False} if verb == "start" else {}))
        flying = live.inflight(lab_id)
        queued = [n for n in nodes if n not in got and n in flying]
        bad = [n for n in nodes if (n in got and not got[n][0]) or (n not in got and n not in flying)]
        if bad:
            said = lambda n: (live.last_result(lab_id, n) or {}).get("reason") or (got.get(n) or (False, "no answer"))[1]
            raise Fail(409, f"the reset's {verb} failed: " + "; ".join(f"node {n}: {said(n)}" for n in bad))
        return "success" if not queued else "queued for node(s) " + ", ".join(map(str, queued))
    try:
        steps = {"stop": step("stop"), "wipe": step("wipe")}
        if body.get("config_set"):
            got = configs_restore(user, cookie, {"name": body["config_set"]})
            steps.update(config_set=got["restored_nodes"], **({"refused": got["refused"]} if got["refused"] else {}))
        if body.get("start"):
            steps["start"] = step("start")
        return steps
    finally:
        if hold:                                  # its start has its own claims now (or the reset failed): the room goes back
            live.release_room(hold)


NODE_KEYS = ("name", "type", "template", "image", "console", "cpu", "cpulimit", "ram", "ethernet", "serial", "nvram", "idlepc",
             "icon", "config", "delay", "left", "top", "qemu_options", "qemu_version", "qemu_arch", "qemu_nic", "firstmac")
SLOT_KEY = re.compile(r"slot[0-9]{1,2}")


def topology_export(user, cookie):
    """The whole lab as one JSON document (re-importable with /topology/import)."""
    lab = need_lab(user)
    import unl
    tree = labstore.tree(LABS + lab)
    root = tree.getroot()
    nets = {n.get("id"): n for n in root.iter("network")}
    nodes, pos = [], {n.get("id"): k for k, n in enumerate(root.iter("node"))}
    for n in root.iter("node"):
        d = {k: n.get(k) for k in NODE_KEYS if n.get(k) not in (None, "")}
        # a Dynamips router's modules give it its ports: without them the import had no port for a cable (C1-N1). Read as
        # the engine reads them: slot<N> attributes, then <slot> elements over them
        d.update({k: v for k, v in n.attrib.items() if SLOT_KEY.fullmatch(k) and v})
        d.update({"slot" + s.get("id"): s.get("module") for s in n.findall("slot")
                  if SLOT_KEY.fullmatch("slot" + (s.get("id") or "")) and s.get("module")})
        d["interfaces"] = {i.get("id"): nets[i.get("network_id")].get("name") for i in n.iter("interface")
                           if i.get("type") == "ethernet" and i.get("network_id") in nets}
        # by number too: two networks may have one name, and every cable then went to the last one (final audit B-10)
        # (the number counts only while `interfaces` still names that network: a file edited by hand is followed)
        d["interface_networks"] = {i.get("id"): i.get("network_id") for i in n.iter("interface")
                                   if i.get("type") == "ethernet" and i.get("network_id") in nets}
        # what a lab gained since this format (audit 12-13, C1-11: lost on a round trip, nothing said): its serial
        # cables (the far end by its place in this list) and a built-in switch's settings
        ser = {i.get("id"): [pos[i.get("remote_id")], i.get("remote_if")] for i in n.iter("interface")
               if i.get("type") == "serial" and i.get("remote_id") in pos}
        if ser:
            d["serials"] = ser
        sw = {k: n.get(k) for k in ("switchports", "dlcis", "vcs") if n.get(k)}
        if sw:
            d["switch"] = sw
        text = unl.startup_config(tree, n.get("id")) if (n.get("id") or "").isdigit() else None
        if text:                                  # the export kept its flag alone: the copy booted empty (Duet B-211)
            d["startup_config"] = text if isinstance(text, str) else text.decode("latin-1")
        nodes.append(d)
    import l6f_labmeta
    meta = {k: v for k, v in l6f_labmeta.meta(root).items() if k != "description" and v not in (None, "")}
    more = root.find("objects/textobjects/textobject") is not None or root.find("objects/pictures/picture") is not None
    try:
        import labfile
        more = more or bool(set(labfile.beside(root.get("id"), root)) - {"day0"})
    except Exception:                            # what is kept beside the lab cannot be read: said as not in the file, never no export
        logging.exception("what is beside lab %s was not read", root.get("id"))
        more = True
    notes = ["the lab's drawings, pictures, cable looks and quality, workbook and config sets are not in a JSON file: export it as .yaml for all of it"] if more else []
    out = {"twinax_topology": 1, **({"notes": notes} if notes else {}), "name": root.get("name"), "description": (root.findtext("description") or ""),
           "networks": [{k: n.get(k) for k in ("id", "name", "type", "left", "top", "visibility") if n.get(k) is not None} for n in nets.values()],
           "nodes": nodes, **({"meta": meta} if meta else {})}
    try:                                         # each device's own day-0 texts travel on its own entry (review 2, item 1)
        import day0files
        ids = [int(n.get("id")) if (n.get("id") or "").isdigit() else None for n in root.iter("node")]
        out["day0_files"] = day0files.export_nodes(day0files.store(), root.get("id"), nodes, ids)
    except Exception as e:
        logging.exception("day-0 files not exported")
        out["day0_error"] = f"the devices' day-0 texts are not in this file: {e}"
    return out


def lab_lock_gate(path):
    """Fail 409 with the lab's lock sentence when the lab file at `path` is locked; nothing for one that is not there."""
    if not os.path.isfile(path):
        return
    import engine, l6f_labmeta
    try:
        lab = engine.get(path)
    except OSError:                              # gone or unreadable meanwhile: the route itself says what it finds
        return
    with lab.lock:
        why = l6f_labmeta.refusal(lab.tree, {"op": "edit"})
    if why:
        raise Fail(409, why)


def topology_import(user, cookie, body):
    """Create a lab from an exported file. body: {path: "/folder", name, file (its text) or topology (the JSON one), replace}"""
    topo, path, whole = body.get("topology") or {}, body.get("path") or "/", None
    if body.get("file"):                         # a whole lab file's text (labfile.py), either format
        import labfile
        topo = labfile.netlab(body["file"])
        if not topo:
            whole = labfile.read(body["file"])
            topo = {"name": whole.tree.getroot().get("name")}
    _topology_shape(topo)
    name = body.get("name") or topo.get("name")
    # the name: labs.NAME_OK, one rule for a lab's name everywhere (audit 12-13, C1-01)
    if not re.fullmatch(r"[A-Za-z0-9_ .+-]{1,60}", name or "") or not re.fullmatch(r"(/(?!\.)[A-Za-z0-9_.+ -]+)*/?", path):     # a folder is named by the same rule (labs.r_folder)
        raise Fail(400, "name and path may only contain letters, digits, space, _ + - and . (never a . first in a folder)")
    lab = path.rstrip("/") + "/" + name + labpath.END
    try:                                         # the folder lock, before anything (review round 2 of audit M-14)
        import policy
        ok, why = policy.decide(user.get("username", ""), user.get("folder") or "/", str(user.get("tenant", "0")), "POST",
                                "/api/labs" + lab, None)
    except ImportError:
        ok = True
    if not ok:
        raise Fail(403, why)
    own, called = lab, name
    if not body.get("replace") and os.path.exists(LABS + lab):
        raise Fail(409, f"A lab called {name} is here already.")     # its own code: the app asks for another name (row 83)
    from eveapi.labdoc import shown_name
    if body.get("replace"):
        lab_lock_gate(LABS + own)                # a locked lab is never replaced (D14)
        if not shown_name(called):
            raise Fail(400, "the lab could not be created: no space at either end of its name, and no . first")
        # made whole under a name of its own first: a device refused half-way left neither lab (final list 8)
        name = f"{called[:40].strip()}-new-{uuid.uuid4().hex[:8]}"
        lab = path.rstrip("/") + "/" + name + labpath.END
    if whole:
        import labs
        if not shown_name(name) or not os.path.isdir(os.path.dirname(LABS + lab)):
            raise Fail(400, "the lab could not be created: no such folder, or a space at either end of its name")
        labs.fresh(whole.tree.getroot(), name)
        try:
            labs.write_lab(LABS + lab, whole.tree, new=True)
        except FileExistsError:
            raise Fail(409, f"A lab called {name} is here already.")
    else:
        r = eve("/api/labs", cookie, "POST", {"path": path.rstrip("/") or "/", "name": name, "version": "1", "author": "", "description": topo.get("description", ""), "body": ""})
        if r.get("status") != "success":
            raise Fail(400, "the lab could not be created: " + str(r.get("message")))
    try:
        got = _whole_fill(lab, whole) if whole else _topology_fill(user, cookie, lab, topo)
        said = list(topo.get("notes") or [])     # another tool's file: what it holds that is not brought (labfile.netlab)
        if topo.get("configs"):                  # its devices' startup configs, by the names they were made with
            import day0, labs
            ids = {n["name"]: n["id"] for n in got["nodes"]}
            day0.put(lab, cookie, user.get("username"), labs.summary(LABS + lab)["id"],
                     {ids[k]: v for k, v in topo["configs"].items() if k in ids and str(v).strip()})
        if topo.get("plan"):                     # a netlab topology: its addresses and routing are twinax's own planner's
            import labfile
            said += labfile.planned(lab, cookie, user, topo["plan"])
        if said:
            got["left_out"] = said
        if lab != own:
            _old_out(cookie, own)
    except Exception:                           # never a half-made lab, which also refused the next try by its name (C1-N1)
        import engine
        try:
            engine.forget(LABS + lab)            # its unsaved edits first: saved later, they would bring the file back
        except Exception:
            logging.exception("half-made import %s: its edits were not let go", lab)
        gone = eve("/api/labs" + lab, cookie, "DELETE")
        if gone.get("status") != "success":
            logging.error("half-made import %s not removed: %s", lab, gone.get("message"))
        raise
    if lab != own:
        import labs
        try:
            labs.put_at(LABS + lab, LABS + own, called)
        except Exception as e:                   # the old one is gone: the new one is kept under the name it has
            raise Fail(409, f"the new lab is in {lab}: it could not take the name {called} ({e})")
        _labids["at"] = 0                        # the id list must not name the file it was made in
        got["lab"] = own
    got["id"] = _file_lab_id(own)                # what /v1 calls it by: never the id of the file it came from (Duet F-105)
    return got


def _old_out(cookie, lab):
    """The lab an import replaces goes: like a delete in the app, its devices (here and on members) stop now, not 10 min
    later as orphans still running under a lab id that no longer exists."""
    old = LABS + lab
    lab_lock_gate(old)                           # locked while the new one was made
    if not os.path.isfile(old):
        eve("/api/labs" + lab, cookie, "DELETE")
        return
    import labs
    old_id = labs.summary(old)["id"]
    shared = labs.id_elsewhere(old_id, old)      # another lab file with this id lives on: its devices and disks too (as the Trash)
    if not shared:
        labs.stop_devices(old)
    gone = eve("/api/labs" + lab, cookie, "DELETE")
    if gone.get("status") != "success":          # its cluster state goes only with the lab itself
        raise Fail(409, "the old lab could not be replaced: " + str(gone.get("message")))
    try:
        if not shared:
            labs.forget_lab(old_id)
    except Exception:                            # its file is gone: the new one must take its place, never go as well
        logging.exception("replaced lab %s: not all that was kept for it is gone", old_id)


def _whole_fill(lab, whole):
    """What comes with a whole lab file beside the lab itself, and the answer _topology_fill gives."""
    import labfile, unl
    root = whole.tree.getroot()
    nets = sum(1 for _ in root.iter("network"))
    return {"lab": lab, "networks": nets, "nodes": [{"id": int(n.get("id")), "name": n.get("name")} for n in root.iter("node") if unl._digits(n.get("id") or "")],
            **labfile.put(root.get("id"), root, whole.beside)}


def _topology_shape(topo):
    """Fail 400 with what is wrong, before anything is made, when the parts of an exported file are not what they must be."""
    if not isinstance(topo, dict):
        raise Fail(400, "this is not an exported lab: its content is not an object")
    if not isinstance(topo.get("name") or "", str):
        raise Fail(400, "this lab file is not right: its name must be text")
    for part, one in (("networks", "network"), ("nodes", "device")):
        if not isinstance(topo.get(part, []), list):
            raise Fail(400, f"this lab file is not right: {part} must be a list")
        for i, x in enumerate(topo.get(part, []), 1):
            if not isinstance(x, dict) or not isinstance(x.get("name", ""), str):
                raise Fail(400, f"this lab file is not right: {one} {i} must be an object with a name")
            if one == "device" and not isinstance(x.get("startup_config") or "", str):
                raise Fail(400, f"this lab file is not right: startup_config of {x.get('name') or f'{one} {i}'} must be text")
            for k in ("interfaces", "interface_networks", "serials") if one == "device" else ():
                if not isinstance(x.get(k) or {}, dict) or k != "serials" and any(isinstance(v, (list, dict)) for v in (x.get(k) or {}).values()):
                    raise Fail(400, f"this lab file is not right: {k} of {x.get('name') or f'{one} {i}'} must be pairs of a port and what it goes to")


def _topology_fill(user, cookie, lab, topo):
    """What topology_import puts in the lab it just made. Raises at the first thing that does not go in."""
    netids, by_id, names, hidden = {}, {}, {}, []
    for n in topo.get("networks", []):
        # made visible first: a hidden (visibility 0, a direct device-to-device link) network that nothing is
        # wired to yet is dropped, so the nodes made next found no network and every direct link of an imported lab was lost
        # (p6 proofs, 2026-11-29: both PCs on network 0). Its own visibility is set once its ends are wired.
        r = eve(f"/api/labs{lab}/networks", cookie, "POST", {"count": 1, **{k: v for k, v in n.items() if k != "id"}, "visibility": 1})
        if r.get("status") != "success":
            raise Fail(400, f"network {n.get('name')}: {r.get('message')}")
        netids[n.get("name")] = r["data"]["id"]
        if n.get("id") is not None:
            by_id[str(n["id"])], names[str(n["id"])] = r["data"]["id"], n.get("name")
        if str(n.get("visibility", 1)) == "0":
            hidden.append(r["data"]["id"])
    made = []
    for n in topo.get("nodes", []):
        attrs = {k: v for k, v in n.items() if k in NODE_KEYS or SLOT_KEY.fullmatch(k)}
        r = eve(f"/api/labs{lab}/nodes", cookie, "POST", {"count": 1, **attrs})
        if r.get("status") != "success":
            raise Fail(400, f"node {n.get('name')}: {r.get('message')}")
        nid = r["data"]["id"]
        wiring = {ifid: netids[net] for ifid, net in (n.get("interfaces") or {}).items() if net in netids}
        wiring.update({ifid: by_id[str(net)] for ifid, net in (n.get("interface_networks") or {}).items()
                       if str(net) in by_id and ifid in (n.get("interfaces") or {}) and names.get(str(net)) == n["interfaces"][ifid]})
        if wiring:
            r = eve(f"/api/labs{lab}/nodes/{nid}/interfaces", cookie, "PUT", wiring)
            if r.get("status") != "success":                # never a lab whose cables silently went missing
                raise Fail(400, f"node {n.get('name')}: its interfaces were not wired: {r.get('message')}")
        if n.get("startup_config"):
            r = eve(f"/api/labs{lab}/configs/{nid}", cookie, "PUT", {"data": n["startup_config"], "boot": str(n.get("config")) == "1"})
            if r.get("status") != "success":
                raise Fail(400, f"node {n.get('name')}: its startup config was not set: {r.get('message')}")
        made.append({"id": nid, "name": n.get("name")})
    for net_id in hidden:
        r = eve(f"/api/labs{lab}/networks/{net_id}", cookie, "PUT", {"visibility": 0})
        if r.get("status") != "success":
            raise Fail(400, f"network {net_id}: its visibility was not set: {r.get('message')}")
    nodes_in = [n for n in topo.get("nodes", []) if isinstance(n, dict)]
    for k, n in enumerate(nodes_in):             # serial cables, each once (from its lower end), by the far end's place (C1-11)
        for ifid, far in (n.get("serials") or {}).items():
            try:
                me, fp, fif = int(ifid), int(far[0]), int(far[1])
            except (TypeError, ValueError, IndexError, KeyError):
                continue
            if 0 <= fp < len(made) and (k, me) < (fp, fif):
                r = eve(f"/api/labs{lab}/nodes/{made[k]['id']}/interfaces", cookie, "PUT", {str(ifid): f"{made[fp]['id']}:{fif}"})
                if r.get("status") != "success":
                    raise Fail(400, f"node {n.get('name')}: its serial cable was not made: {r.get('message')}")
    sets = [({"op": "set_switch", "id": made[k]["id"], "attrs": n["switch"]}, n.get("name"))
            for k, n in enumerate(nodes_in) if isinstance(n.get("switch"), dict) and n["switch"] and k < len(made)]
    if isinstance(topo.get("meta"), dict) and topo["meta"]:
        sets.append(({"op": "set_meta", "attrs": {k: v for k, v in topo["meta"].items() if k != "description"}}, "the lab's details"))
    if sets:
        import engine, unl
        doc = engine.get(LABS + lab)
        for op, what in sets:
            try:
                doc.apply(op, user.get("username", ""))
            except unl.OpError as e:
                raise Fail(400, f"{what}: not set ({e})")
    day0 = None
    if any(isinstance(n, dict) and n.get("day0") for n in topo.get("nodes", [])):   # each device's own texts, by position
        try:
            import day0files, devtypes, enginetypes, labs
            new_id = labs.summary(LABS + lab)["id"]
            day0 = day0files.import_nodes(day0files.store(), new_id, topo.get("nodes", []), made,
                                          lambda n: devtypes.type_of(enginetypes.STORE, n))
        except Exception as e:
            import logging
            logging.exception("day-0 files not imported")
            day0 = {"restored": 0, "refused": [], "error": f"the devices' day-0 texts were not imported: {e}"}
    return {"lab": lab, "networks": len(netids), "nodes": made, **({"day0": day0} if day0 is not None else {})}


# ---------------------------------------------------------------- device web access (no Docker browser)
def relay(port):
    """Accept connections on server-1:port from the one client that asked, and pipe them to the device."""
    f = forwards[port]
    srv = f["sock"]
    def pipe(a, b):
        try:
            while True:
                r = waitfd.readable([a, b], 300)
                if not r:
                    break
                for s in r:
                    data = s.recv(65536)
                    if not data:
                        return
                    (b if s is a else a).sendall(data)
                    f["last"] = time.time()
        except OSError:
            pass
        finally:
            a.close(); b.close()
    while port in forwards:
        try:
            c, addr = srv.accept()
        except OSError:
            break
        if addr[0] != f["client"]:
            c.close()
            continue
        try:
            d = socket.create_connection(f["target"], timeout=8)
        except OSError:
            c.close()
            continue
        f["last"] = time.time()
        threading.Thread(target=pipe, args=(c, d), daemon=True).start()


def web_close(port):
    f = forwards.pop(int(port), None)
    if not f:
        raise Fail(404, "no such forward")
    for step in (lambda: f["sock"].shutdown(socket.SHUT_RDWR), f["sock"].close):    # shutdown wakes the accept() that holds the port
        try:
            step()
        except OSError:
            pass
    if f.get("bridge_ip"):
        run("ip", "addr", "del", f["bridge_ip"][1], "dev", f["bridge_ip"][0], check=False)
    return {"closed": int(port)}


def client_ip(headers):
    """The asking computer as Apache saw it: the LAST X-Forwarded-For value (Apache appends the real address to whatever the
    client sent; the first one is the client's own word, audit L-4)."""
    return (headers.get("X-Forwarded-For") or "").split(",")[-1].strip()


def host_ip_ok(host_ip, here=None, members=None):
    """An address the server may give itself on a lab network (audit N-4: only its shape was checked, so a member's or this
    server's own address could be put on a lab bridge and this server answered it). -> the reason it is refused, or ""."""
    import ipaddress
    try:
        itf = ipaddress.ip_interface(host_ip)
    except ValueError:
        return "host_ip must look like 10.0.0.250/24"
    ip = itf.ip
    if itf.version != 4 or not 8 <= itf.network.prefixlen <= 30:
        return "host_ip must be an IPv4 address with a /8 to /30 prefix"
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved \
            or ip in (itf.network.network_address, itf.network.broadcast_address):
        return f"{ip} cannot be the server's address on a lab network"
    if here is None:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True).stdout
        here = {l.split()[3].split("/")[0] for l in out.splitlines()      # every address of this server but those on lab
                if len(l.split()) > 3 and not re.fullmatch(r"nb\d+", l.split()[1])}  # bridges (a re-open gives the same one again)
    if members is None:
        members = set()
        try:
            import cluster
            if getattr(cluster, "CTL", None):
                for m in cluster.CTL.store.all():
                    members.update([m.addr, m.dial, *(m.addrs or [])])
        except Exception:
            pass
    if str(ip) in here:
        return f"{ip} is an address this server already uses"
    if str(ip) in members:
        return f"{ip} is the address of a machine of the cluster"
    return ""


def web_open(handler, user, cookie, body):
    ip, port, scheme = str(body.get("ip", "")), int(num(body, "port", 1, 65535)), body.get("scheme") or "https"
    if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip) or scheme not in ("http", "https"):
        raise Fail(400, "ip must be an IPv4 address and scheme http or https")
    client = client_ip(handler.headers)
    if not client:
        raise Fail(400, "cannot tell which client is asking")
    bridge_ip = None
    if body.get("network") and body.get("host_ip"):          # give the server an address on that lab network
        if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}/\d{1,2}", body["host_ip"]):
            raise Fail(400, "host_ip must look like 10.0.0.250/24")
        why = host_ip_ok(body["host_ip"])
        if why:
            raise Fail(400, why)
        lab = need_lab(user)
        if not eve(f"/api/labs{lab}/networks/{int(body['network'])}", cookie).get("data"):
            raise Fail(404, "network not found")
        import clusterspec                               # the network's bridge on this machine is its agent's (nb<vni>)
        br = twinaxnames.bridge(clusterspec.vni(lab_uuid(lab, cookie), int(body["network"])))
        if not exists(br):
            raise Fail(409, "that network is not live on this server yet (start a node connected to it here)")
        run("ip", "addr", "replace", body["host_ip"], "dev", br)
        bridge_ip = (br, body["host_ip"])
    for p in range(40000, 40100):
        if p in forwards:
            continue
        srv = socket.socket()
        try:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(("0.0.0.0", p)); srv.listen(32)
        except OSError:
            srv.close()                                   # a port in use: its socket goes now, not at the garbage collector
            continue
        forwards[p] = {"target": (ip, port), "client": client, "sock": srv, "last": time.time(), "scheme": scheme,
                       "label": str(body.get("label") or ip)[:60], "bridge_ip": bridge_ip, "user": user["username"]}
        threading.Thread(target=relay, args=(p,), daemon=True).start()
        host = (handler.headers.get("X-Forwarded-Host") or handler.headers.get("Host") or "").split(":")[0]
        return {"port": p, "url": f"{scheme}://{host}:{p}/", "only_from": client}
    raise Fail(503, "all 100 forward ports are in use; close some")


def web_list(handler):
    host = (handler.headers.get("X-Forwarded-Host") or handler.headers.get("Host") or "").split(":")[0]
    return [{"port": p, "target": f"{f['target'][0]}:{f['target'][1]}", "label": f["label"], "url": f"{f['scheme']}://{host}:{p}/",
             "only_from": f["client"], "idle_s": int(time.time() - f["last"])} for p, f in sorted(forwards.items())]


# ---------------------------------------------------------------- installed images
_du = {}


def du_mb(path, ttl=60):
    c = _du.get(path)
    if c and time.time() - c[0] < ttl:
        return c[1]
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    _du[path] = (time.time(), round(total / 1048576))
    return _du[path][1]


def holds_image(p):
    """An image is there: its file, or a QEMU folder holding a disk (imagepaths' one rule). A download that failed leaves
    its folder empty, which the list called installed (step G5, 12-24)."""
    import imagepaths
    return os.path.isfile(p) or imagepaths.holds_disks(p)


def images_installed():
    import imagepaths                                 # twinax's image folder first, then the old server's while it is there (C5)
    out, seen = [], set()
    for kind, d in [(k, os.path.join(r, *sub)) for k, sub in (("qemu", ("qemu",)), ("iol", ("iol", "bin")), ("dynamips", ("dynamips",)))
                    for r in imagepaths.roots(legacy=ADDONS)]:
        if os.path.isdir(d):
            for n in sorted(os.listdir(d)):
                p = f"{d}/{n}"
                if kind == "qemu" and (not holds_image(p) or n.endswith(".l6e-part")) or (kind, n) in seen or (kind, n) == ("iol", "iourc"):   # iourc: the licence file beside them, no image
                    continue
                seen.add((kind, n))
                out.append({"type": kind, "name": n, "mb": du_mb(p) if os.path.isdir(p) else round(os.path.getsize(p) / 1048576),
                            **({} if imagepaths.NAME_OK.match(n) else {"bad_name": imagepaths.RENAME})})      # no device can use it
    return out






def installed_path(item):
    base = (item.get("metadata") or {}).get("install_path") or ""
    return base if item["type"] == "qemu" else base + item["name"]






def _log_end(path, chars=4000):
    """The end of a job's log: the file, or its `.gz` once the rotation compressed it (a finished job's history then
    showed an empty last message; audit 12-08, M96). "" when neither can be read."""
    try:
        return _text(path, errors="replace")[-chars:]
    except OSError:
        pass
    try:
        import gzip
        with gzip.open(path + ".gz", "rb") as f:           # to its end: the last message is at the very end (E24)
            end = b""
            for chunk in iter(lambda: f.read(1 << 20), b""):
                end = (end + chunk)[-(chars * 4):]
            return end.decode("utf-8", "replace")[-chars:]
    except (OSError, EOFError):
        return ""


def store_jobs():
    out = []
    for jid, j in sorted(jobs.items(), reverse=True):
        rc = j["proc"].poll()
        raw = _log_end(j["log"])
        lines = [l.strip() for l in re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", raw).replace("\r", "\n").split("\n") if l.strip()]
        pct = [m for m in re.findall(r"(\d{1,3})%", raw)]
        done_mb = du_mb(j["path"], ttl=3) if j["path"] and os.path.isdir(j["path"]) else None
        if rc not in (None, 0) and not j.get("swept") and j["path"]:
            j["swept"] = True                          # once, when its end is first seen: a later upload's new folder is not its own
            again = any(v is not j and v["path"] and os.path.normpath(v["path"]) == os.path.normpath(j["path"]) and v["proc"].poll() is None
                        for v in list(jobs.values()))   # a pull's path ends in "/", an upload's not
            if not again and os.path.isdir(j["path"]) and not holds_image(j["path"]):
                try:                                   # a failed download leaves no empty folder behind (rmdir: only an empty one)
                    os.rmdir(j["path"])
                except OSError:
                    pass
        out.append({"job": jid, "name": j["name"], "type": j["type"], "running": rc is None, "ok": rc == 0 if rc is not None else None,
                    "percent": int(pct[-1]) if pct and rc is None else (100 if rc == 0 else None), "done_mb": done_mb,
                    "total_mb": round(j["total"] / 1048576) if j["total"] else None, "seconds": int(time.time() - j["started"]),
                    "last": lines[-1][-160:] if lines else "", **({"again": j["image_id"]} if rc and j["type"] == "upload" and _upload_kept(jid) else {})})
    return out


def _upload_kept(jid):
    """A failed upload whose files are still here, and no later job of it: it can be finished without sending it again."""
    j, store = jobs[jid], sys.modules.get("store")
    return bool(store) and store.waiting(j["image_id"]) and not any(o is not j and o["image_id"] == j["image_id"] and o["started"] >= j["started"]
                                                                    for o in list(jobs.values()))


def image_free(name):
    """Refuse (409) to take away or replace a QEMU image that a device's own disk lies on: that disk holds only its changes, so
    without its image, or on another one, it is lost (rechecks 10 to 12). A disk names the image here (one that moved in) or
    the host agent's link to it (one made here: launcher._overlay); the copies of members' disks name it here. No image of that
    name on this server: nothing to protect, that is how a missing one is put back."""
    import imagepaths
    here = [d for d in (os.path.join(r, "qemu", name) for r in imagepaths.roots(legacy=ADDONS)) if os.path.isdir(d)]
    if not here:
        return
    # + a lab set aside while its file is away (a week): back, its disks need their image (final list 65)
    gone = os.path.join(os.path.dirname(imagepaths.AGENT_LABS), "labs-gone")
    where = [d for d in (imagepaths.AGENT_LABS, gone, os.path.join(DATA, "cluster", "sync")) if os.path.isdir(d)]
    here.append(os.path.join(os.path.dirname(imagepaths.AGENT_LABS), "images", "qemu", name))
    used = {o["overlay"] for d in here for o in imagepaths.overlays(d, where)}
    # <lab>-left-<time>: a deleted lab's, or what was not used when one came back. Never used again: it needs no image
    used = {p for p in used if not re.match(re.escape(gone) + r"/[^/]+-left-\d+/", p)}
    lab_of = {p: (re.findall(r"/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})/", p) or [None])[0] for p in used}
    known = lab_paths({i for i in lab_of.values() if i}) if used else {}
    aside = set_aside_lab_ids() if used else ()
    try:                                              # the list that decides when a lab's folder goes: it keeps a lab one walk missed
        kept = _json(os.path.join(DATA, "cluster", "labs-seen.json"))
        away = set(kept.get("gone") or ())            # its file is missing: what is kept of it waits a week for it
        seen = set(kept["ids"]) | away
        over = set(kept.get("deleted") or ()) - away  # deleted in twinax: nothing set aside of it comes back
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        seen, away, over = None, set(), set()         # not readable now: every disk counts
    # <lab>-<time>: the agent's sweep names a deleted lab's folder like that of one whose file is away
    used = {p for p in used if (re.findall(re.escape(gone) + r"/([0-9a-f-]{36})-\d+/", p) or [None])[0] not in over}
    # a deleted lab's folder goes by itself, minutes later; one in the Trash or set aside by a restore may come back
    used = {p for p in used if seen is None or lab_of[p] is None or lab_of[p] in known or lab_of[p] in aside or lab_of[p] in seen}
    if used:
        labs = sorted({str(known[lab_of[p]]).strip("/").removesuffix(labpath.END) for p in used if lab_of[p] in known})
        # devices, not files: a device's disk and its synced copy (cluster/sync/<lab>/<node>/) are one device
        n = len({(re.findall(r"/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?:-\d+)?/([^/]+)/", p) or [p])[0] for p in used})
        said = ([f"lab {', '.join(labs[:3])}"] if labs else []) + (["a lab whose file is away"] if any(p.startswith(gone + os.sep) or lab_of[p] in away - set(known) for p in used) else [])
        raise Fail(409, f"{n} device{'s' if n > 1 else ''} need{'' if n > 1 else 's'} that image"
                        + (f" ({'; '.join(said)})" if said else "") + ": wipe or delete those devices first")


def image_delete(body):
    kind, name = body.get("type"), str(body.get("name", ""))
    # a QEMU image is a folder; an IOL or Dynamips one is a file, and could only be deleted by hand on the server (Duet B-615)
    sub, there = {"qemu": ("qemu", os.path.isdir), "iol": ("iol/bin", os.path.isfile), "dynamips": ("dynamips", os.path.isfile)}.get(kind, ("", None))
    if there is None or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,120}", name) or (kind, name) == ("iol", "iourc"):
        raise Fail(400, "only an image can be deleted here, by its exact name")
    import imagepaths                                 # twinax's folder first, then the old server's (as the device builders read them)
    p = next((d for d in (os.path.join(r, sub, name) for r in imagepaths.roots(legacy=ADDONS)) if there(d)), None)
    if not p:
        raise Fail(404, "no such image")
    for r in running_rows(strict=True):               # every builder and machine: a member may run it from a synced copy
        lab = lab_paths([r["lab_id"]]).get(r["lab_id"])
        n = (lab_nodes(lab).get(str(r["node"])) or {}) if lab else {}
        if (n.get("type"), n.get("image")) == (kind, name):
            raise Fail(409, "a running device is using that image")
    if kind == "qemu":
        image_free(name)
        shutil.rmtree(p)
    else:
        os.remove(p)
    return {"deleted": name}


# ---------------------------------------------------------------- hot link
def hotlink(user, cookie, body):
    node, ifid = find_link(user, cookie, body)
    lab, tenant = need_lab(user), user["tenant"]
    net_id = int(body.get("network") or 0)
    net = None
    if net_id:
        net = (eve(f"/api/labs{lab}/networks/{net_id}", cookie).get("data"))
        if not net:
            raise Fail(404, f"network {net_id} not found")
        net["id"] = net_id
    r = eve(f"/api/labs{lab}/nodes/{node}/interfaces", cookie, "PUT", {str(ifid): net_id if net_id else ""})
    if r.get("status") != "success":
        raise Fail(400, "the change was refused: " + str(r.get("message")))
    member, _ = capture_member(user, cookie, node)
    if member:
        # a device an agent runs (this server's own included): its ports are the agent's, set in place from the lab as
        # it now is, as the canvas's own cable edits do (second pass 12-08, P-18)
        import engine, live
        elab = engine.get(LABS + lab)
        if int(node) in live.remote_running(elab):
            live.refresh_cluster(elab, tenant, cookie)
            return {"live": True, "message": f"connected to {net['name']}" if net else "disconnected"}
    return {"live": False, "message": "saved; takes effect when the node starts"}


# ---------------------------------------------------------------- capture
FILTER_OK = re.compile(r"[A-Za-z0-9 .:/()\[\]!=<>&|\-]{0,200}")


def filter_ok_chars(flt):
    """A capture filter: its allowed characters, and no word starting with "-" (tcpdump would read it as an option, as
    root: -w writes a file, -z runs a command). The argv ends tcpdump's options with "--" as well."""
    return bool(FILTER_OK.fullmatch(flt)) and not any(t.startswith("-") for t in flt.split())


def capture_start(user, cookie, body):
    node, ifid = find_link(user, cookie, body)
    member, lab_id = capture_member(user, cookie, node)
    if not member:
        raise Fail(409, NOT_RUNNING)
    return capture_remote(member, lab_id, node, ifid, user, body)      # its agent captures, this server keeps the file


def capture_member(user, cookie, node):
    """(member id, lab id) when this lab's device runs on another machine's agent (the master's own agent included: its
    taps carry twinax's names), else (None, lab id or None)."""
    cl = sys.modules.get("cluster")
    if not (cl and getattr(cl, "CTL", None)):
        return None, None
    lab_id = lab_uuid(need_lab(user), cookie)
    return cl.member_of(lab_id, node), lab_id


def capture_limits(body):
    """(seconds, packets, filter) of a capture request, checked: one sentence each for what is wrong."""
    seconds = int(num(body, "seconds", 0, MAX_CAPTURE_S) or 300)
    packets = int(num(body, "packets", 0, MAX_CAPTURE_PACKETS))
    flt = (body.get("filter") or "").strip()
    if not filter_ok_chars(flt):
        raise Fail(400, "filter contains characters that are not allowed")
    return seconds, packets, flt


def capture_stream(member, lab_id, node, ifid, seconds, packets, flt):
    """The pcap of a port of a device on `member`, as its agent streams it -> (session, response); Fail otherwise."""
    import capture as capmod
    cl = sys.modules.get("cluster")
    try:
        return cl.CTL.capture_stream(member, {"lab": lab_id, "node": int(node), "iface": int(ifid), "seconds": seconds,
                                              "packets": packets, "filter": flt})
    except capmod.Refused as e:
        raise Fail(e.code, str(e))


CAPTURE_KEEP = 1 << 30          # a capture ends before it takes the last GB of the disk the labs are on too


def capture_room():
    """Why a capture must not go on, or "" (final audit B-21: one on a busy link filled the server's disk)."""
    try:
        return "" if shutil.disk_usage(CAPDIR).free >= CAPTURE_KEEP else "the server's disk is nearly full"
    except OSError:
        return ""


def capture_remote(member, lab_id, node, ifid, user, body, link=None):
    """A capture of a device on another machine: its agent runs tcpdump with the limits, this server writes what it
    streams into the capture file, listed, viewed and downloaded like any other (capture.Relay stands for the process)."""
    import capture as capmod
    seconds, packets, flt = capture_limits(body)
    if capture_room():
        raise Fail(409, "not started: the server's disk is nearly full. Delete captures or images you no longer need first")
    sess, resp = capture_stream(member, lab_id, node, ifid, seconds, packets, flt)
    cid = f"{int(time.time())}-{node}-{ifid}"
    path = f"{CAPDIR}/{cid}.pcap"
    proc = capmod.Relay(resp, open(path, "wb"), close=sess.close, room=capture_room)
    with lock:
        # lab, node and port: what the recording mark matches a member's capture on (its interface is named on that machine)
        captures[cid] = {"proc": proc, "iface": f"{member}:{remote_dev(resp, lab_id, node, ifid)}", "file": path, "started": time.time(),
                         "seconds": seconds, "user": user["username"], "label": f"{body.get('label') or f'node {node} port {ifid}'}",
                         "filter": flt, "member": member, "lab": lab_id, "node": int(node), "port": int(ifid),
                         **({"packets": packets} if packets else {}), **({"link": link} if link else {})}
        _cap_keep(cid)
    return {"id": cid}


def remote_dev(resp, lab_id, node, ifid):
    """The interface an agent captures on, as it says (X-Twinax-Dev: a device started before step 6 keeps nt<node>_<port>);
    an agent that says nothing (older): the name step 6 gives that port."""
    got = (getattr(resp, "getheader", None) or (lambda k, d=None: d))("X-Twinax-Dev")
    return got if got and parse_twinax_tap(got) else twinaxnames.tap(lab_id, node, ifid)


def capture_index():
    """The running captures -> ({(lab, node, port): (id, entry)} of devices on an agent, {interface: (id, entry)} of the
    others), the newest kept per key. A capture of a device on an agent (the master's own included) is known by lab, node
    and port, never by a local name: before, lab_view compared "<member>:nt<lab8>.." with the local tap and a device on the
    master's own agent never showed "recording" (merge review of part 6, item 2)."""
    ports, devs = {}, {}
    for cid, c in sorted(list(captures.items())):          # oldest first: the newest stays
        if c["proc"].poll() is not None:
            continue
        if c.get("member"):
            ports[(c.get("lab"), c.get("node"), c.get("port"))] = (cid, c)
        else:
            devs[c["iface"]] = (cid, c)
    return ports, devs


def capture_on(lab_id, node, ifid, dev, index=None):
    """The running capture of a port -> (id, entry), or None. `dev` = its interface on this machine (a local capture)."""
    ports, devs = index or capture_index()
    return ports.get((lab_id, int(node), int(ifid))) or devs.get(dev)


def capture_facts(lab_id, taps, index=None):
    """{(node, port): {id, seconds, filter, started, packets?}} of the running captures of a lab's ports, for the engine
    view (enginev1.facts). `taps` = {(node, port): this machine's interface name for it}."""
    index, out = index or capture_index(), {}
    for k, dev in taps.items():
        got = capture_on(lab_id, k[0], k[1], dev, index)
        if got:
            cid, c = got
            out[k] = {"id": cid, "running": True, "seconds": c["seconds"], "filter": c["filter"], "started": int(c["started"]),
                      **({"packets": c["packets"]} if c.get("packets") else {})}   # only running ones are listed: say so
                      # (p6 proofs 2026-11-29: the engine view's capture had no `running`, its schema and the verb have it)
    return out


MAX_CAPTURE_PACKETS = 10_000_000


class _Ended:
    """A capture made before this service started: found on disk, its process long gone."""
    returncode = 0

    def poll(self):
        return 0

    def send_signal(self, sig):
        pass


CAP_META = ("iface", "file", "started", "seconds", "user", "label", "filter", "packets", "link", "lab", "member", "node", "port")


def _cap_keep(cid):
    """Under `lock`: what the list says of a capture, beside its file (audit CB-28: after a restart the files stayed on disk,
    unlisted and never swept). Root only."""
    c = captures.get(cid) or {}
    try:
        fd = os.open(f"{CAPDIR}/{cid}.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({k: c[k] for k in CAP_META if k in c}, f)
    except OSError:
        pass


def _cap_found():
    """The captures on disk that the list does not hold (made before this start) are listed again, ended."""
    try:
        names = os.listdir(CAPDIR)
    except OSError:
        return
    with lock:
        for n in names:
            cid = n[:-5]
            if not n.endswith(".pcap") or cid in captures:
                continue
            meta = {}
            try:
                with open(f"{CAPDIR}/{cid}.json") as f:
                    meta = {k: v for k, v in json.load(f).items() if k in CAP_META}
            except (OSError, ValueError):
                pass
            path = f"{CAPDIR}/{n}"
            try:
                started = os.path.getmtime(path)
            except OSError:
                continue
            captures[cid] = {"iface": "", "started": started, "seconds": 0, "user": "", "label": cid, "filter": "", **meta,
                             "file": path, "proc": _Ended()}


def _cap_mine(user, cid):
    """A capture holds what crossed a link (a sign-in, a password): its owner and the admins only (audit CB-28). Another
    user's is "no such capture", never "not yours"."""
    c = captures.get(cid)
    if not c or not (user.get("role") == "admin" or (c.get("user") and c.get("user") == user.get("username"))):
        raise Fail(404, "no such capture")
    return c


def capture_disk(user):
    """The captures' room (audit CB-28: kept until deleted by hand, so the list says when the disk runs low): bytes of the
    caller's captures (all of them for an admin), the disk's free bytes, and a warning under 2 GiB or 10 % free."""
    _cap_found()
    with lock:                                     # a capture started or deleted meanwhile never fails the count (r3, item 5)
        mine = [c["file"] for c in captures.values() if user.get("role") == "admin" or c.get("user") == user.get("username")]
    used = 0
    for f in mine:
        try:
            used += os.path.getsize(f)
        except OSError:
            pass
    try:
        du = shutil.disk_usage(CAPDIR)
        free, total = du.free, du.total
    except OSError:
        free, total = None, None
    warn = free is not None and (free < 2 * 1024 ** 3 or free < total * 0.10)
    return {"used": used, "free": free, "warn": bool(warn)}


def capture_list(user=None):
    _cap_found()
    out = []
    for cid, c in sorted(captures.items(), reverse=True):
        if user is not None and not (user.get("role") == "admin" or (c.get("user") and c.get("user") == user.get("username"))):
            continue
        out.append({"id": cid, "iface": c["iface"], "label": c["label"], "filter": c["filter"], "user": c["user"],
                    "running": c["proc"].poll() is None, "started": int(c["started"]), "seconds": c["seconds"],
                    "bytes": os.path.getsize(c["file"]) if os.path.exists(c["file"]) else 0,
                    **({"why": c["proc"].why} if getattr(c["proc"], "why", "") else {}),
                    **{k: c[k] for k in ("packets", "link", "lab") if c.get(k)}})
    return out


def capture_stop(cid, delete=False):
    c = captures.get(cid)
    if not c:
        raise Fail(404, "no such capture")
    if c["proc"].poll() is None:
        c["proc"].send_signal(signal.SIGINT)
        try:
            c["proc"].wait(5)
        except subprocess.TimeoutExpired:
            c["proc"].kill()
    if delete:
        with lock:
            captures.pop(cid, None)
        for f in (c["file"], f"{CAPDIR}/{cid}.json"):
            if os.path.exists(f):
                os.remove(f)
    return {"id": cid}


def _end_when_gone(client, end, done, step=1.0):
    """A member's /capture/live: end the agent's stream (`end` closes that connection, so the agent ends its tcpdump)
    once our viewer has gone away. Reading the agent's answer blocks while its tcpdump writes nothing, so the master never
    saw the viewer leave and the member's tcpdump ran on (p6 proofs, 2026-11-29 19:12). Only the viewer's socket is
    watched here: the agent's answer may hold bytes in its own buffer that its socket does not show."""
    while not done.is_set():
        try:
            r = waitfd.readable([client], step)
        except (OSError, ValueError):
            break
        if client in r:
            try:
                if not client.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT):
                    break                                 # the viewer closed
                return                                    # it sent something (it never should): leave the stream as it is
            except BlockingIOError:
                continue
            except OSError:
                break
    if not done.is_set():
        try:
            end()
        except Exception:
            pass


def capture_live_end(q):
    """DELETE /capture/live?stream=<id>: end a named live stream now (its tcpdump, here or on its member)."""
    end = LIVE.pop((q.get("stream") or "").strip(), None)
    if end is None:
        raise Fail(404, "no open live stream with that name")
    try:
        end()
    except Exception:
        import logging
        logging.exception("live stream end")
    return {"ended": True}


def capture_live(handler, user, cookie, q):
    """Stream a pcap to the client until it disconnects:  curl -s -b cookie URL | wireshark -k -i -
    A device on another machine: its agent streams it, this server passes it on."""
    node, ifid = find_link(user, cookie, q)
    flt = (q.get("filter") or "").strip()
    if not filter_ok_chars(flt):
        raise Fail(400, "filter contains characters that are not allowed")
    # Its own limit and its own name (2026-11-29): a viewer that leaves through the web server in front of twinax is not
    # seen until a frame is written, so a quiet stream's tcpdump ran on for MAX_CAPTURE_S. `seconds` (default
    # LIVE_DEFAULT_S) ends a forgotten one; `stream` names it for DELETE /capture/live?stream=<id>.
    seconds = int(num(q, "seconds", 0, MAX_CAPTURE_S) or LIVE_DEFAULT_S)
    sid = (q.get("stream") or "").strip()
    if sid and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", sid):
        raise Fail(400, "stream may only contain letters, digits, _ and - (64 at most)")
    if sid and sid in LIVE:
        raise Fail(409, "a live stream with that name is open")
    member, lab_id = capture_member(user, cookie, node)
    if not member:
        raise Fail(409, NOT_RUNNING)
    sess, resp = capture_stream(member, lab_id, node, ifid, seconds, 0, flt)     # the agent that runs it streams it
    handler.send_response(200)
    handler.send_header("Content-Type", "application/vnd.tcpdump.pcap")
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    done = threading.Event()                              # set at the end: the stream's watcher stops
    if sid:
        LIVE[sid] = sess.close
    try:
        # send the pcap file header straight away (tcpdump holds its own until the first packet), so the
        # client connects immediately; then drop tcpdump's identical 24-byte header from the stream
        handler.wfile.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 262144, 1)); handler.wfile.flush()
        skip = 24
        # reading the agent's answer blocks while it has nothing to send: a viewer that leaves is seen by its socket
        threading.Thread(target=_end_when_gone, args=(handler.connection, sess.close, done), daemon=True).start()
        while True:
            chunk = resp.read1(65536)
            if skip and chunk:
                cut = min(skip, len(chunk)); chunk, skip = chunk[cut:], skip - cut
                if not chunk:
                    continue
            if not chunk:
                break
            handler.wfile.write(chunk); handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        done.set()
        if sid:
            LIVE.pop(sid, None)
        sess.close()


# ---------------------------------------------------------------- config sets
NAME_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.\-]{0,59}")


def one_case(root):
    """Config sets saved before 1.0 by a command, for a lab whose id has capitals: into the folder the app reads. A set the
    app has under the same name stays, and so does the other one, where it was."""
    for d in os.listdir(root):
        to = os.path.join(root, d.lower())
        if d == d.lower() or not os.path.isdir(os.path.join(root, d)):
            continue
        try:
            os.makedirs(to, exist_ok=True)
            for f in os.listdir(os.path.join(root, d)):
                if not os.path.lexists(os.path.join(to, f)):
                    os.rename(os.path.join(root, d, f), os.path.join(to, f))
            os.rmdir(os.path.join(root, d))
        except OSError as e:
            print(f"config sets of {d[:8]}: {e}", flush=True)


def set_dir(lab, cookie):
    d = f"{SETDIR}/{lab_uuid(lab, cookie).lower()}"       # as configsets.directory: one folder, whatever case the lab's id has
    os.makedirs(d, exist_ok=True)
    return d


def set_path(lab, cookie, name):
    if not NAME_OK.fullmatch(name or ""):
        raise Fail(400, "name: letters, digits, space, _ . - (max 60)")
    return f"{set_dir(lab, cookie)}/{name}.json"


def configs_list(user, cookie):
    out = []
    d = set_dir(need_lab(user), cookie)
    for f in sorted(os.listdir(d)):
        if not f.endswith(".json"):                # a save a cut left half done (durable.write's temp file): never a set
            continue
        try:
            s = _json(f"{d}/{f}")
            out.append({"name": s["name"], "created": s["created"], "by": s.get("by"),
                        "nodes": len(s["nodes"]), "bytes": sum(len(n["data"]) for n in s["nodes"].values())})
        except (OSError, ValueError, KeyError):
            pass
    return out


def read_running(lab, user):
    """The devices' running configs kept as the lab's saved ones -> cfgrunner's answer: {"results": [each device, and why it was
    not read], ...}. One that cannot be read costs only itself."""
    import cfgrunner
    try:
        return cfgrunner.RUNNER.export(lab, None, user["tenant"], user["username"])
    except cfgrunner.ConfigError as e:
        raise Fail(409, str(e))


def not_read(got):
    """["R1 (why)", ...] of a read_running() answer: the devices that could have been read and were not."""
    return [f"{r.get('name') or r['node']} ({r.get('reason') or 'it could not be read'})" for r in got["results"]
            if r["result"] not in ("exported", "no_method", "not_running")] + ([got["warning"]] if got.get("warning") else [])


def configs_save(user, cookie, body):
    lab = need_lab(user)
    path = set_path(lab, cookie, body.get("name"))
    if os.path.exists(path):             # as the page's own save says: it was written over in silence (final audit F-09)
        raise Fail(409, "config set already exists")
    read = read_running(lab, user) if body.get("export") else None      # each device not read is in the answer (B-24, Duet B-308)
    import configsets
    nodes, lab_id, kinds = {}, lab_uuid(lab, cookie), configsets.templates(lab, cookie)
    for nid, c in (eve(f"/api/labs{lab}/configs", cookie).get("data") or {}).items():
        data = (eve(f"/api/labs{lab}/configs/{nid}", cookie).get("data") or {}).get("data") or ""
        nodes[nid] = {"name": c.get("name"), **({"template": kinds[nid]} if kinds.get(nid) else {}), "data": data, "day0": configsets.own_texts(lab_id, nid)}
    s = {"name": body["name"], "lab": lab, "created": int(time.time()), "by": user["username"], "nodes": nodes, "twinax_configset": 1}
    _dump(s, path)
    return {"name": s["name"], "nodes": len(nodes), "with_config": len(nodes) - len(configsets.without(nodes)), **({"read": read} if read else {})}


def configs_restore(user, cookie, body):
    lab = need_lab(user)
    path = set_path(lab, cookie, body.get("name"))
    if not os.path.exists(path):
        raise Fail(404, "no such config set")
    with open(path) as f:
        s, done = json.load(f), []
    import configsets
    current, lab_id, refused = eve(f"/api/labs{lab}/nodes", cookie).get("data") or {}, lab_uuid(lab, cookie), []
    for nid, n in s["nodes"].items():
        if nid not in current:
            continue
        why = configsets.another(n, current[nid])
        if why:
            refused.append(why)
            continue
        r = eve(f"/api/labs{lab}/configs/{nid}", cookie, "PUT", {"data": n["data"]})
        if r.get("status") != "success":
            raise Fail(400, f"the config of node {nid} was refused: {r.get('message')}")
        if body.get("activate", True):   # boot from the saved startup-config next time the node is wiped and started
            eve(f"/api/labs{lab}/nodes/{nid}", cookie, "PUT", {"config": "1" if n["data"] else "0"})
        refused += configsets.put_texts(lab_id, nid, current[nid], n)
        done.append(int(nid))
    return {"name": s["name"], "restored_nodes": done, "refused": refused,
            "message": "restored; wipe and start a node for it to boot from this config"}


# ---------------------------------------------------------------- NAT cloud
def nat_rules(action):
    lan = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
    rules = [("nat", ["POSTROUTING", "-s", NAT_NET, "!", "-d", NAT_NET, "-j", "MASQUERADE"]),
             ("filter", ["FORWARD", "-o", NAT_IF, "-m", "conntrack", "--ctstate", "RELATED,ESTABLISHED", "-j", "ACCEPT"]),
             ("filter", ["FORWARD", "-i", NAT_IF, "-j", "ACCEPT"])]
    if settings.get("nat_block_lan", True):      # lab nodes get the internet but not your own LAN
        rules += [("filter", ["FORWARD", "-i", NAT_IF, "-d", n, "-j", "REJECT"]) for n in lan]
        # ...and not the host itself, apart from DHCP and ping
        rules += [("filter", ["INPUT", "-i", NAT_IF, "-j", "REJECT"]),
                  ("filter", ["INPUT", "-i", NAT_IF, "-p", "icmp", "-j", "ACCEPT"]),
                  ("filter", ["INPUT", "-i", NAT_IF, "-p", "udp", "--dport", "67", "-j", "ACCEPT"]),
                  ("filter", ["INPUT", "-i", NAT_IF, "-m", "conntrack", "--ctstate", "RELATED,ESTABLISHED", "-j", "ACCEPT"])]
    if action == "add":
        missing("iptables", "The NAT cloud")
    for table, r in rules:                       # -I puts later rules on top, so the LAN block wins over ACCEPT
        present = tool(["iptables", "-t", table, "-C", *r], capture_output=True).returncode == 0
        if action == "add" and not present:
            run("iptables", "-t", table, "-I", *r)
        if action == "del":
            while tool(["iptables", "-t", table, "-D", *r], capture_output=True).returncode == 0:
                pass


def _nat_cloud():
    """Without a NAT bridge already there (NAT_IF) the NAT cloud is twinax's own (agent/outside.py, lane L8): the same bridge, DHCP
    and rules this machine's agent makes on use, through the firewall the machine runs (firewalld, iptables, nftables).
    None while that bridge is there: then everything below is as before."""
    if os.path.isdir(f"/sys/class/net/{NAT_IF}/bridge"):
        return None
    import outside

    def sh(cmd):
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            return p.returncode, (p.stdout or "") + (p.stderr or "")
        except (OSError, subprocess.SubprocessError) as e:
            return 127, str(e)
    return outside.Clouds(sh)


def nat_view():
    cloud = _nat_cloud()
    if cloud is not None:
        import outside
        b = outside.names(outside.NAT)["bridge"]
        pid, leases = cloud._dhcp_pid(b), []
        try:
            leases = [dict(zip(("expires", "mac", "ip", "host"), l.split()[:4])) for l in _text(cloud.leases(b)).splitlines()]
        except OSError:
            pass
        return {"enabled": bool(settings.get("natcloud")), "dhcp_running": pid is not None, "block_lan": settings.get("nat_block_lan", True),
                "network": NAT_NET, "gateway": NAT_GW, "leases": leases if pid else []}
    pid = None
    try:
        pid = int(_text(DATA + "/natcloud.pid"))
        os.kill(pid, 0)
    except (OSError, ValueError):
        pid = None
    leases = []
    try:
        leases = [dict(zip(("expires", "mac", "ip", "host"), l.split()[:4])) for l in _text(DATA + "/natcloud.leases").splitlines()]
    except OSError:
        pass
    return {"enabled": bool(settings.get("natcloud")), "dhcp_running": pid is not None, "block_lan": settings.get("nat_block_lan", True),
            "network": NAT_NET, "gateway": NAT_GW, "leases": leases if pid else []}


def nat_set(enable, block_lan=True):
    cloud = _nat_cloud()
    if cloud is not None:                         # twinax's own NAT cloud (no NAT bridge on this machine yet)
        if not cloud.nat(bool(enable), bool(block_lan)):    # recorded only once it is so (full review 12-06, D16)
            was, blocked = bool(settings.get("natcloud")), settings.get("nat_block_lan", True)
            if was:
                cloud.tell(True, blocked)         # the switch as it was: the file said on, and the machine tried for ever (Duet N-103)
            else:
                cloud.nat(False, blocked)         # and what was half made goes
            raise Fail(500, f"the NAT cloud could not be made on this machine: {cloud.why or 'the service log says why'}")
        with lock:
            settings.update(natcloud=bool(enable), nat_block_lan=bool(block_lan))
            save_state()
        return nat_view()
    settings["nat_block_lan"] = False
    nat_rules("del")                              # remove every variant, then re-add what is wanted
    settings["nat_block_lan"] = True
    nat_rules("del")
    try:
        os.kill(int(_text(DATA + "/natcloud.pid")), signal.SIGTERM)
    except (OSError, ValueError):
        pass
    settings.update(natcloud=bool(enable), nat_block_lan=bool(block_lan))
    if enable:
        if subprocess.run(["ip", "-4", "addr", "show", "dev", NAT_IF], capture_output=True, text=True).stdout.find(NAT_GW) < 0:
            run("ip", "addr", "add", NAT_GW + "/24", "dev", NAT_IF)
        run("ip", "link", "set", "dev", NAT_IF, "up")
        try:
            nat_forward_record()
        except OSError as e:
            raise Fail(500, f"the NAT switch was not turned on: this machine's IP forwarding could not be written down first ({e})")
        _write("/proc/sys/net/ipv4/ip_forward", "1")
        dns = [l.split()[1] for l in _text("/etc/resolv.conf").splitlines() if l.startswith("nameserver") and not l.split()[1].startswith("127.")] or ["1.1.1.1"]
        run("dnsmasq", "--conf-file=/dev/null", "--port=0", f"--interface={NAT_IF}", "--bind-interfaces", "--except-interface=lo",
            "--dhcp-range=172.29.129.10,172.29.129.200,255.255.255.0,12h", f"--dhcp-option=3,{NAT_GW}",
            "--dhcp-option=6," + ",".join(dns[:2]), f"--pid-file={DATA}/natcloud.pid", f"--dhcp-leasefile={DATA}/natcloud.leases")
        nat_rules("add")
    else:
        run("ip", "addr", "del", NAT_GW + "/24", "dev", NAT_IF, check=False)
    with lock:
        save_state()
    return nat_view()


def running_pairs(tenant):
    """{(lab id, node id (str))} of every device of this user that runs now, on every machine: the engine's wanted record
    names the user, the agents' reports say it runs. Pairs: one node number runs in two labs of one user (final review
    12-09, C15)."""
    out = set()
    ctl = getattr(sys.modules.get("cluster"), "CTL", None)
    try:
        import enginev1
        pods = {}
        for lab_id in (enginev1.WANTED.labs() if ctl else ()):
            recs = enginev1.WANTED.get(lab_id)
            for n in set(ctl.running_remote(lab_id)) & set(recs):
                if str(tenant_of(lab_id, n, recs, pods)) == str(tenant):
                    out.add((lab_id, str(n)))
    except Exception:
        pass                                          # the engine could not be asked: none known
    return out


def running_of(tenant):
    """{node id (str): lab id} of this user's running devices (one lab per number: running_pairs has them all)."""
    out = {}
    for lab_id, nid in sorted(running_pairs(tenant), key=str):
        out.setdefault(nid, lab_id)
    return out


def running_rows(strict=False):
    """Every device running now, on every machine: [{"lab_id", "node", "tenant", "mem_mb"}], from the agents' reports
    (this server's own agent included), its user from the wanted record (tenant_of). For the routes that count or list
    what runs (fixes2 review, item 11)."""
    rows = []
    ctl = getattr(sys.modules.get("cluster"), "CTL", None)
    try:
        seen, recs, pods = set(), {}, {}
        for e in (ctl.running_entries(every=strict) if ctl else []):
            k = (e["lab"], int(e["node"]))
            if k in seen:
                continue
            seen.add(k)
            if e["lab"] not in recs:
                import enginev1
                recs[e["lab"]] = enginev1.WANTED.get(e["lab"])
            rows.append({"lab_id": e["lab"], "node": k[1], "tenant": tenant_of(e["lab"], k[1], recs[e["lab"]], pods),
                         "mem_mb": e.get("mem_mb"), "cpu_pct": e.get("cpu_pct"), "builder": "twinax",
                         **{x: e.get(x) for x in ("mem_max_mb", "wall_used_mb", "up_s", "ready")}})
    except Exception as e:                           # the members' reports could not be read: never "nothing runs" for a
        if strict:                                   # check before a change (12-09, C16)
            raise Fail(503, f"what runs on the members cannot be read now ({e}): nothing was changed")
    return rows


def tenant_of(lab_id, node, recs=None, pods=None):
    """The user (tenant, pod) a device twinax's builder runs belongs to: its wanted record names it. A record without
    (asked before records carried the user) gets the pod the user who asked works in: the share map first
    (shared_pods.json: a pod an admin fixed for that user, or the pod of THIS lab when that user joined it), else that
    user's own pod. A user joined to another lab, or no pod at all: None, never a guess (fixes3 review, item 7: the own
    pod of a user who works in someone else's credited the device to the wrong user, for good once the admin's stop wrote
    it into the record). `pods`: a dict kept for one call (the pods table and the share map read once, not once per device)."""
    try:
        if recs is None:
            import enginev1
            recs = enginev1.WANTED.get(lab_id)
        r = recs.get(int(node)) or {}
        if r.get("tenant") is not None:
            return int(r["tenant"])
        by = re.sub(r"[^A-Za-z0-9_.@-]", "", str(r.get("by") or ""))
        if not by:
            return None
        c = pods if pods is not None else {}
        if "<pods>" not in c:
            c["<pods>"] = {str(row[1]): int(row[0]) for row in sql("select id, username from pods") if len(row) > 1 and str(row[0]).isdigit()}
            try:
                with open(DATA + "/shared_pods.json") as f:
                    c["<share>"] = json.load(f)
            except (OSError, ValueError):
                c["<share>"] = {}
        e = c["<share>"].get(by) if isinstance(c["<share>"], dict) else None
        if e is None:
            return c["<pods>"].get(by)
        if isinstance(e, dict):                        # joined a running lab: that pod for that lab only
            here = lab_paths([lab_id]).get(lab_id)
            same = here and os.path.normpath(labpath.address(str(e.get("lab") or ""))) == os.path.normpath(here)
            return int(e["pod"]) if same and str(e.get("pod")).isdigit() else None
        return int(e) if str(e).isdigit() else None    # fixed by an admin: always that pod
    except Exception:
        return None


def stop_as(lab_id, nodes, by, tenant, timeout=120):
    """The engine's stop for nodes of one lab, as `by` of `tenant`, waited for (every builder and machine).
    -> the nodes that stopped."""
    import engine, live
    rel = lab_paths([lab_id]).get(lab_id)
    if not rel:
        raise Fail(404, "could not find the lab file for that node")
    user = {"tenant": int(tenant), "username": by or "twinax", "lab": rel, "role": "admin"}
    got = live.verb_and_wait(engine.get(LABS + rel), "stop", [int(n) for n in nodes], user, timeout=timeout)
    return sorted(n for n, (ok, _) in got.items() if ok)


def admin_stop(body, by="admin"):
    """Stop one running node (or every node) of any user's running lab: the engine's stop (reaches every builder's devices, review of deploy 1, item 5c)."""
    try:
        tenant = str(int(body.get("tenant")))
    except (TypeError, ValueError):
        raise Fail(400, "tenant must be a user's number")
    pairs = running_pairs(tenant)
    # what a machine that does not answer now last reported running for this user: no stop reaches it, so it is "left",
    # never "done" (recheck F2: stop-all answered done while a silent member may still run them). Unreadable = left too.
    try:
        silent = {(r["lab_id"], str(r["node"])) for r in running_rows(strict=True) if str(r["tenant"]) == tenant} - set(pairs)
    except Fail:
        silent = {("", "?")}
    if not pairs and not silent:
        raise Fail(404, "that user has nothing running")
    which = pairs
    if body.get("node"):
        nid = str(int(body["node"]))
        mine = lambda p: p[1] == nid and (not body.get("lab_id") or p[0] == body["lab_id"])
        which, silent = {p for p in pairs if mine(p)}, {p for p in silent if mine(p) or p == ("", "?")}
        if not which and not silent - {("", "?")}:
            raise Fail(404, f"node {nid} is not running for that user")
        if len(which) > 1:                            # never a guess at which lab's device stops
            raise Fail(409, f"device {nid} runs in {len(which)} of that user's labs: stop it from its lab")
    by_lab = {}
    for lab_id, nid in which:
        by_lab.setdefault(lab_id, []).append(int(nid))
    stopped, left = [], []
    for lab_id, ids in sorted(by_lab.items()):
        ids.sort()
        got = stop_as(lab_id, ids, by, tenant)
        stopped += got
        left += [(lab_id, n) for n in ids if n not in got]
    left += [(lab_id, int(n) if n.isdigit() else n) for lab_id, n in silent]
    return {"stopped": sorted(stopped), "left": sorted(left, key=str)}     # left: asked or out of reach, still not stopped (C15)


KSM_PREF = DATA + "/ksm.json"


def ksm_apply(on, remember=False):
    """Memory merging between identical devices. Measured on server-1: 4 vIOS-L2 share ~1 GB of 2.6 GB for 0.3 % CPU.
    ksmtuned switches KSM off whenever memory is plentiful, so twinax owns the setting: on = ksmtuned stopped, run=1."""
    if remember:
        durable.write(KSM_PREF, json.dumps({"enabled": on}))
    run("systemctl", "disable", "--now", "ksmtuned", check=False) if on else run("systemctl", "enable", "--now", "ksmtuned", check=False)
    with open("/sys/kernel/mm/ksm/run", "w") as f:
        f.write("1" if on else "0")
    return {"enabled": on}


def ksm_startup():
    """At service start: KSM on unless an admin turned it off (default on)."""
    try:
        on = _json(KSM_PREF).get("enabled", True)
    except (OSError, ValueError):
        on = True
    try:
        ksm_apply(on)
    except OSError as e:
        print("KSM not applied:", e)


def server_error(e):
    """An unexpected failure: the whole exception goes to the service's journal under a short id; the reply carries only
    the id (audit R-12 / F-P23: replies held the exception's text: paths, names, internal state)."""
    import logging, secrets as _s
    eid = _s.token_hex(4)
    logging.getLogger("twinax").error("error %s: %s: %s", eid, type(e).__name__, e, exc_info=(type(e), e, e.__traceback__))
    return f"Something went wrong on the server (error {eid}). The server's journal has the details."


def need_admin(user):
    if user.get("role") != "admin":
        raise Fail(403, "admin only")
    user["admin_call"] = True                    # handle_one writes the change's journal line (B2-05)


# ---------------------------------------------------------------- host / running nodes
_labids = {"at": 0, "map": {}, "all": {}}        # "all": {id: every file with it}, two for a lab file copied by hand


lab_id_of = labstore.id_of


def lab_paths(want=None):
    """{lab id: lab file}; rescanned every 30 s, or at once when asked about an id it does not know yet. A file whose id
    cannot be read this time (a lab file rewritten in place, audit M-36 / L-12) keeps the id it had at the last scan: a lab
    missing from one walk would be "gone" to the members."""
    if time.time() - _labids["at"] > 30 or (want and any(w not in _labids["map"] for w in want)):
        import labconvert
        labconvert.sweep(LABS, os.path.join(DATA, "labs-unl"))        # a `.unl` put there since the last look
        m, every, before = {}, {}, {p: i for i, p in _labids["map"].items()}
        for root, _, files in os.walk(LABS):
            for f in files:
                if labpath.is_lab(f):
                    rel = os.path.join(root, f)[len(LABS):]
                    try:
                        i = lab_id_of(os.path.join(root, f))
                    except OSError:
                        i = None
                    i = i or before.get(rel)
                    if i:
                        m[i] = rel
                        every.setdefault(i, []).append(rel)
        _labids.update(at=time.time(), map=m, all=every)
    return _labids["map"]


_cpu = {"t": None, "pct": 0.0}


def cpu_percent():
    v = list(map(int, _text("/proc/stat").split("\n", 1)[0].split()[1:8]))
    idle, total = v[3] + v[4], sum(v)
    if _cpu["t"] and total > _cpu["t"][1]:
        _cpu["pct"] = round(100 * (1 - (idle - _cpu["t"][0]) / (total - _cpu["t"][1])), 1)
    _cpu["t"] = (idle, total)
    return _cpu["pct"]


def host_status():
    mem = dict(l.split(":") for l in _text("/proc/meminfo").splitlines())
    kb = lambda k: int(mem[k].split()[0])
    def ksm(k):                                         # a kernel built without page sharing has no such files: 0, not an error
        try:
            return int(_text(f"/sys/kernel/mm/ksm/{k}"))
        except (OSError, ValueError):
            return 0
    # the disk the labs are on (then twinax's data, then the system's): the old platform's folder was measured, and the
    # whole status failed on a server that has no such folder (audit 12-08, M24)
    du = shutil.disk_usage(next((d for d in (LABS, DATA) if d and os.path.isdir(d)), "/"))
    running = []                                        # every device runs through an agent: pooled_status adds their rows
    counts = {k: 0 for k in ("iol", "dynamips", "qemu", "docker", "vpcs")}
    wall = wall_here()
    import deps
    return {"missing": bool(deps.note()), "wall": wall, "wall_note": reserve.note(wall, reserve.largest(running)), "twinax": VERSION, "platform": "standalone",
            "cpus": os.cpu_count(),
            "load": [round(x, 2) for x in os.getloadavg()],
            "mem_total_mb": kb("MemTotal") // 1024, "mem_used_mb": (kb("MemTotal") - kb("MemAvailable")) // 1024,
            "disk_total_gb": du.total >> 30, "disk_used_gb": du.used >> 30, "cpu_pct": cpu_percent(), "counts": counts,
            "swap_total_mb": kb("SwapTotal") // 1024, "swap_used_mb": (kb("SwapTotal") - kb("SwapFree")) // 1024,
            "ksm": {"enabled": ksm("run") == 1, "saved_mb": ksm("pages_sharing") * 4096 >> 20},
            "running": sorted(running, key=lambda r: (r["tenant"], r["node"])), "natcloud": nat_view()}


def wall_here():
    """This server's memory wall for labs, from the kernel. Never raises."""
    try:
        return reserve.wall_state()
    except Exception:
        return None


def release_news():
    """For an admin's Labs page: the newer release the daily look found (l6g_update.news), or None. Never fails the status
    answer: the update module is a feature module, and its record may be unreadable."""
    upd = sys.modules.get("l6g_update")
    try:
        return upd.news() if upd else None
    except Exception:
        logging.exception("the release news was not read")
        return None


def own_rows(status, user):
    """The running rows a folder-locked account may see: only labs inside its lock (each row names its lab's full path:
    another person's folder, lab and device names, review ar20 item 2). Fails closed: no rows when the rules cannot be read."""
    try:
        import policy
        shown = policy.listing_filter(user.get("username", ""), user.get("folder") or "/")
    except Exception:
        shown = lambda p, is_lab: False
    if shown is None:
        return status
    return {**status, "running": [r for r in status.get("running") or [] if shown(str(r.get("lab") or ""), True)]}


def pooled_status():
    """host_status() with the cluster's pooled totals when satellites are paired (cached reports only, no network)."""
    base, cl = host_status(), sys.modules.get("cluster")
    ctl = getattr(cl, "CTL", None)
    if ctl is None:
        return base
    import statuspool

    pods = {}                                       # one read of the pods table and the share map for every row
    names = {}                                      # user number -> account name, read once

    def owner(t):
        if not names:
            import accounts
            names.update({None: None, **{u.get("pod"): n for n, u in accounts.users().items() if u.get("pod") not in (None, -1)}})
        return names.get(t)

    def describe(lab, node):
        p = lab_paths({lab}).get(lab, lab)
        a = lab_nodes(p).get(str(node)) or {}
        t = tenant_of(lab, node, pods=pods)
        return {"lab": p, "name": a.get("name"), "type": a.get("type"), "template": a.get("template"), "ram_mb": int(a.get("ram") or 0) or None,
                "tenant": t, "owner": owner(t), "port": console_port_of(lab, node, t) if t is not None else None}
    return statuspool.pooled(base, ctl.store.all(), ctl.reports, socket.gethostname(), describe)


# ---------------------------------------------------------------- lab timer
def timer_view(lab_id):
    t = timers.get(str(lab_id))
    return {"ends": int(t["ends"]), "remaining_s": max(0, int(t["ends"] - time.time())), "minutes": t["minutes"]} if t else None


FROZEN = [False]                                         # a restore put its state.json in place: kept until the restart


def save_state():
    if FROZEN[0]:
        return
    with open(STATE + ".tmp", "w") as f:
        json.dump({"timers": timers, "settings": settings, "tokens": tokens}, f)
    os.replace(STATE + ".tmp", STATE)


def timer_set(user, body):
    """The lab's own countdown, the same for everyone in it (final audit F-02, B-20: it was one per account, so a teacher's
    next lab took the timer of the one before, and the students saw none)."""
    lab = need_lab(user)
    lab_id = labstore.id_of(LABS + lab)
    if not lab_id:
        raise Fail(404, f"lab {lab} not found")
    minutes = num(body, "minutes", 0, 7 * 24 * 60)
    with lock:
        t = timers.get(lab_id)
        if t and t.get("user") != user["username"] and user.get("role") != "admin":      # an exam's time is not the student's to change
            raise Fail(403, f"{t.get('user')} set this lab's timer: only {t.get('user')} or an administrator can change it")
        if minutes:
            timers[lab_id] = {"ends": time.time() + minutes * 60, "lab": lab, "user": user["username"], "tenant": str(user["tenant"]), "minutes": minutes}
        else:
            timers.pop(lab_id, None)
        save_state()
    return timer_view(lab_id)


def timers_saved(saved):
    """The timers of the state file by lab id; an older version kept them by account."""
    out = {}
    for k, t in (saved or {}).items():
        t = {"tenant": k, **t, "lab": labpath.address(t.get("lab"))}
        if k.isdigit():
            try:
                k = labstore.id_of(LABS + t["lab"]) or k
            except OSError:
                pass                                     # its lab is gone: it runs out with nothing to stop
        out[k] = t
    return out


def timer_loop():
    while True:
        time.sleep(5)
        for tick in TICKS:
            try:
                tick()
            except Exception as e:
                print("tick failed:", type(e).__name__, e, flush=True)
        # each step below in its own try: one that raises must never end this loop (the ticks above, the sessions'
        # flush among them, run from here; integration review 12-06, item 4)
        for p, f in list(forwards.items()):
            if time.time() - f["last"] > 7200:
                try:
                    web_close(p)
                except Exception as e:
                    print("web close failed:", type(e).__name__, e, flush=True)
        try:
            timers_due()
        except Exception as e:
            print("lab timers failed:", type(e).__name__, e, flush=True)


_ENDING = set()        # labs whose timer ran out and is being carried out now (memory only: a restart does it again)


def _spawn(fn, name):
    threading.Thread(target=fn, daemon=True, name=name).start()


def timers_due(spawn=_spawn):
    """Every lab timer that ran out: its lab's configs saved, then its devices stopped, then the timer is gone. Each in a
    thread of its own: a save waits on every device's console (minutes on a big lab still booting) and must never hold
    the 5 s loop, another lab's timer or the other ticks (second review 12-06, item 7)."""
    for key, t in list(timers.items()):
        if time.time() < t["ends"] or key in _ENDING:
            continue
        _ENDING.add(key)

        def end(key=key, t=t):
            tenant = t.get("tenant", key)
            try:
                try:
                    t["lab"] = lab_paths([key]).get(key) or t["lab"]     # the lab may have been renamed or moved since
                except Exception as e:
                    print("lab timer: labs not listed:", type(e).__name__, e, flush=True)
                timer_save(tenant, t)       # save what can be saved, then stop every node of the lab
                if timers.get(key) is not t:
                    return                  # the user set a new timer or cancelled it during the save: no stop (review 3, 5)
                timer_stop(tenant, t)
            finally:                        # a timer that ran out is done, whatever its save or stop said
                try:
                    with lock:
                        if timers.get(key) is t:
                            timers.pop(key, None)
                        save_state()
                except Exception as e:      # a full disk: said, and this lab's next timer still runs (review 3, 2)
                    print("lab timer: state not saved:", type(e).__name__, e, flush=True)
                finally:
                    _ENDING.discard(key)
        try:
            spawn(end, f"lab-timer-{key[:8]}")
        except Exception:
            _ENDING.discard(key)         # no thread to be had: asked again at the next pass
            raise


def fix_permissions():
    """twinax keeps its own images readable by the service that runs them (root): there is nothing to repair (the
    old platform's repair went with it, Part 8; integration review 12-06, item 5)."""
    return "nothing to fix: twinax's images are kept readable by the service itself"


def timer_save(tenant, t):
    """The lab timer ran out: the running configs are kept as the lab's saved configs by twinax's own exporter
    (integration review 12-06, item 4). What it did is said in the lab's activity (audit 12-08, M29: on a
    locked lab the save was refused and nothing was said; a lock keeps the lab file as it is, so the configs are not
    written, and that is said before the stop). Never raises: the timer loop goes on."""
    said = {"op": "timer", "saved": 0}
    try:
        import cfgrunner, policy
        if t.get("user") and policy.role_of(t["user"]) == "user":       # as the export itself (D2-08; readers 12-15, P3)
            raise Fail(403, "the account that set it may not change labs")
        out = cfgrunner.RUNNER.export(t["lab"], None, int(tenant), t.get("user") or "timer")
        for r in out.get("results", []):
            if r.get("result") == "exported":
                said["saved"] += 1
            elif r.get("result") not in ("no_method", "not_running"):
                said["missed"] = said.get("missed", 0) + 1
                print(f"lab timer: export node {r.get('node')}: {r.get('result')} {r.get('reason') or ''}", flush=True)
    except Exception as e:
        said["reason"] = str(getattr(e, "msg", "") or e)[:200]
        print("lab timer: export failed:", type(e).__name__, e, flush=True)
    try:
        import engine
        engine.get(LABS + t["lab"]).emit(said, t.get("user") or "timer")
    except Exception as e:
        print("lab timer: not said in the lab:", type(e).__name__, e, flush=True)


def timer_stop(tenant, t):
    """The lab timer ran out: every node of its lab gets the engine's stop (review of deploy 1,
    item 5c). Never raises: the timer loop goes on."""
    try:
        lab_id = labstore.id_of(LABS + t["lab"])
        nodes = list(lab_nodes(t["lab"]))
        if lab_id and nodes:
            stop_as(lab_id, nodes, t.get("user") or "timer", tenant, timeout=300)
    except Exception as e:
        print("lab timer: stop failed:", type(e).__name__, e, flush=True)


# ---------------------------------------------------------------- HTTP
SENT = object()


class Accepted:
    """A route's answer for something taken and carried out afterwards (the engine API's verbs): HTTP 202 with this data."""
    def __init__(self, data):
        self.data = data
CHANGES_LAB = {"/link/hot", "/topology/import", "/configs/restore", "/configs/upload", "/configs/delete", "/configs/save", "/groups",
               "/configsets/save", "/configsets/apply", "/configsets/rename", "/configsets/delete",
               "/schedule", "/schedule/delete", "/workbook", "/git/restore", "/git/remote", "/git/auto", "/lab/reset", "/web/node",
               # a lab's device sign-ins and auto-push, typing a saved config into a device, a commit of the lab (agy 17)
               "/configs/autopush", "/configs/push", "/git/commit"}
# of those, the ones about another lab than the open one: judged on that lab's own list (topology_import asks policy.decide
# for the lab it makes or replaces), never on the open lab's (review of step 2, item 3: an import from a lab one may only run)
ABOUT_ANOTHER_LAB = {"/topology/import"}
IMPORT_MAX = 256 << 20           # a lab file of 200 MB (labs.r_import's limit) inside its JSON


def open_lab_gate(method, path, user):
    """Rights per lab: a route that changes the open lab, refused when this account may only look at it or run it."""
    if method == "POST" and path in CHANGES_LAB and path not in ABOUT_ANOTHER_LAB and user.get("lab_level"):
        raise Fail(403, user["lab_say"])


# of those, the ones that write the open lab's own file: refused on a locked lab, as the canvas refuses its edits (full
# review 12-06, D14); config sets, schedules, the workbook and runs stay allowed (a locked lab still runs)
# (review D6: restoring saved configs, applying a config set and a cable rewired live write it too; a save point's
# restore asks lab_lock_gate itself)
LOCK_REFUSED = {"/groups", "/git/restore", "/configs/restore", "/configsets/apply", "/day0/apply", "/link/hot"}
PIECES = ("/store/upload/chunk", "/movein/upload", "/l6g/update/upload")      # one piece of a big file (thousands a file)
SEEN = {}            # client address -> last time it made an authenticated request
EXTRA_ROUTES = {}    # (method, path) -> handler(ctx); filled by the feature modules (web, store, auto)
PATTERN_ROUTES = []           # [(method, compiled regex over the path, handler)]: tried after EXTRA_ROUTES; the handler's Ctx has .m = the match
TICKS = []           # callables run every 5 s by the background loop


class Ctx:
    def __init__(self, user, cookie, q, body, handler):
        self.user, self.cookie, self.q, self.body, self.handler = user, cookie, q, body, handler


class Server(ThreadingHTTPServer):
    request_queue_size = 128
    daemon_threads = True


class H(BaseHTTPRequestHandler):
    rbufsize = 0          # unbuffered: a WebSocket's first frames arrive right behind its upgrade request
    protocol_version = "HTTP/1.0"      # one request per connection: no stale keep-alive behind Apache

    def drop_body(self, n):
        """A body too large to take, read and dropped (1 GB and a minute at most): closed on instead, the sender's own write
        failed and it never saw the sentence."""
        self.close_connection = True
        end, left, was = time.monotonic() + 60, min(n, 1 << 30), self.connection.gettimeout()
        self.connection.settimeout(5)
        try:
            while left > 0 and time.monotonic() < end and (got := self.rfile.read(min(left, 1 << 20))):
                left -= len(got)
        except OSError:
            pass
        finally:
            self.connection.settimeout(was)

    def read_body(self, n):
        # rfile is unbuffered (rbufsize = 0), so one read() returns only what has arrived: read until all n bytes are in.
        # A body that stops coming ends its request: the web front lifts its own read limit for these routes (a WebSocket
        # stays open while quiet), so a body keeps one here (review 12-05)
        parts, left = [], n
        was = self.connection.gettimeout()
        self.connection.settimeout(READ_S)
        try:
            while left > 0:
                chunk = self.rfile.read(left)
                if not chunk:
                    raise Fail(400, "request body ended early")
                parts.append(chunk); left -= len(chunk)
        except socket.timeout:
            self.close_connection = True
            raise Fail(408, "request body stalled")
        finally:
            self.connection.settimeout(was)
        return b"".join(parts)

    def log_message(self, *a):
        pass

    def reply(self, code, obj=None, raw=None, ctype="application/json", extra=None):
        data = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def reply_file(self, path, ctype, name):
        """A file of any size, in pieces (a capture of some GB was read whole into memory, B-21). One still growing is sent
        as long as it is now."""
        with open(path, "rb") as f:
            left = os.fstat(f.fileno()).st_size
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(left))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.end_headers()
            while left > 0:
                piece = f.read(min(left, 1 << 20))
                if not piece:
                    self.close_connection = True         # cut shorter meanwhile: the length was promised
                    break
                self.wfile.write(piece)
                left -= len(piece)

    def send_response(self, code, message=None):
        self.said = code                                  # for the journal line of an administrator's change
        super().send_response(code, message)

    def handle_one(self, method):
        user, path, self.said = None, "", None            # one connection carries many requests
        try:
            url = urllib.parse.urlparse(self.path)
            path, q = url.path.rstrip("/"), dict(urllib.parse.parse_qsl(url.query))
            cookie = self.headers.get("Cookie", "")
            auth = self.headers.get("Authorization", "")
            bearer = auth[7:].strip() if auth.startswith("Bearer ") else None
            if bearer:
                cookie = cookie_for_token(bearer)
            body = {}
            if path == "/l6g/capture/stream" and method == "GET":    # a desktop helper's Wireshark: its one-time ticket is the sign-in
                import l6g_routes
                l6g_routes.capture_stream(self, q)
                return
            if path == "/firstrun" and method == "GET":    # the sign-in page asks before anyone is signed in
                said = _accounts_said[0] if not ACCOUNTS_READY[0] else None    # a store not ready yet is said here (D5)
                self.reply(200, {"status": "success", "data": {**(firstrun() or {}),
                                 **({"accounts": "The accounts are not ready yet: sign-in works again in a moment."
                                     if not _accounts_lost[0] else ACCOUNTS_LOST} if said else {})}})
                return
            if path.startswith("/eve/"):
                if not bearer:
                    raise Fail(401, "the /eve passthrough needs an API token (Authorization: Bearer ...)")
                try:                                     # the remembered session may have ended (a logout, a new password):
                    whoami(cookie)                       # a fresh one, once, as the /api routes do (Antigravity 18)
                except Fail:
                    if not _token_cookie.pop(hashlib.sha256(bearer.encode()).hexdigest(), None):
                        raise
                    cookie = cookie_for_token(bearer)
                self.eve_passthrough(method, eve_path(url), cookie)      # /api/twinax/eve/... too (D17)
                return
            if method == "POST" or (method == "PUT" and path.startswith("/v1/")):     # the engine API's PUT verbs carry JSON too
                if not bearer and self.headers.get("X-Requested-With") not in REQ_MARKS:   # blocks cross-site form posts
                    raise Fail(403, "missing X-Requested-With header")
                n = int(self.headers.get("Content-Length") or 0)
                if n > (IMPORT_MAX if path == "/topology/import" else 16 << 20):    # JSON bodies stay small; uploads use the chunked PUT route
                    self.drop_body(n)
                    raise Fail(413, "request too large")
                try:
                    body = json.loads(self.read_body(n) or b"{}") if n else {}
                except (ValueError, RecursionError):       # not JSON (or nested past the parser): the caller's mistake, not a 500
                    raise Fail(400, "the request body is not valid JSON")
            try:
                user = whoami(cookie)
            except Fail:
                if not bearer or not _token_cookie.pop(hashlib.sha256(bearer.encode()).hexdigest(), None):
                    raise
                cookie = cookie_for_token(bearer)         # the remembered session ended meanwhile (a logout): a fresh one, once
                user = whoami(cookie)
            try:
                import policy
                user["role"] = policy.role_of(user["username"])     # the policy decides the role
            except ImportError:
                pass
            firstrun_gate(user, method, path)
            if method == "POST" and user["role"] == "user" and path in CHANGES_LAB:
                raise Fail(403, "your role can run labs but not change them")
            if method == "PUT" and path == "/store/upload/chunk":
                if not bearer and self.headers.get("X-Requested-With") not in REQ_MARKS:
                    raise Fail(403, "missing X-Requested-With header")
                n = int(self.headers.get("Content-Length") or 0)
                if n < 1 or n > 32 * 1024 * 1024:
                    raise Fail(400, "chunk must be 1 to 32 MiB")
                body = self.read_body(n)
            client = client_ip(self.headers)
            if client:
                SEEN[client] = time.time()
            # API clients name the lab in the request, the app in a header: the lab its page shows. The account's open lab is
            # the one opened last, in any tab (12-10: a Restore or Reset in one tab reached the lab of another)
            chosen = q.get("lab") or (body.get("lab") if isinstance(body, dict) else None) \
                or urllib.parse.unquote(self.headers.get("X-Twinax-Lab") or "")
            if chosen:
                chosen = labpath.address(str(chosen))
                if not re.fullmatch(r"(/[^/\\\0]+)+\.yaml", chosen) or ".." in chosen.split("/"):
                    raise Fail(400, "lab must look like /folder/name.yaml")
                user["lab"] = chosen
            if user.get("lab"):
                user["lab"] = labpath.address(user["lab"])    # the locks below look at a file: never at a name that is not there
            if user.get("lab"):                           # the folder lock holds on twinax's routes too (audit M-14)
                try:
                    import policy
                    ok, why = policy.folder_ok(user.get("username", ""), user.get("folder") or "/", user["lab"])
                except ImportError:
                    ok, policy = True, None
                if not ok:                                # no lab for this request: a route that uses one says why (need_lab),
                    user["lab"], user["lab_refused"] = None, why   # a route that does not (status, settings) still works
                else:                                     # rights per lab: what this account may do in it (None: as its role allows)
                    lv = policy.lab_level(user.get("username", ""), user["lab"]) if hasattr(policy, "lab_level") else None
                    if lv in ("view", "run"):
                        user["lab_level"], user["lab_say"] = lv, policy.SAY[lv]
                        if lv == "view" and method != "GET":
                            user["lab_look_only"] = True   # need_lab refuses it: a route that acts on the lab, never one that does not
            open_lab_gate(method, path, user)
            if method == "POST" and path in LOCK_REFUSED and user.get("lab"):
                lab_lock_gate(LABS + user["lab"])
            r = self.route(method, path, q, body, user, cookie)
            if isinstance(r, Accepted):
                self.reply(202, {"status": "success", "data": r.data})
            elif r is not SENT:               # SENT = the route already wrote its own response (download, stream)
                self.reply(200, {"status": "success", "data": r})
        except Fail as e:
            self.reply(e.code, {"status": "fail", "message": e.msg})
        except labstore.LabFormatError as e:                               # a damaged lab file: what is wrong with it, for its owner
            self.reply(409, {"status": "fail", "message": f"This lab's file cannot be read: {str(e).removeprefix(LABS)}"})
        except Exception as e:                                             # never leak a traceback to the browser
            self.reply(500, {"status": "fail", "message": server_error(e)})
        finally:
            if method != "GET" and user and user.get("admin_call") and not path.endswith(PIECES):   # a piece is no change yet
                # as the compatible API says its own (audit 12-13, B2-05; Duet's round 3: these routes said nothing)
                print(f"admin {user.get('username')!r} from {client_ip(self.headers) or self.client_address[0]}: "
                      f"{method} /api/twinax{path} -> {self.said}", flush=True)

    def route(self, m, path, q, body, user, cookie):
        if (m, path) == ("GET", "/status"):
            return {**own_rows(pooled_status(), user), "user":{k: user.get(k) for k in ("username", "role", "tenant", "lab")},
                    **({"release": release_news()} if user.get("role") == "admin" else {})}
        if (m, path) == ("GET", "/lab"):
            return lab_view(user, cookie)
        if (m, path) == ("GET", "/lab/version"):      # changes whenever anyone saves the lab; the canvas polls it
            try:
                st = os.stat(LABS + need_lab(user))
            except OSError:
                raise Fail(404, "lab not found")
            return {"version": f"{st.st_mtime_ns}-{st.st_size}"}
        if (m, path) == ("POST", "/link/quality"):
            node, ifid, dev = live_link(user, cookie, body)
            devs = quality_devs(dev, body.get("scope"), user)
            link_quality(user, devs, body)
            return {"applied_to": devs, "quality": read_quality(dev) if exists(dev) else {k: num(body, k, 0, 1e9) for k in read_quality(dev)}}
        if (m, path) == ("POST", "/link/state"):
            node, ifid, dev = live_link(user, cookie, body)
            import engine, enginev1
            lab, up = engine.get(LABS + need_lab(user)), bool(body.get("up"))
            # on another machine: its cable's own stop, which that machine's agent applies; let go from this end too
            if not exists(dev) or (up and enginev1.port_stopped(lab, node, ifid)):
                enginev1.set_port(lab, user, node, ifid, stopped=not up)
            if not exists(dev):
                return {"dev": dev, "up": up}
            run("ip", "link", "set", "dev", dev, "up" if body.get("up") else "down")
            return {"dev": dev, "up": is_up(dev)}
        if (m, path) == ("POST", "/link/hot"):
            return hotlink(user, cookie, body)
        if (m, path) == ("GET", "/capture"):
            return capture_list(user)
        if (m, path) == ("GET", "/capture/disk"):
            return capture_disk(user)
        if (m, path) == ("POST", "/capture/start"):
            return capture_start(user, cookie, body)
        if (m, path) == ("POST", "/capture/stop"):
            _cap_mine(user, str(body.get("id")))
            return capture_stop(str(body.get("id")), delete=bool(body.get("delete")))
        if (m, path) == ("GET", "/capture/download"):
            _cap_found()
            c = _cap_mine(user, q.get("id", ""))
            if not os.path.exists(c["file"]):
                raise Fail(404, "no such capture")
            self.reply_file(c["file"], "application/vnd.tcpdump.pcap", f"{q['id']}.pcap")
            return SENT
        if (m, path) == ("GET", "/capture/live"):
            capture_live(self, user, cookie, q)
            return SENT
        if (m, path) == ("DELETE", "/capture/live"):
            return capture_live_end(q)
        if (m, path) == ("GET", "/configs"):
            return configs_list(user, cookie)
        if (m, path) == ("POST", "/configs/save"):
            return configs_save(user, cookie, body)
        if (m, path) == ("POST", "/configs/restore"):
            return configs_restore(user, cookie, body)
        if (m, path) == ("POST", "/configs/delete"):
            p = set_path(need_lab(user), cookie, body.get("name"))
            if os.path.exists(p):
                os.remove(p)
            return {"deleted": body.get("name")}
        if (m, path) == ("GET", "/configs/download"):
            p = set_path(need_lab(user), cookie, q.get("name"))
            if not os.path.exists(p):
                raise Fail(404, "no such config set")
            self.reply(200, raw=_bytes(p), extra={"Content-Disposition": f'attachment; filename="{q["name"]}.json"'})
            return SENT
        if (m, path) == ("POST", "/configs/upload"):
            p = set_path(need_lab(user), cookie, body.get("name"))
            nodes = body.get("nodes")
            if not isinstance(nodes, dict) or not all(isinstance(v, dict) and isinstance(v.get("data"), str) for v in nodes.values()):
                raise Fail(400, "nodes must be {node_id: {name, data}}")
            _dump({"name": body["name"], "lab": user["lab"], "created": int(time.time()), "by": user["username"], "nodes": nodes, "twinax_configset": 1}, p)
            return {"name": body["name"], "nodes": len(nodes)}
        if (m, path) == ("POST", "/admin/natcloud"):
            need_admin(user)
            return nat_set(body.get("enable"), body.get("block_lan", True))
        if (m, path) == ("POST", "/admin/stop"):
            need_admin(user)
            return admin_stop(body, user.get("username") or "admin")
        if (m, path) == ("GET", "/node/ready"):
            return node_ready(user, cookie, q)
        if (m, path) == ("POST", "/node/exec"):
            return node_exec(user, cookie, body)
        if (m, path) == ("POST", "/lab/check"):
            return lab_check(user, cookie, body)
        if (m, path) == ("POST", "/lab/reset"):
            return lab_reset(user, cookie, body)
        if (m, path) == ("GET", "/topology/export"):
            return topology_export(user, cookie)
        if (m, path) == ("POST", "/topology/import"):
            return topology_import(user, cookie, body)
        if (m, path) == ("GET", "/web"):
            return web_list(self)
        if (m, path) == ("POST", "/web/open"):
            return web_open(self, user, cookie, body)
        if (m, path) == ("POST", "/web/close"):
            return web_close(body.get("port", 0))
        if (m, path) == ("GET", "/images"):
            return images_installed()
        if (m, path) == ("GET", "/store/jobs"):
            return store_jobs()
        if (m, path) == ("POST", "/images/delete"):
            need_admin(user)
            return image_delete(body)
        if (m, path) == ("POST", "/admin/ksm"):
            need_admin(user)
            return ksm_apply(bool(body.get("enable")), remember=True)
        if (m, path) == ("GET", "/token"):
            import accounts
            return accounts.tokens_of(user["username"])
        if (m, path) == ("POST", "/token"):
            import accounts
            name = str(body.get("name") or "token")[:40]
            tok = accounts.token_new(user["username"], name)
            return {"name": name, "token": tok, "note": "shown once; send it as  Authorization: Bearer <token>"}
        if (m, path) == ("POST", "/token/revoke"):
            import accounts
            tid = str(body.get("id") or "")             # one token of a name that several share (else every one of that name)
            gone = accounts.token_revoke(user["username"], body.get("name"), tid) or []
            with lock:                                  # also in the copy kept for a step back to the previous version
                for h in gone:                          # a token made since the switch: its cached session ends now (D15)
                    _token_cookie.pop(h, None)
                for h in [h for h, t in tokens.items() if t["user"] == user["username"] and t["name"] == body.get("name") and h.startswith(tid)]:
                    del tokens[h]
                    _token_cookie.pop(h, None)
                save_state()
            return {"revoked": body.get("name")}
        if (m, path) == ("POST", "/timer"):
            return timer_set(user, body)
        if (m, path) == ("POST", "/admin/fixpermissions"):
            need_admin(user)
            return {"message": fix_permissions()}
        extra = EXTRA_ROUTES.get((m, path))
        if extra:
            return extra(Ctx(user, cookie, q, body, self))
        for method, rx, fn in PATTERN_ROUTES:          # routes with ids in the path (the engine API, /v1/...)
            if method == m:
                hit = rx.fullmatch(path)
                if hit:
                    c = Ctx(user, cookie, q, body, self)
                    c.m = hit
                    return fn(c)
        raise Fail(404, "unknown endpoint")

    def eve_passthrough(self, method, path, cookie):
        """/eve/<anything> -> the EVE-compatible API as the token's user, so scripts need no cookie handling."""
        import labs
        gone = labs.deleted_lab(method, path)
        import eveapi
        n = int(self.headers.get("Content-Length") or 0)
        if n > 200 * 1024 * 1024:
            self.drop_body(n)
            raise Fail(413, "request too large")
        url = urllib.parse.urlsplit(path)
        r = eveapi.handle(eveapi.Request(method, url.path, dict(urllib.parse.parse_qsl(url.query)),
                                         {"cookie": cookie, "content-type": self.headers.get("Content-Type") or "application/json",
                                          "host": self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or ""},
                                         self.read_body(n) if n else b"", client_ip(self.headers) or self.client_address[0]), eveapi.default())
        self.reply(r.status, raw=r.body, ctype=dict(r.headers).get("Content-Type", "application/json"))
        if gone and not os.path.isfile(gone[0]):         # a delete twinax carried is a delete twinax knows of: the members let go of
            try:                                         # the lab's devices and disks now, not after the 10 min kept for a lab
                _labids["at"] = 0                        # that merely stopped being listed (its folders were "left" for that long).
                if gone[1] not in lab_paths():           # Never when another file still carries that id (a lab imported twice
                    labs.forget_lab(gone[1])             # keeps its id): that lab lives, and its devices are its own
            except Exception:
                import logging
                logging.getLogger("engine").exception("lab %s was deleted through twinax, the members were not told", gone[1])

    def do_PUT(self):
        self.handle_one("PUT")

    def do_DELETE(self):
        self.handle_one("DELETE")

    def do_GET(self):
        self.handle_one("GET")

    def do_POST(self):
        self.handle_one("POST")


def put_back_labs():
    """A cut restore's lab tree put back before anything makes an empty one in its place (labswap; review D1)."""
    import labswap
    return labswap.put_back(LABS, say=lambda t: print(t, flush=True))


def set_aside_lab_ids():
    """The ids of the labs a restore set aside (`<labs>.restore-old`): their devices' disks on the members are not swept
    while they are there (review D20: a restore of an older backup made the labs made since "gone", and ten minutes later
    the members wiped their disks; the safety backup holds their lab files, not their disks). Read again every 30 s."""
    import labswap
    old = labswap.old_of(LABS)
    if time.time() - _aside["at"] > 30:
        ids = set()
        for root, _, files in os.walk(old):
            for f in files:
                if labpath.names_lab(f):                        # a tree set aside before labs were YAML holds the older files
                    try:
                        i = lab_id_of(os.path.join(root, f))
                    except (OSError, ValueError):
                        i = None
                    if i:
                        ids.add(i)
        import labconvert
        for p in labconvert.left():                # a lab that could not become YAML is still a lab, with its disks
            try:
                ids.add(labstore.id_of(p))
            except (OSError, ValueError):
                pass
        ids.discard(None)
        _aside.update(at=time.time(), ids=ids)
    return set(_aside["ids"])


_aside = {"at": 0.0, "ids": set()}


def make_folders():
    """The labs folder: Home, New lab, a restore and the off-server copy all need it (full review 12-06, D1). Never
    changes one that is there; a cut restore's tree is put back first (review D1)."""
    put_back_labs()
    os.makedirs(LABS, exist_ok=True)


def recover():
    """Before any module starts a thread (twinax.py calls it right after importing core; Antigravity 5: the cluster's
    server, its ticker and the type builder started on import, with the old certificates and databases, before a cut
    restore was finished under them): a cut swap put back, a cut restore finished. Both are done once; again is a no-op."""
    make_folders()
    try:                                       # a restore the service was cut in is finished (or found undone) before its
        import backup                          # data is read below and before anything is served (audit 12-08, M102)
        backup.resume()
    except Exception:
        logging.exception("a cut restore could not be looked at")
    import labconvert                          # labs in the older format (the first start after the update, a restored
    labconvert.sweep(LABS, os.path.join(DATA, "labs-unl"))    # backup) become twinax's own before anything reads one


SETTINGS_READ = [False]


def nat_word():
    """The NAT switch as each member is told it at its heartbeat (re-audit 12-14, E2-01: none was, and a member makes NAT
    on use). None until this start has read its settings: a default said for a moment would cut NAT that runs."""
    return {"on": bool(settings.get("natcloud")), "block_lan": bool(settings.get("nat_block_lan", True))} if SETTINGS_READ[0] else None


def nat_at_start():
    if settings.get("natcloud"):                 # bring the NAT cloud back after a reboot
        try:
            nat_set(True, settings.get("nat_block_lan", True))
        except Exception as e:
            print("natcloud restore failed:", e, flush=True)
        return
    try:                                         # off (the default): this machine's device starts make no NAT; its agent read
        cloud = _nat_cloud()                     # a missing switch file as on (audit 12-13, E2-01). Nothing running changes.
        if cloud is not None:
            cloud.tell(False, settings.get("nat_block_lan", True))
    except Exception as e:
        print("natcloud switch not written:", e, flush=True)


def main():
    recover()
    try:
        saved = _json(STATE)
        timers.update(timers_saved(saved.get("timers")))
        settings.update(saved.get("settings", {}))
        tokens.update(saved.get("tokens", {}))
        SETTINGS_READ[0] = True
    except FileNotFoundError:
        SETTINGS_READ[0] = True                         # a new server: its defaults are its settings
    except (OSError, ValueError):
        pass
    os.makedirs(SETDIR, exist_ok=True)
    one_case(SETDIR)
    nat_at_start()
    threading.Thread(target=timer_loop, daemon=True).start()
    import accounts, webfront
    ACCOUNTS_READY[0] = accounts_ready()                # False: the old database is there but cannot be read yet
    TICKS.append(accounts_tick)
    TICKS.append(accounts.flush)                        # sessions renewed since the last write reach the disk
    webfront.start(H, Server)                           # ports 80 and 443: the app, both APIs, the WebSockets (no Apache);
    Server(LISTEN, H).serve_forever()                   # while another web front still holds them, twinax stays behind it

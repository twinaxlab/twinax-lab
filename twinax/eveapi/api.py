"""The EVE-compatible API: every `/api/...` call scripts, modules and libraries written for EVE-NG make, answered by
twinax from its own stores (EVE removal, contract C7). Same addresses, same status codes, same JSON, same words; the
recorded answers in tests/golden/eveapi are the reference.

    handle(Request, Backend) -> Response        no socket, no global state: the web front calls it, so do the tests

What it does natively that patches on the old platform did: roles, folder locks, quotas and account validity are asked
of twinax's policy before every call (never for /api/auth); a pod shared by several accounts is theirs through the
account store; any QEMU node keeps a first MAC it was given; no account is ever removed for being the third one.
"""
import base64, contextlib, datetime, email.parser, email.policy, functools, hashlib, hmac, io, json, os, posixpath, quopri, re, secrets, shutil, threading, time, urllib.parse, zipfile
import labpath
import durable                 # a file written whole or not at all (LF-12)

from . import backend, labdoc
from .labdoc import shown_name
from .messages import msg
from .php import dumps, empty, entities, isset, natural_key, number, text


def locked(doc):
    """The refusal for a change to a locked lab, else None: the app's own routes refused it, this API took it (audit
    12-13, B1-06). Starting, stopping, wiping, deleting the whole lab and unlocking stay allowed, as in the app."""
    import l6f_labmeta
    return answer(400, "fail", l6f_labmeta.LOCKED) if l6f_labmeta.is_locked(doc.root) else None


def name_ok(new, full):
    """`new`: the folder and lab names this call makes ("a/b/l.unl"), each one a person can see and type
    (labdoc.shown_name); `full`: where they land, never inside the Trash (audit 12-13,
    B1-10, B1-13: " ", a tab, ".hid" were taken). Folders already there are not judged: an imported one may be older."""
    parts = [x[:-4] if x.endswith(".unl") else x for x in str(new or "").strip("/").split("/")]
    return str(full or "").strip("/").split("/")[0] != "Trash" and all(map(shown_name, parts))

JSON = "application/json"
IMPORT_BYTES, IMPORT_MEMBERS = 256 << 20, 4096  # the most a lab archive may unpack to, and hold


YAML_LAB = re.compile(r"^(/api/labs/(?!.*\.unl(?:/|$)).+)\.yaml(?=/|$)", re.S)     # twinax's own name of a lab: this API says ".unl"


class Request:
    def __init__(self, method, path, query=None, headers=None, body=b"", client="", host=""):
        self.method, self.path, self.query, self.body, self.client = method.upper(), YAML_LAB.sub(r"\1.unl", path), dict(query or {}), body or b"", client
        self.headers = {str(k).lower(): v for k, v in dict(headers or {}).items()}
        h = str(host or self.headers.get("host") or "")
        self.host = h[:h.index("]") + 1] if h.startswith("[") and "]" in h else h.split(":")[0]     # the server's name, no port


class Response:
    def __init__(self, status, body=b"", ctype=JSON, headers=()):
        self.status, self.body = int(status), body
        self.headers = [("Content-Type", ctype), ("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0"),
                        ("Pragma", "no-cache"), *headers]


def answer(code, status, message, **more):
    return {"code": code, "status": status, "message": message, **more}


def ok(code, number_, **more):
    return answer(code, "success", msg(number_), **more)


def fail(code, number_, status="fail"):
    return answer(code, status, msg(number_) if isinstance(number_, int) and not isinstance(number_, bool) else None)


def done(rc, code=201, number_=60023, **more):
    """A lab edit's answer: saved, or 400 with the edit's own message."""
    return ok(code, number_, **more) if rc == 0 else fail(400, rc)


UNAUTHORIZED = lambda code=412: fail(code, 90001, "unauthorized")


class Call:
    """One request on its way through: who asks, what was sent, the backend."""
    def __init__(self, req, be):
        self.req, self.be, self.user = req, be, None
        self.cookies = []

    def json(self):
        try:
            v = json.loads(self.req.body.decode("utf-8")) if self.req.body else None
        except (ValueError, UnicodeDecodeError):
            v = None
        return v

    def fields(self):
        """A JSON object's members, or an upload's form fields with its file as {"name", "data"} under "file"."""
        ctype = self.req.headers.get("content-type", "")
        if "multipart/form-data" in ctype:
            return multipart(ctype, self.req.body)
        v = self.json()
        return v if isinstance(v, dict) else {}

    def who(self):
        self.user = self.be.accounts.whoami(self.req.headers.get("cookie", ""), self.req.client or None)
        return self.user


def multipart(ctype, body):
    """An upload's form: split on its boundary as bytes, each part's data copied once; only each part's small header goes
    through the email parser. The whole body through it held ~10x an upload (Duet B2:11: 2.5 GB for a 200 MiB import)."""
    out = {}
    head = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n",
                                                                        headersonly=True)
    bnd = head.get_param("boundary")
    if not bnd:
        return out
    delim = b"--" + str(bnd).encode("latin-1")
    pos = body.find(delim)
    while pos != -1:
        start = pos + len(delim)
        if body[start:start + 2] == b"--":                        # the closing delimiter
            break
        end = body.find(b"\r\n" + delim, start)
        if end == -1:                                              # a cut body: its last part is not whole
            break
        split = body.find(b"\r\n\r\n", start, end)
        pos = end + 2
        if split == -1:
            continue
        part = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(body[start:split].lstrip(b"\r\n") + b"\r\n\r\n",
                                                                            headersonly=True)
        name = part.get_param("name", header="content-disposition")
        if name is None:
            continue
        data = body[split + 4:end]
        cte = str(part.get("content-transfer-encoding", "")).strip().lower()
        if cte == "base64":                                        # as get_payload(decode=True) did
            data = base64.b64decode(data)
        elif cte == "quoted-printable":
            data = quopri.decodestring(data)
        if part.get_filename() is not None:
            out["file"] = {"name": part.get_filename(), "data": data}
        else:
            out[name] = data.decode("utf-8", "replace")
    return out


# ---------------------------------------------------------------- sign-in
def cookie_expiry(at):
    return time.strftime("%a, %d-%b-%Y %H:%M:%S UTC", time.gmtime(at))


def login_cookie(token, host, gone=False):
    """The cookie exactly as the old front sent it: scripts and open browsers read this name, path and far-off date.
    `gone`: the same cookie (same domain and path: a browser drops only that one) expired, for a sign-out."""
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    try:
        far = now.replace(year=3600)
    except ValueError:
        far = now.replace(year=3600, day=28)
    # a name or an IPv4 address as the old front sent it; an IPv6 literal ("[fe80::1]") or no name is not a cookie
    # domain a browser takes: left out there, the cookie is the host's own (full review 12-06, D21). Nor is a name of one
    # word ("localhost", "lab-server"): Firefox and Chrome keep it as the host's own, WebKitGTK (the desktop app) drops it
    domain = f"domain={host}; " if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*(?:\.[A-Za-z0-9-]+)*\.[A-Za-z0-9-]*[A-Za-z0-9]", str(host or "")) else ""
    when = cookie_expiry(time.time() - 100) if gone else far.strftime('%a, %d-%b-%Y %H:%M:%S UTC')
    return (f"unetlab_session={'' if gone else token}; {domain}path=/api/; expires={when}; "
            "HttpOnly; HttpOnly; SameSite=Strict")   # never sent with a link from another site: start, stop and wipe are
                                                      # GET addresses of this API (second pass 12-08, P-23; question 17)


# Sign-in failures (audit 12-13, B2-06): 10 for one name from one address, or 50 from one address, within 15 minutes
# close that door for a minute; a success clears its name. Kept in memory (a restart forgets them).
FAILS, FAILS_LOCK = {}, threading.Lock()
FAIL_NAME, FAIL_ADDR, FAIL_WINDOW_S, FAIL_WAIT_S, FAILS_MAX = 10, 50, 900, 60, 10000


def signin_wait(addr, name, now):
    """Seconds this address must still wait before a sign-in as name, or 0."""
    with FAILS_LOCK:
        return max([0] + [int(-((now - e[2]) // 1)) for k in ((addr, name), (addr, None)) for e in [FAILS.get(k)] if e and e[2] > now])


def signin_failed(addr, name, now):
    with FAILS_LOCK:
        if len(FAILS) >= FAILS_MAX:                          # never grows without end: the stale go first, then all
            for k in [k for k, e in FAILS.items() if now - e[1] > FAIL_WINDOW_S and e[2] <= now] or list(FAILS):
                del FAILS[k]
        for k, most in (((addr, name), FAIL_NAME), ((addr, None), FAIL_ADDR)):
            e = FAILS.get(k)
            if not e or now - e[1] > FAIL_WINDOW_S:
                e = FAILS[k] = [0, now, 0]
            e[0] += 1
            if e[0] >= most:
                e[:] = [0, now, now + FAIL_WAIT_S]


_JOURNAL_KEY = secrets.token_bytes(32)     # per start: a hidden name can be matched within one run, never guessed


def signin_said(acc, addr, name, how):
    """One journal line a sign-in (audit 12-13, B2-05): when (journald's stamp), from where, as whom, how it went; never
    the password. A name that is no account's may be a password typed in the wrong field: not written (Duet's
    round 3, B2-N5)."""
    who = repr(name) if acc.user(name) else "name#" + hmac.new(_JOURNAL_KEY, name.encode("utf-8", "replace"), "sha256").hexdigest()[:12]
    print(f"sign-in {how}: {who} from {addr or 'unknown'}", flush=True)


REFUSED_SAY_S, REFUSED_MAX, REFUSED = 60.0, 4096, {}   # address -> [last said, refused since, the last name tried]


def _refused_line(addr, e):
    """-> [(name, how)] to say for what an address's entry holds unsaid (nothing when it holds none)."""
    if not e[1]:
        return []
    return [(e[2], "refused (too many failures)" + (f", {e[1]} times since the last such line, the last as this name" if e[1] > 1 else ""))]


def refused_lines(addr, name, now):
    """A refused sign-in is said at most once a minute per ADDRESS (a flood rotating names is one source), with how many
    were refused since and the last name tried: one line per refused try flooded the journal (Duet B2:5: 29 000 lines in
    a minute). An entry dropped to keep the table small says what it held first: nothing refused goes unrecorded.
    -> [(name, how)] to say now (most often none)."""
    out = []
    with FAILS_LOCK:
        if addr not in REFUSED and len(REFUSED) >= REFUSED_MAX:   # many addresses: the stale ones go (all, if none is)
            for k in [k for k, v in REFUSED.items() if now - v[0] >= REFUSED_SAY_S] or list(REFUSED):
                out += [(k, *x) for x in _refused_line(k, REFUSED.pop(k))]
        e = REFUSED.setdefault(addr, [now - REFUSED_SAY_S, 0, name])
        e[1], e[2] = e[1] + 1, name
        if now - e[0] >= REFUSED_SAY_S:
            out += [(addr, *x) for x in _refused_line(addr, e)]
            e[0], e[1] = now, 0
    return out


def refused_done(addr):
    """A sign-in from `addr` that is not refused: what its refused ones left unsaid is said now. -> [(address, name, how)]"""
    with FAILS_LOCK:
        e = REFUSED.pop(addr, None)
    return [(addr, *x) for x in _refused_line(addr, e)] if e else []


def login(c):
    p = c.json()
    p = p if isinstance(p, dict) else {}
    if not isset(p, "username"):
        return fail(400, 90011)
    if not isset(p, "password"):
        return fail(400, 90012)
    acc = c.be.accounts
    acc.drop_expired_pods()
    addr, name, now = c.req.client or "", text(p["username"])[:64], time.monotonic()
    wait = signin_wait(addr, name.casefold(), now)
    if wait:
        for a, n, how in refused_lines(addr, name, now):
            signin_said(acc, a, n, how)
        return answer(429, "fail", f"Too many failed sign-ins: try again in {wait} seconds.")
    for a, n, how in refused_done(addr):
        signin_said(acc, a, n, how)
    u = acc.verify(text(p["username"]), text(p["password"]))
    if u is None:
        signin_failed(addr, name.casefold(), now)
        signin_said(acc, addr, name, "failed")
        return fail(500, 90014)                 # the old API answered 500 here (its own fault): scripts see the same status
    with FAILS_LOCK:
        FAILS.pop((addr, name.casefold()), None)
    # valid now is enough: its session ends at the account's end anyway (accounts.session_user); a margin of one session
    # refused the account's whole last hour (audit 12-13, B2-13)
    if not acc.account_valid(u["username"]):
        return fail(401, 90018, "unauthorized")
    try:
        acc.ensure_pod(u["username"])
    except acc.AccountError:
        return fail(500, 90022, "error")
    token = acc.session_new(u["username"], c.req.client or None)
    html5 = 1 if p.get("html5", 1) in (1, "1", True, 1.0) else 0
    if u.get("html5") != html5:
        acc.remember(u["username"], html5=html5)             # a preference: never what fails a sign-in
    c.cookies.append(login_cookie(token, c.req.host))
    signin_said(acc, addr, u["username"], "ok")
    return ok(200, 90013)


def logout(c):
    for t in c.be.accounts.cookie_tokens(c.req.headers.get("cookie", "")):
        c.be.accounts.session_end(t)
    # the sign-in's own cookie (its domain and path=/api/): the one at path=/ alone left it in the browser (audit 12-13,
    # T-02); the path=/ one, the old API's own answer, still goes first
    c.cookies.append(f"unetlab_session=; path=/; expires={cookie_expiry(time.time() - 100)}; HttpOnly; SameSite=Strict")
    c.cookies.append(login_cookie("", c.req.host, gone=True))
    return ok(200, 90019)


def auth(c):
    u = dict(c.user)
    if u.get("folder") is not None and not c.be.store.is_dir(u["folder"]):
        u["folder"] = "/"
    u["lab"] = labpath.api(u.get("lab"))
    return ok(200, 90002, data=u)


# ---------------------------------------------------------------- users
def user_fields(u, listing, role=None):
    keys = ("username", "email", "expiration", "name", "session", "role", "ip") + (("folder", "lab") if listing else ()) + ("pod", "pexpiration")
    return {**{k: labpath.api(u[k]) if k == "lab" else u[k] for k in keys}, **({"role": role} if role else {})}


def users_get(c, uuser=None):
    """An account's role is the one the rights rules go by (one source, owner 12-08): shown here as stored with the
    account, it said "admin" for an account the rules treated as a plain user (audit 12-08, M19)."""
    acc = c.be.accounts
    if empty(uuser):
        data = {n: user_fields(u, True, c.be.role_of(n)) for n, u in acc.users().items()}
        return ok(200, 60040, data=data) if data else fail(404, 60039)
    u = acc.user(uuser)
    return ok(200, 60040, data=user_fields(u, False, c.be.role_of(u["username"]))) if u else fail(404, 60039)


def users_put(c, uuser=None):
    if empty(uuser):
        return fail(404, 60039)
    acc, p, change = c.be.accounts, c.fields(), {}
    me = (c.user or {}).get("username") or ""
    if c.be.role_of(me) not in (None, "admin"):         # a user's own account: its password only (audit 12-08, M39)
        if uuser.lower() != me.lower():
            return fail(400, 90003)
        p = {"password": p.get("password")}
    if not empty(p.get("password")) and len(text(p["password"])) < 8:      # the first-password page's rule (C1-07)
        return answer(400, "fail", "Use at least 8 characters for the password.")
    if acc.user(uuser) is None:                        # an unknown account answered "saved" (C1-07)
        return fail(404, 60039)
    for k in ("name", "email"):
        if not empty(p.get(k)):
            change[k] = entities(p[k])
    if not empty(p.get("expiration")):
        change["expiration"] = number(p["expiration"])
    if isset(p, "pod"):
        change["pod"] = "" if p["pod"] == "" or text(p["pod"]) == "-1" else p["pod"]
        change["pexpiration"] = number(p["pexpiration"]) if isset(p, "pexpiration") else -1
    try:
        if change:
            acc.edit(uuser, **change)
        if not empty(p.get("password")):                     # every other session of that account ends; the caller's stays
            acc.set_password(uuser, text(p["password"]), keep=acc.cookie_tokens(c.req.headers.get("cookie", "")))
    except acc.AccountError:
        return fail(500, 90003)
    return ok(200, 60042)


def users_post(c):
    acc, p = c.be.accounts, c.fields()
    if not isset(p, "username") or not isset(p, "password") or not isset(p, "role"):
        return fail(400, 60043)
    if len(text(p["password"])) < 8:                   # one rule for every password set here (audit 12-13, C1-07)
        return answer(400, "fail", "Use at least 8 characters for the password.")
    try:
        acc.add(text(p["username"]), text(p["password"]), name=text(p.get("name")), email=text(p.get("email")),
                expiration=number(p["expiration"]) if not empty(p.get("expiration")) or p.get("expiration") in (0, "0") else -1,
                pod=None if not isset(p, "pod") or text(p["pod"]) in ("", "-1") else p["pod"],
                pexpiration=number(p["pexpiration"]) if isset(p, "pexpiration") else -1)
    except acc.PodTaken:
        return fail(500, 90003)
    except acc.Exists:
        return fail(500, 60045)
    except acc.AccountError as e:          # its own reason: a name with a space was said to exist already (C1-08, C1-N6)
        return answer(500 if acc.USER_OK.fullmatch(text(p["username"])) else 400, "fail", str(e))
    c.be.role_give(text(p["username"]), text(p["role"]))     # the role asked for is the role it has, for every part (M19)
    return ok(201, 60042)


def users_delete(c, uuser=None):
    if empty(uuser):
        return fail(404, 60039)
    if text(uuser).casefold() == text(c.user.get("username")).casefold():     # at least one account always stays: an
        return answer(400, "fail", "You cannot delete your own account.")      # empty store is never reached from here
    known = c.be.accounts.user(text(uuser))     # deleted as CARL, its rights stayed under carl for the next one (Duet B-511)
    uuser = known["username"] if known else uuser
    pod = c.be.pod_of(text(uuser)) if hasattr(c.be, "pod_of") else None
    up = c.be.devices_up(pod) if pod is not None and hasattr(c.be, "devices_up") else 0
    if up:                                      # its space goes to the next new account, and they went with it (Duet B-110)
        return answer(409, "fail", f"{up} device{'s' if up > 1 else ''} of this account still run{'' if up > 1 else 's'}: stop {'them' if up > 1 else 'it'} first.")
    c.be.accounts.delete(uuser)
    if hasattr(c.be, "account_forget"):
        c.be.account_forget(text(uuser), pod)  # its role, tokens, captures and share pins go too (Antigravity 16)
    return ok(201, 60042)


# ---------------------------------------------------------------- folders
def norm(path):
    """"/a/b" for anything a call names (doubled and trailing slashes gone); the root is "/". A ".." stays in it: such an
    address is then refused as not valid, never followed."""
    return "/" + "/".join(seg for seg in str(path or "").split("/") if seg not in ("", "."))


def folder_state(c, rel):
    """0 = a folder that is there, 1 = a good name that is not, 2 = not a folder's address."""
    if ".." in str(rel).split("/") or c.be.store.path(rel) is None:
        return 2
    if c.be.store.is_dir(rel):
        return 0
    # a name this API makes a folder by is a good one here too: "CCNA v1.0" could be made, never renamed to (Duet B-510)
    return 1 if re.fullmatch(r"/[/A-Za-z0-9_\s-]*", str(rel)) or all(map(labdoc.shown_name, str(rel).strip("/").split("/"))) else 2


def lab_time(at, root):
    try:
        import zoneinfo
        t = datetime.datetime.fromtimestamp(at, zoneinfo.ZoneInfo("Europe/Rome"))
    except Exception:
        t = datetime.datetime.fromtimestamp(at)
    return t.strftime("%d %b %Y %H:%M" if root else "%d %b %Y  %H:%M")


def folders_get(c, path=None):
    s = norm(path)
    rc = folder_state(c, s)
    if rc:
        return fail(400, 60009) if rc == 2 else fail(404, 60008)
    names, files = c.be.store.listdir(s)
    base = "" if s == "/" else s
    shown = c.be.listing_filter(c.user) if hasattr(c.be, "listing_filter") else None   # a locked account: its own way only
    folders = ([{"name": "..", "path": posixpath.dirname(s)}] if s != "/" else []) + [
        {"name": n, "path": f"{base}/{n}"} for n in names if not shown or shown(f"{base}/{n}", False)]
    labs = [{"file": f, "path": f"{base}/{f}", "umtime": at, "mtime": lab_time(at, s == "/")} for f, at in files
            if not shown or shown(f"{base}/{f}", True)]
    c.be.accounts.set_folder(c.user["username"], s)
    return ok(200, 60007, data={"folders": sorted(folders, key=lambda f: natural_key(f["name"])),
                               "labs": sorted(labs, key=lambda f: natural_key(f["file"]))})


def folders_post(c):
    p = c.fields()
    path = norm(p.get("path"))
    rc = folder_state(c, path)
    if rc:
        return fail(400, 60009) if rc == 2 else fail(404, 60008)
    name = text(p.get("name"))
    target = (path.rstrip("/") + "/" + name)
    if c.be.store.is_dir(target) and name:
        return fail(400, 60013)
    if not name_ok(name, target) or c.be.store.path(target) is None:
        return fail(400, 60015)
    try:
        os.mkdir(c.be.store.path(target))
        c.be.store._like(c.be.store.path(target), c.be.store.path(path))
        os.chmod(c.be.store.path(target), 0o755)
    except OSError:
        return fail(400, 60015)
    return ok(200, 60014)


def not_shared(c, folder):
    """The refusal for a folder that holds a lab this account may not change (each lab's own list, as for the lab itself), or
    None. Such a lab went for good with its folder (Duet B-504)."""
    ask = getattr(c.be, "lab_refusal", None)
    for rel in labs_under(c, folder) if ask else []:
        why = ask(c.user, rel)
        if why:
            return answer(403, "fail", f"{posixpath.basename(rel)[:-len('.unl')]}: {why}")
    return None


def folders_put(c, path=None):
    s, d = norm(path), norm(c.fields().get("path"))
    rc = folder_state(c, s)
    if rc:
        return fail(400, 60009) if rc == 2 else fail(404, 60008)
    rc = folder_state(c, d)
    if rc == 2:
        return fail(400, 60047)
    if rc == 0:
        return fail(400, 60046)
    if not name_ok(posixpath.basename(d), d):              # the name it takes; the folders above are not its own
        return fail(400, 60048)
    if s == "/" or (d + "/").startswith(s + "/"):          # into itself: refused before a lab is let go (Duet's round 3, B1-N3)
        return fail(400, 60048)
    no = not_shared(c, s)
    if no:
        return no
    for rel in labs_under(c, s):               # each lab's file changes its name: the live engine saves its unsaved
        if not c.be.let_go(rel):               # edits into it and lets it go first, as a lab's own rename does (B1-11)
            return fail(400, 60061)
    try:
        os.rename(c.be.store.path(s), c.be.store.path(d))
    except OSError:
        return fail(400, 60048)
    return ok(200, 60049)


def labs_under(c, folder):
    out = []
    for d, _, files in os.walk(c.be.store.path(folder)):
        rel = "/" + os.path.relpath(d, c.be.store.root).strip("./")
        out += [posixpath.join(rel, labpath.api(f)) for f in files if labpath.is_lab(f) and not labpath.foreign(os.path.join(d, f))]
    return sorted(set(out))


def folders_delete(c, path=None):
    s = norm(path)
    rc = folder_state(c, s)
    if rc:
        return fail(400, 60009) if rc == 2 else fail(404, 60008)
    if s == "/":
        return fail(400, 60010)
    no = not_shared(c, s)
    if no:
        return no
    ids, stopped = [], []
    for rel in labs_under(c, s):               # every lab in it stops and lets go of its devices first
        try:
            doc = labdoc.Doc(c.be.store.read(rel), posixpath.basename(rel), c.be, c.user["tenant"], c.req.host)
            c.be.lab_stop(rel, doc, c.user)
            ids.append(doc.id)
            stopped.append(posixpath.relpath(rel, s)[:-len(".unl")])
        except Exception as e:                 # a device that still runs, or a lab that cannot be read (its devices may
            print(f"eveapi delete {s}: {rel}: {e}", flush=True)     # run on with no lab file): nothing is removed (C13)
            return fail(400, 60011)
    import labswap
    try:                                       # a lab made in it meanwhile, or a part that cannot be read: it stays (C23)
        why = labswap.remove_folder(c.be.store.path(s), stopped)
    except OSError as e:
        why = str(e)
    if why:
        print(f"eveapi delete {s}: {why}", flush=True)
        return fail(400, 60011)
    for lab_id in ids:
        c.be.lab_forget(lab_id)
    return ok(200, 60012)


# ---------------------------------------------------------------- labs
def split_lab(path):
    """("/folder/name.unl", "/rest") of a labs address; the lab part is the address itself when it names no lab."""
    s = "/" + str(path or "")
    m = re.match(r"(.+)\.unl", s, re.S)
    return (s[:m.end()], s[m.end():]) if m else (s, "")


def open_doc(c, rel):
    doc = labdoc.Doc(c.be.store.read(rel), posixpath.basename(rel), c.be, c.user["tenant"], c.req.host)
    c.lab_id = doc.id                          # finds the lab again when it is renamed meanwhile (rewires)
    return doc


def last_id(rest):
    m = re.findall(r"/([0-9]+)", rest)
    return m[-1] if m else ""


def lab_html(body):
    """The lab's notes as a page: paragraphs (the old API ran them through a Markdown reader; plain text reads the same)."""
    parts = [p.strip("\n") for p in re.split(r"\n\s*\n", body.replace("\r\n", "\n")) if p.strip()]
    return "\n".join(f"<p>{p}</p>" for p in parts)


def run(c, verb, rel, doc, nid=None):
    codes = {"start": (80048, 80049), "stop": (80050, 80051), "wipe": (80052, 80053)}[verb]
    if nid is not None and int(nid) not in doc.nodes():
        return fail(400, 12 if verb == "start" else 13)
    rc = c.be.power(verb, rel, doc, c.user, None if nid is None else [int(nid)])       # the engine orders its own starts
    return ok(200, codes[nid is not None]) if rc == 0 else answer(400, "fail", msg(rc) or f"Failed to {verb} node")


def labs_get(c, path=None):
    rel, rest = split_lab(path)
    if not c.be.store.exists(rel):
        return fail(404, 60000)
    try:
        doc = open_doc(c, rel)
    except Exception:
        return fail(400, 20003)
    if doc.fresh_id:                           # the id is given under the hold, to the file as it is then: a second
        with c.be.store.writing(rel) as free:  # opener takes the id the first one wrote, never writes its older copy
            if free:
                try:
                    doc = open_doc(c, rel)
                except Exception:
                    return fail(400, 20003)
                if doc.fresh_id:
                    c.be.store.write(rel, doc.tree)
    nid = last_id(rest)
    m = re.fullmatch(r"/(html|configs|networks|links|nodes|topology|textobjects|pictures)", rest)
    kind = m.group(1) if m else None
    if kind == "html":
        return ok(200, 60054, data=lab_html(doc.meta()["body"]))
    if kind == "configs":
        return ok(200, 60055, data={i: {"config": m_["config"], "name": m_["name"], "icon": m_["icon"], "len": 0 if m_["config_data"] == "" else 1}
                                    for i, m_ in doc.nodes().items() if takes_config(m_)})
    if kind == "networks":
        return ok(200, 60004, data=doc.networks())
    if kind == "links":
        return ok(200, 60024, data=doc.links())
    if kind == "nodes":
        up = c.be.running(c.user["tenant"], doc.id)
        return ok(200, 60026, data={i: doc.node_listed(m_, 2 if i in up else 0) for i, m_ in doc.nodes().items()})
    if kind == "topology":
        c.be.accounts.set_pod_lab(c.user["tenant"], rel)        # the lab this account now has open
        return answer("200", "success", "Topology loaded", data=doc.topology())
    if kind == "textobjects":
        return ok(200, 60062, data={i: {"id": i, "name": t["name"], "type": t["type"]} for i, t in doc.texts().items()})
    if kind == "pictures":
        return ok(200, 60028, data={i: {"height": p["height"], "id": i, "name": p["name"], "type": p["type"], "width": p["width"]}
                                    for i, p in doc.pictures().items()})
    if re.fullmatch(r"/configs/[0-9]+", rest):
        m_ = doc.nodes().get(int(nid))
        if m_ is None or not takes_config(m_):
            return answer(200, "fail", msg(60058))
        return ok(200, 60057, data={"name": m_["name"], "id": nid, "data": m_["config_data"]})
    if re.fullmatch(r"/networks/[0-9]+", rest):
        n = doc.networks().get(int(nid))
        return ok(200, 60005, data={k: n[k] for k in ("count", "left", "name", "top", "type", "visibility", "icon")}) if n else fail(404, 20023)
    m = re.fullmatch(r"/nodes/(start|stop|wipe)", rest)
    if m:
        return run(c, m.group(1), rel, doc)
    if re.fullmatch(r"/nodes/[0-9]+", rest):
        m_ = doc.nodes().get(int(nid))
        return ok(200, 60025, data=doc.node_detail(m_, 2 if int(nid) in c.be.running(c.user["tenant"], doc.id) else 0)) if m_ else fail(404, 20024)
    if re.fullmatch(r"/nodes/[0-9]+/interfaces", rest):
        m_ = doc.nodes().get(int(nid))
        return ok(200, 60030, data=doc.interfaces(m_)) if m_ else fail(404, 20024)
    m = re.fullmatch(r"/nodes/([0-9]+)/(start|stop|wipe)", rest)
    if m:
        return run(c, m.group(2), rel, doc, m.group(1))
    if re.fullmatch(r"/textobjects/[0-9]+", rest):
        t = doc.texts().get(int(nid))
        if t is None:
            return answer(404, "fail", f'Object "{nid}" not found on lab "".')
        return answer(200, "success", "Object loaded", data={"id": nid, "name": t["name"], "type": t["type"], "data": t["data"], "newdata": None})
    m = re.fullmatch(r"/(pictures|picturesmapped)/([0-9]+)", rest)
    if m:
        p = doc.pictures().get(int(m.group(2)))
        if p is None:
            return answer(404, "fail", f'Picture "{m.group(2)}" not found on lab "".')
        return answer(200, "success", "Picture loaded", data={"height": p["height"], "id": m.group(2), "name": p["name"], "type": p["type"],
                                                             "width": p["width"], "map": doc.mapped(p) if m.group(1) == "picturesmapped" else p["map"]})
    m = re.fullmatch(r"/pictures/([0-9]+)/data(/[0-9]+/[0-9]+)?", rest)
    if m:
        p = doc.pictures().get(int(m.group(1)))
        if p is None:
            return fail(404, 60029)
        # as stored: whoever shows it sizes it (twinax carries no image library to scale one). Said as what it is: a JPEG
        # went out labelled PNG (audit 12-08, M82)
        return Response(200, p["data"], labdoc.image_type(p["data"]))
    if rest == "":
        return ok(200, 60020, data=doc.meta())
    return fail(400, 60027)


def takes_config(m_):
    """The families the old platform had a script for, and those twinax gives a config itself (final audit, Duet B-305, B-306)."""
    import cfgrunner
    return (m_["def"] or {}).get("config_script") is not None or cfgrunner.takes(m_["template"])


def each(p):
    return [x for x in (p.values() if isinstance(p, dict) else p if isinstance(p, list) else []) if isinstance(x, dict)]


def new_place(c, rel, rest, d, doc):
    """(where a move, or an edit of the lab `doc` as edited, puts its file: None when it stays, the refusal or None)."""
    if rest == "/move":
        dest = norm(d.get("path"))
        rc = folder_state(c, dest)
        if rc:
            return None, fail(400, 60009) if rc == 2 else fail(404, 60008)
        new = posixpath.join(dest, posixpath.basename(rel))
        return new, fail(400, 60016) if new == rel or c.be.store.exists(new) else None
    # only a name the call sends, and the lab took, renames the file (and only then is the lab let go): an edit of a lab
    # whose inner name differs from its file name moved the file under it (audit 12-13, B1-04; Duet's round 3: one with a
    # name that is refused did still)
    new = posixpath.join(posixpath.dirname(rel), doc.root.get("name", "") + ".unl")
    if new == rel or not isset(d, "name") or doc.root.get("name") != text(d["name"]):
        return None, None
    return new, fail(400, 20039) if c.be.store.exists(new) else None


def renamed(c, rel, new, taken, done_code, doc=None):
    """rel becomes new, for labs_put under rel's hold: new is held too (never waited for: two renames that cross would
    wait on each other), the name is taken in one step, and the lab's document (doc, when it changed) is written under
    the new name. Nothing is changed when the name is taken."""
    with c.be.store.writing(new, wait=0) as free:
        if not free:
            return fail(400, 60061)
        try:
            c.be.store.rename(rel, new)
        except FileExistsError:
            return fail(400, taken)
        except OSError:
            return fail(400, 60034)
        if doc is not None:
            c.be.store.write(new, doc.tree)
    return ok(200, done_code)


def rewires(changes):
    """A call that changes a lab's cables (`changes`: which of its addresses do): once the file is written and let go,
    the Ethernet ports of the running devices follow it."""
    def wrap(call):
        @functools.wraps(call)
        def run(c, path=None):
            out = call(c, path)
            rel, rest = split_lab(path)
            if out.get("status") == "success" and re.fullmatch(changes, rest):
                c.be.rewire(rel, c.user, c.lab_id)
            return out
        return run
    return wrap


def edit_nodes(c, doc, edits):
    """(the last edit's answer, None), or (None, the refusal): a device that runs keeps its number of ports and its
    modules, as in the app; its agent would take the ports away under it. The file is not written then."""
    rc = 0
    for d in edits:
        before, e = doc.port_parts(d.get("id")), doc._node_el(d.get("id"))
        name = e is not None and e.get("name")              # as it is called now, whatever this edit calls it
        rc = doc.edit_node(d)
        if doc.port_parts(d.get("id")) != before:
            why = c.be.ports_held(doc, c.user, int(text(d["id"])), name or "the device")
            if why:
                return None, answer(400, "fail", why)
    return rc, None


@rewires(r"/nodes/[0-9]+/interfaces|/networks(/[0-9]+)?")
def labs_put(c, path=None):
    rel, rest = split_lab(path)
    p = c.json()
    if isinstance(p, dict):
        p = c.fields()                         # the one reading the folder lock judged (Duet's round 3, B1-N1)
    if not c.be.store.exists(rel):
        return fail(404, 60000)
    m = re.fullmatch(r"/nodes/(?:([0-9]+)/)?export", rest)
    if m:                                       # reading running configs takes as long as the devices do: never while the
        try:                                    # lab's writer lock is held (each config is kept by the engine as it comes)
            doc = open_doc(c, rel)
        except Exception:
            return fail(400, 20003)
        if locked(doc):                         # it writes the lab's saved configs (the app's own refuses too: D18)
            return locked(doc)
        rc = c.be.export(rel, doc, c.user, m.group(1))
        return ok(200, 80058 if m.group(1) else 80057) if rc == 0 else fail(400, rc)
    d = p if isinstance(p, dict) else {}
    if rest == "/move" or (rest == "" and isset(d, "name") and text(d["name"]) + ".unl" != posixpath.basename(rel)):
        try:
            doc = open_doc(c, rel)             # a look first: a refused call leaves the lab open in the live engine (final list 45)
        except Exception:
            return fail(400, 20003)
        if locked(doc):
            return locked(doc)
        ok_ = rest == "/move" or doc.edit(d) == 0
        new, why = new_place(c, rel, rest, d, doc) if ok_ else (None, None)
        if why:
            return why
        if new and not c.be.let_go(rel):       # the file is about to change its name: the live engine first saves its
            return fail(400, 60061)            # unsaved edits into it and lets the lab go (they travel with the file)
    with c.be.store.writing(rel) as free:
        if not free:
            return fail(400, 60061)
        try:
            doc = open_doc(c, rel)
        except Exception:
            return fail(400, 20003)
        nid = last_id(rest)
        save, out = True, None
        if rest not in ("/Lock", "/Unlock") and locked(doc):
            return locked(doc)
        if re.fullmatch(r"/networks/[0-9]+", rest):
            rc = doc.edit_network({**{k: v for k, v in d.items() if k != "count"}, "id": nid})
            out = done(rc) if rc is not False else fail(400, None)
        elif rest == "/networks":
            for n in each(p):
                doc.edit_network(n)
            out = ok(201, 60023)
        elif re.fullmatch(r"/configs/[0-9]+", rest):
            rc = doc.set_config(nid, d.get("data"), boot=d.get("boot") is True)
            out = done(rc) if rc != 20024 else fail(404, 20024)
        elif re.fullmatch(r"/nodes/[0-9]+", rest):
            rc, why = edit_nodes(c, doc, [{**d, "id": nid}])
            if why:
                return why
            out = done(rc)
        elif rest == "/nodes":
            _, why = edit_nodes(c, doc, each(p))
            if why:
                return why
            out = ok(201, 60023)
        elif re.fullmatch(r"/nodes/[0-9]+/interfaces", rest):
            out = done(doc.connect(nid, d))
        elif re.fullmatch(r"/textobjects/[0-9]+", rest):
            rc = doc.edit_text({**d, "id": nid})
            out = done(rc) if rc is not False else fail(400, None)
        elif rest == "/textobjects":
            for t in each(p):
                doc.edit_text(t)
            out = ok(201, 60023)
        elif re.fullmatch(r"/pictures/[0-9]+", rest):
            rc = doc.edit_picture({**d, "id": nid})
            out = done(rc) if rc is not False else fail(400, None)
        elif rest == "":
            rc = doc.edit(d)
            new, why = new_place(c, rel, rest, d, doc) if rc == 0 else (None, None)
            if why:
                return why
            if new:
                doc.tidy()
                return renamed(c, rel, new, 20039, 60023, doc)
            out = done(rc, 200)
        elif rest in ("/Lock", "/Unlock"):
            out = done(doc.lock(rest == "/Lock"), 200)
        elif rest == "/move":
            new, why = new_place(c, rel, rest, d, doc)
            return why or renamed(c, rel, new, 60016, 60035)
        else:
            return fail(400, 60027)
        if out["status"] == "success" and save:
            doc.tidy()
            c.be.store.write(rel, doc.tree)
        return out


def labs_add(c):
    p = c.fields()
    if isset(p, "source"):
        return lab_clone(c, p)
    if not isset(p, "path") or not isset(p, "name"):
        return fail(400, 60017)
    folder = norm(p["path"])
    if folder_state(c, folder) != 0:
        return fail(400, 60018)
    rel = posixpath.join(folder, text(p["name"]) + ".unl")
    if c.be.store.exists(rel):
        return fail(400, 60016)
    if not shown_name(text(p["name"])) or c.be.store.path(rel) is None:
        return fail(400, 20001)
    import unl
    tree = unl.load(f'<lab name="{text(p["name"])}" id="{labdoc.new_uuid()}" scripttimeout="600" lock="0"></lab>')
    doc = labdoc.Doc(tree, posixpath.basename(rel), c.be, c.user["tenant"], c.req.host)
    doc.edit(p)
    with c.be.store.writing(rel) as free:
        if not free:
            return fail(400, 60061)
        try:
            c.be.store.write(rel, doc.tree, new=True)
        except FileExistsError:                # taken since the look above: the first one stays
            return fail(400, 60016)
    return ok(200, 60019)


def lab_clone(c, p):
    src = labpath.api(norm(p["source"]))
    rc = folder_state(c, posixpath.dirname(src))
    if rc:
        return fail(400, 60009) if rc == 2 else fail(404, 60008)
    if not c.be.store.exists(src):
        return fail(400, 60000)
    name = text(p.get("name"))
    rel = posixpath.join(posixpath.dirname(src), name + ".unl")
    if not shown_name(name) or c.be.store.exists(rel):
        return fail(400, 60037)
    doc = open_doc(c, src)
    doc.filename = posixpath.basename(rel)
    doc.edit(p)
    old_id = doc.root.get("id")
    doc.root.set("id", labdoc.new_uuid())      # a copy is a lab of its own
    for n in doc.root.iter("node"):            # and its devices are devices of their own: a copy never shares a hardware id
        if n.get("uuid"):                      # with its original (the app's own clone always did both; audit 12-08, M62)
            n.set("uuid", labdoc.new_uuid())
    new_id = doc.root.get("id")
    try:                                       # the devices' first-configuration files first (keyed by the new id: nothing
        c.be.day0_follow(old_id, new_id)       # reads them before the lab exists), then the lab (C12)
    except Exception:
        return fail(400, 60037)
    with c.be.store.writing(rel) as free:
        if not free:
            c.be.day0_forget(new_id)
            return fail(400, 60061)
        try:
            c.be.store.write(rel, doc.tree, new=True)
        except Exception:
            c.be.day0_forget(new_id)
            return fail(400, 60037)
    return ok(200, 60036)


def labs_post(c, path=None):
    rel, rest = split_lab(path)
    if not c.be.store.exists(rel):
        return fail(404, 60000)
    p = c.fields()
    postfix = p.get("postfix") in (True, 1, "1")
    with c.be.store.writing(rel) as free:
        if not free:
            return fail(400, 60061)
        try:
            doc = open_doc(c, rel)
        except Exception:
            return fail(400, 20003)
        if locked(doc):
            return locked(doc)
        if rest == "/networks":
            rc, nid = doc.add_network(p, postfix)
            out = ok(201, 60006, data={"id": nid}) if rc == 0 else fail(400, rc)
        elif rest == "/nodes":
            out = nodes_add(doc, {k: v for k, v in p.items() if k != "count"}, postfix)
        elif rest == "/textobjects":
            rc, tid = doc.add_text(p)
            out = ok(201, 60023, result={"id": tid, "status": 0}) if rc == 0 else fail(400, rc)
        elif rest == "/pictures":
            f = p.get("file") if isinstance(p.get("file"), dict) else None
            pic = {k: v for k, v in p.items() if k != "file"}
            if f:
                pic.update(data=f["data"], type=labdoc.image_type(f["data"]))
            out = done(doc.add_picture(pic))
        else:
            return fail(400, 60027)
        if out["status"] == "success":
            doc.tidy()
            c.be.store.write(rel, doc.tree)
        return out


def nodes_add(doc, p, postfix):
    many = isset(p, "numberNodes")
    count = number(p["numberNodes"]) if many else 1
    name = text(p.get("name"))
    postfix = postfix or name == "R"
    left, top = number(p.get("left")), number(p.get("top"))
    ids, rc = [], 0
    for i in range(1, count + 1):
        q = dict(p)
        if i > 1:
            q.update(left=left + ((i - 1) % 5) * 60, top=top + ((i - 1) // 5) * 80)
        nid = doc._free(doc._topology("nodes", True), "node")
        if (postfix and name) or count > 1:
            q["name"] = f"{name}{nid}"
        rc, nid = doc.add_node(q)
        if rc:
            break
        ids.append(nid)
    if rc == 20046 and ids:
        return answer(201, "success", msg(20046), data={"id": ids if many else ids[-1]})
    if rc:
        return fail(400, rc)
    return ok(201, 60023, data={"id": ids if many else ids[-1]})


def lab_close(c):
    c.be.accounts.set_pod_lab(c.user["tenant"], None)
    return ok(200, 60053)


@rewires(r"/(nodes|networks)/[0-9]+")
def labs_delete(c, path=None):
    rel, rest = split_lab(path)
    if not c.be.store.exists(rel):
        return fail(404, 60000)
    nid = last_id(rest)
    try:                                       # what runs is stopped first, before the lab's file is held for the change
        doc = open_doc(c, rel)
        if rest == "":
            try:
                c.be.lab_stop(rel, doc, c.user)
            except backend.StopFailed as e:    # it still runs: the lab stays, to be managed and deleted again
                print(f"eveapi delete {rel}: {e}", flush=True)
                return fail(400, 60021)
        elif re.fullmatch(r"/nodes/[0-9]+", rest) and locked(doc):     # refused before its device is stopped (B1-N4)
            return locked(doc)
        elif re.fullmatch(r"/nodes/[0-9]+", rest) and int(nid) in doc.nodes() and int(nid) in c.be.running(c.user["tenant"], doc.id):
            c.be.power("stop", rel, doc, c.user, [int(nid)])
    except Exception:
        doc = None
    with c.be.store.writing(rel) as free:
        if not free:
            return fail(400, 60061)
        if rest == "" or doc is None:
            if rest == "":                     # a lab that cannot be read can still be removed
                gone = c.be.store.remove(rel)
                if gone and doc is not None:
                    c.be.lab_forget(doc.id)
                return (ok(200, 60022) if doc is not None else answer(200, "success", None)) if gone else fail(400, 60021)
            return fail(400, 20003)
        doc = open_doc(c, rel)                 # as it is now, under the hold
        if locked(doc):
            return locked(doc)
        if re.fullmatch(r"/networks/[0-9]+", rest):
            n = doc.networks().get(int(nid))
            if n is None:
                return fail(404, 20023)
            out = done(doc.delete_network(nid), 200, data={"id": nid, **{k: n[k] for k in ("count", "left", "name", "top", "type")}})
        elif re.fullmatch(r"/nodes/[0-9]+", rest):
            out = done(doc.delete_node(nid), 200)
        elif re.fullmatch(r"/textobjects/[0-9]+", rest):
            out = done(doc.delete_text(nid), 200)
        elif re.fullmatch(r"/pictures/[0-9]+", rest):
            out = done(doc.delete_picture(nid), 200)
        else:
            return fail(400, 60027)
        doc.tidy()
        c.be.store.write(rel, doc.tree)
        if rest.startswith("/nodes/") and out.get("code") == 200 and hasattr(c.be, "node_forget"):
            c.be.node_forget(doc.id, nid)          # what it saved on the machines goes with it, once the file says so (P-11)
        return out


# ---------------------------------------------------------------- export, import
def export(c):
    p = c.fields()
    folder = norm(p.get("path"))
    if not isset(p, "path") or folder_state(c, folder) != 0:
        return fail(400, 80077)
    import unl
    os.makedirs(c.be.export_dir(), exist_ok=True)
    _sweep_exports(c.be.export_dir())
    labs = []
    for k, item in p.items():
        if k == "path" or not isinstance(item, str):
            continue
        rel = export_item(folder, item)
        if c.be.store.exists(labpath.api(rel)):
            labs.append(labpath.api(rel))
        elif folder_state(c, rel) == 0:
            labs += labs_under(c, rel)
    if not labs:                                         # nothing named exists: never an empty zip (audit 12-13, B1-08)
        return fail(400, 80073)
    # a name of its own: two exports in one second wrote one file, and the second owner took the first's (B1-08). The
    # next free second keeps the name the download address takes
    t, fd = int(time.time()), None
    for i in range(120):
        name = "unetlab_export-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(t + i)) + ".zip"
        out = os.path.join(c.be.export_dir(), name)
        try:
            fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            continue
        except OSError:                                  # a full disk or a folder it may not write: as before, 80073
            return fail(400, 80073)
    if fd is None:
        return fail(400, 80073)
    try:
        with os.fdopen(fd, "wb") as raw, zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as z:
            for rel in sorted(set(labs)):
                xml = re.sub(r' id="[0-9a-fA-F-]{36}"', "", unl.dump(c.be.store.read(rel)))     # a lab gets a new id where it lands
                z.writestr(posixpath.relpath(rel, folder), xml)
        os.chmod(out, 0o600)
        durable.write(out + ".owner", (c.user or {}).get("username") or "")   # who may download it (export_get)
    except Exception:
        with_suppress_remove(out)
        return fail(400, 80073)
    # under /api/: the sign-in cookie's path, so a browser or a script's cookie jar sends it with the download (T-02)
    return ok(200, 80075, data="/api/Exports/" + name)


EXPORT_KEEP_S = 86400


def _sweep_exports(d, now=time.time):
    """Exports older than a day go, with their owner files: nothing else ever removed them (audit 12-13, B1-12)."""
    for n in os.listdir(d):
        if re.fullmatch(r"unetlab_export-[0-9]{8}-[0-9]{6}\.zip(\.owner)?", n):
            p = os.path.join(d, n)
            try:
                if now() - os.path.getmtime(p) > EXPORT_KEEP_S:
                    os.remove(p)
            except OSError:
                pass


def export_item(folder, item):
    """One export list item as export reads it: under the call's folder unless it already names a path inside it."""
    return norm(item if item.startswith(folder.rstrip("/") + "/") or folder == "/" else posixpath.join(folder, item.lstrip("/")))


def export_get(c, name):
    """GET /api/Exports/<name> (and /Exports/<name>, the old link): the zip an export made, to the account that made it or an admin. The old platform's web server
    gave it to anyone who had the link; twinax's front had closed the folder, so the link the export answered was refused
    (audit 12-08, M40)."""
    path = os.path.join(c.be.export_dir(), name)
    me = (c.user or {}).get("username") or ""
    try:
        with open(path + ".owner") as f:
            owner = f.read().strip()
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return fail(404, 60038)
    if owner.lower() != me.lower() and c.be.role_of(me) not in (None, "admin"):
        return fail(404, 60038)                         # another account's export: as if it were not there
    return Response(200, data, "application/zip", [("Content-Disposition", f'attachment; filename="{name}"')])


def with_suppress_remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def import_(c):
    p = c.fields()
    f = p.get("file") if isinstance(p.get("file"), dict) else None
    if not f or not f.get("data"):
        return fail(400, 80081)
    if not isset(p, "path"):
        return fail(400, 80076)
    folder = norm(p["path"])
    if folder_state(c, folder) != 0:
        return fail(400, 80077)
    data = f["data"]
    if data[:2] == b"\x1f\x8b":
        return fail(400, 80086)                # the pre-2015 iou-web archive: no longer read
    if not zipfile.is_zipfile(io.BytesIO(data)):
        return fail(400, 80078)
    import unl
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
            if len(infos) > IMPORT_MEMBERS or sum(i.file_size for i in infos) > IMPORT_BYTES:
                return fail(400, 80079)        # what it would unpack to, before anything is unpacked (a zip bomb)
            labs, seen = [], set()
            for info in infos:
                name = info.filename
                if not info.is_dir() and labpath.is_lab(name) and not labpath.foreign_text(z.read(info)):
                    return fail(400, 80079)        # this call takes `.unl` labs; a YAML one is never passed over in silence
                if info.is_dir() or not name.endswith(".unl"):
                    continue
                rel = norm(posixpath.join(folder, name))
                if name.startswith("/") or ".." in name.split("/") or c.be.store.path(rel) is None \
                        or not name_ok(name, rel):     # B1-10
                    return fail(400, 80079)
                if rel in seen:                # one name twice in the archive: which one is meant cannot be told
                    return fail(400, 80079)
                seen.add(rel)
                tree = unl.load(z.read(info))
                if tree.getroot().tag != "lab":            # a web page named .unl was a lab nobody could open (B1-10)
                    return fail(400, 80079)
                labs.append((rel, tree))
    except Exception:
        return fail(400, 80079)
    made = []                                  # all of it or none: a lab that is there is never replaced (it takes the
    with contextlib.ExitStack() as held:       # next free name), and a failure half-way takes back what this call made,
        try:                                   # each lab held until then: nobody else's write goes with it (C11)
            for rel, tree in labs:
                up = "/"                                   # each folder it makes owned as its parent is, as a folder
                for part in posixpath.dirname(rel).strip("/").split("/") if posixpath.dirname(rel) != "/" else ():
                    here = posixpath.join(up, part)        # made on the page is (B1-10)
                    if not c.be.store.is_dir(here):
                        os.mkdir(c.be.store.path(here))
                        c.be.store._like(c.be.store.path(here), c.be.store.path(up))
                        os.chmod(c.be.store.path(here), 0o755)     # _like gives a file's 0644 (folders_post)
                    up = here
                made.append(c.be.store.add(rel, tree, held=held))
        except Exception:
            for rel in made:
                with contextlib.suppress(OSError):
                    c.be.store.remove(rel)
            return fail(400, 80079)
    return ok(200, 80080)


# ---------------------------------------------------------------- the server, lists
def status_get(c):
    return ok(200, 60001, data=c.be.status())


def status_delete(c):
    return ok(200, 60051) if c.be.stop_all(c.user) else fail(400, 60050)


def template_options(c, name, d):
    kind = d.get("type")
    if kind is None:
        return fail(400, 60033)
    o, icons = {}, c.be.icons()
    if kind != "vpcs":
        images = {i: i for i in c.be.images(kind, name)}
        o["image"] = {"name": msg(70002), "type": "list", "value": d.get("image") if d.get("image") is not None else (max(images, key=natural_key) if images else ""), "list": images}
    o["name"] = {"name": msg(70000), "type": "input", "value": d.get("name")}
    o["icon"] = {"name": msg(70001), "type": "list", "value": d.get("icon"), "list": icons}
    field = lambda n, key: {"name": msg(n), "type": "input", "value": d.get(key)}
    if kind == "qemu":
        o["uuid"] = {"name": msg(70008), "type": "input", "value": ""}
        o["cpulimit"] = {"name": msg(70037), "type": "checkbox", "value": d.get("cpulimit")}
        o["cpu"] = field(70003, "cpu")
    if kind == "dynamips":
        o["idlepc"] = field(70009, "idlepc")
    if kind in ("dynamips", "iol"):
        o["nvram"] = field(70010, "nvram")
    if kind in ("dynamips", "iol", "qemu", "docker"):
        o["ram"] = field(70011, "ram")
    if kind == "dynamips":
        for k in [k for k in d if re.fullmatch(r"slot[0-9]+", str(k))]:
            o[k] = {"name": f"{msg(70016)} {k[4:]}", "type": "list", "value": d[k], "list": d.get("modules")}
    if kind in ("qemu", "docker"):
        o["ethernet"] = field(70012, "ethernet")
    if kind == "iol":
        o["ethernet"] = field(70018, "ethernet")
    if kind == "qemu":
        o["firstmac"] = {"name": msg(70021), "type": "input", "value": d.get("firstmac", "")}
    base = name.split("-")[0]
    if name == "oldtimos" or base in ("timos", "timoscpm", "timosdist"):
        o["management_address"] = {"name": msg(70031), "type": "input", "value": d.get("management_address", "")}
    if base in ("timos", "timoscpm", "timosdist"):
        o["timos_line"] = {"name": msg(70032), "type": "input", "value": d.get("timos_line", "")}
        # the licence is the user's own setting: never one offered by a definition (brief L6d)
        o["timos_license"] = {"name": msg(70033), "type": "input", "value": ""}
    if base == "timosiom":
        o["timos_line"] = {"name": msg(70032), "type": "input", "value": d.get("timos_line", "")}
    if kind == "qemu":
        shown = lambda k, default: "tpl" + (f"({d[k]})" if d.get(k) is not None else default)
        versions = ("1.3.1", "2.0.2", "2.2.0", "2.4.0", "2.5.0", "2.6.2", "2.12.0", "3.1.0", "4.1.0", "5.2.0", "6.0.0")
        o["qemu_version"] = {"name": msg(70036), "type": "list", "value": d.get("qemu_version", ""),
                             "list": {**{v: v for v in versions}, "": shown("qemu_version", "(default 2.4.0)")}}
        o["qemu_arch"] = {"name": msg(70034), "type": "list", "value": d.get("qemu_arch", ""),
                          "list": {"i386": "i386", "x86_64": "x86_64", "": shown("qemu_arch", "")}}
        o["qemu_nic"] = {"name": msg(70035), "type": "list", "value": d.get("qemu_nic", ""),
                         "list": {**{v: v for v in ("virtio-net-pci", "e1000", "i82559er", "rtl8139", "e1000-82545em", "vmxnet3")}, "": shown("qemu_nic", "(e1000)")}}
        o["qemu_options"] = {"name": msg(70030), "type": "input", "value": d.get("qemu_options", "")}
    if kind == "iol":
        o["serial"] = field(70017, "serial")
    if kind in ("dynamips", "iol", "qemu", "docker", "vpcs"):
        o["config"] = {"name": msg(70013), "type": "list", "value": "0", "list": {0: msg(70020), 1: msg(70019)}}
    o["delay"] = {"name": msg(70014), "type": "input", "value": 0}
    if kind == "qemu":
        o["console"] = {"name": msg(70015), "type": "list", "value": d.get("console"), "list": {c: c for c in labdoc.PLAIN_CONSOLES}}
    data = {"options": o, "description": c.be.templates().get(name), "type": kind}
    if kind == "dynamips":
        data["dynamips"] = {"options": d["dynamips_options"]} if d.get("dynamips_options") is not None else {}
    if kind == "qemu":
        data["qemu"] = {short: d[k] for short, k in (("arch", "qemu_arch"), ("version", "qemu_version"), ("nic", "qemu_nic"), ("options", "qemu_options")) if d.get(k) is not None}
    return ok(200, 60032, data=data)


def templates(c, template=None):
    if empty(template):
        return ok(200, 60003, data=c.be.templates())
    d = c.be.definition(template)
    if d is None or template not in c.be.templates():
        return fail(404, 60031)
    return template_options(c, template, d)


def networks(c):
    return ok(200, 60002, data=c.be.network_types(), icons=c.be.net_icons())


def networkicons(c):
    return ok(200, 60002, data=c.be.net_icons())


def roles(c):
    return ok(200, 60041, data={"admin": "Administrator"})


def cpulimit(c):
    """Every device's CPU share is always held to its limit here (the host's reserve depends on it): switching it on is
    what is already so, switching it off is refused with the platform's own "failed" (audit 12-08, M60: it answered
    success, changed nothing, and the status went on saying "enabled")."""
    return ok(200, 60063) if c.fields().get("state") in (True, 1, "1", "true") else fail(400, 60064)


def uksm(c):
    return fail(400, 60066)                    # that kernel feature existed only in the old platform's own kernel


def ksm(c):
    return ok(200, 60065) if c.be.ksm(c.fields().get("state") in (True, 1, "1", "true")) else fail(400, 60066)


def update(c):
    return ok(200, 60060) if c.be.update() else fail(400, 60059)


def logs(c, file=None, lines=None, search=None):
    rows = c.be.log_lines(file) if file else None
    rows = list(reversed(rows)) if rows else []
    if search:
        rows = [r for r in rows if search in r]
    return rows[:max(0, number(lines) if lines is not None else 10)]


def icons(c):
    return c.be.icons()


# ---------------------------------------------------------------- the routes, in the old API's order
OPEN = {login, logout, icons}                  # answered without a session
ROUTES = [(m, re.compile(rx), fn) for m, rx, fn in (
    ("POST", r"/api/auth/login", login), ("GET", r"/api/auth/logout", logout), ("GET", r"/api/auth", auth),
    ("GET", r"/api/status", status_get), ("DELETE", r"/api/status", status_delete),
    ("GET", r"/api/list/templates/(?P<template>[^/]+)?", templates), ("GET", r"/api/list/networks", networks),
    ("GET", r"/api/list/networkicons", networkicons), ("GET", r"/api/list/roles", roles),
    ("GET", r"/api/folders/(?P<path>.+)?", folders_get), ("PUT", r"/api/folders/(?P<path>.+)?", folders_put),
    ("POST", r"/api/folders", folders_post), ("DELETE", r"/api/folders/(?P<path>.+)?", folders_delete),
    ("GET", r"/api/labs/(?P<path>.+)?", labs_get), ("PUT", r"/api/labs/(?P<path>.+)?", labs_put),
    ("POST", r"/api/labs", labs_add), ("POST", r"/api/labs/(?P<path>.+)?", labs_post),
    ("DELETE", r"/api/labs/close", lab_close), ("DELETE", r"/api/labs/(?P<path>.+)?", labs_delete),
    ("GET", r"/api/users/(?P<uuser>[^/]+)?", users_get), ("PUT", r"/api/users/(?P<uuser>[^/]+)?", users_put),
    ("POST", r"/api/users", users_post), ("DELETE", r"/api/users/(?P<uuser>[^/]+)?", users_delete),
    ("POST", r"/api/cpulimit", cpulimit), ("POST", r"/api/uksm", uksm), ("POST", r"/api/ksm", ksm),
    ("POST", r"/api/export", export), ("POST", r"/api/import", import_), ("GET", r"/api/update", update),
    ("GET", r"/api/logs/(?P<file>[^/]+)?/(?P<lines>[^/]+)?/(?P<search>[^/]+)?", logs), ("GET", r"/api/icons", icons),
    ("GET", r"/(?:api/)?Exports/(?P<name>unetlab_export-[0-9]{8}-[0-9]{6}\.zip)", export_get))]
RUNS = re.compile(r"/nodes(/\d+)?/(start|stop|wipe)$")
DESKTOP_ORIGINS = ("tauri://localhost", "http://tauri.localhost", "https://tauri.localhost")   # the desktop app's shell


def own_origin(origin, host):
    """Is the page at `origin` this server's own (the host the browser asked for, port included) or the desktop app's?"""
    origin = str(origin).strip().lower()
    if origin in DESKTOP_ORIGINS:
        return True
    try:
        u = urllib.parse.urlsplit(origin)
    except ValueError:
        return False
    host = str(host or "").split(",")[0].strip().lower()
    return bool(host) and u.scheme in ("http", "https") and u.netloc == host and not u.path.strip("/")


def foreign_page(req):
    """True when another page made the browser send this call. A lab device's own web page, on another port of this host, is
    same-site: the browser sends the session cookie with what that page asks (audit 12-13, B2-09; Duet's round 3, B2-N3). A
    browser names the page in Origin on every POST, PUT and DELETE. On a GET (start, stop, wipe and sign-out are GETs) it
    does not: there Sec-Fetch-Site says it over https, and over http, where no browser sends that, its Referer must be this
    server's. A script sends none of these and no browser's User-Agent (PowerShell and WinHttp put Mozilla/ before their
    own name): nothing changes for it. "same-origin" is the browser's own word, which no page can set: it stands also
    behind a proxy that passes another Host on (readers 12-15, P1: sign-in itself was refused there)."""
    h = req.headers
    if str(h.get("sec-fetch-site") or "").strip().lower() == "same-origin":
        return False
    host = h.get("x-forwarded-host") or h.get("host")
    if h.get("origin") is not None:
        return not own_origin(h["origin"], host)
    if req.method != "GET":
        return False
    if h.get("sec-fetch-site"):
        return h["sec-fetch-site"].strip().lower() != "none"      # none: typed, or a bookmark
    agent = str(h.get("user-agent") or "")
    if not agent.startswith("Mozilla/") or "PowerShell/" in agent or "WinHttp" in agent:
        return False
    page = str(h.get("referer") or "").split("/")
    return len(page) < 3 or not own_origin("/".join(page[:3]), host)


def drawn(req):
    """True when a browser asks for this address as a picture, a style or a page, not as a call of the app: a lab file from
    elsewhere may name `/api/labs/x.yaml/nodes/wipe` as a picture of a device or a note, and opening the lab asked for it with
    the user's session (final audit, Duet C-509). Sec-Fetch-Dest says it over https, what the browser accepts over http
    (fetch and XMLHttpRequest send */*). An address typed by hand (Sec-Fetch-Site: none) is the user's own."""
    h = req.headers
    if not str(h.get("user-agent") or "").startswith("Mozilla/") or str(h.get("sec-fetch-site") or "").strip().lower() == "none":
        return False
    dest = str(h.get("sec-fetch-dest") or "").strip().lower()
    if dest:
        return dest != "empty"
    return bool(re.search(r"\b(image|text/(html|css)|audio|video)\b", str(h.get("accept") or "").lower()))


def named_paths(c, path):
    """The folders and labs a writing call (`path`: its address, decoded) names in what it sends (create, move, clone, export,
    import), each as the call will use it: judged too. Every one of them: "bob" and "/alice" + "../bob/x.unl" were used as
    paths but skipped as not paths, and the 201st export item was never judged (audit 12-13, B2-01); a number or true is the
    folder of that name to the call, and no path at all is the root (Duet's round 3, B2-N1)."""
    if c.req.method == "GET":
        return []
    f, out = c.fields(), []
    for k, v in f.items():
        if v is None:
            continue
        if k in ("path", "source", "folder", "new_path"):
            out.append(norm(v))
        elif path.startswith("/api/export") and isinstance(v, str):
            out.append(export_item(norm(f.get("path")), v))
    if f.get("path") is None and (path == "/api/folders" or path.endswith("/move")):
        out.append("/")
    return out


def handle(req, be):
    """One call of the EVE-compatible API -> its Response. Never raises: a fault inside reads as the old API's 500."""
    c = Call(req, be)
    path = urllib.parse.unquote(req.path)
    hit = next(((fn, m) for method, rx, fn in ROUTES if method == req.method for m in [rx.fullmatch(path)] if m), None)
    try:
        if hit is None:                        # also an address that exists for another method: the old API said 404 there
            return reply(c, fail(404, 60038))
        acts = RUNS.search(path) or hit[0] is logout
        if (req.method != "GET" or acts) and foreign_page(req) or req.method == "GET" and acts and drawn(req):
            return reply(c, answer(403, "forbidden", "this page is not twinax lab's own"))
        fn, m = hit
        if fn not in OPEN or not path.startswith("/api/auth"):
            user = c.who()
            if user is not None and not path.startswith("/api/auth"):
                verdict = be.decide(user, req.method, path, named_paths(c, path))
                if verdict is not None and verdict[0] is None and (req.method != "GET" or RUNS.search(path)):
                    return reply(c, answer(503, "fail", "twinax lab is restarting: try again in a moment"))
                if verdict is not None and verdict[0] is False:
                    return reply(c, answer(403, "forbidden", verdict[1]))
            if user is None and fn not in OPEN:
                return reply(c, UNAUTHORIZED(401 if fn is auth else 412))
        out = fn(c, **{k: v for k, v in m.groupdict().items()})
        if req.method != "GET" and c.user and (be.role_of(c.user.get("username")) or c.user.get("role")) == "admin":
            # an administrator's change, one journal line (audit 12-13, B2-05): who, from where, what, how it ended
            print(f"admin {c.user.get('username')!r} from {req.client or 'unknown'}: {req.method} {path} -> "
                  f"{out.status if isinstance(out, Response) else (out or {}).get('code', 200)}", flush=True)
        return reply(c, out)
    except Exception as e:
        print(f"eveapi {req.method} {path}: {type(e).__name__}: {e}", flush=True)
        return reply(c, fail(500, 90003))


def reply(c, out):
    if isinstance(out, Response):
        return out
    status = number(out["code"]) if isinstance(out, dict) and "code" in out else 200
    return Response(status, dumps(out), JSON, [("Set-Cookie", v) for v in c.cookies])

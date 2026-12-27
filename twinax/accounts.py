"""twinax's own accounts: users, passwords, pods, sessions and API tokens.

Users and pods, as two files twinax owns:
    accounts.json   users (with their pod, open lab and password hash) and API tokens   0600, written whole
    sessions.json   sign-in sessions, each cookie kept as its sha256 only               0600, written whole
No Apache, PHP or MySQL. What stays fixed, because labs and scripts depend on it:
  - the pod number (console ports, device folders and interface names are made from it): carried over by import_users,
    never renumbered; an account without one gets the first free number at its first sign-in;
  - imported passwords: an unsalted sha256 is accepted once and rewritten with a salted scrypt hash at that sign-in;
  - one hour of session, renewed by every request; names compared without case;
  - the dict a session gives (`session_user`) is the `/api/auth` data: email, folder, lab, lang, name, role, tenant,
    html5, username.
Better than before: a second browser no longer signs the first one out (a session per sign-in, not one per account);
a taken pod number is refused before anything is written.
"""
import base64, contextlib, fcntl, hashlib, hmac, json, os, re, secrets, sys, threading, time, uuid
import labpath
import durable                  # its renames reach the disk whole, also run on its own (LF-12)

DATA = "/var/lib/twinax/data"                  # core.DATA
PATH = DATA + "/accounts.json"
SESSIONS = DATA + "/sessions.json"
SHARED = DATA + "/shared_pods.json"            # user -> pod (fixed) or {"pod", "lab"} (joined): one running copy per lab
SESSION_S = 3600                               # an hour from the last request
COOKIE_NAMES = ("unetlab_session", "twinax_session")       # both accepted, the one the sign-in sets first (B2-N4)
MAX_POD = 255                                  # console port = 32768 + 128 * pod + node must stay a port
MAX_SESSIONS = 64                              # per account; the one that ends soonest goes first
SAVE_EVERY_S = 60                              # a renewed session is written at most this often (it has an hour left)
SCRYPT = (1 << 14, 8, 1)                       # n, r, p: 16 MiB and tens of milliseconds per sign-in
KDF_AT_ONCE = 4                                # key derivations at the same time: a flood of sign-ins costs 64 MiB, not 16 MiB each
PBKDF2_ROUNDS = 600_000                        # only where this Python's OpenSSL has no scrypt
USER_OK = re.compile(r"[A-Za-z0-9_.@-]{1,64}")
PUBLIC = ("username", "email", "expiration", "name", "session", "role", "ip", "folder", "lab", "pod", "pexpiration", "html5")

_lock = threading.RLock()
_users = {"sig": None, "data": None, "dirty": False}    # the users file as last read or written, its (mtime, size), and
_sess = {"sig": None, "data": None, "saved": 0.0, "dirty": False}  # whether memory holds a change the disk refused
_shared = {"sig": None, "data": {}}
_sess_io = threading.Lock()                    # one sessions write at a time, in the order their snapshots were taken
_kdf = threading.BoundedSemaphore(KDF_AT_ONCE)
_held = {}                                     # path -> depth of this process's own hold on that file's lock
_said = set()                                  # store faults already said (said again only after a write that worked)
_has = {}                                      # (stored hash, sha256 of a password) -> has_password's answer
try:
    hashlib.scrypt(b"x", salt=b"12345678", n=2, r=8, p=1, dklen=16)
    _scrypt_ok = True
except (AttributeError, ValueError):           # an OpenSSL without scrypt: the salted fallback from the same library
    _scrypt_ok = False


class AccountError(Exception):
    pass


class Exists(AccountError):
    """The name is taken (compared without case)."""


class PodTaken(AccountError):
    """Another account has that pod number, or it is not a pod number."""


class NoPod(AccountError):
    """Every pod number (0..255) is in use."""


class Broken(AccountError):
    """The store cannot be read: it is never written over (an admin repairs or restores it)."""


class NoSuchQuery(AccountError):
    """`sql` was asked something no twinax module asks today."""


# ---------------------------------------------------------------- files
def forget():
    """Drop what is held in memory (a restart, for the tests); the sessions not yet written are written first."""
    try:
        flush(force=True)
    except (OSError, AccountError):
        pass
    with _lock:
        _users.update(sig=None, data=None, dirty=False)
        _sess.update(sig=None, data=None, saved=0.0, dirty=False)
        _shared.update(sig=None, data={})
        _has.clear()


@contextlib.contextmanager
def replaced():
    """The store's files are replaced inside this block (a restore): no change of this process or another is written in
    between and lost; what memory holds is dropped after, so the new files are read (full review 12-06, D18). The locks
    are taken in the order every other path takes them, `_sess_io` then `_lock` (review D2: `_lock` first deadlocked
    against a sessions write, and every request and the 5 s loop hung mid-restore); what memory holds is written first,
    outside them, and what changed since is written inside them, never through a call that takes `_sess_io` again."""
    try:
        flush(force=True)
    except (OSError, AccountError):
        pass
    before, changed = {}, set()
    try:
        with _sess_io, _lock, _file_lock(PATH):
            with contextlib.suppress(Exception):
                before = {n: r.get("password") for n, r in _load()["users"].items()}
            try:
                if _users["dirty"] and _users["data"] is not None:
                    with contextlib.suppress(OSError):
                        _write(PATH, _users["data"], keep=PATH + ".prev")
                if _sess["dirty"] and _sess["data"] is not None:      # sessions renewed since the flush: none is lost
                    with contextlib.suppress(OSError), _file_lock(SESSIONS):
                        _write(SESSIONS, {"version": 1, "by": os.getpid(),
                                          "sessions": {h: dict(v) for h, v in _sess["data"].items()}})
                yield
            finally:                              # read again from the files, whatever the block did to them
                _users.update(sig=None, data=None, dirty=False)
                _sess.update(sig=None, data=None, saved=0.0, dirty=False)
                _shared.update(sig=None, data={})
                _has.clear()
                # an account the files now hold with another password record (or not at all) is another account: a
                # session opened for the one that was here never signs anyone in as it (audit 12-08, M51)
                with contextlib.suppress(Exception):
                    now = _load()["users"]
                    changed.update(n for n in before if before[n] != (now.get(n) or {}).get("password"))
    finally:                                      # outside the locks: ending sessions takes them itself
        if changed:
            _end_sessions_of(changed)


def _sig(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _read(path, key):
    try:
        with open(path) as f:
            d = json.load(f)
        if not isinstance(d, dict) or not all(isinstance(d.get(k, {}), dict) and all(isinstance(v, dict) for v in d.get(k, {}).values())
                                              for k in (key, "tokens")):      # one record of another shape failed every sign-in
            raise ValueError("not a store")                                   # (final audit B-009)
    except FileNotFoundError:
        return {"version": 1, key: {}}
    except (OSError, ValueError) as e:
        raise Broken(f"{os.path.basename(path)} cannot be read: {e}")
    d.setdefault(key, {})
    return d


def _say(key, text):
    """A store fault, said once (and again only after a write that worked in between)."""
    if key not in _said:
        _said.add(key)
        print(text, flush=True)


def _ok(key):
    _said.discard(key)


def _write(path, d, keep=None):
    """Whole, private, in place at once: a reader sees the old file or the new one, never a part. `keep`: what was
    written is kept a second time under that name, in a file of its own (the last good copy a broken store is started
    from: the store as last written, never the one before it, which brought a deleted account or an old password back;
    audit 12-08, M30)."""
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(d, f, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    if keep:                                    # never fails the change: the store itself is written
        with contextlib.suppress(OSError):
            fd = os.open(keep + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(d, f, indent=1, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(keep + ".tmp", keep)
    with contextlib.suppress(OSError):          # the rename itself reaches the disk
        dfd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)


@contextlib.contextmanager
def _file_lock(path):
    """One writer at a time across processes too (the service, an installer, a command-line tool). Taken under `_lock`
    (users) or `_sess_io` (sessions), so a nested take in this process is the same hold. A lock file that cannot be made
    (a full disk on a first start) never stops a change: this process then goes on alone, and says so once."""
    if _held.get(path):
        _held[path] += 1
        try:
            yield
        finally:
            _held[path] -= 1
        return
    fd = None
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fd = os.open(path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError as e:
        if fd is not None:
            os.close(fd)
            fd = None
        _say("lock " + path, f"accounts: {os.path.basename(path)}.lock not taken ({e}): written without it")
    _held[path] = 1
    try:
        yield
    finally:
        _held[path] = 0
        if fd is not None:
            os.close(fd)


def _aside(path):
    """An unreadable store file is kept under another name, never written over (an admin can look at it or put it back)."""
    aside = f"{path}.broken-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
    os.replace(path, aside)
    return aside


def _recover(err):
    """accounts.json cannot be read. It is set aside and the service goes on: with the last good copy, else with what
    this process held, else with an empty store (the service then carries the old platform's accounts over again or makes
    the fresh install's account). Said loudly: an admin should look. Raises Broken only when it cannot be set aside."""
    with _file_lock(PATH):
        try:
            return _read(PATH, "users")        # put right meanwhile by another process
        except Broken:
            pass
        try:
            aside = _aside(PATH)
        except OSError as e:
            raise Broken(f"{err}; and it cannot be set aside: {e}")
        return _start_again(err, f"kept as {aside}")


def _gone():
    """accounts.json is not there on a server that had accounts: started again like a damaged one (final audit: a missing
    file signed everyone out although its last good copy stood beside it). None when there is nothing to start from."""
    with _file_lock(PATH):
        if os.path.exists(PATH):
            return _read(PATH, "users")
        d = _start_again(f"{os.path.basename(PATH)} is missing", "nothing to keep")
        return d if d["users"] else None


def _start_again(err, kept):
    """The store from the best copy there is, written back. Called with the file lock held."""
    try:
        prev = _read(PATH + ".prev", "users")
    except Broken:
        prev = None
    for source, d in (("the accounts this service held", _users["data"]), ("its last good copy", prev)):
        if d and d.get("users"):
            d = json.loads(json.dumps(d))
            try:
                _write(PATH, d)
            except OSError:
                _users["dirty"] = True
            print(f"accounts: STORE BROKEN ({err}): {kept}; started again from {source}", flush=True)
            return d
    print(f"accounts: STORE BROKEN ({err}): {kept}; no good copy: started empty", flush=True)
    return {"version": 1, "users": {}, "tokens": {}}


class Emptied(AccountError):
    """The store holds no account on a server that had some: the fresh install's account is never made then."""


def initialized():
    """True once this server's store has held an account: a mark beside it, made with the first account and never
    removed. The fresh install's default account is made only before that (audit 12-08, M10: it came back, with its
    well-known password, whenever the store became empty)."""
    return os.path.exists(PATH + ".made")


def _mark(d):
    if d.get("users") and not os.path.exists(PATH + ".made"):
        with contextlib.suppress(OSError):
            os.close(os.open(PATH + ".made", os.O_WRONLY | os.O_CREAT, 0o600))


def _load():
    """The users store; read again when the file changed underneath (another process wrote it). Never raises for a
    broken file (see _recover): sign-in must never be what a damaged file takes away from everyone."""
    with _lock:
        sig = _sig(PATH)
        if _users["data"] is None or sig != _users["sig"]:
            try:
                d = _read(PATH, "users")
                if not d["users"] and initialized() and not os.path.exists(PATH):
                    d = _gone() or d
            except Broken as e:
                d = _recover(e)
            d.setdefault("tokens", {})
            _users.update(sig=_sig(PATH), data=d)
            _mark(d)
        return _users["data"]


@contextlib.contextmanager
def _change(soft=False):
    """Read, change, write as one step. The dict given is written when the block ends without an error. `soft`: a
    change that must never fail its caller (a last folder, an open lab, a hash upgrade, a first pod): when the disk
    refuses it, memory keeps it, it is written at the next flush, and the fault is said once."""
    with _lock, _file_lock(PATH):
        d = json.loads(json.dumps(_load()))    # a failed change leaves what is in memory as it was
        yield d
        try:
            _write(PATH, d, keep=PATH + ".prev")
        except OSError as e:
            if not soft:
                raise
            _users.update(data=d, dirty=True)
            _say("users", f"accounts: {os.path.basename(PATH)} not written ({e}): kept in memory, written at the next chance")
            return
        _users.update(sig=_sig(PATH), data=d, dirty=False)
        _mark(d)
        _ok("users")


# ---------------------------------------------------------------- passwords
def _since():
    """A new mark for an account's password. A session carries the mark of the password it was opened under and signs
    nobody in under another: a password changed by another process (the command line on the server) ends the sessions
    this one still holds in memory, which a removal from the file alone never did (audit 12-08, M104)."""
    return secrets.token_hex(8)


def _b64(b):
    return base64.b64encode(b).decode()


def _hash(password):
    salt = secrets.token_bytes(16)
    pw = password.encode("utf-8", "surrogatepass")
    with _kdf:
        if _scrypt_ok:
            n, r, p = SCRYPT
            return f"scrypt:{n}:{r}:{p}:{_b64(salt)}:{_b64(hashlib.scrypt(pw, salt=salt, n=n, r=r, p=p, dklen=32))}"
        return f"pbkdf2:{PBKDF2_ROUNDS}:{_b64(salt)}:{_b64(hashlib.pbkdf2_hmac('sha256', pw, salt, PBKDF2_ROUNDS, 32))}"


def _check(rec, password):
    """(the password is this record's, the record should be rewritten with today's hash)."""
    pw = password.encode("utf-8", "surrogatepass")
    kind, _, rest = str(rec or "").partition(":")
    try:
        if kind == "sha256":                   # imported: sha256 of the password, no salt
            return hmac.compare_digest(hashlib.sha256(pw).hexdigest(), rest.lower()), True
        if kind == "scrypt" and _scrypt_ok:
            n, r, p, salt, dk = rest.split(":")
            with _kdf:
                got = hashlib.scrypt(pw, salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=len(base64.b64decode(dk)))
            return hmac.compare_digest(got, base64.b64decode(dk)), (int(n), int(r), int(p)) != SCRYPT
        if kind == "pbkdf2":
            rounds, salt, dk = rest.split(":")
            with _kdf:
                got = hashlib.pbkdf2_hmac("sha256", pw, base64.b64decode(salt), int(rounds), len(base64.b64decode(dk)))
            return hmac.compare_digest(got, base64.b64decode(dk)), _scrypt_ok or int(rounds) < PBKDF2_ROUNDS
    except (ValueError, TypeError):
        pass
    return False, False                        # "none:" (an account that signs in elsewhere) and anything unreadable


def _burn(password):
    """The work of one check, for a name that does not exist: the answer takes as long either way."""
    _check(_BURN, password)


_BURN = None


def verify(username, password):
    """The account's dict (as `user`) when the password is its own, else None. An imported sha256 hash that matched is replaced by
    a salted one before this returns (kept in memory when the disk refuses it); a password that did not match changes
    nothing."""
    global _BURN
    if not isinstance(username, str) or not isinstance(password, str) or not username:
        return None
    if _BURN is None:
        _BURN = _hash(secrets.token_hex(8))
    name = _find(_load()["users"], username)
    if name is None:
        _burn(password)
    else:
        rec = _load()["users"][name].get("password")
        ok, stale = _check(rec, password)
        if ok:
            if stale:
                new = _hash(password)
                with _change(soft=True) as d:
                    u = d["users"].get(name)
                    if u is not None and u.get("password") == rec:     # not changed meanwhile by its owner or an admin
                        u["password"] = new
            return user(name)
        if str(rec or "").partition(":")[0] not in ("scrypt", "pbkdf2"):
            _burn(password)                    # an old sha256 or no local password: as long as a wrong one elsewhere
    return None


def has_password(username, password):
    """Whether that is the account's password, changing nothing (the fresh install's default-password check). The sign-in
    page asks it before anyone signs in: the answer is kept for as long as the stored hash is the same, so a page
    reload never costs a key derivation."""
    with _lock:
        d = _load()["users"]
        name = _find(d, username)
        rec = d[name].get("password") if name is not None else None
    if name is None or not isinstance(password, str):
        return False
    key = (rec, hashlib.sha256(password.encode("utf-8", "surrogatepass")).hexdigest())
    if key not in _has:
        if len(_has) > 64:
            _has.clear()
        _has[key] = _check(rec, password)[0]
    return _has[key]


def set_password(username, password, keep=()):
    """The account's new password. Every session of the account ends but the caller's own (`keep`: the cookie values of
    the request that changed it): whoever signed in with the old one (on a fresh install, anyone who typed the default
    password) is signed out at once. False when there is no such account."""
    new = _hash(password)
    with _change() as d:
        name = _find(d["users"], username)
        if name is None:
            return False
        d["users"][name]["password"] = new
        d["users"][name]["since"] = since = _since()
        d["users"][name].pop("pristine", None)
    mine = {_h(t) for t in keep or () if t}
    with _lock:
        s = _sessions()
        gone = [h for h, v in s.items() if v.get("user") == name and h not in mine]
        for h in gone:
            del s[h]
        kept = [v for v in s.values() if v.get("user") == name]
        for v in kept:
            v["of"] = since
        if gone or kept:
            _sess["dirty"] = True
    if gone or kept:
        _save_sessions()
    return True


# ---------------------------------------------------------------- users
def _find(users, username):
    """The stored name for a typed one: exact, else without case and without trailing blanks (MySQL's comparison)."""
    if not isinstance(username, str):
        return None
    if username in users:
        return username
    want = username.rstrip(" ").casefold()
    for name in users:
        if name.casefold() == want:
            return name
    return None


def _public(rec, sessions):
    mine = [s for s in sessions.values() if s.get("user") == rec["username"]]
    last = max(mine, key=lambda s: s.get("created", 0), default=None)
    out = {k: rec.get(k) for k in PUBLIC}
    out.update(role="admin", session=max((int(s["expires"]) for s in mine), default=None), ip=last.get("ip") if last else rec.get("ip"),
               pod=rec["pod"] if rec.get("pod") is not None else -1, pexpiration=rec.get("pexpiration") if rec.get("pod") is not None else None)
    return out


def users():
    """{username: account}, ordered by name; never a password."""
    with _lock:
        d, s = _load()["users"], _sessions()
        return {n: _public(d[n], s) for n in sorted(d, key=lambda n: (n.casefold(), n))}


def user(username):
    with _lock:
        d = _load()["users"]
        name = _find(d, username)
        return _public(d[name], _sessions()) if name is not None else None


def _pod_number(v):
    try:
        if isinstance(v, bool):
            raise ValueError
        n = int(v)
    except (TypeError, ValueError):
        raise PodTaken(f"{v!r} is not a pod number")
    if not 0 <= n <= MAX_POD:
        raise PodTaken(f"a pod number is 0 to {MAX_POD}")
    return n


def _free_pod(users_, n, but=None):
    return not any(u.get("pod") == n for name, u in users_.items() if name != but)


def add(username, password, name="", email="", expiration=-1, pod=None, pexpiration=-1, folder=None, pristine=False):
    """A new account. `password` None: one with no password of its own (it cannot sign in until one is set). `pod` None
    or -1: none yet, the first free number at its first sign-in. `pristine`: an account the service made up itself (the
    fresh install's): an imported account of the same name replaces it until its password or details are changed."""
    if not isinstance(username, str) or not USER_OK.fullmatch(username):
        # the one rule every other part addresses an account by (the Users page's routes, rights, tokens): a name with a
        # space, an apostrophe or an accent was made here and could then be neither managed nor deleted (audit 12-08, M15)
        raise AccountError("An account name holds letters, digits and . _ @ - only, 64 at most. Choose another.")
    hashed = _hash(password) if password is not None else "none:"
    with _change() as d:
        if _find(d["users"], username) is not None:
            raise Exists(username)
        number = None
        if pod is not None and str(pod) != "-1":
            number = _pod_number(pod)
            if not _free_pod(d["users"], number):
                raise PodTaken(f"pod {number} belongs to another account")
        d["users"][username] = {"username": username, "name": str(name or ""), "email": str(email or ""),
                                "password": hashed, "since": _since(), "role": "admin",
                                "expiration": _int(expiration, -1), "folder": folder, "html5": None, "pod": number,
                                "pexpiration": _int(pexpiration, -1), "lab": None, "ip": None}
        if pristine:
            d["users"][username]["pristine"] = True
    return user(username)


def pristine():
    """True when every account there is was made up by the service itself and is still as it was made."""
    d = _load()["users"]
    return bool(d) and all(u.get("pristine") for u in d.values())


def taken_names():
    """The case-folded names import_users keeps as they are: every account but one still as the service made it up."""
    with _lock:
        return {n.rstrip(" ").casefold() for n, u in _load()["users"].items() if not u.get("pristine")}


def _int(v, default):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def edit(username, **p):
    """Change what is given of name, email, expiration, folder, html5, pod, pexpiration (a password: set_password).
    `pod` "" / None / -1 takes the pod away; a number gives that pod, which starts with no open lab.
    False when there is no such account."""
    with _change() as d:
        name = _find(d["users"], username)
        if name is None:
            return False
        u = d["users"][name]
        u.pop("pristine", None)
        for k in ("name", "email"):
            if k in p:
                u[k] = str(p[k])
        if "expiration" in p:
            u["expiration"] = _int(p["expiration"], -1)
        for k in ("folder", "html5"):
            if k in p:
                u[k] = p[k]
        if "pod" in p:
            if p["pod"] in (None, "", -1, "-1"):
                u.update(pod=None, pexpiration=-1, lab=None)
            else:
                number = _pod_number(p["pod"])
                if not _free_pod(d["users"], number, but=name):
                    raise PodTaken(f"pod {number} belongs to another account")
                u.update(pod=number, pexpiration=_int(p.get("pexpiration", -1), -1), lab=None)
        elif "pexpiration" in p and u.get("pod") is not None:
            u["pexpiration"] = _int(p["pexpiration"], -1)
    return True


def delete(username):
    """The account goes with its pod, its sessions and its API tokens. False when there was none."""
    with _change() as d:
        name = _find(d["users"], username)
        if name is None:
            return False
        del d["users"][name]
        for h in [h for h, t in d["tokens"].items() if t.get("user") == name]:
            del d["tokens"][h]
        # the old platform's tokens of this name (state.json, imported at each start until a carry-over is recorded) are
        # never given to a new account of the same name (full review 12-06, D9)
        gone = d.setdefault("deleted", [])
        if name.casefold() not in gone:
            gone.append(name.casefold())
    _end_sessions_of({name})
    _service_tokens_drop(name)
    return True


def _service_tokens_drop(name):
    """The service's own copy of the tokens (state.json, kept for a step back to the previous version) and its cached
    token sessions lose the deleted account's tokens too (D9). Nothing when the service is not this process."""
    core = sys.modules.get("core")
    toks = getattr(core, "tokens", None)
    if not isinstance(toks, dict):
        return
    with core.lock:
        gone = [h for h, t in toks.items() if isinstance(t, dict) and str(t.get("user", "")).casefold() == name.casefold()]
        for h in gone:
            del toks[h]
            getattr(core, "_token_cookie", {}).pop(h, None)
        if gone:
            try:
                core.save_state()
            except OSError:
                pass


def _end_sessions_of(names):
    with _lock:
        s = _sessions()
        gone = [h for h, v in s.items() if v.get("user") in names]
        for h in gone:
            del s[h]
        if gone:
            _sess["dirty"] = True
    if gone:
        _save_sessions()


def can_sign_in():
    """The accounts that can sign in now: not ended, with a password of their own in a form _check knows."""
    return [n for n, u in _load()["users"].items() if account_valid(n)
            and str(u.get("password") or "").partition(":")[0] in ("sha256", "scrypt", "pbkdf2")]


CLOSED = [None]                       # policy's word on an account's own days ("Account ends" of its page): name -> outside them


def account_valid(username, at=None, margin=0):
    """Account expiry: no end (-1), or an end still `margin` seconds away; and inside the days its page gives it: those
    were asked by the old API's calls only, and the person went on signing in (final audit, Duet B-108)."""
    name = _find(_load()["users"], username)
    if name is None:
        return False
    exp = _int(_load()["users"][name].get("expiration"), -1)
    return (exp < 0 or exp >= (time.time() if at is None else at) + margin) and not (CLOSED[0] and CLOSED[0](name))


def import_users(rows):
    """Accounts from another platform's store (lane L7's reader gives EVE-NG's `users` rows joined with `pods`: username,
    password = sha256 hex, email, name, expiration, folder, html5, cookie, session, ip, pod, pexpiration, lab). An account
    that already exists here is kept as it is, whatever the row says, except one the service made up itself and nobody
    has changed (`pristine`): the imported row replaces it, its sessions and tokens end.
    A name outside USER_OK could be neither managed nor deleted here (M15): not brought over, listed in "refused".
    -> {"added": [...], "kept": [...], "replaced": [...], "refused": [...]}."""
    out = {"added": [], "kept": [], "replaced": [], "refused": []}
    live, made_up = [], set()
    now = time.time()
    with _lock:
        with _change() as d:
            for r in rows:
                name = str(r.get("username") or "")
                if not name:
                    continue
                if not USER_OK.fullmatch(name):          # (helper, part 3)
                    out["refused"].append(name)
                    continue
                here = _find(d["users"], name)
                if here is not None and d["users"][here].get("pristine"):
                    del d["users"][here]
                    for h in [h for h, t in d["tokens"].items() if t.get("user") == here]:
                        del d["tokens"][h]
                    made_up.add(here)
                    out["replaced"].append(name)
                elif here is not None:
                    out["kept"].append(name)
                    continue
                pw = str(r.get("password") or "")
                pod = r.get("pod")
                pod = int(pod) if pod is not None and str(pod).lstrip("-").isdigit() and int(pod) >= 0 else None
                if pod is not None and not _free_pod(d["users"], pod):
                    pod = None                 # two rows on one pod: the first keeps it, the other gets a free one at sign-in
                d["users"][name] = {"username": name, "name": str(r.get("name") or ""), "email": str(r.get("email") or ""),
                                    # an old row's hash is a bare sha256 or nothing: any "scheme:..." text was kept
                                    # as it was and its cost trusted at sign-in (pbkdf2 with 10^12 rounds held every
                                    # sign-in: review 12-11 round 6, item 1; restore and old-database switch included)
                                    "password": ("sha256:" + pw.lower()) if re.fullmatch(r"[0-9a-fA-F]{64}", pw) else "none:",
                                    "role": "admin", "expiration": _int(r.get("expiration"), -1), "folder": r.get("folder") or None,
                                    "html5": r.get("html5"), "pod": pod, "pexpiration": _int(r.get("pexpiration"), -1),
                                    "lab": (r.get("lab") or None) if pod is not None else None, "ip": r.get("ip") or None}
                out["added"].append(name)
                if name.casefold() in (d.get("deleted") or []):
                    d["deleted"].remove(name.casefold())   # the old account itself is back: its own tokens may come with it
                if r.get("cookie") and _int(r.get("session"), 0) >= now:
                    live.append((str(r["cookie"]), name, int(r["session"]), r.get("ip") or None))
        s = _sessions()
        for h in [h for h, v in s.items() if v.get("user") in made_up]:
            del s[h]                           # signed in to the made-up account: not to the real one now under its name
        for cookie, name, expires, ip in live:
            s[_h(cookie)] = {"user": name, "expires": expires, "ip": ip, "created": int(now)}
        if live or made_up:
            _sess["dirty"] = True
    if live or made_up:
        _save_sessions()
    return out


# ---------------------------------------------------------------- pods
def pod_of(username):
    """The account's own pod number, -1 when it has none (yet)."""
    d = _load()["users"]
    name = _find(d, username)
    pod = d[name].get("pod") if name is not None else None
    return pod if pod is not None else -1


def pod_owner(pod):
    for name, u in _load()["users"].items():
        if u.get("pod") is not None and str(u["pod"]) == str(pod):
            return name
    return None


def ensure_pod(username):
    """The account's pod; one without gets the first free number from 0, kept from then on."""
    with _change(soft=True) as d:
        name = _find(d["users"], username)
        if name is None:
            raise AccountError("no such account")
        u = d["users"][name]
        if u.get("pod") is None:
            taken = {x.get("pod") for x in d["users"].values()}
            free = next((n for n in range(MAX_POD + 1) if n not in taken), None)
            if free is None:
                raise NoPod("every pod is in use")
            u.update(pod=free, pexpiration=-1, lab=None)
        return u["pod"]


def drop_expired_pods(at=None):
    """Done at every sign-in: a pod whose own end date has passed is given up."""
    now = time.time() if at is None else at
    if not any(u.get("pod") is not None and -1 < _int(u.get("pexpiration"), -1) < now for u in _load()["users"].values()):
        return
    with _change(soft=True) as d:
        for u in d["users"].values():
            if u.get("pod") is not None and -1 < _int(u.get("pexpiration"), -1) < now:
                u.update(pod=None, pexpiration=-1, lab=None)


def set_pod_lab(pod, lab):
    """The lab open in a pod: the file path under the labs folder, or None for none."""
    owner, lab = pod_owner(pod), labpath.address(lab)
    if owner is None or _load()["users"][owner].get("lab") == lab:
        return
    with _change(soft=True) as d:
        if owner in d["users"]:
            d["users"][owner]["lab"] = lab


def set_folder(username, folder):
    """The last folder the account viewed."""
    d = _load()["users"]
    name = _find(d, username)
    if name is not None and d[name].get("folder") != folder:
        remember(name, folder=folder)


def remember(username, **p):
    """What the account itself left behind (its last folder, its console choice: `folder`, `html5`): never fails its
    caller (kept in memory when the disk refuses it) and never counts as a change of the account."""
    with _change(soft=True) as d:
        name = _find(d["users"], username)
        if name is not None:
            for k in ("folder", "html5"):
                if k in p:
                    d["users"][name][k] = p[k]


# ---------------------------------------------------------------- sessions
def _h(token):
    return hashlib.sha256(str(token).encode()).hexdigest()


def _read_sessions():
    """sessions.json, or {} when it cannot be read: the broken file is set aside (said loudly) and everyone signs in
    again; nothing else is lost."""
    try:
        d = _read(SESSIONS, "sessions")
    except Broken as e:
        try:
            print(f"accounts: SESSIONS BROKEN ({e}): kept as {_aside(SESSIONS)}; started with none", flush=True)
        except OSError as e2:
            print(f"accounts: SESSIONS BROKEN ({e}): started with none (not set aside: {e2})", flush=True)
        return {}, None
    return d["sessions"], d.get("by")


def _sessions():
    with _lock:
        sig = _sig(SESSIONS)
        if _sess["data"] is None:
            _sess.update(sig=sig, data=_read_sessions()[0], saved=time.time())
        elif sig != _sess["sig"]:
            disk, by = _read_sessions()
            if by != os.getpid():              # another process wrote it: both kept, the later end of each session
                for h, v in disk.items():      # (this process's own write is already all in memory)
                    mine = _sess["data"].get(h)
                    if mine is None or int(v.get("expires", 0)) > int(mine.get("expires", 0)):
                        _sess["data"][h] = v
            _sess["sig"] = sig
        return _sess["data"]


def _save_sessions():
    """Written whole from a snapshot taken under the lock; the write itself is outside it, so a slow or full disk never
    holds a sign-in or a page. A write the disk refuses leaves the sessions in memory (they are the truth), marked to be
    written again, and is said once. Never called with `_lock` held."""
    with _sess_io:
        with _lock:
            s, now = _sessions(), time.time()
            for h in [h for h, v in s.items() if int(v.get("expires", 0)) < now]:
                del s[h]
            snap = {"version": 1, "by": os.getpid(), "sessions": {h: dict(v) for h, v in s.items()}}
            _sess.update(saved=now, dirty=False)
        try:
            with _file_lock(SESSIONS):
                _write(SESSIONS, snap)
        except OSError as e:
            with _lock:
                _sess["dirty"] = True
            _say("sessions", f"accounts: {os.path.basename(SESSIONS)} not written ({e}): kept in memory, written at the next chance")
            return False
        with _lock:
            _sess["sig"] = _sig(SESSIONS)
        _ok("sessions")
        return True


def flush(force=False):
    """What memory holds that the disk does not yet: sessions renewed since the last write (at most every SAVE_EVERY_S,
    from the service's 5 s loop; at once with force, at its stop) and an account change a full disk refused."""
    with _lock:
        users_due = _users["dirty"] and _users["data"] is not None
        sess_due = _sess["dirty"] and _sess["data"] is not None and (force or time.time() - _sess["saved"] >= SAVE_EVERY_S)
    if users_due:
        with _change(soft=True):
            pass
    if sess_due:
        _save_sessions()


def session_new(username, ip):
    """A new sign-in session for the account -> its cookie value (a random UUID)."""
    with _lock:
        name = _find(_load()["users"], username)
        if name is None:
            raise AccountError("no such account")
        token, now, s = str(uuid.UUID(bytes=secrets.token_bytes(16), version=4)), time.time(), _sessions()
        mine = sorted((h for h, v in s.items() if v.get("user") == name), key=lambda h: s[h].get("expires", 0))
        for h in mine[:max(0, len(mine) - MAX_SESSIONS + 1)]:
            del s[h]
        s[_h(token)] = {"user": name, "expires": int(now) + SESSION_S, "ip": ip, "created": now,
                        "of": _load()["users"][name].get("since")}
        _sess["dirty"] = True
    _save_sessions()
    return token


def session_user(token, ip=None):
    """The `/api/auth` data for a session cookie's value, or None: not a session, ended, or its account or pod has
    expired or gone. A valid session gets one more hour from now."""
    if not token or not isinstance(token, str):
        return None
    with _lock:
        s, now = _sessions(), time.time()
        v = s.get(_h(token))
        if v is None:
            return None
        if int(v.get("expires", 0)) < now:
            del s[_h(token)]
            _sess["dirty"] = True
            return None
        u = _load()["users"].get(v.get("user"))
        if u is not None and v.get("of") != u.get("since"):      # opened under another password of this name
            del s[_h(token)]
            _sess["dirty"] = True
            return None
        if u is None or u.get("pod") is None:
            return None
        exp, pexp = _int(u.get("expiration"), -1), _int(u.get("pexpiration"), -1)
        if not (exp < 0 or exp >= now) or not (pexp < 0 or pexp > now):
            return None
        v["expires"] = int(now) + SESSION_S
        if ip:
            v["ip"] = ip
        _sess["dirty"] = True
        due = now - _sess["saved"] > SAVE_EVERY_S
        tenant, lab = _where(u)
        lab = labpath.address(lab)                          # noted before labs were YAML files
        out = {"email": u.get("email"), "folder": u.get("folder"), "lab": lab, "lang": "en", "name": u.get("name"),
               "role": "admin", "tenant": tenant, "html5": u.get("html5"), "username": u["username"]}
    if due:
        _save_sessions()
    if CLOSED[0] and CLOSED[0](out["username"]):       # outside our lock: policy has its own
        return None
    return out


def session_end(token):
    if not token:
        return
    with _lock:
        gone = _sessions().pop(_h(token), None) is not None
        if gone:
            _sess["dirty"] = True
    if gone:
        _save_sessions()


def _where(u):
    """(pod, open lab) the account works in: its own, or the pod it shares (shared_pods.json: a number = that pod with its
    open lab; {"pod", "lab"} = that pod with this account's own open lab)."""
    sig = _sig(SHARED)
    if sig != _shared["sig"]:
        try:
            with open(SHARED) as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        _shared.update(sig=sig, data=d if isinstance(d, dict) else {})
    e = _shared["data"].get(u["username"])
    if e is None:
        return u.get("pod"), u.get("lab")
    try:
        if isinstance(e, dict):
            return int(e["pod"]), e.get("lab")
        pod = int(e)
    except (KeyError, TypeError, ValueError):
        return u.get("pod"), u.get("lab")
    owner = pod_owner(pod)
    return pod, (_load()["users"][owner].get("lab") if owner is not None else u.get("lab"))


def cookie_tokens(header):
    """Every session value a Cookie header carries: a device's page (same host) can set one of either name beside the real
    one, and the first alone signed the person out (Duet's round 3, B2-N4)."""
    found = {k: [] for k in COOKIE_NAMES}
    for part in str(header or "").split(";"):
        k, eq, v = part.strip().partition("=")
        if eq and v and k in found and v not in found[k]:
            found[k].append(v)
    return [v for k in COOKIE_NAMES for v in found[k]]


def cookie_token(header):
    t = cookie_tokens(header)
    return t[0] if t else None


def whoami(cookie_header, ip=None):
    """The signed-in account of a request's Cookie header (either cookie name), or None."""
    for t in cookie_tokens(cookie_header):
        u = session_user(t, ip)
        if u is not None:
            return u
    return None


# ---------------------------------------------------------------- API tokens
def token_new(username, name):
    """A new API token for the account, shown once; only its sha256 is kept."""
    tok = "evp_" + secrets.token_urlsafe(32)
    with _change() as d:
        owner = _find(d["users"], username)
        if owner is None:
            raise AccountError("no such account")
        d["tokens"][_h(tok)] = {"user": owner, "name": str(name or "token")[:40], "created": int(time.time())}
        d["users"][owner].pop("pristine", None)
    return tok


def token_user(token):
    """The account a token was made by, or None (unknown token, or its account is gone)."""
    d = _load()
    t = d["tokens"].get(_h(token)) if token else None
    return t["user"] if t and t.get("user") in d["users"] else None


def tokens_of(username):
    # `id`: the start of the token's hash, so two tokens of one name can be told apart (it cannot be used as a token)
    return [{"id": h[:12], "name": t.get("name"), "created": t.get("created")} for h, t in _load()["tokens"].items() if t.get("user") == username]


def token_revoke(username, name, tid=None):
    """-> the sha256 of each token revoked (the service drops their cached sessions at once: full review 12-06, D15).
    With `tid` (from tokens_of) only that token of the name goes; without, every token of that name."""
    with _change() as d:
        gone = [h for h, t in d["tokens"].items() if t.get("user") == username and t.get("name") == name
                and (not tid or h.startswith(str(tid)))]
        for h in gone:
            del d["tokens"][h]
    return gone


def import_tokens(tokens, once=None, record=True, only=None):
    """Tokens made before the switch (state.json: sha256 -> {user, name, created}), each for an account that exists
    here; one already here is kept. `once`: a name for this source: a second import under that name does nothing (a
    token revoked or an account deleted since then must not come back). `record` False: `once` is not written down by
    this pass (the caller carried no accounts over in it: the accounts these tokens belong to may still come).
    `only`: the accounts whose tokens may come (a restore: the accounts it added). A token of a name deleted here since is
    never given to a new account of that name. -> how many were added."""
    if once and once in (_load().get("imports") or []):
        return 0
    new = {h: t for h, t in (tokens or {}).items() if isinstance(t, dict) and re.fullmatch(r"[0-9a-f]{64}", str(h))}
    once = once if record else None
    if not new and not once:
        return 0
    with _change() as d:
        deleted = set(d.get("deleted") or [])
        fresh = [h for h in new if h not in d["tokens"] and new[h].get("user") in d["users"]
                 and str(new[h].get("user")).casefold() not in deleted and (only is None or new[h].get("user") in only)]
        for h in fresh:
            d["tokens"][h] = {"user": new[h].get("user"), "name": new[h].get("name"), "created": new[h].get("created")}
        if once:
            d.setdefault("imports", []).append(once)
    return len(fresh)


# ---------------------------------------------------------------- the door other modules already use
_NAME = r"'([^'\\]*)'"


def _null(v):
    return "NULL" if v is None else str(v)


def sql(query):
    """The queries twinax's modules send to the account store (policy, auto, term, live), answered from
    this store in the shape the `mysql` client gave: rows of text, NULL as "NULL". Anything else raises NoSuchQuery: a
    new query is a new function here, never a guess."""
    q = re.sub(r"\s+", " ", str(query)).strip().rstrip(";").strip()
    d = _load()["users"]
    names = sorted(d, key=lambda n: (n.casefold(), n))
    m = re.fullmatch(rf"select (username|folder) from users where username={_NAME}", q, re.I)
    if m:
        name = _find(d, m.group(2))
        return [[_null(d[name].get(m.group(1).lower()))]] if name is not None else []
    if re.fullmatch(r"select username from users( order by username)?", q, re.I):
        return [[n] for n in names]
    if re.fullmatch(r"select username, folder, email, name from users order by username", q, re.I):
        return [[n, _null(d[n].get("folder")), _null(d[n].get("email")), _null(d[n].get("name"))] for n in names]
    if re.fullmatch(r"select id, username from pods", q, re.I):
        return [[str(d[n]["pod"]), n] for n in names if d[n].get("pod") is not None]
    m = re.fullmatch(rf"select id from pods where username={_NAME}", q, re.I)
    if m:
        name = _find(d, m.group(1))
        return [[str(d[name]["pod"])]] if name is not None and d[name].get("pod") is not None else []
    m = re.fullmatch(r"select username from pods where id=(-?\d+)", q, re.I)
    if m:
        owner = pod_owner(int(m.group(1)))
        return [[owner]] if owner is not None else []
    if re.fullmatch(r"delete from pods where username not in \(select username from users\)", q, re.I):
        return []                              # a pod is part of its account here: none is ever left behind
    raise NoSuchQuery(q[:80])


def admin_cli(argv, ask=None):
    """python3 accounts.py admin NAME, as root on the server: the way back in when no admin can sign in. NAME becomes an
    admin account, or gets a new password and the admin role when it is there, and no end (an account whose time was over
    still could not sign in: readers 12-15, R2). -> the sentence to print; SystemExit with a sentence when nothing was changed."""
    if ask is None:
        import getpass
        ask = getpass.getpass
    if len(argv) != 2 or argv[0] != "admin":
        raise SystemExit("usage: python3 accounts.py admin NAME   (makes NAME an admin account, or gives it a new password)")
    who, pw = argv[1], ask("New password: ")
    if not pw or pw != ask("Again: "):
        raise SystemExit("the two passwords differ: nothing changed")
    rights = os.path.join(os.path.dirname(PATH), "policy.json")
    with _file_lock(rights):                       # policy.writing()'s lock file: the service may write it at the same time
        try:
            with open(rights) as f:
                d = json.load(f)
        except FileNotFoundError:
            d = None                               # no rights file yet: every account is an admin
        except (OSError, ValueError) as e:         # read before anything is changed: a damaged file stops it all
            raise SystemExit(f"{rights} cannot be read ({e}): nothing changed; repair or restore it first")
        if d is not None and not (isinstance(d, dict) and isinstance(d.get("users", {}), dict)):
            raise SystemExit(f"{rights} is not a rights file: nothing changed; repair or restore it first")
        shown = user(who)
        who = shown["username"] if shown else who  # the name as stored: "Bob" for the account `bob`
        tmp = f"{rights}.{os.getpid()}.tmp"
        try:
            if d is not None:                      # made first: a full disk stops it before the account is touched
                had = d.setdefault("users", {}).get(who)
                d["users"][who] = {**{k: v for k, v in (had if isinstance(had, dict) else {}).items() if k not in ("valid_from", "valid_to")},
                                   "role": "admin"}
                with open(tmp, "w") as f:
                    json.dump(d, f, indent=1)
                os.chmod(tmp, 0o644)
            if shown is None:
                add(who, pw, name="Administrator")
            else:
                with _change() as s:               # the password and the end in one write: both or neither
                    if who not in s["users"]:      # deleted by the service since
                        raise AccountError(f"{who} is not an account any more")
                    s["users"][who].update(password=_hash(pw), since=_since(), expiration=-1)
                    s["users"][who].pop("pristine", None)
                _end_sessions_of({who})
        except (AccountError, OSError) as e:
            raise SystemExit(f"{e}: nothing changed")
        else:
            if d is not None:
                try:
                    os.replace(tmp, rights)
                except OSError as e:
                    raise SystemExit(f"{who}'s password is changed, but {rights} could not be written ({e}): run the command again")
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
    return f"{who} can sign in as an admin"


if __name__ == "__main__":
    print(admin_cli(sys.argv[1:]))

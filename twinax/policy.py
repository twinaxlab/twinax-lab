"""User roles, folder locks, quotas and account validity.

twinax keeps a policy per user in policy.json; its API (the compatibility API for old clients included: eveapi Backend.decide) asks
decide() before each request.

Roles
  admin   everything
  editor  build and run labs; no user management, no server settings (admin pages)
  user    open and run labs (start, stop, wipe, consoles); cannot change topology, configs or files
Per user: folder lock (only their own folder plus /Shared), RAM and CPU quotas for running nodes, valid_from / valid_to.
"""
import contextlib, copy, fcntl, json, logging, os, posixpath, re, shutil, sys, threading, time

import core
import labpath as labfiles
from core import Fail, EXTRA_ROUTES

POLICY = core.DATA + "/policy.json"
LOCK = threading.RLock()       # policy.json is read, changed and written whole under it (the tick, users_set)
log = logging.getLogger("twinax.policy")
ROLES = ("admin", "editor", "user")
SHARED = "/Shared"
_cache = {"at": 0, "mtime": None, "data": {"users": {}}}


def _stamp(path):
    """Which copy of the file this is: every save is a new file (a new inode), so two saves within one tick of the file
    clock still differ; the time alone did not (review 12-11 round 9, item 1)."""
    st = os.stat(path)
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def load():
    try:
        m = _stamp(POLICY)
    except OSError:
        return {"users": {}}
    if m != _cache["mtime"]:
        try:
            with open(POLICY) as f:
                d = json.load(f)
            if not isinstance(d, dict) or not isinstance(d.get("users", {}), dict):
                raise ValueError("not a list of accounts")
            d.setdefault("users", {})
            if _cache["mtime"] is None and not os.path.exists(POLICY + ".prev"):
                _keep_prev()
            _cache.update(mtime=m, data=d)
        except (OSError, ValueError) as e:
            if _cache["mtime"] is None:              # damaged when the service starts (final audit B-04: every account was an admin)
                return _from_prev(m, e)
    return _cache["data"]


def _keep_prev():
    """The file as it is now, kept beside it as the one to start from when it is damaged."""
    with contextlib.suppress(OSError):
        tmp = f"{POLICY}.prev.{os.getpid()}.tmp"
        shutil.copy2(POLICY, tmp)
        os.replace(tmp, POLICY + ".prev")


def _from_prev(m, why):
    try:
        with open(POLICY + ".prev") as f:
            d = json.load(f)
        d["users"].get("")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        if _entries.get("lost") != m:                # said once per state of the file, not at every request
            log.error("policy.json cannot be read (%s) and no copy of it is kept: every account has the lowest role until it is repaired", why)
        _entries["lost"] = m
        return {"users": {}, "entries_written": True, "unreadable": True}      # write_entries is not done: it waits for the repair
    log.error("policy.json cannot be read (%s): the copy before its last change is used", why)
    _cache.update(mtime=m, data=d)
    return d


def save(d):
    tmp = f"{POLICY}.{os.getpid()}.tmp"         # its own name per process: two never write one file (review 12-11 r8, item 2)
    try:
        with open(tmp, "w") as f:
            json.dump(d, f, indent=1)
        os.chmod(tmp, 0o644)
        if read_file() is not None:             # never a damaged one over the good copy
            _keep_prev()
        m = _stamp(tmp)                         # a rename keeps the inode and the time: this copy's own stamp
        os.replace(tmp, POLICY)
        _cache.update(mtime=m, data=d)          # this process reads what it just wrote, never an older cached copy
    except BaseException:
        with contextlib.suppress(OSError):        # a full disk: no file per process left behind
            os.remove(tmp)
        raise


_flock = {"held": 0, "said": False}


@contextlib.contextmanager
def writing():
    """One writer of policy.json at a time, across processes too (the service, the move-in copy step, the rescue command
    in accounts.py, which takes the same <file>.lock): every read-change-save runs inside it and reads the file fresh
    (fresh()), never the cache another process's write made stale (review 12-11 round 8, item 2). Nested takes in this
    process are one hold. A lock file that cannot be made never stops a change: this process goes on alone, said once."""
    with LOCK:
        if _flock["held"]:
            _flock["held"] += 1
            try:
                yield
            finally:
                _flock["held"] -= 1
            return
        fd = None
        try:
            fd = os.open(POLICY + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as e:
            if fd is not None:
                os.close(fd)
                fd = None
            if not _flock["said"]:
                log.error("policy.json.lock not taken (%s): written without it", e)
            _flock["said"] = True
        _flock["held"] = 1
        try:
            yield
        finally:
            _flock["held"] = 0
            if fd is not None:
                os.close(fd)


def fresh():
    """policy.json read now, for a change (inside writing()); when it cannot be read, a copy of the last good one this
    process read, and none read: OSError, never rewritten (an empty start written over it dropped every entry and
    entries_written, and the next tick made every account an admin: review 12-11 round 10, item 1)."""
    d = read_file()
    if d is None and os.path.exists(POLICY):
        if _cache["mtime"] is None:
            raise OSError("policy.json cannot be read: not rewritten (repair or restore it)")
        d = copy.deepcopy(_cache["data"])
    elif d is None:
        d = {}
    d.setdefault("users", {})
    return d


def rule(username):
    return load()["users"].get(username)


def no_entry():
    """The rule of an account with no entry (audit CB-10): "user", the lowest role, once every account that existed got its
    own entry (entries_written); until then "admin" for every account. A half-created account (made
    in the account store, its entry not written yet) is then never a full admin."""
    return {"role": "user"} if load().get("entries_written") else None


def read_file():
    """policy.json as it is on disk now; None when it is missing or cannot be read."""
    try:
        with open(POLICY) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and isinstance(d.get("users", {}), dict) else None


def _bringing(had):
    """The entries as they were before an import gives its own ahead of the accounts, written down first: a kill between
    the two is undone by recover_bringing (a fresh server's only administrator was left a "user")."""
    with writing():
        if os.path.exists(POLICY) and read_file() is None:
            return                                        # unreadable: nothing is given ahead either (add_entries)
        d = fresh()
        if d.pop("bringing", None) is not None or had:
            if had:
                d["bringing"] = had
            save(d)


def recover_bringing():
    """An import that was killed before its accounts came: each entry it gave ahead of an account that is not there goes
    back to what it was. Under the policy lock, which the import holds to its end: never one that still runs."""
    import accounts
    with writing():
        had = (read_file() or {}).get("bringing")
        if isinstance(had, dict):
            here = accounts.taken_names()
            put_back({n: e for n, e in had.items() if n.rstrip(" ").casefold() not in here})
            _bringing(None)


def keep_live_entries(live, names=None):
    """After a restore of an older backup put its policy.json in place while the live accounts were kept (review D7): each
    live account keeps its live entry (role, folder lock, quotas), and a live `entries_written` stays (without it the next
    tick gave every account with no entry the admin role; with the backup's, an admin made since became "user"). The
    backup's entries stay for the accounts it brings. `names`: the live accounts (accounts.taken_names): an entry of a
    deleted or made-up account is not kept, the account the backup brings under that name takes the backup's (a locked
    "user" of the backup became an administrator). -> the names whose entry was put back. An unreadable file is never
    rewritten."""
    lu = {n: r for n, r in ((live or {}).get("users") or {}).items() if names is None or str(n).rstrip(" ").casefold() in names}
    with writing():
        d = read_file()
        if d is None:
            if os.path.exists(POLICY):
                return []
            d = {}
        users = d.setdefault("users", {})
        back = sorted(n for n, r in lu.items() if users.get(n) != r)
        for n in back:
            users[n] = lu[n]
        mark = bool((live or {}).get("entries_written")) and not d.get("entries_written")
        if mark:
            d["entries_written"] = True
        if back or mark:
            save(d)
        return back


def add_entries(names, role="admin", rights=None, over=False):
    """Accounts brought in whole (a restore of an older backup): each without an entry gets the role it had there (every
    account of the old platform was an admin), never the no-entry default "user" (full review 12-06, D10); `rights`
    {name: the entry the old server's own policy.json gave it} wins for a name it holds: role, folder lock, home, limits
    (audit 12-13, E3-01: the move-in made a locked "user" an administrator). A role this version does not know is
    "user". `over`: an entry already there is replaced (bring_accounts), all (True) or those named. -> the names given one. An unreadable policy.json
    is never rewritten: nothing is given then (a caller that needs the entries checks them with missing_entries)."""
    with writing():
        if os.path.exists(POLICY) and read_file() is None:
            return []
        d = fresh()
        users = d["users"]
        new = [n for n in names if n not in users or over is True or over and n in over]
        for n in new:
            old = (rights or {}).get(n)
            if isinstance(old, dict):
                role_there = old.get("role", "admin")          # an entry that names none was an administrator's (role_of)
                users[n] = {**copy.deepcopy(old), "role": role_there if role_there in ROLES else "user"}
            else:
                users[n] = {"role": role}
        if new:
            save(d)
        return new


def set_role(name, role):
    """A new account's entry: the role it was made with, assigned, never kept from an entry left under its name (a
    deleted account's, or one given ahead by a move-in a hard kill cut) (CB-10 r3 item 3)."""
    with writing():
        d = fresh()
        d["users"][name] = {"role": role}
        save(d)


def missing_entries(names):
    """The names with no entry in policy.json as it is on disk now (all of them when it cannot be read)."""
    d = read_file()
    return [n for n in names if d is None or n not in (d.get("users") or {})]


def put_back(entries):
    """{name: the entry it had before one was given ahead of an account that then did not come, None for none}."""
    with writing():
        d = read_file()
        if d is None:
            return
        users, was = d.setdefault("users", {}), copy.deepcopy(d.get("users"))
        for n, e in entries.items():
            users.pop(n, None)
            if e is not None:
                users[n] = e
        if users != was:
            save(d)


def bring_accounts(rows, own=False):
    """An old server's accounts into the store (the move-in copy step, the old-database switch), each with the admin
    role it had there, or the rights its row names (`rights`). `own`: the rights file here is that server's own (a server
    upgraded in place: its accounts only change stores): its entries stand, and an account without one is what it was under
    that file, a "user" once every account had been given its entry (Duet's round 3, B2-03). From another server, an entry
    already here under the name of an account that is brought is a deleted or made-up account's: the brought rights take its
    place (E3-N3: a locked "user" took over a fresh install's admin entry).
    The entry comes FIRST and is checked: an account never exists without it, and a failure (a full disk, an unreadable policy.json) brings nothing, so a rerun brings them all with their
    entries (review 12-11 round 8, item 1: written after the store, a cut left them "kept" and "user" for good).
    Entries given ahead for a name that did not come are taken back. The whole of it holds the policy lock: two imports at
    once (the copy step and the old-database switch) run one after the other, so one's clean-up never takes back an entry
    the other's account then needs (round 9, item 3). Lock order: policy, then accounts (no accounts code takes policy's).
    -> accounts.import_users's answer."""
    import accounts
    from movein.common import platform_role
    fold = lambda n: str(n).rstrip(" ").casefold()
    with writing():
        recover_bringing()                            # what an earlier one left when it was killed
        taken, names, rights = accounts.taken_names(), {}, {}
        live = read_file() or {}
        # the mark covers the old accounts only when it was written with them there: on a fresh install whose old database
        # answered late it was written for the made-up account alone (write_entries says so), and says nothing of them
        # (review 12-11 rounds 7, 8)
        made_up = live.get("made_up_only")
        covered = own and live.get("entries_written") and not made_up
        # and the entry that mark gave the made-up account is not the old account's of its name (readers 12-15, M6: an old
        # "admin" that was a "user" there was an administrator); one the old server's own file had stands
        over = True if not own else made_up if isinstance(made_up, list) else ()
        for r in rows:                                # the names import_users will add: valid, new or in place of a made-up one
            n = str(r.get("username") or "")
            if n and accounts.USER_OK.fullmatch(n) and fold(n) not in taken:
                names.setdefault(fold(n), n)
                if isinstance(r.get("rights"), dict):  # the old server's own entry for it (move-in, E3-01)
                    rights.setdefault(names[fold(n)], r["rights"])
                elif not covered and platform_role(r.get("role")) != "admin":     # what it was there, never more
                    rights.setdefault(names[fold(n)], {"role": platform_role(r.get("role"))})
        want, given, got = sorted(names.values()), [], None
        there = live.get("users") or {}
        had = {n: there.get(n) for n in want}
        try:
            _bringing({n: had[n] for n in want})
            given = add_entries(want, role="user" if covered else "admin", rights=rights, over=over)
            missing = missing_entries(want)
            if missing:
                raise OSError(f"policy.json: the admin role could not be given to {', '.join(missing)}: no account brought")
            got = accounts.import_users(rows)
            got["no_admin"] = not managers()
            return got
        finally:
            # an entry given ahead stays only for an account this import brought: one "kept" (made meanwhile through
            # the API, with its own role or none) never gets the admin entry (round 10, item 3); cut before the import
            # answered (an error, a signal: the store is written whole or not at all), the store says what came
            came = {fold(n) for n in got["added"] + got.get("replaced", [])} if got is not None else accounts.taken_names()
            put_back({n: had[n] for n in given if fold(n) not in came})     # (a made-up account that is still there did not come)
            with contextlib.suppress(OSError):            # the note left behind: the next tick reads it and drops it
                _bringing(None)


def write_entries():
    """Once: every existing account without an entry gets the role it has today (admin), then the default turns to "user".
    True when done (a tick retries while the account store cannot be read)."""
    with LOCK:                                            # every tick: the cached look, no file lock
        d = load()
        if d.get("entries_written") and not d.get("unreadable"):
            _entries["unreadable"] = False                # readable again: a later fault is said again
            _no_admin_said()
            return True
    with writing():
        if os.path.exists(POLICY):
            try:
                with open(POLICY) as f:
                    json.load(f)
            except (OSError, ValueError) as e:            # never rewritten from an unreadable copy (review round 3, item 6)
                if not _entries.get("unreadable"):        # said once per state, not every 5 s (round 4, item 3)
                    log.error("policy.json cannot be read (%s): accounts are not given their entries until it is repaired", e)
                _entries["unreadable"] = True
                return False
        _entries["unreadable"] = False
        try:
            names = [r[0] for r in core.sql("select username from users") if r and r[0]]
        except Exception:
            return False
        if not names:                                     # an unseeded install: the first account made later stays admin
            return False
        d = fresh()                                       # as it is now: another process may have written since
        users = d["users"]
        given = [n for n in names if n not in users]
        for n in given:
            users[n] = {"role": "admin"}
        d["entries_written"] = True
        if _made_up_only():
            d["made_up_only"] = given or True
        save(d)
        return True


def _made_up_only():
    """Is the account the service made up itself the only one? Then the mark says nothing of an old server's accounts that
    come later (bring_accounts), whatever entries its rights file holds (readers 12-15, M5: a file that named only a
    locked user made that server's administrators users)."""
    try:
        import accounts
        return accounts.pristine()
    except Exception:
        return False


def managers():
    """The accounts that can manage the server now: the admin role, in its time, and able to sign in. Only accounts that
    exist: an entry outlives its account. An entry that cannot be judged (not an object, a date that is text) is none: it
    failed a restore that was done (readers 12-15, R5)."""
    import accounts

    def manages(n):
        try:
            return role_of(n) == "admin" and valid_now(rule(n) or {})
        except (TypeError, AttributeError):
            return False
    return [n for n in accounts.can_sign_in() if manages(n)]


MAKE_ADMIN = f"python3 {os.path.join(os.path.dirname(os.path.abspath(__file__)), 'accounts.py')} admin NAME"


def _no_admin_said():
    """A self-check: entries written and nobody can manage the server (said once per state)."""
    try:
        none = not managers()
    except Exception:                                     # the account store cannot be read now: it says so itself
        return
    if none and not _entries["said"]:
        log.error("no account that can sign in is an administrator: give one the role, as root, with `%s`", MAKE_ADMIN)
    _entries["said"] = none


def _entries_tick():
    if load().get("bringing"):
        recover_bringing()
    write_entries()                                       # every tick: one stat once written; a restored old file is migrated


_entries = {"said": False}
if getattr(core, "TICKS", None) is not None:      # the service's 5 s loop (a stand-in core in some tests has none)
    core.TICKS.append(_entries_tick)


def role_of(username):
    r = rule(username) or no_entry()
    return r.get("role", "admin") if r else "admin"


def valid_now(r):
    now = time.time()
    return not ((r.get("valid_from") and now < r["valid_from"]) or (r.get("valid_to") and now > r["valid_to"]))


def _closed(name):
    """Outside the days its page gives the account? An entry that cannot be judged closes nobody out, and an administrator
    stays while no other one is in their days: nobody could manage the server."""
    import accounts
    try:
        return not valid_now(rule(name) or {}) and (role_of(name) != "admin" or any(
            role_of(n) == "admin" and valid_now(rule(n) or {}) for n in accounts.users()))
    except (TypeError, AttributeError):
        return False


if getattr(core, "TICKS", None) is not None:      # the service: sign-ins, sessions and tokens ask it (accounts.account_valid)
    import accounts as _accounts
    _accounts.CLOSED = [_closed]


# ---------------------------------------------------------------- the decision the API asks for
EDIT = re.compile(r"^/api/(labs|folders|import)(/|$)")     # an import makes labs: a change too (audit 12-13, B2-11)
NODE_START = re.compile(r"^/api/labs(?P<lab>/.+?\.(?:unl|yaml))/nodes(?:/(?P<node>\d+))?/start$")


def labpath(path):
    """The folder a request is about, judged as the filesystem will read it: the whole rest normalised first
    ("/alice/x.unl/../../bob" is /bob); a lab is judged by the folder that holds it ("/alice.unl" is a lab at the root,
    not /alice: batch 3 round 2). -> (folder, is_lab), or None for any other path."""
    m = re.match(r"^/api/(labs|folders)(/.*)\Z", path, re.S)
    if not m:
        return None
    n = _norm(m.group(2))
    lab = re.match(r"^(.*?\.(?:unl|yaml))(?:/|\Z)", n, re.S) if m.group(1) == "labs" else None
    if lab:
        d = posixpath.dirname(lab.group(1))
        return ("" if d == "/" else d), True
    return n, False


def _in_lock(p, is_lab, home, pinned):
    """A folder listing of the root is always allowed; a lab at the root is inside only a
    pinned "/"."""
    if not is_lab and p in ("", "/"):
        return True
    return _inside(p or "/", home, pinned) if p else (pinned and home == "/")


def listing_filter(username, folder):
    """For a folder-locked account: shown(path, is_lab) for each entry of a folder listing, so a listing of the root
    shows only the folders on the way to its own one and Shared, never the names of other people's folders and labs
    (look audit prep 12-14). None: the account sees every entry (no lock, an admin, no rule)."""
    r = rule(username) or no_entry()
    if not r or r.get("role", "admin") == "admin" or not r.get("folder_lock"):
        return None
    home, pinned = home_of(r, folder)

    def shown(p, is_lab):
        if is_lab:
            d = posixpath.dirname(p)
            return _in_lock("" if d == "/" else d, True, home, pinned)
        # the folders above a pinned home only: an unpinned home is the last folder listed, so listing one above would widen it
        return _inside(p, home, pinned) or (pinned and (home + "/").startswith(p.rstrip("/") + "/"))
    return shown


def home_of(r, folder):
    """The folder a locked account keeps to: the one pinned in its rule when the admin set the lock (batch 2 review, 12-04:
    sign-in rewrites the account's folder to the last folder viewed, so the account could move its own "home"). Only for an old rule
    without one, the folder the API passes. A pinned "/" is the whole tree (the admin chose it); an unpinned "/" is not."""
    pinned = str(r.get("home") or "")                 # a hand-edited non-string never raises (that made the hook fail open)
    if pinned:
        if not pinned.strip("/"):                     # only slashes: the admin chose the whole tree
            return "/", True
        n = _norm(pinned)
        return (n, True) if n else ("/", False)       # "/." is not the whole tree: Shared only (batch 3 round 2)
    return ((folder or "/").rstrip("/") or "/"), False


def _norm(p):
    """A lab or folder path as the filesystem will read it: one leading slash, no "..", no doubled slash; "" for the root."""
    q = posixpath.normpath("/" + str(p or "").lstrip("/"))
    return "" if q == "/" else q


def _inside(p, home, pinned):
    if home == "/":                                   # an unpinned "/" is Shared only ("//bob" starts with "/" + "/")
        return pinned or p == SHARED or p.startswith(SHARED + "/")
    return p == home or p.startswith(home + "/") or p == SHARED or p.startswith(SHARED + "/")


def folder_ok(username, folder, lab):
    """(allowed, reason): the folder lock for twinax's own routes, which act on `?lab=` or the open lab (audit M-14, 12-04: only
    the /api paths went through decide(), so a locked account read and ran any lab through twinax); then the lab's own list
    of who may use it (rights per lab): a lab not shared with the account is refused and left out of its lists."""
    ok, why = _folder_ok(username, folder, lab)
    n = _norm(lab)
    if ok and labfiles.names_lab(n):
        why = lab_refusal(username, n, "view")
        ok = why is None
    return ok, why or ""


def _folder_ok(username, folder, lab):
    r = rule(username)
    if not r or r.get("role", "admin") == "admin" or not r.get("folder_lock"):
        return True, ""
    n = _norm(lab)                                             # "//bob", "/alice/../bob": as they will be used
    is_lab = labfiles.names_lab(n)
    p = posixpath.dirname(n) if is_lab else n                  # a lab by the folder that holds it ("/alice.unl": the root)
    p = "" if p == "/" else p
    home, pinned = home_of(r, folder)
    if _in_lock(p, is_lab, home, pinned):
        return True, ""
    return False, f"you can only use your own folder ({home}) and {SHARED}"


def decide(username, folder, tenant, method, path, body):
    """(allowed, reason). Called for every API request of a user (no entry: no_entry())."""
    fr = getattr(core, "firstrun", None)                 # the default account with its default password: only its own password
    try:                                                 # change goes through (audit CB-08 part 1, D20)
        st = fr() if fr else None
    except Exception:
        st = None
    if st and st.get("default") and username == st.get("user") and not (method == "PUT" and path == f"/api/users/{username}"):
        return False, getattr(core, "FIRSTRUN_SAY", "choose your own password first")
    r = rule(username) or no_entry()
    if not r:
        return True, ""
    if not valid_now(r):
        return False, "this account is not valid at this time"
    role = r.get("role", "admin")
    if role == "admin":
        return quota_ok(r, tenant, method, path)
    if method == "PUT" and path.lower() == f"/api/users/{username}".lower():
        return True, ""                                 # its own password (audit 12-08, M39); the API takes nothing else from it
    if path.startswith("/api/users") or path.startswith("/api/status") and method == "DELETE" or path.startswith("/api/update") \
            or path.startswith("/api/cpulimit") or path.startswith("/api/uksm") or path.startswith("/api/ksm") or path.startswith("/api/logs"):
        return False, "your role does not allow server or user administration"
    if r.get("folder_lock"):
        if any(ord(ch) < 0x20 for ch in path):         # a decoded newline made the path match nothing (batch 3, item 2)
            return False, "this path cannot be used"
        got = None if method == "DELETE" and path == "/api/labs/close" else labpath(path)   # closing one's own lab
        home, pinned = home_of(r, folder)
        on_the_way = pinned and method == "GET" and path.startswith("/api/folders/") and got is not None and not got[1] \
            and got[0] not in ("", "/") and (home + "/").startswith(got[0].rstrip("/") + "/")   # a folder above its home:
        if got is not None and not on_the_way and not _in_lock(got[0], got[1], home, pinned):   # listed (filtered), never written
            return False, f"you can only use your own folder ({home}) and {SHARED}"
        for bp in body or []:                           # a folder or lab named in the request's body (create, move, clone,
            if not str(bp).startswith("/"):             # export, import: the M-14 note on body-addressed writes); a value
                continue                                # that is not a path is not judged as one (review 6 r3, item 1)
            n = _norm(bp)
            is_lab = labfiles.names_lab(n)
            p = posixpath.dirname(n) if is_lab else n
            if not _in_lock("" if p == "/" else p, is_lab, home, pinned) or (not is_lab and not n and not (pinned and home == "/")):   # a write at the root: only the whole tree
                return False, f"you can only use your own folder ({home}) and {SHARED}"
    if role == "user" and method in ("POST", "PUT", "DELETE") and EDIT.match(path):
        if not (path == "/api/labs/close" or re.search(r"/nodes(/\d+)?/(start|stop|wipe)$", path)):   # an export rewrites the saved configs (D2-08)
            return False, "your role can run labs but not change them"
    for bp in body or []:                               # a lab named in the body (clone, export): at least looked at
        n = _norm(bp) if str(bp).startswith("/") else ""
        why = lab_refusal(username, n, "view") if n and labfiles.names_lab(n) else None
        if why:
            return False, why
    lab = lab_of(path)
    if lab:                                             # rights per lab: look, run its devices, change it
        need = "run" if re.search(r"/nodes(/\d+)?/(start|stop|wipe)$", path) else "view" if method == "GET" else "edit"   # the API starts with a GET
        why = lab_refusal(username, lab, need)
        if why:
            return False, why
    return quota_ok(r, tenant, method, path)


def quota_ok(r, tenant, method, path):
    m = NODE_START.match(path)
    if not m or not (r.get("ram_mb") or r.get("cpus")):
        return True, ""
    lab = labfiles.address(m.group("lab"))       # the API's own `.unl` address: what ran there was counted a second time (Duet B-501)
    return quota_for(r, tenant, lab, [m.group("node")] if m.group("node") else list(core.lab_nodes(lab)))


def _asked(tenant):
    """(lab id, node) of this user's starts that were let through and are not done yet (in flight or queued in the ordered
    start: live.claimed). They count as used: two single starts a second apart both passed before, the first one not
    running yet (fixes3 review, item 8). Never raises."""
    live = sys.modules.get("live")
    try:
        return set(live.claimed(tenant)) if live is not None and hasattr(live, "claimed") else set()
    except Exception:
        return set()


def _use(tenant, lab):
    """(this lab's nodes, the (lab file, node) pairs in use, RAM used, CPUs used) for the quota: every device of this user
    on every builder and machine (core.running_of) and its starts under way."""
    files, nodes_of = {}, {}

    def path(lab_id):
        if lab_id not in files:
            files[lab_id] = os.path.normpath(core.lab_paths([lab_id]).get(lab_id) or "/")
        return files[lab_id]

    def nodes(p):
        if p not in nodes_of:
            nodes_of[p] = core.lab_nodes(p) if p != "/" else {}
        return nodes_of[p]
    used = {(path(l), str(n)) for l, n in core.running_pairs(tenant)} | {(path(l), str(int(n))) for l, n in _asked(tenant)}
    ram = sum(int((nodes(p).get(n) or {}).get("ram") or 0) for p, n in used)
    cpu = sum(_cost(nodes(p), n)[1] for p, n in used)
    return core.lab_nodes(lab), used, ram, cpu


def _judge(r, used_ram, used_cpu, add_ram, add_cpu, names=()):
    # the refusal names what it refuses (Duet C:13: "this needs" left the user guessing which device)
    names = [x for x in names if x]
    who = "this needs" if not names else (", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
                                          + (" needs" if len(names) == 1 else " need"))
    if r.get("ram_mb") and used_ram + add_ram > r["ram_mb"]:
        return False, f"RAM quota: {used_ram} MB in use, {who} {add_ram} MB more, the limit is {r['ram_mb']} MB"
    if r.get("cpus") and used_cpu + add_cpu > r["cpus"]:
        return False, f"CPU quota: {used_cpu} CPUs in use, {who} {add_cpu} more, the limit is {r['cpus']}"
    return True, ""


def _cost(nodes, n):
    a = nodes.get(n) or {}
    return int(a.get("ram") or 0), (int(a.get("cpu") or 1) if a.get("type") != "vpcs" else 0)


def quota_for(r, tenant, lab, want):
    """(allowed, reason) for starting the nodes `want` (ids) of lab file `lab` under the user's rule `r`. What runs is every
    device of this user on every builder and machine (core.running_of) and its starts under way (_asked), not only
    one builder's devices."""
    if not r or not (r.get("ram_mb") or r.get("cpus")):
        return True, ""
    nodes, used, used_ram, used_cpu = _use(tenant, lab)
    me = os.path.normpath(lab)
    ids = [n for n in (str(int(n)) for n in want) if (me, n) not in used]
    add = [_cost(nodes, n) for n in ids]
    return _judge(r, used_ram, used_cpu, sum(a[0] for a in add), sum(a[1] for a in add),
                  [(nodes.get(n) or {}).get("name") for n in ids])


def start_allowed(username, tenant, lab, nodes):
    """The engine's start asks this before every start, whoever makes it (the lab's buttons, a group, the schedule, the
    reset, the supervisor's replays): (allowed, reason), the same rule and sentence as the start API (gap G1)."""
    r = rule(username)
    if not r:
        return True, ""
    return quota_for(r, tenant, lab, nodes)


def start_split(username, tenant, lab, nodes):
    """A start nobody waits on (a replay after a reboot, the schedule): judged device by device, in order, each one let
    through while it fits. -> {node: reason} for the ones that do not (all-or-nothing per lab before: one device over the
    quota kept the whole lab down after a reboot, fixes3 review, item 8)."""
    r = rule(username)
    if not r or not (r.get("ram_mb") or r.get("cpus")):
        return {}
    lab_nodes, used, ram, cpu = _use(tenant, lab)
    me, out = os.path.normpath(lab), {}
    for n in nodes:
        k = str(int(n))
        if (me, k) in used:
            continue
        add_ram, add_cpu = _cost(lab_nodes, k)
        ok, why = _judge(r, ram, cpu, add_ram, add_cpu, [(lab_nodes.get(k) or {}).get("name")])
        if ok:
            ram, cpu = ram + add_ram, cpu + add_cpu
            used.add((me, k))
        else:
            out[n] = why
    return out


# ---------------------------------------------------------------- rights per lab (F32)
# A lab may carry its own list (policy.json "labs", by lab id, so it follows the lab through a rename or a move): its owner,
# a level per named account and one for everyone else. A lab with no list is used as the role and folder lock allow, as
# before. The role stays the ceiling (a "user" never changes a lab, whatever its list says) and an administrator is never limited.
LEVELS = ("none", "view", "run", "edit", "admin")        # each one allows what those before it allow
SAY = {"none": "this lab is not shared with you", "view": "you can only look at this lab",
       "run": "you can run this lab, not change it", "edit": "only this lab's owner and its admins choose who uses it"}


def lab_of(path):
    """The lab an API path is about ("/api/labs/a/x.yaml/nodes/3" -> "/a/x.yaml"), as the filesystem will read it; else None."""
    m = re.match(r"^/api/labs(/.*)\Z", path, re.S)
    lab = re.match(r"^(.*?\.(?:unl|yaml))(?:/|\Z)", _norm(m.group(1)), re.S) if m else None
    return lab.group(1) if lab else None


def _labs(d):
    """The "labs" part of a policy.json read: a map, or an empty one when it is missing or damaged (never a crash: each lab
    then has no list, as before rights per lab)."""
    labs = d.get("labs")
    return labs if isinstance(labs, dict) else {}


def lab_rights(lab_id):
    e = _labs(load()).get(str(lab_id or ""))
    return e if isinstance(e, dict) else None


def lab_level(username, lab):
    """The account's level on a lab (its path under the labs folder), or None: an administrator, or a lab with no list."""
    if not _labs(load()) or role_of(username) == "admin":          # no list anywhere: never a lab file read
        return None
    e = lab_rights(core._file_lab_id(lab))
    if not e:
        return None
    if username == e.get("owner"):
        return "admin"
    users = e.get("users") if isinstance(e.get("users"), dict) else {}
    lv = users.get(username, e.get("everyone"))
    return lv if lv in LEVELS else "none"


def lab_refusal(username, lab, need):
    """None when the account may do `need` on the lab, else the sentence that refuses it."""
    lv = lab_level(username, lab)
    return None if lv is None or LEVELS.index(lv) >= LEVELS.index(need) else SAY[lv]


def lab_right(username, lab, need):
    return lab_refusal(username, lab, need) is None


def _manages(username, lab):
    """An administrator; or, the role allowing changes, the lab's owner or one of its admins; anyone who may change a lab
    with no list yet (and becomes its owner)."""
    role = role_of(username)
    return role == "admin" or role != "user" and lab_level(username, lab) in (None, "admin")


def rights_get(c):
    lab = core.need_lab(c.user)
    who = c.user.get("username", "")
    e = lab_rights(core._file_lab_id(lab)) or {}
    out = {"lab": lab, "level": lab_level(who, lab), "manage": _manages(who, lab), "listed": bool(e),
           "owner": e.get("owner"), "everyone": e.get("everyone", "none"), "users": dict(e.get("users") or {})}
    if out["manage"]:                                   # the accounts it can name
        out["accounts"] = [row[0] for row in core.sql("select username from users order by username") if row]
    return out


def rights_set(c):
    """{everyone, users: {name: level}} sets the open lab's list; {clear: true} takes it away (the lab is used as before)."""
    lab = core.need_lab(c.user)
    who = c.user.get("username", "")
    if not _manages(who, lab):
        raise Fail(403, SAY["edit"])
    lab_id = core._file_lab_id(lab)
    if not lab_id:
        raise Fail(404, f"lab {lab} not found")
    b = c.body if isinstance(c.body, dict) else {}
    if not b.get("clear"):
        everyone = str(b.get("everyone") or "none")
        if everyone not in LEVELS[:4]:
            raise Fail(400, "everyone must be none, view, run or edit")
        users = b.get("users") if isinstance(b.get("users"), dict) else {}
        known = {row[0] for row in core.sql("select username from users") if row}
        for name, lv in users.items():
            if name not in known:
                raise Fail(400, f"there is no account {name}")
            if lv not in LEVELS:
                raise Fail(400, f"the level of {name} must be one of {', '.join(LEVELS)}")
    with writing():
        d = fresh()
        labs = d["labs"] = _labs(d)                      # a damaged part is written again whole
        if b.get("clear"):
            labs.pop(lab_id, None)
        else:
            owner = (labs.get(lab_id) or {}).get("owner") or who
            if role_of(who) != "admin" and who != owner and users.get(who) != "admin":
                raise Fail(400, "keep yourself as an admin of this lab, or you could not change this list again")
            labs[lab_id] = {"owner": owner, "everyone": everyone, "users": {k: v for k, v in users.items() if k != owner}}
        save(d)
    return rights_get(c)


# ---------------------------------------------------------------- endpoints
def users_get(c):
    core.need_admin(c.user)
    pol = load()["users"]
    rows = core.sql("select username, folder, email, name from users order by username")
    up = core.running_rows()                        # every builder and machine (fixes2 review, item 11)
    pods = {u: i for i, u in core.sql("select id, username from pods")}
    try:
        share = json.load(open(core.DATA + "/shared_pods.json"))
    except (OSError, ValueError):
        share = {}
    owner = {str(i): u for u, i in pods.items()}
    out = []
    for username, folder, email, name in rows:
        pod = pods.get(username)
        e = share.get(username)
        fixed = e if isinstance(e, (int, str)) else None           # set by an admin: always works in that user's space
        joined = e if isinstance(e, dict) else None                # opened a lab running in someone else's space
        where = str(fixed if fixed is not None else joined["pod"] if joined else pod)
        running = [r for r in up if str(r["tenant"]) == where] if pod is not None else []
        out.append({"user": username, "name": name if name != "NULL" else "", "folder": folder if folder != "NULL" else "/",
                    "rule": pol.get(username) or no_entry() or {"role": "admin"}, "running_nodes": len(running),
                    "running_mb": sum(r["mem_mb"] or 0 for r in running),
                    "shares_with": owner.get(str(fixed)) if fixed is not None else None,
                    "joined": {"owner": owner.get(str(joined["pod"])), "lab": joined["lab"]} if joined else None})
    return out


def users_set(c):
    core.need_admin(c.user)
    b = c.body
    username = str(b.get("user", ""))
    if not core.sql(f"select username from users where username='{re.sub('[^A-Za-z0-9_.@-]', '', username)}'"):
        raise Fail(404, "no such user")
    role = b.get("role", "admin")
    if role not in ROLES:
        raise Fail(400, "role must be admin, editor or user")
    if username == c.user["username"] and role != "admin":
        raise Fail(400, "you cannot take admin rights away from yourself")
    r = {"role": role, "folder_lock": bool(b.get("folder_lock"))}
    if r["folder_lock"]:                             # pinned now: the account's folder field moves with what it views
        rows = core.sql(f"select folder from users where username='{re.sub('[^A-Za-z0-9_.@-]', '', username)}'")
        seen = _norm((rows[0][0] if rows and rows[0] and rows[0][0] not in ("", "NULL") else "").strip())   # "/." is "/"
        # the admin's folder, else the one already pinned, else the account's folder when it names one; "/" is
        # only the last folder viewed, never pinned by itself (it would make the lock do nothing): left unpinned, the
        # account keeps to Shared until an admin names its folder
        # an old stored home that is not text, or not a folder, is passed over (M-14 note: it failed the save)
        old = str((rule(username) or {}).get("home") or "")
        if not re.fullmatch(r"(/[^/\\\0+%]+)*/?", old):
            old = ""
        home = str(b.get("home") or "").strip() or old or seen
        if home:
            if not re.fullmatch(r"(/[^/\\\0]+)*/?", home) or any(x in (".", "..") or labfiles.names_lab(x) for x in home.split("/")):
                raise Fail(400, "home must look like /folder")
            if any(ch in home for ch in "+%"):         # clients and twinax decode these two differently (M-14 note)
                raise Fail(400, "a home folder cannot contain + or %")
            r["home"] = _norm(home) or "/"
    for k in ("ram_mb", "cpus", "valid_from", "valid_to"):
        v = b.get(k)
        if v not in (None, "", 0):
            try:
                r[k] = int(v)
            except (TypeError, ValueError):
                raise Fail(400, f"{k} must be a number")
    if r.get("valid_from") and r.get("valid_to") and r["valid_to"] <= r["valid_from"]:
        raise Fail(400, "the account must end after it starts")
    if username == c.user["username"] and any(r.get(k) and r[k] != (rule(username) or {}).get(k) for k in ("valid_from", "valid_to")):
        raise Fail(400, "you cannot set when your own account starts or ends: another administrator can")      # it locked the only one out (B-05)
    with writing():
        d = fresh()
        d["users"][username] = r
        save(d)
    return r


def users_delete(c):
    """An account goes, with everything twinax kept for it: its role, folder lock, limits and API tokens (audit CB-36:
    deleted from the account store, a name created again later inherited the old role and tokens). Never the caller's own account,
    never the last admin. The account itself is deleted through the API, as the calling admin."""
    core.need_admin(c.user)
    username = str(c.body.get("user", ""))
    safe = re.sub("[^A-Za-z0-9_.@-]", "", username)
    if not username or safe != username or not core.sql(f"select username from users where username='{safe}'"):
        raise Fail(404, "no such user")
    if username == c.user["username"]:
        raise Fail(400, "you cannot delete your own account")     # the caller is an admin: at least one admin always stays
    pod = [row[0] for row in core.sql(f"select id from pods where username='{safe}'") if row]
    r = core.eve(f"/api/users/{username}", c.cookie, "DELETE")
    if str(r.get("status")) != "success":
        raise Fail(int(r.get("code") or 500) if str(r.get("code") or "").isdigit() else 500,
                   r.get("message") or "the account could not be deleted")
    forget_account(username, pod[0] if pod else None)
    return {"deleted": username}


def forget_account(username, pod=None):
    """Everything twinax kept for a deleted account: its role, folder lock and limits, its API tokens, its captures (kept
    as an admin's only) and the share pins onto its pod. The app's delete and the API's (Antigravity 16: a script's
    DELETE /api/users left all of it, and a name made again inherited the role)."""
    try:
        with writing():
            d = fresh()
            d["users"].pop(username, None)
            for e in _labs(d).values():                   # its rights per lab: a name made again starts with none
                if isinstance(e, dict) and isinstance(e.get("users"), dict):
                    e["users"].pop(username, None)
                if isinstance(e, dict) and e.get("owner") == username:
                    e["owner"] = None                     # nor its ownership: its admins and the administrators manage it
            save(d)
    except OSError as e:                  # an unreadable policy.json is never rewritten: the rest still goes (its tokens),
        log.error("the role of the deleted account %s was not removed: %s", username, e)   # said for the admin
    with core.lock:
        for h in [h for h, t in core.tokens.items() if t.get("user") == username]:
            del core.tokens[h]
        core.save_state()
        # its captures stay (data), but no longer its: an admin's only, so a name created again never gets them back; and
        # the share pins go, its own and any other account's onto its pod (review 6 r3, item 7)
        for cid, cap in list(getattr(core, "captures", {}).items()):
            if cap.get("user") == username:
                cap["user"] = ""
                if hasattr(core, "_cap_keep"):
                    core._cap_keep(cid)
    share = os.path.join(core.DATA, "shared_pods.json")
    try:
        with open(share) as f:
            m = json.load(f)
        keep = {u: v for u, v in m.items() if u != username and not (pod is not None and str(v.get("pod") if isinstance(v, dict) else v) == str(pod))}
        if keep != m:
            with open(share + ".tmp", "w") as f:
                json.dump(keep, f)
            os.chmod(share + ".tmp", 0o644)
            os.replace(share + ".tmp", share)
    except (OSError, ValueError, AttributeError):
        pass


EXTRA_ROUTES[("GET", "/admin/users")] = users_get
EXTRA_ROUTES[("POST", "/admin/users")] = users_set
EXTRA_ROUTES[("POST", "/admin/users/delete")] = users_delete
EXTRA_ROUTES[("GET", "/lab/rights")] = rights_get
EXTRA_ROUTES[("POST", "/lab/rights")] = rights_set

"""Off-server backups: incremental rsync snapshots of the labs and twinax's data (its accounts too) to another machine over SSH.

Each run writes <path>/<YYYY-mm-dd_HHMM>/ (labs/, data/, optionally images/, oci/ and a legacy addons/ folder); unchanged files are hard-linked to the
previous snapshot (--link-dest), so every snapshot looks complete but costs only what changed. twinax owns an Ed25519 key in
DATA/offsite/; only the public half is ever shown. Restore stays by hand: rsync -a user@host:<path>/<snapshot>/labs/ back into the labs folder (see the report).
"""
import json, os, re, shlex, shutil, subprocess, tempfile, threading, time

import backup, core, imagepaths
from core import Fail, EXTRA_ROUTES, TICKS

DIR = core.DATA + "/offsite"
KEY = DIR + "/id_ed25519"
KNOWN = DIR + "/known_hosts"
CONF = DIR + "/config.json"
# what store.py stages beside an image while an upload or a conversion runs: never a finished image (review D13; backup.py
# leaves out the same names through backup.staging)
STAGING = ("/.twinax-upload/", ".twinax-upload-*", "*.twinax-backup-*", "*.twinax-copy", ".gns3-in-*", ".import-*")   # = backup.staging
TEMPS = (".tmp*", ".#*", "*.tmp", "*.part", "*.swp", "*.part[0-9]*-" + "[0-9]" * 9 + "*")   # = backup._temp (BD3-N5)
SNAP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{4}")
USER_OK = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,31}")
HOST_OK = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
PATH_OK = re.compile(r"/[A-Za-z0-9_./-]*")
state = {"job": None}
lock = threading.Lock()


def run(args, timeout=60, **kw):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, **kw)


def parse_target(target):
    """'user@host:/abs/path' -> (user, host, path); anything that could smuggle an option or a shell is refused."""
    m = re.fullmatch(r"([^@:\s]+)@([^@:\s]+):(\S+)", str(target or ""))
    if not m:
        raise Fail(400, "target must look like user@host:/path")
    user, host, path = m.groups()
    if not USER_OK.fullmatch(user):
        raise Fail(400, "the user name has characters that are not allowed")
    if not HOST_OK.fullmatch(host) or ".." in host:
        raise Fail(400, "the host name has characters that are not allowed")
    if not PATH_OK.fullmatch(path) or ".." in path.split("/"):
        raise Fail(400, "the folder must be an absolute path with letters, digits, _ . - /")
    path = re.sub(r"/+", "/", path).rstrip("/")
    if len(path) < 2:
        raise Fail(400, "choose a folder on the target, not /")
    return user, host, path


def ssh_opts():
    return ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "UserKnownHostsFile=" + KNOWN,
            "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=15", "-i", KEY]


def ssh_cmd(user, host, remote):
    return ["ssh", *ssh_opts(), f"{user}@{host}", remote]


def rsync_cmd(user, host, src, dest, exclude=(), link=None, temps=()):
    cmd = ["rsync", "-a", "--delete", "--stats", "-e", "ssh " + " ".join(shlex.quote(o) for o in ssh_opts())]
    cmd += ["--exclude=" + e for e in exclude]
    if temps:                       # files only: every folder is let in first, a lab folder "Old.tmp" is the user's (audit 30)
        cmd += ["--include=*/", *("--exclude=" + e for e in temps)]
    if link:
        cmd.append("--link-dest=" + link)
    return cmd + [src.rstrip("/") + "/", f"{user}@{host}:{dest}/"]


def ensure_key():
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    os.chmod(DIR, 0o700)
    if not os.path.exists(KEY):
        core.missing("ssh-keygen", "a backup to another machine")
        p = run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "twinax-backup@" + os.uname().nodename, "-f", KEY])
        if p.returncode != 0:
            raise Fail(500, "could not create the SSH key")
    os.chmod(KEY, 0o600)
    with open(KEY + ".pub") as f:
        return f.read().strip()


def config():
    c = {"target": "", "keep": 14, "images": False, "daily_at": "", "last": 0, "status": {}}
    try:
        c.update(json.load(open(CONF)))
    except (OSError, ValueError):
        pass
    return c


def save(c):
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    tmp = CONF + ".tmp"
    json.dump(c, open(tmp, "w"))
    os.replace(tmp, CONF)


def plain_error(text):
    t = (text or "").lower()
    if "permission denied" in t:
        return "the target refused the key; add the public key to its authorized_keys"
    if "host key verification failed" in t or "remote host identification" in t:
        return "the target's host key changed; remove it from known_hosts only if you trust the change"
    if "could not resolve" in t or "name or service not known" in t:
        return "the host name cannot be found"
    if "timed out" in t or "no route" in t or "refused" in t:
        return "the target cannot be reached"
    if "no space" in t:
        return "the target is out of disk space"
    if "rsync: command not found" in t or "rsync: not found" in t:
        return "rsync is not installed on the target"
    return (text or "unknown error").strip().splitlines()[-1][:200] if (text or "").strip() else "unknown error"


VANISHED = 24                                     # rsync: "some files vanished before they could be transferred"


def check(p, what):
    if p.returncode != 0:
        raise Fail(502, f"{what}: {plain_error(p.stderr)}")
    return p


def list_snapshots(user, host, path):
    p = check(run(ssh_cmd(user, host, "ls -1 -- " + shlex.quote(path))), "could not list the target folder")
    return sorted(n for n in p.stdout.split() if SNAP.fullmatch(n))


def to_prune(names, keep):
    """Oldest first, everything beyond the newest `keep`."""
    names = sorted(names)
    return names[:max(0, len(names) - max(1, keep))]


def test_connection(target):
    user, host, path = parse_target(target)
    ensure_key()
    check(run(ssh_cmd(user, host, f"mkdir -p -- {shlex.quote(path)} && test -w {shlex.quote(path)} && {{ command -v rsync >/dev/null || {{ echo 'rsync: not found' >&2; false; }}; }}")),
          "connection failed")
    return "connection works; the folder is writable and rsync is there"


def parse_moved(out):
    m = re.search(r"Total transferred file size: ([\d,.]+)", out)
    return int(m.group(1).replace(",", "").replace(".", "")) if m else 0


def backup_run(c):
    user, host, path = parse_target(c["target"])
    ensure_key()
    started = time.time()
    stamp = time.strftime("%Y-%m-%d_%H%M")
    part = f"{path}/.{stamp}.partial"
    q = shlex.quote
    # every half copy an earlier run left goes first: only the same minute's did, and the target filled up (final audit B-12)
    check(run(ssh_cmd(user, host, f"mkdir -p -- {q(path)} && find {q(path)}/ -maxdepth 1 -type d -name '.20*.partial' -exec rm -rf -- {{}} + && mkdir -p -- {q(part)}/labs {q(part)}/data")),
          "could not prepare the target")
    prev = (lambda s: s[-1] if s else None)([n for n in list_snapshots(user, host, path) if n != stamp])
    moved = 0
    # twinax's accounts travel in data/ (accounts.json); the old platform's database is never dumped (a stale copy
    # re-added deleted accounts, full review 12-06, D5/D6); live sign-ins (sessions.json) never leave (CB-11); the
    # container image store only with the images, as its own part (D7)
    store, data = imagepaths.oci_root(), os.path.realpath(core.DATA)
    # what the backup never packs (backup.never_packed: the devices' disk copies, P-21; the image store and the image
    # exports and caches remade at a start) and the data folder's lock files: one list, so the off-server copy never
    # carries more than the backup (audit 12-13, BD3-14)
    # what runs and is wanted now stays here too: brought back, it started every device of the day of the copy (Duet B-104)
    data_excl = ("/offsite/", "/captures/", "*.lock", *("/" + p for p in backup.RUN_STATE))      # captures: the data folder's own, not the move-in's kept ones (audit 54)
    for p in sorted(backup.never_packed()):
        p = os.path.realpath(p)
        if imagepaths.inside(p, data) and p != data:
            data_excl += ("/" + os.path.relpath(p, data),)      # no trailing "/": a file or a folder of that name
    parts = [("labs", core.LABS, ()), ("data", core.DATA, data_excl)]
    if c.get("images"):                                   # twinax's image folders, and the legacy addons folder while it is there
        for name, folder in (("images", imagepaths.IMAGES_ROOT), ("oci", store), ("addons", imagepaths.LEGACY)):
            if os.path.isdir(folder):
                parts.append((name, folder, STAGING))   # an upload or a conversion still being staged (D8, review D13)
                check(run(ssh_cmd(user, host, f"mkdir -p -- {q(part)}/{name}")), "could not prepare the target")
    vanished = 0
    for name, src, excl in parts:
        link = f"../../{prev}/{name}" if prev else None
        p = run(rsync_cmd(user, host, src, f"{part}/{name}", excl, link, TEMPS), timeout=6 * 3600)
        if p.returncode == VANISHED:                     # a file deleted while it was copied (a device's scratch file at its stop):
            vanished += max(1, p.stderr.count("file has vanished"))   # gone from the source too, the rest is whole; any other error fails
        else:
            check(p, "copy failed")
        moved += parse_moved(p.stdout)
    check(run(ssh_cmd(user, host, f"mv -- {q(part)} {q(path + '/' + stamp)}")), "could not finish the snapshot")
    pruned = to_prune(list_snapshots(user, host, path), int(c.get("keep", 14)))
    for old in pruned:
        check(run(ssh_cmd(user, host, "rm -rf -- " + q(path + "/" + old))), "could not remove an old snapshot")
    return {"snapshot": stamp, "moved": moved, "seconds": round(time.time() - started), "pruned": len(pruned),
            **({"vanished": vanished} if vanished else {})}


RETRY_S, RETRIES = 1800, 3          # a failed daily copy is tried again 30 min later, this many times, then tomorrow


def run_job(c, due=None):
    """`due`: the daily copy's time when the schedule starts it: the day counts as done only once its copy is made; a
    failed one is tried again RETRY_S later, RETRIES times, and the page says when (audit 12-13, BD3-13: one network cut
    at night meant no off-site copy until the next day, said only in the log)."""
    def work():
        st = {"at": int(time.time()), "ok": False, "target": c.get("target")}
        try:
            st.update(backup_run(c), ok=True)
        except Exception as e:
            st["error"] = str(getattr(e, "msg", e))
        finally:
            cur = config()
            if due is not None:
                r = cur.get("retry") if (cur.get("retry") or {}).get("due") == due else {"due": due, "tries": 0}
                if st["ok"]:
                    cur["last"] = int(time.time())
                    cur.pop("retry", None)
                else:
                    r["tries"] = r.get("tries", 0) + 1
                    r["at"] = int(time.time()) + RETRY_S
                    cur["retry"] = r
                    if r["tries"] <= RETRIES:
                        st["retry_at"] = r["at"]
            cur["status"] = st
            try:
                save(cur)
            except OSError as e:             # a full disk: the job is over all the same, and the schedule waits before it tries again
                state["hold"] = time.time() + RETRY_S
                print(f"off-server backup: its result could not be written: {e}", flush=True)
            finally:
                state["job"] = None
    with lock:
        if state["job"]:
            raise Fail(409, "an off-server backup is already running")
        state["job"] = "off-server backup"
    threading.Thread(target=work, daemon=True).start()
    return {"started": True}


def tick():
    c = config()
    if not c.get("daily_at") or not c.get("target") or state["job"] or time.time() < state.get("hold", 0):
        return
    hh, mm = map(int, c["daily_at"].split(":"))
    lt = time.localtime()
    due = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
    r = c.get("retry") or {}
    if time.time() < due and due - 86400 * 1.1 < (r.get("due") or 0) < due and r.get("tries", 0) <= RETRIES:
        due = r["due"]                       # yesterday's, set late in the evening: its retries go on after midnight (final audit)
    r = r if r.get("due") == due else {}
    if time.time() >= due and c.get("last", 0) < due and r.get("tries", 0) <= RETRIES and time.time() >= r.get("at", 0):
        try:
            run_job(c, due)
        except Fail:
            pass


TICKS.append(tick)


def o_status(c):
    core.need_admin(c.user)
    cfg = config()
    key, why = core.or_why(ensure_key)
    return {"target": cfg["target"], "keep": cfg["keep"], "images": cfg["images"], "daily_at": cfg["daily_at"],
            "status": cfg["status"], "job": state["job"], "public_key": key, "key_error": why}


def o_save(c):
    core.need_admin(c.user)
    cfg = config()
    target = str(c.body.get("target") or "").strip()
    if target:
        parse_target(target)
    at = str(c.body.get("daily_at") or "")
    if at and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        raise Fail(400, "time must look like 03:00")
    try:
        keep = int(c.body.get("keep") or 14)
    except (TypeError, ValueError):
        raise Fail(400, "keep must be a number")
    cfg.update(target=target, daily_at=at, keep=max(1, min(365, keep)), images=bool(c.body.get("images")))
    save(cfg)
    return o_status(c)


def o_test(c):
    core.need_admin(c.user)
    return {"message": test_connection(str(c.body.get("target") or config()["target"]))}


def o_run(c):
    core.need_admin(c.user)
    cfg = config()
    parse_target(cfg["target"])
    return run_job(cfg)


EXTRA_ROUTES[("GET", "/admin/offsite")] = o_status
EXTRA_ROUTES[("POST", "/admin/offsite/save")] = o_save
EXTRA_ROUTES[("POST", "/admin/offsite/test")] = o_test
EXTRA_ROUTES[("POST", "/admin/offsite/run")] = o_run

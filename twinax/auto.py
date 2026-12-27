"""Automation: groups and schedule, Git export, inventory, ready hooks, workbook, config push."""
import glob, json, logging, os, re, subprocess, threading, time

import core
import durable
import labpath, labstore
from core import Fail, EXTRA_ROUTES, TICKS, eve, need_lab, lab_uuid, lab_nodes, lab_paths

LABDIR = core.DATA + "/labs"
try:                            # a lab's file holds device push passwords and its git remote (audit CB-29): owner only
    os.makedirs(LABDIR, mode=0o700, exist_ok=True)
    os.chmod(LABDIR, 0o700)
except OSError as _e:           # never fails the import: a failed import of this module deletes sys.modules["auto"], even a
    logging.error("lab data folder %s not ready: %s", LABDIR, _e)   # stand-in another thread put there (a test race, 12-04)
lock = threading.Lock()
NAME_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.\-]{0,39}")


# ---------------------------------------------------------------- per-lab data kept beside the lab file
def lab_file(c):
    """Path of this lab's twinax data file. Also records where the lab lives, for jobs that run without a session."""
    lab = need_lab(c.user)
    return f"{LABDIR}/{lab_uuid(lab, c.cookie)}.json", lab


class Unread(dict):
    """A lab's data file that is there and cannot be read: readers see nothing in it, and save() never writes it back over
    the file (final audit: one bad byte, one setting changed, and the workbook, groups and logins were gone)."""


def load(path):
    try:
        with open(path) as f:
            text = f.read()
        if not text.strip("\0 \r\n\t"):               # a power cut left it empty: nothing in it to keep
            return {}
        d = json.loads(text)
        if not isinstance(d, dict):
            raise ValueError("not a lab's data file")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logging.error("lab data file %s cannot be read: %s", path, e)
        return Unread()
    if isinstance(d, dict) and d.get("lab"):
        d["lab"] = labpath.address(d["lab"])          # noted before labs were YAML files
    return d


def refuse_unread(path, d):
    if isinstance(d, Unread):
        raise Fail(500, f"Not saved: this lab's data file cannot be read, and saving would erase what it holds (workbook, groups, "
                        f"saved logins). On the server, repair {path} or move it away, then try again.")


def save(path, d, c=None, lab=None):
    refuse_unread(path, d)
    if c is not None:
        d["lab"], d["tenant"] = lab, c.user["tenant"]
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # push passwords, remote: never world-readable
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(d, f)
    os.replace(path + ".tmp", path)


# ---------------------------------------------------------------- node groups
def groups_list(c):
    path, lab = lab_file(c)
    mine = lab_uuid(lab, c.cookie)
    import web                                    # what runs on every builder and machine (web.running_devices): a group
    live = {int(n) for n in web.running_devices(c.user["tenant"], mine)}     # twinax's builder ran showed "0 running" (smoke-twinax)
    return [{"name": n, "nodes": ids, "running": len(live & set(ids))} for n, ids in sorted(load(path).get("groups", {}).items())]


def groups_set(c):
    path, lab = lab_file(c)
    name = str(c.body.get("name", ""))
    if not NAME_OK.fullmatch(name):
        raise Fail(400, "group name: letters, digits, space, _ . - (max 40)")
    nodes = c.body.get("nodes") or []
    known = set(lab_nodes(lab))
    if not isinstance(nodes, list) or any(str(n) not in known for n in nodes):
        raise Fail(400, "nodes must be a list of node ids that exist in this lab")
    with lock:
        d = load(path)
        g = d.setdefault("groups", {})
        if nodes:
            g[name] = sorted(int(n) for n in nodes)
        else:
            g.pop(name, None)
            d["schedule"] = [e for e in d.get("schedule", []) if e["group"] != name]
        save(path, d, c, lab)
    return {"name": name, "nodes": g.get(name, [])}


def group_run(c, action):
    path, lab = lab_file(c)
    ids = load(path).get("groups", {}).get(str(c.body.get("name", "")))
    if ids is None:
        raise Fail(404, "no such group")
    # the engine's verb, as the lab's own Start and Stop: recorded as wanted, ordered, on every machine and builder, so a
    # device on a member is reached and the wish is remembered; progress and any
    # failure arrive as events on the canvas, each with its sentence
    import engine, live
    if ids:
        live.RUNTIME[action](engine.get(core.LABS + lab), {"op": action, "nodes": [int(n) for n in ids]}, {**c.user, "lab": lab}, c.cookie)
    return {"name": c.body["name"], "action": action, "nodes": ids}


# ---------------------------------------------------------------- schedule
def schedule_clock(c):
    """The server's own time of day: "every day at" is this clock's, which may not be the browser's."""
    return {"now": time.strftime("%H:%M")}


def schedule_list(c):
    path, _ = lab_file(c)
    return load(path).get("schedule", [])


def schedule_add(c):
    path, lab = lab_file(c)
    b = c.body
    if b.get("action") not in ("start", "stop"):
        raise Fail(400, "action must be start or stop")
    now = time.time()
    if b.get("daily_at"):
        m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", str(b["daily_at"]))
        if not m:
            raise Fail(400, "daily_at must look like 18:30")
        at, repeat = next_daily(m.group(0), now), "daily"
    else:
        at, repeat = now + core.num(b, "in_minutes", 0, 7 * 24 * 60) * 60, None
    with lock:
        d = load(path)
        if b.get("group") not in d.get("groups", {}):
            raise Fail(404, "no such group")
        e = {"id": f"{int(now * 1000)}", "group": b["group"], "action": b["action"], "at": int(at), "repeat": repeat, "daily_at": b.get("daily_at"),
             "by": c.user.get("username")}            # whose quota judges its starts, and whose name its records carry
        d.setdefault("schedule", []).append(e)
        save(path, d, c, lab)
    return e


def schedule_delete(c):
    path, lab = lab_file(c)
    with lock:
        d = load(path)
        d["schedule"] = [e for e in d.get("schedule", []) if e["id"] != str(c.body.get("id"))]
        save(path, d, c, lab)
    return {"deleted": c.body.get("id")}


LATE_S = 900                       # an entry missed by more than this (the server was off) is not run any more


def next_daily(hhmm, now):
    """The next time the clock shows hh:mm (a day is not always 86400 s: the clocks change)."""
    h, m = map(int, hhmm.split(":"))
    lt = time.localtime(now)
    at = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, m, 0, 0, 0, -1))
    return at if at > now else time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + 1, h, m, 0, 0, 0, -1))


def lab_now(path):
    """Where the lab of this data file is now, by its id (the file's own name): renamed or moved, it kept its old path in
    here, and its schedule was erased at its next due time (Duet B-317). None when it is gone."""
    lab_id = os.path.basename(path)[:-5]
    for _ in range(2):
        p = core.lab_paths({lab_id}).get(lab_id)
        if p is None or os.path.exists(core.LABS + p):
            return p
        core._labids["at"] = 0                       # the list is older than its move
    return None


IN_TRASH = "/Trash/"                                 # labs.TRASH: a lab there keeps what it has, and nothing of it runs


def schedule_tick():
    """Every 5 s: run what is due, of each group its latest action only. A lab that no longer exists just loses its entries."""
    now = time.time()
    for path in glob.glob(LABDIR + "/*.json"):
        d = load(path)
        due = [e for e in d.get("schedule", []) if e["at"] <= now]
        if not due:
            continue
        lab, tenant = lab_now(path), d.get("tenant")
        exists = lab is not None
        with lock:
            d = load(path)
            keep = []
            for e in d.get("schedule", []):
                if e["at"] > now:
                    keep.append(e)
                elif exists and e.get("repeat") == "daily":
                    keep.append({**e, "at": int(next_daily(e.get("daily_at") or time.strftime("%H:%M", time.localtime(e["at"])), now))})
            d["schedule"] = keep
            save(path, d)
        if not exists or lab.startswith(IN_TRASH):
            continue
        last = {e["group"]: e for e in sorted(due, key=lambda e: e["at"]) if now - e["at"] <= LATE_S}
        for e in last.values():
            ids = d.get("groups", {}).get(e["group"], [])
            if ids and tenant is not None:                   # the engine's verb with nobody signed in, as the schedule's owner
                threading.Thread(target=_scheduled, args=(e["action"], lab, ids, tenant, e.get("by")), daemon=True).start()


def _scheduled(action, lab, ids, tenant, by=None):
    """As the user who made the entry (`by`; an entry from before has none: "schedule", and the quota then takes the pod
    owner's rule, live.quota_name). `service`: nobody waits on it, so each device is judged on its own (fixes3 review, 4)."""
    try:
        import engine, live
        live.RUNTIME[action](engine.get(core.LABS + lab), {"op": action, "nodes": [int(n) for n in ids]},
                             {"tenant": int(tenant), "username": by or "schedule", "lab": lab, "role": "admin", "service": True}, None)
    except Exception:
        logging.exception("scheduled %s of %s in %s", action, ids, lab)


# ---------------------------------------------------------------- configs to Git
GITROOT = core.DATA + "/git"
KEY = GITROOT + "/id_ed25519"
REMOTE_OK = re.compile(r"(git@[\w.-]+:[\w./~-]+|ssh://[\w.@:/~-]+|https://[\w.@:/~%-]+)")


def git(repo, *args, env=None, timeout=60):
    return core.tool(["git", "-C", repo, *args], capture_output=True, text=True, timeout=timeout, env={**os.environ, "HOME": "/root", **(env or {})})


def public_key():
    os.makedirs(GITROOT, exist_ok=True)
    if not os.path.exists(KEY):
        core.missing("ssh-keygen", "sending versions to another server")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "twinax@" + os.uname().nodename, "-f", KEY], check=True)
    return open(KEY + ".pub").read().strip()


def repo_for(lab_id):
    repo = f"{GITROOT}/{lab_id}"
    if not os.path.isdir(repo + "/.git"):
        os.makedirs(repo, exist_ok=True)
        git(repo, "init", "-q", "-b", "main")
        git(repo, "config", "user.name", "twinax lab")
        git(repo, "config", "user.email", "twinax@" + os.uname().nodename)
    return repo


def git_repo(c):
    path, lab = lab_file(c)
    return repo_for(lab_uuid(lab, c.cookie)), path, lab


GIT_ENV = {"GIT_SSH_COMMAND": f"ssh -i {KEY} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o BatchMode=yes -o ConnectTimeout=10",
           "GIT_TERMINAL_PROMPT": "0", "GH_NO_UPDATE_NOTIFIER": "1"}


def cfg_names(nodes):
    """{device number: its config's file name in the lab's history}. Devices of one name each carry their number: they
    wrote over each other, and a restore went to the last of them (final audit)."""
    base = {n: re.sub(r"[^A-Za-z0-9_.-]", "_", a.get("name") or f"node{n}") for n, a in nodes.items()}
    many = [b for b in base.values() if list(base.values()).count(b) > 1]
    out = {}
    for n, b in base.items():
        name = f"{b}-{n}" if b in many else b
        while b in many and name in base.values():       # a device is called that already
            name += "_"
        out[n] = name + ".cfg"
    return out


def commit_lab(lab_id, lab, message, remote, author="twinax lab"):
    """Write the lab's topology and every node's saved startup-config into its repo, commit, and push if a remote is set.
    Reads the lab file directly, so it also runs without anyone's session (automatic commits)."""
    repo = repo_for(lab_id)
    cut = repo + "/.git/index.lock"                  # a power cut in a commit leaves it, and git then refuses every later one
    if os.path.exists(cut) and time.time() - os.path.getmtime(cut) > 300:       # no git of ours runs that long
        os.remove(cut)
    import labfile
    durable.write(repo + "/lab.yaml", labfile.text(core.LABS + lab))
    if os.path.exists(repo + "/topology.json"):      # what it was before labs were text files: its history stays
        os.remove(repo + "/topology.json")
    os.makedirs(repo + "/configs", exist_ok=True)
    wanted = set()
    for nid, name in cfg_names(lab_nodes(lab)).items():
        data = saved_config(lab, nid)
        if data.strip():
            wanted.add(name)
            durable.write(f"{repo}/configs/{name}", data if data.endswith("\n") else data + "\n")
    for old in set(os.listdir(repo + "/configs")) - wanted:
        os.remove(f"{repo}/configs/{old}")
    try:
        with open(repo + "/README.md", encoding="utf-8") as f:
            said = f.read()
        if "`topology.json`" in said:                # our own first words, from when the lab was that file
            durable.write(repo + "/README.md", said.replace("topology.json", "lab.yaml"))
    except (OSError, ValueError):
        pass
    if not os.path.exists(repo + "/README.md"):
        durable.write(repo + "/README.md", f"# {labpath.name(lab)}\n\nLab saved by twinax lab: `lab.yaml` is the lab "
                                             f"(re-create it with `twinax deploy lab.yaml`), `configs/` holds each device's startup config.\n")
    git(repo, "add", "-A")
    changed = bool(git(repo, "status", "--porcelain").stdout.strip())
    if changed:
        files = [l[3:] for l in git(repo, "status", "--porcelain").stdout.splitlines()]
        msg = str(message or f"{labpath.name(lab)}: " + ", ".join(sorted(os.path.basename(f) for f in files))[:150])[:200]
        p = git(repo, "-c", f"user.name={author}", "commit", "-q", "-m", msg)
        if p.returncode != 0:
            raise Fail(500, "git commit failed: " + (p.stderr.strip() or p.stdout.strip())[-200:])
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    out = {"commit": head, "changed": changed, "files": git(repo, "ls-files").stdout.split(), "pushed": None}
    why = core.or_why(public_key)[1] if remote and not remote.startswith("https://") else ""
    if why:
        out.update(pushed=False, push_error=f"saved on the server, but not sent: {why}")
    elif remote:
        git(repo, "remote", "remove", "origin")
        git(repo, "remote", "add", "origin", remote)
        try:
            p = git(repo, "push", "-q", "-u", "origin", "HEAD:main", timeout=40, env=GIT_ENV)
            out["pushed"] = p.returncode == 0
            if p.returncode != 0:
                err = [l for l in p.stderr.strip().splitlines() if l.strip()]
                out["push_error"] = ("saved on the server, but the push was refused: " + (masked_text(err[-1]) if err else "unknown error"))[:300]
        except subprocess.TimeoutExpired:
            out.update(pushed=False, push_error="saved on the server, but the push timed out after 40 s")
    with lock:                                   # remember how the last push went, for the repository card
        lf = f"{LABDIR}/{lab_id}.json"
        d = load(lf)
        if out["pushed"] is not None:
            d["git_push"] = {"ok": out["pushed"], "at": int(time.time()), "error": out.get("push_error")}
        d["git_mtime"] = os.path.getmtime(core.LABS + lab)
        save(lf, d)
    return out


def few(said, room=110):
    """The first of ["R1 (why)", ...] that fit, the others counted: the page hides a sentence longer than 240 characters."""
    out = []
    for x in said[:3]:
        fit = next((t for t in (x, x.partition(" (")[0]) if len("; ".join([*out, t])) <= room), None)
        if fit is None:
            break
        out.append(fit)
    rest = len(said) - len(out)
    if rest:
        out.append(f"and {rest} more" if out else f"{rest} of them")
    return "; ".join(out)


def git_commit(c):
    path, lab = lab_file(c)
    read = None
    if c.body.get("export"):                       # pull running configs out of the devices first
        read = core.read_running(lab, c.user)
        bad = core.not_read(read)                  # said "saved" over a config that was not read (final audit B-02)
        if bad:
            raise Fail(409, f"no version was saved, some running configs were not read: {few(bad)}. Try again, or save without reading the running configs")
    d = load(path)
    with lock:
        save(path, load(path), c, lab)             # make sure the lab's data file knows its lab and owner
    out = commit_lab(lab_uuid(lab, c.cookie), lab, c.body.get("message"), d.get("git_remote"), author=c.user["username"])
    return {**out, "read": read} if read else out  # with the devices no one could read: the version holds their older saved config


GIT_RETRY_S = 300
_git_again = {}                  # lab data file -> when a version that could not be saved is tried again


def git_auto_tick():
    """Commit (and push) a lab a little after anyone saves it, when automatic commits are on for that lab."""
    now = time.time()
    for path in glob.glob(LABDIR + "/*.json"):
        d = load(path)
        lab = lab_now(path) if d.get("git_auto") else None
        if lab is None or lab.startswith(IN_TRASH):
            continue
        m = os.path.getmtime(core.LABS + lab)
        if m == d.get("git_mtime") or now - m < 20 or now < _git_again.get(path, 0):      # wait for edits to settle
            continue
        try:
            commit_lab(os.path.basename(path)[:-5], lab, None, d.get("git_remote"), author="automatic")
        except Exception as e:
            print("auto commit failed:", lab, e, flush=True)
            _git_again[path] = now + GIT_RETRY_S         # not marked as saved: tried again without another edit (final audit B-007)
            continue
        _git_again.pop(path, None)
        with lock:
            d = load(path)
            d["git_mtime"] = m
            save(path, d)


def git_auto(c):
    path, lab = lab_file(c)
    with lock:
        d = load(path)
        d["git_auto"] = bool(c.body.get("enable"))
        save(path, d, c, lab)
    return {"auto": d["git_auto"]}


def git_show(c):
    repo, _, _ = git_repo(c)
    h = str(c.q.get("commit", ""))
    if not re.fullmatch(r"[0-9a-f]{7,40}", h):
        raise Fail(400, "commit must be a hash")
    p = git(repo, "show", "--stat", "--patch", "--format=%H%n%an %ad%n%n%s%n", "--date=format:%Y-%m-%d %H:%M", h)
    if p.returncode != 0:
        raise Fail(404, "no such commit")
    text = p.stdout
    if len(text) > 30000:
        cut = text.rfind("\n", 0, 30000) + 1 or 30000
        text = text[:cut] + f"[cut here: {text[cut:].count(chr(10)) or 1} more lines]\n"
    return {"text": text}


def commit_nodes(repo, h):
    """{device number: attributes} of the lab as that version holds it; {} when it holds none that can be read."""
    try:
        root = labstore.parse(git(repo, "show", f"{h}:lab.yaml").stdout.encode(), "that version").tree.getroot()
        return {n.get("id"): dict(n.attrib) for n in root.iter("node")}
    except (ValueError, TypeError):
        return {}


def git_restore(c):
    """Put the startup-configs from an older commit back into the lab. Nodes boot from them after wipe + start."""
    repo, path, lab = git_repo(c)
    h = str(c.body.get("commit", ""))
    if not re.fullmatch(r"[0-9a-f]{7,40}", h):
        raise Fail(400, "commit must be a hash")
    here, then = lab_nodes(lab), commit_nodes(repo, h)
    names, own = {f: nid for nid, f in cfg_names(here).items()}, {}
    for nid, a in then.items():                         # saved before devices of one name had a file each: the last one's
        own[re.sub(r"[^A-Za-z0-9_.-]", "_", a.get("name") or f"node{nid}") + ".cfg"] = nid
    own.update({f: nid for nid, f in cfg_names(then).items()})

    def device_of(f):
        """Whose config this file is: the version's own numbers decide while that device is still here; else the device of
        that name today, never one the version knows by another name (its own config is another file)."""
        nid, today = own.get(f), names.get(f)
        if nid in here and here[nid].get("template") == then[nid].get("template"):
            return nid
        return today if today not in then or today == nid else None
    files = git(repo, "ls-tree", "--name-only", h, "configs/").stdout.split()
    if not files:
        raise Fail(404, "that commit has no configs")
    done, lost, refused = [], [], []
    for f in files:
        nid = device_of(os.path.basename(f))
        if nid is None:
            lost.append(os.path.basename(f))
            continue
        data = git(repo, "show", f"{h}:{f}").stdout
        r = eve(f"/api/labs{lab}/configs/{nid}", c.cookie, "PUT", {"data": data})
        if r.get("status") == "success":
            eve(f"/api/labs{lab}/nodes/{nid}", c.cookie, "PUT", {"config": "1"})
            done.append(lab_nodes(lab)[nid].get("name"))
        else:
            refused.append(here[nid].get("name") or f"node {nid}")
    return {"restored": done, "no_device": lost, "refused": refused, "message": "restored; wipe and start a node for it to boot from this config"}


# ---------------------------------------------------------------- GitHub through gh (device login, no token typing)
GH_ENV = {**os.environ, "HOME": "/root", "GH_NO_UPDATE_NOTIFIER": "1", "BROWSER": "true", "TERM": "dumb"}
gh_login = {"proc": None, "code": None, "out": ""}


def gh(*args, timeout=60):
    return core.tool(["gh", *args], capture_output=True, text=True, timeout=timeout, env=GH_ENV)


_gh_cache = {"at": 0, "m": None}


def gh_state(c=None, fresh=False):
    # `gh auth status` asks github.com over the network (seconds); the answer only changes on connect/disconnect
    pending = bool(gh_login["proc"] and gh_login["proc"].poll() is None)
    if fresh or pending or time.time() - _gh_cache["at"] > 300:
        p = gh("auth", "status", "-h", "github.com")
        _gh_cache.update(at=time.time(), m=re.search(r"Logged in to github\.com (?:account|as) (\S+)", p.stdout + p.stderr))
    m = _gh_cache["m"]
    return {"connected": bool(m), "account": m.group(1) if m else None, "pending": pending,
            "code": gh_login["code"] if pending else None, "url": "https://github.com/login/device" if pending else None}


def gh_connect(c):
    core.need_admin(c.user)
    s = gh_state(fresh=True)
    if s["connected"] or s["pending"]:
        return s
    # gh 2.4 only offers the browser login on a terminal, so it gets one through script(1)
    core.missing("gh", "Connecting GitHub")
    core.missing("script", "Connecting GitHub")
    p = subprocess.Popen(["script", "-qfec", "gh auth login -h github.com -w", "/dev/null"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=GH_ENV)
    gh_login.update(proc=p, code=None, out="")

    def reader():
        fd = p.stdout.fileno()
        while True:
            try:
                chunk = os.read(fd, 1024)
            except OSError:
                break
            if not chunk:
                break
            gh_login["out"] = (gh_login["out"] + chunk.decode(errors="replace"))[-4000:]
            m = re.search(r"one-time code: ([A-Z0-9]{4}-[A-Z0-9]{4})", re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", gh_login["out"]))
            if m:
                gh_login["code"] = m.group(1)
        p.wait()
        gh("auth", "setup-git")                    # git push over https uses the gh login from now on

    def answer():                                  # protocol: HTTPS (default), set up git: yes (default), press Enter
        for _ in range(5):
            time.sleep(1.5)
            try:
                p.stdin.write(b"\n"); p.stdin.flush()
            except OSError:
                return
    threading.Thread(target=answer, daemon=True).start()
    threading.Thread(target=reader, daemon=True).start()
    end = time.time() + 15
    while time.time() < end and not gh_login["code"] and p.poll() is None:
        time.sleep(0.3)
    s = gh_state(fresh=True)
    if not s["code"] and not s["connected"]:
        raise Fail(500, "gh did not start a login: " + gh_login["out"].strip()[-200:])
    return s


def gh_disconnect(c):
    core.need_admin(c.user)
    gh("auth", "logout", "-h", "github.com")
    return gh_state(fresh=True)


def gh_create(c):
    """Create a private GitHub repository for this lab, set it as the remote and push. Admin only: it uses the GitHub
    account the admin connected (audit CB-30)."""
    core.need_admin(c.user)
    if not gh_state()["connected"]:
        raise Fail(409, "connect GitHub first")
    path, lab = lab_file(c)
    lab_id = lab_uuid(lab, c.cookie)
    name = re.sub(r"[^A-Za-z0-9_.-]", "-", str(c.body.get("name") or "twinax-" + labpath.name(lab)))[:90]
    auto = c.body.get("auto", True)
    repo = repo_for(lab_id)
    commit_lab(lab_id, lab, "initial snapshot", None)
    git(repo, "remote", "remove", "origin")
    p = gh("repo", "create", name, "--private", "--source", repo, "--remote", "origin", "--push", timeout=90)
    if p.returncode != 0:
        raise Fail(400, "GitHub refused: " + (p.stderr.strip() or p.stdout.strip())[-250:])
    url = git(repo, "remote", "get-url", "origin").stdout.strip()
    with lock:
        d = load(path)
        d["git_remote"], d["git_auto"] = url, bool(auto)
        d["git_push"] = {"ok": True, "at": int(time.time()), "error": None}
        save(path, d, c, lab)
    return {"url": url, "web": re.sub(r"\.git$", "", url)}


def git_log(c):
    repo, _, _ = git_repo(c)
    out, cur = [], None
    for l in git(repo, "log", "-n", "40", "--name-only", "--format=@@%H|%ct|%an|%s").stdout.splitlines():
        if l.startswith("@@"):
            h, ts, author, msg = l[2:].split("|", 3)
            cur = {"commit": h, "date": int(ts), "author": author, "message": msg, "files": []}
            out.append(cur)
        elif l.strip() and cur:
            cur["files"].append(l.strip())
    return out


CRED_IN_URL = re.compile(r"^(https://)([^/@\s]+)@")


def masked_text(text):
    """git's own words with any https://user:token@ in them masked (a git version may print the URL whole)."""
    return re.sub(r"(https://)[^/@\s]+@", r"\1***@", text or "")


def masked(url):
    """A remote as shown: `https://user:token@host/...` is never sent back whole (audit CB-29); the server keeps it."""
    return CRED_IN_URL.sub(lambda m: m.group(1) + "***@", url or "")


def git_remote_get(c):
    path, _ = lab_file(c)
    d = load(path)
    url = masked(d.get("git_remote") or "")
    url_plain = CRED_IN_URL.sub(r"\1", d.get("git_remote") or "")     # the link: no credentials, not even masked ones
    web = re.sub(r"\.git$", "", url_plain) if url.startswith("https://") else re.sub(r"^git@([^:]+):(.+?)(\.git)?$", r"https://\1/\2", url) if url else ""
    _, lab = lab_file(c)
    repo = repo_for(lab_uuid(lab, c.cookie))
    count = git(repo, "rev-list", "--count", "HEAD").stdout.strip()
    key, why = core.or_why(public_key)               # the versions kept here need no ssh
    return {"url": url, "web": web, "auto": bool(d.get("git_auto")), "public_key": key, "key_error": why, "github": gh_state(),
            "name": re.sub(r"^.*[/:]([^/]+/[^/]+?)(\.git)?$", r"\1", url) if url else None, "commits": int(count) if count.isdigit() else 0,
            "last_push": d.get("git_push"), "changed": os.path.getmtime(core.LABS + lab) != d.get("git_mtime"),
            "suggested": "twinax-" + re.sub(r"[^A-Za-z0-9_.-]", "-", labpath.name(lab))}


def git_remote_set(c):
    path, lab = lab_file(c)
    url = str(c.body.get("url") or "").strip()
    with lock:
        d = load(path)
        if not (url and url == masked(d.get("git_remote")) and url != d.get("git_remote")):   # the masked form sent back keeps it
            if url and not REMOTE_OK.fullmatch(url):
                raise Fail(400, "remote must look like git@github.com:user/repo.git or https://...")
            d["git_remote"] = url
        save(path, d, c, lab)
    return {"url": masked(d["git_remote"]), "public_key": core.or_why(public_key)[0]}


# ---------------------------------------------------------------- link colours and styles (saved with the lab, drawn by the canvas)
def link_styles(c):
    import linkstyle
    path, lab = lab_file(c)
    with lock:
        d = load(path)
        had = d.get("link_styles") or {}
        got = linkstyle.migrate(had, labstore.read(core.LABS + lab).view()) if had else had
        if got != had:                                # each says from now on which two ends it is for
            d["link_styles"] = got
            linkstyle._save(path, d)
    return got


EXTRA_ROUTES[("GET", "/link/styles")] = link_styles
# POST /link/style removed 12-02: a style change is the lab operation `link_style` (linkstyle.py: undo, shared live)
TICKS.append(git_auto_tick)
EXTRA_ROUTES[("POST", "/git/auto")] = git_auto
EXTRA_ROUTES[("GET", "/git/show")] = git_show
EXTRA_ROUTES[("POST", "/git/restore")] = git_restore
EXTRA_ROUTES[("GET", "/github")] = lambda c: gh_state()
EXTRA_ROUTES[("POST", "/github/connect")] = gh_connect
EXTRA_ROUTES[("POST", "/github/disconnect")] = gh_disconnect
EXTRA_ROUTES[("POST", "/github/create")] = gh_create
EXTRA_ROUTES[("POST", "/git/commit")] = git_commit
EXTRA_ROUTES[("GET", "/git/log")] = git_log
EXTRA_ROUTES[("GET", "/git/remote")] = git_remote_get
threading.Thread(target=lambda: gh_state(fresh=True), daemon=True).start()     # warm the GitHub check so the first History open is fast
EXTRA_ROUTES[("POST", "/git/remote")] = git_remote_set
# ---------------------------------------------------------------- inventory
def inventory(c):
    import web
    lab = need_lab(c.user)
    addr = web.addresses(c.user, c.cookie, lab)
    hosts = [{"node": int(nid), "name": re.sub(r"[^A-Za-z0-9_.-]", "_", a.get("name") or f"node{nid}"), "template": a.get("template") or "other",
              "address": addr.get(nid)} for nid, a in sorted(lab_nodes(lab).items(), key=lambda kv: int(kv[0]))]
    if c.q.get("format", "ansible") == "json":
        return hosts
    lines = [f"# Ansible inventory for {lab}, generated by twinax lab {time.strftime('%Y-%m-%d %H:%M')}"]
    for tpl in sorted({h["template"] for h in hosts}):
        lines += ["", f"[{re.sub(r'[^A-Za-z0-9_]', '_', tpl)}]"]
        for h in hosts:
            if h["template"] == tpl:
                lines.append(f"{h['name']} ansible_host={h['address']}" if h["address"] else f"# {h['name']} has no known address yet")
    c.handler.reply(200, raw=("\n".join(lines) + "\n").encode(), ctype="text/plain; charset=utf-8")
    return core.SENT


# ---------------------------------------------------------------- pyATS testbed (F29)
# template prefix -> (Unicon's os, pyATS type); the first match wins, so longer prefixes come first. Unknown: "generic", which
# Unicon drives by its prompt alone.
TESTBED_OS = (("asav", "asa", "firewall"), ("csr", "iosxe", "router"), ("c8000v", "iosxe", "router"), ("cat8", "iosxe", "router"),
              ("cat9", "iosxe", "switch"), ("viosl2", "ios", "switch"), ("vios", "ios", "router"), ("iol", "ios", "router"),
              ("c1710", "ios", "router"), ("c3725", "ios", "router"), ("c7200", "ios", "router"), ("c2600", "ios", "router"),
              ("c3660", "ios", "router"), ("nxos", "nxos", "switch"), ("titanium", "nxos", "switch"), ("xrv", "iosxr", "router"),
              ("veos", "eos", "switch"), ("ceos", "eos", "switch"), ("vmx", "junos", "router"), ("vsrx", "junos", "firewall"),
              ("vjunosswitch", "junos", "switch"), ("vjunos", "junos", "router"), ("vqfx", "junos", "switch"),
              ("fortinet", "generic", "firewall"), ("paloalto", "generic", "firewall"), ("frr", "linux", "router"),
              ("linux", "linux", "server"), ("docker", "linux", "server"), ("vpcs", "generic", "server"))


def testbed_os(attrs):
    """(os, type) of one device for a pyATS testbed: by its type's name; an IOL or switch image says layer 2."""
    t = str(attrs.get("template") or "").lower()
    os_, kind = next(((o, k) for p, o, k in TESTBED_OS if t.startswith(p)), ("generic", "router"))
    if os_ == "ios" and "l2" in str(attrs.get("image") or "").lower():
        kind = "switch"
    if os_ == "generic" and str(attrs.get("type") or "") == "docker":
        os_, kind = "linux", "server"
    return os_, kind


def testbed_text(lab_name, host, rows):
    """The testbed of a lab. rows: [(name, attrs, console port, saved login or None)]. A device with a saved login carries it; one
    without has none (no password is ever invented or written blank): its console is used as it answers. No testbed-wide
    %ASK{}: pyATS asks it when the file is loaded, so a script waited on the keyboard (live proof, 12-23)."""
    from labyaml.yamlsub import dumps
    devices, seen = {}, set()
    for name, attrs, port, login in rows:
        key, more = name, 1
        while key in seen:                                           # two devices of one name: the second gets its number, and
            key = f"{name}-{attrs.get('id') or len(seen)}" + (f"-{more}" if more > 1 else "")    # one more if that is a name too
            more += 1
        seen.add(key)
        os_, kind = testbed_os(attrs)
        d = {"os": os_, "type": kind, "custom": {"twinax_type": str(attrs.get("template") or "")},
             "connections": {"cli": {"protocol": "telnet", "ip": host, "port": int(port)}}}
        if login and (login.get("user") or login.get("password")):
            d["credentials"] = {"default": {"username": login.get("user") or "", "password": login.get("password") or ""}}
            if login.get("enable"):
                d["credentials"]["enable"] = {"password": login["enable"]}
        devices[key] = d
    doc = {"testbed": {"name": re.sub(r"[^A-Za-z0-9_.-]+", "_", lab_name).strip("_") or "lab"}, "devices": devices}
    return dumps(doc, header=f"# pyATS testbed of the lab {lab_name}, written by twinax lab {time.strftime('%Y-%m-%d %H:%M')}.\n"
                             "# Each device is reached on its console (telnet to the server), with the login saved in its settings when it has one.")


def testbed(c):
    """GET /labs/testbed?lab= -> {"name", "text"}: the lab as a pyATS testbed. The ports are those of the copy that runs now
    (another person's, when this account joined it), else this account's own."""
    import live
    lab = need_lab(c.user)
    path = f"{LABDIR}/{lab_uuid(lab, c.cookie)}.json"
    pod = live.running_pod_of(lab_uuid(lab, c.cookie))
    tenant = pod if pod is not None else int(c.user["tenant"])
    host = (c.handler.headers.get("X-Forwarded-Host") or c.handler.headers.get("Host") or "").split(",")[0].strip()
    host = re.sub(r":\d+\Z", "", host).strip("[]") or "127.0.0.1"
    d = load(path)
    rows = [(a.get("name") or f"node{nid}", {**a, "id": nid}, core.console_port_of(lab_uuid(lab, c.cookie), int(nid), tenant),
             push_settings(d, lab, nid) if str(nid) in d.get("push", {}) or a.get("template") in FIRST_LOGIN else None)
            for nid, a in sorted(lab_nodes(lab).items(), key=lambda kv: int(kv[0]))]
    name = labpath.name(lab.rsplit("/", 1)[-1])
    return {"name": f"{name}-testbed.yaml", "text": testbed_text(name, host, rows)}


# ---------------------------------------------------------------- ready hooks
ON_READY = []        # callables (tenant, node, lab_id) run once per boot when a device is ready (live.py calls them)


# ---------------------------------------------------------------- workbook
def task_ids(ids):
    """One id per task: the first of a name keeps it; a task with none, or one already taken, gets the next free tN."""
    seen, out = set(), []
    for i in ids:
        i = str(i) if i else ""
        out.append(i if i and i not in seen else None)
        seen.add(i)
    taken, n = {i for i in out if i}, 0
    for k, i in enumerate(out):
        if i is None:
            n += 1
            while f"t{n}" in taken:
                n += 1
            out[k] = f"t{n}"
            taken.add(out[k])
    return out


def tasks_of(d):
    """The workbook of one lab's data file, as it is read."""
    wb = d.get("workbook")
    tasks = [t for t in (wb.get("tasks") if isinstance(wb, dict) else None) or [] if isinstance(t, dict)]
    if not tasks:
        return {"tasks": []}
    # a file saved with two tasks of one id (older builds) is read with them told apart: the page keys its list by id
    return {**wb, "tasks": [{**t, "id": i, "checks": t.get("checks") or []} for t, i in zip(tasks, task_ids(t.get("id") for t in tasks))]}


def workbook_get(c):
    wb = tasks_of(load(lab_file(c)[0]))
    return {**wb, "rev": core.version_of(wb["tasks"])}


def clean_tasks(tasks):
    if not isinstance(tasks, list) or len(tasks) > 100:
        raise Fail(400, "tasks must be a list (max 100)")
    clean = []
    ids = task_ids(t.get("id") if isinstance(t, dict) else None for t in tasks)
    for i, t in enumerate(tasks):
        if not isinstance(t, dict) or not str(t.get("title", "")).strip():
            raise Fail(400, f"task {i + 1} needs a title")
        checks = t.get("checks") or []
        for k, most, what in (("title", 200, "title"), ("text", 20000, "text")):
            if len(str(t.get(k) or "")) > most:                # cut without a word before (Duet C-415)
                raise Fail(400, f"task {i + 1}: its {what} has {len(str(t[k]))} characters, {most} at most")
        if not isinstance(checks, list) or any(not isinstance(k, dict) or "command" not in k or "node" not in k for k in checks):
            raise Fail(400, f"task {i + 1}: each check needs node and command")
        clean.append({"id": ids[i],"title": str(t["title"]), "text": str(t.get("text") or ""), "checks": checks})
    return clean


def workbook_set(c):
    path, lab = lab_file(c)
    clean = clean_tasks(c.body.get("tasks"))
    with lock:
        d = load(path)
        core.same_version(c.body, tasks_of(d)["tasks"])
        d["workbook"] = {"tasks": clean}
        save(path, d, c, lab)
    return {**d["workbook"], "rev": core.version_of(clean)}


def workbook_run(c):
    out = []
    for t in workbook_get(c)["tasks"]:
        if c.body.get("task") and t["id"] != c.body["task"]:
            continue
        if not t["checks"]:
            out.append({"id": t["id"], "title": t["title"], "pass": None, "results": []})
            continue
        r = core.lab_check(c.user, c.cookie, {"checks": t["checks"]})
        out.append({"id": t["id"], "title": t["title"], "pass": r["passed"] == r["total"], "results": r["results"]})
    return {"tasks": out, "passed": sum(1 for t in out if t["pass"]), "total": sum(1 for t in out if t["pass"] is not None)}


# ---------------------------------------------------------------- config at boot for devices with no config script of their own
# A saved startup-config is applied by the builder for vEOS, ASAv, CSR, vIOS and others. There is nothing for FortiGate, so a
# FortiGate always boots blank. This types the saved config into the console once the node shows a prompt.
import base64
FIRST_LOGIN = {}     # no built-in credentials: twinax only logs in with what the user typed for that node


def saved_config(lab, node):
    """The node's startup-config as stored in the lab file (works without anyone's session)."""
    try:
        root = labstore.tree(core.LABS + lab).getroot()
    except (OSError, ValueError):
        return ""
    for cfg in root.iter("config"):
        if cfg.get("id") == str(node) and cfg.text:
            try:
                return base64.b64decode(cfg.text).decode(errors="replace")
            except ValueError:
                return ""
    return ""


def console_login(tenant, node, cred, attempts=3, lab_id=None):
    """Log in, retrying a few times: a device often shows its login prompt before it is ready to accept one."""
    for i in range(attempts):
        r = _console_login(tenant, node, cred, lab_id)
        if r or r is None:
            return bool(r)
        time.sleep(10)
    return False


def _console_login(tenant, node, cred, lab_id=None):
    """Get from a login prompt to a command prompt, including a forced first password change. True if at a prompt."""
    say = lambda text, wait=2.5: core.console_io(tenant, node, send=text, wait=wait, wake=False, lab_id=lab_id)
    out = core.console_io(tenant, node, wait=1.5, lab_id=lab_id)
    tail = lambda s: ([l for l in s.split("\n") if l.strip()][-1:] or [""])[0]
    for _ in range(4):
        last = tail(out)
        if "login:" in last.lower() or "username:" in last.lower():
            out = say(cred["user"])
        elif "new password" in last.lower() or "confirm password" in last.lower():
            if not cred.get("new_password"):
                return None           # never choose a device password on the user's behalf (and do not retry)
            out = say(cred["new_password"], 3)
        elif "password:" in last.lower():
            out = say(cred["password"], 3.5)
            if "login incorrect" in out.lower() or "login:" in tail(out).lower():
                return None           # wrong password: stop, do not keep guessing
        else:
            break
    return bool(re.search(r"[#>$] ?$", tail(out)))


def push_config(tenant, node, lab, text, cred, typed=None, lab_id=None):
    """`typed`: a list given by the push after boot, which gets each line before it is typed (a refusal after it is
    never waited on to type the config again: reader of fault 27). `lab_id`: the lab whose device it is (one number
    may run in two labs of a user)."""
    import cfgrunner
    method = cfgrunner.push_method((lab_nodes(lab).get(str(node)) or {}).get("template"))
    if method is False:
        raise Fail(409, "its config cannot be typed into its console: wipe it, and it takes its saved config at its next start")
    if method:
        core.console_io(tenant, node, wait=1.5, lab_id=lab_id)           # refused while a question waits on its console
        if typed is not None:
            typed.append(True)
        r = cfgrunner.RUNNER.push(lab_id, node, tenant, method, text) or {}
        if r.get("result") not in ("applied", "partial"):
            raise Fail(409, r.get("reason") or "could not reach a command prompt on that node")
        return {"node": int(node), "lines": len(text.splitlines()), "ok": r["result"] == "applied", "said": r["reason"]}
    if not console_login(tenant, node, cred, lab_id=lab_id):
        raise Fail(409, "could not reach a command prompt on that node")
    lines = [l.rstrip() for l in text.splitlines() if l.strip() and not l.lstrip().startswith(("#", "!"))]
    for l in lines:
        if typed is not None:
            typed.append(l)
        core.console_io(tenant, node, send=l, wait=0.3, wake=False, lab_id=lab_id)
    out = core.console_io(tenant, node, wait=1.2, lab_id=lab_id)
    return {"node": int(node), "lines": len(lines), "ok": bool(re.search(r"[#>$] ?$", ([x for x in out.split("\n") if x.strip()][-1:] or [""])[0]))}


def push_settings(d, lab, node):
    tpl = (lab_nodes(lab).get(str(node)) or {}).get("template", "")
    return {"user": "admin", "password": "", "new_password": None, **FIRST_LOGIN.get(tpl, {}), **d.get("push", {}).get(str(node), {})}


def configs_push(c):
    path, lab = lab_file(c)
    node = str(int(c.body.get("node", 0)))
    lab_id = lab_uuid(lab, c.cookie)
    if (lab_id, node) not in core.running_pairs(c.user["tenant"]):      # on whichever machine (P-4), in this lab (A2)
        raise Fail(409, "that node is not running in this lab")
    if c.body.get("name"):
        f = core.set_path(lab, c.cookie, c.body["name"])
        if not os.path.exists(f):
            raise Fail(404, "no such config set")
        text = (json.load(open(f))["nodes"].get(node) or {}).get("data") or ""
    else:
        text = saved_config(lab, node)
    if not text.strip():
        raise Fail(404, "that node has no saved config to push")
    return push_config(c.user["tenant"], node, lab, text, push_settings(load(path), lab, node), lab_id=lab_id)


def configs_autopush(c):
    path, lab = lab_file(c)
    node = str(int(c.body.get("node", 0)))
    if node not in lab_nodes(lab):
        raise Fail(404, "no such node")
    with lock:
        d = load(path)
        s = d.setdefault("push", {}).setdefault(node, {})
        s["auto"] = bool(c.body.get("enable"))
        for k in ("user", "password", "new_password"):
            if k in c.body:
                s[k] = str(c.body[k])[:100]
        # the device's own enable secret and licence text, for the steps its family's definition types (cfgrunner.py):
        # None takes one out again; kept in this lab's settings file (0600), never sent back by any route
        for k, most in (("enable_secret", 100), ("licence", 20000)):
            if k in c.body:
                key = "enable" if k == "enable_secret" else k
                if c.body[k] is None:
                    s.pop(key, None)
                else:
                    s[key] = str(c.body[k])[:most]
        save(path, d, c, lab)
    return {"node": int(node), "auto": s["auto"]}


def autopush_list(c):
    path, lab = lab_file(c)
    push = load(path).get("push", {})
    return [{"node": int(n), "name": a.get("name"), "template": a.get("template"), "auto": bool(push.get(n, {}).get("auto")),
             "has_config": bool(saved_config(lab, n).strip())} for n, a in sorted(lab_nodes(lab).items(), key=lambda kv: int(kv[0]))]


def push_wanted(lab_id, node):
    """Is this node's saved config pushed after each boot (the Configs panel's switch)?"""
    return bool(load(f"{LABDIR}/{lab_id}.json").get("push", {}).get(str(node), {}).get("auto"))


ASKED = "waiting for an answer"       # what core._not_into says of a console at a question (never typed into)
ASKED_WAIT_S, ASKED_EVERY_S = 1800, 10
_waiting = set()                       # (lab, node) whose hook waits for its question to be answered


def say_push(lab_id, node, why):
    try:
        import engine
        lab = lab_paths().get(lab_id)
        if lab:
            engine.get(core.LABS + lab).emit({"op": "config_push", "node": int(node), "said": why[:300]}, "twinax")
    except Exception:
        logging.exception("config push of %s/%s: its failure not shown", lab_id, node)


def autopush_on_ready(tenant, node, lab_id):
    """Pushes the saved config once per boot. A vIOS is `ready` at its setup question (D-N6), where the push is refused
    (409) and nothing is typed: wait for the person's answer, up to ASKED_WAIT_S, one waiting hook per device (fault 27)."""
    key, end, mine = (lab_id, str(node)), time.time() + ASKED_WAIT_S, False
    try:
        while push_wanted(lab_id, node):
            d = load(f"{LABDIR}/{lab_id}.json")
            lab = lab_paths().get(lab_id)
            text = saved_config(lab, node) if lab else ""
            if not text.strip():
                return
            typed = []
            try:
                r = push_config(tenant, node, lab, text, push_settings(d, lab, node), typed=typed, lab_id=lab_id)
                print(f"autopush {lab} node {node}: {r}", flush=True)
                if not r["ok"] and r.get("said"):
                    say_push(lab_id, node, r["said"])
                return
            except Fail as e:
                if ASKED not in str(e) or typed or time.time() >= end:     # asked after lines went in: never typed again
                    raise
                with lock:
                    if not mine and key in _waiting:           # an older hook of this device waits already: it pushes
                        return
                    _waiting.add(key)
                    mine = True
            time.sleep(ASKED_EVERY_S)
    except Exception as e:                             # nobody pressed a button that could answer: said in the open lab
        say_push(lab_id, node, str(e) if isinstance(e, Fail) else core.server_error(e))
        raise
    finally:
        if mine:
            with lock:
                _waiting.discard(key)


ON_READY.append(autopush_on_ready)
EXTRA_ROUTES[("GET", "/workbook")] = workbook_get
EXTRA_ROUTES[("POST", "/workbook")] = workbook_set
EXTRA_ROUTES[("POST", "/workbook/run")] = workbook_run
EXTRA_ROUTES[("POST", "/configs/push")] = configs_push
EXTRA_ROUTES[("POST", "/configs/autopush")] = configs_autopush
EXTRA_ROUTES[("GET", "/configs/autopush")] = autopush_list
# ---------------------------------------------------------------- shared running lab between users
# Every user has a pod: its own running nodes, consoles and open lab. A user listed in shared_pods.json
# works in another user's pod instead (sign-in reads this file), so both drive the same running lab.
SHARE = core.DATA + "/shared_pods.json"
USER_OK = re.compile(r"[A-Za-z0-9_.@-]{1,64}")


def share_get(c):
    core.need_admin(c.user)                # every account's name and the lab it joined (review ar20, item 1)
    try:
        m = json.load(open(SHARE))
    except (OSError, ValueError):
        m = {}
    pods = {u: int(i) for i, u in core.sql("select id, username from pods")}
    users = [r[0] for r in core.sql("select username from users order by username")]
    owner = {i: u for u, i in pods.items()}
    return [{"user": u, "own_pod": pods.get(u), "shares_with": owner.get(m[u]) if isinstance(m.get(u), int) else None,
             "joined": {"owner": owner.get(m[u]["pod"]), "lab": m[u]["lab"]} if isinstance(m.get(u), dict) else None} for u in users]


def share_set(c):
    core.need_admin(c.user)
    user, with_ = str(c.body.get("user", "")), str(c.body.get("with") or "")
    if not USER_OK.fullmatch(user) or (with_ and not USER_OK.fullmatch(with_)):
        raise Fail(400, "bad user name")
    try:
        m = json.load(open(SHARE))
    except (OSError, ValueError):
        m = {}
    if with_:
        if with_ == user:
            raise Fail(400, "a user cannot share with themselves")
        import accounts
        try:
            m[user] = int(accounts.ensure_pod(with_))         # one that never signed in gets its place now (Duet C-305)
        except accounts.NoPod:
            raise Fail(409, f"{with_} has no free work space on this server right now")
        except accounts.AccountError:
            raise Fail(404, f"there is no account {with_}")
    else:
        m.pop(user, None)
    with open(SHARE + ".tmp", "w") as f:
        json.dump(m, f)
    os.chmod(SHARE + ".tmp", 0o644)
    os.replace(SHARE + ".tmp", SHARE)
    return share_get(c)


_orphans = {"at": 0}


def orphan_pods_tick():
    """A pod record can be left behind when a user is deleted, and adding the next user then fails
    because its pod number is taken. Remove pod records that belong to no user."""
    if time.time() - _orphans["at"] < 60:
        return
    _orphans["at"] = time.time()
    core.sql("delete from pods where username not in (select username from users)")


TICKS.append(orphan_pods_tick)
EXTRA_ROUTES[("GET", "/admin/share")] = share_get
EXTRA_ROUTES[("POST", "/admin/share")] = share_set
EXTRA_ROUTES[("GET", "/labs/testbed")] = testbed
EXTRA_ROUTES[("GET", "/inventory")] = inventory
TICKS.append(schedule_tick)
import conrecm
TICKS.append(conrecm.tick)                 # console record: no attachment without a device, no record of a deleted lab
EXTRA_ROUTES[("GET", "/groups")] = groups_list
EXTRA_ROUTES[("POST", "/groups")] = groups_set
EXTRA_ROUTES[("POST", "/groups/start")] = lambda c: group_run(c, "start")
EXTRA_ROUTES[("POST", "/groups/stop")] = lambda c: group_run(c, "stop")
EXTRA_ROUTES[("GET", "/schedule")] = schedule_list
EXTRA_ROUTES[("GET", "/schedule/clock")] = schedule_clock
EXTRA_ROUTES[("POST", "/schedule")] = schedule_add
EXTRA_ROUTES[("POST", "/schedule/delete")] = schedule_delete

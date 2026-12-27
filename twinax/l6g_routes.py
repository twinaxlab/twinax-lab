"""twinax's own routes for brief L6g (host-side pieces), and the service threads they need. Loaded by twinax.py with
the other feature modules. Every /admin/ route is admin-only (core.need_admin) and is reached as /manage/ too.

  GET  /admin/l6g/logs/sources              {"nodes": [{"id", "name", "sources": [...]}]}: every machine's twinax logs
  GET  /admin/l6g/logs?node=&source=&lines=&q=&after=    lines of one log; `after` (from the last answer) tails it
  GET  /admin/l6g/sysinfo                   the bug-report bundle (.tar.gz, scrubbed: l6g_sysinfo)
  GET  /admin/l6g/proxy                     the outbound proxy (no password shown)
  POST /admin/l6g/proxy                     {url, no_proxy, keep_password}
  GET  /admin/l6g/update                    releases kept, current/previous, GitHub, members and their holds, history
  POST /admin/l6g/update/upload             {id?, offset, data (base64)} one piece of a release file -> {id, received}
  POST /admin/l6g/update/upload/finish      {id} -> the release, checked (signature, every package)
  POST /admin/l6g/update/fetch              {version}: a GitHub release, then the same checks
  POST /admin/l6g/update/check              look at GitHub now
  POST /admin/l6g/update/daily              {on}: look at GitHub by itself once a day (off by default)
  POST /admin/l6g/update/install            {version}
  POST /admin/l6g/update/fallback           back to the previous release
  POST /admin/l6g/update/hold               {member, hold}: keep a member on the agent it runs
  GET  /l6g/helpers?os=windows|linux        the desktop helper pack (any signed-in user)
  POST /l6g/capture/link                    {node, iface, filter?} -> {"url": "capture://..."} for the helper's Wireshark
  GET  /l6g/capture/stream?t=               the live capture a link's ticket opens (core lets it in before sign-in: the
                                            ticket is the sign-in, once, within TICKET_S)
"""
import concurrent.futures, contextlib, glob, logging, os, re, secrets, sys, threading, time, urllib.parse, uuid

import core
from core import Fail

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
import l6g_fwstore, l6g_helpers, l6g_logread, l6g_logrotate, l6g_proxy, l6g_sysinfo, l6g_update

log = logging.getLogger("twinax.l6g")
TICKET_S = 120
_tickets, _tick_lock = {}, threading.Lock()


def _admin(fn):
    def route(c):
        core.need_admin(c.user)
        return fn(c)
    return route


# ------------------------------------------------------------------ the machines
def _cluster():
    try:
        import cluster
        return cluster.CTL
    except Exception:
        return None


def members():
    ctl = _cluster()
    if not ctl:
        return []
    try:
        return [m for m in ctl.store.all() if m.id != "master"]
    except Exception:
        return []


def _silent(m, e):
    """Why a machine gave no answer, for a person: a network error's number and words stay in the service log."""
    if isinstance(e, OSError):
        log.info("%s did not answer: %s", m.name, e)
        return f"{m.name} did not answer."
    return f"{m.name} did not answer: {e}"


def member_call(mid, path, body, timeout=20, session=None):
    """POST `body` to `path` on member `mid`'s agent over the cluster's own connection (as counters() does)."""
    import clusterstate, pairing, pki
    ctl = _cluster()
    m = ctl.store.get(mid) if ctl else None
    if not m:
        raise Fail(404, "that machine is not in the cluster")
    if m.state not in clusterstate.ANSWERS:                     # known to be gone: not dialled (Logs waited 12 s for three of them)
        raise Fail(503, f"{m.name} is not online.")
    cert, key = pki.server_files(ctl.dir)
    try:
        sess = (session or pairing.Session)(m.dial or m.addr, int((m.caps or {}).get("agent_port") or ctl.agent_port), timeout,
                                            client=(cert, key))
    except Exception as e:
        raise Fail(503, _silent(m, e))
    try:
        if m.fp and sess.fp != m.fp:
            raise Fail(503, f"{m.name} did not show its own certificate")
        code, d = sess.call(path, body)
    except Fail:
        raise
    except Exception as e:
        raise Fail(503, _silent(m, e))
    finally:
        sess.close()
    if code == 404 and (d or {}).get("error") == "unknown":
        raise Fail(409, f"the agent on {m.name} is older than this page: update that machine")
    if code != 200:
        raise Fail(code if 400 <= code < 500 else 503, (d or {}).get("error") or f"{m.name} answered {code}")
    return d


# ------------------------------------------------------------------ logs
def log_files():
    """{source id: path} of twinax's own log files on this server (job logs, uploads, updates)."""
    out = {}
    dirs = [core.DATA, getattr(sys.modules.get("store"), "UPLOAD_ROOT", None), l6g_update.rel_dir()]
    for d in dirs:
        if not d:
            continue
        # a log the rotation compressed keeps its name here (its `.gz` is read as the same log, l6g_logread._file): it
        # vanished from this list once compressed (audit 12-08, M96)
        found = glob.glob(os.path.join(d, "*.log")) + [g for g in glob.glob(os.path.join(d, "*.log.gz")) if not os.path.exists(g[:-3])]
        for p in sorted(found, key=lambda p: -os.path.getmtime(p))[:200]:
            out["file:" + os.path.basename(p[:-3] if p.endswith(".gz") else p)] = p
    return out


def rotate_dirs():
    return [d for d in (core.DATA, getattr(sys.modules.get("store"), "UPLOAD_ROOT", None), l6g_update.rel_dir()) if d]


def running_logs():
    out = []
    for j in list(getattr(core, "jobs", {}).values()):
        try:
            if j.get("log") and j["proc"].poll() is None:
                out.append(j["log"])
        except Exception:
            continue
    return out


def r_log_sources(c):
    files = log_files()
    here = l6g_logread.sources(files)
    for s in here:                                           # when each was last written: the newest first
        if s["id"] in files:
            with contextlib.suppress(OSError):
                s["at"] = int(os.path.getmtime(files[s["id"]]))
    here.sort(key=lambda s: -s.get("at", 1 << 62) if s["id"] in files else -(1 << 62))

    def ask(m):
        entry = {"id": m.id, "name": m.name, "state": m.state, "sources": []}
        try:
            entry["sources"] = member_call(m.id, "/l6g/logs", {"list": True}, 8)["sources"]
        except Fail as e:
            entry["reason"] = e.msg
        return entry
    others = [m for m in members() if not (m.caps or {}).get("agent_port")]      # not the agent beside this service: listed above
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(8, len(others)))) as pool:
        return {"nodes": [{"id": "master", "name": "this server", "sources": here}, *pool.map(ask, others)]}


def r_logs(c):
    node, q = c.q.get("node") or "master", c.q
    args = {"source": q.get("source") or "", "lines": q.get("lines") or 200, "q": q.get("q") or "", "after": q.get("after") or None}
    if node != "master":
        return _named(member_call(node, "/l6g/logs", args, 30))
    try:
        return _named(l6g_logread.read(args["source"], args["lines"], args["q"], args["after"], log_files()))
    except l6g_logread.Bad as e:
        raise Fail(400, str(e))


def _named(out):
    """Each line of a device with `who`: its lab and its name, not only the name of its unit (look list 88)."""
    seen = {}

    def who(unit):
        m = re.match(r"twinax-([0-9a-f]{8})-(\d+)\b", unit)
        if not m:
            return None
        try:
            rel = next((p for i, p in core.lab_paths().items() if i.startswith(m[1])), None)
            name = rel and (core.lab_nodes(rel).get(m[2]) or {}).get("name")
        except Exception:                                    # a lab file being written: the line keeps its unit's name
            return None
        return f"{rel.strip('/').removesuffix('.yaml')}, {name}" if name else None
    for l in out.get("lines") or []:
        u = str(l.get("unit") or "")
        if u not in seen:
            seen[u] = who(u)
        if seen[u]:
            l["who"] = seen[u]
    return out


# ------------------------------------------------------------------ bug report
def _known_names():
    users, hosts = set(), {os.uname().nodename}
    try:
        import accounts
        # accounts.users() is {name: account}: read as a list of accounts it gave strings, the set stayed empty, and a
        # bug report (made to be attached in public) kept every other account's name (audit 12-08, M14)
        users |= {str(n) for n in accounts.users()}
    except Exception as e:
        # without the account names the report would carry them in plain text: it is not made (Codex part 3, E25)
        raise Fail(503, f"the account list could not be read ({e}): the report is not made, it would name accounts. Try again in a moment")
    try:
        import policy
        users |= set((policy.load() or {}).get("users", {}).keys())
    except Exception:
        pass
    for m in members():
        hosts |= {m.name, (m.caps or {}).get("hostname")}
    hosts |= l6g_sysinfo.far_hosts()
    try:
        hosts.add(urllib.parse.urlsplit(l6g_proxy.get()["url"] or "").hostname)
    except (OSError, ValueError, KeyError):
        pass
    return users, hosts


def r_sysinfo(c):
    users, hosts = _known_names()
    scrub = l6g_sysinfo.Scrubber(users | {c.user.get("username")}, hosts)
    try:
        import twinax_agent
        agent_v = twinax_agent.VERSION
    except Exception:
        agent_v = "?"
    try:
        import twinaxqemu
        nq = twinaxqemu.current()
    except Exception:
        nq = None
    run_q = (f"twinax {getattr(core, 'VERSION', '?')}, agent {agent_v}, twinax QEMU {nq or 'not installed'}\n"
             f"update: {l6g_update.public()}\n\n" + l6g_sysinfo.units_text())
    clust = []
    for m in members():
        caps = m.caps or {}
        clust.append({"machine": f"machine-{len(clust) + 1}", "state": m.state, "agent": caps.get("agent"), "kernel": caps.get("kernel"),
                      "distro": caps.get("distro"), "arch": caps.get("arch"), "cpus": caps.get("cpus"), "ram_mb": caps.get("ram_mb"),
                      "kvm": caps.get("kvm"), "qemu": caps.get("qemu_version"), "uefi": caps.get("uefi"), "pkg": caps.get("pkg")})
    collect = {"system.txt": l6g_sysinfo.system_text(), "twinax.txt": run_q, "cluster.json": clust,
               "journal.txt": l6g_sysinfo.journal_text()}
    for n, m in enumerate(members(), 1):                                 # entries are numbered: a file name never names a host
        try:
            rep = member_call(m.id, "/l6g/sysinfo", {}, 60)
            collect[f"machines/machine-{n}.txt"] = "\n\n".join(str(rep.get(k) or "") for k in ("system", "units", "journal"))
        except Fail as e:
            collect[f"machines/machine-{n}.txt"] = f"(not read: {e.msg})"
    age = lambda p: -os.path.getmtime(p) if os.path.exists(p) else 0        # the newest five of every folder together
    for p in sorted(log_files().values(), key=age)[:5]:
        collect["logs/" + os.path.basename(p).removesuffix(".gz")] = l6g_sysinfo.tail_file(p)
    data = l6g_sysinfo.bundle(collect, scrub)
    name = time.strftime("twinax-report-%Y%m%d-%H%M.tar.gz", time.gmtime())
    c.handler.reply(200, raw=data, ctype="application/gzip", extra={"Content-Disposition": f'attachment; filename="{name}"'})
    return core.SENT


# ------------------------------------------------------------------ proxy
def r_proxy_get(c):
    return l6g_proxy.public()


def r_proxy_set(c):
    url, lost = str(c.body.get("url") or "").strip(), ""
    if url and c.body.get("keep_password"):
        import urllib.parse
        old = urllib.parse.urlsplit(l6g_proxy.get()["url"] or "")
        new = urllib.parse.urlsplit(url)
        # the same scheme too: a saved password never moves from https to a clear-text http proxy (audit 12-13, C2-13)
        if old.username and not new.password and new.username in (None, old.username):
            if (old.scheme, old.hostname, old.port) == (new.scheme, new.hostname, new.port):
                url = f"{new.scheme}://{old.netloc}"
            elif new.username is None or old.password:
                lost = urllib.parse.unquote(old.username)
    try:
        if url and c.body.get("no_proxy") != l6g_proxy.get()["no_proxy"]:
            l6g_proxy.refuse_ranges(c.body.get("no_proxy"))
        did = l6g_proxy.apply(url, c.body.get("no_proxy"))
    except l6g_proxy.Bad as e:
        raise Fail(400, str(e))
    log.info("proxy %s by %s", "set" if url else "removed", c.user.get("username"))
    return {**l6g_proxy.public(), "did": did, "account_left": lost}      # another address: the account stays behind, said on the page


# ------------------------------------------------------------------ update
def r_update(c):
    out = l6g_update.public(installed=getattr(core, "VERSION", None))
    holds = set(out["holds"])
    out["members"] = [{"id": m.id, "name": m.name, "state": m.state, "agent": (m.caps or {}).get("agent"),
                       "behind": l6g_update.behind(m.caps or {}, installed=getattr(core, "VERSION", None)),
                       "pkg": (m.caps or {}).get("pkg"), "held": m.id in holds,
                       "note": l6g_update.agent_note(m.id, m.caps or {}, installed=getattr(core, "VERSION", None))} for m in members()
                      if not (m.caps or {}).get("agent_port")]   # the agent beside this service comes with twinax itself; note: review of the fixes, A13
    return out


def _bad(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except l6g_update.Bad as e:
        raise Fail(400, str(e))


def r_upload(c):
    uid = str(c.body.get("id") or uuid.uuid4().hex)
    got = _bad(l6g_update.upload_chunk, uid, c.body.get("offset", 0), c.body.get("data") or "")
    return {"id": uid, "received": got}


def _summary(man):
    return {"version": man["version"], "date": man.get("date"), "notes": (man.get("notes") or "")[:2000],
            "files": sorted(man["files"])}


def r_upload_finish(c):
    return _summary(_bad(l6g_update.upload_finish, str(c.body.get("id") or "")))


def r_fetch(c):
    v = str(c.body.get("version") or "")
    rel = next((r for r in (l6g_update.state().get("github") or {}).get("releases") or [] if r["version"] == v), None)
    if not rel:
        raise Fail(404, "that release is not among the ones GitHub listed: look again first")
    got = _summary(_bad(l6g_update.github_fetch, rel))
    _keep_installed()                                    # while the internet is there: the install itself needs it too
    return got


def _keep_installed():
    why = l6g_update.keep_installed(getattr(core, "VERSION", None))
    if why:
        log.warning("the release this server runs was not fetched: %s", why)


def r_check(c):
    if not l6g_update.GITHUB_REPO:
        raise Fail(409, "twinax lab is not published on GitHub yet: add a release file instead")
    got = l6g_update.check_github()
    return {**got, "newer": l6g_update.public(installed=getattr(core, "VERSION", None))["github"]["newer"]}


_daily_wake = threading.Event()               # turning the daily look on looks at once, not at the next hour


def r_daily(c):
    on = c.body.get("on")
    if not isinstance(on, bool):
        raise Fail(400, "on: true or false")
    if on and not l6g_update.GITHUB_REPO:
        raise Fail(409, "twinax lab is not published on GitHub yet: there is nothing to look at")
    l6g_update.set_daily(on)
    if on:
        _daily_wake.set()
    return l6g_update.public(installed=l6g_update.installed_version())


def daily_loop(wake=None, wait_s=3600):
    """The daily look: off until an admin turns it on (owner 12-20). Each hour, or at once when turned on, it looks when a
    day has passed since the last look; a failed look is said on the admin page (check_github keeps its error), never the
    end of this loop."""
    wake = wake or _daily_wake
    while True:
        wake.clear()
        try:
            if l6g_update.daily_due():
                l6g_update.check_github()
        except Exception as e:
            log.warning("the daily look at GitHub failed: %s", e)
        wake.wait(wait_s)


def server_busy():
    """What this server is in the middle of that its update would cut ("" when nothing), as a member refuses its own agent's
    update mid-work (audit 12-13, E1b-06: the package restarts the server's own agent and stops the service). Unknown is
    never "idle"."""
    try:
        job = (getattr(sys.modules.get("backup"), "state", None) or {}).get("job")    # not loaded: none can run
        job = job or (getattr(sys.modules.get("offsite"), "state", None) or {}).get("job")
        if job:
            return f"{job} is running"
        if any(j.get("state") == "running" for j in list((getattr(sys.modules.get("getimage"), "_jobs", None) or {}).values())):
            return "an image is being fetched or built"
        for name in ("snapshots", "l6e_imagecommit", "checks", "experiments"):
            jobs = getattr(sys.modules.get(name), "JOBS", None)
            for j in list(getattr(jobs, "_jobs", {}).values()):
                if j.get("running"):
                    return f"{j.get('label') or 'a lab job'} is running"
        if (getattr(sys.modules.get("movein_routes"), "RUN", None) or {}).get("proc"):     # a child of this service (E1-N4)
            return "Move labs here is running"
        for j in list((getattr(core, "jobs", None) or {}).values()):     # an image pulled or unpacked: children of it too
            if j["proc"].poll() is None:
                return f"the image job {j.get('name') or j.get('image_id')} is running"
        ctl = getattr(sys.modules.get("cluster"), "CTL", None)
        own = ctl._own_agent_id() if ctl is not None and hasattr(ctl, "_own_agent_id") else None
        rep = (ctl.reports.get(own) or {}) if own else {}
        if any(r.get("state") not in ("running", "stopped", "failed") for r in rep.get("running") or []):
            return "a device on this server is starting, stopping or moving"
        if any((v or {}).get("state") not in ("ready", "failed", None) for v in (rep.get("images") or {}).values()):
            return "an image is being copied on this server"
    except Exception as e:
        return f"its work could not be read ({e})"
    return ""


def _not_mid_work(c):
    """423 with the reason when the server is busy and the admin did not say "install anyway" (the page offers it)."""
    why = "" if c.body.get("anyway") is True else server_busy()
    if why:
        raise Fail(423, f"Not now: {why}; the update would cut it. Install anyway, or wait until it ends.")


def r_install(c):
    v = str(c.body.get("version") or "")
    _not_mid_work(c)
    _keep_installed()
    unit = _bad(l6g_update.start, v, "update", c.user.get("username"), installed=getattr(core, "VERSION", None))
    log.info("update to %s started by %s (%s)", v, c.user.get("username"), unit)
    return {"started": v}


def r_fallback(c):
    installed = getattr(core, "VERSION", None)
    prev = l6g_update._versions(l6g_update.state(), installed)[1]     # a record from before a hand install is no way back
    if not prev:
        raise Fail(409, "there is no previous release kept to go back to")
    _not_mid_work(c)
    _bad(l6g_update.start, prev, "fallback", c.user.get("username"), installed=installed)
    log.info("fallback to %s started by %s", prev, c.user.get("username"))
    return {"started": prev}


def r_hold(c):
    mid = str(c.body.get("member") or "")
    if not any(m.id == mid for m in members()):
        raise Fail(404, "that machine is not in the cluster")
    return {"holds": l6g_update.set_hold(mid, bool(c.body.get("hold")))}


# ------------------------------------------------------------------ helper packs and capture links
def r_helpers(c):
    os_name = c.q.get("os") or ""
    try:
        import webfront                                                 # capture links go to this server only, by its key
        cert = webfront.CERT[0]
        data = l6g_helpers.pack(os_name, _where(c.handler)[0], l6g_helpers.pin_of(cert) if cert else "")
    except ValueError as e:
        raise Fail(400, str(e))
    c.handler.reply(200, raw=data, ctype="application/zip",
                    extra={"Content-Disposition": f'attachment; filename="twinax-helper-{os_name}.zip"'})
    return core.SENT


def _where(handler):
    """host[:port] the page reached this server by, and whether over https."""
    h = (handler.headers.get("X-Forwarded-Host") or handler.headers.get("Host") or "").split(",")[0].strip()
    if not l6g_helpers.WHERE_OK.fullmatch(h):
        raise Fail(400, "the page's own address is not one a link can name")
    tls = (handler.headers.get("X-Forwarded-Proto") or "").lower() == "https"
    return h, tls


def r_capture_link(c):
    if not c.user.get("lab"):
        raise Fail(409, "open the lab first")
    q = {k: str(c.body[k]) for k in ("node", "iface", "filter", "seconds") if c.body.get(k) is not None}
    if "node" not in q or "iface" not in q:
        raise Fail(400, "name the device and its port")
    q.setdefault("seconds", str(core.MAX_CAPTURE_S))   # as the page's own live view: after 5 minutes Wireshark went quiet (Duet B-210)
    where, tls = _where(c.handler)
    t = secrets.token_urlsafe(24)
    now = time.time()
    with _tick_lock:
        for k in [k for k, v in _tickets.items() if v["until"] < now]:
            _tickets.pop(k, None)
        _tickets[t] = {"cookie": c.cookie, "lab": c.user["lab"], "q": q, "until": now + TICKET_S}
    return {"url": f"capture://{where}/{t}" + ("?s=1" if tls else ""), "valid_s": TICKET_S}


def capture_stream(handler, q):
    """GET /l6g/capture/stream?t=<ticket>: called by core before its sign-in check. The ticket is used once; the session
    it was made in must still be signed in, and every rule of a live capture applies as from the page."""
    with _tick_lock:
        tk = _tickets.pop(str(q.get("t") or ""), None)
    if not tk or tk["until"] < time.time():
        raise Fail(403, "this capture link has been used or is too old: open it again from the lab")
    user = core.whoami(tk["cookie"])
    if not user:                                     # signed out since the link was made: refused, never a 500 (agy 20)
        raise Fail(401, "you are no longer signed in: sign in, then open the capture again from the lab")
    try:
        import policy
        user["role"] = policy.role_of(user["username"])
    except ImportError:
        pass
    user["lab"] = tk["lab"]
    core.capture_live(handler, user, tk["cookie"], tk["q"])


# ------------------------------------------------------------------ registration and threads
R = core.EXTRA_ROUTES
R[("GET", "/admin/l6g/logs/sources")] = _admin(r_log_sources)
R[("GET", "/admin/l6g/logs")] = _admin(r_logs)
R[("GET", "/admin/l6g/sysinfo")] = _admin(r_sysinfo)
R[("GET", "/admin/l6g/proxy")] = _admin(r_proxy_get)
R[("POST", "/admin/l6g/proxy")] = _admin(r_proxy_set)
R[("GET", "/admin/l6g/update")] = _admin(r_update)
R[("POST", "/admin/l6g/update/upload")] = _admin(r_upload)
R[("POST", "/admin/l6g/update/upload/finish")] = _admin(r_upload_finish)
R[("POST", "/admin/l6g/update/fetch")] = _admin(r_fetch)
R[("POST", "/admin/l6g/update/check")] = _admin(r_check)
R[("POST", "/admin/l6g/update/daily")] = _admin(r_daily)
R[("POST", "/admin/l6g/update/install")] = _admin(r_install)
R[("POST", "/admin/l6g/update/fallback")] = _admin(r_fallback)
R[("POST", "/admin/l6g/update/hold")] = _admin(r_hold)
R[("GET", "/l6g/helpers")] = r_helpers
R[("POST", "/l6g/capture/link")] = r_capture_link


_settling = threading.Lock()


def settle_tick():
    """l6g_update.settle_cut in a thread of its own, one at a time: its package checks take seconds (minutes while
    another tool holds the package database), and the 5 s loop also flushes sessions and runs lab timers (review of LF-13)."""
    if not _settling.acquire(blocking=False):
        return

    def run():
        try:
            l6g_update.settle_cut(installed=getattr(core, "VERSION", None))
        except Exception as e:
            log.warning("a cut update not settled: %s", e)
        finally:
            _settling.release()
    try:
        threading.Thread(target=run, daemon=True, name="l6g-settle").start()
    except BaseException:                                # no thread (out of threads): the next tick tries again
        _settling.release()
        raise


def start(threads=True):
    """At the service's start (twinax.py calls it once): the proxy into this process, log rotation, the driver
    disk watch and the daily release check. Each failure is said once and harms nothing else."""
    try:
        l6g_proxy.load_into()
    except Exception as e:
        log.warning("proxy not loaded: %s", e)
    if not threads:
        return
    # an update cut by a power cut is said, and started again when it left the packages not whole, with no page open:
    # the agent stayed down after the boot until someone looked (Duet E:LIVE-3(c), 12-14)
    core.TICKS.append(settle_tick)
    try:
        l6g_logrotate.start(rotate_dirs, running_logs)
    except Exception as e:
        log.warning("log rotation not started: %s", e)
    try:
        l6g_update.upload_dir()                 # sweeps release uploads given up more than a day ago (E1b-09)
    except Exception as e:
        log.warning("old release uploads not swept: %s", e)
    try:
        import devdefs
        vendor = "AuthenticAMD" if "AuthenticAMD" in open("/proc/cpuinfo").read(4000) else "GenuineIntel"
        l6g_fwstore.watch(devdefs.names, lambda n: devdefs.get(n, vendor))
    except Exception as e:
        log.warning("driver disk watch not started: %s", e)
    if l6g_update.GITHUB_REPO:
        threading.Thread(target=daily_loop, daemon=True, name="l6g-releases").start()


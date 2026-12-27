"""A member updates its agent from its master (owner 12-05: "members update from their master, as today"), the way it
gets twinax QEMU: the master names the agent package of its current release (`agent_pkg` in the desired state, {"version",
"file", "size", "sha256"}), the agent fetches it like an image (checked against the master's sha256 by the image cache)
and starts `apply` in a systemd unit of its own: the package's upgrade stops and restarts the agent, and the devices keep
running through it (they are units of their own, as in every agent upgrade).

Never a broken machine (review 12-05): before the install, `apply` makes sure of a way back: the package of the running
agent kept from its own update (agent-keep/), else a copy of the files the installed package owns. After the install it
waits for twinax-agent active, one good heartbeat of the new version (the agent writes hb-ok.json after its first
answered heartbeat) and its SELinux labels in force; without them within HEALTH_S, agent-update.json names the version
that failed (written before the way back goes in), the way back goes in, and this member never takes that version again
by itself (its master's next release does). An install that itself fails is not that: when it changed nothing, the agent
runs on untouched; when it changed something, the way back goes in; either way the same version is tried again later,
each time after a longer wait (full review 12-06, A3). One update at a time: apply holds a lock for its whole run.

    packaging() -> "deb" | "rpm" | "tar"      how the agent is installed here (reported in caps as "pkg")
    install(path, kind, version, current) -> unit name      (RuntimeError: nothing started)
    l6g_selfupdate.py apply <package> <kind> <version> <current> <state dir>      (the unit's command; never by hand)
"""
import contextlib
import json, os, re, shutil, subprocess, sys, tarfile, time
import durable                  # its renames reach the disk whole, also run on its own (LF-12)

NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~-]{0,160}$")
VERSION_OK = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+~-]{0,39}$")
NAMES = ("twinax-agent",)
HB_FILE, RESULT_FILE, KEEP_DIR, LOCK_FILE = "hb-ok.json", "agent-update.json", "agent-keep", "agent-update.lock"
BUSY_FILE = "agent-update-busy.json"                    # an update under way: left by a power cut in the package tool
HEALTH_S = 180
RETRY_S, RETRY_MAX_S = 600, 6 * 3600                     # a failed install: tried again after 10 min, 20, 40 ... at most 6 h
TAR_LIST = "/usr/share/twinax-agent/files.list"            # what the tar install put where (tools/build-agent-tar.sh)
SELINUX = "/usr/lib/twinax-agent/twinax-selinux"
# a package install never asks and never waits on a held lock or a needrestart question (full review 12-06, A2)
APT_ENV = ["env", "DEBIAN_FRONTEND=noninteractive", "NEEDRESTART_SUSPEND=1", "NEEDRESTART_MODE=l"]
# --no-install-recommends: a Recommends new in a release is never fetched, so an offline member or a stale index never
# fails the update before anything is installed (review of the fixes 12-06, item 9)
APT_OPT = ["-o", "DPkg::Lock::Timeout=120", "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold",
           "--no-install-recommends"]
# a package manager is never killed on a timer: apt cut mid-unpack leaves dpkg "interrupted" and every later update asks
# for a hand-run `dpkg --configure -a` (review of the fixes 12-06, item 4). The install is waited for to its end.
PM_TIMEOUT = None
LOCK_WAIT = 120          # s a package tool waits for another one's lock: apt's DPkg::Lock::Timeout above; rpm never waits


def pm_run(run, cmd, sleep=time.sleep, clock=time.monotonic, say=None, **kw):
    """run(cmd, **kw). rpm gives up at once on a database lock another tool holds (a dnf, this agent's first install of its
    device packages: the server's update failed so on Fedora, 12-14): tried again every 5 s up to LOCK_WAIT, as apt waits.
    The same rule as the server's l6g_update.pm_run (the agent's package carries its own copy)."""
    end, told = clock() + LOCK_WAIT, False
    while True:
        p = run(cmd, **kw)
        # the lock file's name, never the words: rpm's message is translated on a machine in another language
        if not (p.returncode and cmd[0] == "rpm" and ".rpm.lock" in f"{p.stderr or ''}{p.stdout or ''}" and clock() < end):
            return p
        if say and not told:                           # the wait is said once: the log is not silent for 2 minutes
            say(f"another package tool holds rpm's lock: waiting for it, up to {LOCK_WAIT} s")
            told = True
        sleep(5)


def state_dir():
    return os.environ.get("TWINAX_AGENT_DIR", "/var/lib/twinax-agent")


class Unknown(Exception):
    """The package tool did not answer (a held lock, a busy disk): how the agent is installed is not known now."""


def _has(run, cmd):
    """The package tool knows this package. Bounded (it runs in the capabilities probe, full review 12-06, B20): a tool that
    hangs on its lock or database raises Unknown after 30 s, never "no" (a deb member that said "tar" was offered the tar,
    which installs over the package and leaves dpkg's database stale: review of the fixes 12-06, item 14)."""
    try:
        return run(cmd, capture_output=True, timeout=30).returncode == 0
    except subprocess.TimeoutExpired as e:
        raise Unknown(f"{cmd[0]} did not answer within 30 s") from e
    except OSError:
        return False


_LAST_PKG = []                                            # the last answer, for a probe the tool did not answer


def packaging(run=subprocess.run, which=shutil.which, state=None):
    """"deb" | "rpm" | "tar", or None when the package tool did not answer and no earlier answer is known (the agent
    reports no "pkg", so its master offers it nothing; an update never guesses). The last answer is kept in memory and in
    the state folder, so a busy moment after a restart still has it."""
    f = os.path.join(state or state_dir(), "pkg.json")
    try:
        if which("dpkg-query") and any(_has(run, ["dpkg-query", "-W", n]) for n in NAMES):
            got = "deb"
        elif which("rpm") and any(_has(run, ["rpm", "-q", n]) for n in NAMES):
            got = "rpm"
        else:
            got = "tar"
    except Unknown:
        if _LAST_PKG:
            return _LAST_PKG[0]
        try:
            with open(f) as fh:
                got = json.load(fh).get("pkg")
            return got if got in ("deb", "rpm", "tar") else None
        except (OSError, ValueError, AttributeError):
            return None
    if _LAST_PKG[:1] != [got]:
        _LAST_PKG[:] = [got]
        try:
            with open(f + ".part", "w") as fh:
                json.dump({"pkg": got}, fh)
            os.replace(f + ".part", f)
        except OSError:
            pass
    return got


def command(path, kind, which=shutil.which):
    if not os.path.isabs(path) or not NAME_OK.match(os.path.basename(path)):
        raise ValueError("bad package path")
    if kind == "deb":
        # --reinstall: a way back by files leaves dpkg naming the newer version; the same version installs again over it
        if which("apt-get"):
            return [*APT_ENV, "apt-get", "install", "-y", "-q", *APT_OPT, "--allow-downgrades", "--reinstall", path]
        return [*APT_ENV, "dpkg", "--force-confdef", "--force-confold", "-i", path]
    if kind == "rpm":
        # --nosignature: checked against the release's signed list before this (as l6g_update.install_commands): rpm 6
        # refuses an unsigned package otherwise (lane proof 12-07)
        # _flush_io 1: each file on the disk before it takes its name (a power cut left them empty: l6g_update, 12-14)
        return ["rpm", "-U", "--replacepkgs", "--nosignature", "--define", "_flush_io 1", "--oldpackage", path]
    if kind is None:
        raise ValueError("how the agent is installed here is not known now (its package tool did not answer): tried again later")
    if kind == "tar":
        # no inline deps step: the package manager is never cut mid-transaction by a time limit (full review 12-06, A17);
        # twinax-agent-deps.service, which postinst starts, does that step on its own
        return ["sh", "-c", 'set -e; t=$(mktemp -d); trap \'rm -rf "$t"\' EXIT; tar -xf "$1" -C "$t"; '
                            'cd "$t"/* 2>/dev/null || cd "$t"; TWINAX_SKIP_DEPS=1 sh ./install.sh', "twinax-agent-update", path]
    raise ValueError(f"unknown packaging {kind!r}")


def check_sha256(path, want):
    """The package is the one the master's release names (agent_pkg's sha256): a cached copy of the same name that is not
    (an older build, a damaged disk) is removed and the update refused (full review 12-06, item 23). ValueError."""
    import hashlib
    if not re.fullmatch(r"[0-9a-f]{64}", str(want or "")):
        raise ValueError("the master named no sha256 for the agent package")
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    if h.hexdigest() != want:
        for x in (path, path + ".sha256"):
            try:
                os.unlink(x)
            except OSError:
                pass
        raise ValueError("the agent package does not match the sha256 its master named: removed, fetched again next time")


def install(path, kind, version, current, run=subprocess.run, which=shutil.which, state=None):
    """Start `apply` in a unit of its own (the agent that starts it is stopped by it). -> the unit's name. systemd is
    required (review 12-05): without systemd-run, or when it fails, RuntimeError and nothing was started."""
    command(path, kind, which)
    if not VERSION_OK.match(str(version)) or not VERSION_OK.match(str(current)):
        raise ValueError("bad agent version")
    if not which("systemd-run"):
        raise RuntimeError("this machine has no systemd-run: the agent updates itself only under systemd")
    unit = f"twinax-agent-update-{int(time.time())}"
    p = run(["systemd-run", "--unit", unit, "--collect", "--property=TimeoutStartSec=1800", sys.executable,
             os.path.abspath(__file__), "apply", path, kind, str(version), str(current), state or state_dir()],
            capture_output=True, text=True, timeout=60)
    if p.returncode:
        raise RuntimeError(f"systemd-run: {(p.stderr or p.stdout or '').strip()[-300:] or p.returncode}")
    return unit


def _result(state=None):
    try:
        with open(os.path.join(state or state_dir(), RESULT_FILE)) as f:
            r = json.load(f)
        return r if isinstance(r, dict) else {}
    except (OSError, ValueError):
        return {}


def failed_version(state=None):
    """The agent version that ran here and did not come up healthy (agent-update.json), else None."""
    return str(_result(state).get("failed") or "") or None


def retry_wait(version, state=None, wall=time.time):
    """Seconds before agent `version` may be installed again here after an install that failed (0: now)."""
    r = _result(state)
    if str(r.get("retry") or "") != str(version):
        return 0
    try:
        return max(0, int(float(r.get("after", 0)) - wall()))
    except (TypeError, ValueError):
        return 0


def retry_note(state=None, wall=time.time):
    """A plain sentence for the master while an install that failed waits to be tried again, else None (its master shows
    it; before, the reason was only in this machine's journal: review of the fixes 12-06, item 13)."""
    r = _result(state)
    v = str(r.get("retry") or "")
    if not v:
        return None
    wait = retry_wait(v, state, wall)
    when = f"tried again in {max(1, wait // 60)} min" if wait else "tried again at the next pass"
    return f"agent {v} not installed here: {str(r.get('why') or 'the install failed')[:200]}; {when}"


def heartbeat_ok(version, state=None, wall=time.time):
    """Written by the agent once per start, after its first answered heartbeat: what `apply` waits for. -> True when it
    was written: the agent tries again after its next answered heartbeat until it is (audit 12-08, M107: one failed
    write was the only try, and a working new agent was then put back and marked as failed)."""
    p = os.path.join(state or state_dir(), HB_FILE)
    try:
        with open(p + ".part", "w") as f:
            json.dump({"version": str(version), "pid": os.getpid(), "at": wall()}, f)
        os.replace(p + ".part", p)
        return True
    except OSError:
        return False


# ------------------------------------------------------------------ the unit's run
def _owned_files(kind, run, which):
    """The files the installed agent package owns (what a copy must hold to put this agent back)."""
    names = []
    if kind == "deb" and which("dpkg-query"):
        for n in NAMES:
            p = run(["dpkg-query", "-L", n], capture_output=True, text=True, timeout=60)
            if p.returncode == 0:
                names = p.stdout.splitlines()
                break
    elif kind == "rpm" and which("rpm"):
        for n in NAMES:
            p = run(["rpm", "-ql", n], capture_output=True, text=True, timeout=60)
            if p.returncode == 0:
                names = p.stdout.splitlines()
                break
    else:
        try:
            with open(TAR_LIST) as f:
                names = f.read().splitlines()
        except OSError:
            names = []
        if names:                                         # the list itself and the removal scripts are the install's too: a
            names += [TAR_LIST] + [os.path.join(os.path.dirname(TAR_LIST), n) for n in ("prerm", "postrm", "uninstall.sh")]   # a
                                                          # way back without them kept the failed version's list and prerm
                                                          # (review of the fixes 12-06, item 5)
    # a tar list line is "<mode>\t<path>" since 0.8.0, "<path>" before
    return [n for n in (x.split("\t")[-1].strip() for x in names)
            if n.startswith("/") and ".." not in n.split("/") and (os.path.islink(n) or os.path.isfile(n))]


def _installed(kind, run, which, files):
    """What the install would change: the version the package tool names, and each owned file's identity (a replaced
    file is a new inode). Equal before and after a failed install: it changed nothing."""
    ver = ""
    try:
        if kind == "deb" and which("dpkg-query"):
            ver = " ".join(run(["dpkg-query", "-W", "-f", "${Version} ${Status}\n", n], capture_output=True, text=True,
                               timeout=60).stdout.strip() for n in NAMES)
        elif kind == "rpm" and which("rpm"):
            ver = " ".join(run(["rpm", "-q", n], capture_output=True, text=True, timeout=60).stdout.strip() for n in NAMES)
    except Exception:
        ver = "?"
    marks = []
    for n in sorted(set(files if files is not None else _owned_files(kind, run, which) + ([TAR_LIST] if kind == "tar" else []))):
        try:
            st = os.lstat(n)
            marks.append((n, st.st_ino, st.st_size, st.st_mtime_ns))
        except OSError:
            marks.append((n, None))
    return ver, marks


def way_back(kind, current, keep, run=subprocess.run, which=shutil.which, files=None, again=False):
    """("pkg", path) of the kept package of the running agent, else ("files", tar) of the files its package owns, else
    None (no way back: nothing is installed). `again`: the install starts again after a cut, so the files on the disk may be
    the new version's: the ones kept before the cut are the way back (final audit E-10)."""
    try:
        with open(os.path.join(keep, "keep.json")) as f:
            k = json.load(f)
        p = os.path.join(keep, str(k.get("file")))
        if str(k.get("version")) == str(current) and k.get("kind") == kind and NAME_OK.match(str(k.get("file"))) and os.path.isfile(p):
            return "pkg", p
    except (OSError, ValueError, AttributeError):
        pass
    owned = _owned_files(kind, run, which) if files is None else files
    if not owned:
        return None
    os.makedirs(keep, exist_ok=True)
    snap, of = os.path.join(keep, "snapshot.tar"), os.path.join(keep, "snapshot.version")
    if again:
        with contextlib.suppress(OSError), open(of) as f:
            if f.read() == str(current) and os.path.isfile(snap):
                return "files", snap
    with contextlib.suppress(OSError):
        os.unlink(of)
    with tarfile.open(snap + ".part", "w") as tf:
        for n in owned:
            tf.add(n, arcname=n.lstrip("/"), recursive=False)
    os.replace(snap + ".part", snap)
    durable.write(of, str(current))
    return "files", snap


def _restore(snap, root="/"):
    """Put the snapshot's files back as install.sh puts a package's: (1) each beside its place, a failure removes them all
    and nothing was changed; (2) renames only. Writing into the files in place failed on a running program ("Text file
    busy": the console recorder outlives the agent) and left half-restored files (seventh review 12-06). Files and links
    only (way_back's list), never outside `root`."""
    top = os.path.realpath(root)
    placed = []
    try:
        with tarfile.open(snap) as tf:
            for m in tf.getmembers():
                if not (m.isfile() or m.issym()):
                    continue
                dst = os.path.normpath(os.path.join(top, m.name.lstrip("/")))
                if os.path.commonpath([top, dst]) != top or ".." in m.name.split("/"):
                    raise ValueError(f"{m.name}: outside {root}")
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                tmp = os.path.join(os.path.dirname(dst), ".twinax-back." + os.path.basename(dst))
                if os.path.lexists(tmp):
                    os.unlink(tmp)
                placed.append((tmp, dst))
                if m.issym():
                    os.symlink(m.linkname, tmp)
                    continue
                with tf.extractfile(m) as src, open(tmp, "wb") as out:
                    shutil.copyfileobj(src, out)
                os.chmod(tmp, m.mode & 0o7777)
                try:
                    os.chown(tmp, m.uid, m.gid)
                except OSError:
                    pass                                    # not root (the tests): the mode is what matters
    except BaseException:
        for tmp, _ in placed:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise
    for tmp, dst in placed:
        os.replace(tmp, dst)


def _active(run):
    try:
        return run(["systemctl", "is-active", "twinax-agent"], capture_output=True, text=True, timeout=30).stdout.strip() == "active"
    except Exception:
        return False


def _healthy(version, since, state, run, sleep, clock, wall_s=HEALTH_S):
    # `since` is not compared with the beat's wall time: the beat file is deleted before each install and way back, so any
    # beat of this version is the new run's; a clock stepped back (NTP) made a working agent "failed" for good
    # (audit 12-13, E1b-07)
    end = clock() + wall_s
    while clock() < end:
        active = _active(run)
        try:
            with open(os.path.join(state, HB_FILE)) as f:
                hb = json.load(f)
            beat = str(hb.get("version")) == str(version)
        except (OSError, ValueError, AttributeError, TypeError):
            beat = False
        if active and beat:
            return True
        sleep(2)
    return False


def _selinux_ok(run, root="/"):
    """The agent's SELinux labels are in force (twinax-selinux check; true where SELinux is off or the script is not there)."""
    p = os.path.join(root, SELINUX.lstrip("/"))
    if not os.path.isfile(p):
        return True
    try:
        return run(["sh", p, "check"], capture_output=True, text=True, timeout=120).returncode == 0
    except Exception:
        return False


def _invocation(run):
    """The running twinax-agent's invocation id (a new one at every start), "" when unknown."""
    try:
        p = run(["systemctl", "show", "-p", "InvocationID", "--value", "twinax-agent"], capture_output=True, text=True, timeout=30)
        return (p.stdout or "").strip() if p.returncode == 0 else ""
    except Exception:
        return ""


def _sys(run, *cmd):
    try:
        run(["systemctl", *cmd], capture_output=True, timeout=120)
    except Exception:
        pass


def _say(text):
    print(time.strftime("%H:%M:%S ") + text, flush=True)


def apply(path, kind, version, current, state, run=subprocess.run, which=shutil.which, sleep=time.sleep,
          clock=time.monotonic, wall=time.time, root="/", files=None, say=_say):
    """Install agent `version` from `path`; keep it when the agent comes back healthy, else put `current` back. -> 0 | 1.
    One run at a time (a lock held to the end): a second one says so and changes nothing."""
    import fcntl
    os.makedirs(state, exist_ok=True)
    with open(os.path.join(state, LOCK_FILE), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            say(f"agent {version}: another update runs here: this one did nothing")
            return 1
        return _apply(path, kind, version, current, state, run, which, sleep, clock, wall, root, files, say)


def _apply(path, kind, version, current, state, run, which, sleep, clock, wall, root, files, say):
    keep = os.path.join(state, KEEP_DIR)
    result = os.path.join(state, RESULT_FILE)

    def record(r):
        try:
            with open(result + ".part", "w") as f:
                json.dump({**r, "at": int(wall())}, f)
            os.replace(result + ".part", result)
        except OSError:
            pass

    def failed(why):                                      # ran and did not come up: never again by itself
        record({"failed": str(version), "going_back": str(current), "why": why[:300]})
        say(f"agent {version} not kept: {why}")

    def go_back():
        """The way back, then its proof: the record says "back on" only once the agent it went back to runs and its
        master answered it. Before, that was written first and never checked: a way back that failed (a disk gone
        read-only) left the machine without an agent and a record saying all was well (audit 12-08, M103)."""
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(state, HB_FILE))
        with contextlib.suppress(OSError):                # a cut in the way back mends toward `current`, never the failed
            durable.write(busy, json.dumps({"version": str(current), "path": back[1] if back[0] == "pkg" else "",
                                            "kind": kind, "current": str(current), "at": int(wall()), "by": ""}))
        t0 = wall()                                       # version (review ar19, item 2)
        err = _go_back(back, kind, current, run, which, root, files, say)
        r = {k: v for k, v in _result(state).items() if k not in ("going_back", "at")}
        if _healthy(current, t0, state, run, sleep, clock):
            record({**r, "back_on": str(current)})
            return
        if not err and r.get("failed") and _active(run):
            # the agent it went back to runs and its master is silent for it too: the master is away (a restart, the
            # network), not the new version at fault: tried again later, never "failed" for good (audit 12-13, E1b-07)
            retry(f"its master answered neither agent {version} nor {current} within {HEALTH_S} s")
            return
        why = err or f"agent {current} did not run and answer its master within {HEALTH_S} s"
        record({**r, "back_failed": str(current), "back_why": why[:300]})
        say(f"GOING BACK TO AGENT {current} FAILED ({why}): this machine may have no running agent. Install agent {current} "
            f"here by hand; its package is kept in {keep}")

    def retry(why, key="back_on"):                        # the install itself failed: again later, each time after longer
        was = _result(state)
        try:                                              # a damaged record counts as a first try (review of the fixes, 15)
            n = int(was.get("tries", 0)) + 1 if str(was.get("retry") or "") == str(version) else 1
        except (TypeError, ValueError):
            n = 1
        wait = min(RETRY_MAX_S, RETRY_S * 2 ** (n - 1))
        record({"retry": str(version), "tries": n, "after": wall() + wait, key: str(current), "why": why[:300]})
        say(f"agent {version} not installed: {why}; tried again in {wait // 60} min")
        return 1

    try:
        back = way_back(kind, current, keep, run, which, files, again=_busy(state).get("by") == REPAIR_BY)
    except Exception as e:
        back, why_none = None, str(e)
    else:
        why_none = "the running agent's files could not be listed"
    if back is None:
        return retry(f"no way back to {current} ({why_none}): nothing was installed")
    before = _installed(kind, run, which, files)
    started = _invocation(run)
    busy = os.path.join(state, BUSY_FILE)                 # a power cut in the package tool: the next start mends it
    with contextlib.suppress(OSError):                    # (settle_cut; LF-13 follow-up). Gone when this run ends
        was = _busy(state)
        durable.write(busy, json.dumps({"version": str(version), "path": path, "kind": kind, "current": str(current),
                                        "at": int(wall()), "by": was.get("by") if was.get("version") == str(version) else ""}))
    try:
        return _install_and_prove(path, kind, version, current, state, run, which, sleep, clock, wall, root, files, say,
                                  keep, result, record, failed, go_back, retry, back, before, started)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(busy)


def _busy(state):
    try:
        with open(os.path.join(state, BUSY_FILE)) as f:
            b = json.load(f)
        return b if isinstance(b, dict) else {}
    except (OSError, ValueError):
        return {}


def _whole(kind, run):
    """Is twinax-agent whole in its package tool (one entry, every file as written, nothing half done)? None: not known."""
    try:
        if kind == "rpm":
            q = run(["rpm", "-qa", "--qf", "%{NAME}\n", "twinax-agent*"], capture_output=True, text=True, timeout=60).stdout.split()
            if q.count("twinax-agent") > 1:
                return False
            return run(["rpm", "-V", "--nomtime", "twinax-agent"], capture_output=True, text=True, timeout=600).returncode == 0
        if kind == "deb":
            st = run(["dpkg-query", "-W", "-f=${db:Status-Abbrev}", "twinax-agent"], capture_output=True, text=True,
                     timeout=60).stdout.strip()
            audit = run(["dpkg", "--audit"], capture_output=True, text=True, timeout=60).stdout.strip()
            return st == "ii" and not audit
    except Exception:
        return None
    return None


REPAIR_BY = "the agent, after a cut"


def settle_cut(state=None, run=subprocess.run, which=shutil.which, start=None, say=_say, ready=None):
    """At the agent's start: an update whose unit was cut (a power cut in the package tool) left its mark. Its lock free
    (no update runs), the mark goes; when twinax-agent is not whole, the same package is installed again, once, in a
    unit of its own (rpm and dpkg writes are whole since _flush_io; the database was left half done). `ready`() waits until
    this agent is in the middle of nothing (the install restarts it); False: another update began meanwhile. -> what it did."""
    import fcntl
    state = state or state_dir()
    b = _busy(state)
    if not b:
        return None
    with open(os.path.join(state, LOCK_FILE), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return None                                      # an update runs: its own end clears the mark
        fcntl.flock(lock, fcntl.LOCK_UN)
    kind, path = b.get("kind"), str(b.get("path") or "")
    whole = _whole(kind, run)
    refused = str(b.get("version")) == str(_result(state).get("failed") or "")   # never again by itself (a cut before the
    if whole is False and b.get("by") != REPAIR_BY and path and os.path.exists(path) and not refused:   # way back's mark)
        if ready is not None and (ready() is False or _busy(state) != b):        # waited before the mark says "again": a cut
            return None                                                         # during the wait must not use up its one time
        b["by"] = REPAIR_BY
        durable.write(os.path.join(state, BUSY_FILE), json.dumps(b))
        unit = (start or install)(path, kind, str(b.get("version")), str(b.get("current")), run=run, which=which, state=state)
        say(f"agent {b.get('version')}: its update was cut and left twinax-agent not whole: installed again ({unit})")
        return "again"
    with contextlib.suppress(OSError):
        os.unlink(os.path.join(state, BUSY_FILE))
    say(f"agent {b.get('version')}: its update was cut" + ("" if whole else
        ": twinax-agent is not whole; install it again by hand" if whole is False else ""))
    return "said"


def _install_and_prove(path, kind, version, current, state, run, which, sleep, clock, wall, root, files, say,
                       keep, result, record, failed, go_back, retry, back, before, started):
    try:
        os.unlink(os.path.join(state, HB_FILE))
    except OSError:
        pass
    since = wall()
    try:
        # an install cut before: apt refuses until dpkg ends it. Here, in the update's own unit: it restarts the agent, which
        # ended the agent's own repair before the package went in (final audit E-09)
        if kind == "deb" and str(run(["dpkg", "--audit"], capture_output=True, text=True, timeout=60).stdout or "").strip():
            pm_run(run, [*APT_ENV, "dpkg", "--force-confdef", "--force-confold", "--configure", "-a"], sleep, say=say,
                   capture_output=True, text=True, timeout=PM_TIMEOUT)
        p = pm_run(run, command(path, kind, which), sleep, say=say, capture_output=True, text=True, timeout=PM_TIMEOUT)
        err = f"the install ended with {p.returncode}: {(p.stderr or p.stdout or '').strip()[-300:]}" if p.returncode else None
    except Exception as e:
        err = f"the install did not finish: {e}"
    if err:
        if _installed(kind, run, which, files) == before:  # nothing changed: the agent runs on as it is, no restart
            _sys(run, "start", "twinax-agent")              # (a start of a running unit does nothing; a stopped one runs)
            return retry(f"{err} (nothing was changed)")
        try:
            retry(err, "going_back")                       # written before the way back (A7): a cut here still says it
        finally:                                           # whatever the record did, the way back goes in (review, 15)
            go_back()
        return 1
    # the package's own postinst restarts the agent on the new files (A14): a second restart seconds later would cut what
    # the new agent began (a device start). Restarted here only when the unit did not start again since the install began
    # (review of the fixes 12-06, item 8)
    now = _invocation(run)
    if not started or not now or now == started:
        _sys(run, "restart", "twinax-agent")
    if _healthy(version, since, state, run, sleep, clock):
        if not _selinux_ok(run, root):
            err = f"agent {version} runs but its SELinux labels are not in force (twinax-selinux check)"
    else:
        err = f"agent {version} did not run and answer its master within {HEALTH_S} s"
    if not err:
        try:                                             # the next update's way back: this package
            os.makedirs(keep, exist_ok=True)
            name = os.path.basename(path)
            shutil.copyfile(path, os.path.join(keep, name + ".part"))
            os.replace(os.path.join(keep, name + ".part"), os.path.join(keep, name))
            durable.write(os.path.join(keep, "keep.json"), json.dumps({"version": str(version), "file": name, "kind": kind}))
            for n in os.listdir(keep):                   # only the package of the agent that runs now stays
                if n not in (name, "keep.json"):
                    os.unlink(os.path.join(keep, n))
            r = _result(state)
            if r.get("failed") and str(version) == str(current):      # the version it went back to, put in again after a cut:
                record({**{k: v for k, v in r.items() if k not in ("going_back", "at")}, "back_on": str(version)})     # the one
            elif os.path.exists(result):                              # that failed stays refused (E1-N9)
                os.unlink(result)
        except OSError as e:
            say(f"agent {version} kept running; its package not kept for the next way back: {e}")
        say(f"agent {version} runs and answers its master: kept")
        return 0
    failed(f"{err}: going back to {current}")             # written before the way back (A7)
    go_back()
    return 1


def _go_back(back, kind, current, run, which, root, files, say):
    """Put agent `current` back: its kept package, else its files (and the files the failed version added go, its SELinux
    labels are set again); then one restart. -> None, or why the way back itself did not go in."""
    say(f"going back to {current}")
    err = None
    try:
        if back[0] == "pkg":
            q = pm_run(run, command(back[1], kind, which), say=say, capture_output=True, text=True, timeout=PM_TIMEOUT)
            if q.returncode:
                err = f"the way back's install ended with {q.returncode}: {(q.stderr or q.stdout or '').strip()[-300:]}"
                say(err)
        else:
            now = set(files if files is not None else _owned_files(kind, run, which))
            with tarfile.open(back[1]) as tf:
                had = {"/" + m.name.lstrip("/") for m in tf.getmembers()}
            _restore(back[1], root)
            top = os.path.realpath(root)
            for n in sorted(now - had):                    # what only the failed version had (A6)
                dst = os.path.normpath(os.path.join(top, n.lstrip("/")))
                if os.path.commonpath([top, dst]) == top and (os.path.isfile(dst) or os.path.islink(dst)):
                    os.unlink(dst)
            sel = os.path.join(root, SELINUX.lstrip("/"))
            if os.path.isfile(sel):                        # restored files carry the labels of their temporary names (A6)
                r = run(["sh", sel, "install"], capture_output=True, text=True, timeout=600)
                if r.returncode:
                    say(f"the way back's SELinux labels: {(r.stderr or r.stdout or '').strip()[-300:]}")
            if kind in ("deb", "rpm"):
                say(f"the package database still names the newer agent; the files are {current} again (the next update "
                    "installs over it)")
            _sys(run, "daemon-reload")
    except Exception as e:
        err = f"the way back failed: {e}"
        say(err)
    _sys(run, "restart", "twinax-agent")
    return err


if __name__ == "__main__":
    if len(sys.argv) == 7 and sys.argv[1] == "apply":
        sys.exit(apply(*sys.argv[2:7]))
    print(__doc__)
    sys.exit(2)

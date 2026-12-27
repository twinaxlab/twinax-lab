#!/usr/bin/env python3
"""In-app update of twinax, with the previous release kept to fall back to (owner 12-05).

- **Where releases come from:** the master takes them from the project's GitHub releases once the repository is public
  (GITHUB_REPO); it looks there by itself only when an admin turned the daily look on (owner 12-20: off by default; on,
  once a day, a newer release is shown on the Labs page and nothing is installed until the admin chooses); "Look on
  GitHub" on the admin page asks at once, either way. Before that, and always, from a release
  file the admin uploads. Members update from their master, as they get twinax QEMU today: the master names the agent
  package of its current release, each member fetches it like an image and installs it (agent/l6g_selfupdate.py),
  unless the admin keeps that member on the version it has.
- **Nothing unsigned is used.** A release file (`twinax-<version>.release`) is a tar of `manifest.json`, `manifest.sig`
  (Ed25519 over the manifest's bytes, l6g_sign) and the packages the manifest lists with their sha256 and size. The
  signature must be by a key in l6g_release_keys.py (shipped) or /etc/twinax/release-keys.json (a self-built twinax);
  every package must match its line; nothing else may be in the file.
- **Install and fall back.** The install runs as its own systemd unit (the service it replaces stops during it): the
  store census is taken first, the master's package for this machine's packaging (deb, rpm or tar: how twinax is
  installed here) is installed, then the service must answer within two minutes or the previous release is put back by
  itself. Falling back on request does the same with the previous release, after bringing the stores to the format
  that release read (stores.py down, which keeps every newer file beside its store). The admin can then report the
  fault, and update again once a fixed release is out: a fix replaces the faulty release, it never piles up on it.

    l6g_update.py run <version> update|fallback      (the unit's command; never by hand)
"""
import contextlib, fcntl, http.client
import base64, filecmp, hashlib, json, os, re, shutil, subprocess, sys, tarfile, tempfile, threading, time, urllib.error, urllib.parse, urllib.request
import durable                  # its renames reach the disk whole, also run on its own (LF-12)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import l6g_sign

STATE = os.environ.get("TWINAX_STATE", "/var/lib/twinax")
GITHUB_REPO = os.environ.get("TWINAX_RELEASES_REPO", "twinaxlab/twinax-lab")      # "<owner>/<repo>"; "" = no look on GitHub
KEYS_FILES = ("/etc/twinax/release-keys.json",)          # beside the shipped l6g_release_keys.KEYS
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~-]{0,160}$")
VERSION_OK = re.compile(r"^\d+(\.\d+){1,3}([.+~-][A-Za-z0-9.]+)?$")
KEEP = 3                                    # releases kept on disk (the current and the previous always among them)
MAX_FILES, MAX_RELEASE = 64, 4 << 30
HEALTH_S = 120
START_S = 900                                 # twinax.service's TimeoutStartSec
SERVICE_URL = "http://127.0.0.1:8490/firstrun"
_lock = threading.RLock()


class Bad(Exception):
    """A sentence for the admin."""


def rel_dir(root=None):
    return os.path.join(root or STATE, "releases")


def vkey(v):
    """The order of two release names, the same as the app's (lib/l6g.js vkey): the numbers first (2.0 = 2.0.0), then a
    pre-release (2.0~rc1, 2.0-beta2) before its release, and a build after it (2.0+1). The digits alone were compared,
    so a server on 2.0~rc1 took the final 2.0 for an older one (Codex part 3, E23)."""
    m = re.match(r"^(\d+(?:\.\d+)*)(.*)$", str(v or "").strip())
    if not m:
        return ((), 1, ())
    core = tuple(int(x) for x in m.group(1).split("."))
    core = core + (0,) * (4 - len(core)) if len(core) < 4 else core
    tail = m.group(2)
    rank = 1 if not tail else 0 if tail[0] in "~-" and re.search(r"[A-Za-z]", tail) else 2
    rest = tuple((0, int(t), "") if t.isdigit() else (1, 0, t.lower()) for t in re.findall(r"\d+|[A-Za-z]+", tail))
    return (core, rank, rest)


# ------------------------------------------------------------------ state
def _state_path(root=None):
    return os.path.join(rel_dir(root), "state.json")


def _load(p):
    with open(p) as f:
        s = json.load(f)
    if not isinstance(s, dict):
        raise ValueError("not a JSON object")
    return s


def state(root=None):
    """The update record. One that cannot be read is taken from its last good copy (state.json.last), and either is said
    in "read_error": read as empty, holds, history, census and the way back were gone without a word (audit 12-13,
    E1b-15)."""
    p, err = _state_path(root), ""
    try:
        s = _load(p)
    except (OSError, ValueError) as e:
        try:
            s = _load(p + ".last")
            err = f"the update record {p} could not be read ({e}): its last good copy was used"
        except (OSError, ValueError):
            s = {}
            if not isinstance(e, FileNotFoundError):     # none yet is a first start, not a fault
                err = (f"the update record {p} could not be read ({e}) and has no good copy: the update history, the "
                       "members kept on their version and the way back start empty")
    if err:
        s["read_error"] = err
    s.setdefault("current", None)
    s.setdefault("previous", None)
    s.setdefault("history", [])
    s.setdefault("census", {})
    s.setdefault("holds", [])
    s.setdefault("busy", None)
    s.setdefault("github", {})
    return s


def save(s, root=None):
    p = _state_path(root)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.part"     # one temporary file per writer: two never share one
    with open(tmp, "w") as f:
        json.dump({k: v for k, v in s.items() if k != "read_error"}, f, indent=1)
        f.flush()
        os.fsync(f.fileno())                     # on the disk before it takes the name: a power cut left it empty (E1b-15)
    try:                                         # the copy it replaces, when it reads, stays as the last good one
        _load(p)
        with contextlib.suppress(FileNotFoundError):
            os.remove(tmp + ".last")
        os.link(p, tmp + ".last")
        os.replace(tmp + ".last", p + ".last")
    except (OSError, ValueError):
        pass
    os.replace(tmp, p)
    fd = os.open(os.path.dirname(p), os.O_RDONLY)
    try:                                         # the new name on the disk too
        os.fsync(fd)
    except OSError:                              # a filesystem that cannot sync a folder: the file itself is
        pass
    finally:
        os.close(fd)


@contextlib.contextmanager
def changing(root=None):
    """The state read fresh, changed by the caller, written: one step under a lock the service and the update's own unit
    (another process) share (flock). A GitHub refresh read the state, waited on the network, and wrote it back whole: a
    hold set meanwhile was lost and a member got the update the admin had put off (Codex part 3, E20)."""
    p = _state_path(root)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with _lock:
        fd = os.open(p + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            s = state(root)
            yield s
            save(s, root)
        finally:
            os.close(fd)


# ------------------------------------------------------------------ a release file
KEYS_SHAPE = '{"keys": [{"public": "<64 hex digits>"}], "revoked": ["<64 hex digits>"]}'


def keys(files=KEYS_FILES, shipped=None):
    """The trusted release keys: the shipped ones and those of the key files, less any a key file lists under "revoked"
    (a leaked key is withdrawn without a release, E1b-14) and any no secret key stands behind (small order, E1b-14). A key
    file that cannot be read or has another shape is Bad, a sentence naming it: it was a 500 on the Updates page and at
    every check (audit 12-13, E1b-13)."""
    if shipped is None:
        try:
            import l6g_release_keys
            shipped = l6g_release_keys.KEYS
        except ImportError:
            shipped = []
    out = [bytes.fromhex(k) for k in shipped if re.fullmatch(r"[0-9a-fA-F]{64}", str(k))]
    revoked = set()
    for p in files:
        try:
            with open(p) as f:
                doc = json.load(f)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as e:
            raise Bad(f"the release key file {p} cannot be read ({e}): correct it ({KEYS_SHAPE}) or remove it")
        listed = doc.get("keys") or [] if isinstance(doc, dict) else None
        gone = doc.get("revoked") or [] if isinstance(doc, dict) else None
        if not isinstance(listed, list) or not all(isinstance(k, dict) for k in listed) or not isinstance(gone, list):
            raise Bad(f"the release key file {p} is not a key list twinax reads: it must look like {KEYS_SHAPE}")
        for k in listed:
            try:
                b = bytes.fromhex(str(k.get("public")))
            except ValueError:
                continue
            if len(b) == 32:
                out.append(b)
        revoked |= {str(r).lower() for r in gone}
    return [k for k in out if k.hex() not in revoked and not l6g_sign.weak(k)]


def _sha(f, size):
    h, left = hashlib.sha256(), size
    while left > 0:
        b = f.read(min(1 << 20, left))
        if not b:
            break
        h.update(b)
        left -= len(b)
    return h.hexdigest()


def verify(path, trusted=None):
    """The release's manifest when the file is a complete release signed by a trusted key; Bad otherwise."""
    trusted = keys() if trusted is None else trusted
    if not trusted:
        raise Bad("this twinax has no release key to check a release with")
    if os.path.getsize(path) > MAX_RELEASE:
        raise Bad("the file is larger than any twinax release")
    try:
        tf = tarfile.open(path, "r:")
    except (tarfile.TarError, OSError):
        raise Bad("the file is not a twinax release")
    with tf:
        try:
            members = tf.getmembers()
        except (tarfile.TarError, OSError):              # cut in its download (Duet E-308)
            raise Bad("the file is not complete: download it again")
        if len(members) > MAX_FILES + 2:
            raise Bad("the release holds too many files")
        by = {}
        for m in members:
            if not m.isfile() or "/" in m.name or not NAME_OK.match(m.name) or m.name in by:
                raise Bad(f"the release holds an entry twinax does not accept: {m.name!r}")
            by[m.name] = m
        if "manifest.json" not in by or "manifest.sig" not in by:
            raise Bad("the file is not a twinax release (no signed manifest)")
        raw = tf.extractfile(by["manifest.json"]).read(1 << 20)
        sig = tf.extractfile(by["manifest.sig"]).read(256)
        if len(sig.strip()) == 128:                  # stripped only as hex text: a raw signature's own first or last byte
            try:                                     # may be a space or a newline (audit 12-13, E1b-13)
                sig = bytes.fromhex(sig.strip().decode())
            except ValueError:
                pass
        if not any(l6g_sign.verify(k, raw, sig) for k in trusted):
            raise Bad("the release's signature is not one of twinax's release keys: nothing of it was used")
        try:
            man = json.loads(raw)
            files = man["files"]
            # a version ending in .part would share the folder name add() unpacks the release of that number in (E1b-13)
            assert man.get("product") == "twinax" and VERSION_OK.match(str(man["version"])) and isinstance(files, dict)
            assert not str(man["version"]).endswith(".part") and all(isinstance(m, dict) for m in files.values())
            for m in files.values():
                int(m.get("size", -1))
        except (ValueError, KeyError, AssertionError, TypeError, AttributeError):
            raise Bad("the release's manifest is not one twinax reads")
        extra = set(by) - set(files) - {"manifest.json", "manifest.sig"}
        if extra:
            raise Bad(f"the release holds files its manifest does not list: {', '.join(sorted(extra))}")
        for name, meta in files.items():
            m = by.get(name)
            if m is None:
                raise Bad(f"the release lacks {name}")
            if m.size != int(meta.get("size", -1)) or _sha(tf.extractfile(m), m.size) != meta.get("sha256"):
                raise Bad(f"{name} in the release is not the file its manifest signs")
            if meta.get("role") not in ("master", "agent") or meta.get("pkg") not in ("deb", "rpm", "tar"):
                raise Bad(f"{name}: the manifest says no role or packaging for it")
    return man


def add(path, root=None, trusted=None, keep=KEEP):
    """Verify a release file and keep it (unpacked) as releases/<version>/. -> its manifest. The file at `path` is removed."""
    man = verify(path, trusted)
    v = str(man["version"])
    d = os.path.join(rel_dir(root), v)
    tmp = d + ".part"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    try:
        with tarfile.open(path, "r:") as tf:
            for name in ["manifest.json", "manifest.sig", *man["files"]]:
                m = tf.getmember(name)
                with tf.extractfile(m) as src, open(os.path.join(tmp, name), "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                    dst.flush()
                    os.fsync(dst.fileno())   # a power cut seconds after an upload left all four files EMPTY (12-14): the
        _sync_dir(tmp)                       # update started again after the cut found no release to install
    except BaseException:                    # a full disk: its half copy stayed for good (final audit E-05)
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    with _lock:
        shutil.rmtree(d, ignore_errors=True)
        os.replace(tmp, d)
        _sync_dir(os.path.dirname(d))        # the release's name on the disk too, before anything says it is kept
        os.unlink(path)
        prune(root, keep, also=v)
    return man


def _sync_dir(d):
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError:                          # a filesystem that cannot sync a folder: its files are
        pass
    finally:
        os.close(fd)


def releases(root=None):
    """[manifest + {"dir"}] of the kept releases, newest first."""
    out = []
    base = rel_dir(root)
    for v in os.listdir(base) if os.path.isdir(base) else []:
        try:
            with open(os.path.join(base, v, "manifest.json")) as f:
                m = json.load(f)
            if str(m.get("version")) == v:
                out.append({**m, "dir": os.path.join(base, v)})
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda m: vkey(m["version"]), reverse=True)


def installed_version():
    """The version of the code installed here (core.VERSION), read from this tree when the service is not loaded."""
    core = sys.modules.get("core")
    return str(core.VERSION) if getattr(core, "VERSION", None) else code_version()


def code_version(name="core.py"):
    """The version written in a file of this tree, as it is on the disk now (an install may just have replaced it)."""
    try:
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            m = re.search(r'(?m)^VERSION = "([^"]+)"', f.read())
        return m.group(1) if m else None
    except OSError:
        return None


def prune(root=None, keep=KEEP, also=None):
    s = state(root)
    # the installed version is always kept too: before a first update nothing says which it is, and its release file,
    # uploaded so that a failed first update can go back, was pruned at once by three newer ones (Codex part 3, E21)
    # `also`: the release just added (an older one uploaded to go back to) never goes the moment it came (audit 12-13, E1b-04)
    held = {s.get("current"), s.get("previous"), installed_version(), also} - {None}
    rs = releases(root)
    room = max(0, keep - len([m for m in rs if m["version"] in held]))
    for m in [m for m in rs if m["version"] not in held][room:]:       # the newest others fill what is left of `keep`
        shutil.rmtree(m["dir"], ignore_errors=True)


# ------------------------------------------------------------------ how twinax is installed here
def packaging(run=subprocess.run, which=shutil.which):
    """deb, rpm or tar: the way twinax's master is installed on this machine; a machine where it was copied in by hand
    takes what its package tool is."""
    names = ("twinax-master",)

    def has(cmd):                       # bounded; a tool that does not answer is never read as "not installed" (review, 14)
        try:
            return run(cmd, capture_output=True, timeout=30).returncode == 0
        except subprocess.TimeoutExpired:
            raise Bad(f"{cmd[0]} did not answer within 30 s (another package install holds it?): try again in a minute")
        except OSError:
            return False
    if which("dpkg-query") and any(has(["dpkg-query", "-W", n]) for n in names):
        return "deb"
    if which("rpm") and any(has(["rpm", "-q", n]) for n in names):
        return "rpm"
    return "deb" if which("dpkg") else "rpm" if which("rpm") else "tar"


def _pkg_state(pkg, run):
    """What the package tool holds of twinax's packages (names, versions, dpkg's state), to tell an install that changed
    nothing. None where it cannot be read (a tar install, the tool not answering)."""
    names = ["twinax-master", "twinax-agent"]
    cmd = {"deb": ["dpkg-query", "-W", "-f=${Package} ${Version} ${Status}\n", *names],
           "rpm": ["rpm", "-q", *names]}.get(pkg)
    try:
        out = run(cmd, capture_output=True, text=True, timeout=60).stdout if cmd else None
    except (OSError, subprocess.SubprocessError):
        return None
    return out if out and out.strip() else None              # nothing read: not known, never "unchanged"


def _dpkg_half_done(run, ours=False):
    """Has dpkg a package left half done (an install cut by a power cut)? `dpkg --audit` names it; apt refuses to install
    until `dpkg --configure -a` ends it. ours: only twinax's own packages count (another program's says nothing about this
    server's code). Not read: False (the install then says what apt says)."""
    try:
        said = run(["dpkg", "--audit"], capture_output=True, text=True, timeout=60).stdout
        return bool(re.search(r"\btwinax-(master|agent)\b", said) if ours else said.strip())
    except (OSError, subprocess.SubprocessError):
        return False


PAYLOAD = "/usr/lib/twinax-master/server"       # the server's code as its package carries it; install.sh copies it to HERE


UNIT = "/etc/systemd/system/twinax.service"      # install.sh's $UNITS/twinax.service: the payload's twinax.service, as it is
_RENAMED = {"agent/twinax-python": "twinax-python", "cli/twinax": "www/twinax-cli.py"}    # copied under another name


def _code_whole(payload, code, unit=UNIT):
    """Is the code the service runs the one its package carries? The package tool reads its own files only, and install.sh
    makes the copy (E1-N2). Every .py is copied, so is each file install.sh renames, the helpers of bin/ and agent/bin/
    (not the other processor's, not bpf), www/ and the unit: one that is missing counts. Another file counts where a
    copy of it is there (Python's own caches differ)."""
    for top, dirs, files in os.walk(payload):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in files:
            src = os.path.join(top, f)
            rel = os.path.relpath(src, payload)
            where = unit if rel == "twinax.service" else os.path.join(code, _RENAMED.get(rel, rel))
            parts = rel.split("/")
            copied = f.endswith(".py") or rel in _RENAMED or rel == "twinax.service" or (
                (parts[0] == "www" or parts[0] == "bin" or parts[:2] == ["agent", "bin"]) and not {"aarch64", "bpf"} & set(parts))
            try:
                if not filecmp.cmp(src, where, shallow=False):
                    return False
            except OSError:
                if copied:
                    return False
    return True


def packages_whole(pkg, run=subprocess.run):
    """Are twinax's installed packages whole: one entry each in the package tool, every file as its package wrote it
    (config files aside: an admin may change those), nothing half done? -> True / False; None where it cannot be told (a tar
    install, the tool not answering, no twinax package). A power cut in an rpm install left 2 entries and 180 empty files
    (Duet E:LIVE-3(c), 12-14)."""
    names = ("twinax-master", "twinax-agent")
    try:
        if pkg == "rpm":
            q = run(["rpm", "-qa", "--qf", "%{NAME}\n", *(n + "*" for n in names)], capture_output=True, text=True,
                    timeout=60).stdout.split()
            have = [n for n in names if n in q]
            if any(q.count(n) > 1 for n in have):           # a transaction cut between the new entry and the old one's removal
                return False
            verify = ["rpm", "-V", "--nomtime", *have]
        elif pkg == "deb":
            q = run(["dpkg-query", "-W", "-f=${Package} ${db:Status-Abbrev}\n", *names], capture_output=True, text=True,
                    timeout=60).stdout.splitlines()
            got = {ln.split()[0]: ln.split()[1] for ln in q if len(ln.split()) == 2}
            have = [n for n in names if got.get(n, "").startswith("i")]       # "rc", "un": not installed here
            if any(got[n] != "ii" for n in have) or _dpkg_half_done(run, ours=True):    # "iU", "iF", "iH": cut half way
                return False
            verify = ["dpkg", "--verify", *have]
        else:
            return None
        if not have:
            return None
        lines = run(verify, capture_output=True, text=True, timeout=300).stdout.splitlines()
    except subprocess.TimeoutExpired as e:          # held (a dnf after the boot): not "not known", asked again later
        raise Bad(f"{e.cmd[0] if e.cmd else 'the package tool'} did not answer within {int(e.timeout)} s")
    except (OSError, subprocess.SubprocessError):
        return None
    if any(ln.strip() and not re.match(r"\S+\s+c\s+/", ln) for ln in lines):      # "S.5......  c /etc/x": config
        return False
    return "twinax-master" not in have or _code_whole(PAYLOAD, HERE, UNIT)


def _pick(man, role, pkg, arch=None):
    fit = [(n, m) for n, m in man["files"].items() if m.get("role") == role and m.get("pkg") == pkg
           and m.get("arch", "all") in ("all", "any", arch or os.uname().machine)]
    return fit[0] if fit else (None, None)


# releases before this one keep the server's files where an older layout had them (the package rename of 0.4, the names
# on the machine of 0.5): going back to one from here would start it on an empty server. Raised when a release moves files again.
GO_BACK_FLOOR = "0.5.0"


def install_commands(man, d, pkg, downgrade=False, which=shutil.which):
    """The commands that install release `man` (unpacked in `d`) on this master: its agent package, then the master's."""
    master, _ = _pick(man, "master", pkg)
    agent, _ = _pick(man, "agent", pkg)
    if not master:
        raise Bad(f"release {man['version']} has no master package for this machine ({pkg})")
    if downgrade and vkey(man["version"]) < vkey(GO_BACK_FLOOR):
        raise Bad(f"release {man['version']} is older than {GO_BACK_FLOOR}, which moved the server's files: going back to it "
                  "is not done from here")
    files = [os.path.join(d, f) for f in (agent, master) if f]
    if pkg == "deb":                    # never a question, a held lock or needrestart's prompt (full review 12-06, A2)
        env = ["env", "DEBIAN_FRONTEND=noninteractive", "NEEDRESTART_SUSPEND=1", "NEEDRESTART_MODE=l"]
        if which("apt-get"):
            # --no-install-recommends: a Recommends new in a release is never fetched (an offline lab, a stale index failed
            # the update before anything was installed: review of the fixes 12-06, item 9)
            return [[*env, "apt-get", "install", "-y", "-q", "-o", "DPkg::Lock::Timeout=120", "-o", "Dpkg::Options::=--force-confdef",
                     "-o", "Dpkg::Options::=--force-confold", "--no-install-recommends",
                     *(["--allow-downgrades"] if downgrade else []), *files]]
        return [[*env, "dpkg", "--force-confdef", "--force-confold", "-i", *files]]
    if pkg == "rpm":
        # --nosignature: twinax's packages carry no rpm signature; what is installed was checked against the release's own
        # signed list (l6g_sign: its key, each file's sha256) before this runs. rpm 6 (Fedora 43) refuses an unsigned
        # package otherwise ("does not verify: no signature", rpm ended with 4: lane proof 12-07). Digests are still checked
        # _flush_io 1: each file on the disk before it takes its name; without it a power cut left 180 files EMPTY on XFS
        # (Duet E:LIVE-3(c), 12-14). Cost measured on server-1's NVMe: 4.10 s against 3.84 s for the agent package
        return [["rpm", "-U", "--replacepkgs", "--nosignature", "--define", "_flush_io 1",
                 *(["--oldpackage"] if downgrade else []), *files]]
    out = []
    for f in files:                                             # each tar holds its own install.sh at its top
        out.append(["sh", "-c", 'set -e; t=$(mktemp -d); trap \'rm -rf "$t"\' EXIT; tar -xf "$1" -C "$t"; '
                                'cd "$t"/* 2>/dev/null || cd "$t"; TWINAX_SKIP_DEPS=1 sh ./install.sh', "twinax-install", f])
                                # the agent's device packages: its twinax-agent-deps.service, never cut by a limit here (A17)
    return out


LOCK_WAIT = 120          # s a package tool waits for another one's lock: apt's DPkg::Lock::Timeout above; rpm never waits


def pm_run(run, cmd, sleep=time.sleep, clock=time.monotonic, say=None, **kw):
    """run(cmd, **kw). rpm gives up at once on a database lock another tool holds (a dnf, the agent's first install of its
    device packages: an update right after the install failed, lane on Fedora 12-14): tried again every 5 s up to LOCK_WAIT."""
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


ROOM = 50 << 20              # free on the disk besides the copies an install makes


def no_room(here=HERE, payload=PAYLOAD, usage=shutil.disk_usage):
    """Why an install would run out of disk half-way, or "": the package's files and install.sh's new code folder stand
    beside the old ones for a moment (Duet V-13: the way back then failed for the same reason)."""
    need = ROOM + 3 * sum(os.path.getsize(os.path.join(d, f)) for d, _, names in os.walk(payload) for f in names if os.path.isfile(os.path.join(d, f)))
    for path in (here, os.path.dirname(os.path.dirname(payload))):
        try:
            free = usage(path).free
        except OSError:
            continue
        if free < need:
            return f"the disk of {path} has {free >> 20} MB free and the install needs {need >> 20} MB: make room, then update again"
    return ""


def rpm_needs(out):
    """What rpm says is missing (its lines after "Failed dependencies:"), each once: ["openssh-clients", "python3 >= 3.10"]."""
    _, said, rest = str(out or "").partition("Failed dependencies:")
    return list(dict.fromkeys(m[1] for m in re.finditer(r"^\s+(\S.*?) is needed by ", rest, re.M))) if said else []


def fetch_needs(needs, run, say, which=shutil.which):
    """Install what a release needs besides from this machine's own repositories (rpm fetches nothing, apt does: Duet V-10).
    -> True when they went in. Offline: False, and the update says their names."""
    tool = next((t for t in ("dnf", "zypper", "yum") if which(t)), None)
    if not needs or not tool or any(n.startswith(("-", "twinax-")) for n in needs):
        return False
    cmd = ["zypper", "--non-interactive", "install", "--no-recommends", "--capability", *needs] if tool == "zypper" else [tool, "install", "-y", *needs]
    say("$ " + " ".join(cmd))
    p = run(cmd, capture_output=True, text=True, timeout=None)
    say((p.stdout or "")[-2000:] + (p.stderr or "")[-2000:])
    return p.returncode == 0


# ------------------------------------------------------------------ the run (its own unit)
# this server's own pages: never through a proxy the admin set for the outside (second pass 12-08, P-30)
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


def _unit(*props, run=subprocess.run):
    try:
        out = run(["systemctl", "show", "twinax.service", "--property=" + ",".join(props)], capture_output=True, text=True,
                  timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    return dict(line.split("=", 1) for line in (out or "").splitlines() if "=" in line)


SLOW_START_S = 10       # a start this long after a restart is a real one (a restore resumed), not a crash loop's blink


def _start_watch(unit=_unit, clock=time.monotonic):
    """-> starting(): the service is still in its start (a cut restore runs before it serves, up to TimeoutStartSec).
    systemd says "activating" also between the restarts of a service that fails at once: a broken release kept the
    server down the whole 15 min before it went back (lane 12-14). So a start counts when it is the one the wait began
    with, or when a later one has stayed in its start SLOW_START_S (a restore that crashed once and resumed: E1b-08)."""
    w = {"first": unit("NRestarts").get("NRestarts"), "since": {}}

    def starting():
        u = unit("SubState", "NRestarts")
        n = u.get("NRestarts")
        if w["first"] is None:                         # the first read had no answer: the next one is the baseline
            w["first"] = n
        if u.get("SubState") not in ("start-pre", "start", "start-post") or n is None:
            return False
        return n == w["first"] or clock() - w["since"].setdefault(n, clock()) >= SLOW_START_S
    return starting


def healthy(url=SERVICE_URL, wait_s=HEALTH_S, opener=DIRECT, sleep=time.sleep, clock=time.monotonic, starting=None):
    # the wait counts from when the service is up: while it still starts (it finishes a cut restore first, up to its
    # TimeoutStartSec of 15 min) the update was called failed and went back mid-way (audit 12-13, E1b-08)
    starting = starting or _start_watch()
    start = clock()
    end = start + wait_s
    while clock() < end:
        if starting():
            end = min(max(end, clock() + wait_s), start + START_S + wait_s)
        try:
            with opener(url, timeout=5) as r:
                # the service answers, and its accounts are usable: the page it serves before sign-in answers 200 also
                # while the account store is not ready or lost, and says so in "accounts"; an update was then recorded
                # as done while nobody could sign in (audit 12-08, M77)
                # a success that says the accounts work, never "no accounts key": an empty or other 200 passed (C17)
                body = json.loads(r.read() or b"{}") or {}
                data = body.get("data")
                if r.status == 200 and body.get("status") == "success" and isinstance(data, dict) and "user" in data \
                        and "accounts" not in data:
                    return True
        except Exception:
            pass
        sleep(2)
    return False


def _census():
    import stores
    return stores.census("/", "all")


def _down(census, here=None, run=subprocess.run):
    """Stores back to `census`'s formats with the stores.py ON DISK (review 12-05): after a failed install that is the newer
    release's, the only code that knows the newer formats; the module this process loaded before the update does not."""
    fd, f = tempfile.mkstemp(prefix="twinax-census-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(census, fh)
        p = run([sys.executable, os.path.join(here or HERE, "stores.py"), "down", "--to", f], capture_output=True, text=True, timeout=1800)   # this python (3.10+), never a bare python3 (review of the fixes 12-06, 3b)
        if p.returncode:
            raise Bad(f"stores.py down ended with {p.returncode}: {(p.stderr or p.stdout or '').strip()[-300:]}")
        return json.loads(p.stdout or "[]")
    finally:
        os.unlink(f)


def _sys(run, *cmd):
    """A systemctl call that never raises: the run must reach its end whatever one call does."""
    try:
        return run(["systemctl", *cmd], capture_output=True, timeout=300).returncode
    except Exception:
        return -1


def _stop_server(run):
    """The server stopped."""
    _sys(run, "stop", "twinax")


def _versions(s, installed):
    """(current, previous) as this page and an update see them. A recorded current that differs from the code running
    now, with no update under way, is stale (the code was installed by hand: the package rename of Part 8 step 4 is
    done that way): the running version wins, and the recorded previous, from before that hand install, is no way back."""
    rec = s.get("current")
    if installed and rec and rec != installed and not s.get("busy"):
        return installed, None
    return rec or installed, s.get("previous")


def no_way_back(cur):
    """Why an update is not started: the release it would go back to is not kept here (audit 12-08, M53: on a server
    never updated through here the running version was never written down, so a first update that failed skipped its
    own way back and left the server on the release that did not come up)."""
    where = f" from https://github.com/{GITHUB_REPO}/releases" if GITHUB_REPO else ""
    return (f"a failed update could not be undone: the release file of the version installed now ({cur or 'not known'}) is not "
            f"kept here. Download twinax-{cur or '<version>'}.release{where}, add it with Add a release file, then update")


def _lock_file(root=None):
    return os.path.join(rel_dir(root), "update.lock")


@contextlib.contextmanager
def _one_update(root=None):
    """The critical section of an install: one process at a time on this machine, held by the kernel (flock) for as long
    as the install runs and let go when its process ends, however it ends. -> True inside when it is ours, False when
    another install holds it. Before, a second update was let in once the first one's mark was an hour old: a blocked
    package manager then had two installs at once, and each cleared the other's mark (audit 12-08, M76)."""
    os.makedirs(rel_dir(root), exist_ok=True)
    fd = os.open(_lock_file(root), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def running(root=None):
    """Is an install running on this machine now (its lock is held)?"""
    with _one_update(root) as free:
        return not free


def run_install(version, mode, root=None, run=subprocess.run, check=healthy, census=_census, down=_down, say=print, code=None):
    """Install `version` (mode "update") or go back to the previous release (mode "fallback"). Never leaves the service
    stopped: whatever raises (a stop, a package tool's timeout, stores.py), the service is started again, the history line
    written and the busy mark cleared (review 12-05). -> "ok" | "failed: ..." | "failed, back on <v>"."""
    with _one_update(root) as mine:
        if not mine:                                     # nothing of the other install is touched: not its mark, not the service
            say("another update is running on this machine: this one did nothing")
            return "failed: another update is running"
        return _run_install(version, mode, root, run, check, census, down, say, code)


def _run_install(version, mode, root, run, check, census, down, say, code):
    cur, done, result = None, {}, "failed: the update stopped before anything was installed"
    try:
        s = state(root)
        cur = s.get("current")
        result = _install(version, mode, root, s, done, run, check, census, down, say, code)
    except Exception as e:
        result = f"failed: {e}"[:400]
    finally:
        _sys(run, "start", "twinax")
        try:
            with changing(root) as s:
                s.update(done)
                s["history"] = (s.get("history") or [])[-49:] + [{"at": int(time.time()), "from": cur, "to": version, "mode": mode,
                                                                  "result": result}]
                s["busy"] = None
        except Exception as e:
            say(f"the update's history was not written: {e}")
        say(result)
    return result


def _install(version, mode, root, s, done, run, check, census, down, say, code):
    rs = {m["version"]: m for m in releases(root)}
    if version not in rs:
        return "failed: that release is not kept here"
    pkg, cur = packaging(run), s.get("current")
    if mode == "update" and cur and vkey(version) <= vkey(cur):
        return f"failed: {version} is not newer than {cur}; an older release is gone back to, never installed"
    if mode == "fallback" and version != s.get("previous"):
        return "failed: only the previous release can be gone back to"
    if mode == "update" and not (cur and cur in rs):                   # nothing to go back to: said before anything stops
        return "failed: " + no_way_back(cur)
    install_commands(rs[version], rs[version]["dir"], pkg)             # no package for this machine: said before anything stops
    if mode == "update":
        try:                                                           # the way back must hold a package for this machine too:
            install_commands(rs[cur], rs[cur]["dir"], pkg, True)       # a release of the same number with RPMs only passed on
        except Bad as e:                                               # a Debian server (Codex part 3, E19)
            return f"failed: {no_way_back(cur)} ({e})"
    # a way back is always tried, and so is an install that was cut: it is half in already, by what it left here (Duet V-13)
    full = no_room() if mode == "update" and (s.get("busy") or {}).get("by") != REPAIR_BY else ""
    if full:
        return f"failed: {full} (nothing was changed)"
    say(f"{mode} to {version} (from {cur or 'the installed code'}), packaging {pkg}")

    def install(v, downgrade):
        # going back: the failed release's own scripts are never run again first; they failed once and are what is replaced,
        # and one that ended well would start its service on the stores just brought back (final audit E-20)
        if downgrade and pkg == "deb" and _dpkg_half_done(run) and not packages(v, True):
            return None
        err = packages(v, downgrade, mend=True)
        # rpm says a failed install script as a warning and ends well: the old server answered, and the update was written
        # down as done (Duet E-306). `code` reads the version on the disk
        on_disk = code() if code and not err else v
        return err or (None if on_disk == v else f"the packages went in, and the server's code is still {on_disk or 'not readable'}: its install script failed (the update's log says why)")

    def packages(v, downgrade, mend=False):
        try:
            if mend and pkg == "deb" and _dpkg_half_done(run):       # an install cut before (a power cut): apt refuses until dpkg ends it
                say("$ dpkg --configure -a (an earlier install was cut)")
                p = pm_run(run, ["env", "DEBIAN_FRONTEND=noninteractive", "dpkg", "--force-confdef", "--force-confold",
                                 "--configure", "-a"], say=say, capture_output=True, text=True, timeout=None)
                if p.returncode:
                    return f"dpkg --configure -a ended with {p.returncode}: {(p.stderr or p.stdout or '').strip()[-300:]}"
            for cmd in install_commands(rs[v], rs[v]["dir"], pkg, downgrade):
                say("$ " + " ".join(os.path.basename(c) if c.startswith("/") else c for c in cmd))
                # waited for to its end: a package manager killed on a timer leaves dpkg "interrupted" (review, item 4)
                kw = {"env": {**os.environ, "LC_ALL": "C"}} if cmd[0] == "rpm" else {}      # its words are read below
                p = pm_run(run, cmd, say=say, capture_output=True, text=True, timeout=None, **kw)
                say((p.stdout or "")[-2000:] + (p.stderr or "")[-2000:])
                needs = rpm_needs(p.stderr) if p.returncode and cmd[0] == "rpm" else []
                if needs and fetch_needs(needs, run, say):
                    p = pm_run(run, cmd, say=say, capture_output=True, text=True, timeout=None, **kw)
                    say((p.stdout or "")[-2000:] + (p.stderr or "")[-2000:])
                    needs = rpm_needs(p.stderr) if p.returncode else []
                if needs:
                    return f"release {v} needs {', '.join(needs)[:300]}, which could not be installed: install it on this server, then update again"
                if p.returncode:                                       # the tool's own name, never the "env" before it
                    tool = next((os.path.basename(c) for c in cmd if c != "env" and "=" not in c), cmd[0])
                    why = [l.strip() for l in (p.stderr or "").splitlines() if re.match(r"\s*(E:|error:)", l)]
                    return f"{tool} ended with {p.returncode}" + (f": {why[-1][:300]}" if why else "")
        except subprocess.TimeoutExpired as e:
            return f"{e.cmd[0] if e.cmd else 'the install'} did not end within {int(e.timeout)} s"
        except Exception as e:
            return f"the install failed: {e}"
        return None

    def ok():
        try:
            return bool(check())
        except Exception:
            return False
    if mode == "fallback":
        install_commands(rs[version], rs[version]["dir"], pkg, True)   # a way back it refuses (D5): said before anything stops
        _stop_server(run)
        c = (s["census"] or {}).get(cur)
        if c:
            say(f"stores back to what {version} read: {json.dumps(down(c))[:2000]}")     # raises: nothing older goes in
        err = install(version, True)
        if not err and ok():
            done.update(current=version, previous=None)
            return "ok"
        return f"failed: {err or 'the service did not answer after the install'}"
    # a start again after a cut keeps the census its first run took before anything was installed: the new code may have
    # run (and moved a store up) between the boot and the start again, and the way back must bring the stores to what the
    # older release read (review of LF-13, item 1)
    first = s["census"].get(version) if (s.get("busy") or {}).get("by") == REPAIR_BY else None
    c = first if first else census()
    with changing(root) as fresh:
        fresh.setdefault("census", {})[version] = c
    s["census"][version] = c
    before = _pkg_state(pkg, run)
    half = pkg == "deb" and _dpkg_half_done(run, ours=True)      # cut in an install: its scripts run now, whatever the names below say
    err = install(version, False)
    if not err and ok():
        done.update(previous=cur, current=version)
        return "ok"
    if err and not half and before is not None and _pkg_state(pkg, run) == before:
        # the package tool refused before it changed anything (a held lock, a missing dependency): nothing to go back
        # from; the way back stopped the server and put its stores back for code that never ran (audit 12-13, E1b-03)
        return f"failed: {err} (nothing was changed)"
    say(f"{version} did not come up ({err or 'no answer'}): going back to {cur}")
    _stop_server(run)
    stores = ""
    try:
        say(f"stores back to what {cur} read: {json.dumps(down(s['census'][version]))[:2000]}")
    except Exception as e:                                               # the older code still goes back in: a running
        say(f"stores not brought back: {e}")                             # service is the first thing, the newer files stay beside
        # and it is part of the result, on the admin's page: the older release may not read some of its own data
        # (audit 12-08, M75: this was a line in the update's log only, under a result that read as a clean way back)
        stores = (f"; ITS STORED DATA COULD NOT BE BROUGHT BACK TO WHAT {cur} READS ({str(e)[:200]}): the newer files are "
                  f"kept beside the old ones (python3 /opt/twinax/stores.py table says which)")
    back = install(cur, True)
    return (f"failed, back on {cur}" if not back and ok() else f"failed: {err or 'no answer'}; going back failed too ({back or 'no answer'})") + stores


def start(version, mode, by, root=None, run=subprocess.run, which=shutil.which, installed=None):
    """Start the install as its own systemd unit (the service it replaces stops during it). -> the unit's name. systemd
    is required: without systemd-run nothing starts (review 12-05: a child of the service would die with it).
    `installed` = the version of the code running now, for a machine never updated through here."""
    with _lock:
        s = state(root)
        if running(root) or (s.get("busy") and time.time() - s["busy"].get("at", 0) < 120):
            raise Bad("an update is running already")    # its lock is held; or its unit was started a moment ago and has
                                                         # not taken the lock yet. A mark with no lock behind it is a dead one
        cur, prev = _versions(s, installed)
        if mode == "update" and cur and vkey(version) <= vkey(cur):
            raise Bad(f"{version} is installed already" if version == cur else
                      f"{version} is older than {cur}: going back is only to the previous release, with Go back")
        if mode == "fallback" and (not prev or version != prev):
            raise Bad("only the previous release can be gone back to")
        kept = {m["version"] for m in releases(root)}
        if version not in kept:
            raise Bad("that release is not kept here")
        if not which("systemd-run"):
            raise Bad("this machine has no systemd-run: twinax updates itself only under systemd")
        if mode == "update" and cur not in kept:
            raise Bad(no_way_back(cur))
        unit = f"twinax-update-{int(time.time())}"
        with changing(root) as fresh:                                   # before the unit runs: it clears the mark at its end
            if mode == "update":
                fresh["current"] = cur     # written down before the unit runs: it goes back to this one, and `prune` keeps it
                fresh["previous"] = prev   # a record from before a hand install goes with it (else shown again after a failed update)
            fresh["busy"] = {"unit": unit, "version": version, "mode": mode, "by": by, "at": int(time.time())}
        err = _spawn(unit, version, mode, root, run)
        if err:
            raise Bad(f"the update did not start (systemd-run: {err}); nothing was changed")
    return unit


def _spawn(unit, version, mode, root, run):
    """The install's own unit, its busy mark written before by the caller. -> None, or why it did not start (the mark
    then cleared)."""
    log, ctl = os.path.join(rel_dir(root), "update.log"), shutil.which("systemctl") or "/usr/bin/systemctl"
    cmd = [sys.executable, os.path.abspath(__file__), "run", version, mode]
    try:
        p = run(["systemd-run", "--unit", unit, "--collect", "--property=TimeoutStartSec=3600",
                 f"--property=StandardOutput=append:{log}", f"--property=StandardError=append:{log}",
                 # however the run ends (a stop of its unit, SIGKILL, out of memory: `finally` does not run then), the service
                 # it had stopped starts again, and that one settles the cut (E1-N3)
                 f"--property=ExecStopPost=-{ctl} --no-block start twinax",
                 *([f"--setenv=TWINAX_STATE={root}"] if root else []), *cmd], capture_output=True, text=True, timeout=60)
        err = None if p.returncode == 0 else (p.stderr or p.stdout or "").strip()[-300:] or f"it ended with {p.returncode}"
    except Exception as e:
        err = str(e)
    if err:
        with changing(root) as fresh:
            fresh["busy"] = None
    return err


# ------------------------------------------------------------------ uploads and GitHub
PART_AGE_S = 86400                       # an upload no chunk reached for a day was given up (E1b-09)


def upload_dir(root=None):
    d = os.path.join(rel_dir(root), "incoming")
    os.makedirs(d, exist_ok=True)
    with _upload_lock:                       # never between a chunk's size check and its write (review ar22, 6)
        sweep_parts(d)
    return d


def sweep_parts(d, now=None):
    """Remove uploads left half done (each retry from the page takes a new id; up to 4 GiB each, kept for good before).
    A file a chunk wrote within PART_AGE_S is an upload still going: kept. -> the names removed."""
    now, gone = time.time() if now is None else now, []
    try:
        names = os.listdir(d)
    except OSError:
        return gone
    for n in names:
        p = os.path.join(d, n)
        try:
            if n.endswith(".part") and now - os.lstat(p).st_mtime > PART_AGE_S:
                os.unlink(p)
                gone.append(n)
        except OSError:
            pass
    return gone


_upload_lock = threading.Lock()         # one writer at a time on an upload's file (the service is one process)


def upload_chunk(uid, offset, data_b64, root=None, total=None):
    """One piece of an uploaded release file (base64 in a JSON body). `offset` must be where the file ends now."""
    if not re.fullmatch(r"[0-9a-f]{32}", str(uid)):
        raise Bad("bad upload")
    p = os.path.join(upload_dir(root), uid + ".part")
    try:
        data = base64.b64decode(data_b64 or "", validate=True)
    except ValueError:
        raise Bad("bad upload piece")
    # where the file ends and the write after it are one step, under the upload's own lock: two retries of one piece
    # both read the same end, both wrote, and the file was damaged and thrown away at its check (audit 12-08, M95)
    with _upload_lock:
        if int(offset) + len(data) > MAX_RELEASE:
            raise Bad("the file is larger than any twinax release")
        import onewriter
        try:
            return onewriter.put_piece(p, int(offset), data)
        except onewriter.Elsewhere as e:
            raise Bad(f"the upload continues at {e.have}")


def upload_finish(uid, root=None, trusted=None):
    if not re.fullmatch(r"[0-9a-f]{32}", str(uid)):
        raise Bad("bad upload")
    p = os.path.join(upload_dir(root), uid + ".part")
    with _upload_lock:                      # never checked while a piece is still being written
        if not os.path.exists(p):
            raise Bad("no such upload")
        try:
            return add(p, root, trusted)
        finally:
            if os.path.exists(p):
                os.unlink(p)


def github_releases(repo=None, opener=urllib.request.urlopen):
    """[{"version", "name", "notes", "url", "size"}] of the repository's published releases with a twinax release file."""
    repo = repo or GITHUB_REPO
    if not repo:
        return []
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases?per_page=20",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "twinax-lab"})
    with opener(req, timeout=20) as r:
        doc = json.loads(r.read(4 << 20))
    out = [x for x in map(_listed, doc if isinstance(doc, list) else []) if x]
    return sorted(out, key=lambda r: vkey(r["version"]), reverse=True)


def _listed(rel):
    """GitHub's words of one release as github_releases gives it, or None: a draft, or one with no release file."""
    if rel.get("draft") or rel.get("prerelease"):
        return None
    a = next((a for a in rel.get("assets") or [] if str(a.get("name", "")).endswith(".release")), None)
    v = str(rel.get("tag_name") or "").lstrip("v")
    return {"version": v, "name": rel.get("name") or v, "notes": (rel.get("body") or "")[:4000],
            "url": a.get("browser_download_url"), "size": int(a.get("size") or 0)} if a and VERSION_OK.match(v) else None


def github_release(version, repo=None, opener=urllib.request.urlopen):
    """One release by its version, or None: the list above holds the newest 20 only (Duet V-12)."""
    req = urllib.request.Request(f"https://api.github.com/repos/{repo or GITHUB_REPO}/releases/tags/v{urllib.parse.quote(version)}",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "twinax-lab"})
    try:
        with opener(req, timeout=20) as r:
            doc = json.loads(r.read(4 << 20))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    return _listed(doc) if isinstance(doc, dict) else None


_fetching = threading.Lock()                 # two fetches of one release share its .part file


def github_fetch(rel, root=None, opener=urllib.request.urlopen, trusted=None):
    """Download one GitHub release file, then the same checks as an upload."""
    with _fetching:
        return _github_fetch(rel, root, opener, trusted)


def _github_fetch(rel, root, opener, trusted):
    url = str(rel.get("url") or "")
    if not url.startswith("https://github.com/") and not url.startswith("https://objects.githubusercontent.com/"):
        raise Bad("a release is fetched from GitHub only")
    p = os.path.join(upload_dir(root), hashlib.sha256(url.encode()).hexdigest()[:32] + ".part")
    n = 0
    try:
        try:
            with opener(urllib.request.Request(url, headers={"User-Agent": "twinax-lab"}), timeout=60) as r, open(p, "wb") as f:
                while b := r.read(1 << 20):
                    n += len(b)
                    if n > MAX_RELEASE:
                        raise Bad("the download is larger than any twinax release")
                    f.write(b)
        except (OSError, http.client.HTTPException) as e:          # said on the page, not as a fault of the server
            raise Bad(f"the release was not downloaded: {getattr(e, 'reason', None) or e or type(e).__name__}")
        return add(p, root, trusted)
    finally:
        if os.path.exists(p):
            os.unlink(p)


def keep_installed(installed, root=None, lister=github_releases, fetch=github_fetch, one=github_release):
    """The way back of a server's first update: the release of the version it runs is not here (it was installed from
    packages, final audit F-01), so it is fetched from GitHub. -> "" when it is kept, else why not; never raises: a
    server with no internet is then told which file to add (no_way_back)."""
    try:
        cur = _versions(state(root), installed)[0]
        if not cur or cur in {m["version"] for m in releases(root)}:
            return ""
        rel = next((r for r in lister() if vkey(r["version"]) == vkey(cur)), None) or one(cur)
        if not rel:
            return f"{cur} is not among the releases on GitHub"
        fetch(rel, root)
        return ""
    except Exception as e:
        return str(e)[:200]


def check_github(root=None, lister=github_releases):
    try:                                                   # the network first, outside the lock; then its field alone
        rels, err = lister(), ""
    except Exception as e:
        rels, err = None, str(e)[:200]
    with changing(root) as s:
        s["github"] = ({"checked_at": int(time.time()), "releases": rels[:5], "error": ""} if rels is not None
                       else {**(s.get("github") or {}), "checked_at": int(time.time()), "error": err})
    return s["github"]


CHECK_EVERY_S = 86400


def set_daily(on, root=None):
    """The admin's choice: does this server look at GitHub for a new release by itself, once a day (off until turned on)?"""
    with changing(root) as s:
        s["daily"] = bool(on)
    return bool(on)


def daily_due(root=None, now=None):
    """The daily look is on, the project is on GitHub, and the last look (by hand or by itself) is a day old or more."""
    s = state(root)
    if s.get("daily") is not True or not GITHUB_REPO:
        return False
    at = (s.get("github") or {}).get("checked_at") or 0
    return (time.time() if now is None else now) - at >= CHECK_EVERY_S


def news(root=None, installed=None):
    """The newest release GitHub listed that is newer than this server's, while the daily look is on (what the Labs page
    tells an admin); None otherwise. A release found by a look by hand stays on the admin page alone."""
    s = state(root)
    if s.get("daily") is not True or not GITHUB_REPO:      # no address: the switch and the list are hidden, so is the news
        return None
    cur, _ = _versions(s, installed or installed_version())
    newer = [r["version"] for r in (s.get("github") or {}).get("releases") or [] if cur and vkey(r["version"]) > vkey(cur)]
    return max(newer, key=vkey) if newer else None


# ------------------------------------------------------------------ members
def set_hold(member, hold, root=None):
    with changing(root) as s:
        h = set(s.get("holds") or [])
        (h.add if hold else h.discard)(str(member))
        s["holds"] = sorted(h)
    return s["holds"]


HEALTHY = ("healthy", "degraded")                     # cluster.USABLE: a member that answers its heartbeats


def _agent_of(m, caps):
    """(file name, meta) of release `m`'s agent package for a member with `caps`, else (None, None)."""
    pkg = str((caps or {}).get("pkg") or "")
    if not m or pkg not in ("deb", "rpm", "tar"):
        return None, None
    name, meta = _pick(m, "agent", pkg, (caps or {}).get("arch"))
    return (name, meta) if name and meta.get("version") else (None, None)


def agent_offer(member_id, caps, root=None, members=None, installed=None):
    """{"version", "file", "size", "sha256"} of the agent package member `member_id` should run, or None: no release
    installed through the updater, the member held, no package for its packaging, or it runs that version already.
    One member first (review 12-05): while no member runs the new agent and is healthy, only the first member (by id) that
    runs it already or could take it is offered it; the rest follow once that one reports the new version and is healthy.
    `members` = [{"id", "state", "caps"}] of every member (the master's own agent is not one). `installed`: the version
    running here; a stale record (a hand install) never offers the agent of a release this server no longer runs."""
    s = state(root)
    holds = {str(h) for h in s.get("holds") or []}
    cur, _ = _versions(s, installed)      # the version running, put in here or by hand with apt or dnf (Duet E-304)
    if not cur or str(member_id) in holds:
        return None
    if not _updates_itself(caps):
        return None                       # an agent before 0.8.0 is updated by hand once (full review 12-06, A20)
    m = next((r for r in releases(root) if r["version"] == cur), None)
    name, meta = _agent_of(m, caps)
    if not name or str(meta["version"]) == str((caps or {}).get("agent") or ""):
        return None
    target = str(meta["version"])
    offer = {"version": target, "file": name, "size": int(meta["size"]), "sha256": meta["sha256"]}
    others = members if members is not None else [{"id": member_id, "state": "healthy", "caps": caps}]
    runs = lambda o: str((o.get("caps") or {}).get("agent") or "") == target
    if any(runs(o) and o.get("state") in HEALTHY for o in others):
        return offer                                              # proven on one member: every member may take it
    # the first member that runs it or could take it; one that had it FIRST_S and does not run it healthy (its update
    # failed and went back, or it does not answer) is passed over, so one bad member never holds every other back (A3).
    # Once every one was passed over, a new round starts: none is left out for good (a one-member cluster whose member
    # was busy copying an image for 30 minutes; review of the fixes 12-06, item 2a). One loop under the lock, never a
    # recursion (2b) and never two heartbeats writing the record at once (2c).
    cand = sorted(str(o.get("id")) for o in others if str(o.get("id")) not in holds
                  and _updates_itself(o.get("caps"))
                  and (runs(o) or (o.get("state") in HEALTHY and _agent_of(m, o.get("caps"))[0])))
    if not cand:
        return None
    with _lock:
        t = _first_read(root).get(target)
        t = t if isinstance(t, dict) else {}
        passed = {str(x) for x in (t.get("passed") or []) if isinstance(x, (str, int))}
        since = {str(k): v for k, v in (t.get("since") or {}).items()} if isinstance(t.get("since"), dict) else {}
        now, changed, first = time.time(), False, None
        for _ in range(len(cand) + 2):                    # each pass ends a member's turn or ends the loop
            left = [x for x in cand if x not in passed]
            if not left:                                  # every one had its turn: a new round
                passed, since, changed = set(), {}, True
                continue
            first = left[0]
            try:
                began = float(since[first])
            except (KeyError, TypeError, ValueError):
                since[first], began, changed = now, now, True
            if began + FIRST_S >= now:
                break
            passed.add(first)
            changed = True
        if changed:
            _first_write({target: {"since": since, "passed": sorted(passed)}}, root)    # only the current target is kept
    return offer if first == str(member_id) else None


AGENT_SELF_UPDATE = "0.8.0"            # the first agent whose self-update is safe (full review 12-06): older ones by hand
FIRST_S = 1800                         # what the first member gets to run the new agent and answer before the next one


def _updates_itself(caps):
    v = str((caps or {}).get("agent") or "")
    return bool(v) and vkey(v) >= vkey(AGENT_SELF_UPDATE)


def _first_file(root):
    return os.path.join(rel_dir(root), "agent-first.json")


def _first_read(root):
    try:
        with open(_first_file(root)) as f:
            r = json.load(f)
        return r if isinstance(r, dict) else {}
    except (OSError, ValueError):
        return {}


def _first_write(r, root):
    try:
        os.makedirs(rel_dir(root), exist_ok=True)
        with open(_first_file(root) + ".part", "w") as f:
            json.dump(r, f)
        os.replace(_first_file(root) + ".part", _first_file(root))
    except OSError:
        pass


def _first_passed(target, root):
    t = _first_read(root).get(str(target))
    return {str(x) for x in (t.get("passed") or [])} if isinstance(t, dict) else set()


def behind(caps, root=None, installed=None):
    """Does a machine run another version of its software than the running release carries for it? None: not known (no kept
    release of the running version, or a machine that has not said its version)."""
    try:
        cur, _ = _versions(state(root), installed)
        name, meta = _agent_of(next((r for r in releases(root) if r["version"] == cur), None), caps)
        v = str((caps or {}).get("agent") or "")
        return str(meta["version"]) != v if name and v else None
    except Exception:
        return None


def _older_than_here(caps):
    """Is a machine's agent older than the one this server was installed with?"""
    mine, its = code_version(os.path.join("agent", "twinax_agent.py")), str((caps or {}).get("agent") or "")
    return bool(mine and its) and vkey(its) < vkey(mine)


def agent_note(member_id, caps, root=None, installed=None):
    """One plain sentence for the update page about a member's agent ("" when there is nothing to say): an agent too old
    to update itself, with what to run on it; a member passed over as the first one (review of the fixes 12-06, 13)."""
    try:
        s = state(root)
        cur, _ = _versions(s, installed)
        m = next((r for r in releases(root) if r["version"] == cur), None)
        if cur and not m and _older_than_here(caps):
            return (f"Its software is older than this server's. Add the release file of {cur} on this page: "
                    "the machine is then updated by itself")
        name, meta = _agent_of(m, caps)
        v = str((caps or {}).get("agent") or "")
        if not name or not v or str(meta["version"]) == v:
            return ""
        if not _updates_itself(caps):
            # (a power cut during it leaves both packages listed and files missing: the same command then does nothing)
            how = {"deb": f"apt install ./{name}",
                   "rpm": f'dnf install ./{name}, or, if the power went during it and it now says "Nothing to do", dnf reinstall ./{name}',
                   "tar": f"tar -xf {name}, then sh install.sh in the folder it makes"}[str(caps.get("pkg"))]
            return (f"Its software ({v}) cannot update itself: on that machine, once, as root: {how} (the file is in release "
                    f"{cur} on this server, {os.path.join(m['dir'], name)})")
        if str(member_id) in _first_passed(str(meta["version"]), root):
            return (f"Passed over for version {meta['version']}: it did not run it within {FIRST_S // 60} min (its own "
                    "page says why); it is offered again once the other machines had their turn")
    except Exception:
        pass
    return ""


def agent_file(version, name, root=None, installed=None):
    """(path, size) of an agent package of a kept release, for the cluster's image route (kind "agentpkg"). The release
    running here first: two may hold one version built twice, and the sum offered is that one's (Duet E-310)."""
    if not NAME_OK.match(str(name)) or not NAME_OK.match(str(version)):
        raise ValueError("bad image request")
    cur = _versions(state(root), installed)[0]
    for r in sorted(releases(root), key=lambda r: r["version"] != cur):
        meta = r["files"].get(name)
        if meta and meta.get("role") == "agent" and str(meta.get("version")) == str(version):
            p = os.path.join(r["dir"], name)
            return p, os.stat(p).st_size
    raise FileNotFoundError(name)


REPAIR_BY = "twinax, after a cut"          # the busy mark's "by" of an update started again by itself


TOOL_WAIT_S = 1800       # s a cut's mark waits for a package tool that does not answer, before it is only said


def _whole_here(run):
    return packages_whole(packaging(run), run)     # Bad: the package tool did not answer (settle_cut asks again later)


def settle_cut(root=None, now=time.time, run=subprocess.run, whole=_whole_here, installed=None):
    """A busy mark with no install behind it (its lock free, its unit given 120 s to take it) is an update whose unit
    was killed before its last write (SIGKILL, power cut): the mark goes and the cut is said in the history, so Install
    and Go back come back (audit 12-13, E1b-02: the page waited for the service for good). When the cut left twinax's
    packages not whole (a power cut in rpm: 180 empty files and the agent down, Duet E:LIVE-3(c) 12-14), the same update
    starts again by itself, once: its mark is written in the same step as the cut's line (never a moment shown as not
    busy), and its own way back covers a release that does not come up. A start again that is cut in turn is only said.
    A cut after the packages were in (the version it was installing is the one running, its packages whole) is a finished
    update: current and previous are written down, or there would be no Go back (Duet E-309).
    Run by the service's 5 s tick, so it needs no page open. -> True when it settled one."""
    s = state(root)
    if not s.get("busy") or now() - (s["busy"].get("at") or 0) < 120 or running(root):
        return False
    try:                                                               # read before the lock: rpm -V takes seconds
        ok = whole(run)
        again = s["busy"].get("by") != REPAIR_BY and ok is False
    except Bad:                                                        # held: asked again at the next tick, for a while
        if now() - (s["busy"].get("at") or 0) < TOOL_WAIT_S:
            return False
        ok, again = None, False
    unit = None
    with changing(root) as s:
        b = s.get("busy")
        if not b or now() - (b.get("at") or 0) < 120 or running(root):     # read again under the lock: a new start since
            return False
        line = {"at": int(now()), "from": s.get("current"), "to": b.get("version"), "mode": b.get("mode"),
                "result": "cut: the update stopped before it finished (its unit was killed). If the package tool was "
                          "interrupted, finish it on the server (dpkg --configure -a, or rpm -Va for a check), then update again"}
        s["busy"] = None
        if ok and installed and installed == b.get("version") and b.get("mode") in ("update", "fallback"):
            line["result"] = "ok"
            # current is still the one before: the unit writes it at its end
            if s.get("current") != installed:
                s["previous"] = s.get("current") if b["mode"] == "update" else None
                s["current"] = installed
        # the mark read again: one written meanwhile by a start again (a page's settle_cut) is never started a third time
        if again and b.get("by") != REPAIR_BY and b.get("version") and b.get("mode") in ("update", "fallback"):
            unit = f"twinax-update-{int(now())}"
            line["result"] = ("cut: the update stopped before it finished and left twinax's packages not whole: "
                              "it started again by itself")
            s["busy"] = {"unit": unit, "version": b["version"], "mode": b["mode"], "by": REPAIR_BY, "at": int(now())}
        s["history"] = (s.get("history") or [])[-49:] + [line]
    if unit:
        err = _spawn(unit, b["version"], b["mode"], root, run)
        if err:
            with changing(root) as s:
                s["history"] = (s.get("history") or [])[-49:] + [{
                    "at": int(now()), "from": s.get("current"), "to": b["version"], "mode": b["mode"],
                    "result": f"failed: it did not start again ({err}); twinax's packages are not whole: install it again"}]
    return True


def public(root=None, installed=None):
    """What the admin page shows. A cut update is settled by the service's 5 s loop alone (l6g_routes.settle_tick): here
    its package check would hold the page while another tool holds the package database (LF-13 follow-up)."""
    s = state(root)
    rs = releases(root)
    cur, prev = _versions(s, installed)
    gh = s.get("github") or {}
    newer = [r for r in gh.get("releases") or [] if cur and vkey(r["version"]) > vkey(cur)]
    try:
        have, keys_error = bool(keys()), ""
    except Bad as e:                                     # the page names the key file to correct, never a 500 (E1b-13)
        have, keys_error = False, str(e)
    return {"current": cur, "previous": prev, "busy": s.get("busy"), "keys": have, "keys_error": keys_error,
            "state_error": s.get("read_error", ""),
            "kept": [{"version": r["version"], "date": r.get("date"), "notes": (r.get("notes") or "")[:2000]} for r in rs],
            "github": {"repo": bool(GITHUB_REPO), "checked_at": gh.get("checked_at"), "error": gh.get("error", ""),
                       "newer": newer[:3], "daily": s.get("daily") is True},
            "holds": s.get("holds") or [], "history": list(reversed(s.get("history") or []))[:10]}


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "run" and sys.argv[3] in ("update", "fallback"):
        out = run_install(sys.argv[2], sys.argv[3], code=code_version)          # STATE follows TWINAX_STATE
        sys.exit(0 if out == "ok" else 1)
    print(__doc__)
    sys.exit(2)

"""What this machine needs to run every device type, found and installed the way configuration tools do it: facts first
(the distribution from /etc/os-release, the processor, the kernel, the package manager), then for each need still missing,
the first of its names that this distribution's own package manager offers. A name a distribution lacks is skipped with
a sentence, never a failure: an install never stops on "this package is Ubuntu's, this is Debian" (user, 2026-11-30:
"the user won't install anything by hand"). `twinax-agent deps` runs it (twinax-agent-deps.service, started by every package
install); the result is in /var/lib/twinax-agent/deps.json and in the agent's caps. Python 3.10+ stdlib only."""
import fcntl, json, os, platform, shutil, struct, subprocess, time

STATE = "/var/lib/twinax-agent/deps.json"
APT_LOCK_S = 600              # a package's own install holds dpkg's lock while this starts: wait for it, never fight it
MASTER = "/opt/twinax/twinax.py"                 # the server is installed here (every kind of install): its own needs too
RPM_LOCKS = ("/usr/lib/sysimage/rpm/.rpm.lock", "/var/lib/rpm/.rpm.lock")     # the same for rpm, whose tools never wait by themselves

# family -> package manager: the commands that ask "is this name offered here" and "install these"
PM = {
    "debian": ("apt-get", ["apt-cache", "policy"], ["apt-get", "-o", f"DPkg::Lock::Timeout={APT_LOCK_S}", "install", "-y", "-q", "--no-install-recommends", "--no-remove"]),
    "rhel": ("dnf", ["dnf", "-q", "info"], ["dnf", "install", "-y", "-q"]),
    "suse": ("zypper", ["zypper", "-n", "-q", "info"], ["zypper", "-n", "-q", "install"]),
    "arch": ("pacman", ["pacman", "-Si"], ["pacman", "-S", "--needed", "--noconfirm"]),
}                                  # no Alpine: it boots with OpenRC, and the agent needs systemd (audit M-42, refused at install)


def facts(osr="/etc/os-release", which=shutil.which):
    """{"id", "like", "version", "family", "arch", "kernel", "pm"}: what decides every name below."""
    d = {}
    try:
        with open(osr) as f:
            d = dict(l.rstrip("\n").split("=", 1) for l in f if "=" in l)
    except OSError:
        pass
    val = lambda k: d.get(k, "").strip().strip('"').lower()
    ids = [val("ID")] + val("ID_LIKE").split()
    family = next((fam for fam, keys in (("debian", ("debian", "ubuntu")), ("rhel", ("fedora", "rhel", "centos")),
                                         ("suse", ("suse", "opensuse", "sles")), ("arch", ("arch",)))
                   for i in ids for k in keys if i.startswith(k)), None)    # ubuntu, pop (like ubuntu), rocky (like rhel), opensuse-leap...
    if family == "rhel" and not which("dnf") and which("yum"):
        pm = "yum"
    else:
        pm = PM[family][0] if family else None
    if pm and not which(pm):
        family = pm = None                                      # a family we know, without its manager: say so, touch nothing
    return {"id": val("ID"), "like": val("ID_LIKE"), "version": val("VERSION_ID"), "family": family,
            "arch": platform.machine(), "kernel": platform.release(), "pm": pm,
            "master": os.path.exists(MASTER)}


def _mod(name, run):
    if os.path.isdir(f"/sys/module/{name}"):
        return True
    rc, out = run(["modinfo", "-n", name])
    return rc == 0 and bool(out.strip())


def needs(f, have):
    """[(need, why, [alternative names per family])]: only what this machine is missing. `have(key)` -> bool."""
    x86 = f["arch"] in ("x86_64", "amd64")
    k = f["kernel"]
    out = []
    def want(key, why, names):
        if not have(key):
            out.append((key, why, names.get(f["family"]) or []))
    want("qemu", "QEMU devices (routers, switches, VMs)", {
        "debian": [["qemu-system-x86"], ["qemu-utils"]], "rhel": [["qemu-kvm", "qemu-system-x86"], ["qemu-img"]],
        "suse": [["qemu-x86"], ["qemu-tools"]], "arch": [["qemu-system-x86", "qemu-base"]], "alpine": [["qemu-system-x86_64"], ["qemu-img"]]})
    if x86:                                                     # IOL images are 32-bit x86 programs: nothing to give elsewhere
        want("iol", "IOL devices (32-bit loader and libgcc_s)", {
            "debian": [["libc6-i386"], ["lib32gcc-s1", "lib32gcc1"]], "rhel": [["glibc.i686"], ["libgcc.i686"]],
            "suse": [["glibc-32bit"], ["libgcc_s1-32bit"]], "arch": [["lib32-glibc"], ["lib32-gcc-libs"]], "alpine": []})
        # apart from "iol": a machine that has the two above gets it too, and without it the other images still run
        want("iol_zlib", "some IOL images (32-bit zlib)", {
            "debian": [["lib32z1"]], "rhel": [["zlib-ng-compat.i686", "zlib.i686"]],
            "suse": [["libz1-32bit", "libz-ng-compat1-32bit"]], "arch": [["lib32-zlib"]], "alpine": []})
    want("crun", "containers (the OCI runtime)", {fam: [["crun"]] for fam in PM})
    # no "vpcs": the distributions' package is 0.5b2, without the options twinax starts VPCS with (-m, -N, -e): installed
    # with agent 0.7.6 it took /usr/bin and every VPCS start on server-1 ended at once (2026-11-30). launcher.vpcs_bin.
    want("tc", "link conditions and cable counters (tc)", {     # absent from minimal RHEL-family installs (audit M-21)
        "debian": [["iproute2"]], "rhel": [["iproute-tc"]], "suse": [["iproute2"]], "arch": [["iproute2"]], "alpine": [["iproute2-tc"]]})
    want("zstd", "image transfer (zstd)", {fam: [["zstd"]] for fam in PM})
    # captures and the outside networks' DHCP: absent from cloud images (Fedora test master, 12-06). dnsmasq-base on the
    # Debian family: the program without a service of its own (the full package starts one and takes port 53)
    want("tcpdump", "packet captures (tcpdump)", {fam: [["tcpdump"]] for fam in PM})
    want("dnsmasq", "addresses on outside networks (dnsmasq)", {
        "debian": [["dnsmasq-base"]], "rhel": [["dnsmasq"]], "suse": [["dnsmasq"]], "arch": [["dnsmasq"]], "alpine": [["dnsmasq"]]})
    want("rsync", "image and disk copies (rsync)", {fam: [["rsync"]] for fam in PM})
    if f.get("master"):                                         # the master's SSH console server (F26); a member needs none
        want("asyncssh", "the SSH console server (python3-asyncssh)", {
            "debian": [["python3-asyncssh"]], "rhel": [["python3-asyncssh"]],
            "suse": [["python3-asyncssh", "python313-asyncssh", "python312-asyncssh", "python311-asyncssh"]], "arch": [["python-asyncssh"]]})
        want("ssh", "sending versions and backups to another machine (the OpenSSH client)", {
            "debian": [["openssh-client"]], "rhel": [["openssh-clients"]], "suse": [["openssh-clients", "openssh"]], "arch": [["openssh"]]})
    want("modules", "kernel modules for links (vxlan, netem, tun, bridge, veth)", {
        "debian": [[f"linux-modules-extra-{k}"]],               # Ubuntu ships netem and vxlan apart; Debian has them in the kernel
        "rhel": [[f"kernel-modules-extra-{k}", "kernel-modules-extra"]], "suse": [["kernel-default-extra"]], "arch": [], "alpine": []})
    return out


def have_now(run):
    """have(key) for this machine: the same checks the agent's caps make."""
    import caps, ctr
    def have(key):
        if key == "qemu":                                   # twinax's own, the distribution's, or RHEL's qemu-kvm (M-21)
            import twinaxqemu, platform
            q = twinaxqemu.bin(f"qemu-system-{platform.machine()}")
            return bool((os.path.isabs(q) or shutil.which(q)) and shutil.which(twinaxqemu.bin("qemu-img")))
        if key == "iol":
            return any(caps.lib32(p) for p in caps.IOL_LIBGCC) and os.path.exists(caps.IOL_LOADER)
        if key == "iol_zlib":
            return any(caps.lib32(p.replace("libgcc_s", "libz")) for p in caps.IOL_LIBGCC)
        if key == "crun":
            return bool(ctr.runtime()[1])
        if key in ("zstd", "rsync", "tc", "tcpdump", "dnsmasq"):
            return bool(shutil.which(key))
        if key == "ssh":
            return bool(shutil.which("ssh") and shutil.which("ssh-keygen"))
        if key == "asyncssh":
            import importlib.util
            return importlib.util.find_spec("asyncssh") is not None
        if key == "modules":
            return all(_mod(m, run) for m in ("vxlan", "sch_netem", "tun", "bridge", "veth"))
        return True
    return have


def _run(cmd, timeout=900, env=None, popen=subprocess.Popen):
    """(code, what it said). A package manager is never killed on a timer (review of the fixes 12-06, item 4: apt killed
    mid-unpack left dpkg "interrupted", and every later install asked for a hand-run `dpkg --configure -a`): after
    `timeout` this stops waiting and says the command still runs; the command goes on to its end. Its output goes to a
    file, never a pipe nobody reads once the wait has ended (a full pipe would stop it)."""
    import tempfile
    try:
        with tempfile.TemporaryFile("w+") as out:
            p = popen(cmd, stdout=out, stderr=subprocess.STDOUT, text=True, env=env, start_new_session=True)
            try:
                rc = p.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                return 124, f"{cmd[0]} still runs after {timeout} s: left to finish (a package manager is never cut)"
            out.seek(0)
            return rc, out.read()
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)


def rpm_busy(locks=RPM_LOCKS):
    """An rpm transaction runs now (this step starts inside twinax's own). Only asked (F_GETLK), never taken: that would refuse the other's."""
    for p in locks:
        try:
            with open(p, "rb") as f:
                if struct.unpack("hhqqi4x", fcntl.fcntl(f, fcntl.F_GETLK, struct.pack("hhqqi4x", fcntl.F_WRLCK, 0, 0, 0, 0)))[0] != fcntl.F_UNLCK:
                    return True
        except OSError:
            pass
    return False


def offered(f, name, run):
    """True when this machine's package manager has `name` (installed or installable)."""
    ask = list(PM[f["family"]][1]) if f["family"] else None
    if not ask:
        return False
    if f["pm"] == "yum":
        ask = ["yum", "-q", "info"]
    rc, out = run(ask + [name])
    if f["family"] == "debian":                                 # apt-cache policy answers 0 for any name: read the candidate
        return rc == 0 and "Candidate:" in out and "Candidate: (none)" not in out
    if f["family"] == "alpine":
        return rc == 0 and bool(out.strip())
    return rc == 0


def plan(f, missing, run):
    """-> (names to install, [sentences for what this distribution does not offer], {name: need key})."""
    take, skip, owner = [], [], {}
    for key, why, groups in missing:
        if not groups:
            skip.append(f"{why}: nothing for {f['id'] or 'this system'} {f['version']} ({f['arch']})"); continue
        for alts in groups:
            got = next((n for n in alts if offered(f, n, run)), None)
            if got:
                take.append(got)
                owner[got] = key
            else:
                skip.append(f"{why}: {' / '.join(alts)} not offered by {f['id'] or 'this system'} {f['version']}")
    return list(dict.fromkeys(take)), skip, owner


def ensure(run=_run, osr="/etc/os-release", state=STATE, which=shutil.which, have=None, busy=rpm_busy, sleep=time.sleep):
    """Find what is missing, install what this distribution offers, write the result. Never raises."""
    out = {"at": int(time.time()), "installed": [], "not_offered": [], "failed": [], "facts": {}, "met": []}
    try:
        f = facts(osr, which)
        out["facts"] = f
        have = have or have_now(run)
        missing = needs(f, have)
        if missing and not f["family"]:
            out["not_offered"] = [f"{why}: no known package manager here ({f['id'] or 'unknown system'})" for _, why, _ in missing]
        elif missing:
            # apt never restarts device units (review 12-02, R3). zypper: while another one works (the install that started this),
            # even its questions end at once with 7, and every name read as "not offered" (Leap 15.6, 12-18): it waits with this
            env = dict(os.environ, DEBIAN_FRONTEND="noninteractive", NEEDRESTART_SUSPEND="1", ZYPP_LOCK_TIMEOUT=str(APT_LOCK_S))
            if f["family"] == "debian":                         # names a stale index does not know yet
                run(["apt-get", "-o", f"DPkg::Lock::Timeout={APT_LOCK_S}", "update", "-q"], env=env)
            take, out["not_offered"], owner = plan(f, missing, lambda cmd: run(cmd, env=env))
            if take:
                inst = list(PM[f["family"]][2]) if f["pm"] != "yum" else ["yum", "install", "-y", "-q"]
                left = [APT_LOCK_S // 5]                        # for the whole step, not for each name
                def put(names):
                    while f["family"] in ("rhel", "suse") and left[0] and busy():
                        left[0] -= 1
                        sleep(5)
                    return run(inst + names, env=env)
                rc, msg = put(take)
                done = take if rc == 0 else []
                if rc == 124:                                   # it still works on them: a second one would only wait for its lock
                    out["failed"].append(msg)
                elif rc != 0:                                   # one at a time: one refused name never blocks the others
                    for n in take:
                        rc1, msg1 = put([n])
                        (done.append(n) if rc1 == 0 else out["failed"].append(f"{n}: {msg1.strip()[-200:]}"))
                # what the package manager said is not proof: each need is looked at again (an unversioned kernel extras
                # package fits the newest kernel, not the running one; Fable review of 2026-11-30, item 5)
                for key, why, _ in missing:
                    if have(key):
                        out["met"].append(key)
                for n in done:
                    if owner.get(n) in out["met"]:
                        out["installed"].append(n)
                    else:
                        out["failed"].append(f"{n}: installed, but {owner.get(n)} is still not met")
            for m in ("vxlan", "sch_netem", "tun"):            # loaded now so the first link does not wait for them
                run(["modprobe", "-q", m])
    except Exception as e:                                      # the agent runs on without it; the caps say what is missing
        out["failed"].append(f"{type(e).__name__}: {e}")
    try:
        os.makedirs(os.path.dirname(state), exist_ok=True)
        with open(state + ".part", "w") as fh:
            json.dump(out, fh)
        os.replace(state + ".part", state)
    except OSError:
        pass
    return out


AGAIN_S = {"failed": 3600, "not_offered": 86400}     # a mirror that did not answer is asked again soon, a missing name once a day


def again(state=STATE, now=time.time, run=_run):
    """Started again while something is missing: before, only the next boot tried it (Duet N-102). -> was it started?"""
    r = last(state) or {}
    if not any(r.get(k) and isinstance(r.get("at"), (int, float)) and not 0 <= now() - r["at"] < s for k, s in AGAIN_S.items()):
        return False
    run(["systemctl", "start", "--no-block", "twinax-agent-deps.service"])
    return True


def note(state=STATE):
    """One sentence about what this machine still lacks, "" when nothing."""
    r = last(state) or {}
    names = [str(x).split(":", 1)[0] for k in ("failed", "not_offered") for x in r.get(k) or []]
    if not names:
        return ""
    return (f"Not installed on this machine: {', '.join(dict.fromkeys(names))}. Devices, captures or outside networks that need them do not "
            "work here. It is tried again by itself; the reasons are in the log of twinax-agent-deps")


def last(state=STATE):
    """The last result (for the caps), or None."""
    try:
        with open(state) as f:
            r = json.load(f)
        return {"at": r.get("at"), "installed": r.get("installed"), "not_offered": r.get("not_offered"), "failed": r.get("failed")}
    except (OSError, ValueError):
        return None

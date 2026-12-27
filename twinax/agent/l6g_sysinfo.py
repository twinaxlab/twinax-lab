"""The bug-report bundle: what a person needs to see why something failed on a twinax install,
as one .tar.gz the admin downloads and attaches to a report. No secrets and no personal data: account names, e-mail
addresses, machine names, IP and MAC addresses are replaced by stable stand-ins (user-1, host-1, addr-1, ...: the same
thing gets the same stand-in throughout the bundle, so the story still reads), and passwords, tokens, keys, cookies and
certificates are removed. README.txt in the bundle says what is in it.

    bundle(collect=...) -> bytes (gzip'd tar)
    Scrubber(known_users, known_hosts).text(s) / .obj(o)
"""
import gzip, io, ipaddress, json, os, platform, re, shutil, subprocess, tarfile, time

SECRET_KEYS = re.compile(r"pass(word|wd)?|secret|token|cookie|session|key|cert|auth|credential|hash|salt|iourc|licen[cs]e",
                         re.I)
DROP_KEYS = re.compile(r"^(addr|address|ip|ips|dial|via|mac|macs|hostname|host|email|mail|name_of|owner|user|username|"
                       r"users|members_addr|fp|fingerprint|peer|peers|src|dst)$", re.I)
PEM = re.compile(r"-----BEGIN [A-Z ]+-----.*?-----END [A-Z ]+-----", re.S)
KV_SECRET = re.compile(r"(?i)\b(pass(?:word|wd)?|secret|token|api[_-]?key|cookie|session|authorization|bearer)\b(\s*[:=]\s*|\s+)"
                       r"(\"[^\"]*\"|'[^']*'|(?:Bearer|Basic)\s+\S+|\S+)")
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
MAC = re.compile(r"\b[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}\b")
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
IPV6 = re.compile(r"(?<![\w:])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![\w:])")    # checked by ipaddress
LONG_HEX = re.compile(r"\b[0-9a-fA-F]{32,}\b")
LONG_B64 = re.compile(r"(?<![A-Za-z0-9+=_-])[A-Za-z0-9+_-]{32,}={0,2}(?![A-Za-z0-9+=_-])")   # a token: letters and digits mixed
URL_CRED = re.compile(r"(\w+://)[^/\s:@]+:[^/\s@]+@")
HOME = re.compile(r"(/home/|/(?:run/)?media/)([^/\s]+)")          # home folders and removable disks (/media/<user>)
# a lab's path: its folder is often a person, its name a customer (Duet E-204). Not the system's own files
LAB = re.compile(r"(?<![\w/.])((?:/var/lib/twinax)?(?:/data)?/labs)?(/(?!(?:etc|opt|usr|var|run|tmp|proc|sys|boot|dev)/)[^\s'\"<>|]+?\.(?:ya?ml|unl))(?![\w.])")
ACCOUNT = re.compile(r"(/api/(?:twinax/)?(?:manage/)?users/)([^/\s?'\"]+)")
OUR_WORDS = {"twinax", "agent", "console", "master", "server", "service", "update", "admin", "root", "user", "users", "lab", "labs", "host",
             "node", "nodes", "linux", "qemu", "docker", "system", "network", "main", "test"}      # said in every log: only as a word alone
KEEP_ADDR = {"127.0.0.1", "0.0.0.0", "::1", "::"}


class Scrubber:
    def __init__(self, users=(), hosts=()):
        self.maps = {"user": {}, "host": {}, "addr": {}, "mac": {}, "email": {}, "lab": {}}
        self.users = sorted({u for u in users if u and len(u) > 1}, key=len, reverse=True)
        # a one-character name is replaced only where the text says it is an account's name: everywhere, it would take
        # every such letter out; left out, it stayed in the report (Codex part 3, E25)
        self.short = sorted({u for u in users if u and len(u) == 1})
        # a two-letter host (`vm`) on word bounds like any other; a one-letter one only where the text says it is the host
        # (the journal's host column, `hostname=`): skipped, the machine's own name stayed in the bundle (audit 12-13, E1b-11)
        self.hosts = sorted({h for h in hosts if h and len(h) > 1 and h not in ("localhost",)}, key=len, reverse=True)
        self.short_hosts = sorted({h for h in hosts if h and len(h) == 1})

    def _as(self, kind, value):
        m = self.maps[kind]
        if value not in m:
            m[value] = f"{kind}-{len(m) + 1}"
        return m[value]

    def _addr(self, m):
        s = m.group(0)
        try:
            a = ipaddress.ip_address(s)
        except ValueError:
            return s
        if s in KEEP_ADDR or a.is_loopback or a.is_unspecified:
            return s
        return self._as("addr", s)

    def _name(self, kind, name, s):
        # a name also ends at "_" and "-" (rl_labsrv, kari-nas), except one that is a word of twinax's own (Duet E-204)
        edge = r"(?<![\w.-]){}(?![\w-])" if name.lower() in OUR_WORDS or len(name) < 3 else r"(?<![A-Za-z0-9.]){}(?![A-Za-z0-9])"
        return re.sub(edge.format(re.escape(name)), self._as(kind, name), s)

    def text(self, s):
        s = PEM.sub("[removed: key or certificate]", str(s))
        s = URL_CRED.sub(r"\1[removed]@", s)
        s = KV_SECRET.sub(lambda m: m.group(1) + m.group(2) + "[removed]", s)
        s = EMAIL.sub(lambda m: self._as("email", m.group(0).lower()), s)
        s = MAC.sub(lambda m: self._as("mac", m.group(0).lower()), s)
        s = IPV4.sub(self._addr, s)
        s = IPV6.sub(self._addr, s)
        s = LONG_HEX.sub("[removed: hex]", s)
        s = LONG_B64.sub(lambda m: "[removed: token]" if re.search(r"\d", m.group(0)) and re.search(r"[A-Za-z]", m.group(0))
                         and not re.fullmatch(r"[a-z]+(?:[-_][a-z0-9]+)*", m.group(0)) else m.group(0), s)
        s = ACCOUNT.sub(lambda m: m.group(1) + self._as("user", m.group(2)), s)
        s = LAB.sub(lambda m: (m.group(1) or "") + "/" + self._as("lab", m.group(2)) + os.path.splitext(m.group(2))[1], s)
        s = HOME.sub(lambda m: m.group(1) + self._as("user", m.group(2)), s)
        for h in self.hosts:
            s = self._name("host", h, s)
        for u in self.users:
            s = self._name("user", u, s)
        for h in self.short_hosts:
            s = re.sub(rf"(?im)(^(?:[A-Z][a-z]{{2}} +\d+ [\d:.]+|\d{{4}}-\d\d-\d\dT[\d:.+-]+) |\bhost(?:name)?\s*[=:]\s*['\"]?)"
                       rf"{re.escape(h)}(?![\w.-])", lambda m, h=h: m.group(1) + self._as("host", h), s)
        for u in self.short:
            s = re.sub(rf"(?i)(\b(?:user(?:name)?|account|by|for)\s*[=:]?\s*['\"]?){re.escape(u)}(?![\w.-])",
                       lambda m, u=u: m.group(1) + self._as("user", u), s)
        return s

    def obj(self, o, key=""):
        if isinstance(o, dict):
            out = {}
            for k, v in o.items():
                if SECRET_KEYS.search(str(k)) and not isinstance(v, (bool, int, float)) or DROP_KEYS.match(str(k)):
                    continue
                out[self.text(k) if not isinstance(k, (int, float)) else k] = self.obj(v, str(k))
            return out
        if isinstance(o, (list, tuple)):
            return [self.obj(v, key) for v in o]
        if isinstance(o, str):
            return self.text(o)
        return o


def _run(cmd, run=subprocess.run, timeout=20):
    try:
        p = run(cmd, capture_output=True, text=True, timeout=timeout)
        return (p.stdout or "") + (("\n" + p.stderr) if p.returncode and p.stderr else "")
    except (OSError, subprocess.SubprocessError) as e:
        return f"({cmd[0]} not run: {e})"


def _read(path, limit=1 << 16):
    try:
        with open(path, errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


SYSTEM_PLACES = re.compile(r"/(boot(/efi)?|home|opt|root|srv|tmp|usr|var(/(lib|log|tmp|cache|lib/twinax|lib/twinax-agent|lib/docker|lib/containers))?)?")


def _disks(table):
    """df's table without what people name: no device names (rl_labsrv-root), and only the system's own places (Duet E-204)."""
    out = []
    for line in table.splitlines():
        m = re.match(r"(.*?(?:%| -)) +(/.*)$", line)         # a place's name may hold spaces
        out.append(line if not m or SYSTEM_PLACES.fullmatch(m[2]) else f"{m[1]} (another place)")
    return "\n".join(out)


def far_hosts(mounts="/proc/mounts"):
    """The machines this one's network folders are on, for the scrubber's hosts."""
    return {m[1].rpartition("@")[2] for m in re.finditer(r"(?m)^(?://)?([^/:\s\[\]]+)(?::/|/)", _read(mounts, 1 << 20)) if "." in m[1] or m[0].endswith((":/",)) or m[0].startswith("//")}


def system_text(run=subprocess.run, which=shutil.which):
    rel = dict(re.findall(r'^(NAME|VERSION_ID|ID|ID_LIKE)="?([^"\n]*)"?', _read("/etc/os-release"), re.M))
    mem = dict(re.findall(r"^(MemTotal|MemAvailable|SwapTotal|SwapFree):\s+(\d+)", _read("/proc/meminfo"), re.M))
    cpu = re.findall(r"^model name\s*:\s*(.+)$", _read("/proc/cpuinfo", 1 << 20), re.M)
    lines = [f"system: {rel.get('NAME', '?')} {rel.get('VERSION_ID', '')} (id {rel.get('ID', '?')}, like {rel.get('ID_LIKE', '-')})",
             f"kernel: {platform.release()} {platform.machine()}",
             f"processors: {os.cpu_count()} x {cpu[0] if cpu else platform.processor() or '?'}",
             f"memory: total {int(mem.get('MemTotal', 0)) // 1024} MB, available {int(mem.get('MemAvailable', 0)) // 1024} MB, "
             f"swap {int(mem.get('SwapTotal', 0)) // 1024} MB ({int(mem.get('SwapFree', 0)) // 1024} MB free)",
             f"kvm: {'yes' if os.path.exists('/dev/kvm') else 'no'}",
             f"cgroup: {'v2' if os.path.exists('/sys/fs/cgroup/cgroup.controllers') else 'v1'}",
             f"selinux: {_read('/sys/fs/selinux/enforce').strip() or 'absent'}",
             f"apparmor: {_read('/sys/module/apparmor/parameters/enabled').strip() or 'absent'}",
             f"uptime: {int(float((_read('/proc/uptime').split() or ['0'])[0])) // 3600} h",
             f"firewall: {', '.join(t for t in ('firewall-cmd', 'ufw', 'nft', 'iptables') if which(t)) or 'none found'}",
             "", "disks:", _disks(_run(["df", "-h", "--output=fstype,size,used,avail,pcent,target", "-x", "tmpfs", "-x", "devtmpfs", "-x", "overlay", "-x", "squashfs"], run))]
    return "\n".join(lines) + "\n"


def units_text(run=subprocess.run):
    out = _run(["systemctl", "list-units", "--all", "--no-pager", "--plain", "--no-legend", "twinax*", "twinax-agent*",
                "twinax-console*", "twinax-master*"], run)
    failed = _run(["systemctl", "list-units", "--failed", "--no-pager", "--plain", "--no-legend"], run)
    return "twinax units:\n" + out + "\nfailed units on this machine:\n" + failed


def journal_text(run=subprocess.run, lines=3000):
    cmd = ["journalctl", "--no-pager", "-o", "short-iso", "-n", str(lines)]
    for u in ("twinax.service", "twinax-agent.service", "twinax-console.service", "twinax-update*.service"):
        cmd += ["-u", u]
    return _run(cmd, run, timeout=60)


README = """twinax lab: bug report bundle
Made {when} by the admin page (Logs and system > Bug report).

What is in it:
  system.txt      operating system, kernel, processors, memory, disks, kvm, cgroup, SELinux/AppArmor, firewall tools
  twinax.txt      twinax versions and the state of its services
  cluster.json    the machines of the cluster: state, versions and capacities (no names, no addresses)
  journal.txt     the last lines of twinax's own services' journal
  logs/           the end of the newest job logs (image pulls, uploads, updates)

What was taken out: the names of labs and their folders (lab-1); passwords, tokens, keys, certificates and cookies are removed. Account names, e-mail addresses, machine
names, IP and MAC addresses and home folders are replaced by stand-ins (user-1, host-1, addr-1, mac-1, email-1); the same
thing has the same stand-in everywhere in the bundle. Lab contents and device configurations are not included.
"""


def bundle(collect, scrub, now=None):
    """`collect` = {name in the bundle: text or object (JSON)}; every entry goes through `scrub` first. -> .tar.gz bytes."""
    now = now or time.time()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        entries = {"README.txt": README.format(when=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now)))}
        for name, v in collect.items():                     # entry names are scrubbed too: `tar -t` shows no host or user
            entries[scrub.text(name)] = scrub.text(v) if isinstance(v, str) else json.dumps(scrub.obj(v), indent=1, default=str)
        for name, text in entries.items():
            data = text.encode("utf-8", "replace")
            ti = tarfile.TarInfo("twinax-report/" + name)
            ti.size, ti.mtime, ti.mode = len(data), int(now), 0o644
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def tail_file(path, lines=500):
    try:
        if path.endswith(".gz"):
            with gzip.open(path, "rb") as f:
                return "\n".join(f.read(8 << 20)[-(256 << 10):].decode("utf-8", "replace").splitlines()[-lines:])
        with open(path, "rb") as f:
            f.seek(max(0, f.seek(0, 2) - (256 << 10)))
            return "\n".join(f.read().decode("utf-8", "replace").splitlines()[-lines:])
    except OSError as e:
        return f"(not read: {e.strerror})"


def node_report(run=subprocess.run):
    """What one machine adds to a bug report (raw: the master scrubs the whole bundle)."""
    return {"system": system_text(run), "units": units_text(run), "journal": journal_text(run, 1500)}


def route_for(master_cn):
    """The agent's POST /l6g/sysinfo: this machine's part of the master's bug-report bundle."""
    def route(body, cn):
        if cn != master_cn:
            return 403, {"error": "only the master may do this"}
        return 200, node_report()
    return route

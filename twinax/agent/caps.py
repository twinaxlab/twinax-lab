"""What this machine can do and how loaded it is. Every probe is best effort: a failure gives None, never an exception."""
import json, os, platform, re, shutil, subprocess
import twinaxqemu, reserve


def _text(path):
    """A small kernel or system file read whole, its file closed at once (read every heartbeat: never left to the
    garbage collector, 12-04)."""
    with open(path) as f:
        return f.read()


def _lines(path):
    return _text(path).splitlines(True)


def qemu_system():
    """This machine's own QEMU program (audit M-41: probed as x86_64 everywhere, so an arm64 member reported no QEMU)."""
    m = platform.machine()
    return f"qemu-system-{ {'amd64': 'x86_64', 'arm64': 'aarch64'}.get(m, m) }"


def _run(*cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _safe(fn):
    try:
        return fn()
    except Exception:
        return None


def meminfo():
    out = {}
    for line in _lines("/proc/meminfo"):
        k, v = line.split(":", 1)
        out[k] = int(v.split()[0]) // 1024                     # MB
    return out


def _distro():
    d = dict(l.rstrip().split("=", 1) for l in _lines("/etc/os-release") if "=" in l)
    return d.get("PRETTY_NAME", "").strip('"')


def _cpu_model():
    for line in _lines("/proc/cpuinfo"):
        if line.startswith("model name"):
            return line.split(":", 1)[1].strip()


def _vmx():
    return bool(re.search(r"\b(vmx|svm)\b", _text("/proc/cpuinfo")))


def _ebpf_tc():
    return os.path.isdir("/sys/fs/bpf") and bool(shutil.which("tc")) and os.path.exists("/sys/kernel/btf/vmlinux")


def _cable():
    """How this machine can carry a point-to-point cable tap to tap (cable.capable: done once on throwaway interfaces)."""
    import cable

    def run(cmd):
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            return p.returncode, (p.stdout or "") + (p.stderr or "")
        except (OSError, subprocess.SubprocessError) as e:
            return 127, str(e)
    return cable.capable(run)


def _outside(path="/etc/twinax/outside.json"):
    import outside

    def run(cmd):
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            return p.returncode, p.stdout or ""
        except (OSError, subprocess.SubprocessError) as e:
            return 127, str(e)
    return outside.offered(path, run)                  # the clouds made on use too: cards, NAT, private, TAP, UDP (lane L8)


def _vxlan():
    return os.path.isdir("/sys/module/vxlan") or bool(_run("modinfo", "-n", "vxlan").strip())


def _qemu():
    m = re.search(r"version (\d+\.\d+(?:\.\d+)?)", _run(twinaxqemu.bin(qemu_system()), "--version"))
    return m.group(1) if m else None


def _machines():
    """Every machine type name and alias this QEMU knows (a live migration needs the source's versioned one here)."""
    return sorted({l.split()[0] for l in _run(twinaxqemu.bin(qemu_system()), "-machine", "help").splitlines()[1:] if l.strip()})[:400]


def machine_aliases(help_text):
    """{alias: [concrete name, ...]} from `-machine help` ("pc  Standard PC (alias of pc-i440fx-8.2)")."""
    out = {}
    for line in help_text.splitlines():
        m = re.match(r"(\S+)\s.*\(alias of (\S+?)\)", line)
        if m:
            out.setdefault(m.group(1), []).append(m.group(2))
    return out


def resolve_machine(name, help_text):
    """The concrete, versioned machine type for `name` ("pc" -> "pc-i440fx-8.2"). A name that is not an alias stays as it is.
    Prefers the upstream spelling (pc-i440fx-N.N, pc-q35-N.N) over a distribution's own (pc-i440fx-noble): other distros know it too.
    A PC type this QEMU no longer has (pc-1.0, pc-q35-2.4: a device family written for the QEMU of its day; QEMU drops
    machine types after six years) becomes its family's current one: `pc` or `q35`, resolved the same way."""
    names = machine_aliases(help_text).get(name) or []
    for n in names:
        if re.fullmatch(r"pc-(i440fx|q35)-\d+\.\d+", n):
            return n
    if names:
        return names[0]
    known = {l.split()[0] for l in help_text.splitlines()[1:] if l.strip()}
    old = re.fullmatch(r"pc(-q35|-i440fx)?-[\w.]+", name or "")
    family = "q35" if old and old.group(1) == "-q35" else "pc"
    if old and known and name not in known and family in known:
        return resolve_machine(family, help_text)
    return name


def _cpu_vendor():
    for line in _lines("/proc/cpuinfo"):
        if line.startswith("vendor_id"):
            return line.split(":", 1)[1].strip()


def _cpu_flags():
    for line in _lines("/proc/cpuinfo"):
        if line.startswith("flags"):
            return sorted(set(line.split(":", 1)[1].split()))


def _addrs():
    """IPv4 addresses with prefix (no loopback): the master picks paths and checks reachability from these."""
    out = _run("ip", "-4", "-o", "addr")
    found = [w for line in out.splitlines() for i, w in enumerate(line.split()) if i and line.split()[i - 1] == "inet"]
    return [a for a in found if not a.startswith("127.")]


def _zram():
    return bool(_run("zramctl", "--noheadings").strip())


def cpu_classes(root="/sys/devices/system/cpu"):
    """The machine's CPUs grouped by their top frequency, fastest first: [{"cpus": [...], "max_khz": n}]. Who is a fast core comes
    from the machine itself, never from its model. No cpufreq (a VM): one class holding every CPU."""
    by = {}
    for d in os.listdir(root):
        m = re.fullmatch(r"cpu(\d+)", d)
        if not m:
            continue
        try:
            khz = int(_text(f"{root}/{d}/cpufreq/cpuinfo_max_freq"))
        except (OSError, ValueError):
            khz = None
        by.setdefault(khz, []).append(int(m.group(1)))
    if None in by:
        return [{"cpus": sorted(c for v in by.values() for c in v), "max_khz": None}]
    return [{"cpus": sorted(by[k]), "max_khz": k} for k in sorted(by, reverse=True)]


def disk_gb(path="/var/lib"):
    s = os.statvfs(path)
    return s.f_blocks * s.f_frsize // 2**30, s.f_bavail * s.f_frsize // 2**30


IOL_LOADER = "/lib/ld-linux.so.2"       # what a 32-bit program is started by: IOL images are 32-bit x86 programs
IOL_LIBGCC = ("/lib32/libgcc_s.so.1", "/usr/lib32/libgcc_s.so.1", "/usr/lib/i386-linux-gnu/libgcc_s.so.1", "/lib/i386-linux-gnu/libgcc_s.so.1", "/usr/lib/libgcc_s.so.1",
              "/lib/libgcc_s.so.1")             # /lib: openSUSE Leap


def lib32(path):
    """`path` is a 32-bit library. Its name does not say so: /usr/lib holds the 32-bit ones on Fedora, the 64-bit ones on Arch."""
    try:
        with open(path, "rb") as f:
            return f.read(5) == b"\x7fELF\x01"
    except OSError:
        return False


def _iol(loader=IOL_LOADER, here=None, libgcc=IOL_LIBGCC):
    """This machine can run IOL devices: it can start 32-bit x86 programs, and it has twinax's native IOL runner and native
    console recorder for its processor (the device's console is the recorder's connection). The image, the user's licence
    file and the library IOL needs come from the master with the image."""
    here = here or os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", platform.machine())
    if not any(lib32(p) for p in libgcc):                   # the 32-bit C library alone is not enough: IOL also loads libgcc_s
        return False                                        # (first real run on a member: "libgcc_s.so.1: cannot open", 2026-11-27)
    return os.path.exists(loader) and all(os.access(os.path.join(here, b), os.X_OK) for b in ("twinax-iol", "twinax-console"))


def _container():
    """The OCI runtime this machine runs containers with ("crun"), or None. twinax's container builder also needs the
    native console recorder here (it holds each container's terminal)."""
    import ctr
    name, path = ctr.runtime()
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", platform.machine(), "twinax-console")
    return name if path and os.access(here, os.X_OK) else None


def _vpcs():
    """A VPCS that takes twinax's options (0.8 or later; the distributions' 0.5b2 does not)."""
    import launcher
    return launcher.vpcs_bin()


def _vpcs_why():
    import launcher
    return launcher.vpcs_why()


def _hostid():
    """This machine's host id: kept stable by host.pin_hostid so a licence the user holds for it stays valid."""
    return _run("hostid").strip().lower() or None


def _deps():
    """What `twinax-agent deps` last installed, and what this distribution does not offer (one sentence each)."""
    import deps
    return deps.last()


def _systemd():
    """The service manager's version (decides how consoles outlive a stop of the recorder: host.survival_mode)."""
    import host
    return host.systemd_version()


def _wall():
    """The memory wall for labs, as the kernel has it now (reserve.wall_state): {ok, why, reserve_mb, ...} or None."""
    return reserve.wall_state()


def _iol_serial(here=None):
    """This agent carries IOL serial links (iolfds.py beside it hands each link to the device's runner): the master never
    sends a device with one to an agent without this (an older agent would start it with the link dead, in silence)."""
    return _iol() and os.path.isfile(os.path.join(here or os.path.dirname(os.path.abspath(__file__)), "iolfds.py"))


DISK_CONTROLLERS = ("lsi", "megasas", "mptsas", "sata")      # = launcher.CONTROLLERS (a test holds them equal)


def _ctr_init(root="/sys/fs/cgroup", mountinfo="/proc/self/mountinfo"):
    """1 when a container may run its own init here: only on cgroup v2 mounted with nsdelegate, where the kernel keeps a
    delegated device from raising its own unit's memory and CPU walls; on v1, or v2 without nsdelegate, it could (patch
    review 12-11, items 3 and 4), so cEOS goes elsewhere and the refusal says why."""
    if not os.path.isfile(os.path.join(root, "cgroup.controllers")):
        return 0
    found = 0
    try:
        with open(mountinfo, encoding="utf-8", errors="replace") as f:
            for line in f:                     # <id> <parent> <dev> <root> <mount point> <opts> ... - <fstype> <source> <super opts>
                left, _, right = line.partition(" - ")
                a, b = left.split(), right.split()
                if len(a) > 4 and a[4] == root:          # the last mount there is the one in force
                    found = int(len(b) > 2 and b[0] == "cgroup2" and "nsdelegate" in b[2].split(","))
    except OSError:
        return 0
    return found


def _dynamips():
    """The Dynamips this machine runs routers with: twinax lab's own build for its processor, else the machine's package
    when it is new enough (dynrun.find). The image comes from the master."""
    import dynrun
    return dynrun.find()[0]


def _dynamips_why():
    """None when Dynamips routers can run here; else the reason in one sentence."""
    import dynrun
    path, _, why = dynrun.find()
    return None if path else why


def _swnodes(here=None):
    """This agent runs twinax's built-in switches (Ethernet switch, hub, Frame Relay and ATM switch): its runner is beside
    it and iproute2 is here. The master places them only where this is said."""
    import l6f_swnet
    return l6f_swnet.available() and os.path.isfile(os.path.join(here or os.path.dirname(os.path.abspath(__file__)), "l6f_swrun.py"))


def _ovs():
    """Open vSwitch is installed here and its database answers (an OVS network is offered and placed only where it is)."""
    import l6f_ovsnet

    def run(cmd):
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            return p.returncode, (p.stdout or "") + (p.stderr or "")
        except (OSError, subprocess.SubprocessError) as e:
            return 127, str(e)
    return l6f_ovsnet.available(run)


def probe():
    mem = _safe(meminfo) or {}
    disk = _safe(disk_gb) or (None, None)
    plan = _safe(lambda: reserve.plan(mem["MemTotal"], os.cpu_count())) or {}     # the share: placement takes it from MemAvailable, which already leaves out own use
    return {"reserve_mb": plan.get("reserve_mb"), "reserve_cpus": plan.get("reserve_cpus"), "wall": _safe(_wall),     # what labs never get here

        "kernel": _safe(platform.release), "distro": _safe(_distro), "cpus": _safe(os.cpu_count),
        "kvm": os.path.exists("/dev/kvm"), "cpu_model": _safe(_cpu_model), "cpu_flags_vmx_svm": _safe(_vmx),
        "ebpf_tc": _safe(_ebpf_tc), "vxlan": _safe(_vxlan), "qemu_version": _safe(_qemu), "qemu_machines": _safe(_machines),
        "arch": _safe(platform.machine), "cpu_vendor": _safe(_cpu_vendor), "cpu_flags": _safe(_cpu_flags),
        "vpcs": bool(_safe(_vpcs)), "vpcs_why": _safe(_vpcs_why), "dynamips": bool(_safe(_dynamips)), "dynamips_why": _safe(_dynamips_why), "docker": bool(shutil.which("docker")),
        "ram_mb": mem.get("MemTotal"), "swap_mb": mem.get("SwapTotal"), "zram": _safe(_zram), "disk_gb": disk[0],
        "addrs": _safe(_addrs), "cpu_classes": _safe(cpu_classes), "systemd": _safe(_systemd), "iol": bool(_safe(_iol)), "iol_serial": bool(_safe(_iol_serial)), "container": _safe(_container), "deps": _safe(_deps), "hostname": _safe(platform.node), "hostid": _safe(_hostid),
        "cable": _safe(_cable) if os.geteuid() == 0 else None,       # probing makes interfaces: only the agent (root) does it
        "outside": _safe(_outside),                                   # which bridge carries which outside-network tag here
        "day0": DAY0,                                                 # how this agent gives day-0 files (engine step 7)
        "display": _safe(_display),                                   # the graphical consoles its QEMU can give a device
        "swnodes": bool(_safe(_swnodes)), "ovs": bool(_safe(_ovs)),   # built-in switches, Open vSwitch networks (brief L6f)
        # what only this agent's launcher runs (integration review 12-06): an agent up to 0.7.20 said `dynamips` for a
        # program on PATH and refused the type, and started only the control VM of a device of several VMs
        "dynamips_run": bool(_safe(_dynamips)), "multivm": True,
        "ctr_init": _ctr_init(),                                      # a container whose first process is a full init (cEOS, 12-11)
        "disk_controllers": list(DISK_CONTROLLERS),                   # disk buses on a controller of their own (launcher.CONTROLLERS)
        "romsize": 1,                                                 # a live move's target takes the source's cards' ROM size (12-07)
        **(_safe(_l6g) or {}),                                        # UEFI firmware, the driver disk, how the agent is installed (L6g)
    }


def _display():
    """{"kinds": [...], "spice": bool}: the graphical consoles a device can have here (display.caps: asked of the QEMU,
    again only when its program changes). The master never sends a device with a screen to an agent without this (an
    older agent refuses it with a sentence)."""
    import display
    return display.caps_cached(twinaxqemu.bin(qemu_system()))


def _l6g():
    """{"uefi": [processor types with UEFI firmware here], "virtio_win": a Windows driver ISO is here, "pkg": deb|rpm|tar}."""
    import l6g_firmware, l6g_selfupdate
    return {**l6g_firmware.caps(), "pkg": l6g_selfupdate.packaging()}


# The ways this agent gives a device its day-0 files (launcher._day0): the master never sends them to an agent without this
# (an older agent would start the device without them, in silence). A config disk is FAT here always, ISO when a tool is.
DAY0 = {"ways": ["disk", "file", "env"], "disk": ["vfat", "iso"], "table": ["mbr"],   # a config disk with a partition table (vIOS, 12-07)
        "names": ["rock_ridge"],                      # its CD's names in Rock Ridge too, for a reader without Joliet (ASAv, 12-23)
        "config": 1}          # config disks of device families (launcher._day0: folders, a named image, the first boot only,
                              # an ISO written here), a file in the device's own folder, a container's network lines


_last_cpu = None


def pressure(what, root="/proc/pressure"):
    """The kernel's own measure of waiting: % of the last 10 s in which some task waited for `what` ("cpu", "memory").
    None on a kernel that does not keep it (the ordered start then goes by load per CPU)."""
    try:
        with open(os.path.join(root, what)) as f:
            for line in f:
                if line.startswith("some "):
                    return float(re.search(r"avg10=([\d.]+)", line).group(1))
    except (OSError, ValueError, AttributeError):
        pass
    return None


def pressure_total(what, root="/proc/pressure"):
    """The kernel's running total of `some` stall time for `what`, in microseconds (None without pressure figures). Two
    readings give the pressure over the time between them: what the ordered start needs, where a 10 s average lags."""
    try:
        with open(os.path.join(root, what)) as f:
            for line in f:
                if line.startswith("some "):
                    return int(re.search(r"total=(\d+)", line).group(1))
    except (OSError, ValueError, AttributeError):
        pass
    return None


def resources():
    """Live load for the heartbeat."""
    global _last_cpu
    mem = _safe(meminfo) or {}
    cpu_pct = None
    try:
        f = [int(x) for x in _lines("/proc/stat")[0].split()[1:]]
        idle, total = f[3] + f[4], sum(f)
        if _last_cpu:
            dt = total - _last_cpu[1]
            cpu_pct = round(100.0 * (1 - (idle - _last_cpu[0]) / dt), 1) if dt > 0 else None
        _last_cpu = (idle, total)
    except (OSError, ValueError, IndexError):
        pass
    ksm = _safe(lambda: int(_text("/sys/kernel/mm/ksm/pages_sharing")) * 4096 >> 20)
    return {"ram_used_mb": (mem.get("MemTotal", 0) - mem.get("MemAvailable", 0)) if mem else None,
            "ram_free_mb": mem.get("MemAvailable"), "cpu_pct": cpu_pct,
            "load1": _safe(lambda: os.getloadavg()[0]), "disk_free_gb": (_safe(disk_gb) or (None, None))[1],
            "swap_used_mb": (mem.get("SwapTotal", 0) - mem.get("SwapFree", 0)) if mem else None, "ksm_shared_mb": ksm,
            "psi_cpu": pressure("cpu"), "psi_mem": pressure("memory"), "cpus": os.cpu_count(), "psi_cpu_us": pressure_total("cpu"),
            "wall": _safe(_wall)}      # live: devices restarted into the wall make it whole; the lab's own pressure says "host tight"

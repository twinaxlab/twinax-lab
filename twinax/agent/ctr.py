"""Containers run by the OCI runtime itself (crun): no container daemon on the path of a start, a stop or a keystroke. Written from the OCI runtime specification and the runtimes' own manuals.

What a device needs is made before it exists, so its first instant already has it:
  - its root filesystem: the image's files, unpacked once per machine, under a copy-on-write layer of the device's own;
  - its network namespace, with one interface per port already inside (the other end is the tap the cables use);
  - its console: a terminal the runtime makes and hands to the console recorder (`--console-socket`), which then holds
    it directly: every byte recorded from the first, any number of viewers, nothing between recorder and container.
The runtime creates the container in the device's unit and leaves (OCI create), and is told to start it once its
interfaces are in place (OCI start): the container's own first process is then the unit's main process, and the unit lives
exactly as long as the container. A runtime kept in the foreground as the unit's process held 2.3 MB of the 2.9 MB a
container's unit read, against 0.6 for containerlab (whose runtime leaves too); create/start leaves only the container
(work/rows/d-ctr, crun 1.31, 2026-11-28).
Measured before it was built (crun 1.14, 2026-11-27): ready in 38 ms with network and filesystem, against 148 ms (GNS3)
and 523 ms (containerlab) for the same image. Python 3.10+ stdlib only; everything that touches the host goes through `run`."""
import contextlib, json, os, re, shutil, stat

import twinaxnames

# crun only. runc was tried (1.3.4, member-mac, 2026-11-27) when the runtime ran in the foreground: there it refuses to hand
# its terminal over ("cannot use console socket if runc will not detach"). With create/start that refusal is gone, but
# nothing of runc's create is measured here yet; a machine with only runc reports no container runtime (crun is one package).
RUNTIMES = ("crun",)
STATE_ROOT = "/run/crun"               # the runtime's own records, said on every call: never one chosen by the caller's environment
PATHS = ("/usr/local/bin",)            # beside the search path: where a runtime newer than the distribution's is put
NETNS_DIR = "/run/netns"
NS_RE = re.compile(r"twinax-([0-9a-fA-F]{8})-(\d+)")
# what a container may do, as the common engines grant by default, plus what a lab host needs to set its own addresses;
# minus making device nodes (CAP_MKNOD): nothing a lab host needs, and with it root inside could reach the machine's disks
CAPS = ["CAP_CHOWN", "CAP_DAC_OVERRIDE", "CAP_FSETID", "CAP_FOWNER", "CAP_NET_RAW", "CAP_SETGID", "CAP_SETUID", "CAP_SETFCAP",
        "CAP_SETPCAP", "CAP_NET_BIND_SERVICE", "CAP_SYS_CHROOT", "CAP_KILL", "CAP_AUDIT_WRITE", "CAP_NET_ADMIN"]
# a device whose first process is a full init (its type's `container.init`, cEOS): what its systemd and agents use, not
# containerlab's "privileged". SYS_ADMIN stands in for several others in the kernel (bpf, perf, syslog, swap), so the
# calls that reach the machine itself are refused by name (SECCOMP_INIT), and the parts of /sys and /proc/sys that are the
# machine's stay read-only (_sys_ro, _sys_but_net). Never given: kernel modules (SYS_MODULE), raw I/O (SYS_RAWIO), the
# clock (SYS_TIME), security modules (MAC_*), device nodes (MKNOD), kexec (SYS_BOOT), file handles (DAC_READ_SEARCH).
# Its own namespaces, the unit's memory and CPU walls and DevicePolicy (the tun device only) hold the rest.
CAPS_INIT = CAPS + ["CAP_SYS_ADMIN", "CAP_SYS_RESOURCE", "CAP_SYS_PTRACE", "CAP_SYS_NICE", "CAP_IPC_LOCK", "CAP_IPC_OWNER",
                    "CAP_NET_BROADCAST", "CAP_LEASE", "CAP_AUDIT_CONTROL", "CAP_AUDIT_READ"]
# refused (EPERM) to an init whatever its capabilities: they reach the machine, not the device (patch review 12-11)
SECCOMP_INIT = ["kexec_load", "kexec_file_load", "open_by_handle_at", "swapon", "swapoff", "syslog", "bpf", "perf_event_open",
                # real-time scheduling escapes the unit's CPU wall (cpu.max caps only normal tasks; SYS_NICE/SYS_RESOURCE would
                # allow it, review 2): sched_setattr carries its policy in a struct a filter cannot read, so it is refused whole
                "sched_setattr"]
# sched_setscheduler to FIFO (1), RR (2) or DEADLINE (6), whatever flags ride on the policy (SCHED_RESET_ON_FORK)
RT_POLICIES = (1, 2, 6)
ENV = ["PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "TERM=xterm"]


def runtime(which=shutil.which):
    """(name, path) of this machine's OCI runtime, or (None, None)."""
    for name in RUNTIMES:
        for d in PATHS:                                          # a unit's search path does not always hold /usr/local/bin
            p = os.path.join(d, name)
            if which is shutil.which and os.access(p, os.X_OK):
                return name, p
        p = which(name)
        if p:
            return name, p
    return None, None


def name_of(lab, node):
    """The container's id, its unit and its network namespace: one name."""
    return twinaxnames.unit(lab, node)


def peer_name(iface):
    return f"eth{int(iface)}"


def _sys_but_net(listdir=os.listdir):
    """/proc/sys read-only except net/, for every container: net/ belongs to the device's own network namespace (Docker's
    namespaced --sysctl net.*), and devices write it at boot (cEOS Etba died on a read-only one, 12-11 hand boot; a NAT
    node's `sysctl net.ipv4.ip_forward=1` stopped it, Branch-B 12-11); kernel/, vm/... reach the machine and stay ro."""
    try:
        return ["/proc/sys/" + d for d in sorted(listdir("/proc/sys")) if d != "net"]
    except OSError:
        return ["/proc/sys"]


def _sys_ro(listdir=os.listdir):
    """The machine's parts of a writable /sys, read-only for an init (patch review 12-11: power/state, cpu online, a disk's
    delete are plain file writes for uid 0): every top entry but class/devices/fs (firmware is masked), every class but
    net, every /sys/devices entry but virtual and every virtual one but net (the device's own network cards: its network
    namespace), every /sys/fs entry but cgroup (its own mount)."""
    out = []
    for top, keep in (("/sys", ("class", "devices", "fs", "firmware")), ("/sys/class", ("net",)), ("/sys/devices", ("virtual",)),
                      ("/sys/devices/virtual", ("net",)), ("/sys/fs", ("cgroup",))):
        try:
            out += [f"{top}/{d}" for d in sorted(listdir(top)) if d not in keep]
        except OSError:
            return None                  # unreadable: the caller keeps the whole /sys read-only
    return out


def config(e, hostname=None):
    """The OCI runtime configuration of one device (config.json of its bundle)."""
    c = e.get("ctr") or {}
    init = c.get("init") is True
    sys_ro = _sys_ro() if init else None             # None: /sys stays read-only as a whole
    args = [str(a) for a in (c.get("cmd") or ["/bin/sh"])]
    seen, out = set(), []
    for x in [str(v) for v in c.get("env") or [] if "=" in str(v)] + ENV:        # the image's own values first: they win
        k = x.split("=", 1)[0]
        if k not in seen:
            seen.add(k); out.append(x)
    spec = {
        "ociVersion": "1.0.2",
        "process": {"terminal": True, "user": {"uid": 0, "gid": 0}, "args": args, "env": out, "cwd": str(c.get("cwd") or "/"),
                    "capabilities": {k: CAPS_INIT if init else CAPS for k in ("bounding", "effective", "permitted")}, "noNewPrivileges": False},
        "root": {"path": "rootfs", "readonly": False},
        "hostname": re.sub(r"[^A-Za-z0-9-]", "-", str(hostname or e.get("name") or "node"))[:63] or "node",
        "mounts": [
            {"destination": "/proc", "type": "proc", "source": "proc"},
            {"destination": "/dev", "type": "tmpfs", "source": "tmpfs", "options": ["nosuid", "strictatime", "mode=755", "size=65536k"]},
            {"destination": "/dev/pts", "type": "devpts", "source": "devpts", "options": ["nosuid", "noexec", "newinstance", "ptmxmode=0666", "mode=0620", "gid=5"]},
            {"destination": "/dev/shm", "type": "tmpfs", "source": "shm", "options": ["nosuid", "noexec", "nodev", "mode=1777", "size=65536k"]},
            {"destination": "/dev/mqueue", "type": "mqueue", "source": "mqueue", "options": ["nosuid", "noexec", "nodev"]},
            # writable for an init: cEOS applies its startup-config only then (12-11 hand boot: "No hostname set" when ro)
            {"destination": "/sys", "type": "sysfs", "source": "sysfs", "options": ["nosuid", "noexec", "nodev"] + ([] if sys_ro is not None else ["ro"])},
            # an init makes its own groups under its own (cgroup namespace; the unit has Delegate=yes for it)
            {"destination": "/sys/fs/cgroup", "type": "cgroup", "source": "cgroup", "options": ["nosuid", "noexec", "nodev", "relatime"] + ([] if init else ["ro"])},
        ],
        "linux": {
            "namespaces": [{"type": "pid"}, {"type": "ipc"}, {"type": "uts"}, {"type": "mount"}, {"type": "cgroup"},
                           {"type": "network", "path": os.path.join(NETNS_DIR, name_of(e["lab"], e["node"]))}],
            "maskedPaths": ["/proc/acpi", "/proc/kcore", "/proc/keys", "/proc/latency_stats", "/proc/timer_list", "/proc/sched_debug", "/sys/firmware", "/proc/scsi"],
            "readonlyPaths": ["/proc/bus", "/proc/fs", "/proc/irq", "/proc/sysrq-trigger"] + _sys_but_net() + (sys_ro or []),
        },
    }
    if init:      # cEOS's data plane (Etba) makes a tap per port: without the node it dies (12-11 hand boot). Bound from the
        # machine, not made: the unit's DevicePolicy allows its use (rw), never making a node (mknod is refused there)
        spec["mounts"].append({"destination": "/dev/net/tun", "type": "bind", "source": "/dev/net/tun", "options": ["bind", "rw", "nosuid", "noexec"]})
        # every x86 ABI: cEOS's own programs are i686 (32-bit calls are filtered too, never let past nor killed)
        spec["linux"]["seccomp"] = {"defaultAction": "SCMP_ACT_ALLOW", "architectures": ["SCMP_ARCH_X86_64", "SCMP_ARCH_X86", "SCMP_ARCH_X32"],
                                    "syscalls": [{"names": SECCOMP_INIT, "action": "SCMP_ACT_ERRNO", "errnoRet": 1}] +
                                                [{"names": ["sched_setscheduler"], "action": "SCMP_ACT_ERRNO", "errnoRet": 1,
                                                  "args": [{"index": 1, "value": 0xff, "valueTwo": p, "op": "SCMP_CMP_MASKED_EQ"}]}
                                                 for p in RT_POLICIES]}
    return spec


# where the runtime writes the container's first process (the unit's main, PIDFile=): under /run, never in the lab folder.
# The service manager reads it as itself, and on an SELinux-enforcing machine init_t may be refused a file in the agent's
# data folder (var_lib_t) while /run is its own (review 2 item 5)
PID_DIR = "/run/twinax-agent"


def pid_path(cid):
    return os.path.join(PID_DIR, f"{cid}.pid")


def create_argv(rt_name, rt_path, wd, cid, sock):
    """The runtime's command for the device's unit (OCI create): the container is made with its terminal handed to the
    recorder's socket, its first process written to pid_path(cid), and it waits for `start_argv`. With crun the container stays in
    the unit's own cgroup (no second one is made for it: the unit's limits are its limits and stopping it ends everything)."""
    cmd = [rt_path, f"--root={STATE_ROOT}"]
    if rt_name == "crun":
        cmd += ["--cgroup-manager=disabled"]
    return cmd + ["create", "--bundle", wd, "--console-socket", sock, "--pid-file", pid_path(cid), cid]


def start_argv(rt_path, cid):
    """OCI start: the container's process, waiting since its create, runs its program now."""
    return [rt_path, f"--root={STATE_ROOT}", "start", cid]


def state_argv(rt_path, cid):
    """OCI state: {"status": "created" | "running" | "stopped", "pid": ...} on standard output."""
    return [rt_path, f"--root={STATE_ROOT}", "state", cid]


def run_argv(rt_name, rt_path, wd, cid, sock):
    """The runtime's command for the device's unit: in the foreground, the terminal handed to the recorder's socket. With
    crun the container stays in the unit's own cgroup (no second one is made for it: the unit's limits are its limits and
    stopping the unit ends everything in it)."""
    cmd = [rt_path]
    if rt_name == "crun":
        cmd += ["--cgroup-manager=disabled"]
    return cmd + ["run", "--bundle", wd, "--console-socket", sock, cid]


def mounted(path, mountinfo="/proc/self/mountinfo"):
    try:
        with open(mountinfo) as f:
            return any(l.split()[4] == path for l in f if len(l.split()) > 4)
    except OSError:
        return False


def _stop_writers(part, proc="/proc", kill=os.kill):
    """End every process whose working folder or open files are under `part` (a leftover `tar -xf ... -C part`)."""
    import signal
    root = os.path.realpath(part) + os.sep
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        return []
    hit = []
    for pid in pids:
        try:
            cmd = open(os.path.join(proc, pid, "cmdline"), "rb").read().split(b"\0")
        except OSError:
            continue
        if cmd and os.path.basename(cmd[0]) == b"tar" and any(os.path.realpath(c.decode(errors="replace")) + os.sep == root
                                                               for c in cmd[1:] if c):
            try:
                kill(int(pid), signal.SIGTERM)
                hit.append(int(pid))
            except OSError:
                pass
    for _ in range(50 if hit else 0):                   # gone before its folder is removed under it (5 s at most)
        if not any(os.path.exists(os.path.join(proc, str(p))) for p in hit):
            break
        import time
        time.sleep(0.1)
    return hit


def unpack(tar, dest, run):
    """The image's files under `dest`, unpacked once (again when the image file changed). -> None, or why it failed."""
    try:
        st = os.stat(tar)
    except OSError as e:
        return str(e)
    mark, want = dest + ".unpacked", f"{st.st_size} {st.st_mtime_ns}"
    try:
        if open(mark).read() == want and os.path.isdir(dest):
            hosts_file(dest)                             # unpacked by an agent that did not name localhost
            return None
    except OSError:
        pass
    part = dest + ".part"
    _stop_writers(part)                                  # a tar of an agent that restarted mid-unpack still writes here:
    shutil.rmtree(part, ignore_errors=True)              # its unit kills only the agent itself (A3-05)
    shutil.rmtree(dest, ignore_errors=True)
    os.makedirs(part, exist_ok=True)
    rc, out = run(["tar", "-xf", tar, "-C", part, "--numeric-owner"])
    if rc != 0:
        shutil.rmtree(part, ignore_errors=True)
        return out.strip()[-200:] or "tar failed"
    hosts_file(part)
    os.replace(part, dest)
    with open(mark + ".tmp", "w") as f:
        f.write(want)
    os.replace(mark + ".tmp", mark)
    return None


def hosts_file(root):
    """Names localhost in an unpacked image's /etc/hosts when that file is empty or absent, as an image's is: an engine writes
    it at each run. In the image, never in a device's own layer: a layer with a file in it counts as booted before. No link
    of the image is followed."""
    etc = os.path.join(root, "etc")
    if os.path.islink(etc) or not os.path.isdir(etc):
        return
    try:
        fd = os.open(os.path.join(etc, "hosts"), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
    except OSError:
        return
    with contextlib.suppress(OSError), os.fdopen(fd, "wb", buffering=0) as f:
        st = os.fstat(f.fileno())
        if stat.S_ISREG(st.st_mode) and st.st_size == 0:
            f.write(b"127.0.0.1\tlocalhost\n::1\tlocalhost ip6-localhost ip6-loopback\n")
            os.fchmod(f.fileno(), 0o644)


def prepare(e, wd, lower, run):
    """The device's bundle in its folder: the copy-on-write root, its network namespace (empty: the caller wires it), its
    config.json. Whatever an earlier run of it left is cleared first. -> None, or why it cannot be made."""
    cid = name_of(e["lab"], e["node"])
    cleanup(wd, cid, run)
    for d in ("upper", "work", "rootfs"):
        os.makedirs(os.path.join(wd, d), exist_ok=True)
    root = os.path.join(wd, "rootfs")
    rc, out = run(["mount", "-t", "overlay", "overlay", "-o", f"lowerdir={lower},upperdir={wd}/upper,workdir={wd}/work", root])
    if rc != 0:
        return f"the device's disk layer could not be mounted: {out.strip()[-160:]}"
    done = False
    try:
        rc, out = run(["ip", "netns", "add", cid])
        if rc != 0:
            return f"its network namespace could not be made: {out.strip()[-160:]}"
        run(["ip", "-n", cid, "link", "set", "dev", "lo", "up"])
        try:
            with open(os.path.join(wd, "config.json.tmp"), "w") as f:
                json.dump(config(e), f)
            os.replace(os.path.join(wd, "config.json.tmp"), os.path.join(wd, "config.json"))
        except OSError as err:
            return f"its description could not be written: {err.strerror or err}"
        done = True
        return None
    finally:
        if not done:                                     # a root left mounted keeps the lab's folder from ever being deleted
            cleanup(wd, cid, run)


def cleanup(wd, cid, run, rt=None):
    """What a container that no longer runs leaves on the machine: the runtime's record of it, its mounted root, its network
    namespace (the interfaces inside go with it). The device's own layer (wd/upper) stays: that is its disk."""
    rt = rt or runtime()[1]
    if rt:
        run([rt, f"--root={STATE_ROOT}", "delete", "--force", cid])
    root = os.path.join(wd, "rootfs")
    if mounted(root):
        run(["umount", "-l", root])
    if os.path.exists(os.path.join(NETNS_DIR, cid)):
        run(["ip", "netns", "del", cid])


def leftovers(netns_dir=NETNS_DIR):
    """[(lab8, node, name)] of the network namespaces twinax's containers use that exist on this machine."""
    try:
        names = os.listdir(netns_dir)
    except OSError:
        return []
    return [(m.group(1), int(m.group(2)), n) for n in sorted(names) for m in [NS_RE.fullmatch(n)] if m]

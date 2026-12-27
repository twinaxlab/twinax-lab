"""Host chores of a member (cluster plan 6): memory savers applied and put back, the systemd watchdog ping, the
"going to sleep / down" word for the master. Everything is decided from what this machine has (no distro names);
what is missing is skipped. Every value changed is recorded first (restore.json) and put back by `untune`."""
import json, os, re, shutil, socket, struct, subprocess, threading
import durable

KSM = "/sys/kernel/mm/ksm/run"
THP = "/sys/kernel/mm/transparent_hugepage/enabled"
GOING = "/run/twinax-agent/going"                       # tmpfs: gone after a reboot. Holds sleep | reboot | poweroff
WHY = ("sleep", "reboot", "poweroff")
ZRAM_PCT = 50                                         # zram swap of half the RAM (spec 5.9), used before any disk swap


def _run(cmd, timeout=20):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _write(path, value):
    try:
        with open(path, "w") as f:
            f.write(str(value))
        return True
    except OSError:
        return False


def _load(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


_NOTES = threading.RLock()


def note(path, change):
    """One change of restore.json: read, change(d), written whole, by one thread at a time. Two at once lost each other's
    keys, or their one temp file (final audit, agy A-12). An OSError is the caller's: nothing was recorded."""
    with _NOTES:
        d = _load(path)
        change(d)
        durable.write(path, json.dumps(d), 0o600)


def _mem_mb(read=_read):
    """(RAM MB, swap MB) from /proc/meminfo; (None, None) when unreadable."""
    out = {}
    for line in (read("/proc/meminfo") or "").splitlines():
        k, _, v = line.partition(":")
        if k in ("MemTotal", "SwapTotal") and v.split():
            out[k] = int(v.split()[0]) // 1024
    return out.get("MemTotal"), out.get("SwapTotal")


KSM_PREF = "/var/lib/twinax/data/ksm.json"          # core.KSM_PREF: this machine is the server, and its administrator chose


def _merging_off(read=_read):
    """Did an administrator switch it off in Settings? Each start of the agent put it on again (final audit, Duet A-512)."""
    try:
        return json.loads(read(KSM_PREF) or "{}").get("enabled") is False
    except (ValueError, AttributeError):
        return False


def tune(restore, run=_run, read=_read, write=_write, which=shutil.which):
    """Turn on what saves RAM and is off: page merging (KSM), huge pages only on request, compressed swap in RAM.
    Returns what it did. The first value found is the one remembered: running it again never loses the original."""
    first, did = {}, []                                    # what each was before
    if read(KSM) == "0" and not _merging_off(read) and write(KSM, "1"):
        first["ksm"] = "0"; did.append("ksm")
    thp = read(THP) or ""
    if "[always]" in thp and write(THP, "madvise"):
        first["thp"] = "always"; did.append("thp")
    ram, _ = _mem_mb(read)
    if ram and which("zramctl") and which("mkswap") and which("swapon") and not run(["zramctl", "--noheadings"])[1]:
        run(["modprobe", "zram"])
        size = f"{ram * ZRAM_PCT // 100}M"
        rc, dev = run(["zramctl", "--find", "--size", size, "--algorithm", "zstd"])
        if rc != 0:
            rc, dev = run(["zramctl", "--find", "--size", size])            # a kernel without zstd: its default
        if rc == 0 and dev.startswith("/dev/") and run(["mkswap", dev])[0] == 0 and run(["swapon", "-p", "100", dev])[0] == 0:
            first["zram"] = dev; did.append("zram")                       # ours: a zram that was there before is never touched
        elif rc == 0 and dev.startswith("/dev/"):
            run(["zramctl", "--reset", dev])
    if did:
        try:                                               # (a zram of ours is always the newest one: the last went with a reboot)
            note(restore, lambda d: d.update({k: v if k == "zram" else d.get(k, v) for k, v in first.items()}))
        except OSError:
            pass
    return did


SURVIVE_DROPIN = "/etc/systemd/system/twinax-console.service.d/10-survive-stop.conf"
HOLD_UNIT, HOLD_SOCK = "twinax-console-hold.service", "/run/twinax/hold.sock"
PRESERVE_FROM = 254           # the first systemd that can keep a stopped unit's descriptor store (FileDescriptorStorePreserve=)


def systemd_version(run=_run):
    """This machine's systemd version as a number, or None."""
    m = re.search(r"systemd (\d+)", run(["systemctl", "--version"])[1] or "")
    return int(m.group(1)) if m else None


def survival_mode(version, native):
    """How open consoles and device connections outlive a STOP of the recorder on a machine, from what it reports:
    "preserve" = its service manager keeps the stopped unit's descriptors itself (systemd 254+);
    "holder"   = an older one closes them at a stop (a restart keeps them on any version), and it refuses a restart too when
                 told to refuse a manual stop (tried on 249): a small second unit holds a copy (twinax-console hold);
    "none"     = no native recorder here: its devices dial the recorder again by themselves, nothing needs keeping."""
    if not native or not version:
        return "none"
    return "preserve" if int(version) >= PRESERVE_FROM else "holder"


def console_survival(mode, run=_run, read=_read, path=SURVIVE_DROPIN):
    """Set this machine up for `mode` (survival_mode). Idempotent. -> True when something changed (the recorder is then
    restarted by the caller: a restart closes nothing)."""
    want = {"preserve": "# written by twinax-agent: this systemd keeps the descriptors of a stopped unit\n[Service]\nFileDescriptorStorePreserve=yes\n",
            "holder": "# written by twinax-agent: this systemd closes the descriptors of a stopped unit, the holder keeps a copy\n"
                      f"[Unit]\nWants={HOLD_UNIT}\nAfter={HOLD_UNIT}\n[Service]\nEnvironment=TWINAX_CONSOLE_HOLD={HOLD_SOCK}\n"}.get(mode)
    try:
        with open(path) as f:
            have = f.read()
    except OSError:
        have = None
    changed = have != want
    if changed:
        try:
            if want is None:
                os.remove(path)
            else:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                durable.write(path, want)
        except OSError:
            if want is not None:
                return False
        run(["systemctl", "daemon-reload"])
    if mode == "holder":
        if run(["systemctl", "is-active", HOLD_UNIT])[0] != 0:
            run(["systemctl", "enable", "--now", HOLD_UNIT])
    elif changed or run(["systemctl", "is-enabled", HOLD_UNIT])[0] == 0:
        run(["systemctl", "disable", "--now", HOLD_UNIT])
    return changed


HOSTID = "/etc/hostid"


def pin_hostid(restore, run=_run, path=HOSTID):
    """Keep this machine's host id what it is now. A machine with no /etc/hostid derives it from the address its own name
    resolves to, and that changes with the order of its interfaces: twinax adds interfaces (tunnels, bridges, its relay),
    so a licence tied to the host id (IOL's) could stop being valid while nothing about the machine changed (server-1,
    2026-11-26: every IOL start refused). The value in use now is written once; untune() removes the file again.
    -> the id written, or None (already fixed, or it could not be read)."""
    if os.path.exists(path):
        return None
    hid = run(["hostid"])[1].strip().lower()
    if not re.fullmatch(r"[0-9a-f]{8}", hid) or hid == "00000000":
        return None
    try:
        durable.write(path, struct.pack("=I", int(hid, 16)), 0o644)
    except OSError:
        return None
    try:
        note(restore, lambda d: d.update(hostid=path))
    except OSError:
        pass
    return hid


PORT_RANGE, PORT_RESERVED = "/proc/sys/net/ipv4/ip_local_port_range", "/proc/sys/net/ipv4/ip_local_reserved_ports"


def _spans(text):
    out = []
    for part in (text or "").replace("\n", ",").split(","):
        a, _, b = part.strip().partition("-")
        if a.isdigit():
            out.append((int(a), int(b) if b.isdigit() else int(a)))
    return sorted(out)


TWINAX_PORTS = [("8491", "tcp"), ("4789", "udp"), ("4790", "udp"), ("49200-49299", "tcp")]   # the agent's listener, cable tunnels,
                                                                  # their error correction, live moves (consoles: given by the master)


def firewalld_on(run=_run):
    """Does firewalld run? systemd is asked first: where it is installed and off, its own tool waits 10 s for an answer
    nobody gives, and device starts waited with it (server-1, 12-27). Any other answer: firewalld's own word."""
    said = run(["systemctl", "show", "-p", "ActiveState", "firewalld"])[1]
    if "ActiveState=inactive" in said or "ActiveState=failed" in said:
        return False
    return run(["firewall-cmd", "--state"])[0] == 0


def firewall_open(restore, extra=(), run=_run):
    """Where a host firewall is active, open the ports twinax uses (audit M-43, decision D-7: ufw only before; firewalld hosts
    blocked the tunnels and the listener). Each rule added is recorded for firewall_close(). A recorded one is asked for too:
    gone from the firewall (an older package's removal, a reset), it is added again and stays ours (E1-N1). -> [rules added]."""
    want = TWINAX_PORTS + [(str(p), proto) for p, proto in extra]
    have = {tuple(r) for r in _load(restore).get("firewall") or []}
    added = []
    # a rule the machine had before is never recorded as ours: the removal took away the admin's own rule (audit 12-13,
    # E1-05). ufw lists its rules in `status`; firewalld answers --query-port (rc 0: there)
    ufw = run(["ufw", "status"])[1]
    if ufw.startswith("Status: active"):
        listed = {ln.split()[0] for ln in ufw.splitlines()[1:] if " ALLOW" in ln and ln.split()}
        named = {ln.split()[0] for ln in ufw.splitlines()[1:] if ln.split()}     # an admin who turned ours into a DENY: theirs
        for port, proto in want:
            rule = ("ufw", f"{port.replace('-', ':')}/{proto}")
            if rule[1] not in (named if rule in have else listed) and run(["ufw", "allow", rule[1], "comment", "twinax-agent"])[0] == 0:
                added.append(rule)
    elif firewalld_on(run):
        for port, proto in want:
            rule = ("firewalld", f"{port}/{proto}")
            kept = run(["firewall-cmd", "--permanent", f"--query-port={rule[1]}"])[0] == 0
            if run(["firewall-cmd", f"--query-port={rule[1]}"])[0] != 0:
                run(["firewall-cmd", f"--add-port={rule[1]}"])                   # now
            if not kept and run(["firewall-cmd", "--permanent", f"--add-port={rule[1]}"])[0] == 0:
                added.append(rule)                                              # and after a reload or reboot: ours
    if any(t == "firewalld" for t, _ in added):
        durable.sync_folder(durable.FIREWALLD_ZONES)          # firewalld writes the zone in place, unsynced (LF-12)
    if added:
        try:
            note(restore, lambda d: d.update(firewall=sorted({tuple(r) for r in d.get("firewall") or []} | set(added))))
        except OSError:
            pass
    return added


def firewall_close(restore, run=_run):
    """The package's removal: every firewall rule firewall_open() added goes."""
    for tool, rule in _load(restore).get("firewall") or []:
        if tool == "ufw":
            run(["ufw", "delete", "allow", rule])
        elif tool == "firewalld":
            run(["firewall-cmd", f"--remove-port={rule}"])
            run(["firewall-cmd", "--permanent", f"--remove-port={rule}"])
            durable.sync_folder(durable.FIREWALLD_ZONES)      # firewalld writes the zone in place, unsynced (LF-12)


def reserve_ports(restore, low, high, read=_read, write=_write):
    """Keep ports low..high out of the kernel's automatic choice for outgoing connections (ip_local_reserved_ports: a
    program that asks for one of them by number still gets it). Only the part inside this machine's automatic range is
    added, and never more than half of that range. The value found first is remembered for untune(). -> "low-high" or None."""
    rng = (read(PORT_RANGE) or "").split()
    if len(rng) != 2 or not all(x.isdigit() for x in rng):
        return None
    a, b = int(rng[0]), int(rng[1])
    low, high = max(int(low), a), min(int(high), b)
    if low > high or (high - low + 1) > (b - a + 1) // 2:
        return None
    was = read(PORT_RESERVED)
    if was is None:
        return None
    have = _spans(was)
    if any(x <= low and high <= y for x, y in have):
        return None                                               # already kept away (by us earlier, or by the admin)
    new = ",".join([was.strip()] * bool(was.strip()) + [f"{low}-{high}"])
    if not write(PORT_RESERVED, new):
        return None
    try:
        note(restore, lambda d: d.setdefault("reserved_ports", was.strip()))
    except OSError:
        pass
    return f"{low}-{high}"


def untune(restore, run=_run, write=_write):
    """Put back what tune() changed (package removal). Returns what it put back."""
    old, did = _load(restore), []
    had = set(old)
    if "reserved_ports" in old:
        write(PORT_RESERVED, old.pop("reserved_ports") or "\n"); did.append("reserved ports")
    if old.get("hostid"):
        try:
            os.remove(old.pop("hostid")); did.append("host id")
        except OSError:
            old.pop("hostid", None)
    dev = old.pop("zram", None)
    if dev:
        run(["swapoff", dev]); run(["zramctl", "--reset", dev]); did.append("zram")
    if "ksm" in old:
        write(KSM, old.pop("ksm")); did.append("ksm")
    if "thp" in old:
        write(THP, old.pop("thp")); did.append("thp")
    if did:
        try:
            note(restore, lambda d: [d.pop(k, None) for k in had - set(old)])
        except OSError:
            pass
    return did


# ---------------------------------------------------------------- systemd watchdog
_SOCKET = os.environ.get("NOTIFY_SOCKET")


def keep_notify_socket():
    """The agent calls this once at start: the service manager's socket is ours alone from then on (a device or a tool the
    agent starts must not inherit it: systemd warns on each). Done by the agent, never by merely importing this module:
    the twinax server imports it too, and lost its own socket that way (it never said READY and was killed at start,
    2026-11-27)."""
    global _SOCKET
    _SOCKET = os.environ.pop("NOTIFY_SOCKET", None) or _SOCKET


def notify(msg, env=None):
    """One sd_notify datagram (READY=1, WATCHDOG=1). False when not run by systemd: nothing happens."""
    path = _SOCKET if env is None else env.get("NOTIFY_SOCKET")
    if not path:
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect("\0" + path[1:] if path.startswith("@") else path)
            s.send(msg.encode())
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- going to sleep / down
def going(path=GOING):
    """sleep | reboot | poweroff while this machine said it is going, else None."""
    w = _read(path)
    return w if w in WHY else None


def set_going(why, path=GOING):
    if why in WHY:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _write(path, why)
    else:                                               # wake: the next heartbeat is an ordinary one again
        try:
            os.remove(path)
        except OSError:
            pass


def down_kind(run=_run):
    """What the pending systemd job is: reboot, poweroff, or None when the machine is not going down (a plain
    `systemctl stop` or a package upgrade must never tell the master anything)."""
    jobs = run(["systemctl", "list-jobs", "--no-legend", "--plain"])[1]
    if any(t in jobs for t in ("reboot.target", "kexec.target", "soft-reboot.target")):
        return "reboot"
    if any(t in jobs for t in ("poweroff.target", "halt.target", "shutdown.target")):
        return "poweroff"
    return None

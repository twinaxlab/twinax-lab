"""Runs the devices the master put in this satellite's desired state: QEMU and VPCS as transient systemd units.

    L = Launcher(state_dir, image_cache)
    L.reconcile(devices, wipe)       # idempotent: start what is missing, stop what is not wanted, wire, sweep orphans
    L.report()                       # [{lab, node, state, reason}] for POST /report

Unit `twinax-<lab8>-<node>` (systemd-run --collect, MemoryMax/CPUQuota from the spec), working dir
<state>/labs/<lab>/<node>/ (overlays, wrapper.txt). A unit outlives the agent: a restarted agent finds its units with
`systemctl show 'twinax-*'` and adopts them, so a second QEMU for the same device is never started. A start never blocks
the heartbeat: the slow part (image copy) runs in a thread and the device stays `starting` until its console answers.
Python 3.10+ stdlib only. Everything that touches the host goes through `run`, `port_free`, `port_open` (fakes in tests)."""
import contextlib, ipaddress, json, logging, os, platform, re, shlex, shutil, socket, stat, subprocess, sys, threading, time

import net as netmod
import durable
import cable as cablemod
import linkend
import memwall               # a device's own memory wall and its working set (one rule, master and agents)
import twinaxnames
import l6f_ovsnet, l6f_swnet  # twinax's built-in switches and Open vSwitch networks (brief L6f)

STOP_PARALLEL = 16            # units stopped together
NEW_LAB_S = 120               # a lab folder younger than this is never swept as "its lab is gone"
SLOW_STEP_S = 20              # a start that sits in one step this long says which, here and to the master
WIPE_FIRST_FAILED = "its old disk here could not be deleted before its start (a wipe was asked first)"
BACK_FAILED = "its lab's files were set aside here while the lab was gone and could not be put back, so it is not started on an empty disk"
CTR_STOP_MS = 300             # how long a container is given to end by itself at a stop before everything in its unit is ended
PLAIN_SUFFIX = ".plain"       # an image's uncompressed copy, beside the cached file
PLAIN_ROOM = 2 << 30          # free bytes that must remain after making one
PLAIN_S = 3600                # the longest one copy may take (a 20 GB image on a slow disk)
GONE_KEEP_S = 7 * 86400       # how long this server's own agent keeps the folder of a lab no longer listed
import twinaxqemu
import ctr
import dynrun                # Dynamips routers: what one is made of, its command line, its unit's runner
import reserve
import sdbus
import qcow2
import sync as syncmod
import cfgdisk
import display               # a device's screen: what QEMU is told for a vnc, spice or rdp console
import l6g_firmware          # UEFI firmware and the Windows driver disk, by what this machine has (L6g)

log = logging.getLogger("twinax-agent")


class CannotLook(RuntimeError):
    """The service manager did not say what runs. Never read as "nothing runs"."""

UNIT_RE = twinaxnames.UNIT_RE
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
ARCH_OK = re.compile(r"^[a-z0-9_]+$")
NIC_OK = re.compile(r"^[A-Za-z0-9_.-]+$")
NIC_ALIAS = {"virtio": "virtio-net-pci"}
STRIP_WITH_VALUE = {"-serial", "-display", "-monitor", "-name", "-m", "-smp", "-uuid", "-vnc", "-spice"}   # ours: console, screen, name, size, identity
STRIP_FLAG = {"-nographic", "-daemonize"}
UUID_OK = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
NO_VALUE = (2**64 - 1, "[not set]", "")      # systemd's "no accounting figure"
ALIVE = ("active", "activating", "reloading")
CGROUP = "/sys/fs/cgroup"     # the kernel's own table of what runs (the unified tree); units started by systemd-run are in system.slice


PROC = "/proc"


def oldest_start(cg_dir, proc=None):
    """The wall-clock start of the oldest process in a control group, or None. A23 (12-21): the group's folder mtime was taken
    for it, and the kernel gives that folder a new mtime whenever it drops and rebuilds its inode, so "Running for" began
    again at zero for every device. The boot's start (btime) is read each time: it moves when the clock is stepped (review)."""
    proc = proc or PROC
    try:
        with open(os.path.join(proc, "stat")) as f:
            bt = next(float(l.split()[1]) for l in f if l.startswith("btime "))
        return _oldest(cg_dir, proc, bt)
    except (OSError, StopIteration, ValueError, IndexError):
        return None


def boot_wall():
    """The boot's start on the wall clock now (the kernel's btime): it moves with every step of the clock."""
    return time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)


def _oldest(cg_dir, proc, btime):
    with open(os.path.join(cg_dir, "cgroup.procs")) as f:
        pids = f.read().split()
    ticks = []
    for pid in pids:
        try:
            with open(os.path.join(proc, pid, "stat")) as f:
                fields = f.read().rsplit(")", 1)[1].split()          # the name in () may hold blanks and brackets
            ticks.append(int(fields[19]))                            # field 22, starttime: clock ticks after boot
        except (OSError, ValueError, IndexError):
            continue                                                 # it ended between the list and the look
    return btime + min(ticks) / os.sysconf("SC_CLK_TCK") if ticks else None


def cgroup_units(slice_dir, rx=UNIT_RE):
    """{(lab8, node): {"MemoryCurrent", "CPUUsageNSec", "since" (wall-clock start)}} for every device unit that has a
    process, read from the kernel's table of control groups instead of asked of the service manager.
    Asking (`systemctl show twinax-*`) starts a program and has systemd look up five properties per unit, on every pass of
    the agent: 11 ms with no device and more with each one; this is a folder listing and three small files per device
    (bench: reports/engine-gate/raw-step5a/units-bench-*.txt). A unit that is ending counts until its last process has
    gone. Raises OSError when the table cannot be read (never an empty answer for "could not look")."""
    out = {}
    with os.scandir(slice_dir) as it:
        for d in it:
            m = rx.fullmatch(d.name)
            if not m:
                continue
            try:
                with open(os.path.join(d.path, "cgroup.events")) as f:
                    if "populated 1" not in f.read():
                        continue                                 # no process left in it: it is being cleared away
                kv = {"since": d.stat().st_mtime}
            except OSError:
                continue                                         # gone between the listing and the look: not running
            try:
                with open(os.path.join(d.path, "memory.current")) as f:
                    kv["MemoryCurrent"] = f.read().strip()
            except OSError:
                pass
            try:
                with open(os.path.join(d.path, "cpu.stat")) as f:
                    for line in f:
                        if line.startswith("usage_usec "):
                            kv["CPUUsageNSec"] = str(int(line.split()[1]) * 1000)
                            break
            except (OSError, ValueError, IndexError):
                pass
            out[(m.group(1), int(m.group(2)))] = kv
    return out
VPCS_MIN = (0, 8)            # the options twinax starts VPCS with (-m, -N, -e) came with 0.8; the distributions ship 0.5b2


def vpcs_version(path, run=None):
    """(major, minor) of a VPCS program from its banner ("version 1.3 (0.8.1)" -> (0, 8); "version 0.5b2" -> (0, 5))."""
    try:
        out = (run or (lambda p: subprocess.run([p, "-v"], capture_output=True, text=True, timeout=5).stdout))(path)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"\((\d+)\.(\d+)", out) or re.search(r"version (\d+)\.(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else None


# twinax's VPCS (upstream 0.8.5 + tools/vpcs/twinax-vpcs.patch, static, one per processor type) shipped with the agent: the
# same program on every machine (-N title, foreground, host tap untouched)
SHIPPED_VPCS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", platform.machine(), "vpcs")


def vpcs_bin(candidates=(SHIPPED_VPCS, "/opt/vpcsu/bin/vpcs"), which=shutil.which, version=vpcs_version):
    """twinax's VPCS (the agent's copy), else a build installed at /opt/vpcsu. None when there is none (the caps then say
    this machine has no VPCS, and nothing is placed on it). A distribution's vpcs (0.5b2) is never taken."""
    for c in candidates:
        p = c if os.path.isabs(c) else which(c)
        if p and os.access(p, os.X_OK) and (version(p) or (0, 0)) >= VPCS_MIN:
            return p
    return None


VPCS_BIN = vpcs_bin()


def vpcs_why(shipped=None, version=vpcs_version):
    """Why this machine has no VPCS, in one sentence (None when it has one). twinax's VPCS is static (no C library
    needed): only a processor type it is not built for, or a damaged copy, leaves a machine without one."""
    if vpcs_bin(version=version):
        return None
    shipped = shipped or SHIPPED_VPCS
    if os.path.exists(shipped):
        return f"VPCS cannot run here: the agent's VPCS at {shipped} does not start (reinstall twinax-agent)"
    return f"VPCS cannot run here: this agent has no VPCS for {platform.machine()} processors"


class LaunchError(Exception):
    """The device cannot start here; the message is shown to the user."""


class Superseded(Exception):
    """This start is not the wanted one any more (stopped, or started again with another image or size while it waited)."""


# what of its entry a device is started with
MADE_FROM = ("type", "image", "ram", "cpu", "console", "qemu", "ctr", "iol", "dyn", "name", "uuid", "ethernet", "day0")


def _made_from(e):
    """Those, and its ports by name and address: the cables on them (their networks) change under a running device (Duet V-17)."""
    return [e.get(f) for f in MADE_FROM] + [[(p.get("iface"), p.get("mac")) for p in e.get("ports") or []]]


def _run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def _port_free(port):
    s = socket.socket()
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", int(port)))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _port_open(port):
    """Something listens on this port. A dial that was given the port itself as its source reaches nobody but itself
    (a port inside the system's range for outgoing connections, nobody listening yet): that is not "open"."""
    try:
        s = socket.create_connection(("127.0.0.1", int(port)), timeout=1)
    except OSError:
        return False
    try:
        if s.getsockname()[:2] != s.getpeername()[:2]:
            return True
        import struct                                    # it reached itself: reset, or the port stays taken a minute more
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        return False
    except OSError:
        return False
    finally:
        s.close()


def port_holder(port, run=_run):
    """Who has TCP port `port` on this machine, in words for the user ("" = could not tell). A console port is inside the
    range the kernel hands to outgoing connections on most systems, so the holder is often not a listener at all but some
    program's connection that was given this number (seen 2026-11-25: one move in 66 failed on it, nobody could say who)."""
    rc, out = run(["ss", "-H", "-t", "-a", "-n", "-p", "sport", "=", f":{int(port)}"])
    if rc != 0:
        return ""
    for line in out.splitlines():
        f = line.split()
        if len(f) < 5:
            continue
        who = re.search(r'users:\(\("([^"]*)",pid=(\d+)', line)
        name = f"{who.group(1)} (pid {who.group(2)})" if who else "a program this agent cannot name"
        return f"{name} listens on it" if f[0] == "LISTEN" else f"a connection of {name} to {f[4]} was given this number by the system"
    return ""


unit_name = twinaxnames.unit            # twinax-<lab8>-<node>: the one place for names


# Every option of the one QEMU the cluster runs (twinax QEMU 10.2.4, its own `-help`): the ones that take no value, and the
# ones that take one. A device family's options were written for the QEMU its vendor's image shipped on, years ago:
# what that QEMU had and this one removed or renamed is translated here (modern_options), never passed on to fail.
QEMU_FLAGS = frozenset("""-S -daemonize -enable-kvm -enable-sync-profile -full-screen -h -help -jitdump -mem-prealloc -no-fd-bootchk
    -no-reboot -no-shutdown -no-user-config -nodefaults -nographic -only-migratable -perfmap -preconfig -s -snapshot -usb -version
    -win2k-hack -xen-attach -xen-domid-restrict""".split())
QEMU_VALUED = frozenset("""-D -L -M -accel -acpitable -action -add-fd -append -audio -audiodev -bios -blockdev -boot -cdrom -chardev
    -compat -cpu -d -debugcon -device -dfilter -display -drive -dtb -dump-vmstate -echr -fda -fdb -fsdev -fw_cfg -gdb -global -hda
    -hdb -hdc -hdd -icount -incoming -initrd -iscsi -k -kernel -loadvm -m -machine -mem-path -mon -monitor -msg -mtdblock -name -net
    -netdev -nic -numa -object -option-rom -overcommit -parallel -pflash -pidfile -plugin -qmp -qmp-pretty -readconfig -rtc -run-with
    -sandbox -sd -seed -serial -set -shim -smbios -smp -tpmdev -trace -usbdevice -uuid -vga -virtfs -vnc -watchdog-action
    -xen-domid""".split())
# an option QEMU removed -> what it says to use instead (its "removed features" list, with the release that dropped it)
REMOVED_FLAGS = {"-nodefconfig": ["-no-user-config"],                    # 3.1: no default config files (the only ones left are the user's)
                 "-no-hpet": ["-machine", "hpet=off"],                   # 9.0
                 "-no-acpi": ["-machine", "acpi=off"],                   # 9.0
                 "-no-kvm-irqchip": ["-machine", "kernel-irqchip=off"],  # 5.2
                 "-localtime": ["-rtc", "base=localtime"]}               # 3.1
REMOVED_DEVICES = {"scsi-disk": "scsi-hd"}                               # 6.0: the device that guessed disk or CD; these are disks
REMOVED_VGA = {"qxl": "std"}                                             # not in twinax QEMU (a SPICE card; it is built without SPICE)
SHORT_BOOLEANS = ("readonly", "snapshot")                                # `-drive ...,readonly`: the bare form is on its way out (6.0)


def modern_options(tokens, notes=None):
    """A device family's QEMU options as the QEMU of today takes them. Each change is one of:
      `--name`            -> `-name` (both are one option to QEMU; everything below, and pin_machine, read the short form)
      a removed option    -> its replacement (REMOVED_FLAGS; `-realtime mlock=x` -> `-overcommit mem-lock=x`, 6.0)
      a removed device    -> the one that took its place (`-device scsi-disk` -> scsi-hd)
      a card not built in -> the standard one (`-vga qxl` -> std)
      `-drive ...,readonly` -> `readonly=on`
      a word that belongs to no option -> dropped (QEMU takes it for a disk image of that name and refuses to start).
    An option this QEMU does not know and nothing here translates is passed on as it is (QEMU says what it thinks of it).
    `notes` (a list) gets one line per change, and "unknown option <x>" for those. A machine type this QEMU no longer has
    (pc-1.0, pc-q35-2.4) is the resolver's (caps.resolve_machine): it depends on the QEMU that is installed."""
    notes = notes if notes is not None else []
    out, toks, i = [], list(tokens), 0

    def add(words, why):
        if why:
            notes.append(why)
        if len(words) == 1 and (words[0] in out or words[0] in toks[i:]):
            return                                           # a flag that is there already
        out.extend(words)
    while i < len(toks):
        tok = toks[i]
        i += 1
        if tok.startswith("--") and len(tok) > 2:
            tok = tok[1:]
        if not tok.startswith("-") or tok == "-":
            notes.append(f"dropped {tok!r}: it belongs to no option")
            continue
        if tok in REMOVED_FLAGS:
            add(REMOVED_FLAGS[tok], f"{tok} -> {' '.join(REMOVED_FLAGS[tok])}")
            continue
        if tok in QEMU_FLAGS:
            out.append(tok)
            continue
        value = toks[i] if i < len(toks) and (tok in QEMU_VALUED or tok == "-realtime" or not toks[i].startswith("-")) else None
        if value is not None:
            i += 1
        if tok == "-realtime":
            m = re.fullmatch(r"mlock=(on|off)", value or "")
            add(["-overcommit", f"mem-lock={m.group(1)}"] if m else [], f"-realtime {value or ''} -> " + (f"-overcommit mem-lock={m.group(1)}" if m else "nothing"))
            continue
        if tok not in QEMU_VALUED:
            notes.append(f"unknown option {tok}")
        elif value is None:
            notes.append(f"dropped {tok}: it has no value")
            continue
        elif tok == "-device":
            name, _, rest = value.partition(",")
            if name in REMOVED_DEVICES:
                notes.append(f"-device {name} -> {REMOVED_DEVICES[name]}")
                value = REMOVED_DEVICES[name] + ("," + rest if rest else "")
        elif tok == "-vga" and value in REMOVED_VGA:
            notes.append(f"-vga {value} -> {REMOVED_VGA[value]}")
            value = REMOVED_VGA[value]
        elif tok == "-drive":
            parts = [f"{x}=on" if x in SHORT_BOOLEANS else x for x in value.split(",")]
            if ",".join(parts) != value:
                notes.append("-drive: a bare readonly/snapshot -> =on")
                value = ",".join(parts)
        out += [tok] + ([value] if value is not None else [])
    return out


# A node's options reach a QEMU that runs as root, and anyone who may edit a lab writes them (audit 12-13, D1-02: -incoming
# exec:, -drive file=/dev/sda, -virtfs path=/ passed). Refused: what runs a command, opens a host device, file, socket or
# port, loads host data into the guest, or changes QEMU's own process; the launcher makes the cards, console and screen.
REFUSED_OPTS = {"-incoming", "-qmp", "-qmp-pretty", "-mon", "-chardev", "-parallel", "-debugcon", "-virtfs", "-fsdev",
                "-blockdev", "-hda", "-hdb", "-hdc", "-hdd", "-mtdblock", "-sd", "-kernel", "-initrd", "-dtb", "-L",
                "-option-rom", "-fw_cfg", "-acpitable", "-netdev", "-net", "-nic", "-object", "-add-fd", "-plugin", "-D",
                "-trace", "-pidfile", "-runas", "-run-with", "-chroot", "-sandbox", "-readconfig", "-writeconfig", "-loadvm",
                "-semihosting", "-semihosting-config", "-tpmdev", "-audiodev", "-audio", "-set", "-mem-path", "-iscsi",
                "-qtest", "-qtest-log", "-gdb", "-s", "-dump-vmstate", "-shim", "-jitdump", "-perfmap", "-preconfig",
                "-xen-domid", "-xen-attach", "-xen-domid-restrict",
                # older QEMUs (a member's own distribution QEMU): a host folder over SMB/TFTP, host PCI devices, forwards
                "-smb", "-tftp", "-redir", "-bootp", "-pcidevice", "-hdachs", "-virtioconsole", "-mem-file"}
FILE_OPTS = {"-drive", "-cdrom", "-bios", "-pflash", "-fda", "-fdb"}     # a disk or firmware file: checked by host_file_ok
DRIVE_KEYS = {"file", "if", "format", "index", "unit", "media", "readonly", "snapshot", "cache", "aio", "id", "bus",
              "discard", "werror", "rerror", "copy-on-read", "serial", "detect-zeroes"}
DRIVE_FORMATS = {"raw", "qcow2", "qcow", "vmdk", "vpc", "vdi", "vhdx", "qed", "parallels", "dmg", "cloop"}
HOST_DEVICE = re.compile(r"^(?:vfio|usb-host|pci-assign|ivshmem|vhost-|virtio-9p|tpm-|loader$|guest-loader$|xen-|"
                         r"[a-z0-9-]*-host-|vmcoreinfo$|u2f-passthru|ccid-card-)", re.I)
OWN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*\.(?:qcow2|iso|img)")    # a disk's name in the device's own folder


def host_file_ok(f, opt="-drive"):
    """A disk or firmware file a node's options may name: a plain name (in the device's own folder: a disk of its image, or
    a CD or floppy file; settle_files has the last word), or a firmware or driver disk the launcher replaces with this
    machine's own (l6g_firmware) or keeps, never written, where a package put it."""
    if not f or ":" in f or "\0" in f:                  # nbd:, json:, fat:rw:/ ... are host access, not files
        return False
    import l6g_firmware
    known = bool(l6g_firmware.FW_NAME.search(f) or l6g_firmware.DRV_NAME.search(f))
    if "/" not in f:
        return known or (opt in ("-drive", "-cdrom") and OWN_NAME.fullmatch(f) is not None)
    if not known or "/../" in f + "/" or f.startswith(("/dev/", "/proc/", "/sys/", "/run/")):
        return False
    real = os.path.realpath(f)                           # a link of that name to anything else is that other thing
    return not os.path.exists(f) or (os.path.isfile(real) and bool(l6g_firmware.FW_NAME.search(real) or l6g_firmware.DRV_NAME.search(real)))


def _parts(value):
    """QEMU's "a=b,c=d" in its parts, cut where QEMU cuts: ",," is a comma inside a value, so "x,,,file=f" is "x," and then
    "file=f" (Duet's round 3: the two were read as one part, and the file was never looked at)."""
    return re.findall(r"(?:[^,]|,,)+", value)


def _kv(value):
    """Those parts as [(key, value)]; a part with no "=" ("readonly") is a key."""
    return [(k.strip(), v.replace(",,", ",")) for k, _, v in (p.partition("=") for p in _parts(value))] or [("", "")]


def vet_options(tokens):
    """LaunchError for an option a node may not give a root QEMU (REFUSED_OPTS), or a value that names the host: a file
    outside the device's folder that is no firmware or driver disk, a host device's driver, a path anywhere else."""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        opt = (tok[1:] if tok.startswith("--") else tok) if tok.startswith("-") else None
        value = tokens[i + 1] if opt and i + 1 < len(tokens) and not tokens[i + 1].startswith("-") else None
        i += 2 if value is not None else 1
        if opt is None:                                  # a bare word is a disk to QEMU (its first hard disk): dropped by
            opt, value = "the word", tok                 # modern_options; one that names a path is refused, never dropped in silence
        if opt in REFUSED_OPTS or opt.startswith("-object") or opt.startswith("-netdev"):
            raise LaunchError(f"its options may not use {opt}: the device's cards, console and disks are set by twinax")
        if value is None or opt in STRIP_WITH_VALUE:
            continue
        if opt == "-drive":
            for k, v in _kv(value):
                if k not in DRIVE_KEYS or (k == "format" and v not in DRIVE_FORMATS) or (k == "file" and not host_file_ok(v.strip('"'))):
                    raise LaunchError(f"its options may not use -drive {k}={v}: only a disk or firmware file in the "
                                      "device's own folder")
        elif opt in FILE_OPTS:
            if not host_file_ok(value, opt):
                raise LaunchError(f"its options may not use {opt} {value}: only a file in the device's own folder")
        elif opt in ("-device", "-global"):
            # the driver by any form QEMU takes: its first word, `driver=`, or `-global <driver>.<property>=` (review of
            # the 12-13 fixes: `-device driver=usb-host,...` passed); a JSON -device is never read here: refused whole
            kv = _kv(value)
            names = {kv[0][0].split(".")[0]} | {v for k, v in kv if k == "driver"}
            if value.lstrip().startswith("{") or any(HOST_DEVICE.match(d) for d in names) or "/" in value:
                raise LaunchError(f"its options may not use {opt} {value}: no host device or host file")
        elif opt == "-smbios":
            if any(k in ("file", "path") for k, _ in _kv(value)):     # type=11,path=: any file root reads, as OEM strings
                raise LaunchError("its options may not use -smbios file= or path=: no host file")
        elif opt == "-usbdevice":
            if ":" in value or "/" in value:
                raise LaunchError(f"its options may not use -usbdevice {value}: no host device or file")
        elif any(k in ("rrfile", "dumpdtb") for k, _ in _kv(value)):           # a file QEMU writes
            raise LaunchError(f"its options may not write a file ({opt} {value})")
        elif "/" in value or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", value):   # -machine dumpdtb=, -boot splash=, a flag's
            raise LaunchError(f"its options may not name a host path ({opt} {value})")   # word (a disk to QEMU: nbd:...)
    return tokens


def settle_files(tokens, disks):
    """The options with every disk file they name opened as what it is (Duet's round 3, D-N1). A disk of the image is the
    device's own qcow2 overlay, whatever format the options give: as `raw` the guest would write the overlay's header, and
    name any host file as its backing file for the next start. Any other file is never written (snapshot=on: what the guest
    writes goes to a file that ends with it), and a file of the device's own folder is never probed for a format."""
    own, out = {str(d["file"]) for d in disks if d.get("if") == "options"}, list(tokens)
    for i, t in enumerate(out[:-1]):
        v = out[i + 1]
        if t in ("-fda", "-fdb", "-pflash") and os.path.isabs(v) and os.path.exists(v):     # opened for writing as they stand
            t = out[i] = "-drive"
            v = out[i + 1] = f"file={v},format=raw," + {"-fda": "if=floppy,index=0", "-fdb": "if=floppy,index=1", "-pflash": "if=pflash"}[tokens[i]]
        if t != "-drive":
            continue
        files = [x.strip('"') for k, x in _kv(v) if k == "file"]
        if not files:
            continue
        f, kv = files[0], dict(_kv(v))
        if len(files) > 1:
            raise LaunchError(f"its options name two files for one disk (-drive {v})")
        if f in own:
            want = {"format": "qcow2"}
        elif "/" not in f and not OWN_NAME.fullmatch(f):
            continue                                     # a firmware or driver name: the launcher puts this machine's file there
        elif f.endswith(".qcow2") and (kv.get("format") != "raw" or any(f == str(d["file"]) for d in disks)):
            # (as raw, and no disk of the image: a family's config stick, vJunos's virtiob.qcow2)
            raise LaunchError(f"its options open {f}, which is not a disk of its image")
        else:
            want = {} if kv.get("readonly") in ("on", "yes", "true") else {"snapshot": "on"}
            if "/" not in f:
                want["format"] = "raw"
        if any(kv.get(k) != x or sum(1 for q, _ in _kv(v) if q == k) > 1 for k, x in want.items()):
            out[i + 1] = ",".join([p for p in _parts(v) if p.partition("=")[0].strip() not in want] + [f"{k}={x}" for k, x in want.items()])
    return out


def sanitize_options(options, notes=None):
    """The template's QEMU options minus what the launcher sets itself (console, monitor, display, name, size), and as
    the QEMU of today takes them (modern_options; `notes` hears what was changed). LaunchError for an option or a value a
    node may not give (vet_options)."""
    out, it = [], iter(vet_options(shlex.split(options or "")))
    for tok in it:
        short = tok[1:] if tok.startswith("--") else tok
        if short in STRIP_WITH_VALUE:
            next(it, None)
        elif short not in STRIP_FLAG:
            out.append(tok)
    # judged again as QEMU will read them: an option taken out from between `-drive` and its value (`-drive -nographic
    # file=/dev/sda`) gave -drive a value nobody had looked at (final audit, Duet A-201)
    return vet_options(modern_options(vet_options(out), notes))


SMP_KEYS = ("sockets", "dies", "clusters", "cores", "threads")


def smp_value(cpu, options, notes=None):
    """`-smp`'s value: the node's CPU count, with the family's topology (`-smp 3,sockets=1`: one socket of cores, which a
    licence or a guest counts) kept when it fits that count. It was dropped with the family's count (audit 12-13, D1-06).
    A topology that does not divide the count would stop QEMU: left out, and said in `notes`."""
    toks, topo = shlex.split(options or ""), []
    for i, t in enumerate(toks[:-1]):
        if (t[1:] if t.startswith("--") else t) == "-smp":
            topo = [kv for kv in toks[i + 1].split(",")[1:] if kv.partition("=")[0] in SMP_KEYS and kv.partition("=")[2].isdigit()]
    if not topo:
        return str(cpu)
    vals = {k: int(v) for k, _, v in (kv.partition("=") for kv in topo)}
    product = 1
    for v in vals.values():
        product *= v
    full = all(k in vals for k in ("sockets", "cores", "threads"))
    if product < 1 or int(cpu) % product or (full and product != int(cpu)):
        if notes is not None:
            notes.append(f"its -smp topology {','.join(topo)} does not fit {cpu} CPUs: left out")
        return str(cpu)
    return ",".join([str(cpu)] + topo)


def serial_none(options):
    """The family gives its guest no serial port at all (`-serial none`: firewalls and servers whose console is a screen)."""
    toks = shlex.split(options or "")
    return any((t[1:] if t.startswith("--") else t) == "-serial" and toks[i + 1] == "none" for i, t in enumerate(toks[:-1]))


def further_serials(options):
    """A family that names more than one serial port (IOS XRv 9000: four, XRv 8102: two) keeps their count: the first is
    the launcher's console, each further one stays as `-serial null`, after it (a guest that counts its ports booted with
    one; second pass 12-08, P-39). Never the family's own target: nothing is opened for them."""
    toks = shlex.split(options or "")
    n = sum(1 for t in toks if (t[1:] if t.startswith("--") else t) == "-serial")
    return ["-serial", "null"] * max(0, n - 1)


def qemu_arch(arch, which=None):
    """The QEMU program's processor name for a family that asks for `arch`. A family written for a 32-bit PC (i386): the
    x86_64 program, which runs every 32-bit guest, whenever twinax's own QEMU is installed (one program, one version on every
    machine: a distribution's qemu-system-i386 beside it ran those families in another version; second pass 12-08,
    P-40), or the machine has no i386 program."""
    which = which or shutil.which
    if arch == "i386" and (twinaxqemu.current() or not which(twinaxqemu.bin("qemu-system-i386"))) \
            and which(twinaxqemu.bin("qemu-system-x86_64")):
        return "x86_64"
    return arch


MACHINE_OK = re.compile(r"[a-z][a-z0-9.\-]{0,47}")
# every network card's boot ROM gets one size on every machine: distributions ship different ROM files (Ubuntu pads them
# to 512 KiB, Fedora's are 256 KiB) and a live move between them was refused ("Size mismatch: virtio-net-pci.rom: 0x80000
# != 0x40000", lane proof 12-07). 1 MiB leaves room above both; untouched ROM space costs no host RAM; network boot stays
ROMSIZE = 1 << 20


# A disk that is neither virtio nor IDE hangs on a controller of its own kind, added once: (the controller's device line,
# the disk's). QEMU's `-drive if=` knows no SATA bus, and gives a PC no SCSI controller by itself (second pass 12-08,
# P-10). "lsi" is the card `if=scsi` meant on a PC for as long as that worked.
CONTROLLERS = {"sata": ("ahci,id=twinaxsata", "ide-hd,drive=twinaxd{i},bus=twinaxsata.{n}"),
               "lsi": ("lsi53c895a,id=twinaxlsi", "scsi-hd,drive=twinaxd{i},bus=twinaxlsi.0,scsi-id={n}"),
               "megasas": ("megasas,id=twinaxmega", "scsi-hd,drive=twinaxd{i},bus=twinaxmega.0,scsi-id={n}"),
               "mptsas": ("mptsas1068,id=twinaxmpt", "scsi-hd,drive=twinaxd{i},bus=twinaxmpt.0,scsi-id={n}")}
BUS_ALIAS = {"scsi": "lsi"}


def pin_machine(tokens, resolve):
    """The options with the machine type made concrete (`-machine type=pc` -> `type=pc-i440fx-8.2`; none given -> the default
    `pc` is added): the type the guest runs on never changes with the QEMU's "latest", so a newer QEMU can take it over live.
    `resolve(name)` -> concrete name. Returns (tokens, machine type)."""
    out, found, i = list(tokens), None, 0
    while i < len(out):
        if out[i] in ("-machine", "-M") and i + 1 < len(out):
            parts = out[i + 1].split(",")
            for j, part in enumerate(parts):
                if part.startswith("type=") or (j == 0 and "=" not in part):
                    name = part[5:] if part.startswith("type=") else part
                    found = resolve(name)
                    parts[j] = ("type=" if part.startswith("type=") else "") + found
                    break
            else:
                found = resolve("pc")
                parts.insert(0, f"type={found}")
            out[i + 1] = ",".join(parts)
            return out, found
        i += 1
    found = resolve("pc")
    return out + ["-machine", f"type={found}"], found


def mask_cpu(tokens, mask):
    """`-cpu host[,x]` -> `-cpu host[,x],-f1,-f2`: the master's CPU mask (cpumask.py), so a live move to a same-maker CPU with
    fewer flags works. Only a `host` CPU; a named model is already machine independent."""
    out = list(tokens)
    for i, t in enumerate(out[:-1]):
        if t == "-cpu" and (out[i + 1] == "host" or out[i + 1].startswith("host,")):
            have = set(out[i + 1].split(","))
            out[i + 1] += "".join(f",-{f}" for f in (mask or []) if re.fullmatch(r"[a-z0-9.\-]{1,24}", str(f)) and f"-{f}" not in have)
    return out


def node_name(i):
    """Name of the block node of the i-th entry of the device's disk list: the sync talks to it over QMP."""
    return f"nd{int(i)}"


def sync_disks(e):
    """[(disk file, node name)] of the disks whose overlay is synced to the master (cdroms are read-only images)."""
    return [(d["file"], node_name(i)) for i, d in enumerate(((e.get("qemu") or {}).get("disks")) or []) if not d.get("cdrom")]


def qmp_socket(workdir):
    return os.path.join(workdir, "qmp.sock")


def smm_off(tokens):
    """The options with `smm=off` on an x86 KVM machine that does not ask for anything else. The BIOS then reads the disk
    without going through system-management mode, which KVM has to emulate: a vIOS-L2 was ready 0.2 s sooner on server-1
    (10.53 -> 10.32 s) and 0.3 s on member-mac; GNS3 starts its devices this way too. Left alone: a machine that already
    says what it wants, one without KVM, and one with UEFI firmware (secure boot needs that mode). A device started
    without it moves live onto one with it and back (reports/engine-gate/raw-item5/live-move-across-qemu-lines-member-mac.txt)."""
    out, text = list(tokens), " ".join(tokens).lower()
    if any(w in text for w in ("pflash", "ovmf", "edk2", "smm=")) or not ("accel=kvm" in text or "-enable-kvm" in text):
        return out
    for i, t in enumerate(out):
        if t in ("-machine", "-M") and i + 1 < len(out):
            out[i + 1] += ",smm=off"
            return out
    return out


def qemu_command(e, drive_paths, workdir=None, resolve=None, incoming=False, serial=None, day0_disk=None, drivers=None, romsize=None,
                 named=False):
    """Argv of one QEMU device. `drive_paths` = {disk file: path QEMU opens (overlay, or the image itself for a cdrom)}.
    With a `workdir` it also opens a QMP socket there (the disk sync) and names every disk's block node.
    With `resolve` (name -> concrete machine type) the machine type is pinned (x86 only); `incoming` waits for a live
    migration (`-incoming defer`: the stream is started later over QMP, so the TLS settings can be set first).
    `day0_disk` = (path, "iso"|"vfat", bus or None): the device's config disk at its first boot, read-only (step 7) but for a
    vfat one on IDE, which QEMU has no read-only form of.
    `drivers` = the Windows driver ISO fetched from the master, for a family that asks for its driver disk (L6g).
    `named`: every disk's block node is named without a `workdir` too (a part of a device of several VMs, whose QMP
    socket its caller adds: its disks are copied to the master as the control part's are, audit 12-08 M42)."""
    named = named or bool(workdir)
    if e.get("multivm"):                                 # a device of several VMs: this line is its control part's (brief L6d)
        import l6d_multirun
        e = l6d_multirun.control_entry(e)
    q = e["qemu"]
    if not ARCH_OK.match(q.get("arch") or ""):
        raise LaunchError(f"bad qemu architecture: {q.get('arch')!r}")
    nic = NIC_ALIAS.get(q.get("nic") or "e1000", q.get("nic") or "e1000")
    if not NIC_OK.match(nic):
        raise LaunchError(f"bad network card model: {nic!r}")
    opts = settle_files(sanitize_options(q.get("options")), q["disks"])
    if resolve and q["arch"] in ("x86_64", "i386"):
        opts, _ = pin_machine(opts, resolve)
    if q["arch"] in ("x86_64", "i386"):
        opts = smm_off(opts)
    opts = mask_cpu(opts, q.get("cpu_mask"))
    try:                                                 # a template's firmware names (OVMF_CODE.fd, the driver floppy) -> this machine's
        local = None if drivers or "virtio-win" not in " ".join(opts) else l6g_firmware.driver_iso()    # a distro package's copy
        fw = uefi_store_fits(opts, q["arch"], workdir)
        opts, fw_extra, _ = l6g_firmware.rewrite(opts, q["arch"], workdir, fw=fw, drivers=drivers or local)
    except l6g_firmware.Missing as err:
        raise LaunchError(str(err))
    cmd = [twinaxqemu.bin(f"qemu-system-{qemu_arch(q['arch'])}"), "-name", "guest=" + str(e["name"]).replace(",", ",,"), "-m", str(e["ram"]), "-smp", smp_value(e["cpu"], q.get("options")), *opts,
           "-display", "none", "-monitor", "none", *(serial or ["-serial", f"telnet:0.0.0.0:{e['console_port']},server,nowait"]),
           *further_serials(q.get("options"))]
    if UUID_OK.match(str(e.get("uuid") or "")):
        cmd += ["-uuid", e["uuid"]]                      # the node's own identity (MAC base of vIOS and others), as on the master
    if q.get("smbios"):                                  # SR OS reads its card line from SMBIOS (Nokia's vSIM rule, brief L6d)
        import l6d_multirun
        cmd += l6d_multirun.smbios_args(q)
    if workdir:
        cmd += ["-qmp", f"unix:{qmp_socket(workdir)},server=on,wait=off", *syncmod.copy_qmp_args(qmp_socket(workdir))]
    if incoming:
        cmd += ["-incoming", "defer"]
    threaded = []                                        # virtio disks, served by a thread of their own (DISK_THREAD)
    first = next((i for i, d in enumerate(q["disks"]) if not d.get("cdrom") and d.get("if") != "options"), None)
    # a config disk is never the one a BIOS boots from: the image's first disk is named first where its device line is ours
    # (a threaded virtio disk); in every case the config disk comes last and its boot sector hands over at once (int 18h)
    boot = ",bootindex=0" if day0_disk and first is not None else ""
    for i, d in enumerate(q["disks"]):
        path = drive_paths[d["file"]]
        if d.get("if") == "kernel":                      # the image's own kernel, passed as -kernel (M118)
            cmd += ["-kernel", path]
        elif d.get("if") == "options":                   # a file the family's options open by name: pointed at its overlay
            pat = re.compile(r'(^|,)file="?' + re.escape(d["file"]) + r'"?(?=,|$)')
            at = next((j for j, w in enumerate(cmd) if pat.search(w)), None)
            if at is not None:
                cmd[at] = pat.sub(lambda m: f"{m.group(1)}file={path}", cmd[at], count=1) + (f",node-name={node_name(i)}" if named else "")
        elif d.get("cdrom"):
            cmd += ["-drive", f"file={path},if=ide,index={2 + int(d['index'])},media=cdrom,readonly=on"]
        elif DISK_THREAD and d["if"] == "virtio":
            cmd += ["-drive", f"file={path},if=none,id=twinaxd{i},media=disk,format=qcow2" + (f",node-name={node_name(i)}" if named else "")]
            threaded.append(i)
        elif d["if"] in CONTROLLERS or d["if"] == "scsi":       # "scsi": what a server from before the table sent
            card, disk = CONTROLLERS[BUS_ALIAS.get(d["if"], d["if"])]
            if card not in cmd:                                  # the controller once, its disks on it by their letter
                cmd += ["-device", card]
            cmd += ["-drive", f"file={path},if=none,id=twinaxd{i},media=disk,format=qcow2" + (f",node-name={node_name(i)}" if named else ""),
                    "-device", disk.format(i=i, n=int(d["index"])) + (boot if i == first else "")]
        elif d["if"] in ("virtio", "ide"):
            cmd += ["-drive", f"file={path},if={d['if']},index={int(d['index'])},media=disk,format=qcow2" + (f",node-name={node_name(i)}" if named else "")]
        else:
            raise LaunchError(f"its disk {d['file']} is on a bus this agent does not know ({d['if']!r}): update this machine's agent")
    for p in e["ports"]:
        i = int(p["iface"])
        cmd += ["-netdev", f"tap,id=nt{i},ifname={netmod.port_tap(e, i)},script=no,downscript=no",
                "-device", f"{nic},netdev=nt{i},mac={p['mac']}" + (f",romsize={int(romsize)}" if romsize else "")]
    if not e["ports"]:                                   # no port: QEMU's own user-mode card, which reaches this host's
        cmd += ["-nic", "none"]                          # network, never (audit 12-13, D1-14)
    if threaded:
        # AFTER the network cards, in the order the disks are given: that is where `-drive if=virtio` puts them, so the guest
        # sees every card and every disk at the address it always had (checked with `info pci`, QEMU 10.2.4, 2026-11-27)
        cmd += ["-object", "iothread,id=twinaxio"]
        for i in threaded:
            cmd += ["-device", f"virtio-blk-pci,drive=twinaxd{i},iothread=twinaxio" + (boot if i == first else "")]
    if day0_disk:                                        # last of all (after the threaded disks): every disk and card of the
        path, fmt, bus = day0_disk                       # image keeps its PCI address; the config disk takes the next one
        bus = bus or ("ide" if fmt == "iso" else "virtio")
        ro = "" if bus == "ide" and fmt != "iso" else ",readonly=on"      # an IDE hard disk cannot be read-only: QEMU would not start
        cmd += ["-drive", f"file={path},if=none,id=twinaxday0,format=raw{ro}" + (",media=cdrom" if fmt == "iso" and bus == "ide" else ""),
                "-device", {"ide": "ide-cd" if fmt == "iso" else "ide-hd", "virtio": "virtio-blk-pci"}[bus] + ",drive=twinaxday0"]
    return cmd + fw_extra                                # the driver CD last of all: every disk and card keeps its address


# A virtio disk is served by a thread of its own instead of QEMU's main loop, which also carries the console, the timers
# and every network card. Same device at the same address for the guest; only who does the work changes. A vIOS-L2 was
# ready 1.5 s sooner on member-mac (13.25 s -> 11.78 s, reports/engine-gate/raw-item5/vios-disk-options-member-mac.txt).
DISK_THREAD = True
UNIT_FIRST = True             # a QEMU device's or a container's unit is started before its interfaces are made (see _launch)
# How a QEMU device and its taps are kept apart at the start (bug F1, 2026-11-27: with the unit started first and the taps
# made right after, QEMU's own claim on a tap could land while `ip tuntap add` held it: "could not configure /dev/net/tun:
# Device or resource busy", the device dead 40 ms after its launch, 3 pairs of 7 and every lab of 12). Each of the three
# leaves no moment in which both can claim the same tap:
#   gate: the unit is started first and waits for one word, the taps are made, the word is said (as containers and IOL)
#   wire: the taps are made first, then the unit (the service manager is slow right after new interfaces appear)
#   own:  the unit is started first, QEMU makes its taps itself, they are put on their networks once they are there
QEMU_STARTS = ("gate", "wire", "own")
QEMU_START = os.environ.get("TWINAX_QEMU_START") if os.environ.get("TWINAX_QEMU_START") in QEMU_STARTS else "gate"
OWN_TAPS_S = 3.0              # "own": how long QEMU has to make its taps before the start is called failed
GO_WAIT_S = 20                # how long a container's runtime waits in its unit for the word that its interfaces are in place
TAG = "twinax-agent"            # marks the recorder attachments this launcher made


WAKE_FREE = 64 << 20         # a guest held by a full disk runs on from this much room (it writes a few clusters at a time)
PRIVATE_PORTS = (20000, 32767)       # below every console port and below what the kernel hands out to connections


def _any_free_port():
    """A TCP port nothing uses right now and that no device's console is given later (the kernel's own choice can be one
    of those). A fixed private port was unusable for a minute after a device died with the recorder connected (the dead
    side's connection lingers on it)."""
    import random
    with _GIVEN_LOCK:                                    # two starts at once never get the same one (Ubuntu test master 12-06:
        now = time.monotonic()                           # PC1 and PC2 started together, both got one port, PC1 never came up)
        for k in [k for k, t in _GIVEN.items() if now - t > GIVEN_HOLD_S]:
            del _GIVEN[k]
        for port in random.sample(range(PRIVATE_PORTS[0], PRIVATE_PORTS[1] + 1), 64) + [0]:
            if port in _GIVEN:
                continue
            s = socket.socket()
            try:
                s.bind(("127.0.0.1", port))
                got = s.getsockname()[1]
                _GIVEN[got] = now                        # held until its device has had time to bind it
                return got
            except OSError:
                continue
            finally:
                s.close()


_GIVEN, _GIVEN_LOCK, GIVEN_HOLD_S = {}, threading.Lock(), 60


def native_units():
    """This machine's native reader of the running device units (twinax-units), or None."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", os.uname().machine, "twinax-units")
    return p if os.access(p, os.X_OK) else None


NATIVE_UNITS_FROM = 12        # below this many devices the in-process reading won on every machine measured (server-1, member-mac,
                              # a desktop: reports/engine-gate/raw-step5a/units-bench-*.txt); from there each machine times both
LOOK_SAMPLES = 16             # timed looks of each way remembered
LOOK_RECHECK = 64             # every this many looks the way not in use is timed once more (loads and device counts change)


def _look_tail(costs):
    """The worst of the remembered looks: of 16 looks the p99 is the worst one, and the tail is the metric (review of 5a,
    item 12: the second worst was neither)."""
    return max(costs)


def native_cgroup_units(binary, slice_dir, run):
    """cgroup_units, read by the native helper. Raises OSError when it cannot look."""
    rc, out = run([binary, slice_dir])
    if rc != 0:
        raise OSError(out.strip()[-200:] or f"twinax-units exit {rc}")
    found = {}
    for line in out.splitlines():
        f = line.split()
        if len(f) != 5:
            continue
        kv = {"since": float(f[4])}
        if f[2] != "-":
            kv["MemoryCurrent"] = f[2]
        if f[3] != "-":
            kv["CPUUsageNSec"] = str(int(f[3]) * 1000)
        found[(f[0], int(f[1]))] = kv
    return found


def _rec_said(v):
    """(connected, viewers, bytes) as the recorder listed a console -> a few words for the journal."""
    connected, viewers, size = v
    return (f"{'still connected' if connected else 'closed from the device side'}, {viewers or 0} viewer(s), "
            f"{size if size is not None else '?'} bytes this boot")


def native_iol():
    """This machine's native IOL runner (twinax-iol: the device's Ethernet frames; its console goes straight to the recorder),
    or None."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", os.uname().machine, "twinax-iol")
    return p if os.access(p, os.X_OK) else None


_WAKES = {}                   # (runner path, mtime) -> whether it takes --wake


def runner_wakes(runner):
    """Whether this IOL runner takes `--wake`. An older one stops at an option it does not know, and no IOL would start on
    a machine whose binary was not shipped with this file (review 1, item 2): asked once per binary, by its usage line."""
    try:
        key = (runner, os.stat(runner).st_mtime_ns)
    except OSError:
        return False
    if key not in _WAKES:
        try:
            r = subprocess.run([runner, "run"], capture_output=True, timeout=2)
            _WAKES[key] = b"--wake" in (r.stderr or b"") + (r.stdout or b"")
        except (OSError, subprocess.SubprocessError):
            _WAKES[key] = False
    return _WAKES[key]


IOL_BRIDGE = 1023             # the number our side of every IOL port carries (clusterspec.IOL_BRIDGE)


def iol_command(e, image, runner, wake=None, extra=()):
    """Argv of one IOL device under twinax's runner: twinax-iol carries each Ethernet port to its tap and starts the IOL image
    with the device's own arguments (groups of four Ethernet and serial ports, RAM and NVRAM sizes, its number). The
    device keeps the standard streams it is given: the recorder's connection (console_plan, `--stdio`). `wake` = the
    socket where the recorder asks the runner to wake the device when a typed key got no answer (console_plan)."""
    io = e["iol"]
    app = int(io["app_id"])
    if not 1 <= app < IOL_BRIDGE:
        raise LaunchError(f"bad IOL device number: {app}")
    cmd = [runner, "run", "--id", str(app), "--bridge", str(IOL_BRIDGE)]
    for p in e["ports"]:
        i = int(p["iface"])
        cmd += ["--port", f"{i % 16}/{i // 16}={netmod.port_tap(e, i)}"]
    if wake:
        cmd += ["--wake", wake]
    cmd += ["--", image, "-e", str(int(io.get("ethernet") or 0)), "-s", str(int(io.get("serial") or 0)),
            "-n", str(int(io.get("nvram") or 1024)), "-q", "-m", str(int(e.get("ram") or 256)), *extra, str(app)]
    return serial_front(io.get("links")) + cmd


def iol_day0(wd, e, argv, first):
    """An IOL device's day-0 arguments -> the ones it is started with. Its startup config (`-c FILE`) goes into its NVRAM
    file, where IOS reads it, at its first boot or while it has saved none of its own; `-c` itself is never passed on: given
    that way IOS ran the config yet found its NVRAM empty and asked its setup dialog at every start (move-in proof 12-10).
    The NVRAM's digest is recorded in .day0-pending before it is written: a start that fails after it is still a first boot
    (first_boot), and the next one writes it again from the lab's config (IOL review, item 4)."""
    import iolnvram
    out, i = [], 0
    while i < len(argv):
        if argv[i] == "-c" and i + 1 < len(argv):
            name = "nvram_%05d" % int(e["iol"]["app_id"])
            nv = os.path.join(wd, name)
            if first or not _saved_nvram(wd, name):          # a saved NVRAM (its own, or one moved in) always wins
                with open(argv[i + 1], "rb") as f:
                    body = iolnvram.nvram_write(f.read(), int(e["iol"].get("nvram") or 1024))
                p = _pending(wd)
                _write_text(os.path.join(wd, DAY0_PENDING), json.dumps({**p, "own": {**(p.get("own") or {}), name: _digest(body)}}))
                _write_text(nv, body)
            i += 2
            continue
        out.append(argv[i])
        i += 1
    return out


SERIAL_FRONT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "iolfds.py")


def serial_front(links):
    """What goes in front of the runner for a device with serial links (iolfds.py: it opens each link's socket in the
    device's unit and hands it to the runner as that port); nothing for a device without one. A link is the master's word
    (clusterspec.serial_links): its interface, this end's loopback address and port, the other end's."""
    out = []
    for l in links or []:
        try:
            i, (lip, lport), (rip, rport) = int(l["iface"]), l["local"], l["remote"]
            ips = [str(ipaddress.ip_address(str(x))) for x in (lip, rip)]
            if not (all(x.startswith("127.") for x in ips) and all(0 < int(x) < 65536 for x in (lport, rport)) and 0 <= i <= 255):
                raise ValueError("a serial link's ends are loopback addresses of this machine")
        except (KeyError, TypeError, ValueError) as err:
            raise LaunchError(f"bad serial link in the device's description: {err}")
        out += ["--udp", f"{i % 16}/{i // 16}={ips[0]}:{int(lport)}:{ips[1]}:{int(rport)}"]
    return [sys.executable, SERIAL_FRONT, *out, "--"] if out else []


DAY0_DONE, DAY0_PENDING = ".day0-done", ".day0-pending"     # in the device's folder: its day-0 files were given (and how)
DAY0_IMG, DAY0_FILES = "day0.img", "day0"                    # its config disk, and the folder of its day-0 files (IOL)


def first_boot(wd, e):
    """Is this start the device's first boot here? Its folder holds nothing yet (no disk of its own), or only a start that
    was given its day-0 files and never got going. A live move's target and a Move with a synced disk are never first."""
    if e.get("incoming") or e.get("seed"):
        return False
    try:
        names = os.listdir(wd)
    except OSError:
        return True
    if not names:
        return True
    if DAY0_DONE in names:
        # its files recorded as put in, the writes not finished (a write failed, the agent stopped mid-way): it never
        # started, so they are given again (review 3 of the merge, item 3); else it booted with them, or will
        try:
            with open(os.path.join(wd, DAY0_DONE)) as f:
                return json.load(f).get("put") is False
        except (OSError, ValueError, AttributeError):
            return False
    if DAY0_PENDING not in names:
        return False
    # a start that was given its files and never got going: still a first boot only while the device has nothing of its
    # own (no saved NVRAM, nothing in a container's layer); never over what it changed (review 1, item 10). A Dynamips
    # router's NVRAM is made by the start itself, before it boots: the files given are put in again (the same ones)
    if any(_saved_nvram(wd, n) for n in names):
        return False
    try:
        return not os.listdir(os.path.join(wd, "upper"))
    except OSError:
        return True


def _inside(root, rel):
    """root/rel for a path inside a device's own files, never through a link (an image's link could point outside it)."""
    parts = [p for p in str(rel).replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError(f"bad day-0 path: {rel!r}")
    if os.path.islink(root):
        raise ValueError(f"the day-0 folder {root} is a link")
    os.makedirs(root, exist_ok=True)
    cur = root
    for p in parts[:-1]:
        cur = os.path.join(cur, p)
        if os.path.islink(cur):
            raise ValueError(f"the day-0 path {rel} goes through a link in the device's files")
        os.makedirs(cur, exist_ok=True)
    dest = os.path.join(cur, parts[-1])
    if os.path.islink(dest):
        raise ValueError(f"the day-0 file {rel} is a link in the device's files")
    return dest


def _write_text(path, text):
    # the temp name is hidden (a leftover `nvram_*.day0-...` read as a saved NVRAM) and removed on failure; synced before the
    # rename: a new file cut by a power loss is empty, and an empty NVRAM was never given its config again (IOL review, 1-2)
    d, b = os.path.split(path)
    tmp = os.path.join(d, f".{b}.day0-{os.getpid()}")
    try:
        with open(tmp, "wb") as f:
            f.write(text if isinstance(text, bytes) else str(text).encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _synced(path):
    """The file's bytes are on the disk, not only in memory."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _body(f):
    """A day-0 file's bytes exactly: base64 where the lab keeps bytes that are not text, else its text in UTF-8."""
    import base64
    return base64.b64decode(f["b64"]) if f.get("b64") else str(f.get("text") or "").encode("utf-8")


OWN_FILE_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*\.(vpc|cfg|conf|txt)$")    # a start file a device reads from its own folder


# A container's network lines: `ip [-4|-6] OBJECT ACTION ...` where every word is one this table names for that object and
# action (an allow-list): a keyword and its value, a flag, the one value the action takes without a keyword, a type that
# names the grammar of the rest of the line (`type vxlan id 42 ...`), or a word that starts it (`peer`, `nexthop`). Every
# value is checked by its kind, and anything else refuses the whole line. Words that reach another namespace, a program, a
# file or an eBPF object (_NN_NEVER) are refused anywhere in a line, even as a value. The master holds the same rule
# (cfgrunner.netns_words). Each line runs
# inside the container's own network namespace, so every interface name it gives is one of the container's. The words run
# are rebuilt with each value behind its keyword, so `ip` never reads a value as a keyword.
_NN_NEVER = r"netns|netnsid|link-netns.*|xdp.*|obj|object|pinned|encap|bpf|exec|batch|-.+"
_NN_VALUE = {
    "if": r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}", "label": r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,14}", "num": r"[0-9]{1,10}",
    "mac": r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}", "lft": r"[0-9]{1,10}|forever", "scope": r"global|link|host|site|universe|nowhere|[0-9]{1,3}",
    "table": r"main|local|default|[0-9]{1,10}", "proto": r"static|kernel|boot|dhcp|ra|redirect|[0-9]{1,3}",
    "nud": r"permanent|noarp|reachable|stale|none|delay|probe|failed", "mark": r"[0-9]{1,10}|0x[0-9A-Fa-f]{1,8}(/0x[0-9A-Fa-f]{1,8})?",
    "vlanid": r"[0-9]{1,4}", "vlanproto": r"802\.1Q|802\.1ad", "vni": r"[0-9]{1,8}", "port": r"[0-9]{1,5}", "weight": r"[0-9]{1,3}",
    "ttl": r"[0-9]{1,3}|inherit", "key": r"[0-9]{1,10}|[0-9]{1,3}(\.[0-9]{1,3}){3}", "onoff": r"on|off", "state": r"[0-4]",
    "tunmode": r"gre|ipip|sit|vti", "macvmode": r"private|vepa|bridge|passthru|source", "ipvmode": r"l2|l3|l3s",
    "bondmode": r"balance-rr|active-backup|balance-xor|broadcast|802\.3ad|balance-tlb|balance-alb|[0-6]",
}
_NN_RANGE = {"vlanid": (1, 4094), "vni": (0, 16777215), "port": (1, 65535), "weight": (1, 256), "ttl": (0, 255)}
_NN_ADDR = {"dev": "if", "local": "prefix", "peer": "prefix", "broadcast": "brd", "brd": "brd", "label": "label", "scope": "scope",
            "valid_lft": "lft", "preferred_lft": "lft", "metric": "num"}
_NN_ROUTE = {"to": "net", "via": "addr", "dev": "if", "oif": "if", "src": "addr", "metric": "num", "preference": "num", "priority": "num",
             "table": "table", "proto": "proto", "protocol": "proto", "scope": "scope", "mtu": "num", "advmss": "num"}
_NN_NEXTHOP = {"keys": {"via": "addr", "dev": "if", "weight": "weight"}, "flags": ["onlink"], "repeat": "nexthop"}   # one path of a multipath route
_NN_NEIGH = {"to": "addr", "lladdr": "mac", "dev": "if", "nud": "nud"}
_NN_RULE = {"from": "netall", "to": "netall", "table": "table", "lookup": "table", "priority": "num", "pref": "num", "preference": "num",
            "iif": "if", "oif": "if", "fwmark": "mark"}
_NN_TUNNEL = {"keys": {"remote": "addr", "local": "addr", "ttl": "ttl", "key": "key"}}
_NN_KINDS = {       # `ip link add ... type KIND`: what each kind of link takes after its type
    "bridge": {}, "dummy": {}, "vlan": {"keys": {"id": "vlanid", "protocol": "vlanproto"}},
    "vxlan": {"keys": {"id": "vni", "remote": "addr", "local": "addr", "group": "addr", "dstport": "port", "dev": "if"}},
    "gre": _NN_TUNNEL, "gretap": _NN_TUNNEL, "ip6gre": _NN_TUNNEL, "ipip": _NN_TUNNEL, "sit": _NN_TUNNEL,
    "veth": {"then": {"peer": {"keys": {"name": "if"}}}}, "macvlan": {"keys": {"mode": "macvmode"}}, "ipvlan": {"keys": {"mode": "ipvmode"}},
    "bond": {"keys": {"mode": "bondmode"}},
}
_NN_SLAVE = {"keys": {"cost": "num", "priority": "num", "state": "state", "hairpin": "onoff", "guard": "onoff", "learning": "onoff",
                      "flood": "onoff", "mcast_flood": "onoff", "root_block": "onoff"}}
NETNS_ALLOW = {     # object -> (the shortest start of it `ip` takes, {action: grammar})
    "address": (1, {**{a: {"keys": _NN_ADDR, "flags": ["noprefixroute", "nodad"] if a == "add" else [], "bare": "local"} for a in ("add", "del", "delete")},
                    "flush": {"keys": {"dev": "if", "scope": "scope", "label": "label", "to": "prefix"},
                              "flags": ["primary", "secondary", "permanent", "dynamic"], "bare": "dev"}}),
    "route": (1, {a: {"keys": _NN_ROUTE, "flags": ["onlink"], "bare": "to", **({"then": {"nexthop": _NN_NEXTHOP}} if a in ("add", "replace") else {})}
                  for a in ("add", "del", "delete", "replace")}),
    "rule": (2, {a: {"keys": _NN_RULE, "flags": ["not", "prohibit", "blackhole", "unreachable"]} for a in ("add", "del", "delete")}),
    "neighbor": (1, {a: {"keys": _NN_NEIGH, "flags": ["router"], "bare": "to"} for a in ("add", "del", "delete", "replace")}),
    "neighbour": (6, {a: {"keys": _NN_NEIGH, "flags": ["router"], "bare": "to"} for a in ("add", "del", "delete", "replace")}),
    "link": (1, {"set": {"keys": {"dev": "if", "mtu": "num", "address": "mac", "name": "if", "master": "if"}, "flags": ["up", "down", "nomaster"],
                         "bare": "dev", "type": {"bridge_slave": _NN_SLAVE}},
                 "add": {"keys": {"name": "if", "link": "if", "mtu": "num", "address": "mac"}, "bare": "name", "type": _NN_KINDS},
                 "del": {"keys": {"dev": "if"}, "bare": "dev"}, "delete": {"keys": {"dev": "if"}, "bare": "dev"}}),
    "tunnel": (2, {a: {"keys": {"name": "if", "mode": "tunmode", **_NN_TUNNEL["keys"]}, "bare": "name"} for a in ("add", "del", "change")}),
    "maddress": (1, {a: {"keys": {"address": "mac", "dev": "if"}, "bare": "address"} for a in ("add", "del", "delete")}),
}


def _nn_value(kind, word):
    import ipaddress
    if kind in _NN_VALUE:
        if re.fullmatch(_NN_VALUE[kind], word) is None:
            return False
        lo, hi = _NN_RANGE.get(kind, (None, None))
        return lo is None or not word.isdigit() or lo <= int(word) <= hi
    if kind == "brd" and word in ("+", "-"):
        return True
    if kind in ("net", "netall") and word == ("default" if kind == "net" else "all"):
        return True
    if not re.fullmatch(r"[0-9A-Fa-f:.]{2,45}(/[0-9]{1,3})?", word):
        return False                                           # no zone, no name: an address of the container's own network
    try:
        if kind in ("addr", "brd"):
            ipaddress.ip_address(word)
        elif kind == "prefix":
            ipaddress.ip_interface(word)
        else:
            ipaddress.ip_network(word, strict=False)
        return True
    except ValueError:
        return False


def _nn_parse(args, g, out):
    """The words after `ip OBJECT ACTION` by grammar `g`, rebuilt into `out` -> False at the first word it does not name."""
    keys, flags, bare, seen, i = g.get("keys") or {}, g.get("flags") or [], g.get("bare"), set(), 0
    while i < len(args):
        w = args[i]
        if w in (g.get("then") or {}):                         # the rest of the line is that word's (`peer ...`, `nexthop ...`)
            out.append(w)
            return _nn_parse(args[i + 1:], g["then"][w], out)
        if w == g.get("repeat"):                               # one more of the same (a multipath route's next path)
            out.append(w)
            seen, i = set(), i + 1
            continue
        if w == "type" and g.get("type") and "type" not in seen:   # the rest of the line is that type's
            kind = args[i + 1] if i + 1 < len(args) else None
            if kind not in g["type"]:
                return False
            out += ["type", kind]
            return _nn_parse(args[i + 2:], g["type"][kind], out)
        if w in flags and w not in seen:
            out.append(w)
            seen.add(w)
            i += 1
            continue
        key = w if w in keys else bare                         # a bare value is the action's own (`eth0` of `link set eth0 up`)
        if key is None or key in seen:
            return False
        val = (args[i + 1] if i + 1 < len(args) else None) if key == w else w
        if val is None or not _nn_value(keys[key], val):
            return False
        out += [key, val]
        seen.add(key)
        i += 2 if key == w else 1
    return True


def netns_line_ok(line):
    """A container's saved network line -> the words `ip` is given (each value behind its keyword), or None for a line
    twinax does not run (NETNS_ALLOW). The lab's text is typed by a lab's user; what runs here runs as this machine's root."""
    import shlex
    if len(str(line)) > 400 or "\0" in str(line):
        return None
    try:
        words = shlex.split(str(line))
    except ValueError:
        return None
    if len(words) < 3 or words[0] != "ip":
        return None
    fam = words[1:2] if words[1] in ("-4", "-6") else []
    rest = words[1 + len(fam):]
    if any(re.fullmatch(_NN_NEVER, w) for w in rest):
        return None
    obj = next((o for o, (least, _) in NETNS_ALLOW.items() if len(rest[0]) >= least and o.startswith(rest[0])), None) if rest else None
    if obj is None or len(rest) < 2 or rest[1] not in NETNS_ALLOW[obj][1]:
        return None
    out = ["ip", *fam, obj, rest[1]]
    if not _nn_parse(rest[2:], NETNS_ALLOW[obj][1][rest[1]], out) or len(out) <= len(fam) + 3:
        return None
    return out


def _digest(body):
    import hashlib
    return hashlib.sha256(body).hexdigest()


NETNS_RAN = ".netns-ran"            # in a container's folder: {pid} of the run of it its network lines went into


def _netns_ran(wd):
    try:
        with open(os.path.join(wd, NETNS_RAN)) as f:
            return json.load(f).get("pid")
    except (OSError, ValueError, AttributeError):
        return None


def uefi_store_fits(opts, arch, workdir, pick=None):
    """A UEFI device's own variable store (uefi-vars.fd) is kept only when it fits this machine's firmware: one that came
    with a Move from a 2 MB build to a 4 MB one (or the reverse) may not boot at all, where a blank one boots. A store of
    another size is set aside as uefi-vars.fd.before-move-<time> (never deleted), logged, and made again from this
    machine's template (review of B6, item 14). -> the firmware picked (passed on to rewrite), or None."""
    if not workdir or not l6g_firmware.wants(opts)["uefi"]:
        return None
    fw = (pick or l6g_firmware.pick)(arch, l6g_firmware._machine_of(opts), l6g_firmware.wants(opts)["secure"])
    store = os.path.join(workdir, l6g_firmware.VARS_NAME)
    try:
        have, want = l6g_firmware.vars_size(store), l6g_firmware.vars_size(fw["vars"]) if fw else None   # qcow2: its virtual size
    except OSError:
        return fw
    if want is not None and have != want:
        aside = f"{store}.before-move-{time.strftime('%Y%m%d-%H%M%S')}"
        try:
            os.replace(store, aside)
            log.warning("its UEFI variable store (%d bytes) does not fit this machine's firmware (%d bytes): set aside as %s, "
                        "a new one is made", have, want, os.path.basename(aside))
        except OSError as err:
            log.warning("its UEFI variable store does not fit this machine's firmware and could not be set aside: %s", err)
    return fw


def _pending(wd):
    """The record of a first start in progress, or of one that never got going (.day0-pending), or {}."""
    try:
        with open(os.path.join(wd, DAY0_PENDING)) as f:
            rec = json.load(f)
        return rec if isinstance(rec, dict) else {}
    except (OSError, ValueError):
        return {}


def _saved_nvram(wd, name):
    """Is `name` in the device's folder an IOL NVRAM with a config the device saved (or brought on a Move)? Not one only
    day-0 wrote (unchanged since, iol_day0), nor one IOS made with nothing saved in it (a blank header): those are given
    its startup config. One that cannot be read counts as saved: never written over. Dynamips names its own c*_i*_nvram."""
    path = os.path.join(wd, name)
    if not name.startswith("nvram_") or not os.path.lexists(path):
        return False
    import iolnvram
    try:
        with open(path, "rb") as f:
            if not iolnvram.holds_config(f.read(2)):
                return False
    except OSError:
        return True
    return not _own_file(wd, name, path)


def _own_file(wd, rel, dest):
    """Is the file at `dest` one this launcher wrote at a first start that never got going, unchanged since (its digest in
    .day0-pending)? Only such a file is written over; one the device wrote itself (a VPCS's `save`) never is."""
    want = (_pending(wd).get("own") or {}).get(rel)
    if not want or os.path.islink(dest) or not os.path.isfile(dest):
        return False
    try:
        with open(dest, "rb") as f:
            return _digest(f.read()) == want
    except OSError:
        return False


def _netns_of(e, files=None):
    """A container's day-0 network lines (`how: netns`), run in its namespace at every start."""
    if files is None:
        files = [f for f in ((e.get("day0") or {}).get("files") or []) if isinstance(f, dict) and (f.get("text") or f.get("b64") or f.get("empty"))]
    return [l.strip() for f in files if f.get("how") == "netns" and e.get("type") == "docker"
            for l in _body(f).decode("utf-8", "replace").splitlines() if l.strip()]


def _netns_refused_of(e):
    """The container's saved lines its master refused to send (cfgrunner: never run anywhere): named in its note."""
    return [str(l)[:80] for f in ((e.get("day0") or {}).get("files") or []) if isinstance(f, dict) and f.get("how") == "netns"
            and e.get("type") == "docker" for l in (f.get("refused") or [])[:20] if isinstance(l, str)]


def _disk_image(d, e):
    """The name a family's run options give its config disk (config.iso), or None: the launcher attaches the disk itself.
    Never a name that is one of the device's own disks, nor one that leaves its folder."""
    name = d.get("image")
    if not name:
        return None
    own = {str(x.get("file")) for x in ((e.get("qemu") or {}).get("disks") or [])}
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", str(name)) or name in own or name in (DAY0_DONE, DAY0_PENDING, DAY0_FILES):
        raise LaunchError(f"its config disk cannot be named {name!r}: the device has a file of that name")
    return str(name)


def native_console():
    """This machine's native recorder binary, or None. It is also the launcher that hands a device its console socket
    already connected (`exec-with`), so that wiring is used only where the binary exists."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", os.uname().machine, "twinax-console")
    return p if os.access(p, os.X_OK) else None


def console_plan(e, workdir, recorder_up, qemu_version=None, private_port=None, wrap=None):
    """How a device's console is wired. With the recorder: a QEMU device is on a unix socket the recorder listens on and a
    VPCS listens on a private port the recorder dials; in both the recorder serves the console port to any number of
    clients. Without it: exactly today's arguments. `private_port` = the port a recorded VPCS listens on (picked fresh for
    every start). `wrap` = the native recorder's binary: QEMU is then started through it with the socket already connected
    (no first byte can be missed, megabytes may be printed while the recorder is away); without it QEMU dials the socket
    itself and dials again when it is lost.
    -> {"serial": QEMU's serial arguments, "attach": the recorder's attach fields or None, "vpcs_port": the port VPCS
        listens on, "wrap": what goes in front of the device's own command (absent: nothing)}"""
    port = int(e["console_port"])
    if e["type"] == "docker":                            # its console is a terminal the runtime hands to the recorder's socket
        if not (recorder_up and wrap):
            raise LaunchError("a container needs this machine's native console recorder, and it is not running")
        sock = os.path.join(workdir, "console.sock")
        return {"serial": [], "attach": {"upstream": {"listen": sock, "pty": True}, "serve": port, "tag": TAG}, "vpcs_port": port, "sock": sock}
    if e["type"] == "iol":                               # no console port of its own: its standard streams are the recorder's connection
        if not (recorder_up and wrap):
            raise LaunchError("an IOL device needs this machine's native console recorder, and it is not running")
        # IOL sees a key it took while busy only at its next 4 ms tick: a key with no answer within a moment has the
        # recorder ask the runner (twinax-iol --wake) to wake it. In the device's folder, not its own /tmp: both reach it
        sock, wake = os.path.join(workdir, "console.sock"), os.path.join(workdir, "wake.sock")
        return {"serial": [], "attach": {"upstream": {"listen": sock, "wake": wake}, "serve": port, "tag": TAG}, "vpcs_port": port,
                "wrap": [wrap, "exec-with", sock, "--stdio", "--"], "wake": wake}
    if not recorder_up:
        return {"serial": ["-serial", f"telnet:0.0.0.0:{port},server,nowait"], "attach": None, "vpcs_port": port}
    if e["type"] == "qemu":
        sock = os.path.join(workdir, "console.sock")
        if wrap:
            return {"serial": ["-chardev", "socket,id=twinaxser,fd={fd}", "-serial", "chardev:twinaxser"],
                    "attach": {"upstream": {"listen": sock}, "serve": port, "tag": TAG}, "vpcs_port": port, "wrap": [wrap, "exec-with", sock, "--"]}
        v = [int(x) for x in re.findall(r"\d+", str(qemu_version or ""))[:2]] or [0, 0]
        again = "reconnect-ms=500" if (v + [0])[:2] >= [9, 2] else "reconnect=1"       # the option was renamed in QEMU 9.2
        return {"serial": ["-chardev", f"socket,id=twinaxser,path={sock},{again}", "-serial", "chardev:twinaxser"],
                "attach": {"upstream": {"listen": sock}, "serve": port, "tag": TAG}, "vpcs_port": port}
    private = int(private_port or _any_free_port())
    return {"serial": [], "attach": {"upstream": {"connect": ["127.0.0.1", private]}, "serve": port, "tag": TAG}, "vpcs_port": private}


def vpcs_command(e, port=None):
    """The VPCS command line: -i 1 -p <port> -e -d <tap>, plus -m and -N (user, 2026-11-30: same mechanism and results,
    twinax's own code)."""
    if not VPCS_BIN:                                    # never a distribution's vpcs (0.5b2) found on PATH
        raise LaunchError(vpcs_why() or "VPCS cannot run here")
    tap = netmod.port_tap(e, e["ports"][0]["iface"]) if e["ports"] else None
    cmd = [VPCS_BIN, "-m", str(int(e["node"])), "-N", e["name"], "-i", "1", "-p", str(port or e["console_port"])]
    return cmd + (["-e", "-d", tap] if tap else [])


# The unit starts the device through env: systemd itself (init_t on SELinux systems) may not execute qemu, but starting a
# plain program file gives the unit the same unconfined service context the agent itself runs in (Fedora/RHEL policy).
ENTRY = "/usr/bin/env"
HERE = os.path.dirname(os.path.abspath(__file__))
_SD = {}


def append_ok():
    """systemd takes StandardOutput=append: from version 240 (audit M-20: RHEL 8 has 239, Ubuntu 18.04 237: no device
    started there). Read once; unknown = a modern one."""
    if "v" not in _SD:
        try:
            import host
            _SD["v"] = host.systemd_version()
        except Exception:
            _SD["v"] = None
    return _SD["v"] is None or _SD["v"] >= 240


APPEND_SH = 'exec >>"$0" 2>&1; exec /usr/bin/env "$@"'     # an older systemd: the unit's own shell appends to the log
GRACE_S = 5                   # how long a guest that honours the power button gets to shut itself down (engine spec, T6)


def unit_command(e, workdir, inner, env=(), slice_=None):
    """The systemd-run line: a transient unit that survives the agent, limited to what the spec asks for.
    `env` = VAR=value words for the device's environment (IOL: where its libraries are). `slice_` = the lab slice when this
    machine has its memory wall (reserve.py): every device in it, so the sum of the lab can never take the machine."""
    extra, stop = [], "10"
    if e["type"] == "qemu":
        ram = int(e["ram"])
        # RAM plus QEMU's own overhead; one core above the vCPUs for QEMU's own threads (disk, decompression, device models):
        # a limit of exactly the vCPUs throttled those and cost a 1-vCPU device 12 s of a 25 s boot (measured 2026-11-23)
        mem, cpu = ram + max(256, ram // 4), (max(1, int(e["cpu"])) + 1) * 100
        if e.get("multivm"):                           # several VMs in this one unit: the same rule per part, summed (L6d)
            import l6d_multirun
            mem, cpu = l6d_multirun.limits(e)
        if (e.get("engine") or {}).get("graceful"):
            # a guest whose type says it honours the power button is asked first, by the unit itself (every stop of it:
            # ours, one by hand, the machine going down); what is left GRACE_S later is ended as always
            extra = ["-p", f"ExecStop={sys.executable} {os.path.join(HERE, 'qstop.py')} {qmp_socket(workdir)} {GRACE_S}"]
            if e.get("multivm"):                       # every part's button at once
                extra = ["-p", f"ExecStop={l6d_multirun.stop_command(workdir, GRACE_S)}"]
    elif e["type"] == "iol":
        # IOL talks to its ports through sockets in /tmp/netio<uid>/<number>: a /tmp of its own keeps two devices with the
        # same number (two labs) apart, and nothing of it is left on the machine when the unit ends. Not PrivateTmp: that one
        # is a folder of the host's /tmp, and no IOL started while other programs had filled it (soak of 12-27)
        mem, cpu, extra = int(e.get("ram") or 256) + 128, 200, ["-p", "TemporaryFileSystem=/tmp:mode=1777,size=16m"]
    elif e["type"] == "dynamips":
        # the router's RAM, Dynamips' translated code (64 MB) and what it maps of its flash; a router with a wrong idle-PC
        # value never sleeps: one CPU is all it gets, and one more for Dynamips' own threads. The stop goes to the runner
        # only (mixed): it asks Dynamips to end its router, and ends it after dynrun.STOP_S if it has not
        ram = int(e.get("ram") or 256)
        mem, cpu, extra = ram + max(256, ram // 2), 200, ["-p", "KillMode=mixed"]
    elif e["type"] == "docker":
        # the container's own first process is the unit's main process (the runtime creates it and leaves): the stop goes to
        # it; one that does not go (a shell as a container's first process ignores it) is ended with everything else in
        # the unit CTR_STOP_MS later
        mem, cpu = int(e.get("ram") or 256) + 32, max(1, int(e.get("cpu") or 1)) * 100
        # no device of the machine is the container's to open: only the standard pseudo devices and its own terminals
        # (without this, root inside it could make a node for the machine's disk and read it)
        # the runtime creates the container and leaves (ctr.create_argv): the unit's main process is the container's own,
        # read from the file the runtime writes; nothing of the runtime stays in the unit (2.3 MB of its 2.9 before)
        stop, extra = f"{CTR_STOP_MS}ms", ["-p", "Type=forking", "-p", f"PIDFile={ctr.pid_path(unit_name(e['lab'], e['node']))}",
                                           "-p", "KillMode=mixed", "-p", "DevicePolicy=closed", "-p", "DeviceAllow=char-pts rw",
                                           "-p", "DeviceAllow=/dev/ptmx rw", "-p", "DeviceAllow=/dev/tty rw", "-p", "DeviceAllow=/dev/net/tun rw"]
        if (e.get("ctr") or {}).get("init") is True:     # its own init (cEOS's systemd) makes groups under the unit's
            extra += ["-p", "Delegate=yes"]
    else:
        mem, cpu = 256, 100
        if e["type"] in l6f_swnet.ETHERNET:              # a built-in switch's namespace goes with its unit, however it ends:
            extra = ["-p", f"ExecStopPost={l6f_swnet.stop_post(e)}"]   # a stopped switch never forwards another frame
    log = os.path.join(workdir, "wrapper.txt")
    how = e.get("engine") or {}
    # the type's own way, when it names one (devtypes.LIMIT_WAYS); otherwise the wall and the quota, as measured until now
    memory = [f"MemoryHigh={mem}M", f"MemoryMax={2 * mem}M"] if how.get("memory") == "high" else [f"MemoryMax={mem}M"]
    share = [f"CPUWeight={max(1, cpu // 100) * 100}"] if how.get("cpu_share") == "weight" else [f"CPUQuota={cpu}%"]
    limits = [w for p in memory + share for w in ("-p", p)]
    if append_ok():
        out, head = ["-p", f"StandardOutput=append:{log}", "-p", f"StandardError=append:{log}"], [ENTRY]
    else:                                              # same log, appended, never truncated by a second start
        out, head = [], ["/bin/sh", "-c", APPEND_SH, log]
    return ["systemd-run", "--unit", unit_name(e["lab"], e["node"]), "--collect", "--quiet", f"--working-directory={workdir}",
            *([f"--slice={slice_}"] if slice_ else []), *limits, "-p", f"TimeoutStopSec={stop}", *extra,
            *out, "--", *(w.replace("$", "$$") for w in (*head, *env, *inner))]     # systemd reads ${X} and $$ in a unit's words, and
    # `-dri${X}ve` reached QEMU as the -drive vet_options refuses (Duet V-5): every word arrives as it was judged


def _tail(path, n=300):
    try:
        with open(path, errors="replace") as f:
            lines = [l.strip() for l in f.read()[-4000:].splitlines() if l.strip()]
        return lines[-1][-n:] if lines else ""
    except OSError:
        return ""


# systemd's refusals that say a property is not taken by this version: the kept connection is not used again in this run
REFUSED_OFF = {"InvalidArgs", "PropertyReadOnly", "UnknownProperty"}
STATE_TRIES = 3               # unreadable `crun state` answers about an adopted container before it is adopted all the same
ACTIVATING_S = 2.0            # after a broken call: how long a unit said "activating" is asked again before it counts as started


def _seed_mark(path, tag):
    """<path>.seed names the master's copy a disk (or the device's files) was taken from at a Move; None removes it.
    A mark that cannot be written fails the start (LaunchError): without it the next start would set aside what the device
    wrote since and take the older seed again (review round 4, item 4)."""
    mark = path + ".seed"
    if not tag:
        try:
            os.remove(mark)
        except OSError:
            pass
        return
    try:
        with open(mark + ".part", "w") as f:
            f.write(tag)
        os.replace(mark + ".part", mark)
    except OSError as err:
        raise LaunchError(f"could not note which server copy it started from ({err}): its next start would lose what it writes")


def _drop_older_asides(prefix, keep=1):
    """Only the newest set-aside copy is kept: a move loop never fills the disk (review round 4, item 2). Called once the
    copy that replaces them is in place and marked (audit M-37: they were deleted before it was, and a failed seed left
    no recovery copy at all)."""
    import glob
    def stamp(p):
        tail = p.rsplit(".before-move-", 1)[-1]
        return int(tail) if tail.isdigit() else 0
    for old in sorted(glob.glob(glob.escape(prefix) + ".before-move-*"), key=stamp)[:-keep or None]:
        try:
            shutil.rmtree(old) if os.path.isdir(old) and not os.path.islink(old) else os.remove(old)
        except OSError:
            log.warning("an older set-aside copy %s could not be removed", old)


def _tag_of(e, name):
    """Which of the server's copies this entry's seed of `name` is (None: a server that does not say)."""
    return (e.get("seed_of") or {}).get(name) or (((e.get("seed_if_older") or {}).get(name)) or [None])[0]


def _seed_mark_of(path):
    try:
        with open(path + ".seed") as f:
            return f.read().strip() or None
    except OSError:
        return None


SEED_DATE_SLACK_S = 3600     # a file written up to this long before the copy was taken may be what the copy was made of (an
#                              upload takes minutes, clocks differ a little): it is kept


def own_older(e, wd, skew=0.0):
    """The server has a copy of this device and no machine is known to have sent it (`seed_if_older`: {disk: [which copy, when
    it was taken]}): are this machine's own files from before it? They are then another day's: the device ran elsewhere since,
    and starting from them, then sending them, would replace the newer copy (readers 12-15, K3). Judged for the whole device,
    by the last write to any of its files, those with no copy in question included: one disk may go unwritten for weeks, and
    half of an old set beside half of a copy is no device. What was already taken here from that very copy does not count.
    `skew`: how far this machine's clock, which dated its files, is ahead of the server's, which dated the copy (W6).
    Raises OSError when unreadable."""
    copies = e.get("seed_if_older") or {}
    if not copies:
        return False
    written = [os.path.getmtime(p) for p in _own_disks(wd) if not _from_copy(copies, p)]
    plan = syncmod.data_plan(e, wd)
    if plan and not _from_copy(copies, os.path.join(wd, ".data")) and not syncmod.half_taken(wd):
        written.append(syncmod.data_written(*plan))
    written = [t for t in written if t is not None]
    return bool(written) and max(written) < max(float(at or 0) for _, at in copies.values()) + skew - SEED_DATE_SLACK_S


def _own_disks(wd):
    """Every disk file of the device here, those of the other parts of a device of several VMs included."""
    import glob
    import l6d_multirun
    return sorted(p for d in (wd, os.path.join(wd, l6d_multirun.PARTS)) for p in glob.glob(os.path.join(glob.escape(d), "*.qcow2")))


def _from_copy(copies, path):
    """Was `path` (a disk file, or .data for the device's files) taken here from one of these very copies?"""
    mark, stem = _seed_mark_of(path), os.path.basename(path).removesuffix(".qcow2")
    return bool(mark) and any(mark == tag and stem == (".data" if n == syncmod.DATA else os.path.splitext(n)[0]) for n, (tag, _) in copies.items())


def waits_for_copy(e, wd, skew=0.0):
    """A copy of no known machine has the device's files (data.tar), its start has yet to take them, and what is here is
    older, or nothing: a stop pressed meanwhile would send that (an empty copy for none) over the good one."""
    copies = e.get("seed_if_older") or {}
    if syncmod.DATA not in copies or _from_copy(copies, os.path.join(wd, ".data")):
        return False
    try:
        plan = syncmod.data_plan(e, wd)
        return bool(plan) and (syncmod.data_signature(*plan) in (None, syncmod.EMPTY) or own_older(e, wd, skew))
    except OSError:
        return True                                       # not readable now: nothing is sent over the copy on a guess


class Launcher:
    def __init__(self, root, cache, run=_run, net=None, port_free=_port_free, port_open=_port_open, threaded=True, recorder=None, qemu_version=None):
        self.root, self.cache, self.run = root, cache, run
        self.skew = 0.0             # this machine's clock less the server's, as the agent last measured it (own_older)
        # where the running device units are read from: the kernel's table on a machine with the unified tree, else (an
        # older layout, or a test's stand-in for the machine) systemd is asked, as before
        slice_dir = os.path.join(CGROUP, "system.slice")
        self.cgroup = slice_dir if run is _run and os.path.isfile(os.path.join(CGROUP, "cgroup.controllers")) and os.path.isdir(slice_dir) else None
        self.units_bin = native_units() if self.cgroup else None
        # the lab slice a device starts in: asked of the kernel at each start (the wall may be set, or taken back, while this
        # agent runs); a stand-in for the machine has none unless a test gives one
        self.lab_slice = (lambda: reserve.SLICE if reserve.slice_ready() else None) if run is _run else (lambda: None)
        self.born = {}              # (lab8, node) -> wall-clock start of the unit last seen (a death's kernel lines are read from there)
        self.starts = {}            # (lab8, node) -> (its control group's folder time, its oldest process's start after the boot, s) (A23)
        self.disk_wait = {}         # (lab, node) -> why it stands still: this machine's disk is full (wake)
        self.disk_seen = {}         # (lab, node) -> (when, MB its folder holds): read at most once a minute (report)
        self.walls = {}             # (lab8, node) -> (its unit's start, its memory wall in bytes or None): read once per unit life
        # the kernel's OOM lines, read only when its kill counters moved; a stand-in for the machine has no counters
        self.oom_look = reserve.OomLook(run=(lambda c: _run(c, timeout=2)) if run is _run else run,
                                        read=reserve._read if run is _run else (lambda p: None))
        # units are started and stopped over one kept connection to the service manager (sdbus.py): a systemd-run or a
        # systemctl process per start and stop cost 16 to 20 ms more each (work/rows/a-bench/units.py, 2026-11-28).
        # TWINAX_UNITS_VIA=cli keeps the commands. A stand-in for the machine never has one.
        self.bus = (sdbus.Manager() if run is _run and os.geteuid() == 0 and os.path.exists(sdbus.PRIVATE)
                    and os.environ.get("TWINAX_UNITS_VIA") != "cli" else None)
        self._bus_said = False
        self.state_misses = {}      # (lab, node) -> unreadable runtime states in a row (_adopt_created)
        self.native_disk = run is _run   # device disks made and read here (qcow2.py); a stand-in machine's tests see qemu-img
        if run is not _run:                                      # a stand-in for the machine: no unit really waits for its start word
            self._go = lambda gate, wait_s=0.0: True
        self.run_tar = syncmod._tar    # tar for a moved device's own files (IOL, containers); a fake in tests
        self.recorder = recorder    # request -> answer of this machine's console recorder (conrecd.call), or None: no record, today's console
        self.qemu_version = qemu_version
        self.text_owed = set()      # (lab, node) whose console text the recorder was asked to delete and did not answer (_drop_text)
        self.recorded = {}          # (lab, node) -> True for devices whose console goes through the recorder
        self.before_stop = None     # (lab8, node) -> None: the agent syncs the disk one last time before a unit is stopped
        self.before_stops = None    # [(lab8, node)] -> None: at the start of a batch stop, every graceful guest asked to shut down
        self.changed = None         # () -> None: the agent's "look again now" (a start has just launched its device)
        self.seeder = None          # (lab, node, disk, dest path) -> None: fetches the master's synced copy (a Move)
        self.after_stop = None      # (lab8, node) -> None: once a unit has ended, the agent copies what the device kept (IOL, containers)
        # on the real machine the network module runs its own commands (and may then give several to `ip` at once);
        # with a stand-in for the machine every command goes through it, one by one
        self.net = net or (netmod.Net(outside=self.outside_bridge) if run is _run else netmod.Net(lambda cmd: run(cmd)))
        self.port_free, self.port_open, self.threaded = port_free, port_open, threaded
        self.states = {}            # (lab, node) -> {"state", "reason", "launched"}
        self.held = {}              # (lab, node) -> what holds its disk now ("edited", "flattened": l6e_disks), under self.lock
        self.wired = {}             # (lab, node) -> signature of the ports last wired
        self.wire_retry = {}        # (lab, node) -> {sig, at, delay, said}: a wiring that failed, when it is tried again
        self.sw_tell = set()        # FR/ATM switches whose runner may not run by its settings file yet
        self.labs_back = []              # labs that were gone and are listed again (the server's list): see _bring_back
        self.labs_away = []              # labs not listed but never deleted in twinax (their file is missing): see _sweep_labs
        self.master_knows = {"romsize"}   # what the server passes on (its list's "knows"); set by the agent at each list (M55)
        self.sw_said = {}           # (lab, node) -> the fault of its last map write or signal: said once, tried again each pass (M108)
        self.starts_held = None     # () -> True while this agent's update installs: no new start begins (twinax_agent.install_agent)
        self.mtu = {}               # peer -> probed packet size (1600 / 1472 / None), set by the agent
        self.jobs = {}
        self.usage = {}             # (lab8, node) -> {cpu_ns, at, cpu_pct, mem_mb, up_s} from the unit's cgroup accounting
        self.lock = threading.RLock()
        self.plain_lock = threading.Lock()
        self._plain_reserved = {}         # file system -> bytes the copies being made will still write (plain_lock)
        self.rec_seen = None        # devices the recorder says are connected, as of this pass (None: not asked / no recorder)
        self.rec_lost = {}          # (lab, node) -> looks in a row at a running device the recorder has no connection from
        # (lab, node) -> how the recorder held its console at this pass's look (connected, viewers, bytes of this boot): a
        # device that "stopped on its own" says it, so its line tells a console closed from the device's side (its program
        # ended) from one taken from it first (a container's shell ends when its terminal goes: night of 2026-11-29, c9692ef6/19)
        self.rec_view = {}
        self._romsz = {}            # (arch, card) -> ROMSIZE or None (rom_size)
        self._mhelp = {}            # arch -> `-machine help` text (asked once)
        self._fmt = {}              # (base image, mtime, size) -> its format (asked once per file)
        self._unpacking = {}        # unpacked image folder (or an image's .plain) -> the lock of whoever makes it
        self._plain_failed = {}     # image's .plain -> (dev, ino, size, mtime, ctime) of the file its copy last failed for
        # a step that takes minutes (an image's uncompressed copy): no 30 s limit; a test's stand-in as it is
        self.run_long = (lambda c: _run(c, timeout=PLAIN_S)) if run is _run else run
        self.skip_final = set()     # (lab8, node) whose QEMU was handed over live: no last disk sync (its disk is the target's now)
        self.wiped = []             # [(lab, node)] of the wipe list that are done here: reported, and the master then drops them
        # (lab, node) -> the `wipe_first` mark whose old folder was deleted here before the start. Written down
        # (wipe-first.json), so an agent or host restart never deletes the folder a second time under the same mark: the
        # device has started and written to it since (audit 12-08, M45: the marks lived in memory only, and a wipe whose
        # confirmation was lost erased the new device's data at the next boot)
        self.wipe_first = {}
        # an agent that never wrote its marks down (the first run after an update from one that kept them in memory) takes
        # a running unit as done, at its first pass only: that one may have been wiped and started by the agent before it
        self.trust_running = not os.path.exists(os.path.join(root, "wipe-first.json"))
        try:
            with open(os.path.join(root, "wipe-first.json")) as f:
                self.wipe_first = {(str(lab), int(node)): mark for lab, node, mark in json.load(f)}
        except (OSError, ValueError, TypeError):
            pass
        self._wipe_first_saved = self._wipe_first_text()
        self.fresh = {}             # (lab, node) -> the empty disks a start made, until its unit starts (Duet V-24)
        self.steps = {}             # (lab, node) -> (what a start is doing, since when): a start that hangs says where
        self.ready = {}             # (lab, node) -> seconds into its boot at which its console said it is ready (from the recorder)
        self.ready_late = {}        # (lab, node) -> why that time is not a true time to ready (the recorder's `ready_late`)
        self.ready_pattern = {}     # (lab, node) -> True when the recorder holds a readiness line for it (it can say "ready")
        self.frozen = {}            # (lab, node) -> True/False as last applied (the freeze verb); absent = not applied yet in this run
        # how the running units are read is measured on this machine, not assumed: the native reader won from 12 devices on
        # two machines and lost at every count on a third (a busy desktop), so each machine times both ways and uses its faster
        self.look_cost, self.looks, self.look_bucket, self.look_used = {"native": [], "python": []}, 0, None, None
        self.asleep = False         # the master sleeps (freeze): every device stays frozen whatever its own freeze says
        self.legacy = {}            # (lab, node) -> True: it runs on taps of the name before step 6 (nt<node>_<iface>), found at
                                    # its adoption; it keeps them until its next start (a tap QEMU holds cannot be renamed up)
        self.pulled = {}            # (lab, node) -> {iface: down} as last told to the device (QMP set_link); absent = not known
        self.day0 = {}              # (lab, node) -> {result, reason?, files?, boot}: what became of its day-0 files at its last start
        self.net_dev = lambda: open("/proc/net/dev").read()     # every interface's counters in one read (the report)
        try:                                                     # what each port's link applied, across agent restarts
            with open(os.path.join(root, "link-values.json")) as f:
                self.net.link_last = {str(k): v for k, v in json.load(f).items() if isinstance(v, dict)}
        except (OSError, ValueError, AttributeError):
            pass
        # point-to-point cables tap to tap (cable.py): eBPF, the kernel's mirred, or the bridge, by what this machine can do
        self.cables = cablemod.Cables(lambda cmd: self.run(cmd)) if run is _run else None

    def machine_resolver(self, arch):
        """name -> concrete machine type of this QEMU (caps.resolve_machine over its `-machine help`)."""
        import caps
        if arch not in self._mhelp:
            rc, out = self.run([twinaxqemu.bin(f"qemu-system-{arch}"), "-machine", "help"])
            self._mhelp[arch] = out if rc == 0 else ""
        return lambda name: caps.resolve_machine(name, self._mhelp[arch])

    def rom_size(self, arch, nic):
        """ROMSIZE when this QEMU's card `nic` takes a `romsize` (QEMU 6.2 does, 2.4 does not), else None."""
        key = (arch, nic)
        if key not in self._romsz:
            rc, out = self.run([twinaxqemu.bin(f"qemu-system-{arch}"), "-device", f"{nic},help"])
            self._romsz[key] = ROMSIZE if rc == 0 and "romsize=" in out else None
        return self._romsz[key]

    # ---- what systemd says
    def adopt(self):
        """{(lab8, node): ActiveState} for every twinax-<lab8>-<node> unit systemd knows (not twinax-agent itself).
        Also refreshes self.usage (cpu, memory, uptime from the unit's cgroup, via systemd's accounting)."""
        if self.cgroup:
            way, t0 = self._look_way(), time.perf_counter()
            lab = os.path.join(os.path.dirname(self.cgroup), reserve.SLICE)
            units = {}
            for where in [self.cgroup] + ([lab] if os.path.isdir(lab) else []):    # devices of the wall, and any started before it
                got = None
                if way == "native":
                    try:
                        got = native_cgroup_units(self.units_bin, where, self.run)
                    except (OSError, ValueError):
                        got, t0 = None, None                     # a helper that fails takes nothing with it: read here instead
                        self._look_took("native", 1.0)           # and is not chosen again until it is timed once more
                try:
                    if got is None:
                        way, t0 = "python", t0 if way == "python" else time.perf_counter()
                        got = cgroup_units(where)
                except OSError as err:
                    raise CannotLook(f"the table of control groups could not be read: {err}")
                for kv in got.values():
                    kv["walled"] = where == lab
                units.update(got)
            if t0 is not None:
                self._look_took(way, time.perf_counter() - t0)
            found, now, wall = {}, time.monotonic(), time.time()
            for k, kv in units.items():
                cg = os.path.join(lab if kv.get("walled") else self.cgroup, f"twinax-{k[0]}-{k[1]}.service")
                seen, bt = self.starts.get(k), boot_wall()
                if seen is None or seen[0] != kv["since"]:              # a new folder time: a new run, or the same folder rebuilt
                    seen = self.starts[k] = (kv["since"], (oldest_start(cg) or kv["since"]) - bt)    # (A23): its oldest process says
                kv["since"] = bt + seen[1]                              # kept after the boot: a clock step moves it too (review)
                self.born[k] = born = kv["since"]
                kv["ActiveEnterTimestampMonotonic"] = str(int((now - max(0.0, wall - kv.pop("since"))) * 1e6))
                found[k] = "active"
                self._sample(k, kv, now)
                self.usage[k]["walled"] = bool(kv.get("walled"))
                self._mem_wall(k, born, os.path.join(lab if kv.get("walled") else self.cgroup, f"twinax-{k[0]}-{k[1]}.service"),
                               kv.get("MemoryCurrent"))
            for k in [k for k in self.usage if k not in found]:
                del self.usage[k]
                self.walls.pop(k, None)
            for k in [k for k in self.starts if k not in found]:
                del self.starts[k]
            return found
        rc, out = self.run(["systemctl", "show", "--property=Id,ActiveState,MemoryCurrent,MemoryHigh,MemoryMax,CPUUsageNSec,ActiveEnterTimestampMonotonic", "twinax-*"])
        if rc != 0:
            # systemd did not answer (busy, reloading, a timeout). "Could not look" is never "nothing runs": read that way, one
            # failed call marked every device "stopped on its own", the master dropped them, and the next pass stopped them.
            raise CannotLook(out.strip()[-200:] or f"systemctl exit {rc}")
        found, now = {}, time.monotonic()
        for block in out.split("\n\n"):
            kv = dict(l.split("=", 1) for l in block.splitlines() if "=" in l)
            m = UNIT_RE.fullmatch(kv.get("Id", ""))
            if m and kv.get("ActiveState") in ALIVE:
                k = (m.group(1), int(m.group(2)))
                found[k] = kv["ActiveState"]
                self._sample(k, kv, now)
                walls = [int(v) for v in (kv.get("MemoryHigh"), kv.get("MemoryMax")) if str(v or "").isdigit()]
                u = self.usage[k]
                u["mem_max_mb"] = round(min(walls) / 1048576) if walls else None
                mem = u.get("mem_mb")                           # no memory.stat by this way: near the wall the current use
                far = mem is not None and (not walls or mem < memwall.NEAR * u["mem_max_mb"])   # may be page cache: no figure
                u["wall_used_mb"] = mem if far else None        # then (no arc), never a cache-made "95 %" (review round 2)
        for k in [k for k in self.usage if k not in found]:
            del self.usage[k]
        return found

    def _look_way(self):
        """"native" or "python": the way of reading the running units that has the shorter tail on this machine, at about
        this many devices. Both are timed (alternately) at first and after the device count has doubled or halved."""
        if not self.units_bin or len(self.usage) < NATIVE_UNITS_FROM:
            return "python"
        bucket = len(self.usage).bit_length()
        if bucket != self.look_bucket:
            self.look_bucket, self.look_cost = bucket, {"native": [], "python": []}
        self.looks += 1
        nat, py = self.look_cost["native"], self.look_cost["python"]
        if len(nat) < 3 or len(py) < 3:
            return "native" if len(nat) <= len(py) else "python"
        best = "native" if _look_tail(nat) <= _look_tail(py) else "python"
        if best != self.look_used:                               # the journal says which way this machine reads, and why
            log.info("running devices are read %s from now on (%d devices; tail %.2f ms native, %.2f ms in-process)",
                     "by the native helper" if best == "native" else "in-process", len(self.usage), _look_tail(nat) * 1000, _look_tail(py) * 1000)
            self.look_used = best
        if self.looks % LOOK_RECHECK == 0:
            return "python" if best == "native" else "native"
        return best

    def _look_took(self, way, seconds):
        c = self.look_cost[way]
        c.append(seconds)
        del c[:-LOOK_SAMPLES]

    def _alive_or_none(self):
        try:
            return self.adopt()
        except CannotLook:
            return None

    def _mem_wall(self, k, born, cg, current):
        """Its own memory wall (agent/memwall.py: read once per unit life, as it never changes while the unit runs) and its
        working set against it (memory.stat only when near the wall). Effect 6 of the canvas reads both (owner 12-02)."""
        got = self.walls.get(k)
        if not got or got[0] != born:
            got = self.walls[k] = (born, memwall.wall_of(cg))
        wall = got[1]
        try:
            cur = int(current) if current is not None else None
        except ValueError:
            cur = None
        used = memwall.working_set(cg, cur, wall)
        u = self.usage[k]
        u["mem_max_mb"] = round(wall / 1048576) if wall else None
        u["wall_used_mb"] = round(used / 1048576) if used is not None else None

    def _sample(self, k, kv, now):
        def num(name):
            try:
                v = int(kv.get(name, ""))
            except ValueError:
                return None
            return None if v in NO_VALUE else v
        u = self.usage.setdefault(k, {})
        cpu, mem, since = num("CPUUsageNSec"), num("MemoryCurrent"), num("ActiveEnterTimestampMonotonic")
        if cpu is not None:
            u["cpu_total_ns"] = cpu                             # the running total: the ordered start takes its own samples of it
            if "cpu_ns" in u and now - u["at"] >= 1.0:           # % of one core over the time since the last sample
                u["cpu_pct"] = round(max(0.0, 100.0 * (cpu - u["cpu_ns"]) / 1e9 / (now - u["at"])), 1)
            if "cpu_ns" not in u or now - u["at"] >= 1.0:
                u["cpu_ns"], u["at"] = cpu, now
        u["mem_mb"] = None if mem is None else round(mem / 1048576)
        u["up_s"] = since and max(0, int(now - since / 1e6))

    def workdir(self, lab, node):
        return os.path.join(self.root, "labs", lab, str(int(node)))

    def _wipe_first_text(self):
        return json.dumps(sorted([k[0], k[1], v] for k, v in self.wipe_first.items()))

    def _wipe_first_save(self):
        """The marks applied, on disk before any device of this pass starts. -> False when they could not be written."""
        body = self._wipe_first_text()
        if body == self._wipe_first_saved:
            return True
        try:
            os.makedirs(self.root, exist_ok=True)
            _write_text(os.path.join(self.root, "wipe-first.json"), body)
            self._wipe_first_saved = body
            return True
        except OSError as e:
            log.warning("the wipes done before a start could not be written down (%s): asked again at the next pass", e)
            return False

    def _forget(self, k):
        """What was kept of one run of a device: its next start begins with nothing of it."""
        for d in (self.states, self.wired, self.frozen, self.legacy, self.pulled, self.wire_retry, self.sw_said, self.day0):
            d.pop(k, None)
        self.sw_tell.discard(k)

    def _wipe_first(self, want, alive, done, starting=()):
        """A device the master asks to start with a `wipe_first` mark (a wipe of it was still pending here when it was
        started): its old folder is deleted BEFORE its start, once per mark, and confirmed (`done`, then reported). A device
        that already runs, or whose start is under way, was started after that (or by an agent run that did it): confirmed,
        never deleted again. A folder that cannot be deleted fails the start, never boots the old disk. -> the confirmed
        keys whose folder was not deleted in this pass."""
        held = []
        self.wipe_first = {k: v for k, v in self.wipe_first.items() if k in want and want[k].get("wipe_first") == v}
        for k, e in want.items():
            mark = e.get("wipe_first")
            if not mark:
                continue
            if self.wipe_first.get(k) == mark or (self.trust_running and (k[0][:8], k[1]) in alive):
                held.append(k)                                  # done before, and written down: told again
                continue
            # A unit that runs, or a start under way, with no record of this mark is no proof of the wipe: it was told as
            # done, the server cleared the mark, and the old disk and its session lived on (Codex part 3, A16). The unit
            # is stopped (a start under way first ends), and the wipe is done at a later pass, before any new start.
            if k in starting:
                continue
            if (k[0][:8], k[1]) in alive:
                log.info("device %s/%s: a wipe first is asked and its old unit still runs here: stopped, then wiped", k[0][:8], k[1])
                self._stop_units([(k[0][:8], k[1])], sync=False)
                continue
            if not NAME_OK.match(k[0]):
                continue
            wd = self.workdir(*k)
            if ctr.mounted(os.path.join(wd, "rootfs")):          # a container's root is let go of before its folder goes
                ctr.cleanup(wd, ctr.name_of(*k), self.run)
            if os.path.lexists(wd):
                shutil.rmtree(wd, ignore_errors=True)
                log.info("device %s/%s: its old disk here is deleted before its start, the server asked for a wipe first", k[0][:8], k[1])
            if os.path.lexists(wd):
                self.states[k] = {"state": "failed", "reason": WIPE_FIRST_FAILED}
                log.warning("device %s/%s: its old folder could not be deleted: it is not started on its old disk", k[0][:8], k[1])
                continue
            self._forget(k)                                      # a new device: its old run, stopped here, read "stopped on its
            self.wipe_first[k] = mark                            # own" and it was never started (agy A-20)
            done.append(k)
        if self.trust_running:
            self.trust_running = False
            self._wipe_first_saved = None                        # written now, empty or not: from here on only a record counts
        if not self._wipe_first_save():                          # not written down: none of them starts in this pass, so no
            for k in done:                                       # device ever writes to a folder a restart would delete again
                self.states[k] = {"state": "failed", "reason": WIPE_FIRST_FAILED}
                self.wipe_first.pop(k, None)
            del done[:]
        return held

    def _bring_back(self, want):
        """The folder of a lab whose file was away and is back: out of labs-gone, before anything of it starts (Duet's round
        3, A3-01: its devices booted on empty disks). The newest one set aside; a device that has a folder of its own since
        keeps that one. What is left there is renamed, so a later pass never brings back a disk wiped since."""
        gone = os.path.join(self.root, "labs-gone")
        for lab in self.labs_back:
            try:
                got = sorted((n for n in os.listdir(gone) if re.fullmatch(re.escape(lab) + r"-\d{9,}", n)), reverse=True) if NAME_OK.match(lab) else []
                if got:
                    src, dst = os.path.join(gone, got[0]), os.path.join(self.root, "labs", lab)
                    if os.path.lexists(dst):
                        for name in os.listdir(src):
                            if not os.path.lexists(os.path.join(dst, name)):
                                durable.moved(os.path.join(src, name), os.path.join(dst, name))
                    else:
                        durable.moved(src, dst)
                    log.info("lab %s is listed again: its folder set aside in labs-gone is back", lab[:8])
                for n in got:
                    if os.path.lexists(os.path.join(gone, n)):
                        durable.moved(os.path.join(gone, n), os.path.join(gone, f"{lab}-left-{n.rsplit('-', 1)[1]}"))
            except FileNotFoundError:
                pass                                             # nothing was set aside here
            except OSError as e:
                log.warning("lab %s: its folder in labs-gone could not be put back (%s)", lab[:8], e)
                for k in want:
                    if k[0] == lab and not os.path.lexists(self.workdir(*k)) and k not in self.states:
                        self.states[k] = {"state": "failed", "reason": BACK_FAILED}
                continue
            for k in want:
                if k[0] == lab and (self.states.get(k) or {}).get("reason") == BACK_FAILED:
                    del self.states[k]                           # put back at a later pass: the start goes on now

    # ---- the reconcile
    def reconcile(self, devices, wipe=(), labs=None, leaving=False):
        with self.lock:
            # asked before the running units are: a start that ends in between is in one of the two, never in neither
            starting = {k for k, j in self.jobs.items() if j.is_alive()}
            try:
                alive = self.adopt()
            except CannotLook as err:
                log.warning("this pass is skipped, the running devices could not be listed: %s", err)
                return                                           # nothing is started, stopped, failed or swept on a guess
            want = {(e["lab"], int(e["node"])): e for e in devices}
            self.want = want                                     # the report reads each device's ports from it
            self._bring_back(want)
            done = []
            for w in wipe:                                       # a wiped device: its disk and folder go (idempotent)
                k = (w["lab"], int(w["node"]))
                # a start still under way would make its folder again after the wipe was told as done (agy A-21): the next pass
                if k not in want and k not in starting and (k[0][:8], k[1]) not in alive and NAME_OK.match(k[0]):
                    wd = self.workdir(*k)
                    if ctr.mounted(os.path.join(wd, "rootfs")):      # a container's root is let go of before its folder goes
                        ctr.cleanup(wd, ctr.name_of(*k), self.run)
                    if os.path.lexists(wd):
                        shutil.rmtree(wd, ignore_errors=True)
                        log.info("device %s/%s: its disk here is deleted, the server asked for the wipe", k[0][:8], k[1])
                    if not os.path.lexists(wd):
                        done.append(k)
            held = self._wipe_first(want, alive, done, starting)
            self._sync_recorder(alive, want)
            self._drop_text(done)                                # a wiped device's record goes with its disk
            self.wiped = done + held                             # told to the master, which then stops asking: the list never grows
            for k, e in want.items():
                self._one(k, e, (k[0][:8], k[1]) in alive)
            wanted8 = {(l[:8], n) for l, n in want}
            wiped8 = {(w["lab"][:8], int(w["node"])) for w in wipe}
            unwanted = [k8 for k8 in sorted(alive) if k8 not in wanted8]     # units nobody asked for (removed from desired, or leftovers)
            self.skip_final.update(k8 for k8 in unwanted if k8 in wiped8)   # wiped = its data is discarded (a moved device): a last copy would only be stale
            for k8 in unwanted:                                  # never a stop without its line: on 0.6.0 a device stopped here left none
                log.info("device %s/%s: stopping it, the server no longer asks this machine to run it%s", k8[0], k8[1],
                         " (and asked for its disk to be deleted)" if k8 in wiped8 else "")
            self._stop_units(unwanted)
            for k in [k for k in self.states if k not in want]:
                self._forget(k)
            self._cable_pass(want, alive)
            self._save_link_values()
            self._sweep_containers(alive, wanted8)
            # a device still on the taps of the old name keeps them (entry): the sweep takes them once it has started again
            entries = [self.entry(k, e) for k, e in want.items()]
            keep = set().union(*map(netmod.Net.names, entries))
            # a running device not decided yet (its processes could not be read) keeps any tap of the old name it may hold
            keep |= {twinaxnames.legacy_tap(k[1], p["iface"]) for k, e in want.items() if (k[0][:8], k[1]) in alive and k not in self.legacy
                     for p in e.get("ports") or []}
            self.net.leave(netmod.Net.tunnels_of(entries))           # on every pass, a start under way or not
            if all(not (j.is_alive()) for j in self.jobs.values()):   # never sweep while a start is wiring its taps
                if self.net.sweep(keep) and self.run is _run:
                    self.net.reflood()                        # the bridges that lost a port: link-local frames to the rest
                if self.run is _run or self._clouds is not None:
                    self.release_clouds()                     # every such pass, not only after a sweep (lane L8b)
                l6f_ovsnet.sweep(self.run, entries, self.net.links)   # our OVS bridges nobody uses
                if labs is not None:                          # the master's list of labs that exist; none sent = never sweep
                    self._sweep_labs({l for l, _ in want} | set(labs), alive, leaving)

    def _sweep_containers(self, alive, wanted8=()):
        """A container that no longer runs (stopped, crashed, or its machine restarted) leaves its mounted root, its network
        namespace and the runtime's record of it: they go here, at the pass after. Its own disk layer stays (a wipe
        removes the folder). Never one that runs or is being started, and never one that is wanted: `alive` was read at
        the start of this pass, and a container this same pass has just started is not in it (the first real run was
        ended by its own launcher that way, 2026-11-27); a wanted one's leftovers are cleared by its next start."""
        for lab8, node, name in ctr.leftovers():
            if (lab8, node) in alive or (lab8, node) in wanted8 or any(k[0][:8] == lab8 and int(k[1]) == node and j.is_alive() for k, j in self.jobs.items()):
                continue
            base = os.path.join(self.root, "labs")
            try:
                labs = [l for l in os.listdir(base) if l[:8] == lab8]
            except OSError:
                labs = []
            for lab in labs or [lab8]:
                ctr.cleanup(os.path.join(base, lab, str(node)), name, self.run)

    def _sweep_labs(self, keep, alive, leaving=False):
        """Remove <root>/labs/<lab>/ (the lab's own overlays, never the image cache) only when the master says the lab no
        longer exists (`keep` = every lab it knows plus the ones with a wanted device). A stopped device's overlay stays
        for as long as its lab exists. Folders with a live unit or a tracked state are left for the next pass."""
        base = os.path.join(self.root, "labs")
        try:
            names = os.listdir(base)
        except OSError:
            return
        live8 = {l8 for l8, _ in alive}
        for lab in names:
            path = os.path.join(base, lab)
            if lab in keep or lab[:8] in live8 or not NAME_OK.match(lab) or not os.path.isdir(path) or os.path.islink(path):
                continue
            if any(k[0] == lab for k in self.states):
                continue
            try:
                if not leaving and time.time() - os.stat(path).st_mtime < NEW_LAB_S:
                    continue                             # a lab made a moment ago is not in the master's list yet (it re-reads every 10 s):
            except OSError:                              # "not listed" is only "no longer exists" for a folder older than that; a
                continue                                 # machine that leaves waits for no list: every lab folder goes (row 68)
            if getattr(self.cache, "local", False) or lab in self.labs_away:
                # this server's own agent: its disks are the only copy (none is kept on the master), and "not listed" may
                # be a lab file removed by hand: set aside for GONE_KEEP_S, never deleted at once (audit 12-13, A3-01). On
                # another machine, when the server says the lab was not deleted (readers 12-15, machine 2)
                gone = os.path.join(self.root, "labs-gone")
                try:
                    os.makedirs(gone, exist_ok=True)
                    durable.moved(path, os.path.join(gone, f"{lab}-{int(time.time())}"))    # (gigabytes of disks: not read through)
                    log.info("lab %s: the server no longer lists that lab; its folder here is set aside in labs-gone", lab[:8])
                    continue
                except OSError as e:
                    log.warning("lab %s: its folder could not be set aside (%s): kept where it is", lab[:8], e)
                    continue
            log.info("lab %s: its folder here is deleted, the server no longer lists that lab", lab[:8])
            self._drop_folder(path, lab)
        self._drop_old_gone()

    def bases_used(self):
        """Every file a disk of a device here lies on (labs, labs-gone), or None when a disk's header cannot be read: then
        nothing under any image is deleted."""
        out = set()
        def unread(e):
            raise e
        for top in filter(os.path.isdir, (os.path.join(self.root, t) for t in ("labs", "labs-gone"))):
            for d, dirs, files in os.walk(top, onerror=unread):
                dirs[:] = [x for x in dirs if x not in ("rootfs", "upper", "work")]     # a container's own files
                for f in files:
                    path = os.path.join(d, f)
                    if not os.path.isfile(path):              # a console's socket or pipe: never opened
                        continue
                    try:
                        with open(path, "rb") as h:
                            if h.read(4) != qcow2.MAGIC:
                                continue
                    except FileNotFoundError:
                        continue
                    got = qcow2.info(path)
                    if got is None:
                        return None
                    if got["backing"]:
                        out.add(os.path.normpath(os.path.join(d, got["backing"])))
        return out

    @staticmethod
    def folder_mounted(path, mounts="/proc/mounts"):
        """Is a running container's root laid over something in this folder?"""
        with open(mounts) as f:
            return path + "/" in f.read()

    def _drop_old_gone(self):
        """Folders set aside in labs-gone (<lab>-<time>) go once GONE_KEEP_S has passed."""
        gone = os.path.join(self.root, "labs-gone")
        try:
            names = os.listdir(gone)
        except OSError:
            return
        for n in names:
            m = re.fullmatch(r".+-(\d{9,})", n)
            if m and time.time() - int(m.group(1)) > GONE_KEEP_S:
                log.info("lab %s: its folder set aside %d days ago is deleted", n[:8], GONE_KEEP_S // 86400)
                self._drop_folder(os.path.join(gone, n), re.sub(r"(-left)?-\d+$", "", n))

    def _drop_folder(self, path, lab):
        """A lab's folder goes, and what its devices printed with it, unless the lab has a folder here again. Only the devices
        that were in it: the recorder may be shared with another server on this machine, even in one lab (Agent.leave)."""
        try:
            nodes = [int(n) for n in os.listdir(path) if n.isdigit()]
        except OSError:
            nodes = []
        shutil.rmtree(path, ignore_errors=True)
        if not os.path.lexists(os.path.join(self.root, "labs", lab)):
            self._drop_text([(lab, n) for n in nodes])

    def _drop_text(self, keys):
        """The recorder deletes what these devices printed. One that does not answer is asked again at the next pass, unless
        the device has a folder here again by then. shortcut: owed in memory only, an agent restart in between leaves that text."""
        if not self.recorder:
            return
        owed = [k for k in sorted(self.text_owed) if not os.path.lexists(self.workdir(*k))]
        self.text_owed = {*owed, *keys}
        for k in dict.fromkeys([*keys, *owed]):
            if self.recorder({"op": "remove", "lab": k[0], "node": k[1]}) is None:
                break                                            # not there, or hung: not waited for once per device
            self.text_owed.discard(k)

    def freeze(self, on):
        """The master sleeps: every device's processes stop where they are (cgroup freezer: RAM kept, any kind of device) and
        run on at its wake. Idempotent."""
        with self.lock:
            k8s = sorted(self._alive_or_none() or ())
            if k8s:
                log.info("%s", f"freezing {len(k8s)} device(s): the server said it sleeps" if on else f"{len(k8s)} device(s) run on: the server is awake")
            for k8 in k8s:
                self.run(["systemctl", "freeze" if on else "thaw", f"{twinaxnames.unit(*k8)}.service"])
            self.asleep = bool(on)                               # while asleep every pass keeps them frozen (it thawed them in 2 s)
            self.frozen.clear()                                  # the next pass applies each device's own freeze again

    def park(self, why, sync=False):
        """The master is gone (shut down, or silent too long): stop every device and say why. Disks stay; nothing starts again
        by itself (a failed device waits for the user). sync = the master still answers: one last copy first."""
        with self.lock:
            k8s = sorted(self._alive_or_none() or ())
            log.warning("stopping every device here (%s): %s", ", ".join(f"{a}/{b}" for a, b in k8s) or "none runs", why)
            self._stop_units(k8s, thaw=True, sync=sync)
            for k, st in list(self.states.items()):
                if st.get("launched") and st["state"] in ("starting", "running"):
                    self.states[k] = {"state": "failed", "reason": why}

    def unpark(self, why):
        """The server that shut down is back: the devices parked for that (`why`, their failed reason) start again at the next
        pass when the server still wants them (desired); the ones it no longer lists stay down. A device parked because
        the server went silent keeps waiting for the user (its reason differs)."""
        with self.lock:
            back = [k for k, st in self.states.items() if st.get("state") == "failed" and st.get("reason") == why]
            for k in back:
                del self.states[k]                               # no state + wanted + no unit = the next pass starts it
                for cache in (self.wired, self.frozen, self.legacy, self.pulled):
                    cache.pop(k, None)                           # as a normal removal does: its next start wires and freezes afresh
        if back:
            log.info("the server is back: %d device(s) it stopped by its shutdown start again (%s)", len(back),
                     ", ".join(f"{k[0][:8]}/{k[1]}" for k in back))
        return back

    def _stop_units(self, k8s, thaw=False, sync=True):
        """Stop several units without adding their stop times up. Each device gets its own last copy right before its own
        stop, never earlier; the copies run one after the other in THIS thread (they need the launcher's lock, which the
        caller holds: copies made on other threads waited for it forever and hung the agent, 0.4.11), and only the
        `systemctl stop` calls, which need nothing from us, overlap."""
        from concurrent.futures import ThreadPoolExecutor
        frozen8 = {(k[0][:8], int(k[1])) for k, on in self.frozen.items() if on}
        # one budget for all the last copies of this batch, never one each: five devices whose copies each ran to the
        # budget kept every stop unconfirmed past the master's 30 s (lab d, 12-11). Each device gets its share of what is
        # left (what one leaves goes to the next), so one disk that cannot fit never takes the others' copies (review 12-11)
        t0 = time.monotonic()
        end, files_end = t0 + syncmod.STOP_BUDGET_S, t0 + syncmod.STOP_TOTAL_S
        for k8 in k8s:                                       # a frozen device runs on first, all of them before anything is
            if thaw or self.asleep or tuple(k8) in frozen8:  # asked: a frozen QEMU never answers its QMP (review 12-11)
                self.run(["systemctl", "thaw", f"{twinaxnames.unit(*k8)}.service"])
        copying = None                                       # the devices with a disk copy to make; None: every one
        if sync and k8s and self.before_stops:
            try:                                             # every graceful guest asked to shut down at once: one grace
                copying = self.before_stops([k for k in k8s if k not in self.skip_final])
            except Exception:
                pass
        todo = len(k8s) if copying is None else len(copying)
        with ThreadPoolExecutor(max_workers=max(1, min(STOP_PARALLEL, len(k8s)))) as pool:
            for k8 in k8s:
                unit = f"{twinaxnames.unit(*k8)}.service"
                if sync:
                    left = max(0.0, end - time.monotonic())
                    mine = copying is None or tuple(k8) in copying
                    # its share of what is left among the devices still to copy, never under the floor (the slowest of 541
                    # copies on server-1 11-27..12-11: 3.4 s, reports/move-in/stop-floor-summary.txt): one disk never takes
                    # the others' copies
                    self._last_sync(k8, min(left, max(syncmod.STOP_FLOOR_S, left / max(1, todo))) if mine else left)
                    todo -= 1 if mine else 0
                self._let_go(k8)
                pool.submit(self._stop_unit, unit, k8 if sync else None, files_end)

    def _bus_failed(self, err, off=False):
        """The kept connection failed. `off`: it is switched off for this run of the agent (systemd refused what we sent, or
        speaks a byte order not read here): every later start and stop uses the commands."""
        if off:
            log.warning("the service manager is not asked directly any more in this run (%s): its commands are used", err)
            bus, self.bus = self.bus, None
            try:
                bus.close()                                      # its connection and reader thread go with it, never left open
            except Exception:
                pass
        elif not self._bus_said:                                 # said once: from here on each call tries again, then falls back
            log.warning("the service manager could not be asked directly (%s): its commands are used", err)
            self._bus_said = True

    def _unit_start(self, cmd):
        """Start a device's unit: over the kept connection when the line maps to it (sdbus.props_of), else the line itself.
        -> (rc, text) as the command's. A start is never asked twice: after a broken call, what is there decides; a start
        systemd refused never happened, and the command then says why in its own words."""
        got = sdbus.props_of(cmd) if self.bus else None
        unit = got[0] if got else None
        if got:
            _, props, argv = got
            try:
                res = self.bus.start_transient(unit, props, argv)
                return (0, "") if res == "done" else (1, f"its start job ended: {res}")
            except sdbus.SdbusRefused as err:
                if err.name.endswith(".UnitExists"):
                    return self._left_unit(unit, str(err))
                # a property this systemd does not take: commands from now on; any other refusal: this start only
                self._bus_failed(err, off=err.name.rsplit(".", 1)[-1] in REFUSED_OFF)
            except sdbus.SdbusUnusable as err:
                self._bus_failed(err, off=True)
            except Exception as err:                             # broken or silent: whether it started is looked at, never guessed
                self._bus_failed(err)
                if self._settled_state(unit) in ("active", "activating"):
                    return 0, ""
        rc, out = self.run(cmd)
        if rc != 0 and unit and ("already exists" in out or "already loaded" in out):
            return self._left_unit(unit, out.strip())
        return rc, out

    def _settled_state(self, unit):
        """The unit's state, asked again while it says "activating" (on its way: a container's create), up to ACTIVATING_S."""
        state, end = self.run(["systemctl", "is-active", unit])[1].strip(), time.monotonic() + ACTIVATING_S
        while state == "activating" and time.monotonic() < end:
            time.sleep(0.05)
            state = self.run(["systemctl", "is-active", unit])[1].strip()
        return state

    def _left_unit(self, unit, why):
        """A unit of this name exists although our start of it is not known to have worked (a broken call that did go
        through, then the retry): running, it is the device; anything else is a leftover, stopped, and the start fails with
        a reason (the master asks again; the next start finds the name free). One still "activating" is asked again up to
        ACTIVATING_S, as _unit_start does: a start on its way is never stopped as a leftover (rows3 review)."""
        if self._settled_state(unit) in ("active", "activating"):
            return 0, ""
        self.run(["systemctl", "stop", unit])
        return 1, f"a unit of that name was left from an earlier start ({why}): it is stopped, the next start goes on"

    def _unit_stop(self, unit):
        if self.bus:
            try:
                res = self.bus.stop(unit)
                return (0, "") if res == "done" else (1, f"its stop job ended: {res}")
            except sdbus.SdbusRefused as err:
                if not err.name.endswith(".NoSuchUnit"):
                    self._bus_failed(err)
            except sdbus.SdbusUnusable as err:
                self._bus_failed(err, off=True)
            except Exception as err:
                self._bus_failed(err)
        return self.run(["systemctl", "stop", unit])

    def _stop_unit(self, unit, k8=None, until=None):
        rc, out = self._unit_stop(unit)
        if rc != 0:
            log.warning("%s could not be stopped: %s", unit, out.strip()[-200:])
        if k8 and self.after_stop:                               # its files no longer change: the copy a Move starts from is made
            try:                                                 # now, before anyone is told it has stopped (bounded by the agent)
                self.after_stop(*k8, **({} if until is None else {"budget": max(1.0, until - time.monotonic())}))
            except Exception:
                pass

    def _let_go(self, k8):
        """Before a unit is stopped the recorder closes its side first and ends the boot: the device's port is then free
        again at once (the side that closes first is the one whose port lingers)."""
        if not self.recorder:
            return
        for k in [k for k in self.recorded if k[0][:8] == k8[0] and int(k[1]) == int(k8[1])]:
            self.recorder({"op": "detach", "lab": k[0], "node": int(k[1]), "end": True})
            self.recorded.pop(k, None)

    def _last_sync(self, k8, budget=syncmod.STOP_BUDGET_S):
        if k8 in self.skip_final:
            self.skip_final.discard(k8)
            return
        if self.before_stop:
            try:
                self.before_stop(*k8, budget=budget)             # bounded by `budget`; a failure never blocks the stop
            except Exception:
                pass

    def _wait_free(self, port, seconds=5.0):
        end = time.time() + seconds
        while True:
            if self.port_free(port):
                return True
            if time.time() >= end:
                return False
            time.sleep(0.1)

    def _free_console(self, port, k):
        """Before a start: the recorder lets go of this console port when what holds it is this device's earlier run, or a
        device of ours that no longer runs (it is only told at the next pass otherwise, up to 2 s later)."""
        self.recorder({"op": "detach", "lab": k[0], "node": int(k[1]), "end": True})
        r = self.recorder({"op": "list"})
        held = [d for d in (r or {}).get("devices") or [] if d.get("serve") and int(d["serve"]) == int(port) and self.owns(d)]
        if not held:
            return
        alive = self._alive_or_none()
        if alive is None:
            return                                               # cannot tell what runs: nothing is taken from the recorder
        for d in held:
            key = (d.get("lab"), int(d.get("node") or 0))
            job = self.jobs.get(key)
            if (key[0][:8], key[1]) not in alive and not (job is not None and job.is_alive()):
                log.info("console port %s was still held for %s/%s, which no longer runs: given to %s/%s", port, str(key[0])[:8], key[1], k[0][:8], k[1])
                self.recorder({"op": "detach", "lab": key[0], "node": key[1], "end": True})
                self.recorded.pop(key, None)

    def console_up(self, k, e):
        """The device's console answers. Through the recorder that means the device itself has connected: the recorder's
        own port is open before the device exists and would say "running" too early."""
        if self.recorded.get(k) and self.recorder:
            if self.rec_seen is not None:
                return (k[0], int(k[1])) in self.rec_seen
        if display.kind(e.get("console")):               # a screen has no console port here: its QEMU made the screen's socket
            return e["type"] != "qemu" or display.up(self.workdir(*k))
        return self.port_open(e["console_port"])

    def display_caps(self, qemu):
        """What the QEMU program `qemu` can show: display.caps_cached, the one cache the capabilities read too (this
        launcher kept a second one of its own, holding one program only; full review 12-06, B23)."""
        return display.caps_cached(qemu)

    def _sync_recorder(self, alive, want):
        """Once per pass: what the recorder holds against what runs. A device that stopped, crashed or was removed has its
        boot closed and its console port given back; nothing else needs to remember to do it (also after an agent restart)."""
        self.rec_seen = self.rec_view = None
        if not self.recorder:
            return
        r = self.recorder({"op": "list"})
        if not r or not r.get("ok"):
            return
        self.rec_seen = set()
        ready, late, rp, view, rboot = {}, {}, {}, {}, {}
        for d in r.get("devices") or []:
            key = (d.get("lab"), int(d.get("node") or 0))
            if not self.owns(d):
                continue                                 # not ours (the master's own devices share this machine's recorder)
            view[key] = (bool(d.get("connected")), d.get("clients"), d.get("bytes"))
            if d.get("ready_pattern"):
                rp[key] = True
            if isinstance(d.get("ready"), (int, float)) and not isinstance(d.get("ready"), bool):
                ready[key] = float(d["ready"])           # its console said it is ready, that many seconds into this boot
                if isinstance(d.get("boot"), int) and not isinstance(d.get("boot"), bool):
                    rboot[key] = d["boot"]               # which boot: two that are ready at one second are two (A1-09)
                if d.get("ready_late"):
                    late[key] = str(d["ready_late"])[:20]   # ready, but that moment is not its time to ready (typed into, partly unseen)
            job = self.jobs.get(key)
            if (key[0][:8], key[1]) in alive or (job is not None and job.is_alive()):
                self.recorded[key] = True                # adopted after an agent restart: it still goes through the recorder
                if d.get("connected"):
                    self.rec_seen.add(key)
                    self.rec_lost.pop(key, None)
                elif (key[0][:8], key[1]) in alive and "listen" in (d.get("upstream") or {}):
                    # running, and the recorder has no connection from it: a device that was handed its console already
                    # connected cannot dial again by itself. After three looks QEMU is told to dial, and to keep dialling.
                    self.rec_lost[key] = self.rec_lost.get(key, 0) + 1
                    if self.rec_lost[key] == 3:
                        self.rewire(key, d["upstream"]["listen"])
            else:
                # never silent: a console taken from a device that still ran ends it (a container's shell) and would leave
                # no trace of who took it
                log.info("device %s/%s: its console record is closed here, it no longer runs (%s)", str(key[0])[:8], key[1], _rec_said(view[key]))
                self.recorder({"op": "detach", "lab": key[0], "node": key[1], "end": True})
                self.recorded.pop(key, None)
        self.ready, self.ready_late, self.ready_pattern, self.rec_view, self.ready_boot = ready, late, rp, view, rboot

    def rewire(self, key, sock):
        """Tell a running QEMU device to dial the recorder's socket for its console (QMP chardev-change), and to dial again
        whenever it is lost. Used when the connection it was started with is gone for good. -> True when QEMU took it."""
        try:
            import sync
            v = [int(x) for x in re.findall(r"\d+", str(self.qemu_version or ""))[:2]] or [0, 0]
            again = {"reconnect-ms": 500} if (v + [0])[:2] >= [9, 2] else {"reconnect": 1}
            q = sync.Qmp(qmp_socket(self.workdir(*key)), timeout=2.0)
            try:
                q.cmd("chardev-change", {"id": "twinaxser", "backend": {"type": "socket", "data": {
                    "addr": {"type": "unix", "data": {"path": sock}}, "server": False, **again}}}, timeout=3.0)
            finally:
                q.close()
            return True
        except Exception:
            return False

    def owns(self, d):
        """An attachment this launcher made (it carries our tag; a socket in one of our device folders also counts)."""
        up = d.get("upstream") or {}
        return d.get("tag") == TAG or str(up.get("listen") or "").startswith(os.path.join(self.root, "labs") + os.sep)

    def _one(self, k, e, alive):
        st = self.states.get(k)
        if alive:
            if st is None or st["state"] == "failed" or not st.get("launched"):
                job = self.jobs.get(k)
                if job is not None and job.is_alive():
                    return                                       # its start still runs: that thread wires it and says launched (a
                                                                 # second net.wire beside it raced it on one veth: fixes12, 2026-11-29)
                if e.get("type") == "docker" and not self._adopt_created(k, e):
                    return                                       # its unit is stopped: the next pass starts it the usual way
                if e.get("type") != "docker":
                    self._adopt_gated(k, e)
                st = self.states[k] = {"state": "starting", "reason": "", "launched": True}      # adopted after an agent restart
            job = self.jobs.get(k)
            if k not in self.legacy and not (job is not None and job.is_alive()):
                # decided once per device and agent run, never while this agent is starting it (review 1 of part 6, item 1)
                got = self._on_legacy_taps(k, e)
                if got is None:                           # its processes could not be read: neither decided nor wired now
                    log.warning("device %s/%s: none of its processes could be read; its taps are left as they are this pass", k[0][:8], k[1])
                    return
                self.legacy[k] = got
            e = self.entry(k, e)
            self._wire(k, e)
            self._pull(k, e)
            self._freeze_one(k, bool(e.get("frozen")) or self.asleep)
            if st["state"] == "starting" and self.console_up(k, e):
                st["state"] = "running"
            return
        job = self.jobs.get(k)
        if job is not None and job.is_alive():
            step = self.steps.get(k)
            if step and time.monotonic() - step[1] >= SLOW_STEP_S:
                secs = int(time.monotonic() - step[1])
                if st is not None:
                    st["reason"] = f"{step[0]} for {secs} s"      # the master (and the user) see what the start waits on
                if secs // SLOW_STEP_S != step[2]:
                    self.steps[k] = (step[0], step[1], secs // SLOW_STEP_S)
                    log.warning("device %s/%s: its start has been %s for %d s", k[0][:8], k[1], step[0], secs)
            return                                               # still copying the image / wiring
        if st and st["state"] == "failed":
            return                                               # stays failed until the master removes it
        if st and st.get("launched"):                            # it ran and its unit is gone: it died
            if self.run(["systemctl", "is-active", "--quiet", f"{unit_name(*k)}.service"])[0] == 0:
                return                                           # no: it was started after this pass looked (a start that has just
            if self.going_down():                                # the machine is shutting down: its devices end with it, they did
                return                                           # not crash. Said "failed", the master dropped them and the boot
                                                                 # did not start them again (review of 5a, item 2)
            why = self._last_words(k)                            # finished): the look was old, the next pass sees it
            self.states[k] = {"state": "failed", "reason": f"the device stopped on its own{': ' + why if why else ''}"}
            said = ""                                            # how the recorder held its console at this pass's look: journal only
            if self.rec_view is not None and (k in self.rec_view or self.recorded.get(k)):
                said = f" (its console: {_rec_said(self.rec_view[k])})" if k in self.rec_view else " (its console: the recorder no longer held it)"
            log.warning("device %s/%s stopped on its own%s%s", k[0][:8], k[1], ": " + why if why else "", said)    # a start that came to nothing
            self._later(self._oom_reason, k)                     # the notice first; whether the kernel ended it for memory after
            return                                                                                         # left no line here before (2026-11-24)
        held = getattr(self, "starts_held", None)
        if held is not None:
            try:
                wait = bool(held())
            except Exception:
                wait = False
            if wait:                                             # this agent is being updated: its restart would cut the start
                self.states[k] = {"state": "starting", "reason": "waiting: this machine's agent is being updated"}
                return                                           # (review of B2, item 9); started at the next pass after it
            self.starts_held = None
        self.states[k] = {"state": "starting", "reason": ""}
        if self.threaded:
            t = self.jobs[k] = threading.Thread(target=self._start, args=(k, e), daemon=True, name=f"start-{k[1]}")
            t.start()
        else:
            self._start(k, e)

    def _crun_state(self, rt_path, cid):
        rc, out = self.run(ctr.state_argv(rt_path, cid))
        try:
            got = json.loads(out) if rc == 0 else None
            return got if isinstance(got, dict) else None
        except ValueError:
            return None

    def _crun_status(self, rt_path, cid):
        return (self._crun_state(rt_path, cid) or {}).get("status")

    def _adopt_created(self, k, e):
        """A container whose unit runs but that this agent did not see started (it restarted between the unit's start and
        the runtime's start word): created and never started, it is wired and started now; if that cannot be done its unit
        is stopped. An answer of the runtime that cannot be read leaves it unadopted until the next pass, and after
        STATE_TRIES such answers it is adopted as before this check existed. -> True when it may be adopted as it is."""
        rt_name, rt_path = ctr.runtime()
        if not rt_path:
            return True
        cid = ctr.name_of(*k)
        status = self._crun_status(rt_path, cid)
        if status is None:
            n = self.state_misses[k] = self.state_misses.get(k, 0) + 1
            if n < STATE_TRIES:
                return False                                     # asked again at the next pass; nothing is stopped on a guess
            log.warning("device %s/%s: the runtime's state of it could not be read %d times: adopted as it is", k[0][:8], k[1], n)
        self.state_misses.pop(k, None)
        if status == "running":                      # started before the restart, its boot not yet recorded (review 3, item 3)
            try:
                self._day0_started(k)
            except LaunchError as err:
                log.warning("device %s/%s: %s", k[0][:8], k[1], err)
            # the agent ended between its start word and its network lines: they run now (item 15)
            d0 = {"netns": _netns_of(e), "netns_refused": _netns_refused_of(e)}
            if (d0["netns"] or d0["netns_refused"]) and _netns_ran(self.workdir(*k)) != (self._crun_state(rt_path, cid) or {}).get("pid"):
                self._netns_lines(k, d0)
                self._netns_said(k, d0)
            return True
        if status != "created":
            return True
        log.info("device %s/%s: its container was made but never started (the agent restarted meanwhile): it is started now", k[0][:8], k[1])
        try:
            self._wire(k, e)
            rc, out = self.run(ctr.start_argv(rt_path, cid))
        except Exception as err:
            rc, out = 1, str(err)
        if rc == 0 or self._crun_status(rt_path, cid) == "running":    # its start may have gone through all the same
            try:
                self._day0_started(k)
            except LaunchError as err:                               # its boot could not be recorded: it was stopped
                log.warning("device %s/%s: %s", k[0][:8], k[1], err)
                self.states[k] = {"state": "failed", "reason": str(err)}
                return False
            # its saved addresses: a namespace keeps nothing, and this start skipped _launch, which runs them (B14)
            d0 = {"netns": _netns_of(e), "netns_refused": _netns_refused_of(e)}
            if d0["netns"] or d0["netns_refused"]:
                self._netns_lines(k, d0)
                self._netns_said(k, d0)
            return True
        log.warning("device %s/%s: its created container could not be started (%s): its unit is stopped", k[0][:8], k[1], out.strip()[-200:])
        self._unit_stop(f"{unit_name(*k)}.service")
        self.states[k] = {"state": "starting", "reason": ""}
        return False

    def _adopt_gated(self, k, e):
        """A unit adopted after an agent restart may still wait at its start gate (an IOL, Dynamips or QEMU device whose
        agent restarted between its unit's start and its start word): wired now and told to go, so it does not end
        alone after GO_WAIT_S and read "failed: stopped on its own" (full review 12-06, B2). Said only to a reader that is
        there (a gate nobody waits on takes no word); never raises."""
        gate = os.path.join(self.workdir(*k), "go")
        try:
            if not stat.S_ISFIFO(os.stat(gate).st_mode):
                return False
        except OSError:
            return False
        try:
            fd = os.open(gate, os.O_WRONLY | os.O_NONBLOCK)      # ENXIO: nobody waits on it (the device started long ago)
        except OSError:
            return False
        told, wd = False, self.workdir(*k)
        mark, bare = os.path.join(wd, DAY0_PENDING), None
        try:                                                     # held open meanwhile: its `cat` waits for the word or the end
            try:
                self._wire(k, e)                                 # its interfaces first: what the word promises
            except Exception as err:                             # adopted all the same: every pass wires it again
                log.warning("device %s/%s: not wired at its adoption (%s): wired again next pass", k[0][:8], k[1], err)
            if os.path.exists(mark) and not _pending(wd).get("files"):
                with open(mark, encoding="utf-8", errors="replace") as f:
                    bare = f.read()                              # gone before it can run, as at a start (_launch): kept, its next
                os.remove(mark)                                  # start gave a startup config over the one it had saved
            os.write(fd, b"go\n")
            told = True
        except OSError as err:                                   # its gate timed out meanwhile: it ends alone, nothing booted
            log.warning("device %s/%s: its start word could not be given (%s): it ends alone and is started again", k[0][:8], k[1], err)
        finally:
            os.close(fd)
        if not told:
            if bare is not None:
                with contextlib.suppress(OSError):
                    _write_text(mark, bare)
            return False
        log.info("device %s/%s waited at its start gate when this agent restarted: wired and started now", k[0][:8], k[1])
        # its first boot with its day-0 files, recorded as its start would have (_day0_done): an IOL, Dynamips or QEMU
        # device has only .day0-pending, which _day0_started never read, so its next start gave them again over what the
        # user saved (review of B2, item 5)
        try:
            pend = _pending(self.workdir(*k))
            if pend.get("files"):
                self._day0_record(k, self.workdir(*k), [str(x) for x in pend["files"]], booted=True)
            else:
                self._day0_started(k)
        except LaunchError as err:
            log.warning("device %s/%s: %s", k[0][:8], k[1], err)
        return True

    def _later(self, fn, *a):
        if self.threaded:
            threading.Thread(target=fn, args=a, daemon=True, name="oom-reason").start()
        else:
            fn(*a)

    def _oom(self, k):
        """(cause, sentence) when the kernel ended this device for memory (the lab wall, its own limit, the whole machine),
        from the kernel's lines since the unit began; (None, "") otherwise. The journal is read only when the kernel's kill
        counters moved (OomLook). Never raises."""
        k8 = (k[0][:8], int(k[1]))
        since = self.born.pop(k8, None) or time.time() - 900
        return reserve.device_oom(f"{unit_name(*k)}.service", since - 5, look=self.oom_look)

    def _oom_reason(self, k):
        """After the failed state is set: when the kernel ended it for memory, the reason says which wall (the master
        announces it again with that reason)."""
        cause, said = self._oom(k)
        if not cause:
            return
        with self.lock:
            st = self.states.get(k)
            if st is None or st.get("state") != "failed" or st.get("oom"):
                return
            st.update(reason=f"the device was {said}", oom=cause)
        log.warning("device %s/%s was %s", k[0][:8], k[1], said)
        if self.changed:
            self.changed()

    def going_down(self):
        """True while this machine shuts down or goes to sleep (systemd says "stopping", or the agent said it is going)."""
        try:
            import host
            if host.going():
                return True
        except Exception:
            pass
        rc, out = self.run(["systemctl", "is-system-running"])
        return out.strip() == "stopping" or rc == 127              # cannot ask (127: no answer at all): not taken for a crash

    def _freeze_one(self, k, on):
        """The freeze verb: the device's processes stop where they are (the unit's cgroup freezer: RAM kept, every kind of
        device) and run on when it is taken back. Applied once per change, and once after an agent restart whatever was
        last applied (a thaw asked while the agent was down is not lost): what is applied is read from the kernel first,
        so a device nobody froze costs one small file read, never a call to the service manager."""
        if k not in self.frozen:
            self.frozen[k] = self._kernel_frozen(k)
        if self.frozen[k] is on:
            return
        rc, out = self.run(["systemctl", "freeze" if on else "thaw", f"{unit_name(*k)}.service"])
        if rc == 0:
            self.frozen[k] = on
            if on:
                log.info("device %s/%s: frozen, the server asked", k[0][:8], k[1])
        else:
            log.warning("device %s/%s could not be %s: %s", k[0][:8], k[1], "frozen" if on else "thawed", out.strip()[-200:])

    def _kernel_frozen(self, k):
        if not self.cgroup:
            return False
        for where in (os.path.join(os.path.dirname(self.cgroup), reserve.SLICE), self.cgroup):
            try:
                with open(os.path.join(where, f"{unit_name(*k)}.service", "cgroup.events")) as f:
                    return "frozen 1" in f.read()
            except OSError:
                continue
        return False

    def _save_link_values(self):
        """link-values.json: the link values last applied per host interface, so a cut cable is cleared even after the agent
        restarted. Written only when it changed; an interface that is gone is dropped from it."""
        last = getattr(self.net, "link_last", None)
        if last is None:
            return
        have = self.net.links()
        for dev in [d for d in list(last) if d not in have]:      # a start thread may add to it meanwhile
            del last[dev]
        body = json.dumps(last, sort_keys=True)
        if body != getattr(self, "_link_values_saved", None):
            try:
                os.makedirs(self.root, exist_ok=True)
                tmp = os.path.join(self.root, "link-values.json.tmp")
                with open(tmp, "w") as f:
                    f.write(body)
                os.replace(tmp, os.path.join(self.root, "link-values.json"))
                self._link_values_saved = body
            except OSError:
                log.warning("the link values applied here could not be written down")

    def _cable_pass(self, want, alive):
        """Two ports of one two-port network, both here: carried tap to tap (cable.py). Never raises: a cable that cannot
        be made is the bridge the taps are on anyway."""
        if self.cables is None:
            return
        try:
            entries = [self.entry(k, e) for k, e in want.items() if (k[0][:8], k[1]) in alive]
            have = self.net.links()
            self.cables.reconcile(cablemod.plan(entries, netmod.port_tap, have), taps={n for n in have if netmod.OWNED["tap"].fullmatch(n)})
        except Exception:
            log.exception("point-to-point cables not reconciled; the networks stay on their bridges")

    OUTSIDE_FILE = "/etc/twinax/outside.json"
    _clouds = None
    _clouds_checked = False

    _clouds_lock = threading.Lock()

    def clouds(self):
        """One Clouds per launcher, made under a lock: two starts wiring at once each made one, with locks of their own,
        and built one cloud twice (full review 12-06, B13)."""
        import outside
        with self._clouds_lock:
            if self._clouds is None:
                self._clouds = outside.Clouds(self.run, path=self.OUTSIDE_FILE)
            return self._clouds

    def release_clouds(self):
        """A cloud no device port is on any more goes (a device that crashed took its port with it, no sweep saw it); a
        release that failed is tried again. At the agent's first pass, firewalld's bindings of clouds a power cut left
        behind go too (outside.py, lane L8). Logged, never raised: they stay until the next pass."""
        try:
            c = self.clouds()
            if not self._clouds_checked:
                self._clouds_checked = True
                c.forget_stale()
            c.release_unused()
        except Exception:
            log.exception("clouds not released; they stay until the next pass")

    def outside_bridge(self, tag):
        """The bridge this machine carries outside-network `tag` on: the file's, a host pnet bridge while it exists, else the automatic
        cloud made now (outside.py, lane L8). None = nothing here for it (the port stays unplugged, logged)."""
        return self.clouds().ensure(tag)

    def capture_dev(self, lab, node, iface):
        """The host interface of port `iface` of a device this machine runs, for a capture: only a running device of this
        lab, only a port it has, only an interface that exists. -> its name; capture.Refused with the sentence otherwise."""
        import capture as capmod
        k = (lab, int(node))
        with self.lock:
            st, e = self.states.get(k), (getattr(self, "want", None) or {}).get(k)
        if not e or not st or st.get("state") not in ("starting", "running"):
            raise capmod.Refused("that device is not running on this machine", 409)
        if int(iface) not in {int(p["iface"]) for p in e.get("ports") or []}:
            raise capmod.Refused(f"that device has no port {int(iface)}", 404)
        dev = netmod.port_tap(self.entry(k, e), iface)
        if dev not in self.net.links():
            raise capmod.Refused("that interface is not connected to anything", 409)
        return dev

    def entry(self, k, e):
        """The entry as this machine runs it: a device adopted on taps of the old name is wired on those."""
        return {**e, "legacy_taps": True} if self.legacy.get(k) else e

    def _on_legacy_taps(self, k, e):
        """An adopted device runs on taps of the name before step 6 when none of its ports has a tap of the new name and
        its own unit holds one of the old name: a tap its process has open (`iff:` in /proc/<pid>/fdinfo), or the host end of
        a veth whose other end is inside its container. A same-number tap of another lab's device is never taken."""
        ports = [int(p["iface"]) for p in e.get("ports") or []]
        if not ports:
            return False
        have = self.net.links()
        if any(netmod.tap_name(e["lab"], e["node"], i) in have for i in ports):
            return False
        old = {twinaxnames.legacy_tap(e["node"], i) for i in ports} & have
        if not old:
            return False
        held = self._held_by_unit(k, e, old)
        if held is None:
            return None                                   # cannot tell: never a "no" that would sweep its taps
        found = bool(old & held)
        if found:
            log.info("device %s/%s runs on taps of the old name (%s): kept until its next start", e["lab"][:8], e["node"],
                     ", ".join(twinaxnames.legacy_tap(e["node"], i) for i in ports))
        return found

    proc_root = "/proc"

    def _unit_pids(self, k):
        """The pids of a device's unit: its cgroup folder (every sub-folder), else a scan of /proc/<pid>/cgroup for the
        unit's name (a machine without the unified tree, or a folder that cannot be read)."""
        unit = f"{unit_name(*k)}.service"
        pids = []
        base = self.cgroup or os.path.join(CGROUP, "system.slice")
        for where in (os.path.join(os.path.dirname(base), reserve.SLICE), base):   # the wall's slice, or started before it
            for d, _, files in os.walk(os.path.join(where, unit)):
                if "cgroup.procs" in files:
                    try:
                        with open(os.path.join(d, "cgroup.procs")) as f:
                            pids += [p.strip() for p in f if p.strip()]
                    except OSError:
                        pass
        if pids:
            return pids
        try:
            names = os.listdir(self.proc_root)
        except OSError:
            return []
        for pid in names:
            if not pid.isdigit():
                continue
            try:
                with open(os.path.join(self.proc_root, pid, "cgroup")) as f:
                    if any(line.rstrip().endswith("/" + unit) or f"/{unit}/" in line for line in f):
                        pids.append(pid)
            except OSError:
                continue
        return pids

    def _held_by_unit(self, k, e, names):
        """Which of `names` this device's own unit holds: its processes' open taps (fdinfo `iff:`), or for a container the
        host ends whose peer is in its namespace. Read from the kernel; None when its processes cannot be found at all
        (an alive unit always has one: a "no" here would sweep the taps from under it; review 2 of part 6, finding 3)."""
        held = set()
        pids = self._unit_pids(k)
        if not pids and e.get("type") != "docker":
            return None
        try:
            for pid in pids:
                try:
                    fds = os.listdir(os.path.join(self.proc_root, pid, "fdinfo"))
                except OSError:
                    continue
                for fd in fds:
                    try:
                        with open(os.path.join(self.proc_root, pid, "fdinfo", fd)) as f:
                            m = re.search(r"^iff:\s*(\S+)", f.read(), re.M)
                    except OSError:
                        continue
                    if m and m.group(1) in names:
                        held.add(m.group(1))
        except OSError:
            pass
        if e.get("type") == "docker":                     # a veth is held by no file: its other end is in the container
            ns = twinaxnames.unit(e["lab"], e["node"])
            for n in names:
                rc, out = self.run(["ip", "-n", ns, "-o", "link", "show"])
                idx = self._ifindex_of(n)
                if rc == 0 and idx is not None and re.search(rf"@if{idx}\b", out):
                    held.add(n)
        return held

    def _ifindex_of(self, dev):
        try:
            with open(f"/sys/class/net/{dev}/ifindex") as f:
                return int(f.read())
        except (OSError, ValueError):
            return None

    def _pull(self, k, e):
        """Disconnect and connect (the link verbs): a QEMU device twinax runs is told a port's cable is pulled or back with
        QMP set_link, once per change; after an agent restart (nothing known) once for every port the master sends link
        values for. A container's cable is its veth's carrier (net.wire). Never raises: a QEMU that does not answer (its
        QMP is busy with a disk copy) is asked again at the next pass."""
        if e.get("type") != "qemu":
            return
        # every port: one with no `link` (its cable cut or re-made) is not pulled (review 2 of part 6, finding 1)
        want = {int(p["iface"]): bool((p.get("link") or {}).get("down")) for p in e.get("ports") or []}
        unpull = set((getattr(self.net, "unpull", None) or {}).get((e["lab"], int(e["node"]))) or ())
        cur = self.pulled.get(k)
        if cur is None:                                  # after an agent restart: only what the master manages, and what was pulled
            managed = {int(p["iface"]) for p in e.get("ports") or [] if p.get("link") is not None}
            todo = {i: d for i, d in want.items() if i in managed or i in unpull}
        else:
            todo = {i: d for i, d in want.items() if cur.get(i, False) != d or (i in unpull and not d)}
        if not todo:
            if cur is None:
                self.pulled[k] = {}
            return
        try:
            q = syncmod.Qmp(qmp_socket(self.workdir(*k)), timeout=2.0)
            try:
                for i, down in sorted(todo.items()):
                    q.cmd("set_link", {"name": "nt%d" % i, "up": not down}, timeout=2.0)     # the -netdev id (qemu_command)
            finally:
                q.close()
        except Exception as err:
            log.warning("device %s/%s: its cable could not be %s: %s", k[0][:8], k[1],
                        "pulled" if any(todo.values()) else "put back", str(err)[:200])
            return
        self.pulled[k] = {**(cur or {}), **todo}
        done_up = {i for i, d in todo.items() if not d} & unpull
        if done_up:                                      # put back: nothing to remember of it any more
            left = (self.net.unpull.get((e["lab"], int(e["node"]))) or set()) - done_up
            if left:
                self.net.unpull[(e["lab"], int(e["node"]))] = left
            else:
                self.net.unpull.pop((e["lab"], int(e["node"])), None)
            for i in done_up:
                last = (getattr(self.net, "link_last", None) or {}).get(netmod.port_tap(e, i))
                if last and last.get("down") and not last.get("stopped") and last.get("conditioning") is None:
                    self.net.link_last.pop(netmod.port_tap(e, i), None)
        log.info("device %s/%s: %s", k[0][:8], k[1], ", ".join(f"port {i} {'disconnected' if d else 'connected'}" for i, d in sorted(todo.items())))

    def link_sigs(self, k, e):
        """{iface: linkend.sig} of the link values that are true on this device's ports now: what the report says, so the
        master knows a link verb is done here (until then the link is `pending`)."""
        done = dict((getattr(self.net, "link_done", None) or {}).get((e["lab"], int(e["node"]))) or {})
        if e.get("type") == "qemu":
            pulled = self.pulled.get(k) or {}
            for p in e.get("ports") or []:
                i = int(p["iface"])
                if i in done and bool((p.get("link") or {}).get("down")) != bool(pulled.get(i, False)):
                    del done[i]                          # not told to the device yet
        return done

    WIRE_RETRY = (2.0, 60.0)        # a wiring that failed: tried again after 2 s, doubling to 60 s (review of B3, item 2)

    def _wire(self, k, e):
        sig = self._sig(e)
        was = self.wired.get(k)
        if e.get("type") in l6f_swnet.SERIAL:            # a FR/ATM switch: its runner runs by its settings file (B11)
            self._sw_tell(k, e, was != sig or k in self.sw_said)
        if was == sig:
            return
        now = time.monotonic()
        retry = self.wire_retry.get(k)
        if retry and retry["sig"] == sig and now < retry["at"]:
            return                                       # it failed a moment ago: not the whole wiring on every 2 s pass
        failed = self.net.wire(e, self.mtu)
        if not failed:
            self.wired[k] = sig
            if retry:
                self.wire_retry.pop(k, None)
                log.info("device %s/%s: every port is connected now", k[0][:8], k[1])
            return
        delay = min(retry["delay"] * 2, self.WIRE_RETRY[1]) if retry and retry["sig"] == sig else self.WIRE_RETRY[0]
        said = sorted(map(str, failed)) if isinstance(failed, (list, tuple, set)) else [str(failed)]
        if not retry or retry.get("said") != said:       # said once until what failed changes
            log.warning("device %s/%s: not connected yet (%s): tried again in %d s, longer each time up to %d s",
                        k[0][:8], k[1], ", ".join(said)[:200], delay, self.WIRE_RETRY[1])
        self.wire_retry[k] = {"sig": sig, "at": now + delay, "delay": delay, "said": said}

    def _sw_tell(self, k, e, changed):
        """A FR/ATM switch's settings file written when its map or cables changed, and its runner told until what it runs by
        is the file (l6f_swnet.tell): on every change, after an agent restart (a map changed while it was away), never
        to a runner still starting, never for a change that is not the switch's (an MTU probe; review of B11, item 4)."""
        wd = self.workdir(*k)

        def failed(why):
            """Said once, tried again at every pass until it holds: a write or a signal that failed once left the
            running switch on its old map with the change recorded as applied (audit 12-08, M108)."""
            if self.sw_said.get(k) != why:
                self.sw_said[k] = why
                log.warning("device %s/%s: %s (tried again until it holds)", k[0][:8], k[1], why)
        if changed:
            why = l6f_swnet.write(e, wd)
            if why:
                return failed(why)
            self.sw_tell.add(k)
        if k not in self.sw_tell:
            self.sw_said.pop(k, None)
            return
        got = l6f_swnet.tell(e, wd)
        if got == "done":
            self.sw_tell.discard(k)
            if self.sw_said.pop(k, None):
                log.info("device %s/%s: its switch runs by its new map now", k[0][:8], k[1])
        elif got != "wait":
            failed(got)

    def _sig(self, e):
        # a switch's settings (its map, cables, dot1q-tunnel) count too: a change of them alone was never applied (B11)
        return json.dumps([e.get("ports"), sorted(self.mtu.items(), key=str), e.get("sw")], sort_keys=True)

    def _fail(self, k, why):
        log.warning("device %s/%s not started: %s", k[0][:8], k[1], str(why)[:300])
        with self.lock:
            self.states[k] = {"state": "failed", "reason": str(why)[:300]}

    def _step(self, k, what):
        self.steps[k] = (what, time.monotonic(), 0)

    def _start(self, k, e):
        try:
            try:
                clash = next((kk for kk in list(self.states) if kk[0] != k[0] and str(kk[0])[:8] == str(k[0])[:8] and int(kk[1]) == int(k[1])), None)
                if clash:                                        # audit L-10: unit and tap names carry the lab id's first 8 digits
                    raise LaunchError(f"another lab here ({clash[0]}) starts with the same 8 characters and has a device {k[1]}: "
                                      "they would share names on this machine; run this device on another machine")
                self._launch(k, e)
            finally:
                self.steps.pop(k, None)
                for p in self.fresh.pop(k, ()):                  # given up before its unit: the empty disks made for it hold nothing,
                    with contextlib.suppress(OSError):           # and tied the device to that image (Duet V-24)
                        os.remove(p)
            if self.changed:
                self.changed()                                   # launched: the next look sees it running now, not up to 2 s later
        except Superseded:
            log.info("device %s/%s: this start is given up, it was stopped or changed while its image was fetched", k[0][:8], k[1])
            if self.changed:
                self.changed()                                   # the next pass starts what is wanted now
        except LaunchError as err:
            self._fail(k, err)
        except Exception as err:                                 # never an unexplained crash of the worker
            self._fail(k, f"{type(err).__name__}: {err}")

    def _still(self, k, e):
        """Before anything is made from this start's image, and before its unit: is it still the start the server wants? One
        stopped during a copy of minutes, then started with another image, ran the old one (final audit, Duet A-204)."""
        want = getattr(self, "want", None)
        now = want.get(k) if want is not None else e
        if now is None or _made_from(now) != _made_from(e):
            raise Superseded()

    HOLD_WAIT_S = 60.0              # a start waits this long for a disk edit or flatten of the device to end

    def _hold_wait(self, k):
        """A start of a device whose disk is held (an edit, a flatten: l6e_disks._Hold) waits for it to end, with its step
        said; an edit lasts milliseconds, and a start refused for it stayed failed (review of B19, item 7)."""
        end = time.monotonic() + self.HOLD_WAIT_S
        while True:
            with self.lock:
                what = (getattr(self, "held", None) or {}).get((k[0], int(k[1])))
            if not what:
                return
            if time.monotonic() >= end:
                raise LaunchError(f"its disk is being {what} on this machine: start it again when that ends")
            self._step(k, f"waiting while its disk is being {what}")
            time.sleep(0.2)

    def _launch(self, k, e):
        lab, node = k
        if e["type"] not in ("qemu", "vpcs", "iol", "docker", "dynamips") + l6f_swnet.ALL:
            raise LaunchError(f"{e['type']} devices cannot run on a satellite yet")
        screen = display.kind(e.get("console"))             # vnc | spice | rdp: a console that is a screen; None: a text console
        if display.canon(e.get("console")) != "telnet" and not screen:
            raise LaunchError(f"a {e['console']} console is not one this machine can give a device (telnet, vnc, spice, rdp)")
        if screen and e["type"] not in ("qemu", "docker"):
            raise LaunchError(f"a {e['type']} device has a text console only, not a {screen} one")
        shown = []                                       # a screen's own QEMU arguments (display.qemu_args), put last of all below
        self._hold_wait(k)                               # QEMU would fail on the disk's write lock, read "stopped on its own" (B19)
        if not NAME_OK.match(lab):
            raise LaunchError("bad lab id")
        port = int(e["console_port"])
        with self.lock:                                  # a start makes taps of the new name, with every cable in
            self.legacy[k] = False                       # known: never decided again for this run of it
            self.pulled[k] = {}
        t0, marks = time.monotonic(), {}                 # where a start's time goes on this machine, one line per start in the journal
        self._step(k, "freeing its console port")
        ping = (self.recorder({"op": "ping"}) or {}) if self.recorder else {}
        up = bool(ping.get("ok"))
        if up:
            self._free_console(port, k)                  # an earlier run of it, or of another lab's device with this port, may still hold it
        wd = self.workdir(lab, node)
        first = first_boot(wd, e)                        # before anything of this start is in its folder
        os.makedirs(wd, exist_ok=True)
        mark = os.path.join(wd, DAY0_PENDING)
        if e.get("incoming") or e.get("seed"):           # it ran elsewhere: the mark of an earlier start that failed here would
            with contextlib.suppress(FileNotFoundError):  # call its next start its first boot, over the config it saved
                os.remove(mark)
            done = os.path.join(wd, DAY0_DONE)               # and so would the record of files that were never all put in
            with contextlib.suppress(OSError, ValueError, AttributeError):
                with open(done) as f:
                    cut = json.load(f).get("put") is False
                if cut:
                    os.remove(done)
        if first and not os.path.exists(mark):
            _write_text(mark, "{}")                              # a start that fails before the device runs is still a first boot
                                                                 # (one that failed before keeps its record: the files it wrote).
                                                                 # With files or not: they may be given meanwhile (Duet V-17)
        plan = console_plan(e, wd, up, self.qemu_version, wrap=native_console() if ping.get("native") else None)
        if screen:
            # its console port is the screen's, served by the master for desktop clients: nothing of this device listens on
            # it here. Its serial line still goes to the recorder (the boot's text, readiness), on no port; with no
            # recorder it goes nowhere
            if serial_none((e.get("qemu") or {}).get("options")):     # the family gives its guest no serial port: none, as it asks (D1-09)
                plan = {**plan, "serial": ["-serial", "none"], "attach": None}
            elif plan["attach"]:
                plan["attach"].pop("serve", None)
            else:
                plan["serial"] = ["-serial", "null"]
        for p in () if screen else sorted({port, plan["vpcs_port"]}):      # a device that just stopped lets go of its ports a moment later: wait for that, briefly
            if not self._wait_free(p):
                who = port_holder(p, self.run)
                raise LaunchError(f"console port {p} is in use on this machine" + (f": {who}" if who else ""))
        if plan["attach"]:                               # before the unit exists: the first byte finds the recorder there
            pattern = (e.get("engine") or {}).get("readiness")   # its type's readiness line (step 5c): the recorder looks for it
            r = self.recorder({"op": "attach", "lab": lab, "node": int(node), **plan["attach"], "boot": "same" if e.get("incoming") else "new",
                               **({"ready": pattern} if pattern else {}),
                               **({"record": e["record"]} if e.get("record") in (True, False) else {})})   # the lab's switch (CB-26)
            if not (r or {}).get("ok"):                  # no recorder after all: the device starts with today's console, unrecorded
                plan = console_plan(e, wd, False)
                if screen:
                    plan["serial"] = ["-serial", "null"]
        with self.lock:
            self.recorded.pop(k, None)
            if plan["attach"]:
                self.recorded[k] = True
        marks["console"] = time.monotonic()
        start_word = None                                # a command that starts the device once its interfaces are in place
        self._step(k, "getting its disk ready (image copy, synced disk)")
        self._older_aside(k, e, wd)                      # before anything here is made, fetched or touched: the dates still tell
        if e["type"] != "qemu":                         # a Move: what it kept (its config disk too) is here before day-0 is decided
            self._seed_data(k, e, wd)
            d0 = self._day0(k, e, wd, first)
        if e["type"] == "qemu":
            q = e["qemu"]
            if self.run is _run and not shutil.which(twinaxqemu.bin(f"qemu-system-{qemu_arch(q['arch'])}")):
                raise LaunchError("QEMU is not installed on this machine")      # said as what it is (Duet N-101)
            try:                                                 # its screen, when its console is one: sockets in its own folder
                display.clear(wd)                                # an earlier run's dead sockets are never this run's screen
                shown, info = display.qemu_args(e, wd, options=sanitize_options(q.get("options")),
                                                nic=NIC_ALIAS.get(q.get("nic") or "e1000", q.get("nic") or "e1000"),
                                                spice=screen == "spice" and self.display_caps(twinaxqemu.bin(f"qemu-system-{qemu_arch(q['arch'])}")).get("spice"),
                                                rdp_port=_any_free_port() if screen == "rdp" else None)
                display.write_info(wd, info)
            except (OSError, ValueError) as err:
                raise LaunchError(f"the device's screen could not be set up: {err}")
            try:
                base = self.cache.ensure("qemu", e["image"], [{"file": d["file"], "size": d.get("size")} for d in q["disks"]])
            except Exception as err:                             # ImageError: not enough disk, checksum, master unreachable
                raise LaunchError(str(err))
            self._still(k, e)
            paths = {}
            for d in q["disks"]:
                paths[d["file"]] = base[d["file"]] if d.get("cdrom") else self._overlay(wd, d["file"], self._plain(base[d["file"]]), k, e)
            first = first or first_boot(wd, e)          # its empty disks of another image went: nothing it had booted is left
            self._seed_data(k, e, wd)                   # after every synced disk is fetched: restored files (day0.img) seen by
            d0 = self._day0(k, e, wd, first)            # the disk sync before that would have ended the disks' seed (review 12-02)
            if d0.get("options"):                       # a config disk the family's own run options attach (`-cdrom config.iso`)
                q = {**q, "options": f"{q.get('options') or ''} {d0['options']}".strip()}
            resolve = self.machine_resolver(qemu_arch(q["arch"])) if q["arch"] in ("x86_64", "i386") else None
            if resolve and e.get("incoming") and MACHINE_OK.fullmatch(str(e.get("machine") or "")):
                resolve = (lambda m: lambda name: m)(e["machine"])     # a live move's target: the source's exact type, never ours
            drivers = None
            if isinstance(q.get("drivers"), dict):       # the Windows driver CD the master has: fetched like an image (L6g)
                try:
                    drivers = self.cache.ensure("firmware", l6g_firmware.DRIVER_IMAGE, [q["drivers"]])[q["drivers"]["file"]]
                except Exception as err:                 # the device starts without it and says so: a missing CD is no failed start
                    log.warning("device %s/%s: the Windows driver disk is not here: %s", lab[:8], node, err)
            changed = []
            sanitize_options(q.get("options"), changed)
            if changed:                                          # said once per start: what its family's options became here
                log.info("device %s/%s: its options as this QEMU takes them: %s", lab[:8], node, "; ".join(changed))
            nic = NIC_ALIAS.get(q.get("nic") or "e1000", q.get("nic") or "e1000")
            romsize = self.rom_size(qemu_arch(q["arch"]), nic) if NIC_OK.match(nic) and e.get("ports") and "romsize" in self.master_knows else None
            if e.get("incoming"):                        # a live move's target: the source's ROM size exactly (none from an agent
                romsize = int(e.get("romsize") or 0) or None    # before 12-07: its distribution's ROMs), never ours (review 12-07)
            inner = (plan.get("wrap") or []) + qemu_command({**e, "qemu": q}, paths, wd, resolve, incoming=bool(e.get("incoming")), serial=plan["serial"],
                                                            day0_disk=d0["disk"], drivers=drivers, romsize=romsize)
            if self._start_of(e) == "gate":
                inner = self._gated(wd, inner)
            machine = pin_machine(sanitize_options(q.get("options")), resolve)[1] if resolve else None
            if e.get("multivm"):                         # several VMs: the other parts' disks and lines; the unit runs their
                import l6d_multirun                      # supervisor, behind the same start gate (brief L6d)
                # its screen's arguments are the control part's QEMU's, never the supervisor's (they went last of the
                # supervisor's own line, and it refused to start: full review 12-06, B15)
                inner = l6d_multirun.prepare(self, k, e, wd, list(inner) + list(shown), resolve)
                shown = []
        elif e["type"] == "docker":
            machine = None
            rt_name, rt_path = ctr.runtime()
            if not rt_path:
                raise LaunchError("this machine has no container runtime (crun)")
            c = e.get("ctr") or {}
            try:
                got = self.cache.ensure("ctr", c["key"], c["files"])              # the image's files, as one archive from the master
            except Exception as err:
                raise LaunchError(str(err))
            tar = next(iter(got.values()))
            lower = os.path.join(os.path.dirname(tar), "rootfs")
            with self.plain_lock:
                lock = self._unpacking.setdefault(lower, threading.Lock())
            with lock:                                                            # two devices of one image: one unpacking. Its own
                why = ctr.unpack(tar, lower, self.run_tar)                        # lock and no 30 s limit: a large image takes minutes,
                                                                                  # and no other device's start waits behind it
            self._still(k, e)
            self._seed_data(k, e, wd)
            ce = {**e, "ctr": {**(e.get("ctr") or {}), "env": d0["env"] + list((e.get("ctr") or {}).get("env") or [])}} if d0["env"] else e
            why = why or ctr.prepare(ce, wd, lower, self.run)                     # its own disk layer, its network namespace, its config
            if why:
                raise LaunchError(why)
            self._day0_put(k, wd, d0)                                             # its day-0 files, inside its own disk layer
            try:
                os.remove(ctr.pid_path(ctr.name_of(lab, node)))                   # an earlier run's: never read as this one's
            except OSError:
                pass
            try:
                os.makedirs(ctr.PID_DIR, mode=0o755, exist_ok=True)               # /run is emptied at every boot
            except OSError as err:
                raise LaunchError(f"the folder for the container's process file cannot be made: {err}")
            # OCI create in the unit, OCI start once its interfaces are in place: the runtime's own two steps are the gate
            inner = ctr.create_argv(rt_name, rt_path, wd, ctr.name_of(lab, node), plan["sock"])
            display.write_info(wd, display.ctr_info(e, ctr.name_of(lab, node)))   # a screen inside its own network, or none
            start_word = ctr.start_argv(rt_path, ctr.name_of(lab, node))
        elif e["type"] == "iol":
            machine, runner = None, native_iol()
            if not runner:
                raise LaunchError("this machine has no IOL runner for its processor (twinax-iol)")
            try:
                got = self.cache.ensure("iol", "bin", e["iol"]["files"])          # the image and the user's licence file
                libs = self.cache.ensure("iol", "lib", e["iol"].get("libs") or [])
            except Exception as err:
                raise LaunchError(str(err))
            self._still(k, e)
            image = got[e["image"]]
            try:
                os.chmod(image, 0o755)
                shutil.copyfile(got["iourc"], os.path.join(wd, "iourc"))            # IOL reads its licence from where it runs
            except (OSError, KeyError) as err:
                raise LaunchError(f"the IOL image or its licence file cannot be used here: {err}")
            self._seed_data(k, e, wd)
            libdir = os.path.dirname(next(iter(libs.values()))) if libs else ""
            # IOL is told where its licence file is: with no HOME (a unit has none) it does not look in the folder it runs
            # in and says "Could not open iourc file" (found with the first real run, 2026-11-27)
            env = ([f"LD_LIBRARY_PATH={libdir}"] if libdir else []) + [f"IOURC={os.path.join(wd, 'iourc')}", f"HOME={wd}"]
            try:
                extra = iol_day0(wd, e, d0["argv"], first)
            except (OSError, ValueError) as err:
                if d0.get("files") or (e.get("day0") or {}).get("files"):          # never "applied" over a start that failed here
                    self.day0[k] = {"result": "failed", "reason": str(err)[:300], "boot": time.time(),
                                    "files": d0.get("files") or [f.get("name") for f in e["day0"]["files"] if isinstance(f, dict)]}
                raise LaunchError(f"its startup config could not be put in its NVRAM: {err}")
            inner = self._gated(wd, (plan.get("wrap") or []) + iol_command(e, image, runner, plan.get("wake") if runner_wakes(runner) else None,
                                                                        extra=extra))
        elif e["type"] == "dynamips":
            machine = None
            binary, _, has = dynrun.find()
            if not binary:
                raise LaunchError(f"this machine cannot run Dynamips routers: {has}")
            try:
                got = self.cache.ensure("dynamips", "bin", (e.get("dyn") or {}).get("files") or [])
                image = got[e["image"]]
            except KeyError:
                raise LaunchError(f"the router's image {e.get('image')} is not in its description")
            except Exception as err:
                raise LaunchError(str(err))
            try:
                # its startup configuration goes in at its first boot only (Dynamips writes it into the NVRAM before the
                # router boots): on every later start the NVRAM is the router's own, with what it saved since
                inner = self._gated(wd, dynrun.runner(e, dynrun.command(
                    e, binary, image, plan["vpcs_port"], bind="127.0.0.1" if plan["attach"] else "0.0.0.0",
                    extra=d0["argv"] if first else [], tap=lambda i: netmod.port_tap(e, i), has=has)))
            except dynrun.DynError as err:
                raise LaunchError(str(err))
        elif e["type"] in l6f_swnet.ALL:                # a built-in switch: its namespace and bridge (Ethernet kinds) are made
            machine = None                               # now, its ports by the wiring; the unit runs its console (and the FR/ATM switching)
            why = l6f_swnet.prepare(e, wd, self.run)
            if why:
                raise LaunchError(why)
            inner = l6f_swnet.command(e, wd, plan["vpcs_port"], listen_all=not plan["attach"])
        else:
            machine = None
            inner = vpcs_command(e, plan["vpcs_port"])
        # a screen's arguments go last of all: every card and disk of the image keeps its address, and what the screen adds
        # (an RDP console's own card) takes the next one. After whatever the command is wrapped in, they are still QEMU's
        inner = list(inner) + list(shown)
        marks["disk"] = time.monotonic()

        start = self._start_of(e)

        def wire():
            self._step(k, "wiring its network")
            if start == "own":                              # QEMU makes them: nothing here may make one under it
                missing = self.net.wait([netmod.port_tap(e, p["iface"]) for p in e.get("ports") or []], OWN_TAPS_S)
                if missing:
                    self.run(["systemctl", "stop", f"{unit_name(lab, node)}.service"])
                    raise LaunchError(f"the device did not make its network interfaces ({', '.join(missing)}): {self._last_words(k) or 'it ended'}")
            if not self.net.wire(e, self.mtu):
                with self.lock:
                    self.wired[k] = self._sig(e)
            marks["net"] = time.monotonic()

        def unit():
            self._still(k, e)
            self._step(k, "waiting for the service manager to start it")
            self.fresh.pop(k, None)                             # from here on they may be written
            if not d0.get("files"):                              # gone before it can run: nothing records its first boot later, and
                with contextlib.suppress(FileNotFoundError):     # an agent killed here must not take it for one that never ran
                    with open(mark, encoding="utf-8") as f:
                        marked.append(f.read())
                    os.remove(mark)
            rc, out = self._unit_start(unit_command(e, wd, inner, env if e["type"] == "iol" else (), slice_=self.lab_slice()))
            if rc != 0:
                never_ran()
                said = _tail(os.path.join(wd, "wrapper.txt"))      # what the runtime (or QEMU) said: a failed create says it there
                raise LaunchError(f"systemd could not start the device: {out.strip()[-200:]}" + (f"; it said: {said}" if said else ""))
            marks["unit"] = time.monotonic()
            started.append(True)

        # The unit is started before the interfaces are made where that can be done: the service manager is busy for 30 to
        # 50 ms after new network devices appear (server-1: a unit started right after five new interfaces took 31 to
        # 48 ms, 4.9 ms otherwise), and that wait was in front of every start. What runs in the unit must never claim an
        # interface while it is being made (QEMU_START above): it waits for one word (gate), or makes them itself (own).
        # A VPCS and the target of a live move are wired first: the target is on its networks before the device arrives.
        gated = start == "gate"
        order = ("net", "unit") if start == "wire" else ("unit", "net")
        started, marked, ran = [], [], start not in ("gate", "wire") and not start_word     # ran: its program may have begun

        def never_ran():
            if first and marked:                                 # as it was, with what it records (an NVRAM day-0 wrote)
                _write_text(mark, marked[0])
        try:
            for step in order:
                (unit if step == "unit" else wire)()
            if start_word:
                rc, out = self.run(start_word)
                if rc != 0:
                    raise LaunchError(f"the container could not be started: {out.strip()[-200:]}")
                ran = True
                self._netns_lines(k, d0)
            elif gated and not self._go(os.path.join(wd, "go")):
                raise LaunchError("the device's unit never came to wait for its start word")
            ran = True
        except BaseException:
            # its unit runs and the device never got its start word (a failed wiring, a refused start): never left like that,
            # a created container would read "running" with no program in it (review 1, item 1)
            if started:
                self._unit_stop(f"{unit_name(lab, node)}.service")
                if not ran:                                      # its unit only waited for the word (Duet V-17)
                    with contextlib.suppress(OSError):
                        never_ran()
            if e["type"] in l6f_swnet.ETHERNET:              # its namespace and bridge are made before its unit: without the
                try:                                         # unit's ExecStopPost they kept switching (full review 12-06, B4)
                    l6f_swnet.cleanup(e, self.run)
                except Exception as err:
                    log.warning("device %s/%s: its switch could not be taken down: %s", lab[:8], node, err)
            raise
        last, parts = t0, []
        for name in ("console", "disk", *order):
            parts.append(f"{name} {round((marks[name] - last) * 1000)}"); last = marks[name]
        log.info("device %s/%s launched in %d ms (%s)", lab[:8], node, round((last - t0) * 1000), ", ".join(parts))
        self._day0_done(k, wd, d0)
        self._netns_said(k, d0)
        with self.lock:
            self.states[k] = {"state": "starting", "reason": "", "launched": True}
            if machine and machine not in ("pc", "q35"):     # an alias that could not be resolved is not a type a live move can rely on
                self.states[k]["machine"] = machine
            if e["type"] == "qemu" and not e.get("multivm") and romsize:   # the cards' ROM size it runs with, for a live move
                self.states[k]["romsize"] = int(romsize)                     # (unsaid: its QEMU's own)
            if (e.get("qemu") or {}).get("cpu_mask"):
                self.states[k]["cpu_mask"] = list(e["qemu"]["cpu_mask"])

    @staticmethod
    def _start_of(e):
        """gate | wire | own: how this device's unit and its interfaces are kept apart at the start (QEMU_START)."""
        if not UNIT_FIRST or e.get("incoming"):
            return "wire"
        if e["type"] in ("docker", "iol", "dynamips"):
            return "gate"                                   # a container must find its interfaces at its first instant
        return QEMU_START if e["type"] == "qemu" else "wire"

    @staticmethod
    def _gated(wd, inner):
        """The device's command, made to wait for one word before it starts. Its unit is started BEFORE its interfaces are
        made (the service manager is slow right after new network devices appear: 31 to 48 ms on server-1 against 5),
        and the command inside waits on a pipe for the word that they are in place (`_go`). So a container still finds
        its interfaces at its first instant, and an IOL runner the taps the launcher made (they outlive its worker).
        Never for ever: with no word in GO_WAIT_S the unit ends by itself."""
        if not UNIT_FIRST:
            return list(inner)
        gate = os.path.join(wd, "go")
        try:
            os.remove(gate)
        except OSError:
            pass
        os.mkfifo(gate, 0o600)
        return ["sh", "-c", f'timeout {GO_WAIT_S} cat "$0" > /dev/null && exec "$@"', gate, *inner]

    @staticmethod
    def _go(gate, wait_s=5.0):
        """Say the start word to the runtime waiting in the container's unit (see _launch). It may not be listening yet
        (the unit was started a few milliseconds ago): tried until it is. -> False when nobody came to listen."""
        end = time.monotonic() + wait_s
        while True:
            try:
                fd = os.open(gate, os.O_WRONLY | os.O_NONBLOCK)
            except OSError:
                if time.monotonic() >= end:
                    return False
                time.sleep(0.001)
                continue
            try:
                os.write(fd, b"go\n")
            except OSError:
                pass
            finally:
                os.close(fd)
            return True

    def _plain(self, path):
        """The file a device's disk is layered on: the cached image itself, or an uncompressed copy of it kept beside it.
        A compressed qcow2 (most appliance images are) makes a current QEMU inflate a whole cluster again for every small
        read: one image booted in 24 s from the compressed file and 13 s from the copy, same QEMU (2026-11-23). The copy is
        made once per image and machine, beside the start that first needs it (a large image takes minutes: that start
        and every other one go on from the original, and the next start of a device moves its disk onto the copy, see
        _overlay); if it cannot be made (no room), the devices go on from the original as before."""
        plain = path + PLAIN_SUFFIX
        try:
            st = os.stat(path)
            # a copy newer than its image's last change: a replaced image (a hard link keeps the old file's mtime, older
            # than the copy) has a new change time, so its old copy is never taken for it (audit 12-13, A3-02)
            if os.stat(plain).st_mtime >= max(st.st_mtime, st.st_ctime):
                return plain
        except OSError:
            pass
        with self.plain_lock:
            lock = self._unpacking.setdefault(plain, threading.Lock())
        if not lock.acquire(blocking=False):
            return path                                   # another start is making it now
        if not self.threaded:                             # a test's launcher: made here, in order
            try:
                return self._make_plain(path, plain)
            finally:
                lock.release()

        def make():
            try:
                self._make_plain(path, plain)
            except Exception as e:
                log.warning("the uncompressed copy of %s was not made: %s", os.path.basename(path), e)
            finally:
                lock.release()
        threading.Thread(target=make, name="plain-copy", daemon=True).start()
        return path

    def _make_plain(self, path, plain):
        """Makes `plain` from `path` (no 30 s limit: a large image takes minutes, and the default ended every one of them,
        at every start: audit 12-13, A3-03). A copy that failed is not tried again for the same file. -> the file to use."""
        try:
            st = os.stat(path)
            me = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        except OSError:
            me = None                                     # qemu-img says what it is
        if me is not None and self._plain_failed.get(plain) == me:
            return path
        rc, out = self.run([twinaxqemu.bin("qemu-img"), "check", "--output=json", path])
        try:
            packed = int(json.loads(out).get("compressed-clusters") or 0)
        except (ValueError, TypeError, AttributeError):
            packed = 0
        if not packed:
            return path
        rc, out = self.run([twinaxqemu.bin("qemu-img"), "measure", "--output=json", "-O", "qcow2", path])
        try:
            need, dev = int(json.loads(out)["required"]), os.stat(os.path.dirname(path)).st_dev
            fs = os.statvfs(os.path.dirname(path))
        except (ValueError, KeyError, TypeError, OSError):
            need = dev = None
        if need is not None:
            with self.plain_lock:                    # never fill the disk for a faster boot: copies made at once count
                if fs.f_bavail * fs.f_frsize - self._plain_reserved.get(dev, 0) < need + PLAIN_ROOM:   # each other (review
                    return path                                                                       # of the 12-13 fixes)
                self._plain_reserved[dev] = self._plain_reserved.get(dev, 0) + need
        try:
            return self._convert_plain(path, plain, me)
        finally:
            if need is not None:
                with self.plain_lock:
                    self._plain_reserved[dev] -= need

    def _convert_plain(self, path, plain, me):
        part = plain + ".part"
        rc, out = self.run_long([twinaxqemu.bin("qemu-img"), "convert", "-O", "qcow2", path, part])
        if rc != 0 or not os.path.exists(part):
            self._plain_failed[plain] = me
            try:
                os.remove(part)
            except OSError:
                pass
            return path
        try:                                              # the image replaced while it was read: a copy of the old one, newer than
            st = os.stat(path)                            # the new one, would be taken for its copy at every later start (A-N2)
            now = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        except OSError:
            now = None
        if now is None or now != me:
            with contextlib.suppress(OSError):
                os.remove(part)
            return path
        _synced(part)                                     # on the disk before it has its name: a power cut left a holed copy that
        os.replace(part, plain)                           # every device of the image was then built on (Duet A-206)
        self._plain_failed.pop(plain, None)
        return plain

    def _last_words(self, k):
        """What a device that ended said last: the last line of its unit's own output (QEMU's error), else the last line on
        its console. An IOL device and a container print there and nowhere else: an IOL the licence does not cover ended
        with no reason at all ("stopped on its own"), its "IOU License Error: invalid license" unread in the record."""
        why = _tail(os.path.join(self.workdir(*k), "wrapper.txt"))
        if why or not self.recorder:
            return why
        try:
            ask = {"op": "read", "lab": k[0], "node": int(k[1]), "offset": 0, "limit": 8192}
            r = self.recorder(ask) or {}
            size = next((int(b.get("bytes") or 0) for b in r.get("info") or [] if b.get("n") == r.get("boot")), 0)
            if size > 8192:                                      # a long boot: its end, not its beginning
                r = self.recorder({**ask, "offset": size - 4096}) or {}
            import base64
            text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x08\x0b-\x1f\x7f]", "", base64.b64decode(r.get("data") or "").decode(errors="replace"))
            lines = [l.strip() for l in text.split("\n") if l.strip()]
            return lines[-1][-200:] if lines else ""
        except Exception:
            return ""

    def _format(self, base):
        """The format of a base image, asked of qemu-img once per file (and again when the file changed): it was asked on
        every first start of every device of that image."""
        try:
            st = os.stat(base)
            key = (base, st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        if key is None or key not in self._fmt:
            if self.native_disk and (qcow2.info(base) or {}).get("format") == "qcow2":     # its header says so: no process
                self._fmt = {k: v for k, v in self._fmt.items() if k[0] != base}
                if key is not None:
                    self._fmt[key] = "qcow2"
                return "qcow2"
            rc, out = self.run([twinaxqemu.bin("qemu-img"), "info", "--output=json", base])
            try:
                fmt = json.loads(out).get("format") or "qcow2" if rc == 0 else "qcow2"
            except ValueError:
                fmt = "qcow2"
            if key is None or rc != 0:
                return fmt
            self._fmt = {k: v for k, v in self._fmt.items() if k[0] != base}
            self._fmt[key] = fmt
        return self._fmt[key]

    def _day0(self, k, e, wd, first):
        """The device's day-0 files for this start -> {"disk": (path, fmt, bus) | None, "argv": [...], "env": [...], "put": [...]}.
        At its first boot each file goes the way its type says (a config disk, a file in its folder, a file inside a
        container, environment lines). On every later start nothing is written again (it keeps what it booted with), but
        what it booted with stays with it (review 1, items 6 and 7): the same config disk, read-only, recorded in
        .day0-done and never rebuilt; a container's environment lines, from the spec each time; a file's arguments while
        the device saved nothing of its own (IOL: no NVRAM yet). A file that cannot be given fails the start with the
        reason: never a start without it.
        A device family's config disk (cfgrunner.py on the master; the spec's `disk`): `format: iso9660` is written here
        (cfgdisk.iso_image, folders and `dirs` included); `image` = the file's name in the device's folder when the
        family's own run options name it (config.iso), with `options` = the run options that go with it (out["options"]);
        `boots: first` = given at the first boot only (the device's own NVRAM has it afterwards); a file marked `always`
        is on a named disk at every start (a Catalyst 9000V's profile). A file `at: workdir` is put in the device's own
        folder (a VPCS's startup.vpc); `how: netns` lines run in a container's network at every start (out["netns"])."""
        files = [f for f in ((e.get("day0") or {}).get("files") or []) if isinstance(f, dict) and (f.get("text") or f.get("b64") or f.get("empty"))]
        out = {"disk": None, "argv": [], "env": [], "put": [], "options": "", "netns": []}
        spec_disk = (e.get("day0") or {}).get("disk") or {}
        image = _disk_image(spec_disk, e)
        out["netns"], out["netns_refused"] = _netns_of(e, files), _netns_refused_of(e)
        env_now = [l.strip() for f in files if f.get("how") == "env" and e["type"] == "docker"
                   for l in _body(f).decode("utf-8", "replace").splitlines() if "=" in l and not l.lstrip().startswith("#")]
        if not first:
            try:
                with open(os.path.join(wd, DAY0_DONE)) as f:
                    kept = json.load(f)
            except (OSError, ValueError):
                kept = {}
            out["env"] = env_now or [str(x) for x in kept.get("env") or []]
            needs = [os.path.join(wd, p) for p in kept.get("needs") or []]
            if kept.get("argv") and all(os.path.exists(p) for p in needs) and not any(_saved_nvram(wd, n) for n in os.listdir(wd)):
                out["argv"] = [str(x).replace("{wd}", wd) for x in kept["argv"]]
            disk = kept.get("disk")
            fresh = kept.get("booted") is False                  # given at a start that never got going: still its first boot
            again = fresh or (kept.get("boots") or spec_disk.get("boots")) != "first"
            every = {str(f.get("path") or f["name"]): _body(f) for f in files if f.get("how") == "disk" and f.get("always")}
            if every and image and e["type"] == "qemu" and not fresh:
                # built BEFORE the disk below is looked for: after a Move the named disk is not here yet, and its run options
                # were dropped with it (a Catalyst 9000V without its profile; full review 12-06, B6)
                try:                                             # what the family reads at every boot, on its named disk again (the
                    cfgdisk.build(every, spec_disk.get("label") or "cidata", spec_disk.get("format") or "vfat",     # saved config
                                  os.path.join(wd, image), exact_label=bool(spec_disk.get("exact_label")),          # was its first boot's)
                                  table=spec_disk.get("table"))
                except (OSError, ValueError, cfgdisk.DiskError) as err:
                    self.day0[k] = {"result": "failed", "reason": str(err)[:300], "files": sorted(every), "boot": time.time()}
                    raise LaunchError(f"its config disk could not be made: {err}")
            if isinstance(disk, list) and len(disk) == 3 and e["type"] == "qemu" and again:
                path = os.path.join(wd, str(disk[0]))
                if os.path.isfile(path) and not kept.get("image"):
                    out["disk"] = (path, disk[1], disk[2])        # the same file it booted with, every start
                elif os.path.isfile(path):
                    out["options"] = str(kept.get("options") or "")   # a named disk: the run options that go with it
            if files and kept.get("booted") is False:
                # given at a start that never got going (a container's files are in its own layer): this start is its
                # first boot with them, never "it booted before" (review 2 of the merge, item 4)
                out["files"] = [str(x) for x in kept.get("files") or [f["name"] for f in files]]
                self.day0[k] = {"result": "applied", "files": out["files"], "boot": time.time(),
                                "reason": "its files are in; it has not booted yet"}
            elif files and out["argv"] and e["type"] == "iol":   # given again: no saved NVRAM (a Dynamips start drops argv when not first)
                self.day0[k] = {"result": "applied", "files": [str(x) for x in kept.get("files") or [f["name"] for f in files]],
                                "boot": time.time(), "reason": "it had saved nothing of its own: its startup config is given again"}
            elif files:
                self.day0[k] = {"result": "skipped", "boot": time.time(),
                                "reason": "it booted before with its own disk: day-0 files reach it at its next first boot (after a wipe)"
                                          + ("; its config disk stays attached" if out["disk"] else "")}
            return out
        if not files:
            return out
        names = [f["name"] for f in files]
        try:
            disk, needs, own = {}, [], dict(_pending(wd).get("own") or {})   # an IOL NVRAM day-0 wrote stays day-0's (recheck 1)
            for f in files:
                how, body = f.get("how"), _body(f)
                if how == "disk":
                    if e["type"] != "qemu":
                        raise ValueError(f"{f['name']}: a config disk is for QEMU devices")
                    disk[str(f.get("path") or f["name"])] = body
                elif how == "env":
                    if e["type"] != "docker":
                        raise ValueError(f"{f['name']}: environment lines are for containers")
                elif how == "netns":
                    if e["type"] != "docker":
                        raise ValueError(f"{f['name']}: network lines are for containers")
                elif how == "file" and f.get("at") == "workdir":
                    if e["type"] == "docker" or not OWN_FILE_OK.match(str(f.get("path") or "")):
                        raise ValueError(f"{f['name']}: not a file a device reads from its own folder")
                    dest = _inside(wd, f["path"])                        # where the device itself looks (VPCS: startup.vpc)
                    if os.path.lexists(dest) and not _own_file(wd, f["path"], dest):
                        raise ValueError(f"{f['name']}: the device already has a file of that name")
                    own[f["path"]] = _digest(body)                       # recorded before it is written: a start that fails
                    _write_text(os.path.join(wd, DAY0_PENDING), json.dumps({**_pending(wd), "own": own}))   # after this may
                    _write_text(dest, body)                                                                 # write it again
                elif how == "file":
                    if e["type"] == "docker":
                        out["put"].append((f["path"], body))             # into its own disk layer once it is made
                        continue
                    dest = _inside(os.path.join(wd, DAY0_FILES), f["path"])   # day0/: copied with the device's own data on a Move
                    _write_text(dest, body)
                    needs.append(os.path.relpath(dest, wd))
                    out["argv"] += [a.replace("{file}", dest) for a in f.get("argv") or []]
                else:
                    raise ValueError(f"{f['name']}: day-0 files are not typed into a console by this builder")
            out["env"] = env_now
            rec = {"files": names, "argv": [a.replace(wd, "{wd}") for a in out["argv"]], "env": out["env"], "needs": needs,
                   **({"own": own} if own else {})}
            if disk:
                d = spec_disk
                path, fmt = cfgdisk.build(disk, d.get("label") or "cidata", d.get("format") or "vfat", os.path.join(wd, image or DAY0_IMG),
                                          dirs=[str(x) for x in d.get("dirs") or []], exact_label=bool(d.get("exact_label")),
                                          table=d.get("table"))
                bus = d.get("bus") if d.get("bus") in ("ide", "virtio") else None
                if image:                                                # the family's own run options attach it, by its name
                    out["options"] = str(d.get("options") or "")
                    rec.update(image=True, options=out["options"])
                else:
                    out["disk"] = (path, fmt, bus)
                rec["disk"] = [image or DAY0_IMG, fmt, bus]
                if d.get("boots") == "first":
                    rec["boots"] = "first"
            _write_text(os.path.join(wd, DAY0_PENDING), json.dumps(rec))
        except (OSError, ValueError, cfgdisk.DiskError) as err:
            self.day0[k] = {"result": "failed", "reason": str(err)[:300], "files": names, "boot": time.time()}
            raise LaunchError(f"its day-0 files could not be given to it: {err}")
        out["files"] = names
        return out

    def _netns_lines(self, k, d0):
        """A container's saved network lines (`ip addr add ...`), run in its own network namespace once it runs: at every
        start, since a namespace keeps nothing. Only `ip` on its own network (netns_line_ok), its words as they are (no
        shell); a line that is not, or that the kernel refuses, never ends the start: it is said (_netns_said)."""
        bad = [f"{l} (not a line twinax runs)" for l in d0.get("netns_refused") or []]
        for line in d0.get("netns") or []:
            words = netns_line_ok(line)
            if not words:
                bad.append(f"{line[:80]} (not a line twinax runs)")
                continue
            rc, said = self.run(["ip", "netns", "exec", ctr.name_of(*k), *words])
            if rc != 0:
                bad.append(f"{line[:80]} ({said.strip()[-80:]})")
        d0["netns_bad"] = bad
        rt_name, rt_path = ctr.runtime()            # which run of the container they went into: an adoption runs them only when
        pid = (self._crun_state(rt_path, ctr.name_of(*k)) or {}).get("pid") if rt_path else None    # that is not this one
        if pid:
            try:
                _write_text(os.path.join(self.workdir(*k), NETNS_RAN), json.dumps({"pid": pid}))
            except OSError as err:
                log.warning("device %s/%s: its network lines' record could not be written: %s", k[0][:8], k[1], err)

    def _netns_said(self, k, d0):
        """The device's day-0 note for its network lines: given at this start (a later start of a container reads
        "skipped" for its files: its lines still ran), with every line that was not taken."""
        was = self.day0.get(k) or {}
        if not (d0.get("netns") or d0.get("netns_refused")) or was.get("result") == "failed":
            return                                           # nothing to say, or what failed before is what is said
        bad = d0.get("netns_bad") or []
        self.day0[k] = {"result": "applied", "files": sorted(set(was.get("files") or []) | {"network"}), "boot": was.get("boot") or time.time(),
                        **({"reason": ("network lines not taken: " + "; ".join(bad))[:300]} if bad else {})}

    def _day0_put(self, k, wd, d0):
        """A container's day-0 files, written inside its root (its own copy-on-write layer keeps them across stops).
        .day0-done says "put": false before the first write and true after the last: a start that stopped between them
        (a write failed, the agent ended) gives them all again at its next start (first_boot), never "booted before"
        with half of them. Once all are in, a start that fails later (its wiring, the runtime's start word) or an agent
        restart before the start word (_adopt_created) never gives them again over the layer, and its status stays true."""
        if d0.get("files"):
            self._day0_record(k, wd, d0["files"], booted=False, put=False)
        try:
            for rel, body in d0["put"]:
                _write_text(_inside(os.path.join(wd, "rootfs"), rel), body)
        except (OSError, ValueError) as err:
            self.day0[k] = {"result": "failed", "reason": str(err)[:300], "files": d0.get("files") or [], "boot": time.time()}
            raise LaunchError(f"its day-0 files could not be given to it: {err}")
        if d0.get("files"):
            self._day0_record(k, wd, d0["files"], booted=False, put=True)

    def _day0_done(self, k, wd, d0):
        """Launched with them: the files are its own now, and a later start never gives them again. If that cannot be
        recorded (review 1, item 10) the device is stopped and the start fails: an unrecorded first boot would give them
        again over what it changed."""
        if not d0.get("files"):
            return
        self._day0_record(k, wd, d0["files"], booted=True)

    def _day0_record(self, k, wd, files, booted, put=True):
        """.day0-done from the start's record (.day0-pending, or the .day0-done of a start that put them in and never got
        going), with booted = whether the device launched with them and put = whether all its files are in. Cannot be
        written: the device is stopped and the start fails; except a flip to booted of files already recorded as given
        (booted false): that is logged and the running device stays (an unrecorded flip only changes the next status)."""
        pending, done = os.path.join(wd, DAY0_PENDING), os.path.join(wd, DAY0_DONE)
        rec, given = None, False
        for p in (pending, done):
            try:
                with open(p) as f:
                    rec = json.load(f)
                given = p == done and isinstance(rec, dict) and rec.get("booted") is False and rec.get("put") is not False
                break
            except (OSError, ValueError):
                continue
        rec = {**(rec if isinstance(rec, dict) else {"files": list(files)}), "booted": bool(booted), "put": bool(put)}
        try:
            _write_text(done, json.dumps(rec))
        except OSError as err:
            if booted and given:
                log.warning("device %s/%s: its first boot with its day-0 files could not be recorded (%s): it runs on", k[0][:8], k[1], err)
                self.day0[k] = {"result": "applied", "files": list(files), "boot": time.time()}
                return
            self.run(["systemctl", "stop", f"{unit_name(*k)}.service"])
            self.day0[k] = {"result": "failed", "reason": f"its first boot could not be recorded: {err}", "files": list(files), "boot": time.time()}
            raise LaunchError(f"its first boot could not be recorded ({err}): it was stopped, so its day-0 files are never given twice")
        try:
            os.remove(pending)
        except OSError:
            pass
        if not put:
            return                                           # the writes are to come: the status is said once they are in
        self.day0[k] = {"result": "applied", "files": list(files), "boot": time.time(),
                        **({} if booted else {"reason": "its files are in; it has not booted yet"})}
        if booted:
            log.info("device %s/%s: day-0 files given at its first boot (%s)", k[0][:8], k[1], ", ".join(files))

    def _day0_started(self, k):
        """A device started by _adopt_created (created before an agent restart, never started): its files, put in at that
        start, are booted with now."""
        try:
            with open(os.path.join(self.workdir(*k), DAY0_DONE)) as f:
                rec = json.load(f)
        except (OSError, ValueError):
            return
        if isinstance(rec, dict) and rec.get("booted") is False and rec.get("put") is not False:
            self._day0_record(k, self.workdir(*k), [str(x) for x in rec.get("files") or []], booted=True)

    def _older_aside(self, k, e, wd):
        """own_older: the whole set is put aside (never deleted) in one step before the start looks for its files, which then
        takes the copy for each, as on a machine that has none. Cut half-way, the rest is still older: the next start goes on."""
        copies = e.get("seed_if_older") or {}
        if not copies or e.get("incoming") or not self.seeder:
            return
        try:
            if not own_older(e, wd, self.skew):
                return
            for path in _own_disks(wd):
                if not _from_copy(copies, path) and any(os.path.splitext(n)[0] + ".qcow2" == os.path.basename(path) for n in copies):
                    self._aside(path, k)
            plan = syncmod.data_plan(e, wd)
            if plan and syncmod.DATA in copies and not syncmod.half_taken(wd) and not _from_copy(copies, os.path.join(wd, ".data")) and \
                    syncmod.data_signature(*plan) not in (None, syncmod.EMPTY):
                self._data_aside(k, plan)
        except OSError as err:
            raise LaunchError(f"its older files here could not be read or put aside: {err}")

    def _aside_if_not_seed(self, path, tag, k):
        """A Move asks for the master's copy, and this machine still holds a copy of its own (the device ran here before and
        moved away). Kept only when it is that very copy, taken here from this seed (and what the device wrote since): any
        other is older than the master's, so it is set aside as <name>.before-move-<time>, never deleted, and the seed is taken.
        Its upload would otherwise have replaced the master's newer copy (review 12-03 round 3, item 2). A master that does
        not name its copy (before 0.7.16): the local copy stays, as before (_older_aside has judged one it has no name for)."""
        if not tag or _seed_mark_of(path) == tag:
            return
        self._aside(path, k)

    def _aside(self, path, k):
        aside = f"{path}.before-move-{int(time.time())}"
        os.replace(path, aside)
        _seed_mark(path, None)
        log.warning("device %s/%s: its older copy here is kept as %s; it starts from the server's copy (a Move)",
                    (k or ("?",))[0][:8], (k or (None, "?"))[1], os.path.basename(aside))

    def _seed_data(self, k, e, wd):
        """A Move of an IOL device or a container (the entry says `seed`): what it kept (saved configuration, its own layer)
        is fetched from the master's last copy before its first start here. Only when it has nothing of its own here:
        what is here is never overwritten. Never a fresh start in silence: a copy that cannot be had fails the start. Half a
        copy (its unpacking was cut) is nothing of the device's own: it goes, and the copy is fetched again."""
        plan = syncmod.data_plan(e, wd)
        if not plan:
            return
        taking = os.path.join(wd, syncmod.TAKING)
        if syncmod.half_taken(wd):
            if syncmod.DATA not in (e.get("seed") or []) or not self.seeder:
                raise LaunchError("what it had saved was being copied here from the server when that was cut, and the server has no such "
                                  "copy to give now: start it on the machine it ran on, or wipe it to start it fresh")
            try:
                self._data_drop(plan)
            except OSError as err:
                raise LaunchError(f"half of a copy of what it had saved is here and could not be removed: {err}")
        if syncmod.DATA not in (e.get("seed") or []) or not self.seeder:
            return
        tag, mark = (e.get("seed_of") or {}).get(syncmod.DATA), os.path.join(wd, ".data")
        try:
            here = syncmod.data_signature(*plan) not in (None, syncmod.EMPTY)
        except OSError as err:                            # unreadable: never taken for "nothing here" (audit M-23)
            raise LaunchError(f"its saved files here cannot be read: {err}")
        if here:                                          # files of its own here: kept when they are this seed's (and what it
            if not tag or _seed_mark_of(mark) == tag:     # wrote since) or the master names no copy; an older set is put
                return                                    # aside, never deleted (review 12-03 round 3, item 2)
            self._data_aside(k, plan)
        part = os.path.join(wd, "data.tar.part")
        try:
            self.seeder(k[0], k[1], syncmod.DATA, part)
            with open(taking, "w"):                       # until the copy is whole and marked: cut before that, it is none (W1)
                pass
            why = syncmod.data_restore(part, plan[0], plan[1], self.run_tar)
        except Exception as err:
            why = str(err)
        finally:
            try:
                os.remove(part)
            except OSError:
                pass
        if why:
            raise LaunchError(f"could not fetch what the device had saved from the master: {why}")
        try:
            _seed_mark(mark, _tag_of(e, syncmod.DATA))
        except LaunchError:                               # not written: the files go now (the older set stays aside) and the next
            try:                                          # start fetches again (round 6, item 4); if they cannot go, the note
                self._data_drop(plan)                     # stays and that start drops them as half a copy (W1)
                os.remove(taking)
            except OSError:
                pass
            raise
        try:
            os.remove(taking)
        except OSError as err:                            # never run with it there: the next start would drop what it wrote
            raise LaunchError(f"what it had saved was fetched from the server, but that could not be noted ({err})")
        root, names = plan                                # the copy is in place and marked: older set-aside copies may go
        _drop_older_asides(root if names is None else os.path.join(root, ""))
        log.info("device %s/%s: starts from the server's copy of what it had saved", k[0][:8], k[1])

    @staticmethod
    def _data_drop(plan):
        root, names = plan
        if names is None:
            if os.path.lexists(root):
                shutil.rmtree(root)
            return
        for f in syncmod.data_files(root, names):
            p = os.path.join(root, f)
            shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.remove(p)

    def _data_aside(self, k, plan):
        """The device's own older files, out of the way of the master's copy: a container's whole layer renamed, an IOL
        device's (or a config disk's) files moved into .before-move-<time>/ beside them."""
        root, names = plan
        stamp = int(time.time())
        if names is None:
            durable.moved(root, f"{root}.before-move-{stamp}")
            where = f"{os.path.basename(root)}.before-move-{stamp}"
        else:
            where = f".before-move-{stamp}"
            os.makedirs(os.path.join(root, where), exist_ok=True)
            for f in syncmod.data_files(root, names):
                os.replace(os.path.join(root, f), os.path.join(root, where, f))
        log.warning("device %s/%s: what it had saved here before is kept as %s; it starts from the server's copy (a Move)",
                    k[0][:8], k[1], where)

    def _own_backing(self, path, name, was, base):
        """LaunchError when a device's disk reads a file that is no disk image: its header names its backing file (`was`), and
        a guest that once wrote its own overlay's header could name any host file there (Duet's round 3, D-N1). Allowed: its
        image, a file of an image folder (.../qemu/<image>/<file>: an older install's too) and one of the device's own folder.
        An external data file is never ours."""
        bad = qcow2.external_data(path)
        if was and not bad and was not in (base, base.removesuffix(PLAIN_SUFFIX)):
            own = os.path.dirname(os.path.realpath(path))
            real = os.path.realpath(os.path.join(own, was))
            bad = bool(re.match(r"[A-Za-z][A-Za-z0-9+.\-]*:", was)) or not (os.path.dirname(real) == own or re.search(r"/qemu/[^/]+/[^/]+$", real))
        if bad:
            raise LaunchError(f"its disk {name} reads a file that is not a disk image of this server: wipe the device to start it fresh")

    def _same_image(self, name, was, base):
        """LaunchError when a disk was made from another image than the device has now: its saved blocks fit only the image
        they were written over. It ran on over the old one in silence here, and was laid over the new one on the first other
        machine: a mix of two disks (final audit, Duet A-607). An image folder with another name and the same file passes."""
        old, new = qcow2.image_of(was), qcow2.image_of(base)
        if not old or not new or old == new:
            return

        def sha(p):
            try:
                with open(str(p).removesuffix(PLAIN_SUFFIX) + ".sha256") as f:
                    return json.load(f).get("sha256")
            except (OSError, ValueError, AttributeError):
                return None
        if sha(was) and sha(was) == sha(base):
            return
        raise LaunchError(f"its disk {name} was made from the image {old}, and the device now has {new}: wipe it to start "
                          f"from {new}, or choose {old} again (if its folder was renamed, give it that name back)")

    def _overlay(self, wd, name, base, k=None, e=None):
        """Per-device copy-on-write disk over the cached base image; kept across stops, deleted by a wipe.
        A Move from a dead machine (the entry says `seed`) first fetches the master's last synced copy of it."""
        path = os.path.join(wd, os.path.splitext(name)[0] + ".qcow2")
        if e and e.get("incoming") and os.path.exists(path):      # the target of a live move must start empty: the source's disk is mirrored over it
            os.remove(path)
            _seed_mark(path, None)
        if e and not e.get("incoming") and name in (e.get("seed") or []) and self.seeder and os.path.exists(path):
            self._aside_if_not_seed(path, ((e.get("seed_of") or {}).get(name)), k)
        if os.path.exists(path):
            self._own_backing(path, name, None, base)
            head = qcow2.info(path) if self.native_disk else None      # read from its header: no qemu-img process at every start
            if head is not None and head["backing"]:
                was = head["backing"]
            else:                                                     # not read here, or no backing: qemu-img is asked
                rc, out = self.run([twinaxqemu.bin("qemu-img"), "info", "--output=json", path])
                try:
                    got = json.loads(out) if rc == 0 else {}
                except ValueError:
                    got = {}
                was = got.get("backing-filename")
                readable = (head is not None) or (rc == 0 and got.get("format") == "qcow2")
                if self.native_disk and rc != 127 and not readable:
                    try:
                        size = os.path.getsize(path)
                    except OSError:
                        size = None
                    if size is None or size > 4 * qcow2.CLUSTER:
                        # it may hold what the guest wrote: never replaced by an empty disk (that blank disk would then be
                        # synced over the master's copy, review 2 item 1); the start fails and the file stays as it is
                        raise LaunchError(f"its disk {name} cannot be read as a qcow2 disk: left as it is")
                    # too small to hold any guest data (a write cut short before its first data cluster): made again,
                    # the old file kept beside it
                    aside = f"{path}.unreadable-{int(time.time())}"
                    os.replace(path, aside)
                    log.warning("device %s/%s: its disk %s (%d bytes) is not readable as a qcow2 disk: kept as %s, a new one is made",
                                (k or ("?",))[0][:8], (k or (None, "?"))[1], name, size, os.path.basename(aside))
                    return self._overlay(wd, name, base, k, e)
            self._own_backing(path, name, was, base)
            try:
                self._same_image(name, was, base)
            except LaunchError:
                if name in ((e or {}).get("seed") or []) or not qcow2.blank(path):
                    raise
                others = [os.path.join(wd, os.path.splitext(d["file"])[0] + ".qcow2") for d in ((e or {}).get("qemu") or {}).get("disks") or [] if not d.get("cdrom")]
                if k and all(qcow2.blank(p) for p in others if os.path.exists(p)):      # nothing written anywhere: the next boot is
                    _write_text(os.path.join(wd, DAY0_PENDING), "{}")                   # the first, with its startup config (Duet V-47)
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(os.path.join(wd, DAY0_DONE))
                os.remove(path)                                       # made for a start that never got going, nothing in it: no
                return self._overlay(wd, name, base, k, e)            # disk of that other image (Duet V-24)
            def point(fmt):                                          # only the pointer moves; refused, the disk stays as it is
                rc, out = self.run([twinaxqemu.bin("qemu-img"), "rebase", "-u", "-b", base, "-F", fmt, path])
                if rc != 0:
                    log.warning("device %s/%s: its disk %s still names %s, not %s: %s", (k or ("?",))[0][:8], (k or (None, "?"))[1],
                                name, was, base, str(out).strip()[-200:])
            if was and was != base and was + PLAIN_SUFFIX == base:      # made before the uncompressed copy existed: same content
                point("qcow2")
            elif qcow2.image_of(was) and qcow2.image_of(base) and qcow2.image_of(was) != qcow2.image_of(base):   # the image's folder was renamed, the file is the same (checked
                # above): the disk names it as the server does, or its copies name an image nobody has any more (Duet V-14)
                point(self._format(base))
            elif was == base + PLAIN_SUFFIX and not os.path.exists(was):      # and back: that copy is gone, the image is here (Duet A-207)
                point(self._format(base))
            return path
        fmt = self._format(base)
        if e and name in (e.get("seed") or []) and self.seeder:
            part = path + ".part"
            try:
                self.seeder(k[0], k[1], name, part)
            except Exception as err:                             # never start fresh in silence: the user asked for the synced copy
                try:
                    os.remove(part)
                except OSError:
                    pass
                raise LaunchError(f"could not fetch the synced disk of {name} from the master: {err}")
            try:                                                 # the server's copy names the image it was made over
                self._same_image(name, (qcow2.info(part) or {}).get("backing"), base)
            except LaunchError:
                os.remove(part)
                raise
            rc, out = self.run([twinaxqemu.bin("qemu-img"), "rebase", "-u", "-b", base, "-F", fmt, part])
            if rc != 0 or qcow2.external_data(part):
                os.remove(part)
                raise LaunchError(f"could not use the synced disk of {name}: {out.strip()[-200:] or 'its data is in another file'}")
            os.replace(part, path)
            try:
                _seed_mark(path, _tag_of(e, name))
            except LaunchError:                                  # unmarked, the retry would set this unchanged copy aside and drop
                os.remove(path)                                  # the device's own older one: the master still has it (round 5, a)
                raise
            _drop_older_asides(path)                             # in place and marked: only now do older set-aside copies go (M-37)
            return path
        self.fresh.setdefault(k, []).append(path)
        size = qcow2.size_of(base, fmt) if self.native_disk else None
        if size:
            try:
                return qcow2.create_overlay(path, base, fmt, size)    # what qemu-img create writes, without its process
            except (OSError, ValueError) as err:
                log.info("device disk %s made by qemu-img: %s", path, err)
        rc, out = self.run([twinaxqemu.bin("qemu-img"), "create", "-f", "qcow2", "-F", fmt, "-b", base, path])
        if rc != 0:
            raise LaunchError(f"could not create the disk for {name}: {out.strip()[-200:]}")
        return path

    def abort_incoming(self, lab, node):
        """The target of a live move that did not happen: stop its unit and drop everything it made (overlay folder, state)."""
        k = (lab, int(node))
        log.info("device %s/%s: stopping the copy made here for a live move that did not happen, and deleting what it made", lab[:8], int(node))
        self.run(["systemctl", "stop", f"{unit_name(*k)}.service"])
        with self.lock:
            self.states.pop(k, None)
            self.wired.pop(k, None)
        shutil.rmtree(self.workdir(*k), ignore_errors=True)

    def counters_of(self, lab, node):
        """{port: counters} of a running device's cabled ports, read now (one read of /proc/net/dev), as report() gives
        them every STATS_EVERY_S; {} for a device not running here."""
        k = (str(lab), int(node))
        with self.lock:
            e = (getattr(self, "want", None) or {}).get(k)
            s = self.states.get(k) or {}
            if not e or s.get("state") not in ("starting", "running"):
                return {}
            e = self.entry(k, e)
        stats = linkend.proc_net_dev(self.net_dev())
        return {str(int(p["iface"])): stats[d] for p in e.get("ports") or [] if p.get("net_vni")
                for d in [netmod.port_tap(e, p["iface"])] if d in stats}

    # ---- what the master is told
    def report(self):
        out = self._report()
        for r in out:                    # each live device's disk use, outside the lock (audit 12-13, C1-12: Status had none)
            mb = self.disk_use(r["lab"], r["node"]) if r["state"] in ("starting", "running") else None
            if mb is not None:
                r["disk_mb"] = mb
        live = {(r["lab"], r["node"]) for r in out}
        for k in [k for k in list(self.disk_seen) if k not in live]:     # a copy: two reports at once never see it change
            self.disk_seen.pop(k, None)
        return out

    def wake(self, k, socks):
        """QEMU stops a guest whose disk cannot grow (its default, werror=enospc) and waits for `cont`, which nobody sent: a
        full disk, even for a moment, left every writing device dead while it read as running (final audit A-01). Said while
        it lasts, and the guest runs on once there is room."""
        import sync
        held = False
        for sock in socks:
            try:
                q = sync.Qmp(sock, timeout=2.0)
            except Exception:
                return                                           # busy or gone: the next look sees it
            try:
                if (q.cmd("query-status", timeout=2.0) or {}).get("status") != "io-error":
                    continue
                held = True
                if shutil.disk_usage(self.workdir(*k)).free >= WAKE_FREE:
                    q.cmd("cont", timeout=2.0)
                    log.warning("device %s/%s: this machine's disk has room again, it runs on", k[0][:8], k[1])
            except Exception as err:
                log.info("device %s/%s: its state could not be asked: %s", k[0][:8], k[1], err)
                return
            finally:
                q.close()
        if held:                                                 # also when just woken: the next look says whether it stayed up
            if k not in self.disk_wait:
                log.warning("device %s/%s stands still: this machine's disk is full", k[0][:8], k[1])
            self.disk_wait[k] = "it stands still, because the disk of its machine is full. It runs on by itself once there is room"
        else:
            self.disk_wait.pop(k, None)

    def disk_use(self, lab, node, ttl=60):
        """MB a device's folder holds on the disk (its blocks: a sparse overlay counts what it holds), at most once a minute."""
        k, now = (lab, node), time.monotonic()
        got = self.disk_seen.get(k)
        if got and now - got[0] < ttl:
            return got[1]
        if not os.path.isdir(self.workdir(lab, node)):
            return None                  # no folder yet: no figure (the page shows a dash)
        total = 0
        top = self.workdir(lab, node)
        for root, dirs, files in os.walk(top):
            if root == top and "rootfs" in dirs:
                dirs.remove("rootfs")    # a running container's whole image, mounted there: not its own files (Duet A-205)
            for f in files:
                try:
                    total += os.lstat(os.path.join(root, f)).st_blocks * 512
                except OSError:
                    pass                 # a file removed while counted
        self.disk_seen[k] = (now, round(total / 1048576))
        return self.disk_seen[k][1]

    def _report(self):
        import outside
        cloud_waits = outside.waits()
        with self.lock:
            out = []
            try:
                stats = linkend.proc_net_dev(self.net_dev())     # one read for every port of every device here
            except (OSError, ValueError):
                stats = {}
            for k, s in sorted(self.states.items()):
                u = self.usage.get((k[0][:8], k[1])) or {}
                out.append({"lab": k[0], "node": k[1], "state": s["state"], "reason": s.get("reason", ""),
                            **{n: u[n] for n in ("cpu_pct", "mem_mb", "mem_max_mb", "wall_used_mb", "up_s") if u.get(n) is not None}})
                if s.get("machine"):
                    out[-1]["machine"] = s["machine"]
                if "romsize" in s:
                    out[-1]["romsize"] = s["romsize"]
                if s.get("oom"):
                    out[-1]["oom"] = s["oom"]            # the kernel ended it for memory: wall | own | host (the UI says which)
                if self.disk_wait.get(k) and s["state"] == "running":
                    out[-1]["disk_wait"] = self.disk_wait[k]
                if s.get("cpu_mask"):
                    out[-1]["cpu_mask"] = s["cpu_mask"]
                if self.day0.get(k):
                    out[-1]["day0"] = self.day0[k]       # what became of its day-0 files at its last start (step 7)
                if self.recorded.get(k):
                    out[-1]["rec"] = True                # its console is recorded here (the master may ask for the record)
                    got = (self.rec_view or {}).get(k)
                    if got and isinstance(got[2], int):
                        out[-1]["rec_bytes"] = got[2]    # how far its console record goes: the canvas's "console has news"
                    if self.ready_pattern.get(k):
                        out[-1]["ready_pattern"] = True  # and the recorder looks for its readiness line: it can say "ready"
                if u.get("cpu_total_ns") is not None:
                    out[-1]["cpu_s"] = round(u["cpu_total_ns"] / 1e9, 3)    # its CPU time so far (the ordered start's own samples)
                if self.frozen.get(k) and s["state"] in ("starting", "running"):
                    out[-1]["frozen"] = True
                e = (getattr(self, "want", None) or {}).get(k)
                if e and s["state"] in ("starting", "running"):
                    e = self.entry(k, e)
                    held = [cloud_waits[b] for p in e.get("ports") or [] if cloud_waits and p.get("outside")
                            for b in [outside.names(p["outside"])["bridge"]] if b in cloud_waits]
                    # a port that could not be connected twice is said too: the device ran with a dead port and only the
                    # journal knew (final audit, Duet A-703); the first try failing is a moment, not news
                    retry = self.wire_retry.get(k)
                    if not held and retry and retry["delay"] > self.WIRE_RETRY[0]:
                        held = [netmod.Net.said(retry["said"])]
                    if held:
                        out[-1]["cloud_wait"] = held[0]          # its cloud's relay waits on its peer (outside.relay): the lab hears why
                    sigs = self.link_sigs(k, e)
                    if sigs:
                        out[-1]["links"] = {str(i): v for i, v in sorted(sigs.items())}
                    bad = (getattr(self.net, "link_bad", None) or {}).get((e["lab"], int(e["node"])))
                    if bad:
                        out[-1]["links_bad"] = {str(i): v for i, v in sorted(bad.items())}
                    cnt = {str(int(p["iface"])): stats[d] for p in e.get("ports") or [] if p.get("net_vni")
                           for d in [netmod.port_tap(e, p["iface"])] if d in stats}
                    if cnt:
                        out[-1]["counters"] = cnt                # the kernel's own counters of each cabled port (since its start)
                if s["state"] == "running" and k in self.ready:
                    out[-1]["ready"] = self.ready[k]     # seconds from the boot's start to its readiness line (never by time)
                    if k in self.ready_late:
                        out[-1]["ready_late"] = self.ready_late[k]
                    if k in getattr(self, "ready_boot", {}):
                        out[-1]["ready_boot"] = self.ready_boot[k]
            return out

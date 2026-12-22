#!/usr/bin/env python3
"""dynrun: runs one Dynamips router (c1710, c3725, c7200) in its unit, and knows what such a router is made of.

    dynrun.py run [--serial <slot>/<port>=<local ip>:<local port>:<remote ip>:<remote port>]... -- <dynamips> <its arguments>
    dynrun.py export <device folder> [<startup file> [<private file>]]

Dynamips (GPL-2.0, a separate program: twinax lab's own build in bin/<machine>/, or the machine's package) is the
emulator; it is started the plain way, one router per process, with everything on its command line (command()):
its image, RAM and NVRAM sizes, its idle-PC value, its slots' modules, one tap per Ethernet port (the taps the launcher
makes, so cables, captures and link values work as for every other type), and its console on a port of this machine
only, which the console recorder dials and serves on the device's console port. It keeps what it saves (NVRAM, flash)
in files in the folder it runs in: the device's own folder, named by its node number as they always were
(c3725_i<node>_rom, c7200_i<node>_nvram, ...), so a router moved in from another platform finds its own.

`run` is the unit's main process. It
  - opens the device's serial links (and its ATM and POS ones: every point-to-point port, LINES), the way an IOL
    device's are (iolfds.py): a UDP socket on this end's loopback address, taking frames only from the other end's;
    Dynamips itself can only bind a port on every address, so the frames cross a pair of unix sockets in the device's
    folder (its `unix` port type) and this program carries them;
  - starts Dynamips and passes on what it prints (the unit's log);
  - stops it when the unit is stopped: Dynamips is asked first (it ends its router and closes its files), and ended
    after STOP_S if it has not;
  - says why when Dynamips ends by itself: its last line, as this program's own last line (the launcher reads that
    line for "the device stopped on its own: ..."), and its exit code as ours.
No control port is opened: Dynamips' hypervisor mode would be one more root program listening on this machine.

Configuration in: the launcher gives `-C <file>` at the device's first boot only; Dynamips writes it into the NVRAM
before the router boots and leaves the router's keys there as they are. Configuration out: export_config() reads the
saved configuration back out of the NVRAM file with Dynamips' own nvram_export, running or stopped.
Python 3.10+ stdlib only."""
import ctypes, ipaddress, os, re, selectors, shlex, shutil, signal, socket, subprocess, sys, tempfile, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
STOP_S = 3.0                  # how long Dynamips has to end its router once asked, before it is ended
PORTS_PER_SLOT = 16           # an interface's number in the lab: 16 * slot + port (what the lab file has always kept)
MIN_VERSION = (0, 2, 10)      # the first Dynamips that leaves the private configuration alone when given a startup one

# What a slot can hold: module -> (ports, kind). The names are Dynamips' own driver names. Kinds: "eth" (a tap, as every
# type's ports) and the line kinds "serial", "atm", "pos", which are point-to-point links over the serial links' scheme.
MODULES = {"NM-1FE-TX": (1, "eth"), "NM-16ESW": (16, "eth"), "NM-4T": (4, "serial"),
           "PA-FE-TX": (1, "eth"), "PA-2FE-TX": (2, "eth"), "PA-GE": (1, "eth"), "PA-4E": (4, "eth"), "PA-8E": (8, "eth"),
           "PA-4T+": (4, "serial"), "PA-8T": (8, "serial"), "PA-A1": (1, "atm"), "PA-POS-OC3": (1, "pos"),
           "C7200-IO-FE": (1, "eth"), "C7200-IO-2FE": (2, "eth"), "C7200-IO-GE-E": (2, "eth"),
           "WIC-1T": (1, "serial"), "WIC-2T": (2, "serial")}
LINES = ("serial", "atm", "pos")
# A WIC bay (W0, W1, W2) is kept in the lab as one more slot, 8 + its number, so its ports follow the one rule of every
# slot (16 * slot + port) and travel where slots already do. To Dynamips it is a sub-slot of slot 0 (dynamips_port()).
WIC_SLOT = 8
_NM = ("NM-1FE-TX", "NM-16ESW", "NM-4T")
_WIC = ("WIC-1T", "WIC-2T")
_PA = ("PA-FE-TX", "PA-2FE-TX", "PA-GE", "PA-4E", "PA-8E", "PA-4T+", "PA-8T", "PA-A1", "PA-POS-OC3")
# The three families: Dynamips' name for the platform (its files start with it), the ports on the board itself (slot 0
# when nothing else is put there), and what each slot takes: what GNS3 offers for that router (devices/<family>.yaml
# `slot_modules` says the same). The 1710's board has no slot and no WIC bay.
FAMILIES = {
    "c1710": {"platform": "c1700", "board": 2, "bays": {}},                                  # FastEthernet0 and Ethernet0
    "c3725": {"platform": "c3725", "board": 2, "bays": {1: _NM, 2: _NM, WIC_SLOT: _WIC, WIC_SLOT + 1: _WIC, WIC_SLOT + 2: _WIC}},
    "c7200": {"platform": "c7200", "board": 1, "io": "C7200-IO-FE",                          # the I/O card Dynamips puts in slot 0
              "bays": {0: ("C7200-IO-FE", "C7200-IO-2FE", "C7200-IO-GE-E"), **{s: _PA for s in range(1, 7)}}},
}
for _f in FAMILIES.values():
    _f["slots"] = tuple(sorted(_f["bays"]))
    _f["modules"] = tuple(dict.fromkeys(m for ms in _f["bays"].values() for m in ms))
# The options a family's definition may give Dynamips (devices/<family>.yaml `dynamips_options`): option -> takes a value.
# Anything else is refused by name: an option is never dropped in silence, and never one that opens a port or names a file.
OPTIONS = {"-P": True, "-t": True, "-o": True, "-c": True, "-k": True, "-X": False, "-j": False, "-M": True,
           "--disk0": True, "--disk1": True, "--sparse-mem": False, "--iomem-size": True, "--timer-itv": True}
VALUE_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
IDLEPC_OK = re.compile(r"^0x[0-9a-fA-F]{1,16}$")
MAC_OK = re.compile(r"^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$")
# what a router keeps: its NVRAM and its flash (a 2600's are flash0/flash1: Dynamips' dev_flash). The same as the server's
# clusterspec.DYN_FILE (not shipped with the agent; a test keeps the two equal: full review 12-06, C17/B)
FILE_RE = re.compile(r"^c\d+_i\d+_(nvram|rom|bootflash|flash\d|disk\d|slot\d)$")
DATA = ["c*_i*_nvram", "c*_i*_rom", "c*_i*_bootflash", "c*_i*_flash?", "c*_i*_disk?", "c*_i*_slot?"]   # the same, as patterns (sync.data_plan)


class DynError(Exception):
    """This router cannot be described or run; the message is shown to the user."""


# ------------------------------------------------------------------ what a router is made of (the master and the agent)
def family_of(template):
    return FAMILIES.get(str(template or ""))


def slots_of(template, node):
    """{slot: module} of a lab node (its `slot<N>` values), checked against what its family takes. An empty slot is left out."""
    fam = family_of(template)
    if not fam:
        raise DynError(f"{template or 'this family'} is not a Dynamips router twinax lab knows (c1710, c3725, c7200)")
    out = {}
    for key, module in sorted((node or {}).items(), key=lambda kv: str(kv[0])):
        m = re.fullmatch(r"slot(\d+)", str(key))
        if not m or module in (None, ""):
            continue
        slot = int(m.group(1))
        if slot not in fam["slots"]:
            raise DynError(f"a {template} has no {bay_name(slot)}" + (f" (it has: {', '.join(map(bay_name, fam['slots']))})" if fam["slots"] else " to put a module in"))
        if module not in fam["bays"][slot]:
            raise DynError(f"a {template} does not take the module {module} in {bay_name(slot)} (it takes: {', '.join(fam['bays'][slot])})")
        out[slot] = str(module)
    return out


def bay_name(slot):
    """A slot as the user knows it: "slot 1", or "WIC bay 0" for a WIC bay."""
    return f"WIC bay {int(slot) - WIC_SLOT}" if int(slot) >= WIC_SLOT else f"slot {int(slot)}"


def ifaces(template, slots, kind="eth"):
    """The lab's interface numbers of this router's ports of one kind, in order: 16 * slot + port. "eth" = its Ethernet
    ports; "serial" = every port that takes a point-to-point link (serial, ATM, POS: LINES); or one line kind."""
    fam = family_of(template)
    if not fam:
        return []
    slots = {int(s): m for s, m in (slots or {}).items()}
    out = list(range(fam["board"])) if kind == "eth" and 0 not in slots else []     # a module in slot 0 replaces the board's
    for slot, module in sorted(slots.items()):
        ports, what = MODULES.get(module, (0, None))
        if what == kind or (kind == "serial" and what in LINES):
            out += [PORTS_PER_SLOT * slot + p for p in range(ports)]
    return out


def port_kind(template, slots, iface):
    """"eth", "serial", "atm" or "pos" of one port of this router; None when it has no such port."""
    fam, slot, port = family_of(template), *divmod(int(iface), PORTS_PER_SLOT)
    slots = {int(s): m for s, m in (slots or {}).items()}
    if fam and slot == 0 and 0 not in slots:
        return "eth" if port < fam["board"] else None
    ports, kind = MODULES.get(slots.get(slot), (0, None))
    return kind if port < ports else None


def dynamips_port(iface):
    """(slot, port) Dynamips knows one of the lab's ports by. A WIC bay's ports are on slot 0, from port 16 * (bay + 1)."""
    slot, port = divmod(int(iface), PORTS_PER_SLOT)
    return (0, PORTS_PER_SLOT * (slot - WIC_SLOT + 1) + port) if slot >= WIC_SLOT else (slot, port)


def dynamips_slot(slot):
    """Dynamips' word for one slot in its `-p` option: "1" for a slot, "0:16" for WIC bay 0."""
    return f"0:{PORTS_PER_SLOT * (int(slot) - WIC_SLOT + 1)}" if int(slot) >= WIC_SLOT else str(int(slot))


def tokens(options):
    """A family's `dynamips_options` as words Dynamips takes, each checked (OPTIONS)."""
    try:
        words = shlex.split(str(options or ""))
    except ValueError as err:
        raise DynError(f"its family's Dynamips options cannot be read: {err}")
    out, i = [], 0
    while i < len(words):
        w = words[i]
        if w not in OPTIONS:
            raise DynError(f"its family's Dynamips option {w} is not one twinax lab passes on")
        out.append(w)
        if OPTIONS[w]:
            if i + 1 >= len(words) or not VALUE_OK.match(words[i + 1]):
                raise DynError(f"its family's Dynamips option {w} has no usable value")
            out.append(words[i + 1])
            i += 1
        i += 1
    if "-P" not in out:
        raise DynError("its family's Dynamips options name no platform (-P)")
    return out


def platform_of(options):
    """Dynamips' own name of the platform its options ask for ("-P 3725" -> "c3725"): its files are named by it."""
    words = tokens(options)
    p = words[words.index("-P") + 1]
    return p if p.startswith("c") else "c" + p


def serial_names(iface):
    """The two unix sockets of one serial port, in the device's folder: (Dynamips' own, ours)."""
    return f"serial{int(iface)}.dyn", f"serial{int(iface)}.run"


def command(e, binary, image, port, bind="127.0.0.1", extra=(), tap=None, has=None):
    """Argv of Dynamips for one router. `e` = its entry (`dyn`: family, options, nvram, idlepc, slots, links; `ports`: one
    per Ethernet port); `port`/`bind` = where its console listens; `extra` = the first boot's `-C <startup file>`;
    `tap(iface)` = the host interface of an Ethernet port; `has` = the options this Dynamips knows (features())."""
    d = e.get("dyn") or {}
    family = str(d.get("family") or "")
    fam = family_of(family)
    if not fam:
        raise DynError(f"{family or 'this family'} is not a Dynamips router twinax lab knows (c1710, c3725, c7200)")
    has = FEATURES if has is None else has
    slots = slots_of(family, {f"slot{s}": m for s, m in (d.get("slots") or {}).items()})
    node = int(e["node"])
    if not 0 < node < 65536:
        raise DynError(f"bad device number: {node}")
    cmd = [binary, *tokens(d.get("options")), "-i", str(node), "-r", str(int(e.get("ram") or 0) or 256), "-n", str(int(d.get("nvram") or 0) or 128)]
    idle = str(d.get("idlepc") or "")
    if idle and not IDLEPC_OK.match(idle):
        raise DynError(f"bad idle-PC value: {idle}")
    if idle and int(idle, 16):                           # 0x0 = none: the router then never sleeps (a whole CPU, as on any platform)
        cmd += ["--idle-pc", idle.lower()]
    eth, ser = ifaces(family, slots, "eth"), ifaces(family, slots, "serial")
    ports = {int(p["iface"]): p for p in e.get("ports") or []}
    mac = str((ports.get(0) or {}).get("mac") or "")
    if MAC_OK.match(mac):                                # the same addresses at every start and on every machine: Dynamips
        cmd += ["-m", mac.lower()]                       # makes one up from its process number otherwise
    cmd += ["-T", str(int(port))]
    if "--console-binding-addr" in has:
        cmd += ["--console-binding-addr", str(ipaddress.ip_address(bind))]
    elif ipaddress.ip_address(bind).is_loopback:          # never a console on every address that the recorder was to hold
        raise DynError("this machine's Dynamips cannot keep a router's console to this machine: update twinax lab's agent")
    if "--noctrl" in has:                                # Ctrl-] then q on the console would end the router for everybody
        cmd += ["--noctrl"]
    cmd += [str(x) for x in extra]
    for slot, module in sorted(slots.items()):       # slot 0 first (it replaces the board's card), the WIC bays after
        if not (slot == 0 and module == fam.get("io")):  # what Dynamips puts there anyway: the command line stays as it was
            cmd += ["-p", f"{dynamips_slot(slot)}:{module}"]
    for i in sorted(ports):
        if i not in eth:
            raise DynError(f"this {family} has no Ethernet port {i} (interface {i // PORTS_PER_SLOT}/{i % PORTS_PER_SLOT}): its slot holds no module with it")
        cmd += ["-s", "%d:%d:tap:%s" % (*dynamips_port(i), tap(i) if tap else i)]
    for l in d.get("links") or []:
        i = int(l["iface"])
        if i not in ser:
            raise DynError(f"its serial link is on a port this {family} does not have (interface {i // PORTS_PER_SLOT}/{i % PORTS_PER_SLOT}): "
                           "put a serial module in that slot")
        mine, ours = serial_names(i)
        cmd += ["-s", "%d:%d:unix:%s:%s" % (*dynamips_port(i), mine, ours)]
    return cmd + [image]


def serial_args(links):
    """Our own options for a router's serial links (run --serial): each link is the master's word (clusterspec.serial_links):
    its interface, this end's loopback address and port, the other end's."""
    out = []
    for l in links or []:
        try:
            i, (lip, lport), (rip, rport) = int(l["iface"]), l["local"], l["remote"]
            ips = [str(ipaddress.ip_address(str(x))) for x in (lip, rip)]
            if not (all(x.startswith("127.") for x in ips) and all(0 < int(x) < 65536 for x in (lport, rport)) and 0 <= i <= 255):
                raise ValueError("a serial link's ends are loopback addresses of this machine")
        except (KeyError, TypeError, ValueError) as err:
            raise DynError(f"bad serial link in the device's description: {err}")
        out += ["--serial", f"{i // PORTS_PER_SLOT}/{i % PORTS_PER_SLOT}={ips[0]}:{int(lport)}:{ips[1]}:{int(rport)}"]
    return out


def ends_with_me():
    """preexec_fn of the device's child: the kernel sends it SIGKILL when this runner ends, however it ends (killed
    outright, outside systemd), so a device never runs on alone (PR_SET_PDEATHSIG). The child's own signals go back to
    their defaults first."""
    me, prctl = os.getpid(), ctypes.CDLL(None, use_errno=True).prctl     # found before the fork: nothing is loaded in the child

    def child():
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        prctl(1, signal.SIGKILL)                          # PR_SET_PDEATHSIG
        if os.getppid() != me:                            # the runner ended before that took effect
            os.kill(os.getpid(), signal.SIGKILL)
    return child


def runner(e, inner):
    """The unit's command: this program in front of Dynamips' own (command())."""
    return [sys.executable, os.path.abspath(__file__), "run", *serial_args((e.get("dyn") or {}).get("links")), "--", *inner]


# ------------------------------------------------------------------ which Dynamips (the agent's caps, the launcher)
def shipped(name="dynamips"):
    return os.path.join(HERE, "bin", os.uname().machine, name)


def _said(cmd, timeout=5):
    """What a program prints when run in an empty folder of its own (Dynamips leaves a log and a lock where it runs)."""
    with tempfile.TemporaryDirectory(prefix="dynrun-") as d:
        try:
            r = subprocess.run(cmd, cwd=d, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return None
    return ((r.stdout or b"") + (r.stderr or b"")).decode("utf-8", "replace")


_KNOWN = {}                   # (path, mtime, size) -> (version, the long options it knows)


def probe(path, said=_said):
    """(version, frozenset of the options it knows) of a Dynamips binary, asked once per binary. (None, empty) = unusable."""
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return None, frozenset()
    if key not in _KNOWN or said is not _said:
        text = said([path, "-P", "7200"]) or ""          # no image named: it prints its banner and its usage, starts nothing
        m = re.search(r"\(version (\d+)\.(\d+)\.(\d+)", text)
        got = (tuple(int(x) for x in m.groups()) if m else None, frozenset(re.findall(r"(?m)^\s+(--[a-z0-9-]+)", text)))
        if said is not _said:
            return got
        _KNOWN[key] = got
    return _KNOWN[key]


FEATURES = frozenset({"--console-binding-addr", "--noctrl"})     # what twinax lab's own build knows (0.2.26)


def find(candidates=None, which=shutil.which, probe=probe):
    """(path, version, options) of the Dynamips this machine runs routers with: twinax lab's own build for its processor
    when there is one that runs here, else the machine's own package when it is new enough. (None, None, why) otherwise."""
    tried = []
    for p in (candidates if candidates is not None else [shipped(), which("dynamips")]):
        if not p or not os.access(p, os.X_OK):
            continue
        v, has = probe(p)
        if v and v >= MIN_VERSION and "--console-binding-addr" in has:
            return p, v, has
        if v and v >= MIN_VERSION:            # it would open the console on every address, past the recorder (B16)
            tried.append(f"{p} cannot keep a router's console to this machine (no --console-binding-addr)")
            continue
        tried.append(f"{p} is " + (f"Dynamips {'.'.join(map(str, v))}, older than {'.'.join(map(str, MIN_VERSION))}" if v else "not a Dynamips that runs here"))
    return None, None, "; ".join(tried) or f"twinax lab has no Dynamips for this processor ({os.uname().machine}) and the machine has none installed"


def export_tool(dynamips=None, which=shutil.which):
    """nvram_export: the one built with the Dynamips in use (beside it), else the machine's."""
    for p in ([os.path.join(os.path.dirname(dynamips), "nvram_export")] if dynamips else []) + [shipped("nvram_export"), which("nvram_export")]:
        if p and os.access(p, os.X_OK):
            return p
    return None


# ------------------------------------------------------------------ the saved configuration, out of the NVRAM
def kept_files(workdir):
    """The files a router keeps in its folder (its NVRAM, its flash), by name."""
    try:
        return sorted(f for f in os.listdir(workdir) if FILE_RE.match(f))
    except OSError:
        return []


# nvram_export knows some platforms' NVRAM by a word their ROM writes at byte 0x200 at the first boot. A router whose
# configuration was put in before it ever booted has none yet: the word is given on a copy, never in the router's file.
MARKS = {"c1700": b"C1700", "c3600": b"3600", "c7200": b"7200"}


def _nvram_export(tool, nvram, want_private, run):
    """One run of nvram_export on one file -> (bytes or None, what it said). It fails when asked to write a private
    configuration that is empty, so that one is asked for on its own."""
    with tempfile.TemporaryDirectory(prefix="dynrun-") as d:
        out = os.path.join(d, "config")
        cmd = [tool, nvram, os.path.join(d, "startup"), out] if want_private else [tool, nvram, out]
        try:
            r = run(cmd, capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as err:
            raise DynError(f"nvram_export could not be run: {err}")
        said = ((r.stdout or b"") + (r.stderr or b"")).decode("utf-8", "replace")
        if r.returncode != 0 or not os.path.isfile(out):
            return None, said
        with open(out, "rb") as f:
            return f.read(), said


def export_config(workdir, tool=None, run=subprocess.run):
    """The router's saved configuration (what `write memory` put in its NVRAM), read from its files with Dynamips' own
    nvram_export; the router may be running. -> {"startup": bytes, "private": bytes}. DynError says why not."""
    tool = tool or export_tool(find()[0])
    if not tool:
        raise DynError("this machine has no nvram_export (it comes with Dynamips): the saved configuration cannot be read here")
    # where the NVRAM is depends on the platform: a file of its own (c1700, c7200), or inside the ROM file (c3725)
    kept = kept_files(workdir)
    names = [f for f in kept if f.endswith("_nvram")] + [f for f in kept if f.endswith("_rom")]
    if not names:
        raise DynError("this router has saved nothing yet (it has no NVRAM file): start it once")
    said = ""
    for name in names:
        path = os.path.join(workdir, name)
        with tempfile.TemporaryDirectory(prefix="dynrun-") as d:
            startup, said = _nvram_export(tool, path, False, run)
            mark = MARKS.get(name.split("_")[0])
            if startup is None and mark:
                copy = os.path.join(d, name)
                try:
                    shutil.copyfile(path, copy)
                    with open(copy, "r+b") as f:
                        f.seek(0x200)
                        if f.read(len(mark)) != mark:
                            f.seek(0x200)
                            f.write(mark)
                            f.flush()
                            path = copy
                            startup, said = _nvram_export(tool, path, False, run)
                except OSError:
                    pass
            if startup is not None:
                return {"startup": startup, "private": _nvram_export(tool, path, True, run)[0] or b""}
    last = next((l.strip() for l in reversed(said.splitlines()) if l.strip() and not l.startswith(("Reading", "Copyright"))), "")
    raise DynError("no saved configuration was found in this router's NVRAM" + (f" ({last})" if last else "")
                   + ": save it on the router first (write memory)")


# ------------------------------------------------------------------ the unit's main process
def parse_serial(text):
    """'<slot>/<port>=<local ip>:<local port>:<remote ip>:<remote port>' -> (interface number, (ip, port), (ip, port))."""
    port, _, rest = text.partition("=")
    slot, _, unit = port.partition("/")
    lip, lport, rip, rport = rest.split(":")
    if not (slot.isdigit() and unit.isdigit() and 0 <= int(slot) <= 15 and 0 <= int(unit) < PORTS_PER_SLOT):
        raise ValueError(port)
    return PORTS_PER_SLOT * int(slot) + int(unit), (lip, int(lport)), (rip, int(rport))


def open_link(iface, local, remote, folder="."):
    """One serial link's two sockets: (the UDP one to the other end, the unix one Dynamips sends to, Dynamips' own name)."""
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    x = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        u.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)          # an earlier run of this device let go of it a moment ago
        u.bind(local)
        u.connect(remote)
        u.setblocking(False)
        mine, ours = (os.path.join(folder, n) for n in serial_names(iface))
        for p in (mine, ours):                                           # an earlier run's: Dynamips cannot bind over its own
            try:
                os.unlink(p)
            except FileNotFoundError:
                pass
        x.bind(ours)
        os.chmod(ours, 0o600)
        x.setblocking(False)
    except BaseException:
        u.close(); x.close()
        raise
    return u, x, mine


# What Dynamips says and then runs on with: a port it could not open, a module it does not know. A router is never left
# running with a dead port or a missing card in silence: the first such line ends the start, and is its reason.
BROKEN = re.compile(rb"unable to create NETIO descriptor|unable to open TAP device|unknown card type|netio_\w+: bind"
                    rb"|unable to initialize card type|a card already exists in slot")


def _copy(src, out, keep, broken=None):
    """What Dynamips prints, passed on as it comes; its last lines are kept (the reason of an end nobody asked for), and
    the first line that says a port or a card is missing (`broken`)."""
    rest = b""
    while True:
        try:
            data = os.read(src, 65536)
        except OSError:
            break
        if not data:
            break
        try:
            out.write(data); out.flush()
        except (OSError, ValueError):
            pass
        lines = (rest + data).split(b"\n")
        rest = lines.pop()[-400:]
        for l in lines + ([rest] if not data.endswith(b"\n") and len(rest) > 300 else []):
            l = l.strip()
            if l:
                keep.append(l[-200:])
                del keep[:-3]
                if broken is not None and not broken and BROKEN.search(l):
                    broken.append(l[-200:])
    if rest.strip():
        keep.append(rest.strip()[-200:])
        del keep[:-3]


def console_of(cmd):
    """(address, port) Dynamips is told to open its console on, from its own arguments; None when it has none."""
    try:
        port = int(cmd[cmd.index("-T") + 1])
    except (ValueError, IndexError):
        return None
    addr = cmd[cmd.index("--console-binding-addr") + 1] if "--console-binding-addr" in cmd[:-1] else "0.0.0.0"
    return addr, port


def run(argv):
    if "--" not in argv or argv.index("--") == len(argv) - 1:
        sys.exit("usage: dynrun.py run [--serial <slot>/<port>=<lip>:<lport>:<rip>:<rport>]... -- <dynamips> <its arguments>")
    opts, cmd = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    if len(opts) % 2 or any(k != "--serial" for k in opts[::2]):
        sys.exit("dynrun: only --serial <slot>/<port>=<local ip>:<local port>:<remote ip>:<remote port> is known")
    con = console_of(cmd)
    if con:                                              # Dynamips says nothing when it cannot open its console and runs on
        try:                                             # without one: asked here first, a moment before it opens it
            with socket.socket(socket.AF_INET6 if ":" in con[0] else socket.AF_INET, socket.SOCK_STREAM) as t:
                t.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                t.bind(con)
        except OSError as err:
            sys.exit(f"dynrun: the console port {con[1]} cannot be opened on this machine: {err}")
    sel, links = selectors.DefaultSelector(), []
    for text in opts[1::2]:
        try:
            iface, local, remote = parse_serial(text)
            u, x, mine = open_link(iface, local, remote)
        except (OSError, ValueError) as err:             # never a router started with a dead link in silence
            sys.exit(f"dynrun: the serial link {text} cannot be opened: {err}")
        links.append((u, x, mine))
        sel.register(u, selectors.EVENT_READ, (x, mine))             # the other end -> Dynamips
        sel.register(x, selectors.EVENT_READ, (u, None))             # Dynamips -> the other end
    (ro, wo), (re_, we) = os.pipe(), os.pipe()
    try:
        child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=wo, stderr=we, close_fds=True,
                                 preexec_fn=ends_with_me())
    except OSError as err:
        sys.exit(f"dynrun: cannot run {cmd[0]}: {err}")
    os.close(wo); os.close(we)
    said, errs, broken = [], [], []
    readers = [threading.Thread(target=_copy, args=(ro, sys.stdout.buffer, said), daemon=True),
               threading.Thread(target=_copy, args=(re_, sys.stderr.buffer, errs, broken), daemon=True)]
    for t in readers:
        t.start()
    asked, ended = [], []

    def on_term(*_):
        if not asked:
            asked.append(time.monotonic())
            try:
                child.send_signal(signal.SIGINT)         # Dynamips ends its router and closes its files; SIGTERM would just end it
            except OSError:
                pass
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    while child.poll() is None:
        if broken and not ended:                         # it runs on with a dead port: ended here, with what it said
            ended.append(time.monotonic())
            child.kill()
        if asked and time.monotonic() - asked[0] > STOP_S and not ended:
            ended.append(time.monotonic())
            child.kill()
        try:
            events = sel.select(0.2) if links else (time.sleep(0.2) or ())
        except InterruptedError:
            continue
        for key, _ in events:
            dst, path = key.data
            for _ in range(64):                          # at most 64 in a row: neither direction starves the other
                try:
                    frame = key.fileobj.recv(65536)
                except OSError:                          # nothing more now; or the other end is not up (what it was sent came
                    break                                # back refused): no frame, never an end
                try:
                    dst.sendto(frame, path) if path else dst.send(frame)
                except OSError:
                    pass                                 # Dynamips not listening yet, the other end away: dropped, as on a line
    for t in readers:
        t.join(2)
    for u, x, mine in links:
        for p in (mine, x.getsockname()):
            try:
                os.unlink(p)
            except OSError:
                pass
    rc = child.returncode
    how = f"signal {-rc}" if rc < 0 else f"exit code {rc}"
    if asked and not broken:
        if rc != 0:                                      # said, never hidden: an end that was not its own clean one may have
            late = f", {STOP_S:.0f} s after it was asked" if ended else ""      # cut what it was writing (lane l6a_6, 12-07)
            print(f"\ndynrun: Dynamips did not end cleanly when asked to stop ({how}{late})", flush=True)
        sys.exit(0)                                      # stopped because the unit was: never "failed"
    text = lambda b: b.decode("utf-8", "replace")
    if broken:
        print(f"\ndynrun: the router was not started: {text(broken[0])}", flush=True)   # never glued to a line Dynamips left open
        sys.exit(1)
    why = " / ".join(text(l) for l in (errs or said[-1:]))[-240:]
    print(f"\ndynrun: Dynamips ended by itself ({how})" + (f": {why}" if why else ""), flush=True)
    sys.exit(rc if rc > 0 else 1)


def main(argv):
    if argv[:1] == ["run"]:
        run(argv[1:])
    if argv[:1] == ["export"] and 2 <= len(argv) <= 4:
        try:
            got = export_config(argv[1])
        except DynError as err:
            sys.exit(f"dynrun: {err}")
        if len(argv) == 2:
            sys.stdout.buffer.write(got["startup"])
        for path, key in zip(argv[2:], ("startup", "private")):
            with open(path, "wb") as f:
                f.write(got[key])
        return
    sys.exit(__doc__.split("\n\n")[1])


if __name__ == "__main__":
    main(sys.argv[1:])

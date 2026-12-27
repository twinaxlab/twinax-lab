"""A lab never saturates its host (user rule, 2026-11-25; docs/briefs/host-reserve.md). The same code on every node, the
master included: sizes come from this machine's own RAM and CPUs, nothing is keyed to one host.

    plan(ram_mb, cpus, own)     the reserve R = max(1.5 GiB, 10 % of RAM, own use + half of that share) and one core, and
                                the wall made from it (12-03: a desktop's own programs held more than 10 % and no wall applied)
    apply() / undo()            set the wall on this host / take back everything apply() set; undo leaves an "off" mark
                                that apply() respects until `reserve apply` by hand
    wall_state(ram_mb)          is the wall in place? read from the kernel's own table, never assumed; also whether the
                                host's own programs still leave the reserve free (else the wall does not protect it)
    tick()                      the runtime slow-down line: memory.high lowered while the host's own programs eat into the
                                reserve. OFF until the PSI-versus-MemoryHigh bench decides (the DYNAMIC switch file)
    oom_cause(lines, cgroup)    which limit ended a device, from the kernel's OOM line ("wall", "own", "host" or None)

All lab devices run in twinaxlab.slice (S = the share, R = S or the machine's own use + S/2, see reserve_mb):
MemoryHigh = RAM - R - S (its devices slow down), MemoryMax = RAM - R - S/2 (the hard
wall: the kernel can then end only a device inside it, never the machine's own programs), MemorySwapMax = S/2 (swap in
compressed RAM is not charged to the slice: without a bound, labs would eat the reserve through it), CPUWeight below
system.slice and a quota of every core but one. twinax's control path (the service, the agent, the console recorder) stays
in system.slice with a protected minimum and a higher CPU weight. systemd-oomd is not configured: it kills on pressure,
and the user's rule is that the app eating everything gets slow first; the kernel kills only at the wall.
Python 3.8+ stdlib only. Every host action goes through `run`; paths are parameters (tests use a folder)."""
import json, os, re, subprocess, sys, threading, time
import durable                  # its renames reach the disk whole, also run on its own (LF-12)

SLICE = "twinaxlab.slice"
CGROUP = "/sys/fs/cgroup"
UNITS = "/etc/systemd/system"
OFF = "/var/lib/twinax-reserve.off"          # written by undo: apply() sets nothing while it exists (`reserve apply` clears it)
DYNAMIC = "/var/lib/twinax-reserve.dynamic"  # the runtime slow-down line is on only while this exists (bench first)
UNIT_DIRS = ("/etc/systemd/system", "/run/systemd/system", "/lib/systemd/system", "/usr/lib/systemd/system")
STATE = "/var/lib/twinax-reserve.json"       # what was set on this host and the values found before: one file per host, whoever
                                           # applies it (the agent, the master): the first value found is the one put back
DROPIN = "50-twinax-reserve.conf"
MARK = "# written by twinax (host reserve): removed by `reserve.py undo`"
MIN_RESERVE_MB, RESERVE_PCT, RESERVE_CPUS = 1536, 10, 1
OWN_STEP_MB = 256                          # a reserve sized from the machine's own use moves in these steps (no rewrite per MB)
KEEP_BAND_MB = 512                         # and comes down only when that use has fallen this much below it
LAB_WEIGHT, CONTROL_WEIGHT = 50, 200       # system.slice is 100: the lab gets the CPU last, the control path first
# twinax's control path: protected minimum each (their working set, not a reservation: memory.min holds only what is used)
CONTROL = (("twinax.service", 256), ("twinax-agent.service", 128), ("twinax-console.service", 128), ("twinax-console-hold.service", 32))
SLACK_MB = 4                               # the kernel rounds a limit to its page size
TIGHT_PSI = 10.0                           # % of the last 10 s in which some lab device waited for memory: the host is tight
MIN_FREE_KB_CAP = 262144                   # the kernel keeps RAM/64 free, at most this (it reclaims earlier: no freeze phase)
WATERMARK_SCALE = 200
UNIT_RX = re.compile(r"twinax-[0-9a-fA-F]{8}-\d+\.service|twinax-\d+-[0-9a-fA-F]{8}-\d+\.scope")   # twinaxnames.UNIT_RE and SCOPE_RE


def _run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def _run2(cmd):
    return _run(cmd, timeout=2)                # a journal read on the way of a crash notice: never long


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"            # the master and the agent on its host may write at the same moment
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def _put(path, value):
    """A kernel setting (/proc/sys): written in place."""
    with open(path, "w") as f:
        f.write(str(value))


def meminfo(read=_read):
    """{key: MB} of /proc/meminfo."""
    out = {}
    for line in (read("/proc/meminfo") or "").splitlines():
        k, _, v = line.partition(":")
        if v.split() and v.split()[0].isdigit():
            out[k] = int(v.split()[0]) // 1024
    return out


def ram_mb(read=_read):
    return meminfo(read).get("MemTotal")


def reserve_mb(ram, own=None):
    """R: what labs never get on a machine of `ram` MB: a server's share (10 %, at least 1.5 GiB), or, when the machine's
    own programs hold `own` MB that leave less than half that share inside it, their use plus half the share (rounded up
    to OWN_STEP_MB). 12-03 (owner): a desktop's own programs held 4177 MB against a 1553 MB share, so the wall check
    failed and the card said there was none; sized from the machine itself, the wall applies on every node."""
    share = max(MIN_RESERVE_MB, int(ram) * RESERVE_PCT // 100)
    if own is None:
        return share
    need = -(-(int(own) + share // 2) // OWN_STEP_MB) * OWN_STEP_MB
    return max(share, need)


def plan(ram, cpus, own=None, reserve=None):
    """The wall of a machine with `ram` MB and `cpus` CPUs whose own programs hold `own` MB (`reserve`: R given, as
    apply() keeps the one in force). A machine too small for both keeps the floor for itself and gives labs at least
    256 MB (place what fits: a tiny machine runs tiny devices)."""
    r = int(reserve) if reserve else reserve_mb(ram, own)
    share = reserve_mb(ram)                    # R holds the machine's own use once; the margins below are the share's
    high = max(256, int(ram) - r - share)      # (12-03 review: RAM - 2R counted own use twice; at R = share both are
    top = max(high + 128, int(ram) - r - share // 2)       # the same as before: RAM - 2R and RAM - 1.5R)
    cpus = max(1, int(cpus or 1))
    return {"ram_mb": int(ram), "reserve_mb": r, "reserve_cpus": RESERVE_CPUS if cpus > 1 else 0, "high_mb": high, "max_mb": top,
            "swap_mb": share // 2, "quota_pct": max(1, cpus - RESERVE_CPUS) * 100, "cpus": cpus}


def _slice_text(p):
    return (f"{MARK}\n[Slice]\nMemoryAccounting=yes\nCPUAccounting=yes\nMemoryHigh={p['high_mb']}M\nMemoryMax={p['max_mb']}M\n"
            f"MemorySwapMax={p['swap_mb']}M\nCPUWeight={LAB_WEIGHT}\nCPUQuota={p['quota_pct']}%\n")


FRAGMENT = f"{MARK}\n[Unit]\nDescription=twinax lab devices (a lab never takes the machine down)\nBefore=slices.target\n"


def _unit_known(name, dirs):
    return any(os.path.exists(os.path.join(d, name)) for d in dirs)


def files(p, units=UNITS, dirs=UNIT_DIRS):
    """{path: text} of every file the wall needs on this machine. The slice's own unit file only when none exists (the
    workstation's stopgap, tools/host-reserve.sh, may have written one: its limits are then overridden by our drop-in)."""
    out = {os.path.join(units, f"{SLICE}.d", DROPIN): _slice_text(p)}
    protected = 0
    for name, mb in CONTROL:
        if _unit_known(name, dirs):
            out[os.path.join(units, f"{name}.d", DROPIN)] = f"{MARK}\n[Service]\nMemoryMin={mb}M\nCPUWeight={CONTROL_WEIGHT}\n"
            protected += mb
    if protected:                              # a child's minimum holds only up to what its parent slice protects
        out[os.path.join(units, "system.slice.d", DROPIN)] = f"{MARK}\n[Slice]\nMemoryMin={protected}M\n"
    return out


def known(units=UNITS):
    """Every path apply() can ever write on a host, whatever its units: undo removes each that carries MARK, so a lost or
    unwritten state file never leaves the wall behind."""
    return [os.path.join(units, SLICE), os.path.join(units, f"{SLICE}.d", DROPIN), os.path.join(units, "system.slice.d", DROPIN)] + \
           [os.path.join(units, f"{name}.d", DROPIN) for name, _ in CONTROL]


def _load(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def keep_reserve(ram, own, prev):
    """R for apply(): the one in force (`prev`) while the machine's own use still fits it and has not fallen by
    KEEP_BAND_MB (a use that moves a little never rewrites the wall); else reserve_mb(ram, own), back to the share once
    the own use fits it."""
    share = reserve_mb(ram)
    if own is None:
        return int(prev) if prev else share
    need = -(-(int(own) + share // 2) // OWN_STEP_MB) * OWN_STEP_MB
    if prev and need <= int(prev) < need + KEEP_BAND_MB:        # fits, and has not fallen by the band: the same wall
        return int(prev)
    return max(share, need)


def applied_plan(ram, cpus, read=_read, state=STATE):
    """The plan apply() put in force on this machine (its state file), when it is for this RAM and these CPUs; else the
    plan from RAM alone. wall_state and tick compare the kernel with this, never with a plan computed afresh."""
    try:
        d = json.loads(read(state) or "{}")
        p = d.get("plan") if isinstance(d, dict) else None
    except (ValueError, TypeError):
        p = None
    if isinstance(p, dict) and p.get("ram_mb") == int(ram) and p.get("cpus") == max(1, int(cpus or 1)) and \
            all(isinstance(p.get(k), int) and not isinstance(p.get(k), bool) for k in ("reserve_mb", "high_mb", "max_mb", "swap_mb")):
        return p
    return plan(ram, cpus)


def _sysctl_plan(ram, read):
    """{sysctl path: value} to raise; never lowered (an admin's larger value stays)."""
    out = {}
    want = {"/proc/sys/vm/min_free_kbytes": min(MIN_FREE_KB_CAP, int(ram) * 1024 // 64),
            "/proc/sys/vm/watermark_scale_factor": WATERMARK_SCALE}
    for path, v in want.items():
        have = (read(path) or "").strip()
        if have.isdigit() and int(have) < v:
            out[path] = (int(have), v)
    return out


def _locked(state, fn, wait_s=None):
    """apply() and undo() one at a time on a host: the master and its own agent both apply, and the kernel values undo must
    put back were read and written by both at once (audit L15-9). An exclusive lock beside the state file."""
    import fcntl
    try:
        fd = os.open(state + ".lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    except OSError:
        return fn()
    try:
        if wait_s is None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        else:                                      # the periodic apply never waits behind an undo that stops devices (up to
            end = time.monotonic() + wait_s        # 120 s): it skips this round (review 6 r4, item 6)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        return None
                    time.sleep(0.1)
        return fn()
    finally:
        os.close(fd)


def apply(*a, **k):
    return _locked(k.get("state", STATE), lambda: _apply(*a, **k), wait_s=3.0)


def undo(*a, **k):
    return _locked(k.get("state", STATE), lambda: _undo(*a, **k))


def _apply(ram=None, cpus=None, run=_run, read=_read, write=_write, units=UNITS, dirs=UNIT_DIRS, state=STATE, root=CGROUP, put=_put,
          off=OFF, force=False, switch=DYNAMIC):
    """Set the wall on this host. Idempotent and cheap when nothing changed (files are compared, the service manager is
    reloaded only on a change). Recomputed when RAM or CPUs change (a member upgrade). Never raises. While the off mark
    of an undo exists nothing is set (the periodic apply of the agent and the master must not undo an undo); `force`
    (`reserve apply` by hand) clears it.
    -> {"did": [what changed], "wall": wall_state(...), "off": True while it is off}"""
    did = []
    if os.path.exists(off):
        if not force:
            return {"did": [], "wall": wall_state(ram, root=root, read=read, off=off, state=state), "off": True}
        try:
            os.remove(off)
        except OSError:
            pass
    ram = ram or ram_mb(read)
    cpus = cpus or os.cpu_count()
    if not ram or not os.path.isfile(os.path.join(root, "cgroup.controllers")):
        return {"did": [], "wall": wall_state(ram, root=root, read=read, state=state)}
    p, changed = None, False
    try:
        st = _load(state)
        prev = st.get("plan") if isinstance(st.get("plan"), dict) else {}
        r_prev = prev.get("reserve_mb") if isinstance(prev.get("reserve_mb"), int) and not isinstance(prev.get("reserve_mb"), bool) else None
        same = r_prev and prev.get("ram_mb") == int(ram) and prev.get("cpus") == max(1, int(cpus or 1))
        p = plan(ram, cpus, reserve=keep_reserve(ram, host_use(root, read), r_prev if same else None))
        if same and p["reserve_mb"] > r_prev:  # never lower the hard wall under what the lab holds now: the kernel would end
            _, lab_used = mem_stat(read(os.path.join(root, SLICE, "memory.stat")))    # a device while memory is not tight
            if lab_used is not None and lab_used + KEEP_BAND_MB > p["max_mb"]:
                did.append(f"lab wall: kept as it is for now, the lab devices hold {lab_used} MB (it is lowered once they hold less)")
                p = plan(ram, cpus, reserve=r_prev)
        st["plan"] = p                         # first: the check reads this plan, even when a unit file below fails
        try:
            write(state, json.dumps(st, sort_keys=True))
        except OSError:
            pass
        st.setdefault("files", [])
        frag = os.path.join(units, SLICE)
        want = files(p, units, dirs)
        if not os.path.exists(frag):
            want[frag] = FRAGMENT
            st["fragment"] = frag              # ours: undo removes it (a fragment found here is never touched)
        for path, text in want.items():
            if read(path) != text:
                write(path, text)
                changed = True
            if path not in st["files"]:
                st["files"].append(path)
        for path in [f for f in st["files"] if f not in want and f != st.get("fragment")]:     # a control unit removed since
            try:
                os.remove(path); changed = True
            except OSError:
                pass
            st["files"].remove(path)
        for path, (was, v) in _sysctl_plan(ram, read).items():
            st.setdefault("sysctl", {}).setdefault(path, was)
            try:
                put(path, v)
                did.append(f"{os.path.basename(path)} {v}")
            except OSError:
                pass
        st["plan"] = p
        try:
            write(state, json.dumps(st, sort_keys=True))
        except OSError as e:                   # a full disk: the wall still goes up (undo finds its files by MARK)
            did.append(f"lab wall: its state file could not be written ({e})")
    except Exception as e:                     # the machine runs on; the wall says it is not in place, and why
        did.append(f"lab wall not set: {e}")
        if p is None:
            return {"did": did, "wall": wall_state(ram, root=root, read=read, off=off, state=state)}
    try:
        if changed:
            run(["systemctl", "daemon-reload"])
            did.append(f"lab wall: devices slow at {p['high_mb']} MB, stop at {p['max_mb']} MB, {p['reserve_mb']} MB and "
                       f"{p['reserve_cpus']} CPU kept for the machine")
        if (changed or not os.path.isdir(os.path.join(root, SLICE))) and os.path.exists(os.path.join(units, f"{SLICE}.d", DROPIN)):
            run(["systemctl", "start", SLICE])  # whenever its files are there: its group exists before the first device
    except Exception as e:
        did.append(f"lab wall not started: {e}")
    try:                                       # the runtime line switched off by hand: the static line comes back now
        if not os.path.exists(switch):
            cur = _num(read(os.path.join(root, SLICE, "memory.high")))
            if cur is not None and cur < p["high_mb"] - SLACK_MB:
                put(os.path.join(root, SLICE, "memory.high"), p["high_mb"] * 1048576)
                did.append(f"lab wall: slow-down line back at {p['high_mb']} MB (the runtime line is off)")
    except Exception as e:
        did.append(f"lab wall: slow-down line not put back: {e}")
    return {"did": did, "wall": wall_state(ram, root=root, read=read, off=off, state=state)}


class Hold:
    """Not in place is remembered for HOLD_S: a host whose own use sits near its reserve must not flip the answer every
    look (the ordered start would admit and refuse the devices of one start in turn; the card would blink)."""
    def __init__(self, hold_s=60.0):
        self.hold_s, self.last = hold_s, None

    def __call__(self, w, now):
        if not isinstance(w, dict):
            return w
        if not w.get("ok"):
            self.last = (now, w.get("why") or "")
            return w
        if self.last and now - self.last[0] < self.hold_s:
            return {**w, "ok": False, "why": f"{self.last[1]} (a moment ago; held for {int(self.hold_s)} s)"}
        return w


class Busy(RuntimeError):
    """Devices run in the lab slice: an undo would leave them where old code cannot see them."""
    def __init__(self, units):
        super().__init__(f"{len(units)} device(s) run in the lab slice ({', '.join(units)}): stop them first, or undo "
                         f"with --stop-devices")
        self.units = units


def in_slice(root=CGROUP):
    """The device units and scopes with a process in the lab slice."""
    out = []
    try:
        with os.scandir(os.path.join(root, SLICE)) as it:
            for d in it:
                if UNIT_RX.fullmatch(d.name) and "populated 1" in (_read(os.path.join(d.path, "cgroup.events")) or ""):
                    out.append(d.name)
    except OSError:
        pass
    return sorted(out)


STOP_WAIT_S = 120                          # a stopped device's last process is waited for this long (a scope's own stop
                                           # timeout is systemd's default, longer than the 30 s of one call)


def _undo(run=_run, put=_put, state=STATE, stop_devices=False, root=CGROUP, units=UNITS, off=OFF, mark=False,
         wait_s=STOP_WAIT_S, sleep=time.sleep, clock=time.monotonic):
    """Take back what apply() set: its files (by the state file, and every known path that carries MARK) and the kernel
    values it changed. Refused (Busy) while devices run in the slice: older code reads only system.slice and would start
    them a second time. `stop_devices` stops them first and goes on only once none is left (else Busy, with nothing
    taken back). `mark` (the command by hand only): leave the off mark, so no periodic apply sets it again; a package
    removal leaves none (the next install sets the wall as any install does).
    -> what was put back, the stopped units first ("stopped <unit>": the rollback starts those again with twinax's start)."""
    busy = in_slice(root)
    if busy and not stop_devices:
        raise Busy(busy)
    out = []
    if busy:
        if (run(["systemctl", "stop", "--no-block", *busy]) or (0,))[0] and len(busy) > 1:   # systemd 260+ refuses all
            for u in busy:                                                                 # when one went meanwhile
                run(["systemctl", "stop", "--no-block", u])
        end = clock() + wait_s
        while in_slice(root) and clock() < end:
            sleep(0.5)
        left = in_slice(root)
        if left:                               # before any mark or file goes: the refusal's reason holds for these
            raise Busy(left)
        out += [f"stopped {u}" for u in busy]
    st = _load(state)
    if mark:
        try:
            _write(off, f"{MARK}\n")          # first: an apply that runs during the undo does nothing
        except OSError:
            pass
    paths = list(dict.fromkeys(list(st.get("files", [])) + known(units)))
    for path in paths:
        mine = path in st.get("files", []) or (_read(path) or "").split("\n", 1)[0] == MARK
        if not mine or not os.path.exists(path):
            continue
        try:
            os.remove(path); out.append(path)
        except OSError:
            pass
        try:
            os.rmdir(os.path.dirname(path))    # only when it is empty: another drop-in in it stays
        except OSError:
            pass
    for path, was in (st.get("sysctl") or {}).items():
        try:
            put(path, was); out.append(f"{path}={was}")
        except OSError:
            pass
    if any(not o.startswith("stopped ") for o in out):
        run(["systemctl", "daemon-reload"])
    try:
        os.remove(state)
    except OSError:
        pass
    return out


def _num(text):
    t = (text or "").strip()
    return int(t) // 1048576 if t.isdigit() else None


def _psi(text):
    m = re.search(r"some avg10=([\d.]+)", text or "")
    return float(m.group(1)) if m else None


def outside(root=CGROUP):
    """Device units and scopes that run in system.slice (started before the wall, or where it could not be used)."""
    n = 0
    try:
        with os.scandir(os.path.join(root, "system.slice")) as it:
            for d in it:
                if UNIT_RX.fullmatch(d.name) and "populated 1" in (_read(os.path.join(d.path, "cgroup.events")) or ""):
                    n += 1
    except OSError:
        pass
    return n


def slice_ready(root=CGROUP):
    """The slice exists with a memory wall: a device may be started in it."""
    return _num(_read(os.path.join(root, SLICE, "memory.max"))) is not None


def mem_stat(text):
    """(anon, used) MB of a group's memory.stat: used = anon + shmem + kernel memory, never the file cache (it is given
    back on demand; MemAvailable leaves it out too)."""
    v = {}
    for line in (text or "").splitlines():
        k, _, n = line.partition(" ")
        if n.strip().isdigit():
            v[k] = int(n)
    if not v:
        return None, None
    kern = (v["kernel"] - v.get("slab_reclaimable", 0)) if "kernel" in v else \
        sum(v.get(k, 0) for k in ("kernel_stack", "pagetables", "percpu", "sock", "slab_unreclaimable"))       # reclaimable slab is given back
    return v.get("anon", 0) // 1048576, (v.get("anon", 0) + v.get("shmem", 0) + kern) // 1048576


def host_use(root=CGROUP, read=_read):
    """MB the machine's own programs hold that cannot be given back (anon + shmem + unreclaimable kernel memory): the
    root group's figure less the lab slice's. Measured directly, never from MemAvailable (which leaves out the kernel's
    own free-page reserve, and apply() raises that). Without a root memory.stat: /proc/meminfo's same parts. None unknown."""
    _, whole = mem_stat(read(os.path.join(root, "memory.stat")))
    if whole is None:
        mi = meminfo(read)
        if "AnonPages" not in mi:
            return None
        whole = sum(mi.get(k, 0) for k in ("AnonPages", "Shmem", "SUnreclaim", "KernelStack", "PageTables"))
    _, lab = mem_stat(read(os.path.join(root, SLICE, "memory.stat")))
    return max(0, whole - (lab or 0))


def dynamic_on(path=DYNAMIC):
    return os.path.exists(path)


def wall_state(ram=None, cpus=None, root=CGROUP, read=_read, extra_outside=0, dynamic=None, off=OFF, state=STATE):
    """Is the wall in place on this machine, read from the kernel (never from what was written)? The slice exists, its
    limits are the ones this machine's RAM gives (memory.high may sit lower while the runtime line is on), no device runs
    outside it (`extra_outside`: devices the caller knows of in other places, the master's own), and the host's own
    programs hold no more than the reserve (host_use: then the lab at its wall still leaves half the reserve free; past
    it the wall would let the lab take the machine's last RAM). Also its use (no file cache) and pressure now.
    -> {ok, why, reserve_mb, high_mb, max_mb, used_mb, anon_mb, avail_mb, host_mb, psi_mem, psi_cpu, tight}"""
    mi = meminfo(read)
    ram = ram or mi.get("MemTotal")
    p = applied_plan(ram, cpus or os.cpu_count(), read, state) if ram else {}
    out = {"ok": False, "why": "", "reserve_mb": p.get("reserve_mb"), "high_mb": None, "max_mb": None, "used_mb": None, "anon_mb": None,
           "avail_mb": mi.get("MemAvailable"), "psi_mem": None, "psi_cpu": None, "tight": False}
    if not os.path.isfile(os.path.join(root, "cgroup.controllers")):
        out["why"] = "this machine has no unified control group tree (cgroup v2): no memory wall for labs can be set"
        return out
    s = os.path.join(root, SLICE)
    top, high = _num(read(os.path.join(s, "memory.max"))), _num(read(os.path.join(s, "memory.high")))
    anon, used = mem_stat(read(os.path.join(s, "memory.stat")))
    if used is None:
        used = _num(read(os.path.join(s, "memory.current")))
    out.update(high_mb=high, max_mb=top, used_mb=used, anon_mb=anon,
               psi_mem=_psi(read(os.path.join(s, "memory.pressure"))), psi_cpu=_psi(read(os.path.join(s, "cpu.pressure"))))
    out["tight"] = bool((out["psi_mem"] or 0) >= TIGHT_PSI or (high and anon is not None and anon >= high))
    swap_text = read(os.path.join(s, "memory.swap.max"))      # absent: this kernel does not account swap per group
    unlimited = (swap_text or "").strip() == "max"           # swap not limited for labs: still not a wall (compressed swap
    swap = _num(swap_text) if swap_text is not None else (p or {}).get("swap_mb")   # takes RAM), but said as what it is (M-56)
    dyn = dynamic_on() if dynamic is None else dynamic
    high_ok = high is not None and p and (abs(high - p["high_mb"]) <= SLACK_MB or (dyn and high < p["high_mb"]))
    n = outside(root) + int(extra_outside or 0)
    own = out["host_mb"] = host_use(root, read)
    if os.path.exists(off):
        out["why"] = "the memory wall for labs was turned off by hand (reserve undo); `reserve apply` sets it again"
    elif top is None or high is None:
        out["why"] = "the memory wall for labs is not set up on this machine"
    elif unlimited:                                           # audit M-56: it read as "set by hand, or for another RAM size"
        out["why"] = ("the labs' swap is not limited (memory.swap.max is max): they could take the reserve through swap, which "
                      "may be compressed into RAM; `reserve apply` sets the limit")
    elif not p or abs(top - p["max_mb"]) > SLACK_MB or not high_ok or swap is None or abs(swap - p["swap_mb"]) > SLACK_MB:
        out["why"] = "the memory wall for labs here does not have the limits this machine's RAM gives (set by hand, or for another RAM size)"
    elif n:
        out["why"] = f"{n} device{'s' if n > 1 else ''} started before the memory wall still run{'s' if n == 1 else ''} outside it"
    elif own is None or own > p["reserve_mb"]:
        out["why"] = (f"this machine's own programs use more than its reserve ({own} MB of {p['reserve_mb']} MB): the lab devices "
                      "could still grow past what is free, so the wall alone does not keep the machine safe")
    else:
        out["ok"] = True
    return out


def dynamic_high(p, anon_mb, avail_mb):
    """The runtime slow-down line: the lab may grow only by what is free less the reserve (never above the static line,
    never under 256 MB)."""
    return max(256, min(p["high_mb"], int(anon_mb) + int(avail_mb) - reserve_mb(p["ram_mb"])))     # avail already leaves out own use


def tick(root=CGROUP, read=_read, put=_put, switch=DYNAMIC, off=OFF):
    """Once per heartbeat (agent) or 2 s (master): with the switch on, the slice's memory.high follows what the host's
    own programs leave; off (the default until the bench decides) it does nothing. -> the MB written, or None."""
    if os.path.exists(off) or not os.path.exists(switch):    # the wall turned off by hand stays off (audit L15-8)
        return None
    w = wall_state(root=root, read=read, dynamic=True)
    if w["high_mb"] is None or w["anon_mb"] is None or w["avail_mb"] is None or not w["reserve_mb"]:
        return None
    p = applied_plan(ram_mb(read), os.cpu_count(), read)
    want = dynamic_high(p, w["anon_mb"], w["avail_mb"])
    if abs(want - w["high_mb"]) <= SLACK_MB:
        return None
    try:
        put(os.path.join(root, SLICE, "memory.high"), want * 1048576)
        return want
    except OSError:
        return None


PLAIN_WHY = (("cgroup v2", "this system cannot set one"), ("turned off by hand", "it was turned off by hand"),
             ("not set up", "it is not set up yet"), ("limits this machine's RAM gives", "its limits were changed by hand"),
             ("outside it", "some devices started before it still run outside it"),
             ("own programs use more", "this machine's own programs are using the memory kept for them"))


def note(w, largest=()):
    """The member card's one line about the wall, or None. `largest`: [(name, MB)] of the biggest lab devices."""
    if not w:
        return None
    if not w.get("ok") and w.get("why"):          # one plain sentence on the card (owner 12-03: no MB, no internals)
        why = w["why"]
        for key, plain in PLAIN_WHY:
            if key in why:
                return f"Labs on this machine have no memory limit right now: {plain}."
        return "Labs on this machine have no memory limit right now."
    if w.get("tight"):
        big = ", ".join(f"{n} {mb / 1024:.1f} GB" if mb >= 1024 else f"{n} {int(mb)} MB" for n, mb in list(largest)[:3])
        return "host tight: the lab devices here are using all the RAM kept for them and slow down" + (f" (largest: {big})" if big else "")
    return None


def largest(rows, n=3):
    """[(name, MB)] of the devices using the most RAM, from status rows ({name, node, mem_mb})."""
    rows = [r for r in rows if isinstance(r.get("mem_mb"), (int, float)) and not isinstance(r.get("mem_mb"), bool) and r["mem_mb"] > 0]
    return [(r.get("name") or f"node {r.get('node')}", r["mem_mb"]) for r in sorted(rows, key=lambda r: -r["mem_mb"])[:n]]


OOM_RX = re.compile(r"oom-kill:constraint=(\w+).*?(?:oom_memcg=(\S*?)|global_oom),task_memcg=(\S*?),task=")


def oom_cause(lines, cgroup):
    """Which limit ended the device whose control group is named `cgroup` (twinax-<lab8>-<node>.service, or a master-run device's
    scope), from the kernel's OOM lines (newest last): "wall" (the lab slice was full), "own" (the device's own limit),
    "host" (the whole machine: the wall was not in place), or None (no OOM kill of it)."""
    found = None
    for line in lines:
        m = OOM_RX.search(line)
        if not m or cgroup not in m.group(3).split("/"):
            continue
        memcg = (m.group(2) or "").rstrip("/")      # a whole-machine OOM says `global_oom` and names no group
        if m.group(1) != "CONSTRAINT_MEMCG" or not memcg:
            found = "host"
        elif memcg.split("/")[-1] == SLICE:
            found = "wall"
        else:
            found = "own"
    return found


def kernel_lines(since, run=_run2):
    """[(epoch, text)] of the kernel's messages since `since`, from the journal (2 s at most). [] when unreadable."""
    rc, out = run(["journalctl", "-k", "-q", "--no-pager", "-o", "short-unix", f"--since=@{int(since)}"])
    got = []
    for line in (out.splitlines() if rc == 0 else []):
        ts, _, text = line.partition(" ")
        try:
            got.append((float(ts), text))
        except ValueError:
            got.append((since, line))
    return got


def oom_counters(root=CGROUP, read=_read):
    """(kills on the machine, kills in the lab slice): the kernel's own counters. None when neither can be read."""
    m = re.search(r"^oom_kill (\d+)", read("/proc/vmstat") or "", re.M)
    s = re.search(r"^oom_kill (\d+)", read(os.path.join(root, SLICE, "memory.events")) or "", re.M)
    return None if not m and not s else (int(m.group(1)) if m else None, int(s.group(1)) if s else None)


LAG_S = 10.0                  # how long the journal may lag behind the kernel's kill counters (OomLook)


class OomLook:
    """The kernel's OOM lines for deaths, read from the journal only when its kill counters moved since the last read
    (or for a death older than what was read): an ordinary crash costs two small file reads, not a program."""
    def __init__(self, run=_run2, root=CGROUP, read=_read, clock=time.time):
        self.run, self.root, self.read = run, root, read
        self.key, self.lines, self.since = oom_counters(root, read), [], clock()
        self.lock = threading.Lock()          # devices that end together ask from a thread each

    def lines_for(self, since):
        with self.lock:
            return self._lines_for(since)

    def _lines_for(self, since):
        cur = oom_counters(self.root, self.read)
        if cur is None or cur != self.key or since < self.since:
            lines = kernel_lines(since, self.run)
            # the counters moved but the journal has not the kill's line yet (it lags): read again at the next ask, not
            # cached as seen (audit L15-10: the death was then said as "stopped on its own")
            lagging = cur != self.key and not any("oom-kill" in t or "Killed process" in t for ts, t in lines if ts >= since)
            self.lines, self.since = lines, since
            now = getattr(self, "mono", time.monotonic)()
            if lagging and getattr(self, "moved_at", None) is None:
                self.moved_at = now
            # bounded by time: the journal is given LAG_S to write the kill's line (a kill of another program moves the
            # counters too and never brings one: review 6 r4, item 7; r5, c)
            if not lagging or now - self.moved_at >= LAG_S:
                self.key, self.moved_at = cur, None
        return [t for ts, t in self.lines if ts >= since]


def oom_sentence(cause, limit_mb=None):
    """What the user reads on the device for an OOM end, never "stopped on its own"."""
    if cause == "wall":
        return ("ended by the memory wall for labs: the lab devices on this machine had used all the RAM they may take, and "
                "the kernel ended this one so the machine itself keeps running")
    if cause == "own":
        return "ended because it used all the RAM it was given" + (f" ({int(limit_mb)} MB)" if limit_mb else "") + ": give it more RAM"
    if cause == "host":
        return "ended by the kernel: the whole machine ran out of memory (no memory wall for labs was in place)"
    return ""


def device_oom(cgroup, since, run=_run2, look=None):
    """-> (cause, sentence) for a device that has just ended, or (None, ""). `look`: an OomLook (no journal read while
    the kill counters stand still)."""
    try:
        lines = look.lines_for(since) if look else [t for _, t in kernel_lines(since, run)]
        cause = oom_cause(lines, cgroup)
    except Exception:
        cause = None
    return cause, oom_sentence(cause)


def cli(argv):
    """reserve.py apply | undo [--stop-devices] | status. -> exit code (undo refused while devices run in the slice: 1)."""
    what = (argv[:1] or ["status"])[0]
    if what == "apply":
        got = apply(force=True)                             # by hand: clears the off mark of an undo
        if got is None:
            print("busy: an undo or another apply holds the wall's lock; try again in a moment")
            return 1
        print(json.dumps(got, indent=1))
    elif what == "undo":
        try:
            got = undo(stop_devices="--stop-devices" in argv, mark=True)
            for line in got:                   # every unit stopped, one per line: the rollback starts those again
                if line.startswith("stopped "):
                    print(line)
            print("put back:", ", ".join(o for o in got if not o.startswith("stopped ")) or "nothing")
        except Busy as e:
            print(f"not undone: {e}", file=sys.stderr)
            return 1
    else:
        print(json.dumps(wall_state(), indent=1))
    return 0


if __name__ == "__main__":                     # the deploy's undo, and a look by hand
    sys.exit(cli(sys.argv[1:]))

#!/usr/bin/env python3
"""Devices made of several VMs (brief L6d), the agent's side: every part in the device's one unit, started in order,
wired inside the device, stopped as one.

    prepare(L, k, e, wd, inner, resolve) -> argv            (launcher._launch: what the unit runs instead of one QEMU)
    l6d_multirun.py run <plan>                              (that argv: the parts' supervisor, the unit's main process)
    l6d_multirun.py stop <plan> <seconds>                   (ExecStop of a device whose type honours the power button)

The master's spec (l6d_multivm.extend) gives `multivm.parts`: the control part first (its disks, console and QMP are the
device's own, exactly as for one VM), then the others, each with its image, size, QEMU options and NIC plan. Each NIC is a
lab port (a tap the launcher makes, as for any device), an internal link (a UDP tunnel between two parts on a loopback
address of the device's own, or a port of the hub that lives in the control part's QEMU), or unplugged. The parts' disks
are in <device folder>/parts/ (a wipe takes the folder), their consoles are unix sockets there with a log beside them.

The supervisor starts the control part, waits until its QEMU answers on its QMP socket (the hub of a device of three or
more parts lives in it), then starts the others together and waits until each answers: a device of eleven parts is up in
two QEMU start times, not eleven. It then sleeps in one system call until a part ends or the unit is stopped (waking only
every LOG_EVERY_S to keep the parts' console logs under LOG_MAX: one stat each): either way every part is stopped, the
last started first, and the supervisor ends, so the unit ends as one with nothing left (systemd's control group ends
anything a stop could miss). Python 3.10+ stdlib only."""
import json, os, re, signal, socket, sys, threading, time
import sync                                          # copy_qmp_args: each part's QEMU gets its copy socket too

PLAN = "multivm.json"                  # beside the device's disks; the master's snapshots read the parts' sockets from it
STOPPING = ".stopping"                 # beside the plan while the parts are asked to shut down
PARTS = "parts"
PRIVATE = 200                          # a non-lab NIC's place in the port list handed to qemu_command: 200 + its index (a
                                       # bundle has at most 81 lab ports, a part 24 NICs; a tap name takes up to 255)
START_WAIT_S = 30.0                    # how long one part's QEMU has to answer before the device's start is called failed
STOP_WAIT_S = 5.0                      # after the stop signal, how long the parts have before they are killed
CTL_WAIT_S = 3.0                       # the control part's own, after the others' (both inside the unit's TimeoutStopSec, 10 s)
STOPS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
SIGS = (signal.SIGCHLD, signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
LOG_MAX = 1 << 20                      # a part's console log is cut back to its last MB in <log>.1 past this size
LOG_EVERY_S = 30.0                     # how often the logs' sizes are looked at (a guest's serial output is bounded per look)
END_OK = re.compile(r"^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$")
HERE = os.path.dirname(os.path.abspath(__file__))


def is_multi(e):
    return bool((e or {}).get("multivm"))


def parts_of(e):
    return list(((e or {}).get("multivm") or {}).get("parts") or [])


def _end(v):
    """A wiring end from the spec: a loopback address and a port, nothing else (it goes into a QEMU option)."""
    ip, port = v
    if not END_OK.match(str(ip)) or not 1024 <= int(port) <= 65535:
        raise ValueError(f"bad wiring end {v!r}")
    return f"{ip}:{int(port)}"


def nic_ports(e, part):
    """The part's NICs in their order, as the port list qemu_command takes: a lab port is the device's own (its tap and
    MAC, by its port number); any other NIC gets a place of its own (PRIVATE + its index) that wire() then rewrites."""
    lab = {int(p["iface"]): p for p in e.get("ports") or []}
    out = []
    for n in part.get("nics") or []:
        if "lab" in n:
            out.append(lab[int(n["lab"])])
        else:
            out.append({"iface": PRIVATE + int(n["nic"]), "mac": n["mac"]})
    return out


def control_entry(e):
    """The device entry as qemu_command sees the control part: its size and its NICs. Its disks, run options, console,
    QMP socket and config disk stay the device's own (the master made the device's `qemu` the control part's)."""
    c = parts_of(e)[0]
    return {**{k: v for k, v in e.items() if k != "multivm"}, "ram": int(c["ram"]), "cpu": int(c["cpu"]),
            "uuid": c.get("uuid") or e.get("uuid"), "ports": nic_ports(e, c)}


def part_entry(e, part):
    q = dict(part.get("qemu") or {})
    if (e.get("qemu") or {}).get("cpu_mask"):
        q["cpu_mask"] = e["qemu"]["cpu_mask"]           # one device, one CPU model: every part can go where the control part can
    return {**{k: v for k, v in e.items() if k != "multivm"}, "name": f"{e['name']}-{part['name']}", "ram": int(part["ram"]),
            "cpu": int(part["cpu"]), "uuid": part.get("uuid") or "", "ports": nic_ports(e, part), "qemu": q, "day0": None}


def wire(argv, part):
    """qemu_command's argv of one part -> the same with its non-lab NICs wired inside the device: a UDP tunnel to the other
    part, a port of the hub, or no backend at all (the card is there, unplugged). The hub's ends toward the other parts
    are added at the end, each a tunnel joined to the hub."""
    out, rows = list(argv), {PRIVATE + int(n["nic"]): n for n in part.get("nics") or [] if "lab" not in n}
    hub_id = {name: i for i, name in enumerate(sorted({str(n["hub"]) for n in rows.values() if n.get("hub")} |
                                                      {str(h.get("link")) for h in part.get("hubs") or []}))}   # one hub per internal link
    for i in range(len(out) - 1):
        if out[i] != "-netdev":
            continue
        m = re.match(r"^tap,id=nt(\d+),", out[i + 1])
        if not m or int(m.group(1)) not in rows:
            continue
        n, nid = rows[int(m.group(1))], f"nt{m.group(1)}"
        if n.get("udp"):
            out[i + 1] = f"socket,id={nid},udp={_end(n['udp']['remote'])},localaddr={_end(n['udp']['local'])}"
        elif n.get("hub"):
            out[i + 1] = f"hubport,id={nid},hubid={hub_id[str(n['hub'])]}"
        else:
            out[i], out[i + 1] = None, None               # unplugged: no backend; the card's netdev= goes too
            for j in range(len(out)):
                if isinstance(out[j], str) and f",netdev={nid}," in out[j] + ",":
                    out[j] = re.sub(rf",netdev={nid}(?=,|$)", "", out[j])
    out = [x for x in out if x is not None]
    for m, h in enumerate(part.get("hubs") or []):
        out += ["-netdev", f"socket,id=nh{m},udp={_end(h['remote'])},localaddr={_end(h['local'])}",
                "-netdev", f"hubport,id=nhp{m},hubid={hub_id[str(h.get('link'))]},netdev=nh{m}"]
    return out


def smbios_args(q):
    """SR OS reads its card line from SMBIOS (l6d_multivm.product). A comma is doubled: QEMU's own escape."""
    s = str((q or {}).get("smbios") or "")
    return ["-smbios", "type=1,product=" + s.replace(",", ",,")] if s.startswith("TIMOS:") else []


def paths(wd, name):
    d = os.path.join(wd, PARTS)
    return {"dir": d, "qmp": os.path.join(d, f"qmp-{name}.sock"), "console": os.path.join(d, f"console-{name}.sock"),
            "log": os.path.join(d, f"console-{name}.log")}


def disk_name(part, file):
    """A part's disk as the master knows it (its synced copy, a Move's seed list) and as its file here is named."""
    return f"{part}-{file}"


def sync_disks(e, wd):
    """[(disk name, block node, QMP socket)] of the other parts' own disks: each is copied to the master through its own
    QEMU, as the control part's are through the device's (audit 12-08, M42: only the control part's were listed, so a
    quick move started every other part from its image and said the device ran)."""
    import launcher as lmod
    return [(disk_name(p["name"], d["file"]), lmod.node_name(i), paths(wd, p["name"])["qmp"])
            for p in parts_of(e)[1:] for i, d in enumerate((p.get("qemu") or {}).get("disks") or []) if not d.get("cdrom")]


def limits(e):
    """(MemoryMax MB, CPUQuota %) of the unit: every part's RAM plus QEMU's own overhead, and one core above each part's
    vCPUs for its QEMU's own threads (the rule of one QEMU device, launcher.unit_command, taken per part)."""
    mem = cpu = 0
    for p in parts_of(e):
        r = int(p["ram"])
        mem += r + max(256, r // 4)
        cpu += (max(1, int(p["cpu"])) + 1) * 100
    return mem, cpu


def stop_command(wd, grace):
    return f"{sys.executable} {os.path.abspath(__file__)} stop {os.path.join(wd, PLAN)} {grace}"


def _ungated(inner):
    """(the start gate's words, the command behind them): launcher._gated puts `sh -c '... exec "$@"' <gate>` in front."""
    if len(inner) >= 4 and inner[0] == "sh" and inner[1] == "-c" and 'exec "$@"' in inner[2]:
        return list(inner[:4]), list(inner[4:])
    return [], list(inner)


def prepare(L, k, e, wd, control_argv, resolve):
    """The unit's command for a device of several parts: every other part's image fetched and its disks made, every
    part's QEMU line written to the plan, and the supervisor's argv returned (behind the start gate, when there is one).
    `control_argv` = what the unit would run for the control part alone: qemu_command's line (it gives the control part's
    size and NICs for a device of several VMs), the console's wrapper in front when the recorder is native."""
    import launcher as lmod
    if e.get("incoming"):
        raise lmod.LaunchError("a device made of several VMs is moved by a restart, never live")
    gate, control_argv = _ungated(control_argv)
    parts = parts_of(e)
    plan = [{"name": parts[0]["name"], "argv": wire(control_argv, parts[0]), "qmp": lmod.qmp_socket(wd), "console": None}]
    seeded = _seeded_at(wd, e)
    for p in parts[1:]:
        where = paths(wd, p["name"])
        os.makedirs(where["dir"], exist_ok=True)
        q = p["qemu"]
        try:
            base = L.cache.ensure("qemu", p["image"], [{"file": d["file"], "size": d.get("size")} for d in q["disks"]])
        except Exception as err:
            raise lmod.LaunchError(f"its {p['name'].upper()} image {p['image']}: {err}")
        drives = {}
        for d in q["disks"]:
            name = disk_name(p["name"], d["file"])
            if d.get("cdrom"):
                drives[d["file"]] = base[d["file"]]
                continue
            # the device's entry goes with it: a Move whose master names a synced copy of this part's disk takes it (it
            # started from a blank disk in every case before, full review 12-06, B23). One that names a copy of the
            # device and none of this part's disk is refused: the control part would run with what it wrote and this
            # part from its image, and the device would be called running (audit 12-08, M42)
            # An overlay of this part already here counts only when written since this machine took that copy: one older
            # is from an earlier run here, another day's, and would start beside the copy's control part (helper item 17)
            local = os.path.join(where["dir"], os.path.splitext(name)[0] + ".qcow2")
            if e.get("seed") and name not in (e.get("seed") or []) and (
                    not os.path.exists(local) or (seeded is not None and os.path.getmtime(local) < seeded)):
                raise lmod.LaunchError(f"the disk of its {p['name'].upper()} part was never copied to the server: start it once on the "
                                       "machine it ran on (its disks are copied from there), or wipe it to start it fresh here")
            drives[d["file"]] = L._overlay(where["dir"], name, L._plain(base[d["file"]]), k, e)
        serial = ["-chardev", f"socket,id=twinaxser,path={where['console']},server=on,wait=off,logfile={where['log']},logappend=on",
                  "-serial", "chardev:twinaxser"]          # appended (O_APPEND): the supervisor can cut it back under QEMU
        argv = lmod.qemu_command(part_entry(e, p), drives, None, resolve, serial=serial, named=True) + ["-qmp", f"unix:{where['qmp']},server=on,wait=off", *sync.copy_qmp_args(where["qmp"])]
        plan.append({"name": p["name"], "argv": wire(argv, p), "qmp": where["qmp"], "console": where["console"], "log": where["log"]})
    path = os.path.join(wd, PLAN)
    with open(path + ".tmp", "w") as f:
        json.dump({"lab": e["lab"], "node": int(e["node"]), "parts": plan}, f)
    os.replace(path + ".tmp", path)
    return gate + [sys.executable, os.path.abspath(__file__), "run", path]


def _seeded_at(wd, e):
    """When this machine took the device's copy from the server: its seeded disks' marks (written once, at the take),
    the newest; None when none is marked here."""
    times = []
    for name in e.get("seed") or []:
        try:
            times.append(os.path.getmtime(os.path.join(wd, os.path.splitext(name)[0] + ".qcow2.seed")))
        except OSError:
            pass
    return max(times) if times else None


# ---------------------------------------------------------------- the supervisor (the unit's main process)
def say(text):
    print(f"multivm: {text}", flush=True)


def _answers(sock_path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(0.5)
        s.connect(sock_path)
        return True
    except OSError:
        return False
    finally:
        s.close()


def _gone(path):
    try:
        os.remove(path)
    except OSError:
        pass


def cut_log(path, limit=LOG_MAX, fresh=False):
    """A part's console log kept bounded: past `limit` (or always when `fresh`, before its part starts) its last `limit`
    bytes go to <log>.1 and the log is emptied in place. QEMU appends to it (O_APPEND), so its next line lands at the new
    end; the log's own file stays (a rename would leave QEMU writing to the old one). -> True when it was cut."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        size = os.fstat(fd).st_size
        if size <= limit and not (fresh and size):
            return False
        os.lseek(fd, max(0, size - limit), os.SEEK_SET)
        keep = os.read(fd, limit)
        try:
            with open(path + ".1.tmp", "wb") as f:
                f.write(keep)
            os.replace(path + ".1.tmp", path + ".1")
        except OSError:
            _gone(path + ".1.tmp")                         # a full disk: no half-written tail is left to fill it further
            raise
        os.ftruncate(fd, 0)
        return True
    finally:
        os.close(fd)


class Runner:
    """The parts of one device: started in order, watched, stopped as one. `spawn(argv)` -> pid, `answers(path)` and
    `clock` are injected in tests (the real ones start processes and dial sockets)."""

    def __init__(self, plan, spawn=None, answers=_answers, clock=time.monotonic, start_wait=START_WAIT_S, stop_wait=STOP_WAIT_S, stopping=None):
        self.plan, self.answers, self.clock = plan, answers, clock
        self.stopping = stopping          # the file `stop` makes: parts that end after it were asked to
        self.spawn = spawn or (lambda argv: os.posix_spawnp(argv[0], argv, dict(os.environ), setsigmask=(), setsigdef=SIGS))
        self.start_wait = float(plan.get("start_wait_s") or start_wait)     # the plan may say (tests; a slow machine)
        self.stop_wait = float(plan.get("stop_wait_s") or stop_wait)
        self.log_every = float(plan.get("log_every_s") or LOG_EVERY_S)
        self.log_max = int(plan.get("log_max") or LOG_MAX)
        self.kids = []                    # [name, pid, exit status or None], in start order
        self.log_said = set()             # parts whose log could not be cut back: said once, not at every look

    def _cut(self, p, fresh=False):
        """A part's console log kept bounded. Never the device's end: on a full disk this raised, left the loop below and
        every part was stopped with it (audit 12-08, M105); the log is tried again at the next look."""
        try:
            cut_log(p["log"], self.log_max, fresh=fresh)
            self.log_said.discard(p["name"])
        except OSError as e:
            if p["name"] not in self.log_said:
                self.log_said.add(p["name"])
                say(f"part {p['name']}: its console log was not cut back ({e}); tried again every {self.log_every:g} s")

    def _signal(self, timeout):
        """The next signal (number) within `timeout` seconds, or None. The signals are blocked: nothing runs in between."""
        got = signal.sigtimedwait(SIGS, max(0.0, timeout)) if timeout is not None else signal.sigwaitinfo(SIGS)
        return got.si_signo if got else None

    def _reap(self):
        """Statuses of the parts that ended since the last look: [(name, words)]."""
        out = []
        for kid in self.kids:
            if kid[2] is not None:
                continue
            try:
                pid, status = os.waitpid(kid[1], os.WNOHANG)
            except ChildProcessError:
                pid, status = kid[1], 0
            if pid:
                kid[2] = status
                code = os.waitstatus_to_exitcode(status)
                out.append((kid[0], f"exit code {code}" if code >= 0 else f"signal {-code}"))
        return out

    def stop(self):
        """Every part still running is asked to end, the last started first, each one waited for (a QEMU ends within
        milliseconds of the signal) before the next is asked; what is left when stop_wait is over is killed. The control
        part has a time of its own: one stuck card took all of it, and the device's disk was cut off (final audit, agy A-13)."""
        self._end_parts(self.kids[1:], self.stop_wait)
        self._end_parts(self.kids[:1], min(CTL_WAIT_S, self.stop_wait))

    def _end_parts(self, kids, wait):
        end = self.clock() + wait
        for kid in reversed(kids):
            if kid[2] is not None:
                continue
            try:
                os.kill(kid[1], signal.SIGTERM)
            except ProcessLookupError:
                pass
            while kid[2] is None and self.clock() < end:
                self._reap()
                if kid[2] is None:
                    self._signal(min(0.05, max(0.0, end - self.clock())))
        for kid in kids:
            if kid[2] is None:
                self._reap()
            if kid[2] is None:
                try:
                    os.kill(kid[1], signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    os.waitpid(kid[1], 0)
                except ChildProcessError:
                    pass
                kid[2] = -9
                say(f"part {kid[0]} did not end in {wait:g} s: killed")

    def _asked(self, sig):
        """Is a stop of the device under way? The parts may end before its signal is read (final audit, agy A-14)."""
        return sig in STOPS or bool(signal.sigpending() & set(STOPS)) or bool(self.stopping and os.path.exists(self.stopping))

    def run(self):
        """-> the unit's exit code: 0 after a stop, 1 when a part ended or never came up."""
        signal.pthread_sigmask(signal.SIG_BLOCK, SIGS)
        if self.stopping:
            _gone(self.stopping)                           # of the run before
        try:
            parts = self.plan["parts"]
            for wave in (parts[:1], parts[1:]):            # the control part first; the others once it answers
                for p in wave:
                    for f in (p.get("qmp"), p.get("console")):
                        if f:
                            _gone(f)                      # a socket of the run before: never dialled as this one's
                    if p.get("log"):
                        self._cut(p, fresh=True)          # the run before's tail kept in <log>.1
                    self.kids.append([p["name"], self.spawn(p["argv"]), None])
                    say(f"part {p['name']} started (pid {self.kids[-1][1]})")
                end = self.clock() + self.start_wait
                for p in wave:
                    while not (p.get("qmp") is None or self.answers(p["qmp"])):
                        sig = self._signal(0.05)
                        dead = self._reap()
                        if dead or sig in STOPS:
                            asked = self._asked(sig)
                            for name, how in dead:
                                say(f"part {name} ended while starting ({how})")
                            if asked:
                                say(f"stop asked while part {p['name']} was starting: every part ends")
                            self.stop()
                            return 0 if asked else 1
                        if self.clock() >= end:
                            say(f"part {p['name']} did not answer in {self.start_wait:g} s")
                            self.stop()
                            return 1
            say("every part runs: " + ", ".join(k[0] for k in self.kids))
            while True:
                sig = self._signal(self.log_every)
                for p in parts:
                    if p.get("log"):
                        self._cut(p)
                dead = self._reap()
                asked = self._asked(sig)
                for name, how in dead:
                    say(f"part {name} ended ({how})" + ("" if asked else ": the device stops with it"))
                if dead and not asked:
                    self.stop()
                    return 1
                if sig in STOPS:
                    say("stop asked: every part ends")
                    self.stop()
                    return 0
                if all(k[2] is not None for k in self.kids):    # every part shut itself down: nothing left to wait for
                    return 0
        finally:
            if any(k[2] is None for k in self.kids):       # never a part left behind, whatever happened above
                self.stop()


def powerdown_all(plan, seconds):
    """ExecStop of a device whose type honours the power button: every part's button at once, back when all went or the
    seconds are over (qstop.powerdown per part)."""
    import qstop
    said = {}

    def one(p):
        said[p["name"]] = qstop.powerdown(p["qmp"], seconds)
    threads = [threading.Thread(target=one, args=(p,)) for p in plan.get("parts") or [] if p.get("qmp")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(seconds + 3)
    return said


def main(argv):
    if len(argv) >= 2 and argv[0] == "run":
        with open(argv[1]) as f:
            plan = json.load(f)
        return Runner(plan, stopping=argv[1] + STOPPING).run()
    if len(argv) >= 2 and argv[0] == "stop":
        with open(argv[1]) as f:
            plan = json.load(f)
        try:
            open(argv[1] + STOPPING, "w").close()          # a part that is down first does not cut the others' shutdown short
        except OSError:
            pass
        said = powerdown_all(plan, float(argv[2]) if len(argv) > 2 else 5.0)
        print("parts asked to shut down: " + ", ".join(f"{k} {v}" for k, v in said.items()))
        return 0
    print("usage: l6d_multirun.py run <plan> | stop <plan> [seconds]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

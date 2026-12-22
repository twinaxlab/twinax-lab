"""Ordered start (engine step 5c, spec section 8): a lab starts in an order and at a pace its machines can take.

    rank_keys(priority, links, expect)  -> {id: key}       the order: priority, then the slowest to get ready, then the most connected
    rank(nodes, links, serial, expect)  -> [node id]       the same as a list, serial-joined devices kept together
    Starts(facts, usage, tuning)        one queue per machine, shared by every lab that starts there
        .run(items, serial)             push a start's devices and wait until each was started, said not to fit, or replaced
        .ready(lab, node) / .gone(lab, node) / .poke()     what lets the queue go on: events, never a timer
    tune(tuning, machine, results)      keeps the pace of the fastest measured sweep

The order. The user's priority first (the type's `start.priority`, a node's own `priority`; lower first). Then the device
that takes longest to get ready (its measured time on that machine, else on the cluster), so the slowest boot is never
the last one begun: the all-ready time is the tail, and starting the longest jobs first is what shortens it (Graham's
LPT rule). A device whose type was never measured counts as the slowest measured one of the start (begun early; its
first boot measures it). With nothing measured at all this is the spec's rule: then the most connected first, then the id.
Devices joined by a serial link go together, at the later of their places.

The pace, per machine, from what that machine reports: its running set (every device running there, whoever started
it: CPU time so far, RAM used, nominal RAM, ready or not, whether its recorder looks for a readiness line). A running
device holds a slot while it is not ready, its recorder looks for its line, its type is not one that gets ready in under
a second, and its own CPU use (sampled here, at least 0.5 s apart) has not been idle two looks in a row. A device just
let go holds one until it shows in the running set (dropped when it is absent two looks running). The next device goes
as soon as the slots in use leave room for it (slots = the machine's CPUs minus the one kept for the machine itself, or
the measured best), or at once when nothing is starting there, or when the machine is calm (CPU pressure under its
threshold). A holder that never says ready is passed over once the head of the queue has waited twice the worst time
to ready ever measured for the holders (data, not a fixed timer; a holder whose readiness was never measured anywhere
holds no slot once it runs). A slot is a window that slides, not a wave that waits for its slowest.

RAM paces the start (it is not the host's guarantee: that is the cgroup wall of docs/briefs/host-reserve.md, where a
lab's own devices hit their wall, never the machine): a device goes only when it fits what the machine has free, minus
its reserve, minus what its devices that are not ready yet may still take (nominal less used), minus the devices just let
go, and never more than the wall has left. Only on a machine whose wall is in place (its facts' `wall.ok`, read from the
kernel there, and no device of its running set outside it): there a ready device's growth is the wall's to bound. On a
machine without it (an old agent, a failed setup, a device started before the wall or placed outside it) every running
device owes its full nominal RAM, ready or not, and the sentence of a device that does not fit says why.
A machine that does not say how much RAM is free admits nothing until it does. The restart
of a device that has just stopped there is not judged again (its own RAM made the room, as a reload). One that does not
fit is not started and is said so in one sentence; nothing waits on it. A machine that does not answer gets its
waiting devices let go at once: the start path then says the start waits for that machine. Nothing becomes ready by time
and no device waits for a clock; the 1 s look is only for the machine's own figures, and only while devices wait.

Pure apart from its own threads: facts, usage and the clock are given in. stdlib only."""
import logging, threading, time

DEFAULT_PRIORITY = 50
LOAD_PER_CPU = 0.7            # without pressure figures: the machine is calm when load per CPU is under this
CALM_PSI = 10.0               # % of the last look in which some task waited for a CPU: under it the machine has room (until measured)
IDLE_PCT = 20.0               # a running device using less than this % of one CPU is not booting hard: it holds no slot
RESERVE_CPUS = 1              # CPUs labs never get, unless the machine reports its own figure (`reserve_cpus`)
DEFAULT_SLOTS = 4             # a machine that reports no CPU count: what the old start did (four at a time)
TICK_S = 1.0                  # while devices wait: how often the machine's figures are looked at again
log = logging.getLogger("engine")


def rank_keys(priority, links=None, expect=None):
    """priority: {id: number or None}. links: {id: number of connected interfaces}. expect: {id: seconds to ready or None}.
    -> {id: sort key}, smaller first."""
    links, expect = links or {}, expect or {}
    known = [float(v) for v in expect.values() if v is not None]
    slow = max(known, default=0.0)
    return {n: (priority[n] if priority[n] is not None else DEFAULT_PRIORITY,
                -(float(expect[n]) if expect.get(n) is not None else slow), -int(links.get(n, 0)), n) for n in priority}


def rank(nodes, links=None, serial=(), expect=None):
    """nodes: {id: priority or None}. -> ids in start order. Two devices joined by a serial link start together, at the
    later of their two places (the one that would start last decides)."""
    keys = rank_keys(nodes, links, expect)
    order = sorted(nodes, key=lambda n: keys[n])
    group = {n: n for n in nodes}                                # serial pairs, merged into groups (union-find)

    def root(n):
        while group[n] != n:
            group[n] = group[group[n]]
            n = group[n]
        return n
    for a, b in serial:
        if a in group and b in group:
            group[root(a)] = root(b)
    place = {n: i for i, n in enumerate(order)}
    last = {}
    for n in order:
        r = root(n)
        last[r] = max(last.get(r, -1), place[n])
    return sorted(nodes, key=lambda n: (last[root(n)], place[n]))


def groups(order, serial=()):
    """The same order as lists of ids that must start together (serial-joined devices together, the others alone)."""
    seen, out, mates = set(), [], {}
    for a, b in serial:
        mates.setdefault(a, set()).add(b); mates.setdefault(b, set()).add(a)
    for n in order:
        if n in seen:
            continue
        pack, todo = [], [n]
        while todo:
            x = todo.pop()
            if x in seen or x not in order:
                continue
            seen.add(x); pack.append(x)
            todo.extend(mates.get(x, ()))
        out.append(sorted(pack, key=order.index))
    return out


def slots(tuning, machine, facts):
    """How many CPUs' worth of devices may boot at once on this machine: what was measured for it, else its CPUs minus
    the ones kept for the machine itself, else four."""
    t, f = (tuning or {}).get(machine) or {}, facts or {}
    if t.get("wave"):
        return max(1, int(t["wave"]))
    cpus = f.get("cpus")
    if not cpus:
        return DEFAULT_SLOTS
    keep = f.get("reserve_cpus")
    return max(1, int(cpus) - int(RESERVE_CPUS if keep is None else keep))


def wave_size(tuning, machine, cpus_fast=None):
    """(kept for the bench sweep) the measured slots of a machine, else `cpus_fast`, else four."""
    t = (tuning or {}).get(machine) or {}
    return max(1, int(t.get("wave") or cpus_fast or DEFAULT_SLOTS))


def calm(tuning, machine, facts):
    """Has this machine room though its slots are taken? CPU pressure now (`psi_cpu_now`, from the kernel's running
    total between two looks; else its 10 s average) under the machine's measured threshold, else CALM_PSI. Without
    pressure figures (an old kernel, a container host): load per CPU. Nothing known: no (only the slots then)."""
    t, f = (tuning or {}).get(machine) or {}, facts or {}
    psi = f.get("psi_cpu_now") if f.get("psi_cpu_now") is not None else f.get("psi_cpu")
    if psi is not None:
        return float(psi) <= float(t["psi_cpu"] if t.get("psi_cpu") is not None else CALM_PSI)
    load, cpus = f.get("load1"), f.get("cpus")
    if load is None or not cpus:
        return False
    return float(load) / float(cpus) < LOAD_PER_CPU


def _gb(mb):
    return f"{mb / 1024:.1f} GB" if mb >= 1024 else f"{int(max(mb, 0))} MB"


class Item:
    """One device of a start. launch() -> True when its process runs (blocks while it starts); wanted() -> False once a
    later verb replaced this start (it is then let go at once and its start does nothing); refuse(sentence).
    quick: its type gets ready in under a second (holds no slot). worst_s: its type's worst measured time to ready."""
    __slots__ = ("lab", "node", "machine", "units", "need_mb", "pattern", "key", "name", "launch", "wanted", "refuse", "state", "run",
                 "quick", "worst_s", "up_at")

    def __init__(self, lab, node, machine, launch, wanted=lambda: True, refuse=lambda why: None, units=1, need_mb=0, pattern=True,
                 key=None, name=None, quick=False, worst_s=None):
        self.lab, self.node, self.machine, self.launch, self.wanted, self.refuse = lab, int(node), machine, launch, wanted, refuse
        self.units, self.need_mb, self.pattern = max(1, int(units or 1)), max(0, int(need_mb or 0)), bool(pattern)
        self.key, self.name = key if key is not None else (DEFAULT_PRIORITY, 0, 0, int(node)), name or f"node {node}"
        self.quick, self.worst_s = bool(quick), worst_s
        self.state, self.run, self.up_at = "waiting", None, 0   # waiting, launching, up, ready, gone; up_at: reads begun when it came up


class _Run:
    def __init__(self, n):
        self.left, self.done = n, threading.Event()
        if not n:
            self.done.set()

    def one(self):
        self.left -= 1
        if self.left <= 0:
            self.done.set()


SAMPLE_S = 0.5                # a device's CPU is sampled at least this far apart (shorter windows read 0 for a busy device)
IDLE_LOOKS = 2                # idle this many looks in a row before its slot is free
ABSENT_LOOKS = 2              # a device let go that is not in its machine's running set this many looks running holds nothing
PASS_FACTOR = 2               # the head passes a holder that never says ready after this many times its worst measured time
NOFREE_S = 60.0               # starts wait this long for a machine that does not say its free RAM, then are refused with why (M-55)
WALL_HOLD_S = 60.0            # a machine seen without its wall counts so this long: its devices are not admitted and refused in turn


class Starts:
    def __init__(self, facts, usage=None, tuning=None, spawn=None, background=True, tick=TICK_S, clock=time.monotonic):
        """facts(machine) -> {name, usable, free_mb, reserve_mb, cpus, reserve_cpus, psi_cpu_now, psi_cpu, load1} (any may
        be missing). usage(machine) -> the running set {(lab, node): {cpu_s, mem_mb, nominal_mb, ready, pattern, quick,
        worst_s, units}}. tuning() -> the measured pace per machine ({machine: {wave, psi_cpu}}). spawn(fn): runs a
        launch (a thread by default). facts and usage are read outside the queue's lock."""
        self.facts, self.usage = facts, usage or (lambda m: {})
        self.tuning = tuning or (lambda: {})
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True, name="ordered start").start())
        self.background, self.tick, self.clock = background, tick, clock
        self.cv = threading.Condition()
        self.waiting, self.held, self.seq, self.thread, self.gen = {}, {}, 0, None, 0
        self.absent, self.samples, self.idle, self.head, self.seen = {}, {}, {}, {}, {}
        self.stopped = {}             # (lab, node) -> the machine it was running on when a stop or wipe was asked of it
        self.passed = {}              # machine -> keys of holders already passed over (they hold no slot any more)
        self.reads, self.said = 0, set()
        self.nowall = {}              # machine -> (when it was last seen without its wall, why)
        self.nofree = {}              # machine -> since when it has not said its free RAM while starts wait

    # ---- in
    def run(self, items, serial=(), wait=True, first=False):
        """Push the devices of one start (any machines) and, with `wait`, return once every one of them was launched,
        refused or replaced. Serial-joined devices on one machine go together. `first`: a move's start, ahead of the
        queue (its own wait must not run out behind it)."""
        items = list(items)
        run = _Run(len(items))
        by = {}
        for it in items:
            it.run, it.state = run, "waiting"
            by.setdefault(it.machine, []).append(it)
        with self.cv:
            for m, its in by.items():
                ids = {it.node: it for it in its}
                pairs = [(a, b) for a, b in serial if a in ids and b in ids]
                order = [it.node for it in sorted(its, key=lambda it: it.key)]
                q = self.waiting.setdefault(m, [])
                for g in groups(order, pairs):
                    self.seq += 1
                    q.append(((0 if first else 1,) + tuple(max(ids[n].key for n in g)), self.seq, [ids[n] for n in g]))
                q.sort(key=lambda e: (e[0], e[1]))          # labs starting on one machine share its queue, by rank
            self._wake()
        if wait:
            run.done.wait()
        return run

    def withdraw(self, items):
        """Take back the devices of a start that are still waiting (its caller starts them another way). -> those."""
        mine, out = {id(it) for it in items}, []
        with self.cv:
            for m, q in self.waiting.items():
                keep = []
                for key, seq, g in q:
                    out += [it for it in g if id(it) in mine]
                    g = [it for it in g if id(it) not in mine]
                    if g:
                        keep.append((key, seq, g))
                q[:] = keep
        return out

    def ready(self, lab, node):
        """Its console said it is ready: its slot is free."""
        with self.cv:
            for held in self.held.values():
                it = held.get((lab, int(node)))
                if it is not None and it.state in ("launching", "up"):
                    it.state = "ready"
            self._wake()

    def gone(self, lab, node):
        """It was stopped, wiped, moved or removed: it holds nothing here. One still waiting is let go at the next look (its
        start finds that a later verb took its place)."""
        k = (lab, int(node))
        with self.cv:
            for m, held in self.held.items():
                it = held.pop(k, None)
                if it is not None:
                    it.state = "gone"
            self._wake()

    def stopped_on(self, lab, node, machine):
        """A stop or wipe was asked of a device running on `machine` (said by the verb, which saw it run there): its next
        start there is not judged on RAM again, as a reload is not (its own RAM made that room). Only there, and only
        until it has started again or another device has been let go on that machine."""
        with self.cv:
            self.stopped[(lab, int(node))] = machine

    def poke(self):
        with self.cv:
            self._wake()

    def pending(self):
        """{machine: [(lab, node)]} still waiting (for the report and the tests)."""
        with self.cv:
            return {m: [(it.lab, it.node) for _, _, g in q for it in g] for m, q in self.waiting.items() if q}

    # ---- the queue
    def _wake(self):
        self.gen += 1
        if not self.background:
            return
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._loop, daemon=True, name="ordered start")
            self.thread.start()
        self.cv.notify_all()

    def _read(self, machines):
        """Each machine's figures and running set, outside the lock (a /proc scan must not hold every verb up)."""
        out = {}
        for m in machines:
            try:
                f = self.facts(m) or {}
            except Exception:
                log.exception("ordered start: no figures for %s", m)
                f = {}
            try:
                used = self.usage(m) or {}
            except Exception:
                log.exception("ordered start: no running set for %s", m)
                used = None
            out[m] = (f, used)
        return out

    def _loop(self):
        while True:
            try:
                with self.cv:
                    ms, gen = [m for m, q in self.waiting.items() if q], self.gen
                    self.reads += 1
                    rno = self.reads
                snaps = {m: v + (rno,) for m, v in self._read(ms).items()}
                with self.cv:
                    go = self._pass(snaps)
                    if not go and self.gen == gen:
                        self.cv.wait(self.tick if any(self.waiting.values()) else None)
                for it in go:
                    self._launch(it)
            except Exception:
                log.exception("ordered start: the queue's look failed")       # never the end of the queue
                time.sleep(self.tick)

    def step(self):
        """One look at every queue, launches included (tests drive it this way, with background=False)."""
        with self.cv:
            ms = [m for m, q in self.waiting.items() if q]
            self.reads += 1
            rno = self.reads
        snaps = {m: v + (rno,) for m, v in self._read(ms).items()}
        with self.cv:
            go = self._pass(snaps)
        for it in go:
            self._launch(it)
        return [(it.lab, it.node) for it in go if not isinstance(it, _Refused)]

    def _sample(self, m, used, now):
        """The order's own CPU samples of each running device: idle looks in a row."""
        for k, e in used.items():
            cpu = e.get("cpu_s")
            if cpu is None:
                continue
            sk = (m,) + k
            prev = self.samples.get(sk)
            if prev is None or cpu < prev[1]:
                self.samples[sk], self.idle[sk] = (now, float(cpu)), 0
            elif now - prev[0] >= SAMPLE_S:
                pct = 100.0 * (float(cpu) - prev[1]) / (now - prev[0])
                self.samples[sk] = (now, float(cpu))
                self.idle[sk] = self.idle.get(sk, 0) + 1 if pct < IDLE_PCT else 0
        for sk in [sk for sk in self.samples if sk[0] == m and sk[1:] not in used]:
            self.samples.pop(sk, None)
            self.idle.pop(sk, None)

    def _absences(self, m, used, rno):
        """Once per look: a device let go and launched that its machine's running set does not show, in a set read after
        it came up, ABSENT_LOOKS looks running, holds nothing (it left, or never showed)."""
        held, absent = self.held.setdefault(m, {}), self.absent.setdefault(m, {})
        for k, it in list(held.items()):
            if k in used:
                absent.pop(k, None)
                if it.state == "launching":
                    it.state = "up"
            elif it.state in ("ready", "gone"):
                held.pop(k, None); absent.pop(k, None)
            elif it.state == "up" and rno > it.up_at:
                absent[k] = absent.get(k, 0) + 1
                if absent[k] >= ABSENT_LOOKS:
                    held.pop(k, None); absent.pop(k, None)

    def _holders(self, m, used, measured, walled=True):
        """-> ([(key, name, units, worst_s, seen)] of what is starting on machine m now, the RAM they may still take).
        `seen`: it is in the running set (only such a holder can be passed over). `walled`: the machine has its memory
        wall; without it every running device owes its full nominal, ready or not."""
        held, out, owed = self.held.setdefault(m, {}), [], 0
        passed = self.passed.get(m) or set()
        for k, e in used.items():
            nominal, mem = int(e.get("nominal_mb") or 0), e.get("mem_mb")
            if not e.get("ready") or not walled:
                owed += max(0, nominal - int(mem or 0))          # nominal less used; no reading yet = nominal (counted once)
            it = held.get(k)
            if it is not None and it.state == "ready" or e.get("ready") or not e.get("pattern") or e.get("quick") or k in passed:
                continue
            if e.get("worst_s") is None and measured is None:
                continue                                         # readiness never measured anywhere: no slot once it runs
            if self.idle.get((m,) + k, 0) >= IDLE_LOOKS:
                continue
            out.append((k, it.name if it else f"node {k[1]}", int(e.get("units") or (it.units if it else 1)), e.get("worst_s") or measured, True))
        for k, it in held.items():
            if k in used or it.state in ("ready", "gone"):
                continue
            owed += it.need_mb                                   # let go, not in the running set yet: all of it is still owed
            if not it.quick and (it.pattern or it.state == "launching"):
                out.append((k, it.name, it.units, it.worst_s or measured, False))
        return out, owed

    def _say(self, key, text, *args):
        """One line per state of a machine, not one per look."""
        if key not in self.said:
            self.said.add(key)
            log.warning(text, *args)

    def _pass(self, snaps):
        """-> the devices to launch now (under the lock). Per machine. A look that fails for a reason not foreseen lets the
        head go (never a start lost); a bad pace figure only costs the pace (see _machine)."""
        out, now = [], self.clock()
        try:
            tuning = self.tuning() or {}
        except Exception:
            tuning = {}
        for m, q in self.waiting.items():
            if not q:
                self.head.pop(m, None)
                continue
            f, used, rno = snaps.get(m, ({}, {}, 0))
            try:
                out += self._machine(m, q, f, used, tuning, now, rno)
            except Exception:
                log.exception("ordered start: the look at %s failed; its next device goes", m)
                if q:
                    _, _, g = q.pop(0)
                    for it in g:
                        it.state = "launching"
                        self.held.setdefault(m, {})[(it.lab, it.node)] = it
                        out.append(it)
        return out

    def _machine(self, m, q, f, used, tuning, now, rno=0):
        out = []
        for e in list(q):                                    # a replaced start anywhere in the queue goes now (it does nothing)
            late = [it for it in e[2] if not _wanted(it)]
            for it in late:
                e[2].remove(it)
                it.state = "gone"
                out.append(it)
            if not e[2]:
                q.remove(e)
        if f.get("usable") is False:                         # a machine that does not answer: 5a's path says the start waits
            self.nofree.pop(m, None)                         # a silence about its RAM begins again when it is back (round 3, 7)
            while q:
                for it in q.pop(0)[2]:
                    it.state = "gone"
                    out.append(it)
            return out
        if used is None:
            return out                                       # its running set could not be read: nothing is let go unjudged
        self._sample(m, used, now)
        self.seen[m] = set(used)
        self._absences(m, used, rno)
        passed = self.passed.setdefault(m, set())
        passed.intersection_update(k for k, e in used.items() if not e.get("ready"))     # left, or ready: no longer passed
        free = f.get("free_mb")
        if free is None:                                     # RAM unknown: nothing is admitted unjudged; its head waits
            if q:
                self._say(("nofree", m), "ordered start on %s: the machine does not say how much RAM is free; its starts wait until it does",
                          f.get("name") or m)
                since = self.nofree.setdefault(m, now)
                if now - since >= NOFREE_S:                  # a bound, then said on each device (audit M-55: it waited silently)
                    why = (f"{f.get('name') or m} has not said how much memory it has free for {int(now - since)} s, so nothing "
                           "can be started there safely; start it again once the machine answers")
                    while q:
                        for it in q.pop(0)[2]:
                            it.state = "gone"
                            out.append(_Refused(it, why))
                    self.nofree.pop(m, None)
            else:
                self.nofree.pop(m, None)
            return out
        self.nofree.pop(m, None)
        self.said.discard(("nofree", m))
        measured = f.get("worst_s")
        walled, why_not = wall_of(f, used)
        if not walled:
            self.nowall[m] = (now, why_not)
        elif m in self.nowall and now - self.nowall[m][0] < WALL_HOLD_S:
            walled, why_not = False, f"{self.nowall[m][1]}, {int(now - self.nowall[m][0])} s ago"
        if walled:
            self.said.discard(("nowall", m))
        elif q:
            self._say(("nowall", m), "ordered start on %s: no memory wall for labs (%s): every running device is counted at its full RAM",
                      f.get("name") or m, why_not)
        try:
            size = slots(tuning, m, f)
        except Exception:                                    # a bad pace figure in order.json costs the pace, never the RAM line
            self._say(("slots", m), "ordered start on %s: its pace in order.json cannot be read; %d at a time", f.get("name") or m, DEFAULT_SLOTS)
            size = DEFAULT_SLOTS
        calm_used = False
        while q:
            key, seq, g = q[0]
            busy, owed = self._holders(m, used, measured, walled)
            units, want = sum(b[2] for b in busy), sum(it.units for it in g)
            ks = [(it.lab, it.node) for it in g]
            again = all(self.stopped.get(k) == m for k in ks)
            if not again:
                keep = int(f.get("reserve_mb") or 0)
                room = int(free) - keep
                w = f.get("wall") if isinstance(f.get("wall"), dict) else {}
                if walled and w.get("max_mb") is not None and w.get("used_mb") is not None:
                    room = min(room, int(w["max_mb"]) - int(w["used_mb"]))      # never more than the wall has left
                room -= owed
                need = sum(it.need_mb for it in g)
                if need > room:                              # never waits for RAM: what is promised does not shrink by waiting
                    q.pop(0)
                    why = (f"needs {_gb(need)}; {f.get('name') or m} has {_gb(room)} free for devices "
                           f"({_gb(keep)} is kept for the machine itself"
                           + ("" if walled else "; it has no memory wall for labs, so each running device counts at its full RAM") + ")")
                    for it in g:
                        it.state = "gone"
                        out.append(_Refused(it, why))
                    continue
            if busy and units + want > size:
                try:
                    is_calm = not calm_used and calm(tuning, m, f)
                except Exception:
                    is_calm = False
                if is_calm:
                    calm_used = True                         # calm lets one more go per look: the next look sees its load
                else:
                    since = self.head.get(m)
                    if not since or since[0] != seq:
                        self.head[m] = (seq, now)
                        break
                    worst = [b[3] for b in busy]
                    if any(w is None for w in worst) or now - since[1] <= PASS_FACTOR * max(worst):
                        break
                    log.warning("ordered start on %s: %s waited %.0f s, over %d x the worst time to ready of %s: it goes",
                                f.get("name") or m, ", ".join(it.name for it in g), now - since[1], PASS_FACTOR, ", ".join(b[1] for b in busy))
                    passed.update(b[0] for b in busy if b[4])  # passed once: they hold no slot for the next ones either
            q.pop(0)
            self.head.pop(m, None)
            for k in ks:
                self.stopped.pop(k, None)                    # started again: the exemption is used up
            if not again:                                    # the room a stopped device left there is someone else's now
                for k in [k for k, mm in self.stopped.items() if mm == m]:
                    del self.stopped[k]
            held = self.held.setdefault(m, {})
            for it in g:
                it.state = "launching"
                held[(it.lab, it.node)] = it
                out.append(it)
        return out

    def _launch(self, it):
        if isinstance(it, _Refused):
            try:
                it.item.refuse(it.why)
            except Exception:
                log.exception("ordered start: refusal of %s/%s not said", it.item.lab, it.item.node)
            with self.cv:
                it.item.run.one()
            return

        def go():
            ok = False
            try:
                ok = bool(it.launch())
            except Exception:
                log.exception("ordered start: start of %s/%s failed", it.lab, it.node)
            with self.cv:
                if it.state == "launching":
                    it.state = "up" if ok else "gone"
                it.up_at = self.reads                    # only a running set read after this may say it is absent
                it.run.one()
                self._wake()
        try:
            self.spawn(go)
        except Exception:
            log.exception("ordered start: no thread for %s/%s, started here", it.lab, it.node)
            go()


def wall_of(facts, used):
    """(walled, why not) of a machine: its wall is in place (read there from the kernel) and every device of its running
    set runs inside it. Facts without a wall figure (an agent from before the wall) mean no wall."""
    w = (facts or {}).get("wall")
    if not isinstance(w, dict):
        return False, "this machine does not report one"
    if not w.get("ok"):
        return False, w.get("why") or "it is not in place"
    out = sum(1 for e in (used or {}).values() if e.get("walled") is False)
    if out:
        return False, f"{out} device{'s' if out > 1 else ''} outside it"
    return True, ""


class _Refused:
    __slots__ = ("item", "why")

    def __init__(self, item, why):
        self.item, self.why = item, why


def _wanted(it):
    try:
        return bool(it.wanted())
    except Exception:
        return True


def tune(tuning, machine, results):
    """results: [{"wave": n, "psi_cpu": idle threshold measured with that pace, "all_ready_s": seconds}] of a bench sweep.
    Keeps the fastest. -> the entry kept (or None when nothing was measured)."""
    best = min((r for r in results if r.get("all_ready_s") is not None), key=lambda r: r["all_ready_s"], default=None)
    if best:
        tuning[machine] = {"wave": int(best["wave"]), "psi_cpu": best.get("psi_cpu"), "all_ready_s": best["all_ready_s"]}
    return tuning.get(machine)

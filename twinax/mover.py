"""Move a running device to another machine (plan 5), master side: the live/quick decision, the estimate, and the job that
carries it out. A live move keeps the device running (RAM and disk are copied while it runs, then a switch-over of a fraction of
a second); a quick move restarts it on the target with its config and disk kept.

    decide(src, dst, device)         -> ("live" | "quick", why)     pure: versions, machine types, CPU, who is the master
    estimate(kind, ram_mb, disk_bytes, rate_bps) -> seconds
    M = Mover(ctl)                   # `ops` = the lab-side hooks (stop / start / spec / finish), given per call by placement.py
    M.targets(lab, node, spec, ops)  -> [{member, name, kind, est_s}] for the popup
    M.start(lab, node, target, kind, ops) -> job (runs in a thread); M.cancel(lab, node); M.status(lab, node)

The master only talks to agents through the desired state (`migrations` entries) and reads their reports; the agents
re-check and may refuse (agent/migrate.py). Design: the cluster plan 5 (migration) of 2026-11-22, spec 5.7 and 5.13."""
import json, logging, os, re, secrets, sys, threading, time

import carry
import cpumask
import clusterspec

log = logging.getLogger("cluster")
MIN_LIVE_AGENT = (0, 4, 0)             # older agents cannot take part in a live move
MIN_WARM_AGENT = (0, 4, 1)             # ... nor a warm one (disk-untouched report, copy-now): quick move only
ON_MASTER_ITSELF = ("This device is placed on this server itself, which runs devices only through its own agent: start it "
                    "there, then move it.")     # a placement from before the agent (Part 8): never moved, said on every tile
MIN_DIRTY_AGENT = (0, 7, 19)           # a warm move needs the source's dirty count read when asked (audit M-07): quick before
WARM_BASE_S = 75                       # the target's boot; the cables follow in about a second
READY_S, SYNC_S, CARRY_ROUNDS = 240, 120, 2
RUN_SETTLE_S = 10                       # a device moved is "running" on its target this long before the move is done
LATE_STILL_S = 120.0          # a last copy that fails for another reason than time and does not move this long is not waited for
LOST_S = 10
GONE_WAIT_S = 30                       # how long a target that answers is given to stop the device before the start back
DEAD_WAIT_S = 45                       # a machine that stopped answering counts as unreachable by then (clusterstate.UNREACHABLE_S)
NO_LIVE_S = 6 * 3600                     # a failed live copy between two machines is not offered again for this long (audit M-53)
BUSY_DISK_S = 3600                       # a disk seen never still is offered quick (not warm) for this long                              # heartbeats come every 2 s: 5 missed = the target is gone, the move stops now (not after every wait)
DEFAULT_RATE = 10 << 20                # bytes/s when a path was never measured
PORTS = (49200, 49299)                 # per migration: the RAM stream at p, the disk export at p + 1
QUICK_BASE_S, LIVE_BASE_S = 70, 4      # measured: a vIOS-L2 quick move took 100-120 s (stop, copy, boot, carry); learned per device after the first move
#      # a restart's boot time; the switch-over
LEASE_MIN_S = 300


def vt(s):
    """'8.2.2' -> (8, 2, 2); None when it is not a version."""
    try:
        return tuple(int(x) for x in re.findall(r"\d+", str(s))[:3]) or None
    except ValueError:
        return None


def _opts(spec):
    return str(((spec or {}).get("qemu") or {}).get("options") or "")


def decide(src, dst, device, machine, mask=None, romsize=0):
    """src / dst = {"master": bool, "caps": {...}, "agent": "0.4.1"} of the two machines; device = its launch spec;
    machine = the machine type the device runs with now (the running report). -> (kind, why); why is for the log and the tests.
    live = RAM kept; warm = both ends members but live is not possible (target boots its own copy, cables switch when it is ready);
    quick = the server is an end (or an old agent): stop, move, start."""
    if (device or {}).get("type") != "qemu":
        return "quick", "this kind of device has nothing to carry over"
    if (device or {}).get("multivm"):
        return "quick", "a device made of several VMs moves by a restart: its parts start together on the target"
    # one rule for every machine, the server included: only what each end reports decides (no per-machine branches)
    for end, who in ((src, "source"), (dst, "target")):
        v = vt(end.get("agent"))
        if not v or v < MIN_WARM_AGENT:
            return "quick", f"the {who} machine cannot hand over a running device yet"
    sc, dc = src.get("caps") or {}, dst.get("caps") or {}
    if not sc.get("arch") or sc.get("arch") != dc.get("arch"):
        return "quick", "different processor types"
    o = _opts(device)
    if "-snapshot" in o.split() or "vfio" in o:
        return "quick", "the device uses host-only state"           # not even a second copy can run beside it
    why = _not_live(sc, dc, device, machine, mask, romsize)
    if why and (vt(src.get("agent")) or (0,)) < MIN_DIRTY_AGENT:
        return "quick", "the source machine's agent cannot tell for sure that the disk is untouched: update it"
    return ("warm", why) if why else ("live", "")


def _not_live(sc, dc, device, machine, mask=None, romsize=0):
    """"" when a live move (RAM kept) is possible between two members, else why not. `romsize`: the ROM size its cards run
    with (0 = its QEMU's own): a target whose agent cannot be told one would start with other ROMs and refuse the stream."""
    if romsize and not dc.get("romsize"):
        return "the target's agent cannot match its network cards' ROM size: update it"
    sq, dq = vt(sc.get("qemu_version")), vt(dc.get("qemu_version"))
    if not sq or not dq or dq < sq:
        return "the target's QEMU is older or unknown"
    if not machine or machine in ("pc", "q35"):
        return "the device was started without a pinned machine type"
    if machine not in (dc.get("qemu_machines") or []):
        return f"the target does not know machine type {machine}"
    o = _opts(device)
    if "-snapshot" in o.split() or "vfio" in o:
        return "the device uses host-only state"
    if re.search(r"-cpu\s+host\b", o):                    # `host` means whatever this CPU has: only a same-vendor CPU with at least those flags
        # same maker, and what the guest can see (minus the flags it was started without) exists on the target
        if not sc.get("cpu_vendor") or sc.get("cpu_vendor") != dc.get("cpu_vendor") or not cpumask.ok_for(sc.get("cpu_flags"), mask, dc.get("cpu_flags")):
            return "the processors differ"
    return ""


def estimate(kind, ram_mb, disk_bytes, rate_bps):
    rate = max(float(rate_bps or DEFAULT_RATE), 1.0)
    if kind == "live":
        return int(LIVE_BASE_S + ((ram_mb or 0) * 1048576 * 1.15 + (disk_bytes or 0)) / rate)
    if kind == "warm":
        return int(WARM_BASE_S + (disk_bytes or 0) / rate)        # the increment goes while the source still runs
    return int(QUICK_BASE_S + (disk_bytes or 0) / rate)           # the final disk copy is mostly already there


def uefi_need(q):
    """What a QEMU spec's options ask of the agent's firmware: {"arch", "secure"}, or None. The agent's own rule
    (l6g_firmware.rewrite): firmware named by its file name is replaced by that machine's; one named by an absolute path is
    left alone where that file exists, so whether it does is the agent's to say, never refused here (review of the C
    fixes, item 7)."""
    if not q or not q.get("options"):
        return None
    try:
        import re, autoplace                               # autoplace puts the agent's folder (l6g_firmware) on the path
        import l6g_firmware
        opts = q.get("options")
        ask = l6g_firmware.wants(opts)
        if not ask["uefi"]:
            return None
        words = re.split(r"[\s,=\"]+", opts if isinstance(opts, str) else " ".join(opts))
        if all(w.startswith("/") for w in words if l6g_firmware.FW_NAME.search(w)):
            return None
        return {"arch": q.get("arch") or "x86_64", "secure": bool(ask["secure"])}
    except Exception:                                      # said, never a silent "no UEFI" that lets the check pass broken
        log.exception("the UEFI firmware a device asks for could not be read")
        return None


def uefi_of(q):
    """The processor type whose UEFI firmware a QEMU spec's options ask for, or None (uefi_need)."""
    return (uefi_need(q) or {}).get("arch")


def cannot_run(spec, caps):
    """Why an agent with these caps would refuse this device's start, or "": a move is offered only where its start is
    taken, never to stop the device, fail there and start it again at the source (third review 12-06, item 3). The
    capability of its type (autoplace.NEEDS, the planner's), a device of several VMs, an Open vSwitch network, an IOL
    serial link, its day-0 files, a screen console, a cable to an outside network: the start's own checks
    (live.agent_check, l6f_ovs.check, live.serial_check, live.day0_check, live.screen_check) and the planner's
    (autoplace._no_outside). A check added later and missed here still never costs the device its run: a quick move
    builds the target's spec before it stops anything (_quick)."""
    import autoplace                                       # the planner's one rule, fed from the spec
    return autoplace.lacks(_dev_of(spec), caps)


def disk_bus(q):
    """The disk controllers a launch spec's disks need (autoplace.lacks): SATA and the SCSI cards, never virtio or IDE."""
    return sorted({d["if"] for d in q.get("disks") or [] if isinstance(d, dict) and d.get("if") in ("lsi", "megasas", "mptsas", "sata")})


def _dev_of(spec):
    """The planner's view of a device (autoplace.lacks), from its launch spec."""
    ports = spec.get("ports") or []
    q = spec.get("qemu") or {}
    return {"type": spec.get("type"), "multivm": spec.get("multivm"), "console": spec.get("console"),
            "smbios": bool(q.get("smbios")) and not spec.get("multivm"), "uefi": uefi_of(q),
            "uefi_secure": bool((uefi_need(q) or {}).get("secure")),
            "ovs": any(p.get("net_ovs") is not None for p in ports), "day0": spec.get("day0"),
            "serial": bool((spec.get("iol") or {}).get("links")), "ctr_init": bool((spec.get("ctr") or {}).get("init")),
            "disk_bus": disk_bus(q),
            "outside": sorted({p["outside"] for p in ports if p.get("outside")})}


def why_cannot(spec, m):
    """cannot_run as the sentence a person reads ("member-hp, which has no UEFI firmware ..."), or "" (review 12-07, item 4)."""
    import autoplace
    if not cannot_run(spec, m.caps or {}):
        return ""
    return f"{m.name}, {autoplace._why_not({'id': m.id, 'name': m.name, 'caps': m.caps or {}}, _dev_of(spec))}"


class Mover:
    def _versions(self, a, b):
        get = lambda mid: ((self.ctl.store.get(mid) or type("M", (), {"caps": {}})).caps or {}).get("agent") if mid != clusterspec.MASTER else None
        return (get(a), get(b))

    def _no_live(self, a, b):
        """A failed live copy between a and b is remembered for NO_LIVE_S, and only while both agents are the versions that
        failed (audit M-53: it was never forgotten, and an upgrade that fixed it was never tried)."""
        key = frozenset((a, b))
        got = self.no_live.get(key)
        if got and (self.now() - got[0] >= NO_LIVE_S or got[1] != self._versions(*sorted(key))):
            self.no_live.pop(key, None)
            got = None
        return bool(got)

    def __init__(self, ctl, ops=None, now=time.time, sleep=time.sleep, threaded=True):
        self.ctl, self.now, self.sleep, self.threaded = ctl, now, sleep, threaded
        self.clock = time.monotonic if now is time.time else now      # deadlines never follow a wall-clock step (audit M-52)
        self.carry_seen, self.carry_busy = {}, set()                  # (lab, node) -> (state, when); looks under way
        self.busy_disk = {}                                          # (lab, node) -> when a warm move found its disk never still
        self.no_live = {}                                            # {a, b} -> (when, both agents' versions): a live copy failed: warm is offered
        self.learned = {}                                            # (lab, node, kind) -> seconds the last move of that device really took
        self.jobs, self.lock = {}, threading.Lock()                  # (lab, node) -> job dict (memory; the desired entries survive a restart)
        self.cut = self._load_cut()                                  # id -> a move a restart cut, until `recover` resolves it (M-17)

    # ---- what the popup offers
    def end(self, mid):
        """A machine as `decide` wants it."""
        if mid == clusterspec.MASTER:
            return {"master": True, "caps": {}, "agent": None, "name": "the server"}
        m = self.ctl.store.get(mid)
        return {"master": False, "caps": (m.caps or {}) if m else {}, "agent": ((m.caps or {}).get("agent") if m else None),
                "name": (self.ctl._host_label(m).get("name") or m.name) if m else mid}

    def rate(self, a, b):
        if a != clusterspec.MASTER and b != clusterspec.MASTER:        # two members: the pair's own measured rate (either direction), then the slower to the server
            try:
                pair = [((self.end(x)["caps"] or {}).get("peer_bps") or {}).get(self.ctl.addr_of(y, x)) for x, y in ((a, b), (b, a))]
            except Exception:
                pair = []
            pair = [r for r in pair if isinstance(r, (int, float)) and r > 0]
            if pair:
                return min(pair)
        rs = [(self.end(x)["caps"] or {}).get("path_bps") for x in (a, b) if x != clusterspec.MASTER]
        rs = [r for r in rs if isinstance(r, (int, float)) and r > 0]
        return min(rs) if rs else DEFAULT_RATE

    def running_machine(self, lab, node, mid):
        if mid == clusterspec.MASTER:
            return None
        r = (self.ctl.reports.get(mid) or {}).get("running", [])
        return next((e.get("machine") for e in r if e["lab"] == lab and e["node"] == int(node)), None)

    def running_romsize(self, lab, node, mid):
        """The ROM size its cards run with on `mid` (0 = its QEMU's own: an agent before 12-07 says nothing)."""
        if mid == clusterspec.MASTER:
            return 0
        r = (self.ctl.reports.get(mid) or {}).get("running", [])
        return next((int(e.get("romsize") or 0) for e in r if e["lab"] == lab and e["node"] == int(node)), 0)

    def running_mask(self, lab, node, mid):
        r = (self.ctl.reports.get(mid) or {}).get("running", [])
        return next((e.get("cpu_mask") for e in r if e["lab"] == lab and e["node"] == int(node)), None)

    def disk_bytes(self, lab, node, ops):
        s = self.ctl.sync.state(lab, node)
        return sum(int(v.get("bytes") or 0) for v in s.values()) if s else 0

    def serial_held(self, lab, node, spec, src):
        """The devices joined to this one by a serial link that run on its machine: [peer node]. Such a device cannot move
        alone (a serial link is carried on one machine): it is offered nowhere, and a move to anywhere says why (full
        review 12-06, C16)."""
        links = [l for k in ("iol", "dyn", "sw") for l in ((spec.get(k) or {}).get("links") or [])]   # a FR/ATM switch's too (item 5)
        host = {m.id for m in self.ctl.store.all() if (m.caps or {}).get("agent_port")} | {clusterspec.MASTER}
        same = lambda mid: mid == src or (src in host and mid in host)
        out = []
        for l in links:
            peer = l.get("peer")
            if peer is None or int(peer) == int(node):
                continue
            if self.ctl.is_running_remote(lab, int(peer)) and same(self.ctl.placement.member_of(lab, int(peer))):
                out.append(int(peer))
        return sorted(set(out))

    def targets(self, lab, node, spec, ops, neighbours=None, skipped=None, local=()):
        """Machines the running device can move to, each with what will happen. Only machines that can take it now.
        `skipped`: a list that gets (machine id, sentence) per machine left out, so the popup says why (lane l6d, 12-07)."""
        src = self.ctl.placement.member_of(lab, node)
        out, disk = [], self.disk_bytes(lab, node, ops)
        skip = (lambda mid, why: skipped.append((mid, why))) if skipped is not None else (lambda mid, why: None)
        unsaved = None                                                 # said on the tile BEFORE the user confirms; looked up once, only if a tile needs it

        def lost():
            nonlocal unsaved
            if unsaved is None:                                        # a read-only look at the console, normally already done in the background
                unsaved = "Changes not saved on this device will be lost." if spec.get("type") == "qemu" and self.carry_cached(lab, node, ops, src) == "cannot" else ""
            return unsaved
        host = {m.id for m in self.ctl.store.all() if (m.caps or {}).get("agent_port")} | {clusterspec.MASTER}   # the master's host, two engines
        if src == clusterspec.MASTER:                                  # _quick refuses it: said on every tile, never offered
            for mid in [m.id for m in self.ctl.store.all() if m.id not in host]:
                skip(mid, ON_MASTER_ITSELF)
            return []
        if self.serial_held(lab, node, spec, src):
            return []                                              # a serial link never crosses machines (review C16): stop to move
        for mid in [m.id for m in self.ctl.store.all()]:          # "the master" itself builds nothing: its agent is one of these
            if mid == src or (src in host and mid in host):
                continue                                           # same machine: not a move
            name = self.end(mid)["name"]
            m = self.ctl.store.get(mid)
            if m is not None and m.state not in ("healthy", "degraded"):
                skip(mid, f"{name} cannot take devices now ({m.state.replace('_', ' ')})")
                continue
            refused = why_cannot(spec, m) if m is not None else ""
            if refused:
                skip(mid, refused)
                continue                                           # its start there would be refused: the move would only restart it
            conflict = self.ctl.pin_conflict(lab, node, mid, neighbours, local)
            if conflict:
                skip(mid, conflict)
                continue
            free = next((p["free_mb"] for p in self.ctl.pool_members() if p["id"] == mid), None)
            if free is not None and spec.get("ram") and free < int(spec["ram"]):
                skip(mid, f"{name} has {free} MB of RAM free and this device needs {int(spec['ram'])} MB")
                continue                                           # no room there (the device needs its RAM on the target while it still runs here)
            kind, why = decide(self.end(src), self.end(mid), spec, self.running_machine(lab, node, src), self.running_mask(lab, node, src),
                               self.running_romsize(lab, node, src))
            if kind == "live" and self._no_live(src, mid):    # no rule foresees every processor pair: what failed once is not offered again
                kind, why = "warm", "a live move between these two machines did not work before"
            if kind == "warm" and self.now() - self.busy_disk.get((lab, int(node)), -1e18) < BUSY_DISK_S:
                kind, why = "quick", "its disk is written all the time: a warm move would lose those writes"   # agreed: offer quick
            out.append({"member": mid, "name": name, "kind": kind, "est_s": self.learned.get((lab, int(node), kind)) or estimate(kind, spec.get("ram"), disk, self.rate(src, mid)), "why": why,
                        "unsaved": "" if kind == "live" else lost()})         # live keeps RAM: nothing is lost
        return out

    # ---- jobs
    def status(self, lab, node=None):
        with self.lock:
            rows = {n: dict(j) for (l, n), j in self.jobs.items() if l == lab and (node is None or n == int(node))}
        return rows if node is None else rows.get(int(node))

    def busy(self, lab, node):
        with self.lock:
            j = self.jobs.get((lab, int(node)))
            return bool(j) and j["state"] in ("starting", "running")

    def start(self, lab, node, target, kind, ops):
        """Begin the move of a running device to `target` ("live" or "quick" as the popup said). One move per device."""
        node, src = int(node), self.ctl.placement.member_of(lab, node)
        import reapply
        reapply.drop(lab, node)                                         # a new move: an older kept config is stale
        with self.lock:
            j = self.jobs.get((lab, node))
            if j and j["state"] in ("starting", "running"):
                raise ValueError("that device is already moving")
            if any(m["lab"] == lab and int(m["node"]) == node for m in self.cut.values()):
                raise ValueError("this device's last move was cut by a restart of the server: it is settled as soon as both "
                                 "machines answer; try again then")
            j = self.jobs[(lab, node)] = {"id": secrets.token_hex(6), "lab": lab, "node": node, "from": src, "to": target, "kind": kind,
                                          "state": "starting", "phase": "preparing", "pct": 0, "reason": "", "cancel": False, "at": self.now(),
                                          "was_pin": self.ctl.placement.pins(lab).get(str(node)),
                                          # where its lab is and whose pod runs it: a move settled after a restart refreshes
                                          # the lab's tunnels from these (review 6 r3, item 8)
                                          "path": getattr(getattr(ops, "lab", None), "path", None),
                                          "tenant": (getattr(ops, "user", None) or {}).get("tenant"),
                                          "by": (getattr(ops, "user", None) or {}).get("username")}
            self._keep()
        run = {"live": self._live, "warm": self._warm}.get(kind, self._quick)
        if self.threaded:
            threading.Thread(target=self._guard, args=(run, j, ops), daemon=True, name=f"move-{node}").start()
        else:
            self._guard(run, j, ops)
        return j

    def cancel(self, lab, node):
        with self.lock:
            j = self.jobs.get((lab, int(node)))
            if not j or j["state"] not in ("starting", "running"):
                return False
            j["cancel"] = True
            return True

    def _guard(self, run, j, ops):
        try:
            ops.abort = lambda: self._lost_why(j)                      # a lost target ends the ops' own waits (stop/start) at once
        except AttributeError:
            pass
        try:
            run(j, ops)
        except Stop as e:
            self._end(j, "failed", str(e))
        except Exception as e:
            log.exception("move of %s failed", j["node"])
            if j.get("flip"):                                          # a full disk at the switch: `recover` finishes it (Duet A-606)
                with self.lock:
                    self.cut[j["id"]] = {**self._kept_row(j), "flip": True}
                self._end(j, "failed", f"It runs on {self.end(j['to'])['name']} now, but the server could not write that down ({e}). "
                                       "Free some disk space on the server: the move is then finished by itself.")
            else:
                self._end(j, "failed", "This move is not possible right now. The device stays where it was.")
        finally:
            try:
                ops.finish()
            except Exception:
                log.exception("move: refresh failed")

    def _end(self, j, state, why=""):
        live = sys.modules.get("live")                 # the device left the machine it ran on: it holds no slot there now
        if live is not None and getattr(live, "ORDER", None) is not None:
            try:
                live.ORDER.gone(j["lab"], j["node"])
            except Exception:
                log.exception("move: the ordered start was not told")
        with self.lock:
            j["state"], j["reason"], j["phase"] = state, why, "done" if state == "done" else "failed"
            if state == "done":
                j["pct"] = 100
                self.learned[(j["lab"], j["node"], j["kind"])] = max(1, int(self.now() - j["at"]))
            self._keep()

    # ---- moves under way, kept on disk: a restart of this server in the middle of one is resolved at start (audit M-17, L-7)
    def _moves_path(self):
        d = getattr(getattr(self, "ctl", None), "dir", None)
        return os.path.join(d, "moves.json") if isinstance(d, str) else None

    def _load_cut(self):
        p = self._moves_path()
        if not p or not os.path.exists(p):
            return {}
        try:
            import placement
            return {k: v for k, v in (placement.load_json(p).get("moves") or {}).items() if isinstance(v, dict)}
        except Exception:
            log.exception("moves cut by a restart could not be read")
            return {}

    @staticmethod
    def _kept_row(j):
        return {k: j.get(k) for k in ("id", "lab", "node", "from", "to", "kind", "was_pin", "path", "tenant", "by")}

    def _keep(self):
        """Under self.lock: the moves still running and those a restart cut that are not settled yet, written whole (their
        machines, kind and the pin they had). A move started right after a restart never overwrites the cut ones (review 6)."""
        p = self._moves_path()
        if not p:
            return
        keep = dict(self.cut)
        keep.update({j["id"]: self._kept_row(j)
                     for j in self.jobs.values() if j["state"] in ("starting", "running")})
        try:
            if not keep:
                if os.path.exists(p):
                    os.remove(p)                                       # nothing under way, nothing cut
                return
            import placement
            placement.save_json(p, {"moves": keep})
        except OSError:
            log.exception("moves under way not kept on disk")

    def recover(self, reported=None, heard=None):
        """Each move a restart of this server cut, settled once BOTH its member ends have reported since this start, or
        are gone for good (removed, or silent past the time they park their devices by themselves); a silent one is waited
        for, never guessed (review 6, item 3; round 2, item 7).
        Live: its migration rows decide, as a give-up does (`_abort_live`): the source said "switched" or the target "done"
        = completed (flip); otherwise the source's part is withdrawn and its answer read; silent = the target is stopped
        with its disk kept. (After the switch the source's QEMU still reports "running" until it is let go, so "where it
        runs" cannot tell: round 2, item 1.) Warm: running on the target only = completed; running on the source = rolled
        back (the target's copy goes); on neither = nothing is deleted. Quick: on the target's list and not running on the
        source = completed; otherwise its pin comes back. -> [(lab, node, "completed"|"rolled back")] settled now; what
        waits stays in self.cut (and on disk)."""
        ctl, out = self.ctl, []
        running = reported or (lambda mid, lab, node: any(r["lab"] == lab and int(r["node"]) == int(node) and r["state"] in ("starting", "running")
                                                          for r in (ctl.reports.get(mid) or {}).get("running", [])))

        def gone(mid):
            m = ctl.store.get(mid)
            if m is None:
                return True
            try:
                import placement
                return bool(ctl._unusable(m, False)) and placement.stops_in(m, now=self.now) <= 0
            except Exception:
                return False
        heard = heard or (lambda mid: mid == clusterspec.MASTER or ctl.reports.get(mid) is not None or gone(mid))
        with self.lock:
            cut = list(self.cut.items())
        for mid_key, m in cut:
            lab, node, src, dst = m["lab"], int(m["node"]), m["from"], m["to"]
            if not (heard(src) and heard(dst)):
                continue                                           # one end has not answered since this start: asked again later
            try:
                if m["kind"] == "live":
                    entry = next((x for x in ctl.desired.get(dst)["devices"] if x["lab"] == lab and int(x["node"]) == node), None) \
                        if dst != clusterspec.MASTER else None
                    job = {"id": m["id"], "lab": lab, "node": node}
                    # placement already on the target = the flip was written before the restart (its rows may have aged
                    # out): completed, its pin left as the flip set it (review 6 r3, item 2)
                    flipped = dst != clusterspec.MASTER and ctl.placement.member_of(lab, node) == dst
                    if m.get("flip"):                             # it had switched: said by the flip itself
                        if m.get("was_pin") is not None:
                            ctl.placement.set(lab, node, dst)
                        ctl.placement.set_auto(lab, [node], {node: dst})
                        flipped = True
                    if flipped:                                   # what the flip had left to do, done now (r4, item 2)
                        self._finish_flip(lab, node, src, dst, write=bool(m.get("flip")))
                    done = flipped or self._abort_live(lab, node, src, dst, job, None, entry or {"lab": lab, "node": node})
                    if not done and m.get("was_pin") is not None:
                        ctl.placement.set(lab, node, m["was_pin"])
                    out.append((lab, node, "completed" if done else "rolled back"))
                else:
                    for mid in (src, dst):
                        if mid == clusterspec.MASTER:
                            continue
                        for mg in list(ctl.desired.migrations(mid)):
                            if mg["lab"] == lab and int(mg["node"]) == node:
                                ctl.desired.clear_migration(mid, mg["id"])
                    on_dst = dst != clusterspec.MASTER and not gone(dst) and running(dst, lab, node)
                    on_src = src != clusterspec.MASTER and not gone(src) and running(src, lab, node)
                    listed = dst != clusterspec.MASTER and ctl.desired.has(dst, lab, node)
                    done = (on_dst and not on_src) if m["kind"] == "warm" else (listed and not on_src)
                    if done:
                        e = next((x for x in ctl.desired.get(dst)["devices"] if x["lab"] == lab and int(x["node"]) == node), None)
                        if e is not None and e.get("incoming"):
                            ctl.desired.put(dst, {k: v for k, v in e.items() if k not in ("incoming", "machine", "romsize")})
                        ctl.placement.set(lab, node, dst if m.get("was_pin") is not None else "auto")
                        if m.get("was_pin") is None:
                            ctl.placement.set_auto(lab, [node], {node: dst})
                        if src != clusterspec.MASTER and ctl.desired.has(src, lab, node):
                            _unwant_keep(ctl, src, lab, node, "its move finished while this server restarted: it runs on the new machine")
                        out.append((lab, node, "completed"))
                    else:
                        if listed and on_src:                      # the source runs it: what the target made is stale
                            _unwant(ctl, dst, lab, node, "its move was cut by a restart of this server: what the target made for it goes")
                        elif listed:                               # running nowhere: nothing is deleted, the user decides
                            _unwant_keep(ctl, dst, lab, node, "its move was cut by a restart of this server: kept there, not started")
                        if m.get("was_pin") is not None:
                            ctl.placement.set(lab, node, m["was_pin"])
                        elif m["kind"] == "quick" or on_src:       # its pin to the target was the move's own (Duet A-604, A-605)
                            ctl.placement.set(lab, node, "auto")
                            ctl.placement.set_auto(lab, [node], {node: src})
                        if m["kind"] == "quick" and not listed and not on_src:
                            ctl.sync.clear_seed(lab, node)
                            self._owed_start(m)                    # stopped only to be moved: it runs again where it was
                        out.append((lab, node, "rolled back"))
                with self.lock:
                    self.cut.pop(mid_key, None)
                    self._keep()
                self._refresh_lab(m)
            except Exception:
                log.exception("move of %s/%s cut by a restart: not resolved", str(lab)[:8], node)
        for lab, node, how in out:
            log.warning("move of %s/%s cut by a restart of this server: %s", str(lab)[:8], node, how)
        return out

    def _check(self, j):
        why = self._abort_why(j)
        if why:
            raise Stop(why)

    def _abort_why(self, j):
        """Why the move must stop now ("" = go on): cancelled, or the target stopped answering (any member; the server never)."""
        if j["cancel"]:
            return "Cancelled. The device stays where it was."
        return self._lost_why(j)

    def _lost_why(self, j):
        """The target stopped answering ("" = it answers). Also what ends the ops' own stop/start waits early: a Cancel must not,
        since a stop already sent finishes and the rollback starts the device again where it was."""
        dst = j["to"]
        if dst != clusterspec.MASTER:
            m = self.ctl.store.get(dst)
            bad = self.ctl._unusable(m, False)
            if bad:
                return f"{bad}. The device stays where it was."
            if self.now() - (m.last_seen or 0) > LOST_S:
                return f"{m.name} stopped answering. The device stays where it was."
        return ""

    def _heard_again(self, j):
        """The target, silent for LOST_S, is given until it counts as not answering: a server whose own disk stands still hears
        nobody for a while, and the target went on (12-27: rolled back while the device ran there). Not waited for when the
        device was never asked of it: the move then goes back in seconds."""
        ctl, dst = self.ctl, j["to"]
        if dst not in ctl.holders(j["lab"], j["node"]):
            return False
        for _ in range(DEAD_WAIT_S):
            if ctl._unusable(ctl.store.get(dst), False):
                return False
            if not self._lost_why(j):
                return True
            self.sleep(1.0)
        return False

    def _late_copy(self, j, lab, node, src):
        """Its last copy was too big for the stop and goes on after it (a container's layer of some GB): waited for, with its
        progress, while its machine answers (final audit, Duet A-509). What it ended with is data_failed's to say."""
        said, since = None, self.now()
        while True:
            pct = self.ctl.data_late(src, lab, node) if hasattr(self.ctl, "data_late") else None
            why = self.ctl.data_failed(src, lab, node) or "" if pct is not None else ""
            if (pct, why) != said:
                said, since = (pct, why), self.now()
            elif "[Errno" in why and self.now() - since > LATE_STILL_S:      # it cannot reach this server, and nothing moves (Duet V-16)
                return
            m = self.ctl.store.get(src) if pct is not None else None
            if m is None or self.ctl._unusable(m, False) or self.now() - (m.last_seen or 0) > LOST_S:
                return
            j["pct"] = 30 + pct // 5
            self.sleep(1.0)
            self._check(j)

    # ---- quick move: stop (the agent does its last disk sync), pin to the target, start there from the synced copy
    def _quick(self, j, ops):
        lab, node, src, dst = j["lab"], j["node"], j["from"], j["to"]
        ctl = self.ctl
        if dst == clusterspec.MASTER:                                   # its start would go to this server's agent (or nowhere):
            raise Stop("This server runs this device through its own agent: move it to that machine. It stays where it was.")   # never stopped for it
        if src == clusterspec.MASTER:                                   # placed on this server itself, from before its agent: no
            raise Stop(ON_MASTER_ITSELF + " It stays where it was.")   # disk of it is synced: never a blank start
        j["state"], j["phase"] = "running", "stopping"
        if dst != clusterspec.MASTER:                                   # the target takes it: asked before anything stops (review 4, 2)
            try:
                ops.spec(dst)
            except clusterspec.SpecError as e:
                raise Stop(f"{str(e).rstrip('.')}. It stays where it was.")
        was_pin, was_auto = ctl.placement.pins(lab).get(str(node)), ctl.placement.lab(lab).get(str(node))
        state, cfg = self.carry_state(ops, node, src)                   # read before the stop: afterwards the config is gone from RAM
        ok, why = ops.stop(node)
        if not ok:
            why = (why or "").strip()
            for tail in ("The device stays where it was.",):     # _lost_why's own ending: one sentence per fact (review 3, item 2)
                why = why[:-len(tail)].strip() if why.endswith(tail) else why
            why = why.rstrip(".")
            said = f"It could not be stopped: {why}." if why else "It could not be stopped."
            settle = getattr(ops, "stopped_after", None)
            # the stop was sent and may still go through: its own result first; down then = started again where it was.
            # Before (fixes5 review 2, item 5) the move ended "it stays where it was" with the device going down behind it
            if settle is not None and settle(node):
                self._rollback(j, ops, lab, node, was_pin, was_auto)
                raise Stop(f"{said} It went down afterwards and was started again where it was." if j.get("restarted")
                           else f"{said} It went down afterwards and could not be started again where it was.")
            raise Stop(f"{said} It stays where it was.")
        j["pct"], j["phase"] = 30, "copying"
        try:
            self._check(j)
            self._late_copy(j, lab, node, src)
            stale = ctl.data_failed(src, lab, node) if hasattr(ctl, "data_failed") else None
            if stale:                                                  # never started elsewhere from older data in silence
                raise Stop(f"What it had saved could not be copied from {self.end(src)['name']} ({stale}).")
            if ctl.sync.as_of(lab, node) is not None:
                ctl.sync.mark_seed(lab, node)
            self._place(lab, node, dst)
            j["pct"], j["phase"] = 50, "starting"
            ok, why = ops.start(node)
            if not ok:
                lost = self._lost_why(j)                 # its wait was ended by the machine going away: that is the reason
                if lost and not self._heard_again(j):      # else its start went on there: watched below
                    raise Stop(lost)
                if not lost:
                    raise Stop(f"It did not start on {self.end(dst)['name']}: {why}" if why else f"It did not start on {self.end(dst)['name']}.")
            self._wait_runs(j, lab, node, dst)
        except Stop as e:
            self._rollback(j, ops, lab, node, was_pin, was_auto)
            said = str(e).removesuffix("The device stays where it was.").strip().rstrip(".") + "."
            why = (j.get("not_restarted") or "").rstrip(".")
            raise Stop(f"{said} It was started again where it was." if j.get("restarted") else
                       f"{said} It could not be started again where it was" + (f": {why}." if why else "."))
        except Exception:
            self._rollback(j, ops, lab, node, was_pin, was_auto)
            raise
        try:                                                            # it runs on the target from here: nothing below
            self._unpin(lab, node, dst, was_pin)                        # makes the move "failed, stays where it was"
        except Exception:                                               # (Antigravity 12)
            log.exception("quick move of %s: its placement was not set back", node)
        if state == "carry":                                            # the move itself is done; a failed restore is said, never hidden
            try:
                self._wait_ready(j, ops, node, dst, READY_S)
                self._carry_apply(j, ops, node, src, dst, cfg)
            except Exception as e:                                      # a Stop, or a console that could not be reached
                import reapply
                j["notice"] = reapply.NOTICE
                reapply.keep(lab, node, cfg)                            # the Re-apply settings button types it again
                log.warning("quick move of %s: carry failed: %s: %s", node, type(e).__name__, e)
        self._end(j, "done")

    def _place(self, lab, node, dst):
        """Pin the device to the target (the start that follows obeys pins); `_unpin` gives the user's own choice back afterwards."""
        self.ctl.placement.set(lab, node, dst)

    def _unpin(self, lab, node, dst, was_pin):
        pl = self.ctl.placement
        if was_pin is None:                                            # it was automatic: it stays where it went, without a pin
            pl.set(lab, node, "auto")
            pl.set_auto(lab, [node], {node: dst})

    def _rollback(self, j, ops, lab, node, was_pin, was_auto):
        """Start it again where it was, from its own overlay (still there: it is removed only after the target runs)."""
        pl = self.ctl.placement
        try:                                                           # whatever fails here, the start below still runs
            pl.set(lab, node, was_pin if was_pin is not None else "auto")
            pl.set_auto(lab, [node], {node: was_auto} if was_auto and was_pin is None else {})
            self.ctl.sync.clear_seed(lab, node)
        except Exception:
            log.exception("move of %s: its placement was not put back", node)
        try:
            ops.abort = None                                           # going back must not stop because the target is gone
        except AttributeError:
            pass
        ok, why = True, ""
        try:
            why = self._let_go(j, lab, node)
            ok = not why
        except Exception:
            log.exception("move of %s: its target was not let go", node)
        if ok:
            ok, why = ops.start(node)
        j["restarted"], j["not_restarted"] = bool(ok), "" if ok else str(why or "")

    def _let_go(self, j, lab, node):
        """The target died with the device just started there: its last report says "running" for good, and every start
        anywhere was refused until it was back (final audit, Duet A-601). Once it counts as not answering, the device leaves
        it; its agent stops that copy when it is back, as after a Move away from a dead machine. One that answers says first
        that it is gone there: a start still under way is in no report yet, and it then ran on both (second reader, 12-27).
        -> why it cannot be started back now ("" = it can)."""
        ctl, dst = self.ctl, j["to"]
        if dst == clusterspec.MASTER or dst not in ctl.holders(lab, node) and (j["phase"] in ("stopping", "copying") or self._lost_why(j)):
            return ""                                    # never asked of it
        r = {"ok": False, "reason": ""}
        if self._heard_again(j) or not ctl._unusable(ctl.store.get(dst), False):
            r = ctl._await(dst, lab, node, False, GONE_WAIT_S,
                           lambda: ctl.unwant(dst, lab, node, "its move here was given up", ran=False))
        if not r["ok"] and ctl._unusable(ctl.store.get(dst), False):
            ctl.release(lab, node, dst)
            return ""
        return "" if r["ok"] else f"{self.end(dst)['name']} may still run it: {r['reason']}"

    CARRY_TTL_S = 300

    def carry_cached(self, lab, node, ops, src):
        """The carry state of a running device ("none" | "carry" | "cannot"): what the background look found less than CARRY_TTL_S ago,
        else looked up now (the popup then waits a few seconds, once)."""
        with self.lock:
            hit = self.carry_seen.get((lab, int(node)))
        if hit and self.now() - hit[1] < self.CARRY_TTL_S:
            return hit[0]
        st = self.carry_state(ops, node, src)[0]
        if st != "starting":                                           # a booting device is looked at again next time, not remembered
            with self.lock:
                self.carry_seen[(lab, int(node))] = (st, self.now())
        return st

    def prefetch(self, lab, node, make_ops, src):
        """Look at a running device's console in the background so the Move popup opens already filled. Never blocks, never raises;
        one look per device at a time, one per CARRY_TTL_S."""
        key = (lab, int(node))
        with self.lock:
            hit = self.carry_seen.get(key)
            if key in self.carry_busy or (hit and self.now() - hit[1] < self.CARRY_TTL_S) or (lab, int(node)) in self.jobs and self.jobs[(lab, int(node))]["state"] in ("starting", "running"):
                return
            self.carry_busy.add(key)

        def work():
            try:
                self.carry_cached(lab, node, make_ops(), src)
            except Exception as e:
                log.info("carry prefetch %s: %s", node, type(e).__name__)
            finally:
                with self.lock:
                    self.carry_busy.discard(key)
        threading.Thread(target=work, daemon=True, name=f"carry-look-{node}").start()

    # ---- carry the unsaved config (carry.py): the device's own config is restored, never changed to reach it
    def carry_state(self, ops, node, where):
        """-> (state, read): "none" nothing unsaved, "starting" (no prompt yet: nothing unsaved either), "carry" (read = {"running","saved"}), "cannot" (kind not covered, no stored
        login, read failed). Read-only on the device."""
        try:
            c = getattr(ops, "source_carry", ops.carry)(node, where)
        except Exception as e:
            log.info("carry: no console for %s: %s", node, e)
            return "cannot", None
        if not c or not c.get("kind"):
            return "cannot", None
        kind = c["kind"]
        if kind in carry.NO_CARRY:
            return "none", None
        try:
            try:
                carry.login(c["io"], c.get("cred"), kind)
                r = carry.Carrier(c["io"], kind).read()
            except carry.ReadFail as e:
                if str(e) == "no prompt":
                    raise
                self.sleep(3.0)                                   # the console was busy (another client, output mid-line): once more
                carry.login(c["io"], c.get("cred"), kind)
                r = carry.Carrier(c["io"], kind).read()
        except carry.ReadFail as e:
            if str(e) == "no prompt":                                 # still booting (or its first-boot dialog): nothing typed into it yet
                log.info("carry: %s on %s is still starting", node, where)
                return "starting", None
            log.warning("carry: cannot read %s on %s: ReadFail %s", node, where, e)
            return "cannot", None
        except (carry.NoCred, Exception) as e:
            log.warning("carry: cannot read %s on %s: %s %s", node, where, type(e).__name__, e)   # the popup says "will be lost": the log says why
            return "cannot", None
        return ("carry", r) if carry.needs_carry(r["running"], r["saved"], kind) else ("none", r)

    def _carry_apply(self, j, ops, node, src, dst, cfg):
        """Type `cfg` (the source's running config) into the target and check it came out the same. Raises Stop with one sentence."""
        d = ops.carry(node, dst)
        if not d or not d.get("kind"):
            raise Stop("The settings that were not saved could not be put on the other machine. The device stays where it was.")
        kind, want = d["kind"], cfg["running"]
        saved = cfg.get("saved") or ""
        # a re-apply (src is dst) comes maybe hours after the boot: what the person typed since stays, so the device is read first
        again = src == dst
        done = "\n".join(x for x in ("" if again else carry.change(want, saved, kind),      # it booted from the saved config: only the rest
                                     carry.changed_banners(want, cfg.get("saved"), kind)) if x)
        base = None if kind == "vyos" and not again else saved           # VyOS's saved config is not read: all that is not wanted goes
        try:
            carry.login(d["io"], d.get("cred"), kind)
        except (carry.NoCred, carry.ReadFail) as e:
            log.warning("carry %s: %s %s", node, type(e).__name__, e)
            raise Stop("The settings that were not saved could not be put on the other machine. The device stays where it was.")
        self._type_config(d["io"], kind, node, want, base, done)
        return want

    def _type_config(self, io, kind, node, want, base, done):
        """Type `done`, then read the device back until it holds all of `want` and nothing of `base` (what it had) that `want` lacks."""
        try:
            carry.apply(io, kind, done)
            for rnd in range(CARRY_ROUNDS + 1):
                got = self._read_back(io, kind)
                missing = carry.change(want, got, kind, base)
                if not missing:
                    break
                if rnd == CARRY_ROUNDS:
                    log.warning("carry %s: still different after %d rounds: %s", node, rnd, missing.split("\n")[:8])
                    raise Stop("The settings that were not saved did not come out the same on the other machine. The device stays where it was.")
                carry.apply(io, kind, missing)
        except (carry.NoCred, carry.ReadFail) as e:
            log.warning("carry %s: %s %s", node, type(e).__name__, e)
            raise Stop("The settings that were not saved could not be put on the other machine. The device stays where it was.")

    def _read_back(self, io, kind, tries=6):
        """The target's running config after typing. A device that just took a pasted config can stay silent for seconds while
        it applies it: that is not a failure yet (up to ~30 s)."""
        for n in range(tries):
            try:
                return carry.Carrier(io, kind).read()["running"]
            except carry.ReadFail:
                if n == tries - 1:
                    raise
                self.sleep(5.0)

    def _carry_final(self, j, ops, node, src, dst, applied):
        """Right before the switch: the source's config once more; changed -> carry the difference (max CARRY_ROUNDS)."""
        s, d = ops.carry(node, src), ops.carry(node, dst)
        kind = s["kind"]
        for rnd in range(CARRY_ROUNDS + 1):
            self._check(j)
            try:
                now = carry.Carrier(s["io"], kind).read()["running"]
            except (carry.ReadFail, Exception):
                raise Stop("The settings could not be read again before the switch. The device stays where it was.")
            if carry.same(now, applied, kind):
                return
            if rnd == CARRY_ROUNDS:
                raise Stop("The settings kept changing during the move. The device stays where it was.")
            self._type_config(d["io"], kind, node, now, applied,               # sections whole, never a child without its parent
                              carry.change(now, applied, kind))
            applied = now

    def _wait_runs(self, j, lab, node, dst, secs=READY_S, settle=RUN_SETTLE_S):
        """A start asked of the target is not a device running there: wait until its agent says it runs and still does
        `settle` s later. One that ends there at once (IOL with no licence line for that machine's name, PNETLab proof
        12-11) fails the move, and the rollback starts it again where it was: it was "done" with the device down. A start
        still under way at `secs` (an image still copying) is never cut: the move goes on as before."""
        if dst == clusterspec.MASTER:
            return
        end, since = self.clock() + secs, None
        name = self.end(dst)["name"]
        while True:
            lost = self._lost_why(j)                 # only a lost target ends this wait: a Cancel this late is too late (the
            if lost:                                 # device runs on the target; a rollback would leave it there unlisted)
                if not self._heard_again(j):
                    raise Stop(lost)
                since = None
                continue
            row = self._running_row(dst, lab, node) or {}
            # a "failed" row lasts one report: the master unwants a device that died, and the agent then drops its row.
            # What lasts is that it is no longer wanted there (review 12-11)
            gone = row.get("state") == "failed" or not self.ctl.desired.has(dst, lab, node)
            if gone:
                why = row.get("reason") or self.ctl.died_why.get((dst, lab, int(node))) or "no reason given"
                raise Stop(f"It stopped on {name} as it started: {why}.")
            since = (since or self.clock()) if row.get("state") == "running" else None
            if since is not None and self.clock() - since >= settle or self.clock() > end:
                return                               # running and settled, or a start still under way (still wanted): goes on
            self.sleep(1.0)

    def _wait_ready(self, j, ops, node, dst, secs):
        end = self.clock() + secs
        c = ops.carry(node, dst)
        while True:
            self._check(j)
            if c and carry.ready(c["io"]):
                return
            if self.clock() > end:
                raise Stop("The device did not come up on the other machine in time. It stays where it was.")
            self.sleep(2.0)

    # ---- warm move: the target boots its own copy while the source keeps running; the cables switch when it is ready
    def _running_row(self, mid, lab, node):
        return next((e for e in (self.ctl.reports.get(mid) or {}).get("running", []) if e["lab"] == lab and e["node"] == int(node)), None)

    def _wait_clean(self, j, src, lab, node, secs):
        """The source's disk is fully copied (nothing written since the last copy began)."""
        end = self.clock() + secs
        while True:
            self._check(j)
            row = self._running_row(src, lab, node)
            if row and row.get("dirty") == 0 and row.get("dirty_for") == j.get("ask") and self.ctl.sync.as_of(lab, node) is not None:
                return                                                  # a count read after this move asked (audit M-07)
            if self.clock() > end:
                self.busy_disk[(lab, int(node))] = self.now()          # the popup offers quick for it from now on
                raise Stop("Its disk is written all the time, so a warm move would lose those writes. It stays where it was: "
                           "a quick move keeps everything.")
            self.sleep(1.0)

    def _old_disk_first(self, dst, lab, node):
        """A disk the target still has to delete (the deleted lab's of this id, a wipe it has not done) goes before the device
        comes: paid at a later start there, it took the moved device's own disk (review of ar23, item 1)."""
        self.ctl._wipe_if_recreated(dst, lab, node)
        old = self.ctl._wipe_before_start(dst, lab, node, None, lambda: False)
        if old:
            raise Stop(f"{old['reason']}. The device stays where it was.")

    def _warm(self, j, ops):
        lab, node, src, dst = j["lab"], j["node"], j["from"], j["to"]
        ctl = self.ctl
        j["state"], j["phase"] = "running", "preparing"
        self._old_disk_first(dst, lab, node)
        state, cfg = self.carry_state(ops, node, src)                  # read on the source first: the user was told in the popup what cannot be carried
        try:
            se = next(e for e in ctl.desired.get(src)["devices"] if e["lab"] == lab and int(e["node"]) == node)
            j["ask"] = secrets.token_hex(4)
            ctl.desired.put(src, {**se, "sync_now": j["ask"]})   # step 1: a fresh increment; the source keeps running
            j["phase"], j["pct"] = "copying", 10
            self._wait_clean(j, src, lab, node, SYNC_S)
            j["uploads"] = getattr(ctl, "uploads", {}).get((lab, int(node), src), 0)   # the copy the target boots: any later one fails it
            ctl.sync.mark_seed(lab, node)
            entry = self._spec_of(ops, dst)                            # the source still runs: its sentence, never "not possible"
            ctl.follow_image(lab, node, entry)
            seed, tags = ctl.sync.seed_with_tags(lab, node)            # it boots the copy just synced, as request() gives a seed (the
            if seed:                                                  # entry was put here without one: the target booted a blank
                entry = {**entry, "seed": seed, "seed_of": tags}      # disk; review 12-03 round 5, d)
            held = {**entry, "ports": [{**p, "net_vni": None, "net_remotes": []} for p in entry["ports"]]}   # boots, nothing attached
            r = ctl._await(dst, lab, node, True, 180, lambda: ctl.desired.put(dst, held))
            if not r["ok"]:
                raise Stop(f"{self.end(dst)['name']} could not start it. The device stays where it was.")
            j["phase"], j["pct"] = "starting", 50
            self._wait_ready(j, ops, node, dst, READY_S)               # step 2: the console shows the device prompt
            j["pct"] = 75
            applied = self._carry_apply(j, ops, node, src, dst, cfg) if state == "carry" else None    # step 3
            if applied is not None:
                self._carry_final(j, ops, node, src, dst, applied)     # step 4: the source once more
            self._check(j)
            self._disk_untouched(j, src, lab, node)
            j["phase"], j["pct"] = "switching over", 90
            t0 = self.now()
            self._flip(lab, node, src, dst, entry, j, ops)
            j["flip_s"] = round(self.now() - t0, 2)
        except Stop:
            self._abort_warm(lab, node, src, dst)
            raise
        except Exception:
            self._abort_warm(lab, node, src, dst)
            raise
        self._end(j, "done")

    def _disk_untouched(self, j, src, lab, node):
        """Re-check the source's dirty bitmap, read from QEMU after this check asked (audit M-07: the last report's count was
        up to 5 s old, and a timeout went on with it): disk written since the copy began = the target is stale. No answer in
        time = not safe (fails closed)."""
        ask = secrets.token_hex(4)
        se = next((e for e in self.ctl.desired.get(src)["devices"] if e["lab"] == lab and int(e["node"]) == node), None)
        if se is not None:
            self.ctl.desired.put(src, {**se, "sync_now": ask})
        end, row = self.clock() + 8, None
        while se is not None:
            got = self._running_row(src, lab, node)
            if got and got.get("dirty_for") == ask:
                row = got
                break
            if self.clock() > end:
                break
            self.sleep(0.5)
        later = getattr(self.ctl, "uploads", {}).get((lab, int(node), src), 0) != j.get("uploads", 0)
        if not row or row.get("dirty") != 0 or later:    # a copy sent since the seed: the disk was written meanwhile
            j["offer_quick"] = True
            raise Stop("The device wrote to its disk while the other copy was starting, so a warm move is not safe. "
                       "It stays where it was; use the quick move instead.")

    def _abort_warm(self, lab, node, src, dst):
        """Before the switch: the source is untouched (its extra copy-now token is harmless); the target unit and overlay go."""
        ctl = self.ctl
        ctl.sync.clear_seed(lab, node)
        if ctl.placement.member_of(lab, node) != dst:
            _unwant(ctl, dst, lab, node, "its warm move was given up: the copy made on the target goes")

    # ---- live move
    @staticmethod
    def _spec_of(ops, dst):
        """The target's spec for a move whose device still runs at its source: a refusal is said in its own words (review of
        the C fixes, item 8: it ended as "This move is not possible right now")."""
        try:
            return ops.spec(dst)
        except clusterspec.SpecError as e:
            raise Stop(f"{str(e).rstrip('.')}. It stays where it was.")

    def _live(self, j, ops):
        lab, node, src, dst = j["lab"], j["node"], j["from"], j["to"]
        ctl = self.ctl
        j["state"], j["phase"] = "running", "preparing"
        entry = self._spec_of(ops, dst)                                 # the spec as it will run on the target (final ports)
        disks = [f"nd{i}" for i, d in enumerate((entry.get("qemu") or {}).get("disks") or []) if not d.get("cdrom")]
        addr = ctl.addr_of(dst, src)
        if not addr:
            raise Stop("The machines have no path to each other.")
        self._old_disk_first(dst, lab, node)
        port = PORTS[0] + secrets.randbelow((PORTS[1] - PORTS[0]) // 2) * 2
        est = estimate("live", entry.get("ram"), self.disk_bytes(lab, node, ops), self.rate(src, dst))
        lease = max(LEASE_MIN_S, est * 4)
        base = {"id": j["id"], "lab": lab, "node": node, "disks": disks, "port": port, "nbd_port": port + 1, "lease_s": lease,
                "peer": addr, "bind": addr, "peer_cn": dst, "src_cn": src, "bw": int(self.rate(src, dst) * 0.8)}
        # pre-wired: the paused target gets its real ports now and every peer tunnels to both machines (also()); a paused QEMU does
        # not read its taps, so the guest sees nothing twice, and the instant it resumes the frames are already there: no switch gap
        # the target's QEMU takes the stream only with the source's exact machine type, not its own latest (Ubuntu 10.2 ->
        # Fedora 11.1 was refused: "Machine type received is 'pc-i440fx-10.2' and local is 'pc-i440fx-11.1'", lane proof 12-07)
        machine = self.running_machine(lab, node, src)
        held = {**entry, "incoming": True, **({"machine": machine} if machine else {}),
                "romsize": self.running_romsize(lab, node, src)}        # its cards' ROM size exactly: absent = none (review 12-07)
        try:
            j["prewired"] = True
            r = ctl._await(dst, lab, node, True, 120, lambda: ctl.desired.put(dst, held))
            if not r["ok"]:
                raise Stop(f"{self.end(dst)['name']} could not prepare it: {r['reason']}")
            self._refresh(ops)                                          # the peers' and the master's tunnels to the target, before any copy
            self._check(j)
            ctl.desired.set_migration(dst, {**base, "role": "target"})
            self._wait_state(j, dst, "target", {"ready"}, 60)
            ctl.desired.set_migration(src, {**base, "role": "source"})
            j["phase"] = "copying"
            end = self.clock() + lease
            while True:
                self._check(j)
                row = self._row(src, j["id"])
                if row and row["state"] == "switched":
                    break
                if row and row["state"] == "failed":
                    log.warning("move: live copy %s -> %s failed: %s", src, dst, row["reason"])
                    if row.get("declined"):                        # the device's own state, said by its machine before any
                        raise Stop(f"{row['reason']} The device stays where it was.")     # copy: the two machines are not
                    self.no_live[frozenset((src, dst))] = (self.now(), self._versions(*sorted((src, dst))))   # blamed (P-15)
                    raise Stop("A live move is not possible between these two machines. The device stays where it was; "
                               "it can be moved with a restart instead.")
                if self.clock() > end:
                    raise Stop("It took longer than allowed. The device stays where it was.")
                bad = ctl._unusable(ctl.store.get(src), False) or ctl._unusable(ctl.store.get(dst), False)
                if bad:
                    raise Stop(f"{bad}. The device stays where it was.")
                if row:
                    j["pct"] = max(j["pct"], min(95, row["pct"]))
                    j["phase"] = "switching over" if row["state"] == "switching over" else "copying"
                self.sleep(1.0)
            cur = next((e for e in ctl.desired.get(dst)["devices"] if e["lab"] == lab and int(e["node"]) == node), entry)
            self._flip(lab, node, src, dst, {k: v for k, v in cur.items() if k not in ("incoming", "machine", "romsize")}, j, ops)   # its ports as refreshed during the move
        except Stop:
            if self._abort_live(lab, node, src, dst, j, ops, entry):
                return self._end_live(j, ctl, lab, node, src, dst)
            raise
        except Exception:
            if self._abort_live(lab, node, src, dst, j, ops, entry):
                return self._end_live(j, ctl, lab, node, src, dst)
            raise
        self._end_live(j, ctl, lab, node, src, dst)

    def _end_live(self, j, ctl, lab, node, src, dst):
        self._end(j, "done")
        if hasattr(ctl, "console_move"):                # the device kept running: its console record of this boot follows it
            threading.Thread(target=ctl.console_move, args=(lab, node, src, dst), daemon=True, name="console-move").start()

    def also(self, lab):
        """{node: member} of the live moves in `lab` whose target is pre-wired: until the switch (or the abort) the peers tunnel the
        device's networks to that member as well as to where it runs (clusterspec.ports_of `also`)."""
        with self.lock:
            return {j["node"]: j["to"] for (l, _), j in self.jobs.items() if l == lab and j.get("prewired")}

    @staticmethod
    def _owed_start(m):
        """The start a quick move still owed when this server was restarted, asked as the person who moved it."""
        if m.get("tenant") is None:
            return
        try:
            import live
            live._supervisor()._carry("start", m["lab"], [int(m["node"])], m.get("by") or "", m["tenant"], "its move was cut by a restart of this server")
        except Exception:
            log.exception("%s/%s was stopped for a move that was cut, and not started again", m["lab"][:8], m["node"])

    @staticmethod
    def _refresh_lab(m):
        """One wiring pass of a lab whose move was settled at start: the peers' second tunnel to a pre-wired target goes
        (review 6 r3, item 8). A move kept by an older version has no path: the lab's next start or stop does it."""
        if not m.get("path") or m.get("tenant") is None:
            return
        try:
            import engine, labpath, live
            live.refresh_cluster(engine.get(labpath.address(m["path"])), m["tenant"])       # kept before labs were YAML: ".unl"
        except Exception:
            log.exception("move settled at start: its lab was not refreshed")

    @staticmethod
    def _refresh(ops):
        if ops is None:                                            # settled at start (recover): the next refresh rewires
            return
        try:
            ops.finish()
        except Exception:
            log.exception("move: refresh failed")

    @staticmethod
    def _plain(reason):
        """One plain sentence for the user: the agent's reason without its technical detail (that goes to the log)."""
        if reason:
            log.warning("move: agent says: %s", reason)
        return "The move did not work and the device stays where it was." if reason else "The move did not work."

    def _row(self, mid, jid):
        return next((r for r in (self.ctl.reports.get(mid) or {}).get("migrations", []) if r["id"] == jid), None)

    def _wait_state(self, j, mid, role, states, secs):
        end = self.clock() + secs
        while True:
            self._check(j)
            row = self._row(mid, j["id"])
            if row and row["state"] in states:
                return
            if row and row["state"] == "failed":
                raise Stop(self._plain(row["reason"]))
            if self.clock() > end:
                raise Stop("The other machine did not get ready in time.")
            self.sleep(0.5)

    def _flip(self, lab, node, src, dst, entry, j, ops):
        """The target runs the device: placement, wiring (every cable of it and its peers follows), the source lets go."""
        ctl = self.ctl
        pl = ctl.placement
        j["flip"] = True                                               # it runs there now: whatever fails from here on, that stays so
        if pl.pins(lab).get(str(node)) is not None:
            pl.set(lab, node, dst)
        pl.set_auto(lab, [node], {node: dst})
        ctl.desired.clear_migration(dst, j["id"])
        ctl.desired.clear_migration(src, j["id"])
        ctl.desired.put(dst, entry)                                    # the real ports: the agent rewires, the QEMU never restarts
        j.pop("prewired", None)                                        # live: the target was wired all along; now the source's tunnels go
        self._refresh(ops)                                             # the peers' tunnel ends (and the master's own) follow at once, not after the job
        _unwant(ctl, src, lab, node, f"it moved live to {self.end(dst)['name']}: the source's copy goes")
        ctl.sync.forget(lab, node)                                     # the new QEMU starts a new sync session (a full copy)
        r = ctl.reports.get(src)
        if r:                                                          # forget the source's last report of it: no ghost fences the next start
            r["running"] = [e for e in r["running"] if not (e["lab"] == lab and e["node"] == node)]
        j.pop("flip", None)

    def _abort_live(self, lab, node, src, dst, j, ops, entry, wait_s=15.0, target_wait_s=60.0):
        """A live move given up (Cancel, a timeout, a lost machine) in two steps (audit M-25): the source's part is withdrawn
        first and the answers read. Switched (the source says so in a report made AFTER the withdrawal, or the target says
        "done" at any time): the device runs on the target now, so the move is completed (flip). The source answered that
        it had not switched: the target's copy goes, as before. The source silent: the target's own answer is waited for a
        while; still nothing, the target's copy is stopped with its disk kept (it may be the only up-to-date one). A row
        from before the withdrawal is never trusted (review 6, item 4). -> True when the move was completed instead."""
        ctl, mid = self.ctl, j.get("id")
        since = ctl.now() if callable(getattr(ctl, "now", None)) else None
        if mid:
            ctl.desired.clear_migration(src, mid)

        def row_of(m, fresh):
            rep = ctl.reports.get(m) or {}
            if fresh and since is not None and not (rep.get("at") or 0) > since:
                return None, False                                     # not heard from since the withdrawal
            return next((r for r in rep.get("migrations", []) if r["id"] == mid), None), bool(rep)

        def switched():
            s_row, _ = row_of(src, True)
            d_row, _ = row_of(dst, False)
            return (s_row and s_row["state"] in ("switched", "done")) or (d_row and d_row["state"] == "done")

        answered = False
        end = self.clock() + wait_s
        while mid:
            if switched():
                return self._flip_given_up(lab, node, src, dst, j, ops, entry)
            s_row, heard = row_of(src, True)
            if heard and (s_row is None or s_row["state"] == "failed"):
                answered = True                                        # the source runs it and let go of its part
                break
            if self.clock() >= end or ctl._unusable(ctl.store.get(src), False):
                break
            self.sleep(0.5)
        if mid and not answered:
            end = self.clock() + target_wait_s                         # the source is silent: the target knows whether it got it
            while self.clock() < end:
                d_row, _ = row_of(dst, False)
                if d_row and d_row["state"] == "done" or switched():
                    return self._flip_given_up(lab, node, src, dst, j, ops, entry)
                if d_row and d_row["state"] == "failed":
                    answered = True                                    # the target dropped its half itself: nothing of value there
                    break
                self.sleep(0.5)
        if mid and not answered:
            for m in list(ctl.desired.migrations(dst)):
                if m["lab"] == lab and int(m["node"]) == node:
                    ctl.desired.clear_migration(dst, m["id"])
            j.pop("prewired", None)
            f = getattr(ctl, "unwant", None)
            if f:
                # it answers and says it had not received the device: it holds nothing newer than the server's copy, and must
                # not refuse a start from that copy everywhere else (final audit, Duet A-603)
                d_row, _ = row_of(dst, True)
                empty = d_row is not None and d_row["state"] not in ("done", "switched") and not ctl._unusable(ctl.store.get(dst), False)
                f(dst, lab, node, "its live move was given up and its source did not answer: stopped, its disk kept", **({"ran": False} if empty else {}))
            return False
        self._abort(lab, node, src, dst, j)
        return False

    def _finish_flip(self, lab, node, src, dst, write=False):
        """The steps of `_flip` after its placement, each done only if still owed (a restart cut the flip after it wrote the
        placement): the migration rows go, the target's entry loses `incoming` (never a stub put where there is none:
        an entry left `incoming` is started with -incoming and its disk dropped), the source lets go, its last report of it
        and the sync session are forgotten."""
        ctl = self.ctl
        for mid in (src, dst):
            if mid == clusterspec.MASTER:
                continue
            for mg in list(ctl.desired.migrations(mid)):
                if mg["lab"] == lab and int(mg["node"]) == int(node):
                    ctl.desired.clear_migration(mid, mg["id"])
        e = next((x for x in ctl.desired.get(dst)["devices"] if x["lab"] == lab and int(x["node"]) == int(node)), None)
        if e is not None and (e.get("incoming") or write):             # write: the lists changed in memory, the disk refused them
            ctl.desired.put(dst, {k: v for k, v in e.items() if k not in ("incoming", "machine", "romsize")})
        if src != clusterspec.MASTER and ctl.desired.has(src, lab, node):
            _unwant(ctl, src, lab, node, f"its live move to {self.end(dst)['name']} was finished at this server's start: the source's copy goes")
        try:
            ctl.sync.forget(lab, node)
        except Exception:
            log.exception("move finished at start: the sync session was not forgotten")
        r = ctl.reports.get(src)
        if r:
            r["running"] = [x for x in r.get("running") or [] if not (x["lab"] == lab and int(x["node"]) == int(node))]

    def _flip_given_up(self, lab, node, src, dst, j, ops, entry):
        log.warning("move: %s/%s had already switched to %s when the move was given up: it is completed", lab[:8], node, dst)
        cur = next((e for e in self.ctl.desired.get(dst)["devices"] if e["lab"] == lab and int(e["node"]) == node), entry)
        self._flip(lab, node, src, dst, {k: v for k, v in cur.items() if k not in ("incoming", "machine", "romsize")}, j, ops)
        return True

    def _abort(self, lab, node, src, dst, j=None):
        """Before the switch-over: the source keeps running; the target drops everything it made for this move (the peers' tunnels
        to it go with the refresh that ends every job)."""
        ctl = self.ctl
        if j is not None:
            j.pop("prewired", None)
        for mid in (src, dst):
            for m in list(ctl.desired.migrations(mid)):
                if m["lab"] == lab and int(m["node"]) == node:
                    ctl.desired.clear_migration(mid, m["id"])
        if ctl.placement.member_of(lab, node) != dst:
            _unwant(ctl, dst, lab, node, "its live move was given up: what the target made for it goes")


def _unwant_keep(ctl, mid, lab, node, why):
    f = getattr(ctl, "unwant", None)
    return f(mid, lab, node, why) if f else ctl.desired.remove(mid, lab, node)


def _unwant(ctl, mid, lab, node, why):
    """Off a member's wanted list with its disk there, through the controller's one logged door."""
    f = getattr(ctl, "unwant", None)
    return f(mid, lab, node, why, wipe=True) if f else ctl.desired.remove(mid, lab, node, wipe=True)


class Stop(Exception):
    """The move ends here; the message is the one plain sentence the user sees."""

"""Where each device runs: master (default) or a cluster member. Pure store + rules, plus the two routes.

File: DATA/cluster/placement.json = {"<lab-uuid>": {"<node-id>": "<member-id>"}} = the user's PINS ("master" is a pin too).
A device without a pin is placed automatically at each start (autoplace.py); where it went is kept in
placement-auto.json (same shape, non-master only, dropped when the device stops). No entry at all means the master.
twinax owns these files (they are not part of the lab file).
Design: the cluster plans 2 (devices) Task 1 and 3 (placement) Task 2 of 2026-11-21.

    GET  /lab/placement          -> {"pins": {node: member}, "where": {node: member}, "moves": {node: {from, reason, synced}}}
                                    (where = pins over automatic placement; devices on the master without a pin are absent)
    GET  /lab/placement/members  -> [{id, name, state, kvm, vpcs, ram_mb, free_mb}] master first: the machine tiles
    POST /lab/placement {node, member}   editor/admin; refused while the node runs; member "auto" removes the pin
    POST /lab/placement/move {node, member?, confirm}   a device on a machine that does not answer: start it elsewhere;
                                    a RUNNING device on a healthy machine (member, kind "live"|"quick"): moves it (mover.py)
    GET  /lab/placement/move_plan?node=N  -> {running, targets: [{member, name, kind, est_s}], job}  what the Move popup shows
    POST /lab/placement/move/cancel {node}  stops a move in progress (the device stays, or comes back where it was)"""
import json, logging, os, threading, time
import supervisor

MASTER = "master"
AUTO = "auto"                                      # "no pin": the planner chooses at start
WORDS = {"kvm": "KVM hardware virtualization", "vpcs": "VPCS program", "iol": "IOL support", "dynamips_run": "Dynamips",
         "container": "container engine such as Docker or Podman", "swnodes": "support for built-in switches, which a newer agent has"}
# device kinds in the words the user sees (the app's kindLabel): one map for every sentence (review of the C fixes, item 9)
KINDS = {"qemu": "QEMU devices", "iol": "IOL devices", "dynamips": "Dynamips routers", "docker": "containers",
         "vpcs": "VPCS hosts", "ethswitch": "built-in Ethernet switches", "ethhub": "built-in hubs",
         "frswitch": "built-in Frame Relay switches", "atmswitch": "built-in ATM switches"}


def can_of(caps):
    """What a machine's tile says it can run, per device kind, from its agent's caps. One reading for the engine's machine
    list and the members route (full review 12-06, C12)."""
    caps = caps or {}
    return {"qemu": bool(caps.get("kvm")), "vpcs": bool(caps.get("vpcs")), "iol": bool(caps.get("iol")),
            "container": bool(caps.get("container") or caps.get("docker")), "dynamips": bool(caps.get("dynamips_run")),
            "switch": bool(caps.get("swnodes")), "multivm": bool(caps.get("multivm"))}


def need_kind(node_type):
    """A device type in the plain words of "cannot run ...": never the internal name (review of the C fixes, item 9)."""
    return KINDS.get(node_type) or f"{str(node_type or 'these').replace('_', ' ')} devices"


def need_word(need):
    """A capability in the plain words of "it has no ...": never the internal name (full review 12-06, C14)."""
    return WORDS.get(need, str(need).replace("_", " "))


NEEDS = {"qemu": "kvm", "vpcs": "vpcs", "iol": "iol", "docker": "container", "dynamips": "dynamips_run",   # node type -> member capability; other types stay on the master for now
         "ethswitch": "swnodes", "ethhub": "swnodes", "frswitch": "swnodes", "atmswitch": "swnodes"}      # built in (brief L6f)


log = logging.getLogger("twinax.placement")


def _read(path):
    with open(path) as f:
        d = json.load(f)
    if not isinstance(d, dict):
        raise ValueError("not a JSON object")
    return d


def load_json(path):
    return load_json_state(path)[0]


def load_json_state(path):
    """(dict, broken): as load_json; `broken` names the problem when the main file and its previous copy were both there
    and both unreadable (a person must repair it), else None."""
    try:
        return _load_json(path), None
    except _Broken as e:
        return {}, str(e)


class _Broken(Exception):
    pass


def _load_json(path):
    """A twinax state file (desired.json, placement*.json), read so a power cut never turns it into "nothing" (audit M-06,
    12-04: an empty or torn file loaded as {} and every member stopped all its devices). The main file, else its previous
    copy `.bak` (said at ERROR: it is one change older, so that change is undone), else {} as before, said at ERROR (the
    choice of refusing instead is the owner's, D-1). A file never written (no main, no .bak) is a new server: {}."""
    try:
        return _read(path)
    except FileNotFoundError:
        if not os.path.exists(path + ".bak"):
            return {}
        why = "missing"
    except (OSError, ValueError) as e:
        why = f"{type(e).__name__}: {e}"
    try:
        d = _read(path + ".bak")
    except (OSError, ValueError) as e:
        log.error("%s is unreadable (%s) and so is its previous copy (%s): it is read as empty. Repair: put a good copy "
                  "of it in place and restart; do not delete it (deleting means a new, empty list)", path, why, e)
        if why != "missing":
            raise _Broken(f"{os.path.basename(path)} and its previous copy are unreadable")
        return {}
    log.error("%s is unreadable (%s): its previous copy is used, one change older (that change is undone)", path, why)
    return d


def save_json(path, data):
    """Written so a power cut leaves the old or the new file, never an empty one: the new file synced to disk, the old one
    kept as `.bak` (only when it reads fine: an unreadable file never replaces a good copy), the rename and the folder
    synced (audit M-06)."""
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "w") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    try:
        _read(path)
        os.replace(path, path + ".bak")
    except (OSError, ValueError):
        pass
    os.replace(tmp, path)
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class PlacementError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


class Store:
    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        self.auto_path = os.path.splitext(path)[0] + "-auto.json"
        self.data, self.auto = load_json(self.path), load_json(self.auto_path)   # never {} from a torn file (M-06)

    def lab(self, lab):
        """Where every placed device is: pins over automatic entries."""
        with self.lock:
            return {**(self.auto.get(lab) or {}), **(self.data.get(lab) or {})}

    def pins(self, lab):
        with self.lock:
            return dict(self.data.get(lab) or {})

    def member_of(self, lab, node):
        return self.lab(lab).get(str(int(node)), MASTER)

    def _put(self, table, path, lab, cur):
        new = {**table, lab: cur}
        if not cur:
            del new[lab]
        self._save(path, new)                                  # first: what the disk did not take is not so here either (Duet A-606)
        if cur:
            table[lab] = cur
        else:
            table.pop(lab, None)

    def set_auto(self, lab, nodes, mapping):
        """Replace the automatic entries of `nodes` by `mapping` ({node: member}; master entries are not stored)."""
        with self.lock:
            cur = dict(self.auto.get(lab) or {})
            for n in nodes:
                cur.pop(str(int(n)), None)
            cur.update({str(int(n)): m for n, m in mapping.items() if m != MASTER})
            if cur != (self.auto.get(lab) or {}):
                self._put(self.auto, self.auto_path, lab, cur)

    def drop_auto(self, lab, nodes):
        self.set_auto(lab, nodes, {})

    def set(self, lab, node, member):
        with self.lock:
            nodes = dict(self.data.get(lab) or {})
            if member in (None, "", AUTO):
                nodes.pop(str(int(node)), None)
            else:
                nodes[str(int(node))] = member
            self._put(self.data, self.path, lab, nodes)

    def forget_member(self, member):
        """A removed machine: every pin to it and every automatic choice of it go (audit L-8: a Start waited for ever on
        a machine that no longer exists). -> how many entries went."""
        gone = 0
        with self.lock:
            for table, path in ((self.data, self.path), (self.auto, self.auto_path)):
                changed = False
                for lab in list(table):
                    cur = {n: m for n, m in (table[lab] or {}).items() if m != member}
                    if cur != (table[lab] or {}):
                        gone += len(table[lab] or {}) - len(cur)
                        changed = True
                        if cur:
                            table[lab] = cur
                        else:
                            table.pop(lab, None)
                if changed:
                    self._save(path, table)
        return gone

    def forget_lab(self, lab):
        with self.lock:
            if self.data.pop(lab, None) is not None:
                self._save(self.path, self.data)
            if self.auto.pop(lab, None) is not None:
                self._save(self.auto_path, self.auto)

    @staticmethod
    def _save(path, data):
        save_json(path, data)


# ---------------------------------------------------------------- this server and its own agent
# The master's computer runs its devices through its own agent, a member like any other. The user picks a machine, never
# a runtime: everything shown to the app names it MASTER, and its agent's id is what a start there really uses.
RANK = {"live": 0, "warm": 1, "quick": 2}


def host_agent(members):
    """The member that is the master's own machine (its agent reports `agent_port`), as a dict, or None."""
    for m in members:
        d = m if isinstance(m, dict) else vars(m)
        if (d.get("caps") or {}).get("agent_port"):
            return d
    return None


def shown(value, host):
    """A placement value as the app sees it: the master's own agent is the master's machine."""
    return MASTER if host and value == host.get("id") else value


def runtime_for(member, host, node_type):
    """The runtime a pin to `member` means. A pin to the master's machine goes to the agent there when it can build this
    type and answers (the device can then move live); else it stays MASTER, which assign refuses with its sentence."""
    if member != MASTER or not host:
        return member
    need = NEEDS.get(node_type)
    ok = need and (host.get("caps") or {}).get(need) and host.get("state") in ("healthy", "degraded")
    return host["id"] if ok else MASTER


def master_start(host, node_type, screen_ok=True):
    """Where a start "on this server" really goes, by the start's own rule (live.master_runtime): this server's agent (its
    member id) when it builds the type, answers and can serve the console; else None (nothing here builds it:
    live.no_builder). The one answer for a start, a Move and a pin (review of the C fixes, items 1 and 6)."""
    if host and host.get("state") in ("healthy", "degraded") and (host.get("caps") or {}).get(NEEDS.get(node_type, "-")) and screen_ok:
        return host["id"]
    return None


def move_target(ctl, member, ops=None, nid=None):
    """The machine a Move to `member` goes to: "this server" is whatever its start will really use (ops.master_start:
    its own agent, a member like any other), decided before the offer and before the job (full review 12-06, C1/C2;
    review of their fix, item 1)."""
    if member != MASTER:
        return member
    pick = getattr(ops, "master_start", None) if ops is not None else None
    if pick is not None:
        at = pick(nid)
    else:
        host = host_agent(ctl.store.all())
        at = host["id"] if host else None
    if at is None:
        raise PlacementError(409, "nothing on this server can run this device now (its twinax lab agent is not running or "
                                  "cannot run it): pick another machine")
    return at


def merge_targets(targets, host, master_name):
    """Move targets with the master's machine listed once: of its two runtimes the better offer stays (live before warm
    before quick), under the machine's name. The `member` kept is the runtime the move really goes to."""
    if not host:
        return targets
    mine = [t for t in targets if t.get("member") in (MASTER, host.get("id"))]
    if not mine:
        return targets
    best = min(mine, key=lambda t: (RANK.get(t.get("kind"), 9), t.get("member") == MASTER))
    out, done = [], False
    for t in targets:
        if t in mine:
            if not done:
                out.append({**best, "name": master_name})
                done = True
        else:
            out.append(t)
    return out


def assign(store, lab, node, member, node_type, running, lookup, dev=None, checked=False, before=lambda: None):
    """Move a device to `member` ("master" or a member id). `lookup(id)` returns the member as a dict
    ({id, name, state, caps}) or None. `dev` = the plan's view of the device (live.plan_dev): a pin is refused with the
    start's own sentence for whatever the machine lacks, not only its type (full review 12-06, C8). `checked`: `member`
    came from runtime_for, so a pin still to "master" means this server's agent cannot take the device: refused (review
    of the C fixes, item 6b). `before()` runs once nothing can refuse it any more, before the pin is written. Raises
    PlacementError(code, message) when refused."""
    if running:
        raise PlacementError(409, "stop the device first: it can only move while it is stopped")
    if member in (None, "", AUTO):
        before()
        store.set(lab, node, AUTO)
        return AUTO
    if member == MASTER:
        if checked:
            raise PlacementError(409, "this server runs devices through its twinax lab agent, which is not running or "
                                      f"cannot run {need_kind(node_type)}: start it, or pick another machine")
        before()
        store.set(lab, node, MASTER)                   # an explicit pin: stays on the master even when others are free
        return MASTER
    m = lookup(member)
    if not m:
        raise PlacementError(404, f"no such member: {member}")
    need = NEEDS.get(node_type)
    if not need:
        raise PlacementError(409, f"{need_kind(node_type)} run on the master only for now")
    if not (m.get("caps") or {}).get(need):
        raise PlacementError(409, f"{m.get('name') or member} cannot run {need_kind(node_type)}: it has no {need_word(need)}")
    if dev:
        import autoplace
        if autoplace.lacks(dev, m.get("caps")):
            raise PlacementError(409, f"{dev.get('name') or 'this device'} cannot go to {m.get('name') or member}, "
                                      f"{autoplace._why_not({**m, 'id': member}, dev)}")
    before()
    store.set(lab, node, member)
    return member


def in_flight(lab_id, nid):
    """A start (or reload) of the device asked and not finished yet (the verbs' own record): what it runs as is being
    decided now, so neither its machine nor its hardware may change under it."""
    try:
        import enginev1
        return any(p["node"] == int(nid) and p["verb"] in ("start", "reload") for p in enginev1.WANTED.pending(lab_id))
    except Exception:
        log.exception("in-flight verbs of %s/%s not read", lab_id, nid)
        return False


def pin_dev(lab, lab_id, nid):
    """The plan's view of a device for a pin's check (live.plan_dev), or None when it cannot be read now: the start's own
    checks then say it."""
    try:
        import live, unl
        return live.plan_dev(lab, lab_id, unl.view(lab.tree), int(nid))
    except Exception:
        log.exception("the needs of node %s were not read for its pin: its start checks them", nid)
        return None


# ---------------------------------------------------------------- routes (registered by cluster.py on the master)
def serial_why(ctl, lab, lab_id, nid, spec):
    """Why a running device cannot move alone: the devices joined to it by a serial link that run on its machine, named
    (mover.serial_held), or "". One sentence for the Move popup and a forced move (review C16; review of its fix, item 5)."""
    import unl
    held = ctl.mover.serial_held(lab_id, nid, spec, ctl.placement.member_of(lab_id, nid))
    if not held:
        return ""
    names = unl.view(lab.tree)["nodes"]
    return ("it has a serial link to " + ", ".join(str((names.get(p) or {}).get("name") or p) for p in held)
            + ", running on the same machine, and a serial link never crosses machines: stop them and move them together")


class LabOps:
    """The lab-side hooks of one move (mover.py): stop and start through the normal power ops, so the canvas shows them as usual."""
    STOP_WAIT_S, START_WAIT_S = 90, 180

    def __init__(self, core, live, ctl, lab, lab_id, user, cookie, sleep=time.sleep):
        self.core, self.live, self.ctl, self.lab, self.lab_id, self.user, self.cookie, self.sleep = core, live, ctl, lab, lab_id, user, cookie, sleep

    def master_start(self, node):
        """Where a start of `node` on "this server" goes now (live.master_choice): the agent's id, MASTER or None."""
        return self.live.master_choice(self.lab, self.lab_id, int(node), self.user["tenant"], self.live._cluster())

    def up(self, node):
        return int(node) in self.live.remote_running(self.lab)

    def _power(self, action, node, want_up, wait_s):
        import time as _t
        asked = _t.time()
        self._asked = {**getattr(self, "_asked", {}), action: asked}
        try:
            # a move's start goes ahead of its machine's ordered start: its own wait (START_WAIT_S) must not run out behind it
            # nor is it judged by the quota again: the device ran a moment ago (fixes3 review, item 8)
            self.live.RUNTIME[action](self.lab, {"nodes": [int(node)], **({"first": True} if action == "start" else {})}, self.user, self.cookie,
                                      **({"_quota": False} if action == "start" else {}))
        except Exception as e:
            return False, str(getattr(e, "msg", e))
        end = _t.time() + wait_s
        while _t.time() < end:
            if self.up(node) == want_up:
                return True, ""
            # the verb's own answer: a start that failed says why here, also when the member's "failed" row was already
            # gone again (a move then waited its whole 180 s and could only say "it took too long", 2026-11-25)
            res = getattr(self.live, "last_result", lambda *a: None)(self.lab_id, node)
            if res and res["at"] >= asked and res["action"] == action and not res["ok"]:
                return False, res["reason"] or f"the {action} {res['state'] or 'failed'}"
            stop = getattr(self, "abort", None)
            why = stop() if stop else ""
            if why:
                return False, why
            why = self.failed_reason(node)
            if want_up and why:
                return False, why
            self.sleep(1.0)
        return False, "it took too long"

    def failed_reason(self, node):
        """Its end on the machine it is placed on now: a move rolled back started it again at the source while the
        target's report still held its "failed" row, and that start was read as failed (review 12-11)."""
        placed = getattr(self.ctl, "placement", None)
        mid = placed.member_of(self.lab_id, node) if placed is not None else None
        if mid == MASTER:                                 # "this server": run by its own agent, whose report is under its id
            try:
                mid = self.master_start(node)
            except Exception:
                mid = None                                # not known: every report, as before
        for r in ([self.ctl.reports.get(mid) or {}] if mid is not None else self.ctl.reports.values()):
            for e in r.get("running", []):
                if e["lab"] == self.lab_id and e["node"] == int(node) and e["state"] == "failed":
                    return e.get("reason") or "it did not start"
        return ""

    def stop(self, node):
        """A move's stop keeps the device's room under its user's quota until the move's start (which is not judged again):
        else another start took the room the stop freed (fixes5 review, item 6). A stop that did not work gives it back at
        the room to finish() (every end of the move) or start(): a failed stop may still go through and be rolled back by an
        unjudged start, so the room stays held until then (fixes5 review 3, item 3)."""
        hold = getattr(self.live, "hold_room", None)
        if hold and not getattr(self, "_holds", {}).get(int(node)) and self.up(node):
            self._holds = {**getattr(self, "_holds", {}), int(node): hold(self.lab_id, [int(node)], self.user["tenant"])}
        return self._power("stop", node, False, self.STOP_WAIT_S)

    STOP_SETTLE_S = 30

    def stopped_after(self, node, wait_s=None):
        """A stop that did not answer in time may still go through (the verb was sent): wait for its own result, then say
        whether the device is down now. -> True when it is (the move then starts it again where it was)."""
        import time as _t
        asked = getattr(self, "_asked", {}).get("stop", 0)
        end = _t.time() + (self.STOP_SETTLE_S if wait_s is None else wait_s)
        while _t.time() < end:
            if not self.up(node):
                return True
            res = getattr(self.live, "last_result", lambda *a: None)(self.lab_id, node)
            if res and res["at"] >= asked and res["action"] == "stop" and res["ok"]:
                return True                                   # its own answer: done = down (what runs can lag behind it)
            self.sleep(1.0)                                   # "failed" may be the master giving up while the stop goes on
        # still reported, but no longer on its member's wanted list: its agent is stopping it (fixes5 review 3, item 1)
        return not self.up(node) or (int(node) in self.live.remote_running(self.lab)
                                     and int(node) not in self.live.remote_running(self.lab, wanted_only=True))

    def _release(self, node):
        token = getattr(self, "_holds", {}).pop(int(node), None)
        if token:
            self.live.release_room(token)

    def start(self, node):
        try:
            return self._power("start", node, True, self.START_WAIT_S)
        finally:                                     # its start has its own claim now (or failed): the room goes back
            self._release(node)

    def spec(self, dst, checks=True):
        return self.live._remote_spec(self.lab, self.lab_id, self._node, self.user["tenant"], self.cookie, self.core_cluster(),
                                      {**self.ctl.placement.lab(self.lab_id), str(self._node): dst}, checks=checks)

    def source_carry(self, node, where):
        return self.carry(node, where, source=True)

    def carry(self, node, where, source=False):
        """The device's console on machine `where` for carry.py: {"io", "kind", "cred"}. cred = what the user stored for THIS node
        (never a default); a source check returns just the kind when it needs no console."""
        import carry, unl, clusterspec
        tenant, node = self.user["tenant"], int(node)
        view = unl.view(self.lab.tree)["nodes"].get(node) or {}
        kind = carry.kind_of(view.get("template") or view.get("image"))
        if source and kind in carry.NO_CARRY:
            return {"kind": kind}
        import auto
        port = self.core.console_port_of(self.lab_id, node, tenant)
        t = None if where == clusterspec.MASTER else self.ctl.console_target(self.lab_id, node, port)
        if t is not None and t.get("reason"):
            raise RuntimeError(t["reason"])
        target = (t["host"], t["port"]) if t else None
        def io(send=None, wait=3.0, wake=None):
            return self.core.console_io(tenant, node, send=send, wait=wait, wake=(send is None) if wake is None else wake, target=target,
                                        lab_id=self.lab_id)
        d = auto.load(f"{auto.LABDIR}/{self.lab_id}.json")
        cred = (d.get("push") or {}).get(str(node)) or None
        return {"io": io, "kind": kind, "cred": cred}

    def core_cluster(self):
        return self.live._cluster()

    def finish(self):
        """The move is over, whatever its end (Mover._guard's finally): any room still held goes back first."""
        for node in list(getattr(self, "_holds", {})):
            self._release(node)
        self.live.refresh_cluster(self.lab, self.user["tenant"], self.cookie)
        self.live.announce_placement(self.lab, {self._node: None}, self.user["username"])


AGENT_SILENT_S, AGENT_FROZEN_S = 600.0, 1800.0    # agent/twinax_agent.py SILENT_STOP_S, FROZEN_STOP_S (a test keeps them equal)


def booted_at(now=time.time):
    """When this machine was started."""
    try:
        with open("/proc/uptime") as f:
            return now() - float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


def stops_in(m, now=time.time):
    """Seconds until a silent member has stopped its devices by itself (its agent parks them after AGENT_SILENT_S without
    this server, AGENT_FROZEN_S while asleep); 0 once it has, or when it said it reboots or powers off (audit M-28, D-3).
    This server's own agent never parks (twinax_agent.py: its devices run on without it): never, until this machine itself
    was started again (T-04, Duet's round 3: a restore swapped a running container's layer 630 s after its agent died)."""
    if m is None or m.state in ("rebooting", "powered_off"):
        return 0.0
    if (getattr(m, "caps", None) or {}).get("agent_port"):
        here, then = supervisor.boot_id(), getattr(m, "host_boot", "")
        # by the boot's own id, which no change of the clock moves (G6-N1); the times only for a record from before it
        started_again = here != then if here and then else (m.last_seen or 0) < booted_at(now)
        return 0.0 if started_again else float("inf")
    quiet = now() - (m.last_seen or 0)
    return max(0.0, (AGENT_FROZEN_S if m.state == "sleeping" else AGENT_SILENT_S) + 30 - quiet)


def register(core, get_ctl):
    import live

    def lab_ctx(c):
        import engine
        lab = engine.get(live.lab_file(c.user))
        return lab, lab.tree.getroot().get("id")

    def local_of(lab, lab_id, nid):
        """The devices sharing a network with it that exists on one machine only (NAT, private...): E2-03."""
        import outside, unl
        return outside.local_peers(unl.view(lab.tree), nid, live.outside_table(lab_id))

    starting = in_flight

    def refuse(ctl, lab, lab_id, nid, member):
        """A pin (or Move) that would put a device where a cabled neighbour's machine can't be reached: refused, naming both."""
        if member in ("", AUTO):
            return
        import autoplace, unl
        why = ctl.pin_conflict(lab_id, nid, member, autoplace.neighbours(unl.view(lab.tree)).get(nid), local_of(lab, lab_id, nid))
        if why:
            raise core.Fail(409, why)

    def moving(ctl, lab_id):
        """{node: {to, kind, phase, pct, state, reason}} of the moves of this lab (progress for the popup)."""
        return {str(n): {k: j[k] for k in ("id", "to", "kind", "phase", "pct", "state", "reason", "notice", "offer_quick", "reapply", "reapply_msg", "fixed") if k in j} for n, j in (ctl.mover.status(lab_id) or {}).items()}

    def lab_ops(ctl, lab, lab_id, c, nid):
        ops = LabOps(core, live, ctl, lab, lab_id, c.user, c.cookie)
        ops._node = nid
        return ops

    def snapshots_left(lab_id, nid):
        """What a move takes from the device: its snapshots are inside the disk here, and a move carries its present state
        only (final audit, Duet A-608: they went without a word). Said on each tile, before the user confirms."""
        try:
            import snapshots
            names = [str(m.get("name") or "") for m in snapshots.list_node(lab_id, nid)]
        except Exception:
            logging.getLogger("cluster").exception("snapshots of %s/%s not read before a move", lab_id, nid)
            return ""
        points = sum(n.startswith("sp-") for n in names)
        own = len(names) - points
        said = [f"its {own} snapshot{'s' * (own > 1)}"] * bool(own) + [f"its part of {points} save point{'s' * (points > 1)}"] * bool(points)
        return f"The move deletes {' and '.join(said)}." if said else ""

    def r_plan(c):
        """What the Move popup shows for a running device: where it can go and whether that is live or quick."""
        import autoplace, unl
        ctl = get_ctl()
        lab, lab_id = lab_ctx(c)
        try:
            nid = int(c.q.get("node"))
        except (TypeError, ValueError):
            raise core.Fail(400, "node is required")
        node = unl.view(lab.tree)["nodes"].get(nid)
        if not node:
            raise core.Fail(404, f"no node {nid}")
        running = ctl.is_running_remote(lab_id, nid)
        out = {"node": nid, "running": running, "targets": [], "job": moving(ctl, lab_id).get(str(nid))}
        if running and not ctl.mover.busy(lab_id, nid):
            ops = lab_ops(ctl, lab, lab_id, c, nid)
            try:                                                   # as it runs now: its own machine's checks are not asked (review C7)
                spec = ops.spec(ctl.placement.member_of(lab_id, nid), checks=False)
            except Exception as e:                                 # a device type that cannot run on a member: nowhere to move it
                logging.getLogger("engine").warning("move plan of node %s: no launch spec: %s: %s", nid, type(e).__name__, e)
                return out
            skipped = []
            out["targets"] = ctl.mover.targets(lab_id, nid, spec, ops, autoplace.neighbours(unl.view(lab.tree)).get(nid), skipped,
                                               local_of(lab, lab_id, nid))
            if not out["targets"]:                                 # the popup says why it is empty (review of the C fixes, item 5)
                why = serial_why(ctl, lab, lab_id, nid, spec) or "; ".join(w for _, w in skipped)
                if why:
                    out["why"] = why
            for t in out["targets"]:
                t.pop("why", None)                                 # the reason is for the log: the UI says live or quick, nothing technical
            out["targets"] = merge_targets(out["targets"], host_agent(ctl.store.all()), ctl.local().name)
            left = snapshots_left(lab_id, nid)
            for t in out["targets"] if left else ():
                t["unsaved"] = " ".join(x for x in (t.get("unsaved"), left) if x)
        return out

    def r_cancel(c):
        live.can_edit(c.user)
        ctl = get_ctl()
        _, lab_id = lab_ctx(c)
        try:
            nid = int(c.body.get("node"))
        except (TypeError, ValueError):
            raise core.Fail(400, "node is required")
        return {"cancelled": ctl.mover.cancel(lab_id, nid)}

    def start_move(c, ctl, lab, lab_id, nid, member, kind):
        """Begin moving a running device. The kind is re-decided here: the popup's word is only what the user saw."""
        import autoplace, unl
        ops = lab_ops(ctl, lab, lab_id, c, nid)
        try:
            member = move_target(ctl, member, ops, nid)            # "this server" = what its start would really use (item 1)
        except PlacementError as e:
            raise core.Fail(e.code, e.msg)
        if member in ("", AUTO) or member == ctl.placement.member_of(lab_id, nid):
            raise core.Fail(400, "choose another machine")
        refuse(ctl, lab, lab_id, nid, member)
        try:
            spec = ops.spec(ctl.placement.member_of(lab_id, nid), checks=False)
        except live.clusterspec.SpecError as e:                    # never a 500: the sentence (review C7)
            raise core.Fail(409, str(e))
        skipped = []
        offer = next((t for t in ctl.mover.targets(lab_id, nid, spec, ops, autoplace.neighbours(unl.view(lab.tree)).get(nid), skipped,
                                                   local_of(lab, lab_id, nid))
                      if t["member"] == member), None)
        if not offer:                                              # review C16 and 12-07 item 4: the reason, not "cannot take it"
            why = serial_why(ctl, lab, lab_id, nid, spec) or next((w for m, w in skipped if m == member), "")
            raise core.Fail(409, why or "that machine cannot take this device right now")
        run = offer["kind"]
        if kind == "quick" and run == "warm":
            run = "quick"                                          # the user's own choice after a refused warm move (always possible)
        elif kind in ("live", "warm", "quick") and kind != run:
            raise core.Fail(409, "This move has changed: it would now " + ("keep it running. Open Move again." if run == "live" else "restart the device. Open Move again."))
        cur = ctl.placement.member_of(lab_id, nid)          # a frozen device runs on first: a live copy of its RAM, or its stop,
        if cur and cur != MASTER:                          # needs it to answer (review of 5a, item 9)
            ctl.set_frozen(cur, lab_id, nid, False)
        try:
            job = ctl.mover.start(lab_id, nid, member, run, ops)
        except ValueError as e:
            raise core.Fail(409, str(e))
        return {"node": nid, "member": member, "kind": job["kind"], "est_s": offer["est_s"], "started": True}

    def r_get(c):
        lab, lab_id = lab_ctx(c)
        ctl = get_ctl()
        try:                                                       # the Move popup opens filled: its console look happens here, in the background
            import unl
            for nid, nd in unl.view(lab.tree)["nodes"].items():
                if nd.get("type") == "qemu" and ctl.is_running_remote(lab_id, nid):
                    ctl.mover.prefetch(lab_id, nid, lambda nid=nid: lab_ops(ctl, lab, lab_id, c, nid), ctl.placement.member_of(lab_id, nid))
        except Exception:
            logging.getLogger("cluster").exception("move prefetch")
        host = host_agent(ctl.store.all())
        return {"pins": {n: shown(v, host) for n, v in ctl.placement.pins(lab_id).items()},
                "where": {n: shown(v, host) for n, v in ctl.placement.lab(lab_id).items()}, "moving": moving(ctl, lab_id),
                "synced": {str(n): at for n, at in ctl.sync_times(lab_id).items()},      # when each device's disk was last copied here
                "moves": {str(n): v for n, v in ctl.moves(lab_id).items()}}      # devices on a machine that does not answer

    def r_members(c):
        ctl = get_ctl()
        host = host_agent(ctl.store.all())
        ms = [ctl.local()] + [m for m in ctl.store.all() if not host or m.id != host["id"]]      # one tile per machine
        # this server's tile says what it runs: its own agent's caps (review C12)
        can = lambda m: can_of((host or {}).get("caps")) if m.id == MASTER else can_of(m.caps)
        return [{"id": m.id, "name": m.name, "state": m.state, **ctl._host_label(m), "kvm": can(m)["qemu"],
                 "vpcs": can(m)["vpcs"], "can": can(m), "ram_mb": (m.caps or {}).get("ram_mb"),
                 "free_mb": (m.res or {}).get("ram_free_mb"), "cpus": (m.caps or {}).get("cpus"), "tight": _tight(m)} for m in ms]

    def _tight(m):
        """The tile's "host tight" (its lab devices use all the RAM kept for them): True, else False."""
        w = (m.res or {}).get("wall")
        return bool(isinstance(w, dict) and w.get("tight"))

    def seed_follows(ctl, lab_id, nid, kind):
        """A stopped device given another machine: its next start there is from the server's synced copy (its disks, or
        what it saved: data.tar), never a fresh one in silence. -> the copy's time, None when there is none."""
        at = ctl.sync.as_of(lab_id, nid, disks_only=kind == "qemu")
        if at is not None:
            ctl.sync.mark_seed(lab_id, nid)
        return at

    def r_set(c):
        live.can_edit(c.user)
        import unl
        ctl = get_ctl()
        lab, lab_id = lab_ctx(c)
        try:
            nid = int(c.body.get("node"))
        except (TypeError, ValueError):
            raise core.Fail(400, "node is required")
        node = unl.view(lab.tree)["nodes"].get(nid)
        if not node:
            raise core.Fail(404, f"no node {nid}")
        if starting(lab_id, nid):                                  # audit M-49: pinned elsewhere while its start goes on, it ran on
            raise core.Fail(409, f"{node.get('name') or nid} is starting: choose its machine once it runs or after a stop")   # one
        running = ctl.is_running_remote(lab_id, nid)                # machine, pinned to another
        lookup = lambda mid: (lambda m: vars(m) if m else None)(ctl.store.get(mid))
        host = host_agent(ctl.store.all())
        want = runtime_for(str(c.body.get("member") or MASTER), host, node.get("type"))       # a machine was picked; the runtime is ours to choose
        refuse(ctl, lab, lab_id, nid, want)
        try:
            member = assign(ctl.placement, lab_id, nid, want, node.get("type"), running, lookup, pin_dev(lab, lab_id, nid), checked=True)
        except PlacementError as e:
            raise core.Fail(e.code, e.msg)
        # a stopped device pinned elsewhere starts there from its last copy: decided at its start (cluster.seed_elsewhere)
        live.announce_placement(lab, {nid: None}, c.user["username"])     # the pin (or its removal) shows on every open canvas
        return {"node": nid, "member": shown(member, host)}

    def r_move(c):
        """A device that is on a machine that does not answer starts somewhere else: pin it to the chosen machine (or to
        none = automatic), forget its entry on the dead one. The caller starts it afterwards with the normal start."""
        live.can_edit(c.user)
        import unl
        ctl = get_ctl()
        lab, lab_id = lab_ctx(c)
        try:
            nid = int(c.body.get("node"))
        except (TypeError, ValueError):
            raise core.Fail(400, "node is required")
        node = unl.view(lab.tree)["nodes"].get(nid)
        if not node:
            raise core.Fail(404, f"no node {nid}")
        cur = ctl.placement.member_of(lab_id, nid)
        running = ctl.is_running_remote(lab_id, nid)
        if running and (cur == MASTER or not ctl._unusable(ctl.store.get(cur), False)):
            return start_move(c, ctl, lab, lab_id, nid, str(c.body.get("member") or ""), str(c.body.get("kind") or ""))
        if cur == MASTER or not ctl._unusable(ctl.store.get(cur), False):
            raise core.Fail(409, "that device's machine is answering: stop the device and choose another machine in its popup")
        wait = stops_in(ctl.store.get(cur))
        if wait > 0 and not c.body.get("now"):         # audit M-28 (owner 12-04): said first, with the choice to move now
            m = ctl.store.get(cur)
            at = ctl.sync.as_of(lab_id, nid, disks_only=node.get("type") == "qemu")
            copy = (f"from its copy synced at {time.strftime('%H:%M', time.localtime(at))}" if at is not None
                    else "fresh: no copy of it reached this server")
            name = m.name if m else cur
            stays = ("until its agent is started again and stops them" if wait == float("inf") else
                     f"until it stops them itself (in about {max(1, round(wait / 60))} min)")
            return {"node": nid, "needs_now": True, "wait_s": None if wait == float("inf") else int(wait),
                    "message": f"{name} is not answering, and its devices keep running there {stays}. "
                               f"Move now: it starts {copy}; what it changed since stays on {name}, "
                               f"and its copy there is stopped when {name} is back."}
        lookup = lambda mid: (lambda m: vars(m) if m else None)(ctl.store.get(mid))
        want = runtime_for(str(c.body.get("member") or AUTO), host_agent(ctl.store.all()), node.get("type"))     # a machine was picked, not a runtime
        refuse(ctl, lab, lab_id, nid, want)
        was = ctl._name(cur)
        try:                                              # it leaves the dead machine first: cut between the two, it is still
            member = assign(ctl.placement, lab_id, nid, want, node.get("type"), False, lookup, pin_dev(lab, lab_id, nid), checked=True,
                            before=lambda: ctl.release(lab_id, nid, cur))      # placed there and a second Move does it all
        except PlacementError as e:                                            # (the other way round, that one was refused:
            raise core.Fail(e.code, e.msg)                                     # its new machine answers; readers 12-15, K2)
        ctl.placement.drop_auto(lab_id, [nid])
        live.announce_placement(lab, {nid: None}, c.user["username"])
        kind = node.get("type")                           # the lab file's type: the device left the dead member's desired state above
        at = seed_follows(ctl, lab_id, nid, kind)                      # a VM: its disks only, never data.tar; an IOL device, a
        import clusterspec
        keeps = kind in clusterspec.SAVES                              # container, a Dynamips router, a VPCS: what it saved (data.tar)
        what = "Its disk" if kind == "qemu" else "What it saved"
        name = node.get("name") or nid
        fresh = keeps and at is None                      # with a copy, the next start uses it (seed_follows marked it above)
        msg = f"{name} left {was}." + (f" {what} stayed on {was} and was never copied here, so it starts fresh." if fresh else
                                       f" It will start from the copy synced at {time.strftime('%H:%M', time.localtime(at))}." if at is not None else "")
        return {"node": nid, "member": member, "fresh": fresh, "message": msg}

    def r_away(c):
        """Every device that a machine which does not answer held starts on another one (look list 24): the Move of each
        (r_move, with its refusals), then its lab's start, as the person each belongs to. Asked first, always, with the age of
        the copies they start from. What could not go is named with why; a start refused later is said in its own lab."""
        core.need_admin(c.user)
        ctl = get_ctl()
        mid = str(c.body.get("id") or "")
        m = ctl.store.get(mid)
        if m is None:
            raise core.Fail(404, "no such machine")
        if not ctl._unusable(m, False):
            raise core.Fail(409, f"{m.name} answers: move its devices one by one, each from its own lab")
        held = ctl.held_by(mid)
        if held and not c.body.get("now"):
            return {"needs_now": True, "message": " ".join(filter(None, [
                f"{m.name} is not answering" + (" and may still run them. What they changed since their last copy stays there, "
                                                f"and they stop there when {m.name} is back." if stops_in(m, now=ctl.now) > 0 else "."),
                copies_said(ctl, held)]))}
        import types, enginev1
        labs, fresh, failed, started = {}, [], [], 0
        for e in held:
            labs.setdefault(e["lab"], []).append(e)
        for lab_id, devs in labs.items():            # lab by lab, moved then started: a service stopped half-way leaves at most one
            groups = {}
            for e in devs:
                nid, name = e["node"], e["name"]
                try:
                    rel, t = core.lab_paths({lab_id}).get(lab_id), core.tenant_of(lab_id, nid)
                    if not rel or t is None:
                        failed.append({"name": name, "why": "its lab no longer exists" if not rel else "its owner is not known: start it from its lab"})
                        continue
                    by = str((enginev1.WANTED.get(lab_id).get(nid) or {}).get("by") or "")
                    user = {"username": by or "twinax", "tenant": t, "lab": rel, "role": "admin"}
                    r = r_move(types.SimpleNamespace(user=user, cookie=None, body={"node": nid, "member": AUTO, "now": True}))
                except core.Fail as x:
                    failed.append({"name": name, "why": x.msg})
                    continue
                except Exception:                    # a damaged lab file, a full disk: the others still go
                    log.exception("device %s of lab %s was not moved off %s", nid, lab_id, m.name)
                    failed.append({"name": name, "why": "its lab could not be read or written (Logs has the reason): move it from its lab"})
                    continue
                if r.get("fresh"):
                    fresh.append(name)
                groups.setdefault((by, t), []).append((nid, name))
            for (by, t), gone in groups.items():
                try:
                    live.start_wanted(lab_id, [n for n, _ in gone], by, t)
                    started += len(gone)
                except Exception as x:                    # they left the machine: a Start from the lab does the rest
                    log.warning("devices of lab %s moved off %s were not started: %s", lab_id, m.name, x)
                    failed += [{"name": n, "why": f"{getattr(x, 'msg', x)}: start it from its lab"} for _, n in gone]
        return {"started": started, "fresh": fresh, "failed": failed}

    def copies_said(ctl, held):
        """What those devices would start from: the age of the oldest copy here, and who has none (it starts as new)."""
        import clusterspec
        keeps = [e for e in held if ctl._kind(e["lab"], e["node"]) in clusterspec.SAVES]
        at = {(e["lab"], e["node"]): ctl._as_of(e["lab"], e["node"]) for e in keeps}
        have, none = [t for t in at.values() if t is not None], [e["name"] for e in keeps if at[e["lab"], e["node"]] is None]
        when = lambda t: time.strftime("%H:%M" if time.time() - t < 43200 else "%Y-%m-%d %H:%M", time.localtime(t))
        return " ".join(filter(None, [
            have and f"They start from the copies on this server{', the oldest' if len(have) > 1 else ''} from {when(min(have))}.",
            none and f"No copy here, so {'it starts' if len(none) == 1 else 'they start'} as new: {', '.join(none[:8])}{f' and {len(none) - 8} more' if len(none) > 8 else ''}."]))

    core.EXTRA_ROUTES[("POST", "/manage/cluster/away")] = r_away
    core.EXTRA_ROUTES[("GET", "/lab/placement")] = r_get
    core.EXTRA_ROUTES[("GET", "/lab/placement/members")] = r_members
    core.EXTRA_ROUTES[("POST", "/lab/placement")] = r_set
    core.EXTRA_ROUTES[("POST", "/lab/placement/move")] = r_move
    core.EXTRA_ROUTES[("GET", "/lab/placement/move_plan")] = r_plan
    core.EXTRA_ROUTES[("POST", "/lab/placement/move/cancel")] = r_cancel

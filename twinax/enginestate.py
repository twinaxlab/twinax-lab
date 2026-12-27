"""States of the engine's objects, derived from facts (engine spec, section 7). Pure: no I/O except the small `Since` store.

A node is in exactly one of six states. Nothing here waits or times: `ready` exists only when the device's own console
said so in its current boot (step 5c gives that fact), and a device whose type has no readiness pattern stays `started`
with readiness `unknown` for as long as it runs.
"""
import contextlib, json, logging, os, tempfile, threading

STATES = ("never_built", "stopped", "queued", "started", "ready", "unreachable")
RUNNING = ("started", "ready")
REASONS = {"crashed": "stopped on its own", "silent": "its machine went silent", "shutdown": "the server was shut down"}


def node_state(f):
    """f = {machine_ok, machine_why?, running, ready, has_pattern, pending ("start"|"stop"|None), has_disk, died?}
    -> {"name", "readiness": "unknown"|"pending"|"ready", "reason"?}"""
    if not f.get("machine_ok", True):                       # distinct from stopped: nobody knows what it is doing
        return {"name": "unreachable", "readiness": "unknown", "reason": f.get("machine_why") or "its machine does not answer"}
    if f.get("running"):
        if f.get("ready"):
            return {"name": "ready", "readiness": "ready"}
        return {"name": "started", "readiness": "pending" if f.get("has_pattern") else "unknown"}
    if f.get("pending") == "start":
        return {"name": "queued", "readiness": "unknown"}
    if not f.get("has_disk"):
        return {"name": "never_built", "readiness": "unknown"}
    out = {"name": "stopped", "readiness": "unknown"}
    if f.get("died"):
        out["reason"] = REASONS.get(f["died"], str(f["died"]))
    return out


def kept_failure(kept):
    """A device stopped with a reason (a failed start, a crash, out of memory) stays failed until its next start, stop, wipe
    or delete (F16): the reason is kept with the state, so every poll and a page reload still show it. Only the REASONS
    words were kept before; a failed start was forgotten at the next poll and the device read as an ordinary stopped one."""
    return bool(kept.get("reason")) and kept.get("state") == "stopped"


def link_state(f):
    """f = {stopped, disconnected} -> "up" | "stopped" | "disconnected" (what the link is set to; whether traffic can flow
    right now also needs both devices running, which the link object says separately as `live`)."""
    d = f.get("disconnected")
    if any(d.values()) if isinstance(d, dict) else d:            # per end ({"a", "b"}) since step 6
        return "disconnected"
    return "stopped" if f.get("stopped") else "up"


def agrees(node):
    """A node's reported state equals what is wanted of it. An unreachable node has no reported state: nothing more can
    happen to it until its machine is back, so it does not hold `settled` back (it shows as unreachable instead)."""
    name, wanted = (node.get("state") or {}).get("name"), node.get("wanted")
    if name == "unreachable" or wanted is None:
        return True
    return (name in RUNNING) == (wanted == "running") and name != "queued"


def settled(nodes, links=(), pending=()):
    """No verb is pending anywhere and every node and link is what it is wanted to be."""
    return not pending and all(agrees(n) for n in nodes) and not any(l.get("pending") for l in links)


def lab_ready(nodes, settled_now, failed=()):
    """A lab is ready when it is settled and every device that runs has said so on its console: one still `pending`
    holds it back; a type that has no readiness line (`unknown`) counts once it runs (it can never say more). What a
    script waits for after Start, instead of a sleep. `failed`: the devices whose start failed: never a ready lab."""
    return bool(settled_now) and not failed and not any((n.get("state") or {}).get("readiness") == "pending" for n in nodes)


def from_legacy(state, action=None):
    """The state a socket event of the live engine means, as (name, why it stopped) or None when the event changes no state
    (a stop that has only been asked, a stop that failed). The old words stay on the event for readers not moved yet."""
    if state in ("starting", "reloading"):
        return "queued", None
    if state == "running":
        return "started", None
    if state == "ready":
        return "ready", None                            # its own console said so in this boot (step 5c)
    if state == "unavailable":
        return "unreachable", None
    if state == "stopped":
        if action == "crashed":
            return "stopped", "crashed"
        return ("never_built", None) if action == "wipe" else ("stopped", None)
    if state == "wiped":
        return "never_built", None
    if state == "failed" and action in ("start", "reload"):
        return "stopped", None                          # it did not start: stopped, with the sentence the event carries
    return None


def reason_rank(reason):
    """How specific a reason is: none 0, one of the generic REASONS words 1, a sentence about this stop 2."""
    return 0 if not reason else 1 if reason in REASONS.values() else 2


DEFAULT_FAILED = "its start failed"


class Since:
    """When each node entered its current state: {lab id: {node: {"state", "since", "reason"}}}, one small file per lab.
    `since` moves only when the state's name changes, so a restart of the service never resets a device's time-in-state."""
    def __init__(self, path):
        self.dir, self.lock, self.cache = path, threading.Lock(), {}
        self.unsaved = set()                    # the labs whose last change the disk did not take
        self.held = threading.local()

    @contextlib.contextmanager
    def batch(self):
        """This thread's changes in the block are written once at its end, one file per lab (Duet A-314: four disk syncs per
        device at the first opening of a big lab)."""
        if getattr(self.held, "labs", None) is not None:       # inside another one
            yield
            return
        self.held.labs = set()
        try:
            yield
        finally:
            labs, self.held.labs = self.held.labs, None
            with self.lock:
                for lab_id in labs:
                    if lab_id in self.cache:                   # not forgotten meanwhile
                        self._save(lab_id)

    def _file(self, lab_id):
        return os.path.join(self.dir, f"{lab_id}.json")

    def _load(self, lab_id):
        if lab_id not in self.cache:
            try:
                with open(self._file(lab_id), encoding="utf-8") as f:
                    d = json.load(f)
                self.cache[lab_id] = d if isinstance(d, dict) else {}
            except (OSError, ValueError):
                self.cache[lab_id] = {}
        return self.cache[lab_id]

    def _save(self, lab_id):
        if getattr(self.held, "labs", None) is not None:
            self.held.labs.add(lab_id)
            return
        tmp = None                              # a full disk never refuses the reading of a lab: kept in memory, written with the next change
        try:
            os.makedirs(self.dir, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".tmp-")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.cache[lab_id], f)
            os.replace(tmp, self._file(lab_id))
            self.unsaved.discard(lab_id)
        except OSError as e:
            if tmp:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
            if lab_id not in self.unsaved:
                logging.getLogger("engine").error("since when the devices of lab %s are in their state is kept in memory only: %s", lab_id, e)
            self.unsaved.add(lab_id)

    def update(self, lab_id, node, name, reason, now, announce=False, merge=False):
        """Record the node's state; -> (since, previous {"state", "since"} or None when it did not change).
        `announce` = this call is the event that tells the change. A read may have seen the new state a moment before its
        event: the state before is kept (`was`) until an announcing call has handed it out, so the event still carries it.
        `merge` (a poll, a crash notice, a failed verb): within the same state the reason only gets more specific
        (reason_rank), never lost; only a verb's own result (start, stop, wipe) sets it as it is (review 12-02, F16)."""
        with self.lock:
            d, k = self._load(lab_id), str(int(node))
            cur = d.get(k)
            if cur and cur.get("state") == name:
                prev, dirty = None, False
                if (cur.get("reason") or None) != (reason or None) and (not merge or reason_rank(reason) > reason_rank(cur.get("reason"))):
                    cur["reason"], dirty = reason, True
                if announce and cur.get("was"):
                    prev, dirty = cur.pop("was"), True
                if dirty:
                    self._save(lab_id)
                return cur["since"], prev
            prev = {"state": cur["state"], "since": cur["since"]} if cur else None
            # a start that failed, a Stop of a device that never ran: it has still not booted (Duet A-309)
            unbuilt = name in ("queued", "stopped", "unreachable") and (not cur or cur["state"] == "never_built" or cur.get("unbuilt"))
            d[k] = {"state": name, "since": now, "reason": reason, **({"was": prev} if prev and not announce else {}), **({"unbuilt": True} if unbuilt else {})}
            self._save(lab_id)
            return now, prev

    def get(self, lab_id, node):
        with self.lock:
            return {k: v for k, v in (self._load(lab_id).get(str(int(node))) or {}).items() if k != "was"}      # `was` is only for the next event

    def forget(self, lab_id, node=None):
        with self.lock:
            d = self._load(lab_id)
            if node is None:
                self.cache.pop(lab_id, None)
                try:
                    os.unlink(self._file(lab_id))
                except OSError:
                    pass
            elif d.pop(str(int(node)), None) is not None:
                self._save(lab_id)

"""The supervisor (engine spec, section 9): what runs is made to match what is wanted when nobody is there to ask.

A verb is carried out as it arrives (live.power records it in the wanted store and does the work). What no verb covers:

- the server coming back from a reboot: every device this server ran is gone, and nobody presses Start. The
  supervisor starts again exactly the devices that were wanted running, through the same start path a verb takes, four
  at a time as a lab start does. Devices on a member are not its business: each agent starts its own again from the
  list the master keeps for it;
- a restart of this service while verbs were being carried out (plan 5a, review focus 5): each verb it was carrying out
  is carried out to the end, from the wanted file, unless a later verb took its place. A start finds the device already
  running when it got that far (never a second copy: the start path skips a running device, an agent adopts its unit);
- a start asked while its machine did not answer (review focus 2): it stays asked and is carried out when the machine
  answers again, unless the user replaced it (a stop cancels it).

    S = Supervisor(wanted, state_dir, running, local, start, verb=, exists=, busy=)
    S.start_up(interrupted)   once at service start, before anything reads the lab state
    S.carry_out_waiting(on)   a machine answers again: on(lab, node) -> True for the devices it holds

It never restarts a device that crashed or was stopped behind twinax's back: those are wanted stopped as soon as they are
seen (live.remote_gone), so nothing here finds them wanted running (spec, question 7)."""
import json, logging, os, time

BOOT_ID = "/proc/sys/kernel/random/boot_id"
log = logging.getLogger("engine")
STARTS = ("start", "reload")


def boot_id(path=BOOT_ID):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


class Supervisor:
    def __init__(self, wanted, state_dir, running, local, start, boot=boot_id, verb=None, exists=None, busy=None):
        """wanted: wanted.Store. running(lab_id) -> node ids running now, anywhere. local(lab_id, node) -> True when the
        device is this server's own to start (its builder), False for one a member holds or a node that no longer exists.
        start(lab_id, nodes, by, tenant) -> starts them through the normal start path and returns at once.
        verb(verb, lab_id, nodes, by, tenant) -> any verb through its normal path (default: starts only).
        exists(lab_id, node) -> the node is still in its lab. busy(lab_id) -> nodes with a verb being carried out now."""
        self.wanted, self.dir, self.running, self.local, self.start, self.boot = wanted, state_dir, running, local, start, boot
        self.verb = verb or (lambda v, lab_id, nodes, by, tenant: start(lab_id, nodes, by, tenant))
        self.exists = exists or (lambda lab_id, node: True)
        self.busy = busy or (lambda lab_id: set())
        self.file = os.path.join(state_dir, "boot.json")

    def rebooted(self):
        """True when this machine was rebooted since the service last ran. The id is written down only once the replay
        could judge every lab (audit M-45: written first, a replay cut short by a slow boot was never done again). No
        recorded id (the first run of this code) is not a reboot: nothing is started on a guess."""
        now = self.boot()
        try:
            with open(self.file) as f:
                was = json.load(f).get("boot")
        except (OSError, ValueError, AttributeError):
            was = None
        if now and was is None:
            self._mark_boot(now)
        return bool(now and was and now != was)

    def _mark_boot(self, now=None):
        now = now or self.boot()
        if not now:
            return
        os.makedirs(self.dir, exist_ok=True)
        with open(self.file + ".tmp", "w") as f:
            json.dump({"boot": now, "at": time.time()}, f)
        os.replace(self.file + ".tmp", self.file)

    def plan(self, only=None):
        """{(lab id, tenant, by): {"nodes": [node], "by": user, "tenant": tenant}}: wanted running, not running, ours to
        start, one group per user who asked (as resume groups): `by` decides whose quota judges the start (live.quota_name),
        and one group per lab gave every device the first one's user (fixes5 review, item 4)."""
        todo = {}
        self.unjudged = set()
        for lab_id in self.wanted.labs():
            if only is not None and lab_id not in only:
                continue
            want = self.wanted.get(lab_id)
            try:
                up = set(self.running(lab_id))
            except Exception:
                self.unjudged.add(lab_id)                        # cannot tell what runs there: nothing is started on a guess,
                hook = getattr(self, "on_unjudged", None)        # it is asked again later (replay_rest); said at once, so no
                if hook:                                         # read in between takes it as stopped (review 6 r3, item 3)
                    hook(lab_id)
                continue
            for node, w in sorted(want.items()):
                if not w.get("run") or node in up or w.get("tenant") is None:
                    continue
                try:
                    if not self.local(lab_id, node):
                        continue
                except Exception:
                    continue
                by = w.get("by") or ""
                todo.setdefault((lab_id, w["tenant"], by), {"nodes": [], "by": by, "tenant": w["tenant"]})["nodes"].append(node)
        return todo

    def _carry(self, verb, lab_id, nodes, by, tenant, why):
        """Mark the nodes in flight again (a read must not take "not done yet" for a wish), then hand the verb on."""
        for node in nodes:
            self.wanted.set(lab_id, node, verb in STARTS, verb, by, tenant=tenant)
        log.info("%s: %s of %s in lab %s (asked by %s)", why, verb, ", ".join(f"node {n}" for n in nodes), lab_id[:8], by or "nobody known")
        try:
            self.verb(verb, lab_id, nodes, by, tenant)
        except Exception:
            log.exception("%s: %s in lab %s could not be handed on", why, verb, lab_id[:8])
            for node in nodes:
                w = self.wanted.get(lab_id).get(node) or {}
                self.wanted.done(lab_id, node, w.get("intent"))

    def replay(self):
        """After a reboot: start again what was wanted running. -> the plan that was carried out ({} = nothing to do)."""
        if not self.rebooted():
            return {}
        todo = self._replay()
        if not self.unjudged:
            self._mark_boot()
        return todo

    def _replay(self, only=None):
        todo = self.plan(only)
        for (lab_id, _, _), t in sorted(todo.items(), key=lambda kv: (kv[0][0], str(kv[0][1]), kv[0][2])):
            self._carry("start", lab_id, t["nodes"], t["by"], t["tenant"], "after the reboot")
        return todo

    def start_up(self, interrupted=None):
        """Once at service start. -> {"replayed": plan, "resumed": [(verb, lab, node)]}."""
        rebooted = self.rebooted()
        replayed = self._replay() if rebooted else {}
        if rebooted and not getattr(self, "unjudged", None):
            self._mark_boot()
        done = {(lab, n) for (lab, _, _), t in replayed.items() for n in t["nodes"]}
        return {"replayed": replayed, "resumed": self.resume(interrupted or {}, skip=done)}

    def replay_rest(self):
        """The labs the replay after a reboot could not judge yet (what runs there could not be read): asked again; the
        boot is marked done once every lab was judged. -> the plan carried out now."""
        rest = set(getattr(self, "unjudged", None) or ())
        if not rest:
            return {}
        todo = self._replay(only=rest)
        if not self.unjudged:
            self._mark_boot()
        return todo

    def resume(self, interrupted, skip=()):
        """The verbs a restart of the service interrupted ({lab: {node: entry}} as wanted.Store.interrupted gave them).
        Each is carried out unless a later verb replaced it, its node is gone, or what it asked is already true."""
        groups = {}
        for lab_id, nodes in sorted(interrupted.items()):
            now = self.wanted.get(lab_id)
            try:
                up = set(self.running(lab_id))
            except Exception:
                up = None                                        # cannot tell what runs: a start is not made on a guess
            busy = self.busy(lab_id)
            for node, was in sorted(nodes.items()):
                cur, verb = now.get(node) or {}, was.get("verb")
                if (lab_id, node) in skip or node in busy or cur.get("intent") != was.get("intent") or cur.get("tenant") is None:
                    continue
                try:
                    if not self.exists(lab_id, node):
                        continue
                    local = self.local(lab_id, node)
                except Exception:
                    continue
                if verb in STARTS:
                    if up is None or node in up:
                        continue                                 # it got that far before the restart
                    verb = "start"
                elif verb == "stop":
                    if local and (up is None or node not in up):
                        continue                                 # nothing of it runs here: done
                elif verb != "wipe":
                    continue
                groups.setdefault((lab_id, verb, cur["tenant"], cur.get("by") or ""), []).append(node)
        out = []
        for (lab_id, verb, tenant, by), nodes in sorted(groups.items()):
            self._carry(verb, lab_id, nodes, by, tenant, "after a restart of the service")
            out += [(verb, lab_id, n) for n in nodes]
        return out

    def carry_out_waiting(self, on):
        """A machine answers again: the starts asked while it was silent (still pending) are carried out now.
        -> {lab: [nodes]} handed on."""
        groups = {}
        for lab_id in self.wanted.labs():
            pend = [p for p in self.wanted.pending(lab_id) if p["verb"] in STARTS]
            if not pend:
                continue
            try:
                up = set(self.running(lab_id))
            except Exception:
                continue
            now, busy = self.wanted.get(lab_id), self.busy(lab_id)
            for p in pend:
                node, w = p["node"], now.get(p["node"]) or {}
                if node in up or node in busy or w.get("tenant") is None:
                    continue
                try:
                    if not on(lab_id, node) or not self.exists(lab_id, node):
                        continue
                except Exception:
                    continue
                groups.setdefault((lab_id, w["tenant"], w.get("by") or ""), []).append(node)
        out = {}
        for (lab_id, tenant, by), nodes in sorted(groups.items()):
            self._carry("start", lab_id, nodes, by, tenant, "its machine answers again")
            out.setdefault(lab_id, []).extend(nodes)
        return out

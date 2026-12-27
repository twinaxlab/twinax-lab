"""One-click re-apply of carried config. A quick move reads the device's running config on the source and types it into the target
(carry.py). When that typing fails the move still stands and the job says so ("notice"); the config that was read is kept HERE
(per lab + node) so the user's click on "Re-apply settings" types it again into the device where it now runs, with the same
checks (login, config mode, read back and compare) as the move itself. A few KB per device, also on disk (the cluster
folder, root only) so a server restart loses nothing; dropped when applied, when the device moves again, or after KEEP_S."""
import json, logging, os, threading, time

log = logging.getLogger("cluster")
KEEP_S = 6 * 3600
NOTICE = "Settings that were not saved could not be restored on the new machine."
_kept, _lock, _file = {}, threading.Lock(), [None]


def load(path):
    """Keep the configs in `path` (register() gives <cluster dir>/reapply.json) and read what a previous run kept."""
    _file[0] = path
    try:
        with open(path) as f:
            got = json.load(f)
        with _lock:
            _kept.update({(e["lab"], int(e["node"])): (e["cfg"], float(e["at"])) for e in got})
    except (OSError, ValueError, KeyError, TypeError):
        pass


def _save():
    if not _file[0]:
        return
    tmp = _file[0] + ".part"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump([{"lab": k[0], "node": k[1], "cfg": v[0], "at": v[1]} for k, v in _kept.items()], f)
        os.replace(tmp, _file[0])
    except OSError:
        log.exception("re-apply: could not save the kept settings")


def keep(lab, node, cfg, now=time.time):
    """Remember the config read from the source ({"running", "saved"}) for the device. Called by the mover when the carry failed."""
    with _lock:
        _kept[(lab, int(node))] = (cfg, now())
        _save()


def drop(lab, node):
    with _lock:
        if _kept.pop((lab, int(node)), None) is not None:
            _save()


def kept(lab, node, now=time.time):
    with _lock:
        hit = _kept.get((lab, int(node)))
        if hit and now() - hit[1] > KEEP_S:
            _kept.pop((lab, int(node)), None)
            _save()
            hit = None
    return hit[0] if hit else None


def run(mover, ops, lab, node, where, wait_ready=None):
    """Type the kept config into the device on `where`. Returns a sentence. Raises LookupError (nothing kept) or RuntimeError (sentence)."""
    cfg = kept(lab, node)
    if not cfg:
        raise LookupError("There is nothing to re-apply for this device.")
    j = {"state": "running"}
    if wait_ready:
        wait_ready()
    try:
        mover._carry_apply(j, ops, node, where, where, cfg)
    except Exception as e:                                     # Stop (one sentence) or anything the console raised
        log.warning("re-apply %s: %s %s", node, type(e).__name__, e)
        raise RuntimeError(str(e).replace(" The device stays where it was.", "") or "The settings could not be applied.")
    drop(lab, node)
    return "The settings were applied again."


def register(core, get_ctl):
    import live, placement
    load(os.path.join(get_ctl().dir, "reapply.json"))
    m = get_ctl().mover
    with _lock:
        left = [k for k, (_, at) in _kept.items() if time.time() - at <= KEEP_S]
    with m.lock:                                               # the jobs were in memory: without one no button shows (Duet B-115)
        for lab, node in left:
            where = get_ctl().placement.member_of(lab, node)
            m.jobs.setdefault((lab, node), {"id": f"kept-{node}", "lab": lab, "node": node, "from": where, "to": where, "kind": "quick",
                                            "state": "done", "phase": "", "pct": 100, "reason": "", "cancel": False, "at": m.now(), "notice": NOTICE})

    def route(c):
        live.can_edit(c.user)
        import engine, unl
        ctl = get_ctl()
        lab = engine.get(live.lab_file(c.user))
        lab_id = lab.tree.getroot().get("id")
        try:
            nid = int(c.body.get("node"))
        except (TypeError, ValueError):
            raise core.Fail(400, "node is required")
        if nid not in unl.view(lab.tree)["nodes"]:
            raise core.Fail(404, f"no node {nid}")
        if ctl.mover.busy(lab_id, nid):
            raise core.Fail(409, "This device is moving now.")
        ops = placement.LabOps(core, live, ctl, lab, lab_id, c.user, c.cookie)
        ops._node = nid
        where = ctl.placement.member_of(lab_id, nid)
        if not kept(lab_id, nid):
            raise core.Fail(404, "There is nothing to re-apply for this device.")
        j = ctl.mover.jobs.get((lab_id, nid))
        if j is not None and j.get("reapply") == "running":
            return {"node": nid, "state": "running"}

        def work():                                            # waiting for the device and typing take minutes: never inside
            try:                                               # the request (the click would time out); progress is on the job
                msg, state = run(ctl.mover, ops, lab_id, nid, where), "done"
            except (LookupError, RuntimeError) as e:
                msg, state = str(e), "failed"
            except Exception as e:
                log.exception("re-apply %s", nid)
                msg, state = f"something went wrong: {type(e).__name__}", "failed"
            if j is not None:
                j.update(reapply=state, reapply_msg=msg)
                if state == "done":
                    j.update(notice=msg, fixed=True)
        if j is not None:
            j.update(reapply="running", reapply_msg="")
        threading.Thread(target=work, daemon=True, name=f"reapply-{nid}").start()
        return {"node": nid, "state": "running"}

    core.EXTRA_ROUTES[("POST", "/lab/placement/reapply")] = route

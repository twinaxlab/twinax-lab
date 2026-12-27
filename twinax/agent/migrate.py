"""Live migration of one device between two members (plan 5), agent side. The master orchestrates through the desired state:
an entry of `migrations` says "you are the SOURCE / TARGET of device X" and the agent reports its progress back (`report()`).

    M = Migrator(workdir_of, certs_dir, link_ok)        # workdir_of(lab, node) -> the device's folder (its QMP socket is there)
    M.apply(entries, devices)                           # every pass: start a worker for a new entry, abort one that left the list
    M.report()                                          # [{id, role, state, pct, reason}] for POST /report

Target (its QEMU was started by the launcher with `-incoming defer`, an empty overlay on the same base image): TLS credentials
from the agent's own certificates, the overlay's block nodes exported over NBD (writable), then `migrate-incoming`. State `ready`.
Source: a mirror of every disk to those exports (`blockdev-mirror`, until the job is `ready`), then the RAM stream with
`pause-before-switchover`; at that point the mirrors are completed (the guest's disk is now the target's) and the migration
continues. State `switched` = the target runs the device; the source never resumes it (the master removes it here).
Abort at any step (user Cancel = the entry left the list, an error, the lease, the master gone for too long): the source cancels its
jobs and keeps running; the target kills its QEMU and drops its overlay. Python 3.10+ stdlib only; QMP and the clock are injected."""
import json, logging, os, shutil, threading, time

import sync as syncmod

log = logging.getLogger("twinax-agent")
QmpError = syncmod.QmpError
MASTER_GONE_S = 45.0            # the master silent this long: the migration is dropped (spec 5.13)
DOWNTIME_MS = 300
TLS_SERVER, TLS_CLIENT = "twinaxtls-s", "twinaxtls-c"
TLS_AUTHZ = "twinaxtls-a"       # the target takes the stream and the disks from the move's source alone, by its certificate's name
FILES = {"server": ("server-cert.pem", "server-key.pem"), "client": ("client-cert.pem", "client-key.pem")}


class Aborted(Exception):
    """The migration stopped (cancel, lease, master gone, or an error); the message is the one plain sentence the user sees."""


class Declined(Aborted):
    """This device cannot move live (its own state, not the two machines): refused before any copy started."""


def make_creds(src_dir, dest):
    """QEMU's credentials folder from the agent's certificates (ca.pem, cert.pem, key.pem): QEMU wants fixed file names.
    The same certificate is used both as a server and as a client; the peer is checked against the master's private CA."""
    os.makedirs(dest, mode=0o700, exist_ok=True)
    for src, names in (("ca.pem", ("ca-cert.pem",)), ("cert.pem", ("server-cert.pem", "client-cert.pem")), ("key.pem", ("server-key.pem", "client-key.pem"))):
        for n in names:
            tmp = os.path.join(dest, n + ".part")
            shutil.copyfile(os.path.join(src_dir, src), tmp)
            os.chmod(tmp, 0o600)
            os.replace(tmp, os.path.join(dest, n))
    return dest


WITHDRAWN_KEEP_S = 60.0       # a withdrawn migration's last row is reported this long (M-25)


class Job:
    def __init__(self, entry, now):
        self.e, self.id, self.role = entry, entry["id"], entry["role"]
        self.state, self.pct, self.reason = "starting", 0, ""
        self.t0, self.cancel = now, threading.Event()
        self.thread = None
        self.silent_since = None                                      # when the master stopped answering, as this move saw it

    def row(self):
        return {"id": self.id, "role": self.role, "state": self.state, "pct": self.pct, "reason": self.reason,
                **({"declined": True} if getattr(self, "declined", False) else {})}


class Migrator:
    def __init__(self, workdir_of, creds_src, master_ok=lambda: True, qmp=syncmod.Qmp, clock=time.monotonic, abort_target=None, threaded=True):
        self.workdir_of, self.creds_src, self.master_ok, self.qmp, self.clock = workdir_of, creds_src, master_ok, qmp, clock
        self.abort_target = abort_target or (lambda lab, node: None)     # the launcher: stop the unit and drop the overlay
        self.threaded, self.jobs, self.lock = threaded, {}, threading.Lock()

    # ---- called by the agent every pass
    def apply(self, entries, devices):
        """`entries` = the desired `migrations`, `devices` = the desired device entries (the disks of the device)."""
        want = {e["id"]: e for e in entries if isinstance(e, dict) and e.get("id") and e.get("role") in ("source", "target")}
        with self.lock:
            for mid, j in list(self.jobs.items()):
                if mid not in want and j.state not in ("switched", "done"):
                    j.cancel.set()                                   # the master withdrew it (Cancel, or it gave up)
                if mid not in want and getattr(j, "withdrawn", None) is None:
                    j.withdrawn = self.clock()
                # its last row stays a minute after it ended: a master that gave up reads whether it had already switched
                # (audit M-25: an abort right after the switch deleted the only running copy)
                if mid not in want and (j.thread is None or not j.thread.is_alive()) and self.clock() - j.withdrawn >= WITHDRAWN_KEEP_S:
                    del self.jobs[mid]
            for mid, e in want.items():
                if mid in self.jobs:
                    continue
                dev = next((d for d in devices if d["lab"] == e["lab"] and int(d["node"]) == int(e["node"])), None)
                j = self.jobs[mid] = Job(e, self.clock())
                if dev is None:
                    j.state, j.reason = "failed", "the device is not here"
                    continue
                run = self._source if e["role"] == "source" else self._target
                if self.threaded:
                    j.thread = threading.Thread(target=self._guard, args=(j, run, dev), daemon=True, name=f"migrate-{mid[:6]}")
                    j.thread.start()
                else:
                    self._guard(j, run, dev)

    def report(self):
        with self.lock:
            return [j.row() for j in self.jobs.values()]

    def busy(self, lab, node):
        with self.lock:
            # a withdrawn row is kept only to be read, but a "switched" one stays busy: its QEMU is the post-migrate one until
            # the master lets go of it (no disk copy of it meanwhile: review 6 round 2, item 11)
            return any(j.e["lab"] == lab and int(j.e["node"]) == int(node) and j.state not in ("failed", "done")
                       and (getattr(j, "withdrawn", None) is None or j.state == "switched") for j in self.jobs.values())

    # ---- plumbing
    def _guard(self, j, run, dev):
        q = None
        try:
            q = self._connect(j, dev)
            run(j, dev, q)
        except Aborted as err:
            j.declined = isinstance(err, Declined)
            self._fail(j, q, str(err))
        except QmpError as err:
            self._fail(j, q, f"the machine could not carry on: {err}")
        except Exception as err:                                      # never an unexplained crash of the worker
            log.exception("migration %s failed", j.id)
            self._fail(j, q, f"{type(err).__name__}: {err}")
        finally:
            if q is not None:
                q.close()

    def _connect(self, j, dev):
        """The device's QMP socket (the target's QEMU may still be coming up: wait for it, within the lease)."""
        sock = os.path.join(self.workdir_of(dev["lab"], dev["node"]), "qmp.sock")
        last = None
        while True:
            self._check(j)
            try:
                return self.qmp(sock)
            except QmpError as err:
                last = err
                if j.role == "source" or self.clock() - j.t0 > 120:
                    raise Aborted(f"cannot talk to the device: {last}")
                if not self.threaded:
                    raise Aborted(f"cannot talk to the device: {last}")
                time.sleep(1.0)

    def _check(self, j):
        """Abort when cancelled, out of lease, or the master is gone."""
        if j.cancel.is_set():
            raise Aborted("cancelled")
        if self.clock() - j.t0 > float(j.e.get("lease_s") or 900):
            raise Aborted("it took longer than allowed")
        if not self.master_ok():
            if j.silent_since is None:
                j.silent_since = self.clock()
            if self.clock() - j.silent_since > MASTER_GONE_S:
                raise Aborted("the server stopped answering")
        else:
            j.silent_since = None

    def _wait(self, j, q, accept, step=None, stoppable=True):
        """Block until `accept(event)` returns a value other than None; abort checks every second. Without `step` it may take
        the whole move's time (lease_s, _check): a copy of over 10 minutes was given up on (final audit A-02). Not
        `stoppable`: a cancel, the lease and a silent master no longer count, only QEMU's own answer (agy A-23)."""
        end = self.clock() + step if step else float("inf")
        while True:
            if stoppable:
                self._check(j)
            if self.clock() > end:
                raise Aborted("this step took too long")
            ev = q.next_event(1.0)
            if ev and ev.get("event"):
                got = accept(ev)
                if got is not None:
                    return got

    @staticmethod
    def _moved(j, q):
        """Is the device already on the target? The target's QEMU has left "inmigrate"; the source's says "postmigrate"."""
        try:
            st = (q.cmd("query-status") or {}).get("status") if q is not None else None
        except Exception:
            st = None
        return bool(st) and (st == "postmigrate") == (j.role == "source") and st != "inmigrate"

    def _fail(self, j, q, why):
        if self._moved(j, q):                                          # whatever failed, it did after the switch: the one running
            log.warning("migration %s (%s): %s, but the device had already moved", j.id, j.role, why)    # copy is never deleted, nor
            j.pct, j.state = 100, "switched" if j.role == "source" else "done"                 # started twice (Duet A-602)
            return
        log.warning("migration %s (%s) failed: %s", j.id, j.role, why)
        j.state, j.reason = "failed", why[:300]
        if j.role == "source" and q is not None:
            for name, args in (("migrate_cancel", {}),):
                try:
                    q.cmd(name, args)
                except Exception:
                    pass
            if self._moved(j, q):                                     # it went through before the cancel did: never run twice
                j.pct, j.state, j.reason = 100, "switched", ""
                return
            for job in self._jobs_of(j):
                self._quiet(q, "block-job-cancel", {"device": job, "force": True})
                self._quiet(q, "job-dismiss", {"id": job})
            for n in self._nodes_of(j):
                self._quiet(q, "blockdev-del", {"node-name": n})
            self._quiet(q, "migrate-set-parameters", {"tls-creds": ""})
            self._quiet(q, "object-del", {"id": TLS_CLIENT})
            self._quiet(q, "cont")                                    # paused at pre-switchover: it runs on, here, on its own disk
        elif j.role == "target":
            self.abort_target(j.e["lab"], j.e["node"])                # the target never keeps half a device

    @staticmethod
    def _quiet(q, name, args=None):
        """A clean-up step: it may already be gone (or never made); that is fine."""
        if q is None:
            return
        try:
            q.cmd(name, args or {})
        except Exception:
            pass

    @staticmethod
    def _why(q):
        """QEMU's own reason for a failed stream, on either side (the bare step name told nothing, lane proof 12-06)."""
        try:
            why = (q.cmd("query-migrate") or {}).get("error-desc") or ""
        except Exception:
            why = ""
        return f": {why}" if why else ""

    def _log_at(self, j):
        """The device's own log and where it ends now: what QEMU writes there after this is about this move."""
        path = os.path.join(self.workdir_of(j.e["lab"], j.e["node"]), "wrapper.txt")
        try:
            return path, os.path.getsize(path)
        except OSError:
            return path, None

    @staticmethod
    def _qemu_said(log):
        """The target QEMU's own error lines since `log` (a failed load goes to its log, not to query-migrate, and the log
        is deleted with the failed copy: the reason was lost, lane proof 12-07). It writes them as it exits, just after
        the failed event: looked at for up to 2 s."""
        path, at = log
        if at is None:
            return ""
        for _ in range(10):
            try:
                with open(path, "rb") as f:
                    f.seek(at)
                    new = f.read(16384).decode(errors="replace")
            except OSError:
                return ""
            said = [l.split(": ", 1)[-1].strip()[:300] for l in new.splitlines() if l.startswith("qemu-system")]
            if said:
                return "; ".join(said[-3:])
            time.sleep(0.2)
        return ""

    @staticmethod
    def _jobs_of(j):
        return [f"twinax-mig-{n}" for n in j.e.get("disks") or []]

    @staticmethod
    def _nodes_of(j):
        return [f"twinax-mt-{n}" for n in j.e.get("disks") or []]

    def _creds(self, j, q, endpoint):
        dest = os.path.join(os.path.dirname(self.workdir_of(j.e["lab"], j.e["node"])), f"tls-{j.id[:8]}")
        try:
            make_creds(self.creds_src, dest)
            q.cmd("object-add", {"qom-type": "tls-creds-x509", "id": TLS_SERVER if endpoint == "server" else TLS_CLIENT,
                                 "endpoint": endpoint, "dir": dest, "verify-peer": True})
        except BaseException:
            shutil.rmtree(dest, ignore_errors=True)                    # the agent's private key: no copy of it is left behind
            raise
        return dest

    # ---- the target
    def _target(self, j, dev, q):
        e = j.e
        j.state = "preparing"
        log = self._log_at(j)
        # an agent started again in the middle finds its QEMU further on: it has the device already, or it is receiving it. The
        # job begun anew failed on "migrate-incoming" and deleted the only running copy (final audit, Duet A-602)
        moved = self._moved(j, q)
        under_way = not moved and (q.cmd("query-migrate") or {}).get("status") in ("setup", "active", "device")
        creds = os.path.join(os.path.dirname(self.workdir_of(e["lab"], e["node"])), f"tls-{j.id[:8]}") if moved or under_way \
            else self._creds(j, q, "server")
        # any certificate of the cluster's CA was taken, a removed member's too (audit 12-13, E2-08): the master names the
        # source (a master from before it does not: the CA alone, as before)
        authz = {"tls-authz": TLS_AUTHZ} if e.get("src_cn") and (moved or under_way) else {}
        try:
            if moved:
                j.pct, j.state = 100, "done"
                return
            if under_way:
                return self._received(j, q, log)
            if e.get("src_cn"):
                q.cmd("object-add", {"qom-type": "authz-simple", "id": TLS_AUTHZ, "identity": f"CN={e['src_cn']}"})
                authz = {"tls-authz": TLS_AUTHZ}
            q.cmd("migrate-set-capabilities", {"capabilities": [{"capability": "events", "state": True}]})
            q.cmd("migrate-set-parameters", {"tls-creds": TLS_SERVER, **authz})
            q.cmd("nbd-server-start", {"addr": {"type": "inet", "data": {"host": e["bind"], "port": str(e["nbd_port"])}},   # SocketAddressLegacy: nested "data"
                                       "tls-creds": TLS_SERVER, **authz})
            for n in e.get("disks") or []:
                q.cmd("block-export-add", {"type": "nbd", "id": f"twinax-x-{n}", "node-name": n, "writable": True, "name": n})
            q.cmd("migrate-incoming", {"uri": f"tcp:{e['bind']}:{e['port']}"})
            self._received(j, q, log)
        finally:
            for n in e.get("disks") or []:                            # the export holds write access to the disk: a later move
                self._quiet(q, "block-export-del", {"id": f"twinax-x-{n}"})   # away from here could not inactivate it
            self._quiet(q, "nbd-server-stop")
            self._quiet(q, "migrate-set-parameters", {"tls-creds": "", **({"tls-authz": ""} if authz else {})})
            self._quiet(q, "object-del", {"id": TLS_SERVER})          # the same id is added again by the next move here
            if authz:
                self._quiet(q, "object-del", {"id": TLS_AUTHZ})
            shutil.rmtree(creds, ignore_errors=True)

    def _received(self, j, q, log):
        j.state = "ready"                                              # the master may start the source now
        st = self._wait(j, q, lambda ev: ev["data"]["status"] if ev["event"] == "MIGRATION" and ev["data"]["status"] in ("completed", "failed", "cancelled") else None)
        if st != "completed":
            said = self._qemu_said(log)
            raise Aborted("the machine did not receive the device" + (self._why(q) or (f": {said}" if said else "")))
        j.pct, j.state = 100, "done"

    # ---- the source
    def _stop_copies(self, q, disks):
        """A disk copy of the agent's sync still in flight on these disks is cancelled before the mirror: a Move never runs
        beside a backup job on the same disk (the copies have their own QMP socket since 12-11, so one can be under way
        here); the sync starts again on the QEMU the device lands on."""
        mine, jobs = {f"twinax-{n}" for n in disks}, set()
        for _ in range(50):
            jobs = {j.get("device") for j in q.cmd("query-block-jobs") or []} & mine
            if not jobs:
                return
            for job in jobs:
                try:
                    q.cmd("block-job-cancel", {"device": job, "force": True})
                except QmpError:
                    pass                                                # it ended meanwhile
            time.sleep(0.2)
        raise QmpError(f"the disk copy {', '.join(sorted(jobs))} did not stop for the move")

    def _holds_config_disk(self, e, q):
        try:
            with open(os.path.join(self.workdir_of(e["lab"], e["node"]), ".day0-done")) as f:
                disk = json.load(f).get("disk")
        except (OSError, ValueError, AttributeError):
            return False
        if not disk:
            return False
        named = os.path.basename(str(disk[0])) if isinstance(disk, list) and disk and disk[0] else None   # a family's own
        try:                                                                                              # (config.iso)
            blocks = q.cmd("query-block") or []
        except Exception:
            return True
        for b in blocks:
            ins = b.get("inserted") or {}
            if b.get("device") == "twinaxday0" or ins.get("node-name") == "twinaxday0" or "twinaxday0" in str(b.get("qdev") or ""):
                return True
            if named and os.path.basename(str(ins.get("file") or "")) == named:
                return True
        return False

    def _source(self, j, dev, q):
        e, disks = j.e, j.e.get("disks") or []
        if self._moved(j, q):                                          # switched before this agent was started again
            j.pct, j.state = 100, "switched"
            return
        # its config disk (step 7) is not carried by a live move yet: refused while the running QEMU holds it (it is given
        # at a first boot only). The record of a config disk given once refused every live move of the device for good
        # (second pass 12-08, P-15); a QEMU that cannot be asked is taken to hold it, as before
        if self._holds_config_disk(e, q):
            raise Declined(f"{dev.get('name') or 'this device'} runs with its config disk (its day-0 files): a live move "
                          f"does not carry it yet. Stop it, then Move it: its disk and config disk go with it")
        j.state = "copying disk"
        creds = self._creds(j, q, "client")
        try:
            self._stop_copies(q, disks)
            for n in disks:                                            # the target's exports are our mirror targets
                q.cmd("blockdev-add", {"driver": "nbd", "node-name": f"twinax-mt-{n}", "export": n, "tls-creds": TLS_CLIENT, "tls-hostname": e["peer_cn"],
                                       "server": {"type": "inet", "host": e["peer"], "port": str(e["nbd_port"])}})
                args = {"device": n, "target": f"twinax-mt-{n}", "sync": "top", "job-id": f"twinax-mig-{n}", "auto-dismiss": False}
                if e.get("bw"):
                    args["speed"] = int(e["bw"])
                q.cmd("blockdev-mirror", args)
            todo = {f"twinax-mig-{n}" for n in disks}
            ready = set()

            def ev_ready(ev):
                d = ev.get("data") or {}
                if ev["event"] == "BLOCK_JOB_READY" and d.get("device") in todo:
                    ready.add(d["device"])
                    return True if ready >= todo else None
                if ev["event"] == "BLOCK_JOB_COMPLETED" and d.get("device") in todo and d.get("error"):
                    raise Aborted(f"copying the disk failed: {d['error']}")
                return None
            if todo:
                self._wait(j, q, ev_ready)
            j.state, j.pct = "copying memory", 10
            q.cmd("migrate-set-capabilities", {"capabilities": [{"capability": "events", "state": True}, {"capability": "pause-before-switchover", "state": True}]})
            params = {"downtime-limit": DOWNTIME_MS, "tls-creds": TLS_CLIENT, "tls-hostname": e["peer_cn"]}
            if e.get("bw"):
                params["max-bandwidth"] = int(e["bw"])
            q.cmd("migrate-set-parameters", params)
            q.cmd("migrate", {"uri": f"tcp:{e['peer']}:{e['port']}"})

            def ev_mig(ev):
                if ev["event"] != "MIGRATION":
                    return None
                st = ev["data"]["status"]
                if st in ("pre-switchover", "failed", "cancelled"):
                    return st
                return None
            st = self._wait(j, q, ev_mig)
            if st != "pre-switchover":
                raise Aborted("the memory copy failed" + self._why(q))
            self._check(j)                                             # last chance to abort: after the next line the target owns the disk
            j.state, j.pct = "switching over", 90
            for n in disks:                                            # cancel a READY mirror = it finishes with the target in sync and the
                q.cmd("block-job-cancel", {"device": f"twinax-mig-{n}"})   # source keeps its own disk (no pivot): a failed switch can resume here
            if todo:
                done = set()

                def ev_done(ev):
                    d = ev.get("data") or {}
                    if ev["event"] == "BLOCK_JOB_COMPLETED" and d.get("device") in todo:
                        if d.get("error"):
                            raise Aborted(f"switching the disk failed: {d['error']}")
                        done.add(d["device"])
                        return True if done >= todo else None
                    return None
                self._wait(j, q, ev_done, 60.0)
                for n in disks:                                        # let go of the target's export before it takes the disk over
                    self._quiet(q, "job-dismiss", {"id": f"twinax-mig-{n}"})
                    self._quiet(q, "blockdev-del", {"node-name": f"twinax-mt-{n}"})
            q.cmd("migrate-continue", {"state": "pre-switchover"})
            st = self._wait(j, q, lambda ev: ev["data"]["status"] if ev["event"] == "MIGRATION" and ev["data"]["status"] in ("completed", "failed", "cancelled") else None,
                            120.0, stoppable=False)                    # handed over: a cancel now would run it on both machines
            if st != "completed":
                raise Aborted("the final switch failed")
            j.pct, j.state = 100, "switched"
        finally:
            shutil.rmtree(creds, ignore_errors=True)

"""Disk sync of the devices this satellite runs (plan 4): keeps a fresh copy of every overlay on the master.

    S = Syncer(devices, upload)        # devices() -> [{lab, node, sock, disks: [(file, node name)]}], upload(query, path, deadline) -> reply
    S.tick()                           # one pass (the agent calls it every POLL_S in its own thread): syncs what is due
    S.final(lab8, node)                # one last bounded cycle before the device's unit is stopped

Per disk, over the QEMU's QMP socket: a dirty bitmap `twinax-sync` is added, then `blockdev-backup sync=top` copies the clusters the
overlay holds into a qcow2 (the first, full copy). Later cycles use `sync=incremental` and copy only what changed (the job clears
the bitmap when it succeeds; the file is kept until the master acknowledged it, so a failed upload is re-sent, never lost). The master
answers {ok} or {ok: false}: the latter (a gap, a new session) restarts with a full copy. Everything is a `.part` file under
<workdir>/sync/. Python 3.10+ stdlib only; QEMU, sockets and the clock are injected in tests."""
import json, logging, os, re, secrets, shutil, socket, subprocess, threading, time
import twinaxqemu
import qcow2

log = logging.getLogger("twinax-agent")
INTERVAL_S = 300.0            # a changed disk is synced at least this often
SETTLE_S, SMALL_BYTES = 15.0, 4 << 20     # a small change (a saved config) goes out 15 s after the guest stopped writing
MIN_GAP_S = 20.0              # never two cycles of one disk closer than this
RETRY_S = 30.0                # after a failed cycle
ROOM_KEEP = 256 << 20         # a background copy leaves at least this much of the disk free
POLL_S = 5.0
KNOWN_S = 120.0               # a device missing from the desired list this long ends its session
GRACE_S = 5.0                 # a graceful guest's time to shut itself down before its last copy (launcher.GRACE_S, T6)
STOP_BUDGET_S = 20.0          # the last cycles of one stop (all its devices together) take at most this long
STOP_TOTAL_S = 27.0           # and the files' copies after the units end: the master confirms a stop within 30 s
STOP_FLOOR_S = 4.0            # a device's share of a stop's budget is never less (slowest of 541 measured: 3.4 s, stop-floor-summary)
LATE_S = 1800.0               # a last copy that did not reach the server in the stop's time is tried this long after it
JOB_SPEED = 40 << 20          # bytes/s the backup job may read from the guest's disk (keeps the guest's own I/O first)
JOB_WAIT_S = 3600.0
BITMAP = "twinax-sync"


class QmpError(Exception):
    pass


def refused(e):
    """Did the server say no (another machine holds the device, it is wiped), so that asking again is of no use?"""
    return str(e)[:4] in ("400 ", "403 ", "410 ")


class Qmp:
    """A QMP client on QEMU's unix socket: one command at a time, events kept (a block job's end arrives as one)."""

    def __init__(self, path, timeout=10.0):
        self.s, self.buf, self.events = socket.socket(socket.AF_UNIX), b"", []
        try:
            self.s.settimeout(timeout)
            self.s.connect(path)
            self._line(time.monotonic() + timeout)            # the greeting
            self.cmd("qmp_capabilities")
        except (OSError, QmpError) as e:
            self.close()
            raise QmpError(f"cannot talk to QEMU: {e}")

    def _line(self, deadline):
        while b"\n" not in self.buf:
            left = deadline - time.monotonic()
            if left <= 0:
                raise QmpError("QEMU did not answer in time")
            self.s.settimeout(min(left, 5.0))
            try:
                d = self.s.recv(65536)
            except socket.timeout:
                continue
            except OSError as e:
                raise QmpError(str(e))
            if not d:
                raise QmpError("QEMU closed the QMP socket")
            self.buf += d
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def cmd(self, name, args=None, timeout=10.0):
        self.s.sendall((json.dumps({"execute": name, "arguments": args or {}}) + "\n").encode())
        deadline = time.monotonic() + timeout
        while True:
            r = self._line(deadline)
            if "return" in r:
                return r["return"]
            if "error" in r:
                raise QmpError(f"{name}: {r['error'].get('desc')}")
            self.events.append(r)

    def next_event(self, timeout):
        """The next event (kept ones first), or None when none arrives within `timeout` seconds (a migration waits on these)."""
        if self.events:
            return self.events.pop(0)
        try:
            return self._line(time.monotonic() + timeout)
        except QmpError as e:
            if "in time" in str(e):
                return None
            raise

    def wait_job(self, job, timeout):
        """Block until block job `job` ends. QmpError on its failure or on the deadline (the job is then cancelled)."""
        deadline = time.monotonic() + timeout
        while True:
            for ev in list(self.events):
                if ev.get("event") == "BLOCK_JOB_COMPLETED" and (ev.get("data") or {}).get("device") == job:
                    self.events.remove(ev)
                    if ev["data"].get("error"):
                        raise QmpError(f"backup job failed: {ev['data']['error']}")
                    return
                if ev.get("event") == "BLOCK_JOB_CANCELLED" and (ev.get("data") or {}).get("device") == job:
                    self.events.remove(ev)                   # a Move cancels a copy in flight before its mirror
                    raise QmpError("backup job cancelled")
            try:
                self.events.append(self._line(deadline))
            except QmpError:
                try:
                    self.cmd("block-job-cancel", {"device": job, "force": True})
                except QmpError:
                    pass
                raise

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass


def _qemu_img(cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


REFUSED = "refused"                                      # _disk at a stop: the master wants the whole disk
UNIX_MAX = 107                                           # a unix socket's path, without its closing NUL


def copy_socket(sock):
    """The second QMP socket of a QEMU, for the disk copies only; None when its path is too long to bind. QEMU serves one
    client per QMP socket and a copy holds its connection for its whole backup job (minutes for a first full copy): with
    its own socket, a stop's pause, qstop and the launcher's questions never wait behind it (12-11, lab d: 5 stops were
    not confirmed in 30 s while the lab's first full copies ran)."""
    d, b = os.path.split(sock)
    p = os.path.join(d, "copy-" + b)
    return p if len(p.encode()) <= UNIX_MAX else None


def copy_qmp_args(sock):
    """QEMU's arguments for that socket ([] when its path is too long: the copies then use the device's own socket)."""
    c = copy_socket(sock)
    return ["-qmp", f"unix:{c},server=on,wait=off"] if c else []


class Syncer:
    def __init__(self, devices, upload, qmp=Qmp, run=_qemu_img, clock=time.monotonic, wall=time.time):
        self.devices, self.upload, self.qmp, self.run, self.clock, self.wall = devices, upload, qmp, run, clock, wall
        self.free = lambda d: shutil.disk_usage(d).free
        self.native_disk = run is _qemu_img   # the copy's file is made here (qcow2.py); a test's stand-in sees qemu-img
        self.st = {}                    # (lab, node, disk file) -> session: {gen, seq, pending, last_at, count, changed_at, retry_at, reset}
        self.known = {}                 # (lab, node) -> {dev, seen}: devices seen lately, so the last cycle before a stop still finds its sockets
        self.locks, self.guard = {}, threading.Lock()
        self.req = {}                   # (lab8, node) -> (token, served): "copy now" asks from the master (warm move)
        self.stats = {}                 # (lab, node, disk) -> last cycle {kind, bytes, secs, at}, for `twinax-agent status` and the logs
        self.downs = set()              # (lab, node): asked to shut down by this stop's batch (ask_down), its grace already given
        self.late = {}                  # (lab, node) -> {dev, until, at}: stopped, its last copy is made and is sent again (Duet A-504)
        self.failed = {}                # (lab, node) -> why its last copy before a stop did not reach the master (audit M-04: told in
                                        # the heartbeat as data_failed, so a Move never starts it elsewhere from an older copy)

    def _lock(self, key):
        with self.guard:
            return self.locks.setdefault(key, threading.Lock())

    def _copier(self, sock, last=False):
        """A QMP client for a copy: on the QEMU's copy socket. The device's own socket only for a QEMU started before the copy
        socket existed (no file), or for the copy at a stop (its pause is done; the stop's deadline bounds the job). A copy
        socket that does not answer (a snapshot holds it as the copies' lock, or a loaded host) raises: tried again later,
        never a periodic copy holding the device's own socket for minutes (review 12-11)."""
        c = copy_socket(sock)
        if c and os.path.exists(c):
            try:
                return self.qmp(c, timeout=2.0)
            except QmpError as e:
                # refused: a file nobody listens on (a QEMU of an older agent after a rollback): as having none
                if not last and not isinstance(e.__context__, ConnectionRefusedError):
                    raise
                log.info("sync: its copy socket does not answer at its stop (%s): the device's own", e)
        return self.qmp(sock)

    @staticmethod
    def _sock(dev, disk):
        """The QMP socket of the QEMU that holds this disk: the device's own, or the one its tuple names (a disk of
        another part of a device of several VMs: one QEMU per part, audit 12-08 M42)."""
        return disk[2] if len(disk) > 2 else dev["sock"]

    def _socks(self, dev):
        return list(dict.fromkeys([dev["sock"]] + [self._sock(dev, d) for d in dev["disks"]]))

    @staticmethod
    def sweep(root):
        """A transfer a dead agent left half-way is never trusted: every <root>/labs/*/*/sync folder is emptied at start."""
        base = os.path.join(root, "labs")
        try:
            labs = os.listdir(base)
        except OSError:
            return
        for lab in labs:
            try:
                nodes = os.listdir(os.path.join(base, lab))
            except OSError:
                continue
            for n in nodes:
                shutil.rmtree(os.path.join(base, lab, n, "sync"), ignore_errors=True)

    # ---- passes
    def tick(self):
        """Sync every disk that is due. Never raises: one broken device must not stop the others."""
        try:
            devs = self.devices()
        except Exception:
            log.exception("sync: cannot list the devices")
            return
        now = self.clock()
        live = {(d["lab"], d["node"]) for d in devs}
        for d in devs:
            self.known[(d["lab"], d["node"])] = {"dev": d, "seen": now}
        # snapshots (list(...)): the stop and report threads change these dicts while this runs (review 12-14)
        for k in [k for k, v in list(self.known.items()) if k not in live and k not in self.late and now - v["seen"] > KNOWN_S]:
            busy = False                                     # gone for good: its session ends (a restarted QEMU starts with a full copy)
            for sk in [sk for sk in list(self.st) if (sk[0], sk[1]) == k]:
                lk = self._lock(sk)
                if not lk.acquire(blocking=False):           # a copy of it still going: ended at a later tick, never under it
                    busy = True
                    continue
                try:
                    self._end(sk)
                finally:
                    lk.release()
            if not busy:
                del self.known[k]
        for dev in devs:
            for disk in dev["disks"]:
                self._pass(dev, disk, False, None)
        for k in list(self.late):
            if k in live:                                    # it runs here again: its next stop decides
                self.late.pop(k, None)
            else:
                try:
                    self._late(k)
                except Exception:
                    log.exception("sync: the late copy of %s/%s", k[0][:8], k[1])
                    self.late.pop(k, None)

    def _late(self, k):
        """The copies a stop made and the server did not acknowledge in the stop's time, sent again (final audit, Duet A-504:
        the server had them seconds later, the member said "failed" for good, and every move was refused). Nothing is made
        here: its QEMU is gone, so only a stop whose every disk was copied comes here."""
        v, now = self.late.get(k), self.clock()
        if not v or now >= v["until"]:
            self.late.pop(k, None)
            return
        if now < v["at"]:
            return
        for disk in v["dev"]["disks"]:
            key = (*k, disk[0])
            with self._lock(key):
                s = self.st.get(key)
                p = s and s["pending"]
                if not p:
                    continue
                own = os.path.join(v["dev"].get("dir") or os.path.dirname(v["dev"]["sock"]), disk[0])
                own = os.path.splitext(own)[0] + ".qcow2"
                try:                                         # wiped, or put back from a save point since: that copy is not its state
                    gone = not os.path.exists(p["path"]) or os.path.exists(own) and os.path.getmtime(own) > p["wall"] + STOP_TOTAL_S
                except OSError:
                    gone = True
                if gone:
                    self.late.pop(k, None)
                    return
                try:
                    reply = self.upload({"lab": k[0], "node": k[1], "disk": disk[0], "gen": s["gen"], "seq": p["seq"], "kind": p["kind"]},
                                        p["path"], None)
                except Exception as e:
                    log.info("sync %s/%s %s: its last copy did not get through yet: %s", k[0][:8], k[1], disk[0], e)
                    self.failed[k] = f"the last copy of its disk {disk[0]} failed: {str(e)[:150]}"     # why now: a move decides by it
                    v["at"] = self.clock() + RETRY_S
                    if refused(e):
                        self.late.pop(k, None)
                    return
                if not reply.get("ok"):                      # the server wants another copy, and there is no QEMU to make it
                    self.late.pop(k, None)
                    return
                self._drop(p["path"])
                s["pending"], s["seq"] = None, p["seq"]
        self.late.pop(k, None)
        self.failed.pop(k, None)
        log.info("sync %s/%s: its last copy reached the server after the stop", k[0][:8], k[1])

    def _pool(self):
        pool = {k: v["dev"] for k, v in list(self.known.items())}   # the device already left the desired list when the stop is decided
        try:
            pool.update({(d["lab"], d["node"]): d for d in self.devices()})
        except Exception:
            pass
        return pool

    def ask_down(self, k8s, grace=GRACE_S):
        """A batch stop begins: every graceful guest of it is asked to shut down now, all at once, and waited for once (up to
        `grace`): N guests cost one grace, never N (review 12-11); each one's final() then only pauses it.
        -> the (lab8, node) of the batch that have a disk to copy (QEMU devices here), for the launcher's shares."""
        self.downs.clear()                                   # this batch's own: a device asked earlier and never copied is not
        want = {(str(a)[:8], int(b)) for a, b in k8s}
        pool = [(k, d) for k, d in self._pool().items() if (k[0][:8], k[1]) in want]
        devs = [(k, d) for k, d in pool if d.get("graceful")]
        asked = []
        for k, dev in devs:
            for sock in reversed(self._socks(dev)):
                try:
                    q = self.qmp(sock, timeout=2.0)
                except Exception:
                    continue                                     # its final() says what it can
                try:
                    q.cmd("set-action", {"shutdown": "pause"}, timeout=2.0)
                    q.cmd("system_powerdown", timeout=2.0)
                    asked.append(q)
                    self.downs.add(k)
                except Exception as e:
                    q.close()
                    log.info("sync %s/%s: not asked to shut down before its last copy: %s", k[0][:8], k[1], e)
        try:
            for _ in range(int(grace / 0.2) + 1 if asked else 0):   # counted, not timed: never longer than `grace`
                asked = [q for q in asked if not self._down(q) or q.close()]
                if not asked:
                    break
                time.sleep(0.2)
        finally:
            for q in asked:
                q.close()
        return {(k[0][:8], k[1]) for k, d in pool if d.get("disks")}

    def final(self, lab8, node, budget=STOP_BUDGET_S):
        """The device's unit is about to be stopped: one more cycle for every disk, bounded by `budget` seconds. With no time
        for it, the guest is not even paused: its own stop (qstop.py) gives a graceful one its whole grace, never cut short
        here (review 12-11)."""
        deadline = self.clock() + budget
        devs = [d for k, d in self._pool().items() if k[0][:8] == lab8 and k[1] == int(node)]
        for dev in devs:
            k = (dev["lab"], dev["node"])
            self.failed.pop(k, None)                                  # this stop's own copy decides
            self.late.pop(k, None)
            for disk in dev["disks"]:
                (self.st.get((*k, disk[0])) or {}).pop("ended", None)
            asked = k in self.downs
            self.downs.discard(k)
            grace = 0.0 if asked or not dev.get("graceful") else GRACE_S
            if deadline - self.clock() < grace + 0.5:
                self.failed[k] = "no time was left in this stop for its last copy"
                log.warning("sync of %s/%s: no last copy, no time was left in this stop", k[0][:8], k[1])
                continue
            self._pause(dev, grace, ask=not asked)                    # no write after the last copy (audit M-04): the unit stops next
            for disk in dev["disks"]:
                if self.clock() < deadline:
                    self._pass(dev, disk, True, deadline)
                else:
                    self.failed[k] = f"no time was left in this stop for the copy of its disk {disk[0]}"
            # each disk's last copy is at the server or made and waiting to be sent: it is sent again after the stop
            rows = [self.st.get((*k, d[0])) for d in dev["disks"]]
            if k in self.failed and rows and all(s and s.get("ended") for s in rows):
                self.late[k] = {"dev": dev, "until": self.clock() + LATE_S, "at": self.clock()}

    def _pause(self, dev, grace=GRACE_S, ask=True):
        """The guest's vCPUs stop (QMP `stop`) before its last copy: nothing it writes after the copy is lost. A guest whose
        type honours the power button is asked to shut down first, with QEMU told to pause instead of exiting when it
        does: it shuts down cleanly (engine spec T6), its disk is copied as it left it, and the unit's stop then ends the
        paused QEMU at once (qstop.py). A QEMU too old for that is paused as any other (review 6, item 6). Every part of
        a device of several VMs is asked at once and all share the one `grace`, the control part asked last (M42)."""
        qs = []
        for sock in reversed(self._socks(dev)):
            try:
                qs.append(self.qmp(sock, timeout=2.0))         # a QEMU that does not answer never takes the batch's budget
            except Exception as e:                               # no QMP (already ending): its copy below says what it can
                log.info("sync %s/%s: not paused before its last copy: %s", dev["lab"][:8], dev["node"], e)
        try:
            asked = []
            if dev.get("graceful") and ask:
                for q in qs:
                    try:
                        q.cmd("set-action", {"shutdown": "pause"}, timeout=2.0)
                        q.cmd("system_powerdown", timeout=2.0)
                        asked.append(q)
                    except Exception as e:
                        log.info("sync %s/%s: not asked to shut down before its last copy: %s", dev["lab"][:8], dev["node"], e)
                for _ in range(int(grace / 0.2) + 1):               # counted, not timed: never longer than `grace`
                    asked = [q for q in asked if not self._down(q)]
                    if not asked:
                        break
                    time.sleep(0.2)
            for q in qs:
                try:
                    q.cmd("stop", timeout=2.0)
                except Exception as e:
                    log.info("sync %s/%s: not paused before its last copy: %s", dev["lab"][:8], dev["node"], e)
        finally:
            for q in qs:
                q.close()

    @staticmethod
    def _down(q):
        try:
            return (q.cmd("query-status", timeout=2.0) or {}).get("status") in ("shutdown", "paused")
        except Exception:
            return True                                          # it answers no more: nothing to wait for

    def _pass(self, dev, disk, last, deadline):
        key = (dev["lab"], dev["node"], disk[0])
        lock = self._lock(key)
        # at a stop the copy of this disk in flight (a first full copy may take an hour) is waited for within the stop's budget
        # only, and the stop goes on (audit M-13); the periodic pass waits its turn
        if last and deadline is not None:
            # a periodic copy in flight is cut, asked again each round: one asked before its job began would start after it.
            # One still uploading has no job: it is waited for within this device's share (shortcut: no cut of an upload)
            got = lock.acquire(blocking=False)
            for _ in range(int(max(0.0, deadline - self.clock()) / 0.5) + 1 if not got else 0):   # counted, not timed
                self._cancel(dev, disk)
                got = lock.acquire(timeout=max(0.0, min(0.5, deadline - self.clock())))
                if got or self.clock() >= deadline:
                    break
        else:
            got = lock.acquire()
        if not got:
            self.failed[(dev["lab"], dev["node"])] = f"an earlier copy of its disk {disk[0]} was still going when it stopped"
            log.warning("sync of %s/%s %s: no copy at its stop, an earlier one was still going", dev["lab"][:8], dev["node"], disk[0])
            return
        try:
            # at a stop, once more while there is time: an older copy went first (M-04), or the master refused the
            # increment (it lost its copy): the whole disk now, never a failed stop for it (lanes 12-09, l6d_6)
            again = self._disk(dev, disk, key, last, deadline)
            for _ in range(2):
                if not (last and again and (deadline is None or self.clock() < deadline)):
                    break
                again = self._disk(dev, disk, key, last, deadline)
            if again == REFUSED:
                raise QmpError("the master wants a full copy again")
        except Exception as e:                               # QmpError, OSError, upload errors: try again later
            s = self.st.get(key)
            if s is not None:
                s["retry_at"] = self.clock() + RETRY_S
            if last:
                self.failed[(dev["lab"], dev["node"])] = f"the last copy of its disk {disk[0]} failed: {str(e)[:150]}"
            log.warning("sync of %s/%s %s failed: %s", dev["lab"][:8], dev["node"], disk[0], e)
        finally:
            lock.release()

    def _cancel(self, dev, disk):
        """End this disk's backup job in flight, asked on the device's own socket (the copy socket is held by that copy):
        its copier's wait sees BLOCK_JOB_CANCELLED and lets the disk go (the next run starts with a full copy again)."""
        try:
            q = self.qmp(self._sock(dev, disk), timeout=2.0)
        except Exception:
            return
        try:
            q.cmd("block-job-cancel", {"device": f"twinax-{disk[1]}", "force": True}, timeout=2.0)
        except Exception:
            pass                                             # it ended meanwhile
        finally:
            q.close()

    def _disk(self, dev, disk, key, last, deadline):
        file, nn = disk[:2]
        s, now = self.st.get(key), self.clock()
        if s is not None and not last and now < s["retry_at"]:
            return
        q = self._copier(self._sock(dev, disk), last)
        try:
            if s is None or s["reset"]:
                s = self._begin(q, nn, key)
            else:
                count = self._dirty(q, nn)
                if count is None:                            # this QEMU has no bitmap: it was restarted since: a new session
                    s = self._begin(q, nn, key)
                    count = 0
                if count != s["count"]:
                    s["count"], s["changed_at"] = count, now
                rq = self.req.get((dev["lab"][:8], dev["node"]))
                forced = bool(rq and not rq[1] and count)
                if not s["pending"] and not forced and not self._due(s, count, now, last):
                    return
            older = bool(s["pending"])                       # a copy made before (its upload failed): sent now, then a new one
            if not s["pending"]:
                left = None if deadline is None else max(1.0, deadline - self.clock())
                if last and s["seq"] < 0 and left is not None:
                    size = self._size(q, nn)                 # a first full copy that cannot end in time is never begun: refused
                    if size and size > left * JOB_SPEED:     # at 0 s, not after the whole budget (lab d node 10, 12 GB)
                        raise QmpError(f"its first full copy ({size >> 20} MB) cannot be made in the {left:.0f} s left in this stop")
                s["pending"] = self._backup(q, dev, nn, file, s, left)
                if last:
                    s["ended"] = True                        # this stop's own copy of it is made (`late` sends it again)
        finally:
            q.close()
        p, t0 = s["pending"], self.clock()
        reply = self.upload({"lab": dev["lab"], "node": dev["node"], "disk": file, "gen": s["gen"], "seq": p["seq"], "kind": p["kind"]},
                            p["path"], deadline)
        self._drop(p["path"])
        s["pending"] = None
        if reply.get("ok"):
            rq = self.req.get((dev["lab"][:8], dev["node"]))
            if rq:
                self.req[(dev["lab"][:8], dev["node"])] = (rq[0], True)      # served
            s["seq"], s["last_at"], s["count"] = p["seq"], self.clock(), 0
            self.stats[(dev["lab"], dev["node"], file)] = {"kind": p["kind"], "bytes": p["bytes"], "secs": round(self.clock() - p["t0"], 2),
                                                           "upload_s": round(self.clock() - t0, 2), "at": self.wall()}
            log.info("sync %s/%s %s: %s #%s %d bytes in %.1f s", dev["lab"][:8], dev["node"], file, p["kind"], p["seq"], p["bytes"], self.clock() - p["t0"])
        else:
            s["reset"] = True                                # a gap or a new session on the master: start again with a full copy
            s.pop("ended", None)
            log.info("sync %s/%s %s: the master wants a full copy again", dev["lab"][:8], dev["node"], file)
            if last:
                return REFUSED                               # _pass sends the whole disk now
        return older

    @staticmethod
    def _due(s, count, now, last):
        if s["seq"] < 0:
            return True                                      # the full copy never got through: nothing is on the master yet
        if last:                                             # at a stop every disk is sent, an untouched one as an empty copy: the
            return True                                      # master then knows each copy dates from the stop (12-09, vMX quick move)
        if count == 0:
            return False
        if last or now - s["last_at"] >= INTERVAL_S:
            return True
        return count < SMALL_BYTES and now - s["changed_at"] >= SETTLE_S and now - s["last_at"] >= MIN_GAP_S

    def request(self, lab, node, token):
        """The master wants a copy now (a warm move): once per token, ignoring the usual timers."""
        k = (str(lab)[:8], int(node))
        if self.req.get(k, (None, True))[0] != token:
            self.req[k] = (token, False)

    def dirty_of(self, lab, node):
        """Bytes written to the device's disks since their last copy began (None = no copy session yet: unknown, never "clean")."""
        rows = [v for k, v in list(self.st.items()) if k[0] == lab and k[1] == int(node)]
        if not rows or any(v["seq"] < 0 or v["pending"] for v in rows):
            return None
        return sum(int(v["count"]) for v in rows)

    def dirty_live(self, lab, node):
        """Bytes written to the device's disks since their last copy began, read from QEMU now (audit M-07: the warm move's
        check read the count of the last pass, up to POLL_S old). None when it cannot be read: never "clean"."""
        k = self.known.get((lab, int(node)))
        if not k:
            return None
        # A copy of any of its disks under way (its job, or its upload still in flight: the bitmap reads 0 while the master
        # has not the bytes yet) is "not known", never "clean"; and it is never waited for: QEMU serves one QMP client at a
        # time, and this runs in the member's report (review 6, item 2)
        held = []
        try:
            for disk in k["dev"]["disks"]:
                lk = self._lock((lab, k["dev"]["node"], disk[0]))
                if not lk.acquire(blocking=False):
                    return None
                held.append(lk)
            if self.dirty_of(lab, node) is None:
                return None
            total = 0
            for sock in self._socks(k["dev"]):                       # one QEMU per part: each is asked about its own disks
                try:
                    q = self.qmp(sock, timeout=2.0)
                except Exception:
                    return None
                try:
                    for disk in k["dev"]["disks"]:
                        if self._sock(k["dev"], disk) != sock:
                            continue
                        c = self._dirty(q, disk[1])
                        if c is None:
                            return None
                        total += int(c)
                except Exception:
                    return None
                finally:
                    q.close()
            return total
        finally:
            for lk in held:
                lk.release()

    def _begin(self, q, nn, key):
        """A new session (first cycle of this QEMU, or the master asked for a full): fresh bitmap, new generation, full copy next."""
        try:
            q.cmd("block-dirty-bitmap-remove", {"node": nn, "name": BITMAP})
        except QmpError:
            pass                                             # none yet
        q.cmd("block-dirty-bitmap-add", {"node": nn, "name": BITMAP})
        old = self.st.get(key)                               # replaced in place (never popped: tick reads the dict at once)
        if old and old["pending"]:                          # its copy that never reached the master goes with it (LF-4)
            self._drop(old["pending"]["path"])
        now = self.clock()
        s = self.st[key] = {"gen": secrets.token_hex(6), "seq": -1, "pending": None, "last_at": now, "count": 0, "changed_at": now,
                            "retry_at": 0.0, "reset": False}
        return s

    def _end(self, key):
        """A gone device's session over (tick, under the disk's lock): its copy still waiting for the master goes with it
        (Duet A3:LIVE-14, 12-14: an upload failed on a full disk and the copy stayed in sync/ for good; LF-4)."""
        old = self.st.pop(key, None)
        if old and old["pending"]:
            self._drop(old["pending"]["path"])

    def _dirty(self, q, nn):
        for n in q.cmd("query-named-block-nodes"):
            if n.get("node-name") == nn:
                return next((b.get("count", 0) for b in n.get("dirty-bitmaps") or [] if b.get("name") == BITMAP), None)
        raise QmpError(f"no block node {nn}")

    def _size(self, q, nn):
        """Bytes the overlay holds (what a full copy reads), or None when QEMU does not say."""
        for n in q.cmd("query-named-block-nodes"):
            if n.get("node-name") == nn:
                return (n.get("image") or {}).get("actual-size")
        return None

    def _backing(self, q, nn):
        for n in q.cmd("query-named-block-nodes"):
            if n.get("node-name") == nn:
                img = n.get("image") or {}
                return img.get("full-backing-filename"), (img.get("backing-image") or {}).get("format") or "qcow2"
        raise QmpError(f"no block node {nn}")

    def _backup(self, q, dev, nn, file, s, left):
        """One consistent copy of the overlay into <workdir>/sync/<kind>-<gen>-<seq>.part -> the pending upload."""
        kind, seq = ("full", 0) if s["seq"] < 0 else ("inc", s["seq"] + 1)
        d = os.path.join(os.path.dirname(dev["sock"]), "sync")
        os.makedirs(d, exist_ok=True)
        if left is None:                                     # in the background: a copy never fills the disk its devices write to
            need, room = (self._size(q, nn) if kind == "full" else self._dirty(q, nn)) or 0, self.free(d)      # (final audit A-02)
            if room < need + ROOM_KEEP:
                raise QmpError(f"not enough free disk to copy it: {need >> 20} MB and {ROOM_KEEP >> 20} MB to spare, {room >> 20} MB is free")
        part = os.path.join(d, f"{kind}-{s['gen']}-{seq}-{nn}.part")    # `gen` is the disk's own: two parts' nd0 never share a file
        base, fmt = self._backing(q, nn)
        size = qcow2.size_of(base, fmt) if base and self.native_disk else None
        try:                                                 # made here, not by a qemu-img process: this runs inside a stop
            made = bool(size) and qcow2.create_overlay(part, base, fmt, size)
        except (OSError, ValueError):
            made = False
        if not made:
            cmd = [twinaxqemu.bin("qemu-img"), "create", "-q", "-f", "qcow2", *(["-b", base, "-F", fmt] if base else []), part]
            rc, out = self.run(cmd)
            if rc != 0:
                raise QmpError(f"cannot create the copy: {out.strip()[-200:]}")
        tgt, job, t0 = f"twinax-t-{nn}", f"twinax-{nn}", self.clock()
        try:
            q.cmd("blockdev-add", {"driver": "qcow2", "node-name": tgt, "file": {"driver": "file", "filename": part}, "backing": None})
            args = {"device": nn, "target": tgt, "sync": "top" if kind == "full" else "incremental", "job-id": job, "compress": True,
                    "speed": JOB_SPEED, "auto-dismiss": True}
            if kind == "inc":
                args.update({"bitmap": BITMAP, "bitmap-mode": "on-success"})
            q.cmd("blockdev-backup", args)
            q.wait_job(job, JOB_WAIT_S if left is None else left)
        except Exception:
            self._drop(part)
            raise
        finally:
            try:
                q.cmd("blockdev-del", {"node-name": tgt})   # closes the file: the copy is complete on disk
            except QmpError:
                pass
        return {"kind": kind, "seq": seq, "path": part, "bytes": os.path.getsize(part), "t0": t0, "wall": self.wall()}

    @staticmethod
    def _drop(path):
        try:
            os.remove(path)
        except OSError:
            pass


# ---------------------------------------------------------------- devices that are not virtual machines (engine step 5b)
DATA = "data.tar"             # the name of such a device's one "disk" on the master: an archive of its own files
DATA_SETTLE_S = 15.0          # its files are copied this long after they last changed (a config being saved is not cut in half)
LOOK_MAX_S = 60.0             # its files are looked at this often at least
DATA_GAP_S = 20.0             # never two copies of one device closer than this
DATA_MAX_WAIT_S = 300.0       # a device that never stops writing is copied this long after the last copy all the same
TAR_S = 1800                  # an archive of a large container layer or image may take this long


DATA_TYPES = ("iol", "docker", "qemu", "dynamips", "vpcs")    # the types data_plan names (clusterspec.SAVES)


def data_plan(e, workdir):
    """What an IOL device or a container keeps of its own, as (folder the archive is relative to, name patterns or None =
    everything in it). None for a device that has no such data (a virtual machine's disk is the Syncer's)."""
    if e.get("type") == "iol":                                   # its saved configuration and VLAN database, written where it
        return workdir, ["nvram_*", "vlan.dat-*", "day0", ".day0-done"]   # runs, and the day-0 files it booted with (step 7)
    if e.get("type") == "dynamips":                              # its NVRAM and its flash, in files named by its node number,
        import dynrun                                            # and the day-0 files it booted with
        return workdir, [*dynrun.DATA, "day0", ".day0-done"]
    if e.get("type") == "vpcs":                                  # what `save` wrote where it runs, and the day-0 marker
        return workdir, ["startup.vpc", ".day0-done"]            # (audit 12-08, M100: its saved address stayed behind)
    if e.get("type") == "docker":
        return os.path.join(workdir, "upper"), None              # the copy-on-write layer over the image: everything it changed
    if e.get("type") == "qemu":                                  # its disks are the Syncer's; its config disk is a file (step 7):
        # nothing is copied for a device that has none. A family's named config disk (config.iso: the name its day-0 record
        # gives) and its UEFI variable store go with it too: after a Move it booted without its profile disk, and with a
        # blank NVRAM (lost boot order and keys) (full review 12-06, B6)
        names = ["day0.img", ".day0-done", "uefi-vars.fd"]
        try:
            with open(os.path.join(workdir, ".day0-done")) as f:
                disk = (json.load(f) or {}).get("disk")
            named = str(disk[0]) if isinstance(disk, list) and disk else ""
        except (OSError, ValueError, AttributeError):
            named = ""
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", named) and named not in names:
            names.append(named)
        return workdir, names
    return None


def _tar(cmd, timeout=TAR_S):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


# a container's layer marks a deleted file with a device node and a replaced folder with an attribute: both are kept, so
# a file deleted in the container is still deleted after the copy is put back
# --sparse: a Dynamips router's flash is a file of its full size (128 MB each) that holds almost nothing: only what is
# written is archived, and the file comes back with its holes
TAR_KEEP = ["--xattrs", "--xattrs-include=trusted.overlay.*", "--numeric-owner", "--sparse"]


EMPTY = "empty"                   # the device has no files of its own now (they were all deleted): the master's copy says so too


def data_files(root, names):
    """Relative paths of the device's own files, sorted (a container's layer: its top entries; tar takes what is below).
    Raises OSError when the folder cannot be read (audit M-23: read as "no files", the master kept the old archive and a
    move brought it back); a folder that does not exist (never written) has none."""
    import fnmatch
    try:
        top = sorted(os.listdir(root))
    except FileNotFoundError:
        return []
    return top if names is None else [f for f in top if any(fnmatch.fnmatch(f, n) for n in names)]


def data_signature(root, names):
    """A value that changes when any of the device's own files does: every file's path, kind, size and time. EMPTY = it has
    none now; None = it never had a folder. Raises OSError when it cannot be read."""
    if not os.path.isdir(root):
        return None
    rows = []
    for f in data_files(root, names):
        p = os.path.join(root, f)
        stack = [p]
        while stack:
            q = stack.pop()
            try:
                st = os.lstat(q)
            except OSError:
                continue
            rows.append((os.path.relpath(q, root), st.st_mode, st.st_size, st.st_mtime_ns))
            if os.path.isdir(q) and not os.path.islink(q):
                try:
                    stack.extend(os.path.join(q, x) for x in os.listdir(q))
                except OSError:
                    pass
    if not rows:
        return EMPTY
    import hashlib
    return hashlib.sha1(repr(sorted(rows)).encode()).hexdigest()


def data_written(root, names):
    """When any of the device's own files was last written (None: it has none). Raises OSError when they cannot be read."""
    out = None
    for f in data_files(root, names):
        top = os.path.join(root, f)
        for p in [top, *(os.path.join(d, x) for d, ds, fs in os.walk(top) for x in ds + fs)]:
            try:
                t = os.lstat(p).st_mtime
            except OSError:
                continue
            out = t if out is None or t > out else out
    return out


TAKING = ".data.taking"          # in the device's folder while the server's copy is unpacked there


def half_taken(workdir):
    """Are the device's files here a copy that was cut while it was unpacked (the agent killed, a full disk)? They are not
    its own then: never started from, never sent over the whole copy (readers 12-15, W1)."""
    return os.path.lexists(os.path.join(workdir, TAKING))


def data_restore(part, root, names, run=_tar):
    """Put a fetched copy back as the device's own files (a Move). -> None, or why not."""
    os.makedirs(root, exist_ok=True)
    rc, out = run(["tar", "--extract", "--file", part, "-C", root, *TAR_KEEP])
    return None if rc == 0 else out.strip()[-200:]


class FileSync:
    """The master's copy of what an IOL device or a container keeps of its own (plan 5b, Task 4): made a moment after its
    files changed, and once more when the device has stopped, so a Move finds it and a dead machine does not take it along.

        F = FileSync(devices, upload)      # devices() -> [{lab, node, type, dir}], upload(query, path, deadline) -> reply
        F.tick()                           # every POLL_S, in the disk sync's thread
        F.final(lab8, node)                # after the device's unit has ended: its files no longer change

    Always a whole archive (kind "full"): these are kilobytes to a few megabytes, and the store then needs nothing more."""
    def __init__(self, devices, upload, run=_tar, clock=time.monotonic):
        self.devices, self.upload, self.run, self.clock = devices, upload, run, clock
        self.st = {}                    # (lab, node) -> {gen, seen, sent, changed_at, last_at, retry_at}
        self.known = {}                 # (lab, node) -> {dev, seen}: a device that left the desired list is still found at its stop
        self.guard = threading.Lock()   # the tables only, never held across an archive or an upload
        self.locks = {}                 # (lab, node) -> its own lock: one device's copy never waits on another's
        self.late = {}                  # (lab, node) -> {dev, until, at}: stopped, its copy goes on after the stop (Duet A-509)
        self.failed = {}                # (lab, node) -> why its copy at the stop did not reach the master (told to the master: a
                                        # Move must not start it elsewhere from older data in silence); gone when a copy succeeds

    def tick(self):
        try:
            devs = self.devices()
        except Exception:
            log.exception("data sync: cannot list the devices")
            return
        now = self.clock()
        live = {(d["lab"], d["node"]) for d in devs}
        for d in devs:
            self.known[(d["lab"], d["node"])] = {"dev": d, "seen": now}
        for k in [k for k, v in list(self.known.items()) if k not in live and now - v["seen"] > KNOWN_S]:
            self.known.pop(k, None); self.st.pop(k, None); self.locks.pop(k, None)
        for d in devs:
            self._pass(d, False, None)
        for k in list(self.late):
            if k in live:                                        # wanted here again: the passes above copy it
                self.late.pop(k, None)
            else:
                self._late(k)

    def _late(self, k):
        """A copy the stop's time was too short for (a container's layer of some GB never fitted, and it could not be moved at
        all: final audit, Duet A-509) is made after it: the device stands still, so it is the state of its stop."""
        v, now = self.late.get(k), self.clock()
        if not v or now >= v["until"] or not os.path.isdir(v["dev"]["dir"]):    # wiped since
            self.late.pop(k, None)
        elif now >= v["at"]:
            self._pass(v["dev"], True, None)
            v["at"] = self.clock() + RETRY_S
            if k not in self.failed or refused(self.failed[k]):
                self.late.pop(k, None)

    def final(self, lab8, node, budget=STOP_BUDGET_S):
        deadline = self.clock() + budget
        for k, v in list(self.known.items()):
            if k[0][:8] == lab8 and k[1] == int(node):
                self._pass(v["dev"], True, deadline)
                self.late.pop(k, None)
                if k in self.failed:
                    self.late[k] = {"dev": v["dev"], "until": self.clock() + LATE_S, "at": self.clock()}

    def _pass(self, dev, last, deadline):
        plan = data_plan(dev, dev["dir"])
        if not plan or half_taken(dev["dir"]):
            return
        key = (dev["lab"], dev["node"])
        with self.guard:
            lock = self.locks.setdefault(key, threading.Lock())
        # its own lock: a copy of another device in flight (a large layer over a slow link) never holds this one back.
        # At a stop the copy of THIS device that is in flight is waited for, within the stop's budget, then made again
        # if the files changed since; the periodic pass simply comes back later.
        if not lock.acquire(timeout=max(0.0, deadline - self.clock()) if last and deadline is not None else 0):
            if last:
                self.failed[key] = "an earlier copy of it was still going when it stopped"
                log.warning("data sync of %s/%s: its copy at the stop was not made, an earlier one was still going", dev["lab"][:8], dev["node"])
            return
        try:
            now = self.clock()
            s = self.st.setdefault(key, {"gen": secrets.token_hex(6), "seen": None, "sent": None, "changed_at": now, "last_at": -1e9, "born": now, "retry_at": 0.0})
            if not last and now < s.get("look_at", 0):
                return
            try:
                sig = data_signature(*plan)
                # a layer of 100 000 files takes most of a second to look at: never more than a twentieth of the time (Duet A-510)
                s["look_at"] = now + min(LOOK_MAX_S, 20 * (self.clock() - now))
            except OSError as e:                                 # unreadable now: never taken for "no files" (audit M-23)
                if last:
                    self.failed[key] = f"its files could not be read: {e}"[:200]
                log.warning("data sync of %s/%s: its files cannot be read: %s", dev["lab"][:8], dev["node"], e)
                return
            if sig != s["seen"]:
                s["seen"], s["changed_at"] = sig, now
            if not last and (sig is None or sig == s["sent"] or (sig == EMPTY and s["sent"] is None)):
                self.failed.pop(key, None)                       # nothing of its own, or the master has exactly this
                return                                           # (all deleted after a copy was sent: an empty one goes below)
            # at a stop the master always hears from it (recheck F4): unchanged files are confirmed, not sent again, and a
            # device with none sends an empty copy; the master's copy then dates from the stop for every kind
            if last and sig is not None and sig == s["sent"]:
                try:
                    if self._same(dev, s, deadline):
                        self.failed.pop(key, None)
                        return
                except Exception as e:                           # an older master, or it lost its copy: the whole copy below
                    log.info("data sync of %s/%s: not confirmed (%s): sent again", dev["lab"][:8], dev["node"], e)
            sig = EMPTY if sig is None else sig
            settled = now - s["changed_at"] >= DATA_SETTLE_S or now - max(s["last_at"], s["born"]) >= DATA_MAX_WAIT_S
            if not last and (now < s["retry_at"] or not settled or now - s["last_at"] < DATA_GAP_S):
                return
            try:
                self._send(dev, plan, s, sig, deadline)
                self.failed.pop(key, None)
            except Exception as e:                               # tar, disk, upload: tried again later, never raised into a stop
                s["retry_at"] = self.clock() + RETRY_S
                if last:
                    self.failed[key] = str(e)[:200] or type(e).__name__
                log.warning("data sync of %s/%s failed: %s", dev["lab"][:8], dev["node"], e)
        finally:
            lock.release()

    def _same(self, dev, s, deadline):
        """-> True when the master took "nothing changed since your copy" for this stop: its copy is the stop's state."""
        d = os.path.join(dev["dir"], "sync")
        os.makedirs(d, exist_ok=True)
        part = os.path.join(d, f"same-{s['gen']}.part")
        open(part, "wb").close()
        try:
            reply = self.upload({"lab": dev["lab"], "node": dev["node"], "disk": DATA, "gen": s["gen"], "seq": 0, "kind": "same"}, part, deadline)
        finally:
            Syncer._drop(part)
        return bool((reply or {}).get("ok"))

    def _send(self, dev, plan, s, sig, deadline):
        root, names = plan
        d = os.path.join(dev["dir"], "sync")
        os.makedirs(d, exist_ok=True)
        part, t0 = os.path.join(d, f"data-{s['gen']}.part"), self.clock()
        try:
            files = data_files(root, names)
            left = TAR_S if deadline is None else max(1.0, deadline - self.clock())   # at a stop: within its budget (M-34: a
            rc, out = self.run(["tar", "--create", "--file", part, "-C", root if os.path.isdir(root) else dev["dir"], *TAR_KEEP,     # 3 GB layer held every other device
                                *(["--", *files] if files else ["--files-from", "/dev/null"])], timeout=left)   # for minutes)
            if rc not in (0, 1):                                 # 1 = a file changed while it was read: the next copy has it whole
                raise OSError(out.strip()[-200:])
            size = os.path.getsize(part)
            reply = self.upload({"lab": dev["lab"], "node": dev["node"], "disk": DATA, "gen": s["gen"], "seq": 0, "kind": "full"}, part, deadline)
        finally:
            Syncer._drop(part)
        if not (reply or {}).get("ok"):
            raise OSError(f"the master did not take it: {reply}")
        s["sent"], s["last_at"] = sig, self.clock()
        log.info("data sync %s/%s: %d bytes in %.1f s", dev["lab"][:8], dev["node"], size, self.clock() - t0)

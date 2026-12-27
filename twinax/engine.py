"""twinax lab engine: open labs live in memory; edits are versioned events, pushed to subscribers and saved to the
lab's YAML file shortly after (debounced, atomic temp-file + rename).

Writes made by anyone else (the compatibility API, scripts, the CLI) are noticed by an mtime watcher: the lab is
reloaded from disk, twinax's not-yet-saved edits are replayed on top, and subscribers get a "reload" event.
"""
import collections, contextlib, copy, errno, logging, os, shutil, sys, threading, time

import l6f_ops, labstore, unl

WRITE_DELAY = 0.05        # save this long after the last edit
MAX_UNSAVED = 0.5         # ...but never keep edits unsaved longer than this during a long drag
KEEP_EVENTS = 500
IDLE_DROP = 600
WATCH_EVERY = 0.25
RETRY_SAVE = 2.0          # a save that failed (disk full, EPERM) is tried again, from this delay doubling to RETRY_MAX (M-09)
RETRY_MAX = 60.0
STOP_SAVE_S = 5.0         # the save at a service stop waits this long at most (a lab lock held by a stalled browser)
log = logging.getLogger("twinax.engine")

_labs = {}
_eve_busy = collections.Counter()   # lab path -> compatibility-API writes in flight (audit N-1): the lab's saves wait for them
_subs = collections.defaultdict(list)
_mod_lock = threading.Lock()
_eve_done = threading.Condition(_mod_lock)   # told when a lab's API writes are all over (a flush waits for it)
EVE_WAIT_S = 25.0             # a flush waits this long for the API's write of the lab (its call times out at 20 s)
EVE_LATE_S = 30.0             # a write whose call timed out may still land: the lab's saves wait this much longer (review 8)
_eve_late = collections.Counter()   # lab path -> API calls that timed out and may still write (EVE_LATE_S)
DEFERRED = "deferred"         # _save's answer while the API writes the file: nothing written yet, the timer will
_watcher = None
observers = []                # fn(lab path, event) called for every event of every lab, before subscribers


def _stamp(path):
    st = os.stat(path)
    return st.st_mtime_ns, st.st_size


class Lab:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.version = 0
        self.run = os.urandom(8).hex()  # this lab's count: it starts again at 0 at a restart AND when the lab leaves memory (final list 39)
        self.history = collections.deque(maxlen=KEEP_EVENTS)
        self.writes = 0
        self.used = time.time()
        self._timer = None
        self._pending = []            # ops applied since the last save, replayed over an external change
        self._dirty_since = None
        self._retry = 0.0             # the delay of the next retry of a failed save (0: the last save worked)
        self._unsent = []             # reload events made under the lock, sent after it (in version order)
        self.unsaved = ""             # why the last save did not reach the disk ("" when it did): shown on the lab's pages
        self.gone = False             # let go: its file has another name now, or none (_let_go)
        self._load()

    def _load(self):
        self.tree = labstore.tree(self.path)
        self.seen = _stamp(self.path)

    # ---------------------------------------------------------------- reading
    def snapshot(self):
        self.reload_if_changed()                      # the watcher only looks at labs with subscribers
        with self.lock:
            self.used = time.time()
            return {"version": self.version, "lab": unl.view(self.tree), "unsaved": self.unsaved}

    def events_since(self, v, run=None):
        """`run`: the one the page was told in its hello (None: an older page). Another one: its count is not this one's."""
        with self.lock:
            if run is not None and run != self.run:
                return None
            if v == self.version:
                return []
            if v > self.version:                      # the count started again (a restart): that page's lab is not this one's
                return None
            if v < 0 or not self.history or v < self.history[0]["v"] - 1:
                return None
            return [e for e in self.history if e["v"] > v]

    # ---------------------------------------------------------------- editing
    def apply(self, op, by, check=None):
        """`check(tree)`: raises to refuse the op; run under the lab's lock on the tree the op is applied to, so what it
        checked is still true when the op is written (a port-count change racing a cable, review 2026-12-02)."""
        self.reload_if_changed()                      # never edit a stale copy of a file someone else replaced
        with self.lock:
            if self.gone:                             # it waited while the lab was renamed, moved or removed: taken here, its
                raise unl.OpError(409, "this lab was just moved, renamed or closed: open it again")   # save made the old file again
            if check:
                check(self.tree)
            trial = copy.deepcopy(self.tree)          # a failing op must leave the lab exactly as it was
            before = {}
            norm = l6f_ops.apply(trial, op, before)      # unl's ops, the lab's details, pictures, switches (brief L6f)
            self.tree = trial
            self.version += 1
            ev = {"v": self.version, "op": l6f_ops.shown(norm), "by": by, "at": int(time.time() * 1000)}   # no picture bytes
            if before:                                # an attribute edit: the values it replaced
                ev["prev"] = l6f_ops.without_config(before)      # never a config's text (M71)
            self.history.append(ev)
            self._pending.append(norm)                # the whole op: the replay over an external change needs it
            self.used = time.time()
            self._schedule()
            _deliver(self.path, ev)
        _observe(self.path, ev)
        self._drain()                                 # a reload the forced save found goes after the op that caused it
        return ev

    def emit(self, payload, by, prev=None):
        """An event that is not a lab edit (a node started, nodes added through the API): versioned and pushed, not saved.
        `prev` = the value before the change, when there was one (a state, an attribute)."""
        with self.lock:
            self.version += 1
            ev = {"v": self.version, "op": payload, "by": by, "at": int(time.time() * 1000)}
            if prev is not None:
                ev["prev"] = prev
            self.history.append(ev)
            _deliver(self.path, ev)
        _observe(self.path, ev)
        return ev

    def _schedule(self):
        now = time.time()
        if self._dirty_since is None:
            self._dirty_since = now
        if self._timer:
            self._timer.cancel()
        if now - self._dirty_since >= MAX_UNSAVED:
            self._save()
            return
        self._timer = threading.Timer(WRITE_DELAY, self._quiet)
        self._timer.daemon = True
        self._timer.start()

    def _take_external(self):
        """Under the lock: when someone else wrote the file since it was read, load theirs and put twinax's unsaved edits on
        top. True when it reloaded (the caller sends the "reload" event)."""
        try:
            now = _stamp(self.path)
        except OSError:
            return False                              # lab moved or deleted: keep what we have
        if now == self.seen:
            return False
        replay, old_id = self._pending, self.tree.getroot().get("id")
        self._load()
        if self.tree.getroot().get("id") != old_id:   # another lab now lives at this path (deleted + re-made): the old
            replay = []                               # lab's unsaved edits are not this one's
        for op in replay:                             # twinax's unsaved edits go on top of the external change
            try:
                l6f_ops.apply(self.tree, op)
            except unl.OpError:
                pass
        self._pending = list(replay)
        if not replay:
            self._dirty_since = None
        return True

    def _drain(self):
        """The reload events made under the lock, to the observers (outside it, in order; the pages had them under the lock)."""
        with self.lock:
            out, self._unsent = self._unsent, []
        for ev in out:
            _observe(self.path, ev)

    def _reloaded(self):
        """Under the lock: one "reload" event, sent by the next _drain."""
        self.version += 1
        ev = {"v": self.version, "reload": True, "at": int(time.time() * 1000)}
        self.history.append(ev)
        _deliver(self.path, ev)
        self._unsent.append(ev)

    def _say_unsaved(self, why):
        """Under the lock: the lab's pages are told when its edits stop reaching the disk, and when they do again (final
        audit, Duet A-304: they read "Saved" for hours, and a restart then lost the work)."""
        if why == self.unsaved:
            return
        self.unsaved = why
        self.version += 1
        ev = {"v": self.version, "op": {"op": "unsaved", "said": why}, "by": "engine", "at": int(time.time() * 1000)}
        self.history.append(ev)
        _deliver(self.path, ev)
        self._unsent.append(ev)

    def _save(self, announce=True, force=False):
        """Under the lock (re-entered). Write the tree when it has unsaved edits, after taking any write made by someone else
        since it was read (audit M-08). True when saved or nothing to save; DEFERRED while the API writes the file (the
        timer saves after it; `force`, the service's stop, writes anyway). On a write error the edits stay in memory and
        a retry is armed, from RETRY_SAVE doubling to RETRY_MAX; when the lab's folder is gone the edits are dropped, said
        once (audit M-09 and its review)."""
        with self.lock:
            if self._timer:
                self._timer.cancel()
                self._timer = None
            if self._dirty_since is None:
                return True
            if _eve_busy.get(self.path) and not force:   # the API is reading and rewriting this file right now: a save here
                self._timer = threading.Timer(WRITE_DELAY, self._quiet)   # would be overwritten by its older copy (N-1)
                self._timer.daemon = True
                self._timer.start()
                return DEFERRED
            if self._take_external() and announce:
                self._reloaded()
            if self._dirty_since is None:
                return True
            folder, name = os.path.split(self.path)
            if not os.path.isdir(folder):
                log.error("lab %s: its folder is gone, %d unsaved edit(s) dropped", self.path, len(self._pending))
                self._pending, self._dirty_since, self._retry = [], None, 0.0
                return True
            tmp = os.path.join(folder, f".{name}.twinax-{os.getpid()}.tmp")
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(labstore.text(self.tree))
                    f.flush()
                    os.fsync(f.fileno())
                os.chmod(tmp, 0o644)
                if os.getuid() == 0:                 # the lab folder's owner, never a fixed user a distro may lack (D2)
                    with contextlib.suppress(OSError):
                        st = os.stat(folder)
                        os.chown(tmp, st.st_uid, st.st_gid)
                os.replace(tmp, self.path)
            except OSError as e:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                self._retry = min(RETRY_MAX, self._retry * 2) if self._retry else RETRY_SAVE
                log.error("lab %s not saved (%s): tried again in %.0f s", self.path, e, self._retry)
                self._say_unsaved("the server's disk is full" if e.errno in (errno.ENOSPC, errno.EDQUOT) else f"the server could not write it ({e.strerror or e})")
                self._timer = threading.Timer(self._retry, self._quiet)
                self._timer.daemon = True
                self._timer.start()
                return False
            self.seen = _stamp(self.path)
            self.writes += 1
            self._pending = []
            self._dirty_since = None
            self._retry = 0.0
            self._say_unsaved("")
            return True

    def _quiet(self):
        """The timer's, the watcher's and the stop's save: a failure is logged and retried, never raised."""
        try:
            self._save()
        finally:
            self._drain()

    def flush(self):
        """Save now. Raises OSError when the edits could not be written (they stay in memory and the retry is armed):
        a caller that goes on to read, move or copy the file must not go on with a stale one (review of M-09). While
        the API writes the file, it waits for that write (EVE_WAIT_S at most), then saves on top of it (review of N-1)."""
        end = time.monotonic() + EVE_WAIT_S
        try:
            while True:
                ok = self._save()
                if ok is not DEFERRED:
                    break
                with _eve_done:                       # a write that timed out may land any time in its late window: not
                    left = 0.0 if _eve_late.get(self.path) else max(0.0, end - time.monotonic())   # waited for (review r2, 4)
                    if not _eve_done.wait_for(lambda: not _eve_busy.get(self.path), left):
                        raise OSError(f"the lab {os.path.basename(self.path)} is being written by another change: not saved "
                                      "yet (its edits are kept and saved after it)")
        finally:
            self._drain()
        if not ok:
            raise OSError(f"the lab {os.path.basename(self.path)} could not be saved (its edits are kept and tried again)")
        return True

    def reload_if_changed(self):
        with self.lock:
            dirty = self._dirty_since
            if not self._take_external():
                return False
            if self._pending:
                self._dirty_since = dirty or time.time()
                self._save(announce=False)            # one reload event for this look, even if the file changed again
            self._reloaded()
        self._drain()
        return True


# ------------------------------------------------------------------ registry
def get(path):
    path = os.path.abspath(path)
    with _mod_lock:
        lab = _labs.get(path)
        fresh = lab is None
        if fresh:
            lab = _labs[path] = Lab(path)
        _start_watcher()
    if not fresh:
        lab.reload_if_changed()                           # one stat: a file replaced by anyone else is never used stale (outside
    return lab                                            # _mod_lock: the reload notifies, which takes it)


def subscribe(path, fn):
    with _mod_lock:
        _subs[os.path.abspath(path)].append(fn)


def unsubscribe(path, fn):
    with _mod_lock:
        lst = _subs.get(os.path.abspath(path), [])
        if fn in lst:
            lst.remove(fn)


def subscribers(path):
    with _mod_lock:
        return len(_subs.get(os.path.abspath(path), []))


def _observe(path, ev):
    """Lab-independent listeners (the event history): outside the lab's lock, they may write to disk."""
    for fn in observers:
        try:
            fn(path, ev)
        except Exception:
            pass


def _deliver(path, ev):
    """The lab's subscribers, called under the lab's lock where the version was taken, so every page gets the events in
    version order ("running" and "crashed" never arrive reversed, audit M-30). A subscriber only queues or sets a flag: the
    pages' sockets are written by their own sender threads (live.Client, term.Sender)."""
    with _mod_lock:
        fns = list(_subs.get(path, []))
    for fn in fns:
        try:
            fn(ev)
        except Exception:
            pass


def _notify(path, ev):
    """An event made outside a lab's lock: observers, then subscribers."""
    _observe(path, ev)
    _deliver(path, ev)


@contextlib.contextmanager
def _saved(lab, quiet=False):
    """The lab's lock, held with every edit of it in its file (`quiet`: and no API write of that file going on). OSError
    when that cannot be had: the lab stays open and its save is retried; the move or delete must not go on."""
    end = time.monotonic() + EVE_WAIT_S
    while True:
        lab.flush()                                   # outside the lock: it waits for the API's write, and tells observers
        lab.lock.acquire()
        busy = quiet and _eve_busy.get(lab.path)
        if lab._dirty_since is None and not busy:
            break
        lab.lock.release()                            # an edit came in between, or the API writes: once more
        if time.monotonic() > end or busy and _eve_late.get(lab.path):
            raise OSError(f"the lab {os.path.basename(lab.path)} is being written by another change: try again")
        time.sleep(0.02)
    try:
        yield
    finally:
        lab.lock.release()


def _let_go(lab):
    """Under its lock: the lab is no longer known here and takes no edit, also from a request that held it since before."""
    lab.gone = True
    if lab._timer:
        lab._timer.cancel()
        lab._timer = None
    with _mod_lock:
        if _labs.get(lab.path) is lab:
            del _labs[lab.path]


def forget(path):
    """Drop one lab from memory after saving it (its file is about to be moved or renamed)."""
    with _mod_lock:
        lab = _labs.get(os.path.abspath(path))
    if lab:
        with _saved(lab):
            _let_go(lab)


@contextlib.contextmanager
def moving(path):
    """Around the app's own rename, move or removal of a lab's file: one critical section. Its edits are in the file
    first; an edit, a save or an API write that comes meanwhile waits, and finds the lab gone when its file is."""
    try:
        lab = get(path)                               # opened when it was not: what comes meanwhile waits on this one
    except Exception:                                 # no file, or one nobody can open: nobody edits it either
        lab = None
    if lab is None:
        yield
        return
    with _saved(lab, quiet=True):
        try:
            yield
        finally:
            core = sys.modules.get("core")
            if core is not None:                      # its id led to the old place for up to 30 s: "Something went wrong" (Duet N-106)
                core._labids["at"] = 0
            if not os.path.exists(lab.path):
                _let_go(lab)
                _deliver(lab.path, {"gone": True})    # its open pages: they said "Saved" and refused every edit (Duet A-311)


def forget_all():
    """Drop every lab without saving: tests, and a restore once its labs replaced the tree these were read from."""
    with _mod_lock:
        for lab in _labs.values():
            if lab._timer:
                lab._timer.cancel()
        _labs.clear()
        _subs.clear()


@contextlib.contextmanager
def eve_writing(path):
    """Around a compatibility-API call that rewrites a lab file: twinax's saves of that lab wait, and afterwards the save takes
    the API's file first and puts the edits that waited on top (audit N-1, 12-04: a twinax save landing between the API's
    read and its write was overwritten, and nothing was left to replay)."""
    path = os.path.abspath(path)
    with _mod_lock:
        lab = _labs.get(path)
        if lab is None:                             # counted in the same step: a move that opens it now sees this write
            _eve_busy[path] += 1
    # a save already past its busy check must land before the API reads the file (review of N-1): saves run under the lab's
    # lock, so the count goes up while holding it (lab lock, then _mod_lock: the order everywhere)
    got = lab.lock.acquire(timeout=EVE_WAIT_S) if lab is not None else False
    try:
        if lab is not None:
            with _mod_lock:
                _eve_busy[path] += 1
    finally:
        if got:
            lab.lock.release()
    if lab is not None and not got:
        log.warning("lab %s: its lock was held %.0f s; the API's write goes ahead", path, EVE_WAIT_S)
    late = False
    try:
        yield
    except (TimeoutError, OSError) as e:           # urllib's timeout (URLError is an OSError): the API may write it later
        late = "timed out" in str(e) or isinstance(e, TimeoutError)
        raise
    finally:
        if late:
            with _mod_lock:
                _eve_late[path] += 1
            t = threading.Timer(EVE_LATE_S, _eve_over, (path, True))
            t.daemon = True
            t.start()
        else:
            _eve_over(path)


def _eve_over(path, late=False):
    """One API write of the lab is over: the last one lets its saves go, on top of what the API wrote."""
    with _mod_lock:
        if late:
            _eve_late[path] -= 1
            if _eve_late[path] <= 0:
                del _eve_late[path]
        _eve_busy[path] -= 1
        left = _eve_busy[path]
        if left <= 0:
            del _eve_busy[path]
            _eve_done.notify_all()
        lab = _labs.get(path)
        gone = left <= 0 and lab is not None and not os.path.exists(path)
        if gone:                                   # the write renamed, moved or removed the lab: it is let go here, and
            del _labs[path]                        # nothing is ever saved back under the old name (audit 12-08, M18: a
    if gone:                                       # later save brought the old file back beside the new one, same id)
        with lab.lock:
            _let_go(lab)
            _deliver(path, {"gone": True})
            if lab._pending:
                log.warning("lab %s: its file was renamed or removed by another change; %d edit(s) made in that instant "
                            "are dropped", path, len(lab._pending))
            lab._pending, lab._dirty_since = [], None
        return
    if left <= 0 and lab is not None:
        try:
            lab.reload_if_changed()
            lab._quiet()
        except Exception:                          # never in place of the API's answer (review 8)
            log.exception("lab %s: not reloaded after the API's write", path)


def flush_all(force=False):
    """Save every open lab; one that fails (unwritable, unparsable outside write) never stops the others. True when every
    one was written. `force` (the service's stop): written even while the API writes it (nothing would save it after)."""
    with _mod_lock:
        labs = list(_labs.values())
    ok = True
    for lab in labs:
        try:
            ok = lab._save(force=force) is True and ok
        except Exception as e:
            ok = False
            log.error("lab %s not saved: %s", lab.path, e)
        finally:
            try:
                lab._drain()
            except Exception:
                pass
    return ok


def save_at_stop(timeout=STOP_SAVE_S):
    """The service's stop: every open lab saved, waited for `timeout` s at most (a lab lock held by a stalled browser
    must not hold the stop until systemd kills it, review of M-09). True when it finished in time."""
    out = []
    t = threading.Thread(target=lambda: out.append(flush_all(force=True)), daemon=True, name="twinax-save-at-stop")
    t.start()
    t.join(timeout)
    return not t.is_alive() and out == [True]


def _watch():
    while True:
        time.sleep(WATCH_EVERY)
        with _mod_lock:
            items = list(_labs.items())
        for path, lab in items:
            try:
                _watch_one(path, lab)
            except Exception:
                pass


def _watch_one(path, lab):
    """One look of the watcher at one lab."""
    if lab._dirty_since is not None and lab._timer is None:
        lab._quiet()                                  # a save whose timer was lost is never left waiting (audit M-09)
    if subscribers(path):
        lab.reload_if_changed()
    elif time.time() - lab.used > IDLE_DROP:
        lab._quiet()
        with _mod_lock:                               # dropped only when saved: a lab with unsaved edits stays (M-09 review)
            if _labs.get(path) is lab and not _subs.get(path) and lab._dirty_since is None:
                del _labs[path]


def _start_watcher():
    global _watcher
    if _watcher is None:
        _watcher = threading.Thread(target=_watch, daemon=True, name="twinax-watch")
        _watcher.start()

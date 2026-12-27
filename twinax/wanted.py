"""What is wanted of every device (engine spec, section 6): a verb records it here and returns; the supervisor makes the
machines match it. One file per lab under data/engine/wanted/, written whole, so it survives a restart of the service and
a reboot of the server.

    get(lab)                      -> {node: {"run": bool, "verb": str|None, "at": float, "by": str, "intent": int, "tenant"?: int}}
    set(lab, node, run, verb, by, tenant=None) -> intent   the verb is pending until done(); a later verb on the same node
                                                 replaces it. `tenant` = whose device it is (kept: a replay after a reboot needs it)
    done(lab, node, intent)       -> bool        False when a later verb has taken its place (the older one changes nothing)
    pending(lab)                  -> [{node, verb, since}]
    observe(lab, node, running)   -> bool        a device changed behind twinax's back (a process stopped by hand): wanted follows what is
                                                 seen, unless a verb for it is in flight. True when something was written.
    interrupted()                 -> {lab: {node: entry}}  the verbs in flight (at service start: what a restart cut short)
"""
import contextlib, json, logging, os, re, tempfile, threading, time

LAB_ID = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")   # either case: an id is kept as its lab file has it (M5)
RETRY_S = 2                 # how often a record the disk did not take is tried again


class Store:
    def __init__(self, directory, now=time.time):
        self.dir, self.now, self.cache, self.lock = directory, now, {}, threading.RLock()
        self.unsaved, self.retry = set(), None      # labs whose record the disk did not take (full); the timer that tries again
        self.held = threading.local()
        self.last = max([n.get("intent", 0) for lab in self.labs() for n in self._load(lab).values()] or [0])

    @contextlib.contextmanager
    def batch(self):
        """This thread's changes in the block are written once at its end (Duet A-314), as enginestate.Since.batch."""
        if getattr(self.held, "labs", None) is not None:
            yield
            return
        self.held.labs = set()
        try:
            yield
        finally:
            labs, self.held.labs = self.held.labs, None
            with self.lock:
                for lab_id in labs:
                    if lab_id in self.cache:
                        self._save(lab_id)

    def _file(self, lab_id):
        if not LAB_ID.match(str(lab_id)):
            raise ValueError("not a lab id")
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

    def _write(self, lab_id):
        os.makedirs(self.dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.cache[lab_id], f)
            os.replace(tmp, self._file(lab_id))
        except BaseException:
            os.unlink(tmp)
            raise

    def _save(self, lab_id):
        """A full disk never refuses a Stop, nor the service's start (final audit, Duet A-310, B-206): the record counts in
        memory and is written once the disk takes it."""
        if getattr(self.held, "labs", None) is not None:
            self.held.labs.add(lab_id)
            return
        try:
            self._write(lab_id)
            self.unsaved.discard(lab_id)
        except OSError as e:
            if lab_id not in self.unsaved:
                logging.getLogger("wanted").error("what is wanted in lab %s is kept in memory only, the disk did not take it: %s", lab_id, e)
            self.unsaved.add(lab_id)
            if self.retry is None:
                self.retry = threading.Timer(RETRY_S, self.save_again)
                self.retry.daemon = True
                self.retry.start()

    def save_again(self):
        with self.lock:
            self.retry = None
            for lab_id in sorted(self.unsaved):
                self._save(lab_id)

    def labs(self):
        try:
            return sorted(f[:-5] for f in os.listdir(self.dir) if f.endswith(".json") and LAB_ID.match(f[:-5]))
        except OSError:
            return []

    def get(self, lab_id):
        with self.lock:
            return {int(k): dict(v) for k, v in self._load(lab_id).items()}

    def set(self, lab_id, node, run, verb, by, tenant=None):
        with self.lock:
            self.last += 1
            d, k = self._load(lab_id), str(int(node))
            if tenant is None:
                tenant = (d.get(k) or {}).get("tenant")              # a verb that does not say keeps what is known
            d[k] = {"run": bool(run), "verb": verb, "at": self.now(), "by": by or "", "intent": self.last,
                    **({"tenant": int(tenant)} if tenant is not None else {})}
            self._save(lab_id)
            return self.last

    def done(self, lab_id, node, intent):
        with self.lock:
            cur = self._load(lab_id).get(str(int(node)))
            if not cur or cur.get("intent") != intent or cur.get("verb") is None:
                return False
            cur["verb"] = None
            self._save(lab_id)
            return True

    def pending(self, lab_id):
        with self.lock:
            return [{"node": int(k), "verb": v["verb"], "since": v["at"]} for k, v in sorted(self._load(lab_id).items(), key=lambda kv: int(kv[0])) if v.get("verb")]

    def interrupted(self):
        """{lab: {node: entry}} of every verb in flight (read at service start, before drop_pending: what a restart of the
        service interrupted, for the supervisor to carry out to the end)."""
        with self.lock:
            out = {}
            for lab_id in self.labs():
                hit = {int(k): dict(v) for k, v in self._load(lab_id).items() if v.get("verb")}
                if hit:
                    out[lab_id] = hit
            return out

    def drop_pending(self):
        """At service start: the verbs that were in flight when the service stopped are no longer being carried out.
        What they asked stays recorded (`run`); only the "in flight" mark goes. -> how many."""
        n = 0
        with self.lock:
            for lab_id in self.labs():
                hit = [v for v in self._load(lab_id).values() if v.get("verb")]
                for v in hit:
                    v["verb"] = None
                if hit:
                    self._save(lab_id)
                n += len(hit)
        return n

    def observe(self, lab_id, node, running):
        with self.lock:
            d, k = self._load(lab_id), str(int(node))
            cur = d.get(k)
            if cur and (cur.get("verb") or cur.get("run") == bool(running)):
                return False
            self.last += 1
            d[k] = {"run": bool(running), "verb": None, "at": self.now(), "by": (cur or {}).get("by", ""), "intent": self.last,
                    **({"tenant": cur["tenant"]} if cur and cur.get("tenant") is not None else {})}
            self._save(lab_id)
            return True

    def forget(self, lab_id, node=None):
        with self.lock:
            d = self._load(lab_id)
            if node is not None:
                if d.pop(str(int(node)), None) is not None:
                    self._save(lab_id)
                return
            self.cache.pop(lab_id, None)
            self.unsaved.discard(lab_id)
            try:
                os.unlink(self._file(lab_id))
            except OSError:
                pass

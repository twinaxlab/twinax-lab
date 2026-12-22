"""What each device type really takes on this cluster (engine step 5c, spec sections 12 and 19): time to ready and RAM,
per type, image, machine and builder, from the boots that happened.

    M = store(path)                                   # one Store per file in this process: one lock for every writer
    M.add(type, image, machine, builder, ready_s=None, ram_mb=None, mark=None)
    M.get(type, image=None, machine=None, builder=None) -> {"ready_s", "worst_s", "ram_mb", "n", "of": "machine"|"cluster"} or None
    M.worst() -> the slowest time to ready of any row, or None

The last KEEP boots are kept per (type, image, machine, builder); the figure is their median. A machine that has not
booted that type yet gets the cluster-wide median of the type (said as "cluster"), and a type nobody has booted gets
None: never a guess. Kept on the master's disk, written whole (temp + rename). stdlib only.

Only true times come in: a readiness the recorder says is late (the device was typed into, or part of its boot was not
seen) is never added (live.ready_seen). The rows written before that rule (format 1: rows at the top of the file, among
them VPCS times taken at the prompt after a key) are not read; the file is kept beside as `<path>.v1` at the first write. A file that cannot be read is kept as `<path>.bad`, never
written over. `mark` names the ready moment a figure comes from (lab, node, boot): the same moment said again (after a
restart of the service every ready device is announced once more) adds nothing."""
import json, os, statistics, tempfile, threading, time

KEEP = 20
WORST_OF = 5                  # the worst time to ready is taken over each row's last WORST_OF boots: one slow boot ages out
VERSION = 2
MARKS_MAX = 2000
_stores, _stores_lock = {}, threading.Lock()
_up_lock = threading.Lock()


def store(path):
    """The one Store of this file in this process (several Store objects on one file had a lock each and one temp name)."""
    with _stores_lock:
        if path not in _stores:
            _stores[path] = Store(path)
        return _stores[path]


class Store:
    def __init__(self, path):
        self.path, self.lock, self.old = path, threading.Lock(), None
        if os.path.exists(path + ".v2"):
            # a Go back's `stores.py down` kept the rows of this format there and its `up` never came (cut before the older
            # code went in, audit 49): they go back before this code reads or writes the file. Here, in the service that
            # writes it, so no store already open writes over them (reader of 49); a failure leaves things as they were.
            try:
                import stores
                with _up_lock:
                    stores._measure_up(path, time.strftime("%Y%m%d-%H%M%S"))
            except Exception:
                pass
        d = {}
        try:
            with open(path) as f:
                d = json.load(f)
        except OSError:
            pass
        except ValueError:                                     # unreadable: kept aside, never overwritten
            try:
                os.replace(path, path + ".bad")
            except OSError:
                pass
        if isinstance(d, dict) and d.get("v") == VERSION and isinstance(d.get("rows"), dict):
            self.rows = d["rows"]
            self.marks = d.get("marks") if isinstance(d.get("marks"), list) else []
        else:
            self.rows, self.marks, self.old = {}, [], d if isinstance(d, dict) and d else None

    @staticmethod
    def _key(typ, image, machine, builder):
        return "\t".join(str(x or "") for x in (typ, image, machine, builder))

    def add(self, typ, image, machine, builder, ready_s=None, ram_mb=None, mark=None):
        if not typ or (ready_s is None and ram_mb is None):
            return
        with self.lock:
            if mark is not None:
                mark = str(mark)
                if mark in self.marks:
                    return                                     # that ready moment is in already
                self.marks = (self.marks + [mark])[-MARKS_MAX:]
            r = self.rows.setdefault(self._key(typ, image, machine, builder), {"ready_s": [], "ram_mb": []})
            for name, v in (("ready_s", ready_s), ("ram_mb", ram_mb)):
                if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                    r[name] = (r.get(name) or [])[-(KEEP - 1):] + [round(float(v), 3)]
            d = os.path.dirname(self.path) or "."
            os.makedirs(d, exist_ok=True)
            if self.old is not None and not os.path.exists(self.path + ".v1"):
                with open(self.path + ".v1", "w") as f:            # the rows of format 1, kept (not read: some are wrong)
                    json.dump(self.old, f)
            self.old = None
            fd, tmp = tempfile.mkstemp(dir=d, prefix=".measure-")
            with os.fdopen(fd, "w") as f:
                json.dump({"v": VERSION, "rows": self.rows, "marks": self.marks}, f)
            os.replace(tmp, self.path)

    def get(self, typ, image=None, machine=None, builder=None):
        """The figures for a type (optionally one image, one machine, one builder). The machine's own boots when it has
        any, else every machine's."""
        def pick(with_machine):
            ready, ram, recent = [], [], []
            for k, r in self.rows.items():
                t, i, m, b = (k.split("\t") + ["", "", "", ""])[:4]
                if t != typ or (image and i != image) or (builder and b != builder) or (with_machine and m != machine):
                    continue
                ready += r.get("ready_s") or []; ram += r.get("ram_mb") or []; recent += (r.get("ready_s") or [])[-WORST_OF:]
            return ready, ram, recent
        with self.lock:
            for scope in (("machine",) if machine else ()) + ("cluster",):
                ready, ram, recent = pick(scope == "machine")
                if ready or ram:
                    return {"ready_s": round(statistics.median(ready), 2) if ready else None, "worst_s": max(recent) if recent else None,
                            "ram_mb": round(statistics.median(ram)) if ram else None, "n": max(len(ready), len(ram)), "of": scope}
        return None

    def worst(self):
        """The slowest time to ready of every row kept: what a device whose type was never measured is compared with."""
        with self.lock:
            return max((v for r in self.rows.values() for v in (r.get("ready_s") or [])[-WORST_OF:]), default=None)

    def all(self):
        """Every row, for the report and the palette: [{type, image, machine, builder, ready_s, ram_mb, n}]."""
        with self.lock:
            out = []
            for k, r in sorted(self.rows.items()):
                t, i, m, b = (k.split("\t") + ["", "", "", ""])[:4]
                ready, ram = r.get("ready_s") or [], r.get("ram_mb") or []
                out.append({"type": t, "image": i, "machine": m, "builder": b, "ready_s": round(statistics.median(ready), 2) if ready else None,
                            "ram_mb": round(statistics.median(ram)) if ram else None, "n": max(len(ready), len(ram))})
            return out

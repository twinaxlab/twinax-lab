"""measure.py as it was in the 0.7.0 tree (live 2026-11-27 14:28), frozen: the reader a rollback must keep working (test_stores)."""
import json, os, statistics, threading


KEEP = 20


class Store:
    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        try:
            with open(path) as f:
                d = json.load(f)
            self.rows = d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            self.rows = {}

    @staticmethod
    def _key(typ, image, machine, builder):
        return "\t".join(str(x or "") for x in (typ, image, machine, builder))

    def add(self, typ, image, machine, builder, ready_s=None, ram_mb=None):
        if not typ or (ready_s is None and ram_mb is None):
            return
        with self.lock:
            r = self.rows.setdefault(self._key(typ, image, machine, builder), {"ready_s": [], "ram_mb": []})
            for name, v in (("ready_s", ready_s), ("ram_mb", ram_mb)):
                if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                    r[name] = (r.get(name) or [])[-(KEEP - 1):] + [round(float(v), 3)]
            tmp = self.path + ".tmp"
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(tmp, "w") as f:
                json.dump(self.rows, f)
            os.replace(tmp, self.path)

    def get(self, typ, image=None, machine=None, builder=None):
        """The figures for a type (optionally one image, one machine, one builder). The machine's own boots when it has
        any, else every machine's."""
        def pick(with_machine):
            ready, ram = [], []
            for k, r in self.rows.items():
                t, i, m, b = (k.split("\t") + ["", "", "", ""])[:4]
                if t != typ or (image and i != image) or (builder and b != builder) or (with_machine and m != machine):
                    continue
                ready += r.get("ready_s") or []; ram += r.get("ram_mb") or []
            return ready, ram
        with self.lock:
            for scope in (("machine",) if machine else ()) + ("cluster",):
                ready, ram = pick(scope == "machine")
                if ready or ram:
                    return {"ready_s": round(statistics.median(ready), 2) if ready else None, "ram_mb": round(statistics.median(ram)) if ram else None,
                            "n": max(len(ready), len(ram)), "of": scope}
        return None

    def all(self):
        """Every row, for the report and the palette: [{type, image, machine, builder, ready_s, ram_mb, n}]."""
        with self.lock:
            out = []
            for k, r in sorted(self.rows.items()):
                t, i, m, b = (k.split("\t") + ["", "", "", ""])[:4]
                ready, ram = r.get("ready_s") or [], r.get("ram_mb") or []
                out.append({"type": t, "image": i, "machine": m, "builder": b, "ready_s": round(statistics.median(ready), 2) if ready else None,
                            "ram_mb": round(statistics.median(ram)) if ram else None, "n": max(len(ready), len(ram))})

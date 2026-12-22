"""What each link of a lab is wanted to be (engine spec sections 10 and 19): stopped or not, disconnected or not per end,
its conditioning with its on/off switch. Owned by the master, on its disk (data/engine/links/<lab>.json); the kernel of
the machine that holds an end is made to match it (agent/linkend.py), by the master for the ends it holds itself and by
the agent for the others, from the `link` carried in each port of the launch spec (annotate).

Conditioning is per direction: `conditioning` = {"a": values toward end a, "b": values toward end b}, each None until it is
set (an end never set is left as it is on the wire: a value put there before links were objects stays). The verb without
`end` sets both directions; the old one-port callers (/link/quality, impairment profiles) set the direction of the port they
name only, so their effect on the wire is exactly what it was before step 6 (same netem on the same tap).
A record remembers the link's two ends. A link id is its lower end ("l<node>-<iface>"), so a cable cut and another one
made on the same port would carry the old values over: the ends say whether it is still the same cable, and a record
whose ends differ from the lab's is forgotten, whichever way the cable was changed (canvas, API, import).
Pure except the Store's files. Old code ignores the folder (undo leaves it in place).
"""
import json, os, re, sys, threading, time

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent"))
import linkend                 # shared with the agents: the values and how one end applies them

OFF = {"on": False, **{k: 0 for k in linkend.FIELDS}}
DEFAULT = {"stopped": False, "disconnected": {"a": False, "b": False}, "conditioning": {"a": None, "b": None}}


def cond_of(rec, side):
    """The conditioning toward one end, or None when it was never set through the link (the wire is left as it is)."""
    c = (rec or {}).get("conditioning")
    if isinstance(c, dict) and "on" in c:                  # one set for both directions (a record of the first part 6 build)
        return dict(c)
    v = (c or {}).get(side) if isinstance(c, dict) else None
    return dict(v) if isinstance(v, dict) else None


def ends_key(link):
    """The ends of a link as stored: [[node, iface], [node, iface] | ["net", network id]]."""
    b = link["b"]
    return [[int(link["a"]["node"]), int(link["a"]["iface"])], [int(b["node"]), int(b["iface"])] if "node" in b else ["net", int(b["network"])]]


def blank():
    return json.loads(json.dumps(DEFAULT))


class Store:
    def __init__(self, folder):
        self.folder = folder
        self.lock = threading.Lock()
        self.cache = {}                                  # lab id -> (mtime, records)

    def _file(self, lab_id):
        # a lab id names one file in this folder, never a path elsewhere (audit L15-17)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", str(lab_id)):
            raise ValueError(f"not a lab id: {str(lab_id)[:40]!r}")
        return os.path.join(self.folder, f"{lab_id}.json")

    def _load(self, lab_id):
        path = self._file(lab_id)
        try:
            mt = os.stat(path).st_mtime_ns
        except OSError:
            return {}
        hit = self.cache.get(lab_id)
        if hit and hit[0] == mt:
            return hit[1]
        try:
            with open(path, encoding="utf-8") as f:
                recs = json.load(f)
        except (OSError, ValueError):
            recs = {}
        recs = recs if isinstance(recs, dict) else {}
        self.cache[lab_id] = (mt, recs)
        return recs

    def _save(self, lab_id, recs):
        os.makedirs(self.folder, exist_ok=True)
        path = self._file(lab_id)
        if not recs:
            try:
                os.unlink(path)
            except OSError:
                pass
            self.cache.pop(lab_id, None)
            return
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(recs, f, sort_keys=True)
        os.replace(tmp, path)                          # never half a file: the values survive a crash mid-write
        self.cache[lab_id] = (os.stat(path).st_mtime_ns, recs)

    def has(self, lab_id):
        return os.path.exists(self._file(lab_id))

    def all(self, lab_id, table=None):
        """{link id: record} for the links whose record still names the link's ends in `table` (link_table); all when
        `table` is None."""
        recs = self._load(lab_id)
        if table is None:
            return {k: v for k, v in recs.items()}
        return {k: v for k, v in recs.items() if k in table and v.get("ends") == ends_key(table[k])}

    def get(self, lab_id, link_id, link):
        r = self._load(lab_id).get(link_id)
        return r if r and r.get("ends") == ends_key(link) else None

    def set(self, lab_id, link_id, link, change):
        """`change(record) -> record` on the link's current record (DEFAULT when it has none) -> (new, prev). The
        record is written before this returns."""
        with self.lock:
            recs = dict(self._load(lab_id))
            cur = recs.get(link_id)
            prev = cur if cur and cur.get("ends") == ends_key(link) else None
            base = json.loads(json.dumps(prev)) if prev else {**blank(), "ends": ends_key(link)}
            new = change(base)
            new["ends"], new["at"] = ends_key(link), time.time()
            recs[link_id] = new
            self._save(lab_id, recs)
            return new, prev

    def forget(self, lab_id, link_id=None):
        with self.lock:
            if link_id is None:
                self._save(lab_id, {})
                return
            recs = dict(self._load(lab_id))
            if recs.pop(link_id, None) is not None:
                self._save(lab_id, recs)

    def prune(self, lab_id, table):
        """Forget the records whose link is gone or is another cable now. -> {id: the record forgotten}: its old ends
        still carry its values on the wire, and the caller takes them off (neutral)."""
        recs = self._load(lab_id)
        gone = [k for k, v in recs.items() if k not in table or v.get("ends") != ends_key(table[k])]
        out = {}
        if gone:
            with self.lock:
                cur = self._load(lab_id)
                out = {k: cur[k] for k in gone if k in cur}
                self._save(lab_id, {k: v for k, v in cur.items() if k not in out})
        return out


def state(rec):
    """up | stopped | disconnected (spec section 7)."""
    rec = rec or DEFAULT
    if any((rec.get("disconnected") or {}).values()):
        return "disconnected"
    return "stopped" if rec.get("stopped") else "up"


def for_end(rec, side):
    """What one end ("a" or "b") must apply, or None for a link with no record (the wire is left as it is)."""
    if not rec:
        return None
    return {"stopped": bool(rec.get("stopped")), "down": bool((rec.get("disconnected") or {}).get(side)), "conditioning": cond_of(rec, side)}


def neutral(old):
    """What an end applies when its link record is gone (the cable was cut or re-made): no stop, no pulled cable, and its
    conditioning off where the record had set one (a direction it never set is left alone)."""
    old = old or {}
    return {"stopped": False, "down": False, "conditioning": dict(OFF) if old.get("conditioning") is not None else None}


def old_ends(rec):
    """[(side, node, iface)] of the device ends a (forgotten) record named."""
    out = []
    for side, end in zip(("a", "b"), rec.get("ends") or ()):
        if isinstance(end, list) and len(end) == 2 and end[0] != "net":
            out.append((side, int(end[0]), int(end[1])))
    return out


def by_port(store, lab_id, table):
    """{(node, iface): what that port must apply} for every link of the lab that has a record."""
    out = {}
    for lid, rec in store.all(lab_id, table).items():
        l = table[lid]
        out[(int(l["a"]["node"]), int(l["a"]["iface"]))] = for_end(rec, "a")
        if "node" in l["b"]:
            out[(int(l["b"]["node"]), int(l["b"]["iface"]))] = for_end(rec, "b")
    return out


def annotate(ports, node, wants):
    """The launch spec's ports of `node` with the `link` each must apply (absent: nothing is asked of that port)."""
    out = []
    for p in ports:
        w = wants.get((int(node), int(p["iface"])))
        out.append({**p, "link": w} if w is not None else p)
    return out


def pending(table, recs, remote_sigs, where):
    """[link id] whose values are not yet true on a member that holds one of its ends: the member's report carries the
    fingerprint it applied per port (linkend.sig). `where(node)` -> "here" (the master applies it at once), "remote"
    (a member, running it), or None (not running: applied at its start, nothing is pending)."""
    out = []
    for lid, rec in recs.items():
        l = table.get(lid)
        if not l:
            continue
        for side in ("a", "b"):
            end = l[side]
            if "node" not in end or where(end["node"]) != "remote":
                continue
            got = (remote_sigs.get(int(end["node"])) or {}).get(str(int(end["iface"])))
            if got != linkend.sig(for_end(rec, side)):
                out.append(lid)
                break
    return out


_STORE = [None]


def store():
    """The master's one Store, in data/engine/links (core's data folder once core is loaded: never imported from here,
    so the cable pass costs nothing where core is not running)."""
    if _STORE[0] is None:
        data = getattr(sys.modules.get("core"), "DATA", None) or "/var/lib/twinax/data"
        _STORE[0] = Store(os.path.join(data, "engine", "links"))
    return _STORE[0]

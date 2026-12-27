"""Day-0 files per device, with the "altered" mark (engine spec, section 11; plan step 7, Task 1).

A device type names the files a device of that type takes at its first boot and how each reaches it (its `day0` block):
    day0: {files: [{name, how: "disk"|"file"|"env"|"console", path?, editable?, template?, max_bytes?, lab_config?,
                    generator?, argv?}], disk?: {label, format: "iso"|"vfat", bus?}}
  disk      a file on a config disk (cloud-init's user-data and meta-data on a disk labelled cidata, and the like)
  file      a file put where the device reads it: in its folder (IOL's startup-config), or a path inside a container
  env       KEY=VALUE lines given to a container's process
  console   text typed into the console (none of twinax's shipped types uses it; the limit is what typing can carry)
  lab_config  the file is the lab's own startup config of that node (kept in the lab file), when it has one
  generator   twinax's day-0 generator (day0.py) writes this file

What a device gets, per file, first match wins:
  1. lab_config and the lab file holds a startup config of the node: that text. It is the user's (altered) unless it is
     exactly what twinax's generator last wrote there (`generated` keeps that text's hash): then it follows the generator.
  2. the user's own text for that file (altered): kept as it is through every type update, generator run and upgrade
  3. the generator's last plan for that node
  4. the type's template, filled with the device's name and numbers (never a password)
A file the user did not change follows the type and the generator; "back to the type's" (reset) is one action.

Kept on the master in <data>/engine/day0/<lab id>/<node>.json: {"altered": {name: text}, "plan": {name: text},
"generated": {name: sha256}}. Only what cannot be produced again is stored. A lab's removal forgets its folder.
Files reach a device only at its first boot (no disk of its own yet): the machine that runs it decides (agent/launcher.py),
a device that keeps its disk never gets them again. stdlib only.
"""
import base64, hashlib, json, os, re, shutil, tempfile, threading
import durable, twinaxnames

HOWS = ("disk", "file", "env", "console")
# the most one file may hold, per way it travels (bytes, UTF-8); a type may lower it (max_bytes), never raise it past these
LIMITS = {"disk": 64 * 1024, "file": 256 * 1024, "env": 16 * 1024, "console": 16 * 1024}
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
LAB_OK = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")   # either case (M5)
ENV_LINE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
FIELDS = ("hostname", "name", "node", "lab8", "instance")


class Refused(ValueError):
    """A file that cannot be saved as it is; the message names the limit."""


def _sha(text):
    return hashlib.sha256(text if isinstance(text, bytes) else str(text).encode("utf-8")).hexdigest()


def declared(t):
    """The type's day-0 files, cleaned: [{name, how, path, editable, template, max_bytes, lab_config, generator, argv}]."""
    out, seen = [], set()
    for f in ((t or {}).get("day0") or {}).get("files") or []:
        if not isinstance(f, dict) or not NAME_OK.match(str(f.get("name") or "")) or f.get("how") not in HOWS or f["name"] in seen:
            continue
        seen.add(f["name"])
        cap = LIMITS[f["how"]]
        mx = f.get("max_bytes")
        out.append({"name": f["name"], "how": f["how"], "path": str(f.get("path") or f["name"]), "editable": f.get("editable", True) is not False,
                    "template": str(f.get("template") or ""), "max_bytes": min(cap, int(mx)) if isinstance(mx, int) and mx > 0 else cap,
                    "lab_config": bool(f.get("lab_config")), "generator": bool(f.get("generator")),
                    "argv": [str(a) for a in f.get("argv") or []] if isinstance(f.get("argv"), list) else []})
    return out


def disk_of(t):
    d = ((t or {}).get("day0") or {}).get("disk") or {}
    label = re.sub(r"[^A-Za-z0-9_-]", "", str(d.get("label") or "cidata"))[:11] or "cidata"
    return {"label": label, "format": d.get("format") if d.get("format") in ("iso", "vfat") else "vfat",
            "bus": d.get("bus") if d.get("bus") in ("ide", "virtio") else None}


def render(template, ctx):
    """The type's template with {hostname}, {name}, {node}, {lab8}, {instance}: nothing else is replaced."""
    vals = {k: str(ctx.get(k, "")) for k in FIELDS}
    return re.sub(r"\{(" + "|".join(FIELDS) + r")\}", lambda m: vals[m.group(1)], str(template or ""))


def context(lab_id, node, name):
    host = re.sub(r"[^A-Za-z0-9-]", "-", str(name or "")).strip("-")[:63] or f"node{int(node)}"
    return {"hostname": host, "name": str(name or ""), "node": int(node), "lab8": str(lab_id)[:8],
            "instance": f"{twinaxnames.id_seed()}-{str(lab_id)[:8]}-{int(node)}"}   # the server's seed: never a new first boot


def check(f, text):
    """Refused (with the limit named) for a text the way it travels cannot carry: never cut short in silence."""
    if not isinstance(text, str):
        raise Refused(f"{f['name']} must be text")
    if "\x00" in text:
        raise Refused(f"{f['name']} cannot hold a NUL character")
    size = len(text.encode("utf-8"))
    if size > f["max_bytes"]:
        way = {"disk": "on a config disk", "file": "as a file", "env": "as environment lines", "console": "typed into the console"}[f["how"]]
        raise Refused(f"{f['name']} is {size} bytes; a file {way} holds at most {f['max_bytes']} bytes")
    if f["how"] == "console":
        bad = next((c for c in text if not (c in "\n\r\t" or 32 <= ord(c) < 127)), None)
        if bad is not None:
            raise Refused(f"{f['name']} is typed into the console: only plain ASCII can be typed (found {bad!r})")
    if f["how"] == "env":
        for i, line in enumerate(text.splitlines(), 1):
            if line.strip() and not line.lstrip().startswith("#") and not ENV_LINE.match(line.strip()):
                raise Refused(f"{f['name']} line {i} is not NAME=value")


class Store:
    def __init__(self, root):
        self.root, self.lock = root, threading.Lock()

    def _path(self, lab_id, node):
        if not LAB_OK.match(str(lab_id)):
            raise Refused("bad lab id")
        return os.path.join(self.root, str(lab_id), f"{int(node)}.json")

    def _load(self, lab_id, node):
        try:
            with open(self._path(lab_id, node)) as f:
                d = json.load(f)
        except (OSError, ValueError):
            return {"altered": {}, "plan": {}, "generated": {}}
        return {k: d.get(k) if isinstance(d.get(k), dict) else {} for k in ("altered", "plan", "generated")}

    def _save(self, lab_id, node, d):
        p = self._path(lab_id, node)
        if not any(d.values()):
            try:
                os.unlink(p)
            except OSError:
                pass
            return
        os.makedirs(os.path.dirname(p), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=".tmp-")
        with os.fdopen(fd, "w") as f:
            json.dump(d, f, indent=1, sort_keys=True)
        os.replace(tmp, p)

    def files(self, lab_id, node, t, name="", lab_config=None):
        """Every day-0 file of the device as it would get it now: [{name, how, path, editable, max_bytes, text, altered,
        source: "lab"|"yours"|"generator"|"type"}]. A file the user changed that the type no longer names is still listed
        (source "yours", how None): nothing saved is dropped."""
        d = self._load(lab_id, node)
        ctx = context(lab_id, node, name)
        out = []
        for f in declared(t):
            n = f["name"]
            row = {k: f[k] for k in ("name", "how", "path", "editable", "max_bytes", "lab_config", "argv")}
            default = render(f["template"], ctx)
            if f["lab_config"]:                  # the lab file is its only keeper (review 1, item 4): nothing stored here stands in
                if lab_config is None:
                    row.update(text="", altered=False, source="none", reset=False)
                else:
                    mine = d["generated"].get(n) == _sha(lab_config)
                    raw = isinstance(lab_config, bytes)      # not UTF-8: kept as its bytes, shown, never written back from here
                    row.update(text=lab_config.decode("utf-8", "replace") if raw else lab_config, altered=not mine,
                               source="generator" if mine else "lab", reset=bool(default) and not mine and not raw)
                    if raw:
                        row.update(editable=False, binary=True, b64=base64.b64encode(lab_config).decode())
                row["default"] = default
                out.append(row)
                continue
            if n in d["altered"]:
                row.update(text=d["altered"][n], altered=True, source="yours", reset=True, planned=n in d["plan"])
            elif n in d["plan"]:
                row.update(text=d["plan"][n], altered=False, source="generator", reset=False)
            else:
                row.update(text=default, altered=False, source="type", reset=False)
            out.append(row)
        names = {f["name"] for f in out}
        for n, text in sorted(d["altered"].items()):
            if n not in names:
                out.append({"name": n, "how": None, "path": None, "editable": True, "max_bytes": max(LIMITS.values()),
                            "lab_config": False, "argv": [], "text": text, "altered": True, "source": "yours", "orphan": True,
                            "reset": True})                      # it can go (a copy is kept first): never stuck (review 2, item 3)
        return out

    def put(self, lab_id, node, t, name, text):
        """The user's own text for one file: marked altered (size and characters checked first)."""
        f = next((x for x in declared(t) if x["name"] == name), None)
        if f is None:
            raise Refused(f"this device's type takes no day-0 file named {name}")
        if not f["editable"]:
            raise Refused(f"{name} is made from the device itself and cannot be edited")
        check(f, text)
        with self.lock:
            d = self._load(lab_id, node)
            if not f["lab_config"]:                  # a lab_config file lives in the lab file alone (the caller writes it there)
                d["altered"][name] = text
            d["generated"].pop(name, None)
            if f["lab_config"]:
                d["plan"].pop(name, None)
            self._save(lab_id, node, d)
        return f

    def reset(self, lab_id, node, name):
        """Back to the type's (or the generator's plan): the user's text for that file goes."""
        with self.lock:
            d = self._load(lab_id, node)
            had = d["altered"].pop(name, None) is not None
            self._save(lab_id, node, d)
        return had

    def plan(self, lab_id, plans):
        """The generator's output {node: {name: text}}: what an unaltered file follows. An altered file is never touched
        (it keeps winning); -> {node: [names kept because the user changed them]}."""
        kept = {}
        with self.lock:
            for node, files in plans.items():
                d = self._load(lab_id, node)
                for name, text in files.items():
                    if name in d["altered"]:
                        kept.setdefault(int(node), []).append(name)
                    d["plan"][name] = text
                self._save(lab_id, node, d)
        return kept

    def generated(self, lab_id, node, name, text):
        """twinax's generator wrote `text` as the lab's own startup config of the node: it follows the generator while it
        stays exactly that (an edit anywhere makes it the user's)."""
        with self.lock:
            d = self._load(lab_id, node)
            d["generated"][name] = _sha(text)            # only the hash: the lab file keeps the text (review 1, item 4)
            self._save(lab_id, node, d)

    def altered(self, lab_id, node, name):
        """Did the user write this file of the device?"""
        return name in self._load(lab_id, node)["altered"]

    def is_generated(self, lab_id, node, name, text):
        return text is not None and self._load(lab_id, node)["generated"].get(name) == _sha(text)

    def delivery(self, lab_id, node, t, name="", lab_config=None, config_on=True):
        """What the launch spec carries: {"files": [{name, how, path, text, argv}], "disk": {...}} or None. The lab's own
        startup config goes only where the node is set to start with it (config="1")."""
        rows = []
        for f in self.files(lab_id, node, t, name, lab_config):
            if f.get("orphan") or not f["text"]:
                continue
            if f["lab_config"] and not config_on:
                continue
            row = {k: f[k] for k in ("name", "how", "path", "text", "argv")}
            if f.get("b64"):
                row["b64"] = f["b64"]                    # the lab's bytes exactly, not their display
            rows.append(row)
        if not rows:
            return None
        return {"files": rows, **({"disk": disk_of(t)} if any(r["how"] == "disk" for r in rows) else {})}

    def forget(self, lab_id, node=None):
        """A removed lab (or node): its day-0 files go with it."""
        if not LAB_OK.match(str(lab_id)):
            return
        with self.lock:
            if node is None:
                shutil.rmtree(os.path.join(self.root, str(lab_id)), ignore_errors=True)
            else:
                try:
                    os.unlink(self._path(lab_id, node))
                except OSError:
                    pass

    def keep_aside(self, lab_id, node, name, text):
        """A text about to be replaced at the user's request (back to the type's): kept first in
        <lab>/deleted/<node>-<file>-<time>.txt. -> its path."""
        import time
        d = os.path.join(self.root, str(lab_id), "deleted")
        if not LAB_OK.match(str(lab_id)) or not NAME_OK.match(str(name)):
            raise Refused("bad lab id or file name")
        with self.lock:
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, f"{int(node)}-{name}-{time.strftime('%Y%m%d-%H%M%S')}.txt")
            n = 1
            while os.path.exists(p):
                p, n = p[:-4] + f".{n}.txt", n + 1
            durable.write(p, text if isinstance(text, bytes) else str(text).encode("utf-8"))
        return p

    def set_aside(self, lab_id, node):
        """A deleted node: its file leaves the node's place (a new device with that number starts clean) and is kept in
        <lab>/deleted/<node>-<time>.json, so nothing the user wrote is destroyed by a delete."""
        import time
        with self.lock:
            p = self._path(lab_id, node)
            if os.path.exists(p):
                d = os.path.join(os.path.dirname(p), "deleted")
                os.makedirs(d, exist_ok=True)
                os.replace(p, os.path.join(d, f"{int(node)}-{time.strftime('%Y%m%d-%H%M%S')}.json"))
                return True
        return False

    def copy(self, old_id, new_id, nodes=None):
        """A cloned or imported lab gets its devices' day-0 files (same node numbers), so nothing the user wrote is lost
        with the new id. `nodes` = only these node numbers (an import: the nodes that are still the same device, review 2
        item 5). Never over files the new lab already has; set-aside ones stay with the old lab. -> node numbers copied."""
        if not (LAB_OK.match(str(old_id)) and LAB_OK.match(str(new_id))) or old_id == new_id:
            return []
        src, dst = os.path.join(self.root, str(old_id)), os.path.join(self.root, str(new_id))
        with self.lock:
            if not os.path.isdir(src) or os.path.exists(dst):
                return []
            have = sorted(int(f[:-5]) for f in os.listdir(src) if f.endswith(".json") and f[:-5].isdigit())
            take = [n for n in have if nodes is None or n in set(int(x) for x in nodes)]
            if not take:
                return []
            os.makedirs(dst)
            try:
                for n in take:
                    shutil.copy2(os.path.join(src, f"{n}.json"), os.path.join(dst, f"{n}.json"))
            except OSError:                      # a full disk: half a copy read as "nothing written" and kept a later one away
                shutil.rmtree(dst, True)
                raise
        return take

    def copy_node(self, lab_id, src, dst):
        """A duplicate of a device gets the texts written for it. The new device's number holds nothing yet."""
        with self.lock:
            self._save(lab_id, dst, self._load(lab_id, src))

    def texts(self, lab_id, node):
        """The user's own day-0 texts of one device ({file: text}), and the planner's where the user has none, for the lab's
        export file: each device carries its own (review 2, item 1; names are not unique). The rest follows the types."""
        d = self._load(lab_id, node)
        return {**d["plan"], **d["altered"]}

    def replace(self, lab_id, node, t, texts):
        """A config set applied: the device's own texts become exactly these (none: its type's again). One that goes is kept
        aside first, as "Back to its type's" does. -> [sentence per text its type does not take now]."""
        by, refused, new = {f["name"]: f for f in declared(t)}, [], {}
        for name, text in sorted((texts or {}).items()):
            f = by.get(str(name))
            try:
                if f is None or f["lab_config"] or not f["editable"]:
                    raise Refused(f"its type takes no file named {name}")
                check(f, text)
                new[name] = text
            except Refused as e:
                refused.append(str(e))
        old = self.texts(lab_id, node)
        if old != new:
            for name, text in old.items():
                if new.get(name) != text:
                    self.keep_aside(lab_id, node, name, text)
            with self.lock:
                self._save(lab_id, node, {**self._load(lab_id, node), "plan": {}, "altered": new})
        return refused

    def restore(self, lab_id, node, t, texts):
        """One imported device's own texts back on it, each checked against its new type as a save is (size, characters,
        the file must be one its type takes). Never over a text it has. -> (restored names, [(name, why refused)])."""
        ok, refused = [], []
        if not isinstance(texts, dict):
            return ok, refused
        by = {f["name"]: f for f in declared(t)}
        with self.lock:
            d = self._load(lab_id, node)
            for name, text in sorted(texts.items()):
                f = by.get(str(name))
                try:
                    if f is None:
                        raise Refused(f"its type takes no day-0 file named {name}")
                    if f["lab_config"] or not f["editable"]:
                        raise Refused(f"{name} is not a file the user keeps here")
                    check(f, text)
                except Refused as e:
                    refused.append((str(name), str(e)))
                    continue
                if name not in d["altered"]:
                    d["altered"][name] = text
                    ok.append(name)
            self._save(lab_id, node, d)
        return ok, refused

    def labs(self):
        try:
            return sorted(x for x in os.listdir(self.root) if LAB_OK.match(x))
        except OSError:
            return []


def export_nodes(st, lab_id, nodes, ids):
    """A topology export's node entries (`ids`: each one's node number, in the same order) get their own `day0` texts,
    on their own entry. -> how many files."""
    n = 0
    for e, nid in zip(nodes, ids):
        try:
            got = st.texts(lab_id, int(nid))
        except (TypeError, ValueError):
            continue
        if got:
            e["day0"] = got
            n += len(got)
    return n


def import_nodes(st, lab_id, topo_nodes, made, type_of):
    """A topology import: `made` is built in the order of `topo_nodes` (one node made per entry, or the import failed),
    so each device's texts go back by position, never by name. -> {"restored": n, "refused": [{node, file, why}]}."""
    out = {"restored": 0, "refused": []}
    for e, m in zip(topo_nodes, made):
        texts = (e or {}).get("day0") if isinstance(e, dict) else None
        if not texts:
            continue
        ok, bad = st.restore(lab_id, int(m["id"]), type_of(e), texts)
        out["restored"] += len(ok)
        out["refused"] += [{"node": m.get("name"), "file": f, "why": why} for f, why in bad]
    return out


_store = None


def store():
    """The master's one store (core.DATA/engine/day0)."""
    global _store
    if _store is None:
        import core
        _store = Store(os.path.join(core.DATA, "engine", "day0"))
    return _store

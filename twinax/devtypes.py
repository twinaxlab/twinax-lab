"""Device types: what twinax knows about a kind of device, as data (engine spec, section 4).

Three layers, merged by one loader. generated = derived from a device template (rebuilt when the template changes);
shipped = twinax's own knowledge (twinax/devtypes/<id>.json); local = the fields altered on this installation (a field
present there IS the altered mark and is never overwritten). Effective type = generated, then shipped, then local.
resolve() is the one place that turns type + image + node into what a machine is told to run; members never see a type.
Templates are only read: their run options stay in the template.
"""
import copy, hashlib, json, logging, os, re, tempfile, threading, time

import clusterspec

HERE = os.path.dirname(os.path.abspath(__file__))
SHIPPED = os.path.join(HERE, "devtypes")
ID_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,80}$")
KINDS = ("router", "switch", "host", "firewall", "service")
# which kind a template most likely is, from the words the template uses for it (icon and description); a shipped file overrides
KIND_WORDS = (("firewall", ("firewall", "asa", "forti", "palo", "checkpoint", "pfsense", "sophos", "srx", "ftd")),
              ("switch", ("switch", "nexus", "nxos", "l2")), ("router", ("router", "ios", "xr", "junos", "vyos", "mikrotik")),
              ("host", ("pc", "desktop", "server", "linux", "windows", "docker", "host")))


def merge(*layers):
    """Deep merge, later layers win; dicts merge key by key, everything else (lists too) is replaced whole."""
    out = {}
    for layer in layers:
        for k, v in (layer or {}).items():
            out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def _paths(d, pre=""):
    for k, v in sorted(d.items()):
        if isinstance(v, dict) and v:
            yield from _paths(v, f"{pre}{k}.")
        else:
            yield pre + k


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _write(path, data):
    """Whole file or nothing: two writers at once never leave half a file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


class Store:
    def __init__(self, data_dir, shipped_dir=SHIPPED):
        self.shipped, self.gen, self.local = shipped_dir, os.path.join(data_dir, "types", "generated"), os.path.join(data_dir, "types", "local")
        self.images = os.path.join(data_dir, "images")
        self.lock = threading.Lock()

    def _file(self, base, tid):
        return os.path.join(base, tid + ".json") if ID_OK.match(str(tid)) else None

    def ids(self):
        found = set()
        for base in (self.gen, self.shipped, self.local):
            try:
                found |= {f[:-5] for f in os.listdir(base) if f.endswith(".json") and ID_OK.match(f[:-5])}
            except OSError:
                pass
        return sorted(found)

    def layers(self, tid):
        return {name: (_read(p) if p else None) for name, p in (("generated", self._file(self.gen, tid)), ("shipped", self._file(self.shipped, tid)),
                                                               ("local", self._file(self.local, tid)))}

    def get(self, tid):
        L = self.layers(tid)
        if not any(L.values()):
            return None
        return {**merge(L["generated"], L["shipped"], L["local"]), "id": tid}

    def altered(self, tid):
        return list(_paths(self.layers(tid)["local"] or {}))

    def set_local(self, tid, path, value):
        """Alter one field (dotted path) on this installation; it then wins over every shipped update."""
        p = self._file(self.local, tid)
        keys = [k for k in str(path).split(".") if k]
        if not p or not keys:
            raise ValueError("bad type id or field")
        with self.lock:
            d = _read(p) or {}
            cur = d
            for k in keys[:-1]:
                if not isinstance(cur.get(k), dict):
                    cur[k] = {}
                cur = cur[k]
            cur[keys[-1]] = value
            _write(p, d)

    def unset_local(self, tid, path):
        """Give a field back to the shipped value."""
        p = self._file(self.local, tid)
        keys = [k for k in str(path).split(".") if k]
        if not p or not keys:
            return
        with self.lock:
            d = _read(p) or {}
            chain, cur = [], d
            for k in keys[:-1]:
                if not isinstance(cur.get(k), dict):
                    return
                chain.append((cur, k)); cur = cur[k]
            cur.pop(keys[-1], None)
            for parent, k in reversed(chain):          # no empty shells left behind: an empty dict would read as "altered"
                if not parent[k]:
                    del parent[k]
            if d:
                _write(p, d)
            else:
                try:
                    os.unlink(p)
                except OSError:
                    pass


# ---------------------------------------------------------------- generated layer
def _kind(tpl, tid):
    words = " ".join(str(tpl.get(k) or "") for k in ("icon", "description", "name")).lower() + " " + tid.lower()
    for kind, keys in KIND_WORDS:
        if any(re.search(rf"(?<![a-z]){re.escape(k)}", words) for k in keys):
            return kind
    return "host"


def _num(v, default=0):
    m = re.match(r"\s*\d+", str(v if v is not None else ""))
    return int(m.group(0)) if m else default


def from_template(tid, tpl, fingerprint, path):
    """The parts of a type that follow from its template. Run options are deliberately not here."""
    ifs = {"default": _num(tpl.get("ethernet"), 1)}
    if tpl.get("eth_name"):
        ifs["names"] = [str(x) for x in tpl["eth_name"]] if isinstance(tpl["eth_name"], list) else [str(tpl["eth_name"])]
    if tpl.get("eth_format"):
        ifs["rule"] = str(tpl["eth_format"])
    return {"source": {"template": path, "fingerprint": fingerprint}, "node_type": str(tpl.get("type") or ""), "kind": _kind(tpl, tid),
            "label": str(tpl.get("description") or tid), "interfaces": ifs, "console": {"kind": str(tpl.get("console") or "telnet")},
            "limits": {"ram": _num(tpl.get("ram")), "cpu": _num(tpl.get("cpu"))}}


def generate_defs(store, names, get):
    """Where no templates exist: one generated type per twinax definition (`get(name)` -> the template-shaped
    dict devdefs.get gives), so every family has its kind and port names for the engine API, not only the ones with a
    shipped type file (second pass 12-08, P-28). Same fingerprint rule as generate. -> {"written", "unchanged", "errors"}."""
    res = {"written": [], "unchanged": [], "errors": {}}
    for tid in names:
        if not ID_OK.match(tid):
            continue
        out, path = store._file(store.gen, tid), f"devices/{tid}.yaml"
        try:
            tpl = get(tid)
            if not isinstance(tpl, dict):
                raise ValueError("no definition")
            tpl = {k: v for k, v in tpl.items() if k != "options"}
            fp = hashlib.sha256(json.dumps(tpl, sort_keys=True, default=str).encode()).hexdigest()
        except Exception as e:
            res["errors"][tid] = str(e)[:200]
            continue
        old = _read(out) or {}
        if (old.get("source") or {}).get("fingerprint") == fp and (old.get("source") or {}).get("template") == path:
            res["unchanged"].append(tid)
            continue
        gen = from_template(tid, tpl, fp, path)
        with store.lock:
            _write(out, gen)
        res["written"].append(tid)
    return res


def generate(store, template_dirs, load=None):
    """One generated type per template (the first folder that has a template wins: the CPU maker's folder first).
    A template whose fingerprint did not change is left alone. -> {"written", "unchanged", "errors"}."""
    if load is None:
        import yaml
        load = yaml.safe_load
    res, seen = {"written": [], "unchanged": [], "errors": {}}, set()
    for d in template_dirs:
        try:
            names = sorted(f for f in os.listdir(d) if f.endswith(".yml"))
        except OSError:
            continue
        for f in names:
            tid = f[:-4]
            if tid in seen or not ID_OK.match(tid):
                continue
            seen.add(tid)
            path, out = os.path.join(d, f), store._file(store.gen, tid)
            try:
                with open(path, "rb") as fh:
                    raw = fh.read()
            except OSError as e:
                res["errors"][tid] = str(e)
                continue
            fp = hashlib.sha256(raw).hexdigest()
            old = _read(out) or {}
            if (old.get("source") or {}).get("fingerprint") == fp and (old.get("source") or {}).get("template") == path:
                res["unchanged"].append(tid)
                continue
            try:
                tpl = load(raw.decode("utf-8", "replace"))
                if not isinstance(tpl, dict):
                    raise ValueError("not a mapping")
                gen = from_template(tid, tpl, fp, path)
            except Exception as e:                    # what can be said without reading it: where it came from and why it is thin
                res["errors"][tid] = str(e)[:200]
                gen = {"source": {"template": path, "fingerprint": fp, "error": str(e)[:200]}}
            with store.lock:
                _write(out, gen)
            res["written"].append(tid)
    return res


# ---------------------------------------------------------------- interface names
def iface_names(t, count):
    """The real names of a type's first `count` interfaces: the listed names, then the rule, then eth<n>."""
    ifs = (t or {}).get("interfaces") or {}
    names = [str(x) for x in ifs.get("names") or []][:count]
    rule, group = str(ifs.get("rule") or ""), int(ifs.get("group") or 0)
    for i in range(len(names), count):
        if "{slot}" in rule or "{port}" in rule:
            names.append(rule.replace("{slot}", str(i // group if group else 0)).replace("{port}", str(i % group if group else i)))
        elif re.search(r"\{0(-\d+)?\}", rule):
            names.append(re.sub(r"\{0(-\d+)?\}", str(i), rule))
        elif re.search(r"\{1(-\d+)?\}", rule):
            names.append(re.sub(r"\{1(-\d+)?\}", str(i + 1), rule))
        else:
            names.append(f"eth{i}")
    return names


# ---------------------------------------------------------------- the resolver
def type_of(store, node):
    """The effective type of a lab node: by its template name; a node whose template has no type file still gets one
    built from the node itself, so nothing fails to start for lack of twinax knowledge."""
    tid = str(node.get("template") or node.get("type") or "")
    t = store.get(tid) if store and ID_OK.match(tid) else None
    return t or {"id": tid, "node_type": str(node.get("type") or ""), "kind": "host", "builder": "auto"}


# The ways a type may ask twinax's builder to limit its devices (engine plan 5a, Task 4 / proof T7). Absent = as before:
# a hard memory wall at RAM + overhead and a CPU quota of the vCPUs + 1. Each other way is adopted per type only after the
# gate shows it is not worse on any axis.
LIMIT_WAYS = {"memory": ("max", "high"),      # high: throttled at RAM + overhead (MemoryHigh), killed only at twice that
              "cpu_share": ("quota", "weight")}   # weight: no ceiling, a share of the machine when it is busy (CPUWeight)


def readiness_pattern(t, builder):
    """The type's readiness line on this builder, or None. `readiness.builders` (optional) names the builders where the
    line can be seen: a VPCS that a builder starts under its own wrapper prints its prompt before anyone can be connected to it, so there
    it has none (readiness unknown, never "pending" for ever)."""
    r = (t or {}).get("readiness") or {}
    only = r.get("builders")
    if isinstance(only, list) and builder not in only:
        return None
    return r.get("pattern") or None


def builder_for(t, member, verdict=None):
    """The builder that runs this type on `member`: always "twinax", the agent's, on every machine this server included
    (Part 8). A type's old `builder` field and the gate's verdict no longer choose another one."""
    return "twinax"


def port_count(store, node):
    """How many ports a device has: its node's count, else its type's default (never 1, never the type's maximum). The one
    rule for the start, every refresh of a running device's ports, and the cabling check (review 1 of part 6, item 8).
    A built-in switch counts as its builder does (l6f_switches.port_count: `serial` for Frame Relay and ATM, at most 64):
    one rule, never two counts of one switch (full review 12-06, C18)."""
    import l6f_switches
    if str(node.get("type") or "") in l6f_switches.INFO:
        return l6f_switches.port_count(node)
    t = type_of(store, node)
    return clusterspec._int(node.get("ethernet"), 0) or clusterspec._int((t.get("interfaces") or {}).get("default"), 0) or 1


def counted_view(store, view):
    """The lab view with every node's port count filled in by port_count (a node without one gets its type's default)."""
    nodes = view.get("nodes") or {}
    import l6f_switches                                 # a built-in switch is counted by its own rule (port_count), never as given:
    own = lambda n: str(n.get("type") or "") in l6f_switches.INFO       # a Frame Relay or ATM switch has no Ethernet port at all
    eth = lambda n: "0" if str(n.get("type") or "") in l6f_switches.SERIAL else str(port_count(store, n))   # (its spec's ports: [])
    if all(clusterspec._int(n.get("ethernet"), 0) and not own(n) for n in nodes.values()):
        return view
    return {**view, "nodes": {nid: n if clusterspec._int(n.get("ethernet"), 0) and not own(n) else {**n, "ethernet": eth(n)}
                              for nid, n in nodes.items()}}


def resolve(store, lab_uuid, view, nid, tenant, tpl, console_port, placement, addr_of, files_of, running=None, also=None, day0=None):
    """type + image + node -> the launch spec. A member-bound device: exactly clusterspec.build() plus an `engine` block.
    A master-bound device: the node facts and the same `engine` block.
    `day0` (day0files.Store.delivery): the device's day-0 files; carried as `day0` to twinax's builder, which gives them to
    the device only at its first boot (no disk of its own yet)."""
    node = (view.get("nodes") or {}).get(int(nid))
    if not node:
        raise clusterspec.SpecError(f"no node {nid} in this lab")
    member = placement.get(str(int(nid)), placement.get(int(nid), clusterspec.MASTER)) or clusterspec.MASTER
    t = type_of(store, node)
    eth = port_count(store, node)
    engine = {"type": t["id"], "kind": t.get("kind"), "builder": builder_for(t, member), "machine": member,
              "interfaces": iface_names(t, eth), "readiness": readiness_pattern(t, builder_for(t, member)),
              "login_family": ((t.get("login") or {}).get("family") or None),
              "graceful": bool((t.get("limits") or {}).get("graceful")),     # the guest honours the power button: asked before a stop
              **{k: v for k, v in (("memory", (t.get("limits") or {}).get("memory")), ("cpu_share", (t.get("limits") or {}).get("cpu_share")))
                 if v in LIMIT_WAYS[k]}}                                    # how twinax's builder limits it (unit_command), when the type says
    if member != clusterspec.MASTER:
        view = counted_view(store, view)                           # every node's count as its start has it (port_count)
        spec = clusterspec.build(lab_uuid, view, nid, tenant, tpl, console_port, placement, addr_of, files_of, running, also)
        import l6d_multivm                                         # a Nokia node's card line; a node of several VMs, its parts (L6d)
        spec = l6d_multivm.finish(spec, view, nid, tenant, tpl, files_of)
    else:
        spec = {"lab": lab_uuid, "node": int(nid), "name": str(node.get("name") or f"node{nid}"), "type": node.get("type"),
                "image": str(node.get("image") or ""), "cpu": clusterspec._int(node.get("cpu"), 0), "ram": clusterspec._int(node.get("ram"), 0),
                "ethernet": eth, "console": str(node.get("console") or "telnet"), "console_port": int(console_port)}
    if day0 and member != clusterspec.MASTER:
        spec["day0"] = day0
    if isinstance(spec.get("ctr"), dict):
        spec["ctr"] = container_of(t, spec["ctr"])
    return {**spec, "engine": engine}


ENV_OK = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def container_of(t, ctr):
    """A container device's run block with its type's `container` block on top: `cmd` replaces the image's own (an image
    imported from a tar file, like cEOS-lab, has none), `env` lines come before the image's (first one wins in
    ctr.config), `init: true` = its first process is a full init (systemd): the agent gives it what that needs."""
    c = (t or {}).get("container")
    if not isinstance(c, dict):
        return ctr
    out = dict(ctr)
    cmd = c.get("cmd")
    if isinstance(cmd, list) and cmd and all(isinstance(a, str) and a for a in cmd):
        out["cmd"] = list(cmd)
    env = [x for x in c.get("env") or [] if isinstance(x, str) and ENV_OK.match(x)] if isinstance(c.get("env"), list) else []
    if env:
        out["env"] = env + list(ctr.get("env") or [])
    if c.get("init") is True:
        out["init"] = True
    return out


def _image_path(store, type_id, image):
    if not (ID_OK.match(str(type_id)) and image and ID_OK.match(str(image).replace(":", "_").replace("/", "_"))):
        return None
    return os.path.join(store.images, type_id, str(image).replace(":", "_").replace("/", "_") + ".json")


# ---------------------------------------------------------------- the builder gate (engine spec, section 15)
# Each image's record keeps the gate runs of each builder: {"builder", "median", "noise", "runs", "machine", "date"}
# (start to ready, seconds, as the bench measured it). `auto` follows the last run of each builder: twinax's builder is
# chosen when it was not worse than the other's beyond the larger of 5 % and the measured noise, as every gate axis is judged.
GATE_KEEP = 20                # rows kept per image (the newest)
GATE_MARGIN = 0.05


def read_image_record(store, type_id, image):
    """The record of an image as it is (never made here), or None."""
    path = _image_path(store, type_id, image)
    return _read(path) if path else None


GATE_RUNS = 7                 # the fewest runs a builder's gate row needs before it counts (engine spec, section 15)
GATE_AXES = ("median", "p99", "worst")   # start to ready, seconds: the tail decides, never the median alone


def gate_verdict(rec):
    """"twinax" | "eve" | None from an image record. None while either builder has no counting row (at least GATE_RUNS runs,
    every axis measured). "twinax" only when twinax's builder is not worse than the other's on any axis beyond the larger of 5 % and
    the measured noise."""
    last = {}
    for row in (rec or {}).get("gates") or []:
        if isinstance(row, dict) and row.get("builder") in ("eve", "twinax") and int(row.get("runs") or 0) >= GATE_RUNS \
                and all(isinstance(row.get(a), (int, float)) for a in GATE_AXES):
            last[row["builder"]] = row                           # rows are in the order they were added: the last one counts
    if "eve" not in last or "twinax" not in last:
        return None
    eve, twinax = last["eve"], last["twinax"]
    noise = max(float(eve.get("noise") or 0), float(twinax.get("noise") or 0))
    worse = [a for a in GATE_AXES if float(twinax[a]) > float(eve[a]) + max(GATE_MARGIN * float(eve[a]), noise)]
    return "eve" if worse else "twinax"


def add_gate(store, type_id, image, row, files_of=lambda kind, image: [], kind="qemu"):
    """Record one gate run of one builder for an image: median, p99 and worst of start to ready (seconds), and how many
    runs they come from. -> the record, or None for a bad type or image name."""
    if row.get("builder") not in ("eve", "twinax"):
        raise ValueError("builder is eve or twinax")
    try:
        axes = {a: round(float(row[a]), 3) for a in GATE_AXES}
    except (KeyError, TypeError, ValueError):
        raise ValueError("median, p99 and worst are the measured start to ready, in seconds")
    if not axes["median"] <= axes["p99"] <= axes["worst"]:
        raise ValueError("median <= p99 <= worst")
    clean = {"builder": row["builder"], **axes, "noise": round(float(row.get("noise") or 0), 3),
             "runs": int(row.get("runs") or 0), "machine": str(row.get("machine") or "")[:60],
             "date": str(row.get("date") or time.strftime("%Y-%m-%d %H:%M"))[:32]}
    if image_record(store, type_id, image, files_of, kind) is None:
        return None
    path = _image_path(store, type_id, image)
    with store.lock:
        rec = _read(path) or {}
        rec["gates"] = ((rec.get("gates") or []) + [clean])[-GATE_KEEP:]
        _write(path, rec)
    return rec


def image_record(store, type_id, image, files_of, kind="qemu"):
    """Create (once) or read the record of an image: its files, its version, its QEMU pin and gate records."""
    path = _image_path(store, type_id, image)
    if not path:
        return None
    rec = _read(path)
    if rec is None:
        try:
            files = [{"file": f, "size": s} for f, s in sorted(files_of(kind, image))]
        except Exception:
            files = []
        m = re.search(r"[-:]([^-:][^:]*)$" if ":" in str(image) else r"^[^-]+-(.+)$", str(image))     # <template>-<version>, or <name>:<tag>
        rec = {"image": image, "files": files, "version": m.group(1) if m else None, "pin": None, "gates": []}
        try:
            with store.lock:
                _write(path, rec)
        except OSError:
            logging.exception("image record not written for %s", image)
    return rec

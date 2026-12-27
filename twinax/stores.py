#!/usr/bin/env python3
"""Every store twinax keeps on a machine, which code reads which of its formats, and how a rollback keeps it readable.

A rollback puts older code back over data that newer code may have written. Nothing of the user's is ever deleted: a store
the older code cannot read is brought back to the format it read (from a census taken just before the deploy) and the newer
file is kept beside it byte for byte (`<file>.v<n>`); a redeploy of the newer code puts it back (`up`). A store the older
code ignores or reads as it is stays in place.

    stores.py census [--root /] [--side master|agent|all]     JSON on stdout: {store: {"format", "files"}}
    stores.py down --to CENSUS.json [--root /] [--side ...]    back to the census's formats; prints what it did (JSON)
    stores.py up [--root /] [--side ...]                       after a redeploy: what a rollback kept aside goes back
    stores.py table                                            the format table (markdown), for the reports

stdlib only; also run on members (sent over ssh by tools/deploy/node.py), where no twinax master is installed.
"""
import glob, importlib.util, json, os, re, shutil, subprocess, sys, tempfile, time
import durable                  # its renames reach the disk whole, also run on its own (LF-12)

# Code versions named in the table (what each one is, so a reader of a report knows which deploy it means).
CODE = {
    "0.7.0": "master as deployed 2026-11-27 14:28, agent 0.7.0 (before step 5c)",
    "5c": "step 5a + 5c (deploy package of 2026-11-28, agent 0.7.1)",
    "reserve": "the host reserve, the memory wall for labs (in the same package of 2026-11-28)",
    "6": "step 6, the link object",
    "8": "step 8, drift gate and rollback (this file)",
    "7": "step 7, day-0 files, the palette, shipped light types",
}


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except OSError:
        return None
    except ValueError:
        return "bad"


def _atomic_json(path, doc):
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".stores-")
    with os.fdopen(fd, "w") as f:
        json.dump(doc, f)
    os.replace(tmp, path)


def _aside(path, tag, stamp):
    """A free name beside `path` for a kept copy: <path>.<tag>, else <path>.<tag>.<stamp>[.<n>]. Never one that exists."""
    p = f"{path}.{tag}"
    if not os.path.lexists(p):
        return p
    p = f"{path}.{tag}.{stamp}"
    n = 1
    while os.path.lexists(p):
        p, n = f"{path}.{tag}.{stamp}.{n}", n + 1
    return p


# ------------------------------------------------------------------ the stores
# Each: name, side (master: the twinax service's machine; agent: every machine with an agent, the master's own included),
# path (relative to the root, a glob for a folder of files), formats {n: what writes it}, older ("reads": older code reads
# the newer format as it is; "ignores": older code never opens it; "breaks": older code fails on it), and for "breaks"
# a `down(root, path, have, want, stamp)` and an `up(root, path, stamp)`.

def _measure_format(path):
    d = _read_json(path)
    if d is None:
        return None
    if d == "bad" or not isinstance(d, dict):
        return "bad"
    return d["v"] if isinstance(d.get("v"), int) and isinstance(d.get("rows"), dict) else 1


def _measure_down(path, have, want, stamp):
    """Format 2 -> 1: the rows (what format 1 is: {key: row}) without the ready marks, which only stop a figure being added
    twice. The format-2 file is kept as `.v2`. Absent before the deploy: the file goes aside whole and older code starts it."""
    if have != 2 or want == 2:
        return []
    doc = _read_json(path)
    kept = _aside(path, "v2", stamp)
    shutil.copy2(path, kept)
    if want is None:
        os.unlink(path)
        return [f"kept {os.path.basename(kept)}; absent before the deploy, so older code starts its own"]
    _atomic_json(path, doc["rows"])
    return [f"kept {os.path.basename(kept)}; wrote format 1 with the same {len(doc['rows'])} rows"]


def _measure_up(path, stamp):
    """A rollback kept `.v2`: it goes back. What older code wrote meanwhile (format 1, whose rows newer code never reads)
    is kept as `.v1.<stamp>`."""
    kept = path + ".v2"
    if not os.path.exists(kept):
        return []
    now = _measure_format(path)
    if now == 2:
        return [f"{os.path.basename(kept)} left aside: {os.path.basename(path)} is format 2 already"]
    out = []
    if now is not None:
        old = _aside(path, "v1", stamp)
        os.replace(path, old)
        out.append(f"format {now} written meanwhile kept as {os.path.basename(old)}")
    os.replace(kept, path)
    return out + [f"{os.path.basename(kept)} back as {os.path.basename(path)}"]


def _pins_master_format(path):
    if os.path.isdir(os.path.join(path, "maps")):
        return 2
    if os.path.isdir(os.path.join(path, "peers")) or os.path.exists(os.path.join(path, "peers")):
        return 1
    # no pins (a reboot clears them, 12-03): the format the code in place writes, so an undo point taken after a reboot
    # still says what that code needs; never a HAND line for state the restored code makes itself
    top = path[: -len("sys/fs/bpf/twinax")] if path.endswith("sys/fs/bpf/twinax") else "/"
    for code in ("opt/twinax/cables.py",):
        try:
            with open(os.path.join(top, code)) as f:
                return 2 if 'PIN + "/maps"' in f.read() else None
        except OSError:
            continue
    return None


def _pins_master_down(path, have, want, stamp, root="/"):
    """Step 6 pins the cable program's maps under `maps/`; older code looks for `peers`. With no cable running (no
    data/cables.on) the pins hold nothing and go; with cables on, a running cable would lose its map: that one is said."""
    if have != 2 or want == 2:
        return []
    if any(os.path.exists(os.path.join(root, d, "cables.on")) for d in ("var/lib/twinax/data",)):
        return ["HAND: cables are on and the pins under sys/fs/bpf/twinax are step 6's: stop the cabled devices, then "
                "`rm -rf /sys/fs/bpf/twinax` and `systemctl restart twinax`"]
    shutil.rmtree(path, ignore_errors=True)
    return ["removed sys/fs/bpf/twinax (step 6 pins; no cable was on)"]


TAP_RX = re.compile(r"^\d+: (nt[0-9a-f]{12}|nt[0-9]+_[0-9]+)[:@]")
RUN = [lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=30)]   # tests put a stand-in here


def _twinax_taps(run):
    try:
        r = run(["ip", "-o", "link", "show"])
    except OSError:
        return []
    return [m.group(1) for m in (TAP_RX.match(l) for l in (r.stdout or "").splitlines()) if m]


def _cabled_taps(run):
    """twinax taps carrying an agent cable (tc ingress pref 49152): eBPF ones pin maps, `mirred` ones pin nothing."""
    out = []
    for t in _twinax_taps(run):
        try:
            r = run(["tc", "filter", "show", "dev", t, "ingress"])
        except OSError:
            continue
        if "pref 49152" in (r.stdout or ""):
            out.append(t)
    return out


def _pins_agent_format(path, run=None):
    return 1 if os.path.isdir(path) or _cabled_taps(run or RUN[0]) else None


def _pins_agent_down(path, have, want, stamp, run=None):
    """Step 6's agent cables: tc filters at ingress pref 49152 on twinax taps (both ways, eBPF and mirred) and pins under
    sys/fs/bpf/twinax-agent. Older agents know neither; the taps never left their bridge, so taking the filters off loses
    no frame path."""
    if have is None or want is not None:
        return []
    run = run or RUN[0]
    taps = _twinax_taps(run)
    for t in taps:
        run(["tc", "filter", "del", "dev", t, "ingress", "pref", "49152"])
    shutil.rmtree(path, ignore_errors=True)
    return [f"took the agent cables off {len(taps)} twinax tap(s); removed sys/fs/bpf/twinax-agent"]


def _wall_format(path):
    return 1 if os.path.exists(path) else None


RESERVE_AT = ("usr/lib/twinax-agent/reserve.py", "opt/twinax/agent/reserve.py")   # the agent's install, else the master's tree


def _wall_down(path, have, want, stamp, root="/", run=None):
    """The host reserve's memory wall (stack merge: part 8's rollback over the reserve). Code from before it reads device
    units only in system.slice, so a device left in twinaxlab.slice would be started a second time. With no device in the
    slice the wall is taken back by the newer code still on disk (reserve.undo, no off mark: a redeploy sets it again);
    with devices there, stopping them is the user's call: one HAND line with the reserve's own rollback order."""
    if have is None or want is not None:
        return []
    cg = os.path.join(root, "sys/fs/cgroup")
    mod = next((os.path.join(root, p) for p in RESERVE_AT if os.path.exists(os.path.join(root, p))), None)
    if mod is None:
        return ["HAND: the memory wall for labs is set but no reserve.py is installed to take it back: "
                "remove /etc/systemd/system/twinaxlab.slice*, the 50-twinax-reserve.conf drop-ins and /var/lib/twinax-reserve.json, "
                "then `systemctl daemon-reload`"]
    spec = importlib.util.spec_from_file_location("twinax_reserve_rollback", mod)
    r = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(r)
    busy = r.in_slice(cg)
    if busy:
        return [f"HAND: {len(busy)} device(s) run in the lab slice ({', '.join(busy)}) and older code reads only system.slice: "
                f"`twinax-agent reserve undo --stop-devices` (on the master `python3 /opt/twinax/agent/reserve.py undo "
                f"--stop-devices`), then start the devices on its `stopped` lines with twinax's start verb"]
    runner = run or RUN[0]

    def _run(cmd):
        p = runner(cmd)
        return getattr(p, "returncode", 0), (getattr(p, "stdout", "") or "")

    def _put(p, value):                                   # a kernel value it raised goes back (under the root in a test)
        with open(os.path.join(root, p.lstrip("/")), "w") as f:
            f.write(str(value))
    did = r.undo(run=_run, put=_put, state=path, root=cg, units=os.path.join(root, "etc/systemd/system"),
                 off=os.path.join(root, "var/lib/twinax-reserve.off"), mark=False)
    return [f"took the memory wall for labs back ({len(did)} item(s)): no device ran in the lab slice"]


LABS_S = 1500                   # under what its callers give the whole of it (l6g_update._down, deploy.py's rollback: 1800)


def _labs_format(path):
    """2: twinax's own YAML files; 1: only `.unl` labs; no lab at all: what the code in place will write. The same test of a
    file as labpath.foreign, written here because this file also runs where no master is installed."""
    if not os.path.isdir(path):
        return None
    try:                                                     # older code in place: `.unl`, whatever YAML file lies there
        with open(os.path.join(path[: -len("var/lib/twinax/labs")], "opt/twinax/labs.py"), encoding="utf-8") as f:
            new = "labconvert" in f.read()
    except OSError:
        new = None
    if new is False:
        return 1
    old = False
    for d, _, files in os.walk(path):
        for f in files:
            if f.startswith("."):
                continue
            old = old or f.endswith(".unl")
            if f.endswith(".yaml"):
                try:
                    with open(os.path.join(d, f), "rb") as fh:
                        if re.search(rb"^version:[ \t]*\d+(?:[ \t]+#.*|[ \t]*)\r?$", fh.read(65536), re.M):
                            return 2
                except OSError:
                    continue
    return 2 if new and not old else 1


def _labs_down(path, have, want, stamp, root="/", run=None):
    """The labs back to `.unl`, as they are now, by the newer code still on the disk (labconvert.py --back). Run again by newer
    code's next start, it makes them YAML again. A lab that cannot go back is one HAND line, and stops none of the others."""
    if have != 2 or want == 2:
        return []
    here = os.path.dirname(os.path.abspath(globals().get("__file__") or "stores.py"))      # (sent by deploy.py it has no file)
    code = next((p for p in (os.path.join(root, "opt/twinax/labconvert.py"), os.path.join(here, "labconvert.py")) if os.path.exists(p)), None)
    if not code:
        raise RuntimeError("the labs are YAML files and no labconvert.py is installed to bring them back")
    # every lab and every save point is read back and flushed to the disk: far past RUN's 30 s on a slow one (reviewer, ar28)
    r = (run or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=LABS_S)))([sys.executable, code, "--back", path, os.path.join(root, "var/lib/twinax/data")])
    said = (getattr(r, "stdout", "") or "").strip()
    if not said:                                             # it did not get to its end: nothing older goes in over this
        raise RuntimeError(f"the labs were not brought back: {(getattr(r, 'stderr', '') or '').strip()[-400:]}")
    return [said] + ["HAND: " + l for l in (getattr(r, "stderr", "") or "").strip().splitlines()]


STORES = [
    dict(name="labs", side="master", path="var/lib/twinax/labs", detect=_labs_format, formats={1: "before ar28 (.unl)", 2: "ar28 (.yaml)"},
         older="breaks", down=_labs_down, up=None,
         note="older code lists `.unl` files only, and would have the devices of a lab it does not see stopped; newer code "
              "makes them YAML again at its start"),
    dict(name="measure", side="master", path="var/lib/twinax/data/engine/measure.json", detect=_measure_format,
         formats={1: "0.7.0", 2: "5c, 6, 8"}, older="breaks", down=_measure_down, up=_measure_up,
         note="0.7.0 reads the file as its row table: it sees no figure in format 2 and GET /v1/measurements fails"),
    dict(name="wanted", side="master", path="var/lib/twinax/data/engine/wanted/*.json", formats={1: "0.7.0, 5c, 6, 8"}, older="reads",
         note="5a added interrupted(), a reader of the same entries"),
    dict(name="state", side="master", path="var/lib/twinax/data/engine/state/*", formats={1: "0.7.0, 5c, 6, 8"}, older="reads"),
    dict(name="links", side="master", path="var/lib/twinax/data/engine/links/*.json", formats={1: "6, 8"}, older="ignores",
         note="the link object's wanted state; 0.7.0 and 5c have no reader"),
    dict(name="order", side="master", path="var/lib/twinax/data/engine/order.json", formats={1: "5c, 6, 8"}, older="ignores",
         note="a setting (ordered start on/off, pace)"),
    dict(name="outside", side="master", path="var/lib/twinax/data/engine/outside/*.json", formats={1: "6, 8"}, older="ignores"),
    dict(name="udp-clouds", side="master", path="var/lib/twinax/data/engine/udp-clouds.json", formats={1: "8"}, older="ignores",
         note="which UDP tunnel clouds an administrator added, per lab; without it they stay closed"),
    dict(name="cable-program", side="master", path="var/lib/twinax/data/engine/cable-program", formats={1: "6, 8"}, older="ignores",
         note="a setting: which cable program loads"),
    dict(name="day0", side="master", path="var/lib/twinax/data/engine/day0/*", formats={1: "7"}, older="ignores",
         note="each device's day-0 files and their altered mark; older code reads the lab's startup config as before"),
    dict(name="palette-order", side="master", path="var/lib/twinax/data/engine/palette-order.json", formats={1: "7"}, older="ignores",
         note="the order the palette had when last opened"),
    dict(name="types", side="master", path="var/lib/twinax/data/engine/types/*/*.json", formats={1: "0.7.0, 5c, 6, 8"}, older="reads",
         note="later code adds optional keys (limits, readiness.builders); older code does not look at them"),
    dict(name="images", side="master", path="var/lib/twinax/data/engine/images/*/*.json", formats={1: "0.7.0, 5c, 6, 8"}, older="reads",
         note="`gates` existed (empty) in 0.7.0; later code fills it"),
    dict(name="ctr", side="master", path="var/lib/twinax/data/engine/ctr/*", formats={1: "0.7.0, 5c, 6, 8"}, older="reads"),
    dict(name="templates", side="master", path="var/lib/twinax/data/engine/templates/*.json", formats={1: "0.7.0, 5c, 6, 8"}, older="reads"),
    dict(name="events", side="master", path="var/lib/twinax/data/events.sqlite", formats={1: "0.7.0, 5c, 6, 8"}, older="reads"),
    dict(name="other-data", side="master", path="var/lib/twinax/data/*", formats={1: "0.7.0, 5c, 6, 8"}, older="reads",
         note="labs' twinax data, auth, policy, impairments, history, captures, cluster: no format change in steps 5a-8"),
    dict(name="cable-pins", side="master", path="sys/fs/bpf/twinax", kind="runtime", detect=_pins_master_format,
         formats={1: "0.7.0, 5c (peers)", 2: "6, 8 (maps)"}, older="breaks", down=_pins_master_down, up=None,
         note="kernel state, not user data: rebuilt by the code that runs"),
    dict(name="agent-state", side="agent", path="var/lib/twinax-agent/*.json", formats={1: "0.7.0, 0.7.1, 6, 8"}, older="reads",
         note="pairing, relay peers, sysctl restore values"),
    dict(name="link-values", side="agent", path="var/lib/twinax-agent/link-values.json", formats={1: "6, 8"}, older="ignores"),
    dict(name="device-dirs", side="agent", path="var/lib/twinax-agent/labs/*/*", formats={1: "0.7.0, 0.7.1, 6, 8"}, older="reads",
         note="overlays and wrapper files of the devices; never touched by a deploy or a rollback"),
    dict(name="console-index", side="agent", path="var/lib/twinax-console/*/*/index.json", formats={1: "0.7.0, 0.7.1, 6, 8"}, older="reads",
         note="5c adds a `late` key per boot; older recorders read the boots and leave unknown keys alone"),
    dict(name="console-late", side="agent", path="var/lib/twinax-console/*/*/boot-*.late", formats={1: "0.7.1, 6, 8"}, older="ignores",
         note="one small file per boot; an older recorder leaves it when it drops the boot"),
    dict(name="console-attached", side="agent", path="var/lib/twinax-console/attached.json", formats={1: "0.7.0, 0.7.1, 6, 8"}, older="reads",
         note="read as untyped JSON by both recorders"),
    dict(name="settings", side="agent", path="etc/twinax/*.json", formats={1: "6, 8"}, older="ignores",
         note="outside.json, cable.json: written by the user"),
    dict(name="agent-pins", side="agent", path="sys/fs/bpf/twinax-agent", kind="runtime",
         detect=_pins_agent_format, formats={1: "6, 8"}, older="breaks", down=_pins_agent_down, up=None,
         note="older agents leave a cable filter on a tap they do not know: taken off"),
    dict(name="lab-wall", side="agent", path="var/lib/twinax-reserve.json", kind="runtime", detect=_wall_format,
         formats={1: "reserve, 6, 8"}, older="breaks", down=_wall_down, up=None,
         note="code before the host reserve reads device units only in system.slice: taken back when no device runs in "
              "twinaxlab.slice, else one HAND line (stop them with `reserve undo --stop-devices`, start them again)"),
]
BY_NAME = {s["name"]: s for s in STORES}


def _files(root, s):
    p = os.path.join(root, s["path"])
    return sorted(x for x in glob.glob(p) if not os.path.basename(x).startswith("."))


def _sides(side):
    return ("master", "agent") if side in (None, "all") else (side,)


def census(root="/", side="all"):
    """{store: {"format": n | None (absent) | "bad", "files": count}} for the stores of `side` on this machine."""
    out = {}
    for s in STORES:
        if s["side"] not in _sides(side):
            continue
        if s.get("detect"):
            p = os.path.join(root, s["path"])
            f = s["detect"](p)
            out[s["name"]] = {"format": f, "files": 0 if f is None else 1}
        else:
            fs = _files(root, s)
            out[s["name"]] = {"format": max(s["formats"]) if fs else None, "files": len(fs)}
    return out


def down(to, root="/", side="all", stamp=None, run=None):
    """Bring every store whose older code breaks on its format back to the format of `to` (a census taken before the
    deploy). -> [{"store", "from", "to", "did": [...]}]; a "HAND: ..." line is something only a person can do safely."""
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    now = census(root, side)
    out = []
    for s in STORES:
        if s["side"] not in _sides(side) or s["older"] != "breaks" or s["name"] not in now:
            continue
        have = now[s["name"]]["format"]
        want = (to.get(s["name"]) or {}).get("format")
        if have in (None, "bad") or have == want:
            continue
        p = os.path.join(root, s["path"])
        kw = {"root": root} if s["name"] == "cable-pins" else {"run": run} if s["name"] == "agent-pins" else \
            {"root": root, "run": run} if s["name"] in ("lab-wall", "labs") else {}
        did = s["down"](p, have, want, stamp, **kw)
        if did:
            out.append({"store": s["name"], "from": have, "to": want, "did": did})
    return out


def up(root="/", side="all", stamp=None):
    """After the newer code is deployed again: what a rollback kept aside goes back."""
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    out = []
    for s in STORES:
        if s["side"] in _sides(side) and s.get("up"):
            did = s["up"](os.path.join(root, s["path"]), stamp)
            if did:
                out.append({"store": s["name"], "did": did})
    return out


def table():
    L = ["| Store | Where | Formats (code that writes and reads it) | Older code on a newer format | Rollback |", "|---|---|---|---|---|"]
    for s in STORES:
        fm = "; ".join(f"{n}: {w}" for n, w in sorted(s["formats"].items()))
        act = {"reads": "kept as it is", "ignores": "kept as it is (older code never opens it)",
               "breaks": "brought back to the format before the deploy, the newer one kept beside"}[s["older"]]
        if s.get("kind") == "runtime" and s["older"] == "breaks":
            act = "taken off when it did not exist before the deploy (kernel state, made again by the code that runs)"
        L.append(f"| {s['name']} ({s['side']}) | `/{s['path']}` | {fm} | {s['older']}{': ' + s['note'] if s.get('note') else ''} | {act} |")
    return "\n".join(L) + "\n\nCode versions: " + "; ".join(f"{k} = {v}" for k, v in CODE.items()) + ".\n"


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="stores.py")
    ap.add_argument("cmd", choices=["census", "down", "up", "table"])
    ap.add_argument("--root", default=os.environ.get("TWINAX_ROOT") or "/")
    ap.add_argument("--side", default="all", choices=["master", "agent", "all"])
    ap.add_argument("--to")
    ap.add_argument("--stamp")
    a = ap.parse_args(argv)
    if a.cmd == "census":
        print(json.dumps(census(a.root, a.side), sort_keys=True))
    elif a.cmd == "down":
        if not a.to:
            ap.error("down needs --to CENSUS.json")
        print(json.dumps(down(json.load(open(a.to)), a.root, a.side, a.stamp)))
    elif a.cmd == "up":
        print(json.dumps(up(a.root, a.side, a.stamp)))
    else:
        sys.stdout.write(table())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Point-to-point cables on an agent (engine step 6): a network with exactly two ports, both on this machine, is carried
tap to tap at tc ingress instead of through the network's bridge.

How a cable is made, by what this machine can do (`capable`, probed once and reported in its caps):
    ebpf    the cable program (bin/bpf/twinax_cable.o, the master's own object): one hash lookup, bpf_redirect to the peer
    mirred  the kernel's own tc action: `matchall action mirred egress redirect dev <peer>` (no BPF, no bpftool)
    bridge  nothing: the two taps stay on their bridge, as before
The taps stay on their bridge while a cable carries them: tc ingress runs before the bridge sees a frame, so a cable made
or taken away never leaves a gap, and a cable that fails is the bridge again. The eBPF program goes on by tcx (tcx.py,
shared with the master's cables): no qdisc, so no graft. A clsact added to an up tap parks its TX queues on noop_qdisc
for a grace period and every frame sent to it then is lost, and deleting one does the same (deploy1-fixes10); so this
module adds a clsact only where it has to (a kernel without tcx, the mirred way) and never deletes one. A tc cable
filter sits at preference 49152, after a link stop's drop (linkend.STOP_PREF), and is the only filter this module ever
removes. A frame redirected to the peer's egress goes through the peer's egress hook and root qdisc: a stopped link's
egress drop and its conditioning still apply.
Python 3.10+ stdlib only; every command goes through `run(cmd) -> (rc, output)`, every tcx call through `tcx`.
"""
import errno, json, logging, os, struct

import linkend
import tcx as tcxmod

PROG_NAME = "twinax_cable"                # the cable program's name in the kernel (its function in twinax_cable.bpf.c)
log = logging.getLogger("twinax-agent")

CABLE_PREF = 49152
HERE = os.path.dirname(os.path.abspath(__file__))
OBJ = os.path.join(HERE, "bin", "bpf", "twinax_cable.o")
PIN = "/sys/fs/bpf/twinax-agent"          # not the master's /sys/fs/bpf/twinax: the master's machine runs both
PROG = PIN + "/prog"
PEERS = PIN + "/maps/twinax_peers"        # `prog load ... pinmaps`: the program's own maps, never pinned by a name two programs share
# Which ways are used, first that works: by bench (docs/briefs/part6-REPORT.md). tc mirred lost to the bridge on the
# step 6 bench (ping median 0.071 against 0.061 ms, p99 0.228 against 0.134 ms, 85.9 against 86.1 Gbit/s: it copies
# each frame). eBPF is not measured against the bridge yet (it needs root: work/6/bench/link-bench-root.sh): no bench, no
# claim, so none is on until that bench shows p99 and worst ahead on server-1 and a member; then a machine's
# /etc/twinax/cable.json turns it on ({"order": ["ebpf"]}), and the shipped ORDER after both machines show it.
ORDER = ()
SETTING = "/etc/twinax/cable.json"
PROBE = ("twinaxprb0", "twinaxprb1")        # two throwaway dummy interfaces of the mirred probe (never twinax's own names)

_capable = {}


def _key(i):
    return [f"{b:02x}" for b in struct.pack("=I", int(i))]


def bpftool():
    import glob, shutil
    found = sorted(glob.glob("/usr/lib/linux-tools/*/bpftool"))
    return found[-1] if found else shutil.which("bpftool") or shutil.which("bpftool", path="/usr/sbin:/sbin")


def capable(run, tool=None, obj=OBJ, fresh=False, tcx=None, ifindex=None):
    """{"ebpf": bool, "mirred": bool}: what this machine can make a cable with, found by doing it once on throwaway
    interfaces (a kernel or a tc without the piece says no here, never under a device). Cached for the process."""
    if _capable and not fresh:
        return dict(_capable)
    out = {"ebpf": False, "mirred": False}
    a, b = PROBE
    try:
        for d in PROBE:
            run(["ip", "link", "del", "dev", d])                      # a probe an earlier run left
        if run(["ip", "link", "add", "name", a, "type", "dummy"])[0] == 0 and run(["ip", "link", "add", "name", b, "type", "dummy"])[0] == 0:
            run(["tc", "qdisc", "add", "dev", a, "clsact"])                # a throwaway dummy: its graft costs nothing
            out["mirred"] = run(["tc", "filter", "add", "dev", a, "ingress", "pref", str(CABLE_PREF), "matchall", "action", "mirred",
                                 "egress", "redirect", "dev", b])[0] == 0
            tool = tool if tool is not None else bpftool()
            if tool and os.path.exists(obj):
                run(["mkdir", "-p", PIN])
                probe = PIN + "/probe"
                run(["rm", "-f", probe])
                if run([tool, "prog", "load", obj, probe, "type", "classifier"])[0] == 0:
                    # the way a cable will go on: tcx, or tc on a kernel without it (before: tc only, on a dummy with no
                    # clsact, which no kernel takes)
                    ib = (ifindex or _ifindex)(b)
                    rc, err = (tcx or tcxmod).prog("attach", ib, probe) if ib is not None else (-1, errno.ENODEV)
                    if rc == 0:
                        out["ebpf"] = True
                    elif ib is None or err in (tcx or tcxmod).MISSING:
                        run(["tc", "qdisc", "add", "dev", b, "clsact"])
                        out["ebpf"] = run(["tc", "filter", "add", "dev", b, "ingress", "pref", str(CABLE_PREF), "bpf", "da", "pinned", probe])[0] == 0
                run(["rm", "-f", probe])
    finally:
        for d in PROBE:
            run(["ip", "link", "del", "dev", d])
    _capable.clear()
    _capable.update(out)
    return dict(out)


def plan(entries, port_tap, have):
    """{vni: (tapA, tapB)}: a network with exactly two ports in the lab (the master says so: `net_ends`), both here,
    neither tunnelled to another machine, both taps present. Anything else stays on its bridge."""
    by = {}
    for e in entries:
        for p in e.get("ports") or []:
            if p.get("net_vni") and p.get("net_ends") == 2 and not p.get("net_remotes"):
                by.setdefault(int(p["net_vni"]), []).append(port_tap(e, p["iface"]))
    return {v: tuple(sorted(t)) for v, t in by.items() if len(t) == 2 and t[0] != t[1] and all(x in have for x in t)}


def order(path=SETTING):
    """This machine's order of cable ways: its setting, else ORDER. Only known ways are kept."""
    try:
        with open(path, encoding="utf-8") as f:
            got = json.load(f).get("order")
        return tuple(m for m in got if m in ("ebpf", "mirred")) if isinstance(got, list) else ORDER
    except (OSError, ValueError, AttributeError):
        return ORDER


class Cables:
    def __init__(self, run, ifindex=None, tool=None, can=None, order=None, tcx=None):
        self.run = run
        self.tcx = tcx or tcxmod                       # prog(op, ifindex, pin), detach_all(ifindex, name), MISSING
        self.tcx_ok = None                             # None: not tried yet; False: this kernel has no tcx (tc from then on)
        self.order = tuple(order) if order is not None else globals()["order"]()
        self.ifindex = ifindex or _ifindex
        self.tool, self.can = tool, can                # can = capable(); asked at the first cable when not given
        self.state = {}                                # (tapA, tapB) -> {"mode", "ifs": (ifindexA, ifindexB), "by": ("tcx"|"tc", ..)}
        self.loaded = False
        self.swept = False                             # the first pass clears what an earlier run of the agent left
        self.failed = {}                               # (tapA, tapB) -> when its install last failed (not retried for RETRY_S)

    def mode_for(self):
        can = self.can if self.can is not None else capable(self.run, self.tool)
        self.can = can
        return [m for m in self.order if can.get(m)]

    RETRY_S = 60.0

    def sweep(self, taps, want):
        """Once per agent run: every cable an earlier run made (or a switch-off or an undo left) is taken off every twinax
        tap and every map key is cleared: a cable that pointed at an interface made again would drop one direction for
        good (review 1 of part 6, item 6; review 2, finding 2). The wanted pairs are installed anew right after."""
        self.swept = True
        # every twinax tap, a still-wanted pair's included: its cable may point at an interface made anew since, and with no
        # way on (cable.json gone or emptied) this run would never touch it again. The taps never left their bridge, so
        # taking it off leaves no gap, and install() attaches it anew when a way is on (review 2 of part 6, finding 2)
        for t in sorted(set(taps or ())):
            i = self.ifindex(t)
            if i is not None:                              # by tcx: found by its name, so one whose pin is gone comes off too
                self.tcx.detach_all(i, PROG_NAME)
            self.run(["tc", "filter", "del", "dev", t, "ingress", "pref", str(CABLE_PREF)])
        if os.path.exists(PEERS):
            tool = self.tool or bpftool()
            rc, out = self.run([tool, "-j", "map", "dump", "pinned", PEERS])
            try:
                rows = json.loads(out) if rc == 0 and out.strip() else []
            except ValueError:
                rows = []
            for r in rows:                                 # every key: install() writes the wanted ones again
                try:
                    k = int.from_bytes(bytes(int(x, 16) if isinstance(x, str) else x for x in r["key"]), "little")
                except (KeyError, TypeError, ValueError):
                    continue
                self.run([tool, "map", "delete", "pinned", PEERS, "key", "hex", *_key(k)])

    def reconcile(self, pairs, taps=None, now=None):
        """Make the cables match `pairs` ({vni: (a, b)}); `taps` = every twinax tap on the machine (the first pass's sweep).
        -> {(a, b): mode} now carried by a cable. Never raises."""
        import time
        now = time.monotonic() if now is None else now
        want = set(pairs.values())
        if not self.swept:
            self.sweep(taps, want)
        for pair in list(self.state):
            st = self.state[pair]
            if pair not in want or tuple(self.ifindex(t) for t in pair) != st["ifs"]:
                self.remove(pair)
        for pair in sorted(want):
            if pair not in self.state and now - self.failed.get(pair, -1e9) >= self.RETRY_S:
                modes = self.mode_for()
                if any(self.install(pair, mode) for mode in modes):
                    self.failed.pop(pair, None)
                elif modes:
                    self.failed[pair] = now               # the bridge carries it; tried again in a minute, not every pass
        return {p: s["mode"] for p, s in self.state.items()}

    def _ensure_loaded(self):
        if self.loaded or (os.path.exists(PROG) and os.path.exists(PEERS)):
            self.loaded = True
            return True
        tool = self.tool or bpftool()
        self.run(["mkdir", "-p", PIN + "/maps"])
        ok = self.run([tool, "prog", "load", OBJ, PROG, "type", "classifier", "pinmaps", PIN + "/maps"])[0] == 0 and os.path.exists(PEERS)
        self.loaded = ok
        return ok

    def install(self, pair, mode):
        a, b = pair
        ia, ib = self.ifindex(a), self.ifindex(b)
        if ia is None or ib is None:
            return False
        if mode == "ebpf" and not self._ensure_loaded():
            return False
        tool = self.tool or bpftool()
        done = []
        for t, peer, it, ipeer in ((a, b, ia, ib), (b, a, ib, ia)):
            if mode == "ebpf":                                            # the map first: the program reads it at once
                ok = self.run([tool, "map", "update", "pinned", PEERS, "key", "hex", *_key(it), "value", "hex", *_key(ipeer)])[0] == 0
                by = self._prog_on(t, it) if ok else ""
            else:                                                         # mirred is a tc action: it needs a clsact
                self.run(["tc", "qdisc", "add", "dev", t, "clsact"])        # "exists" is fine
                self.run(["tc", "filter", "del", "dev", t, "ingress", "pref", str(CABLE_PREF)])   # an earlier run's: tc cannot replace it
                by = "tc" if self.run(["tc", "filter", "add", "dev", t, "ingress", "pref", str(CABLE_PREF), "matchall", "action", "mirred",
                                       "egress", "redirect", "dev", peer])[0] == 0 else ""
            if not by:
                for d, i, b in done:                                      # half a cable is no cable: back to the bridge
                    self._take_off(d, i, mode, b)
                self._take_off(t, it, mode, "")
                return False
            done.append((t, it, by))
        self.state[pair] = {"mode": mode, "ifs": (ia, ib), "by": tuple(b for _, _, b in done)}
        return True

    def _prog_on(self, dev, ifindex):
        """The cable program on a tap's ingress: by tcx (no qdisc), or by tc on a kernel without tcx (said once, then tc
        for good). -> "tcx", "tc" or "" (not on)."""
        if self.tcx_ok is not False:
            rc, err = self.tcx.prog("attach", ifindex, PROG)
            if rc == 0 or err == errno.EEXIST:                            # EEXIST: an earlier run's, the same program
                self.tcx_ok = True
                return "tcx"
            if self.tcx_ok or err not in self.tcx.MISSING:
                log.warning("cable: the program could not go on %s: %s", dev, os.strerror(err))
                return ""
            self.tcx_ok = False
            log.info("cable: no tcx in this kernel (%s): cable programs by tc's clsact", os.strerror(err))
        self.run(["tc", "qdisc", "add", "dev", dev, "clsact"])              # only here: a kernel without tcx ("exists" is fine)
        self.run(["tc", "filter", "del", "dev", dev, "ingress", "pref", str(CABLE_PREF)])      # an earlier run's: tc cannot replace it
        ok = self.run(["tc", "filter", "add", "dev", dev, "ingress", "pref", str(CABLE_PREF), "bpf", "da", "pinned", PROG])[0] == 0
        return "tc" if ok else ""

    def _take_off(self, dev, ifindex, mode, by):
        """The cable off one tap the way it went on, then its map key. A clsact stays: deleting one is a graft (frames to
        the tap lost for a grace period); the next tap of the device has none anyway."""
        if by == "tcx":
            self.tcx.prog("detach", ifindex, PROG)
        else:
            self.run(["tc", "filter", "del", "dev", dev, "ingress", "pref", str(CABLE_PREF)])
        if mode == "ebpf" and ifindex is not None:
            self.run([self.tool or bpftool(), "map", "delete", "pinned", PEERS, "key", "hex", *_key(ifindex)])

    def remove(self, pair):
        """The two taps are on their bridge already: taking the program off hands their frames back to it, with no gap."""
        st = self.state.pop(pair)
        for t, i, by in zip(pair, st["ifs"], st.get("by") or ("tc", "tc")):
            if self.ifindex(t) is not None:
                self._take_off(t, i, st["mode"], by)
            elif st["mode"] == "ebpf":
                self.run([self.tool or bpftool(), "map", "delete", "pinned", PEERS, "key", "hex", *_key(i)])


def _ifindex(dev):
    try:
        with open(f"/sys/class/net/{dev}/ifindex") as f:
            return int(f.read())
    except (OSError, ValueError):
        return None

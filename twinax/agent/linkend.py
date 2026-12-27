"""One end of a link, made true on the machine that holds it (engine spec, section 10). The same file runs in the master
(for the ends of devices it runs there) and in every agent (for the ends it holds, from the `link` of a
launch-spec port). Python 3.10+ stdlib only; every command goes through `run(cmd) -> (returncode, output)`.

What one end is asked to be (`want`):
    {"stopped": bool, "down": bool, "conditioning": {"on": bool, "delay_ms", "jitter_ms", "loss_pct", "rate_kbit",
                                                       "duplicate_pct", "reorder_pct", "corrupt_pct"}}
- stopped: every frame is dropped in the cable, both directions; the device's port stays up. A property of both ends:
  each end gets a tc `matchall` drop on its clsact ingress (frames its device sends) and egress (frames toward it)
  hooks, at preference 1 (or the cable program's drop flag where the master loaded the counting program). On a bridge
  either end's drops hold both directions. In a cable by tcx the cable's program runs before tc's ingress hook, so what
  a device sends goes to the peer and is dropped by the peer's egress drop: each direction is held by the end it is
  sent toward, and the cable is made only once both ends' drops are on. On the tc path (a kernel without tcx) the drop
  sits before the cable's own filter (cable.CABLE_PREF) and holds at its own end.
- conditioning: netem as the host end's root qdisc, so it acts on frames toward the device (one direction of the link).
  None = never set through the link: the qdisc is left as it is. Off keeps the values (the master stores them); only the
  qdisc goes.
- down (disconnect): the device sees the cable pulled. Not done here: it needs the device's own control (QMP set_link,
  the launcher) or the host end of a veth set down (`pull`).
Nothing here is applied to an end that has no `want` at all: a value set on the wire before links were objects stays.
"""
import json, os, re, zlib

FIELDS = ("delay_ms", "jitter_ms", "loss_pct", "rate_kbit", "duplicate_pct", "reorder_pct", "corrupt_pct")
LIMITS = {"delay_ms": 60000, "jitter_ms": 60000, "loss_pct": 100, "rate_kbit": 10_000_000, "duplicate_pct": 100,
          "reorder_pct": 100, "corrupt_pct": 100}
STOP_PREF = 1                 # tc filter preference of the stop drop: before the eBPF cable (cable.CABLE_PREF)
SYSFS = "/sys/class/net"
IPV6_CONF = "/proc/sys/net/ipv6/conf"


def no_ipv6(dev, conf=IPV6_CONF):
    """The host's own IPv6 off on a lab's tap, bridge or tunnel (user, 2026-11-29: never used there): its kernel sent
    router solicitations and listener reports to every device on a link. Only the host's address on that interface goes;
    the devices' own IPv6 is bridged as before. Called before the interface is up (nothing is sent before carrier).
    True when it is off; False when the kernel has no IPv6 or the interface is gone. Never raises."""
    p = os.path.join(conf, dev, "disable_ipv6")
    try:
        with open(p) as f:
            if f.read().strip() == "1":
                return True
        with open(p, "w") as f:
            f.write("1")
        return True
    except OSError:
        return False


IPV4_CONF = "/proc/sys/net/ipv4/conf"


def no_host_arp(dev, conf=IPV4_CONF):
    """The host never answers ARP on a lab network's bridge (arp_ignore 8): with the default it answered for every address
    of its own, and a device with a second port in the NAT cloud reached the host's SSH and page through the lab network,
    past the NAT bridge's input rule (audit 12-13, E2-11). True when set; False when gone. Never raises."""
    p = os.path.join(conf, dev, "arp_ignore")
    try:
        with open(p, "w") as f:
            f.write("8")
        return True
    except OSError:
        return False


class Invalid(ValueError):
    """A value a caller sent that cannot be applied; the message is the sentence the caller sees."""


def _num(v, key):
    if v is None or v == "":
        return 0
    if isinstance(v, bool):
        raise Invalid(f"{key} must be a number")
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise Invalid(f"{key} must be a number")
    if not 0 <= x <= LIMITS[key]:
        raise Invalid(f"{key} must be between 0 and {LIMITS[key]}")
    return int(x) if x == int(x) else x


def check(body, cur=None):
    """The conditioning after `body` is applied on top of `cur` (fields not sent keep their value; `on` absent keeps it,
    or turns it on when this is the first time values are sent). -> a full dict; Invalid with one sentence otherwise."""
    if not isinstance(body, dict):
        raise Invalid("the conditioning is an object of values")
    unknown = sorted(k for k in body if k not in FIELDS and k != "on")
    if unknown:
        raise Invalid(f"{unknown[0]} is not a conditioning value (they are: on, {', '.join(FIELDS)})")
    out = {"on": False, **{k: 0 for k in FIELDS}, **{k: v for k, v in (cur or {}).items() if k in FIELDS or k == "on"}}
    for k in FIELDS:
        if k in body:
            out[k] = _num(body[k], k)
    if "on" in body:
        if not isinstance(body["on"], bool):
            raise Invalid("on is true or false")
        out["on"] = body["on"]
    elif cur is None or not any((cur or {}).get(k) for k in FIELDS):
        out["on"] = any(out[k] for k in FIELDS)          # the first values sent take effect: nobody sends "on" twice
    if out["jitter_ms"] and not out["delay_ms"]:
        raise Invalid("jitter needs a delay")
    if out["reorder_pct"] and not out["delay_ms"]:
        raise Invalid("reorder needs a delay (frames are reordered by sending some without it)")
    return out


def _fmt(v):
    return f"{float(v):g}"


def active(c):
    return bool(c and c.get("on") and any(c.get(k) for k in FIELDS))


FRAME = 1514                  # bytes of a full Ethernet frame: what a queue limit in frames is turned into bytes with
QUEUE_BYTES = 16 << 20        # the most one direction's netem queue may hold (kernel memory outside every device's limit)


def set_reserve(reserve_mb):
    """The machine's own reserve (host-reserve rule): a queue never holds more than 1/64 of it, nor more than 16 MiB."""
    global QUEUE_BYTES
    try:
        QUEUE_BYTES = max(64 * FRAME, min(16 << 20, int(float(reserve_mb) * (1 << 20)) // 64))
    except (TypeError, ValueError):
        pass


def queue_limit(c):
    """The netem queue in frames, or None for netem's own 1000: sized to the delay (netem's 1000 drop at about 20 Mbit/s
    with 50 ms: 100 frames per ms of delay, 1000 at least), to what the rate can send in the delay plus 200 ms when a rate
    is set, and never above QUEUE_BYTES (review 1 of part 6, item 12: 5 s of delay let a queue grow to 1 GB)."""
    d, r = float(c.get("delay_ms") or 0), float(c.get("rate_kbit") or 0)
    sizes = []
    if d:
        sizes.append(max(1000, int(d * 100)))
    if r:
        sizes.append(max(64, int(r * 125 * (d / 1000 + 0.2) / FRAME) + 1))
    if not sizes:
        return None
    return max(64, min(min(sizes), QUEUE_BYTES // FRAME))


def netem_args(c):
    """The `tc ... netem` arguments of a conditioning dict; [] when it is off or every value is zero (queue: queue_limit)."""
    if not active(c):
        return []
    out = []
    limit = queue_limit(c)
    if limit:
        out += ["limit", str(limit)]
    if c.get("delay_ms"):
        out += ["delay", f"{_fmt(c['delay_ms'])}ms"] + ([f"{_fmt(c['jitter_ms'])}ms"] if c.get("jitter_ms") else [])
    for key, word in (("loss_pct", "loss"), ("duplicate_pct", "duplicate"), ("reorder_pct", "reorder"), ("corrupt_pct", "corrupt")):
        if c.get(key):
            out += [word, f"{_fmt(c[key])}%"]
    if c.get("rate_kbit"):
        out += ["rate", f"{_fmt(c['rate_kbit'])}kbit"]
    return out


def wire_args(args):
    """netem_args as tc is given them: a replace over a netem changes it in place, and the kernel keeps the rate and the
    corruption no word is said about. A limit taken off stayed for ever (final audit, Duet A-701; seen on 5.15 and 6.17)."""
    return [*args, *(x for word, zero in (("corrupt", "0%"), ("rate", "0bit")) if word not in args for x in (word, zero))] if args else []


def verify(dev, want, run):
    """Read back from the kernel what apply made true (only after a change): the netem's presence, whether it limits the rate
    and corrupts (what a change in place can leave behind), and the stop's drop on
    both hooks (in a tcx cable only the egress drop holds frames toward this end: an ingress drop alone is not a stop).
    -> True when the interface shows what `want` asks. The agent reports a link applied only then (review 1, item 13)."""
    want = want or {}
    rc, q = run(["tc", "-j", "qdisc", "show", "dev", dev, "root"])
    if rc != 0:
        return False
    try:
        netem = next((x for x in json.loads(q or "[]") if x.get("kind") == "netem"), None)
    except ValueError:
        return False
    if want.get("conditioning") is not None:
        args, has = netem_args(want.get("conditioning")), (netem or {}).get("options") or {}
        if (netem is not None) != bool(args) or any((word in has) != (word in args) for word in ("rate", "corrupt")):
            return False
    for hook in ("ingress", "egress"):
        rc, f = run(["tc", "-j", "filter", "show", "dev", dev, hook, "pref", str(STOP_PREF)])
        try:
            has_drop = rc == 0 and any("options" in x for x in json.loads(f or "[]"))
        except ValueError:
            has_drop = False
        if has_drop != bool(want.get("stopped")):
            return False
    return True


def sig(want):
    """A short fingerprint of what an end is asked to be: the agent reports the one it applied, the master compares it
    with the one it asked for (a link is `pending` until they agree)."""
    w = want or {}
    canon = {"s": bool(w.get("stopped")), "d": bool(w.get("down")), "c": netem_args(w.get("conditioning"))}
    return f"{zlib.crc32(json.dumps(canon, sort_keys=True).encode()):08x}"


def _ok(rc, out, also=()):
    return rc == 0 or any(s in (out or "") for s in also)


def stop_cmds(dev, on):
    if on:
        return [["tc", "qdisc", "add", "dev", dev, "clsact"]] + [
            ["tc", "filter", "add", "dev", dev, hook, "pref", str(STOP_PREF), "handle", "1", "matchall", "action", "drop"]
            for hook in ("ingress", "egress")]
    return [["tc", "filter", "del", "dev", dev, hook, "pref", str(STOP_PREF)] for hook in ("ingress", "egress")]


def start_cmds(dev, run):
    """How a stop comes off, read while it still holds: both hooks are listed first. When every filter there is the
    stop's own (pref STOP_PREF), one `tc qdisc del ... clsact`: the drop ends inside that graft, so the frames the graft
    parks were the stop's anyway. Otherwise the two drops are deleted and the clsact stays (a cable's tc filter is on
    it; deleting it later would be a graft on a flowing link). No filter at all: nothing to do (an empty clsact left by
    something else stays: removing it would park the link's frames now). Before (fixes10b review of part 6, item 2):
    the drops came off first (traffic flowing) and an empty clsact was deleted after them, a graft = a hole in a link
    just started. A hook that cannot be read: the two deletes, as before."""
    prefs, held = [], []
    for hook in ("ingress", "egress"):
        rc, txt = run(["tc", "-j", "filter", "show", "dev", dev, hook])
        try:
            rows = json.loads(txt) if rc == 0 and txt.strip() else []
        except ValueError:
            rows = None
        if rc != 0 or not isinstance(rows, list):
            return stop_cmds(dev, False)
        mine = [f.get("pref") if isinstance(f, dict) else None for f in rows]
        prefs += mine
        if STOP_PREF in mine:
            held.append(hook)
    if not prefs:
        return []
    if all(p == STOP_PREF for p in prefs):
        return [["tc", "qdisc", "del", "dev", dev, "clsact"]]
    # only the hooks that hold the drop: deleting a drop that is not there failed with the newer tc's "Filter with specified
    # priority/protocol not found" and the start was retried with backoff for up to a minute (a cable's own filter on the
    # port, no stop: every fresh start, 12-13 regression)
    return [["tc", "filter", "del", "dev", dev, hook, "pref", str(STOP_PREF)] for hook in held]


def apply(dev, want, run, prev=None, flag=None):
    """Make host interface `dev` match `want` (conditioning and stop). `prev` = what was last applied to it by the
    caller (a dict, or None: unknown, everything is applied; tc's replace/add/del are idempotent here). `flag(dev, on)`
    = the cable program's drop flag, used for stop instead of the tc filter when given (and when it answers True).
    -> {"conditioning": "set"|"off"|"same", "stopped": "set"|"off"|"same", "errors": [...]}; never raises."""
    want = want or {}
    prev = prev if isinstance(prev, dict) else None
    out, errors = {}, []
    args = netem_args(want.get("conditioning"))
    if want.get("conditioning") is None:
        out["conditioning"] = "untouched"                   # never set through the link: what is on the wire stays
    elif prev is not None and prev.get("conditioning") is not None and netem_args(prev.get("conditioning")) == args:
        out["conditioning"] = "same"
    elif args:
        rc, msg = run(["tc", "qdisc", "replace", "dev", dev, "root", "netem", *wire_args(args)])
        out["conditioning"] = "set"
        if rc != 0:
            errors.append(f"conditioning on {dev}: {msg.strip()[-200:]}")
    else:
        rc, msg = run(["tc", "qdisc", "del", "dev", dev, "root", "netem"])
        out["conditioning"] = "off"
        # no netem there is what was wanted: the device's default queue is not ours to remove
        if not _ok(rc, msg, ("Cannot delete qdisc with handle of zero", "Invalid qdisc name", "Invalid handle", "No such file", "Cannot find")):
            errors.append(f"conditioning off on {dev}: {msg.strip()[-200:]}")
    stop = bool(want.get("stopped"))
    if prev is not None and bool(prev.get("stopped")) == stop:
        out["stopped"] = "same"
    else:
        out["stopped"] = "set" if stop else "off"
        if flag is not None and flag(dev, stop) and stop:
            pass                                               # the cable program drops it; a start also takes any tc drop away
        else:
            for cmd in stop_cmds(dev, True) if stop else start_cmds(dev, run):
                rc, msg = run(cmd)
                if cmd[1] == "qdisc" and stop:
                    continue                                   # "exists" is fine: the cable may have made it
                # tc says an existing filter both ways ("File exists", newer: "Filter already exists"): the stop is on
                # (2026-11-29: the second wording marked a stop failed and kept a stopped link's cable from being made)
                if not _ok(rc, msg, ("File exists", "already exists") if stop else ("Cannot find", "No such file", "Invalid handle", "Parent Qdisc doesn't exist", "not found")):
                    errors.append(f"{'stop' if stop else 'start'} on {dev}: {msg.strip()[-200:]}")
    out["errors"] = errors
    return out


def why_not(errors):
    """What tc answered, in one sentence for the cable that does not have its values (Duet N-104)."""
    text = " ".join(str((errors or [""])[-1]).split(": ", 1)[-1].split())
    if re.search(r"kind is unknown|action module|TC action|Operation not supported|[Uu]nknown qdisc", text):
        return "this machine's kernel lacks the module for it: install its extra kernel modules (linux-modules-extra or kernel-modules-extra)"
    return text[:160]


# ---------------------------------------------------------------- disconnect (the device sees the cable pulled)
def is_veth(dev, sysfs=SYSFS):
    """True when the host end is one end of a veth pair (a container's port): its peer link differs from itself, and it
    is not a tap (no tun_flags). Read from the kernel, never from the device's type."""
    try:
        if os.path.exists(f"{sysfs}/{dev}/tun_flags"):
            return False
        with open(f"{sysfs}/{dev}/iflink") as a, open(f"{sysfs}/{dev}/ifindex") as b:
            return int(a.read()) != int(b.read())
    except (OSError, ValueError):
        return False


def pull_how(kind, builder, dev=None, is_veth=is_veth):
    """How this end can show a pulled cable, or None: "qmp" (QEMU that twinax's builder runs: set_link on its control
    socket), "carrier" (the host end of a veth: set down, the container sees no carrier). Any other builder gives QEMU no
    control socket; VPCS and IOL have no link state to show."""
    if kind == "qemu" and builder == "twinax":
        return "qmp"
    if kind == "docker" and (builder == "twinax" or (dev and is_veth(dev))):
        return "carrier"
    return None


def why_not_pulled(kind, builder):
    what = {"qemu": "a QEMU device that the other builder runs has no control socket to tell it",
            "vpcs": "VPCS has no link state to show", "iol": "IOL has no link state the runner can change yet"}
    return (f"this device cannot see a pulled cable ({what.get(kind, f'a {kind} device has no link state that can be changed')}): "
            "stop the link instead, which drops its traffic and leaves the port up")


def carrier_cmd(dev, down):
    return ["ip", "link", "set", "dev", dev, "down" if down else "up"]


# ---------------------------------------------------------------- counters (the kernel's own, per host interface)
STAT_FILES = ("rx_bytes", "rx_packets", "rx_dropped", "tx_bytes", "tx_packets", "tx_dropped")


# A lab bridge's settings, the same on the master and every member (one rule, review 12-02 item 7). Each: the values tried in
# order, the first the kernel takes wins. group_fwd_mask: forward every L2 control frame: 65535 on a patched kernel,
# 65528 on a stock one (it refuses the STP, pause and LACP bits). ageing_time 0 (every frame to every port) only
# for a network of fewer than three ports; a bigger or unknown one learns MACs.
BRIDGE_SETTINGS = (("group_fwd_mask", ("65535", "65528")), ("multicast_snooping", ("0",)))
SMALL_SETTINGS = (("ageing_time", ("0",)),)


def bridge_settings(small):
    return BRIDGE_SETTINGS + (SMALL_SETTINGS if small else ())


def device_view(st):
    """Host-interface statistics -> what the device sent (`tx`: the host end received it) and was sent (`rx`)."""
    return {"tx": {"bytes": st.get("rx_bytes", 0), "packets": st.get("rx_packets", 0), "drops": st.get("rx_dropped", 0)},
            "rx": {"bytes": st.get("tx_bytes", 0), "packets": st.get("tx_packets", 0), "drops": st.get("tx_dropped", 0)}}


def counters(dev, sysfs=SYSFS):
    """One end's counters from the kernel's own statistics of its host interface (kept per packet by the kernel: nothing
    is sampled), from the device's point of view; None when the interface is not on this machine."""
    st = {}
    try:
        for f in STAT_FILES:
            with open(f"{sysfs}/{dev}/statistics/{f}") as fh:
                st[f] = int(fh.read())
    except (OSError, ValueError):
        return None
    return device_view(st)


def proc_net_dev(text, want=None):
    """/proc/net/dev (one read for every interface of the machine) -> {dev: device_view}; only names in `want` if given."""
    out = {}
    for line in text.splitlines()[2:]:
        name, _, rest = line.partition(":")
        name = name.strip()
        if not rest or (want is not None and name not in want):
            continue
        v = rest.split()
        if len(v) < 12:
            continue
        try:
            st = {"rx_bytes": int(v[0]), "rx_packets": int(v[1]), "rx_dropped": int(v[3]), "tx_bytes": int(v[8]),
                  "tx_packets": int(v[9]), "tx_dropped": int(v[11])}
        except ValueError:
            continue
        out[name] = device_view(st)
    return out


def tc_drops(dev, run):
    """{"stop_tx": frames this end's ingress drop took (its device sent), "stop_rx": frames its egress drop took (toward
    its device), "conditioning": frames netem dropped} for one host interface, from tc's own statistics. Asked only when
    a counters read wants the detail (one tc call each). A stop is a both-ends property: in a tcx cable the cable's
    program runs before the ingress drop, so a cabled end's stop_tx reads 0 and the frames its device sent count in the
    peer's stop_rx; the link's total is the same."""
    out = {"stop_tx": 0, "stop_rx": 0, "conditioning": 0}
    for hook, key in (("ingress", "stop_tx"), ("egress", "stop_rx")):
        rc, txt = run(["tc", "-s", "-j", "filter", "show", "dev", dev, hook, "pref", str(STOP_PREF)])
        try:
            for f in json.loads(txt) if rc == 0 and txt.strip() else []:
                for a in ((f.get("options") or {}).get("actions") or []):
                    out[key] += int((a.get("stats") or {}).get("packets") or 0)
        except (ValueError, TypeError, AttributeError):
            pass
    rc, txt = run(["tc", "-s", "-j", "qdisc", "show", "dev", dev, "root"])
    try:
        for q in json.loads(txt) if rc == 0 and txt.strip() else []:
            if q.get("kind") == "netem":
                out["conditioning"] += int(q.get("drops") or 0)
    except (ValueError, TypeError, AttributeError):
        pass
    return out
